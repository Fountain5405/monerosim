#!/usr/bin/env bash
# test_archive_failure.sh - drives run_sim.sh's real archive_results() and the
# archive_* steps against a fake run layout, once with an unwritable archive
# destination and once with a writable one. Guards the data-loss bug where a
# failed mkdir/mv was counted as "archived" and cleanup_tmp_monero --full then
# deleted the only copy of a run's logs.
#   (a) unwritable destination: every step returns non-zero, sources are still
#       in place, nothing is counted as archived, cleanup does NOT run.
#   (b) writable destination: files moved, cleanup ran, nothing flagged.
#
# Usage: ./scripts/test_archive_failure.sh [path/to/run_sim.sh]
set -uo pipefail
RUN_SIM="${1:-$(dirname "$0")/../run_sim.sh}"
if [[ $(id -u) -eq 0 ]]; then echo "SKIP: running as root (chmod cannot make a directory unwritable)"; exit 0; fi
T=$(mktemp -d "${TMPDIR:-/tmp}/archfail.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'chmod -R u+rwx "$T" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0

extract() { awk -v fn="^$1\\(\\) \\{" '$0 ~ fn {f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM"; }
for fn in pick_lines move_into archive_results archive_blockchain_snapshots copy_blockchain_snapshot archive_daemon_logs \
          archive_transaction_registry compress_probe_dumps archive_shared_leftovers; do
    body=$(extract "$fn")
    [[ -n "$body" ]] || { echo "FAIL cannot extract $fn from $RUN_SIM (pattern stopped matching)"; exit 1; }
    eval "$body"
done
OUT=""
log_step(){ :; }; log_info(){ :; }; log_warn(){ OUT+="WARN: $*"$'\n'; }
log_ok(){ OUT+="OK: $*"$'\n'; }; log_err(){ OUT+="ERR: $*"$'\n'; }
generate_summary_report(){ :; }; run_analysis(){ :; }
cleanup_tmp_monero(){ touch "$T/cleanup_ran"; }

pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
expect_file(){ [[ -f "$1" ]] && pass "$2" || fail "$2 (missing $1)"; }
expect_gone(){ [[ ! -e "$1" ]] && pass "$2" || fail "$2 (still there: $1)"; }

setup() {   # builds a fake run: tmp namespace with daemon dirs + shared, archive dir
    chmod -R u+rwx "$T" 2>/dev/null; rm -rf "${T:?}"/* "${T:?}"/.[!.]* 2>/dev/null; OUT=""
    RUN_DIR="$T/run"; ARCHIVE_DIR="$T/arch"; DATA_DIR="$RUN_DIR/shadow.data"
    RUN_ID=x; RUN_TMP_DIR="$T/tmp/monerosim-x"; SHARED_DIR="$RUN_TMP_DIR/shared"; DAEMON_DATA_BASE="$RUN_TMP_DIR"
    SHADOW_OUTPUT="$RUN_DIR/shadow_output"; RUN_ANALYZE=false; BLOCKCHAIN_ARCHIVE_PCT=""; NO_CLEAN=false
    mkdir -p "$DATA_DIR" "$SHADOW_OUTPUT" "$ARCHIVE_DIR" "$SHARED_DIR/monitoring" "$SHARED_DIR/a_wallet" "$SHARED_DIR/a_ringdb"
    local n="$DAEMON_DATA_BASE/monero-miner-001"
    mkdir -p "$n/fake/lmdb"; echo log > "$n/bitmonero.log"; echo p > "$n/fake/peerlist_dump.jsonl"; echo db > "$n/fake/lmdb/data.mdb"
    echo "--data-dir=$n" > "$ARCHIVE_DIR/shadow_agents.yaml"
    echo '{}' > "$SHARED_DIR/agent_registry.json"; echo '{}' > "$SHARED_DIR/monitoring/final_report.json"
    echo w > "$SHARED_DIR/a_wallet/w"; echo r > "$SHARED_DIR/a_ringdb/r"; echo s > "$SHARED_DIR/sidecar.csv"
}

echo "== (a) unwritable archive destination"
setup
chmod 500 "$ARCHIVE_DIR"
for step in archive_blockchain_snapshots archive_daemon_logs archive_transaction_registry archive_shared_leftovers; do
    OUT=""; "$step" >/dev/null 2>&1; rc=$?
    [[ $rc -ne 0 ]] && pass "$step returns non-zero" || fail "$step returned 0 despite failed moves"
    [[ "$OUT" == *"ERR:"* ]] && pass "$step log_err'd the failure" || fail "$step logged no error"
    [[ "$OUT" =~ OK:.*\ ([1-9][0-9]*)\ (monerod|files|entries|wallets) ]] \
        && fail "$step counted failed files as archived: $OUT" || pass "$step counted nothing as archived"
done
setup; chmod 500 "$ARCHIVE_DIR"
archive_results >/dev/null 2>&1
[[ ! -e "$T/cleanup_ran" ]] && pass "cleanup_tmp_monero --full did not run" || fail "cleanup ran after failed archive"
[[ "${ARCHIVE_FAILED:-false}" == true ]] && pass "ARCHIVE_FAILED set for main()" || fail "ARCHIVE_FAILED not set"
[[ "$OUT" == *"Nothing was deleted"* && "$OUT" == *"still in place: $RUN_TMP_DIR"* ]] \
    && pass "loud error says nothing deleted and names the dirs" || fail "loud error missing or incomplete"
[[ "$OUT" == *"./run_sim.sh --finish $RUN_DIR"* ]] && pass "names --finish for a second try" || fail "does not name --finish"
[[ -f "$RUN_TMP_DIR/.keep" ]] && pass ".keep written so the sweep spares the dir" || fail "no .keep"
for f in "$DAEMON_DATA_BASE/monero-miner-001/bitmonero.log" "$DAEMON_DATA_BASE/monero-miner-001/fake/peerlist_dump.jsonl" \
         "$DAEMON_DATA_BASE/monero-miner-001/fake/lmdb/data.mdb" "$SHARED_DIR/agent_registry.json" \
         "$SHARED_DIR/a_wallet/w" "$SHARED_DIR/a_ringdb/r" "$SHARED_DIR/sidecar.csv"; do
    expect_file "$f" "source kept: ${f#"$T"/}"
done
chmod -R u+rwx "$T"
got=$(find "$ARCHIVE_DIR" -type f ! -name shadow_agents.yaml | wc -l)
[[ $got -eq 0 ]] && pass "archive holds no files" || fail "archive unexpectedly holds $got files"

echo "== (a2) moves that were cut short between two filesystems: a second try completes them"
# mv copies everything before it deletes the source, so either side can be the
# partial one: "a" is half copied, "b" is already gone from the source.
half() { mkdir -p "$1" "$2"; echo whole > "$1/a"; echo ha > "$2/a"; echo whole > "$2/b"; chmod 400 "$1/a" "$2/a"; }
setup
DATA_DIR="$T/scratch/x/shadow.data"; half "$DATA_DIR" "$RUN_DIR/shadow.data"
half "$SHARED_DIR/a_wallet" "$ARCHIVE_DIR/wallets/a_wallet"; half "$SHARED_DIR/a_ringdb" "$ARCHIVE_DIR/ringdbs/a_ringdb"
half "$SHARED_DIR/raw_probe" "$ARCHIVE_DIR/shared/raw_probe"
src=("$DATA_DIR" "$SHARED_DIR/a_wallet" "$SHARED_DIR/a_ringdb" "$SHARED_DIR/raw_probe")
dst=("$RUN_DIR/shadow.data" "$ARCHIVE_DIR/wallets/a_wallet" "$ARCHIVE_DIR/ringdbs/a_ringdb" "$ARCHIVE_DIR/shared/raw_probe")
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "no failed step" || fail "failed: $(grep -o 'ARCHIVING FAILED.*' <<<"$OUT")"
for i in 0 1 2 3; do
    n=${dst[i]##*/}
    [[ "$(cat "${dst[i]}/a" "${dst[i]}/b" 2>/dev/null)" == whole$'\n'whole ]] && pass "$n: complete" || fail "$n: not complete"
    [[ ! -e "${dst[i]}/$n" ]] && pass "$n: no copy inside the copy" || fail "$n: nested"
    [[ ! -e "${src[i]}" ]] && pass "$n: source gone" || fail "$n: source still there"
done

setup; half "$SHARED_DIR/a_wallet" "$ARCHIVE_DIR/wallets/a_wallet"; chmod 500 "$ARCHIVE_DIR/wallets/a_wallet"
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == true ]] && pass "completing copy fails: a failed step" || fail "completing copy fails: not a failed step"
[[ "$(cat "$SHARED_DIR/a_wallet/a" 2>/dev/null)" == whole ]] && pass "completing copy fails: the source is not lost" || fail "completing copy fails: source lost"
[[ ! -e "$T/cleanup_ran" ]] && pass "completing copy fails: nothing deleted" || fail "completing copy fails: clean-up ran"

echo "== (a3) a step fails: what it had to move stays put, and the second try puts it where it belongs"
setup
: > "$ARCHIVE_DIR/wallets"; : > "$ARCHIVE_DIR/transaction_registry"      # files where the archive needs folders
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == true ]] && pass "first try: failed" || fail "first try: not failed"
expect_file "$SHARED_DIR/a_wallet/w" "first try: wallet left in place"
expect_file "$SHARED_DIR/agent_registry.json" "first try: registry left in place"
expect_gone "$ARCHIVE_DIR/shared" "first try: nothing swept into shared/"
rm "$ARCHIVE_DIR/wallets" "$ARCHIVE_DIR/transaction_registry"; OUT=""
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "second try: no failed step" || fail "second try: $(grep -o 'ARCHIVING FAILED.*' <<<"$OUT")"
expect_file "$ARCHIVE_DIR/wallets/a_wallet/w" "second try: wallet in wallets/"
expect_file "$ARCHIVE_DIR/transaction_registry/agent_registry.json" "second try: registry in transaction_registry/"
expect_file "$ARCHIVE_DIR/shared/sidecar.csv" "second try: leftover swept"
expect_gone "$ARCHIVE_DIR/shared/a_wallet" "second try: no wallet in shared/"
expect_gone "$ARCHIVE_DIR/shared/agent_registry.json" "second try: no registry in shared/"

echo "== (a4) --data-dir: shadow.data is not where it was"
recorded(){ grep -oP '^MONEROSIM_SHADOW_DATA_DIR="\K[^"]+' "$SHADOW_OUTPUT/run_env.sh"; }
on_disk() {   # a run with --data-dir "$T/disk"; its shadow.data is not made
    setup; DATA_DIR="$T/disk/x/shadow.data"; echo "MONEROSIM_SHADOW_DATA_DIR=\"$DATA_DIR\"" > "$SHADOW_OUTPUT/run_env.sh"
}
on_disk; rmdir "$RUN_DIR/shadow.data"
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == true ]] && pass "disk not mounted: a failed step" || fail "disk not mounted: counted as archived"
[[ "$OUT" == *"mounted"* ]] && pass "disk not mounted: says so" || fail "disk not mounted: no hint in: $OUT"
expect_gone "$T/cleanup_ran" "disk not mounted: nothing deleted"
mkdir -p "$DATA_DIR"; echo d > "$DATA_DIR/f"; OUT=""
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "disk back: no failed step" || fail "disk back: $(grep -o 'ARCHIVING FAILED.*' <<<"$OUT")"
expect_file "$RUN_DIR/shadow.data/f" "disk back: shadow.data moved into the run dir"
[[ "$(recorded)" == "$RUN_DIR/shadow.data" ]] && pass "disk back: new place recorded" || fail "disk back: recorded $(recorded)"
expect_gone "$T/disk/x" "disk back: its folder there removed"

on_disk; mkdir -p "$T/disk/x"       # the first try moved it, and was stopped before it recorded that
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "moved by the first try: no failed step" || fail "moved by the first try: a failed step"
[[ "$(recorded)" == "$RUN_DIR/shadow.data" && "$DATA_DIR" == "$RUN_DIR/shadow.data" ]] \
    && pass "moved by the first try: new place recorded" || fail "moved by the first try: recorded $(recorded)"
expect_gone "$T/disk/x" "moved by the first try: its folder there removed"

on_disk; rmdir "$RUN_DIR/shadow.data"; mkdir -p "$T/disk/x"
archive_results >/dev/null 2>&1
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "Shadow never wrote it: no failed step" || fail "Shadow never wrote it: a failed step"

echo "== (b) writable archive destination"
setup
archive_results >/dev/null 2>&1
rc=$?
[[ $rc -eq 0 ]] && pass "archive_results returns 0" || fail "archive_results rc=$rc"
[[ -e "$T/cleanup_ran" ]] && pass "cleanup_tmp_monero --full ran" || fail "cleanup did not run"
[[ "${ARCHIVE_FAILED:-false}" == false ]] && pass "ARCHIVE_FAILED not set" || fail "ARCHIVE_FAILED set on success"
expect_file "$ARCHIVE_DIR/daemon_logs/monero-miner-001/bitmonero.log" "bitmonero.log archived"
expect_file "$ARCHIVE_DIR/daemon_logs/monero-miner-001/peerlist_dump.jsonl" "peerlist dump archived"
expect_file "$ARCHIVE_DIR/blockchain/monero-miner-001/data.mdb" "blockchain snapshot copied"
expect_file "$ARCHIVE_DIR/transaction_registry/agent_registry.json" "registry archived"
expect_file "$ARCHIVE_DIR/wallets/a_wallet/w" "wallet archived"
expect_file "$ARCHIVE_DIR/ringdbs/a_ringdb/r" "ringdb archived"
expect_file "$ARCHIVE_DIR/shared/sidecar.csv" "leftover swept"
expect_gone "$DAEMON_DATA_BASE/monero-miner-001/bitmonero.log" "bitmonero.log moved, not copied"

echo "== main() exits 1 on an archive failure"
grep -q 'ARCHIVE_FAILED' <(awk '/^main\(\) \{/{f=1} f{print}' "$RUN_SIM") && pass "main consults ARCHIVE_FAILED" || fail "main ignores ARCHIVE_FAILED"

echo "== $fails failure(s)"
exit $fails
