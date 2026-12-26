#!/bin/sh
# Archive integration with the real installer/library/helper/core. Only the
# software-center and network environment are simulated. Install cases keep
# Tailscale disabled; the optional lifecycle case uses a userspace daemon.
set -eu
umask 077
export LC_ALL=C
version=$1 arch=$2 mode=$3
# Software-center module name of the package under test.
module=tailscaleks
shift 3
base=/tmp/install-smoke
mkdir -p "$base/commands"
# The container's own machine: aarch64 for arm64, armv7l for arm.
real_uname=$(command -v uname)

# Do not inherit the image's extensive PATH. In particular, od, timeout,
# mkfifo and mktemp are unavailable to the installer and installed scripts.
for name in awk cat chmod cp date dirname find flock grep ln ls mkdir mv readlink rm rmdir sed sha256sum sleep tail tr wc which; do
    source=$(command -v "$name")
    ln -s "$source" "$base/commands/$name"
done
cat >"$base/commands/mock" <<'MOCK'
#!/bin/sh
set -eu
case ${0##*/} in
    dbus)
        action=$1; value=${2:-}; key=${value%%=*}
        case $key in ''|*[!a-zA-Z0-9_]*) exit 1;; esac
        case $action in
            get) [ ! -f "$TSKS_SMOKE_CONFIG/$key" ] || cat "$TSKS_SMOKE_CONFIG/$key";;
            set) printf '%s' "${value#*=}" >"$TSKS_SMOKE_CONFIG/$key";;
            remove) rm -f "$TSKS_SMOKE_CONFIG/$key";;
            *) exit 1;;
        esac;;
    nvram)
        [ "$1" = get ] || exit 1
        case $2 in
            productid) printf '%s\n' "$TSKS_SMOKE_MODEL";; odmpid) :;;
            lan_ifname) printf 'br0\n';; lan_ipaddr) printf '192.0.2.1\n';;
            lan_netmask) printf '255.255.255.0\n';; *) exit 1;;
        esac;;
    uname)
        case $1 in
            -r) printf '4.19.183\n';;
            -m) if [ -n "${TSKS_SMOKE_MACHINE:-}" ]; then printf '%s\n' "$TSKS_SMOKE_MACHINE"; else exec "$TSKS_SMOKE_UNAME" -m; fi;;
            *) exit 1;;
        esac;;
    df) printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nfixture 262144 32768 229376 13%% /tmp\n';;
    iptables|ip6tables)
        printf '%s %s\n' "${0##*/}" "$*" >>"${TSKS_SMOKE_CONFIG%/dbus}/firewall.calls"
        # Model a legacy interface which cannot accept the xtables wait flag.
        for arg do
            case $arg in
                -w*|--wait*)
                    printf 'unsupported xtables wait argument\n' >>"${TSKS_SMOKE_CONFIG%/dbus}/firewall.unsupported"
                    exit 2;;
                -h|--help) printf 'iptables v1.4.15\nUsage: iptables -A -C -D -F -N -X\n'; exit 0;;
            esac
        done
        # Rule state and packet forwarding are outside this fixture's scope.
        for arg do case $arg in -D|-C) exit 1;; esac; done;;
    iptables-save|ip6tables-save|cru) :;;
    *) exit 1;;
esac
MOCK
chmod 755 "$base/commands/mock"
for name in dbus nvram uname df iptables ip6tables iptables-save ip6tables-save cru; do
    ln -s mock "$base/commands/$name"
done

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
# tools/smoke_install.py runs each part of a platform's cases in a container of
# its own, named by TSKS_SMOKE_PART; without it every part runs here in turn.
runs() { [ "${TSKS_SMOKE_PART:-all}" = all ] || [ "$TSKS_SMOKE_PART" = "$1" ]; }
snapshot() {
    # Include all installed bytes, modes and link targets, excluding timestamps.
    # Paths come from the generated release, not a user-controlled filesystem.
    (cd "$1" && find . -mindepth 1 -printf '%P\n' | sort | while IFS= read -r path; do
        if [ -L "$path" ]; then
            printf 'link %s %s\n' "$path" "$(readlink "$path")"
        elif [ -d "$path" ]; then
            printf 'dir %s %s\n' "$(stat -c %a "$path")" "$path"
        else
            printf 'file %s %s\n' "$(stat -c %a "$path")" "$(sha256sum "$path")"
        fi
    done)
}
prepare() {
    case_root=$1
    mkdir -p "$case_root/koolshare/configs/tailscale" "$case_root/dbus" "$case_root/proc" "$case_root/run" "$case_root/package"
    printf 'fixture-identity-preserved\n' >"$case_root/koolshare/configs/tailscale/tailscaled.state"
    printf '0' >"$case_root/dbus/tailscale_enable"
    printf '0' >"$case_root/dbus/tailscale_accept_routes"
    printf 'MemAvailable: 131072 kB\n' >"$case_root/proc/meminfo"
    tar -xzf "/archives/${module}_${version}_${2}.tar.gz" -C "$case_root/package"
}
install() {
    case_root=$1
    pkg=$case_root/package/$module
    accepted "$pkg"
    # Match the software-center's textual package guard before invocation.
    ! grep -q 'detect_package\|ks_tar_install' "$pkg/install.sh" || fail 'host package guard rejected installer'
    if ! env PATH="$base/commands" TSKS_ROOT="$case_root/koolshare" \
            TSKS_RUN="$case_root/run" TSKS_WEB="$case_root/web" TSKS_PROC="$case_root/proc" \
            TSKS_SMOKE_CONFIG="$case_root/dbus" TSKS_SMOKE_MODEL="$model" TSKS_SMOKE_UNAME="$real_uname" \
            /bin/sh "$pkg/install.sh" >"$case_root/install.log" 2>&1; then
        if [ "$mode" = missing-od ]; then
            grep -q 'od: not found' "$case_root/install.log" || { cat "$case_root/install.log"; fail 'expected missing-od failure'; }
            [ ! -e "$case_root/koolshare/tailscale/current" ] || fail 'failed install selected a core'
            [ ! -e "$case_root/dbus/tailscale_version" ] || fail 'failed install registered its version'
            [ "$(cat "$case_root/koolshare/configs/tailscale/tailscaled.state")" = fixture-identity-preserved ] || fail 'failed install changed identity'
            printf 'Reproduced missing od: %s / %s\n' "$platform" "$2"
            return 0
        fi
        cat "$case_root/install.log" >&2
        fail "$platform / $2 installation failed"
    fi
    [ "$mode" != missing-od ] || fail 'older archive unexpectedly installed without od'
    ! grep -q 'not found' "$case_root/install.log" || { cat "$case_root/install.log"; fail 'installer swallowed a missing-command error'; }
}
# The software center's check of a package before it runs the installer, as of
# 1.9.67: one word of .valid is its name for the platform. It has no name for
# 64-bit HND models.
accepted() {
    case $platform in hnd64) host=hnd;; *) host=$platform;; esac
    tr -s ' \t,;|' '\n\n\n\n\n' <"$1/.valid" | grep -qxF "$host" || fail "the software center refuses this package for $host"
}
# An installation the installer must refuse: $3 is the exit status, $4 a
# phrase of the message.
refused() {
    case_root=$1
    pkg=$case_root/package/$module
    accepted "$pkg"
    set +e
    env PATH="$base/commands" TSKS_ROOT="$case_root/koolshare" \
        TSKS_RUN="$case_root/run" TSKS_WEB="$case_root/web" TSKS_PROC="$case_root/proc" \
        TSKS_SMOKE_CONFIG="$case_root/dbus" TSKS_SMOKE_MODEL="$model" TSKS_SMOKE_UNAME="$real_uname" \
        TSKS_SMOKE_MACHINE="${machine:-}" /bin/sh "$pkg/install.sh" >"$case_root/install.log" 2>&1
    status=$?
    set -e
    [ "$status" = "$3" ] || { cat "$case_root/install.log" >&2; fail "$2: exit status $status, expected $3"; }
    grep -q "$4" "$case_root/install.log" || { cat "$case_root/install.log" >&2; fail "$2: refusal message"; }
    ! grep -q 'not found' "$case_root/install.log" || { cat "$case_root/install.log" >&2; fail "$2: missing command"; }
}
validate() {
    case_root=$1
    ks=$case_root/koolshare
    core=$ks/tailscale/current
    expected=$case_root/package/$module/payload/$arch
    [ "$(cat "$case_root/dbus/tailscale_version")" = "$version" ] || fail 'plugin version registration'
    [ "$(cat "$case_root/dbus/softcenter_module_${module}_install")" = 1 ] || fail 'software-center registration'
    [ "$(cat "$case_root/dbus/tailscale_enable")" = 0 ] || fail 'disabled setting changed'
    [ "$(cat "$case_root/dbus/tailscale_accept_routes")" = 0 ] || fail 'preference changed'
    [ "$(cat "$ks/configs/tailscale/tailscaled.state")" = fixture-identity-preserved ] || fail 'identity changed'
    [ "$(stat -c %a "$ks/configs/tailscale/tailscaled.state")" = 600 ] || fail 'identity mode'
    [ "$(stat -c %a "$ks/configs/tailscale")" = 700 ] || fail 'identity directory mode'
    [ "$(stat -c %a "$ks/bin/tsks-helper")" = 755 ] || fail 'helper mode'
    [ "$(stat -c %a "$core/tailscale.combined")" = 755 ] || fail 'core mode'
    for file in "$ks"/scripts/* "$ks"/init.d/*; do
        [ "$(stat -c %a "$file")" = 755 ] || fail 'script mode'
    done
    for file in "$ks"/webs/* "$ks"/res/*; do
        [ "$(stat -c %a "$file")" = 644 ] || fail 'web resource mode'
    done
    [ "$(readlink "$ks/bin/tailscale")" = ../tailscale/current/tailscale ] || fail 'CLI link'
    [ "$(readlink "$ks/bin/tailscaled")" = ../tailscale/current/tailscaled ] || fail 'daemon link'
    [ "$(readlink "$core/tailscale")" = tailscale.combined ] || fail 'combined CLI entry'
    [ "$(readlink "$core/tailscaled")" = tailscale.combined ] || fail 'combined daemon entry'
    cmp "$core/tailscale.combined" "$expected/tailscale.combined" || fail 'selected core bytes'
    cmp "$ks/bin/tsks-helper" "$expected/tsks-helper" || fail 'selected helper bytes'
    [ "$("$ks/bin/tsks-helper" json-get "$core/descriptor.json" arch)" = "$arch" ] || fail 'installed architecture'
    [ "$("$ks/bin/tsks-helper" version "$core/tailscale.combined")" = "$("$ks/bin/tsks-helper" json-get "$core/descriptor.json" version)" ] || fail 'actual core version'
    [ "$(find "$ks/tailscale/cores" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 1 ] || fail 'extra core retained'
    [ ! -e "$ks/payload" ] || fail 'unselected archive payload installed'
    [ -z "$(find "$ks" -name '.tailscale-install.*' -print)" ] || fail 'installation stage remains'
    [ ! -e "$case_root/run/tailscaled.pid" ] || fail 'disabled install started daemon'
    [ ! -e "$case_root/run/tailscaled.sock" ] || fail 'disabled install opened LocalAPI'
    [ ! -e "$case_root/firewall.unsupported" ] || fail 'unsupported firewall option invoked'
}

lifecycle() {
    case_root=$1
    ks=$case_root/koolshare
    # Previous identity checks used a sentinel. This separate lifecycle case
    # starts with an empty state store and has no access to a real tailnet.
    rm "$ks/configs/tailscale/tailscaled.state"
    printf '1' >"$case_root/dbus/tailscale_enable"
    printf '0' >"$case_root/dbus/tailscale_advertise_routes"
    # The sole executable substitution adds a userspace TUN argument; the
    # actual core, settings CLI, helper and installed library run unchanged.
    rm "$ks/tailscale/current/tailscaled"
    cat >"$ks/tailscale/current/tailscaled" <<'DAEMON'
#!/bin/sh
exec "$TSKS_SMOKE_COMBINED" --tun=userspace-networking "$@"
DAEMON
    chmod 755 "$ks/tailscale/current/tailscaled"
    cat >"$case_root/lifecycle.sh" <<'LIFECYCLE'
#!/bin/sh
set -eu
. "$TSKS_ROOT/scripts/tailscale_lib.sh"
ts_init
ts_lan
[ "$LAN_CIDR" = 192.0.2.0/24 ]
ts_lock
trap 'ts_stop >/dev/null 2>&1 || :; ts_unlock' EXIT HUP INT TERM
ts_job_begin 12345
ts_job_write running starting 'Starting lifecycle fixture'
ts_job_log 'Testing FIFO logging and LocalAPI'
ts_start
ts_pid_alive
[ -p "$RUN/daemon.pipe" ]
[ "$(ts_get "$RUN/start-status.json" ok)" = true ]
case $(ts_get "$RUN/start-status.json" backend_state) in NeedsLogin|Starting) ;; *) exit 1;; esac
[ -s "$RUN/daemon.log" ]
# The daemon runs without log uploads, and its memory and the device list are
# read from the real processes and LocalAPI.
tr '\000' '\n' <"/proc/$(cat "$RUN/tailscaled.pid")/environ" | grep -qx 'TS_NO_LOGS_NO_SUPPORT=true'
memory=$(ts_memory_kb)
[ "$memory" -gt 20000 ] && [ "$memory" -lt 200000 ]
ts_status_json >"$RUN/page-status.json"
[ "$(ts_get "$RUN/page-status.json" lan)" = 192.0.2.0/24 ]
[ "$(ts_get "$RUN/page-status.json" memory_kb)" -gt 20000 ]
/bin/sh "$TSKS_ROOT/scripts/tailscale_peers" >"$RUN/peers.json"
[ "$(ts_get "$RUN/peers.json" schema)" = 1 ]
[ "$(ts_get "$RUN/peers.json" peers)" = '[]' ]
[ "$(ts_get "$RUN/peers.json" backend_state)" = "$(ts_get "$RUN/start-status.json" backend_state)" ]
# A user-requested disconnect persists through an automatic process recovery.
ts_cli down
ts_status_file "$RUN/disconnected.json"
[ "$(ts_get "$RUN/disconnected.json" want_running)" = false ]
ts_restart automatic
ts_pid_alive
[ "$(ts_get "$RUN/start-status.json" want_running)" = false ]
ts_job_write success finished 'Lifecycle fixture passed'
[ "$(ts_get "$WEB/tailscale3_12345.json" state)" = success ]
ts_stop
! ts_pid_alive
[ ! -e "$RUN/daemon.pipe" ]
[ ! -e "$RUN/tailscaled.pid" ]
ts_unlock
trap - EXIT HUP INT TERM
LIFECYCLE
    if ! env PATH="$base/commands" TSKS_ROOT="$ks" TSKS_RUN="$case_root/run" TSKS_WEB="$case_root/web" \
            TSKS_PROC=/proc TSKS_SMOKE_CONFIG="$case_root/dbus" TSKS_SMOKE_MODEL="$model" TSKS_SMOKE_UNAME="$real_uname" \
            TSKS_SMOKE_COMBINED="$ks/tailscale/current/tailscale.combined" \
            /bin/sh "$case_root/lifecycle.sh" >"$case_root/lifecycle.log" 2>&1; then
        cat "$case_root/lifecycle.log" "$case_root/run/events.log" >&2
        fail 'enabled lifecycle fixture failed'
    fi
    [ ! -e "$case_root/firewall.unsupported" ] || fail 'lifecycle invoked unsupported firewall option'
    ! grep -q 'not found' "$case_root/lifecycle.log" || fail 'lifecycle swallowed a missing-command error'
    [ "$(stat -c %a "$case_root/web/tailscale3_12345.json")" = 644 ] || fail 'public job permissions'
    [ "$(stat -c %a "$case_root/run/daemon.log")" = 600 ] || fail 'private log permissions'
    [ "$(stat -c %a "$ks/configs/tailscale/tailscaled.state")" = 600 ] || fail 'new state permissions'
    printf 'PASS %s: userspace daemon, LocalAPI/settings, FIFO logger, public jobs, legacy firewall argv and preserved disconnect on automatic restart\n' "$arch"
}

# An installed 32-bit core as the _hnd package leaves it. Switching reads only
# its descriptor, so it need not run in this container.
old_core() {
    case_root=$1
    mkdir -p "$case_root/old"
    tar -xzf "/archives/${module}_${version}_universal.tar.gz" -C "$case_root/old" "$module/payload/arm"
    from=$case_root/old/$module/payload/arm
    helper=$case_root/package/$module/payload/$arch/tsks-helper
    name=$("$helper" json-get "$from/descriptor.json" version)-$("$helper" json-get "$from/descriptor.json" build)-arm
    mkdir -p "$case_root/koolshare/tailscale/cores/$name"
    cp -p "$from/tailscale.combined" "$from/descriptor.json" "$case_root/koolshare/tailscale/cores/$name/"
    ln -s tailscale.combined "$case_root/koolshare/tailscale/cores/$name/tailscale"
    ln -s tailscale.combined "$case_root/koolshare/tailscale/cores/$name/tailscaled"
    ln -s "cores/$name" "$case_root/koolshare/tailscale/current"
    ln -s "cores/$name" "$case_root/koolshare/tailscale/previous"
    printf '{}\n' >"$case_root/koolshare/tailscale/available.json"
    printf '{}\n' >"$case_root/koolshare/tailscale/available.signed.json"
    OLD_NAME=$name
}

# The 64-bit HND package: install and reinstall; the universal package keeps
# the installed 64-bit core; switching from a 32-bit core, refused while the
# plugin is enabled.
hnd64_cases() {
    root=$base/hnd64
    runs packages || return 0
    case_root=$root/hnd64
    prepare "$case_root" hnd64
    install "$case_root" hnd64
    validate "$case_root"
    snapshot "$case_root/koolshare" >"$case_root/installed.tree"
    snapshot "$case_root/dbus" >"$case_root/installed.config"
    install "$case_root" "hnd64 (reinstall)"
    validate "$case_root"
    snapshot "$case_root/koolshare" >"$case_root/reinstalled.tree"
    cmp "$case_root/installed.tree" "$case_root/reinstalled.tree" || fail 'hnd64 reinstall changed installed files'

    case_root=$root/universal
    cp -a "$root/hnd64" "$case_root"
    rm -rf "$case_root/package" && mkdir "$case_root/package"
    tar -xzf "/archives/${module}_${version}_universal.tar.gz" -C "$case_root/package"
    install "$case_root" 'universal over hnd64'
    validate "$case_root"
    snapshot "$case_root/koolshare" >"$case_root/installed.tree"
    snapshot "$case_root/dbus" >"$case_root/installed.config"
    cmp "$root/hnd64/installed.tree" "$case_root/installed.tree" || fail 'universal package changed the 64-bit installation'
    cmp "$root/hnd64/installed.config" "$case_root/installed.config" || fail 'universal package changed the 64-bit configuration'
    printf 'PASS hnd64 (arm64): install, reinstall, universal keeps 64-bit\n'
}
hnd64_switch() {
    root=$base/hnd64
    case_root=$root/switch
    prepare "$case_root" hnd64
    old_core "$case_root"
    # An installed plugin, whose version registration the software center has
    # already deleted; enabled, so switching is refused.
    printf '1' >"$case_root/dbus/softcenter_module_${module}_install"
    printf '3.6.0' >"$case_root/dbus/tailscale_version"
    printf '1' >"$case_root/dbus/tailscale_enable"
    refused "$case_root" 'hnd64 over an enabled 32-bit core' 2 '取消勾选「启用 Tailscale」'
    [ "$(readlink "$case_root/koolshare/tailscale/current")" = "cores/$OLD_NAME" ] || fail 'refused switch changed the core'
    [ -f "$case_root/koolshare/tailscale/cores/$OLD_NAME/tailscale.combined" ] || fail 'refused switch deleted a core'
    [ "$(cat "$case_root/dbus/softcenter_module_${module}_version")" = 3.6.0 ] || fail 'refused switch lost the registration'
    printf '0' >"$case_root/dbus/tailscale_enable"
    install "$case_root" 'hnd64 over a stopped 32-bit core'
    validate "$case_root"
    for name in previous available.json available.signed.json; do
        [ ! -e "$case_root/koolshare/tailscale/$name" ] && [ ! -L "$case_root/koolshare/tailscale/$name" ] || fail "switch kept $name"
    done
    grep -q '已删除 1 个 32 位核心' "$case_root/install.log" || { cat "$case_root/install.log"; fail 'switch report'; }
    printf 'PASS hnd64 (arm64): switch from 32-bit refused while enabled, switch when stopped\n'
}
# The marketplace plugin is installed: refused before any packaged program
# runs, leaving its files and settings as they are.
marketplace_case() {
    case_root=$base/marketplace-$1
    prepare "$case_root" "$1"
    mkdir -p "$case_root/koolshare/bin" "$case_root/koolshare/scripts" "$case_root/koolshare/webs"
    printf 'marketplace core\n' >"$case_root/koolshare/bin/tailscale.combined"
    printf 'marketplace script\n' >"$case_root/koolshare/scripts/tailscale_config"
    printf 'marketplace page\n' >"$case_root/koolshare/webs/Module_tailscale.asp"
    printf '2.0.21' >"$case_root/dbus/tailscale_version"
    printf '1' >"$case_root/dbus/tailscale_custom_routes"
    printf '1' >"$case_root/dbus/softcenter_module_tailscale_install"
    snapshot "$case_root/koolshare" >"$case_root/before.tree"
    snapshot "$case_root/dbus" >"$case_root/before.config"
    refused "$case_root" "$1 over the marketplace plugin" 1 '再到软件中心卸载'
    snapshot "$case_root/koolshare" >"$case_root/after.tree"
    snapshot "$case_root/dbus" >"$case_root/after.config"
    cmp "$case_root/before.tree" "$case_root/after.tree" || fail 'refused install changed files'
    cmp "$case_root/before.config" "$case_root/after.config" || fail 'refused install changed settings'
    rm -rf "$case_root"
    printf 'PASS %s: refused over the marketplace plugin, nothing changed\n' "$1"
}
# The lifecycle needs an installed package; a container running only the
# lifecycle installs it first.
lifecycle_on() {
    if [ ! -d "$1" ]; then
        prepare "$1" "$2"
        install "$1" "$2"
        validate "$1"
    fi
    lifecycle "$1"
}

for platform do
    case $platform in
        hnd) model=RT-AX88U;; hnd64) model=RT-AX86U_PRO;; qca) model=RT-AX89X;; ipq32) model=ZenWiFi_BD4;;
        ipq64) model=TUF_6500;; mtk) model=TX-AX6000;; *) fail 'unknown platform';;
    esac
    if [ "$platform" = hnd64 ]; then
        [ "$mode" != missing-od ] || continue
        hnd64_cases
        if runs switch; then hnd64_switch; fi
        if runs refused; then marketplace_case hnd64; fi
        if [ "${TSKS_SMOKE_LIFECYCLE:-0}" = 1 ] && runs lifecycle; then
            lifecycle_on "$base/hnd64/hnd64" hnd64
            TSKS_SMOKE_LIFECYCLE=0
        fi
        rm -rf "$base/hnd64"
        continue
    fi
    if runs packages; then
        for package in universal "$platform"; do
            case_root=$base/$platform/$package
            prepare "$case_root" "$package"
            install "$case_root" "$package"
            [ "$mode" != missing-od ] || continue
            validate "$case_root"
            snapshot "$case_root/koolshare" >"$case_root/installed.tree"
            snapshot "$case_root/dbus" >"$case_root/installed.config"
            # Exercise preservation of an installed core and identity on reinstallation.
            install "$case_root" "$package (reinstall)"
            validate "$case_root"
            snapshot "$case_root/koolshare" >"$case_root/reinstalled.tree"
            snapshot "$case_root/dbus" >"$case_root/reinstalled.config"
            cmp "$case_root/installed.tree" "$case_root/reinstalled.tree" || fail 'reinstall changed installed files'
            cmp "$case_root/installed.config" "$case_root/reinstalled.config" || fail 'reinstall changed configuration'
        done
        if [ "$mode" != missing-od ]; then
            cmp "$base/$platform/universal/installed.tree" "$base/$platform/$platform/installed.tree" || fail 'universal and standalone installations differ'
            cmp "$base/$platform/universal/installed.config" "$base/$platform/$platform/installed.config" || fail 'universal and standalone configurations differ'
            printf 'PASS %s (%s): actual payload install, reinstall, identity, modes and universal/standalone equivalence\n' "$platform" "$arch"
        fi
    fi
    if [ "$mode" != missing-od ]; then
        if runs refused; then marketplace_case "$platform"; fi
        if [ "$platform" = hnd ] && [ -f "/archives/${module}_${version}_hnd64.tar.gz" ] && runs refused; then
            # Refused before any packaged program runs on a 32-bit kernel.
            # A host that runs 32-bit programs natively may still report
            # aarch64 here; the kernel under test is the one uname reports.
            case_root=$base/hnd/hnd64
            prepare "$case_root" hnd64
            machine=armv7l
            refused "$case_root" 'hnd64 on a 32-bit kernel' 1 '本机的 Linux 内核是 32 位'
            machine=
            [ ! -e "$case_root/koolshare/tailscale" ] || fail 'refused install created plugin data'
            printf 'PASS hnd64 refused on a 32-bit kernel (%s)\n' "$arch"
        fi
        if [ "${TSKS_SMOKE_LIFECYCLE:-0}" = 1 ] && runs lifecycle; then
            lifecycle_on "$base/$platform/universal" universal
            # One actual lifecycle run for each CPU architecture is enough;
            # platform mapping is covered separately for every package pair.
            TSKS_SMOKE_LIFECYCLE=0
        fi
    fi
    rm -rf "$base/$platform"
done
