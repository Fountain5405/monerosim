#!/usr/bin/env bash
# test_ramdisk_watchdog.sh - when run_sim.sh's ramdisk watchdog unmounts.
#
# The ramdisk holds the daemons' data dirs, which the end of the run archives.
# Runs run_sim.sh's real ramdisk_watchdog with stand-in processes for Shadow
# and for run_sim.sh (the owner pid) and a stubbed `sudo umount`:
#   - Shadow gone, owner alive (it is archiving): NOT unmounted;
#   - owner gone too: unmounted;
#   - Shadow alive, owner gone (detached run): NOT unmounted, and not when
#     Shadow goes either: the run was never archived (.shadow_pid is still in
#     the run dir), the mount waits for --finish;
#   - a --finish owner that ends the run (.shadow_pid removed): unmounted;
#   - namespace marked .keep (--no-clean / failed archive): never unmounted.
# Also the real cleanup_tmp_monero (--ramdisk --no-clean marks the namespace
# .keep and says how to unmount) and finish_unmount_ramdisk (--finish unmounts
# after archiving, unless kept).
# No mount, no sudo.
#
# Usage: ./scripts/test_ramdisk_watchdog.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/wdtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

body=$(awk '/^ramdisk_watchdog\(\) \{/{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
[[ -n "$body" ]] || { echo "FAIL cannot extract ramdisk_watchdog from $RUN_SIM"; exit 1; }
eval "$body"
export RAMDISK_WATCHDOG_POLL=0.2
sudo() { echo "$*" >> "$CASE/unmounted"; }     # the stubbed unmount
sleep() { command sleep "$( [[ "$1" == 2 ]] && echo 0.1 || echo "$1" )"; }   # skip the 2 s settle

# setup NAME -> CASE dir with run dir, namespace, ramdisk dir; stand-ins SH (Shadow) and OW (owner)
setup() {
    CASE="$T/$1"; mkdir -p "$CASE/run" "$CASE/ns" "$CASE/ramdisk"
    setsid sleep 600 & SH=$!; setsid sleep 600 & OW=$!; PIDS+=("$SH" "$OW")
    write_pid_file "$CASE/run/.owner_pid" "$OW"
    write_pid_file "$CASE/run/.shadow_pid" "$SH"     # as plan_and_launch_shadow does
    ramdisk_watchdog "$SH" "$(proc_starttime "$SH")" "$CASE/run" "$CASE/ns" "$CASE/ramdisk" &
    WD=$!; PIDS+=("$WD")
}
stop() { kill "$1" 2>/dev/null; wait "$1" 2>/dev/null; }
settle() { command sleep 1; }
done_wd() { local i; for ((i = 0; i < 50; i++)); do kill -0 "$WD" 2>/dev/null || return 0; command sleep 0.1; done; return 1; }

echo "== Shadow exits first, run_sim.sh archives, then exits"
setup archive
settle; check "both alive: not unmounted" [ ! -e "$CASE/unmounted" ]
stop "$SH"; settle
check "Shadow gone, run_sim.sh alive (archiving): not unmounted" [ ! -e "$CASE/unmounted" ]
check "watchdog still waiting" kill -0 "$WD"
rm "$CASE/run/.shadow_pid"      # end_of_run: archived, the run is over
stop "$OW"
check "watchdog finished once run_sim.sh was gone" done_wd
check "unmounted the ramdisk" grep -q "umount -l $CASE/ramdisk" "$CASE/unmounted"
check "removed the mountpoint" [ ! -d "$CASE/ramdisk" ]

echo "== run_sim.sh dies first (detached run)"
setup detached
stop "$OW"; settle
check "Shadow alive: not unmounted" [ ! -e "$CASE/unmounted" ]
stop "$SH"
check "watchdog finished once Shadow was gone" done_wd
check "never archived (.shadow_pid still there): NOT unmounted" [ ! -e "$CASE/unmounted" ]
check "mountpoint still there for --finish" [ -d "$CASE/ramdisk" ]

echo "== a new owner (--finish) holds the ramdisk"
setup finisher
stop "$OW"; setsid sleep 600 & NEW=$!; PIDS+=("$NEW")
write_pid_file "$CASE/run/.owner_pid" "$NEW"
stop "$SH"; settle
check "Shadow gone, --finish alive: not unmounted" [ ! -e "$CASE/unmounted" ]
rm "$CASE/run/.shadow_pid"      # --finish archived and ended the run
stop "$NEW"
check "watchdog finished once --finish was gone" done_wd
check "unmounted the ramdisk" [ -s "$CASE/unmounted" ]

echo "== .keep (--no-clean, or a failed archive): stays mounted"
setup kept
echo "kept after failed archive (daemon logs): run x" > "$CASE/ns/.keep"
stop "$SH"; stop "$OW"
check "watchdog finished" done_wd
check "not unmounted" [ ! -e "$CASE/unmounted" ]
check "mountpoint still there" [ -d "$CASE/ramdisk" ]

echo "== start_ramdisk_watchdog really detaches a working watchdog"
# The real launcher (setsid bash -c with the functions passed in). Its bash
# does not see the sudo() stub above, so a stub `sudo` is first in PATH.
body=$(awk '/^start_ramdisk_watchdog\(\) \{/{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
[[ -n "$body" ]] || { echo "FAIL cannot extract start_ramdisk_watchdog"; exit 1; }
eval "$body"
log_ok() { :; }
CASE="$T/launch"; mkdir -p "$CASE/run" "$CASE/ns" "$CASE/ramdisk" "$CASE/bin"
printf '#!/bin/bash\necho "$*" >> "%s/unmounted"\n' "$CASE" > "$CASE/bin/sudo"; chmod +x "$CASE/bin/sudo"
setsid sleep 600 & SH=$!; setsid sleep 600 & OW=$!; PIDS+=("$SH" "$OW")
write_pid_file "$CASE/run/.owner_pid" "$OW"
RUN_DIR="$CASE/run"; RUN_TMP_DIR="$CASE/ns"; SHADOW_START=$(proc_starttime "$SH"); RAMDISK_MOUNTED=true
eval "$(awk '/^ramdisk_watchdog_src\(\) \{/{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")"
exec 9> "$CASE/lock"; flock -x 9      # run_sim.sh starts it with the CPU-plan lock on fd 9
PATH="$CASE/bin:$PATH" start_ramdisk_watchdog "$SH" "$CASE/ramdisk"
exec 9>&-
check "the watchdog does not keep the launch lock" flock -w 3 -x "$CASE/lock" true
check "launcher hands the ramdisk to the watchdog" [ "$RAMDISK_MOUNTED" = false ]
stop "$SH"; command sleep 2
check "Shadow gone, owner alive: not unmounted" [ ! -e "$CASE/unmounted" ]
rm -f "$CASE/run/.shadow_pid"
stop "$OW"
for ((i = 0; i < 80; i++)); do [[ -e "$CASE/unmounted" ]] && break; command sleep 0.1; done
check "unmounted after the owner went" grep -q "umount -l $CASE/ramdisk" "$CASE/unmounted"
command sleep 0.3
check "removed the mountpoint" [ ! -d "$CASE/ramdisk" ]

echo "== --ramdisk --no-clean: the namespace is marked .keep, the mount is named"
fn_body() { awk -v f="$1" '$0 ~ "^"f"\\(\\) \\{"{p=1} p{print} p&&/^\}/{exit}' "$RUN_SIM"; }
body=$(fn_body cleanup_tmp_monero); [[ -n "$body" ]] || { echo "FAIL cannot extract cleanup_tmp_monero"; exit 1; }
eval "$body"
MSGS=""; log_warn() { MSGS+="$*"$'\n'; }; log_info() { :; }
CASE="$T/noclean"; mkdir -p "$CASE/ns/shared" "$CASE/ramdisk/monero-a"
NO_CLEAN=true; RUN_ID=x; RUN_TMP_DIR="$CASE/ns"; DAEMON_DATA_BASE="$CASE/ramdisk"; RAMDISK_PATH="$CASE/ramdisk"
cleanup_tmp_monero --full
check "namespace marked .keep (the watchdog reads it)" grep -q "kept by --no-clean" "$CASE/ns/.keep"
check "daemon data left alone" [ -d "$CASE/ramdisk/monero-a" ]
check "message names the mount" grep -q "stays mounted at $CASE/ramdisk" <<<"$MSGS"
check "message says how to unmount" grep -q "umount $CASE/ramdisk" <<<"$MSGS"

echo "== --ramdisk without --no-clean: the archived namespace is removed"
CASE="$T/clean"; mkdir -p "$CASE/ns/shared" "$CASE/ramdisk/monero-a"
NO_CLEAN=false; RUN_TMP_DIR="$CASE/ns"; DAEMON_DATA_BASE="$CASE/ramdisk"; RAMDISK_PATH="$CASE/ramdisk"
cleanup_tmp_monero --full
check "daemon dirs removed" [ ! -e "$CASE/ramdisk/monero-a" ]
check "namespace removed" [ ! -e "$CASE/ns" ]

echo "== --finish unmounts after archiving, unless the data was kept"
body=$(fn_body finish_unmount_ramdisk); [[ -n "$body" ]] || { echo "FAIL cannot extract finish_unmount_ramdisk"; exit 1; }
eval "$body"
mountpoint() { [[ -d "${*: -1}" ]]; }           # the stand-in mount is "mounted" while its dir exists
CASE="$T/fin"; mkdir -p "$CASE/ns" "$CASE/ramdisk"
FINISH_DIR="$CASE/run"; RUN_TMP_DIR="$CASE/ns"; RAMDISK_PATH="$CASE/ramdisk"
finish_unmount_ramdisk
check "unmounted" grep -q "umount -l $CASE/ramdisk" "$CASE/unmounted"
check "mountpoint removed" [ ! -d "$CASE/ramdisk" ]
CASE="$T/finkeep"; mkdir -p "$CASE/ns" "$CASE/ramdisk"; echo "kept by --no-clean" > "$CASE/ns/.keep"
FINISH_DIR="$CASE/run"; RUN_TMP_DIR="$CASE/ns"; RAMDISK_PATH="$CASE/ramdisk"; MSGS=""
finish_unmount_ramdisk
check ".keep: not unmounted" [ ! -e "$CASE/unmounted" ]
check ".keep: says the mount stays" grep -q "stays mounted" <<<"$MSGS"
CASE="$T/notfinish"; mkdir -p "$CASE/ns" "$CASE/ramdisk"
FINISH_DIR=""; RUN_TMP_DIR="$CASE/ns"; RAMDISK_PATH="$CASE/ramdisk"
finish_unmount_ramdisk
check "a normal run leaves the unmount to the watchdog" [ ! -e "$CASE/unmounted" ]

echo "== $fails failure(s)"
exit $fails
