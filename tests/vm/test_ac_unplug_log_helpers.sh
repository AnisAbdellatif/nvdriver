#!/usr/bin/env bash
# Host test (no GPU, no nvidia-smi): the pure helpers of tools/ac_unplug_log.sh.
set -u
SRC="$(cd "$(dirname "$0")/../.." && pwd)/tools/ac_unplug_log.sh"
T=$(mktemp -d); P=""
cleanup() { [ -z "$P" ] || kill -KILL -- -"$P" 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
eval "$(sed -n '/^stop_group() {/,/^}/p' "$SRC")"
eval "$(sed -n '/^B() {/,/^}/p' "$SRC")"

# stop_group kills a worker that outlives its wrapper (same session/group), and reports success
# the worker ignores TERM, so only the KILL escalation can stop it
setsid bash -c 'trap "" TERM; sleep 300 & exit 0' >/dev/null 2>&1 & P=$!
sleep 0.5
pgrep -g "$P" >/dev/null || fail "worker group did not start"
LOAD_PID=""; stop_group "$P" || fail "stop_group rc"
pgrep -g "$P" >/dev/null && fail "worker survived stop_group"

# B passes output and the exit status through, even a nonzero one
[ "$(B echo hi)" = hi ] || fail "B output"
B sh -c 'exit 3' >/dev/null; [ $? -eq 3 ] || fail "B status"

# the hidepid test health_gate uses (the shipped function, on fake mounts files)
eval "$(sed -n '/^proc_hides_tasks() {/,/^}/p' "$SRC")"
hid() { echo "proc /proc proc $1 0 0" > "$T/mounts"; proc_hides_tasks "$T/mounts"; }
hid rw,hidepid=2 || fail "hidepid=2"
hid rw,hidepid=ptraceable || fail "hidepid=ptraceable"
hid rw,hidepid=off && fail "hidepid=off"
hid rw && fail "no hidepid"
echo "ac_unplug_log helpers: ok"
