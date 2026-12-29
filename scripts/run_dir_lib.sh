#!/bin/bash
#
# run_dir_lib.sh - resolve, classify and allocate monerosim run directories.
#
# Bash twin of scripts/run_dirs.py (keep them in sync). Sourced by run_sim.sh,
# scripts/check_sim.sh, start_here.sh and scripts/prune_archives.sh.
#
# A run lives for its whole life in <archive base>/<run_id>/ where
# run_id = YYYYmmdd_HHMMSS_<name>[_N]. Resolution order (resolve_run_dir):
#   1. explicit argument   2. $MONEROSIM_RUN_DIR   3. newest under the base.
# State (run_dir_state): live (.owner_pid, the run's run_sim.sh, OR
# .shadow_pid, the run's Shadow, names a process that exists AND, when a
# start-time token is present, still has that start time),
# failed (.failed_before_launch present: the build, generation or a binary
# check failed before Shadow started; nothing ran, the dir can be deleted),
# complete (summary.txt present and .shadow_pid gone: run_sim.sh removes it
# once the run is archived), incomplete (none of these).
# Both pid files hold "<pid> <starttime>". A run whose run_sim.sh died while
# its Shadow runs on is live; `./run_sim.sh --finish <run_dir>` archives it.

# Guard against double-sourcing.
if [[ -n "${MONEROSIM_RUN_DIR_LIB_SOURCED:-}" ]]; then
    return 0 2>/dev/null || exit 0
fi
MONEROSIM_RUN_DIR_LIB_SOURCED=1

_run_dir_lib_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# run_dir_archive_base -> echo $MONEROSIM_ARCHIVE_BASE or <repo>/archived_runs
run_dir_archive_base() {
    echo "${MONEROSIM_ARCHIVE_BASE:-$_run_dir_lib_root/archived_runs}"
}

# proc_starttime_into VAR PID -> set VAR to field 22 of /proc/PID/stat (process
# start time in clock ticks since boot); empty if PID or its stat file doesn't
# exist. comm (field 2) is parenthesized and may itself contain ") ", so the
# safe parse is to split on the LAST ") " in the line, per proc(5); starttime
# is then the 20th field of what remains (fields 3..22 overall = 20 fields).
# It forks nothing: a command substitution resets its shell's traps, so a
# Ctrl-C kills it even while the caller holds INT (plan_and_launch_shadow).
proc_starttime_into() {
    local _var="$1" _stat="" _fields
    { IFS= read -r -d '' _stat < "/proc/$2/stat"; } 2>/dev/null || true   # 1 at end of file
    read -r -a _fields <<< "${_stat##*) }" || true
    printf -v "$_var" '%s' "${_fields[19]:-}"
}

# proc_starttime PID -> echo that start time; nothing if there is none.
proc_starttime() {
    local _start
    proc_starttime_into _start "$1"
    [[ -z "$_start" ]] || echo "$_start"
}

# write_owner_pid FILE -> write "<pid> <starttime>" for the calling shell
# ($$) into FILE. Shared by allocate_run_dir and run_sim.sh's /tmp
# namespace writer so both breadcrumbs use the same pid-reuse-proof form.
write_owner_pid() {
    echo "$$ $(proc_starttime "$$")" > "$1"
}

# write_pid_file FILE PID -> write "<pid> <starttime>" for PID into FILE
# (run_sim.sh: .shadow_pid). A PID that is already gone gets start time 0,
# which no process has, so the file reads as dead instead of matching a
# later process that reuses the pid.
write_pid_file() {
    local start
    proc_starttime_into start "$2"
    echo "$2 ${start:-0}" > "$1"
}

# pid_file_is_live FILE -> 0 iff FILE names a process that exists.
# /proc rather than `kill -0` so another user's run counts as live. A second
# token (process start time, field 22 of /proc/<pid>/stat) guards against
# pid reuse: when present, the pid must ALSO still have that exact start
# time. Legacy single-token files fall back to existence-only.
pid_file_is_live() {
    local line pid start
    line=$(cat "$1" 2>/dev/null) || return 1
    # First two tokens of the whole file, as run_dirs.py splits it.
    read -r pid start _ <<< "${line//$'\n'/ }"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    [[ -d "/proc/$pid" ]] || return 1
    [[ -n "$start" ]] || return 0
    # Malformed start token: fall back to existence-only (parity with run_dirs.py).
    [[ "$start" =~ ^[0-9]+$ ]] || return 0
    [[ "$(proc_starttime "$pid")" == "$start" ]]
}

# run_dir_owner_is_live DIR -> 0 iff DIR's run_sim.sh (.owner_pid) is alive.
run_dir_owner_is_live() { pid_file_is_live "$1/.owner_pid"; }

# run_dir_shadow_pid DIR -> echo the pid of DIR's Shadow (.shadow_pid) if it
# is alive; rc 1 and nothing otherwise. The one way to find a run's Shadow.
run_dir_shadow_pid() {
    local pid
    pid_file_is_live "$1/.shadow_pid" || return 1
    read -r pid _ < "$1/.shadow_pid"
    echo "$pid"
}

# run_dir_signal_shadow DIR SIGNAL -> send SIGNAL to DIR's Shadow; rc 1 if it
# has none alive. Shadow runs in its own session (setsid), so neither a
# process-group signal nor `pgrep -s <run_sim.sh's session>` reaches it.
run_dir_signal_shadow() {
    local pid
    pid=$(run_dir_shadow_pid "$1") || return 1
    kill -s "$2" "$pid"
}

# run_dir_is_live DIR -> 0 iff DIR's run_sim.sh OR its Shadow is alive.
run_dir_is_live() {
    pid_file_is_live "$1/.owner_pid" || pid_file_is_live "$1/.shadow_pid"
}

# run_dir_state DIR -> echo live | failed | complete | incomplete
run_dir_state() {
    if run_dir_is_live "$1"; then
        echo live
    elif [[ -f "$1/.failed_before_launch" ]]; then
        echo failed
    elif [[ -f "$1/summary.txt" && ! -e "$1/.shadow_pid" ]]; then
        echo complete
    else
        echo incomplete
    fi
}

# newest_run_dir [BASE] -> echo the lexically greatest YYYYmmdd_HHMMSS_* dir; rc 1 if none
# Filters to directories BEFORE sorting/picking the max (parity with run_dirs.py,
# which does the same p.is_dir() filter before sorting names) -- a same-named
# regular file must not shadow a real, older run directory.
newest_run_dir() {
    local base="${1:-$(run_dir_archive_base)}" d name
    [[ -d "$base" ]] || return 1
    name=$(
        for d in "$base"/*/; do
            [[ -d "$d" ]] || continue
            basename "$d"
        done | grep -E '^[0-9]{8}_[0-9]{6}_' | LC_ALL=C sort | tail -1
    )
    [[ -n "$name" ]] || return 1
    echo "$base/$name"
}

# resolve_run_dir [DIR] -> echo the run dir; "run: DIR (STATE)" on stderr; rc 2 if none
resolve_run_dir() {
    local dir
    if [[ -n "${1:-}" ]]; then
        dir="$1"
        [[ -d "$dir" ]] || { echo "run dir not a directory: $dir" >&2; return 2; }
    elif [[ -n "${MONEROSIM_RUN_DIR:-}" ]]; then
        dir="$MONEROSIM_RUN_DIR"
        [[ -d "$dir" ]] || { echo "MONEROSIM_RUN_DIR is not a directory: $dir" >&2; return 2; }
    else
        dir=$(newest_run_dir) || {
            echo "no run directory: none given, MONEROSIM_RUN_DIR unset, nothing under $(run_dir_archive_base)" >&2
            return 2
        }
    fi
    dir=$(readlink -f "$dir")
    echo "run: $dir ($(run_dir_state "$dir"))" >&2
    echo "$dir"
}

# allocate_run_dir BASE NAME -> mkdir BASE/<ts>_NAME atomically (suffix _2.._99
# on collision), write .owner_pid = "$$ <starttime>" (the sourcing shell),
# echo the run id.
# rc 1 after 99 collisions. MONEROSIM_RUN_TS overrides the timestamp (tests).
# A failed mkdir counts as a collision only if the target now exists; any other
# mkdir failure (unwritable BASE, disk full, ...) is reported and returns 1
# immediately rather than being misreported as 99 collisions.
allocate_run_dir() {
    local base="$1" name="$2" ts candidate n=1
    [[ -n "$base" ]] || { echo "allocate_run_dir: empty BASE" >&2; return 1; }
    ts="${MONEROSIM_RUN_TS:-$(date '+%Y%m%d_%H%M%S')}"
    mkdir -p "$base" || { echo "allocate_run_dir: cannot create $base" >&2; return 1; }
    candidate="${ts}_${name}"
    until mkdir "$base/$candidate" 2>/dev/null; do
        if [[ ! -e "$base/$candidate" ]]; then
            echo "allocate_run_dir: mkdir failed for $base/$candidate" >&2
            return 1
        fi
        n=$((n + 1))
        if (( n > 99 )); then
            echo "allocate_run_dir: 99 collisions for $base/${ts}_${name}" >&2
            return 1
        fi
        candidate="${ts}_${name}_${n}"
    done
    write_owner_pid "$base/$candidate/.owner_pid"
    echo "$candidate"
}
