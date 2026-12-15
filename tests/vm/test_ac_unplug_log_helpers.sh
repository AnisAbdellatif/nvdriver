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
eval "$(sed -n '/^ANCHOR_ARG=/p' "$SRC")"
eval "$(sed -n '/^launch_load() /p;/^group_workers() {/,/^}/p' "$SRC")"
eval "$(sed -n '/^norm_bdf() {/,/^}/p' "$SRC")"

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

# anchored launch: the group outlives the leader, so its id cannot be recycled; the anchor is the only member left
OUT=$T
launch_load bash -c 'sleep 300 & exit 0'; L=$!; sleep 0.5
wait "$L" 2>/dev/null
group_workers "$L" >/dev/null || fail "worker of an exited leader not listed"
kill -0 -- -"$L" 2>/dev/null || fail "group vanished with the leader"
launch_load bash -c 'exit 7'; L7=$!; sleep 0.5; wait "$L7" 2>/dev/null; [ $? -eq 7 ] || fail "load exit status not preserved"
LOAD_PID=""; stop_group "$L7"
launch_load true; L2=$!; sleep 0.5; wait "$L2" 2>/dev/null
group_workers "$L2" >/dev/null && fail "anchor counted as a worker"
kill -0 -- -"$L2" 2>/dev/null || fail "anchor missing after the leader exited"
LOAD_PID=""; stop_group "$L2" || fail "anchor not stopped"
kill -0 -- -"$L2" 2>/dev/null && fail "anchor survived stop_group"
stop_group "$L" || fail "worker group not stopped"
pgrep -g "$L" >/dev/null && fail "worker survived"
# a load that waits for all its children must not be blocked by the anchor
launch_load python3 -c 'import os
try:
    while True: os.wait()
except ChildProcessError: pass'; LW=$!
for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$LW" 2>/dev/null || break; sleep 0.3; done
kill -0 "$LW" 2>/dev/null && fail "anchor is a child of the load"
wait "$LW" 2>/dev/null; LOAD_PID=""; stop_group "$LW"
# a worker in another process group of the same session is not counted for (or stopped as) our group
launch_load bash -c "setsid -f bash -c 'echo \$\$ > $T/foreign.pid; exec sleep 300' >/dev/null 2>&1; exit 0"; LS=$!; sleep 0.5; wait "$LS" 2>/dev/null
group_workers "$LS" >/dev/null && fail "foreign group counted as a worker"
LOAD_PID=""; stop_group "$LS"; kill -KILL "$(cat "$T/foreign.pid")" 2>/dev/null
# the load itself keeps default TERM handling (only the anchor ignores it)
launch_load sleep 300; L3=$!; sleep 0.5
kill -TERM "$L3"; sleep 0.5; kill -0 "$L3" 2>/dev/null && { ps -o stat= -p "$L3" | grep -q Z || fail "load inherited the anchor's TERM ignore"; }
LOAD_PID=""; stop_group "$L3"; { wait "$L3"; } 2>/dev/null

# bus ids from nvidia-smi (8-digit domain) and CUDA (4-digit) compare equal, a different one does not
[ "$(norm_bdf 00000000:01:00.0)" = "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf equal"
[ "$(norm_bdf 0000:0A:00.0)" = "$(norm_bdf 00000000:0a:00.0)" ] || fail "norm_bdf case"
[ "$(norm_bdf 0000:02:00.0)" != "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf differ"

bash "$SRC" -d 5 -P >/dev/null 2>&1; [ $? -eq 2 ] || fail "-P without a load not refused"
[ "$(norm_bdf 0000:01:00.0)" = 0000:01:00.0 ] || fail "norm_bdf form"
# a load command without -P is refused (exit 2) before any health or GPU access
bash "$SRC" -d 5 -- true >/dev/null 2>"$T/err"; [ $? -eq 2 ] || fail "load without -P not refused"
grep -q 'needs -P' "$T/err" || fail "refusal message"
echo "ac_unplug_log helpers: ok"
