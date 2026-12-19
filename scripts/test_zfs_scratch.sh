#!/usr/bin/env bash
# test_zfs_scratch.sh - scripts/zfs_scratch.sh against fake zpool, zfs,
# fallocate, id, modprobe, chown, df and stat. Nothing real is touched: every
# fake lives in a temp dir and appends its argv to $T/calls.log.
#
# Usage: ./scripts/test_zfs_scratch.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
S="$REPO/scripts/zfs_scratch.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/zfsscratch.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
GiB=1073741824
P=monerosim-scratch

mkdir -p "$T/bin"
cat > "$T/bin/fake" <<'FAKE'
#!/usr/bin/env bash
# One fake for every command; $0's basename picks the behaviour.
n=$(basename "$0"); a="$*"
case "$n $a" in
  "id "*|"df "*|"stat "*) ;;                            # probes: not logged
  *) echo "$n $a" >> "$ZT/calls.log" ;;
esac
case "$n" in
  id) if [[ "$1" == -u && -n "${2:-}" ]]; then [[ "$2" == nosuch ]] && exit 1; echo 1006
      elif [[ "$1" == -u ]]; then cat "$ZT/uid" 2>/dev/null || echo 0; else echo tester; fi ;;
  fallocate) : > "${!#}"; [[ -e "$ZT/falloc_fail" ]] && exit 1 ;;   # leaves the file, as a real failure can
  df) echo Avail; echo $(( $(cat "$ZT/df_kb") )) ;;
  stat) cat "$ZT/fsize" ;;
  zpool)
    case "$1" in
      create) [[ -e "$ZT/create_fail" ]] || exit 0
              [[ -e "$ZT/create_makes_pool" ]] && : > "$ZT/pool"; exit 1 ;;
      list) [[ -e "$ZT/pool" ]] || exit 1
            # real zpool prints every column on each line, -o name or not
            if [[ "$a" == *-vHP* ]]; then printf '%s\t40G\t1M\t39G\t-\t-\t0%%\t0%%\t1.00x\tONLINE\t-\n' "${a##* }"
                 printf '\t%s\t40G\t1M\t39G\t-\t-\t0%%\t0%%\t-\tONLINE\n' "$(cat "$ZT/vdev")"
            elif [[ "$a" == *size,free* ]]; then printf '%s\t%s\n' $((40*1073741824)) $((30*1073741824))
            elif [[ "$a" == *"-o size"* ]]; then echo $((50*1073741824))
            else echo "${a##* }"; fi ;;
      *) : ;;
    esac ;;
  zfs)
    case "$1" in
      set) [[ "$2" == compression=zstd && -e "$ZT/zstd_fail" ]] && exit 1; : ;;
      get) if [[ "$a" == *"-o value mountpoint"* ]]; then cat "$ZT/zmount"
           elif [[ "$a" == *"-o value mounted"* ]]; then cat "$ZT/mounted"
           else printf 'compression\tzstd\ncompressratio\t2.31x\nrecordsize\t16K\n'; fi ;;
    esac ;;
esac
exit 0
FAKE
chmod +x "$T/bin/fake"
for c in zpool zfs fallocate id modprobe chown df stat; do ln -s fake "$T/bin/$c"; done

# fresh <case>: reset state and print the case dir; each case gets a clean $T/w
fresh() {
  rm -rf "${T:?}/w" "${T:?}/calls.log" "${T:?}/pool" "${T:?}/zstd_fail" "${T:?}/uid" "${T:?}/etc" "${T:?}/p.img" "${T:?}/m" \
         "${T:?}/create_fail" "${T:?}/create_makes_pool" "${T:?}/falloc_fail"
  mkdir -p "$T/w"; : > "$T/calls.log"
  echo $((500*1048576)) > "$T/df_kb"          # 500 GiB avail
  echo yes > "$T/mounted"; echo $((40*GiB)) > "$T/fsize"
  readlink -m "$T/m" > "$T/zmount"; readlink -f "$T/p.img" > "$T/vdev"   # answers that match
  rm -f "$T/modprobe.conf" "$T/arc_param"; : > "$T/arc_param"
}
run() {  # run <args...>; sets OUT, ERR, RC
  OUT=$(ZT="$T" PATH="$T/bin:$PATH" ZFS_SCRATCH_ETC="$T/etc" \
        ZFS_SCRATCH_MODPROBE_CONF="$T/modprobe.conf" ZFS_SCRATCH_ARC_PARAM="$T/arc_param" \
        bash "$S" "$@" 2>"$T/err"); RC=$?
  ERR=$(cat "$T/err")
}
calls(){ cat "$T/calls.log"; }
has(){ calls | grep -qxF -- "$1"; }
check(){ if eval "$2"; then pass "$1"; else fail "$1 [rc=$RC out=$OUT err=$ERR calls=$(calls | tr '\n' '|')]"; fi; }
record(){ mkdir -p "$T/etc"; printf 'POOL=%s\nFILE=%s\nMOUNT=%s\n' "$P" "$T/p.img" "$T/m" > "$T/etc/scratch-$P.conf"; }
CREATE=(create --file "$T/p.img" --size 40G --mount "$T/m")
NOFALLOC='! calls | grep -q "^fallocate"'

echo "create_dry_run_changes_nothing"
fresh; run --dry-run "${CREATE[@]}"
check "rc 0" '[[ $RC -eq 0 ]]'
check "prints fallocate" '[[ "$OUT" == *"DRY-RUN: fallocate -l 42949672960 $T/p.img"* ]]'
check "modprobe printed not run" '[[ "$OUT" == *"DRY-RUN: modprobe zfs"* ]] && ! has "modprobe zfs"'
check "nothing run" '! calls | grep -qE "^(fallocate|zpool create|chown)"'
check "no record" '[[ ! -e "$T/etc/scratch-$P.conf" ]]'

echo "create_order"
exp=("modprobe zfs" "fallocate -l 42949672960 $T/p.img"
     "zpool create -o ashift=9 -O recordsize=16K -O atime=off -m $T/m $P $T/p.img"
     "zfs set compression=zstd $P" "chown alice: $T/m")
fresh; export SUDO_USER=alice; run "${CREATE[@]}"; unset SUDO_USER
got=$(calls | grep -E '^(modprobe|fallocate|zpool create|zfs set|chown)')
check "rc 0" '[[ $RC -eq 0 ]]'
check "call order" '[[ "$got" == "$(printf "%s\n" "${exp[@]}")" ]]'
check "arc param" 'grep -qx 8589934592 "$T/arc_param"'
check "record" 'grep -qx "POOL=$P" "$T/etc/scratch-$P.conf" && grep -qx "FILE=$T/p.img" "$T/etc/scratch-$P.conf" && grep -qx "MOUNT=$T/m" "$T/etc/scratch-$P.conf"'
check "export line" '[[ "$OUT" == *"export MONEROSIM_SCRATCH=$T/m"* ]]'

echo "create_keeps_other_modprobe_lines"
fresh; printf 'options zfs zfs_prefetch_disable=1\noptions zfs zfs_arc_max=1\n' > "$T/modprobe.conf"
run "${CREATE[@]}"
check "prefetch kept" 'grep -qx "options zfs zfs_prefetch_disable=1" "$T/modprobe.conf"'
check "one arc line" '[[ $(grep -c zfs_arc_max "$T/modprobe.conf") -eq 1 ]] && grep -qx "options zfs zfs_arc_max=8589934592" "$T/modprobe.conf"'

echo "create_falls_back_to_lz4"
fresh; : > "$T/zstd_fail"; run "${CREATE[@]}"
check "rc 0" '[[ $RC -eq 0 ]]'
check "lz4 set" 'has "zfs set compression=lz4 $P"'

echo "create_idempotent"
fresh; record; : > "$T/pool"; run "${CREATE[@]}"
check "rc 0" '[[ $RC -eq 0 ]]'
check "names pool" '[[ "$OUT" == *"$P"* && "$OUT" == *"nothing to do"* ]]'
check "nothing created" '! calls | grep -qE "^(fallocate|zpool create|zfs set)"'

echo "create_refuses_existing_file"
fresh; echo keep > "$T/p.img"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "no fallocate" "$NOFALLOC"
check "file unchanged" '[[ "$(cat "$T/p.img")" == keep ]]'

echo "create_refuses_nonempty_mount"
fresh; mkdir -p "$T/m"; touch "$T/m/x"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "no fallocate" "$NOFALLOC"

echo "create_host_reserve"
fresh; echo $((60*1048576)) > "$T/df_kb"; run "${CREATE[@]}"
check "rc 3" '[[ $RC -eq 3 ]]'
check "no fallocate" "$NOFALLOC"

echo "create_needs_root"
fresh; echo 1000 > "$T/uid"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "stderr names sudo" '[[ "$ERR" == *sudo* ]]'

echo "mount_imports"
fresh; record; run mount
check "rc 0" '[[ $RC -eq 0 ]]'
check "import" 'has "zpool import -d $T $P"'

echo "create_arc_max_override"
fresh; run "${CREATE[@]}" --arc-max 4G
check "arc param 4G" 'grep -qx 4294967296 "$T/arc_param"'

echo "create_missing_record_for_existing_pool"
fresh; : > "$T/pool"; run "${CREATE[@]}"
check "rc 0" '[[ $RC -eq 0 ]]'
check "no pool create" '! calls | grep -qE "^(fallocate|zpool create)"'
check "compression set" 'calls | grep -q "^zfs set compression"'
check "arc conf" 'grep -qx "options zfs zfs_arc_max=8589934592" "$T/modprobe.conf"'
check "record written" 'grep -qx "POOL=$P" "$T/etc/scratch-$P.conf" && grep -qx "FILE=$T/p.img" "$T/etc/scratch-$P.conf" && grep -qx "MOUNT=$T/m" "$T/etc/scratch-$P.conf"'

echo "create_no_record_refuses_mismatched_mount"
fresh; : > "$T/pool"; echo /somewhere/else > "$T/zmount"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "no chown or compression" '! calls | grep -qE "^(chown|zfs set)"'
check "no record, no arc conf" '[[ ! -e "$T/etc/scratch-$P.conf" && ! -e "$T/modprobe.conf" ]]'

echo "create_no_record_refuses_foreign_vdev"
fresh; : > "$T/pool"; echo /other/pool.img > "$T/vdev"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "no chown or compression" '! calls | grep -qE "^(chown|zfs set)"'
check "no record" '[[ ! -e "$T/etc/scratch-$P.conf" ]]'

echo "create_refuses_record_without_imported_pool"
fresh; record; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "points at mount" '[[ "$ERR" == *"zfs_scratch.sh mount"* ]]'
check "no second pool" '! calls | grep -qE "^(fallocate|zpool create)"'

echo "grow_refuses_foreign_vdev"
fresh; record; : > "$T/pool"; echo /other/pool.img > "$T/vdev"; run grow +10G
check "rc 1" '[[ $RC -eq 1 ]]'
check "no fallocate or online" '! calls | grep -qE "^(fallocate|zpool online)"'

echo "grow_accepts_vdev_listed_through_a_symlink"
fresh; record; : > "$T/pool"; rm -f "$T/lnk"; ln -s "$T" "$T/lnk"; echo "$T/lnk/p.img" > "$T/vdev"
run grow +10G
check "rc 0" '[[ $RC -eq 0 ]]'
check "extends the file" 'calls | grep -q "^fallocate "'
rm -f "$T/lnk"

echo "bad_pool_name"
fresh; run "${CREATE[@]}" --pool ../evil
check "rc 2" '[[ $RC -eq 2 ]]'
check "nothing run" '! calls | grep -qE "^(fallocate|zpool create|modprobe)"'

echo "grow_rejects_binary_suffix_numfmt_refuses"
fresh; record; : > "$T/pool"; run grow +10Gi
check "rc 2" '[[ $RC -eq 2 ]]'

echo "help_exits_0"
fresh; run --help; r1=$RC; o1=$OUT; run -h
check "rc 0 and usage" '[[ $r1 -eq 0 && $RC -eq 0 && "$o1" == *Usage* ]]'

echo "create_refuses_missing_parent_dir"
fresh; run create --file "$T/nodir/p.img" --size 40G --mount "$T/m"
check "rc 1" '[[ $RC -eq 1 ]]'
check "no fallocate" "$NOFALLOC"

echo "mount_mounts_imported_unmounted"
fresh; record; : > "$T/pool"; echo no > "$T/mounted"; run mount
check "rc 0" '[[ $RC -eq 0 ]]'
check "zfs mount" 'has "zfs mount $P"'
check "no import" '! calls | grep -q "^zpool import"'

echo "mount_noop"
fresh; record; : > "$T/pool"; run mount
check "rc 0" '[[ $RC -eq 0 ]]'
check "no import/mount" '! calls | grep -qE "^(zpool import|zfs mount)"'

echo "grow_extends_and_onlines"
fresh; record; : > "$T/pool"; run grow +10G
exp=("fallocate -l 53687091200 $T/p.img" "zpool online -e $P $T/p.img")
got=$(calls | grep -E '^(fallocate|zpool online)')
check "rc 0" '[[ $RC -eq 0 ]]'
check "order" '[[ "$got" == "$(printf "%s\n" "${exp[@]}")" ]]'

echo "grow_host_reserve"
fresh; record; : > "$T/pool"; echo 1000 > "$T/uid"; echo $((55*1048576)) > "$T/df_kb"
run --dry-run grow +10G
check "rc 3" '[[ $RC -eq 3 ]]'
check "no fallocate" "$NOFALLOC"

echo "grow_bad_size"
fresh; record; : > "$T/pool"; run grow 10G
check "rc 2" '[[ $RC -eq 2 ]]'

echo "status_reports"
fresh; record; : > "$T/pool"; echo 1000 > "$T/uid"; run status
check "rc 0" '[[ $RC -eq 0 ]]'
check "size and free" '[[ "$OUT" == *"size"*"40G"* && "$OUT" == *"free"*"30G"* ]]'
check "compressratio" '[[ "$OUT" == *compressratio*2.31x* ]]'
check "file and host free" '[[ "$OUT" == *"$T/p.img"* && "$OUT" == *"host free"*"500G"* ]]'

echo "create_refuses_relative_file"
fresh; pushd "$T/w" >/dev/null; run create --file rel.img --size 40G --mount "$T/m"; popd >/dev/null
check "rc 2" '[[ $RC -eq 2 ]]'
check "says absolute" '[[ "$ERR" == *absolute* ]]'
check "nothing run, no file" '! calls | grep -qE "^(modprobe|fallocate|zpool create)" && [[ ! -e "$T/w/rel.img" ]]'

echo "dry_run_refuses_relative_file"
fresh; pushd "$T/w" >/dev/null; run --dry-run create --file rel.img --size 40G --mount "$T/m"; popd >/dev/null
check "rc 2" '[[ $RC -eq 2 ]]'

echo "create_refuses_relative_mount"
fresh; pushd "$T/w" >/dev/null; run create --file "$T/p.img" --size 40G --mount scratch; popd >/dev/null
check "rc 2" '[[ $RC -eq 2 ]]'
check "nothing run" '! calls | grep -qE "^(modprobe|fallocate|zpool create)"'

echo "create_removes_its_file_when_zpool_create_fails"
fresh; : > "$T/create_fail"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "file removed" '[[ ! -e "$T/p.img" ]]'
check "says removed" '[[ "$ERR" == *removed* ]]'
check "no chown, compression or record" '! calls | grep -qE "^(chown|zfs set)" && [[ ! -e "$T/etc/scratch-$P.conf" ]]'

echo "create_removes_its_file_when_fallocate_fails"
fresh; : > "$T/falloc_fail"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "file removed" '[[ ! -e "$T/p.img" ]]'
check "no zpool create" '! calls | grep -q "^zpool create"'

echo "create_keeps_file_if_a_pool_exists_after_failed_create"
fresh; : > "$T/create_fail"; : > "$T/create_makes_pool"; run "${CREATE[@]}"
check "rc 1" '[[ $RC -eq 1 ]]'
check "file kept" '[[ -e "$T/p.img" ]]'

echo "create_owner_gets_the_mount"
fresh; export SUDO_USER=alice; run "${CREATE[@]}" --owner bob; unset SUDO_USER
check "rc 0" '[[ $RC -eq 0 ]]'
check "chown bob" 'has "chown bob: $T/m" && ! calls | grep -q "^chown alice"'

echo "create_unknown_owner"
fresh; run "${CREATE[@]}" --owner nosuch
check "rc 2" '[[ $RC -eq 2 ]]'
check "nothing run" '! calls | grep -qE "^(modprobe|fallocate|zpool create|chown)"'

echo "owner_only_for_create"
fresh; record; : > "$T/pool"; run grow +10G --owner bob
check "rc 2" '[[ $RC -eq 2 ]]'

echo
if [[ $fails -eq 0 ]]; then echo "all passed"; else echo "$fails FAILED"; exit 1; fi
