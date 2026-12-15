#!/usr/bin/env bash
# Record what the STOCK nvidia driver does when AC is unplugged under GPU load (issue #753, step 4 baseline).
# Read-only apart from the optional load command; never touches nvidia_rs, sysfs resets or module state.
#
# usage: bash tools/ac_unplug_log.sh [-d SECONDS] [-i INTERVAL] [-P -- LOAD_CMD ARGS...]
#   e.g. bash tools/ac_unplug_log.sh -d 120 -P -- python3 tools/gpu_load.py 110
# Start it on AC, wait for "UNPLUG NOW", pull the adapter, wait for the end, replug.
# -P (paired capture, off by default; a LOAD_CMD without it is refused) runs nvidia-smi queries while the load
#    uses the GPU. AGENTS.md section 2 requires checking each driver-opening command's result before starting
#    the next, and paired mode overlaps them: a wedged driver can strand both callers. NEVER use -P on geodd03;
#    it is for the stock-driver laptop baseline only. A custom LOAD_CMD gets no deadline from this logger (only the
#    capture window and a bounded group cleanup), and its GPU identity is verified only if it prints
#    "pci_bus_id=<bdf>" (tools/gpu_load.py does); otherwise the report says "identity not verified".
# Output: reports/ac-unplug-stock/<timestamp>.XXXXXX/. samples.csv is synced after every sample; the event logs
#    (ACPI, udev, kernel, AC transitions) are synced once at the end, after the helpers have stopped.
set -u
DUR=90 INT=0.5 PAIRED=0
while getopts d:i:P o; do case $o in d) DUR=$OPTARG;; i) INT=$OPTARG;; P) PAIRED=1;; *) exit 2;; esac; done
shift $((OPTIND - 1)); [ "${1:-}" = -- ] && shift
if [ $# -eq 0 ] && [ "$PAIRED" = 1 ]; then echo "-P needs a LOAD_CMD after --" >&2; exit 2; fi
if [ $# -gt 0 ] && [ "$PAIRED" != 1 ]; then
  echo "a LOAD_CMD needs -P (paired capture overlaps nvidia-smi with the load; never on geodd03, see the header)" >&2; exit 2
fi
# decimal only (a leading 0 would be read as octal by bash arithmetic), 1..86400 s
case $DUR in ''|*[!0-9]*) echo "-d needs integer seconds"; exit 2;; esac
DUR=$((10#$DUR))
[ "$DUR" -ge 1 ] && [ "$DUR" -le 86400 ] || { echo "-d must be 1..86400"; exit 2; }
case $INT in ''|*[!0-9.]*|*.*.*|.) echo "-i needs a positive number"; exit 2;; esac
awk -v i="$INT" 'BEGIN { exit !(i >= 0.1 && i <= 3600) }' || { echo "-i must be 0.1..3600"; exit 2; }
# nvidia-smi numbers GPUs in PCI order; make CUDA (the load) agree.
export CUDA_DEVICE_ORDER=PCI_BUS_ID

cd "$(dirname "$0")/.." || exit 1
# Health gate from AGENTS.md section 2: nothing opens /dev/nvidia* on a sick driver. Called before every GPU access.
# true when /proc is mounted with any hidepid value other than 0/off (arg: a mounts file, for the host test)
proc_hides_tasks() {
  awk '$2=="/proc" && $3=="proc" {n=split($4,o,","); for(i=1;i<=n;i++) if (o[i] ~ /^hidepid=/ && o[i] !~ /^hidepid=(0|off)$/) f=1} END {exit !f}' "${1:-/proc/self/mounts}"
}
health_gate() {
  local taint procs
  taint=$(cat /proc/sys/kernel/tainted 2>/dev/null) || { echo "failed to read /proc/sys/kernel/tainted: stop" >&2; return 1; }
  if [ $((taint & 128)) -ne 0 ]; then echo "kernel oops taint ($taint): stop" >&2; return 1; fi
  if [ "$(id -u)" -ne 0 ] && proc_hides_tasks; then
    echo "/proc is mounted with hidepid: other users' tasks are hidden, the D-state gate cannot pass (run as root): stop" >&2; return 1
  fi
  procs=$(ps -eo stat,comm 2>/dev/null) || { echo "process list unavailable: stop" >&2; return 1; }
  if grep -qE '^D.*(nv_open_q|nvidia)' <<<"$procs"; then echo "D-state nvidia task: stop" >&2; return 1; fi
}
health_gate || exit 1
command -v nvidia-smi >/dev/null || { echo "no nvidia-smi"; exit 1; }
lsmod | grep -q '^nvidia ' || { echo "stock nvidia not loaded; this logs the stock baseline only"; exit 1; }

PS=/sys/class/power_supply
AC=$(ls -d $PS/A* 2>/dev/null | head -1); BAT=$(ls -d $PS/BAT* 2>/dev/null | head -1)
[ -n "$AC" ] && [ -n "$BAT" ] || { echo "no AC/battery supply found"; exit 1; }
[ "$(cat "$AC/online")" = 1 ] || { echo "start on AC"; exit 1; }

# unique per run: two runs in the same second must not share (and truncate) a directory
mkdir -p reports/ac-unplug-stock || exit 1
OUT=$(mktemp -d "reports/ac-unplug-stock/$(date +%Y%m%d-%H%M%S).XXXXXX") || { echo "cannot create output dir"; exit 1; }
# -k: escalate to KILL, a TERM-ignoring nvidia-smi must not stall the failure handlers
# bounded wait too: a child stuck in D state survives KILL and timeout would wait for it forever
B() {
  local o p n=0 rc
  o=$(mktemp) || return 1
  timeout -k 2 10 "$@" > "$o" 2>&1 &
  p=$!
  while kill -0 "$p" 2>/dev/null; do
    if [ "$n" -ge 150 ]; then echo "$1 did not exit within 15 s (unkillable?)" >&2; rm -f "$o"; return 124; fi
    sleep 0.1; n=$((n + 1))
  done
  wait "$p"; rc=$?
  cat "$o" || { [ "$rc" -ne 0 ] || rc=1; }
  rm -f "$o"
  return "$rc"
}
# set-but-empty means "no device" to CUDA: refuse instead of treating it as unset
GPU_IDX=${CUDA_VISIBLE_DEVICES-0}
GPU_IDX=${GPU_IDX%%,*}
case $GPU_IDX in ''|*[!0-9]*) echo "CUDA_VISIBLE_DEVICES must be unset or start with a numeric index (empty means no device)"; exit 2;; esac
{
  date -Is; uname -r; cat /proc/sys/kernel/tainted; cat /proc/driver/nvidia/version
  cat /sys/class/dmi/id/{sys_vendor,product_name,bios_version} 2>/dev/null
} > "$OUT/before.txt" 2>&1 || { echo "cannot write $OUT/before.txt" >&2; exit 1; }
if ! B nvidia-smi -i "$GPU_IDX" -q -d POWER,CLOCK,PERFORMANCE >> "$OUT/before.txt" 2>&1; then
  echo "baseline nvidia-smi query failed" >&2
  sync; exit 1
fi
sync

PIDS=()
LOAD_PID=""
LOAD_PGID=""  # survives the leader being reaped: workers of the group may outlive it
# PCI bus id as domain(4 hex):bus:dev.fn, lowercase; nvidia-smi prints an 8-digit domain, CUDA a 4-digit one
norm_bdf() {
  local b=${1,,} d rest
  case $b in *:*:*) d=${b%%:*}; rest=${b#*:};; *) d=0; rest=$b;; esac
  case $d in ''|*[!0-9a-f]*) echo "$b"; return;; esac
  printf '%04x:%s\n' "$((16#$d))" "$rest"
}
# The load runs with one TERM-ignoring anchor (sleep) in its group: while it lives the kernel cannot recycle the
# group id, so LOAD_PGID is ours until stop_group KILLs the anchor. group_workers lists the OTHER members.
ANCHOR_ARG=100000 # finite: an anchor leaked by a SIGKILLed logger ends by itself after ~28 h
# the anchor is double-forked so the load never sees an unexpected child
launch_load() { setsid bash -c '( (trap "" TERM; exec sleep '"$ANCHOR_ARG"') & ) ; exec "$@"' load "$@" > "$OUT/load.log" 2>&1 & }
# members of process group $1 (selected by pgid, the same id stop_group signals) other than the anchor
group_workers() {
  ps -eo pgid=,args= 2>/dev/null | awk -v g="$1" -v a="sleep $ANCHOR_ARG" '$1==g { $1=""; sub(/^ /,""); if ($0!=a) f=1 } END{exit !f}'
}
# TERM, short grace, then KILL, then reap: a workload ignoring TERM must not hang cleanup
stop_group() {
  local pid=$1 i
  # the group, not just the leader: a wrapper may exit while its worker keeps loading the GPU
  # before the child has run setsid its group does not exist yet: fall back to the pid while we still own it
  kill -TERM -- -"$pid" 2>/dev/null || { [ "${LOAD_PID:-}" = "$pid" ] && kill -TERM "$pid" 2>/dev/null; } || return 0
  for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 -- -"$pid" 2>/dev/null || break; sleep 0.2; done
  kill -0 -- -"$pid" 2>/dev/null && kill -KILL -- -"$pid" 2>/dev/null
  # bounded: a member stuck in D state survives KILL and must not stall the helper teardown
  for i in $(seq 25); do
    kill -0 -- -"$pid" 2>/dev/null || { wait "$pid" 2>/dev/null; return 0; }
    sleep 0.2
  done
  echo "load group $pid still alive 5 s after KILL (unkillable?): verify the GPU is idle before retrying" >&2
  return 1
}
stop_helpers() {
  local p
  for p in "${PIDS[@]}"; do
    kill -TERM "$p" 2>/dev/null || continue
    sleep 0.1
    kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null
    wait "$p" 2>/dev/null || true
  done
  PIDS=()
}
cleanup() {
  local bad=0
  trap '' INT TERM HUP # a second signal must not interrupt the group teardown and leak the anchor
  if [ -n "$LOAD_PGID" ]; then stop_group "$LOAD_PGID" || bad=1; LOAD_PGID=""; LOAD_PID=""; fi
  stop_helpers
  [ "$bad" -eq 0 ] || exit 1  # an unkillable load must not end in a success status
}
trap cleanup EXIT

command -v acpi_listen >/dev/null && { acpi_listen > "$OUT/acpi_events.log" 2>&1 & PIDS+=($!); }
udevadm monitor -k -u -s power_supply -p > "$OUT/uevents.log" 2>&1 & PIDS+=($!)
journalctl -k -f -o short-precise --no-pager > "$OUT/kernel.log" 2>&1 & PIDS+=($!)
helpers_alive() {
  local p
  for p in "${PIDS[@]}"; do kill -0 "$p" 2>/dev/null || return 1; done
}
sleep 1
helpers_alive || { echo "a logger helper (acpi_listen/udevadm/journalctl) exited at start; see $OUT/*.log" >&2; sync; exit 1; }
if [ $# -gt 0 ]; then
  health_gate || { sync; exit 1; }  # the baseline and the delay above come first; re-check before the workload opens the GPU
  if ! SMI_BUS=$(B nvidia-smi -i "$GPU_IDX" --query-gpu=pci.bus_id --format=csv,noheader 2>&1); then
    echo "nvidia-smi bus id query failed: $SMI_BUS" >&2; sync; exit 1
  fi
  SMI_BUS=${SMI_BUS%%$'\n'*}
  health_gate || { sync; exit 1; }
  launch_load "$@"
  LOAD_PID=$!; LOAD_PGID=$LOAD_PID
  echo "load pid $LOAD_PID: $*"
  # the load must report which GPU it really uses (gpu_load.py prints pci_bus_id=<bdf>); wait up to 30 s
  LOAD_BUS=""
  for i in $(seq 150); do
    LOAD_BUS=$(grep -o 'pci_bus_id=[0-9a-fA-F:.]*' "$OUT/load.log" 2>/dev/null | head -1)
    [ -z "$LOAD_BUS" ] && kill -0 "$LOAD_PID" 2>/dev/null || break
    sleep 0.2
  done
  LOAD_BUS=${LOAD_BUS#pci_bus_id=}
  if [ -z "$LOAD_BUS" ]; then
    echo "gpu identity not verified: nvidia-smi sampled $SMI_BUS, the load did not report a bus id" | tee -a "$OUT/before.txt" >&2
  elif [ "$(norm_bdf "$LOAD_BUS")" != "$(norm_bdf "$SMI_BUS")" ]; then
    echo "gpu mismatch: nvidia-smi samples $SMI_BUS but the load runs on $LOAD_BUS" | tee -a "$OUT/before.txt" >&2
    sync; exit 1
  else
    echo "gpu identity verified: $SMI_BUS (nvidia-smi) == $LOAD_BUS (load)" >> "$OUT/before.txt"
  fi
fi

Q=timestamp,power.draw,power.limit,power.max_limit,clocks.sm,clocks.mem,pstate,temperature.gpu,utilization.gpu,clocks_throttle_reasons.active
echo "t_epoch,ac,bat_status,bat_w,$Q" > "$OUT/samples.csv" || { echo "cannot write samples.csv" >&2; exit 1; }
echo "logging to $OUT for ${DUR}s -- UNPLUG NOW (after the load ramps up), replug at the end"
check_load() {
  if [ -n "$LOAD_PID" ] && ! kill -0 "$LOAD_PID" 2>/dev/null; then
    wait "$LOAD_PID"
    load_rc=$?
    LOAD_PID=""
    if [ "$load_rc" -ne 0 ]; then
      echo "load exited with status $load_rc" >&2
      sync; exit 1
    fi
  fi
}
END=$(( $(date +%s) + DUR )); prev=1
while [ "$(date +%s)" -lt "$END" ]; do
  check_load
  # health gate again: the unplug itself may oops the stock driver
  health_gate || { sync; exit 1; }
  helpers_alive || { echo "a logger helper exited mid-run; capture incomplete" >&2; sync; exit 1; }
  ts=$(date +%s.%N)
  ac=$(cat "$AC/online"); st=$(cat "$BAT/status")
  # watts with 3 decimals; NA when the battery exposes neither power_now nor current_now*voltage_now
  uw=$(awk -v d="$BAT" 'function rd(f,  v){ if ((getline v < (d "/" f)) <= 0) return ""; return v }
    BEGIN { p = rd("power_now"); if (p == "") { i = rd("current_now"); v = rd("voltage_now"); if (i != "" && v != "") p = i * v / 1000000 }
            if (p == "") print "NA"; else printf "%.3f\n", p / 1000000 }')
  if ! raw=$(B nvidia-smi -i "$GPU_IDX" --query-gpu=$Q --format=csv,noheader,nounits 2>&1); then
    echo "nvidia-smi sample query failed: $raw" >&2
    sync; exit 1
  fi
  g=${raw%%$'\n'*}; g=${g//, /,}  # first line, ", " -> ","  (no pipe, so no masked status)
  echo "$ts,$ac,$st,$uw,$g" >> "$OUT/samples.csv" || { echo "cannot append to samples.csv" >&2; exit 1; }
  if [ "$ac" != "$prev" ]; then
    echo "AC $prev -> $ac at $(date +%T.%N)" | tee -a "$OUT/events.txt" || { echo "cannot write events.txt" >&2; exit 1; }
    prev=$ac
  fi
  sync "$OUT/samples.csv" || { echo "cannot flush $OUT/samples.csv to disk" >&2; exit 1; }
  # never sleep past the end of the capture (the load keeps running meanwhile)
  rem=$(( END - $(date +%s) ))
  [ "$rem" -gt 0 ] || break
  sleep "$(awk -v i="$INT" -v r="$rem" 'BEGIN { print (i < r ? i : r) }')"
done
helpers_alive || { echo "a logger helper exited before the end; capture incomplete" >&2; sync; exit 1; }
health_gate || { sync; exit 1; }
if ! { date -Is; B nvidia-smi -i "$GPU_IDX" -q -d POWER,CLOCK,PERFORMANCE; } > "$OUT/after.txt" 2>&1; then
  echo "final nvidia-smi report incomplete (see $OUT/after.txt): capture is missing its last GPU snapshot" >&2
  sync; exit 1
fi
# last step that touches the GPU is done: collect the load's exit status once, after it
for i in $(seq 150); do [ -n "$LOAD_PID" ] && kill -0 "$LOAD_PID" 2>/dev/null || break; sleep 0.2; done
if [ -n "$LOAD_PID" ] && kill -0 "$LOAD_PID" 2>/dev/null; then
  echo "load still running after the final report: its result is unknown, stopping it; run FAILED" >&2
  stop_group "$LOAD_PGID" && LOAD_PGID=""; sync; exit 1
fi
check_load # exits 1 on a nonzero status; a load collected earlier had status 0
# the leader is gone: workers of its group may still run (bounded wait); anything left means result unknown
for i in $(seq 50); do group_workers "$LOAD_PGID" >/dev/null || break; sleep 0.2; done
if [ -n "$LOAD_PGID" ] && group_workers "$LOAD_PGID" >/dev/null; then
  echo "load leader exited but members of its group still run: result unknown, stopping them; run FAILED" >&2
  stop_group "$LOAD_PGID" && LOAD_PGID=""; sync; exit 1
fi
# the wait above can be long: re-check the helpers and the driver before declaring success
helpers_alive || { echo "a logger helper exited during the final wait; capture incomplete" >&2; sync; exit 1; }
health_gate || { sync; exit 1; }
if [ -n "$LOAD_PGID" ]; then stop_group "$LOAD_PGID" || { sync; exit 1; }; LOAD_PGID=""; fi # kills the anchor
# stop and reap the helpers first so their logs are complete, then flush everything
stop_helpers
sync "$OUT"/* || { echo "final flush of $OUT to disk failed" >&2; exit 1; }
echo "done: $OUT"
