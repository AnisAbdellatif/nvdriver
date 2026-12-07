#!/usr/bin/env bash
# Record what the STOCK nvidia driver does when AC is unplugged under GPU load (issue #753, step 4 baseline).
# Read-only apart from the optional load command; never touches nvidia_rs, sysfs resets or module state.
#
# usage: bash tools/ac_unplug_log.sh [-d SECONDS] [-i INTERVAL] [-- LOAD_CMD ARGS...]
#   e.g. bash tools/ac_unplug_log.sh -d 120 -- python3 tools/gpu_load.py 110
# Start it on AC, wait for "UNPLUG NOW", pull the adapter, wait for the end, replug.
# Output: reports/ac-unplug-stock/<timestamp>/ (synced to disk every sample, survives a power-off).
set -u
DUR=90 INT=0.5
while getopts d:i: o; do case $o in d) DUR=$OPTARG;; i) INT=$OPTARG;; *) exit 2;; esac; done
shift $((OPTIND - 1)); [ "${1:-}" = -- ] && shift

cd "$(dirname "$0")/.." || exit 1
# Health gate from AGENTS.md section 2: nothing opens /dev/nvidia* on a sick driver.
if ps -eo stat,comm | grep -qE '^D.*(nv_open_q|nvidia)'; then echo "D-state nvidia task: stop"; exit 1; fi
command -v nvidia-smi >/dev/null || { echo "no nvidia-smi"; exit 1; }
lsmod | grep -q '^nvidia ' || { echo "stock nvidia not loaded; this logs the stock baseline only"; exit 1; }

PS=/sys/class/power_supply
AC=$(ls -d $PS/A* 2>/dev/null | head -1); BAT=$(ls -d $PS/BAT* 2>/dev/null | head -1)
[ -n "$AC" ] && [ -n "$BAT" ] || { echo "no AC/battery supply found"; exit 1; }
[ "$(cat "$AC/online")" = 1 ] || { echo "start on AC"; exit 1; }

OUT=reports/ac-unplug-stock/$(date +%Y%m%d-%H%M%S); mkdir -p "$OUT"
B() { timeout 10 "$@"; }
{
  date -Is; uname -r; cat /proc/sys/kernel/tainted; cat /proc/driver/nvidia/version
  B nvidia-smi -q -d POWER,CLOCK,PERFORMANCE
  cat /sys/class/dmi/id/{sys_vendor,product_name,bios_version} 2>/dev/null
} > "$OUT/before.txt" 2>&1
sync

PIDS=()
command -v acpi_listen >/dev/null && { acpi_listen > "$OUT/acpi_events.log" 2>&1 & PIDS+=($!); }
udevadm monitor -k -u -s power_supply -p > "$OUT/uevents.log" 2>&1 & PIDS+=($!)
journalctl -k -f -o short-precise --no-pager > "$OUT/kernel.log" 2>&1 & PIDS+=($!)
if [ $# -gt 0 ]; then "$@" > "$OUT/load.log" 2>&1 & PIDS+=($!); echo "load pid $!: $*"; fi
trap 'kill "${PIDS[@]}" 2>/dev/null' EXIT

Q=timestamp,power.draw,power.limit,power.max_limit,clocks.sm,clocks.mem,pstate,temperature.gpu,utilization.gpu,clocks_throttle_reasons.active
echo "t_epoch,ac,bat_status,bat_w,$Q" > "$OUT/samples.csv"
echo "logging to $OUT for ${DUR}s -- UNPLUG NOW (after the load ramps up), replug at the end"
END=$(( $(date +%s) + DUR )); prev=1
while [ "$(date +%s)" -lt "$END" ]; do
  ac=$(cat "$AC/online"); st=$(cat "$BAT/status")
  uw=$(( $(cat "$BAT/power_now" 2>/dev/null || echo 0) / 1000000 ))
  g=$(B nvidia-smi --query-gpu=$Q --format=csv,noheader,nounits 2>&1 | tr -d ' ')
  echo "$(date +%s.%N),$ac,$st,$uw,$g" >> "$OUT/samples.csv"
  [ "$ac" != "$prev" ] && { echo "AC $prev -> $ac at $(date +%T.%N)" | tee -a "$OUT/events.txt"; prev=$ac; }
  sync "$OUT/samples.csv" 2>/dev/null || sync
  sleep "$INT"
done
{ date -Is; B nvidia-smi -q -d POWER,CLOCK,PERFORMANCE; } > "$OUT/after.txt" 2>&1
sync; echo "done: $OUT"
