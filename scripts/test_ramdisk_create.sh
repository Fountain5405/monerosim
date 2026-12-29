#!/usr/bin/env bash
# test_ramdisk_create.sh - run_sim.sh --ramdisk: where the ramdisk goes, and when it refuses.
#
# Runs run_sim.sh's real create_ramdisk and remove_ramdisk with a temp dir in
# place of /dev/shm and stubbed free-space figures. --ramdisk needs no root:
# it is a private folder in /dev/shm, which every user can write to.
#
# Usage: ./scripts/test_ramdisk_create.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
T=$(mktemp -d "${TMPDIR:-/tmp}/ramcreate.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

fn_body() { awk -v f="$1" '$0 ~ "^"f"\\(\\) \\{"{p=1} p{print} p&&/^\}/{exit}' "$RUN_SIM"; }
for f in create_ramdisk remove_ramdisk size_to_mb; do
    body=$(fn_body "$f"); [[ -n "$body" ]] || { echo "FAIL cannot extract $f from $RUN_SIM"; exit 1; }
    eval "$body"
done

FSTYPE=tmpfs; FREE_MB=100000
stat() { if [[ "$1" == -f ]]; then echo "$FSTYPE"; else command stat "$@"; fi; }
free_kb_at() { echo $((FREE_MB * 1024)); }
awk() { if [[ "$*" == *MemAvailable* ]]; then echo $((MEM_MB * 1024)); else command awk "$@"; fi; }
sudo() { echo "$*" >> "$T/sudo.calls"; }
format_kb() { echo "$(($1 / 1024)) MB"; }
for l in log_warn log_info log_err log_ok; do eval "$l() { echo \"$l \$*\" >> \"$T/msgs\"; }"; done
MEM_MB=200000

# attempt REQUEST -> rc; OUT_PATH, OUT_CREATED as create_ramdisk left them
attempt() {
    : > "$T/msgs"; rm -f "$T/out"
    ( RAMDISK_PATH=""; RAMDISK_CREATED=false
      create_ramdisk "$1"
      echo "$RAMDISK_PATH $RAMDISK_CREATED $$" > "$T/out" ); rc=$?
    OUT_PATH=""; OUT_CREATED=""
    [[ -f "$T/out" ]] && read -r OUT_PATH OUT_CREATED _ < "$T/out"
    return 0
}
msg() { grep -qF -- "$1" "$T/msgs"; }
nothing_left() { [[ -z "$(ls -A "$RAMDISK_PARENT" 2>/dev/null)" ]]; }

echo "== the default place is /dev/shm"
check "RAMDISK_PARENT" grep -qx 'RAMDISK_PARENT="/dev/shm"' "$RUN_SIM"

RAMDISK_PARENT="$T/shm"; mkdir "$RAMDISK_PARENT"
echo "== auto: sized by the preflight disk estimate"
DISK_ESTIMATE_MB=4321; attempt auto
check "accepted (rc=$rc)" [ "$rc" = 0 ]
check "named after our pid" bash -c '[[ "$1" == "$2"/monerosim_ramdisk_$3.* ]]' _ "$OUT_PATH" "$RAMDISK_PARENT" "$$"
check "exists" [ -d "$OUT_PATH" ]
check "private to this user" [ "$(command stat -c %a "$OUT_PATH")" = 700 ]
check "marked for the pre-launch cleanup" [ "$OUT_CREATED" = true ]
check "says the size" msg "4321 MB"
first="$OUT_PATH"; attempt auto
check "a second one with the same pid gets its own folder" [ "$OUT_PATH" != "$first" ]
rm -rf "${RAMDISK_PARENT:?}"; mkdir "$RAMDISK_PARENT"

echo "== refusals leave nothing behind"
FREE_MB=4000; attempt auto
check "does not fit: refused (rc=$rc)" [ "$rc" = 1 ]
check "does not fit: says what is free" msg "4000 MB"
check "does not fit: nothing left" nothing_left
FREE_MB=4400; attempt auto
check "less than 10 % to spare: refused (rc=$rc)" [ "$rc" = 1 ]
attempt 2G
check "an explicit size replaces the estimate (rc=$rc)" [ "$rc" = 0 ]
check "says the size asked for" msg "2048 MB"
rm -rf "${RAMDISK_PARENT:?}"; mkdir "$RAMDISK_PARENT"
FREE_MB=100000; MEM_MB=5000; attempt auto
check "over 70 % of available RAM: refused (rc=$rc)" [ "$rc" = 1 ]
check "over 70 % of available RAM: nothing left" nothing_left
MEM_MB=200000; FSTYPE=ext2/ext3; attempt auto
check "not RAM-backed: refused (rc=$rc)" [ "$rc" = 1 ]
check "not RAM-backed: nothing left" nothing_left
FSTYPE=tmpfs; RAMDISK_PARENT="$T/none"; attempt auto
check "no such folder: refused (rc=$rc)" [ "$rc" = 1 ]
RAMDISK_PARENT="$T/shm"

echo "== remove_ramdisk deletes only a ramdisk"
mkdir -p "$T/shm/monerosim_ramdisk_1.x/monero-a" "$T/shm/other" "$T/target"; ln -s "$T/target" "$T/shm/monerosim_ramdisk_2.x"
for p in "" "$T/shm/other" "$T/shm/monerosim_ramdisk_2.x" "$T/shm/nosuch" "$T/shm/monerosim_ramdisk_1.x"; do
    remove_ramdisk "$p"; check "rc 0 for '${p#"$T"/}'" [ $? = 0 ]
done
check "a ramdisk with data: deleted" [ ! -e "$T/shm/monerosim_ramdisk_1.x" ]
check "another name: kept" [ -d "$T/shm/other" ]
check "a symlink: kept, and its target" [ -L "$T/shm/monerosim_ramdisk_2.x" -a -d "$T/target" ]
# Nobody else's folder can be made here without root, so the question is turned
# round: with -O asked of / (root's), every folder counts as someone else's.
if [[ $EUID -ne 0 ]]; then
    mkdir "$T/shm/monerosim_ramdisk_3.x"
    ( eval "$(fn_body remove_ramdisk | sed 's|-O "$path"|-O /|')"; remove_ramdisk "$T/shm/monerosim_ramdisk_3.x" )
    check "another user's ramdisk: kept" [ -d "$T/shm/monerosim_ramdisk_3.x" ]
fi

echo "== no sudo"
check "sudo was never called" [ ! -e "$T/sudo.calls" ]
check "run_sim.sh has no sudo mount or umount" bash -c '! grep -nE "sudo u?mount" "$1"' _ "$RUN_SIM"

echo "== $fails failure(s)"
exit $fails
