#!/usr/bin/env bash
# test_daemon_stdout_flag.sh - run_sim.sh's --daemon-stdout flag parsing.
#
# Drives the real argument loop (extracted from run_sim.sh):
#   no flag                    -> DAEMON_STDOUT_REQUEST empty
#   --daemon-stdout keep       -> keep
#   --daemon-stdout discard    -> discard
#   --daemon-stdout quiet      -> exit 1
#   --daemon-stdout (no value) -> exit 1
#
# Usage: ./scripts/test_daemon_stdout_flag.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

ARG_LOOP=$(awk '/^while \[\[ \$# -gt 0 \]\]; do/{f=1} f{print} f&&/^done/{exit}' run_sim.sh)
[[ -n "$ARG_LOOP" ]] || { echo "could not extract the argument loop from run_sim.sh"; exit 1; }
eval "parse_args() { $ARG_LOOP
}"

YELLOW=""; NC=""
usage(){ exit 0; }

defaults() {
    eval "$(grep -E '^(CLOCK_MODE|CLOCK_EXPLICIT|DAEMON_STDOUT_REQUEST)=' run_sim.sh | sed 's/ *#.*//')"
    CONFIG=""; RUN_NAME=""; REACHABLE=""; TURNOVER_SESSION=""; TURNOVER_DOWNTIME=""
    TURNOVER_MAX_SESSION=""; KSM_OPTIN=false; SHOW_MONITOR=true; RUN_ANALYZE=false
    DO_BUILD=true; BLOCKCHAIN_ARCHIVE_PCT=""; ARCHIVE_BASE=""; RUN_DIR_FILE=""
    PREFLIGHT_ONLY=false; NO_ARCHIVE=false; NO_CLEAN=false; ALLOW_SHARED_PATHS=false
    DATA_BASE=""; RAMDISK_REQUEST=""
}
parse_rc() { ( defaults; parse_args "$@" ) >/dev/null 2>&1; }

echo "== parsing"
defaults; parse_args --config x.yaml
[[ -z "${DAEMON_STDOUT_REQUEST:-}" ]] && pass "no flag -> empty" || fail "no flag gave '$DAEMON_STDOUT_REQUEST'"

defaults; parse_args --config x.yaml --daemon-stdout keep
[[ "${DAEMON_STDOUT_REQUEST:-}" == "keep" ]] && pass "keep" || fail "keep gave '${DAEMON_STDOUT_REQUEST:-}'"

defaults; parse_args --config x.yaml --daemon-stdout discard
[[ "${DAEMON_STDOUT_REQUEST:-}" == "discard" ]] && pass "discard" || fail "discard gave '${DAEMON_STDOUT_REQUEST:-}'"

parse_rc --config x.yaml --daemon-stdout quiet; rc=$?
[[ $rc -eq 1 ]] && pass "invalid value -> exit 1" || fail "quiet rc $rc"
parse_rc --config x.yaml --daemon-stdout; rc=$?
[[ $rc -eq 1 ]] && pass "missing value -> exit 1" || fail "missing value rc $rc"

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
