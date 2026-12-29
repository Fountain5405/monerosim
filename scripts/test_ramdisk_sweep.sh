#!/usr/bin/env bash
# test_ramdisk_sweep.sh - which ramdisks run_sim.sh's launch-time sweep deletes.
#
# Runs run_sim.sh's real sweep_orphan_ramdisks and write_ramdisk_record with
# stubbed lsof and log_warn/log_info, and a sudo stub that must stay unused.
# Only an empty ramdisk is deleted. One that holds data may be the only copy of
# a run's results, so it is kept whatever the pid files and records say, with a
# warning that says what to do. One in use is left alone without a word.
#
# Usage: ./scripts/test_ramdisk_sweep.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/sweeptest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

fn_body() { awk -v f="$1" '$0 ~ "^"f"\\(\\) \\{"{p=1} p{print} p&&/^\}/{exit}' "$RUN_SIM"; }
for f in sweep_orphan_ramdisks write_ramdisk_record remove_ramdisk ramdisk_has_data; do
    body=$(fn_body "$f"); [[ -n "$body" ]] || { echo "FAIL cannot extract $f from $RUN_SIM"; exit 1; }
    eval "$body"
done

MSGS=""; LSOF_BUSY=""
sudo() { echo "$*" >> "$T/sudo.calls"; }
lsof() { : > "$T/lsof.called"; [[ -n "$LSOF_BUSY" ]] && printf 'COMMAND PID\nmonerod 1\n'; return 0; }
log_warn() { echo "$*"; }
log_info() { echo "$*"; }
RAMDISK_PARENT="$T"

# newcase NAME -> D (the ramdisk dir), RD (run dir)
newcase() {
    MSGS=""; LSOF_BUSY=""; rm -f "$T/lsof.called"
    D="$T/monerosim_ramdisk_$1"; RD="$T/$1_run"
    mkdir -p "$D/monero-a/sub" "$RD"
}
record() { echo "run_dir=${1-$RD}" > "$D/.monerosim_run"; }
# Under set -e, as run_sim.sh runs it at every launch: it must always return.
sweep() {
    MSGS=$(set -euo pipefail; sweep_orphan_ramdisks; echo "@returned")
    [[ "$MSGS" == *@returned ]] || fail "the sweep stopped the launch"
    MSGS=${MSGS%@returned}
}
deleted() { [[ ! -e "$D" ]]; }
kept() { [[ -d "$D" ]]; }
msg() { grep -qF -- "$1" <<<"$MSGS"; }
cleanup_case() { rm -rf "${D:?}" "${RD:?}"; }

echo "== 1. empty, no record: deleted"
newcase c1; sweep
check "deleted" deleted
cleanup_case

echo "== 2. a file inside, no record: kept"
newcase c2; touch "$D/monero-a/data.mdb"; sweep
check "kept" kept
check "message says how to delete it" msg "rm -rf ${D:?}"
check "message says it cannot tell" msg "cannot tell"
cleanup_case

echo "== 3. record, run still has .shadow_pid: kept, --finish named"
newcase c3; touch "$D/monero-a/data.mdb"; record; echo "999999 1" > "$RD/.shadow_pid"; sweep
check "kept" kept
check "message names --finish <run_dir>" msg "./run_sim.sh --finish $RD"
check "message says not archived" msg "not archived yet"
check "without walking the whole ramdisk with lsof" [ ! -e "$T/lsof.called" ]
cleanup_case

echo "== 4. record with a reason (--no-clean, a failed archive): kept, reason quoted"
newcase c4; touch "$D/monero-a/data.mdb"; record; echo "kept=kept by --no-clean: run c4" >> "$D/.monerosim_run"; sweep
check "kept" kept
check "message has the reason" msg "kept by --no-clean: run c4"
check "message says how to delete it" msg "rm -rf ${D:?}"
cleanup_case

newcase c4b; touch "$D/monero-a/data.mdb"; record; echo "kept=run c4b could not be archived" >> "$D/.monerosim_run"; echo "999999 1" > "$RD/.shadow_pid"; sweep
check "a failed archive: kept" kept
check "a failed archive: --finish, not rm" msg "./run_sim.sh --finish $RD"
cleanup_case

echo "== 5. record, no .shadow_pid, no reason: looks archived, but holds data: kept"
newcase c5; touch "$D/monero-a/data.mdb"; record; sweep
check "kept" kept
check "message says it cannot tell" msg "cannot tell"
cleanup_case

echo "== 6. record, run dir missing: kept, cannot tell"
newcase c6; touch "$D/monero-a/data.mdb"; record "$T/c6_gone"; sweep
check "kept" kept
check "message says it cannot tell" msg "cannot tell whether its run was archived"
cleanup_case

echo "== 7. a process has it open: untouched, silent"
newcase c7; touch "$D/monero-a/data.mdb"; LSOF_BUSY=1; sweep
check "kept" kept
check "no message" [ -z "$MSGS" ]
cleanup_case

echo "== 8. a symlink with a ramdisk's name: neither it nor its target is touched"
newcase c8; rm -rf "${D:?}"; mkdir "$T/c8_target"; ln -s "$T/c8_target" "$D"; sweep
check "target untouched" [ -d "$T/c8_target" ]
check "link untouched" [ -L "$D" ]
rm -f "$D"; cleanup_case

echo "== 9. record only (nothing else in it): deleted, unless its Shadow is running"
newcase c9; rm -rf "${D:?}/monero-a"; record; sweep
check "archived run: deleted" deleted
cleanup_case
newcase c9; rm -rf "${D:?}/monero-a"; record; echo "999999 1" > "$RD/.shadow_pid"; sweep
check "Shadow dead before it wrote anything: deleted" deleted
cleanup_case
newcase c9; rm -rf "${D:?}/monero-a"; record
setsid sleep 600 & SH=$!; PIDS+=("$SH"); write_pid_file "$RD/.shadow_pid" "$SH"; sweep
check "Shadow running, no daemon file yet: kept" kept
check "Shadow running, no daemon file yet: silent" [ -z "$MSGS" ]
kill "$SH"; wait "$SH" 2>/dev/null
cleanup_case
newcase c9b; touch "$D/monero-a/data.mdb"; chmod 000 "$D/monero-a"; sweep
[[ $EUID -eq 0 ]] || check "a folder in it cannot be read: kept" kept
chmod 755 "$D/monero-a"; cleanup_case
newcase c9c; find() { return 1; }; sweep; unset -f find
check "a folder that cannot be searched: kept" kept
cleanup_case

echo "== 10. write_ramdisk_record"
newcase c10
RAMDISK_PATH="$D"; RUN_DIR="$RD"; write_ramdisk_record
check "names the run dir" [ "$(cat "$D/.monerosim_run")" = "run_dir=$RD" ]
RAMDISK_PATH=""; rm -f "$D/.monerosim_run"; write_ramdisk_record
check "no ramdisk: writes nothing" [ ! -e "$D/.monerosim_run" ]
RAMDISK_PATH="$T/no_such_dir"; MSGS=$(write_ramdisk_record)
check "write failure warns and continues" msg "Could not write"
cleanup_case

echo "== 11. in-flight runs are left alone (looks archived otherwise)"
newcase c11; touch "$D/monero-a/data.mdb"; record
setsid sleep 600 & OW=$!; PIDS+=("$OW")
write_pid_file "$RD/.owner_pid" "$OW"; sweep
check "live .owner_pid: kept" kept
check "live .owner_pid: silent" [ -z "$MSGS" ]
kill "$OW"; wait "$OW" 2>/dev/null; sweep
check "owner gone, data still there: kept, cannot tell" msg "cannot tell"
cleanup_case

# a stand-in for a run_sim.sh whose pid is in the name (no record yet)
bash -c 'exec -a run_sim.sh sleep 600' & RS=$!; PIDS+=("$RS")
command sleep 0.3
newcase "$RS.aB3xYz"; touch "$D/monero-a/data.mdb"; sweep
check "live run_sim.sh in the name: kept" kept
check "live run_sim.sh in the name: silent" [ -z "$MSGS" ]
cleanup_case
kill "$RS"; wait "$RS" 2>/dev/null
newcase "$RS.aB3xYz"; touch "$D/monero-a/data.mdb"; sweep
check "that pid dead: classified as before (kept, cannot tell)" msg "cannot tell"
cleanup_case
bash -c 'exec -a other sleep 600' & OT=$!; PIDS+=("$OT")
command sleep 0.3
newcase "$OT.aB3xYz"; touch "$D/monero-a/data.mdb"; sweep
check "live pid that is not run_sim.sh: classified as before" msg "cannot tell"
cleanup_case; kill "$OT"; wait "$OT" 2>/dev/null
newcase "$$.aB3xYz"; touch "$D/monero-a/data.mdb"; sweep
check "our own pid in the name: not a reason to skip" msg "cannot tell"
cleanup_case

echo "== 12. write_ramdisk_record stores absolute paths"
newcase c12
RAMDISK_PATH="$D"; ( cd "$T" && RUN_DIR="./c12_run/../c12_run" && write_ramdisk_record )
check "relative path resolved" [ "$(cat "$D/.monerosim_run")" = "run_dir=$RD" ]
RAMDISK_PATH=""
cleanup_case

echo "== 13. build_and_generate records the run"
check "build_and_generate calls write_ramdisk_record" \
    bash -c "$(declare -f fn_body); RUN_SIM='$RUN_SIM'; fn_body build_and_generate | grep -q '^ *write_ramdisk_record\$'"

echo "== 14. another user's ramdisk is not touched"
# Without root nobody else's folder can be made here, so the question is turned
# round: with -O asked of / (root's), every folder counts as someone else's.
if [[ $EUID -ne 0 ]]; then
    eval "$(fn_body sweep_orphan_ramdisks | sed 's|-O "$d"|-O /|')"
    newcase c14; sweep       # empty: it would be deleted if it were ours
    check "kept" kept
    check "says whose it is" msg "owned by another user"
    cleanup_case
fi

check "sudo was never called" [ ! -e "$T/sudo.calls" ]

echo "== $fails failure(s)"
exit $fails
