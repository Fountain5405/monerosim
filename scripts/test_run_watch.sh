#!/usr/bin/env bash
# test_run_watch.sh - run_sim.sh's background watch (RUN-11): the sampler is
# started with the disk paths and stop time, every non-ok level reaches the
# alerts file (also with --no-monitor, which prints a banner instead of the live
# display), a sampler that cannot run is reported once, and the banner knows the
# stalled and disk levels.
#
# Extracts start_memory_monitor, print_memory_banner and free_kb_at from
# run_sim.sh (RUN_SIM_SH overrides the file) and runs them against a stand-in
# python3 that records its arguments and prints the level it is told to.
#
# Usage: ./scripts/test_run_watch.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
RUN_SIM="${RUN_SIM_SH:-$REPO/run_sim.sh}"
T=$(mktemp -d "${TMPDIR:-/tmp}/watchtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
SLEEPER=""
trap '[[ -n "$SLEEPER" ]] && kill "$SLEEPER" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

for fn in start_memory_monitor print_memory_banner free_kb_at; do
    src=$(awk -v n="$fn" '$0 ~ "^"n"\\(\\) \\{"{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
    [[ -n "$src" ]] || { fail "$RUN_SIM has no $fn()"; continue; }
    eval "$src"
done

RED=""; YELLOW=""; BOLD=""; NC=""

# Stand-in python3: logs its arguments, reads the active levels from $T/level
# (most severe first; "fail" = exit 1), writes one "<level>|message about
# <level>" line each to --status-file, as mem-sample does, and prints the first.
mkdir "$T/bin"
cat > "$T/bin/python3" <<'SHIM'
#!/bin/bash
echo "$*" >> "$SHIM_LOG"
level=$(cat "$SHIM_LEVEL")
[[ "$level" == fail ]] && exit 1
while [[ $# -gt 0 ]]; do [[ "$1" == --status-file ]] && sf=$2; shift; done
for l in $level; do echo "$l|message about $l"; done > "$sf"
echo "${level%% *}"
SHIM
chmod +x "$T/bin/python3"
export SHIM_LOG="$T/shim.log" SHIM_LEVEL="$T/level"

# watch LEVEL SECONDS -> runs the monitor loop for SECONDS against a stand-in "shadow"
watch() {
    echo "$1" > "$SHIM_LEVEL"; : > "$SHIM_LOG"; rm -f "$T/status" "$T/alerts"
    sleep 30 & SLEEPER=$!
    ( PATH="$T/bin:$PATH"; MEMORY_SAMPLE_INTERVAL=1; SHOW_MONITOR=false
      STOP_TIME_SECS=21600; DATA_DIR="$T/shadow.data"; RUN_TMP_ROOT="$T/tmproot"
      start_memory_monitor "$SLEEPER" "$T/m.csv" "$T/shadow.log" "$T/status" "$T/alerts" ) \
        > "$T/stdout" 2> "$T/stderr" &
    local mon=$!
    sleep "$2"
    kill "$SLEEPER" 2>/dev/null; wait "$SLEEPER" 2>/dev/null; SLEEPER=""
    wait "$mon" 2>/dev/null
}

echo "== the sampler is told where the run writes"
watch ok 1
grep -q -- "--disk-path $T/shadow.data" "$SHIM_LOG" && grep -q -- "--disk-path $T/tmproot" "$SHIM_LOG" \
    && pass "data dir and tmp root passed as --disk-path" || fail "disk paths missing: $(cat "$SHIM_LOG")"
grep -q -- "--stop-secs 21600" "$SHIM_LOG" && pass "stop time passed" || fail "no --stop-secs: $(cat "$SHIM_LOG")"
[[ ! -s "$T/alerts" ]] && pass "ok writes no alert" || fail "ok wrote: $(cat "$T/alerts")"

echo "== alerts reach the file and the terminal under --no-monitor"
for lv in stalled disk critical warn; do
    watch "$lv" 2
    grep -q "${lv^^}: message about $lv" "$T/alerts" 2>/dev/null \
        && pass "$lv recorded in the alerts file" || fail "$lv not in alerts file: $(cat "$T/alerts" 2>/dev/null)"
    [[ -s "$T/stderr" ]] && pass "$lv printed a banner without the monitor" || fail "$lv printed nothing"
done
watch stalled 2
grep -q "NOT ADVANCING" "$T/stderr" && pass "stalled banner says so" || fail "stalled banner: $(cat "$T/stderr")"
watch disk 2
grep -q "DISK NEARLY FULL" "$T/stderr" && pass "disk banner says so" || fail "disk banner: $(cat "$T/stderr")"
[[ $(grep -c DISK "$T/alerts") -eq 1 ]] && pass "a persisting alert is logged once, not every sample" || fail "alerts: $(cat "$T/alerts")"

echo "== a standing disk alert does not hide a stall (each condition is logged on its own)"
# Disk low from the first sample; the sim clock freezes later and recovers.
echo disk > "$SHIM_LEVEL"; : > "$SHIM_LOG"; rm -f "$T/status" "$T/alerts"
sleep 30 & SLEEPER=$!
( PATH="$T/bin:$PATH"; MEMORY_SAMPLE_INTERVAL=1; SHOW_MONITOR=false
  STOP_TIME_SECS=21600; DATA_DIR="$T/shadow.data"; RUN_TMP_ROOT="$T/tmproot"
  start_memory_monitor "$SLEEPER" "$T/m.csv" "$T/shadow.log" "$T/status" "$T/alerts" ) > "$T/stdout" 2> "$T/stderr" &
mon=$!
sleep 2.5; echo "disk stalled" > "$SHIM_LEVEL"
sleep 2.5; stalled_banners=$(grep -c "NOT ADVANCING" "$T/stderr")
echo disk > "$SHIM_LEVEL"
sleep 2.5; echo ok > "$SHIM_LEVEL"
sleep 2.5
kill "$SLEEPER" 2>/dev/null; wait "$SLEEPER" 2>/dev/null; SLEEPER=""; wait "$mon" 2>/dev/null
[[ $(grep -c " DISK: " "$T/alerts") -eq 1 ]] && pass "the disk alert is logged once" || fail "alerts: $(cat "$T/alerts")"
[[ $(grep -c " STALLED: message about stalled" "$T/alerts") -eq 1 ]] && pass "the stall is logged when it starts, under the standing disk alert" || fail "alerts: $(cat "$T/alerts")"
[[ "$stalled_banners" -eq 1 ]] && pass "and gets its banner" || fail "stall banners: $stalled_banners"
[[ $(grep -c " STALLED CLEARED" "$T/alerts") -eq 1 ]] && pass "the end of the stall is logged" || fail "alerts: $(cat "$T/alerts")"
[[ $(grep -c " DISK CLEARED" "$T/alerts") -eq 1 ]] && pass "the end of the disk alert is logged" || fail "alerts: $(cat "$T/alerts")"
[[ "$(grep -n "STALLED: \|STALLED CLEARED\|DISK CLEARED" "$T/alerts" | cut -d: -f1 | tr '\n' ' ')" == "2 3 4 " ]] && pass "in the order they happened" || fail "alerts: $(cat "$T/alerts")"

echo "== a sampler that cannot run is reported once"
watch fail 3
[[ $(grep -c SAMPLER "$T/alerts" 2>/dev/null) -eq 1 ]] && pass "one SAMPLER line" || fail "alerts: $(cat "$T/alerts" 2>/dev/null)"

echo "== free_kb_at measures the nearest existing parent"
# df is stubbed: two real readings taken at different instants differ whenever
# anything else writes to the disk.
df() { echo "${*: -1}" >> "$T/df_paths"; printf 'Filesystem 1K-blocks Used Available Use%% Mounted on\nfs 9 1 12345 1%% /\n'; }
a=$(free_kb_at "$T/not/there/yet")
[[ "$a" == 12345 ]] && pass "prints the Available column" || fail "free_kb_at gave '$a'"
[[ "$(cat "$T/df_paths")" == "$T" ]] && pass "missing path -> its nearest existing parent is measured" || fail "df was asked about: $(cat "$T/df_paths")"
unset -f df

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
