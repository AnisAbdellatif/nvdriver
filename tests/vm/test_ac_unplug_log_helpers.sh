#!/usr/bin/env bash
# Host test (no GPU, no nvidia-smi): the pure helpers of tools/ac_unplug_log.sh.
set -u
SRC="$(cd "$(dirname "$0")/../.." && pwd)/tools/ac_unplug_log.sh"
fail() { echo "FAIL: $*" >&2; exit 1; }
eval "$(sed -n '/^stop_group() {/,/^}/p' "$SRC")"
eval "$(sed -n '/^B() {/,/^}/p' "$SRC")"

# stop_group kills a worker that outlives its wrapper (same session/group), and reports success
setsid bash -c 'sleep 300 & exit 0' & P=$!
sleep 0.5
pgrep -g "$P" >/dev/null || fail "worker group did not start"
LOAD_PID=""; stop_group "$P" || fail "stop_group rc"
pgrep -g "$P" >/dev/null && fail "worker survived stop_group"

# B passes output and the exit status through, even a nonzero one
[ "$(B echo hi)" = hi ] || fail "B output"
B sh -c 'exit 3' >/dev/null; [ $? -eq 3 ] || fail "B status"

# the hidepid test used by health_gate: any value other than 0/off counts as hiding
hid() { echo "proc /proc proc $1 0 0" | awk '$2=="/proc" && $3=="proc" {n=split($4,o,","); for(i=1;i<=n;i++) if (o[i] ~ /^hidepid=/ && o[i] !~ /^hidepid=(0|off)$/) f=1} END {exit !f}'; }
hid rw,hidepid=2 || fail "hidepid=2"
hid rw,hidepid=ptraceable || fail "hidepid=ptraceable"
hid rw,hidepid=off && fail "hidepid=off"
hid rw && fail "no hidepid"
grep -q 'hidepid=(0|off)' "$SRC" || fail "health_gate no longer uses the tested pattern"
echo "ac_unplug_log helpers: ok"
