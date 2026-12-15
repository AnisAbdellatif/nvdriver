#!/usr/bin/env bash
# Host test (no GPU, no nvidia-smi): the pure helpers of tools/ac_unplug_log.sh and, where a user systemd exists,
# its unit handling with harmless loads (sleep, fork, exit status, TERM ignored). Units use this run's own names.
set -u
SRC="$(cd "$(dirname "$0")/../.." && pwd)/tools/ac_unplug_log.sh"
T=$(mktemp -d)
UNITS=()
cleanup() { stop_units 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
for f in B norm_bdf proc_hides_tasks unit_show load_verdict helpers_alive stop_units run_unit; do eval "$(sed -n "/^$f() {/,/^}/p" "$SRC")"; done
eval "$(sed -n '/^SC() /p;/^unit_active() /p' "$SRC")"

# B passes output and the exit status through, even a nonzero one
[ "$(B echo hi)" = hi ] || fail "B output"
B sh -c 'exit 3' >/dev/null; [ $? -eq 3 ] || fail "B status"

# the hidepid test health_gate uses (the shipped function, on fake mounts files)
hid() { echo "proc /proc proc $1 0 0" > "$T/mounts"; proc_hides_tasks "$T/mounts"; }
hid rw,hidepid=2 || fail "hidepid=2"
hid rw,hidepid=ptraceable || fail "hidepid=ptraceable"
hid rw,hidepid=off && fail "hidepid=off"
hid rw && fail "no hidepid"

# bus ids from nvidia-smi (8-digit domain) and CUDA (4-digit) compare equal, a different one does not
[ "$(norm_bdf 00000000:01:00.0)" = "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf equal"
[ "$(norm_bdf 0000:0A:00.0)" = "$(norm_bdf 00000000:0a:00.0)" ] || fail "norm_bdf case"
[ "$(norm_bdf 0000:02:00.0)" != "$(norm_bdf 0000:01:00.0)" ] || fail "norm_bdf differ"
[ "$(norm_bdf 0000:01:00.0)" = 0000:01:00.0 ] || fail "norm_bdf form"

# argument refusals happen before any health or GPU access
bash "$SRC" -d 5 -- true >/dev/null 2>"$T/err"; [ $? -eq 2 ] || fail "load without -P not refused"
grep -q 'needs -P' "$T/err" || fail "refusal message"
bash "$SRC" -d 5 -P >/dev/null 2>&1; [ $? -eq 2 ] || fail "-P without a load not refused"

# unit handling needs a user systemd: skip visibly without one
case $(systemctl --user is-system-running 2>/dev/null) in
  running|degraded) ;;
  *) echo "SKIP: no user systemd, unit tests not run"; echo "ac_unplug_log helpers: ok (units skipped)"; exit 0;;
esac
OUT=$T; UNIT_PREFIX="actest-$$-$(date +%s)"; LOAD_UNIT=""
verdict_of() { # SUFFIX [-p PROP...] -- CMD: start a load unit and return its verdict after SETTLE seconds
  local s=$1; shift
  LOAD_UNIT="$UNIT_PREFIX-$s"
  run_unit "$s" "$T/$s.log" -p RemainAfterExit=yes "$@" || fail "cannot start $s"
  sleep "${SETTLE:-1.5}"; load_verdict 2>"$T/$s.err"; return $?
}
SETTLE=0.5 verdict_of run -- sleep 30; [ $? -eq 1 ] || fail "running load not reported as running"
SETTLE=1.5 verdict_of ok -- true; [ $? -eq 0 ] || fail "clean exit not accepted"
verdict_of bad -- sh -c 'echo out; exit 3'; [ $? -eq 2 ] || fail "exit 3 accepted"
grep -q out "$T/bad.log" || fail "load output not in its log"
verdict_of fork -- sh -c 'sleep 60 & exit 0'; [ $? -eq 2 ] || fail "left-behind worker accepted"
grep -q 'running in its unit' "$T/fork.err" || fail "worker message"
# a TERM-ignoring load still ends at its deadline: RuntimeMaxSec, then KILL after TimeoutStopSec
SETTLE=10 verdict_of ign -p RuntimeMaxSec=2 -p TimeoutStopSec=2 -- sh -c 'trap "" TERM; while :; do sleep 1; done'
[ $? -eq 2 ] || fail "deadline did not end a TERM-ignoring load"
verdict_of lit -- echo '${HOME}x $$'; grep -qF '${HOME}x $$' "$T/lit.log" || fail "load argv was expanded by systemd"
LOAD_UNIT="$UNIT_PREFIX-nonexistent"; load_verdict 2>/dev/null; [ $? -eq 2 ] || fail "unreadable state accepted"
# helpers_alive: a helper that exited is noticed, a running one is not a failure
stop_units || fail "stop_units after the load cases"
UNITS=(); LOAD_UNIT="x"; run_unit h1 "$T/h1.log" -- sleep 30 || fail "start h1"
helpers_alive || fail "running helper reported dead"
run_unit h2 "$T/h2.log" -- true; sleep 1
helpers_alive && fail "exited helper not noticed"
# stop_units takes every registered unit down, including a worker its command forked
stop_units || fail "stop_units rc"
# a systemctl that cannot confirm the stop (hang or failure) is not "stopped": stop_units must fail, not forget the unit
run_unit h3 "$T/h3.log" -- sleep 30 || fail "start h3"
SC() { return 1; }
stop_units 2>/dev/null && fail "unconfirmed stop treated as stopped"
eval "$(sed -n '/^SC() /p' "$SRC")"
UNITS=("$UNIT_PREFIX-h3.service"); stop_units || fail "cleanup of h3"
[ "$(systemctl --user list-units --all --plain --no-legend "$UNIT_PREFIX-*" | wc -l)" = 0 ] || {
  systemctl --user list-units --all --plain --no-legend "$UNIT_PREFIX-*" >&2; fail "units left after stop_units"; }
echo "ac_unplug_log helpers: ok"
