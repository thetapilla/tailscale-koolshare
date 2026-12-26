#!/bin/sh
# Disposable, network-isolated tests of real compressed cores and LocalAPI.
set -eu
BIN=/input/tailscale.combined
EXPECTED=$1
OMIT_UPDATE=$2
HELPER=/helper/tsks-helper
BASE=/tmp/tsks-smoke
mkdir -p "$BASE"
PID=
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
stop() {
    if [ -n "$PID" ]; then kill "$PID" 2>/dev/null || :; wait "$PID" 2>/dev/null || :; PID=; fi
}
trap stop EXIT HUP INT TERM
start() {
    CASE=$BASE/$1
    mkdir -p "$CASE"
    ln -sf "$BIN" "$CASE/tailscale"
    ln -sf "$BIN" "$CASE/tailscaled"
    CLI=$CASE/tailscale SOCKET=$CASE/tailscaled.sock STATE=$CASE/tailscaled.state
    "$CASE/tailscaled" --tun=userspace-networking --state="$STATE" --socket="$SOCKET" --port=0 >>"$CASE/daemon.log" 2>&1 &
    PID=$!
    n=0
    until "$CLI" --socket="$SOCKET" debug prefs >"$CASE/prefs.json" 2>/dev/null; do
        kill -0 "$PID" || { cat "$CASE/daemon.log"; fail 'daemon exited'; }
        n=$((n+1)); [ "$n" -le 30 ] || fail 'LocalAPI startup timeout'
        sleep 1
    done
}
get() { "$HELPER" json-get "$CASE/prefs.json" "$1"; }
prefs() { "$CLI" --socket="$SOCKET" debug prefs >"$CASE/prefs.json"; }
# The plugin's start writes all of its managed preferences in one helper
# edit: managed_set DNS [RELAY].
managed_set() {
    APPLIED=$("$HELPER" apply-prefs "$SOCKET" 192.0.2.0/24,198.51.100.27/32,2001:db8:60::/64 1 0 1 "$1" "${2:-off}") ||
        fail 'managed preference edit failed'
}
check_managed() {
    prefs
    [ "$(get CorpDNS)" = "$1" ] || fail 'DNS preference changed'
    [ "$(get RouteAll)" = true ] || fail 'accept-routes preference changed'
    [ "$(get WantRunning)" = true ] || fail 'connect did not retain running intent'
    [ "$(get AutoUpdate.Apply)" = false ] && [ "$(get AutoUpdate.Check)" = false ] || fail 'updater preferences not disabled'
    [ "$(get NetfilterMode)" = 2 ] || fail 'netfilter mode not on'
    routes=$(get AdvertiseRoutes)
    for route in '"0.0.0.0/0"' '"::/0"' '"192.0.2.0/24"' '"198.51.100.27/32"' '"2001:db8:60::/64"'; do
        printf '%s\n' "$routes" | grep -Fq "$route" || fail 'advertised route lost'
    done
    ! grep -Fq 'reason: [opts.UpdatePrefs]' "$CASE/daemon.log" || fail 'preferences were replaced through Start'
}

start fresh
[ "$("$CLI" version | head -n 1)" = "$EXPECTED" ]
[ "$("$CASE/tailscaled" --version | head -n 1)" = "$EXPECTED" ]
[ "$("$HELPER" version "$BIN")" = "$EXPECTED" ]
"$CLI" up --help >"$CASE/up-help" 2>&1
for option in accept-routes advertise-routes advertise-exit-node; do grep -q -- "--$option" "$CASE/up-help"; done
"$CLI" netcheck --help >/dev/null 2>&1
"$CLI" --socket="$SOCKET" set --hostname=unmanaged-host
managed_set 0
"$HELPER" connect "$SOCKET" >"$CASE/connect.json"
check_managed false
[ "$(get Hostname)" = unmanaged-host ] || fail 'connect reset an unmanaged preference'
"$HELPER" status "$SOCKET" >"$CASE/helper-status.json"
[ "$("$HELPER" json-get "$CASE/helper-status.json" version)" = "$EXPECTED" ]
case $("$HELPER" json-get "$CASE/helper-status.json" version_long) in "$EXPECTED"-t*) ;; *) fail 'missing real source stamp';; esac
advertised=$("$HELPER" json-get "$CASE/helper-status.json" routes.advertised)
for route in '"192.0.2.0/24"' '"198.51.100.27/32"' '"2001:db8:60::/64"'; do
    printf '%s\n' "$advertised" | grep -Fq "$route" || fail 'helper omitted advertised subnet'
done
! printf '%s\n' "$advertised" | grep -Fq '"0.0.0.0/0"' || fail 'helper included IPv4 exit-node default'
! printf '%s\n' "$advertised" | grep -Fq '"::/0"' || fail 'helper included IPv6 exit-node default'
printf 'PASS: first edit/connect preserves DNS, routes, exit node, updater and unmanaged preferences: %s\n' "$EXPECTED"
managed_set 1
check_managed true
managed_set 0
check_managed false
[ "$(get Hostname)" = unmanaged-host ] || fail 'DNS toggle reset an unmanaged preference'
printf 'PASS: explicit DNS true/false retains merged IPv4/IPv6 subnets and exit-node defaults\n'
managed_set 0 22913
[ "${APPLIED#* }" = on ] || fail 'relay port not offered to the core'
prefs
[ "$(get RelayServerPort)" = 22913 ] || fail 'relay port not written'
# The status sample reads the relay server's own report: listening on its port.
n=0
until "$HELPER" status "$SOCKET" --vars "$CASE/status.json" listening=relay.listening port=relay.port \
        sessions=relay.sessions >"$CASE/relay.vars" && grep -qx "listening='true'" "$CASE/relay.vars"; do
    n=$((n+1)); [ "$n" -le 15 ] || { cat "$CASE/relay.vars"; fail 'relay server not reported listening'; }
    sleep 1
done
grep -qx "port='22913'" "$CASE/relay.vars" && grep -qx "sessions='0'" "$CASE/relay.vars" ||
    { cat "$CASE/relay.vars"; fail 'relay status port or sessions'; }
managed_set 0
[ "${APPLIED#* }" = off ] || fail 'relay port not turned off'
prefs
if get RelayServerPort >/dev/null 2>&1; then fail 'relay port remained after turning it off'; fi
"$HELPER" status "$SOCKET" --vars "$CASE/status.json" listening=relay.listening port=relay.port >"$CASE/relay.vars"
grep -qx "listening='false'" "$CASE/relay.vars" && grep -qx "port='null'" "$CASE/relay.vars" ||
    { cat "$CASE/relay.vars"; fail 'relay status after turning it off'; }
check_managed false
printf 'PASS: relay port written and cleared by the managed edit; the status sample reports the relay listening\n'
# The helper runs the core's network check with flags the CLI accepts. The
# container has no network, so the check fails where the CLI fetches the DERP
# map, with the core's own reason; a crash or a rejected flag fails elsewhere.
if "$HELPER" netcheck "$SOCKET" "$CLI" - >"$CASE/netcheck.txt" 2>/dev/null; then
    cat "$CASE/netcheck.txt"; fail 'network check succeeded without a network'
fi
grep -Eq '^网络探测失败：.*[Ff]etch.*DERP ?[Mm]ap' "$CASE/netcheck.txt" ||
    { cat "$CASE/netcheck.txt"; fail 'network check did not fail at fetching the DERP map'; }
if grep -q 'flag provided but not defined\|unknown subcommand\|核心没有给出原因' "$CASE/netcheck.txt"; then
    cat "$CASE/netcheck.txt"; fail 'network check invocation rejected or unexplained'
fi
printf 'PASS: network check runs the core CLI and explains its failure: %s\n' "$(head -c 160 "$CASE/netcheck.txt")"
# The connector is enabled in a network-isolated daemon. The real LocalAPI
# must accept the feature, expose learning data, and keep route preferences
# untouched when the planner decides no route edit is needed.
prefs
routes_before=$(get AdvertiseRoutes)
edits_before=$(grep -c 'EditPrefs:.*AdvertiseRoutes' "$CASE/daemon.log" || :)
APPLIED=$("$HELPER" apply-prefs "$SOCKET" '192.0.2.0/24,198.51.100.27/32,2001:db8:60::/64' 1 1 1 1 off)
[ "${APPLIED%% *}" = keep ] || fail 'unchanged routes planned an edit'
prefs
[ "$(get AppConnector.Advertise)" = true ] || fail 'connector preference not applied'
[ "$(get CorpDNS)" = true ] || fail 'DNS preference not applied with the connector'
[ "$(get AdvertiseRoutes)" = "$routes_before" ] || fail 'unrelated edit changed advertised prefixes'
[ "$(grep -c 'EditPrefs:.*AdvertiseRoutes' "$CASE/daemon.log" || :)" = "$edits_before" ] || fail 'unrelated edit wrote route preferences'
"$CLI" --socket="$SOCKET" appc-routes --map >"$CASE/appc-map.json"
"$HELPER" status "$SOCKET" >"$CASE/appc-status.json"
[ "$("$HELPER" json-get "$CASE/appc-status.json" app_connector.advertise)" = true ] || fail 'helper lost connector flag'
[ -z "$("$HELPER" json-get "$CASE/appc-status.json" app_connector.error)" ] || fail 'connector learning endpoint unavailable'
managed_set 0
printf 'PASS: real connector prefs and learning endpoint; keep plan avoids AdvertiseRoutes edit\n'
if [ "$OMIT_UPDATE" = 1 ]; then
    if "$CLI" update --help >"$CASE/update-help" 2>&1; then fail 'omitted update command remains available'; fi
    if "$CLI" --socket="$SOCKET" set --auto-update=true >"$CASE/enable-update.log" 2>&1; then fail 'omitted auto updater accepted Apply=true'; fi
    grep -Fq 'Auto-update support is disabled in this build' "$CASE/enable-update.log"
    printf 'PASS: standalone update command absent and auto-update=true rejected\n'
fi
stop

# Seed only synthetic persisted app-connector records. Offline tests cannot
# model a live control map, but can check preservation through real LocalAPI
# preference edits and daemon restart without exposing any real identity.
mkdir -p "$BASE/appc-persisted"
/fixture/mkstate "$BASE/appc-persisted/tailscaled.state" false appc
start appc-persisted
"$CLI" --socket="$SOCKET" appc-routes --map >"$CASE/learned-before.json"
grep -Fq '198.51.100.7' "$CASE/learned-before.json" || fail 'persisted learning fixture missing'
learned_before=$("$HELPER" sha256 "$CASE/learned-before.json")
# Each edit also writes the other managed preferences, none of which may
# touch the learned routes.
for managed in '192.0.2.0/24,198.51.100.7/32' '192.0.2.0/24'; do
    APPLIED=$("$HELPER" apply-prefs "$SOCKET" "$managed" 0 1 0 0 off)
    [ "${APPLIED%% *}" = keep ] || fail 'overlapping custom removal lost learned ownership'
done
"$CLI" --socket="$SOCKET" appc-routes --map >"$CASE/learned-after.json"
[ "$("$HELPER" sha256 "$CASE/learned-after.json")" = "$learned_before" ] || fail 'unrelated settings changed persisted learning'
! grep -q 'EditPrefs:.*AdvertiseRoutes' "$CASE/daemon.log" || fail 'unrelated settings wrote advertised prefixes'
stop
start appc-persisted
"$CLI" --socket="$SOCKET" appc-routes --map >"$CASE/learned-restart.json"
[ "$("$HELPER" sha256 "$CASE/learned-restart.json")" = "$learned_before" ] || fail 'restart changed persisted learning'
APPLIED=$("$HELPER" apply-prefs "$SOCKET" '192.0.2.0/24' 0 1 0 0 off)
[ "${APPLIED%% *}" = keep ] || fail 'restart lost learned or Control prefixes'
printf 'PASS: persisted connector learning and Control ownership survive unrelated edits and restart\n'
stop

# A nonempty {} file is still a never-authenticated identity. Preferences set
# before login are not persisted and must be applied again after restart.
start empty-restart
managed_set 0
[ "$(tr -d '[:space:]' <"$STATE")" = '{}' ] || fail 'fixture did not create the nonempty empty state'
stop
start empty-restart
"$HELPER" status "$SOCKET" >"$CASE/before.json"
[ "$("$HELPER" json-get "$CASE/before.json" have_node_key)" != true ] || fail 'unexpected node key before login'
managed_set 0
"$HELPER" connect "$SOCKET" >/dev/null
check_managed false
printf 'PASS: nonempty {} state and pre-login restart retain managed preferences\n'
stop

# Negative control: the real bare up path replaces newly set preferences.
start bare-up-control
managed_set 0
"$HELPER" timeout 3 "$CLI" --socket="$SOCKET" up >/dev/null 2>&1 || :
prefs
[ "$(get CorpDNS)" = true ] && [ "$(get RouteAll)" = false ] || fail 'bare-up negative control did not reproduce preference replacement'
grep -Fq 'reason: [opts.UpdatePrefs]' "$CASE/daemon.log"
printf 'PASS: real bare up negative control reproduces preference replacement\n'
stop

migration() {
    name=$1 stored=$2
    mkdir -p "$BASE/$name"
    /fixture/mkstate "$BASE/$name/tailscaled.state" true
    "$HELPER" json-get "$BASE/$name/tailscaled.state" profile-a1b2 | base64 -d | tr -d ' \t\n' | grep -q '"AutoUpdate":{[^}]*"Apply":true' ||
        fail 'synthetic identity was not stored with Apply=true'
    start "$name"
    # From r4 on no updater is linked at all: the core clears the stored
    # Apply=true while it loads the identity. An older one keeps it.
    applied=$(get AutoUpdate.Apply)
    [ "$applied" = "$stored" ] || fail "stored Apply=true reads as $applied instead of $stored"
    key_before=$("$HELPER" json-get "$STATE" _machinekey)
    # Negative control: with the setting kept but no update command, as in r2
    # and r3, the core refuses every edit that does not clear it.
    if [ "$applied" = true ] && ! "$CLI" update --help >/dev/null 2>&1; then
        if "$CLI" --socket="$SOCKET" set --accept-routes=true >"$CASE/old-set.log" 2>&1; then fail 'unsafe migration negative control unexpectedly succeeded'; fi
        grep -Fq 'Auto-update support is disabled in this build' "$CASE/old-set.log" || fail 'the core refused an edit for another reason'
        printf 'PASS: %s refuses other edits while its stored Apply=true remains\n' "$name"
    fi
    # Exactly one production-style edit fixes Apply and applies the configured
    # DNS choice, including identities which previously enabled CorpDNS.
    managed_set 0
    "$HELPER" connect "$SOCKET" >/dev/null
    check_managed false
    managed_set 1
    check_managed true
    managed_set 0
    check_managed false
    [ "$(get Hostname)" = core-smoke ] || fail 'existing unmanaged hostname changed'
    [ "$("$HELPER" json-get "$STATE" _machinekey)" = "$key_before" ] || fail 'synthetic machine identity changed'
    printf 'PASS: %s synthetic logged-in Apply=true migration via one managed edit\n' "$name"
    stop
}
migration candidate null
if [ -f /reference/manifest.json ]; then
    "$HELPER" verify /reference/manifest.json /release.pub "$3" >"$BASE/reference.json"
    url=$("$HELPER" json-get "$BASE/reference.json" url)
    "$HELPER" extract "/reference/${url##*/}" "$BASE/reference.json" "$BASE/reference"
    BIN=$BASE/reference/tailscale.combined
    case $("$HELPER" json-get "$BASE/reference.json" build) in r[123]) stored=true;; *) stored=null;; esac
    migration reference "$stored"
fi
printf 'PASS: actual core LocalAPI and migration smoke complete: %s\n' "$EXPECTED"
