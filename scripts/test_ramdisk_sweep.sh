#!/usr/bin/env bash
# test_ramdisk_sweep.sh - which ramdisks run_sim.sh's launch-time sweep unmounts.
#
# Runs run_sim.sh's real sweep_orphan_ramdisks and write_ramdisk_record with
# stubbed sudo (records unmounts), mountpoint, lsof and log_warn/log_info.
# A mount is unmounted only if it is empty or its run was archived; one that
# may hold the only copy of a run's data (run not archived, .keep, unknown
# owner) is kept, with a warning that says what to do.
# No mount, no sudo.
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
for f in sweep_orphan_ramdisks write_ramdisk_record; do
    body=$(fn_body "$f"); [[ -n "$body" ]] || { echo "FAIL cannot extract $f from $RUN_SIM"; exit 1; }
    eval "$body"
done

UNMOUNTS=""; MSGS=""; LSOF_BUSY=""; NOT_MOUNTED=""
sudo() { UNMOUNTS+="$*"$'\n'; }
mountpoint() { [[ "${*: -1}" != "$NOT_MOUNTED" ]]; }
lsof() { [[ -n "$LSOF_BUSY" ]] && printf 'COMMAND PID\nmonerod 1\n'; return 0; }
log_warn() { MSGS+="$*"$'\n'; }
log_info() { MSGS+="$*"$'\n'; }
RAMDISK_PARENT="$T"

# newcase NAME -> D (the ramdisk dir), RD (run dir), TD (run tmp dir)
newcase() {
    UNMOUNTS=""; MSGS=""; LSOF_BUSY=""; NOT_MOUNTED=""
    D="$T/monerosim_ramdisk_$1"; RD="$T/$1_run"; TD="$T/$1_tmp"
    mkdir -p "$D/monero-a/sub" "$RD" "$TD"
}
record() { printf 'run_dir=%s\nrun_tmp_dir=%s\n' "${1-$RD}" "${2-$TD}" > "$D/.monerosim_run"; }
sweep() { sweep_orphan_ramdisks; }
unmounted() { grep -q "umount -l $D" <<<"$UNMOUNTS"; }
msg() { grep -qF -- "$1" <<<"$MSGS"; }
cleanup_case() { rm -rf "${D:?}" "${RD:?}" "${TD:?}"; }

echo "== 1. mounted, empty, no record: unmounted"
newcase c1; sweep
check "unmounted" unmounted
cleanup_case

echo "== 2. mounted, a file inside, no record: kept"
newcase c2; touch "$D/monero-a/data.mdb"; sweep
check "not unmounted" [ -z "$UNMOUNTS" ]
check "mountpoint still there" [ -d "$D" ]
check "message says how to unmount" msg "sudo umount $D"
check "message says it cannot tell" msg "cannot tell"
cleanup_case

echo "== 3. record, run still has .shadow_pid: kept, --finish named"
newcase c3; touch "$D/monero-a/data.mdb"; record; touch "$RD/.shadow_pid"; sweep
check "not unmounted" [ -z "$UNMOUNTS" ]
check "message names --finish <run_dir>" msg "./run_sim.sh --finish $RD"
check "message says not archived" msg "not archived yet"
cleanup_case

echo "== 4. record, run tmp dir has .keep: kept, .keep line quoted"
newcase c4; touch "$D/monero-a/data.mdb"; record; echo "kept by --no-clean: run c4" > "$TD/.keep"; sweep
check "not unmounted" [ -z "$UNMOUNTS" ]
check "message has .keep's first line" msg "kept by --no-clean: run c4"
check "message says how to unmount" msg "sudo umount $D"
cleanup_case

echo "== 5. record, archived (no .shadow_pid, no .keep): unmounted"
newcase c5; touch "$D/monero-a/data.mdb"; record; sweep
check "unmounted" unmounted
cleanup_case

echo "== 6. record, run dir missing: kept, cannot tell"
newcase c6; touch "$D/monero-a/data.mdb"; record "$T/c6_gone" "$TD"; sweep
check "not unmounted" [ -z "$UNMOUNTS" ]
check "message says it cannot tell" msg "cannot tell whether its run was archived"
cleanup_case

echo "== 7. a process has it open: untouched, silent"
newcase c7; touch "$D/monero-a/data.mdb"; LSOF_BUSY=1; sweep
check "not unmounted" [ -z "$UNMOUNTS" ]
check "no message" [ -z "$MSGS" ]
check "mountpoint still there" [ -d "$D" ]
cleanup_case

echo "== 8. not a mountpoint: leftover dir removed, no unmount"
newcase c8; rm -rf "${D:?}"; mkdir "$D"; NOT_MOUNTED="$D"; sweep
check "no unmount" [ -z "$UNMOUNTS" ]
check "dir removed" [ ! -d "$D" ]
cleanup_case

echo "== 9. record only (nothing else on the mount): unmounted"
newcase c9; rm -rf "${D:?}/monero-a"; record; touch "$RD/.shadow_pid"; sweep
check "unmounted" unmounted
cleanup_case

echo "== 10. write_ramdisk_record"
newcase c10
RAMDISK_PATH="$D"; RUN_DIR="$RD"; RUN_TMP_DIR="$TD"; write_ramdisk_record
check "two lines" [ "$(cat "$D/.monerosim_run")" = "run_dir=$RD"$'\n'"run_tmp_dir=$TD" ]
RAMDISK_PATH=""; rm -f "$D/.monerosim_run"; write_ramdisk_record
check "no ramdisk: writes nothing" [ ! -e "$D/.monerosim_run" ]
RAMDISK_PATH="$T/no_such_dir"; MSGS=""; write_ramdisk_record
check "write failure warns and continues" msg "Could not write"
cleanup_case

echo "== 11. in-flight runs are left alone (looks archived otherwise)"
newcase c11; touch "$D/monero-a/data.mdb"; record
setsid sleep 600 & OW=$!; PIDS+=("$OW")
write_pid_file "$RD/.owner_pid" "$OW"; sweep
check "live .owner_pid: not unmounted" [ -z "$UNMOUNTS" ]
check "live .owner_pid: silent" [ -z "$MSGS" ]
kill "$OW"; wait "$OW" 2>/dev/null; sweep
check "owner gone: classified as archived, unmounted" unmounted
cleanup_case

# a stand-in for a run_sim.sh whose pid names the mount (no record yet)
bash -c 'exec -a run_sim.sh sleep 600' & RS=$!; PIDS+=("$RS")
command sleep 0.3
newcase "$RS"; touch "$D/monero-a/data.mdb"; sweep
check "live run_sim.sh named by the mount: not unmounted" [ -z "$UNMOUNTS" ]
check "live run_sim.sh named by the mount: silent" [ -z "$MSGS" ]
cleanup_case
kill "$RS"; wait "$RS" 2>/dev/null
newcase "$RS"; touch "$D/monero-a/data.mdb"; sweep
check "that pid dead: classified as before (kept, cannot tell)" msg "cannot tell"
cleanup_case
bash -c 'exec -a other sleep 600' & OT=$!; PIDS+=("$OT")
command sleep 0.3
newcase "$OT"; touch "$D/monero-a/data.mdb"; sweep
check "live pid that is not run_sim.sh: classified as before" msg "cannot tell"
cleanup_case; kill "$OT"; wait "$OT" 2>/dev/null
newcase "$$"; touch "$D/monero-a/data.mdb"; sweep
check "our own pid in the name: not a reason to skip" msg "cannot tell"
cleanup_case

echo "== 12. write_ramdisk_record stores absolute paths"
newcase c12
RAMDISK_PATH="$D"; ( cd "$T" && RUN_DIR="c12_run" RUN_TMP_DIR="./c12_tmp/../c12_tmp" && write_ramdisk_record )
check "relative paths resolved" [ "$(cat "$D/.monerosim_run")" = "run_dir=$RD"$'\n'"run_tmp_dir=$TD" ]
RAMDISK_PATH=""
cleanup_case

echo "== 13. build_and_generate records the run"
check "build_and_generate calls write_ramdisk_record" \
    bash -c "$(declare -f fn_body); RUN_SIM='$RUN_SIM'; fn_body build_and_generate | grep -q '^ *write_ramdisk_record\$'"

echo "== $fails failure(s)"
exit $fails
