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
eval "$(sed -n '/^snap_group() {/,/^}/p' "$SRC")"
GROUP_SNAP=""
eval "$(sed -n '/^norm_bdf() {/,/^}/p' "$SRC")"

# stop_group kills a worker that outlives its wrapper (same session/group), and reports success
# the worker ignores TERM, so only the KILL escalation can stop it
setsid bash -c 'trap "" TERM; sleep 300 & exit 0' >/dev/null 2>&1 & P=$!
sleep 0.5
pgrep -g "$P" >/dev/null || fail "worker group did not start"
LOAD_PID=""; GROUP_SNAP=$(snap_group "$P"); stop_group "$P" || fail "stop_group rc"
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

# after the leader is reaped, a group none of whose recorded members lives is never signalled (id reuse)
setsid sleep 300 & F=$!; sleep 0.3
LOAD_PID=""
GROUP_SNAP="999999 Thu Jan  1 00:00:00 2099"
stop_group "$F" 2>/dev/null; [ $? -eq 0 ] || fail "reused-id refusal rc"
kill -0 "$F" 2>/dev/null || fail "group with no recorded member was signalled"
GROUP_SNAP=""
stop_group "$F" 2>/dev/null && fail "unverifiable group reported success"
kill -0 "$F" 2>/dev/null || fail "unverifiable group was signalled"
GROUP_SNAP=$(snap_group "$F"); stop_group "$F" || fail "recorded member group not stopped"
{ wait "$F"; } 2>/dev/null; kill -0 "$F" 2>/dev/null && fail "recorded member group survived"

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
