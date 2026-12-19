#!/usr/bin/env bash
# test_scratch_pool.sh - run_sim.sh --zfs-scratch: flag parsing, the mount
# check (nothing created on an unmounted mountpoint), path placement, and the
# archived_runs/<id> link. zfs, sudo and stat are fakes on PATH.
#
# Usage: ./scripts/test_scratch_pool.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
T=$(mktemp -d "${TMPDIR:-/tmp}/scratchtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

# Fakes. State files under $T/st: fstype (what stat -f says), dev_<path-hash>
# (what stat -c %d says; default 1), mounted (sudo flips fstype to zfs).
mkdir -p "$T/bin" "$T/st" "$T/etc"
cat > "$T/bin/stat" <<'EOS'
#!/bin/bash
if [[ "$1 $2 $3" == "-f -c %T" ]]; then cat "$ST/fstype" 2>/dev/null || echo ext2/ext3; exit 0; fi
if [[ "$1 $2" == "-c %d" ]]; then cat "$ST/dev_$(basename "$3")" 2>/dev/null || echo 1; exit 0; fi
exec /usr/bin/stat "$@"
EOS
cat > "$T/bin/zfs" <<'EOS'
#!/bin/bash
case "$1" in
  list) echo "monerosim-scratch/data";;
  get) if [[ "$*" == *mountpoint* ]]; then cat "$ST/zmount" 2>/dev/null || echo "$FAKE_M"; else echo zstd; fi;;
esac
EOS
cat > "$T/bin/sudo" <<'EOS'
#!/bin/bash
echo "$*" >> "$ST/sudo.log"
echo zfs > "$ST/fstype"
EOS
chmod +x "$T/bin/"*
export ST="$T/st" ZFS_SCRATCH_ETC="$T/etc" PATH="$T/bin:$PATH"

source scripts/log_lib.sh
source scripts/run_dir_lib.sh
log_warn(){ WARNS+="$*"$'\n'; }; log_err(){ ERRS+="$*"$'\n'; }
SCRIPT_DIR="$REPO"
source scripts/scratch_lib.sh
type scratch_is_tty >/dev/null 2>&1 || { echo "scratch_lib.sh missing"; exit 1; }

ARG_LOOP=$(awk '/^while \[\[ \$# -gt 0 \]\]; do/{f=1} f{print} f&&/^done/{exit}' run_sim.sh)
eval "parse_args() { $ARG_LOOP
}"
YELLOW=""; NC=""; usage(){ exit 0; }

defaults() {
    CONFIG=""; ARCHIVE_BASE=""; DATA_BASE=""; RAMDISK_REQUEST=""; RUN_DIR_FILE=""
    SCRATCH_REQUEST=""; SCRATCH_MOUNT=""; SCRATCH_POOL=""; SCRATCH_LINK_BASE=""
    RUN_TMP_ROOT="/tmp"; SCRATCH_MIN_FREE=""; SCRATCH_IGNORE_SPACE=false
    WARNS=""; ERRS=""; unset MONEROSIM_ARCHIVE_BASE MONEROSIM_SCRATCH
    rm -f "$ST"/*; scratch_is_tty() { return 1; }
}
M="$T/mnt"; export FAKE_M="$M"
record() { printf 'POOL=monerosim-scratch\nFILE=/srv/x.img\nMOUNT=%s\n' "$M" > "$T/etc/scratch-monerosim-scratch.conf"; }
norecord() { rm -f "$T/etc/"*.conf; }
mounted() { echo zfs > "$ST/fstype"; mkdir -p "$M"; }

echo "== unmounted pool with a record: print mount, create nothing"
defaults; record; SCRATCH_REQUEST="$M"
out=$( (resolve_scratch) 2>&1 ); rc=$?
[[ $rc -eq 1 ]] && pass "rc 1" || fail "rc $rc"
[[ "$out" == *"zfs_scratch.sh mount --pool monerosim-scratch"* ]] && pass "mount command printed" || fail "output: $out"
[[ ! -e "$M/archived_runs" && ! -e "$M/tmp" && ! -e "$M" ]] && pass "nothing created" || fail "created under $M"

echo "== zfs host, unmounted dir (dataset mounted at a parent): refused"
defaults; record; SCRATCH_REQUEST="$M"; mkdir -p "$M"; echo zfs > "$ST/fstype"; echo "$T" > "$ST/zmount"
out=$( (resolve_scratch) 2>&1 ); rc=$?
[[ $rc -eq 1 && "$out" == *"zfs_scratch.sh mount --pool"* && ! -e "$M/tmp" ]] \
    && pass "zfs_host_unmounted_dir_refused" || fail "rc $rc: $out"

echo "== no pool: create template"
defaults; norecord; SCRATCH_REQUEST="$M"
out=$( (resolve_scratch) 2>&1 ); rc=$?
[[ $rc -eq 1 && "$out" == *"zfs_scratch.sh create --file"* && "$out" == *"--mount $M --owner $(id -un)"* ]] \
    && pass "create template, rc 1" || fail "rc $rc: $out"

echo "== tty: offer to mount, answer yes"
defaults; record; SCRATCH_REQUEST="$M"; mkdir -p "$M"; scratch_is_tty() { return 0; }
resolve_scratch >/dev/null 2>&1 <<< yes; rc=$?
[[ $rc -eq 0 && "$SCRATCH_MOUNT" == "$M" ]] && pass "proceeds, SCRATCH_MOUNT=$M" || fail "rc $rc mount '$SCRATCH_MOUNT'"
grep -q "zfs_scratch.sh mount --pool monerosim-scratch" "$ST/sudo.log" 2>/dev/null \
    && pass "sudo ran mount" || fail "sudo log: $(cat "$ST/sudo.log" 2>/dev/null)"

echo "== bare flag uses MONEROSIM_SCRATCH"
defaults; mounted; SCRATCH_REQUEST=env; MONEROSIM_SCRATCH="$M"
resolve_scratch >/dev/null 2>&1; rc=$?
[[ $rc -eq 0 && "$ARCHIVE_BASE" == "$M/archived_runs" && "$SCRATCH_LINK_BASE" == "$REPO/archived_runs" \
   && "$RUN_TMP_ROOT" == "$M/tmp" && -z "$DATA_BASE" && "$SCRATCH_POOL" == monerosim-scratch ]] \
    && pass "paths on the pool, link base in the repo" \
    || fail "rc $rc archive=$ARCHIVE_BASE link=$SCRATCH_LINK_BASE tmp=$RUN_TMP_ROOT data=$DATA_BASE pool=$SCRATCH_POOL"
[[ -d "$M/tmp" && ! -e "$M/archived_runs" ]] && pass "only tmp/ created" || fail "dirs under $M: $(ls "$M")"

echo "== bare flag, no env"
defaults; SCRATCH_REQUEST=env
out=$( (resolve_scratch) 2>&1 ); rc=$?
[[ $rc -eq 1 && "$out" == *"--zfs-scratch MOUNTPOINT"* && "$out" == *MONEROSIM_SCRATCH* ]] \
    && pass "names both" || fail "rc $rc: $out"

echo "== --archive-dir off the pool"
defaults; mounted; SCRATCH_REQUEST="$M"; ARCHIVE_BASE="$T/elsewhere"; mkdir -p "$ARCHIVE_BASE"
echo 2 > "$ST/dev_elsewhere"; echo 1 > "$ST/dev_mnt"
resolve_scratch >/dev/null 2>&1; scratch_place_data
[[ "$DATA_BASE" == "$M/runs" && -z "$SCRATCH_LINK_BASE" && "$WARNS" == *re-inflate* ]] \
    && pass "DATA_BASE on the pool, warned" || fail "data=$DATA_BASE link=$SCRATCH_LINK_BASE warns=$WARNS"

echo "== link base equal to the pool archive base: no link"
defaults; mounted; SCRATCH_REQUEST="$M"; MONEROSIM_ARCHIVE_BASE="$M/archived_runs"
resolve_scratch >/dev/null 2>&1; scratch_place_data
[[ -z "$SCRATCH_LINK_BASE" ]] && pass "link_base_cleared_when_equal_to_archive_base" || fail "link base '$SCRATCH_LINK_BASE'"

echo "== record lookup compares canonical paths"
defaults; record
[[ "$(scratch_record_pool "$M/")" == monerosim-scratch && "$(scratch_record_pool "$M/../mnt")" == monerosim-scratch ]] \
    && pass "record_pool_canonical_compare" || fail "record lookup '$(scratch_record_pool "$M/")'"

echo "== parsing"
defaults; parse_args --zfs-scratch "$M" --config c.yaml
[[ "$SCRATCH_REQUEST" == "$M" && "$CONFIG" == c.yaml ]] && pass "path consumed" || fail "req '$SCRATCH_REQUEST' config '$CONFIG'"
defaults; parse_args --zfs-scratch --config c.yaml
[[ "$SCRATCH_REQUEST" == env && "$CONFIG" == c.yaml ]] && pass "flag not consumed" || fail "req '$SCRATCH_REQUEST' config '$CONFIG'"
defaults; parse_args --config c.yaml --zfs-scratch
[[ "$SCRATCH_REQUEST" == env ]] && pass "trailing bare flag" || fail "req '$SCRATCH_REQUEST'"
defaults; parse_args --zfs-scratch "$M" --zfs-scratch-min-free 50G --zfs-scratch-ignore-space
[[ "$SCRATCH_MIN_FREE" == 50G && "$SCRATCH_IGNORE_SPACE" == true ]] && pass "sub-flags" || fail "sub-flags"

rc_of() { ( defaults; parse_args "$@"; scratch_check_flags ) >/dev/null 2>&1; echo $?; }
[[ $(rc_of --zfs-scratch --ramdisk) == 1 ]] && pass "--zfs-scratch --ramdisk rc 1" || fail "ramdisk conflict"
[[ $(rc_of --ramdisk 8G --zfs-scratch) == 1 ]] && pass "--ramdisk --zfs-scratch rc 1" || fail "ramdisk conflict (reverse)"
[[ $(rc_of --zfs-scratch-min-free 50G) == 1 ]] && pass "min-free alone rc 1" || fail "min-free alone"
[[ $(rc_of --zfs-scratch-ignore-space) == 1 ]] && pass "ignore-space alone rc 1" || fail "ignore-space alone"
[[ $(rc_of --zfs-scratch "$M" --zfs-scratch-min-free bogus) == 1 ]] && pass "bad size rc 1" || fail "bad size"
[[ $(rc_of --zfs-scratch "$M" --zfs-scratch-min-free 50G) == 0 ]] && pass "valid combo rc 0" || fail "valid combo"

echo "== link made, collision refused"
snippet=$(awk '/RUN_ID=\$\(allocate_run_dir/{f=1} f{print} f&&/RUN_DIR_FILE/{seen=1} f&&seen&&/^    fi$/{exit}' run_sim.sh)
eval "alloc_part() { $snippet
}"
LB="$T/lb"; AB="$T/pool/archived_runs"; mkdir -p "$LB" "$AB"
defaults; SCRATCH_LINK_BASE="$LB"; ARCHIVE_BASE="$AB"; RUN_NAME=fake
( alloc_part ) >/dev/null 2>&1; rc=$?
id=$(ls "$AB" | head -1)
[[ $rc -eq 0 && "$(readlink "$LB/$id")" == "$AB/$id" ]] && pass "link $LB/$id -> run dir" || fail "rc $rc id '$id' link '$(readlink "$LB/$id")'"
rm -rf "${AB:?}" "${LB:?}"; mkdir -p "$AB" "$LB"
allocate_run_dir() { mkdir -p "$1/fixed_id"; echo fixed_id; }   # deterministic id
ln -s /nowhere "$LB/fixed_id"
( alloc_part ) >/dev/null 2>&1; rc=$?
[[ $rc -eq 1 && -z "$(ls "$AB")" ]] && pass "collision: rc 1, run dir removed" || fail "rc $rc left: $(ls "$AB")"

echo "== collision with a real directory: refused, directory untouched"
rm -rf "${AB:?}" "${LB:?}"; mkdir -p "$AB" "$LB/fixed_id"; touch "$LB/fixed_id/keep"
( alloc_part ) >/dev/null 2>&1; rc=$?
[[ $rc -eq 1 && -z "$(ls "$AB")" && -f "$LB/fixed_id/keep" ]] && pass "rc 1, run dir removed, dir intact" || fail "rc $rc left: $(ls "$AB")"

echo "== scratch_unlink_run removes a link, never a real dir"
rm -rf "${LB:?}"; mkdir -p "$LB/real"; ln -s /nowhere "$LB/lnk"; SCRATCH_LINK_BASE="$LB"
scratch_unlink_run lnk; scratch_unlink_run real; scratch_unlink_run absent; rc=$?
[[ $rc -eq 0 && ! -L "$LB/lnk" && -d "$LB/real" ]] && pass "link gone, real dir kept, rc 0" || fail "rc $rc"
SCRATCH_LINK_BASE=""; scratch_unlink_run real; [[ -d "$LB/real" ]] && pass "no-op without a link base" || fail "removed with empty base"

echo "== preflight sizing on the pool"
cat > "$T/bin/python3" <<'EOS'
#!/bin/bash
[[ "$1" == -c ]] && exec /usr/bin/python3 "$@"
echo "$*" >> "$ST/py.log"
if [[ "$2" == estimate-disk-mb ]]; then echo "$EST_MB"; echo "SOURCE:learned from previous run" >&2; fi
exit 0
EOS
cat > "$T/bin/df" <<'EOS'
#!/bin/bash
if [[ "$1" == -k ]]; then echo "dev 0 0 $FREE_KB"; else echo "devname"; fi
EOS
cat > "$T/bin/zpool" <<'EOS'
#!/bin/bash
echo 107374182400
EOS
chmod +x "$T/bin/"*
eval "$(awk '/^check_disk_space\(\) \{/{f=1} f{print} f&&/^}/{exit}' run_sim.sh)"
format_kb(){ echo "${1}KB"; }; format_duration(){ echo "$1"; }
log_info(){ INFOS+="$*"$'\n'; }; log_ok(){ INFOS+="$*"$'\n'; }
preflight_defaults() {
    defaults; mounted; SCRATCH_MOUNT="$M"; SCRATCH_POOL=monerosim-scratch
    SCRATCH_LINK_BASE="$T/lb"; RUN_TMP_ROOT="$M/tmp"; INFOS=""
    export FREE_KB=52428800 EST_MB=61440; CFG_MINERS=1 CFG_USERS=1 CFG_RELAYS=1 CFG_TOTAL=3 STOP_TIME_SECS=3600
}
[[ $(scratch_grow_gb 10485760 104857600) == 20 && $(scratch_grow_gb 1 52428800) == 6 ]] \
    && pass "grow_gb_math" || fail "grow_gb_math"
preflight_defaults
out=$( (check_disk_space "$T/ab" </dev/null) 2>&1 ); rc=$?
[[ $rc -eq 1 && "$out" == *"zfs_scratch.sh grow +20G --pool monerosim-scratch"* && "$out" != *"Continue anyway"* && "$out" != *"rm -rf"* ]] \
    && pass "short_pool_exits_with_grow_command" || fail "rc $rc: $out"
grep -q -e "estimate-disk-mb --archive-dir $T/lb --scratch" "$ST/py.log" \
    && grep -q -e "live-runs.*--tmp-root $M/tmp" "$ST/py.log" \
    && pass "scratch args passed" || fail "py.log: $(cat "$ST/py.log")"
preflight_defaults; SCRATCH_IGNORE_SPACE=true
check_disk_space "$T/ab" >/dev/null 2>&1 </dev/null; rc=$?
[[ $rc -eq 0 && "$WARNS" == *"grow +20G"* ]] && pass "ignore_space_continues" || fail "rc $rc warns: $WARNS"
preflight_defaults; EST_MB=1024
check_disk_space "$T/ab" >/dev/null 2>&1 </dev/null; rc=$?
[[ $rc -eq 0 && "$INFOS" == *1/8* && -n "$SCRATCH_EST_KB" && "$SCRATCH_FREE_AT_START_KB" == 52428800 && "$SCRATCH_POOL_AT_START_KB" == 104857600 ]] \
    && pass "enough_space_states_assumptions" || fail "rc $rc est '$SCRATCH_EST_KB' free '$SCRATCH_FREE_AT_START_KB' infos: $INFOS"
preflight_defaults; SCRATCH_MOUNT=""; SCRATCH_LINK_BASE=""; EST_MB=1024
( check_disk_space "$T/ab" >/dev/null 2>&1 </dev/null )
{ grep -q -e "--scratch" "$ST/py.log" || grep -q -e "--tmp-root" "$ST/py.log" \
    || ! grep -q -e "estimate-disk-mb --archive-dir $T/ab " "$ST/py.log"; } \
    && fail "scratch args leaked: $(cat "$ST/py.log")" || pass "no_scratch_args_unchanged"
preflight_defaults; printf '#!/bin/bash\n' > "$T/bin/zpool"
out=$( (check_disk_space "$T/ab" </dev/null) 2>&1 ); rc=$?
[[ $rc -eq 1 && "$out" == *"grow +10G --pool monerosim-scratch"* ]] \
    && pass "empty_zpool_output_pool_zero" || fail "rc $rc: $out"

echo "== live watch: rolling fill rate, grow ladder, banner and marker"
cat > "$T/bin/df" <<'EOS'
#!/bin/bash
[[ -e "$ST/df_fail" ]] && exit 1
echo "Filesystem 1024-blocks Used Available Capacity Mounted"; echo "dev 0 0 $(cat "$ST/free") 0% /m"
EOS
cat > "$T/bin/zpool" <<'EOS'
#!/bin/bash
echo $(( $(cat "$ST/pool") * 1073741824 ))
EOS
cat > "$T/bin/sudo" <<'EOS'
#!/bin/bash
echo "$*" >> "$ST/sudo.log"
if [[ "$1" == -n ]]; then cat "$ST/sudo_n_err" >&2 2>/dev/null; exit "$(cat "$ST/sudo_n_rc" 2>/dev/null || echo 0)"; fi
exit "$(cat "$ST/sudo_rc" 2>/dev/null || echo 0)"
EOS
FSD="$T/fsd"; mkdir -p "$FSD/scripts"
cat > "$FSD/scripts/zfs_scratch.sh" <<'EOS'
#!/bin/bash
[[ "$1" == --dry-run ]] && { cat "$ST/dry_err" >&2 2>/dev/null; exit "$(cat "$ST/dry_rc" 2>/dev/null || echo 0)"; }
exit 99
EOS
chmod +x "$T/bin/"* "$FSD/scripts/zfs_scratch.sh"
SCRIPT_DIR="$FSD"; GROW="$FSD/scripts/zfs_scratch.sh grow +105G --pool monerosim-scratch"
gib() { echo $(( $1 * 1048576 )); }
wdef() {   # wdef POOL_GIB FREE_GIB
    defaults; ARCHIVE_DIR="$T/arch"; RUN_DIR="$T/runw"; rm -rf "${ARCHIVE_DIR:?}" "${RUN_DIR:?}"; mkdir -p "$ARCHIVE_DIR" "$RUN_DIR"
    SCRATCH_MOUNT="$M"; SCRATCH_POOL=monerosim-scratch; MONITOR_INTERVAL=1
    SCRATCH_SAMPLES=(); SCRATCH_LAST_ATTEMPT=0; SCRATCH_GIVE_UP=false; SCRATCH_BANNER=""
    SCRATCH_EST_KB=$(gib 200); SCRATCH_FREE_AT_START_KB=$(gib 95); SCRATCH_POOL_AT_START_KB=$(gib 100)
    echo "$1" > "$ST/pool"; gib "$2" > "$ST/free"
}
tickf() { gib "$2" > "$ST/free"; scratch_watch_tick "$1"; }   # tickf EPOCH FREE_GIB
nsudo() { [[ -f "$ST/sudo.log" ]] && wc -l < "$ST/sudo.log" || echo 0; }
T0=1000000

wdef 100 50; tickf $T0 50
[[ ! -f "$ST/sudo.log" && -z "$SCRATCH_BANNER" && "$SCRATCH_STATUS_LINE" == *"free of"* ]] \
    && pass "above_threshold_quiet" || fail "above: banner '$SCRATCH_BANNER' line '$SCRATCH_STATUS_LINE'"

wdef 100 60; tickf $T0 60; tickf $((T0+600)) 54; tickf $((T0+1200)) 48; r3=$SCRATCH_RATE_KB
tickf $((T0+1900)) 41
[[ $r3 == $(gib 36) && $SCRATCH_RATE_KB == $(gib 36) && ${#SCRATCH_SAMPLES[@]} == 3 && "$SCRATCH_STATUS_LINE" == *"filling"*"/h"* ]] \
    && pass "rate_window" || fail "rate r3 $r3 now $SCRATCH_RATE_KB samples ${#SCRATCH_SAMPLES[@]}: $SCRATCH_STATUS_LINE"

wdef 100 50; tickf $T0 50; a=$SCRATCH_THRESHOLD_KB
wdef 400 200; tickf $T0 200; b=$SCRATCH_THRESHOLD_KB
wdef 100 200; SCRATCH_MIN_FREE=50G; tickf $T0 200; c=$SCRATCH_THRESHOLD_KB
[[ $a == $(gib 20) && $b == $(gib 40) && $c == $(gib 50) ]] \
    && pass "threshold_default" || fail "threshold $a $b $c"

wdef 100 5; tickf $T0 5
[[ "$(nsudo)" == 1 && "$(cat "$ST/sudo.log")" == "-n $GROW" ]] \
    && grep -q "^\[scratch 20[0-9-]*T[0-9:]*Z\] .*sudo -n" "$ARCHIVE_DIR/monerosim.log" \
    && [[ $SCRATCH_PROMPTED == false ]] \
    && pass "grow_sudo_n_ok" || fail "grow_sudo_n_ok: $(cat "$ST/sudo.log") / $(cat "$ARCHIVE_DIR/monerosim.log" 2>&1)"

tickf $((T0+300)) 5; n1=$(nsudo); tickf $((T0+600)) 5; n2=$(nsudo)
[[ $n1 == 1 && $n2 == 2 ]] && pass "no_second_attempt_within_10_min" || fail "attempts $n1 $n2"

wdef 100 5; echo 1 > "$ST/sudo_n_rc"; scratch_is_tty() { return 0; }; tickf $T0 5
[[ "$(cat "$ST/sudo.log")" == "-n $GROW"$'\n'"$GROW" && -z "$SCRATCH_BANNER" ]] \
    && [[ $SCRATCH_PROMPTED == true ]] \
    && pass "interactive_when_tty" || fail "tty: $(cat "$ST/sudo.log")"

wdef 100 5; echo 1 > "$ST/sudo_n_rc"; echo 1 > "$ST/sudo_rc"; scratch_is_tty() { return 0; }; tickf $T0 5
[[ "$SCRATCH_BANNER" == *"sudo $GROW"* && -f "$RUN_DIR/SCRATCH_GROW_NEEDED" ]] \
    && pass "tty_sudo_cancelled_falls_to_banner" || fail "cancelled: '$SCRATCH_BANNER'"

wdef 100 5; echo 1 > "$ST/sudo_n_rc"; scratch_is_tty() { return 1; }; tickf $T0 5
m=$(cat "$RUN_DIR/SCRATCH_GROW_NEEDED" 2>&1); b1=$SCRATCH_BANNER; n=$(nsudo)
tickf $((T0+60)) 5; b2=$SCRATCH_BANNER; tickf $((T0+120)) 50
[[ "$b1" == *"sudo $GROW"* && "$m" == *"sudo $GROW"* && $n == 1 && "$b2" == "$b1" \
   && -z "$SCRATCH_BANNER" && ! -e "$RUN_DIR/SCRATCH_GROW_NEEDED" ]] \
    && grep -q "recovered" "$ARCHIVE_DIR/monerosim.log" \
    && pass "detached_banner_and_marker" || fail "detached: b1 '$b1' marker '$m' b2 '$b2' now '$SCRATCH_BANNER'"

wdef 100 5; echo 3 > "$ST/dry_rc"; tickf $T0 5; tickf $((T0+700)) 5; tickf $((T0+1400)) 5
[[ ! -f "$ST/sudo.log" && "$SCRATCH_BANNER" == *"host disk"* && $SCRATCH_GIVE_UP == true ]] \
    && pass "host_full_gives_up" || fail "host_full: '$SCRATCH_BANNER' give_up $SCRATCH_GIVE_UP"

SCRATCH_BANNER="x"; SCRATCH_PRINTED_BANNER=""; SCRATCH_PRINTED_AT=0
o1=$(scratch_print_banner $T0); SCRATCH_PRINTED_BANNER=x; SCRATCH_PRINTED_AT=$T0
o2=$(scratch_print_banner $((T0+30))); o3=$(scratch_print_banner $((T0+1800)))
SCRATCH_BANNER=""; o4=$(scratch_print_banner $((T0+1830)))
[[ "$o1" == x && -z "$o2" && "$o3" == x && -z "$o4" ]] \
    && pass "banner_printed_on_change_or_30min" || fail "banner print '$o1' '$o2' '$o3' '$o4'"

wdef 100 5; tickf $T0 5; g1=$(tail -1 "$ST/sudo.log")
echo 205 > "$ST/pool"; tickf $((T0+700)) 108; tickf $((T0+1400)) 15
[[ "$g1" == "-n $GROW" && "$(tail -1 "$ST/sudo.log")" == "-n $FSD/scripts/zfs_scratch.sh grow +21G --pool monerosim-scratch" ]] \
    && pass "second_grow_not_inflated_by_first" || fail "two grows: $(cat "$ST/sudo.log")"

wdef 100 5; touch "$ST/df_fail"
sl=$( set -euo pipefail; scratch_watch_tick $T0; echo "$SCRATCH_STATUS_LINE" ); rc=$?
[[ $rc -eq 0 && ! -f "$ST/sudo.log" && "$sl" == *unavailable* ]] \
    && pass "df_failure_skips_tick" || fail "df fail rc $rc line '$sl' sudo $(cat "$ST/sudo.log" 2>&1)"
wdef 100 5; echo 1 > "$ST/sudo_n_rc"; scratch_is_tty() { return 1; }; tickf $T0 5
grep -q "sudo -n failed (rc=1)" "$ARCHIVE_DIR/monerosim.log" && pass "sudo_n_rc_logged" || fail "log: $(cat "$ARCHIVE_DIR/monerosim.log")"
rm -f "$ST/sudo_n_rc"

wdef 100 5; rm -f "$ST/sudo.log"; echo 1 > "$ST/dry_rc"
echo "zfs_scratch.sh: /x.img is not a vdev of pool monerosim-scratch; refusing to grow it" > "$ST/dry_err"
scratch_is_tty() { return 1; }; tickf $T0 5
[[ ! -f "$ST/sudo.log" && "$SCRATCH_BANNER" == *"not a vdev"* ]] \
    && grep -q "grow would fail.*not a vdev" "$ARCHIVE_DIR/monerosim.log" \
    && pass "dry_run_refusal_logged_without_sudo" || fail "refusal: '$SCRATCH_BANNER' sudo $(cat "$ST/sudo.log" 2>&1) log $(cat "$ARCHIVE_DIR/monerosim.log")"
rm -f "$ST/dry_rc" "$ST/dry_err"

wdef 100 5; rm -f "$ST/sudo.log"; echo 1 > "$ST/sudo_n_rc"; echo "sudo: a password is required" > "$ST/sudo_n_err"
scratch_is_tty() { return 1; }; tickf $T0 5
grep -q "sudo -n failed (rc=1): sudo: a password is required" "$ARCHIVE_DIR/monerosim.log" \
    && pass "sudo_n_stderr_logged" || fail "log: $(cat "$ARCHIVE_DIR/monerosim.log")"
rm -f "$ST/sudo_n_rc" "$ST/sudo_n_err"

wdef 0 5; SCRATCH_EST_KB=$(gib 1); SCRATCH_FREE_AT_START_KB=$(gib 95); SCRATCH_MIN_FREE=50G
echo 0 > "$ST/pool"; tickf $T0 5
[[ "$(cat "$ST/sudo.log")" == "-n $FSD/scripts/zfs_scratch.sh grow +1G --pool monerosim-scratch" ]] \
    && pass "grow_size_at_least_1G" || fail "g0: $(cat "$ST/sudo.log" 2>&1)"

wdef 100 5; echo 1 > "$ST/sudo_n_rc"; echo 0 > "$ST/sudo_rc"
sleep 2 & wp=$!
( scratch_is_tty() { [[ -t 0 ]]; }; start_scratch_watch "$wp" ) </dev/null >/dev/null 2>&1
wait "$wp" 2>/dev/null
[[ -s "$ST/sudo.log" ]] && ! grep -qv '^-n ' "$ST/sudo.log" \
    && pass "watch_never_prompts_without_tty" || fail "watch sudo log: $(cat "$ST/sudo.log" 2>&1)"

echo "== no-flag tail of build_and_generate survives set -e (C1/M13)"
RUNENV_BLK=$(awk '/echo "MONEROSIM_RUN_ID=/{f=1; print "    {"} f{print} f&&/> "\$SHADOW_OUTPUT\/run_env.sh"/{exit}' run_sim.sh)
SRCSTATE_BLK=$(awk '/echo "recorded_at:/{f=1; print "    {"} f{print} f&&/source_state.txt/{exit}' run_sim.sh)
eval "blk_runenv() {
$RUNENV_BLK
}
blk_srcstate() {
$SRCSTATE_BLK
}"
BO="$T/blk_out"; mkdir -p "$BO"
blk_run() {  # blk_run FUNC MOUNT; sets BRC, output files under $BO
    ( set -euo pipefail; RUN_ID=r RUN_DIR="$BO" DATA_DIR="$BO/data" SHADOW_OUTPUT="$BO" ARCHIVE_DIR="$BO"
      DAEMON_DATA_BASE=/d SHARED_DIR=/s CLOCK_MODE="" DAEMON_STDOUT_EFFECTIVE=discard; SCRATCH_MOUNT="$2"; "$1" ); BRC=$?
}
rm -f "$BO"/*
blk_run blk_runenv ""; r1=$BRC; blk_run blk_srcstate ""; r2=$BRC
[[ $r1 -eq 0 && $r2 -eq 0 && -s "$BO/run_env.sh" && -s "$BO/source_state.txt" ]] \
    && ! grep -qE "^(MONEROSIM_SCRATCH|scratch:)" "$BO/run_env.sh" "$BO/source_state.txt" \
    && pass "no_flag_blocks_rc0_no_scratch_line" || fail "rc $r1 $r2: $(cat "$BO"/* 2>&1)"
rm -f "$BO"/*
blk_run blk_runenv "$M"; r1=$BRC; blk_run blk_srcstate "$M"; r2=$BRC
[[ $r1 -eq 0 && $r2 -eq 0 ]] && grep -qx "MONEROSIM_SCRATCH=\"$M\"" "$BO/run_env.sh" \
    && grep -qx "scratch: $M" "$BO/source_state.txt" \
    && pass "flag_blocks_record_scratch" || fail "rc $r1 $r2: $(cat "$BO"/* 2>&1)"

echo
[[ $fails -eq 0 ]] && echo "ALL PASS" || { echo "$fails FAILED"; exit 1; }
