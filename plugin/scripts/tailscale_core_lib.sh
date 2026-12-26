#!/bin/sh
# Core transactions. Caller sources tailscale_lib.sh, initializes and holds fd9.
ts_core_target() {
    local target name
    target=$(readlink "$1") || return 1
    case $target in cores/*) ;; *) return 1;; esac
    name=${target#cores/}
    case $name in ''|.*|*[!A-Za-z0-9._-]*) return 1;; esac
    [ -d "$DATA/$target" ] || return 1
    printf '%s\n' "$target"
}
# Checks the core in DIR. With "current" it is the one in use, which no download
# repairs.
ts_core_valid() {
    local dir=$1 which=核心 advice=请重新下载核心后重试 expected= described= actual version name
    [ "${2:-}" != current ] || which=当前核心 advice='请先卸载再重新安装插件；设备身份和设置都会保留'
    # The names it is started by are links to its one program. One that is
    # missing, or leads elsewhere, is put back.
    for name in tailscale tailscaled; do
        [ -L "$dir/$name" ] || [ ! -e "$dir/$name" ] || continue
        [ "$(readlink "$dir/$name")" = tailscale.combined ] ||
            { rm -f "$dir/$name" && ln -s tailscale.combined "$dir/$name"; } 2>/dev/null || :
    done
    [ -f "$dir/descriptor.json" ] && [ -x "$dir/tailscale.combined" ] &&
        [ -f "$dir/tailscale" ] && [ -x "$dir/tailscale" ] && [ -f "$dir/tailscaled" ] && [ -x "$dir/tailscaled" ] &&
        ts_vars @"$dir/descriptor.json" expected=binary_sha256 described=version && [ "${#expected}" = 64 ] || {
        ts_fail "${which}文件不完整，${advice}"; return 1;
    }
    actual=$("$HELPER" sha256 "$dir/tailscale.combined") || {
        ts_fail "无法读取${which}文件的校验值，请检查核心文件和存储状态"; return 1;
    }
    [ "$actual" = "$expected" ] || {
        ts_fail "${which}文件校验失败，已停止切换；${advice}"; return 1;
    }
    version=$("$HELPER" version "$dir/tailscale.combined") && [ "$version" = "$described" ] || {
        ts_fail "${which}无法运行，或版本与发布信息不符"; return 1;
    }
}
# True when the core VERSION BUILD is older than the core VERSION2 BUILD2. A
# build without a number, such as "legacy", comes before r1.
ts_core_older() {
    local IFS=. build="${2#r}" build2="${4#r}"
    case $build in ''|*[!0-9]*) build=0;; esac
    case $build2 in ''|*[!0-9]*) build2=0;; esac
    case $1$3 in *[!0-9.]*) return 1;; esac
    set -- $1 $build $3 $build2
    [ "$#" = 8 ] || return 1
    [ "$1" = "$5" ] || { [ "$1" -lt "$5" ]; return; }
    [ "$2" = "$6" ] || { [ "$2" -lt "$6" ]; return; }
    [ "$3" = "$7" ] || { [ "$3" -lt "$7" ]; return; }
    [ "$4" -lt "$8" ]
}
# True when the core the link A names is older than the one B names. A and B are
# "current" and "previous". False as well when that cannot be told.
ts_core_link_older() {
    local version= build= version2= build2=
    ts_core_target "$DATA/$1" >/dev/null && ts_core_target "$DATA/$2" >/dev/null &&
        ts_vars @"$DATA/$1/descriptor.json" version=version build=build \
            @"$DATA/$2/descriptor.json" version2=version build2=build &&
        ts_core_older "$version" "$build" "$version2" "$build2"
}
# True when a core other than TARGET still occupies storage.
ts_core_stale() {
    local dir
    for dir in "$DATA"/cores/* "$DATA"/cores/.[!.]*; do
        [ -e "$dir" ] || [ -L "$dir" ] || continue
        [ "cores/${dir##*/}" = "$1" ] || return 0
    done
    return 1
}
# Deletes installed cores. "unreachable" keeps the active core and the rollback
# target; "all" keeps only the active core and gives up rollback, so it first
# confirms that the remaining core is intact. Sets CORE_PRUNED to the count.
ts_core_prune() {
    local mode=$1 current previous= dir
    CORE_PRUNED=0
    [ "$TS_LOCKED" = 1 ] || return 1
    # A pending transaction still needs both of its cores to recover.
    [ ! -e "$DATA/update.txn" ] && [ ! -L "$DATA/update.txn" ] || return 1
    [ -d "$DATA/cores" ] && [ ! -L "$DATA/cores" ] || return 1
    current=$(ts_core_target "$DATA/current") || return 1
    case $mode in
        unreachable) previous=$(ts_core_target "$DATA/previous") || previous=;;
        all)
            ts_core_valid "$DATA/$current" current || { ts_fail '当前核心未通过校验，已保留旧核心'; return 1; }
            rm -f "$DATA/previous" || return 1;;
        *) return 1;;
    esac
    for dir in "$DATA"/cores/* "$DATA"/cores/.[!.]*; do
        [ -e "$dir" ] || [ -L "$dir" ] || continue
        case cores/${dir##*/} in "$current"|"$previous") continue;; esac
        # rm removes a link itself; it never follows one out of the core store.
        rm -rf "$dir" || return 1
        CORE_PRUNED=$((CORE_PRUNED + 1))
    done
    sync
}
# Records PHASE. What the record says, and the identity backup it speaks of, are
# on the disk before it takes its name: a power loss leaves the last record or
# this one, never an empty one. Once it has its name it counts, whatever a
# later flush reports.
ts_core_journal() {
    printf '{"phase":"%s","old":"%s","new":"%s","had_state":"%s","enabled":"%s"}\n' \
        "$1" "$CORE_OLD" "$CORE_NEW" "$CORE_HAD_STATE" "$CORE_ENABLED" >"$DATA/.update.txn.$$" &&
        chmod 600 "$DATA/.update.txn.$$" || return 1
    sync
    mv -f "$DATA/.update.txn.$$" "$DATA/update.txn" || return 1
    sync
    return 0
}
ts_core_read_journal() {
    # A missing field stays empty, which the checks below reject.
    local old= new= had= enabled= phase= item
    ts_vars @"$DATA/update.txn" old=old new=new had=had_state enabled=enabled phase=phase || return 1
    CORE_OLD=$old CORE_NEW=$new CORE_HAD_STATE=$had CORE_ENABLED=$enabled CORE_PHASE=$phase
    for item in "$CORE_OLD" "$CORE_NEW"; do
        case $item in cores/*) ;; *) return 1;; esac
        item=${item#cores/}; case $item in ''|.*|*[!A-Za-z0-9._-]*) return 1;; esac
    done
    case $CORE_HAD_STATE:$CORE_ENABLED in 0:0|0:1|1:0|1:1) ;; *) return 1;; esac
    case $CORE_PHASE in prepared|backed_up|switched|committed) ;; *) return 1;; esac
}
# Ends a transaction. The record goes first: while it exists it needs the
# identity backup. A backup that stays is of no use and no harm.
ts_core_forget() {
    rm -f "$DATA/update.txn" || return 1
    rm -f "$DATA/update.state" || :
    sync
    return 0
}
# Sets CORE_HAD_STATE to 1 when the saved state holds a login. A login adds a
# profile to it and a logout removes that, while the file itself stays: only a
# login is an identity to keep.
ts_core_login() {
    CORE_HAD_STATE=0
    [ -s "$STATE" ] || return 0
    grep -q '"profile-' "$STATE"
    case $? in 0) CORE_HAD_STATE=1;; 1) ;; *) ts_fail '无法读取连接身份，未切换核心'; return 1;; esac
}
# Puts back the core and the identity from before an interrupted or failed
# switch, and finishes one that was committed. Sets CORE_STARTED to 0 when the
# service did not start with them, and CORE_START_REASON to why.
ts_core_recover() {
    CORE_STARTED=1 CORE_START_REASON=
    [ -e "$DATA/update.txn" ] || [ -L "$DATA/update.txn" ] || return 0
    [ "$TS_LOCKED" = 1 ] || return 1
    [ ! -L "$DATA/update.txn" ] && [ -f "$DATA/update.txn" ] && ts_core_read_journal || {
        ts_fail '核心恢复记录无效，请保留记录并检查诊断摘要'; return 1;
    }
    if [ "$CORE_PHASE" = committed ]; then
        "$HELPER" atomic-link "$CORE_OLD" "$DATA/previous" && ts_core_forget || return 1
        ts_core_settle
        return
    fi
    ts_core_valid "$DATA/$CORE_OLD" || return 1
    # The minute task stays, as in a restart: it tries again when the service
    # does not start.
    local TS_RESTARTING=$CORE_ENABLED reason
    ts_stop || return 1
    "$HELPER" atomic-link "$CORE_OLD" "$DATA/current" || { ts_fail '恢复上一核心时写入失败，请检查存储空间'; return 1; }
    if [ "$CORE_PHASE" = backed_up ] || [ "$CORE_PHASE" = switched ]; then
        # Without a login before the switch there is none to put back, and one
        # made meanwhile stays. A backup that does not end like the core's
        # file, with a brace, is not all of it.
        if [ "$CORE_HAD_STATE" = 1 ]; then
            case $(tail -c 2 "$DATA/update.state" 2>/dev/null) in *'}') ;; *)
                ts_fail '找不到切换核心前保存的连接身份，无法自动恢复'; return 1;;
            esac
            rm -f "$STATE.recovery" && cp -p "$DATA/update.state" "$STATE.recovery" && chmod 600 "$STATE.recovery" && sync &&
                mv -f "$STATE.recovery" "$STATE" || { ts_fail '恢复连接身份时写入失败，请检查存储空间'; return 1; }
        fi
    fi
    sync
    # Core and identity are back, so the record has done its work. It goes
    # before the start: automatic recovery waits while it exists, and settings
    # that keep the service from starting could not be corrected.
    ts_core_forget || { ts_fail '无法删除核心恢复记录，请检查存储空间'; return 1; }
    ts_job_log '已恢复中断操作前的核心'
    [ "$CORE_ENABLED" = 1 ] || return 0
    # Not why the operation itself failed, if it did.
    reason=${TS_REASON:-} TS_REASON=
    ts_start || CORE_STARTED=0 CORE_START_REASON=${TS_REASON:-请查看诊断摘要}
    TS_REASON=$reason
}
# The helper tries GitHub first and its mirror second. Neither is trusted:
# callers verify the signature and hashes of whatever was downloaded. When both
# fail, its first line of output says why.
ts_core_fetch() {
    local origin
    origin=$("$HELPER" fetch "$1" "$2" "$3" 2>&1) || {
        origin=${origin%%"
"*}
        ts_fail "下载失败${origin:+：${origin}}。请检查网络后重试"
        return 1
    }
    [ "$origin" != mirror ] || ts_job_log '无法从 GitHub 下载，已改从镜像下载；内容仍按签名和哈希校验'
}
ts_core_check() {
    local tmp=$RUN/feed-${TS_JOB:-$$} rc=0
    # What an interrupted operation downloaded would stay in memory. The helper
    # writes to .download-* and renames that when it is complete.
    rm -rf "$RUN"/feed-* "$RUN"/core-[0-9]* "$RUN"/.download-*
    ts_core_check_feed "$tmp" || rc=1
    rm -f "$tmp.json" "$tmp.descriptor"
    return "$rc"
}
# Downloads the feed to TMP.json and saves what it offers.
ts_core_check_feed() {
    local tmp=$1 arch= current version= comparison installed_build=legacy offered_build=
    ts_vars @"$DATA/current/descriptor.json" arch=arch installed_build=build || :
    case $arch in arm|arm64) ;; *) ts_fail '无法读取当前核心的信息，请先卸载再重新安装插件；设备身份和设置都会保留'; return 1;; esac
    ts_job_write running checking '正在检查核心更新'
    ts_core_fetch 'https://github.com/thetapilla/tailscale-koolshare/releases/download/core-stable/manifest.json' "$tmp.json" 65536 || return 1
    "$HELPER" verify "$tmp.json" "$DATA/release.pub" "$arch" >"$tmp.descriptor" || {
        ts_fail '核心的发布信息没有通过签名校验，已停止'; return 1;
    }
    current=$("$HELPER" version "$DATA/current/tailscale.combined") || { ts_fail '当前核心无法运行，请先卸载再重新安装插件；设备身份和设置都会保留'; return 1; }
    ts_vars @"$tmp.descriptor" version=version offered_build=build || return 1
    [ -n "$version" ] || return 1
    comparison=$("$HELPER" compare "$version" "$current") || return 1
    [ "$comparison" != -1 ] || { ts_fail '更新源版本低于当前版本，已停止更新检查；如需回退，请使用“回退上一核心”'; return 1; }
    if [ "$comparison" = 0 ]; then
        [ -n "$offered_build" ] || return 1
        case $installed_build in r[1-9]*)
            installed_build=${installed_build#r}; offered_build=${offered_build#r}
            case $installed_build:$offered_build in *[!0-9:]*) return 1;; esac
            [ "$offered_build" -ge "$installed_build" ] || { ts_fail '更新源构建版本早于当前版本，已停止更新检查'; return 1; }
            ;;
        esac
    fi
    # Verified metadata only; never accept descriptor fields from HTTP params.
    cp "$tmp.descriptor" "$DATA/.available.$$" && chmod 600 "$DATA/.available.$$" && mv -f "$DATA/.available.$$" "$DATA/available.json" ||
        { ts_fail '无法保存核心的发布信息，请检查存储空间'; return 1; }
    mv -f "$tmp.json" "$DATA/available.signed.json"
    ts_job_log "核心 $version 的发布信息已通过签名校验"
}
# Sets the caller's "available" to the free KiB of the core store.
ts_core_free() {
    available=$(df -Pk "$DATA" 2>/dev/null | awk 'END {print $4}')
    case $available in ''|*[!0-9]*) ts_fail '无法读取可用存储空间，已停止更新；请稍后重试'; return 1;; esac
}
ts_core_space() {
    local required available mode mem
    required=$1
    case $required in ''|*[!0-9]*) return 1;; esac
    [ "$required" -le 12582912 ] || return 1
    mem=$(awk '/^MemAvailable:/ {print $2; exit}' "$TSKS_PROC/meminfo")
    [ -n "$mem" ] || mem=$(awk '/^MemFree:/ {print $2; exit}' "$TSKS_PROC/meminfo")
    [ "${mem:-0}" -ge 65536 ] || { ts_fail '可用内存不足：核心更新至少需要 64 MiB，请释放内存后重试'; return 1; }
    # An unknown amount is not none: the old core would be deleted for it.
    ts_core_free || return 1
    required=$(( (required + 1023) / 1024 + 8192 ))
    # Reclaim cores no pointer can reach before giving up the rollback target.
    for mode in unreachable all; do
        [ "$available" -lt "$required" ] || break
        ts_core_prune "$mode" || return 1
        [ "$CORE_PRUNED" = 0 ] || {
            [ "$mode" != all ] || ts_job_log '存储空间不足，已删除上一核心以腾出空间；本次更新完成前无法回退'
            ts_core_free || return 1
        }
    done
    [ "$available" -ge "$required" ] || { ts_fail '可用存储不足：核心更新需保留 8 MiB 余量，请释放存储空间后重试'; return 1; }
}
ts_core_health() {
    local old_state=$1 old_id=$2 expected= actual actual_long source_commit= stamp new_state new_id have_key reason tries=0
    ts_vars @"$DATA/$CORE_NEW/descriptor.json" expected=version source_commit=source_commit || return 1
    [ -n "$expected" ] || return 1
    # Startup already waits for LocalAPI. Allow a few additional samples for a
    # transient socket failure or a node identity still loading from state.
    while [ "$tries" -lt 5 ]; do
        reason=api
        actual= new_state= new_id= have_key=
        unset actual_long
        if ts_status_vars "$RUN/core-health.json" ok actual=version actual_long=version_long new_state=backend_state \
                new_id=node_id have_key=have_node_key; then
            [ -n "${actual_long+set}" ] || actual_long=$actual
            if [ "$actual" != "$expected" ]; then
                ts_fail "核心自检失败：版本不匹配（预期 ${expected}，实际 ${actual_long}）"
                return 1
            fi
            # The helper normalizes only tagged release stamps. When available,
            # retain their source identity check as well as the release number.
            # Imported legacy cores may have no recorded source commit.
            case $actual_long in "$actual"-t*)
                stamp=${actual_long#"$actual"-t}; stamp=${stamp%%-*}
                if [ "${#stamp}" = 9 ] && [ -n "$source_commit" ] && [ "$source_commit" != null ]; then
                    case $source_commit in "$stamp"*) ;; *)
                        ts_fail '核心自检失败：运行核心的源码版本与发布记录不符'
                        return 1;;
                    esac
                fi;;
            esac
            if [ "$new_state" = NoState ] && ! ts_waiting_for_control "$RUN/core-health.json"; then
                ts_fail '核心自检失败：无法确认状态存储和连接意图'
                return 1
            fi
            if [ "$old_state" = Running ]; then
                case $new_state in NeedsLogin|NeedsMachineAuth)
                    ts_fail '核心自检失败：已授权设备需要重新登录或批准'
                    return 1;;
                esac
            fi
            if [ -n "$old_id" ] && [ "$old_id" != null ]; then
                if [ "$have_key" = false ]; then
                    ts_fail '核心自检失败：原有设备密钥不可用'
                    return 1
                fi
                if [ -z "$new_id" ] || [ "$new_id" = null ]; then
                    reason=identity
                elif [ "$new_id" != "$old_id" ]; then
                    ts_fail '核心自检失败：设备身份发生变化'
                    return 1
                else
                    return 0
                fi
            elif [ "$CORE_HAD_STATE" = 1 ] && [ "$have_key" != true ]; then
                # The replaced core did not tell who it was, but its saved
                # state was logged in. A core without a key omits the field.
                reason=identity
            else
                return 0
            fi
        fi
        tries=$((tries + 1))
        [ "$tries" -ge 5 ] || sleep 1
    done
    case $reason in identity)
        # Self.ID comes from the control map, which may not have arrived while
        # offline. A retained node key and a healthy local lifecycle are enough
        # to commit; network reconnection must not turn into a downgrade loop.
        case $new_state:$have_key in Starting:true|Running:true)
            ts_job_log '本机核心检查通过，等待控制面同步设备信息'
            return 0;;
            NoState:true)
                if ts_waiting_for_control "$RUN/core-health.json"; then
                    ts_job_log '本机核心检查通过，等待控制面同步设备信息'
                    return 0
                fi;;
        esac
        ts_fail '核心自检失败：未能确认原有设备身份';;
        *) ts_fail '核心自检失败：本机服务接口持续不可用';;
    esac
    return 1
}
# Undoes a switch whose check failed or whose result cannot be saved, and ends
# the task. Fails with 2 when the old core is back.
ts_core_undo() {
    ts_core_recover || { ts_fail '自动恢复上一核心未完成，已保留恢复记录；请查看诊断摘要'; return 1; }
    local reason=${TS_REASON:-核心切换后的检查未通过}
    [ "$CORE_STARTED" = 1 ] || reason="${reason}；恢复后服务也没有启动成功，请查看诊断摘要"
    ts_job_write rolled_back rollback "$reason"
    return 2
}
ts_core_switch() {
    local old_state old_id identity_ok unsaved='无法写入核心切换记录，请检查存储空间'
    CORE_NEW=$1
    CORE_OLD=$(ts_core_target "$DATA/current") || return 1
    [ "$CORE_NEW" != "$CORE_OLD" ] || return 0
    ts_core_valid "$DATA/$CORE_NEW" && ts_core_valid "$DATA/$CORE_OLD" current || return 1
    ts_config_read || { ts_fail '已保存的设置无效，未切换核心；请在插件页面重新应用设置后再试'; return 1; }
    CORE_ENABLED=$ENABLE
    ts_core_login || return 1
    old_state=; old_id=
    if [ "$ENABLE" = 1 ]; then
        ts_status_vars "$RUN/pre-update-status.json" old_state=backend_state old_id=node_id || :
    fi
    ts_core_journal prepared || { ts_fail "$unsaved"; return 1; }
    ts_job_write running switching '正在切换核心，连接可能短暂中断'
    # The minute task stays, as in a restart.
    local TS_RESTARTING=$ENABLE
    if ! ts_stop; then ts_core_recover; return 1; fi
    # The daemon may have saved a login since the first look.
    ts_core_login || { ts_core_recover; return 1; }
    if [ "$CORE_HAD_STATE" = 1 ]; then
        rm -f "$DATA/update.state" && cp -p "$STATE" "$DATA/update.state" && chmod 600 "$DATA/update.state" || {
            ts_fail '无法备份连接身份，请检查存储空间'; ts_core_recover; return 1;
        }
    fi
    ts_core_journal backed_up || { ts_fail "$unsaved"; ts_core_recover; return 1; }
    "$HELPER" atomic-link "$CORE_NEW" "$DATA/current" || { ts_fail '无法切换核心，请检查存储空间'; ts_core_recover; return 1; }
    ts_core_journal switched || { ts_fail "$unsaved"; ts_core_recover; return 1; }
    if [ "$ENABLE" = 1 ]; then
        identity_ok=1
        if ! ts_start; then
            ts_fail '核心自检失败：新核心启动未完成'
            identity_ok=0
        elif ! ts_core_health "$old_state" "$old_id"; then
            identity_ok=0
        fi
        [ "$identity_ok" = 1 ] || { ts_core_undo; return; }
    fi
    # Not saved, this switch would be undone later, together with whatever the
    # identity went through until then.
    ts_core_journal committed || { ts_fail "$unsaved"; ts_core_undo; return; }
    "$HELPER" atomic-link "$CORE_OLD" "$DATA/previous" || { ts_fail '核心已切换，但无法记录上一核心，请检查存储空间'; return 1; }
    ts_core_forget || return 1
    ts_job_log '核心切换已完成'
}
ts_core_update() {
    local tmp version= build= arch= target url= required= current candidate offered= installed=
    ts_core_check || return 1
    tmp=$RUN/core-${TS_JOB:-$$}
    mkdir -p "$tmp" && cp "$DATA/available.json" "$tmp/descriptor.json" || { ts_fail '无法写入临时文件，请检查临时存储空间'; return 1; }
    ts_vars @"$tmp/descriptor.json" version=version build=build arch=arch required=unpacked_size url=url \
        offered=binary_sha256 || { rm -rf "$tmp"; return 1; }
    target=cores/$version-$build-$arch
    current=$(ts_core_target "$DATA/current") || return 1
    if [ "$current" = "$target" ]; then
        ts_vars @"$DATA/current/descriptor.json" installed=binary_sha256 || :
        [ "$installed" = "$offered" ] && ts_core_valid "$DATA/current" current || {
            rm -rf "$tmp"
            ts_fail '已安装的同版本核心与发布信息不一致，请先卸载再重新安装插件；设备身份和设置都会保留'; return 1;
        }
        ts_job_log '当前已安装更新源提供的核心，无需更新'; rm -rf "$tmp"; return 0
    fi
    ts_core_space "$required" || { rm -rf "$tmp"; return 1; }
    ts_job_write running downloading '正在下载并验证核心'
    ts_core_fetch "$url" "$tmp/core.tar.gz" 13631488 || { rm -rf "$tmp"; return 1; }
    "$HELPER" extract "$tmp/core.tar.gz" "$tmp/descriptor.json" "$tmp/core" || {
        rm -rf "$tmp"
        ts_fail '下载的核心没有通过校验或无法解包，已停止更新；请稍后重试'; return 1;
    }
    ts_core_valid "$tmp/core" || { rm -rf "$tmp"; return 1; }
    if [ -e "$DATA/$target" ]; then
        installed=
        ts_vars @"$DATA/$target/descriptor.json" installed=binary_sha256 || :
        [ "$installed" = "$offered" ] && ts_core_valid "$DATA/$target" || {
            rm -rf "$tmp"
            ts_fail '路由器上留有损坏的同版本核心，请先清理旧版核心，再重新更新'; return 1;
        }
    else
        candidate=$DATA/cores/.candidate-${TS_JOB:-$$}
        # The shared lock excludes live writers. A previous interrupted copy
        # with this request id must never be treated as a nested source tree.
        rm -rf "$candidate"
        mkdir -p "$DATA/cores" && cp -Rp "$tmp/core" "$candidate" && \
            mv "$candidate" "$DATA/$target" || {
                rm -rf "$candidate" "$tmp"
                ts_fail '无法保存新核心，请检查存储空间后重试'; return 1;
            }
    fi
    rm -rf "$tmp"
    ts_core_switch "$target" || return $?
    ts_core_settle
}
# Deletes what a committed switch leaves to delete: after a rollback the newer
# core, after an update what the retention choice says. The switch has succeeded,
# whether or not this does.
ts_core_settle() {
    if ! ts_core_link_older current previous; then ts_core_retain
    elif ts_core_prune all; then ts_job_log '已删除回退前的核心；需要时可以重新更新'
    else ts_job_log '回退前的核心未能全部删除，可稍后使用「清理旧版核心」重试'; fi
    return 0
}
# Applies the retention choice once the new core is committed: the one the
# update started with (TS_CORE_KEEP), else the saved one. The update has
# already succeeded, so a failed deletion is reported and left for later.
ts_core_retain() {
    local keep=${TS_CORE_KEEP:-} mode=unreachable
    # An unreadable preference keeps the old core: never delete on doubt.
    case $keep in 0|1) ;; *) keep=$(ts_read_bool tailscale_core_keep_previous 1) || keep=1;; esac
    [ "$keep" = 1 ] || mode=all
    if ! ts_core_prune "$mode"; then
        ts_job_log '旧版核心未能全部删除，可稍后使用「清理旧版核心」重试'
    elif [ "$mode" = all ]; then
        ts_job_log '已按设置删除旧版核心；如需回退，请在下次更新前勾选「更新时保留旧核心」'
    elif [ "$CORE_PRUNED" != 0 ]; then
        ts_job_log "已删除 $CORE_PRUNED 个无法再回退到的旧版核心"
    fi
    return 0
}
ts_core_cleanup() {
    ts_job_write running cleaning '正在清理旧版核心'
    ts_core_prune all || { ts_fail '清理旧版核心未完成，请查看日志和存储状态后重试'; return 1; }
    if [ "$CORE_PRUNED" = 0 ]; then ts_job_log '没有可清理的旧版核心'
    else ts_job_log "已删除 $CORE_PRUNED 个旧版核心，仅保留当前核心"; fi
}
# Undoes an update: goes back to the older core, then deletes the newer one.
ts_core_rollback() {
    local target
    target=$(ts_core_target "$DATA/previous") && ts_core_link_older previous current || { ts_fail '没有可回退的上一核心'; return 1; }
    # Snapshot the current state in this transaction; never replay old backup
    # state merely because a user requested a later manual rollback.
    ts_core_switch "$target" || return $?
    ts_core_settle
}
