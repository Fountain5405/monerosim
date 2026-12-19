#!/usr/bin/env bash
# test_wizard_archives.sh - start_here.sh's prune, delete and analysis menus
# against a temp $MONEROSIM_ARCHIVE_BASE holding a complete run, an incomplete
# run, a live run (stand-in pid + its real start time in .owner_pid) and a
# --zfs-scratch style run (archived_runs/<id> is a symlink into a temp "pool").
# The menu functions are called directly (start_here.sh is sourced; its main
# guard keeps the wizard from starting) with answers piped on stdin.
#
# Usage: ./scripts/test_wizard_archives.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
T=$(mktemp -d "${TMPDIR:-/tmp}/wizardtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
standin=""
trap '[[ -n "$standin" ]] && kill "$standin" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
ok(){ if eval "$1"; then pass "$2"; else fail "$2"; fi; }

source scripts/run_dir_lib.sh   # proc_starttime for the stand-in's .owner_pid

setup() {
    rm -rf "${T:?}/base" "${T:?}/pool"
    B="$T/base"; P="$T/pool"
    mkdir -p "$B" "$P"
    mkdir -p "$B/20260101_000001_complete/shadow.data" "$B/20260101_000002_incomplete" \
             "$B/20260101_000003_live/shadow.data" "$P/20260101_000004_pool/shadow.data"
    echo done > "$B/20260101_000001_complete/summary.txt"
    head -c 3000 /dev/zero > "$B/20260101_000001_complete/shadow.data/x"
    head -c 2000 /dev/zero > "$B/20260101_000002_incomplete/y"
    echo "$standin $(proc_starttime "$standin")" > "$B/20260101_000003_live/.owner_pid"
    echo done > "$P/20260101_000004_pool/summary.txt"
    head -c 500000 /dev/zero > "$P/20260101_000004_pool/shadow.data/z"
    ln -s "$P/20260101_000004_pool" "$B/20260101_000004_pool"
    export MONEROSIM_ARCHIVE_BASE="$B"
}

sleep 300 & standin=$!

# Run a menu function in a subshell with the given stdin; stdout+stderr -> $OUT.
menu() { # fn answers
    OUT=$(printf '%b' "$2" | timeout 30 bash -c 'source ./start_here.sh >/dev/null 2>&1 </dev/null; "$1"' _ "$1" 2>&1 | sed 's/\x1b\[[0-9;]*m//g')
}

echo "== lister: id, state, resolved path, size of the resolved target"
setup
L=$(python3 scripts/run_dirs.py list --base "$B")
ok 'grep -q "^20260101_000001_complete	complete	" <<<"$L"' "complete run listed as complete"
ok 'grep -q "^20260101_000002_incomplete	incomplete	" <<<"$L"' "incomplete run listed as incomplete"
ok 'grep -q "^20260101_000003_live	live	" <<<"$L"' "live run listed as live"
ok 'grep -q "^20260101_000004_pool	complete	" <<<"$L"' "symlinked run listed (state read through the link)"
ok 'awk -F"\t" "\$1==\"20260101_000004_pool\"{print \$5}" <<<"$L" | grep -qx "$(realpath "$P/20260101_000004_pool")"' "symlinked run resolves to the pool path"
sz=$(awk -F'\t' '$1=="20260101_000004_pool"{print $3}' <<<"$L")
want=$(du -sb "$P/20260101_000004_pool" | cut -f1)
ok '[[ "$sz" == "$want" ]]' "symlinked run size is the target's ($sz vs $want)"
L2=$(MONEROSIM_ARCHIVE_BASE="$B" python3 scripts/run_dirs.py list)
ok '[[ "$L2" == "$L" ]]' "lister honours MONEROSIM_ARCHIVE_BASE with no --base"

echo "== delete: live refused, others removed, symlink -> target and link"
setup
menu run_delete_archives 'all\nDELETE\n\n'
ok '[[ -d "$B/20260101_000003_live" ]]' "live run survives 'all'"
ok '[[ ! -e "$B/20260101_000001_complete" && ! -e "$B/20260101_000002_incomplete" ]]' "complete and incomplete runs deleted"
ok '[[ ! -e "$P/20260101_000004_pool" && ! -L "$B/20260101_000004_pool" ]]' "symlinked run: pool target AND link removed"
ok 'grep -q "live" <<<"$OUT"' "live label shown"
ok 'grep -q "Deleted 3 of 3" <<<"$OUT"' "summary counts 3 deleted (live not offered)"

setup
want_k=$(( $(du -sb "$P/20260101_000004_pool" | cut -f1) / 1024 ))
menu run_delete_archives '1\nDELETE\n\n'   # largest first: the pool run
ok '[[ ! -e "$P/20260101_000004_pool" && ! -L "$B/20260101_000004_pool" ]]' "selecting the pool run alone removes target and link"
ok 'grep -q "freed ${want_k}K" <<<"$OUT"' "reports the pool target's size (${want_k}K), not the link's"

# Select the live run explicitly by every index; it must never be deleted.
for n in 1 2 3 4 5; do setup; menu run_delete_archives "$n\nDELETE\n\n"; ok '[[ -d "$B/20260101_000003_live" ]]' "live run survives selecting #$n"; done

setup
menu run_delete_archives '1,2,3,4\nDELETE\n\n'
ok '[[ -d "$B/20260101_000003_live" ]]' "live run survives selecting every number"

echo "== delete: symlinked run reports the target's size, cancel deletes nothing"
setup
menu run_delete_archives 'all\nno\n\n'
ok '[[ -d "$B/20260101_000001_complete" && -d "$P/20260101_000004_pool" && -L "$B/20260101_000004_pool" ]]' "cancel deletes nothing"

echo "== delete: nothing listed when base is empty / absent"
export MONEROSIM_ARCHIVE_BASE="$T/nonexistent"
menu run_delete_archives '\n'
ok 'grep -q "No archives" <<<"$OUT"' "absent base handled"

echo "== analysis list includes the symlinked run"
setup
printf '#!/bin/sh\nexit 0\n' > "$T/fake-bin"; chmod +x "$T/fake-bin"
mkdir -p target/release
created_bin=0
if [[ ! -e target/release/tx-analyzer ]]; then cp "$T/fake-bin" target/release/tx-analyzer; created_bin=1; fi
menu run_rust_analysis 'm\n'
if [[ $created_bin == 1 ]]; then rm -f target/release/tx-analyzer; rmdir target/release target 2>/dev/null; fi
ok 'grep -q "20260101_000004_pool" <<<"$OUT"' "symlinked run offered for analysis"
ok 'grep -q "20260101_000003_live" <<<"$OUT"' "live run offered for analysis"

echo "== prune list honours the archive base and labels live"
setup
menu run_prune_archives 'm\n'
ok 'grep -q "20260101_000004_pool" <<<"$OUT" && grep -q "20260101_000001_complete" <<<"$OUT"' "prune list reads MONEROSIM_ARCHIVE_BASE"
ok 'grep -q "live" <<<"$OUT"' "prune list labels live"

echo "== prune: a refused run is not reported as done, the others are still pruned"
setup
menu run_prune_archives 'all\ny\n\n'
ok '[[ $(grep -c "Pruning 2026" <<<"$OUT") -eq 3 ]]' "every selectable run gets its turn (the live one is not offered)"
ok 'grep -q "20260101_000002_incomplete was not pruned" <<<"$OUT" && [[ $(grep -c "was not pruned" <<<"$OUT") -eq 1 ]]' "the run without summary.txt is reported as not pruned"
ok '[[ $(grep -c "Done\." <<<"$OUT") -eq 2 ]]' "only the two pruned runs say Done"
ok 'grep -q "no summary.txt" <<<"$OUT"' "the refusal's reason is shown"

echo
if (( fails )); then echo "$fails FAILED"; exit 1; fi
echo "ALL PASSED"
