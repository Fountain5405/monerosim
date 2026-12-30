#!/usr/bin/env bash
# test_shadow_pid_liveness.sh - a run stays live while its Shadow lives.
#
# A fake run dir and /tmp namespace whose run_sim.sh is dead (.owner_pid names
# no process) and whose Shadow is a live stand-in (.shadow_pid) must be live
# for every tool that asks: run_dir_state (bash), run_state (Python),
# sweep_stale_runs.sh (not swept, even with --delete), compress_archives.sh
# (nothing gzipped) and the disk reservation (run_sim_helpers.py live-runs).
# A reused pid (wrong start time) does not count. Once the stand-in is killed
# the run is stale again and both tools act on it.
#
# Usage: ./scripts/test_shadow_pid_liveness.sh
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"
PY="$SCRIPT_DIR/../venv/bin/python"; [[ -x "$PY" ]] || PY=python3
T=$(mktemp -d "${TMPDIR:-/tmp}/shadowpid.XXXX") || { echo "mktemp failed" >&2; exit 1; }
STANDIN=""
trap '[[ -n "$STANDIN" ]] && kill "$STANDIN" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

ID=20260101_000000_detached
RUN="$T/archive/$ID"; NS="$T/tmp/monerosim-$ID"
mkdir -p "$RUN/daemon_logs/miner-001" "$RUN/shadow_output" "$NS/shared" "$NS/monero-miner-001"
echo "a log line" > "$RUN/daemon_logs/miner-001/bitmonero.log"
echo "999999 1" > "$RUN/.owner_pid"; echo "999999 1" > "$NS/.owner_pid"   # run_sim.sh: gone

# The stand-in Shadow: its own session, like run_sim.sh's `setsid shadow &`.
setsid sleep 600 &
STANDIN=$!
start=$(proc_starttime "$STANDIN")
echo "$STANDIN $start" > "$RUN/.shadow_pid"; echo "$STANDIN $start" > "$NS/.shadow_pid"

py_state(){ "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import run_dirs; from pathlib import Path; print(run_dirs.run_state(Path(sys.argv[2])))' "$SCRIPT_DIR" "$1"; }
# PYTHONPATH: this checkout's run_dirs.py, not one an installed venv resolves.
live_runs(){ PYTHONPATH="$SCRIPT_DIR/.." "$PY" "$SCRIPT_DIR/run_sim_helpers.py" live-runs --archive-base "$T/archive" --tmp-root "$T/tmp" 2>/dev/null; }

echo "== dead run_sim.sh, live Shadow: the run is live"
check "run_dir_state (run dir) = live"   [ "$(run_dir_state "$RUN")" = live ]
check "run_dir_state (namespace) = live" [ "$(run_dir_state "$NS")" = live ]
check "run_dir_owner_is_live is false"   bash -c "source '$SCRIPT_DIR/run_dir_lib.sh'; ! run_dir_owner_is_live '$RUN'"
check "run_dir_shadow_pid names the stand-in" [ "$(run_dir_shadow_pid "$RUN")" = "$STANDIN" ]
check "run_state (Python, run dir) = live"   [ "$(py_state "$RUN")" = live ]
check "run_state (Python, namespace) = live" [ "$(py_state "$NS")" = live ]
out=$(bash "$SCRIPT_DIR/sweep_stale_runs.sh" "$T/tmp")
grep -q "^live .*monerosim-$ID" <<<"$out" && pass "sweep lists it live" || fail "sweep: $out"
grep -q -- "--finish" <<<"$out" && pass "sweep names --finish" || fail "sweep does not name --finish: $out"
bash "$SCRIPT_DIR/sweep_stale_runs.sh" --delete "$T/tmp" > /dev/null
check "sweep --delete leaves the namespace" [ -d "$NS/monero-miner-001" ]
out=$(bash "$SCRIPT_DIR/compress_archives.sh" "$RUN" 2>&1)
check "compress_archives leaves the log plain" [ -f "$RUN/daemon_logs/miner-001/bitmonero.log" ]
check "compress_archives made no .gz" [ ! -e "$RUN/daemon_logs/miner-001/bitmonero.log.gz" ]
grep -q "LIVE" <<<"$out" && pass "compress_archives says LIVE" || fail "compress_archives: $out"
out=$(live_runs)
grep -q "^$ID"$'\t'"$STANDIN"$'\t' <<<"$out" && pass "disk reservation lists the run (pid = Shadow's)" || fail "live-runs: '$out'"

echo "== a reused pid (other start time) is not this run's Shadow"
echo "$STANDIN $((start + 1))" > "$RUN/.shadow_pid"
check "run_dir_state = incomplete" [ "$(run_dir_state "$RUN")" = incomplete ]
check "run_state (Python) = incomplete" [ "$(py_state "$RUN")" = incomplete ]
echo "$STANDIN $start" > "$RUN/.shadow_pid"

echo "== stand-in killed: stale again"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
check "run_dir_state (run dir) = incomplete" [ "$(run_dir_state "$RUN")" = incomplete ]
check "run_state (Python) = incomplete"      [ "$(py_state "$RUN")" = incomplete ]
check "run_dir_shadow_pid finds nothing"     bash -c "source '$SCRIPT_DIR/run_dir_lib.sh'; ! run_dir_shadow_pid '$RUN'"
check "disk reservation no longer lists it"  [ -z "$(live_runs)" ]
out=$(bash "$SCRIPT_DIR/sweep_stale_runs.sh" "$T/tmp")
grep -q "^unarch .*monerosim-$ID" <<<"$out" && pass "sweep lists it never archived" || fail "sweep: $out"
mkdir -p "$RUN/shadow_output"; echo "MONEROSIM_DAEMON_DATA_DIR=\"$NS\"" > "$RUN/shadow_output/run_env.sh"
out=$(bash "$SCRIPT_DIR/compress_archives.sh" "$RUN" 2>&1)
check "compress_archives leaves it for --finish" [ ! -e "$RUN/daemon_logs/miner-001/bitmonero.log.gz" ]
grep -q -- "--finish" <<<"$out" && pass "compress_archives names --finish" || fail "compress_archives: $out"
rm "$RUN/.shadow_pid"       # as run_sim.sh does once the run is archived
bash "$SCRIPT_DIR/compress_archives.sh" "$RUN" > /dev/null 2>&1
check "compress_archives gzips it once it is archived" [ -f "$RUN/daemon_logs/miner-001/bitmonero.log.gz" ]
bash "$SCRIPT_DIR/sweep_stale_runs.sh" --delete "$T/tmp" > /dev/null
check "sweep --delete leaves the only copy" [ -d "$NS" ]
bash "$SCRIPT_DIR/sweep_stale_runs.sh" --delete --include-unarchived "$T/tmp" > /dev/null
check "sweep --delete --include-unarchived removes the namespace" [ ! -d "$NS" ]

echo "== run_sim.sh's launch writes .shadow_pid (stand-in Shadow binary)"
# The real plan_and_launch_shadow with SHADOW_BIN = a script named "shadow"
# that blocks on a fifo. MONEROSIM_SHADOW_CPU_PINNING=0 skips the CPU planner.
RUN_SIM="$SCRIPT_DIR/../run_sim.sh"
body=$(awk '/^plan_and_launch_shadow\(\) \{/{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
[[ -n "$body" ]] || { echo "FAIL cannot extract plan_and_launch_shadow"; exit 1; }
eval "$body"
log_info(){ :; }; log_warn(){ echo "WARN $*"; }
mkdir -p "$T/bin" "$T/launch/run/shadow_output" "$T/launch/ns"; mkfifo "$T/fifo"
printf '#!/bin/bash\nexec 3<>"%s"\nread -r _ <&3\n' "$T/fifo" > "$T/bin/shadow"; chmod +x "$T/bin/shadow"
SHADOW_BIN="$T/bin/shadow"; RUN_DIR="$T/launch/run"; ARCHIVE_DIR="$RUN_DIR"; RUN_TMP_DIR="$T/launch/ns"
SHADOW_OUTPUT="$RUN_DIR/shadow_output"; DATA_DIR="$RUN_DIR/shadow.data";
echo "general:" > "$SHADOW_OUTPUT/shadow_agents.yaml"
MONEROSIM_SHADOW_CPU_PINNING=0 plan_and_launch_shadow 9<&0
STANDIN=$SHADOW_PID
want="$SHADOW_PID $(proc_starttime "$SHADOW_PID")"
check "run dir .shadow_pid = '<pid> <starttime>' of the launched process" [ "$(cat "$RUN_DIR/.shadow_pid" 2>/dev/null)" = "$want" ]
check "namespace .shadow_pid is the same" [ "$(cat "$RUN_TMP_DIR/.shadow_pid" 2>/dev/null)" = "$want" ]
check "start time recorded is a number" bash -c "[[ '$want' =~ ^[0-9]+\ [1-9][0-9]*$ ]]"
check "the pid is the Shadow process itself (comm shadow)" [ "$(cat "/proc/$SHADOW_PID/comm")" = shadow ]
check "it runs in its own session" [ "$(ps -o sid= -p "$SHADOW_PID" | tr -d ' ')" = "$SHADOW_PID" ]
check "run_dir_state = live with no .owner_pid at all" [ "$(run_dir_state "$RUN_DIR")" = live ]
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""

echo "== $fails failure(s)"
exit $fails
