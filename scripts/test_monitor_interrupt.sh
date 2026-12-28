#!/usr/bin/env bash
# test_monitor_interrupt.sh - INT, TERM and HUP end run_sim.sh's live progress
# monitor within seconds, not at the end of its refresh sleep (up to
# MONITOR_INTERVAL = 30 s), and the sleep does not outlive it.
#
# Extracts live_progress_monitor and on_signal from run_sim.sh and runs them in
# a child bash against a stand-in Shadow (a sleep this test starts) and an
# empty Shadow log.
#
# Usage: ./scripts/test_monitor_interrupt.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
T=$(mktemp -d "${TMPDIR:-/tmp}/monitorint.XXXX") || { echo "mktemp failed" >&2; exit 1; }
standin=""; child=""
trap '[[ -n "$standin" ]] && kill "$standin" 2>/dev/null; [[ -n "$child" ]] && kill "$child" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

for fn in live_progress_monitor on_signal install_signal_traps shadow_is_running; do
    awk -v n="$fn" '$0 ~ "^"n"\\(\\) \\{"{f=1} f{print} f&&/^\}/{exit}' run_sim.sh
done > "$T/funcs.sh"
grep -q live_progress_monitor "$T/funcs.sh" || { fail "no live_progress_monitor in run_sim.sh"; exit 1; }

sleep 600 & standin=$!
: > "$T/shadow.log"
cat > "$T/driver.sh" <<DRV
source "$REPO/scripts/run_dir_lib.sh"
source "$T/funcs.sh"
BOLD=""; DIM=""; NC=""; CYAN=""; YELLOW=""; RED=""; GREEN=""
MONITOR_INTERVAL=30; RUN_NAME=t; START_TIME_FMT=now; RUN_DIR="$T"; SHADOW_LOG="$T/shadow.log"
CFG_TOTAL=0; CFG_MINERS=0; CFG_USERS=0; CFG_RELAYS=0
SHADOW_PID=$standin; SHADOW_START=\$(proc_starttime $standin)
install_signal_traps
live_progress_monitor $standin "$T/shadow.log"
echo "monitor returned"
DRV

for sig in INT TERM HUP; do
    echo "== $sig during the refresh sleep"
    # A background job of a script starts with SIGINT ignored; reset it, as a
    # foreground run_sim.sh has it (HUP too, ignored under nohup). setsid: its own session.
    python3 -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); signal.signal(signal.SIGHUP, signal.SIG_DFL); os.execvp("setsid", ["setsid", "bash", sys.argv[1]])' \
        "$T/driver.sh" > "$T/out.$sig" 2>&1 &
    child=$!
    sleep 3                       # well inside the 30 s sleep
    kids_before=$(pgrep -P "$child" sleep | head -1)
    kill -s "$sig" "$child"
    t0=$SECONDS
    while kill -0 "$child" 2>/dev/null && (( SECONDS - t0 < 10 )); do sleep 0.2; done
    took=$((SECONDS - t0))
    if kill -0 "$child" 2>/dev/null; then fail "$sig: still running after ${took}s"; kill "$child"; else pass "$sig: exited within ${took}s (limit 2)"; (( took <= 2 )) || fail "$sig took ${took}s"; fi
    wait "$child" 2>/dev/null; rc=$?
    case $sig in INT) want=130 ;; TERM) want=143 ;; HUP) want=129 ;; esac
    [[ $rc -eq $want ]] && pass "$sig: exit status $rc" || fail "$sig: exit status $rc, want $want"
    grep -q "run_sim.sh stopped" "$T/out.$sig" && pass "$sig: on_signal ran (says how to resume)" || fail "$sig: no on_signal message"
    if [[ -n "$kids_before" ]]; then
        sleep 0.5
        kill -0 "$kids_before" 2>/dev/null && { fail "$sig: the sleep (pid $kids_before) outlived the script"; kill "$kids_before"; } || pass "$sig: the sleep did not outlive the script"
    else
        fail "$sig: could not find the monitor's sleep child"
    fi
    child=""
done

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
