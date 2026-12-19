#!/usr/bin/env bash
# test_failed_run_state.sh - a run that failed before Shadow started
# (run_sim.sh leaves .failed_before_launch in its run dir) is in the state
# "failed": not live, not "incomplete", and deletable. Checked in every tool
# that asks: run_dir_state (bash), run_state (Python), the wizard's lister and
# menu, check_sim.sh, prune_archives.sh, compress_archives.sh.
#
# Usage: ./scripts/test_failed_run_state.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
# shellcheck source=run_dir_lib.sh
source scripts/run_dir_lib.sh
PY="$REPO/venv/bin/python"; [[ -x "$PY" ]] || PY=python3
T=$(mktemp -d "${TMPDIR:-/tmp}/failedrun.XXXX") || { echo "mktemp failed" >&2; exit 1; }
standin=""
trap '[[ -n "$standin" ]] && kill "$standin" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
ok(){ if eval "$1"; then pass "$2"; else fail "$2"; fi; }

B="$T/base"; mkdir -p "$B"
F="$B/20260101_000001_failed"; mkdir -p "$F/shadow_output"
echo "2026-01-01T00:00:00Z: Config generation failed (exit 1)" > "$F/.failed_before_launch"
echo "build log" > "$F/build.log"
I="$B/20260101_000002_incomplete"; mkdir -p "$I"
FL="$B/20260101_000003_failedlive"; mkdir -p "$FL"
echo "x" > "$FL/.failed_before_launch"
sleep 300 & standin=$!
echo "$standin $(proc_starttime "$standin")" > "$FL/.owner_pid"
FC="$B/20260101_000004_failedsummary"; mkdir -p "$FC"
echo "x" > "$FC/.failed_before_launch"; echo done > "$FC/summary.txt"
py_state(){ PYTHONPATH="$REPO" "$PY" -c 'import sys; from pathlib import Path; from scripts import run_dirs; print(run_dirs.run_state(Path(sys.argv[1])))' "$1"; }

echo "== state"
ok '[[ "$(run_dir_state "$F")" == failed ]]'  "run_dir_state: marker, no live pid -> failed"
ok '[[ "$(py_state "$F")" == failed ]]'       "run_state: marker, no live pid -> failed"
ok '[[ "$(run_dir_state "$I")" == incomplete ]]' "run_dir_state: no marker -> still incomplete"
ok '[[ "$(py_state "$I")" == incomplete ]]'   "run_state: no marker -> still incomplete"
ok '[[ "$(run_dir_state "$FL")" == live ]]'   "run_dir_state: a live pid beats the marker"
ok '[[ "$(py_state "$FL")" == live ]]'        "run_state: a live pid beats the marker"
ok '[[ "$(run_dir_state "$FC")" == failed ]]' "run_dir_state: marker beats summary.txt"
ok '[[ "$(py_state "$FC")" == failed ]]'      "run_state: marker beats summary.txt"
ok '! run_dir_is_live "$F"'                   "a failed run is not live"
out=$(resolve_run_dir "$F" 2>&1 >/dev/null)
ok 'grep -q "(failed)" <<<"$out"'             "resolve_run_dir announces (failed)"

echo "== lister and wizard menu"
L=$("$PY" scripts/run_dirs.py list --base "$B")
ok 'grep -q "^20260101_000001_failed	failed	" <<<"$L"' "lister: failed"
ok 'grep -q "^20260101_000002_incomplete	incomplete	" <<<"$L"' "lister: incomplete unchanged"
OUT=$(MONEROSIM_ARCHIVE_BASE="$B" timeout 30 bash -c 'source ./start_here.sh >/dev/null 2>&1 </dev/null; load_archived_runs name; show_archived_runs' 2>&1 | sed 's/\x1b\[[0-9;]*m//g')
ok 'grep -Eq "^[0-9]+ +[0-9]+[KMGT] +failed +20260101_000001_failed" <<<"$OUT"' "wizard list shows it selectable (numbered), state failed"
ok 'grep -Eq "^-- .*live.* 20260101_000003_failedlive" <<<"$OUT"' "wizard list: a live pid still makes it live"

echo "== check_sim.sh"
out=$(bash scripts/check_sim.sh "$F" 2>&1); rc=$?
ok '[[ $rc -ne 0 ]]' "exits non-zero"
ok 'grep -q "failed before" <<<"$out" && grep -q "Config generation failed" <<<"$out"' "says it failed before launch, with the reason"
ok '! grep -q "not started yet" <<<"$out"' "does not call it not-started-yet"

echo "== prune_archives.sh"
out=$(bash scripts/prune_archives.sh --dry-run "$F" 2>&1)
ok 'grep -q "failed before launch" <<<"$out"' "names the failure"
ok '! grep -q "no summary.txt" <<<"$out"' "does not ask for --force over a missing summary.txt"
out=$(bash scripts/prune_archives.sh --dry-run "$FL" 2>&1)
ok 'grep -q "LIVE" <<<"$out"' "a live run with a marker is still refused as LIVE"

echo "== compress_archives.sh"
out=$(bash scripts/compress_archives.sh "$F" 2>&1); rc=$?
ok '[[ $rc -eq 0 ]] && [[ -f "$F/build.log" ]]' "touches nothing, rc 0"

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
