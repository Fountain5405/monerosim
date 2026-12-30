#!/usr/bin/env bash
# test_archive_blockchains.sh - whose chains run_sim.sh archives: its real
# archive_blockchain_snapshots() on a fake run of 60 nodes.
#   --archive-blockchain N  N% of the nodes, however many there are. The seeded
#                           pick used to fail without a word on networks of more
#                           than 12 to 18 nodes: no chain was archived, and the
#                           clean-up then deleted them all.
#   default                 the first miner, one user and one relay
#   a second pass (--finish after a failed archive) picks the same nodes
#   a pick that fails is a failed step, so that nothing is deleted
#
# Usage: ./scripts/test_archive_blockchains.sh [path/to/run_sim.sh]
set -uo pipefail
RUN_SIM="${1:-$(dirname "$0")/../run_sim.sh}"
T=$(mktemp -d "${TMPDIR:-/tmp}/chaintest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

extract() { awk -v fn="^$1\\(\\) \\{" '$0 ~ fn {f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM"; }
for fn in pick_lines archive_blockchain_snapshots copy_blockchain_snapshot; do eval "$(extract "$fn")"; done
declare -F archive_blockchain_snapshots copy_blockchain_snapshot >/dev/null \
    || { echo "FAIL cannot extract the functions from $RUN_SIM"; exit 1; }
ERR=""
log_info(){ :; }; log_ok(){ :; }; log_warn(){ :; }; log_err(){ ERR+="$*"$'\n'; }

for kind in miner:2 user:18 relay:40; do
    for i in $(seq -w "${kind#*:}"); do
        node="monero-${kind%:*}-$i"
        mkdir -p "$T/data/$node/fake/lmdb"; echo "$node" > "$T/data/$node/fake/lmdb/data.mdb"
        echo "    args: --data-dir=$T/data/$node --log-level=1"
    done
done > "$T/shadow_agents.yaml"

# archive DIR PCT RUN_ID: one archive pass into DIR. Sets RC and PICKED, the nodes archived there.
archive() {
    ARCHIVE_DIR="$T/$1"; BLOCKCHAIN_ARCHIVE_PCT="$2"; RUN_ID="$3"; STOP_TIME_SECS=28800; ERR=""
    mkdir -p "$ARCHIVE_DIR"; cp "${AGENTS:-$T/shadow_agents.yaml}" "$ARCHIVE_DIR/shadow_agents.yaml"
    RC=0; archive_blockchain_snapshots 2>/dev/null || RC=$?
    PICKED=$(ls "$ARCHIVE_DIR/blockchain" 2>/dev/null)
}
picked() { [[ $(grep -c "${2:-.}" <<<"$PICKED") -eq "$1" ]] || { echo "       picked: $(grep -c "${2:-.}" <<<"$PICKED")"; return 1; }; }
whole() { local n; for n in $PICKED; do [[ "$(cat "$ARCHIVE_DIR/blockchain/$n/data.mdb")" == "$n" ]] || return 1; done; }

echo "== --archive-blockchain"
archive quarter 25 run1; first=$PICKED
check "25% of 60 nodes: 15 chains" picked 15
check "25%: each is that node's chain" whole
check "25%: no failed step" [ "$RC" -eq 0 ]
archive quarter 25 run1
check "25%, second pass: the same 15" [ -n "$first" -a "$PICKED" = "$first" ]
archive all 100 run1
check "100%: all 60" picked 60
archive tiny 0.1 run1
check "0.1%: one, not none" picked 1
archive over 150 run1       # not taken at launch any more, but an older run_sim.sh may have recorded it
check "150%: all 60" picked 60
check "150%: no failed step" [ "$RC" -eq 0 ]

echo "== default: the first miner, one user, one relay"
archive default "" run1; first=$PICKED
check "three chains" picked 3
check "the first miner" picked 1 '^monero-miner-1$'
check "one user" picked 1 '^monero-user-'
check "one relay" picked 1 '^monero-relay-'
archive default "" run1
check "second pass: the same three" [ "$PICKED" = "$first" ]
# A --finish from cron or over a bare ssh has another locale than the terminal.
utf=$(locale -a 2>/dev/null | grep -iE '^[a-z]{2}_[A-Z]{2}\.utf-?8$' | head -1)
if [[ -n "$utf" ]]; then
    LC_ALL=C archive locale "" run1; first=$PICKED
    LC_ALL="$utf" archive locale "" run1
    check "second pass, C and then $utf: the same three" [ "$PICKED" = "$first" ]
else
    echo "  SKIP no UTF-8 locale to compare with"
fi
seen=""
for i in 2 3 4 5 6 7 8 9; do archive "default$i" "" "run$i"; seen+="$(grep relay <<<"$PICKED")"$'\n'; done
check "other runs pick for themselves" [ "$(sort -u <<<"$seen" | grep -c .)" -gt 1 ]

echo "== default, no node named miner-, user- or relay-"
for n in alice bob carol; do
    mkdir -p "$T/data/monero-$n/fake/lmdb"; echo "monero-$n" > "$T/data/monero-$n/fake/lmdb/data.mdb"
    echo "    args: --data-dir=$T/data/monero-$n --log-level=1"
done > "$T/other_names.yaml"
AGENTS="$T/other_names.yaml" archive names "" run1
check "one chain, not none" picked 1

echo "== the pick fails"
sort() { [[ "$1" == -R ]] && return 1; command sort "$@"; }
archive broken 25 run1
check "25%: a failed step" [ "$RC" -ne 0 ]
check "25%: says how many are missing" grep -q "0 of 15" <<<"$ERR"
archive broken_default "" run1
check "default: a failed step" [ "$RC" -ne 0 ]

echo "== $fails failure(s)"
exit $fails
