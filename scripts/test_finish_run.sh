#!/usr/bin/env bash
# test_finish_run.sh - `run_sim.sh --finish <run_dir>` against a fake run: a
# run dir + /tmp namespace as run_sim.sh leaves them when it dies after
# launching Shadow, with a stand-in process as the Shadow in .shadow_pid.
#   refusals:   run_sim.sh still alive / already archived / no .shadow_pid /
#               not a run dir / no value
#   happy path: --finish waits while the stand-in lives (owning the run
#               meanwhile, archiving nothing), then runs the real end of a
#               run: daemon logs archived, namespace removed, exit 0
#   dead on arrival: Shadow already gone and its log incomplete -> archived,
#               exit 1, exit code recorded as -1
# No Shadow, no simulation. The stand-in is the only process signalled.
#
# Usage: ./scripts/test_finish_run.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/finishtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
STANDIN=""; FINISHER=""
trap '[[ -n "$STANDIN" ]] && kill "$STANDIN" 2>/dev/null; [[ -n "$FINISHER" ]] && kill "$FINISHER" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }
export MONEROSIM_ARCHIVE_BASE="$T/archive"
unset MONEROSIM_RUN_DIR MONEROSIM_DAEMON_DATA_DIR MONEROSIM_SHARED_DIR

# mk_run ID -> a launched-but-unarchived run; sets RUN and NS.
mk_run() {
    local id="$1"
    RUN="$T/archive/$id"; NS="$T/tmp/monerosim-$id"
    mkdir -p "$RUN/shadow_output" "$RUN/shadow.data/hosts/miner-001" \
             "$NS/monero-miner-001/fake/lmdb" "$NS/shared/monitoring"
    echo "a log line" > "$NS/monero-miner-001/bitmonero.log"
    echo db > "$NS/monero-miner-001/fake/lmdb/data.mdb"
    echo '{}' > "$NS/shared/agent_registry.json"
    echo "x --data-dir=$NS/monero-miner-001 y" > "$RUN/shadow_output/shadow_agents.yaml"
    cp "$RUN/shadow_output/shadow_agents.yaml" "$RUN/shadow_agents.yaml"
    echo "general: {stop_time: 1h}" > "$RUN/input_config.yaml"
    echo "999999 1" > "$RUN/.owner_pid"; echo "999999 1" > "$NS/.owner_pid"
    cat > "$RUN/shadow_output/run_env.sh" <<ENV
MONEROSIM_RUN_ID="$id"
MONEROSIM_RUN_DIR="$RUN"
MONEROSIM_SHADOW_DATA_DIR="$RUN/shadow.data"
MONEROSIM_SHADOW_OUTPUT_DIR="$RUN/shadow_output"
MONEROSIM_DAEMON_DATA_DIR="$NS"
MONEROSIM_SHARED_DIR="$NS/shared"
MONEROSIM_CLOCK_MODE="bootfast"
MONEROSIM_DAEMON_STDOUT="discard"
MONEROSIM_RUN_TMP_DIR="$NS"
MONEROSIM_RUN_NAME="${id#*_*_}"
MONEROSIM_START_TIME="$(( $(date +%s) - 120 ))"
MONEROSIM_STOP_TIME_SECS="3600"
MONEROSIM_NO_ARCHIVE="false"
MONEROSIM_NO_CLEAN="false"
MONEROSIM_RUN_ANALYZE="false"
MONEROSIM_BLOCKCHAIN_ARCHIVE_PCT=""
ENV
}
standin() { setsid sleep 600 & STANDIN=$!; }
refuses() {   # refuses WHAT RC PATTERN args...
    local what="$1" rc_want="$2" pat="$3" out rc; shift 3
    out=$(timeout 60 bash "$RUN_SIM" "$@" 2>&1); rc=$?
    if [[ $rc -eq $rc_want ]] && grep -q -- "$pat" <<<"$out"; then pass "$what (rc $rc)"
    else fail "$what: rc=$rc, wanted $rc_want and /$pat/; output: $(tail -3 <<<"$out")"; fi
}

echo "== refusals"
mk_run 20260101_000000_refuse
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
write_owner_pid "$RUN/.owner_pid"       # this test shell plays a live run_sim.sh
refuses "run_sim.sh still alive" 1 "still alive" --finish "$RUN"
echo "999999 1" > "$RUN/.owner_pid"
touch "$RUN/summary.txt"; mv "$RUN/.shadow_pid" "$T/spid"       # as an archived run looks
refuses "already archived" 1 "already archived" --finish "$RUN"
mv "$T/spid" "$RUN/.shadow_pid"
rm "$RUN/summary.txt"; rm "$RUN/.shadow_pid"
refuses "no .shadow_pid" 1 "no .shadow_pid" --finish "$RUN"
standin2() { setsid sleep 600 & S2=$!; }; standin2
: > "$RUN/.shadow_pid"
refuses "empty .shadow_pid" 1 "empty or malformed" --finish "$RUN"
echo "$S2" > "$RUN/.shadow_pid"          # one token, and that pid is alive
refuses "one-token .shadow_pid" 1 "empty or malformed" --finish "$RUN"
echo "$S2 notanumber" > "$RUN/.shadow_pid"
refuses "malformed start time" 1 "empty or malformed" --finish "$RUN"
check "a malformed .shadow_pid archived nothing" [ -f "$NS/monero-miner-001/bitmonero.log" ]
kill "$S2"; wait "$S2" 2>/dev/null; rm "$RUN/.shadow_pid"
refuses "not a directory" 2 "not a directory" --finish "$T/archive/nope"
refuses "--finish without a value" 2 "--finish needs a value" --finish
check "refusals archived nothing" [ -f "$NS/monero-miner-001/bitmonero.log" ]
check "refusals left the stand-in alone" kill -0 "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""

echo "== happy path: waits for Shadow, then archives"
mk_run 20260101_000100_happy
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"; cp "$RUN/.shadow_pid" "$NS/.shadow_pid"
echo "Progress: 50%" > "$RUN/shadow_run.log"
# Relative to the caller's directory, not to the checkout.
( cd "$T/archive" && exec bash "$RUN_SIM" --finish 20260101_000100_happy ) > "$T/finish.out" 2>&1 &
FINISHER=$!
sleep 5
check "--finish is still waiting while Shadow lives" kill -0 "$FINISHER"
check "nothing archived yet" [ -f "$NS/monero-miner-001/bitmonero.log" ]
check "no daemon_logs/ yet" [ ! -e "$RUN/daemon_logs" ]
check "--finish owns the run meanwhile (.owner_pid)" [ "$(cut -d' ' -f1 "$RUN/.owner_pid" 2>/dev/null)" = "$FINISHER" ]
refuses "a second --finish meanwhile" 1 "still alive" --finish "$RUN"
printf 'Finished simulation\n** Shadow completed successfully\n' >> "$RUN/shadow_run.log"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
for _ in $(seq 90); do kill -0 "$FINISHER" 2>/dev/null || break; sleep 1; done
if kill -0 "$FINISHER" 2>/dev/null; then fail "--finish still running 90 s after Shadow exited"; rc=-1
else wait "$FINISHER"; rc=$?; FINISHER=""; fi
check "--finish exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "daemon log archived" [ -n "$(find "$RUN/daemon_logs" -name 'bitmonero.log*' 2>/dev/null)" ]
check "namespace removed" [ ! -e "$NS" ]
check ".shadow_pid removed from the run dir" [ ! -e "$RUN/.shadow_pid" ]
check "summary printed" grep -q "Simulation Results" "$T/finish.out"
check "exit code inferred 0" grep -q "Exit code: *0" "$T/finish.out"
[[ $fails -eq 0 ]] || tail -25 "$T/finish.out"
refuses "finishing it again" 1 "no .shadow_pid" --finish "$RUN"

echo "== Shadow already gone, log incomplete: archived, reported failed"
mk_run 20260101_000200_crashed
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
echo "Progress: 50%" > "$RUN/shadow_run.log"
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
check "exits 1 (rc=$rc)" [ "$rc" -eq 1 ]
grep -q "Exit code: *-1" <<<"$out" && pass "exit code recorded as -1" || fail "exit code: $(grep 'Exit code' <<<"$out")"
check "daemon log archived" [ -n "$(find "$RUN/daemon_logs" -name 'bitmonero.log*' 2>/dev/null)" ]
check "namespace removed" [ ! -e "$NS" ]

echo "== an archive that was interrupted: --finish does all of it again"
mk_run 20260101_000220_again
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
mkdir -p "$NS/shared/transactions" "$RUN/monitoring" "$RUN/transaction_registry/transactions"
echo '{"whole": true}' > "$NS/shared/monitoring/final_report.json"; echo '{"who' > "$RUN/monitoring/final_report.json"
echo 'from the first try' > "$RUN/summary.txt"     # written before the last archive steps
echo '{"tx": 1}' > "$NS/shared/transactions/w.jsonl"; echo '{"t' > "$RUN/transaction_registry/transactions/w.jsonl"
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
check "exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "the half-copied report is replaced" grep -q whole "$RUN/monitoring/final_report.json"
check "the half-copied ledger is replaced" grep -q '"tx": 1' "$RUN/transaction_registry/transactions/w.jsonl"
check "the summary is written again" bash -c '[[ -s "$1" ]] && ! grep -q "from the first try" "$1"' _ "$RUN/summary.txt"
check "no copy inside the copy" [ ! -e "$RUN/monitoring/monitoring" -a ! -e "$RUN/transaction_registry/transactions/transactions" ]

refuses "now it is archived: --finish has nothing to do" 1 "already archived" --finish "$RUN"

echo "== a --no-archive run: namespace kept and marked, a second --finish says why there is nothing to do"
mk_run 20260101_000250_noarch
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"; cp "$RUN/.shadow_pid" "$NS/.shadow_pid"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
sed -i 's|^MONEROSIM_NO_ARCHIVE=.*|MONEROSIM_NO_ARCHIVE="true"|' "$RUN/shadow_output/run_env.sh"
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
check "exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "namespace kept (shared/)" [ -d "$NS/shared" ]
check "the namespace's .shadow_pid is removed with the run dir's" [ ! -e "$NS/.shadow_pid" ]
check "namespace marked kept by --no-archive" grep -q "kept by --no-archive" "$NS/.no_archive"
refuses "--finish on an ended --no-archive run" 1 "ended with --no-archive" --finish "$RUN"
out=$(timeout 60 bash "$RUN_SIM" --finish "$RUN" 2>&1)
grep -q "sweep_stale_runs.sh\|rm -rf" <<<"$out" && pass "says what to do with the namespace" || fail "no advice: $(tail -3 <<<"$out")"

echo "== daemon data dir gone: refuses, writes no summary"
mk_run 20260101_000300_nodata
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
sed -i "s|^MONEROSIM_DAEMON_DATA_DIR=.*|MONEROSIM_DAEMON_DATA_DIR=\"$T/gone\"|" "$RUN/shadow_output/run_env.sh"
refuses "missing daemon data dir" 1 "daemon data dir .* is missing" --finish "$RUN"
check "no summary.txt" [ ! -e "$RUN/summary.txt" ]
check ".shadow_pid kept (the run is still unfinished)" [ -f "$RUN/.shadow_pid" ]

echo "== --ramdisk run whose ramdisk is gone (a reboot empties it): refuses"
# A stub sudo first in PATH: --finish must not need it.
mkdir -p "$T/bin"
printf '#!/bin/bash\necho "$*" >> "%s/sudo.calls"\n' "$T" > "$T/bin/sudo"
chmod +x "$T/bin/sudo"
# to_ramdisk N: move the run's daemon dir to a ramdisk folder RAM and record it, as --ramdisk does
to_ramdisk() {
    RAM="$T/monerosim_ramdisk_$1.abc"; mkdir "$RAM"
    mv "$NS/monero-miner-001" "$RAM/monero-miner-001"
    sed -i "s|^MONEROSIM_DAEMON_DATA_DIR=.*|MONEROSIM_DAEMON_DATA_DIR=\"$RAM\"|" "$RUN/shadow_output/run_env.sh"
    echo "MONEROSIM_RAMDISK_PATH=\"$RAM\"" >> "$RUN/shadow_output/run_env.sh"
    sed -i "s|$NS/monero-miner-001|$RAM/monero-miner-001|" "$RUN/shadow_output/shadow_agents.yaml" "$RUN/shadow_agents.yaml"
}
mk_run 20260101_000400_ram; to_ramdisk 1
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
mv "$RAM/monero-miner-001" "$T/held"; rmdir "$RAM"
OLDPATH=$PATH; PATH="$T/bin:$PATH"
refuses "ramdisk gone" 1 "ramdisk .* is gone" --finish "$RUN"
mkdir "$RAM"
refuses "ramdisk there but empty" 1 "ramdisk .* is gone" --finish "$RUN"
check "no summary.txt" [ ! -e "$RUN/summary.txt" ]

echo "== --ramdisk run, ramdisk still there: archives, then deletes it"
mv "$T/held" "$RAM/monero-miner-001"
mkdir "$RAM/cuprate-relay-001"; echo x > "$RAM/cuprate-relay-001/Cuprated.toml"     # a Cuprate node's config
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
PATH=$OLDPATH
check "exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "daemon log archived" [ -n "$(find "$RUN/daemon_logs" -name 'bitmonero.log*' 2>/dev/null)" ]
check "deleted the ramdisk" [ ! -e "$RAM" ]
check "without sudo" [ ! -e "$T/sudo.calls" ]
check "namespace removed" [ ! -e "$NS" ]
[[ $fails -eq 0 ]] || tail -15 <<<"$out"

echo "== --ramdisk run whose archive fails, and that cannot even be marked: the ramdisk stays"
mk_run 20260101_000500_ramfail; to_ramdisk 2
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
: > "$RUN/daemon_logs"       # a file where the archive needs a folder
mkdir "$NS/.keep"            # and no .keep marker can be written
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
check "exits 1 (rc=$rc)" [ "$rc" -eq 1 ]
check "says that archiving failed" grep -q "ARCHIVING FAILED" <<<"$out"
check "the daemon log is still in the ramdisk" [ -s "$RAM/monero-miner-001/bitmonero.log" ]
said() { grep -qF -- "$1" <<<"$out"; }
check "says to try again with --finish" said "./run_sim.sh --finish $RUN"
check "the run stays open for that" [ -s "$RUN/.shadow_pid" ]
rm "$RUN/daemon_logs"; rmdir "$NS/.keep"        # the disk has room again
out=$(timeout 120 bash "$RUN_SIM" --finish "$RUN" 2>&1); rc=$?
check "second --finish: exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "second --finish: daemon log archived" [ -s "$RUN/daemon_logs/monero-miner-001/bitmonero.log" ]
check "second --finish: ramdisk and namespace deleted" [ ! -e "$RAM" -a ! -e "$NS" ]
check "second --finish: the run is closed" [ ! -e "$RUN/.shadow_pid" ]

echo "== pinned daemon_data_dir, archive fails once: afterwards nothing says so any more"
mk_run 20260101_000600_pinned
mkdir "$T/pinned"; mv "$NS/monero-miner-001" "$T/pinned/"
sed -i "s|^MONEROSIM_DAEMON_DATA_DIR=.*|MONEROSIM_DAEMON_DATA_DIR=\"$T/pinned\"|" "$RUN/shadow_output/run_env.sh"
sed -i "s|$NS/monero-miner-001|$T/pinned/monero-miner-001|" "$RUN/shadow_output/shadow_agents.yaml" "$RUN/shadow_agents.yaml"
standin; write_pid_file "$RUN/.shadow_pid" "$STANDIN"
kill "$STANDIN"; wait "$STANDIN" 2>/dev/null; STANDIN=""
printf 'Finished simulation\n** Shadow completed successfully\n' > "$RUN/shadow_run.log"
: > "$RUN/daemon_logs"
timeout 120 bash "$RUN_SIM" --finish "$RUN" >/dev/null 2>&1; rc=$?
check "first try: exits 1 (rc=$rc)" [ "$rc" -eq 1 ]
check "first try: the namespace is marked" grep -q "^kept after failed archive" "$NS/.keep"
rm "$RUN/daemon_logs"
timeout 120 bash "$RUN_SIM" --finish "$RUN" >/dev/null 2>&1; rc=$?
check "second try: exits 0 (rc=$rc)" [ "$rc" -eq 0 ]
check "second try: the mark is gone" [ ! -e "$NS/.keep" ]

echo "== $fails failure(s)"
exit $fails
