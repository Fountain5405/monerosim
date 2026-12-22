#!/bin/bash
#
# scratch_lib.sh - run_sim.sh --zfs-scratch: mount check, run placement, link.
#
# Sourced by run_sim.sh right after run_dir_lib.sh. Uses SCRIPT_DIR, ARCHIVE_BASE,
# DATA_BASE and the SCRATCH_* globals declared there; tested by
# scripts/test_scratch_pool.sh. Everything is a no-op without --zfs-scratch.

# Guard against double-sourcing.
if [[ -n "${MONEROSIM_SCRATCH_LIB_SOURCED:-}" ]]; then
    return 0 2>/dev/null || exit 0
fi
MONEROSIM_SCRATCH_LIB_SOURCED=1

scratch_is_tty() { [[ -t 0 ]]; }

# scratch_check_flags: exit 1 on a flag combination that makes no sense.
scratch_check_flags() {
    if [[ -n "$SCRATCH_REQUEST" && -n "$RAMDISK_REQUEST" ]]; then
        echo "Error: --zfs-scratch and --ramdisk are mutually exclusive" >&2
        exit 1
    fi
    if [[ -z "$SCRATCH_REQUEST" && ( -n "$SCRATCH_MIN_FREE" || "$SCRATCH_IGNORE_SPACE" == true ) ]]; then
        echo "Error: --zfs-scratch-min-free and --zfs-scratch-ignore-space need --zfs-scratch" >&2
        exit 1
    fi
    if [[ -n "$SCRATCH_MIN_FREE" ]] && ! numfmt --from=iec "$SCRATCH_MIN_FREE" >/dev/null 2>&1; then
        echo "Error: --zfs-scratch-min-free: cannot read size '$SCRATCH_MIN_FREE'" >&2
        exit 1
    fi
}

# scratch_fs_ok MOUNT: rc 0 when MOUNT is ZFS with compression on.
scratch_fs_ok() {
    local ds comp
    [[ "$(stat -f -c %T "$1" 2>/dev/null || true)" == zfs ]] || return 1
    ds=$(zfs list -H -o name "$1" 2>/dev/null || true)
    [[ -n "$ds" ]] || return 1
    # An unmounted dir on a ZFS host sits on the parent dataset: require the
    # dataset to be mounted exactly here.
    [[ "$(zfs get -H -o value mountpoint "$ds" 2>/dev/null || true)" == "$(readlink -f "$1")" ]] || return 1
    comp=$(zfs get -H -o value compression "$ds" 2>/dev/null || true)
    [[ -n "$comp" && "$comp" != off ]]
}

# scratch_record_pool MOUNT: print the pool whose record names MOUNT, if any.
scratch_record_pool() {
    local f
    for f in "${ZFS_SCRATCH_ETC:-/etc/monerosim}"/scratch-*.conf; do
        [[ -r "$f" ]] || continue
        if [[ "$(readlink -m "$(sed -n 's/^MOUNT=//p' "$f")")" == "$(readlink -m "$1")" ]]; then
            sed -n 's/^POOL=//p' "$f"
            return 0
        fi
    done
}

# resolve_scratch: verify the pool is mounted BEFORE anything is created,
# then point the archive base and the per-run /tmp namespace at it.
resolve_scratch() {
    local mnt="$SCRATCH_REQUEST" pool ans ds helper="$SCRIPT_DIR/scripts/zfs_scratch.sh"
    [[ "$mnt" == env ]] && mnt="${MONEROSIM_SCRATCH:-}"
    if [[ -z "$mnt" ]]; then
        echo "Error: --zfs-scratch needs a mountpoint: pass --zfs-scratch MOUNTPOINT or set MONEROSIM_SCRATCH" >&2
        exit 1
    fi
    if ! scratch_fs_ok "$mnt"; then
        pool=$(scratch_record_pool "$mnt")
        if [[ -n "$pool" ]]; then
            echo "Scratch pool '$pool' is not mounted at $mnt. Run:" >&2
            echo "  sudo $helper mount --pool $pool" >&2
            if scratch_is_tty; then
                read -r -p "Run it now? (yes/no) " ans || ans=no
                [[ "$ans" == yes ]] && sudo "$helper" mount --pool "$pool"
            fi
        else
            echo "No scratch pool at $mnt. Create one:" >&2
            echo "  sudo $helper create --file <backing file> --size <size> --mount $mnt --owner $(id -un)" >&2
        fi
        scratch_fs_ok "$mnt" || exit 1
    fi
    SCRATCH_MOUNT=$(readlink -f "$mnt")
    ds=$(zfs list -H -o name "$mnt" 2>/dev/null || true)
    SCRATCH_POOL="${ds%%/*}"
    if [[ -z "$ARCHIVE_BASE" ]]; then
        SCRATCH_LINK_BASE="${MONEROSIM_ARCHIVE_BASE:-$SCRIPT_DIR/archived_runs}"
        ARCHIVE_BASE="$SCRATCH_MOUNT/archived_runs"
    fi
    RUN_TMP_ROOT="$SCRATCH_MOUNT/tmp"
    mkdir -p "$RUN_TMP_ROOT"
}

# scratch_place_data: after ARCHIVE_BASE is canonical. Keeps Shadow's writes on
# the pool when --archive-dir points elsewhere.
scratch_place_data() {
    if [[ -n "$SCRATCH_LINK_BASE" ]]; then
        mkdir -p "$SCRATCH_LINK_BASE"
        SCRATCH_LINK_BASE=$(readlink -f "$SCRATCH_LINK_BASE")
        [[ "$SCRATCH_LINK_BASE" != "$(readlink -f "$ARCHIVE_BASE")" ]] || SCRATCH_LINK_BASE=""
    fi
    if [[ -z "$DATA_BASE" && "$(stat -c %d "$ARCHIVE_BASE")" != "$(stat -c %d "$SCRATCH_MOUNT")" ]]; then
        log_warn "Archive base $ARCHIVE_BASE is off the scratch pool: archiving copies and the logs re-inflate there"
        DATA_BASE="$SCRATCH_MOUNT/runs"
        mkdir -p "$DATA_BASE"
        DATA_BASE=$(readlink -f "$DATA_BASE")
    fi
}

# scratch_link_run RUN_DIR RUN_ID: link <link base>/<id> -> RUN_DIR; rc 1 if taken.
scratch_link_run() {
    [[ -n "$SCRATCH_LINK_BASE" ]] || return 0
    ln -sT "$1" "$SCRATCH_LINK_BASE/$2" 2>/dev/null
}

# scratch_unlink_run RUN_ID: drop the link made by scratch_link_run (never a real dir).
scratch_unlink_run() {
    [[ -n "${SCRATCH_LINK_BASE:-}" && -L "$SCRATCH_LINK_BASE/$1" ]] && rm -f "$SCRATCH_LINK_BASE/$1"
    return 0
}

# scratch_grow_gb SHORT_KB POOL_KB: whole GiB to grow by = shortfall + 10% of pool.
scratch_grow_gb() { echo $(( ($1 + $2 / 10 + 1048575) / 1048576 )); }

# scratch_check_space ESTIMATED_KB EFFECTIVE_FREE_KB FREE_KB SOURCE: preflight
# verdict on the pool (logs counted at 1/8). EFFECTIVE_FREE_KB is free space
# after other live runs' reservations; FREE_KB is the raw df free, which the
# live grow tick compares against. Refuses with the grow command, no prompt.
scratch_check_space() {
    SCRATCH_EST_KB=$1; SCRATCH_FREE_AT_START_KB=$3
    local pool_b pool_kb
    pool_b=$(zpool list -Hp -o size "$SCRATCH_POOL" 2>/dev/null) || pool_b=0
    [[ $pool_b =~ ^[0-9]+$ ]] || pool_b=0
    pool_kb=$((pool_b / 1024)); SCRATCH_POOL_AT_START_KB=$pool_kb
    log_info "Scratch pool $SCRATCH_POOL at $SCRATCH_MOUNT: logs counted at 1/8 of raw size, rates $4"
    if (( $1 <= $2 )); then
        log_ok "Disk space on the pool: $(format_kb "$2") free (estimated need: $(format_kb "$1"))"
        return 0
    fi
    local short=$(($1 - $2)) gb
    gb=$(scratch_grow_gb "$short" "$pool_kb")
    local cmd="sudo $SCRIPT_DIR/scripts/zfs_scratch.sh grow +${gb}G --pool $SCRATCH_POOL"
    if [[ "$SCRATCH_IGNORE_SPACE" == true ]]; then
        log_warn "Not enough space on the pool (short $(format_kb "$short")); continuing (--zfs-scratch-ignore-space). To grow: $cmd"
        return 0
    fi
    log_warn "Not enough space on the pool: estimated $(format_kb "$1"), available $(format_kb "$2"), short $(format_kb "$short")"
    echo "  Grow the pool, then launch again:"
    echo "    $cmd"
    local stale
    stale=$(bash "$SCRIPT_DIR/scripts/sweep_stale_runs.sh" "$RUN_TMP_ROOT" 2>/dev/null | grep -E "^(stale|unarch|kept) " || true)
    [[ -z "$stale" ]] || { echo "  Reclaimable run dirs (scripts/sweep_stale_runs.sh $RUN_TMP_ROOT):"; echo "$stale" | sed 's/^/    /'; }
    exit 1
}

# ---- live watch: free space, rolling fill rate, grow ladder ----
SCRATCH_SAMPLES=(); SCRATCH_LAST_ATTEMPT=0; SCRATCH_GIVE_UP=false
SCRATCH_STATUS_LINE=""; SCRATCH_BANNER=""; SCRATCH_PROMPTED=false
SCRATCH_PRINTED_BANNER=""; SCRATCH_PRINTED_AT=0

scratch_log() { printf '[scratch %s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$ARCHIVE_DIR/monerosim.log"; }

# scratch_try_grow G: dry-run, then sudo -n, then sudo on a terminal, else a
# banner and a marker file for the owner. Never configures sudo.
scratch_try_grow() {
    local cmd=("$SCRIPT_DIR/scripts/zfs_scratch.sh" grow "+${1}G" --pool "$SCRATCH_POOL") rc=0 err
    SCRATCH_PROMPTED=false
    err=$("${cmd[0]}" --dry-run "${cmd[@]:1}" 2>&1 >/dev/null) || rc=$?
    if (( rc == 3 )); then
        SCRATCH_GIVE_UP=true
        SCRATCH_BANNER="Scratch pool low and the host disk is the limit: growing by ${1}G would leave under 50 GiB free on the host. Free host space."
        scratch_log "$SCRATCH_BANNER"; return 0
    fi
    if (( rc != 0 )); then   # the script refuses; sudo would not change that
        SCRATCH_BANNER="Scratch pool low; grow would fail: ${err##*$'\n'}"
        scratch_log "$SCRATCH_BANNER"; return 0
    fi
    scratch_log "pool low; trying: sudo -n ${cmd[*]}"
    rc=0; err=$(sudo -n "${cmd[@]}" 2>&1 >/dev/null) || rc=$?
    if (( rc == 0 )); then scratch_log "grew the pool by ${1}G"; return 0; fi
    if scratch_is_tty; then
        scratch_log "sudo -n failed (rc=$rc): ${err##*$'\n'}; prompting: sudo ${cmd[*]}"
        SCRATCH_PROMPTED=true
        if sudo "${cmd[@]}"; then scratch_log "grew the pool by ${1}G"; return 0; fi
    fi
    SCRATCH_BANNER="Scratch pool low. Run: sudo ${cmd[*]}"
    echo "$SCRATCH_BANNER" > "$RUN_DIR/SCRATCH_GROW_NEEDED"
    scratch_log "sudo -n failed (rc=$rc): ${err##*$'\n'}; no terminal"
    scratch_log "$SCRATCH_BANNER"
}

# scratch_watch_tick NOW_EPOCH: sample free space, set SCRATCH_STATUS_LINE and
# SCRATCH_BANNER, grow when below the threshold. Keeps state: call it in the
# caller's shell, never inside $(...).
scratch_watch_tick() {
    local now=$1 free pool_b pool_kb thr s oldest span g remaining
    local -a kept=()
    free=$(df -Pk "$SCRATCH_MOUNT" 2>/dev/null | awk 'NR==2{print $4}') || free=""
    if ! [[ $free =~ ^[0-9]+$ ]]; then
        SCRATCH_STATUS_LINE="Scratch:    free space reading unavailable"; return 0
    fi
    pool_b=$(zpool list -Hp -o size "$SCRATCH_POOL" 2>/dev/null) || pool_b=0
    [[ $pool_b =~ ^[0-9]+$ ]] || pool_b=0
    pool_kb=$((pool_b / 1024))
    if [[ -n "$SCRATCH_MIN_FREE" ]]; then thr=$(( $(numfmt --from=iec "$SCRATCH_MIN_FREE") / 1024 ))
    else thr=$(( pool_kb / 10 > 20971520 ? pool_kb / 10 : 20971520 )); fi
    SCRATCH_THRESHOLD_KB=$thr
    for s in ${SCRATCH_SAMPLES[@]+"${SCRATCH_SAMPLES[@]}"}; do
        (( ${s%%:*} >= now - 1800 )) && kept+=("$s")
    done
    kept+=("$now:$free"); SCRATCH_SAMPLES=("${kept[@]}")
    oldest=${kept[0]}; span=$((now - ${oldest%%:*})); SCRATCH_RATE_KB=0
    (( span >= 60 && ${oldest##*:} > free )) && SCRATCH_RATE_KB=$(( (${oldest##*:} - free) * 3600 / span ))
    SCRATCH_STATUS_LINE="Scratch:    $(format_kb "$free") free of $(format_kb "$pool_kb") on $SCRATCH_POOL"
    if (( SCRATCH_RATE_KB > 0 )); then
        SCRATCH_STATUS_LINE+=", filling $(format_kb "$SCRATCH_RATE_KB")/h, ~$(awk -v f="$free" -v r="$SCRATCH_RATE_KB" 'BEGIN{printf "%.1f", f/r}') h headroom"
    else SCRATCH_STATUS_LINE+=", not filling"; fi
    if (( free >= thr )); then
        SCRATCH_BANNER=""; SCRATCH_GIVE_UP=false
        if [[ -e "$RUN_DIR/SCRATCH_GROW_NEEDED" ]]; then
            rm -f "$RUN_DIR/SCRATCH_GROW_NEEDED"; scratch_log "space recovered: $(format_kb "$free") free"
        fi
    elif [[ $SCRATCH_GIVE_UP == false ]] && (( now - SCRATCH_LAST_ATTEMPT >= 600 )); then
        SCRATCH_LAST_ATTEMPT=$now
        if (( pool_kb > 0 && ${SCRATCH_POOL_AT_START_KB:-0} > 0 )); then   # growth is not consumption
            remaining=$(( SCRATCH_EST_KB - (SCRATCH_FREE_AT_START_KB + pool_kb - SCRATCH_POOL_AT_START_KB - free) ))
        else remaining=$(( SCRATCH_EST_KB - (SCRATCH_FREE_AT_START_KB - free) )); fi
        (( remaining >= 0 )) || remaining=0
        g=$(( (remaining - free + 1048575) / 1048576 )); s=$(( (pool_kb / 10 + 1048575) / 1048576 ))
        (( g < s )) && g=$s; (( g < 1 )) && g=1
        scratch_try_grow "$g"
    fi
}

# scratch_print_banner NOW: print the banner when it changed, or again after
# 1800 s; print nothing when it is clear.
scratch_print_banner() {
    if [[ -z "$SCRATCH_BANNER" ]]; then SCRATCH_PRINTED_BANNER=""; return 0; fi
    if [[ "$SCRATCH_BANNER" != "$SCRATCH_PRINTED_BANNER" ]] || (( $1 - SCRATCH_PRINTED_AT >= 1800 )); then
        echo "$SCRATCH_BANNER"; SCRATCH_PRINTED_BANNER=$SCRATCH_BANNER; SCRATCH_PRINTED_AT=$1
    fi
}

# start_scratch_watch PID: --no-monitor runs. Backgrounded, so stdin is not a
# terminal and the interactive sudo step never runs.
start_scratch_watch() {
    while kill -0 "$1" 2>/dev/null; do
        scratch_watch_tick "$(date +%s)"
        scratch_print_banner "$(date +%s)"
        sleep "$MONITOR_INTERVAL"
    done
}
