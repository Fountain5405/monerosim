#!/usr/bin/env bash
# test_daemon_stdout_rotation.sh - run_sim.sh's log-rotation warning judges the
# daemon_stdout mode the generator will use: the --daemon-stdout flag when
# given (it overrides the config), else the config's value.
#
# Extracts warn_log_rotation from run_sim.sh and runs it against a stand-in
# python3 that answers like run_sim_helpers.py.
#
# Usage: ./scripts/test_daemon_stdout_rotation.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

src=$(awk '/^warn_log_rotation\(\) \{/{f=1} f{print} f&&/^\}/{exit}' run_sim.sh)
[[ -n "$src" ]] || { fail "run_sim.sh has no warn_log_rotation()"; echo "$fails FAILED"; exit 1; }
eval "$src"

SCRIPT_DIR=$REPO; CONFIG=cfg.yaml
WARNS=""; log_warn(){ WARNS+="$*"$'\n'; }
CONFIG_MODE=discard
# Stand-in for `python3 scripts/run_sim_helpers.py <cmd> ...`.
python3() {
    case "$2" in
        general-key) echo "$CONFIG_MODE" ;;
        check-log-rotation) echo "rotation is on" ;;
    esac
}

run() { WARNS=""; DAEMON_STDOUT_REQUEST=$1; CONFIG_MODE=$2; warn_log_rotation; }

echo "== rotation warning"
run "" discard;  [[ -n "$WARNS" ]] && pass "no flag, config discard -> warns" || fail "no flag, config discard: no warning"
run "" keep;     [[ -z "$WARNS" ]] && pass "no flag, config keep -> silent" || fail "no flag, config keep warned"
run keep discard; [[ -z "$WARNS" ]] && pass "--daemon-stdout keep beats config discard -> silent" || fail "flag keep, config discard warned"
run discard keep; [[ -n "$WARNS" ]] && pass "--daemon-stdout discard beats config keep -> warns" || fail "flag discard, config keep: no warning"
run keep discard; [[ "$DAEMON_STDOUT_EFFECTIVE" == keep ]] && pass "effective mode is the flag" || fail "effective '$DAEMON_STDOUT_EFFECTIVE'"

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
