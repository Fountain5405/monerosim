#!/usr/bin/env bash
# zfs_scratch.sh - create, mount, grow and report a file-backed ZFS scratch
# pool for Monerosim. Root-only (run with sudo) except `status` and --dry-run.
# Never destroys a pool or deletes a file it did not create in the same run.
#
# Usage:
#   zfs_scratch.sh [--dry-run] create --file PATH --size SIZE --mount DIR \
#                    [--owner USER] [--pool NAME] [--arc-max SIZE]
#   zfs_scratch.sh [--dry-run] mount [--pool NAME]
#   zfs_scratch.sh [--dry-run] grow +SIZE [--pool NAME]   (+SIZE comes first)
#   zfs_scratch.sh status [--pool NAME]
#   e.g. sudo scripts/zfs_scratch.sh create --file /srv/monerosim-scratch.img \
#            --size 400G --mount /srv/scratch --owner simuser
# PATH and DIR are absolute. Sizes are binary (G = GiB, numfmt --from=iec).
# --owner is the account that runs the sims (default: the sudo caller).
# --pool defaults to monerosim-scratch; --arc-max defaults to 8G.
#
# --dry-run (anywhere on the line) runs every read-only probe and check, prints
# each mutating command as "DRY-RUN: <command>", and needs no root.
#
# Exit codes:
#   0  done, or already in the requested state
#   1  refusal or error
#   2  usage error
#   3  the host filesystem would be left with under 50 GiB free (also checked
#      in --dry-run)
#
# Record file: ${ZFS_SCRATCH_ETC:-/etc/monerosim}/scratch-<pool>.conf, three
# lines POOL=, FILE=, MOUNT=; written by create, read by mount, grow, status.
# Overrides (honoured only when run without sudo, which resets the env):
#   ZFS_SCRATCH_ETC, ZFS_SCRATCH_MODPROBE_CONF (/etc/modprobe.d/zfs.conf),
#   ZFS_SCRATCH_ARC_PARAM (/sys/module/zfs/parameters/zfs_arc_max).
set -euo pipefail

ETC=${ZFS_SCRATCH_ETC:-/etc/monerosim}
MODPROBE_CONF=${ZFS_SCRATCH_MODPROBE_CONF:-/etc/modprobe.d/zfs.conf}
ARC_PARAM=${ZFS_SCRATCH_ARC_PARAM:-/sys/module/zfs/parameters/zfs_arc_max}
RESERVE=$((50 * 1073741824))
DRY=0 POOL=monerosim-scratch FILE="" SIZE="" MOUNT="" ARC_MAX=8G OWNER=""

die(){ echo "zfs_scratch.sh: $*" >&2; exit 1; }
usage(){ echo "zfs_scratch.sh: $*" >&2; sed -n '3,13p' "$0" >&2; exit 2; }
run(){ if (( DRY )); then echo "DRY-RUN: $*"; else "$@"; fi; }
bytes(){ numfmt --from=iec "$1" 2>/dev/null || usage "bad size: $1"; }
need_root(){ (( DRY )) || [[ $(id -u) -eq 0 ]] || die "must run as root: use sudo"; }
need_tools(){ command -v zpool >/dev/null && command -v zfs >/dev/null || die "zpool/zfs not found: install zfsutils-linux"; }
pool_exists(){ zpool list -H -o name "$POOL" >/dev/null 2>&1; }
# is_vdev FILE: rc 0 when FILE (canonical) is a vdev of $POOL.
is_vdev(){
  # zpool prints a vdev by the path it was created with, so resolve both sides.
  local real out p; real=$(readlink -f "$1"); out=$(zpool list -vHP -o name "$POOL" 2>/dev/null) || return 1
  while IFS= read -r p; do
    p=${p#"${p%%[![:space:]]*}"}; p=${p%%$'\t'*}   # vdev lines carry every column
    [[ $p == /* && "$(readlink -f "$p")" == "$real" ]] && return 0
  done <<<"$out"
  return 1
}
# drop_new_file REASON: create made $FILE moments ago and then failed; remove
# it so a rerun is not refused, unless a pool came into being after all.
drop_new_file(){
  pool_exists && die "$1, but pool $POOL exists; left $FILE in place"
  rm -f -- "$FILE"; die "$1; removed $FILE, which this run had just created"
}
avail_bytes(){ echo $(( $(df --output=avail -k "$1" | tail -n 1) * 1024 )); }
# reserve_check <dir> <added-bytes>: exit 3 if the host fs would drop under 50 GiB
reserve_check(){
  local a; a=$(avail_bytes "$1")
  (( a - $2 >= RESERVE )) || { echo "zfs_scratch.sh: host filesystem would be left with $(numfmt --to=iec $((a - $2))) free (< 50G reserve)" >&2; exit 3; }
}
load_record(){
  local r="$ETC/scratch-$POOL.conf"
  [[ -r $r ]] || die "no record $r: run 'sudo scripts/zfs_scratch.sh create ...' first"
  FILE=$(sed -n 's/^FILE=//p' "$r"); MOUNT=$(sed -n 's/^MOUNT=//p' "$r")
  [[ -n $FILE ]] || die "record $r has no FILE="
}

if [[ ${1:-} == -h || ${1:-} == --help ]]; then sed -n '3,16p' "$0"; exit 0; fi
ARGS=()
for a in "$@"; do [[ $a == --dry-run ]] && DRY=1 || ARGS+=("$a"); done
set -- ${ARGS[@]+"${ARGS[@]}"}
[[ $# -ge 1 ]] || usage "missing command"
CMD=$1; shift
GROW=""
if [[ $CMD == grow && $# -ge 1 && $1 != --* ]]; then GROW=$1; shift; fi
while [[ $# -gt 0 ]]; do
  case $1 in
    --pool) [[ $# -ge 2 ]] || usage "--pool needs a value"; POOL=$2; shift 2 ;;
    --file|--size|--mount|--arc-max|--owner)
      [[ $CMD == create ]] || usage "$1 only applies to create"
      [[ $# -ge 2 ]] || usage "$1 needs a value"
      case $1 in --file) FILE=$2;; --size) SIZE=$2;; --mount) MOUNT=$2;; --arc-max) ARC_MAX=$2;;
                 --owner) OWNER=$2;; esac
      shift 2 ;;
    *) usage "unknown argument: $1" ;;
  esac
done

[[ $POOL =~ ^[A-Za-z][A-Za-z0-9_.:-]*$ ]] || usage "bad pool name: $POOL"

cmd_create() {
  [[ -n $FILE && -n $SIZE && -n $MOUNT ]] || usage "create needs --file, --size and --mount"
  [[ $FILE == /* && $MOUNT == /* ]] || usage "--file and --mount must be absolute paths"
  local size arc; size=$(bytes "$SIZE"); arc=$(bytes "$ARC_MAX")
  OWNER=${OWNER:-${SUDO_USER:-$(id -un)}}
  id -u "$OWNER" >/dev/null 2>&1 || usage "no such user: $OWNER"
  need_root; need_tools
  run modprobe zfs
  if pool_exists; then
    [[ -e $ETC/scratch-$POOL.conf ]] && { echo "pool $POOL already exists; nothing to do"; return 0; }
    [[ $(zfs get -H -o value mountpoint "$POOL") == "$(readlink -m "$MOUNT")" ]] \
      || die "pool $POOL is not mounted at $MOUNT; refusing to adopt it"
    is_vdev "$FILE" || die "$FILE is not a vdev of pool $POOL; refusing to adopt it"
    echo "pool $POOL exists but has no record; writing it"
  else
    [[ ! -e $ETC/scratch-$POOL.conf ]] \
      || die "record $ETC/scratch-$POOL.conf exists but pool $POOL is not imported: run 'sudo scripts/zfs_scratch.sh mount --pool $POOL'"
    [[ ! -e $FILE ]] || die "backing file $FILE already exists; refusing to reuse it"
    if [[ -d $MOUNT ]] && [[ -n $(ls -A "$MOUNT") ]]; then die "mount dir $MOUNT is not empty"; fi
    [[ -d $(dirname "$FILE") ]] || die "directory $(dirname "$FILE") does not exist"
    reserve_check "$(dirname "$FILE")" "$size"
    run fallocate -l "$size" "$FILE" || drop_new_file "fallocate failed"
    # ashift=9: a compressed record occupies whole sectors, so 4K sectors would
    # cap a 16K record at 4x (logs measured 3.9x); 512-byte sectors give 8.8x.
    run zpool create -o ashift=9 -O recordsize=16K -O atime=off -m "$MOUNT" "$POOL" "$FILE" \
      || drop_new_file "zpool create failed"
  fi
  run zfs set compression=zstd "$POOL" 2>/dev/null || run zfs set compression=lz4 "$POOL"
  if (( DRY )); then
    echo "DRY-RUN: set zfs_arc_max=$arc in $MODPROBE_CONF and $ARC_PARAM"
  else
    { grep -v '^options zfs zfs_arc_max=' "$MODPROBE_CONF" 2>/dev/null || true
      echo "options zfs zfs_arc_max=$arc"; } > "$MODPROBE_CONF.new"
    mv "$MODPROBE_CONF.new" "$MODPROBE_CONF"
    echo "$arc" > "$ARC_PARAM" || echo "warning: could not set live ARC cap" >&2
  fi
  run chown "$OWNER": "$MOUNT"
  if (( DRY )); then echo "DRY-RUN: write $ETC/scratch-$POOL.conf"
  else
    mkdir -p "$ETC"
    printf 'POOL=%s\nFILE=%s\nMOUNT=%s\n' "$POOL" "$FILE" "$MOUNT" > "$ETC/scratch-$POOL.conf"
    chmod 644 "$ETC/scratch-$POOL.conf"
  fi
  echo "scratch pool $POOL ready at $MOUNT. Add to your shell profile:"
  echo "export MONEROSIM_SCRATCH=$MOUNT"
}

cmd_mount() {
  load_record; need_root; need_tools
  if pool_exists; then
    if [[ $(zfs get -H -o value mounted "$POOL") == no ]]; then run zfs mount "$POOL"
    else echo "pool $POOL already imported and mounted"; fi
  else
    run zpool import -d "$(dirname "$FILE")" "$POOL"
  fi
}

cmd_grow() {
  [[ $GROW =~ ^\+[0-9]+(\.[0-9]+)?[KMGTP]?$ ]] || usage "grow needs +SIZE, e.g. +10G"
  local add cur; add=$(bytes "${GROW#+}")
  load_record; need_root
  cur=$(stat -c %s "$FILE") || die "cannot stat $FILE"
  reserve_check "$(dirname "$FILE")" "$add"
  need_tools
  pool_exists || die "pool $POOL is not imported: run 'sudo scripts/zfs_scratch.sh mount'"
  is_vdev "$FILE" || die "$FILE is not a vdev of pool $POOL; refusing to grow it"
  run fallocate -l $((cur + add)) "$FILE"
  run zpool online -e "$POOL" "$FILE"
  if (( DRY )); then :; else echo "pool size now $(numfmt --to=iec "$(zpool list -Hp -o size "$POOL")")"; fi
}

cmd_status() {
  need_tools
  pool_exists || die "pool $POOL is not imported"
  local sz fr; read -r sz fr < <(zpool list -Hp -o size,free "$POOL")
  echo "pool:  $POOL"
  echo "size:  $(numfmt --to=iec "$sz")"
  echo "free:  $(numfmt --to=iec "$fr")"
  zfs get -H -o property,value compression,compressratio,recordsize "$POOL"
  local d=/
  if [[ -r $ETC/scratch-$POOL.conf ]]; then
    load_record; echo "backing file: $FILE"; d=$(dirname "$FILE")
  else echo "backing file: (no record)"; fi
  echo "host free: $(numfmt --to=iec "$(avail_bytes "$d")")"
}

case $CMD in
  create) cmd_create ;; mount) cmd_mount ;; grow) cmd_grow ;; status) cmd_status ;;
  *) usage "unknown command: $CMD" ;;
esac
