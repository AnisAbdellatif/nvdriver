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
eval "$(sed -n '/^group_ours() {/,/^}/p' "$SRC")"
eval "$(sed -n '/^norm_bdf() {/,/^}/p' "$SRC")"
LOAD_T0=$SECONDS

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

# a group we did not create (sid != pgid, or older than the launch) is never signalled
setsid sleep 300 & F=$!; sleep 0.3
LOAD_T0=$((SECONDS + 100)) # pretend the launch was after that process started: it is "older"
group_ours "$F" && fail "old group accepted"
LOAD_T0=$SECONDS; group_ours "$F" || fail "own session group refused"
sleep 300 & N=$!; sleep 0.3 # same session/group as this script: sid != its own pgid
group_ours "$N" && fail "foreign group accepted"
LOAD_T0=$SECONDS; LOAD_PID=""
kill -0 "$N" 2>/dev/null && { stop_group "$N" 2>/dev/null; kill -0 "$N" 2>/dev/null || fail "pid-only group wrongly killed"; }
{ kill -KILL "$F" "$N"; wait "$F" "$N"; } 2>/dev/null

# bus ids from nvidia-smi (8-digit domain) and CUDA (4-digit) compare equal, a different one does not
[ "$(norm_bdf 00000000:01:00.0)" = "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf equal"
[ "$(norm_bdf 0000:0A:00.0)" = "$(norm_bdf 00000000:0a:00.0)" ] || fail "norm_bdf case"
[ "$(norm_bdf 0000:02:00.0)" != "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf differ"

# a load command without -P is refused (exit 2) before any health or GPU access
bash "$SRC" -d 5 -- true >/dev/null 2>"$T/err"; [ $? -eq 2 ] || fail "load without -P not refused"
grep -q 'needs -P' "$T/err" || fail "refusal message"
echo "ac_unplug_log helpers: ok"
