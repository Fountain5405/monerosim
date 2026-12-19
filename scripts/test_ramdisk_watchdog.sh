#!/usr/bin/env bash
# test_ramdisk_watchdog.sh - when run_sim.sh's ramdisk watchdog unmounts.
#
# The ramdisk holds the daemons' data dirs, which the end of the run archives.
# Runs run_sim.sh's real ramdisk_watchdog with stand-in processes for Shadow
# and for run_sim.sh (the owner pid) and a stubbed `sudo umount`:
#   - Shadow gone, owner alive (it is archiving): NOT unmounted;
#   - owner gone too: unmounted;
#   - Shadow alive, owner gone (detached run): NOT unmounted until Shadow goes;
#   - namespace marked .keep (--no-clean / failed archive): never unmounted.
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
check "unmounted the ramdisk" [ -s "$CASE/unmounted" ]

echo "== a new owner (--finish) holds the ramdisk"
setup finisher
stop "$OW"; setsid sleep 600 & NEW=$!; PIDS+=("$NEW")
write_pid_file "$CASE/run/.owner_pid" "$NEW"
stop "$SH"; settle
check "Shadow gone, --finish alive: not unmounted" [ ! -e "$CASE/unmounted" ]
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
PATH="$CASE/bin:$PATH" start_ramdisk_watchdog "$SH" "$CASE/ramdisk"
check "launcher hands the ramdisk to the watchdog" [ "$RAMDISK_MOUNTED" = false ]
stop "$SH"; command sleep 2
check "Shadow gone, owner alive: not unmounted" [ ! -e "$CASE/unmounted" ]
stop "$OW"
for ((i = 0; i < 80; i++)); do [[ -e "$CASE/unmounted" ]] && break; command sleep 0.1; done
check "unmounted after the owner went" grep -q "umount -l $CASE/ramdisk" "$CASE/unmounted"
command sleep 0.3
check "removed the mountpoint" [ ! -d "$CASE/ramdisk" ]

echo "== $fails failure(s)"
exit $fails
