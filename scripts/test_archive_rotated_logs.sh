#!/usr/bin/env bash
# test_archive_rotated_logs.sh - run_sim.sh's archive_daemon_logs() must archive
# every bitmonero.log* piece of a daemon (the live file and the rotated
# bitmonero.log-<ts> pieces, gzipped or not), because cleanup_tmp_monero --full
# then deletes the daemon dirs. A failed move of any piece must fail the step
# (so the sources are kept), like every other move (see test_archive_failure.sh).
#
# Usage: ./scripts/test_archive_rotated_logs.sh [path/to/run_sim.sh]
set -uo pipefail
RUN_SIM="${1:-$(dirname "$0")/../run_sim.sh}"
T=$(mktemp -d "${TMPDIR:-/tmp}/archrot.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'chmod -R u+rwx "$T" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0

extract() { awk -v fn="^$1\\(\\) \\{" '$0 ~ fn {f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM"; }
body=$(extract archive_daemon_logs)
[[ -n "$body" ]] || { echo "FAIL cannot extract archive_daemon_logs from $RUN_SIM"; exit 1; }
eval "$body"
OUT=""
log_info(){ :; }; log_warn(){ OUT+="WARN: $*"$'\n'; }
log_ok(){ OUT+="OK: $*"$'\n'; }; log_err(){ OUT+="ERR: $*"$'\n'; }

pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

setup() {
    rm -rf "${T:?}"/* 2>/dev/null; OUT=""
    ARCHIVE_DIR="$T/arch"; DAEMON_DATA_BASE="$T/tmp/monerosim-x"
    mkdir -p "$ARCHIVE_DIR"
    local n="$DAEMON_DATA_BASE/monero-miner-001"
    mkdir -p "$n/fake/lmdb"
    echo live > "$n/bitmonero.log"
    echo old1 > "$n/bitmonero.log-20261219-050000"
    echo old2 > "$n/bitmonero.log-20261219-051000"
    echo gz   > "$n/bitmonero.log-20261219-052000.gz"
    echo db   > "$n/fake/lmdb/data.mdb"
    mkdir -p "$DAEMON_DATA_BASE/monero-user-01"; echo u > "$DAEMON_DATA_BASE/monero-user-01/bitmonero.log"
}

echo "== (a) every bitmonero.log* piece lands in the archive"
setup
archive_daemon_logs >/dev/null 2>&1; rc=$?
[[ $rc -eq 0 ]] && pass "archive_daemon_logs returns 0" || fail "rc=$rc: $OUT"
d="$ARCHIVE_DIR/daemon_logs/monero-miner-001"
for f in bitmonero.log:live bitmonero.log-20261219-050000:old1 bitmonero.log-20261219-051000:old2 \
         bitmonero.log-20261219-052000.gz:gz; do
    [[ "$(cat "$d/${f%%:*}" 2>/dev/null)" == "${f##*:}" ]] && pass "archived ${f%%:*}" || fail "missing or wrong ${f%%:*}"
done
[[ "$(cat "$ARCHIVE_DIR/daemon_logs/monero-user-01/bitmonero.log")" == u ]] && pass "other node's log archived" || fail "monero-user-01 log missing"
left=$(ls "$DAEMON_DATA_BASE/monero-miner-001" | grep -c '^bitmonero.log' || true)
[[ $left -eq 0 ]] && pass "pieces moved, not copied" || fail "$left piece(s) left in the daemon dir"
[[ -f "$DAEMON_DATA_BASE/monero-miner-001/fake/lmdb/data.mdb" && ! -e "$d/data.mdb" ]] \
    && pass "database files are not archived as logs" || fail "database file handling changed"

echo "== (a2) more daemon dirs than fit on one command line: the dumps are archived all the same"
setup
DAEMON_DATA_BASE="$T/tmp/$(printf 'x%.0s' {1..230})"
mkdir -p "$DAEMON_DATA_BASE"/monero-relay-{1..700}/fake
for i in 1 350 700; do echo "$i" > "$DAEMON_DATA_BASE/monero-relay-$i/fake/peerlist_dump.jsonl"; echo "$i" > "$DAEMON_DATA_BASE/monero-relay-$i/txrelay.jsonl"; done
( ulimit -s 256; ! /bin/true "$DAEMON_DATA_BASE"/monero-* ) 2>/dev/null && pass "(the list is too long here)" || fail "the list fits: this case tests nothing"
( ulimit -s 256; archive_daemon_logs ) >/dev/null 2>&1; rc=$?
got=$(find "$ARCHIVE_DIR/daemon_logs" -name '*.jsonl' | wc -l)
[[ $rc -eq 0 && $got -eq 6 ]] && pass "3 peer-list dumps and 3 relay logs archived" || fail "rc=$rc, $got of 6 archived"

echo "== (b) a failed move of a rotated piece fails the step and keeps that piece"
setup
mkdir -p "$ARCHIVE_DIR/daemon_logs/monero-miner-001/bitmonero.log-20261219-051000/blocker"
archive_daemon_logs >/dev/null 2>&1; rc=$?
[[ $rc -ne 0 ]] && pass "returns non-zero" || fail "returned 0 despite a failed move"
[[ "$OUT" == *"ERR:"*"bitmonero.log-20261219-051000"* ]] && pass "log_err names the piece" || fail "no error naming the piece: $OUT"
[[ -f "$DAEMON_DATA_BASE/monero-miner-001/bitmonero.log-20261219-051000" ]] && pass "the unmoved piece is still in the daemon dir" || fail "unmoved piece is gone"
[[ "$OUT" =~ OK:.*\ ([1-9][0-9]*)\ monerod ]] && pass "the others still counted" || fail "success line missing: $OUT"

echo "== $fails failure(s)"
exit $fails
