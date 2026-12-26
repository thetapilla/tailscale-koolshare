#!/bin/sh
# BusyBox ash 1.25 shared backend. Source, call ts_init, then ts_lock once.
# Public lifecycle: ts_start, ts_stop, ts_restart, ts_firewall_apply/remove.
# Public jobs: ts_job_begin ID; ts_job_write STATE PHASE MESSAGE;
# ts_job_log MESSAGE; ts_reply JSON; ts_unlock. Lifecycle never retakes lock.
# DATA/current and DATA/previous are managed exclusively by the core updater.

ts_init() {
    KSROOT=${TSKS_ROOT:-/koolshare}
    PATH="$KSROOT/bin:$KSROOT/scripts:${PATH:-/usr/sbin:/usr/bin:/sbin:/bin}"
    export PATH
    DATA=$KSROOT/tailscale
    STATE=$KSROOT/configs/tailscale/tailscaled.state
    # Not empty when this identity's tailnet requires log uploads.
    LOGS_REQUIRED=${STATE%/*}/logs-required
    RUN=${TSKS_RUN:-/tmp/tailscale3}
    WEB=${TSKS_WEB:-/tmp/upload}
    HELPER=$KSROOT/bin/tsks-helper
    SOCKET=$RUN/tailscaled.sock
    TSKS_SYSFS=${TSKS_SYSFS:-/sys}
    TSKS_PROC=${TSKS_PROC:-/proc}
    export KSROOT DATA STATE RUN WEB HELPER SOCKET
    umask 077
    mkdir -p "$RUN" "${STATE%/*}" || return 1
    # RUN holds the daemon's socket and the jobs' records. One made in /tmp
    # before the plugin, by another account or as a link, is never used, and
    # its permissions are not changed.
    [ -d "$RUN" ] && [ ! -L "$RUN" ] && [ -O "$RUN" ] || return 1
    chmod 700 "$RUN" "${STATE%/*}" || return 1
    [ ! -d /tmp/.xt ] || export XTABLES_LIBDIR=/tmp/.xt
    TS_LOCKED=0
    TS_IPTABLES_WAIT=
    TS_IP6TABLES_WAIT=
}

ts_now() { date +%s; }
ts_uint() { case ${1:-} in ''|*[!0-9]*|0[0-9]*) return 1;; esac; [ "${#1}" -le 12 ]; }
ts_counter() { case ${1:-} in ''|*[!0-9]*|0[0-9]*) return 1;; esac; [ "${#1}" -le 20 ]; }
ts_job_id() { case ${1:-} in ''|*[!0-9]*) return 1;; esac; [ "${#1}" -le 15 ]; }
ts_quote() {
    # Generated messages, versions and labels hold no quote, backslash or
    # control character, and every string decoded from JSON is valid UTF-8:
    # they need no JSON escapes. Start the compressed helper only otherwise.
    case $1 in
        *[\"\\]*|*[[:cntrl:]]*) "$HELPER" quote "$1";;
        *) printf '"%s"\n' "$1";;
    esac
}
ts_get() { "$HELPER" json-get "$1" "$2" 2>/dev/null; }
# Reads many JSON fields with one helper start: "@FILE" selects a file and
# NAME=FIELD stores a field in the lowercase variable NAME. A missing file or
# field leaves NAME as it was, so callers set the fallback value first.
ts_vars() {
    local TS_VARS_OUT
    TS_VARS_OUT=$("$HELPER" json-vars "$@" 2>/dev/null) || return 1
    eval "$TS_VARS_OUT"
}
# A switch as JSON; one that could not be read, an empty value, is unknown.
ts_bool() { case $1 in 1) printf true;; '') printf null;; *) printf false;; esac; }
# Prints the kernel parameter at PATH under /proc/sys, a whole number. A
# parameter answers only a read from its start, so cat reads it whole: the
# shell's read takes one byte at a time and would get the first character.
ts_sysctl() {
    local value
    value=$(cat "$TSKS_PROC/sys/$1" 2>/dev/null) || return 1
    case $value in ''|-|*[!0-9-]*|?*-*) return 1;; esac
    printf '%s\n' "$value"
}
ts_bound() { "$HELPER" timeout "$@"; }
# Creates a new empty file from a TEMPLATE ending in XXXXXX and prints its name.
# The shell's noclobber opens a missing name with O_EXCL, so an existing
# regular file or link is skipped instead of reused or followed. noclobber
# still opens other existing files, and would wait on a FIFO for a reader, so
# a name that exists is skipped before the open and the result must be a plain
# file. Make them only in RUN, which no other program writes: elsewhere a FIFO
# could still take a name's place between that check and the open.
ts_temp() {
    local base=${1%XXXXXX} index=0 name
    [ "$base" != "$1" ] || return 1
    while [ "$index" -lt 64 ]; do
        name=$base$$.$index
        if [ ! -e "$name" ] && [ ! -L "$name" ] && (set -C; : >"$name") 2>/dev/null &&
                [ -f "$name" ] && [ ! -L "$name" ]; then
            printf '%s\n' "$name"
            return 0
        fi
        index=$((index + 1))
    done
    return 1
}

ts_ipt() {
    local binary=$1 wait help
    shift
    case $binary in
        iptables) wait=$TS_IPTABLES_WAIT;;
        ip6tables) wait=$TS_IP6TABLES_WAIT;;
        *) return 1;;
    esac
    if [ -z "$wait" ]; then
        # Older firmware has no xtables wait option. Read advertised options;
        # never probe compatibility by changing a rule.
        wait=failed
        if help=$(ts_bound 3 "$binary" --help 2>&1); then
            wait=no
            if printf '%s\n' "$help" | grep -Eq -- '(^|[[:space:],])(-w|--wait)([[:space:],]|$)'; then wait=yes; fi
        fi
        case $binary in iptables) TS_IPTABLES_WAIT=$wait;; ip6tables) TS_IP6TABLES_WAIT=$wait;; esac
    fi
    [ "$wait" != failed ] || return 1
    # Bound legacy commands and versions whose -w has no seconds argument.
    [ "$wait" != yes ] || set -- -w "$@"
    ts_bound 5 "$binary" "$@"
}

ts_lock() {
    [ "$TS_LOCKED" = 1 ] && return 0
    exec 9>"$RUN/operation.lock" || return 1
    flock -n 9 || { exec 9>&-; return 1; }
    TS_LOCKED=1
}
ts_unlock() {
    [ "$TS_LOCKED" = 1 ] || return 0
    flock -u 9
    exec 9>&-
    TS_LOCKED=0
}
# BusyBox flock cannot bound a blocking wait, so poll the non-blocking lock.
ts_lock_wait() {
    local remaining=$1
    TS_LOCK_WAITED=0
    while ! ts_lock; do
        [ "$remaining" -gt 0 ] || return 1
        sleep 1
        remaining=$((remaining - 1))
        TS_LOCK_WAITED=$((TS_LOCK_WAITED + 1))
    done
}

# RUN is cleared by the reboot whose startup needs explaining. The firmware log
# is the only record of a firmware-triggered operation that survives it.
ts_syslog() {
    which logger >/dev/null 2>&1 || return 0
    logger -t tailscale-plugin "$1" || :
}

ts_reply() {
    if [ -n "${ID:-}" ]; then
        ts_job_id "$ID" || return 1
        # The software-center daemon embeds this body inside a JSON string. A
        # body is one line of JSON, so escaping its quotes and backslashes is
        # enough; anything else goes through the helper.
        local encoded
        case $1 in
            *[[:cntrl:]]*) encoded=$(ts_quote "$1") || return 1
                encoded=${encoded#\"}; encoded=${encoded%\"};;
            *) encoded=$(printf '%s' "$1" | sed 's/[\\"]/\\&/g') || return 1;;
        esac
        # Neither Linux, as an argument, nor the software center passes on a
        # body of 128 KiB or more; the helper bounds what can grow.
        curl --noproxy '*' -fsS --connect-timeout 2 --max-time 5 \
                -X POST --data-binary "$encoded" "http://127.0.0.1:3030/_resp/$ID" >/dev/null 2>&1
    else
        printf '%s\n' "$1"
    fi
}

# A job's record and log are kept in RUN, which only this plugin writes, and
# published whole to WEB, which other programs may write to: the page reads
# the copies there. Nothing in WEB is opened, read or appended to, so a link,
# hard link or FIFO put in a copy's place is never followed, published or
# waited on. Temporary files are made in RUN as well. A copy that cannot be
# published is lost to the page and fails nothing.
ts_job_begin() {
    ts_job_id "$1" || return 1
    TS_JOB=$1 TS_REASON=
    mkdir -p "$WEB" 2>/dev/null || :
    # Only sanitized progress goes here. Keep at most 24 jobs, this one
    # included. One counts while either of its files is left.
    local old
    for old in $(ls -t "$WEB"/tailscale3_*.json "$WEB"/tailscale3_*.log 2>/dev/null |
            sed 's/.*tailscale3_//; s/\.[a-z]*$//; /^[0-9]\{1,15\}$/!d' | awk '!seen[$0]++' | tail -n +24); do
        rm -f "$WEB/tailscale3_$old.json" "$WEB/tailscale3_$old.log" 2>/dev/null || :
    done
    for old in $(ls -t "$RUN"/job-*.log 2>/dev/null | tail -n +24); do
        case ${old##*/} in job-*.log) rm -f "$old" "$old.1" "${old%.log}.json";; esac
    done
    # A record under this number is an earlier task's.
    rm -f "$RUN/job-$TS_JOB.json" "$RUN/job-$TS_JOB.log.1"
    ts_empty "$RUN/job-$TS_JOB.log" || return 1
    ts_job_publish || :
    ts_job_write running accepted '已接收操作请求'
}

ts_public_file() { [ ! -L "$1" ] && { [ ! -e "$1" ] || [ -f "$1" ]; }; }

# Creates FILE, or empties it. ash ends the whole script when a redirection of
# ":" fails; this returns a failure, as for any other command.
ts_empty() { { printf '' >"$1"; } 2>/dev/null; }

# Prints the families, as "ipv4", "ipv6" or "ipv4 ipv6", in which a program
# other than tailscaled holds UDP PORT now, or an empty line. A socket is
# tailscaled's when tailscaled has it open. Fails when that cannot be read.
ts_udp_foreign() {
    local port=$1 pid
    pid=$(cat "$RUN/tailscaled.pid" 2>/dev/null) && ts_pid_matches "$pid" || return 1
    [ -r "$TSKS_PROC/net/udp" ] && ls -l "$TSKS_PROC/$pid/fd" >"$RUN/daemon-fds" 2>/dev/null || return 1
    set -- "$TSKS_PROC/net/udp"
    [ ! -r "$TSKS_PROC/net/udp6" ] || set -- "$@" "$TSKS_PROC/net/udp6"
    awk -v port="$(printf '%04X' "$port")" -v fds="$RUN/daemon-fds" '
        BEGIN {
            while ((getline line < fds) > 0)
                if (match(line, /socket:\[[0-9]+\]$/)) own[substr(line, RSTART + 8, RLENGTH - 9)] = 1
        }
        FNR > 1 { n = split($2, a, ":"); if (a[n] == port && !($10 in own)) found[FILENAME ~ /6$/ ? "ipv6" : "ipv4"] = 1 }
        END {
            out = ""
            if ("ipv4" in found) out = "ipv4"
            if ("ipv6" in found) out = (out == "") ? "ipv6" : out " ipv6"
            print out
        }' "$@"
}

# Copies the job log to WEB. The helper's log command bounds what it adds.
ts_job_publish() {
    local target="$WEB/tailscale3_$TS_JOB.log" tmp
    ts_public_file "$target" || return 1
    tmp=$(ts_temp "$RUN/.job.XXXXXX") || return 1
    { tail -c 32768 "$RUN/job-$TS_JOB.log" >"$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$target"; } || { rm -f "$tmp"; return 1; }
}

# Adds standard input to the job log through the helper's credential
# redaction, keeping at most LIMIT bytes, and publishes the log.
ts_job_stream() {
    "$HELPER" log "$RUN/job-$TS_JOB.log" "$1" || { ts_job_publish; return 1; }
    ts_job_publish
}

ts_job_write() {
    [ -n "${TS_JOB:-}" ] || return 0
    case $1 in running|success|failed|rolled_back) ;; *) return 1;; esac
    local target="$WEB/tailscale3_$TS_JOB.json" record="$RUN/job-$TS_JOB.json" tmp message
    # A reason the helper cannot encode must not spoil the record: the page
    # would wait for the task for good.
    message=$(ts_quote "$3") || message='"原因见日志"'
    tmp=$(ts_temp "$RUN/.job.XXXXXX") || return 1
    printf '{"schema":1,"id":"%s","state":"%s","phase":"%s","message":%s,"updated_at":%s}\n' \
        "$TS_JOB" "$1" "$2" "$message" "$(ts_now)" >"$tmp" || { rm -f "$tmp"; return 1; }
    # The job status reads the record in RUN, which changes even when the
    # page's copy cannot be replaced.
    { cp "$tmp" "$record.new" && mv -f "$record.new" "$record"; } || { rm -f "$tmp" "$record.new"; return 1; }
    { ts_public_file "$target" && chmod 644 "$tmp" && mv -f "$tmp" "$target"; } 2>/dev/null || rm -f "$tmp"
}

ts_job_log() {
    # Callers pass generated safe messages, never CLI output, state or secrets.
    # RUN/events.log keeps every line as the plugin's event history, which the
    # diagnostic summary shows; TS_EVENTS=0 keeps the summary itself out of it.
    local line="$(date -u '+%Y-%m-%dT%H:%M:%SZ') $1" target
    if [ "${TS_EVENTS:-1}" = 1 ]; then
        target="$RUN/events.log"
        printf '%s\n' "$line" >>"$target"
        if [ "$(wc -c <"$target")" -gt 32768 ]; then
            tail -c 16384 "$target" >"$target.new" && mv -f "$target.new" "$target"
        fi
    fi
    if [ -n "${TS_JOB:-}" ]; then
        target="$RUN/job-$TS_JOB.log"
        local tmp
        tmp=$(ts_temp "$RUN/.job.XXXXXX") || return 0
        { { [ ! -f "$target" ] || tail -c 16384 "$target"; printf '%s\n' "$line"; } >"$tmp" &&
            mv -f "$tmp" "$target"; } || { rm -f "$tmp"; return 0; }
        ts_job_publish
    fi
    # A message nobody can see must not fail what it is about: stopping the
    # service would then keep it from starting again.
    return 0
}

# Logs why an operation fails. The page shows a task's first reason; what
# follows it, such as a recovery that fails too, is in the log.
ts_fail() {
    [ -n "${TS_REASON:-}" ] || TS_REASON=$1
    ts_job_log "$1"
}

ts_read_bool() {
    local value
    # A setting that cannot be read is not one that was never set.
    value=$(dbus get "$1" 2>/dev/null) || return 1
    case $value in 0|1) printf '%s' "$value";; '') printf '%s' "$2";; *) return 1;; esac
}

# tailscaled's UDP port for WireGuard and direct connections. The default is
# below the Linux ephemeral range (32768-60999): no outgoing connection can
# hold it when the service starts.
TS_DEFAULT_PORT=22893
# The peer relay's UDP port. Its default is 20 above the UDP port's, below the
# ephemeral range as well.
TS_DEFAULT_RELAY_PORT=22913
ts_port_valid() {
    case ${1:-} in ''|*[!0-9]*|0*) return 1;; esac
    [ "${#1}" -le 5 ] && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]
}
# True when another program held the port in this address family, ipv4 or
# ipv6, when the daemon last started. tailscaled binds each family separately.
# FILE and PORT default to the UDP port's record, RUN/port-taken, and PORT.
ts_port_taken() {
    local file=${2:-$RUN/port-taken} want=${3:-$PORT} port families
    [ -f "$file" ] || return 1
    read -r port families <"$file" || return 1
    [ "$port" = "$want" ] || return 1
    case " $families " in *" $1 "*) return 0;; esac
    return 1
}
# Prints the port saved under KEY, tailscale_port by default, or DEFAULT when
# it is unset. Fails for an invalid value.
ts_read_port() {
    local value
    # dbus get ends the value with one newline. The sentinel keeps any other
    # trailing whitespace, which makes the value invalid.
    value=$(dbus get "${1:-tailscale_port}" 2>/dev/null && printf '.') || return 1
    value=${value%.}; value=${value%"
"}
    [ -n "$value" ] || value=${2:-$TS_DEFAULT_PORT}
    ts_port_valid "$value" || return 1
    printf '%s' "$value"
}
# Reads the saved UDP port, relay switch and relay port into SAVED_PORT,
# SAVED_RELAY and SAVED_RELAY_PORT. An invalid port reads as empty, an invalid
# switch as off.
ts_saved_ports() {
    SAVED_PORT=$(ts_read_port 2>/dev/null) || SAVED_PORT=
    SAVED_RELAY=$(ts_read_bool tailscale_relay_enable 0 2>/dev/null) || SAVED_RELAY=0
    SAVED_RELAY_PORT=$(ts_read_port tailscale_relay_port "$TS_DEFAULT_RELAY_PORT" 2>/dev/null) || SAVED_RELAY_PORT=
}
# Names the address families of a udp-free answer: IPv4, IPv6 or both. Prints
# nothing for a free port or an answer that is not known.
ts_families() {
    case $1 in
        'busy ipv4') printf IPv4;;
        'busy ipv6') printf IPv6;;
        'busy ipv4 ipv6') printf 'IPv4 和 IPv6';;
    esac
}

ts_routes_read() {
    # dbus get terminates its output with one newline. A sentinel preserves
    # any whitespace belonging to the value so validation cannot trim it.
    CUSTOM_ROUTES=$(dbus get tailscale_custom_routes 2>/dev/null && printf '.') || return 1
    CUSTOM_ROUTES=${CUSTOM_ROUTES%.}
    CUSTOM_ROUTES=${CUSTOM_ROUTES%"
"}
}

ts_config_read() {
    ENABLE=$(ts_read_bool tailscale_enable 0) &&
    IPV4=$(ts_read_bool tailscale_ipv4_enable 1) &&
    IPV6=$(ts_read_bool tailscale_ipv6_enable 1) &&
    ADVERTISE=$(ts_read_bool tailscale_advertise_routes 1) &&
    ACCEPT=$(ts_read_bool tailscale_accept_routes 1) &&
    EXIT_NODE=$(ts_read_bool tailscale_exit_node 0) &&
    WATCHDOG=$(ts_read_bool tailscale_watchdog_enable 1) &&
    ACCEPT_DNS=$(ts_read_bool tailscale_accept_dns 0) &&
    CUSTOM=$(ts_read_bool tailscale_custom_routes_enable 0) &&
    APP_CONNECTOR=$(ts_read_bool tailscale_app_connector 0) &&
    LAN_ROUTES=$(ts_read_bool tailscale_accept_routes_lan 1) &&
    APPC_PERIODIC=$(ts_read_bool tailscale_app_connector_periodic 0) &&
    COMPAT=$(ts_read_bool tailscale_proxy_compat 1) &&
    RELAY=$(ts_read_bool tailscale_relay_enable 0) &&
    PORT=$(ts_read_port) &&
    RELAY_PORT=$(ts_read_port tailscale_relay_port "$TS_DEFAULT_RELAY_PORT") || return 1
    # The relay cannot share the UDP port. A relay that is off uses no port.
    [ "$RELAY" = 0 ] || [ "$RELAY_PORT" != "$PORT" ] || return 1
    ts_routes_read || return 1
    # Validate even a disabled list: keep it available for later use, never
    # conceal a corrupt saved value by treating it as an empty list.
    [ -n "$CUSTOM_ROUTES" ] || return 0
    # The last list the helper accepted is kept in RUN with its result, so an
    # unchanged list needs no helper start. An accepted list holds no
    # whitespace, which makes each of the two one line.
    # Each line must end with its newline: a cache cut short is no match.
    local valid_routes= valid_raw=
    if { IFS= read -r valid_routes && IFS= read -r valid_raw; } 2>/dev/null <"$RUN/routes-valid" &&
            [ -n "$valid_routes" ] && [ "$valid_raw" = "$CUSTOM_ROUTES" ]; then
        CUSTOM_ROUTES=$valid_routes
        return 0
    fi
    valid_raw=$CUSTOM_ROUTES
    CUSTOM_ROUTES=$("$HELPER" routes "$CUSTOM_ROUTES" 2>/dev/null) || return 1
    # Replaced whole, so a reader never sees part of a new cache. The status
    # poll takes no lock: each writer fills a file of its own.
    local cache
    cache=$(ts_temp "$RUN/.routes-valid.XXXXXX" 2>/dev/null) || return 0
    { printf '%s\n%s\n' "$CUSTOM_ROUTES" "$valid_raw" >"$cache" &&
        mv -f "$cache" "$RUN/routes-valid"; } 2>/dev/null || rm -f "$cache"
}

# A settings snapshot is fourteen switches, in the order of ts_config_keys.
ts_bits_valid() {
    [ "${#1}" = 14 ] || return 1
    case $1 in *[!01]*) return 1;; esac
}

# Complete all untrusted request validation before acquiring a task ID or
# writing configuration. The helper owns CIDR parsing and safe error text.
ts_routes_validate() {
    local error_file index entry reason
    ROUTES_VALUE=; ROUTES_DETAIL=
    error_file=$(ts_temp "$RUN/.routes-check.XXXXXX") || return 1
    if ROUTES_VALUE=$("$HELPER" routes-wire "$1" 2>"$error_file"); then
        rm -f "$error_file"
        return 0
    fi
    IFS="$(printf '\t')" read -r index entry reason <"$error_file"
    rm -f "$error_file"
    case $index in ''|*[!0-9]*) ROUTES_DETAIL='无法校验网段，请检查插件文件是否完整';;
        *) ROUTES_DETAIL="$index ${entry}：$reason";; esac
    return 1
}

ts_config_keys() {
    printf '%s\n' tailscale_enable tailscale_ipv4_enable tailscale_ipv6_enable \
        tailscale_advertise_routes tailscale_accept_routes tailscale_exit_node tailscale_watchdog_enable \
        tailscale_accept_dns tailscale_custom_routes_enable tailscale_app_connector \
        tailscale_accept_routes_lan tailscale_app_connector_periodic tailscale_proxy_compat \
        tailscale_relay_enable
}

# Keeps KEY's saved value in FILE as it is, even an invalid one: restoring is
# exact.
ts_config_keep() {
    local value
    value=$(dbus get "$1" 2>/dev/null && printf '.') || return 1
    value=${value%.}; value=${value%"
"}
    printf '%s' "$value" >"$2"
}

# Backs up every setting a submission can change.
ts_config_snapshot() {
    local key value
    [ "$TS_LOCKED" = 1 ] || return 1
    ts_empty "$RUN/config.previous" || return 1
    rm -f "$RUN/config.routes.previous" "$RUN/config.routes.invalid" "$RUN/config.port.previous" "$RUN/config.relay-port.previous" \
        "$RUN"/config.value.*.previous
    for key in $(ts_config_keys); do
        value=$(dbus get "$key" 2>/dev/null) || return 1
        case $value in
            ''|0|1) printf '%s=%s\n' "$key" "$value" >>"$RUN/config.previous" || return 1;;
            # A corrupt value is kept as it is, apart, and marked "*": a valid
            # submission can repair it, and a failed one restores it exactly.
            *) ts_config_keep "$key" "$RUN/config.value.$key.previous" &&
                printf '%s=*\n' "$key" >>"$RUN/config.previous" || return 1;;
        esac
    done
    ts_config_keep tailscale_port "$RUN/config.port.previous" &&
        ts_config_keep tailscale_relay_port "$RUN/config.relay-port.previous" || return 1
    ts_routes_read || return 1
    printf '%s' "$CUSTOM_ROUTES" >"$RUN/config.routes.previous" || return 1
    if ! "$HELPER" routes "$CUSTOM_ROUTES" >/dev/null 2>&1; then
        # Permit a valid new submission to repair corrupt saved data. Keep the
        # original bytes separately; no route value is ever shell source.
        ts_empty "$RUN/config.routes.invalid"
    fi
}

# Saves the switches of the snapshot BITS, the route list ROUTES and the ports
# PORT and RELAY_PORT when given. The service is turned on last and off first:
# cut short while it is being turned on or off, this leaves it off, not on with
# half of the settings.
ts_config_apply() {
    local remaining=$1 key bit enable=0
    [ "$TS_LOCKED" = 1 ] && ts_bits_valid "$remaining" || return 1
    for key in $(ts_config_keys); do
        bit=${remaining%"${remaining#?}"}; remaining=${remaining#?}
        case $key=$bit in tailscale_enable=1) enable=1; continue;; esac
        dbus set "$key=$bit" >/dev/null 2>&1 || return 1
    done
    if [ -n "$2" ]; then dbus set "tailscale_custom_routes=$2"; else dbus remove tailscale_custom_routes; fi >/dev/null 2>&1 || return 1
    [ -z "$3" ] || dbus set "tailscale_port=$3" >/dev/null 2>&1 || return 1
    [ -z "$4" ] || dbus set "tailscale_relay_port=$4" >/dev/null 2>&1 || return 1
    [ "$enable" = 0 ] || dbus set tailscale_enable=1 >/dev/null 2>&1
}

ts_config_restore() {
    local key value routes normalized failed=0 invalid_routes=0 item enable=0
    [ "$TS_LOCKED" = 1 ] && [ -f "$RUN/config.previous" ] || return 1
    routes=$(cat "$RUN/config.routes.previous" && printf '.') || return 1
    routes=${routes%.}
    if normalized=$("$HELPER" routes "$routes" 2>/dev/null); then routes=$normalized
    elif [ -f "$RUN/config.routes.invalid" ]; then
        invalid_routes=1
    else return 1; fi
    while IFS='=' read -r key value; do
        case $key in tailscale_enable|tailscale_ipv4_enable|tailscale_ipv6_enable|tailscale_advertise_routes|tailscale_accept_routes|tailscale_exit_node|tailscale_watchdog_enable|tailscale_accept_dns|tailscale_custom_routes_enable|tailscale_app_connector|tailscale_accept_routes_lan|tailscale_app_connector_periodic|tailscale_proxy_compat|tailscale_relay_enable) ;; *) return 1;; esac
        # Turned on last, as in ts_config_apply.
        case $key=$value in tailscale_enable=1) enable=1; continue;; esac
        case $value in 0|1) dbus set "$key=$value" >/dev/null 2>&1 || failed=1;;
            '') dbus remove "$key" >/dev/null 2>&1 || failed=1;;
            '*') value=$(cat "$RUN/config.value.$key.previous" && printf '.') || return 1
                value=${value%.}
                dbus set "$key=$value" >/dev/null 2>&1 || failed=1;;
            *) return 1;; esac
    done <"$RUN/config.previous"
    for item in port:tailscale_port relay-port:tailscale_relay_port; do
        value=$(cat "$RUN/config.${item%%:*}.previous" && printf '.') || return 1
        value=${value%.}
        if [ -n "$value" ]; then dbus set "${item#*:}=$value" >/dev/null 2>&1 || failed=1
        else dbus remove "${item#*:}" >/dev/null 2>&1 || failed=1; fi
    done
    if [ -n "$routes" ]; then dbus set "tailscale_custom_routes=$routes" >/dev/null 2>&1 || failed=1
    else dbus remove tailscale_custom_routes >/dev/null 2>&1 || failed=1; fi
    [ "$enable" = 0 ] || dbus set tailscale_enable=1 >/dev/null 2>&1 || failed=1
    if [ "$failed" = 0 ] && [ "$invalid_routes" = 1 ]; then
        ts_job_log '已恢复原无效网段设置，请在插件页面修正后重新应用；服务不会宣告无效网段'
    fi
    return "$failed"
}

ts_ipv4() {
    printf '%s\n' "$1" | awk -F. 'NF!=4 {exit 1} {for(i=1;i<=4;i++) if($i!~/^[0-9]+$/ || length($i)>3 || $i+0>255) exit 1}'
}

ts_lan() {
    # One that cannot be read is not one the firmware does not set.
    LAN_IF=$(nvram get lan_ifname 2>/dev/null) || [ -n "$LAN_IF" ] || return 1
    [ -n "$LAN_IF" ] || LAN_IF=br0
    case $LAN_IF in *[!A-Za-z0-9_.:-]*|-*|'') return 1;; esac
    [ "${#LAN_IF}" -le 15 ] || return 1
    LAN_IP=$(nvram get lan_ipaddr 2>/dev/null)
    local mask
    mask=$(nvram get lan_netmask 2>/dev/null)
    ts_ipv4 "$LAN_IP" && ts_ipv4 "$mask" || return 1
    LAN_CIDR=$(awk -v ip="$LAN_IP" -v mask="$mask" 'BEGIN {
        split(ip,a,".");split(mask,m,".");prefix=0;zero=0;net="";
        for(i=1;i<=4;i++){n=0;for(b=128;b>=1;b/=2){bit=int(m[i]/b)%2;
            if(bit){if(zero)exit 1;prefix++;if(int(a[i]/b)%2)n+=b}else zero=1}
            net=sprintf("%s%s%d",net,(i==1?"":"."),n)}
        if(prefix<1 || prefix>32)exit 1;print net "/" prefix
    }') && [ -n "$LAN_CIDR" ]
}

# Writes a LocalAPI sample to FILE. With a second argument "ok", succeeds only
# when the sample reports ok.
# Samples LocalAPI into FILE and, in the same helper start, assigns the fields
# named after it as ts_vars does:
#   ts_status_vars FILE [ok] [NAME=FIELD...] [@OTHER NAME=FIELD...]
# With ok, a sample that is not ok fails and leaves FILE as it was. The
# locals are uppercase, so no assignment the helper prints can reach them.
ts_status_vars() {
    local TS_VARS_OUT TS_VARS_FILE=$1 TS_VARS_OK=
    shift
    if [ "${1-}" = ok ]; then TS_VARS_OK=--require-ok; shift; fi
    TS_VARS_OUT=$("$HELPER" status "$SOCKET" $TS_VARS_OK --vars "$TS_VARS_FILE" "$@" 2>/dev/null) || return 1
    eval "$TS_VARS_OUT"
}
ts_status_file() { ts_status_vars "$1" ${2:+ok}; }

ts_cli() { ts_bound 15 "$DATA/current/tailscale" --socket="$SOCKET" "$@"; }

ts_pid_matches() {
    # Only the exact installed executable and socket argument establish daemon
    # ownership. A stale PID must never target an unrelated process.
    local pid args
    pid=$1
    ts_uint "$pid" && [ "$pid" -gt 1 ] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    [ -r "$TSKS_PROC/$pid/cmdline" ] || return 1
    args=$(tr '\000' ' ' <"$TSKS_PROC/$pid/cmdline")
    case " $args " in *" --socket=$SOCKET "*) ;; *) return 1;; esac
    case " $args " in *" $DATA/current/tailscaled "*|*" $DATA/current/tailscale.combined "*) return 0;; *) return 1;; esac
}

ts_pid_alive() {
    local pid file count=0
    pid=$(cat "$RUN/tailscaled.pid" 2>/dev/null)
    ts_pid_matches "$pid" && return 0
    # Recover a lost RAM pid file without spawning a second daemon. Router
    # process counts are small; cap this scan so corrupted fixtures cannot turn
    # a watchdog invocation into an unbounded traversal.
    for file in "$TSKS_PROC"/[0-9]*/cmdline; do
        [ -r "$file" ] || continue
        count=$((count + 1))
        [ "$count" -le 4096 ] || break
        pid=${file%/cmdline}; pid=${pid##*/}
        if ts_pid_matches "$pid"; then
            printf '%s\n' "$pid" >"$RUN/tailscaled.pid"
            return 0
        fi
    done
    return 1
}

ts_cron() {
    which cru >/dev/null 2>&1 || return 0
    # The minute task also finishes address-dependent network configuration
    # after authorization. The watchdog flag controls automatic recovery only.
    # Adding it replaces the one in place, which must not go first: cut short
    # in between, nothing would try again.
    if [ "$ENABLE" = 1 ]; then cru a tailscale_watchdog "* * * * * $KSROOT/scripts/tailscale_watchdog" >/dev/null 2>&1
    else cru d tailscale_watchdog >/dev/null 2>&1; fi
    return 0
}

ts_chain() {
    local binary=$1 table=$2 parent=$3 chain=$4 removed=0
    ts_ipt "$binary" -t "$table" -N "$chain" 2>/dev/null || :
    ts_ipt "$binary" -t "$table" -F "$chain" || return 1
    if [ "$table:$parent" = nat:POSTROUTING ]; then
        # Fullcone and other established NAT hooks get first opportunity;
        # plugin MASQUERADE is the final fallback for LAN-to-tailnet traffic.
        # A program restoring the jump meanwhile must not keep this loop, and
        # the lock it holds, going forever.
        while ts_ipt "$binary" -t "$table" -D "$parent" -j "$chain" 2>/dev/null; do
            removed=$((removed + 1))
            [ "$removed" -lt 16 ] || return 1
        done
        ts_ipt "$binary" -t "$table" -A "$parent" -j "$chain"
    elif ! ts_ipt "$binary" -t "$table" -C "$parent" -j "$chain" 2>/dev/null; then
        ts_ipt "$binary" -t "$table" -I "$parent" 1 -j "$chain"
    fi
}

# The plugin's chains, as TABLE:PARENT:CHAIN.
TS_CHAINS='filter:INPUT:TSKS_INPUT filter:OUTPUT:TSKS_OUTPUT filter:FORWARD:TSKS_FORWARD nat:POSTROUTING:TSKS_POSTROUTING nat:PREROUTING:TSKS_PREROUTING'

# Native batches. iptables-save lists every table of a family with one process,
# and iptables-restore --noflush changes several chains in one transaction per
# table, leaving all other chains as they are. A plan file holds the rules one
# apply wants, in order:
#   chain TABLE PARENT CHAIN first|last   CHAIN, emptied, with its jump in PARENT
#   rule TABLE -A CHAIN ARGS...           a rule appended to CHAIN
# A "first" jump is inserted at the top unless PARENT already has one; a
# "last" jump replaces every existing one at the end. ts_plan_apply runs a plan
# with one iptables-restore when the tables were listed, and otherwise, or when
# that fails, with ts_chain and ts_ipt one command at a time.

# Lists the filter and nat tables of BINARY into RUN/save-BINARY, both with
# one bounded helper start. iptables-save stops at the first rule whose target
# it has no library for: only these two tables are listed, so another
# program's rule in mangle or raw cannot hide them, and an unfinished listing
# is never used, not even in part. IPv6 NAT is left out only when the kernel
# has no such table; IPv4 needs both. Every table listed must end with its
# COMMIT before the next one starts, and no rule may stand outside a table.
ts_save() {
    local binary=$1 names=$TSKS_PROC/net/ip6_tables_names nat=1
    [ "$binary" != ip6tables ] || grep -qx nat "$names" 2>/dev/null || nat=0
    rm -f "$RUN/save-$binary"
    if ts_bound 5 sh -c '"$1" -t filter || exit; "$1" -t nat || { [ "$2" = ip6tables ] && ! grep -qx nat "$3"; }' \
            sh "${binary}-save" "$binary" "$names" >"$RUN/save-$binary.new" 2>/dev/null &&
            awk -v nat="$nat" '
                /^\*/ { if (open || seen[substr($0, 2)]++) bad = 1; open = 1; next }
                /^COMMIT$/ { if (!open) bad = 1; open = 0; next }
                /^[:-]/ { if (!open) bad = 1 }
                END { exit bad || open || !seen["filter"] || (nat && !seen["nat"]) }' "$RUN/save-$binary.new" &&
            mv -f "$RUN/save-$binary.new" "$RUN/save-$binary"; then
        return 0
    fi
    rm -f "$RUN/save-$binary.new"
    return 1
}
# Lists TABLE of BINARY alone into RUN/save-BINARY-TABLE, complete or not at
# all, for a check that needs no other table: a rule another program put in
# a table it does not need cannot hide it.
ts_save_table() {
    local file="$RUN/save-$1-$2"
    rm -f "$file"
    if ts_bound 5 "$1-save" -t "$2" >"$file.new" 2>/dev/null &&
            awk -v table="$2" '
                /^\*/ { if (open || substr($0, 2) != table || seen++) bad = 1; open = 1; next }
                /^COMMIT$/ { if (!open) bad = 1; open = 0; next }
                /^[:-]/ { if (!open) bad = 1 }
                END { exit bad || open || !seen }' "$file.new" &&
            mv -f "$file.new" "$file"; then
        return 0
    fi
    rm -f "$file.new"
    return 1
}
# True when a listing FILE holds TABLE.
ts_saved_table() { grep -qx "\*$2" "$1"; }
# Prints the rules of TABLE in a listing FILE, as "-A CHAIN ..." lines.
ts_saved_rules() {
    awk -v table="$2" '/^\*/ {inside = (substr($0, 2) == table); next} /^COMMIT$/ {inside = 0} inside && /^-A / {print}' "$1"
}
# Prints the chains declared for TABLE in a listing FILE.
ts_saved_chains() {
    awk -v table="$2" '/^\*/ {inside = (substr($0, 2) == table); next} /^COMMIT$/ {inside = 0} inside && /^:/ {print substr($1, 2)}' "$1"
}

# Prints yes or no: whether BINARY-restore takes the xtables wait option. Read
# once per boot from the options it lists, never probed by changing a rule.
# iptables-restore 1.4 ends its help with status 1, so only the text counts.
ts_restore_wait() {
    local cache="$RUN/restore-wait-$1" value= help
    [ ! -f "$cache" ] || read -r value 2>/dev/null <"$cache" || :
    case $value in yes|no) printf '%s\n' "$value"; return 0;; esac
    help=$(ts_bound 3 "${1}-restore" --help 2>&1)
    case $help in *--noflush*) ;; *) return 1;; esac
    value=no
    if printf '%s\n' "$help" | grep -Eq -- '(^|[^[:alnum:]-])(-w|--wait)([^[:alnum:]-]|$)'; then value=yes; fi
    printf '%s\n' "$value" >"$cache" 2>/dev/null || :
    printf '%s\n' "$value"
}
# Applies the restore input FILE for BINARY, bounded like every rule command.
ts_restore() {
    local wait
    wait=$(ts_restore_wait "$1") || return 1
    if [ "$wait" = yes ]; then ts_bound 5 "${1}-restore" -w --noflush <"$2" >/dev/null 2>&1
    else ts_bound 5 "${1}-restore" --noflush <"$2" >/dev/null 2>&1; fi
}

# Applies PLAN for BINARY to the TABLES in the space-separated list.
ts_plan_apply() {
    if [ -f "$RUN/save-$1" ] && ts_plan_restore "$@"; then return 0; fi
    ts_plan_commands "$@"
}
ts_plan_restore() {
    local binary=$1 plan=$2 tables=$3 table kind name parent chain where rest count
    local save="$RUN/save-$1" input="$RUN/restore-$1" saved="$RUN/saved-$1"
    ts_empty "$input" || return 1
    for table in $tables; do
        # A table the listing lacks is changed by the commands, which read it live.
        ts_saved_table "$save" "$table" && ts_saved_rules "$save" "$table" >"$saved" || return 1
        {
            printf '*%s\n' "$table"
            while read -r kind name parent chain where; do
                [ "$kind:$name" != "chain:$table" ] || printf ':%s - [0:0]\n' "$chain"
            done <"$plan"
            # The jumps go first. A listed "first" jump is only checked, where
            # it stands: if it vanished since the listing, as in a firmware
            # rebuild, the commit fails and the commands, which read the table
            # live, take over. It is never moved, so rules another program
            # added or removed above it meanwhile keep their order with it.
            while read -r kind name parent chain where; do
                [ "$kind:$name" = "chain:$table" ] || continue
                if [ "$where" = last ]; then
                    count=$(grep -c -x -F -e "-A $parent -j $chain" "$saved")
                    while [ "$count" -gt 0 ]; do
                        printf '%s\n' "-D $parent -j $chain"
                        count=$((count - 1))
                    done
                    printf '%s\n' "-A $parent -j $chain"
                elif grep -q -x -F -e "-A $parent -j $chain" "$saved"; then
                    printf '%s\n' "-C $parent -j $chain"
                else
                    printf '%s\n' "-I $parent 1 -j $chain"
                fi
            done <"$plan"
            while read -r kind name rest; do
                [ "$kind:$name" != "rule:$table" ] || printf '%s\n' "$rest"
            done <"$plan"
            printf 'COMMIT\n'
        } >>"$input" || return 1
    done
    rm -f "$saved"
    [ -s "$input" ] || return 0
    ts_restore "$binary" "$input"
}
ts_plan_commands() {
    local binary=$1 plan=$2 tables=$3 kind table rest
    while read -r kind table rest; do
        case " $tables " in *" $table "*) ;; *) continue;; esac
        set -f
        set -- $rest
        set +f
        case $kind in
            chain) ts_chain "$binary" "$table" "$1" "$2" </dev/null || return 1;;
            rule) ts_ipt "$binary" -t "$table" "$@" </dev/null || return 1;;
        esac
    done <"$plan"
}

# IPv6 has no LAN subnet setting to read. Use the global addresses the LAN
# interface has now; ip6tables masks each one to its prefix. Call after ts_lan.
# Sets LAN6 to a bounded, newline-separated list of address/length entries.
# Fails, with LAN6 empty, when the addresses cannot be read.
ts_lan6() {
    local listing
    LAN6=
    listing=$(ts_bound 5 ip -6 -o addr show dev "$LAN_IF" scope global 2>/dev/null) || return 1
    LAN6=$(printf '%s\n' "$listing" | awk '
        {
            entry = ""
            for (i = 1; i < NF; i++) if ($i == "inet6") { entry = tolower($(i + 1)); break }
            if (entry !~ /^[0-9a-f:]+\/[0-9]+$/ || entry ~ /^fd7a:115c:a1e0:/) next
            split(entry, part, "/")
            if (part[2] + 0 < 1 || part[2] + 0 > 128 || seen[entry]++) next
            if (++count <= 8) print entry
        }')
}

# A peer accepts only sources inside this device's tailnet addresses and its
# approved routes. Masquerade LAN IPv6 traffic into the tunnel, as the IPv4
# rule does for the LAN subnet. LAN6_NAT=1 when every rule is in place. When
# the addresses cannot be read, LAN6 is "unknown": no cached list matches it,
# so the next minute task applies the rules again. LAN6_RETRY=1 when the
# rules failed for a reason that may pass.
ts_lan6_nat() {
    local prefix plan="$RUN/plan-nat6"
    LAN6_NAT=0; LAN6_RETRY=0
    ts_lan6 || { LAN6=unknown; return 0; }
    which ip6tables >/dev/null 2>&1 || return 0
    {
        printf 'chain nat POSTROUTING TSKS_POSTROUTING last\n'
        for prefix in $LAN6; do
            printf 'rule nat -A TSKS_POSTROUTING -s %s -o tailscale0 -j MASQUERADE\n' "$prefix"
        done
    } >"$plan" || return 0
    if ts_plan_apply ip6tables "$plan" nat 2>/dev/null; then LAN6_NAT=1; return 0; fi
    # A kernel without IPv6 NAT has no such table, which ip6tables reports
    # with status 3; ts_lan_rules then keeps LAN IPv6 traffic out of the
    # tunnel. Any other failure, such as a busy firewall, is tried again.
    ts_ipt ip6tables -t nat -S POSTROUTING >/dev/null 2>&1
    [ "$?" = 3 ] || LAN6_RETRY=1
}

# tailscaled looks up its table 52 for every packet at priority 5270, so the
# routes it accepts capture forwarded LAN traffic too. It leaves the numbers
# around its rules free for local rules. LAN traffic that must stay off remote
# routes jumps from 5269 to 5271, over that one lookup, so every other rule
# still applies; 5268 first sends tailnet addresses on to 5270. No rule names
# a table, so a name given to table 52 changes nothing. A rule is this
# plugin's only in exactly this form, never by its priority alone.
# Prints FAMILY's wanted rules in priority order.
ts_lan_rules_wanted() {
    local range=100.64.0.0/10
    [ "$ACCEPT" = 1 ] || return 0
    if [ "$1" = -6 ]; then
        range=fd7a:115c:a1e0::/48
        # Without IPv6 masquerading a peer drops LAN IPv6 sources. Keep that
        # traffic on its usual path even when LAN devices may use remote routes.
        [ "$LAN_ROUTES" = 0 ] || [ "$LAN6_NAT" != 1 ] || return 0
    else
        [ "$LAN_ROUTES" = 0 ] || return 0
    fi
    printf '%s\n' "5268 to $range iif $LAN_IF goto 5270" "5269 iif $LAN_IF goto 5271" '5271 nop'
}

# Prints FAMILY's live rules that have one of the forms above, in priority
# order, as "ip rule show" words them (iproute2 prints "to" before "iif")
# without "from all" or kernel flags such as [unresolved]. A delete request
# names only these selectors, and the kernel removes the first rule that has
# them, whatever else it matches on or jumps to. Each line therefore starts
# with "=" when deleting it removes this rule, or "!" when another rule listed
# earlier would be removed instead. Fails when the rules cannot be listed,
# with status 2 when the kernel has no policy routing for FAMILY: then no rule
# can send that family's traffic to table 52.
ts_lan_rules_live() {
    local listing range=100.64.0.0/10
    [ "$1" = -4 ] || range=fd7a:115c:a1e0::/48
    if ! listing=$(ts_bound 5 ip "$1" rule show 2>&1); then
        case $listing in *'not supported'*) return 2;; esac
        return 1
    fi
    printf '%s\n' "$listing" | awk -v range="$range" '
        {
            line = $1; sub(/:$/, "", line)
            for (i = 2; i <= NF; i++) {
                if ($i == "from" && $(i + 1) == "all") { i++; continue }
                if ($i !~ /^\[/) line = line " " $i
            }
            n = split(line, w, " ")
            if (w[1] != "5268" && w[1] != "5269" && w[1] != "5271") next
            iif = ""; to = ""; action = ""
            for (i = 2; i <= n; i++) {
                if (w[i] == "iif") iif = w[i + 1]
                else if (w[i] == "to") to = w[i + 1]
                else if (w[i] == "goto" || w[i] == "nop") action = w[i]
            }
            # What a delete request for a rule of ours here would also match.
            key = ""
            if (w[1] == "5271" && action == "nop") key = "5271"
            else if (w[1] == "5269" && action == "goto" && iif != "") key = "5269 " iif
            else if (w[1] == "5268" && action == "goto" && to == range && iif != "") key = "5268 " iif
            if (line == "5271 nop" ||
                (n == 7 && w[1] == "5268" && w[2] == "to" && w[3] == range && w[4] == "iif" && w[6] == "goto" && w[7] == "5270") ||
                (n == 5 && w[1] == "5269" && w[2] == "iif" && w[4] == "goto" && w[5] == "5271"))
                print (key in other ? "!" : "=") line
            else if (key != "") other[key] = 1
        }'
}

# FAMILY add|del RULE, with RULE in the form above. The kernel refuses to add
# a rule like one it holds, but compares neither the jump target nor the
# conditions a request leaves out. A refusal therefore means another rule is
# in the way, never that this one is in place: the listing showed it was not.
ts_lan_rule_ip() {
    local family=$1 command=$2 pref first second third fourth rest
    read -r pref first second third fourth rest <<EOF
$3
EOF
    case $pref:$first:$third in
        5271:nop:) set -- pref 5271 nop;;
        5268:to:iif) set -- pref 5268 to "$second" iif "$fourth" goto 5270;;
        5269:iif:goto) set -- pref 5269 iif "$second" goto 5271;;
        *) return 1;;
    esac
    ts_bound 5 ip "$family" rule "$command" "$@" >/dev/null 2>&1
}

ts_lan_rule_listed() {
    case "
$2
" in *"
$1
"*) return 0;; esac
    return 1
}

# Brings FAMILY's rules to the wanted set and adds them to LAN_RULES_SET. A
# rule that stays is never removed, so a refresh cannot briefly send LAN
# traffic through table 52. Removal starts with the jump and addition ends
# with it: the lookup is never skipped for tailnet addresses.
ts_lan_rules_sync() {
    local family=$1 wanted live entry line plain= pref kept stuck=0 failed=0
    wanted=$(ts_lan_rules_wanted "$family")
    # Without a listing nothing can be told apart, so nothing is changed.
    live=$(ts_lan_rules_live "$family")
    case $? in 0) ;; 2) return 0;; *) return 1;; esac
    for pref in 5269 5268 5271; do
        kept=0
        while IFS= read -r entry; do
            line=${entry#?}
            case $line in "$pref "*) ;; *) continue;; esac
            plain="$plain$line
"
            # Keep one copy of a wanted rule; remove other forms and copies,
            # but never by a request that would remove another rule first.
            if [ "$kept" = 0 ] && ts_lan_rule_listed "$line" "$wanted"; then kept=1; continue; fi
            # A jump that stays keeps the rules it depends on.
            if [ "$stuck" = 1 ]; then failed=1; continue; fi
            case $entry in '!'*) false;; *) ts_lan_rule_ip "$family" del "$line";; esac || {
                failed=1
                [ "$pref" != 5269 ] || stuck=1
            }
        done <<LIVE
$live
LIVE
    done
    for pref in 5271 5268 5269; do
        while IFS= read -r line; do
            case $line in "$pref "*) ;; *) continue;; esac
            ! ts_lan_rule_listed "$line" "$plain" || continue
            ts_lan_rule_ip "$family" add "$line" && continue
            # The jump must not stay without the rules it depends on. List
            # again: a request for a rule already gone would remove another.
            live=$(ts_lan_rules_live "$family") || return 1
            while IFS= read -r entry; do
                case $entry in '=5269 '*) ts_lan_rule_ip "$family" del "${entry#?}" || :;; esac
            done <<LIVE
$live
LIVE
            return 1
        done <<WANTED
$wanted
WANTED
    done
    [ "$failed" = 0 ] || return 1
    while IFS= read -r line; do
        [ -z "$line" ] || LAN_RULES_SET="$LAN_RULES_SET$family $line
"
    done <<WANTED
$wanted
WANTED
}

# Call after ts_lan and ts_lan6_nat. Fails when the rules may not match.
# LAN_RULES_SET then lists the rules in place, each after its family.
ts_lan_rules() {
    local failed=0
    LAN_RULES_SET=
    ts_lan_rules_sync -4 || failed=1
    ts_lan_rules_sync -6 || failed=1
    return "$failed"
}

# Removes every rule in the forms above.
ts_lan_rules_clear() {
    local ACCEPT=0
    ts_lan_rules
}

# True when a family's rules differ from those the last successful apply put
# in place, as RUN/firewall-rules records them. With none recorded there is
# nothing to check. A family that cannot be listed is unknown, never a change.
ts_lan_rules_changed() {
    local family live recorded
    [ -f "$RUN/firewall-rules" ] || return 1
    for family in -4 -6; do
        live=$(ts_lan_rules_live "$family")
        case $? in 0) ;; 2) live=;; *) continue;; esac
        live=$(printf '%s\n' "$live" | awk -v family="$family" '$0 != "" { print family " " substr($0, 2) }')
        recorded=$(grep -e "^$family " "$RUN/firewall-rules")
        [ "$live" = "$recorded" ] || return 0
    done
    return 1
}

# True when the LAN interface's IPv6 prefixes differ from the applied ones.
# An unreadable list is unknown, never a change.
ts_lan6_changed() {
    ts_lan && ts_lan6 || return 1
    [ "$LAN6" != "$(cat "$RUN/firewall-lan6" 2>/dev/null)" ]
}

ts_firewall_apply() {
    ts_config_read || return 1
    [ "$ENABLE" = 1 ] || { ts_firewall_remove; return; }
    local binary allowed family tables retry=0 lan=0 tailip= index addr status_source=${1:-} plan
    # Consume only events that precede this refresh. A concurrent NAT event
    # leaves a new marker for the next minute task while fd9 is held here.
    # Replaying a deferred event renews the rule repairs like handling one.
    [ ! -f "$RUN/nat-pending" ] || rm -f "$RUN/netfilter-repairs"
    rm -f "$RUN/nat-pending"
    # Only a fully successful apply may establish the address cache. A failed
    # refresh must be retried by maintenance even when addresses stay the same.
    rm -f "$RUN/firewall-status.json" "$RUN/firewall-lan6" "$RUN/firewall-nat6" "$RUN/firewall-rules" "$RUN/firewall-retry" "$RUN/firewall-next.json"
    which iptables >/dev/null 2>&1 || return 1
    ! ts_lan || lan=1
    if [ "$lan" = 1 ]; then
        # The sample whose first IPv4 address the DNAT rule points at. Without
        # one the rule waits, and no address is recorded as applied.
        unset ip0 ip1 ip2 ip3 ip4 ip5 ip6 ip7
        if [ -n "$status_source" ]; then
            cp "$status_source" "$RUN/firewall-next.json" || return 1
            ts_vars @"$RUN/firewall-next.json" ip0=ips.0 ip1=ips.1 ip2=ips.2 ip3=ips.3 \
                ip4=ips.4 ip5=ips.5 ip6=ips.6 ip7=ips.7 || :
        else
            ts_status_vars "$RUN/firewall-next.json" ip0=ips.0 ip1=ips.1 ip2=ips.2 ip3=ips.3 \
                ip4=ips.4 ip5=ips.5 ip6=ips.6 ip7=ips.7 || :
        fi
        index=0
        while [ "$index" -lt 8 ]; do
            eval "[ -n \"\${ip$index+set}\" ]" || break
            eval "addr=\$ip$index"
            if ts_ipv4 "$addr"; then tailip=$addr; break; fi
            index=$((index + 1))
        done
    fi
    for binary in iptables ip6tables; do
        which "$binary" >/dev/null 2>&1 || continue
        allowed=$IPV4; family=ipv4
        [ "$binary" != ip6tables ] || { allowed=$IPV6; family=ipv6; }
        plan="$RUN/plan-$binary"
        {
            printf '%s\n' 'chain filter INPUT TSKS_INPUT first' 'chain filter OUTPUT TSKS_OUTPUT first' \
                'chain filter FORWARD TSKS_FORWARD first'
            # A port another program held in this family when the daemon started
            # is not filtered: tailscaled is not on it there, the other program is.
            if [ "$allowed" = 0 ] && ! ts_port_taken "$family"; then
                printf 'rule filter -A TSKS_INPUT -p udp --dport %s -j DROP\n' "$PORT"
                printf 'rule filter -A TSKS_OUTPUT -p udp --sport %s -j DROP\n' "$PORT"
            fi
            # tailscaled opens its UDP port itself, but not the relay port. The
            # relay follows the direct protocols: open in the families they
            # allow, closed both ways in the others.
            if [ -f "$RUN/relay-on" ] && [ ! -f "$RUN/relay-closed" ] &&
                ! ts_port_taken "$family" "$RUN/relay-port-taken" "$RELAY_PORT" &&
                ! ts_port_taken "$family" "$RUN/relay-foreign" "$RELAY_PORT"; then
                if [ "$allowed" = 1 ]; then
                    printf 'rule filter -A TSKS_INPUT -p udp --dport %s -j ACCEPT\n' "$RELAY_PORT"
                else
                    printf 'rule filter -A TSKS_INPUT -p udp --dport %s -j DROP\n' "$RELAY_PORT"
                    printf 'rule filter -A TSKS_OUTPUT -p udp --sport %s -j DROP\n' "$RELAY_PORT"
                fi
            fi
            if [ "$lan" = 1 ]; then
                printf 'rule filter -A TSKS_FORWARD -i tailscale0 -o %s -j ACCEPT\n' "$LAN_IF"
                printf 'rule filter -A TSKS_FORWARD -i %s -o tailscale0 -j ACCEPT\n' "$LAN_IF"
            fi
            # Tailscale's netfilter remains enabled. This additional NAT is
            # specifically for LAN clients reaching remote tailnet/subnet
            # destinations; it goes after Fullcone and other POSTROUTING hooks.
            if [ "$lan" = 1 ] && [ "$binary" = iptables ]; then
                printf '%s\n' 'chain nat POSTROUTING TSKS_POSTROUTING last' 'chain nat PREROUTING TSKS_PREROUTING first'
                printf 'rule nat -A TSKS_POSTROUTING -s %s -o tailscale0 -j MASQUERADE\n' "$LAN_CIDR"
                [ -z "$tailip" ] ||
                    printf 'rule nat -A TSKS_PREROUTING -i tailscale0 -d %s/32 -j DNAT --to-destination %s\n' "$tailip" "$LAN_IP"
            fi
        } >"$plan" || return 1
        tables=filter
        [ "$lan:$binary" != 1:iptables ] || tables='filter nat'
        ts_save "$binary" || :
        ts_plan_apply "$binary" "$plan" "$tables" || return 1
    done
    if [ "$lan" = 1 ]; then
        # A failure that may pass is tried again by the minute task. The
        # first attempt logs it; the retries do not repeat it.
        ts_lan6_nat
        if [ "$LAN6_RETRY" = 1 ]; then
            retry=1
            [ -n "${TS_FIREWALL_RETRIES:-}" ] || ts_job_log '局域网 IPv6 的来源改写设置失败，局域网设备暂时不能经 Tailscale 访问 IPv6 地址；稍后会自动重试，结果可在诊断摘要中查看'
        fi
        [ "$LAN6_NAT" != 1 ] || ts_empty "$RUN/firewall-nat6" || return 1
        if ! ts_lan_rules; then
            retry=1
            [ -n "${TS_FIREWALL_RETRIES:-}" ] || ts_job_log '局域网设备的路由规则设置失败，局域网设备是否使用远程路由可能与设置不符；稍后会自动重试，结果可在诊断摘要中查看'
        elif [ -n "$LAN_RULES_SET" ]; then
            # Maintenance compares the live rules with this record of the
            # rules put in place, so a change made since is found.
            printf '%s' "$LAN_RULES_SET" >"$RUN/firewall-rules" || return 1
        fi
        [ "$retry" = 0 ] || printf '%s\n' "${TS_FIREWALL_RETRIES:-0}" >"$RUN/firewall-retry" || return 1
        printf '%s\n' "$LAN6" >"$RUN/firewall-lan6" || return 1
        [ ! -f "$RUN/firewall-next.json" ] || mv -f "$RUN/firewall-next.json" "$RUN/firewall-status.json" || return 1
    fi
    # Without the LAN settings no rule can tell LAN traffic apart. Those in
    # place stay: they may be what keeps the LAN off remote routes. No address
    # is recorded as applied, so the minute task tries again.
}

ts_firewall_remove() {
    local binary
    rm -f "$RUN/firewall-nat6" "$RUN/firewall-rules" "$RUN/firewall-retry"
    ts_lan_rules_clear || :
    for binary in iptables ip6tables; do
        which "$binary" >/dev/null 2>&1 || continue
        if ts_save "$binary" && ts_remove_restore "$binary"; then continue; fi
        ts_remove_commands "$binary"
    done
}
# Deletes the plugin's jumps and chains of BINARY in one iptables-restore,
# planned from the listing ts_save made.
ts_remove_restore() {
    local binary=$1 save="$RUN/save-$1" input="$RUN/restore-$1" saved="$RUN/saved-$1" table item parent chain count
    ts_empty "$input" || return 1
    for table in filter nat; do
        ts_saved_rules "$save" "$table" >"$saved" &&
            ts_saved_chains "$save" "$table" >"$saved.chains" && ts_empty "$saved.lines" || return 1
        for item in $TS_CHAINS; do
            [ "${item%%:*}" = "$table" ] || continue
            item=${item#*:}; parent=${item%%:*}; chain=${item#*:}
            grep -q -x -F -e "$chain" "$saved.chains" || continue
            count=$(grep -c -x -F -e "-A $parent -j $chain" "$saved")
            while [ "$count" -gt 0 ]; do
                printf '%s\n' "-D $parent -j $chain"
                count=$((count - 1))
            done >>"$saved.lines"
            printf '%s\n' "-F $chain" "-X $chain" >>"$saved.lines"
        done
        [ -s "$saved.lines" ] || continue
        { printf '*%s\n' "$table"; cat "$saved.lines"; printf 'COMMIT\n'; } >>"$input" || return 1
    done
    rm -f "$saved" "$saved.chains" "$saved.lines"
    [ -s "$input" ] || return 0
    ts_restore "$binary" "$input"
}
# Best effort, one command at a time, for tables that could not be listed.
ts_remove_commands() {
    local binary=$1 item table parent chain removed
    for item in $TS_CHAINS; do
        table=${item%%:*}; item=${item#*:}; parent=${item%%:*}; chain=${item#*:}
        removed=0
        while [ "$removed" -lt 16 ] && ts_ipt "$binary" -t "$table" -D "$parent" -j "$chain" 2>/dev/null; do
            removed=$((removed + 1))
        done
        ts_ipt "$binary" -t "$table" -F "$chain" 2>/dev/null || :
        ts_ipt "$binary" -t "$table" -X "$chain" 2>/dev/null || :
    done
}

# The firmware replaces whole tables when it rebuilds its firewall, and its NAT
# event may run before the filter table is replaced. Compare against the live
# IPv4 rules instead of trusting event order; the firmware rebuilds IPv6 filter
# rules in the same pass. A failed listing means unknown, never missing.
ts_hooks_read() {
    ts_save iptables || return 1
    ts_saved_rules "$RUN/save-iptables" filter >"$RUN/rules-filter" &&
        ts_saved_rules "$RUN/save-iptables" nat >"$RUN/rules-nat"
}
ts_hook() { grep -Eq -e "^-A $2 -j $3[[:space:]]*\$" "$RUN/rules-$1"; }

ts_plugin_hooks_present() {
    ts_hook filter INPUT TSKS_INPUT && ts_hook filter OUTPUT TSKS_OUTPUT &&
        ts_hook filter FORWARD TSKS_FORWARD || return 1
    # The NAT chains exist only when the LAN subnet could be determined.
    ts_lan || return 0
    ts_hook nat POSTROUTING TSKS_POSTROUTING && ts_hook nat PREROUTING TSKS_PREROUTING || return 1
    # The firmware rebuilds no IPv6 NAT table, but another program may replace
    # it alone. Check the hook only where masquerading was set up.
    [ -f "$RUN/firewall-nat6" ] || return 0
    ts_save_table ip6tables nat || return 0
    ts_saved_rules "$RUN/save-ip6tables-nat" nat >"$RUN/rules-nat6" || return 0
    ts_hook nat6 POSTROUTING TSKS_POSTROUTING
}

# tailscaled installs its ts-* chains when it first configures routing and never
# re-adds them. Once the firmware clears them, inbound and forwarded tailnet
# traffic is dropped while the control connection still reports healthy.
# Call after ts_watch_sample and ts_hooks_read. True only when the running
# daemon lost its rules.
ts_netfilter_lost() {
    [ "$ws_ok" = true ] && [ "$ws_state" = Running ] || return 1
    if ts_hook filter INPUT ts-input && ts_hook filter FORWARD ts-forward &&
            ts_hook nat POSTROUTING ts-postrouting; then
        rm -f "$RUN/netfilter-repairs"
        return 1
    fi
    # A restarted daemon has no network map until it reaches the control plane.
    # While the WAN is down, keep the map that still serves traffic inside the LAN.
    ts_wan_connected
}

# Restarting is the supported way to make the daemon install its rules again.
# Only the minute task does it: the firmware may raise several NAT events during
# one rebuild, each before the filter table is replaced, and a restart per event
# would spend every attempt while the rules are still being removed.
# Returns 0 after a successful restart, 1 after a failed one and 2 when it gave
# up: a daemon that never shows its rules must not be restarted every minute.
ts_netfilter_repair() {
    local count
    count=$(cat "$RUN/netfilter-repairs" 2>/dev/null)
    ts_uint "$count" || count=0
    if [ "$count" -ge 3 ]; then
        # Say it once: only a recorded notice is known not to repeat.
        if [ "$count" = 3 ] && { printf '4\n' >"$RUN/netfilter-repairs"; } 2>/dev/null; then
            ts_job_log 'Tailscale 自身的防火墙规则在连续 3 次重启后仍缺失，已停止自动修复；请生成诊断摘要并检查固件防火墙'
        fi
        return 2
    fi
    count=$((count + 1))
    # Fail closed: an attempt that cannot be recorded would never reach the limit.
    { printf '%s\n' "$count" >"$RUN/netfilter-repairs"; } 2>/dev/null &&
        [ "$(cat "$RUN/netfilter-repairs" 2>/dev/null)" = "$count" ] || return 2
    ts_job_log '固件重建防火墙后 Tailscale 自身的规则已丢失，正在重启服务以恢复'
    ts_restart automatic || { ts_fail '恢复 Tailscale 防火墙规则时服务重启失败，请查看诊断摘要'; return 1; }
}

# A tailnet with network flow logs makes a core that uploads no logs turn its
# own connection off and report the health code local-log-config-error.
# LOGS_REQUIRED records that for this identity: "restart" until a start has
# connected again with uploads on, then "1". What a full disk, a directory or
# another program left there instead does not count.
ts_logs_read() {
    LOGS_STATE=
    # Nothing would ever write to a FIFO.
    [ -f "$LOGS_REQUIRED" ] && [ ! -L "$LOGS_REQUIRED" ] || return 0
    { read -r LOGS_STATE <"$LOGS_REQUIRED"; } 2>/dev/null || :
    case $LOGS_STATE in 1|restart) ;; *) LOGS_STATE=;; esac
}
# Replaces the marker whole. Written through a link that was put in its place,
# it would go into another file, such as the identity next to it.
ts_logs_record() {
    [ ! -d "$LOGS_REQUIRED" ] && rm -f "$LOGS_REQUIRED.new" 2>/dev/null &&
        { printf '%s\n' "$1" >"$LOGS_REQUIRED.new" && mv -f "$LOGS_REQUIRED.new" "$LOGS_REQUIRED"; } 2>/dev/null || return 1
    ts_logs_read
    [ "$LOGS_STATE" = "$1" ]
}
# The core turned WantRunning off, so only a manual start connects again. Three
# attempts for each boot: a service that cannot start must not be restarted
# every minute. One that cannot be counted is not made.
ts_logs_restart() {
    local count
    count=$(cat "$RUN/logs-restarts" 2>/dev/null)
    ts_uint "$count" || count=0
    [ "$count" -lt 3 ] || return 1
    count=$((count + 1))
    { printf '%s\n' "$count" >"$RUN/logs-restarts"; } 2>/dev/null &&
        [ "$(cat "$RUN/logs-restarts" 2>/dev/null)" = "$count" ] || return 1
    if ts_restart; then
        # "restart" that cannot be replaced would ask again every minute, so
        # this was the last attempt of this boot.
        if ts_logs_record 1; then rm -f "$RUN/logs-restarts"
        else { printf '3\n' >"$RUN/logs-restarts"; } 2>/dev/null; fi
        return 0
    fi
    [ "$count" -lt 3 ] || ts_fail '恢复日志上传后服务连续 3 次没有启动成功，已停止自动重试；请在插件页面应用设置，或生成诊断摘要查看原因'
    return 1
}

ts_waiting_for_control() {
    local file=$1 ok= state= key= want= logged= health= codes=
    ts_vars @"$file" ok=ok state=backend_state key=have_node_key want=want_running \
        logged=logged_out health=health_available codes=health_codes || return 1
    [ "$ok" = true ] && [ "$state" = NoState ] && [ "$key" = true ] && [ "$want" = true ] &&
        [ "$logged" = false ] && [ "$health" = true ] || return 1
    case $codes in \[*\]) ;; *) return 1;; esac
    # NoState also represents a failed state store. Only accept a known healthy
    # persisted profile while its control map is still unavailable.
    ! printf '%s\n' "$codes" | grep -q '"state-store-health"'
}

# Start the daemon and wait for its LocalAPI. This primitive never edits
# persisted preferences or requests a connection or login. Call ts_config_read
# first: it sets the ports and the compatibility mode.
ts_daemon_start() {
    local pid tries answers taken which
    [ -x "$DATA/current/tailscaled" ] && [ -x "$DATA/current/tailscale" ] || {
        ts_fail '未找到已安装的核心，请重新安装插件'; return 1;
    }
    rm -f "$RUN/manual-stop"
    # Explicit start also handles WAN restoration with an existing daemon.
    # Give control reconnection the same grace as a newly launched process.
    ts_now >"$RUN/started-at"
    # Failures counted before this start are not this start's.
    rm -f "$RUN/watchdog-state"
    if ! ts_pid_alive; then
        rm -f "$SOCKET"
        # tailscaled does not fail on a taken port; it listens on a random one,
        # which the direct-protocol rules do not cover. Its relay does not
        # start while another program holds the relay port's IPv4 socket, and
        # serves IPv4 only while one holds the IPv6 socket.
        if [ "$RELAY" = 1 ]; then answers=$("$HELPER" udp-free "$PORT" "$RELAY_PORT" 2>/dev/null) || answers=
        else answers=$("$HELPER" udp-free "$PORT" 2>/dev/null) || answers=; fi
        taken=${answers%%"
"*}
        which=$(ts_families "$taken")
        if [ -n "$which" ]; then
            printf '%s %s\n' "$PORT" "${taken#busy }" >"$RUN/port-taken"
            ts_job_log "UDP 端口 ${PORT} 的 ${which} 已被其他程序占用，Tailscale 在 ${which} 上会改用随机端口，「直连协议」对它暂时不起作用；请在插件页面换一个端口"
        else
            rm -f "$RUN/port-taken"
        fi
        rm -f "$RUN/relay-port-taken"
        if [ "$RELAY" = 1 ]; then
            case $answers in *"
"*) taken=${answers#*"
"};; *) taken=;; esac
            which=$(ts_families "$taken")
            if [ -n "$which" ]; then
                printf '%s %s\n' "$RELAY_PORT" "${taken#busy }" >"$RUN/relay-port-taken"
                case $taken in
                    *ipv4*) ts_job_log "中继端口 ${RELAY_PORT} 的 ${which} 已被其他程序占用，对等中继无法启动；请在插件页面换一个端口";;
                    *) ts_job_log "中继端口 ${RELAY_PORT} 的 IPv6 已被其他程序占用，对等中继只能经 IPv4 使用；请在插件页面换一个端口";;
                esac
            fi
        fi
        # tailscaled 1.98 and later set the kernel's src_valid_mark to 1, which
        # makes the kernel drop the packets of transparent proxies such as
        # MC2's TPROXY modes. From 1.106 on this variable keeps it as it is;
        # older cores ignore it. An earlier start without it may have left 1.
        if [ "$COMPAT" = 1 ]; then
            { printf '0\n' >"$TSKS_PROC/sys/net/ipv4/conf/all/src_valid_mark"; } 2>/dev/null ||
                ts_job_log '无法把内核参数 src_valid_mark 设为 0，透明代理兼容模式可能不起作用'
            export TS_DEBUG_DISABLE_SRC_VALID_MARK=1
        else
            unset TS_DEBUG_DISABLE_SRC_VALID_MARK
        fi
        # The core uploads no logs of its own unless this tailnet requires
        # them, see ts_logs_read.
        ts_logs_read
        if [ -n "$LOGS_STATE" ]; then unset TS_NO_LOGS_NO_SUPPORT
        else export TS_NO_LOGS_NO_SUPPORT=true; fi
        # The helper redacts credentials while consuming output and rotates a
        # bounded RAM log. Both children close the inherited lifecycle lock.
        rm -f "$RUN/daemon.pipe"
        "$HELPER" fifo "$RUN/daemon.pipe" || { ts_fail '无法准备服务的日志，请检查临时存储空间'; return 1; }
        "$HELPER" log "$RUN/daemon.log" 65536 9>&- <"$RUN/daemon.pipe" >/dev/null 2>&1 &
        printf '%s\n' "$!" >"$RUN/logger.pid"
        "$DATA/current/tailscaled" --state="$STATE" --socket="$SOCKET" --port="$PORT" \
            9>&- </dev/null >"$RUN/daemon.pipe" 2>&1 &
        pid=$!
        unset TS_DEBUG_DISABLE_SRC_VALID_MARK TS_NO_LOGS_NO_SUPPORT
        printf '%s\n' "$pid" >"$RUN/tailscaled.pid"
        ts_job_log '已启动服务，正在检查就绪状态'
    fi
    tries=0
    while [ "$tries" -lt 15 ]; do
        if ts_status_file "$RUN/start-status.json" ok; then break; fi
        tries=$((tries + 1))
        sleep 1
    done
    if [ "$tries" -ge 15 ]; then ts_fail '等待本机服务就绪超时，请查看诊断摘要'; return 1; fi
}

ts_start() {
    local startup=${1:-manual}
    case $startup in manual|automatic) ;; *) return 1;; esac
    ts_config_read || { ts_fail '设置值无效，请在插件页面重新应用设置'; return 1; }
    ts_cron
    # Turning periodic learning off forgets its schedule, so on again it runs
    # at the next minute.
    [ "$APP_CONNECTOR" = 1 ] && [ "$APPC_PERIODIC" = 1 ] || rm -f "$RUN/appc-periodic"
    [ "$ENABLE" = 1 ] || { ts_job_log 'Tailscale 未启用'; return 0; }
    local state want routes= remaining route route_count=0 result rc changed=0 current_connector= relay=off
    local ready_want= ready_state= LOGS_STATE=
    # Keep LAN devices off remote routes before the daemon can install any.
    # The firewall apply below completes the rules. Without the LAN settings
    # nothing would keep them off, so nothing starts.
    if [ "$LAN_ROUTES" = 0 ]; then
        if ts_lan; then
            LAN6_NAT=1
            ts_lan_rules || :
        elif [ "$ACCEPT" = 1 ]; then
            ts_fail '局域网地址或子网掩码无效，请检查路由器局域网设置'
            return 1
        fi
    fi
    ts_daemon_start || return 1
    # The ready sample holds the state before this start changes anything.
    ts_vars @"$RUN/start-status.json" current_connector=app_connector.advertise \
        ready_want=want_running ready_state=backend_state || :
    if [ "$ADVERTISE" = 1 ]; then
        ts_lan || { ts_fail '局域网地址或子网掩码无效，请检查路由器局域网设置'; return 1; }
        routes=$LAN_CIDR; route_count=1
    fi
    if [ "$CUSTOM" = 1 ]; then
        remaining=$CUSTOM_ROUTES
        while [ -n "$remaining" ]; do
            route=${remaining%%,*}
            case $remaining in *,*) remaining=${remaining#*,};; *) remaining=;; esac
            case ,$routes, in *,"$route",*) continue;; esac
            routes=${routes:+$routes,}$route
            route_count=$((route_count + 1))
        done
    fi
    # One helper edit writes every managed preference. The updater is turned
    # off in the same edit: cores built without it refuse every edit while a
    # saved Apply=true remains.
    [ "$RELAY" = 0 ] || relay=$RELAY_PORT
    result=$("$HELPER" apply-prefs "$SOCKET" "$routes" "$EXIT_NODE" "$APP_CONNECTOR" "$ACCEPT" "$ACCEPT_DNS" "$relay" 2>/dev/null) &&
        rc=0 || rc=$?
    case $rc in
        0) ;;
        3) ts_fail '无法读取核心当前的设置，未应用设置'; return 1;;
        # tailscaled checked the merged preferences and gave its reason.
        5) ts_fail "Tailscale 拒绝了这组设置，没有做任何改动：${result#refused }"; return 1;;
        *) ts_fail '无法应用 Tailscale 设置，请检查本机服务状态'; return 1;;
    esac
    case $result in
        'keep '*) ;;
        'set '*) changed=1;;
        *) ts_fail '无法确认 Tailscale 设置的结果，请查看诊断摘要'; return 1;;
    esac
    # RUN/relay-on marks a relay port written to the core; the firewall opens
    # it only then.
    case ${result#* } in
        on) rm -f "$RUN/relay-closed" "$RUN/relay-foreign"; ts_empty "$RUN/relay-on" || return 1;;
        off) rm -f "$RUN/relay-on" "$RUN/relay-foreign";;
        unsupported)
            rm -f "$RUN/relay-on" "$RUN/relay-foreign"
            [ "$RELAY" = 0 ] || ts_job_log '当前核心不支持对等中继，需要 1.86 或更新的核心；设置已保存，更新核心后生效';;
        *) ts_fail '无法确认 Tailscale 设置的结果，请查看诊断摘要'; return 1;;
    esac
    want=$ready_want; state=$ready_state
    if [ "$startup" = manual ] && { [ "$want" != true ] || [ "$state" = NeedsLogin ]; }; then
        ts_bound 15 "$HELPER" connect "$SOCKET" >/dev/null 2>&1 || {
            ts_fail '无法发起连接或登录，请查看诊断摘要'; return 1;
        }
    fi
    ts_firewall_apply || { ts_fail '防火墙设置失败，请检查防火墙状态和诊断摘要'; return 1; }
    state=
    ts_status_vars "$RUN/start-status.json" state=backend_state || { ts_fail '无法读取启动后的服务状态，请查看诊断摘要'; return 1; }
    case $state in NeedsLogin|NeedsMachineAuth) ts_job_log '需要登录或设备授权，请前往插件页面完成授权';;
        Running|Starting|Stopped) ts_job_log '服务设置已应用';;
        NoState)
            ts_waiting_for_control "$RUN/start-status.json" || {
                ts_fail '本机服务尚未就绪，无法确认状态存储和连接意图'; return 1;
            }
            ts_job_log '本机服务已就绪，等待控制面同步';;
        *) ts_fail '本机服务状态异常，请查看诊断摘要'; return 1;; esac
    # This start launched the daemon with uploads on and connected it: nothing
    # is left for the minute task to do about them.
    [ "$startup:$LOGS_STATE" != manual:restart ] || ts_logs_record 1 || :
    # A connector this start turned on, or whose routes it wrote, learns now.
    if [ "$APP_CONNECTOR" = 1 ] && { [ "$changed" = 1 ] || [ "$current_connector" != true ]; }; then
        ts_appc_prime
    fi
    [ "$route_count" = 0 ] || ts_job_log "已宣告 $route_count 条网段：${routes}；请在管理控制台批准"
}

# Self queries are best effort: DNS policy and control-plane propagation may
# delay learning, but neither should roll back an otherwise healthy startup.
ts_appc_prime() {
    local file="$RUN/appc-prime.$$" assigned= primed= learned= wildcards= denied=
    if ! ts_bound 20 "$HELPER" appc-prime "$SOCKET" >"$file" 2>/dev/null; then
        rm -f "$file"
        ts_job_log '应用连接器：自查暂未完成，将在设备访问所分配域名时学习'
        return 0
    fi
    ts_vars @"$file" assigned=assigned primed=primed learned=learned wildcards=wildcards denied=denied || :
    rm -f "$file"
    if ! ts_uint "$assigned" || ! ts_uint "$primed" || ! ts_uint "$learned" || ! ts_uint "$wildcards"; then
        ts_job_log '应用连接器：无法读取自查结果，请查看诊断摘要'
        return 0
    fi
    if [ "$denied" = true ]; then
        ts_job_log '应用连接器：本机查询被访问控制拒绝，将在设备访问这些域名时学习'
    elif [ "$assigned" = 0 ]; then
        ts_job_log '应用连接器：后台未给本机分配应用'
    else
        ts_job_log "应用连接器：已分配 $assigned 个域名，已学习 $learned 个地址"
        if [ "$primed" -lt "$((assigned - wildcards))" ]; then
            ts_job_log '应用连接器：部分域名尚未完成自查，将在设备访问这些域名时继续学习'
        fi
        [ "$wildcards" = 0 ] || ts_job_log '应用连接器：通配域名需要设备查询后才能学习'
    fi
}

ts_stop() {
    local pid tries=0
    # A restart keeps the minute task: it is what tries again when the start
    # fails or never comes.
    [ "${TS_RESTARTING:-0}" = 1 ] || { which cru >/dev/null 2>&1 && cru d tailscale_watchdog >/dev/null 2>&1; }
    # Lifecycle stops do not call logout/down or edit persisted WantRunning.
    if ts_pid_alive; then
        pid=$(cat "$RUN/tailscaled.pid")
        kill "$pid" 2>/dev/null || :
        # An ended daemon has let go of its port and socket, even before its
        # parent reaps it; only one that still runs is waited for.
        while ts_pid_matches "$pid" && [ "$tries" -lt 10 ]; do sleep 1; tries=$((tries + 1)); done
        if kill -0 "$pid" 2>/dev/null && ts_pid_alive; then kill -KILL "$pid" 2>/dev/null || :; fi
    fi
    rm -f "$RUN/tailscaled.pid" "$RUN/logger.pid" "$RUN/daemon.pipe" "$SOCKET" "$RUN/port-taken" \
        "$RUN/relay-port-taken" "$RUN/relay-on" "$RUN/relay-closed" "$RUN/relay-foreign" "$RUN/daemon-fds"
    ts_firewall_remove
    ts_job_log '服务已停止，连接身份已保留'
}

ts_restart() { local TS_RESTARTING=1; ts_stop && ts_start "$@"; }

ts_watch_read() {
    WD_FAILURES=0; WD_CONTROL=0; WD_LAST=0; WD_HISTORY=
    local key value
    if [ -f "$RUN/watchdog-state" ]; then
        while IFS='=' read -r key value; do
            ts_uint "$value" || continue
            case $key in failures) WD_FAILURES=$value;; control_since) WD_CONTROL=$value;; esac
        done <"$RUN/watchdog-state"
    fi
    if [ -f "${STATE%/*}/watchdog-ledger" ]; then
        while IFS= read -r value; do
            ts_uint "$value" || continue
            if [ "$value" -le "$NOW" ] && [ "$((NOW - value))" -lt 86400 ]; then
                WD_HISTORY="$WD_HISTORY $value"
            fi
            [ "$value" -le "$WD_LAST" ] || WD_LAST=$value
        done <"${STATE%/*}/watchdog-ledger"
    fi
    WD_COUNT=0
    for value in $WD_HISTORY; do WD_COUNT=$((WD_COUNT + 1)); done
}

# Adds this attempt to the ledger. One that is not recorded would not count
# towards the limit. As in ts_logs_record, nothing is written through what is
# left under the temporary name.
ts_watch_record() {
    local ledger="${STATE%/*}/watchdog-ledger" stamp lines=
    for stamp in $WD_HISTORY "$NOW"; do lines="$lines$stamp
"; done
    [ ! -d "$ledger" ] && rm -f "$ledger.new" 2>/dev/null && { printf '%s' "$lines" >"$ledger.new"; } 2>/dev/null &&
        chmod 600 "$ledger.new" && mv -f "$ledger.new" "$ledger"
}

ts_watch_save() {
    printf 'failures=%s\ncontrol_since=%s\n' "$WD_FAILURES" "$WD_CONTROL" >"$RUN/watchdog-state.new" &&
        mv -f "$RUN/watchdog-state.new" "$RUN/watchdog-state"
}

ts_wan_connected() {
    local primary connected link
    primary=$(nvram get wan_primary 2>/dev/null)
    case $primary in 0|1) ;; *) primary=0;; esac
    connected=$(nvram get "wan${primary}_state_t" 2>/dev/null)
    link=$(nvram get "wan${primary}_link" 2>/dev/null)
    [ "$connected" = 2 ] && [ "$link" != 0 ]
}

ts_wan_healthy() {
    local code
    ts_wan_connected || return 1
    # Requires a successful validated HTTPS response, not just carrier or ping.
    # /key is the public control-key endpoint (HTTPS 200), without credentials.
    code=$(curl --noproxy '*' -fsS -o /dev/null -w '%{http_code}' --connect-timeout 4 --max-time 8 \
        --proto '=https' --tlsv1.2 https://controlplane.tailscale.com/key 2>/dev/null) || return 1
    [ "$code" = 200 ]
}

ts_watch_confirm() {
    local kind=$1 ok=false state= want= logged= sync= monitoring= online= health=
    if ts_status_vars "$RUN/watchdog-confirm.json" ok=ok state=backend_state want=want_running logged=logged_out \
            sync=sync_enabled monitoring=monitoring_available online=online health=health_codes; then
        case $state in NeedsLogin|NeedsMachineAuth|Stopped) WD_FAILURES=0; WD_CONTROL=0; ts_watch_save; return 1;; esac
        if [ "$want" = false ] || [ "$logged" = true ] || [ "$sync" = false ]; then
            WD_FAILURES=0; WD_CONTROL=0; ts_watch_save; return 1
        fi
    fi
    if [ "$kind" = service ]; then
        if [ "$ok" = true ] && ts_pid_alive; then
            WD_FAILURES=0; WD_CONTROL=0; ts_watch_save; return 1
        fi
        return 0
    fi
    if [ "$ok" = true ] && ts_pid_alive; then
        if [ "$monitoring" = true ] && { [ "$online" = false ] || printf '%s' "$health" | grep -q '"mapresponse-timeout"'; }; then
            ts_wan_healthy
            return $?
        fi
    fi
    WD_CONTROL=0; ts_watch_save
    return 1
}

# Keeps the plugin rules matching the daemon's addresses and the live tables,
# independently of automatic service recovery. LISTED is 1 after ts_hooks_read.
ts_firewall_maintenance() {
    local sample=$1 listed=$2 reason= retries relay= relay_change= foreign foreign_before= foreign_change=0
    [ "$ws_ok" = true ] || return 0
    case $ws_ips in ''|'[]'|null) ;; *)
        # This completes address-dependent setup after login or an address change.
        [ "$ws_ips" = "$fw_applied" ] || reason='已根据当前 Tailscale 地址刷新防火墙规则';;
    esac
    [ ! -f "$RUN/nat-pending" ] || [ -n "$reason" ] || reason='已在防火墙重建后刷新插件规则'
    # A relay the core stopped, such as when the control plane turns it off,
    # must not leave its port open to whichever program takes it next. The
    # port opens again once the relay listens. Unknown counts as neither. A
    # relay the core was given another port for, such as with its CLI, does
    # not listen on the port the plugin opens; the core's preferences tell
    # its port even where it cannot tell whether the relay listens.
    if [ -f "$RUN/relay-on" ]; then
        relay=$ws_relay
        case $ws_relay_port in ''|null) ;; *) [ "$ws_relay_port" = "$RELAY_PORT" ] || relay=false;; esac
        case $relay in
            false) if [ ! -f "$RUN/relay-closed" ]; then
                    relay_change=close
                    ts_empty "$RUN/relay-closed" || return 1
                    [ -n "$reason" ] || reason='对等中继没有在插件设置的端口上监听，已暂停放行中继端口'
                fi;;
            true) if [ -f "$RUN/relay-closed" ]; then
                    relay_change=open
                    rm -f "$RUN/relay-closed"
                    [ -n "$reason" ] || reason='对等中继恢复监听，已重新放行中继端口'
                fi;;
        esac
        # A family in which another program holds the relay port now gets no
        # relay rule, as one held when the daemon started gets none: the relay
        # may have bound the port again without that family, as tailscaled
        # does when only its IPv6 socket fails.
        if foreign=$(ts_udp_foreign "$RELAY_PORT"); then
            [ -z "$foreign" ] || foreign="$RELAY_PORT $foreign"
            foreign_before=$(cat "$RUN/relay-foreign" 2>/dev/null)
            if [ "$foreign" != "$foreign_before" ]; then
                foreign_change=1
                if [ -n "$foreign" ]; then
                    printf '%s\n' "$foreign" >"$RUN/relay-foreign" || return 1
                    [ -n "$reason" ] || reason="中继端口 ${RELAY_PORT} 的 $(ts_families "busy ${foreign#* }") 被其他程序占用，已停止在这里放行中继端口"
                else
                    rm -f "$RUN/relay-foreign"
                    [ -n "$reason" ] || reason='中继端口不再被其他程序占用，已恢复中继端口的规则'
                fi
            fi
        fi
    fi
    if [ -z "$reason" ] && [ "$listed" = 1 ] && ! ts_plugin_hooks_present; then
        reason='插件防火墙规则已被固件重建清除，已重新应用'
    fi
    # A new IPv6 prefix may reach the LAN after the WAN's NAT event.
    if [ -z "$reason" ] && ts_lan6_changed; then
        reason='已根据局域网 IPv6 地址刷新防火墙规则'
    fi
    # No firmware rebuild touches policy rules, but another program may.
    if [ -z "$reason" ] && ts_lan_rules_changed; then
        reason='局域网设备的路由规则被其他程序改动，已重新应用'
    fi
    # A refresh that met a failure which may pass is tried again, three times
    # after each refresh at most; the refresh logged the failure.
    if [ -z "$reason" ] && retries=$(cat "$RUN/firewall-retry" 2>/dev/null) && ts_uint "$retries" && [ "$retries" -lt 3 ]; then
        TS_FIREWALL_RETRIES=$((retries + 1))
        reason=retry
    fi
    [ -n "$reason" ] || return 0
    # Reuse the sample instead of issuing another LocalAPI request. The relay
    # marker is what the apply reads; a failed apply puts it back, so the next
    # minute sees the change again and retries.
    if ! ts_firewall_apply "$sample"; then
        case $relay_change in
            close) rm -f "$RUN/relay-closed";;
            open) ts_empty "$RUN/relay-closed";;
        esac
        if [ "$foreign_change" = 1 ]; then
            if [ -n "$foreign_before" ]; then printf '%s\n' "$foreign_before" >"$RUN/relay-foreign"
            else rm -f "$RUN/relay-foreign"; fi
        fi
        return 1
    fi
    if [ "$reason" != retry ]; then ts_job_log "$reason"
    elif [ ! -f "$RUN/firewall-retry" ]; then ts_job_log '已补上之前未能设置的防火墙规则'
    fi
}

# Periodic learning repeats the self query every 30 minutes, so learned
# addresses follow DNS changes even when no device asks this connector.
# RUN/appc-periodic keeps the schedule, the last reported count and notice.
ts_appc_periodic() {
    local sample=$1 file="$RUN/appc-periodic" result="$RUN/appc-periodic.$$" now last=0 reported= notice=
    local key value assigned= primed= learned= wildcards= denied=
    if [ "$APP_CONNECTOR" != 1 ] || [ "$APPC_PERIODIC" != 1 ]; then rm -f "$file"; return 0; fi
    [ "$ws_state" = Running ] || return 0
    now=$(ts_now)
    ts_uint "$now" || return 0
    if [ -f "$file" ]; then
        while IFS='=' read -r key value; do
            case $key in
                at) ! ts_uint "$value" || last=$value;;
                learned) ! ts_uint "$value" || reported=$value;;
                notice) case $value in failed|denied) notice=$value;; esac;;
            esac
        done <"$file"
    fi
    # A clock set backwards must not postpone learning by the same amount.
    if [ "$last" != 0 ] && [ "$now" -ge "$last" ] && [ "$((now - last))" -lt 1800 ]; then return 0; fi
    if ts_bound 20 "$HELPER" appc-prime "$SOCKET" >"$result" 2>/dev/null; then
        ts_vars @"$result" assigned=assigned primed=primed learned=learned wildcards=wildcards denied=denied || :
    fi
    rm -f "$result"
    if ! ts_uint "$assigned" || ! ts_uint "$primed" || ! ts_uint "$learned" || ! ts_uint "$wildcards"; then
        assigned=
    elif [ "$denied" != true ] && [ "$assigned" -gt "$wildcards" ] && [ "$primed" = 0 ]; then
        # Exact domains were queried, but no answer taught the connector.
        assigned=
    fi
    if [ -z "$assigned" ]; then
        [ "$notice" = failed ] || ts_job_log '应用连接器：定期学习暂未完成，30 分钟后重试'
        notice=failed
    elif [ "$denied" = true ]; then
        [ "$notice" = denied ] || ts_job_log '应用连接器：定期学习的查询被访问控制拒绝，30 分钟后重试'
        notice=denied
    else
        notice=
        # Only exact domains are queried; with none, the count was not read.
        if [ "$assigned" -gt "$wildcards" ]; then
            [ "$learned" = "$reported" ] || ts_job_log "应用连接器：定期学习完成，已学习 $learned 个地址"
            reported=$learned
        fi
    fi
    { printf 'at=%s\nlearned=%s\nnotice=%s\n' "$now" "$reported" "$notice" >"$file.new" &&
        mv -f "$file.new" "$file"; } 2>/dev/null || rm -f "$file.new"
}

# Reads every field of the minute sample that the minute task uses, and the
# addresses the firewall was last applied for, with one helper start.
# Samples LocalAPI into FILE and reads what the watchdog checks.
ts_watch_sample() {
    ws_ok= ws_state= ws_want= ws_logged= ws_sync= ws_monitoring= ws_online= ws_health= ws_ips= ws_relay= ws_relay_port= fw_applied=
    ts_status_vars "$1" ws_ok=ok ws_state=backend_state ws_want=want_running ws_logged=logged_out \
            ws_sync=sync_enabled ws_monitoring=monitoring_available ws_online=online ws_health=health_codes \
            ws_ips=ips ws_relay=relay.listening ws_relay_port=relay.port \
        @"$RUN/firewall-status.json" fw_applied=ips
}

ts_watchdog_run() {
    # Only explicit lifecycle/core operations recover interrupted transactions.
    # A cron tick must not race or consume recovery budget for a pending update.
    [ ! -e "$DATA/update.txn" ] && [ ! -L "$DATA/update.txn" ] || return 0
    # Read on its own: a submission cut short after it saved "off" left the
    # service running, and may have left the other settings invalid.
    ENABLE=$(ts_read_bool tailscale_enable 0) || return 1
    if [ "$ENABLE" != 1 ]; then
        ! ts_pid_alive || ts_stop
        return 0
    fi
    ts_config_read || return 1
    [ ! -f "$RUN/manual-stop" ] || return 0
    local sampled=0 listed=0 repair LOGS_STATE=
    # Restoring log uploads corrects a setting: neither the recovery switch nor
    # its budget applies. An earlier attempt that was cut short or failed comes
    # first, since the daemon may not even run.
    ts_logs_read
    if [ "$LOGS_STATE" = restart ] && ts_logs_restart; then return 0; fi
    if ts_watch_sample "$RUN/watchdog-status.json"; then
        # A demand that cannot be recorded would restart the service every
        # minute, so it restarts nothing.
        case $LOGS_STATE:$ws_health in :*'"local-log-config-error"'*)
            if ts_logs_record restart; then
                ts_job_log '这个 Tailnet 开启了网络流日志，设备不上传日志就不能连接；已恢复日志上传，正在重启服务'
                ts_logs_restart
                return
            fi;;
        esac
        sampled=1
        ! ts_hooks_read || listed=1
        if [ "$listed" = 1 ] && ts_netfilter_lost "$RUN/watchdog-status.json"; then
            ts_netfilter_repair; repair=$?
            # The restart applied every rule again and made this sample stale.
            [ "$repair" = 2 ] || return "$repair"
        fi
        ts_firewall_maintenance "$RUN/watchdog-status.json" "$listed" || ts_job_log '刷新防火墙规则失败，将在后续检查中重试'
        ts_appc_periodic "$RUN/watchdog-status.json"
    fi
    [ "$WATCHDOG" = 1 ] || return 0
    NOW=$(ts_now)
    ts_uint "$NOW" || return 1
    ts_watch_read
    local started ok trigger=0 reason=
    started=$(cat "$RUN/started-at" 2>/dev/null)
    if ! ts_uint "$started"; then
        # A lost RAM directory should grant boot grace once, not on each tick.
        printf '%s\n' "$NOW" >"$RUN/started-at"
        return 0
    fi
    if [ "$NOW" -lt "$started" ] || [ "$((NOW - started))" -lt 180 ]; then return 0; fi
    if [ "$sampled" = 1 ]; then
        ok=$ws_ok
        # Login, pending approval and explicit CLI down are deliberate states.
        case $ws_state in NeedsLogin|NeedsMachineAuth|Stopped) WD_FAILURES=0; WD_CONTROL=0; ts_watch_save; return 0;; esac
        if [ "$ws_want" = false ] || [ "$ws_logged" = true ] || [ "$ws_sync" = false ]; then WD_FAILURES=0; WD_CONTROL=0; ts_watch_save; return 0; fi
    else ok=false; fi
    if [ "$ok" != true ] || ! ts_pid_alive; then
        [ "$WD_FAILURES" -ge 3 ] || WD_FAILURES=$((WD_FAILURES + 1))
        WD_CONTROL=0
        [ "$WD_FAILURES" -lt 3 ] || { trigger=service; reason='local service unavailable'; }
    else
        WD_FAILURES=0
        if [ "$ws_monitoring" = true ] && { [ "$ws_online" = false ] || printf '%s' "$ws_health" | grep -q '"mapresponse-timeout"'; }; then
            [ "$WD_CONTROL" -gt 0 ] || WD_CONTROL=$NOW
            if [ "$NOW" -ge "$WD_CONTROL" ] && [ "$((NOW - WD_CONTROL))" -ge 600 ]; then
                trigger=control; reason='control connection unavailable with healthy WAN'
            fi
        else WD_CONTROL=0; fi
    fi
    ts_watch_save
    [ "$trigger" != 0 ] || return 0
    # Clock rollback fails closed. Budget is reserved before restarting so a
    # crash/reboot cannot cause an uncounted recovery loop. Flash writes happen
    # only on a real recovery attempt (maximum two in any rolling 24h).
    [ "$NOW" -ge "$WD_LAST" ] && [ "$((NOW - WD_LAST))" -ge 1800 ] && [ "$WD_COUNT" -lt 2 ] || return 0
    # The service may recover while the probe is running. Require a fresh local
    # sample immediately before spending recovery budget or touching the daemon.
    ts_watch_confirm "$trigger" || return 0
    ts_watch_record || return 1
    WD_FAILURES=0; WD_CONTROL=0; ts_watch_save
    ts_job_log "自动恢复尝试，原因：$reason"
    # The daemon restores its persisted connection intent. Automatic recovery
    # must not turn an explicit down/logout into a new connection request.
    ts_restart automatic
}

# True when VERSION, such as 1.106.3, is MAJOR.MINOR or later.
ts_version_at_least() {
    local major minor
    case $1 in [0-9]*.[0-9]*.[0-9]*) ;; *) return 1;; esac
    major=${1%%.*}; minor=${1#*.}; minor=${minor%%.*}
    case $major$minor in *[!0-9]*) return 1;; esac
    [ "${#major}" -le 4 ] && [ "${#minor}" -le 4 ] || return 1
    [ "$major" -gt "$2" ] || { [ "$major" -eq "$2" ] && [ "$minor" -ge "$3" ]; }
}

# Prints the kB of memory the daemon and its log process hold, or null when
# the daemon is not running. UPX unpacks a program into private memory, so all
# of it counts. The log process's ID may belong to another process by now, even
# to another helper, so its command line is checked.
ts_memory_kb() {
    local pid= logger=
    { read -r pid <"$RUN/tailscaled.pid"; } 2>/dev/null && ts_pid_matches "$pid" && [ -r "$TSKS_PROC/$pid/status" ] ||
        { printf null; return; }
    set -- "$TSKS_PROC/$pid/status"
    if { read -r logger <"$RUN/logger.pid"; } 2>/dev/null && ts_uint "$logger" && [ -r "$TSKS_PROC/$logger/status" ]; then
        case $(tr '\000' ' ' <"$TSKS_PROC/$logger/cmdline" 2>/dev/null) in
            "$HELPER log $RUN/daemon.log "*) set -- "$@" "$TSKS_PROC/$logger/status";;
        esac
    fi
    awk '
        /^VmRSS:/ && $2 ~ /^[0-9]+$/ { total += $2; if (FILENAME == ARGV[1]) daemon = 1 }
        END { print (daemon ? total : "null") }' "$@" 2>/dev/null
}

ts_status_json() {
    local file="$RUN/status-query.$$" backend= online= codes= messages=
    local auth= monitoring= version= version_long= installed= available= rollback=false error= now statusok=
    local routes='{"advertised":[],"primary":[]}' app_connector='{"advertise":null,"tags":[],"assigned_domains":[],"wildcards":0,"learned":{},"learned_total":0,"error":"local_api_unavailable"}'
    local installed_build= available_build= update_available=false previous= previous_build= current_target= offered_target= available_arch=
    local cleanup=false keep arch= relay_port= relay_listening= relay_sessions= svm= ips= rx= tx= traffic=null memory
    local compat_supported=null relay_supported=null
    if ! ts_config_read; then
        # One setting that is invalid or unreadable says nothing about the
        # others: the service may well be running.
        error=invalid_configuration
        ENABLE=$(ts_read_bool tailscale_enable 0) || ENABLE=
        WATCHDOG=$(ts_read_bool tailscale_watchdog_enable 1) || WATCHDOG=
        COMPAT=$(ts_read_bool tailscale_proxy_compat 1) || COMPAT=
        RELAY=$(ts_read_bool tailscale_relay_enable 0) || RELAY=
    fi
    rm -f "$file"
    # One helper start samples LocalAPI and reads the core records. A field the
    # sample lacks reads as empty; the checks below fill in what the page
    # needs. Without a sample the core records are still read.
    set -- @"$DATA/current/descriptor.json" installed=version installed_build=build arch=arch \
        @"$DATA/available.json" available=version available_build=build available_arch=arch \
        @"$DATA/previous/descriptor.json" previous=version previous_build=build
    if ! ts_status_vars "$file" statusok=ok backend=backend_state online=online codes=health_codes \
            messages=health_messages auth=auth_url monitoring=monitoring_available version=version \
            version_long=version_long routes=routes app_connector=app_connector relay_port=relay.port \
            relay_listening=relay.listening relay_sessions=relay.sessions ips=ips "$@"; then
        backend=Unavailable
        [ -n "$error" ] || error=local_api_unavailable
        ts_vars "$@" || :
    fi
    rm -f "$file"
    [ "$statusok" = true ] || [ -n "$error" ] || error=local_api_unavailable
    case $online in true|false|null) ;; *) online=null;; esac
    case $monitoring in true|false) ;; *) monitoring=false;; esac
    [ -n "$codes" ] || codes='[]'
    [ -n "$messages" ] || messages='[]'
    case $arch in arm|arm64) ;; *) arch=;; esac
    [ -n "$version" ] || version=$installed
    # The compatibility mode needs 1.106, the relay 1.86; unknown without a version.
    if [ -n "$version" ]; then
        compat_supported=false; relay_supported=false
        ! ts_version_at_least "$version" 1 106 || compat_supported=true
        ! ts_version_at_least "$version" 1 86 || relay_supported=true
    fi
    svm=$(ts_sysctl net/ipv4/conf/all/src_valid_mark) || svm=null
    case $svm in [0-9]) ;; *) svm=null;; esac
    case $relay_port in [1-9]*) case $relay_port in *[!0-9]*) relay_port=null;; esac;; *) relay_port=null;; esac
    case $relay_listening in true|false) ;; *) relay_listening=null;; esac
    case $relay_sessions in 0|[1-9]*) case $relay_sessions in *[!0-9]*) relay_sessions=null;; esac;; *) relay_sessions=null;; esac
    case $ips in '['*']') ;; *) ips='[]';; esac
    # The counters of tailscaled's device; it makes a new one when it starts.
    # read keeps a last line that lacks its newline while reporting the end of
    # the file.
    read -r rx 2>/dev/null <"$TSKS_SYSFS/class/net/tailscale0/statistics/rx_bytes" || :
    read -r tx 2>/dev/null <"$TSKS_SYSFS/class/net/tailscale0/statistics/tx_bytes" || :
    if ts_counter "$rx" && ts_counter "$tx"; then traffic="{\"rx\":$rx,\"tx\":$tx}"; fi
    ts_lan || LAN_CIDR=
    memory=$(ts_memory_kb)
    ts_uint "$memory" || memory=null
    # This library only declares functions. Reuse the updater's pointer
    # validation and compare the exact version/build/architecture target.
    if [ -f "$KSROOT/scripts/tailscale_core_lib.sh" ]; then
        . "$KSROOT/scripts/tailscale_core_lib.sh"
        current_target=$(ts_core_target "$DATA/current") || current_target=
        [ -z "$current_target" ] || ! ts_core_stale "$current_target" || cleanup=true
        # Until 3.7.0 a rollback left the newer core as the previous one.
        [ ! -x "$DATA/previous/tailscaled" ] ||
            ! ts_core_older "$previous" "$previous_build" "$installed" "$installed_build" || rollback=true
    fi
    # An unreadable preference keeps the old core: never delete on doubt.
    keep=$(ts_read_bool tailscale_core_keep_previous 1) || keep=1
    case $available:$available_build in *[!0-9.r:]*) current_target=;; esac
    if [ -n "$current_target" ] && printf '%s\n' "$available" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' &&
        printf '%s\n' "$available_build" | grep -Eq '^r[1-9][0-9]*$'; then
        case $available_arch in arm|arm64)
            if [ "$available_arch" = "$arch" ]; then
                offered_target=cores/$available-$available_build-$available_arch
                [ "$current_target" = "$offered_target" ] || update_available=true
            fi
            ;;
        esac
    fi
    # A nonempty offer with update_available=false means the exact current
    # target. Hide an invalid/uncomparable cache rather than label it equal.
    [ -n "$offered_target" ] || { available=; available_build=; }
    NOW=$(ts_now); ts_watch_read
    local last=
    [ "$WD_LAST" = 0 ] || last=$WD_LAST
    printf '{"schema":1,"enabled":%s,"plugin_version":"3.7.0","core_version":%s,"backend_state":%s,"online":%s,"health_codes":%s,"health_messages":%s,"auth_url":%s,"monitoring_available":%s,"watchdog":{"enabled":%s,"last_recovery":%s,"count_24h":%s},"core":{"installed":%s,"installed_build":%s,"available":%s,"available_build":%s,"update_available":%s,"previous":%s,"previous_build":%s,"can_rollback":%s,"can_cleanup":%s,"keep_previous":%s,"arch":%s}' \
        "$(ts_bool "$ENABLE")" "$(ts_quote "$version")" "$(ts_quote "$backend")" "$online" "$codes" "$messages" "$(ts_quote "$auth")" "$monitoring" "$(ts_bool "$WATCHDOG")" "$(ts_quote "$last")" "$WD_COUNT" "$(ts_quote "$installed")" "$(ts_quote "$installed_build")" "$(ts_quote "$available")" "$(ts_quote "$available_build")" "$update_available" "$(ts_quote "$previous")" "$(ts_quote "$previous_build")" "$rollback" "$cleanup" "$(ts_bool "$keep")" "$(ts_quote "$arch")"
    printf ',"core_version_long":%s,"routes":%s,"app_connector":%s' "$(ts_quote "$version_long")" "$routes" "$app_connector"
    printf ',"proxy_compat":{"enabled":%s,"supported":%s,"src_valid_mark":%s},"relay":{"enabled":%s,"supported":%s,"port":%s,"listening":%s,"sessions":%s}' \
        "$(ts_bool "$COMPAT")" "$compat_supported" "$svm" "$(ts_bool "$RELAY")" "$relay_supported" \
        "$relay_port" "$relay_listening" "$relay_sessions"
    printf ',"ips":%s,"traffic":%s,"lan":%s,"memory_kb":%s' "$ips" "$traffic" "$(ts_quote "$LAN_CIDR")" "$memory"
    [ -z "$error" ] || printf ',"error":%s' "$(ts_quote "$error")"
    printf '}\n'
}

ts_parse_request() {
    ID=
    if ts_job_id "${1:-}"; then ID=$1; shift; fi
    ACTION=${1:-}
}

# Checks with one helper start that no other program holds the ports given as
# LABEL PORT pairs, at most two. Otherwise fails the job and names the port.
ts_ports_free() {
    local answers answer label port sep
    [ "$#" != 0 ] || return 0
    if [ "$#" = 2 ]; then answers=$("$HELPER" udp-free "$2" 2>/dev/null) || answers=
    else answers=$("$HELPER" udp-free "$2" "$4" 2>/dev/null) || answers=; fi
    while [ "$#" -ge 2 ]; do
        label=$1 port=$2
        shift 2
        answer=${answers%%"
"*}
        answers=${answers#*"
"}
        case $answer in
            free) ;;
            'busy ipv4'|'busy ipv6'|'busy ipv4 ipv6')
                ts_job_log "$label $port 已被其他程序占用"
                ts_job_write failed configuration "$label $port 已被其他程序占用，未应用设置；请换一个端口"
                return 1;;
            *)
                case $label in [A-Za-z]*) sep=' ';; *) sep=;; esac
                ts_job_log "无法检查$sep$label $port 是否被占用"
                ts_job_write failed configuration "无法检查$sep$label $port 是否被占用，未应用设置；请稍后重试"
                return 1;;
        esac
    done
}

# Fails the job when another program holds a port that a submission of BITS,
# a changed PORT and a changed RELAY_PORT newly gives the service: a changed
# UDP port, or the relay port when the relay is turned on or moved. tailscaled
# would quietly listen on a random port instead of a taken one, and its relay
# would not start. A port the saved settings give the service is not checked:
# its daemon holds it.
ts_new_ports_free() {
    local bits=$1 port=$2 relay_port=$3 relay held
    ts_saved_ports
    relay=${bits#?????????????}
    held=" $SAVED_PORT "
    [ "$SAVED_RELAY" = 0 ] || held="$held$SAVED_RELAY_PORT "
    relay_port=${relay_port:-$SAVED_RELAY_PORT}
    set --
    if [ -n "$port" ]; then
        case $held in *" $port "*) ;; *) set -- "UDP 端口" "$port";; esac
    fi
    if [ "$relay" = 1 ]; then
        [ -n "$relay_port" ] || {
            ts_job_log '无法读取已保存的中继端口'
            ts_job_write failed configuration '无法读取已保存的中继端口，未应用设置；请重试，或填写新的端口'
            return 1
        }
        case $held in *" $relay_port "*) ;; *) set -- "$@" 中继端口 "$relay_port";; esac
    fi
    ts_ports_free "$@"
}

ts_mutation() {
    local action=$1 rc=0 bits= routes= port= relay_port= relay
    local old_running=0 old_manual=0 patience=0 TS_LOCK_WAITED=0
    if [ "$action" = web_submit ]; then
        # The page sends its fourteen switches and the route list, then a port
        # only when it changed: the UDP port, and the relay port after it. "-"
        # stands for an unchanged UDP port before the relay port.
        if [ "$#" -lt 3 ] || [ "$#" -gt 5 ] || ! ts_bits_valid "$2"; then
            ts_reply '{"accepted":false,"error":"invalid_config_snapshot"}'
            return 1
        fi
        bits=$2
        if ! ts_routes_validate "$3"; then
            ts_reply "{\"accepted\":false,\"error\":\"invalid_custom_routes\",\"detail\":$(ts_quote "$ROUTES_DETAIL")}"
            return 1
        fi
        routes=$ROUTES_VALUE
        if [ "$#" -ge 4 ] && [ "$4" != - ]; then
            if ! ts_port_valid "$4"; then
                ts_reply '{"accepted":false,"error":"invalid_port"}'
                return 1
            fi
            port=$4
        fi
        if [ "$#" = 5 ] && [ "$5" != - ]; then
            if ! ts_port_valid "$5"; then
                ts_reply '{"accepted":false,"error":"invalid_relay_port"}'
                return 1
            fi
            relay_port=$5
        fi
        # The saved ports stand in for those not sent. The settings are read
        # again under the lock, where a conflict makes them invalid.
        ts_saved_ports
        relay=${bits#?????????????}
        if [ "$relay" = 1 ] && [ -n "${port:-$SAVED_PORT}" ] &&
            [ "${port:-$SAVED_PORT}" = "${relay_port:-$SAVED_RELAY_PORT}" ]; then
            ts_reply '{"accepted":false,"error":"relay_port_conflict"}'
            return 1
        fi
    fi
    # Nothing retries a firmware boot or WAN event, and the firmware runs its
    # WAN and NAT hooks concurrently. A lifecycle request without a page behind
    # it waits for the lock instead of being dropped; a page gets "busy" at once.
    case $action in start|stop|restart) [ -n "$ID" ] || patience=120;; esac
    if ! ts_lock && ! { [ "$patience" != 0 ] && ts_lock_wait "$patience"; }; then
        [ "$action" != start_nat ] || ts_empty "$RUN/nat-pending"
        [ "$patience" = 0 ] || ts_syslog "$action 未执行：等待其他操作超过 $patience 秒"
        ts_reply '{"accepted":false,"error":"busy"}'
        return 1
    fi
    trap 'ts_unlock' EXIT
    [ "$TS_LOCK_WAITED" = 0 ] || ts_job_log "$action 请求等待其他操作 $TS_LOCK_WAITED 秒后开始执行"
    # An explicit lifecycle request renews the bounded rule-repair attempts.
    # So does a NAT event: a new rebuild explains a new loss of the rules.
    rm -f "$RUN/netfilter-repairs"
    if [ -n "$ID" ]; then
        ts_job_begin "$ID" || return 1
        ts_reply "{\"accepted\":true,\"job_id\":\"$ID\"}"
    fi
    if [ -f "$KSROOT/scripts/tailscale_core_lib.sh" ]; then
        . "$KSROOT/scripts/tailscale_core_lib.sh" || return 1
        # A firewall event never restarts the service. An interrupted switch
        # waits for the next start or core operation.
        if [ "$action" != start_nat ] && ! ts_core_recover; then
            ts_job_write failed recovery "${TS_REASON:-上次核心操作尚未恢复，请查看日志并生成诊断摘要}"
            [ -n "$ID" ] || ts_syslog "$action 失败：上次核心操作尚未恢复"
            return 1
        fi
    elif [ -e "$DATA/update.txn" ] || [ -L "$DATA/update.txn" ]; then
        ts_job_write failed recovery '核心恢复组件不可用，请检查插件文件是否完整'
        [ -n "$ID" ] || ts_syslog "$action 失败：核心恢复组件不可用"
        return 1
    fi
    if [ -n "$bits" ]; then
        ts_new_ports_free "$bits" "$port" "$relay_port" || return 1
        if ! ts_config_snapshot; then
            ts_job_write failed configuration '无法备份当前设置，未应用更改；请检查存储空间后重试'
            return 1
        fi
        ts_pid_alive && old_running=1
        [ ! -f "$RUN/manual-stop" ] || old_manual=1
        if ! ts_config_apply "$bits" "$routes" "$port" "$relay_port"; then
            ts_config_restore || ts_job_log '未能完整恢复原设置，请在插件页面检查并重新应用设置'
            ts_job_write failed configuration '设置保存失败，已尝试恢复原设置；请检查日志和当前设置'
            return 1
        fi
    fi
    case $action in
        start) ts_start || rc=$?;;
        stop) ts_empty "$RUN/manual-stop"; ts_stop || rc=$?;;
        restart) ts_restart || rc=$?;;
        web_submit)
            if ts_config_read; then
                # Turning periodic learning off forgets its schedule, also when
                # the same submission stops the service.
                [ "$APP_CONNECTOR" = 1 ] && [ "$APPC_PERIODIC" = 1 ] || rm -f "$RUN/appc-periodic"
                if [ "$ENABLE" = 1 ]; then ts_restart || rc=$?; else ts_empty "$RUN/manual-stop"; ts_stop || rc=$?; fi
            else ts_fail '设置值无效，请在插件页面重新应用设置'; rc=1; fi;;
        # A service stopped by hand has no rules until it is started again.
        start_nat) [ -f "$RUN/manual-stop" ] || ts_firewall_apply || rc=$?;;
        *) ts_job_log '无法识别操作请求，请刷新插件页面后重试'; rc=1;;
    esac
    if [ "$rc" != 0 ] && [ -n "$bits" ]; then
        if ts_config_restore; then
            ts_job_log '操作失败后已恢复原设置'
            if [ "$old_running" = 1 ]; then
                ts_restart || ts_job_log '原设置已恢复，但服务重启失败；请查看诊断摘要'
            else
                ts_stop || ts_job_log '原设置已恢复，但服务停止失败；请查看诊断摘要'
            fi
            if [ "$old_manual" = 1 ]; then ts_empty "$RUN/manual-stop"; else rm -f "$RUN/manual-stop"; fi
        else
            ts_job_log '原设置恢复失败，请在插件页面检查并重新应用设置'
        fi
    fi
    [ -z "$bits" ] || rm -f "$RUN/config.previous" "$RUN/config.routes.previous" "$RUN/config.routes.invalid" "$RUN/config.port.previous" "$RUN/config.relay-port.previous" \
        "$RUN"/config.value.*.previous
    if [ "$rc" = 0 ]; then ts_job_write success complete '操作已完成'; else ts_job_write failed failed "${TS_REASON:-原因见日志}"; fi
    [ "$rc" = 0 ] || [ -n "$ID" ] || ts_syslog "$action 失败；原因见 $RUN/events.log"
    ts_unlock
    trap - EXIT
    return "$rc"
}
