#!/usr/bin/env bash
# test_check_sim_shadow_pid.sh - check_sim.sh finds a run's Shadow.
# Fake run dirs with stand-in processes:
#   - .shadow_pid names the process (whatever its argv)          -> found
#   - no .shadow_pid, argv `shadow -d <data dir> cfg`            -> found
#   - no .shadow_pid, argv `shadow --parallelism 18 -d <data dir> cfg`
#     (run_sim.sh's usual launch; the old pattern missed it)     -> found
#   - .shadow_pid of a dead process, nothing else                -> not found
#   - a detached run (Shadow alive, run_sim.sh gone)             -> names --finish
# Only the "Process Status" section of the output is judged.
#
# Usage: ./scripts/test_check_sim_shadow_pid.sh
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECK="$SCRIPT_DIR/check_sim.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/checksim.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
unset MONEROSIM_RUN_DIR

# A stand-in whose argv[0] is "shadow" and that takes any arguments: a bash
# script named shadow that blocks on a fifo (no child process to orphan).
mkdir -p "$T/bin"; mkfifo "$T/fifo"
printf '#!/bin/bash\nexec 3<>"%s"\nread -r _ <&3\n' "$T/fifo" > "$T/bin/shadow"; chmod +x "$T/bin/shadow"

mk_run() { RUN="$T/$1"; mkdir -p "$RUN/shadow.data/hosts/miner-001" "$RUN/shadow_output"; echo "999999 1" > "$RUN/.owner_pid"; }
status() { timeout 120 bash "$CHECK" "$RUN" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | sed -n '/Process Status/,/Run dir:/p'; }
expect_pid() { local what="$1" pid="$2" out; out=$(status)
    if grep -q "Shadow running (PID $pid)" <<<"$out"; then pass "$what"; else fail "$what: $out"; fi; }

echo "== .shadow_pid"
mk_run with_pidfile
setsid sleep 600 & p=$!; PIDS+=("$p")
echo "$p $(awk '{print $22}' "/proc/$p/stat")" > "$RUN/.shadow_pid"
expect_pid "found through .shadow_pid" "$p"
out=$(status)
grep -q -- "run_sim.sh --finish $RUN" <<<"$out" && pass "detached run: names --finish" || fail "no --finish hint: $out"
kill "$p"; wait "$p" 2>/dev/null
out=$(status)
grep -q "Shadow running" <<<"$out" && fail "dead .shadow_pid reported as running: $out" || pass "dead .shadow_pid: not running"

echo "== no .shadow_pid: argv fallback"
mk_run plain_argv
"$T/bin/shadow" -d "$RUN/shadow.data" "$RUN/shadow_output/shadow_agents.yaml" & p=$!; PIDS+=("$p")
sleep 0.3
expect_pid "shadow -d <dir>" "$p"
kill "$p"; wait "$p" 2>/dev/null

mk_run parallelism_argv
"$T/bin/shadow" --parallelism 18 -d "$RUN/shadow.data" "$RUN/shadow_output/shadow_agents.yaml" & p=$!; PIDS+=("$p")
sleep 0.3
expect_pid "shadow --parallelism 18 -d <dir>" "$p"
mk_run other_run   # another run's check must not pick that process up
out=$(status)
grep -q "Shadow running" <<<"$out" && fail "matched another run's Shadow: $out" || pass "another run's Shadow is not matched"
kill "$p"; wait "$p" 2>/dev/null

echo "== $fails failure(s)"
exit $fails
