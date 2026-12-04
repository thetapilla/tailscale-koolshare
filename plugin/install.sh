#!/bin/sh
# Transactional Koolshare installer. BusyBox ash 1.25. Old plugin scripts run
# only to start a release this installer restored after a failure.
set -u
export LC_ALL=C
umask 077
PKG=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
KSROOT=${TSKS_ROOT:-/koolshare}
RUN=${TSKS_RUN:-/tmp/tailscale3}
DATA=$KSROOT/tailscale
STATE=$KSROOT/configs/tailscale/tailscaled.state
# Software-center identity. Versions up to 3.3.0 registered as "tailscale", the
# name of the marketplace plugin, which let the software center offer that
# different plugin as an update. Settings and paths keep their names.
MODULE=tailscaleks
STAGE=$KSROOT/.tailscale-install.$$
TOUCHED=0
COMMITTED=0
LOCKED=0
STOPPED=0
NEW_CORE=
OLD_CORE=
OLD_KIND=none
SWITCH_FROM=
REMOVED_CORES=0
REGISTERED=0
OLD_VERSION=
say() { printf '%s\n' "$*"; }
fail() { say "安装失败：$*" >&2; exit 1; }
bits() { case $1 in arm64) printf 64;; *) printf 32;; esac; }
machine_64() { [ "$(uname -m 2>/dev/null)" = aarch64 ]; }

# The software center deletes this plugin's version registration before it
# runs the installer, and its install flag after exit status 1: the plugin
# would vanish from the installed list while it is still installed.
remember_registration() {
    which dbus >/dev/null 2>&1 || return 0
    [ -n "$(dbus get "softcenter_module_${MODULE}_install" 2>/dev/null)" ] || return 0
    REGISTERED=1
    OLD_VERSION=$(dbus get tailscale_version 2>/dev/null) || OLD_VERSION=
}

keep_registration() {
    [ "$REGISTERED" = 1 ] || return 1
    case $OLD_VERSION in
        ''|*[!0-9.]*) false;;
        *) dbus set "softcenter_module_${MODULE}_version=$OLD_VERSION" >/dev/null 2>&1;;
    esac || say '软件中心的版本登记未能补回；插件仍在「已安装」列表中，重新安装成功后恢复' >&2
    return 0
}

# Reject unsafe paths before selecting or running the bundled verifier.
check_package_paths() {
    [ -f "$PKG/manifest.sha256" ] && [ ! -L "$PKG/manifest.sha256" ] || fail '缺少校验清单'
    [ -z "$(find "$PKG" -type l -print)" ] || fail '安装包不能包含符号链接'
    awk 'NF!=2 || length($1)!=64 || $1~/[^a-f0-9]/ || $2~/[^A-Za-z0-9_.\/-]/ || $2~/^\// || $2~/(^|\/)\.\.?($|\/)/ || $2~/\/\// || seen[$2]++ {exit 1} END {if(NR==0)exit 1}' "$PKG/manifest.sha256" || fail '校验清单格式无效'
}

check_package() {
    "$VERIFIED_HELPER" check-tree "$PKG" || fail '安装包文件校验失败'
    [ "$(cat "$PKG/version")" = 3.6.0 ] || fail '插件版本无效'
}

verify_helper() {
    local expected actual
    expected=$(awk -v name="payload/$ARCH/tsks-helper" '$2==name {print $1}' "$PKG/manifest.sha256")
    [ "${#expected}" = 64 ] || fail '安装清单缺少校验程序'
    # Bootstrap with firmware crypto before executing the packaged helper.
    if which sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum "$VERIFIED_HELPER" | awk '{print $1}')
    elif which openssl >/dev/null 2>&1; then
        actual=$(openssl dgst -sha256 "$VERIFIED_HELPER" | awk '{print $NF}')
    else
        fail '固件缺少 SHA-256 校验工具，无法验证安装程序'
    fi
    [ "$actual" = "$expected" ] || fail '安装校验程序的 SHA-256 不匹配'
}

# The architecture of the installed core, from the name of its directory.
installed_arch() {
    case $(readlink "$DATA/current" 2>/dev/null) in
        cores/*-arm64) printf arm64;;
        cores/*-arm) printf arm;;
        *) return 1;;
    esac
}

platform() {
    [ -d "$KSROOT" ] && which dbus >/dev/null 2>&1 && which nvram >/dev/null 2>&1 || fail '未找到软件中心'
    if [ "$KSROOT" = /koolshare ]; then [ -x /usr/bin/skipd ] || fail '软件中心服务不可用'; fi
    uname -r | awk -F. '$1>4 || ($1==4 && $2>=1) {ok=1} END {exit !ok}' || fail '固件需使用 Linux 4.1 或更新的内核'
    MODEL=$(nvram get odmpid 2>/dev/null)
    [ -n "$MODEL" ] || MODEL=$(nvram get productid 2>/dev/null)
    # Match the software center's model-to-platform mapping.
    case "$MODEL" in
        TX-AX6000|TUF-AX4200Q|RT-AX57_Go|GS7|ZenWiFi_BT8P|GS7_Air|GS-BE7200X) PLATFORM=mtk; ARCH=arm64;;
        ZenWiFi_BD4) PLATFORM=ipq32; ARCH=arm;;
        TUF_6500) PLATFORM=ipq64; ARCH=arm64;;
        RT-AX89X) PLATFORM=qca; ARCH=arm;;
        *) PLATFORM=hnd; ARCH=arm;;
    esac
    if [ "$PLATFORM" = hnd ] && grep -qx hnd64 "$PKG/.valid"; then
        # Check before running any packaged program: the shell runs a binary
        # the kernel cannot execute as a script.
        machine_64 || fail '这个安装包使用 64 位程序，本机的 Linux 内核是 32 位，不能运行；请改用 _hnd 安装包'
        ARCH=arm64
    else
        grep -qx "$PLATFORM" "$PKG/.valid" || fail '安装包与固件平台不匹配'
        # The universal package keeps an installed 64-bit core on an HND
        # model, so it never switches architectures there.
        if [ "$PLATFORM" = hnd ] && [ -d "$PKG/payload/arm64" ] && [ "$(installed_arch)" = arm64 ] && machine_64; then
            ARCH=arm64
        fi
    fi
    PAYLOAD=$PKG/payload/$ARCH
    [ -x "$PAYLOAD/tsks-helper" ] && [ -f "$PAYLOAD/tailscale.combined" ] || fail '安装包缺少本机架构的核心'
    VERIFIED_HELPER=$PAYLOAD/tsks-helper
}

space_preflight() {
    local path rel size total=0 available memory
    # Copies stay on JFFS. Count only selected payload, regular-file backups,
    # and the adopted/fresh core; retain 8 MiB beyond the full transaction.
    for path in "$PKG"/scripts/tailscale_* "$PKG"/init.d/*tailscale.sh "$PKG/webs/Module_$MODULE.asp" "$PKG/res/icon-$MODULE.png" "$PKG"/res/tailscale3.js "$PKG"/res/LICENSE*; do
        [ -f "$path" ] || continue
        size=$(wc -c <"$path" | tr -d ' '); total=$((total + size + 4096))
        rel=${path#"$PKG/"}
        if [ -f "$KSROOT/$rel" ] && [ ! -L "$KSROOT/$rel" ]; then
            size=$(wc -c <"$KSROOT/$rel" | tr -d ' '); total=$((total + size + 4096))
        fi
    done
    for path in "$PAYLOAD/tsks-helper" "$PKG/uninstall.sh" "$PKG/release.pub"; do
        size=$(wc -c <"$path" | tr -d ' '); total=$((total + size + 4096))
    done
    for path in "$KSROOT/bin/tsks-helper" "$KSROOT/bin/tailscale" "$KSROOT/bin/tailscaled" "$KSROOT/bin/tailscale.combined" "$KSROOT/scripts/uninstall_$MODULE.sh" "$KSROOT/scripts/uninstall_tailscale.sh" "$KSROOT/webs/Module_tailscale.asp" "$KSROOT/res/icon-tailscale.png" "$DATA/release.pub" "$STATE"; do
        if [ -f "$path" ] && [ ! -L "$path" ]; then
            size=$(wc -c <"$path" | tr -d ' '); total=$((total + size + 4096))
        fi
    done
    # Switching architectures installs the bundled core. The cores it replaces
    # still count: they are deleted only after this check.
    if [ ! -L "$DATA/current" ] || [ -n "$SWITCH_FROM" ]; then
        path=$PAYLOAD/tailscale.combined
        [ -n "$SWITCH_FROM" ] || [ ! -f "$KSROOT/bin/tailscale.combined" ] || path=$KSROOT/bin/tailscale.combined
        size=$(wc -c <"$path" | tr -d ' '); total=$((total + size + 4096))
    fi
    available=$(df -Pk "$KSROOT" | awk 'NR>1 {space=$4} END {print space}')
    case $available in ''|*[!0-9]*) fail '无法读取剩余存储空间';; esac
    [ "$available" -ge "$(( (total + 8388608 + 1023) / 1024 ))" ] || fail '可用存储不足：需要安装暂存空间及 8 MiB 余量'
    memory=$(awk '$1=="MemAvailable:" {available=$2} $1=="MemFree:" {free=$2} $1=="Buffers:" {buffers=$2} $1=="Cached:" {cached=$2} END {if(available>0)print available;else print free+buffers+cached}' "${TSKS_PROC:-/proc}/meminfo" 2>/dev/null)
    case $memory in ''|*[!0-9]*) fail '无法读取可用内存';; esac
    [ "$memory" -ge 32768 ] || fail '可用内存不足：安装至少需要 32 MiB'
}

elf_ok() {
    "$VERIFIED_HELPER" elf "$1" "$2"
}

core_invalid() { CORE_ERROR=$1; return 1; }

validate_core() {
    local binary=$1 descriptor=$2 described= expected size version actual fields
    CORE_ERROR=
    [ -f "$binary" ] && [ ! -L "$binary" ] || { core_invalid '核心文件缺失或类型无效'; return 1; }
    elf_ok "$binary" "$ARCH" || { core_invalid '核心 ELF 格式或架构不匹配'; return 1; }
    # One helper start reads the descriptor; a field it lacks stays unset.
    unset expected size version
    fields=$("$VERIFIED_HELPER" json-vars @"$descriptor" described=arch expected=binary_sha256 \
        size=unpacked_size version=version 2>/dev/null) || fields=
    eval "$fields"
    [ "$described" = "$ARCH" ] || { core_invalid '核心描述中的架构不匹配'; return 1; }
    [ -n "${expected+set}" ] && [ -n "${size+set}" ] && [ -n "${version+set}" ] ||
        { core_invalid '核心描述缺少必要字段'; return 1; }
    case $size in ''|*[!0-9]*) core_invalid '核心大小无效'; return 1;; esac
    [ "$size" -le 12582912 ] && [ "$size" -gt 64 ] || { core_invalid '核心大小超出支持范围'; return 1; }
    actual=$("$VERIFIED_HELPER" sha256 "$binary") || { core_invalid '无法计算核心 SHA-256'; return 1; }
    [ "$actual" = "$expected" ] || { core_invalid '核心 SHA-256 校验失败'; return 1; }
    [ "$(wc -c <"$binary" | tr -d ' ')" = "$size" ] || { core_invalid '核心文件大小与描述不一致'; return 1; }
    actual=$("$VERIFIED_HELPER" version "$binary") || { core_invalid '核心无法执行或读取版本超时'; return 1; }
    [ "$actual" = "$version" ] || { core_invalid '核心实际版本与描述不一致'; return 1; }
}

core_link_ok() {
    case $1 in cores/*) ;; *) return 1;; esac
    case $1 in *[!A-Za-z0-9./_-]*|*..*|*//*|cores/) return 1;; esac
    [ "${1#cores/}" = "${1##*/}" ] && [ -d "$DATA/$1" ] && [ ! -L "$DATA/$1" ]
}

# The bundled core runs here, before anything changes: a core this kernel
# cannot run stops the installation while the installed cores are intact.
verify_bundled() {
    "$VERIFIED_HELPER" verify "$PKG/release.json" "$PKG/release.pub" "$ARCH" >"$STAGE/verified.json" || fail '核心签名校验失败'
    validate_core "$PAYLOAD/tailscale.combined" "$STAGE/verified.json" || fail "$CORE_ERROR"
    local fields version build
    unset version build
    fields=$("$VERIFIED_HELPER" json-vars @"$STAGE/verified.json" version=version build=build 2>/dev/null) || fields=
    eval "$fields"
    [ -n "${version+set}" ] || fail '无效核心版本'
    [ -n "${build+set}" ] || fail '无效核心构建版本'
    CORE_VERSION=$version CORE_BUILD=$build
}

legacy_pid_matches() {
    local cmd=$1
    [ -r "$cmd" ] || return 1
    tr '\000' '\n' <"$cmd" | awk -v state="$STATE" -v binary="$KSROOT/bin/tailscaled" -v combined="$KSROOT/bin/tailscale.combined" '
        $0==binary || $0==combined || $0=="tailscaled" {exe=1}
        $0=="--state="state || $0=="-state="state || ((prev=="--state" || prev=="-state") && $0==state) {matched=1}
        {prev=$0} END {exit !(exe&&matched)}'
}

legacy_running() {
    local file
    for file in "${TSKS_PROC:-/proc}"/[0-9]*/cmdline; do
        legacy_pid_matches "$file" && return 0
    done
    return 1
}

# Sets SWITCH_FROM to the architecture of the installed core, or of the
# marketplace plugin's core, when this package installs the other one.
detect_switch() {
    local target arch enable other=arm
    [ "$ARCH" = arm ] && other=arm64
    SWITCH_FROM=
    [ ! -L "$DATA" ] && [ ! -L "$DATA/cores" ] || fail '核心目录不能使用外部符号链接'
    if [ -L "$DATA/current" ]; then
        target=$(readlink "$DATA/current")
        core_link_ok "$target" || fail '已安装核心目录结构无效'
        arch=$("$VERIFIED_HELPER" json-get "$DATA/$target/descriptor.json" arch) || fail '已安装核心校验失败：核心描述缺少必要字段'
        # Only a core that really is the other architecture is replaced.
        [ "$arch" = "$(installed_arch)" ] || fail '已安装核心校验失败：核心目录与描述中的架构不一致'
        case $arch in
            "$ARCH") ;;
            "$other") SWITCH_FROM=$other;;
            *) fail '已安装核心校验失败：核心描述中的架构无效';;
        esac
        [ -z "$SWITCH_FROM" ] || elf_ok "$DATA/$target/tailscale.combined" "$other" || fail '已安装核心校验失败：核心 ELF 格式或架构不匹配'
    elif [ -e "$DATA/current" ]; then
        fail '现有核心目录结构无法安全迁移'
    elif [ -f "$KSROOT/bin/tailscale.combined" ] && [ ! -L "$KSROOT/bin/tailscale.combined" ]; then
        if ! elf_ok "$KSROOT/bin/tailscale.combined" "$ARCH"; then
            elf_ok "$KSROOT/bin/tailscale.combined" "$other" || fail '旧核心架构与平台不匹配'
            SWITCH_FROM=$other
        fi
    fi
    [ -n "$SWITCH_FROM" ] || return 0
    # Switching deletes every installed core, so the plugin must be stopped.
    # A setting that cannot be read is not taken for stopped.
    enable=$(dbus get tailscale_enable) || fail '无法读取插件设置，没有做任何改动'
    if [ "$enable" = 1 ] || ts_pid_alive || legacy_running; then
        fail "这个安装包使用 $(bits "$ARCH") 位核心，路由器上装的是 $(bits "$SWITCH_FROM") 位核心。换核心架构会删除已安装的全部核心，改用安装包附带的核心。请先在插件页面取消勾选「启用 Tailscale」并点「应用设置」，再重新安装"
    fi
}

# Switching architectures deletes every installed core before the bundled one
# is staged; the installation then continues as a fresh one. A failure after
# this point leaves no core until the next installation. The pointers go
# first: an interrupted deletion must not leave current pointing at nothing,
# which the next installation would refuse.
remove_cores() {
    local dir
    rm -f "$DATA/current" "$DATA/previous" "$DATA/available.json" "$DATA/available.signed.json" || fail '无法删除核心链接'
    for dir in "$DATA"/cores/* "$DATA"/cores/.[!.]*; do
        [ -e "$dir" ] || [ -L "$dir" ] || continue
        # rm removes a link itself; it never follows one out of the core store.
        rm -rf "$dir" || fail '无法删除已安装的核心'
        # A dot entry is an interrupted update's copy, not a core.
        case ${dir##*/} in .*) ;; *) REMOVED_CORES=$((REMOVED_CORES + 1));; esac
    done
    if [ -f "$KSROOT/bin/tailscale.combined" ] && [ ! -L "$KSROOT/bin/tailscale.combined" ]; then
        rm -f "$KSROOT/bin/tailscale.combined" || fail '无法删除原版插件的核心'
        REMOVED_CORES=$((REMOVED_CORES + 1))
    fi
}

# Cores nothing points at, left by a switch whose deletion was interrupted:
# it removed the pointers first. A fresh installation removes them.
orphan_cores() {
    local dir
    [ ! -L "$DATA/current" ] && [ ! -e "$DATA/current" ] || return 1
    [ ! -f "$KSROOT/bin/tailscale.combined" ] || [ -L "$KSROOT/bin/tailscale.combined" ] || return 1
    for dir in "$DATA"/cores/* "$DATA"/cores/.[!.]*; do
        [ -e "$dir" ] || [ -L "$dir" ] || continue
        return 0
    done
    return 1
}

prepare_core() {
    if [ -L "$DATA/current" ]; then
        OLD_CORE=$(readlink "$DATA/current")
        core_link_ok "$OLD_CORE" || fail '已安装核心目录结构无效'
        validate_core "$DATA/$OLD_CORE/tailscale.combined" "$DATA/$OLD_CORE/descriptor.json" || fail "已安装核心校验失败：$CORE_ERROR"
        [ "$(readlink "$DATA/$OLD_CORE/tailscale")" = tailscale.combined ] && [ "$(readlink "$DATA/$OLD_CORE/tailscaled")" = tailscale.combined ] || fail '已安装核心链接无效'
        OLD_KIND=current
        SELECTED=$OLD_CORE
        say '保留已安装核心；可在插件页面手动检查更新。'
    elif [ -e "$DATA/current" ]; then
        fail '现有核心目录结构无法安全迁移'
    elif [ -f "$KSROOT/bin/tailscale.combined" ] && [ ! -L "$KSROOT/bin/tailscale.combined" ]; then
        elf_ok "$KSROOT/bin/tailscale.combined" "$ARCH" || fail '旧核心架构与平台不匹配'
        LEGACY_VERSION=$("$VERIFIED_HELPER" version "$KSROOT/bin/tailscale.combined") || fail '无法读取旧核心版本'
        LEGACY_SIZE=$(wc -c <"$KSROOT/bin/tailscale.combined" | tr -d ' ')
        [ "$LEGACY_SIZE" -le 12582912 ] && [ "$LEGACY_SIZE" -gt 64 ] || fail '旧核心大小不受支持'
        LEGACY_SHA=$("$VERIFIED_HELPER" sha256 "$KSROOT/bin/tailscale.combined") || fail '无法校验旧核心'
        SELECTED=cores/$LEGACY_VERSION-legacy-$ARCH
        mkdir -p "$STAGE/core" || fail '无法准备核心目录'
        cp -p "$KSROOT/bin/tailscale.combined" "$STAGE/core/tailscale.combined" || fail '无法保留旧核心'
        printf '{"schema":1,"version":"%s","build":"legacy","arch":"%s","origin":"legacy","unpacked_size":%s,"binary_sha256":"%s"}\n' "$LEGACY_VERSION" "$ARCH" "$LEGACY_SIZE" "$LEGACY_SHA" >"$STAGE/core/descriptor.json"
        OLD_KIND=legacy
        say '保留原 Tailscale 核心及身份；升级插件后可手动更新核心。'
    else
        SELECTED=cores/$CORE_VERSION-$CORE_BUILD-$ARCH
        mkdir -p "$STAGE/core" || fail '无法准备核心目录'
        cp -p "$PAYLOAD/tailscale.combined" "$STAGE/core/tailscale.combined" && cp "$STAGE/verified.json" "$STAGE/core/descriptor.json" || fail '无法准备核心'
    fi
    if [ "$OLD_KIND" != current ]; then
        ln -s tailscale.combined "$STAGE/core/tailscale" && ln -s tailscale.combined "$STAGE/core/tailscaled" || fail '无法创建核心链接'
        chmod 755 "$STAGE/core/tailscale.combined"
        if [ -e "$DATA/$SELECTED" ]; then
            [ ! -L "$DATA/$SELECTED" ] || fail '现有核心版本目录不能使用符号链接'
            validate_core "$DATA/$SELECTED/tailscale.combined" "$STAGE/core/descriptor.json" || fail "现有核心版本目录冲突：$CORE_ERROR"
        fi
    fi
}

prepare_files() {
    local path rel
    mkdir -p "$STAGE/new" "$STAGE/backup" "$STAGE/dbus" || fail '无法准备安装暂存文件'
    : >"$STAGE/files"
    for path in "$PKG"/scripts/tailscale_* "$PKG"/init.d/*tailscale.sh "$PKG/webs/Module_$MODULE.asp" "$PKG/res/icon-$MODULE.png" "$PKG"/res/tailscale3.js; do
        [ -f "$path" ] || fail '安装包缺少插件文件'
        rel=${path#"$PKG/"}
        mkdir -p "$STAGE/new/${rel%/*}" || fail '无法准备文件目录'
        cp -p "$path" "$STAGE/new/$rel" || fail '无法准备插件文件'
        printf '%s\n' "$rel" >>"$STAGE/files"
    done
    for path in "$PKG"/res/LICENSE*; do
        [ -f "$path" ] || continue
        rel=${path#"$PKG/"}
        cp -p "$path" "$STAGE/new/$rel" || fail '无法准备许可声明'
        printf '%s\n' "$rel" >>"$STAGE/files"
    done
    mkdir -p "$STAGE/new/bin" "$STAGE/new/tailscale" || fail '无法准备安装目录'
    cp -p "$PAYLOAD/tsks-helper" "$STAGE/new/bin/tsks-helper" &&
        cp -p "$PKG/uninstall.sh" "$STAGE/new/scripts/uninstall_$MODULE.sh" &&
        cp "$PKG/release.pub" "$STAGE/new/tailscale/release.pub" || fail '无法准备管理文件'
    ln -s ../tailscale/current/tailscale "$STAGE/new/bin/tailscale" && ln -s ../tailscale/current/tailscaled "$STAGE/new/bin/tailscaled" || fail '无法准备命令链接'
    printf '%s\n' bin/tsks-helper bin/tailscale bin/tailscaled "scripts/uninstall_$MODULE.sh" tailscale/release.pub tailscale/current >>"$STAGE/files"
    # Retired files have no replacement: the legacy core location and the page,
    # icon and uninstaller of the former software-center identity.
    printf '%s\n' bin/tailscale.combined scripts/uninstall_tailscale.sh webs/Module_tailscale.asp res/icon-tailscale.png >>"$STAGE/files"
    chmod 755 "$STAGE/new/bin/tsks-helper" "$STAGE/new/scripts/"* "$STAGE/new/init.d/"*
    chmod 644 "$STAGE/new/webs/"* "$STAGE/new/res/"* "$STAGE/new/tailscale/release.pub"
    while IFS= read -r rel; do
        path=$KSROOT/$rel
        [ ! -d "$path" ] || [ -L "$path" ] || fail '目标文件被目录占用'
        if [ -e "$path" ] || [ -L "$path" ]; then
            mkdir -p "$STAGE/backup/${rel%/*}" && cp -a "$path" "$STAGE/backup/$rel" || fail '无法备份现有文件'
        fi
    done <"$STAGE/files"
    for key in tailscale_enable tailscale_ipv4_enable tailscale_ipv6_enable tailscale_advertise_routes tailscale_accept_routes tailscale_exit_node tailscale_watchdog_enable tailscale_accept_dns tailscale_custom_routes_enable tailscale_app_connector tailscale_accept_routes_lan tailscale_app_connector_periodic tailscale_port tailscale_proxy_compat tailscale_relay_enable tailscale_relay_port tailscale_version; do
        dbus get "$key" >"$STAGE/dbus/$key" || fail '无法备份插件设置'
    done
    for key in version install name title description author link md5; do
        dbus get "softcenter_module_${MODULE}_$key" >"$STAGE/dbus/softcenter_module_${MODULE}_$key" &&
            dbus get "softcenter_module_tailscale_$key" >"$STAGE/dbus/softcenter_module_tailscale_$key" || fail '无法备份插件设置'
    done
}

stop_legacy() {
    local file pid tries
    for file in "${TSKS_PROC:-/proc}"/[0-9]*/cmdline; do
        legacy_pid_matches "$file" || continue
        pid=${file%/cmdline}; pid=${pid##*/}
        case $pid in ''|*[!0-9]*) continue;; esac
        [ "$pid" -gt 1 ] || continue
        kill "$pid" 2>/dev/null || continue
        tries=0
        while kill -0 "$pid" 2>/dev/null && [ "$tries" -lt 10 ]; do sleep 1; tries=$((tries + 1)); done
        if kill -0 "$pid" 2>/dev/null && legacy_pid_matches "$file"; then
            kill -KILL "$pid" 2>/dev/null || return 1
            sleep 1
            if kill -0 "$pid" 2>/dev/null && legacy_pid_matches "$file"; then return 1; fi
        fi
    done
}

# Puts back the files, settings and identity the installation replaced. This
# release's daemon stops first and takes every rule it added with it.
restore() {
    local rel key value rc=0
    say '正在恢复安装前的文件、设置和连接身份。' >&2
    HELPER=$VERIFIED_HELPER
    ts_stop >/dev/null 2>&1 || :
    if [ "$TOUCHED" = 1 ]; then
        while IFS= read -r rel; do
            rm -f "$KSROOT/$rel" || rc=1
            if [ -e "$STAGE/backup/$rel" ] || [ -L "$STAGE/backup/$rel" ]; then
                cp -a "$STAGE/backup/$rel" "$KSROOT/$rel" || rc=1
            fi
        done <"$STAGE/files"
        [ -z "$NEW_CORE" ] || rm -rf "$DATA/$NEW_CORE"
        for key in "$STAGE"/dbus/*; do
            value=$(cat "$key" && printf '.') || { rc=1; continue; }
            value=${value%.}
            # dbus get appends one record terminator; preserve any newline
            # already present in the original value for an exact rollback.
            case $value in *'
') value=${value%?};; esac
            if [ -n "$value" ]; then dbus set "${key##*/}=$value" || rc=1; else dbus remove "${key##*/}" || rc=1; fi
        done
    fi
    if [ -f "$STAGE/state.present" ]; then
        cp -p "$STAGE/state" "$STATE" || rc=1
    fi
    [ "$rc" = 0 ] || say "自动恢复未全部完成；安装备份保留于 $STAGE" >&2
    return "$rc"
}

# The restored release starts itself through the entry the firmware runs at
# boot, with its own rules and settings. It takes the lifecycle lock itself.
start_restored() {
    [ "$(dbus get tailscale_enable 2>/dev/null)" = 1 ] && [ -f "$KSROOT/init.d/S96tailscale.sh" ] || return 0
    "$VERIFIED_HELPER" timeout 180 "$KSROOT/init.d/S96tailscale.sh" start </dev/null >/dev/null 2>&1 && return 0
    say '已恢复安装前的插件，但服务没有启动成功，请打开插件页面查看' >&2
    return 1
}

cleanup() {
    local rc=$? restored=0
    trap - EXIT HUP INT TERM
    if [ "$COMMITTED" != 1 ] && [ "$STOPPED" = 1 ]; then
        if restore; then restored=1; else rc=1; KEEP_STAGE=1; fi
    fi
    if [ "$LOCKED" = 1 ]; then flock -u 9; exec 9>&-; fi
    [ "$restored" = 0 ] || start_restored || :
    # Exit status 2: the software center then leaves the install flag alone.
    if [ "$COMMITTED" != 1 ] && [ "$rc" != 0 ] && keep_registration; then rc=2; fi
    [ "${KEEP_STAGE:-0}" = 1 ] || rm -rf "$STAGE"
    exit "$rc"
}

remember_registration
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
check_package_paths
platform
verify_helper
check_package
mkdir -p "$STAGE" || fail '无法创建安全暂存目录'
chmod 700 "$STAGE"
# Package files have been checksum-validated before sourcing the library.
. "$PKG/scripts/tailscale_lib.sh"
ts_init || fail '无法初始化插件运行目录'
HELPER=$VERIFIED_HELPER
ts_lock || fail '另一个操作正在运行，请稍后安装'
LOCKED=1
# An unfinished core transaction must be recovered before plugin replacement.
[ ! -e "$DATA/update.txn" ] && [ ! -L "$DATA/update.txn" ] || fail 'recovery_required：上次核心操作尚未恢复。请在插件页面重试核心操作，并查看操作日志后再安装'
# All version probes, snapshots and replacements share the lifecycle lock.
detect_switch
space_preflight
verify_bundled
if [ -n "$SWITCH_FROM" ] || orphan_cores; then remove_cores; fi
prepare_core
prepare_files
STOPPED=1
stop_legacy && ts_stop || fail '无法安全停止现有服务'
if [ -f "$STATE" ]; then cp -p "$STATE" "$STAGE/state" && : >"$STAGE/state.present" || fail '无法备份连接身份'; else : >"$STAGE/state.absent"; fi
TOUCHED=1
mkdir -p "$DATA/cores" "$KSROOT/bin" "$KSROOT/scripts" "$KSROOT/init.d" "$KSROOT/webs" "$KSROOT/res" || fail '无法创建插件目录'
if [ "$OLD_KIND" != current ] && [ ! -e "$DATA/$SELECTED" ]; then
    mv "$STAGE/core" "$DATA/$SELECTED" || fail '无法安装核心'
    NEW_CORE=$SELECTED
fi
while IFS= read -r rel; do
    [ "$rel" = tailscale/current ] && continue
    if [ -e "$STAGE/new/$rel" ] || [ -L "$STAGE/new/$rel" ]; then
        mv -f "$STAGE/new/$rel" "$KSROOT/$rel" || fail '无法替换插件文件'
    else
        rm -f "$KSROOT/$rel" || fail '无法移除旧版文件'
    fi
done <"$STAGE/files"
"$VERIFIED_HELPER" atomic-link "$SELECTED" "$DATA/current" || fail '无法切换核心链接'
for pair in tailscale_enable:0 tailscale_ipv4_enable:1 tailscale_ipv6_enable:1 tailscale_advertise_routes:1 tailscale_accept_routes:1 tailscale_exit_node:0 tailscale_watchdog_enable:1 tailscale_accept_dns:0 tailscale_custom_routes_enable:0 tailscale_accept_routes_lan:1 tailscale_app_connector_periodic:0 tailscale_port:22893 tailscale_proxy_compat:1 tailscale_relay_enable:0 tailscale_relay_port:22913; do
    key=${pair%:*}; value=${pair#*:}
    [ -n "$(dbus get "$key")" ] || dbus set "$key=$value" || fail '无法设置默认参数'
done
HELPER=$KSROOT/bin/tsks-helper
ts_start || fail '服务就绪检查失败'
# Registration follows successful readiness, including disabled fresh installs.
# The software center's "官网 / GitHub" button opens the registered link.
for pair in tailscale_version=3.6.0 version=3.6.0 install=1 "name=$MODULE" title=Tailscale 'description=连接 Tailscale 网络，共享局域网和互联网出口' 'author=ThetaPilla, sadog' link=https://github.com/thetapilla/tailscale-koolshare; do
    case $pair in tailscale_version=*) ;; *) pair=softcenter_module_${MODULE}_$pair;; esac
    dbus set "$pair" || fail '无法注册插件'
done
# The former identity must not remain: the software center would list it as an
# installed marketplace plugin and offer the marketplace version as its update.
for key in version install name title description author link md5; do
    [ -z "$(dbus get "softcenter_module_tailscale_$key")" ] || dbus remove "softcenter_module_tailscale_$key" || fail '无法移除旧的软件中心登记'
done
COMMITTED=1
if [ -n "$SWITCH_FROM" ]; then
    say "已删除 $REMOVED_CORES 个 $(bits "$SWITCH_FROM") 位核心，改用安装包附带的 $(bits "$ARCH") 位核心 ${CORE_VERSION}（${CORE_BUILD}）；启用插件后生效。"
elif [ "$REMOVED_CORES" != 0 ]; then
    say "已删除 $REMOVED_CORES 个没有使用的旧核心。"
fi
if [ "$PLATFORM" = hnd ] && [ "$ARCH" = arm ] && machine_64; then
    say '本机的 Linux 内核是 64 位，也可以改用 _hnd64 安装包，使用 64 位核心。'
fi
say "Tailscale 3.6.0 安装完成（${PLATFORM} / ${ARCH}）；现有配置与连接身份已保留。"
