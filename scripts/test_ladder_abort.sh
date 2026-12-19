#!/usr/bin/env bash
# test_ladder_abort.sh - run_scale_ladder.sh's abort must reach the rung's
# Shadow. Runs the real ladder script in a throwaway copy of the checkout
# layout where run_sim.sh, generate_config.py and ksm_check.sh are stubs. The
# stub run_sim.sh launches a stand-in Shadow in the real shape (the ladder's
# `setsid ./run_sim.sh &`, then run_sim.sh's own `setsid shadow &`: a session
# inside a session, which `pgrep -s` could not see into), records it in
# <run_dir>/.shadow_pid and waits for it. --min-disk-gb is set above any
# disk, so the first sample aborts the rung.
#   - the stand-in Shadow is gone within the abort window;
#   - the ladder logs ABORT and stops with rc 1;
#   - a leftover <rung>.rundir of an earlier ladder is not signalled.
# Takes about 35 s (the ladder's 30 s sample sleep).
#
# Usage: ./scripts/test_ladder_abort.sh
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LADDER="${1:-$SCRIPT_DIR/run_scale_ladder.sh}"
T=$(mktemp -d "${TMPDIR:-/tmp}/laddertest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

REPO="$T/repo"; OUT="$T/out"
mkdir -p "$REPO/scripts" "$OUT"
cp "$LADDER" "$REPO/scripts/run_scale_ladder.sh"
cp "$SCRIPT_DIR/run_dir_lib.sh" "$REPO/scripts/"
[[ -e "$SCRIPT_DIR/../venv" ]] && ln -s "$(readlink -f "$SCRIPT_DIR/../venv")" "$REPO/venv"
cat > "$REPO/scripts/generate_config.py" <<'PYEOF'
import sys
out = sys.argv[sys.argv.index("-o") + 1]
open(out, "w").write("general:\n  stop_time: 8h\nagents:\n  user-001:\n    daemon: monerod\n    activity_start_time: 60\n")
PYEOF
printf '#!/bin/bash\nexit 0\n' > "$REPO/scripts/ksm_check.sh"; chmod +x "$REPO/scripts/ksm_check.sh"
# Stand-in run_sim.sh: allocate a run dir, launch "Shadow" under setsid, write
# the pid file the way run_sim.sh does, wait for it.
cat > "$REPO/run_sim.sh" <<'SHEOF'
#!/bin/bash
source "$(dirname "$0")/scripts/run_dir_lib.sh"
while [[ $# -gt 0 ]]; do [[ $1 == --run-dir-file ]] && rdf=$2; shift; done
run="$(dirname "$rdf")/run_$$"; mkdir -p "$run"
echo "$run" > "$rdf"
# (--default-signal: a script's background job starts with SIGINT ignored;
# the stand-in should stop on the ladder's SIGINT instead of waiting for
# its SIGKILL a minute later.)
setsid env --default-signal=INT sleep 600 &
shadow=$!
echo "$shadow $(proc_starttime "$shadow")" > "$run/.shadow_pid"
echo "$shadow $(ps -o sid= -p "$shadow" | tr -d ' ') $$ $(ps -o sid= -p $$ | tr -d ' ')" > "$(dirname "$rdf")/shape"
wait "$shadow"
exit 1
SHEOF
chmod +x "$REPO/run_sim.sh"
echo "general: {stop_time: 8h}" > "$T/rung1.scenario.yaml"

# A leftover .rundir from an earlier ladder into the same out dir, naming a
# live process that is not this rung's Shadow.
setsid sleep 600 & BYSTANDER=$!; PIDS+=("$BYSTANDER")
mkdir -p "$OUT/old_run"
echo "$BYSTANDER $(awk '{print $22}' "/proc/$BYSTANDER/stat")" > "$OUT/old_run/.shadow_pid"
echo "$OUT/old_run" > "$OUT/rung1.rundir"

setsid bash "$REPO/scripts/run_scale_ladder.sh" --no-ksm-check --min-disk-gb 999999999 "$OUT" "$T/rung1.scenario.yaml" > "$T/ladder.out" 2>&1 &
LPID=$!; PIDS+=("$LPID")
for ((i = 0; i < 100; i++)); do [[ -s "$OUT/shape" ]] && break; sleep 0.1; done
read -r shadow shadow_sid runsim runsim_sid < "$OUT/shape" 2>/dev/null || shadow=""
[[ -n "$shadow" ]] || { fail "the stub run_sim.sh never launched: $(cat "$T/ladder.out" "$OUT"/*.log 2>/dev/null | tail -5)"; echo "== $fails failure(s)"; exit 1; }
PIDS+=("$shadow" "$runsim")
check "launch shape: Shadow is in its own session, not run_sim.sh's" [ "$shadow_sid" != "$runsim_sid" ]

# The first sample aborts: INT, then KILL after at most 60 s.
for ((i = 0; i < 80; i++)); do kill -0 "$shadow" 2>/dev/null || break; sleep 1; done
check "the abort reached the rung's Shadow" bash -c "! kill -0 $shadow 2>/dev/null"
for ((i = 0; i < 60; i++)); do kill -0 "$LPID" 2>/dev/null || break; sleep 1; done
if kill -0 "$LPID" 2>/dev/null; then fail "ladder still running"; else wait "$LPID"; check "ladder stopped with rc 1" [ $? -eq 1 ]; fi
check "ladder.log has the ABORT line" grep -q "ABORT rung1" "$OUT/ladder.log"
check "ladder.log has LADDER STOP" grep -q "LADDER STOP at rung1" "$OUT/ladder.log"
check "the earlier ladder's process was not signalled" kill -0 "$BYSTANDER"
[[ $fails -eq 0 ]] || { cat "$OUT/ladder.log"; cat "$T/ladder.out"; }

echo "== $fails failure(s)"
exit $fails
