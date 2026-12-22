#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Launch after a dropped connection: replace a dead shared connection, stop
# what lost sessions left running, and leave everything else alone.
cd "$(dirname "$0")/.."
source tests/common.sh
app=$PWD/saypipe
export CALLS=$TEST_ROOT/calls MASTER=$TEST_ROOT/master TEST_NETWORK=up
sessions=$XDG_STATE_HOME/saypipe/sessions
mkdir -p "$XDG_CONFIG_HOME/saypipe" "$sessions"
printf 'testhost\n' > "$XDG_CONFIG_HOME/saypipe/share-hosts"
# $MASTER holds the shared connection's state: ok, frozen, or absent.
cat > "$SAYPIPE_BIN_DIR/ssh" <<'MOCK'
#!/bin/sh
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
 *'-O check'*) [ -e "$MASTER" ]; exit ;;
 *'-O exit'*) rm -f "$MASTER"; exit 0 ;;
 *ControlPath=none*) [ "$TEST_NETWORK" = up ] && exit 0; echo 'No route to host' >&2; exit 255 ;;
esac
[ "$(cat "$MASTER" 2>/dev/null)" != frozen ] || exec sleep 30
case "$*" in *'testhost sh -s '*) while [ "$1" != sh ]; do shift; done; exec "$@" ;; esac
exit 0
MOCK
cat > "$SAYPIPE_BIN_DIR/waypipe" <<'MOCK'
#!/bin/sh
printf 'waypipe %s\n' "$*" >> "$CALLS"
exit "${TEST_RC:-0}"
MOCK
chmod +x "$SAYPIPE_BIN_DIR/ssh" "$SAYPIPE_BIN_DIR/waypipe"
machine=$(uname -n)
# Cleanup matches ids machine-wide; keep parallel test runs apart.
new_id() { od -An -N8 -tx1 /dev/urandom | tr -d ' \n'; }
slow_id=$(new_id) live_id=$(new_id) other_id=$(new_id)

# Only a broken connection leaves a session to clean up.
"$app" --run testhost app
[ -z "$(ls "$sessions")" ]
TEST_RC=255 "$app" --run testhost app && exit 1
lost=$(ls "$sessions")
grep -q "^$machine - 0 testhost$" "$sessions/$lost"
grep -q "saypipe-session-$lost" "$CALLS"

# The next launch stops that session with its descendants, and nothing else.
sh -c ": saypipe-session-$lost; sleep 60 & wait" & orphan=$!
sh -c ": saypipe-session-$other_id; sleep 60 & wait" & other=$!
trap 'kill $(ps -A -o pid= -o ppid= | awk -v p="$other" "\$2 == p { print \$1 }") "$other" 2>/dev/null || true; rm -rf -- "$TEST_ROOT"' EXIT
sleep 0.3
child=$(ps -A -o pid= -o ppid= | awk -v p="$orphan" '$2 == p { print $1 }')
[ -n "$child" ]
printf 'elsewhere - 0 testhost\n' > "$sessions/aaaa"
printf '%s - 0 otherhost\n' "$machine" > "$sessions/bbbb"
"$app" --run testhost app
wait "$orphan" 2>/dev/null || true
if kill -0 "$orphan" 2>/dev/null || kill -0 "$child" 2>/dev/null; then echo 'orphan survived' >&2; exit 1; fi
kill -0 "$other"
[ "$(echo $(ls "$sessions"))" = 'aaaa bbbb' ]

# A shared connection that answers is reused.
echo ok > "$MASTER"; : > "$CALLS"
"$app" --run testhost app
refute grep -q -- '-O exit' "$CALLS"
refute grep -q 'ControlPath=none' "$CALLS"

# With the network down, keep it (its apps may recover) and report the failure.
echo frozen > "$MASTER"; : > "$CALLS"
export TEST_NETWORK=down
if "$app" testhost app 2> "$TEST_ROOT/err"; then exit 1; fi
grep -q 'cannot reach testhost' "$TEST_ROOT/err"
grep -q 'No route to host' "$TEST_ROOT/err"
refute grep -q -- '-O exit' "$CALLS"
refute grep -q '^waypipe' "$CALLS"

# With the host reachable, replace it and launch.
: > "$CALLS"
export TEST_NETWORK=up
"$app" testhost app 2> "$TEST_ROOT/err"
grep -q 'not responding; reconnecting' "$TEST_ROOT/err"
grep -q -- '-O exit' "$CALLS"
for n in {1..30}; do grep -q '^waypipe' "$CALLS" && break; sleep 0.1; done
grep -q '^waypipe' "$CALLS"

# Foreground mode says why it is waiting.
echo frozen > "$MASTER"
"$app" --foreground testhost app 2> "$TEST_ROOT/err"
grep -q 'not responding; reconnecting' "$TEST_ROOT/err"
rm -f "$MASTER"

# An app gets time to exit after SIGTERM, even once its siblings are gone.
cat > "$TEST_ROOT/slow-app" <<'APP'
#!/usr/bin/env bash
trap 'sleep 1; echo saved > "$TEST_ROOT/saved"; exit' TERM
while :; do sleep 0.1; done
APP
chmod +x "$TEST_ROOT/slow-app"
export TEST_ROOT
printf '%s - 0 testhost\n' "$machine" > "$sessions/$slow_id"
sh -c ": saypipe-session-$slow_id; sleep 60 & \"\$TEST_ROOT/slow-app\" & wait" &
sleep 0.5
"$app" --run testhost app
[ "$(cat "$TEST_ROOT/saved")" = saved ]

# A killed worker's app is left alone while its local waypipe still runs.
sh -c ": saypipe-session-$live_id; sleep 60 & wait" & client=$!
sleep 0.2
printf '%s 99999999 1 testhost\n' "$machine" > "$sessions/$live_id"
"$app" --run testhost app
kill -0 "$client"
[ -e "$sessions/$live_id" ]
kill $(ps -A -o pid= -o ppid= | awk -v p="$client" '$2 == p { print $1 }') "$client"
wait "$client" 2>/dev/null || true
"$app" --run testhost app
[ ! -e "$sessions/$live_id" ]

# A launch that can't set up its connection fails at once, with the reason.
rm -rf "$XDG_RUNTIME_DIR/saypipe/cm"
ln -s "$TEST_ROOT" "$XDG_RUNTIME_DIR/saypipe/cm"
started=$SECONDS
if "$app" testhost app 2> "$TEST_ROOT/err"; then exit 1; fi
grep -q 'unsafe SSH control directory' "$TEST_ROOT/err"
[ $((SECONDS - started)) -lt 10 ]
printf 'reconnect checks passed\n'
