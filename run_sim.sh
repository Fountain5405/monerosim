#!/bin/bash
#
# run_sim.sh - Run a MoneroSim simulation end-to-end and archive results.
#
# Run ./run_sim.sh --help for the full option list (the usage() function
# below is the source of truth; do not duplicate it in this header).

set -euo pipefail

# ============================================================
# Constants
# ============================================================
SIM_EPOCH=946684800  # 2000-01-01 00:00:00 UTC (Shadow epoch)
MONITOR_INTERVAL=30  # seconds between progress refreshes
MEMORY_SAMPLE_INTERVAL=30

# Colors + shared logging vocabulary (log_step/log_ok/log_warn/log_err/log_info)
source "$(dirname "${BASH_SOURCE[0]}")/scripts/log_lib.sh"

# shellcheck source=scripts/run_dir_lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/scripts/run_dir_lib.sh"
# shellcheck source=scripts/scratch_lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/scripts/scratch_lib.sh"
# shellcheck source=scripts/cargo_lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/scripts/cargo_lib.sh"

# Script location
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CALLER_DIR="$PWD"         # relative --config / --finish paths are the caller's
cd "$SCRIPT_DIR"

# Activate the virtual environment if not already active
if [[ -z "${VIRTUAL_ENV:-}" ]] && [[ -f "venv/bin/activate" ]]; then
    source venv/bin/activate
fi

# ============================================================
# CLI Parsing
# ============================================================
CONFIG=""
FINISH_DIR=""             # --finish: run dir whose Shadow to wait for, then archive
RUN_NAME=""
DATA_BASE=""              # --data-dir: base under which <run_id>/shadow.data is placed (scratch volume)
RUN_DIR=""                # == ARCHIVE_DIR; the run's only home for its whole life
ARCHIVE_BASE=""
RUN_DIR_FILE=""            # --run-dir-file: write this run's directory there once allocated
REACHABLE=""              # "" = use config default; else fraction in [0,1] passed to monerosim --reachable
TURNOVER_SESSION=""          # "" = no turnover; else mean ONLINE session (e.g. 1h) -> monerosim --turnover-session
TURNOVER_DOWNTIME=""         # mean OFFLINE gap (e.g. 1h) -> monerosim --turnover-downtime
TURNOVER_MAX_SESSION=""      # optional hard session ceiling (e.g. 6h) -> monerosim --turnover-max-session
CLOCK_MODE="bootfast"        # bootfast (default) | allfast -> monerosim --bootfast / --allfast; "" (--no-bootfast) = Shadow default clock charge
CLOCK_EXPLICIT=false         # true once a clock flag was given: then a Shadow without bootfast is an error, not a fallback
KSM_OPTIN=false              # --ksm: re-exec through scripts/ksm_exec.py (prctl PR_SET_MEMORY_MERGE)
SHOW_MONITOR=true
RUN_ANALYZE=false
DO_BUILD=true
BLOCKCHAIN_ARCHIVE_PCT=""
DATA_DIR=""               # set in build_and_generate(): $RUN_DIR/shadow.data (Shadow creates it)
DAEMON_STDOUT_REQUEST=""  # "" = use the config, else keep|discard
RAMDISK_REQUEST=""        # "" = off, "auto" = size from estimate, else explicit (e.g. "8G")
RAMDISK_PATH=""           # set by create_ramdisk()
RAMDISK_CREATED=false     # true from create_ramdisk() until Shadow is launched: an abort deletes it
DISK_ESTIMATE_MB=""       # set by check_disk_space()
PREFLIGHT_ONLY=false      # if true, exit after preflight without touching shadow.data or /tmp
NO_ARCHIVE=false          # if true, skip the post-sim archive step (shadow.data, daemon logs,
                          # blockchain snapshots, summary report). Still cleans the run's
                          # daemon data dirs unless --no-clean is also set.
ALLOW_SHARED_PATHS=false  # if true, proceed even when a pinned shared/daemon dir is already in use
NO_CLEAN=false            # if true, skip the daemon-data-dir cleanup so the user can dig
                          # through raw blockchain DBs / config files / etc. by hand.
SCRATCH_REQUEST=""        # --zfs-scratch: "" = off, "env" = $MONEROSIM_SCRATCH, else a mountpoint
SCRATCH_MOUNT=""          # resolved pool mountpoint (scripts/scratch_lib.sh)
SCRATCH_POOL=""
SCRATCH_LINK_BASE=""      # where archived_runs/<id> links to the run on the pool
RUN_TMP_ROOT="/tmp"       # parent of monerosim-<run_id>/; on the pool under --zfs-scratch
SCRATCH_MIN_FREE=""       # --zfs-scratch-min-free
SCRATCH_IGNORE_SPACE=false

usage() {
    cat <<'EOF'
Usage: ./run_sim.sh --config <path.yaml> [options]

Run a MoneroSim simulation end-to-end and archive all results.

Options:
  --config <path>        Monerosim config file (required). A relative path is
                         taken from the directory you call run_sim.sh in, else
                         from the checkout.
  --finish <run_dir>     Take over a run whose run_sim.sh is gone (Ctrl-C in
                         the monitor, a dropped SSH session, SIGTERM) while its
                         Shadow ran on: wait for that Shadow to exit, then do
                         the normal end of a run (archive, summary, exit
                         status) with the options the run was started with.
                         Also tries again after a failed archive.
                         Needs no --config. Refuses while the run's run_sim.sh
                         is alive, and for a run that is already archived or
                         never started Shadow.
  --name <name>          Run name (default: derived from config filename)
  --reachable <frac>     Fraction of non-seed nodes reachable, [0.0-1.0]. 1.0 =
                         all reachable (default). Lower = mainnet-like NAT
                         majority (the rest get --hide-my-port). Seeds + miners
                         always reachable. Overrides general.reachable_fraction.
  --turnover-session <dur>  Enable peer turnover: mean ONLINE session (e.g. 1h).
                         Relays + users cycle offline/online; supernodes,
                         miners and seeds stay always-on. Overrides general.turnover.
  --turnover-downtime <dur> Mean OFFLINE gap for turnover (e.g. 1h). Average uptime =
                         session/(session+downtime).
  --turnover-max-session <dur>  Optional hard ceiling on a single turnover session.
  --no-bootfast          Shadow's default clock charge for every process (the
                         behaviour before bootfast became the default). Each
                         monerod / wallet-rpc start then spends ~16 wall-s in
                         monero's start-up clock-calibration loop.
  --bootfast             The default: fast process starts, nothing else changed.
                         Each clock read in a row after the 10,000th costs 1 us
                         of simulated time instead of 10 ns; any other syscall
                         restarts the count (normal code never gets past a few
                         hundred). Ends the calibration loop in ~0.2 s. Needs
                         shadowformonero >= v0.2.5: an older Shadow falls back
                         to the default clock with a warning, unless --bootfast
                         was given explicitly (then it is an error).
                         Explained in docs/explain_clock_mods.md.
  --allfast              Every clock read in every process costs 1 us of simulated
                         time instead of 10 ns, for the whole run. Starts as fast
                         as --bootfast; normal code runs slightly slower in
                         simulated time (~0.1 ms per block hop). Not with --bootfast.
                         The clock mode of a run is recorded in its
                         source_state.txt and run_env.sh.
  --ksm                  Opt this run's processes into kernel same-page merging
                         (KSM). Each monerod's 256 MB RandomX light cache is
                         byte-identical across nodes; KSM deduplicates it and
                         cuts RAM ~10x (measured 30 GB vs 305 GB at 1k nodes).
                         No wall-time cost. Unprivileged; merging only happens
                         if the kernel has it enabled (checked in preflight —
                         needs root once per boot, see docs/PERFORMANCE_AND_SCALE.md).
  --archive-dir <dir>    Archive location (default: $MONEROSIM_ARCHIVE_BASE or archived_runs)
  --run-dir-file <path>  Write this run's directory (<archive>/<run_id>) to <path> as
                         soon as it is allocated, so a wrapper can tell its own run
                         from concurrent ones (scripts/smoke_test.sh uses it).
  --data-dir <base>      Put this run's Shadow data at <base>/<run_id>/shadow.data
                         instead of archived_runs/<run_id>/shadow.data (e.g. a
                         scratch volume); it is moved into the run dir at the end.
  --daemon-stdout MODE   keep or discard the daemons' console output (overrides general.daemon_stdout; default discard: the log file has every line, stderr is kept)
  --ramdisk [SIZE]       Keep the daemons' data dirs in RAM (faster LMDB I/O): in
                         a private folder /dev/shm/monerosim_ramdisk_<pid>.<x>,
                         which overrides general.daemon_data_dir. Needs no sudo.
                         Refuses to start if the run will not fit; SIZE (e.g. 8G)
                         replaces the disk estimate in that check. It is not a
                         limit: the run can use more. Deleted once the run is
                         archived. If run_sim.sh stops first (Ctrl-C, TERM) or
                         archiving fails, it stays until ./run_sim.sh --finish
                         <run_dir> has archived the run; with --no-clean, until
                         you delete it. A reboot loses it.
  --zfs-scratch [MOUNTPOINT]   Run on a file-backed ZFS scratch pool
                         (scripts/zfs_scratch.sh); MOUNTPOINT defaults to
                         $MONEROSIM_SCRATCH. Exits 1 if the pool is not
                         mounted. Not with --ramdisk.
  --zfs-scratch-min-free SIZE   Keep SIZE free on the pool (e.g. 50G).
  --zfs-scratch-ignore-space    Proceed even if the pool looks too small.
  --no-monitor           Skip live progress display
  --analyze              Run post-simulation analysis (off by default)
  --no-build             Skip cargo build (use existing binary)
  --archive-blockchain N   Archive N% of blockchains (default: 1 per type)
  --preflight-only       Run only Phase 1 (config inspection, disk estimate)
                         and exit. Creates no run directory, touches nothing in /tmp, does not
                         spawn shadow. Safe to run alongside an in-flight
                         simulation.
  --no-archive           Skip the post-simulation archive step. shadow.data/,
                         daemon bitmonero.log files, blockchain snapshots,
                         and summary.txt are NOT preserved (<run_dir>/shadow.data is deleted at the end). The run's daemon
                         data dirs are still cleaned (unless --no-clean is
                         also set). Pre-run artifacts (input_config.yaml,
                         shadow_agents.yaml, build.log, monerosim.log,
                         shadow_run.log) are still kept under archive_runs/.
  --allow-shared-paths   Proceed even if the config pins general.shared_dir /
                         general.daemon_data_dir to a path that already holds
                         another run's state. Pinned paths opt out of the
                         per-run /tmp isolation: runs sharing one will wipe,
                         archive and delete each other's registry, wallets
                         and daemon dirs. Default: warn if pinned, refuse if
                         pinned AND in use.
  --no-clean             Skip the daemon-data-dir cleanup. The raw daemon
                         data directories (blockchain LMDB, monerod config,
                         and — with --no-archive also — bitmonero.log and
                         peerlist_dump.jsonl files)
                         remain under the run's /tmp/monerosim-<runid>/ dir
                         (on the pool under --zfs-scratch) for you to inspect
                         by hand (marked with .keep so later launches'
                         stale-run sweep leaves it alone).
                         Can occupy tens of GB; rm -rf it when you're done.

Concurrency: every run lives in its own archived_runs/<run_id>/ (shadow.data,
shadow_output, logs) and its own /tmp/monerosim-<run_id>/ daemon namespace
(on the pool under --zfs-scratch), so any number of runs can be launched
concurrently FROM THIS CHECKOUT. Preflight lists the other live runs and
reserves their projected disk growth.
  --help                 Show help

Examples:
  ./run_sim.sh --config test_configs/quickstart.yaml
  ./run_sim.sh --config test_configs/quickstart.yaml --name scaling_1000 --analyze
  ./run_sim.sh --config test_configs/quickstart.yaml --archive-blockchain 50
  ./run_sim.sh --config large.yaml --data-dir /scratch/shadow_data
  ./run_sim.sh --config test_configs/quickstart.yaml --no-bootfast
EOF
    exit 0
}

ORIG_ARGS=("$@")

# Every option that takes a value checks it has one ("<option> needs a
# value", exit 2) instead of dying on bash's "$2: unbound variable". The
# check is spelled out in each branch: scripts/test_scratch_pool.sh evals
# this loop on its own.
# --config / --finish: a relative path is the caller's, since we already
# cd'ed to the checkout. One that only exists relative to the checkout keeps
# working (the documented `--config test_configs/x.yaml` from anywhere).
while [[ $# -gt 0 ]]; do
    case $1 in
        --config)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            CONFIG="$2"
            [[ "$CONFIG" != /* && -e "${CALLER_DIR:-$PWD}/$CONFIG" ]] && CONFIG="${CALLER_DIR:-$PWD}/$CONFIG"
            shift 2
            ;;
        --finish)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            FINISH_DIR="$2"
            [[ "$FINISH_DIR" != /* && -e "${CALLER_DIR:-$PWD}/$FINISH_DIR" ]] && FINISH_DIR="${CALLER_DIR:-$PWD}/$FINISH_DIR"
            shift 2
            ;;
        --name)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            RUN_NAME="$2"
            shift 2
            ;;
        --reachable)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            REACHABLE="$2"
            shift 2
            ;;
        --turnover-session)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            TURNOVER_SESSION="$2"
            shift 2
            ;;
        --turnover-downtime)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            TURNOVER_DOWNTIME="$2"
            shift 2
            ;;
        --turnover-max-session)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            TURNOVER_MAX_SESSION="$2"
            shift 2
            ;;
        --bootfast|--allfast|--no-bootfast)
            _clock="${1#--}"; [[ "$_clock" == "no-bootfast" ]] && _clock=""
            if [[ "$CLOCK_EXPLICIT" == true && "$CLOCK_MODE" != "$_clock" ]]; then
                echo "Error: --bootfast, --allfast and --no-bootfast are mutually exclusive" >&2
                exit 1
            fi
            CLOCK_MODE="$_clock"
            CLOCK_EXPLICIT=true
            shift
            ;;
        --ksm)
            KSM_OPTIN=true
            shift
            ;;
        --archive-dir)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            ARCHIVE_BASE="$2"
            shift 2
            ;;
        --run-dir-file)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            RUN_DIR_FILE="$2"
            shift 2
            ;;
        --no-monitor)
            SHOW_MONITOR=false
            shift
            ;;
        --analyze)
            RUN_ANALYZE=true
            shift
            ;;
        --no-build)
            DO_BUILD=false
            shift
            ;;
        --preflight-only)
            PREFLIGHT_ONLY=true
            shift
            ;;
        --no-archive)
            NO_ARCHIVE=true
            shift
            ;;
        --no-clean)
            NO_CLEAN=true
            shift
            ;;
        --allow-shared-paths)
            ALLOW_SHARED_PATHS=true
            shift
            ;;
        --archive-blockchain)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            [[ "$2" =~ ^(100|[0-9]{1,2}(\.[0-9]+)?)$ ]] \
                || { echo "Error: $1 takes a percentage from 0 to 100, without a % sign, not '$2'" >&2; exit 2; }
            BLOCKCHAIN_ARCHIVE_PCT="$2"
            shift 2
            ;;
        --data-dir)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            DATA_BASE="$2"
            shift 2
            ;;
        --ramdisk)
            # Optional value: if next arg is a size (digits + optional G/M/K)
            # consume it; otherwise auto-size.
            if [[ -n "${2:-}" && "$2" =~ ^[0-9]+[GMK]?$ ]]; then
                RAMDISK_REQUEST="$2"
                shift 2
            else
                RAMDISK_REQUEST="auto"
                shift
            fi
            ;;
        --daemon-stdout)
            if [[ "${2:-}" != "keep" && "${2:-}" != "discard" ]]; then
                echo "Error: --daemon-stdout takes keep or discard" >&2
                exit 1
            fi
            DAEMON_STDOUT_REQUEST="$2"
            shift 2
            ;;
        --zfs-scratch)
            if [[ -n "${2:-}" && "$2" != -* ]]; then SCRATCH_REQUEST="$2"; shift 2
            else SCRATCH_REQUEST="env"; shift; fi
            ;;
        --zfs-scratch-min-free)
            [[ $# -ge 2 ]] || { echo "Error: $1 needs a value" >&2; exit 2; }
            SCRATCH_MIN_FREE="$2"
            shift 2
            ;;
        --zfs-scratch-ignore-space)
            SCRATCH_IGNORE_SPACE=true
            shift
            ;;
        --help|-h)
            usage
            ;;
        *)
            echo -e "${YELLOW}Unknown option: $1${NC}"
            echo "Run './run_sim.sh --help' for usage."
            exit 1
            ;;
    esac
done

if [[ -z "$CONFIG" && -z "$FINISH_DIR" ]]; then
    echo -e "${YELLOW}Error: --config is required${NC}"
    echo "Run './run_sim.sh --help' for usage."
    exit 1
fi

# --ksm: re-exec through scripts/ksm_exec.py, which sets
# prctl(PR_SET_MEMORY_MERGE, 1) before exec'ing us back. The property survives
# exec and fork, so this bash, Shadow, and every process Shadow starts become
# eligible for same-page merging. Unprivileged — actual merging still requires
# root to have enabled KSM on the machine (preflight reports that).
# MONEROSIM_KSM_ACTIVE=1 (exported just before the exec) stops the second
# pass from re-exec'ing again.
if [[ "$KSM_OPTIN" == true && "${MONEROSIM_KSM_ACTIVE:-0}" != "1" ]]; then
    ksm_wrapper="$SCRIPT_DIR/scripts/ksm_exec.py"
    if [[ ! -f "$ksm_wrapper" ]]; then
        echo -e "${YELLOW}Error: --ksm needs $ksm_wrapper${NC}" >&2
        exit 1
    fi
    export MONEROSIM_KSM_ACTIVE=1
    exec python3 "$ksm_wrapper" "$0" "${ORIG_ARGS[@]}"
fi

scratch_check_flags
[[ -n "$SCRATCH_REQUEST" ]] && resolve_scratch   # mount check before anything is created

# Defaults
[[ -z "$ARCHIVE_BASE" ]] && ARCHIVE_BASE="${MONEROSIM_ARCHIVE_BASE:-$SCRIPT_DIR/archived_runs}"
# Canonicalise now (not just when the run directory is created): every
# downstream consumer (MONEROSIM_RUN_DIR, the run_env.sh breadcrumb, Shadow's
# -d argv) is then built from an already-absolute, symlink-resolved base, so
# check_sim.sh's scoped `pgrep -f "shadow -d $SHADOW_DATA_DIR "` actually
# matches the running process's argv instead of a raw/relative variant of
# the same path. --preflight-only creating these (empty) base directories is
# acceptable; check_disk_space already did so.
mkdir -p "$ARCHIVE_BASE"
ARCHIVE_BASE=$(readlink -f "$ARCHIVE_BASE")
if [[ -n "$DATA_BASE" ]]; then
    mkdir -p "$DATA_BASE"
    DATA_BASE=$(readlink -f "$DATA_BASE")
fi
[[ -n "$SCRATCH_MOUNT" ]] && scratch_place_data
if [[ -z "$RUN_NAME" ]]; then
    # Derive from config filename: test_configs/20260305.yaml -> 20260305
    RUN_NAME=$(basename "$CONFIG" .yaml)
fi
# Sanitise: RUN_NAME feeds the /tmp namespace name, the pgrep -f pattern
# (check_sim.sh) and a sed -i replacement (the run_env.sh breadcrumb
# rewrite) -- characters special to any of those (|, &, \, /, ...) would
# corrupt or break them.
_sanitized_run_name="${RUN_NAME//[^A-Za-z0-9._-]/_}"
if [[ "$_sanitized_run_name" != "$RUN_NAME" ]]; then
    log_warn "Run name sanitised: '$RUN_NAME' -> '$_sanitized_run_name'"
    RUN_NAME="$_sanitized_run_name"
fi

SHADOW_BIN="$HOME/.monerosim/bin/shadow"
MONEROSIM_BIN="$SCRIPT_DIR/target/release/monerosim"
SHADOW_OUTPUT=""          # set in build_and_generate(): $RUN_DIR/shadow_output
# Per-run /tmp namespace. Resolved in build_and_generate(): everything mutable
# that historically lived at the GLOBAL /tmp/monero-<agent>/ and
# /tmp/monerosim_shared/ goes under one per-run dir (/tmp/monerosim-<runid>/)
# so concurrent monerosim instances on one box can't collide — shared LMDB
# data dirs cause mdb_txn_begin=EAGAIN → monerod error-path crashes (see
# docs/20260717_wallet_crash_root_cause.md §3). Values below are the legacy
# fallbacks, only used if generation is skipped.
SHARED_DIR="/tmp/monerosim_shared"
DAEMON_DATA_BASE="/tmp"
RUN_TMP_DIR=""

# ============================================================
# Utility functions
# ============================================================
# log_step/log_ok/log_warn/log_err/log_info now come from scripts/log_lib.sh

# Convert duration strings like "2.5h", "90m", "6h30m", or raw seconds to seconds
# mirrored at scripts/scaling_test.sh:parse_duration_to_seconds — keep in sync
parse_duration_to_seconds() {
    local dur="$1"
    local total=0

    # Handle pure integer (seconds)
    if [[ "$dur" =~ ^[0-9]+$ ]]; then
        echo "$dur"
        return
    fi

    # Handle decimal hours like "2.5h"
    if [[ "$dur" =~ ^([0-9]+\.?[0-9]*)h$ ]]; then
        total=$(python3 -c "print(int(float('${BASH_REMATCH[1]}') * 3600))")
        echo "$total"
        return
    fi

    # Handle compound like "6h30m"
    if [[ "$dur" =~ ([0-9]+)h ]]; then
        total=$((total + ${BASH_REMATCH[1]} * 3600))
    fi
    if [[ "$dur" =~ ([0-9]+)m ]]; then
        total=$((total + ${BASH_REMATCH[1]} * 60))
    fi
    if [[ "$dur" =~ ([0-9]+)s$ ]]; then
        total=$((total + ${BASH_REMATCH[1]}))
    fi

    echo "$total"
}

# Format seconds as human-readable "Xh Ym"
format_duration() {
    local secs=$1
    local hours=$((secs / 3600))
    local mins=$(( (secs % 3600) / 60 ))
    if [[ $hours -gt 0 ]]; then
        printf "%dh %dm" "$hours" "$mins"
    else
        printf "%dm %ds" "$mins" $((secs % 60))
    fi
}

# Format bytes as human-readable
format_bytes() {
    local bytes=$1
    if [[ $bytes -ge 1073741824 ]]; then
        python3 -c "print(f'{$bytes / 1073741824:.1f} GB')"
    elif [[ $bytes -ge 1048576 ]]; then
        python3 -c "print(f'{$bytes / 1048576:.1f} MB')"
    elif [[ $bytes -ge 1024 ]]; then
        echo "$((bytes / 1024)) KB"
    else
        echo "${bytes} B"
    fi
}

# Format KB as human-readable
format_kb() {
    local kb=$1
    if [[ $kb -ge 1048576 ]]; then
        python3 -c "print(f'{$kb / 1048576:.1f} GB')"
    elif [[ $kb -ge 1024 ]]; then
        python3 -c "print(f'{$kb / 1024:.1f} MB')"
    else
        echo "${kb} KB"
    fi
}

# ============================================================
# Ramdisk (tmpfs) helpers
# ============================================================
# --ramdisk puts the daemons' data dirs in a private folder in /dev/shm, the
# RAM-backed (tmpfs) folder every Linux user can write to. A tmpfs of our own
# would need root to mount and unmount.
#
# It can hold the only copy of a run's data. The rule that keeps that safe:
# once Shadow has been launched, a ramdisk with data in it is deleted in one
# place, cleanup_tmp_monero, by the process that has just archived the run (or
# was told --no-archive). Nothing works out from pid files or markers that a
# run must have been archived: a file that is missing for another reason would
# then cost the results. This way it costs RAM.
RAMDISK_PARENT="/dev/shm"

# Delete a ramdisk folder. Only ever a real folder of ours with the name
# create_ramdisk gives: /dev/shm is shared by every user.
remove_ramdisk() {
    local path="$1"
    [[ "${path##*/}" == monerosim_ramdisk_* && -d "$path" && ! -L "$path" && -O "$path" ]] || return 0
    rm -rf -- "${path:?}" 2>/dev/null || true
}

# True if a ramdisk holds any file besides our record of its run. One that
# cannot be searched counts as holding data.
ramdisk_has_data() {
    local file
    file=$(find "$1" -type f ! -path "$1/.monerosim_run" -print -quit 2>/dev/null) || return 0
    [[ -n "$file" ]]
}

# Record which run a ramdisk belongs to, in a dotfile at its root (the archive
# and cleanup code only touch $DAEMON_DATA_BASE/monero-*), so that a later
# launch can say what to do with it. report_kept_ramdisk adds why it was kept.
# An absolute path, since a later launch may run from anywhere.
write_ramdisk_record() {
    [[ -n "${RAMDISK_PATH:-}" ]] || return 0
    echo "run_dir=$(realpath -m "$RUN_DIR")" 2>/dev/null > "$RAMDISK_PATH/.monerosim_run" \
        || log_warn "Could not write $RAMDISK_PATH/.monerosim_run; a later launch will not know which run owns this ramdisk"
}

# Look at the ramdisks prior runs left. An empty one is deleted. One that holds
# data stays, and a warning says what to do with it. One in use is skipped
# silently.
sweep_orphan_ramdisks() {
    local found=0 kept=0 d rec run_dir why mpid
    for d in "$RAMDISK_PARENT"/monerosim_ramdisk_*; do
        [[ -d "$d" && ! -L "$d" ]] || continue
        if [[ ! -O "$d" ]]; then
            log_info "Leaving ramdisk $d (owned by another user)"
            continue
        fi
        rec="$d/.monerosim_run"
        run_dir=""; why=""
        if [[ -f "$rec" ]]; then
            run_dir=$(sed -n 's/^run_dir=//p' "$rec" | head -n 1)
            why=$(sed -n 's/^kept=//p' "$rec" | tail -n 1)
        fi
        # In use: the run's run_sim.sh (or --finish) or its Shadow is alive,
        # or, before the record exists, the run_sim.sh whose pid is in the
        # name (monerosim_ramdisk_<pid>.<random>).
        if [[ -n "$run_dir" ]]; then
            pid_file_is_live "$run_dir/.owner_pid" && continue
            pid_file_is_live "$run_dir/.shadow_pid" && continue
        fi
        mpid=${d##*_}; mpid=${mpid%%.*}
        if [[ "$mpid" =~ ^[0-9]+$ && "$mpid" != "$$" ]] \
                && grep -qa 'run_sim\.sh' "/proc/$mpid/cmdline" 2>/dev/null; then
            continue
        fi
        if ! ramdisk_has_data "$d"; then
            log_info "Deleting empty ramdisk: $d"
            remove_ramdisk "$d"
            found=$((found + 1))
            continue
        fi
        if [[ -n "$run_dir" && -e "$run_dir/.shadow_pid" ]]; then
            log_warn "Leaving ramdisk $d: run $run_dir is not archived yet. Archive it (this also deletes the ramdisk): ./run_sim.sh --finish $run_dir"
        elif [[ -n "$(lsof +D "$d" 2>/dev/null | tail -n +2)" ]]; then
            continue    # a process has it open: no advice to delete it
        elif [[ -n "$why" ]]; then
            log_warn "Leaving ramdisk $d ($why). Delete it when you are done: rm -rf ${d:?}"
        else
            log_warn "Leaving ramdisk $d: cannot tell whether its run was archived. If you do not need its data: rm -rf ${d:?}"
        fi
        kept=$((kept + 1))
    done
    if [[ $found -gt 0 ]]; then
        log_info "Deleted $found empty ramdisk(s)."
    fi
    if [[ $kept -gt 0 ]]; then
        log_info "Left $kept ramdisk(s) in place (see the warnings above)."
    fi
}

# Convert a size argument (e.g. 8G, 4096M, 2048) to MB.
size_to_mb() {
    local s="$1"
    case "$s" in
        *G) echo $(( ${s%G} * 1024 )) ;;
        *M) echo "${s%M}" ;;
        *K) echo $(( ${s%K} / 1024 )) ;;
        *)  echo "$s" ;;  # assume already MB
    esac
}

# Create this run's folder in RAMDISK_PARENT. Sets RAMDISK_PATH and
# RAMDISK_CREATED. Exits if there is no RAM-backed folder or the run will not
# fit. Nothing caps the folder's size, so the check has to come first: a full
# /dev/shm also breaks Shadow, which keeps its own shared memory there.
create_ramdisk() {
    local request="$1"  # "auto" or explicit (8G, 4096M, etc.)
    local size_mb

    if [[ ! -w "$RAMDISK_PARENT" || "$(stat -f -c %T "$RAMDISK_PARENT" 2>/dev/null)" != tmpfs ]]; then
        log_err "--ramdisk needs $RAMDISK_PARENT to be a RAM-backed (tmpfs) folder you can write to. Here it is not."
        log_info "Run without --ramdisk."
        exit 1
    fi

    # The ramdisk holds the daemons' chains and logs until the run is
    # archived, which is what the preflight disk estimate counts.
    if [[ "$request" == "auto" ]]; then
        size_mb="$DISK_ESTIMATE_MB"
        log_info "Ramdisk need: $(format_kb $((size_mb * 1024))) (the disk estimate)"
    else
        size_mb=$(size_to_mb "$request")
        log_info "Ramdisk need: $(format_kb $((size_mb * 1024))) (--ramdisk $request)"
    fi

    # Leave a tenth of what is free: Shadow's shared memory goes there too.
    local shm_free_mb=$(( $(free_kb_at "$RAMDISK_PARENT") / 1024 ))
    log_info "Free in $RAMDISK_PARENT: $(format_kb $((shm_free_mb * 1024)))"
    if (( size_mb * 10 > shm_free_mb * 9 )); then
        log_err "This run does not fit in $RAMDISK_PARENT: it needs about $(format_kb $((size_mb * 1024))), and $(format_kb $((shm_free_mb * 1024))) is free (a tenth is kept free)."
        log_info "Run without --ramdisk, or, if you know it needs less, say so: --ramdisk 8G"
        log_info "In a container $RAMDISK_PARENT is small by default (docker run --shm-size=... sets it)."
        exit 1
    fi

    # RAM availability check: refuse if estimate > 70% of MemAvailable
    local mem_avail_kb
    mem_avail_kb=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
    local mem_avail_mb=$((mem_avail_kb / 1024))
    local mem_pct=$((size_mb * 100 / mem_avail_mb))
    log_info "Available RAM: $(format_kb "$mem_avail_kb") (ramdisk would use ${mem_pct}%)"

    if [[ "$mem_pct" -ge 70 ]]; then
        log_err "Refusing --ramdisk: ${size_mb} MB is over 70% of available RAM (${mem_avail_mb} MB)."
        log_info "Run without --ramdisk, or, if you know it needs less, say so: --ramdisk 8G"
        exit 1
    elif [[ "$mem_pct" -ge 50 ]]; then
        log_warn "Ramdisk would use ${mem_pct}% of available RAM. Sim may swap if other processes need memory."
    fi

    # mktemp: a new folder, readable only by us, or a failure. /dev/shm is
    # shared, so a name someone else made first must not be used.
    if ! RAMDISK_PATH=$(mktemp -d "$RAMDISK_PARENT/monerosim_ramdisk_$$.XXXXXX"); then
        RAMDISK_PATH=""
        log_err "Could not create a folder in $RAMDISK_PARENT."
        exit 1
    fi
    RAMDISK_CREATED=true
    log_ok "Ramdisk: $RAMDISK_PATH"
}

# Pre-shadow trap path: if we abort before shadow is launched, delete the ramdisk.
# After the launch it holds a run's data, and this is a no-op.
cleanup_ramdisk_pre_shadow() {
    if [[ "$RAMDISK_CREATED" == true && -n "$RAMDISK_PATH" ]]; then
        # The terminal may be gone; a failed message must not stop the delete.
        log_warn "Aborting before shadow launch — deleting ramdisk $RAMDISK_PATH" || true
        remove_ramdisk "$RAMDISK_PATH"
    fi
}

# Print the generator's "Warning: " and "Note: " lines and its WARN log lines.
# Its output goes to monerosim.log, where nobody would see that a config key is
# ignored.
show_generator_notices() {
    local line msg n=0
    local -A shown=()   # keys carry an "x": an empty subscript is an error
    local warn_line='^\[[^] ]+ WARN +[^]]*\] (.*)$'
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in
            "Warning: "*) msg="${line#Warning: }"; shown["x$msg"]=1; log_warn "$msg" ;;
            "Note: "*) log_info "$line" ;;
        esac
    done < "$1"
    # A second pass: a WARN line can come before its "Warning: " twin.
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ $warn_line ]] || continue
        msg="${BASH_REMATCH[1]}"
        [[ -z "${shown["x$msg"]:-}" ]] || continue
        n=$((n + 1))
        if (( n <= 10 )); then log_warn "$msg"; fi
    done < "$1"
    if (( n > 10 )); then log_warn "$((n - 10)) more warnings in $1 (grep WARN)"; fi
}

# INT/TERM/HUP handler: say what is still running, then EXIT (130 / 143 / 129).
# HUP is a closed terminal; under nohup it stays ignored. The handler must
# never return: a handler that returns resumes the script where the signal
# found it, and bash's `wait` returns >128 the moment a trapped signal
# arrives, so the code after `wait "$SHADOW_PID"` would run with Shadow alive.
# Cleanup belongs in the EXIT trap, which `exit` runs.
on_signal() {
    # "|| true": after a HUP the terminal is gone, and a failed echo must not
    # end the handler (set -e) before its own exit.
    if shadow_is_running; then
        {
            echo ""
            echo -e "${YELLOW}run_sim.sh stopped. Simulation still running (PID: $SHADOW_PID).${NC}"
            echo "Resume monitoring: tail -f $SHADOW_LOG"
            echo "Check status:      ./scripts/check_sim.sh $RUN_DIR"
            echo "Archive when done: ./run_sim.sh --finish $RUN_DIR"
            echo "                   (waits for Shadow to exit, then archives and prints the summary)"
            echo "Kill simulation:   kill $SHADOW_PID"
        } || true
    elif [[ -n "${SHADOW_PID:-}" && -f "${RUN_DIR:-}/.shadow_pid" ]]; then
        # Shadow has exited, and the run is not archived (see mark_run_over).
        {
            echo ""
            echo -e "${YELLOW}run_sim.sh stopped before the run was archived.${NC}"
            echo "Archive it:        ./run_sim.sh --finish $RUN_DIR"
        } || true
    else
        # Before the launch, or after the run's end: then only a ramdisk that
        # stays is worth a word.
        [[ -z "${SHADOW_PID:-}" ]] || report_kept_ramdisk || true
        exit "$1"
    fi
    if [[ -n "${RAMDISK_PATH:-}" ]]; then
        {
            echo "Ramdisk:           $RAMDISK_PATH stays until --finish has archived the run."
            echo "                   Later launches leave it alone. A reboot loses it."
        } || true
    fi
    exit "$1"
}

install_signal_traps() {
    trap 'on_signal 130' INT
    trap 'on_signal 143' TERM
    trap 'on_signal 129' HUP
}

# True while this run's Shadow exists: SHADOW_PID with the start time recorded
# at launch (SHADOW_START), so a reused pid is not mistaken for it.
shadow_is_running() {
    [[ -n "${SHADOW_PID:-}" && -d "/proc/$SHADOW_PID" ]] \
        && [[ "$(proc_starttime "$SHADOW_PID")" == "${SHADOW_START:-}" ]]
}

# Start a process that does nothing but exist for as long as the ramdisk does.
# It keeps this login session open: systemd-logind deletes a user's files in
# /dev/shm once their last session has ended (RemoveIPC, on by default), and a
# session lasts as long as any process started from it. When run_sim.sh was
# stopped and Shadow has exited, nothing else would be left to hold it while
# the ramdisk waits for --finish. It never deletes anything.
start_ramdisk_keeper() {
    # setsid: out of reach of Ctrl-C and a closing terminal, like Shadow.
    # The loop over /proc/self/fd closes every other file it inherits. The
    # CPU-plan lock of run_simulation is one, a lock of the caller (flock -n FILE
    # ./run_sim.sh ...) may be another: both would stay taken with the ramdisk.
    setsid bash -c 'cd /
        for fd in /proc/self/fd/*; do fd=${fd##*/}; (( fd < 3 )) || eval "exec $fd>&-"; done
        while [[ -d "$1" ]]; do sleep 5; done' monerosim_ramdisk_keeper "$RAMDISK_PATH" \
        </dev/null >/dev/null 2>&1 &
    disown
}

# Leave in the ramdisk why it is still there, for sweep_orphan_ramdisks.
note_ramdisk() {
    [[ -z "${RAMDISK_PATH:-}" ]] || echo "kept=$1" 2>/dev/null >> "$RAMDISK_PATH/.monerosim_run" || true
}

# The end of a run (also with --finish). cleanup_tmp_monero has deleted the
# ramdisk if the run was archived. One that is still there was kept on purpose
# or could not be archived, and may be the only copy. Says so; deletes nothing.
report_kept_ramdisk() {
    [[ -n "${RAMDISK_PATH:-}" && -d "$RAMDISK_PATH" ]] || return 0
    local why="run ${RUN_ID:-} is over, deleting this failed or was interrupted"
    local next="Copy out what you need, then delete it: rm -rf ${RAMDISK_PATH:?}"
    if [[ "${ARCHIVE_FAILED:-false}" == true ]]; then
        why="run ${RUN_ID:-} could not be archived"
        next="Fix what failed, then archive the run (this also deletes the ramdisk): ./run_sim.sh --finish $RUN_DIR"
    elif [[ "$NO_CLEAN" == true ]]; then
        why="run ${RUN_ID:-} was kept by --no-clean"
    fi
    note_ramdisk "$why"
    log_warn "The ramdisk $RAMDISK_PATH stays: $why."
    log_warn "  It holds RAM, and a reboot loses it. Later launches leave it alone."
    log_warn "  $next"
}

# Top-level orchestrator: create the ramdisk. build_and_generate hands its path
# to the generator as --daemon-data-dir, which overrides general.daemon_data_dir.
# Run after preflight_checks (it sets DISK_ESTIMATE_MB).
setup_ramdisk() {
    [[ -z "$RAMDISK_REQUEST" ]] && return  # not requested

    log_step "Setting up a ramdisk for the daemons' data"

    # Register pre-shadow trap BEFORE creating it so a signal in between
    # can't leave it behind. cleanup_ramdisk_pre_shadow checks
    # RAMDISK_CREATED, so it's a no-op until the folder exists.
    # EXIT only. On INT/TERM/HUP the handlers of install_signal_traps exit, which
    # runs this. As a signal handler it would return, and the script would
    # carry on: before launch onto the deleted folder, after launch
    # into archiving a simulation that is still running.
    trap 'cleanup_ramdisk_pre_shadow' EXIT

    create_ramdisk "$RAMDISK_REQUEST"
    log_ok "Daemon data dirs go to $RAMDISK_PATH (generator --daemon-data-dir)"
}

# --daemon-stdout: nothing to rewrite. build_and_generate passes the mode to the
# generator as --daemon-stdout, which overrides general.daemon_stdout.
setup_daemon_stdout() {
    [[ -z "$DAEMON_STDOUT_REQUEST" ]] && return  # not requested
    log_ok "daemon_stdout=$DAEMON_STDOUT_REQUEST (generator --daemon-stdout)"
}

# The daemon_stdout mode the generator will see: the --daemon-stdout flag when
# given (it overrides the config), else the config's value. Discarded daemon
# stdout means bitmonero.log is the only record, so warn when it rotates.
warn_log_rotation() {
    local rotation_warning
    DAEMON_STDOUT_EFFECTIVE=$DAEMON_STDOUT_REQUEST
    if [[ -z "$DAEMON_STDOUT_EFFECTIVE" ]]; then
        DAEMON_STDOUT_EFFECTIVE=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" general-key --config "$CONFIG" --key daemon_stdout --default discard 2>/dev/null) \
            || DAEMON_STDOUT_EFFECTIVE=discard
    fi
    if [[ "$DAEMON_STDOUT_EFFECTIVE" == discard ]]; then
        rotation_warning=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" check-log-rotation --config "$CONFIG" 2>/dev/null || true)
        [[ -n "$rotation_warning" ]] && log_warn "$rotation_warning"
    fi
    return 0
}

# The generator is built before the config is read: preflight's counts come from
# `monerosim --summary`, so a stale binary would describe a different program than
# the one that generates. build_and_generate runs cargo again for build.log (a
# no-op that replays the compiler warnings). A failed build keeps its full log
# in a temp file, since no run directory exists yet.
prebuild_generator() {
    [[ "$DO_BUILD" == true ]] || return 0
    use_setup_cargo "$SCRIPT_DIR/Cargo.toml"
    local log
    log=$(mktemp "${TMPDIR:-/tmp}/monerosim_build_XXXXXX.log") || {
        log_err "Cannot create a build log under ${TMPDIR:-/tmp}"; exit 1; }
    log_info "Building monerosim (cargo build --release)..."
    if cargo build --release > "$log" 2>&1; then
        rm -f "$log"
        log_ok "Build successful"
    else
        log_err "Build failed! Full log: $log"
        tail -20 "$log"
        exit 1
    fi
}

# Read the preflight counts from the generator (`--summary`, one line): sets
# CFG_TOTAL CFG_MINERS CFG_USERS CFG_RELAYS CFG_FALLBACK_SEEDS CFG_PARALLELISM and
# STOP_TIME_RAW. The generator is the only YAML parser for these, so preflight
# cannot disagree with what it will generate. Exits 1 on an invalid config.
load_config_summary() {
    prebuild_generator
    if [[ ! -x "$MONEROSIM_BIN" ]]; then
        log_err "monerosim binary not found at $MONEROSIM_BIN"
        log_info "Run without --no-build to compile first"
        exit 1
    fi
    local out line
    if ! out=$("$MONEROSIM_BIN" --config "$CONFIG" --summary 2>&1); then
        log_err "monerosim could not read $CONFIG:"
        printf '%s\n' "$out" >&2
        [[ "$out" == *"unexpected argument"* ]] && log_info "$MONEROSIM_BIN predates --summary; run without --no-build to rebuild it"
        exit 1
    fi
    line=$(tail -1 <<< "$out")
    read -r CFG_TOTAL CFG_MINERS CFG_USERS CFG_RELAYS CFG_FALLBACK_SEEDS CFG_PARALLELISM STOP_TIME_RAW <<< "$line"
    if [[ -z "$STOP_TIME_RAW" ]]; then
        log_err "Could not read the config summary from $MONEROSIM_BIN --summary: '$line'"
        exit 1
    fi
}

# The clock mode against the installed Shadow. bootfast needs the busy-loop
# clock charge (shadowformonero >= v0.2.5); an older Shadow rejects the
# generated config ("unknown field"), so settle it here (this also covers
# MONEROSIM_SKIP_SHADOW_CHECK=1). bootfast is the default: when it was only
# implied, an old Shadow means a warning and the default clock; when it was
# asked for, an error. Uses SHADOW_BIN, CLOCK_MODE, CLOCK_EXPLICIT; may clear
# CLOCK_MODE. Tested by scripts/test_clock_mode.sh.
check_clock_mode() {
    case "$CLOCK_MODE" in
        bootfast)
            # Not "--help | grep -q": grep leaves at the match, Shadow fails on
            # the closed pipe, and pipefail reads that as "lacks it" (seen in
            # 3 of 4 tries on a busy machine).
            local shadow_help
            shadow_help=$("$SHADOW_BIN" --help 2>&1) || true
            if [[ "$shadow_help" == *--unblocked-vdso-busy-threshold* ]]; then
                log_ok "Clock: --bootfast (1 us per clock read past the 10,000th in a row; the default)"
            elif [[ "$CLOCK_EXPLICIT" == true ]]; then
                log_err "--bootfast needs shadowformonero >= v0.2.5; the installed Shadow lacks it"
                log_info "Fix: ./setup.sh  (or: ./update.sh --shadow --rebuild), or use --allfast"
                exit 1
            else
                log_warn "bootfast (the default clock mode) needs shadowformonero >= v0.2.5; the installed Shadow lacks it"
                log_warn "Running with Shadow's default clock (~16 wall-s per process start). Fix: ./setup.sh  (or: ./update.sh --shadow --rebuild)"
                CLOCK_MODE=""
            fi
            ;;
        allfast)
            log_ok "Clock: --allfast (1 us per clock read)"
            ;;
        "")
            log_info "Clock: Shadow default (--no-bootfast)"
            ;;
    esac
}

# ============================================================
# Phase 1: Pre-flight Checks
# ============================================================
preflight_checks() {
    log_step "Phase 1: Pre-flight Checks"

    # Kernel gate. Shadow 3.3.0 calls pidfd_open(pid, PIDFD_NONBLOCK) in
    # main/utility/childpid_watcher.rs for every managed process it spawns, and
    # panics outright if it fails. PIDFD_NONBLOCK only exists from Linux 5.10;
    # on an older kernel the syscall returns EINVAL, the shadow-worker thread
    # panics while holding locks, and the run dies with SIGABRT (exit 134)
    # about 30s in, with 0 nodes online and no daemon logs -- a failure whose
    # message says nothing about kernels. Shadow documents 5.10 as its oldest
    # supported kernel (docs/supported_platforms.md). Fail with the real reason.
    MIN_KERNEL="5.10"
    kernel_release=$(uname -r)
    kernel_mm=$(printf '%s' "$kernel_release" | cut -d- -f1 | cut -d. -f1,2)
    if [[ "${MONEROSIM_SKIP_KERNEL_CHECK:-}" == "1" ]]; then
        log_warn "MONEROSIM_SKIP_KERNEL_CHECK=1 - skipping kernel check (kernel $kernel_release)"
    elif [[ "$(printf '%s\n%s\n' "$MIN_KERNEL" "$kernel_mm" | sort -V | head -n1)" != "$MIN_KERNEL" ]]; then
        log_err "Linux kernel $kernel_release is too old for Shadow (need >= $MIN_KERNEL)."
        log_err "Shadow uses pidfd_open(PIDFD_NONBLOCK), which requires Linux 5.10."
        log_err "Every run on this kernel aborts with SIGABRT (exit 134), 0 nodes online."
        log_err ""
        log_err "Ubuntu 20.04 (stock kernel is 5.4) - install the HWE kernel, then reboot:"
        log_err "  sudo apt-get install -y --install-recommends linux-generic-hwe-20.04"
        log_err "  (brings 5.15; the distro stays on focal)"
        log_err "  NOTE: if this host has ZFS pools, prefer a full release upgrade -"
        log_err "  focal's HWE kernel desyncs the zfs kmod from zfsutils (LP#1939210)."
        log_err ""
        log_err "To run anyway and see the abort: MONEROSIM_SKIP_KERNEL_CHECK=1"
        exit 1
    else
        log_ok "Kernel: $kernel_release (>= $MIN_KERNEL)"
    fi

    # Check shadow binary
    if [[ ! -x "$SHADOW_BIN" ]]; then
        log_err "Shadow binary not found at $SHADOW_BIN"
        log_info "Run ./setup.sh to install Shadow"
        exit 1
    fi
    log_ok "Shadow binary: $SHADOW_BIN"

    # Verify the installed shadowformonero matches this checkout's pinned
    # fork version (shadowformonero.pin — single source of truth, also read
    # by setup.sh and update.sh). We check the binary's own git-describe
    # ("v0.2.2-0-g<hash>") rather than the install stamp because the binary
    # can't go stale the way a stamp file can. Without this, `git pull`-ing
    # monerosim after a pin bump would silently run sims on the old fork.
    # Dev override (e.g. deliberately testing another fork ref):
    #   MONEROSIM_SKIP_SHADOW_CHECK=1 ./run_sim.sh ...
    local pin_file="$SCRIPT_DIR/shadowformonero.pin"
    if [[ "${MONEROSIM_SKIP_SHADOW_CHECK:-0}" == "1" ]]; then
        log_warn "MONEROSIM_SKIP_SHADOW_CHECK=1 — skipping shadowformonero version check"
    elif [[ -f "$pin_file" ]]; then
        local shadow_pin shadow_ver
        shadow_pin=$(tr -d '[:space:]' < "$pin_file")
        shadow_ver=$("$SHADOW_BIN" --version 2>&1 | head -n1)
        if [[ "$shadow_ver" == *"${shadow_pin}-0-g"* ]]; then
            log_ok "shadowformonero matches pin: $shadow_pin"
        else
            log_err "Installed shadow does not match this monerosim's pinned fork version"
            log_err "  installed: $shadow_ver"
            log_err "  pinned:    $shadow_pin  (shadowformonero.pin)"
            log_info "Fix: ./setup.sh  (or: ./update.sh --shadow --rebuild)"
            log_info "Dev override: MONEROSIM_SKIP_SHADOW_CHECK=1"
            exit 1
        fi
    else
        log_warn "shadowformonero.pin missing — skipping fork version check"
    fi

    check_clock_mode

    # --ksm opted the run's processes in (re-exec through scripts/ksm_exec.py),
    # but the kernel only merges if root enabled it; that resets at every
    # reboot. Warn (don't fail): the run works either way, just with ~10x the
    # RAM (each monerod keeps its own 256 MB RandomX light cache).
    if [[ "$KSM_OPTIN" == true ]]; then
        if [[ "${MONEROSIM_KSM_ACTIVE:-0}" != "1" ]]; then
            log_err "--ksm was given but this process is not KSM-mergeable (re-exec did not happen?)"
            exit 1
        fi
        # scripts/ksm_check.sh also catches the kernel-default pages_to_scan=100,
        # which is "enabled" but merges far too slowly to keep RAM down.
        local ksm_report ksm_rc=0
        ksm_report=$("$SCRIPT_DIR/scripts/ksm_check.sh") || ksm_rc=$?
        if (( ksm_rc == 0 )); then
            log_ok "$ksm_report (opted in)"
        else
            while IFS= read -r line; do log_warn "$line"; done <<< "$ksm_report"
            log_warn "  The run proceeds, but RAM may approach ~320 MB/node instead of ~30-150 MB."
        fi
    fi

    # Verify the installed monerod matches this checkout's pinned monero
    # version (monero.pin). Same rationale as the shadow check: a pin bump
    # after `git pull` must not silently run sims on the old daemon.
    # Dev override: MONEROSIM_SKIP_MONERO_CHECK=1 ./run_sim.sh ...
    local monerod_bin="$HOME/.monerosim/bin/monerod"
    local monero_pin_file="$SCRIPT_DIR/monero.pin"
    if [[ "${MONEROSIM_SKIP_MONERO_CHECK:-0}" == "1" ]]; then
        log_warn "MONEROSIM_SKIP_MONERO_CHECK=1 — skipping monero version check"
    elif [[ -f "$monero_pin_file" && -x "$monerod_bin" ]]; then
        local monero_pin monero_ver
        monero_pin=$(tr -d '[:space:]' < "$monero_pin_file")
        monero_ver=$("$monerod_bin" --version 2>&1 | head -n1)
        # monero.pin is a tag ("v0.18.5.1"); monerod prints "... (v0.18.5.1-<hash>)"
        if [[ "$monero_ver" == *"${monero_pin}"* ]]; then
            log_ok "monero matches pin: $monero_pin"
        else
            log_err "Installed monerod does not match this monerosim's pinned monero version"
            log_err "  installed: $monero_ver"
            log_err "  pinned:    $monero_pin  (monero.pin)"
            log_info "Fix: ./setup.sh  (or: ./update.sh --monero --rebuild)"
            log_info "Dev override: MONEROSIM_SKIP_MONERO_CHECK=1"
            exit 1
        fi
    elif [[ ! -f "$monero_pin_file" ]]; then
        log_warn "monero.pin missing — skipping monero version check"
    fi

    # Check config file
    if [[ ! -f "$CONFIG" ]]; then
        log_err "Config file not found: $CONFIG"
        exit 1
    fi
    log_ok "Config file: $CONFIG"

    # Verify the installed cuprated matches this checkout's pinned cuprate
    # commit (cuprate.pin). Unlike the monero/shadow checks this is CONDITIONAL:
    # cuprate is optional, so a stale-or-absent cuprated must never block a
    # monerod-only run. We gate on the config actually naming `cuprated:` under
    # general.node_implementations.
    #
    # Worth failing loudly on: cuprate's config uses serde deny_unknown_fields,
    # so a build predating e3a869d (PR #663) rejects the `seed_nodes` key we
    # emit and dies at daemon start with an opaque parse error, 300 hosts at a
    # time. See docs/20260802_cuprate_upstream_merge.md.
    # Dev override: MONEROSIM_SKIP_CUPRATE_CHECK=1 ./run_sim.sh ...
    local cuprated_bin="$HOME/.monerosim/bin/cuprated"
    local cuprate_pin_file="$SCRIPT_DIR/cuprate.pin"
    if [[ "${MONEROSIM_SKIP_CUPRATE_CHECK:-0}" == "1" ]]; then
        log_warn "MONEROSIM_SKIP_CUPRATE_CHECK=1 — skipping cuprate version check"
    elif grep -qE '^[[:space:]]*cuprated[[:space:]]*:' "$CONFIG" 2>/dev/null; then
        if [[ ! -x "$cuprated_bin" ]]; then
            log_err "Config places cuprate nodes but no cuprated binary at $cuprated_bin"
            log_info "Build it: see cuprate.pin"
            exit 1
        elif [[ -f "$cuprate_pin_file" ]]; then
            local cuprate_pin cuprate_commit
            # first non-comment, non-blank line
            cuprate_pin=$(grep -vE '^[[:space:]]*(#|$)' "$cuprate_pin_file" | head -n1 | tr -d '[:space:]')
            cuprate_commit=$("$cuprated_bin" --version 2>/dev/null \
                | python3 -c 'import sys,json; print(json.load(sys.stdin).get("commit",""))' 2>/dev/null)
            if [[ -n "$cuprate_commit" && "$cuprate_commit" == "$cuprate_pin" ]]; then
                log_ok "cuprate matches pin: ${cuprate_pin:0:12}"
            else
                log_err "Installed cuprated does not match this monerosim's pinned cuprate commit"
                log_err "  installed: ${cuprate_commit:-<unreadable>}"
                log_err "  pinned:    $cuprate_pin  (cuprate.pin)"
                log_info "Fix: rebuild cuprated at the pinned commit — see cuprate.pin"
                log_info "Dev override: MONEROSIM_SKIP_CUPRATE_CHECK=1"
                exit 1
            fi
        else
            log_warn "cuprate.pin missing — skipping cuprate version check"
        fi
    fi

    # monerod capability gate. The binaries to probe come from the CONFIG, not
    # from a fixed ~/.monerosim/bin path. A config may point any agent at its
    # own monerod -- an eclipse countermeasure build, say -- and THAT binary is
    # the one whose capabilities decide whether the run measures anything.
    # Assuming ~/.monerosim/bin/monerod-sim used to hard-fail such a config and
    # push the user to the blanket override, disabling every check at once.
    # scripts/run_sim_helpers.py daemon-capabilities does the config walk (and
    # is unit-tested); it mirrors the orchestrator, including native mining's
    # substitution of monerod-sim for miners.
    # Dev override: MONEROSIM_SKIP_SIM_BINARY_CHECK=1 (MONEROSIM_SKIP_HARDFORK_CHECK=1 still honoured).
    local sim_caps
    # A probe that cannot run (no python3, no PyYAML, a bad config) used to
    # leave sim_caps empty and the gate silently skipped -- the run then
    # launched on vanilla monerod with the countermeasure absent (review
    # 2026-09-26). Fail loudly instead.
    if ! sim_caps=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" daemon-capabilities --config "$CONFIG" 2>&1); then
        log_err "monerod capability probe failed (python3 scripts/run_sim_helpers.py daemon-capabilities):"
        while IFS= read -r cap_line; do [[ -n "$cap_line" ]] && log_err "  $cap_line"; done <<< "$sim_caps"
        log_err "The capability gate needs python3 with PyYAML; fix that rather than skipping the gate."
        exit 1
    fi
    if [[ "${MONEROSIM_SKIP_SIM_BINARY_CHECK:-0}" == "1" || "${MONEROSIM_SKIP_HARDFORK_CHECK:-0}" == "1" ]]; then
        [[ -n "$sim_caps" ]] && log_warn "MONEROSIM_SKIP_SIM_BINARY_CHECK=1 — skipping the monerod capability check"
    elif [[ -n "$sim_caps" ]]; then
        local cap_explicit cap_path cap_flags cap_agent cap_help cap_flag cap_n=0
        local -a cap_want
        while IFS=$'\t' read -r cap_explicit cap_path cap_flags cap_agent; do
            [[ -n "$cap_path" ]] || continue
            if [[ ! -x "$cap_path" ]]; then
                log_err "Config needs a patched monerod for agent '$cap_agent', but:"
                if [[ -L "$cap_path" && ! -e "$cap_path" ]]; then
                    log_err "  $cap_path -> $(readlink "$cap_path") (dangling symlink)"
                elif [[ -e "$cap_path" ]]; then
                    log_err "  $cap_path exists but is not executable"
                else
                    log_err "  $cap_path missing"
                fi
                if [[ "$cap_explicit" == "1" ]]; then
                    log_info "That path came from the config's own 'daemon:' key."
                    log_info "Fix the path, or build the binary it names."
                else
                    log_info "Build it: ./setup.sh --sim-binary-only   (needs a completed ./setup.sh first)"
                    log_info "A plain ./setup.sh does NOT build it -- the patched daemon is opt-in (./setup.sh --sim-binary does both)."
                fi
                log_info "MONEROSIM_SKIP_SIM_BINARY_CHECK=1 skips the CHECK, not the requirement."
                exit 1
            fi
            # Version pin: enforced for binaries WE install, advisory for one the
            # config names by path. Pointing at your own build is a deliberate
            # choice and our pin is not the only valid base; warn, do not block.
            if [[ -f "$SCRIPT_DIR/monero.pin" ]]; then
                local sim_ver sim_pin
                sim_pin=$(tr -d '[:space:]' < "$SCRIPT_DIR/monero.pin")
                sim_ver=$("$cap_path" --version 2>&1 | head -n1)
                if [[ "$sim_ver" != *"${sim_pin}"* ]]; then
                    if [[ "$cap_explicit" == "1" ]]; then
                        log_warn "$cap_path reports '$sim_ver', not pinned $sim_pin"
                        log_warn "  (config-specified binary — continuing; mixed versions are on you)"
                    else
                        log_err "$cap_path is built from '$sim_ver', not pinned $sim_pin"
                        log_info "Fix: ./setup.sh --sim-binary-only"
                        exit 1
                    fi
                fi
            fi
            # Provenance: a monerod-sim built from other patches than this
            # checkout's patches/series runs other code than its configs and
            # result docs assume. Compared by sha256 and order, not by path.
            # Refused for the binary setup.sh installs; a binary the config
            # names by path only warns, like the version pin above.
            if [[ "$(basename "$(readlink -f "$cap_path")")" == "monerod-sim" ]]; then
                local prov_err
                if ! prov_err=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" sim-provenance-check --binary "$cap_path" 2>&1); then
                    if [[ "${MONEROSIM_SKIP_PROVENANCE_CHECK:-0}" == "1" ]]; then
                        log_warn "MONEROSIM_SKIP_PROVENANCE_CHECK=1 — running $cap_path anyway: $prov_err"
                    elif [[ "$cap_explicit" == "1" ]]; then
                        log_warn "$cap_path (named by the config): $prov_err"
                    else
                        log_err "$cap_path was not built from this checkout's patches/series:"
                        log_err "  $prov_err"
                        log_info "Fix: ./setup.sh --sim-binary-only"
                        log_info "MONEROSIM_SKIP_PROVENANCE_CHECK=1 runs it anyway; the archive still records its provenance."
                        exit 1
                    fi
                fi
            fi
            cap_help=$("$cap_path" --help 2>/dev/null)
            # "-" = no flag needed (existence only); the probe writes it so an
            # empty field cannot collapse under IFS=TAB and shift the columns.
            [[ "$cap_flags" == "-" ]] && cap_flags=""
            IFS=',' read -ra cap_want <<< "$cap_flags"
            for cap_flag in "${cap_want[@]}"; do
                [[ -n "$cap_flag" ]] || continue
                grep -q -- "$cap_flag" <<< "$cap_help" && continue
                log_err "$cap_path does not support --$cap_flag"
                log_err "  required by agent '$cap_agent' in this config"
                case "$cap_flag" in
                    peerlist-dump-file)
                        log_err "  without it the daemon refuses to start and the run collects no peer-list data" ;;
                    sim-relay-alt-blocks)
                        log_err "  without it the withheld block is never relayed and gamma measures ~0" ;;
                    sim-publish-or-perish)
                        log_err "  without it the PoP countermeasure is silently absent and the run measures stock fork choice" ;;
                    sim-hash-interval-ms)
                        log_err "  without it native mining cannot be throttled" ;;
                    fakechain-hard-forks)
                        log_err "  without it the fork schedule is ignored" ;;
                esac
                log_info "Fix: ./setup.sh --sim-binary-only, or point 'daemon:' at a build that has it."
                exit 1
            done
            cap_n=$((cap_n + 1))
        done <<< "$sim_caps"
        log_ok "monerod capability check passed for $cap_n binary/binaries this config uses"
    fi

    # Counts and stop_time from the generator itself (`monerosim --summary`).
    # fallback_seeds: monero-seed-NNN hosts the orchestrator injects to
    # populate Monero's hardcoded fallback IPs so peer discovery works.
    # `auto` (default) -> 6 seeds, not in the agents: map.
    # `custom` -> seeds declared explicitly under agents:.
    # `off` -> 0 seeds.
    load_config_summary

    STOP_TIME_SECS=$(parse_duration_to_seconds "$STOP_TIME_RAW")
    log_ok "Simulation duration: $STOP_TIME_RAW ($STOP_TIME_SECS seconds)"
    log_ok "Agents: ${CFG_TOTAL} total (${CFG_MINERS} miners, ${CFG_USERS} users, ${CFG_RELAYS} relays, ${CFG_FALLBACK_SEEDS} fallback seeds)"

    # Disk space check
    check_disk_space "$ARCHIVE_BASE"
}

check_disk_space() {
    local archive_dir="$1"

    # Create the archive base if needed (for df). The run dir itself is only
    # created in build_and_generate(), so --preflight-only leaves no trace.
    mkdir -p "$archive_dir"
    local data_parent="${DATA_BASE:-$archive_dir}"
    [[ -n "$DATA_BASE" ]] && mkdir -p "$DATA_BASE"
    local free_kb
    free_kb=$(df -k "$data_parent" | tail -1 | awk '{print $4}')

    # Check if data dir and archive dir are on different filesystems
    local data_dev archive_dev
    data_dev=$(df "$data_parent" | tail -1 | awk '{print $1}')
    archive_dev=$(df "$archive_dir" | tail -1 | awk '{print $1}')
    local archive_free_kb
    archive_free_kb=$(df -k "$archive_dir" | tail -1 | awk '{print $4}')

    # Other live runs on this box. Their projected remaining growth is
    # reserved out of free space so one launch cannot fill the disk that
    # all of them share. Runs known only from /tmp (another checkout or
    # archive base) have no estimate and are reported as such.
    local live_tsv live_rc=0 other_remaining_kb=0 other_unknown=0 other_count=0
    live_tsv=$(python3 scripts/run_sim_helpers.py live-runs \
        --archive-base "$archive_dir" --exclude-pid $$ ${SCRATCH_MOUNT:+--tmp-root "$RUN_TMP_ROOT"} 2>/dev/null) || live_rc=$?
    if [[ -n "$live_tsv" ]]; then
        log_info "Other live runs on this box:"
        local rid pid elapsed daemons used est rem src par el_txt est_txt
        while IFS=$'\t' read -r rid pid elapsed daemons used est rem src par; do
            [[ -n "$rid" ]] || continue
            other_count=$((other_count + 1))
            el_txt="?"; [[ "$elapsed" -ge 0 ]] && el_txt=$(format_duration "$elapsed")
            # A malformed/missing field must not abort the launch under set -e.
            [[ "$rem" =~ ^[0-9]+$ ]] || rem="-"
            if [[ "$rem" != "-" ]]; then
                other_remaining_kb=$((other_remaining_kb + rem))
                est_txt="est. total $(format_kb "$est"), remaining $(format_kb "$rem")"
            else
                other_unknown=$((other_unknown + 1))
                est_txt="no estimate"
            fi
            log_info "  $rid  pid $pid  up $el_txt  $daemons daemons  used $(format_kb "$used")  ($est_txt) [$src]"
        done <<< "$live_tsv"
        log_info "  Reserving $(format_kb "$other_remaining_kb") for their projected growth ($other_unknown of $other_count with no estimate)"
    elif (( live_rc != 0 )); then
        log_info "Other live runs on this box: unavailable (helper failed)"
    else
        log_info "Other live runs on this box: none"
    fi
    local effective_free_kb=$((free_kb - other_remaining_kb))
    (( effective_free_kb < 0 )) && effective_free_kb=0

    # Estimate disk usage using per-node-type rates from previous runs,
    # falling back to defaults if no history exists.
    local num_miners="${CFG_MINERS:-0}"
    local num_users="${CFG_USERS:-0}"
    local num_relays="${CFG_RELAYS:-0}"
    # CFG_TOTAL excludes fallback seeds (they're injected daemon-only hosts);
    # include them in the host count so the estimator counts their disk usage.
    local num_hosts=$((${CFG_TOTAL:-0} + ${CFG_FALLBACK_SEEDS:-0}))
    local sim_hours
    sim_hours=$(python3 -c "print(max(1, ${STOP_TIME_SECS:-0} / 3600))")

    local estimated_mb
    estimated_mb=$(python3 scripts/run_sim_helpers.py estimate-disk-mb \
        --archive-dir "${SCRATCH_LINK_BASE:-$archive_dir}" ${SCRATCH_MOUNT:+--scratch} \
        --num-miners "$num_miners" \
        --num-users "$num_users" \
        --num-relays "$num_relays" \
        --num-hosts "$num_hosts" \
        --sim-hours "$sim_hours" \
        --config "$CONFIG" ${DAEMON_STDOUT_REQUEST:+--daemon-stdout "$DAEMON_STDOUT_REQUEST"} \
        2>"/tmp/monerosim_disk_est_info_$$.txt")

    # Read rate info
    local rate_info=""
    if [[ -f "/tmp/monerosim_disk_est_info_$$.txt" ]]; then
        rate_info=$(cat "/tmp/monerosim_disk_est_info_$$.txt")
        rm -f "/tmp/monerosim_disk_est_info_$$.txt"
    fi
    local source="default estimates"
    if [[ "$rate_info" == *"learned from previous run"* ]]; then
        source="learned from previous run"
    elif [[ "$rate_info" == *"SOURCE:model"* ]]; then
        source="model"
    fi

    DISK_ESTIMATE_MB="$estimated_mb"    # for --ramdisk
    local estimated_kb=$((estimated_mb * 1024))

    log_info "Estimated disk usage: $(format_kb "$estimated_kb") ($source)"
    log_info "  ${CFG_MINERS} miners, ${CFG_USERS} users, ${CFG_RELAYS} relays x ${sim_hours}h"
    local model_re='"txs": ([0-9]+), "chain_mb": ([0-9]+).*"log_mb": ([0-9]+)'
    if [[ "$rate_info" =~ $model_re ]]; then
        local txs=${BASH_REMATCH[1]} chain_mb=${BASH_REMATCH[2]} log_mb=${BASH_REMATCH[3]}
        log_info "  logs ~$(format_kb $((log_mb * 1024))), chains ~$(format_kb $((chain_mb * 1024))), for about $txs transactions"
    fi
    log_info "Free disk space: $(format_kb "$free_kb") (on $data_parent)"
    (( other_remaining_kb > 0 )) && log_info "Effective free space: $(format_kb "$effective_free_kb") after reserving other live runs' growth"
    if [[ "$data_dev" != "$archive_dev" ]]; then
        log_info "Archive disk space: $(format_kb "$archive_free_kb") (on $archive_dir)"
    fi

    if [[ -n "$SCRATCH_MOUNT" ]]; then
        scratch_check_space "$estimated_kb" "$effective_free_kb" "$free_kb" "$source"
    elif [[ "$estimated_kb" -gt "$effective_free_kb" ]]; then
        echo ""
        log_warn "Not enough disk space for this simulation!"
        log_info "  Estimated: $(format_kb "$estimated_kb")"
        log_info "  Available: $(format_kb "$effective_free_kb") (free $(format_kb "$free_kb") minus $(format_kb "$other_remaining_kb") reserved for $other_count live runs)"
        log_info "  Shortfall: $(format_kb "$((estimated_kb - effective_free_kb))")"
        echo ""
        echo "  Tips:"
        echo "    - Delete old runs: rm -rf archived_runs/<run_name>"
        echo "    - Reclaim crashed/--no-clean runs' raw data left in /tmp:"
        echo "        scripts/sweep_stale_runs.sh            (lists; --delete to remove)"
        echo "    - Reduce simulation duration (stop_time)"
        echo "    - Reduce node count (fewer relays)"
        echo "    - Use --data-dir to write to a different volume"
        echo ""
        if [[ -d "$archive_dir" ]]; then
            echo "  Existing archived runs (by size):"
            du -sh "$archive_dir"/*/ 2>/dev/null | sort -rh | head -10 | while read -r line; do
                echo "    $line"
            done
            echo ""
        fi
        # Dead-owner /tmp dirs are never auto-deleted (see the launch
        # report), so they are the other place space goes.
        local stale_lines
        stale_lines=$(bash "$SCRIPT_DIR/scripts/sweep_stale_runs.sh" 2>/dev/null | grep -E "^(stale|unarch|kept) " || true)
        if [[ -n "$stale_lines" ]]; then
            echo "  Reclaimable /tmp run dirs (scripts/sweep_stale_runs.sh):"
            echo "$stale_lines" | sed 's/^/    /'
            echo ""
        fi
        read -rp "  Continue anyway? (yes/no): " CONFIRM
        if [[ ! "$CONFIRM" =~ ^[Yy] ]]; then
            echo "Aborted."
            exit 1
        fi
    elif [[ "$((estimated_kb * 2))" -gt "$effective_free_kb" ]]; then
        log_warn "Disk space is tight (estimated $(format_kb "$estimated_kb"), free $(format_kb "$effective_free_kb"))"
    else
        log_ok "Disk space: $(format_kb "$effective_free_kb") free (estimated need: $(format_kb "$estimated_kb"))"
    fi

    # Informational: the CPUs this run would get (see plan_shadow_cpus; it
    # is decided again at launch). Never blocks: sharing cores slows wall
    # clock but leaves simulation results unchanged.
    local plan plan_cpus plan_workers plan_note
    if [[ "${MONEROSIM_SHADOW_CPU_PINNING:-1}" == "0" ]]; then
        log_info "Shadow CPUs: any, unpinned (MONEROSIM_SHADOW_CPU_PINNING=0)"
    elif plan=$(python3 scripts/run_sim_helpers.py cpu-plan --parallelism "${CFG_PARALLELISM:-0}" \
                --hosts "$num_hosts" 2>/dev/null) \
            && [[ -n "$plan" ]]; then
        IFS=$'\t' read -r plan_cpus plan_workers plan_note <<< "$plan"
        if [[ "$plan_note" == *shar* ]]; then
            log_warn "Shadow CPUs: $plan_workers worker threads; $plan_note (wall clock will suffer; results unaffected)"
        else
            log_info "Shadow CPUs: $plan_workers worker threads; $plan_note"
        fi
    else
        log_info "Shadow CPUs: could not plan (helper failed)"
    fi
}

# ============================================================
# Phase 2: Build & Generate
# ============================================================
# A failure after the run directory exists but before Shadow starts (build,
# generation, a missing binary). The run directory is kept: build.log and
# monerosim.log are the evidence, and the caller has already printed their tails.
# It is marked .failed_before_launch (the reason inside) and loses its
# .owner_pid, so no tool takes it for a live or a crashed run. The /tmp
# namespace is removed: no daemon ever ran in it, and left behind it would be
# reported as a "crashed/killed run" by every later launch. Only a namespace
# this run created is removed: its .owner_pid names this process, pid and
# start time. A pinned path, or another run's namespace with the same id (a
# same-second launch from another archive base), is not ours.
fail_before_launch() {
    local reason=$1
    log_err "$reason"
    printf '%s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$reason" > "$RUN_DIR/.failed_before_launch"
    rm -f "$RUN_DIR/.owner_pid"
    if [[ -n "${RUN_TMP_DIR:-}" && "$RUN_TMP_DIR" == "$RUN_TMP_ROOT"/monerosim-* ]] \
            && [[ "$(cat "$RUN_TMP_DIR/.owner_pid" 2>/dev/null)" == "$$ $(proc_starttime "$$")" ]]; then
        rm -rf -- "${RUN_TMP_DIR:?}"
    fi
    [[ -n "$DATA_BASE" ]] && { rmdir "$DATA_BASE/$RUN_ID" 2>/dev/null || true; }
    log_info "Run directory kept for its logs: $RUN_DIR (marked failed before launch)"
    exit 1
}

build_and_generate() {
    log_step "Phase 2: Build & Generate"

    # Allocate the run directory: the run's only home for its whole life
    # (shadow_output/, shadow.data/, logs, and the archive phase's copies).
    # Atomic mkdir with _2.._99 suffixes so two launches in the same second
    # never share a directory; .owner_pid marks it live for other tools.
    RUN_ID=$(allocate_run_dir "$ARCHIVE_BASE" "$RUN_NAME") || {
        log_err "Could not allocate a run directory under $ARCHIVE_BASE"
        exit 1
    }
    RUN_DIR="$ARCHIVE_BASE/$RUN_ID"
    ARCHIVE_DIR="$RUN_DIR"
    if [[ -n "${SCRATCH_LINK_BASE:-}" ]] && ! scratch_link_run "$RUN_DIR" "$RUN_ID"; then
        log_err "Cannot link $SCRATCH_LINK_BASE/$RUN_ID (name taken)"
        rm -f "$RUN_DIR/.owner_pid"; rmdir "$RUN_DIR" 2>/dev/null || true
        exit 1
    fi
    if [[ -n "$RUN_DIR_FILE" ]]; then
        printf '%s\n' "$RUN_DIR" > "$RUN_DIR_FILE" \
            || log_warn "Could not write the run directory to --run-dir-file $RUN_DIR_FILE"
    fi
    SHADOW_OUTPUT="$RUN_DIR/shadow_output"
    if [[ -n "$DATA_BASE" ]]; then
        DATA_DIR="$DATA_BASE/$RUN_ID/shadow.data"
        mkdir -p "$DATA_BASE/$RUN_ID"
        if [[ -e "$DATA_DIR" ]]; then
            log_err "Scratch data dir already exists: $DATA_DIR (Shadow refuses an existing -d path)"
            rmdir "$DATA_BASE/$RUN_ID" 2>/dev/null || true
            rm -f "$RUN_DIR/.owner_pid"; rmdir "$RUN_DIR" 2>/dev/null || true; [[ -n "${SCRATCH_LINK_BASE:-}" ]] && scratch_unlink_run "$RUN_ID" || true
            exit 1
        fi
    else
        DATA_DIR="$RUN_DIR/shadow.data"
    fi
    export MONEROSIM_RUN_DIR="$RUN_DIR"
    log_ok "Run directory: $RUN_DIR"

    # Per-run /tmp namespace (see comment at the SHARED_DIR definition).
    # The generator reads MONEROSIM_DAEMON_DATA_DIR / MONEROSIM_SHARED_DIR as
    # the defaults for general.daemon_data_dir / general.shared_dir, so
    # exporting them here bakes the namespaced paths into every generated
    # daemon arg, wrapper script, and agent environment. Pre-set env vars win
    # so users can still pin custom locations.
    RUN_TMP_DIR="$RUN_TMP_ROOT/monerosim-${RUN_ID}"
    export MONEROSIM_DAEMON_DATA_DIR="${MONEROSIM_DAEMON_DATA_DIR:-$RUN_TMP_DIR}"
    export MONEROSIM_SHARED_DIR="${MONEROSIM_SHARED_DIR:-$RUN_TMP_DIR/shared}"
    DAEMON_DATA_BASE="$MONEROSIM_DAEMON_DATA_DIR"
    SHARED_DIR="$MONEROSIM_SHARED_DIR"
    write_ramdisk_record

    # Report run dirs left behind by other runs. Nothing is deleted here:
    # a dir whose owner PID is dead is either a --no-clean run kept on
    # purpose (.keep marker, see cleanup_tmp_monero) or a crashed/killed
    # run whose daemon logs, peer-list dumps and shared/ never reached
    # archived_runs/ — the forensic material, so it is never swept
    # automatically. Reclaim space deliberately with
    # scripts/sweep_stale_runs.sh (dry-run by default, --delete to act).
    # Dirs without an .owner_pid breadcrumb could be a manual generator
    # invocation we can't reason about. Live concurrent runs are the point
    # of the namespacing.
    local stale opid stale_size stale_id
    for stale in "$RUN_TMP_ROOT"/monerosim-*/; do
        [[ -d "$stale" ]] || continue
        [[ "${stale%/}" == "$RUN_TMP_DIR" ]] && continue
        stale_id="${stale%/}"; stale_id="${stale_id##*/monerosim-}"
        opid=$(cat "${stale}.owner_pid" 2>/dev/null || true)
        opid="${opid%% *}"    # first token (pid) only, for display
        if grep -q '^kept after failed archive' "${stale}.keep" 2>/dev/null; then
            log_warn "Leaving ${stale} (kept because archiving failed, see the run's log)"
            log_warn "  Once that is fixed, archive it with: ./run_sim.sh --finish <run_dir>   (run ${stale_id})"
        elif [[ -f "${stale}.keep" ]]; then
            log_warn "Leaving ${stale} (kept by --no-clean; rm -rf it when you're done)"
        elif [[ -z "$opid" && -f "${stale}.generated_by" ]]; then
            log_info "Leaving ${stale} (bare 'monerosim --config' namespace; scripts/sweep_stale_runs.sh reclaims it)"
        elif [[ -z "$opid" ]]; then
            log_warn "Leaving ${stale} (no .owner_pid — not created by run_sim.sh; remove manually if stale)"
        elif run_dir_owner_is_live "${stale%/}"; then
            log_info "Leaving ${stale} (owner pid $opid alive — concurrent run)"
        elif run_dir_is_live "${stale%/}"; then
            log_warn "Leaving ${stale} (its Shadow is still running, its run_sim.sh, pid $opid, is gone)"
            log_warn "  Archive it when Shadow exits with: ./run_sim.sh --finish <run_dir>   (run ${stale_id})"
        elif [[ -f "${stale}.no_archive" ]]; then
            stale_size=$(du -sh "$stale" 2>/dev/null | cut -f1 || true)
            log_info "Leaving ${stale} (${stale_size:-?}; kept by --no-archive: the run ended, its shared/ is still inside)"
            log_info "  Reclaim with: scripts/sweep_stale_runs.sh --delete   (lists first without --delete)"
        elif [[ -f "${stale}.shadow_pid" ]]; then
            stale_size=$(du -sh "$stale" 2>/dev/null | cut -f1 || true)
            log_warn "Leaving ${stale} (${stale_size:-?}; run_sim.sh, pid $opid, and Shadow are gone — never archived, raw daemon logs + shared/ still inside)"
            log_warn "  Archive it with: ./run_sim.sh --finish <run_dir>   (run ${stale_id})"
        else
            stale_size=$(du -sh "$stale" 2>/dev/null | cut -f1 || true)
            log_warn "Leaving ${stale} (${stale_size:-?}; owner pid $opid gone — failed before Shadow started, or its clean-up was interrupted)"
            log_warn "  Reclaim with: scripts/sweep_stale_runs.sh --delete   (lists first without --delete)"
        fi
    done
    if compgen -G "/tmp/monero-*" > /dev/null 2>&1; then
        log_warn "Legacy /tmp/monero-* leftovers found (pre-namespacing run?)."
        log_warn "Remove with 'rm -rf /tmp/monero-*' if no old-version run is live."
    fi

    # Before anything is created under /tmp: does this config opt out of
    # the per-run namespace? (Generation would wipe a pinned shared dir.)
    check_pinned_paths

    # RUN_ID is only unique per ARCHIVE_BASE; a same-second launch under a
    # different --archive-dir/MONEROSIM_ARCHIVE_BASE (or from another
    # checkout) can pick the same RUN_TMP_DIR. Plain mkdir (no -p) makes that
    # a hard EEXIST instead of a silent shared namespace.
    if [[ "$DAEMON_DATA_BASE" == "$RUN_TMP_DIR" ]]; then
        if ! mkdir "$RUN_TMP_DIR" 2>/dev/null; then
            if run_dir_is_live "$RUN_TMP_DIR"; then
                log_err "Another live run (a different checkout or archive base) already owns $RUN_TMP_DIR; relaunch, or pass a different --name."
            else
                log_err "A leftover $RUN_TMP_DIR exists with no live owner; remove it manually and relaunch."
            fi
            rm -f "$RUN_DIR/.owner_pid"; rmdir "$RUN_DIR" 2>/dev/null || true; [[ -n "${SCRATCH_LINK_BASE:-}" ]] && scratch_unlink_run "$RUN_ID" || true
            [[ -n "$DATA_BASE" ]] && rmdir "$DATA_BASE/$RUN_ID" 2>/dev/null || true
            exit 1
        fi
        write_owner_pid "$RUN_TMP_DIR/.owner_pid"
    else
        mkdir -p "$DAEMON_DATA_BASE"
    fi
    mkdir -p "$SHARED_DIR"
    log_ok "Run tmp dir: $DAEMON_DATA_BASE (shared: $SHARED_DIR)"

    # Build (a no-op after preflight_checks built it; this keeps build.log).
    if [[ "$DO_BUILD" == true ]]; then
        log_info "Building monerosim (cargo build --release)..."
        if cargo build --release > "$ARCHIVE_DIR/build.log" 2>&1; then
            log_ok "Build successful"
        else
            tail -20 "$ARCHIVE_DIR/build.log"
            fail_before_launch "Build failed! See $ARCHIVE_DIR/build.log"
        fi
    else
        log_info "Skipping build (--no-build)"
        if [[ ! -x "$MONEROSIM_BIN" ]]; then
            log_info "Run without --no-build to compile first"
            fail_before_launch "monerosim binary not found at $MONEROSIM_BIN"
        fi
    fi

    # Copy input config to archive
    cp "$CONFIG" "$ARCHIVE_DIR/input_config.yaml"
    log_ok "Input config archived"

    # The daemon_stdout mode the generator will see: the --daemon-stdout flag when
    # given (it overrides the config), else the config's value.
    [[ -z "$DAEMON_STDOUT_REQUEST" ]] || DAEMON_STDOUT_EFFECTIVE=$DAEMON_STDOUT_REQUEST

    # Source state: the commit this run's code came from, and whether the
    # checkout had uncommitted changes to tracked files (listed when it did).
    {
        echo "recorded_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
        echo "clock_mode: ${CLOCK_MODE:-default}"
        echo "daemon_stdout: $DAEMON_STDOUT_EFFECTIVE"
        [[ -z "$SCRATCH_MOUNT" ]] || echo "scratch: $SCRATCH_MOUNT"
        if _head=$(git -C "$SCRIPT_DIR" rev-parse HEAD 2>/dev/null); then
            echo "commit: $_head"
            _dirty=$(git -C "$SCRIPT_DIR" status --porcelain --untracked-files=no 2>/dev/null)
            if [[ -n "$_dirty" ]]; then
                echo "uncommitted_changes: yes"
                echo "$_dirty"
            else
                echo "uncommitted_changes: no"
            fi
            echo "untracked_files: $(git -C "$SCRIPT_DIR" status --porcelain 2>/dev/null | grep -c '^??')"
        else
            echo "commit: unknown (not a git checkout)"
        fi
    } > "$ARCHIVE_DIR/source_state.txt" 2>/dev/null || true

    # Generate Shadow config
    log_info "Generating Shadow configuration..."
    REACHABLE_ARGS=()
    if [[ -n "$REACHABLE" ]]; then
        REACHABLE_ARGS=(--reachable "$REACHABLE")
        log_info "Reachability override: --reachable $REACHABLE"
    fi
    TURNOVER_ARGS=()
    [[ -n "$TURNOVER_SESSION" ]] && TURNOVER_ARGS+=(--turnover-session "$TURNOVER_SESSION")
    [[ -n "$TURNOVER_DOWNTIME" ]] && TURNOVER_ARGS+=(--turnover-downtime "$TURNOVER_DOWNTIME")
    [[ -n "$TURNOVER_MAX_SESSION" ]] && TURNOVER_ARGS+=(--turnover-max-session "$TURNOVER_MAX_SESSION")
    [[ ${#TURNOVER_ARGS[@]} -gt 0 ]] && log_info "Turnover override: ${TURNOVER_ARGS[*]}"
    CLOCK_ARGS=()
    if [[ -n "$CLOCK_MODE" ]]; then
        CLOCK_ARGS=(--"$CLOCK_MODE")
        log_info "Clock: --$CLOCK_MODE"
    else
        log_info "Clock: Shadow default (--no-bootfast)"
    fi
    # --daemon-stdout and --ramdisk reach the generator as flags that override the
    # config's values; the archived input_config.yaml stays the file the user wrote.
    OVERRIDE_ARGS=()
    [[ -n "$DAEMON_STDOUT_REQUEST" ]] && OVERRIDE_ARGS+=(--daemon-stdout "$DAEMON_STDOUT_REQUEST")
    [[ -n "$RAMDISK_PATH" ]] && OVERRIDE_ARGS+=(--daemon-data-dir "$RAMDISK_PATH")
    [[ ${#OVERRIDE_ARGS[@]} -gt 0 ]] && log_info "Generator overrides: ${OVERRIDE_ARGS[*]}"
    {
        echo "generator_args: ${REACHABLE_ARGS[*]} ${TURNOVER_ARGS[*]} ${CLOCK_ARGS[*]} ${OVERRIDE_ARGS[*]}" | tr -s ' '
    } >> "$ARCHIVE_DIR/source_state.txt"
    if "$MONEROSIM_BIN" --config "$CONFIG" --output "$SHADOW_OUTPUT" "${REACHABLE_ARGS[@]}" "${TURNOVER_ARGS[@]}" "${CLOCK_ARGS[@]}" "${OVERRIDE_ARGS[@]}" > "$ARCHIVE_DIR/monerosim.log" 2>&1; then
        log_ok "Shadow config generated"
        show_generator_notices "$ARCHIVE_DIR/monerosim.log"
    else
        tail -20 "$ARCHIVE_DIR/monerosim.log"
        fail_before_launch "Config generation failed! See $ARCHIVE_DIR/monerosim.log"
    fi

    # Copy shadow_agents.yaml to archive
    if [[ -f "$SHADOW_OUTPUT/shadow_agents.yaml" ]]; then
        cp "$SHADOW_OUTPUT/shadow_agents.yaml" "$ARCHIVE_DIR/shadow_agents.yaml"
        log_ok "shadow_agents.yaml archived"
    else
        fail_before_launch "shadow_agents.yaml not generated!"
    fi

    # Shadow validates only the -quiet wrapper, so a mistyped daemon binary
    # would otherwise fail at its start time inside the simulation.
    local bad_binaries
    if ! bad_binaries=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" check-wrapped-binaries \
            --shadow-config "$SHADOW_OUTPUT/shadow_agents.yaml"); then
        while IFS= read -r line; do log_err "$line"; done <<< "$bad_binaries"
        fail_before_launch "A daemon binary named in the config is missing or not executable"
    fi

    # Binary provenance (review 2026-09-25, widened 2026-12): which binaries this
    # run executes. Every distinct executable in shadow_agents.yaml (the binary
    # behind a -quiet wrapper, not the wrapper), the generator and Shadow with
    # their versions, and the installed monerod / monerod-sim. A masked build
    # failure or a config-named daemon must show up here; a missing binary is a
    # WARNING line in the file, not a silent skip.
    STALE_ARGS=()
    [[ "$DO_BUILD" == true ]] || STALE_ARGS=(--stale-check-repo "$SCRIPT_DIR")
    python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" provenance \
        --shadow-config "$SHADOW_OUTPUT/shadow_agents.yaml" \
        --generator "$MONEROSIM_BIN" --shadow-bin "$SHADOW_BIN" \
        --also "$HOME/.monerosim/bin/monerod" --also "$HOME/.monerosim/bin/monerod-sim" \
        "${STALE_ARGS[@]}" > "$ARCHIVE_DIR/binary_provenance.txt" \
        || log_warn "Could not write $ARCHIVE_DIR/binary_provenance.txt"

    # Resolve the ACTUAL paths the generator baked in — a YAML config that
    # sets general.daemon_data_dir/shared_dir explicitly, or --ramdisk's
    # config rewrite, overrides our env defaults. Then breadcrumb them for
    # out-of-band tools (check_sim.sh sources run_env.sh from shadow_output/).
    local actual_path
    actual_path=$(grep -oPm1 'data-dir=\K[^ "]+' "$SHADOW_OUTPUT/shadow_agents.yaml" || true)
    [[ -n "$actual_path" ]] && DAEMON_DATA_BASE=$(dirname "$actual_path")
    # Shared dir: wallet dirs in the YAML are {shared_dir}/<agent>_wallet;
    # wallet-less configs fall back to --shared-dir in the wrapper scripts.
    actual_path=$(grep -oPm1 -- '--wallet-dir=\K[^ "]+' "$SHADOW_OUTPUT/shadow_agents.yaml" || true)
    if [[ -n "$actual_path" ]]; then
        SHARED_DIR=$(dirname "$actual_path")
    else
        actual_path=$(grep -rhoPm1 -- '--shared-dir \K[^ "]+' "$SHADOW_OUTPUT/scripts/" 2>/dev/null | head -1 || true)
        [[ -n "$actual_path" ]] && SHARED_DIR="$actual_path"
    fi
    {
        echo "MONEROSIM_RUN_ID=\"$RUN_ID\""
        echo "MONEROSIM_RUN_DIR=\"$(readlink -f "$RUN_DIR")\""
        echo "MONEROSIM_SHADOW_DATA_DIR=\"$(readlink -f "$(dirname "$DATA_DIR")")/shadow.data\""
        echo "MONEROSIM_SHADOW_OUTPUT_DIR=\"$(readlink -f "$SHADOW_OUTPUT")\""
        echo "MONEROSIM_DAEMON_DATA_DIR=\"$DAEMON_DATA_BASE\""
        echo "MONEROSIM_SHARED_DIR=\"$SHARED_DIR\""
        echo "MONEROSIM_CLOCK_MODE=\"${CLOCK_MODE:-default}\""
        echo "MONEROSIM_DAEMON_STDOUT=\"$DAEMON_STDOUT_EFFECTIVE\""
        [[ -z "$SCRATCH_MOUNT" ]] || echo "MONEROSIM_SCRATCH=\"$SCRATCH_MOUNT\""
    } > "$SHADOW_OUTPUT/run_env.sh"
}

# ============================================================
# Phase 3: Run Simulation
# ============================================================

# Plan this run's CPUs, then start Shadow (sets SHADOW_LOG, SHADOW_PID).
# Called by run_simulation under CPU_PLAN_LOCK.
plan_and_launch_shadow() {
    # Pick this run's CPUs and worker count (run_sim_helpers.py cpu-plan).
    # Each Shadow process pins its workers, and the processes they run, to
    # the lowest-numbered CPUs it may use and knows nothing of other runs, so
    # concurrent runs would stack on the same cores. Launching under taskset
    # with the physical cores no other Shadow run holds splits the box, and
    # the mask shows the next launch this run's cores before its workers
    # exist. parallelism 0 = one worker per such core, at most one per host
    # (Shadow's cap); Shadow's own auto mode counts one socket only (64 of
    # 128 cores here). --parallelism overrides the YAML.
    local launch=() par_args=() cfg_par plan plan_cpus plan_workers plan_note
    cfg_par=$(grep -oPm1 '^  parallelism: \K[0-9]+' "$SHADOW_OUTPUT/shadow_agents.yaml" || true)
    cfg_par=${cfg_par:-0}
    if [[ "${MONEROSIM_SHADOW_CPU_PINNING:-1}" == "0" ]]; then
        # Many small runs at once (2026-10-04). The plan below gives whole
        # cores to the first runs. When few cores are left it gives a later
        # run fewer workers than it has hosts, and native-mining cells stall
        # below one worker per host (studies/sop/configs/selfish_micro_sop.yaml).
        # When none are left, it lets the rest pin onto CPUs 0..N-1. With
        # Shadow's pinning off and no mask, Linux spreads every worker of
        # every run over all CPUs. Workers stay as the YAML says: 0 means
        # Shadow's own count, at most one per host.
        par_args=(--use-cpu-pinning false)
        log_info "Shadow CPUs: any, unpinned (MONEROSIM_SHADOW_CPU_PINNING=0); workers as configured (parallelism $cfg_par)"
        echo "cpus=any pinning=off parallelism=$cfg_par (MONEROSIM_SHADOW_CPU_PINNING=0)" > "$SHADOW_OUTPUT/cpu_plan.txt"
    elif plan=$(python3 "$SCRIPT_DIR/scripts/run_sim_helpers.py" cpu-plan --parallelism "$cfg_par" \
                --shadow-config "$SHADOW_OUTPUT/shadow_agents.yaml" 2>/dev/null) \
            && [[ -n "$plan" ]]; then
        IFS=$'\t' read -r plan_cpus plan_workers plan_note <<< "$plan"
        if [[ "$plan_cpus" != "-" ]]; then
            if command -v taskset > /dev/null; then
                launch=(taskset -c "$plan_cpus")
            else
                log_warn "taskset not found: Shadow may share CPUs with other runs"
                plan_cpus="-"
            fi
        fi
        [[ "$cfg_par" == "0" ]] && par_args=(--parallelism "$plan_workers")
        log_info "Shadow CPUs: $([[ "$plan_cpus" == "-" ]] && echo any || echo "$plan_cpus"); $plan_workers worker threads ($plan_note)"
        echo "cpus=$plan_cpus pinning=on workers=$plan_workers ($plan_note)" > "$SHADOW_OUTPUT/cpu_plan.txt"
    else
        log_warn "Shadow CPUs: could not plan; Shadow picks (it counts one socket's cores and stacks concurrent runs on the same CPUs)"
    fi

    # Start Shadow in its own process group (via setsid) so Ctrl+C won't reach it
    SHADOW_LOG="$ARCHIVE_DIR/shadow_run.log"
    log_info "Starting Shadow (data dir: $DATA_DIR)..."
    # INT/TERM/HUP are held from the fork until the run can be finished without
    # this process: the pid files, --finish's options and the ramdisk
    # keeper. on_signal exits, and an exit in between left a running Shadow
    # that no file names, that --finish refused, or whose ramdisk the EXIT
    # trap removed. Held, not ignored: a handler is reset in the child, an
    # ignored signal would be inherited by Shadow. No $(...) in this region:
    # it resets the traps, so a terminal's Ctrl-C, which reaches the whole
    # process group, kills it.
    local pending_signal=""
    trap 'pending_signal=130' INT
    trap 'pending_signal=143' TERM
    trap 'pending_signal=129' HUP
    setsid "${launch[@]}" "$SHADOW_BIN" "${par_args[@]}" -d "$DATA_DIR" "$SHADOW_OUTPUT/shadow_agents.yaml" > "$SHADOW_LOG" 2>&1 9<&- &
    SHADOW_PID=$!
    RAMDISK_CREATED=false       # it holds a run's data from here on: no exit may delete it
    # .shadow_pid ("<pid> <starttime>", like .owner_pid) in the run dir and
    # the /tmp namespace: the run stays live for every tool while Shadow
    # lives, whatever happens to this run_sim.sh, and check_sim.sh, the scale
    # ladder and --finish find Shadow through it. setsid and taskset exec, so
    # $! is Shadow itself; the start time is that of the fork, unchanged.
    proc_starttime_into SHADOW_START "$SHADOW_PID"
    write_pid_file "$RUN_DIR/.shadow_pid" "$SHADOW_PID" \
        || log_warn "Could not write $RUN_DIR/.shadow_pid"
    if [[ -n "$RUN_TMP_DIR" && -d "$RUN_TMP_DIR" ]]; then
        write_pid_file "$RUN_TMP_DIR/.shadow_pid" "$SHADOW_PID" \
            || log_warn "Could not write $RUN_TMP_DIR/.shadow_pid"
    fi
    printf -v START_TIME '%(%s)T' -1
    printf -v START_TIME_FMT '%(%Y-%m-%d %H:%M:%S)T' "$START_TIME"
    record_finish_options \
        || log_warn "Could not record the run's options in run_env.sh (--finish will not work)"
    [[ -z "${RAMDISK_PATH:-}" ]] || start_ramdisk_keeper
    install_signal_traps
    [[ -z "$pending_signal" ]] || on_signal "$pending_signal"

    # Return (releasing the lock) once the new Shadow is visible to the next
    # launch's planner: its comm is "shadow" from exec on, with the taskset
    # mask already applied. Milliseconds; bounded at 10 s.
    local i comm
    for ((i = 0; i < 100; i++)); do
        comm=""
        read -r comm < "/proc/$SHADOW_PID/comm" 2>/dev/null || true
        [[ "$comm" == shadow ]] && break
        kill -0 "$SHADOW_PID" 2>/dev/null || break
        sleep 0.1
    done
}

# What --finish needs to end this run the way this process would have,
# appended to run_env.sh. Called with INT/TERM held: builtins only.
record_finish_options() {
    {
        echo "MONEROSIM_RUN_TMP_DIR=\"$RUN_TMP_DIR\""
        echo "MONEROSIM_RUN_NAME=\"$RUN_NAME\""
        echo "MONEROSIM_START_TIME=\"$START_TIME\""
        echo "MONEROSIM_STOP_TIME_SECS=\"${STOP_TIME_SECS:-}\""
        echo "MONEROSIM_NO_ARCHIVE=\"$NO_ARCHIVE\""
        echo "MONEROSIM_NO_CLEAN=\"$NO_CLEAN\""
        echo "MONEROSIM_RUN_ANALYZE=\"$RUN_ANALYZE\""
        echo "MONEROSIM_BLOCKCHAIN_ARCHIVE_PCT=\"$BLOCKCHAIN_ARCHIVE_PCT\""
        echo "MONEROSIM_RAMDISK_PATH=\"$RAMDISK_PATH\""
    } >> "$SHADOW_OUTPUT/run_env.sh"
}

# One lock for every run_sim launch on the box (any user, any checkout).
# Without it, launches that plan before either Shadow exists pick the same
# cores, and a batch from one checkout launches in lockstep whenever cargo
# rebuilds (its build lock releases them together). The name stays clear of
# the /tmp/monerosim-* and /tmp/monerosim_* cleanup globs.
CPU_PLAN_LOCK=/tmp/monerosim.cpu-plan.lock

run_simulation() {
    log_step "Phase 3: Starting Simulation"

    # /tmp is sticky and fs.protected_regular forbids O_CREAT on another
    # user's file there, so create the lock only if it is missing and open it
    # read-only (flock needs no write access). Shadow never inherits it (9<&-).
    [[ -e "$CPU_PLAN_LOCK" ]] || ( umask 022; : >> "$CPU_PLAN_LOCK" ) 2>/dev/null || true
    if [[ -r "$CPU_PLAN_LOCK" ]]; then
        {
            flock -x -w 120 9 || log_warn "CPU plan lock still held after 120 s; planning without it"
            plan_and_launch_shadow
        } 9< "$CPU_PLAN_LOCK"
    else
        log_warn "Cannot open $CPU_PLAN_LOCK; planning CPUs without the launch lock"
        plan_and_launch_shadow
    fi
    log_ok "Shadow started (PID: $SHADOW_PID)"
    log_ok "Log: $SHADOW_LOG"

    # Start memory monitor in background
    start_memory_monitor "$SHADOW_PID" "$ARCHIVE_DIR/memory_samples.csv" "$SHADOW_LOG" \
        "$ARCHIVE_DIR/memory_status" "$ARCHIVE_DIR/memory_alerts.log" &
    MONITOR_PID=$!

    # Wait for Shadow with or without live monitor
    if [[ "$SHOW_MONITOR" == true ]]; then
        live_progress_monitor "$SHADOW_PID" "$SHADOW_LOG"
    else
        log_info "Waiting for simulation to complete (--no-monitor)..."
        log_info "Monitor manually with: tail -f $SHADOW_LOG"
        [[ -z "$SCRATCH_MOUNT" ]] || { start_scratch_watch "$SHADOW_PID" & SCRATCH_WATCH_PID=$!; }
    fi

    wait_for_shadow

    # Stop memory monitor
    sleep 1
    kill "$MONITOR_PID" 2>/dev/null || true
    wait "$MONITOR_PID" 2>/dev/null || true
    [[ -z "${SCRATCH_WATCH_PID:-}" ]] || kill "$SCRATCH_WATCH_PID" 2>/dev/null || true

    END_TIME=$(date +%s)
    report_simulation_end
}

# Wait for Shadow (our child) and capture its exit code in SHADOW_EXIT.
# Shadow often exits with code 1 when processes are still running at stop time,
# which is expected behavior, so we don't let set -e kill us here.
# `wait` also returns (>128) when a trapped signal interrupts it; the
# handlers exit, but nothing after this function may ever run with Shadow
# alive (it archives and deletes the daemons' files), so go on only once the
# pid (start time checked) is really gone. The loop body runs only if a
# `wait` came back while Shadow lived; a reaped Shadow has no /proc entry.
wait_for_shadow() {
    SHADOW_EXIT=0
    wait "$SHADOW_PID" 2>/dev/null || SHADOW_EXIT=$?
    while shadow_is_running; do
        SHADOW_EXIT=0
        wait "$SHADOW_PID" 2>/dev/null || SHADOW_EXIT=$?
        shadow_is_running && sleep 1
    done
}

# Shadow has exited: set WALL_DURATION and SIM_FAILED from START_TIME,
# END_TIME, SHADOW_EXIT and the Shadow log. Shared with --finish.
report_simulation_end() {
    SIM_FAILED=false
    WALL_DURATION=$((END_TIME - START_TIME))

    echo ""
    # Check if simulation completed successfully
    local sim_finished=false
    if grep -q "Finished simulation" "$SHADOW_LOG" 2>/dev/null; then
        sim_finished=true
    elif grep -q "managed processes in unexpected final state" "$SHADOW_LOG" 2>/dev/null; then
        sim_finished=true
    fi

    if [[ $SHADOW_EXIT -eq 0 ]] || [[ "$sim_finished" == true ]]; then
        log_ok "Simulation completed in $(format_duration $WALL_DURATION)"
    elif [[ $SHADOW_EXIT -eq 137 ]]; then
        SIM_FAILED=true
        log_err "Simulation killed (OOM?) after $(format_duration $WALL_DURATION)"
    else
        SIM_FAILED=true
        log_warn "Simulation exited with code $SHADOW_EXIT after $(format_duration $WALL_DURATION)"
    fi
}

# ============================================================
# Memory Monitor (background process)
# ============================================================
start_memory_monitor() {
    local shadow_pid=$1
    local csv_file=$2
    local shadow_log=$3
    local status_file=$4
    local alerts_file=$5

    # One PSS sample of Shadow's process tree per interval (see mem-sample in
    # scripts/run_sim_helpers.py for why not `ps -u $USER -o rss`). The helper
    # also classifies the run into ok / warn / critical (memory pressure),
    # stalled (sim time frozen) and disk (a filesystem it writes to nearly
    # full). It runs with or without the live monitor (--no-monitor), so every
    # alert reaches the alerts file. The file keeps its memory_alerts.log name:
    # check_sim.sh and study tooling read it.
    #
    # Memory, stall and disk are independent conditions: the status file has
    # one "<level>|<message>" line for each that is active, and each is logged
    # on its own, when it starts (or its level changes), every 30 min while it
    # lasts, and when it clears. A standing disk alert used to hide a stall,
    # which is the full-disk hang the stall alert exists for.
    local level now lv msg kind sampler_warned=false
    local -A prev=() cur=() last=()       # condition -> level now / before, -> time of its last alert line
    local -a sample_args=(--stop-secs "${STOP_TIME_SECS:-0}")
    [[ -n "${DATA_DIR:-}" ]] && sample_args+=(--disk-path "$DATA_DIR")
    sample_args+=(--disk-path "$RUN_TMP_ROOT")
    [[ -n "${RAMDISK_PATH:-}" ]] && sample_args+=(--disk-path "$RAMDISK_PATH")
    while kill -0 "$shadow_pid" 2>/dev/null; do
        if ! level=$(python3 scripts/run_sim_helpers.py mem-sample \
            --root-pid "$shadow_pid" --shadow-log "$shadow_log" \
            --csv "$csv_file" --status-file "$status_file" "${sample_args[@]}" 2>/dev/null); then
            # Say so once: a sampler that cannot run must not look like a healthy run.
            if [[ "$sampler_warned" != true ]]; then
                sampler_warned=true
                echo "$(date '+%Y-%m-%d %H:%M:%S') SAMPLER: mem-sample failed; memory, stall and disk alerts are not working" >> "$alerts_file"
            fi
            # Nothing was judged: the status file is stale, so no condition starts or clears.
            sleep "$MEMORY_SAMPLE_INTERVAL"
            continue
        fi
        now=$(date +%s)
        cur=()
        while IFS='|' read -r lv msg; do
            [[ -n "$lv" && "$lv" != ok ]] || continue
            kind=$lv; [[ "$lv" == warn || "$lv" == critical ]] && kind=memory
            cur[$kind]=$lv
            if [[ "${prev[$kind]:-}" != "$lv" ]] || (( now - ${last[$kind]:-0} >= 1800 )); then
                echo "$(date '+%Y-%m-%d %H:%M:%S') ${lv^^}: $msg" >> "$alerts_file"
                last[$kind]=$now
                # The live monitor shows the banners itself; without it the
                # terminal is idle in `wait`, so shout there.
                if [[ "$SHOW_MONITOR" != true ]]; then
                    print_memory_banner "$lv" "$msg" >&2
                fi
            fi
        done < <(cat "$status_file" 2>/dev/null)
        for kind in "${!prev[@]}"; do
            [[ -n "${cur[$kind]:-}" ]] \
                || echo "$(date '+%Y-%m-%d %H:%M:%S') ${prev[$kind]^^} CLEARED: the $kind condition is over" >> "$alerts_file"
        done
        prev=()
        for kind in "${!cur[@]}"; do prev[$kind]=${cur[$kind]}; done
        sleep "$MEMORY_SAMPLE_INTERVAL"
    done
}

# Loud multi-line banner for a run alert (level, message): memory pressure
# (warn / critical), a frozen sim clock (stalled) or a nearly full disk (disk).
print_memory_banner() {
    local level=$1 msg=$2 line title note=""
    case "$level" in
        disk)
            title="DISK NEARLY FULL: THE SIMULATION WILL HANG WHEN IT FILLS"
            note="Free space on the run's disk now. The run is not being stopped." ;;
        stalled)
            title="SIMULATION STALLED: SIM TIME IS NOT ADVANCING"
            note="The run is not being stopped. Check disk space, memory and shadow.log." ;;
        critical)
            title="MEMORY CRITICAL: RAM EXHAUSTED AND THE SIMULATION HAS STALLED"
            note="The run is not being stopped. Expect little further progress and an
eventual OOM kill unless memory is freed." ;;
        *)
            echo -e "${YELLOW}${BOLD}*** MEMORY WARNING: RAM nearly exhausted ***${NC}"
            while IFS= read -r line; do
                echo -e "${YELLOW}  ${line}${NC}"
            done < <(fold -s -w 72 <<< "$msg")
            return ;;
    esac
    echo -e "${RED}${BOLD}!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!${NC}"
    echo -e "${RED}${BOLD}!!  ${title}${NC}"
    echo -e "${RED}${BOLD}!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!${NC}"
    while IFS= read -r line; do
        echo -e "${RED}${BOLD}  ${line}${NC}"
    done < <(fold -s -w 72 <<< "$msg")
    while IFS= read -r line; do
        echo -e "${RED}${BOLD}  ${line}${NC}"
    done <<< "$note"
}

# Free KB on the filesystem holding PATH, or its nearest existing parent
# (shadow.data does not exist until Shadow creates it).
free_kb_at() {
    local p=$1
    while [[ ! -e "$p" && "$p" != / ]]; do p=$(dirname "$p"); done
    df -k "$p" 2>/dev/null | tail -1 | awk '{print $4}'
}

# ============================================================
# Phase 4: Live Progress Monitor
# ============================================================
live_progress_monitor() {
    local shadow_pid=$1
    local shadow_log=$2
    local prev_sizes_file="/tmp/monerosim_monitor_sizes_$$.tmp"
    local display_lines=0

    # Clean previous sizes file
    rm -f "$prev_sizes_file"

    echo ""
    echo -e "${BOLD}Starting live progress monitor (refresh every ${MONITOR_INTERVAL}s)${NC}"
    echo -e "${DIM}Press Ctrl+C to stop monitor (simulation continues in background)${NC}"
    echo ""

    # INT/TERM/HUP: stop the monitor and exit, leaving Shadow running. on_signal
    # prints how to follow the run and how to archive it (--finish), then
    # exits 130 / 143 / 129: the run is not finished, so not 0.
    # The refresh sleep runs in the background and is waited for, so a signal
    # is handled at once rather than when a foreground sleep ends (up to
    # MONITOR_INTERVAL s); the traps kill that sleep so it does not outlive us.
    local sleep_pid=""
    trap 'kill "$sleep_pid" "$MONITOR_PID" 2>/dev/null || true
rm -f "$prev_sizes_file"
on_signal 130' INT
    trap 'kill "$sleep_pid" "$MONITOR_PID" 2>/dev/null || true
rm -f "$prev_sizes_file"
on_signal 143' TERM
    trap 'kill "$sleep_pid" "$MONITOR_PID" 2>/dev/null || true
rm -f "$prev_sizes_file"
on_signal 129' HUP

    while kill -0 "$shadow_pid" 2>/dev/null; do
        # Clear previous display
        if [[ $display_lines -gt 0 ]]; then
            # Move cursor up and clear lines
            printf '\033[%dA' "$display_lines"
            for ((i = 0; i < display_lines; i++)); do
                printf '\033[2K\n'
            done
            printf '\033[%dA' "$display_lines"
        fi

        # Build display
        local output=""
        local lines=0

        output+="${BOLD}${CYAN}=== MoneroSim Simulation Monitor ===${NC}\n"; lines=$((lines + 1))
        output+="Run:        ${RUN_NAME}\n"; lines=$((lines + 1))
        local other=$((CFG_TOTAL - CFG_MINERS - CFG_USERS - CFG_RELAYS))
        local config_detail="${CFG_MINERS} miners, ${CFG_USERS} users"
        [[ $CFG_RELAYS -gt 0 ]] && config_detail+=", ${CFG_RELAYS} relays"
        [[ $other -gt 0 ]] && config_detail+=", ${other} support"
        output+="Config:     ${CFG_TOTAL} agents (${config_detail})\n"; lines=$((lines + 1))
        output+="Started:    ${START_TIME_FMT}\n"; lines=$((lines + 1))
        output+="\n"; lines=$((lines + 1))

        # Progress calculation
        local sim_timestamp=""
        local sim_elapsed_secs=0
        local progress_pct=0

        # Extract simulated time from Shadow's progress lines
        # Format: "Progress: 1% — simulated: 00:10:50.014/16:00:00, realtime: ..."
        # Progress lines are emitted ~every wall second, so the latest one is
        # always near the end of the file. Read a small tail and grow if the
        # tail somehow didn't contain a Progress line (e.g. during early
        # bootstrap or after a long stall). Avoids the O(filesize) cost of
        # `tac` on multi-tens-of-MB shadow.logs.
        for tail_kb in 64 256 1024 4096; do
            sim_timestamp=$(tail -c $((tail_kb * 1024)) "$shadow_log" 2>/dev/null \
                | grep -oP '(?<=simulated: )\d{2}:\d{2}:\d{2}' | tail -1 || true)
            [[ -n "$sim_timestamp" ]] && break
        done

        if [[ -n "$sim_timestamp" ]]; then
            sim_elapsed_secs=$(python3 scripts/run_sim_helpers.py hms-to-seconds "$sim_timestamp" 2>/dev/null || echo 0)

            if [[ $STOP_TIME_SECS -gt 0 ]]; then
                progress_pct=$(python3 -c "print(f'{min($sim_elapsed_secs / $STOP_TIME_SECS * 100, 100):.1f}')" 2>/dev/null || echo "0.0")
            fi
        fi

        # Progress bar
        local bar_width=30
        local filled=0
        if [[ -n "$progress_pct" && "$progress_pct" != "0.0" ]]; then
            filled=$(python3 -c "print(int(float('$progress_pct') / 100 * $bar_width))" 2>/dev/null || echo 0)
        fi
        local empty=$((bar_width - filled))
        local bar=""
        for ((i = 0; i < filled; i++)); do bar+="█"; done
        for ((i = 0; i < empty; i++)); do bar+="░"; done

        local stop_dur_fmt
        stop_dur_fmt=$(format_duration "$STOP_TIME_SECS")

        if [[ -z "$sim_timestamp" ]]; then
            output+="Progress:   [${bar}] Starting...  (waiting for first update)\n"; lines=$((lines + 1))
        else
            local sim_dur_fmt
            sim_dur_fmt=$(format_duration "$sim_elapsed_secs")
            output+="Progress:   [${bar}] ${progress_pct}%  (${sim_dur_fmt} / ${stop_dur_fmt})\n"; lines=$((lines + 1))
        fi

        if [[ -n "$sim_timestamp" ]]; then
            output+="Sim time:   ${sim_timestamp}\n"; lines=$((lines + 1))
        fi
        output+="Stop at:    ${stop_dur_fmt} sim (configured stop_time: ${STOP_TIME_RAW})\n"; lines=$((lines + 1))

        local now
        now=$(date +%s)
        local wall_elapsed=$((now - START_TIME))
        local wall_fmt
        wall_fmt=$(format_duration "$wall_elapsed")
        output+="Wall time:  ${wall_fmt} elapsed\n"; lines=$((lines + 1))
        output+="\n"; lines=$((lines + 1))

        # Process counts
        # This run's own processes: Shadow's pid tree, not every monerod of the
        # user (concurrent runs would be summed). TODO: read .shadow_pid once it
        # exists; $shadow_pid is the same process.
        local monerod_cnt=0 wallet_cnt=0 shadow_cnt=0
        read -r monerod_cnt wallet_cnt shadow_cnt < <(python3 scripts/run_sim_helpers.py proc-counts --root-pid "$shadow_pid" 2>/dev/null || echo "0 0 0")
        output+="Processes:  ${monerod_cnt} monerod  |  ${wallet_cnt} wallet-rpc  |  ${shadow_cnt} shadow\n"; lines=$((lines + 1))

        # Memory: latest PSS sample of this run's process tree, written by
        # start_memory_monitor (fields: see MEM_CSV_FIELDS in run_sim_helpers.py).
        local mem_csv="$ARCHIVE_DIR/memory_samples.csv"
        local mem_row=""
        [[ -s "$mem_csv" ]] && mem_row=$(tail -1 "$mem_csv")
        if [[ -n "$mem_row" && "$mem_row" != timestamp,* ]]; then
            local _ts _ep _sim m_shadow m_daemon m_wallet m_agents m_other m_total _np m_ram m_avail m_used m_swap
            IFS=, read -r _ts _ep _sim m_shadow m_daemon m_wallet m_agents m_other m_total _np m_ram m_avail m_used m_swap <<< "$mem_row"
            output+="Memory:     Shadow $(format_kb $((m_shadow * 1024)))  |  Daemons $(format_kb $((m_daemon * 1024)))  |  Wallets $(format_kb $((m_wallet * 1024)))  |  Agents $(format_kb $((m_agents * 1024)))  |  Other $(format_kb $((m_other * 1024)))  |  Total $(format_kb $((m_total * 1024))) (PSS)\n"; lines=$((lines + 1))
            output+="System RAM: ${m_used}% used, $(format_kb $((m_avail * 1024))) available, swap $(format_kb $((m_swap * 1024))) in use\n"; lines=$((lines + 1))
        else
            output+="Memory:     (waiting for first sample)\n"; lines=$((lines + 1))
        fi
        # One banner per active condition (memory, stall, disk): none hides another.
        local mem_level="" mem_msg="" banner
        if [[ -s "$ARCHIVE_DIR/memory_status" ]]; then
            while IFS='|' read -r mem_level mem_msg; do
                [[ -n "$mem_level" && "$mem_level" != "ok" ]] || continue
                banner=$(print_memory_banner "$mem_level" "$mem_msg")
                output+="${banner}\n"; lines=$((lines + $(printf '%s\n' "$banner" | wc -l)))
            done < "$ARCHIVE_DIR/memory_status"
        fi

        # Free disk space
        # The filesystems the run writes to: the Shadow data dir and the /tmp
        # tree holding the daemon dirs, not the checkout's.
        local free_data free_tmp
        free_data=$(free_kb_at "$DATA_DIR"); free_tmp=$(free_kb_at "$RUN_TMP_ROOT")
        output+="Free disk:  $(format_kb "${free_data:-0}") (data dir)  |  $(format_kb "${free_tmp:-0}") ($RUN_TMP_ROOT)${RAMDISK_PATH:+  |  $(format_kb "$(free_kb_at "$RAMDISK_PATH")") (ramdisk)}\n"; lines=$((lines + 1))
        if [[ -n "$SCRATCH_MOUNT" ]]; then
            scratch_watch_tick "$(date +%s)"; output+="${SCRATCH_STATUS_LINE}\n"; lines=$((lines + 1))
            [[ -z "$SCRATCH_BANNER" ]] || { output+="${SCRATCH_BANNER}\n"; lines=$((lines + 1)); }
        fi
        output+="\n"; lines=$((lines + 1))

        # Node health via blockchain growth
        local nodes_online=0
        local nodes_syncing=0
        local -a deltas=()

        # Scan all data.mdb files
        local current_sizes=""
        while IFS= read -r -d '' mdb_file; do
            local node_name
            node_name=$(echo "$mdb_file" | grep -oP 'monero-\K[^/]+')
            local file_size
            file_size=$(stat -c%b "$mdb_file" 2>/dev/null || echo 0)  # blocks allocated (not apparent size)
            [[ "$file_size" -eq 0 ]] && continue

            nodes_online=$((nodes_online + 1))
            current_sizes+="${node_name}:${file_size}\n"

            # Compare with previous sizes
            if [[ -f "$prev_sizes_file" ]]; then
                local prev_size
                prev_size=$(grep "^${node_name}:" "$prev_sizes_file" 2>/dev/null | cut -d: -f2 || true)
                if [[ -n "$prev_size" ]]; then
                    local delta=$((file_size - prev_size))
                    deltas+=("$delta")
                    if [[ $delta -gt 0 ]]; then
                        nodes_syncing=$((nodes_syncing + 1))
                    fi
                fi
            fi
        done < <(find "$DAEMON_DATA_BASE" -maxdepth 4 -path '*/monero-*/fake/lmdb/data.mdb' -print0 2>/dev/null)

        # Save current sizes for next cycle
        echo -e "$current_sizes" > "$prev_sizes_file"

        local total_expected=$((CFG_MINERS + CFG_USERS + CFG_RELAYS + CFG_FALLBACK_SEEDS))
        output+="Nodes:      ${nodes_online}/${total_expected} online"; lines=$((lines + 1))

        if [[ ${#deltas[@]} -gt 0 ]]; then
            output+="  |  ${nodes_syncing} grew chain in last ${MONITOR_INTERVAL}s\n"

            # Compute stats on deltas (helper expects comma-separated --deltas).
            # Use --deltas=... so a leading negative value (rare LMDB shrink)
            # isn't parsed as a flag.
            local stats
            local deltas_csv
            deltas_csv=$(IFS=,; echo "${deltas[*]}")
            stats=$(python3 scripts/run_sim_helpers.py chain-growth-stats \
                "--deltas=$deltas_csv" 2>/dev/null || echo "")

            if [[ -n "$stats" ]]; then
                output+="Chain growth (${MONITOR_INTERVAL}s): ${stats}\n"; lines=$((lines + 1))
            fi
        else
            output+="\n"
        fi

        # Block-rate status board: parse miner-001's bitmonero.log tail and
        # surface the live block height, rolling rate, time since the last
        # block, and a run-cumulative interval histogram. Cheap (tail-only
        # reads + small JSON state file inside shadow.data/).
        local miner_log="$DAEMON_DATA_BASE/monero-miner-001/bitmonero.log"
        if [[ -f "$miner_log" ]]; then
            local LAST_HEIGHT="" LAST_BLOCK_AGO_SEC=""
            local RECENT_RATE_PER_MIN="" RECENT_MIN_PER_BLOCK=""
            local RECENT_RATE_WINDOW_SEC="" RECENT_RATE_BLOCKS=""
            local HISTOGRAM="" HISTOGRAM_AXIS="" HISTOGRAM_TOTAL=""
            local HISTOGRAM_RECENT="" HISTOGRAM_RECENT_N="" HISTOGRAM_RECENT_WINDOW=""
            local block_state="$DATA_DIR/block_histogram_state.json"
            eval "$(python3 scripts/run_sim_helpers.py block-rate \
                --log "$miner_log" \
                --state-file "$block_state" 2>/dev/null || true)"
            if [[ -n "$LAST_HEIGHT" ]]; then
                output+="Chain tip:  height ${LAST_HEIGHT}"
                if [[ -n "$RECENT_MIN_PER_BLOCK" ]]; then
                    output+="  |  recent: ${RECENT_MIN_PER_BLOCK} min/block over $((RECENT_RATE_WINDOW_SEC / 60))m (${RECENT_RATE_BLOCKS} blocks, target 2 min/block)"
                fi
                output+="\n"; lines=$((lines + 1))
                if [[ -n "$LAST_BLOCK_AGO_SEC" ]]; then
                    if [[ $LAST_BLOCK_AGO_SEC -ge 300 ]]; then
                        output+="${YELLOW}Last block: ${LAST_BLOCK_AGO_SEC}s sim ago${NC}\n"
                    else
                        output+="Last block: ${LAST_BLOCK_AGO_SEC}s sim ago\n"
                    fi
                    lines=$((lines + 1))
                fi
                if [[ -n "$HISTOGRAM" ]]; then
                    output+="Block-interval histogram  ${DIM}(cell = 15s sim; cell value: 0=empty, 1-9 literal, a-g=10-16, ^=17+)${NC}\n"; lines=$((lines + 1))
                    output+="   ${DIM}min:${NC}  ${DIM}${HISTOGRAM_AXIS}${NC}\n"; lines=$((lines + 1))
                    output+="   ${DIM}all:${NC}  ${HISTOGRAM}  ${DIM}(${HISTOGRAM_TOTAL} blocks)${NC}\n"; lines=$((lines + 1))
                    if [[ -n "$HISTOGRAM_RECENT" && "$HISTOGRAM_RECENT_N" -gt 0 ]]; then
                        output+="  ${DIM}last:${NC}  ${HISTOGRAM_RECENT}  ${DIM}(last ${HISTOGRAM_RECENT_N} of ${HISTOGRAM_RECENT_WINDOW})${NC}\n"; lines=$((lines + 1))
                    fi
                fi
            fi
        fi

        output+="\n"; lines=$((lines + 1))
        output+="${DIM}Last update: $(date '+%Y-%m-%d %H:%M:%S')${NC}\n"; lines=$((lines + 1))

        # Print the display
        echo -ne "$output"
        display_lines=$lines

        sleep "$MONITOR_INTERVAL" & sleep_pid=$!
        wait "$sleep_pid" || true
    done

    # Back to the handlers main installed
    install_signal_traps

    # Clean up temp file
    rm -f "$prev_sizes_file"
}

# ============================================================
# Phase 5: Post-Simulation Archiving
# ============================================================
# Move a file or directory into a directory, completing what an interrupted
# move left there. Between filesystems mv copies everything before it deletes
# the source, so whichever side is incomplete, the source copied over the
# destination makes that whole. A plain mv would refuse, at every --finish.
# -f: also over a read-only file.
move_into() {
    local src="$1" dest
    dest="$2/$(basename "$1")"
    if [[ -d "$src" && -d "$dest" ]]; then
        cp -afT "$src" "$dest" && rm -rf "${src:?}"
    else
        mv -T "$src" "$dest"
    fi
}

archive_results() {
    log_step "Phase 5: Archiving Results"

    # Steps that fail are remembered; any failure skips the destructive
    # cleanup_tmp_monero --full below, so the sources stay in /tmp.
    local failed_steps=()

    # 5a. Shadow data: already in the run dir unless --data-dir put it on a
    # scratch volume, in which case move it home (cross-fs move = copy).
    if [[ "$DATA_DIR" != "$RUN_DIR/shadow.data" ]]; then
        local scratch_dir moved=true
        scratch_dir=$(dirname "$DATA_DIR")
        if [[ -d "$DATA_DIR" ]]; then
            log_info "Moving $DATA_DIR into the run dir..."
            if ! move_into "$DATA_DIR" "$RUN_DIR"; then
                moved=false
                log_err "Could not move $DATA_DIR into $RUN_DIR/shadow.data"
                failed_steps+=("shadow.data move")
            fi
        elif [[ ! -d "$RUN_DIR/shadow.data" ]]; then    # it is there if a first try got as far as this
            moved=false
            if [[ -d "$scratch_dir" ]]; then
                log_warn "$DATA_DIR not found"
            else
                # run_sim.sh made this folder at launch, so it is the disk that is missing.
                log_err "$scratch_dir not found: is its disk mounted?"
                log_err "  If shadow.data is gone for good, create that folder: then the rest is archived without it."
                failed_steps+=("shadow.data move")
            fi
        fi
        if [[ "$moved" == true ]]; then
            rmdir "$scratch_dir" 2>/dev/null || true
            DATA_DIR="$RUN_DIR/shadow.data"
            # Keep the breadcrumb tracking where the data currently lives.
            sed -i "s|^MONEROSIM_SHADOW_DATA_DIR=.*|MONEROSIM_SHADOW_DATA_DIR=\"$(readlink -f "$DATA_DIR")\"|" "$SHADOW_OUTPUT/run_env.sh" \
                || log_warn "Could not record the new place of shadow.data in $SHADOW_OUTPUT/run_env.sh"
            log_ok "shadow.data moved into run dir"
        fi
    else
        log_ok "shadow.data already in run dir"
    fi

    # Copy monitoring data (generated by simulation-monitor agent)
    local monitor_dir="$SHARED_DIR/monitoring"
    if [[ -d "$monitor_dir" ]]; then
        # -T: after an interrupted archive, --finish copies over the first
        # copy, not into it.
        if cp -rT "$monitor_dir" "$ARCHIVE_DIR/monitoring"; then
            log_ok "Monitoring data archived (final_report.json, history.jsonl)"
        else
            log_err "Could not copy $monitor_dir to $ARCHIVE_DIR/monitoring"
            failed_steps+=("monitoring copy")
        fi
    fi
    local monitor_log
    monitor_log=$(find "$SHARED_DIR" -maxdepth 1 -name 'monerosim_monitor.log' 2>/dev/null | head -1)
    if [[ -n "$monitor_log" && -f "$monitor_log" ]]; then
        if cp "$monitor_log" "$ARCHIVE_DIR/monerosim_monitor.log"; then
            log_ok "monerosim_monitor.log archived"
        else
            log_err "Could not copy $monitor_log to $ARCHIVE_DIR/monerosim_monitor.log"
            failed_steps+=("monitor log copy")
        fi
    fi
    # Eclipse-monitor sidecar (agents/eclipse_monitor.py), one JSONL record
    # per poll. It lives only in shared/, which cleanup_tmp_monero --full
    # deletes, so land it at the run-dir root where the run index and
    # analysis/eclipse/analyze_run.py look for it. Moved, not copied: the
    # monitor appends, so a copy left in a non-namespaced shared dir would
    # leak into the next run's file.
    if [[ -f "$SHARED_DIR/eclipse_metrics.jsonl" ]]; then
        if mv "$SHARED_DIR/eclipse_metrics.jsonl" "$ARCHIVE_DIR/eclipse_metrics.jsonl"; then
            log_ok "eclipse_metrics.jsonl archived ($(wc -l < "$ARCHIVE_DIR/eclipse_metrics.jsonl") polls)"
        else
            log_err "Could not move $SHARED_DIR/eclipse_metrics.jsonl to $ARCHIVE_DIR"
            failed_steps+=("eclipse metrics")
        fi
    fi

    # Each step is guarded so a failure in one doesn't skip the rest
    archive_blockchain_snapshots  || { log_warn "Blockchain snapshot archiving failed"; failed_steps+=("blockchain snapshots"); }
    archive_daemon_logs           || { log_warn "Daemon log archiving failed"; failed_steps+=("daemon logs"); }
    archive_transaction_registry  || { log_warn "Transaction registry archiving failed"; failed_steps+=("transaction registry"); }
    generate_summary_report       || log_warn "Summary report generation failed"

    if [[ "$RUN_ANALYZE" == true ]]; then
        run_analysis || log_warn "Post-simulation analysis failed"
    fi

    # Not a failed step: gzip leaves the plain dumps in shared/raw_probe/ and
    # archive_shared_leftovers below moves them (its failure IS counted).
    compress_probe_dumps          || log_warn "Probe dump compression failed; plain dumps are archived as they are"
    # Only if every step has worked. What a failed one had to move is still in
    # shared/: the sweep would put it in the wrong place, out of reach of the
    # next --finish.
    if [[ ${#failed_steps[@]} -eq 0 ]]; then
        archive_shared_leftovers  || { log_warn "Shared-dir sweep failed"; failed_steps+=("shared-dir sweep"); }
    fi

    ARCHIVE_FAILED=false
    if [[ ${#failed_steps[@]} -gt 0 ]]; then
        # The sources are the only copy of whatever failed to move: keep them.
        ARCHIVE_FAILED=true
        log_err "ARCHIVING FAILED: ${failed_steps[*]}. Nothing was deleted."
        log_err "Run data is still in place: ${RUN_TMP_DIR:-<none>} and $DAEMON_DATA_BASE/monero-*/"
        log_err "Free disk space or fix the archive path, then archive the run with: ./run_sim.sh --finish $RUN_DIR"
        # A dead owner pid would make the next launch's sweep delete the kept dir.
        if [[ -n "$RUN_TMP_DIR" && -d "$RUN_TMP_DIR" ]]; then
            # The next launch's stale-run report tells this from --no-clean by the first words.
            echo "kept after failed archive (${failed_steps[*]}): run $RUN_ID, $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$RUN_TMP_DIR/.keep" || true
        fi
        return 0
    fi

    # Everything of value has been moved/copied into the archive; remove the
    # daemon data dirs and (if namespaced) the whole per-run /tmp dir.
    cleanup_tmp_monero --full
}

compress_probe_dumps() {
    # agents/eclipse_probe.py writes plain JSONL during the run (one unbuffered
    # append per record, so it is complete however the probe dies). Compress
    # each file once here, as a single gzip stream, so the archive keeps the
    # familiar raw_<id>.jsonl.gz names at full compression (~1 MB for a 27 MB
    # target dump; per-record gzip members were ~6 MB). Plain files are left
    # in place if gzip fails, and the sweep below archives them either way.
    # -f: over the partial .gz of a first pass that was killed.
    local dir="$SHARED_DIR/raw_probe"
    compgen -G "$dir/*.jsonl" > /dev/null || return 0
    local n
    n=$(find "$dir" -maxdepth 1 -name '*.jsonl' | wc -l)
    if find "$dir" -maxdepth 1 -name '*.jsonl' -print0 | xargs -0 -r -n 1 -P 8 gzip -9 -f --; then
        log_ok "Probe dumps: $n raw_probe/*.jsonl compressed to .jsonl.gz"
    else
        log_warn "Probe dumps: gzip failed for some raw_probe/*.jsonl (left uncompressed)"
        return 1
    fi
}

archive_shared_leftovers() {
    # Catch-all for shared/. The steps above are an allow-list (registry
    # JSON, wallets, monitoring, ...), so any agent output nobody added a
    # line for was silently deleted by cleanup_tmp_monero --full — which is
    # how eclipse_probe's raw_probe/ snapshots went missing. Sweep whatever
    # is still there into <run>/shared/ so a new agent type's sidecar is
    # preserved by default; a step above that wants a nicer home can still
    # claim it first. Entries the steps above COPIED (rather than moved) are
    # skipped so they aren't archived twice.
    # .monerosim_shared_dir is the generator's ownership marker, not run data:
    # it stays behind and goes with the namespace.
    local skip=" monitoring monerosim_monitor.log transactions .monerosim_shared_dir "
    local dest="$ARCHIVE_DIR/shared"
    local count=0 failed=0 entry name
    for entry in "$SHARED_DIR"/* "$SHARED_DIR"/.[!.]*; do
        [[ -e "$entry" ]] || continue
        name=$(basename "$entry")
        [[ "$skip" == *" $name "* ]] && continue
        if ! { mkdir -p "$dest" && move_into "$entry" "$dest"; }; then
            log_err "Could not archive $entry into $dest/"
            failed=$((failed + 1))
            continue
        fi
        count=$((count + 1))
    done
    if [[ $count -gt 0 ]]; then
        log_ok "Shared-dir leftovers: $count entries archived into shared/ ($(ls "$dest" | tr '\n' ' '))"
    fi
    [[ $failed -eq 0 ]] || return 1
}

generate_summary_report() {
    local report_file="$SHARED_DIR/monitoring/final_report.json"
    local report_out="$ARCHIVE_DIR/summary.txt"

    if [[ ! -f "$report_file" ]]; then
        log_warn "No final_report.json found, skipping summary report"
        return
    fi

    python3 scripts/run_sim_helpers.py write-summary-report \
        --report "$report_file" \
        --out "$report_out" \
        --run-name "$RUN_NAME" \
        --wall-time "$(format_duration "$WALL_DURATION")" \
        --exit-code "$SHADOW_EXIT" \
        2>/dev/null

    if [[ -f "$report_out" ]]; then
        # Append the full block-time analysis (mean/median/stdev + histogram)
        # to summary.txt. block_time_analysis.py drops ANSI escapes when
        # stdout isn't a TTY, so the file stays clean.
        {
            echo ""
            echo "============================================================"
            echo "BLOCK PRODUCTION"
            echo "============================================================"
            python3 "$SCRIPT_DIR/scripts/block_time_analysis.py" "$ARCHIVE_DIR" \
                2>/dev/null
        } >> "$report_out"
        log_ok "Summary report: $report_out"
    else
        log_warn "Failed to generate summary report"
    fi
}

# COUNT lines of stdin, picked by SEED: the same ones every time, so that a
# second archive pass (--finish) does not add others. sort -R takes 16 bytes of
# seed for a list of any length. shuf takes more the longer the list is, and
# picks nothing at all when they run out. LC_ALL=C: the order of sort -R depends
# on the locale.
pick_lines() {      # <count> <seed>
    LC_ALL=C sort -R --random-source=<(md5sum <<<"$2") | awk -v n="$1" 'NR <= n'
}

archive_blockchain_snapshots() {
    log_info "Archiving blockchain snapshots..."

    local failed=0
    local shadow_agents="$ARCHIVE_DIR/shadow_agents.yaml"
    if [[ ! -f "$shadow_agents" ]]; then
        log_warn "shadow_agents.yaml not found, skipping blockchain snapshots"
        return
    fi

    # Extract all data-dir paths
    local all_dirs
    all_dirs=$(grep -oP 'data-dir=\K[^ "]+' "$shadow_agents" 2>/dev/null | sort -u || true)
    local total
    total=$(echo "$all_dirs" | grep -c . || true)

    if [[ $total -eq 0 ]]; then
        log_warn "No blockchain data directories found"
        return
    fi

    if [[ -n "$BLOCKCHAIN_ARCHIVE_PCT" ]]; then
        # Percentage mode: archive N% of all blockchains
        local pct=$BLOCKCHAIN_ARCHIVE_PCT
        local count picked=0
        count=$(python3 -c 'import math, sys
n, pct = int(sys.argv[1]), float(sys.argv[2])
print(min(n, max(1, math.ceil(n * pct / 100))))' "$total" "$pct")
        log_info "Archiving $count of $total blockchains (${pct}%)"

        # Process substitution, not a pipe, so the counts survive the loop.
        while read -r data_dir; do
            [[ -n "$data_dir" ]] || continue
            picked=$((picked + 1))
            copy_blockchain_snapshot "$data_dir" || failed=$((failed + 1))
        done < <(pick_lines "$count" "$STOP_TIME_SECS" <<<"$all_dirs" | sort)
        if [[ "$picked" != "$count" ]]; then
            log_err "Blockchain snapshots: only $picked of $count nodes picked"
            failed=$((failed + 1))
        fi
    else
        # Default: 1 per type (miner, user, relay)
        local miner_dirs user_dirs relay_dirs
        miner_dirs=$(echo "$all_dirs" | grep '/monero-miner-' || true)
        user_dirs=$(echo "$all_dirs" | grep '/monero-user-' || true)
        relay_dirs=$(echo "$all_dirs" | grep '/monero-relay-' || true)

        if [[ -n "$miner_dirs" ]]; then
            copy_blockchain_snapshot "$(echo "$miner_dirs" | head -1)" || failed=$((failed + 1))
        fi
        if [[ -n "$user_dirs" ]]; then
            copy_blockchain_snapshot "$(pick_lines 1 "$RUN_ID" <<<"$user_dirs")" || failed=$((failed + 1))
        fi
        if [[ -n "$relay_dirs" ]]; then
            copy_blockchain_snapshot "$(pick_lines 1 "$RUN_ID" <<<"$relay_dirs")" || failed=$((failed + 1))
        fi
        if [[ -z "$miner_dirs$user_dirs$relay_dirs" ]]; then    # other names: one of them all
            copy_blockchain_snapshot "$(pick_lines 1 "$RUN_ID" <<<"$all_dirs")" || failed=$((failed + 1))
        fi
    fi

    [[ $failed -eq 0 ]] || return 1
}

copy_blockchain_snapshot() {
    local data_dir="$1"

    if [[ -z "$data_dir" ]]; then
        log_err "Blockchain snapshots: no node picked"
        return 1
    fi

    local node_name
    node_name=$(basename "$data_dir")
    local lmdb_dir="$data_dir/fake/lmdb"

    if [[ -f "$lmdb_dir/data.mdb" ]]; then
        local dest="$ARCHIVE_DIR/blockchain/${node_name}"
        if ! { mkdir -p "$dest" && cp "$lmdb_dir/data.mdb" "$dest/"; }; then
            log_err "Could not copy blockchain snapshot of $node_name to $dest/"
            return 1
        fi
        if [[ -f "$lmdb_dir/lock.mdb" ]] && ! cp "$lmdb_dir/lock.mdb" "$dest/"; then
            log_err "Could not copy $lmdb_dir/lock.mdb to $dest/"
            return 1
        fi

        local size
        size=$(du -sh "$dest/data.mdb" 2>/dev/null | cut -f1)
        log_ok "Blockchain snapshot: $node_name (${size})"
    else
        log_warn "No blockchain data for $node_name at $lmdb_dir"
    fi
}

# Pinned shared/daemon dirs opt a run out of the per-run /tmp namespace.
# An explicit general.shared_dir / general.daemon_data_dir in the YAML beats
# the MONEROSIM_* defaults run_sim.sh exports; a pre-set MONEROSIM_* env var
# does the same one level up. Either way the run's registry, wallets and
# daemon dirs land somewhere another run may also be using — the generator
# wipes the shared dir before generating, archive_results() carries off
# whatever is in it at the end, and cleanup_tmp_monero rm -rf's
# <daemon_data_dir>/monero-*. Other users' dirs are protected by the
# generator's uid guard and filesystem permissions; the caller's OWN other
# runs are not. So: warn whenever a path is pinned, refuse when the pinned
# path already holds run state unless --allow-shared-paths says otherwise.
# Runs before anything is created under /tmp, so refusing leaves no trace
# beyond the archive run dir, which it removes.
check_pinned_paths() {
    local pin_shared pin_daemon
    read -r pin_shared pin_daemon <<< "$(python3 scripts/run_sim_helpers.py pinned-paths "$CONFIG" 2>/dev/null || echo "- -")"
    [[ "$pin_shared" == "-" ]] && pin_shared=""
    [[ "$pin_daemon" == "-" ]] && pin_daemon=""
    # Effective paths: YAML explicit > env (already in SHARED_DIR /
    # DAEMON_DATA_BASE) > per-run default.
    local eff_shared="${pin_shared:-$SHARED_DIR}"
    local eff_daemon="${pin_daemon:-$DAEMON_DATA_BASE}"
    # --ramdisk reaches the generator as --daemon-data-dir, which overrides
    # the YAML key and the env: the daemons use this run's own fresh folder,
    # so there is no daemon pin to judge, whatever the config names.
    [[ -n "${RAMDISK_PATH:-}" ]] && eff_daemon="$RUN_TMP_DIR"
    local pinned=()
    [[ "$eff_shared" != "$RUN_TMP_DIR/shared" ]] && pinned+=("shared_dir=$eff_shared")
    [[ "$eff_daemon" != "$RUN_TMP_DIR" ]] && pinned+=("daemon_data_dir=$eff_daemon")
    [[ ${#pinned[@]} -eq 0 ]] && return 0

    log_warn "Pinned path(s): ${pinned[*]}"
    log_warn "  This run is NOT isolated: any other run using the same path will have its"
    log_warn "  registry/wallets wiped at generation and its daemon dirs archived+deleted at the end."
    log_warn "  Drop general.shared_dir / general.daemon_data_dir (and MONEROSIM_* env) to get a per-run /tmp namespace."

    # In use already? Registry/lock/wallet in the shared dir, or daemon dirs
    # under the data dir, mean another run's state is sitting there.
    local in_use=()
    if [[ "$eff_shared" != "$RUN_TMP_DIR/shared" ]] && compgen -G "$eff_shared/*.json" > /dev/null 2>&1; then
        in_use+=("$eff_shared holds $(ls "$eff_shared"/*.json 2>/dev/null | wc -l) registry file(s)")
    fi
    if [[ "$eff_daemon" != "$RUN_TMP_DIR" ]] && compgen -G "$eff_daemon/monero-*" > /dev/null 2>&1; then
        in_use+=("$eff_daemon holds $(ls -d "$eff_daemon"/monero-* 2>/dev/null | wc -l) daemon dir(s)")
    fi
    [[ ${#in_use[@]} -eq 0 ]] && return 0

    if [[ "$ALLOW_SHARED_PATHS" == true ]]; then
        log_warn "Pinned path already in use (${in_use[*]}) — proceeding because of --allow-shared-paths"
        return 0
    fi
    log_err "Pinned path already in use: ${in_use[*]}"
    log_err "Refusing: this run would destroy that state. Remove the pinned path from the config,"
    log_err "or pass --allow-shared-paths if you are sure nothing else is using it."
    rm -f "$RUN_DIR/.owner_pid"; rmdir "$RUN_DIR" 2>/dev/null || true; [[ -n "${SCRATCH_LINK_BASE:-}" ]] && scratch_unlink_run "$RUN_ID" || true
    [[ -n "$DATA_BASE" ]] && rmdir "$DATA_BASE/$RUN_ID" 2>/dev/null || true
    exit 1
}

# The run is over: --finish has nothing left to do here. As long as .shadow_pid
# is there, --finish takes the run, so nothing of its raw data may have been
# deleted: cleanup_tmp_monero calls this first. A failed archive leaves the file.
mark_run_over() {
    rm -f "$RUN_DIR/.shadow_pid"
    [[ -z "$RUN_TMP_DIR" ]] || rm -f "$RUN_TMP_DIR/.shadow_pid"
}

cleanup_tmp_monero() {
    # Always-safe cleanup: removes this run's daemon data dirs regardless of
    # whether the archive step ran. Called from archive_daemon_logs() in the
    # normal path (pass --full there: shared-dir contents were archived, so
    # the whole run dir can go), and standalone from main() in the
    # --no-archive path (daemon dirs only; shared/ kept, matching the old
    # behavior of leaving /tmp/monerosim_shared in place).
    # Skipped entirely with --no-clean so users can dig through raw data.
    local full=false
    [[ "${1:-}" == "--full" ]] && full=true
    # Archived now: the mark a failed first try left in the namespace is out of
    # date. (With a pinned daemon_data_dir the namespace itself stays.)
    [[ -z "$RUN_TMP_DIR" ]] || rm -f "$RUN_TMP_DIR/.keep" || true
    if [[ "$NO_CLEAN" == true ]]; then
        local tmp_size
        tmp_size=$(du -shc "$DAEMON_DATA_BASE"/monero-* 2>/dev/null | tail -1 | cut -f1 || true)
        log_warn "Skipping daemon-dir cleanup (--no-clean). "
        log_warn "${tmp_size:-?} left in $DAEMON_DATA_BASE/monero-*/ for inspection."
        log_warn "Remember to 'rm -rf ${RUN_TMP_DIR:-$DAEMON_DATA_BASE/monero-*}' when you're done."
        # Once this run_sim.sh exits, the kept dir's .owner_pid names a dead
        # process — exactly what the launch-time sweep treats as a crashed
        # run and rm -rf's. Mark it kept so the next launch (any checkout)
        # leaves it alone. Written last, so a run that crashes never
        # hides behind the marker.
        # Under --ramdisk the daemon dirs are elsewhere, the namespace is still ours.
        if [[ -n "$RUN_TMP_DIR" && -d "$RUN_TMP_DIR" ]] \
                && [[ "$DAEMON_DATA_BASE" == "$RUN_TMP_DIR" || -n "${RAMDISK_PATH:-}" ]]; then
            echo "kept by --no-clean: run $RUN_ID, $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$RUN_TMP_DIR/.keep"
        fi
        return
    fi
    log_info "Cleaning up $DAEMON_DATA_BASE/monero-*/ leftovers..."
    local tmp_size
    tmp_size=$(du -shc "$DAEMON_DATA_BASE"/monero-* 2>/dev/null | tail -1 | cut -f1 || true)
    # Before the first delete: --finish must not take what an interrupted
    # clean-up leaves for a run that still has to be archived.
    mark_run_over
    note_ramdisk "run $RUN_ID is over, deleting this failed or was interrupted"
    rm -rf "${DAEMON_DATA_BASE:?}"/monero-* 2>/dev/null || true
    # A ramdisk is this run's alone and goes whole (Cuprate nodes also have a
    # cuprate-<id>/ there), if it is where the archive steps have just read.
    if [[ -n "${RAMDISK_PATH:-}" && "$DAEMON_DATA_BASE" == "$RAMDISK_PATH" ]]; then
        remove_ramdisk "$RAMDISK_PATH"
    fi
    # Namespaced run dir: with --full everything of value has been moved or
    # copied into the archive, so remove the whole per-run dir.
    # (--ramdisk: the daemon dirs were elsewhere, the namespace is still ours.)
    if [[ "$full" == true && -n "$RUN_TMP_DIR" && -d "$RUN_TMP_DIR" ]] \
            && [[ "$DAEMON_DATA_BASE" == "$RUN_TMP_DIR" || -n "${RAMDISK_PATH:-}" ]]; then
        rm -rf "${RUN_TMP_DIR:?}" 2>/dev/null || true
    fi
    log_ok "Freed ~${tmp_size:-0} from $DAEMON_DATA_BASE/monero-*/"
}

archive_daemon_logs() {
    log_info "Archiving daemon logs (monerod bitmonero.log + cuprate file logs)..."

    local logs_dir="$ARCHIVE_DIR/daemon_logs"
    if ! mkdir -p "$logs_dir"; then
        log_err "Could not create $logs_dir; daemon logs left in $DAEMON_DATA_BASE/monero-*/"
        return 1
    fi

    local failed=0
    local count=0
    # bitmonero.log* : the live file and every rotated bitmonero.log-<ts>[.gz]
    # piece. The daemon dirs are deleted after this step, so a piece left
    # behind here is lost.
    for log_file in "$DAEMON_DATA_BASE"/monero-*/bitmonero.log*; do
        [[ -f "$log_file" ]] || continue
        local node_dir
        node_dir=$(dirname "$log_file")
        local node_name
        node_name=$(basename "$node_dir")
        # mv is free within the same filesystem and avoids the 2x disk-space
        # requirement that cp creates. Falls back to copy-then-unlink if the
        # destination is on a different filesystem.
        if ! { mkdir -p "$logs_dir/$node_name" && mv "$log_file" "$logs_dir/$node_name/"; }; then
            log_err "Could not archive $log_file into $logs_dir/$node_name/"
            failed=$((failed + 1))
            continue
        fi
        count=$((count + 1))
    done

    # cuprate nodes don't write bitmonero.log; their tracing file sink lands in
    # <data_dir>/<network>/logs/ (see CupratedImpl [tracing.file]). Collect those
    # into the same per-node daemon_logs/ dir so every node type is first-class.
    local cup_count=0
    for cup_log in "$DAEMON_DATA_BASE"/monero-*/*/logs/*; do
        [[ -f "$cup_log" ]] || continue
        local cup_node_dir cup_node_name
        cup_node_dir=$(dirname "$(dirname "$(dirname "$cup_log")")")
        cup_node_name=$(basename "$cup_node_dir")
        if ! { mkdir -p "$logs_dir/$cup_node_name" && mv "$cup_log" "$logs_dir/$cup_node_name/"; }; then
            log_err "Could not archive $cup_log into $logs_dir/$cup_node_name/"
            failed=$((failed + 1))
            continue
        fi
        cup_count=$((cup_count + 1))
    done

    # Measurement-only peer-list dumps (--peerlist-dump-file, eclipse study).
    # These sit one level deeper than bitmonero.log: monerod resolves the
    # relative dump path against the chain subdir, so a fakechain node writes
    # <data-dir>/fake/peerlist_dump.jsonl. Neither glob above matches that, so
    # before this loop the dumps were destroyed by the cleanup_tmp_monero
    # --full call at the end of archive_results() and the only way to keep
    # them was --no-clean plus a manual copy out of /tmp. Land each one beside
    # that node's bitmonero.log; analysis/eclipse/analyze_peerlist_dumps.py
    # reads this layout directly. The Dandelion++ relay logs
    # (--sim-log-txrelay=txrelay.jsonl, studies/antiproxy/patches/monero-sim-txrelay-log.patch)
    # resolve the same way and are archived the same way.
    # Only the monero-* dirs are searched, not all of $DAEMON_DATA_BASE: that
    # base is normally this run's own /tmp/monerosim-<run_id>/, but a config
    # may point daemon_data_dir at a shared /tmp, and we must never sweep up a
    # concurrent run's dumps. A glob, not find: thousands of dirs do not fit on
    # one command line.
    local dump_count=0 txrelay_count=0
    local dump_file dump_rel dump_node
    for dump_file in "$DAEMON_DATA_BASE"/monero-*/{,*/}{peerlist_dump,txrelay}.jsonl; do
        [[ -f "$dump_file" ]] || continue
        dump_rel=${dump_file#"$DAEMON_DATA_BASE"/}
        dump_node=${dump_rel%%/*}
        [[ "$dump_node" == monero-* ]] || continue
        if ! { mkdir -p "$logs_dir/$dump_node" && mv "$dump_file" "$logs_dir/$dump_node/"; }; then
            log_err "Could not archive $dump_file into $logs_dir/$dump_node/"
            failed=$((failed + 1))
            continue
        fi
        if [[ "$(basename "$dump_file")" == txrelay.jsonl ]]; then
            txrelay_count=$((txrelay_count + 1))
        else
            dump_count=$((dump_count + 1))
        fi
    done

    if [[ $((count + cup_count)) -gt 0 ]]; then
        local total_size
        total_size=$(du -sh "$logs_dir" 2>/dev/null | cut -f1)
        log_ok "Daemon logs: $count monerod (bitmonero.log*) + $cup_count cuprate log file(s) archived ($total_size total)"
    else
        log_warn "No daemon logs found in $DAEMON_DATA_BASE/monero-*/"
    fi
    if [[ $dump_count -gt 0 ]]; then
        log_ok "Peer-list dumps: $dump_count peerlist_dump.jsonl archived into daemon_logs/<node>/"
    fi
    if [[ $txrelay_count -gt 0 ]]; then
        log_ok "Tx relay logs: $txrelay_count txrelay.jsonl archived into daemon_logs/<node>/"
    fi
    # NOTE: the daemon data dirs themselves (blockchain DBs, config, lock
    # files — tens of GB on a 1000-node sim) are cleaned by the
    # cleanup_tmp_monero --full call at the END of archive_results(), after
    # the registry/wallet archiving and summary report have read shared/.
    [[ $failed -eq 0 ]] || return 1
}

archive_transaction_registry() {
    log_info "Archiving transaction registry..."

    local tx_dir="$ARCHIVE_DIR/transaction_registry"
    local failed=0
    if ! mkdir -p "$tx_dir"; then
        log_err "Could not create $tx_dir; registry left in $SHARED_DIR"
        failed=1
    fi

    # Registry JSON (+ lock) files go into transaction_registry/.
    local count=0
    for f in "$SHARED_DIR"/*.json "$SHARED_DIR"/*.lock; do
        [[ -f "$f" ]] || continue
        if ! mv "$f" "$tx_dir/"; then
            log_err "Could not archive $f into $tx_dir/"
            failed=$((failed + 1))
            continue
        fi
        count=$((count + 1))
    done

    if [[ $count -gt 0 ]]; then
        log_ok "Transaction registry: $count files archived"
    else
        log_warn "No registry files found in $SHARED_DIR"
    fi

    # Per-writer transaction ledger (agents/shared_records.py): one
    # append-only <writer_id>.jsonl per writer under transactions/, no
    # lock. Copy the directory as-is, then materialize the legacy
    # transactions.json array for tools that still expect a single array.
    if [[ -d "$SHARED_DIR/transactions" ]]; then
        if ! cp -rT "$SHARED_DIR/transactions" "$tx_dir/transactions"; then     # -T: as for monitoring/
            log_err "Could not copy $SHARED_DIR/transactions to $tx_dir/transactions"
            failed=$((failed + 1))
        else
            local tx_record_count
            if tx_record_count=$(python3 agents/shared_records.py materialize "$SHARED_DIR" transactions "$tx_dir/transactions.json"); then
                log_ok "Transaction ledger: $tx_record_count records materialized from per-writer JSONL"
            else
                log_warn "Failed to materialize transaction ledger from $SHARED_DIR/transactions"
            fi
        fi
    fi

    # Per-agent wallet state (keys, balance, tx history) and ringdb state.
    # Useful for post-run forensics (spin up wallet-rpc against the archived
    # wallet + a preserved daemon, query balances, etc.).
    local wallets_dir="$ARCHIVE_DIR/wallets"
    local ringdbs_dir="$ARCHIVE_DIR/ringdbs"
    local wallet_count=0 ringdb_count=0
    for d in "$SHARED_DIR"/*_wallet; do
        [[ -d "$d" ]] || continue
        if ! { mkdir -p "$wallets_dir" && move_into "$d" "$wallets_dir"; }; then
            log_err "Could not archive $d into $wallets_dir/"
            failed=$((failed + 1))
            continue
        fi
        wallet_count=$((wallet_count + 1))
    done
    for d in "$SHARED_DIR"/*_ringdb; do
        [[ -d "$d" ]] || continue
        if ! { mkdir -p "$ringdbs_dir" && move_into "$d" "$ringdbs_dir"; }; then
            log_err "Could not archive $d into $ringdbs_dir/"
            failed=$((failed + 1))
            continue
        fi
        ringdb_count=$((ringdb_count + 1))
    done
    if [[ $wallet_count -gt 0 || $ringdb_count -gt 0 ]]; then
        log_ok "Wallet state: $wallet_count wallets, $ringdb_count ringdbs archived"
    fi
    [[ $failed -eq 0 ]] || return 1
}

run_analysis() {
    log_info "Running post-simulation analysis..."

    # Only scripts of this checkout run: nothing is looked up outside it.
    local analysis_script=""
    if [[ -f "$SCRIPT_DIR/analyze_scaling_test.sh" ]]; then
        analysis_script="$SCRIPT_DIR/analyze_scaling_test.sh"
    elif [[ -f "$SCRIPT_DIR/scripts/post_run_analysis.sh" ]]; then
        analysis_script="$SCRIPT_DIR/scripts/post_run_analysis.sh"
    fi

    if [[ -n "$analysis_script" ]]; then
        log_info "Running: $analysis_script"
        local rc=0
        if [[ "$analysis_script" == "$SCRIPT_DIR/scripts/post_run_analysis.sh" ]]; then
            # Pass the config path through so analyze_network_connectivity.py's
            # required --config can be wired up instead of skipped.
            bash "$analysis_script" "$CONFIG" "$ARCHIVE_DIR" > "$ARCHIVE_DIR/analysis.log" 2>&1 || rc=$?
        else
            bash "$analysis_script" > "$ARCHIVE_DIR/analysis.log" 2>&1 || rc=$?
        fi
        if [[ $rc -ne 0 ]]; then
            log_warn "Analysis failed (exit $rc); see $ARCHIVE_DIR/analysis.log"
            return 1
        fi
        log_ok "Analysis complete (see $ARCHIVE_DIR/analysis.log)"
    else
        log_warn "No analysis script found (analyze_scaling_test.sh or scripts/post_run_analysis.sh)"
        log_info "Run analysis manually later with: ./scripts/post_run_analysis.sh"
    fi
}

# ============================================================
# Phase 6: Summary
# ============================================================
print_summary() {
    log_step "Phase 6: Summary"

    echo ""
    echo -e "${BOLD}${CYAN}╔══════════════════════════════════════════════════╗${NC}"
    echo -e "${BOLD}${CYAN}║            Simulation Results                     ║${NC}"
    echo -e "${BOLD}${CYAN}╚══════════════════════════════════════════════════╝${NC}"
    echo ""

    # --- Run overview ---
    echo -e "  ${BOLD}Run${NC}"
    echo "  Wall time:    $(format_duration $WALL_DURATION)"
    echo "  Exit code:    $SHADOW_EXIT"

    local archive_size
    archive_size=$(du -sh "$ARCHIVE_DIR" 2>/dev/null | cut -f1)
    echo "  Archive:      $ARCHIVE_DIR ($archive_size)"
    echo ""

    # --- Simulation results from monitor final report ---
    # Prefer the archived copy: the per-run /tmp namespace (incl. shared/)
    # is removed by cleanup_tmp_monero --full before we get here. The
    # shared-dir fallback covers --no-archive, where shared/ is kept.
    local report_file="$ARCHIVE_DIR/monitoring/final_report.json"
    [[ -f "$report_file" ]] || report_file="$SHARED_DIR/monitoring/final_report.json"
    if [[ -f "$report_file" ]]; then
        local sim_results
        sim_results=$(python3 scripts/run_sim_helpers.py print-summary-kv \
            --report "$report_file" 2>/dev/null)

        if [[ -n "$sim_results" ]]; then
            local nodes sync height blocks tx_created tx_in_blocks wallets_funded alerts all_pass
            nodes=$(echo "$sim_results" | grep '^NODES=' | cut -d= -f2)
            sync=$(echo "$sim_results" | grep '^SYNC=' | cut -d= -f2)
            height=$(echo "$sim_results" | grep '^HEIGHT=' | cut -d= -f2)
            blocks=$(echo "$sim_results" | grep '^BLOCKS=' | cut -d= -f2)
            tx_created=$(echo "$sim_results" | grep '^TX_CREATED=' | cut -d= -f2)
            tx_in_blocks=$(echo "$sim_results" | grep '^TX_IN_BLOCKS=' | cut -d= -f2)
            wallets_funded=$(echo "$sim_results" | grep '^WALLETS_FUNDED=' | cut -d= -f2)
            alerts=$(echo "$sim_results" | grep '^ALERTS=' | cut -d= -f2)
            all_pass=$(echo "$sim_results" | grep '^ALL_PASS=' | cut -d= -f2)

            echo -e "  ${BOLD}Network${NC}"
            echo "  Nodes:        $nodes"
            echo "  Sync:         ${sync}%"
            echo "  Block height: $height"
            echo "  Blocks mined: $blocks"
            echo ""

            echo -e "  ${BOLD}Transactions${NC}"
            echo "  Created:      $tx_created"
            echo "  In blocks:    $tx_in_blocks"
            echo "  Wallets funded: $wallets_funded"
            echo ""

            echo -e "  ${BOLD}Health${NC}"
            echo "  Alerts:       $alerts"
            echo ""

            echo -e "  ${BOLD}Success Criteria${NC}"
            echo "$sim_results" | grep '^CRITERIA=' | cut -d= -f2- | while read -r line; do
                if [[ "$line" == *"PASS" ]]; then
                    echo -e "    ${GREEN}$line${NC}"
                else
                    echo -e "    ${YELLOW}$line${NC}"
                fi
            done
            echo ""

            if [[ "$all_pass" == "yes" ]]; then
                echo -e "  ${BOLD}${GREEN}Result: ALL CHECKS PASSED${NC}"
            else
                echo -e "  ${BOLD}${YELLOW}Result: SOME CHECKS FAILED${NC}"
            fi
            echo ""
        fi

        # Block-time analysis (best-effort; never aborts the summary).
        # Reads daemon_logs/monero-miner-001/bitmonero.log from the archive
        # and prints interval stats + a histogram.
        python3 "$SCRIPT_DIR/scripts/block_time_analysis.py" "$ARCHIVE_DIR" \
            2>/dev/null || true
    else
        # No monitor report — fall back to shadow log parsing
        echo -e "  ${DIM}(No simulation monitor report found)${NC}"
        echo ""

        # Try to get basic stats from shadow log (|| true: no matches must
        # not abort the summary under set -euo pipefail)
        local final_height
        final_height=$(grep -oP 'height \K\d+' "$SHADOW_LOG" 2>/dev/null | sort -n | tail -1 || true)
        if [[ -n "$final_height" ]]; then
            echo "  Block height: $final_height (from daemon logs)"
            echo ""
        fi
    fi

    # --- Archive details ---
    echo -e "  ${BOLD}Archive${NC}"
    if [[ -d "$ARCHIVE_DIR/daemon_logs" ]]; then
        local log_count logs_size
        log_count=$(find "$ARCHIVE_DIR/daemon_logs" -name 'bitmonero.log' 2>/dev/null | wc -l)
        logs_size=$(du -sh "$ARCHIVE_DIR/daemon_logs" 2>/dev/null | cut -f1)
        echo "  Daemon logs:  $log_count files ($logs_size)"
    fi
    if [[ -d "$ARCHIVE_DIR/blockchain" ]]; then
        local snap_count snap_size
        snap_count=$(find "$ARCHIVE_DIR/blockchain" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l)
        snap_size=$(du -sh "$ARCHIVE_DIR/blockchain" 2>/dev/null | cut -f1)
        echo "  Blockchain:   $snap_count snapshots ($snap_size)"
    fi
    if [[ -d "$ARCHIVE_DIR/transaction_registry" ]]; then
        local tx_file_count
        tx_file_count=$(find "$ARCHIVE_DIR/transaction_registry" -maxdepth 2 \( -name '*.json' -o -name '*.jsonl' \) 2>/dev/null | wc -l)
        echo "  Tx registry:  $tx_file_count files"
    fi

    local free_kb
    free_kb=$(df -k "$ARCHIVE_DIR" | tail -1 | awk '{print $4}')
    echo "  Disk free:    $(format_kb "$free_kb")"
    echo ""
}

# ============================================================
# Main
# ============================================================
main() {
    echo -e "${BOLD}${CYAN}"
    echo "╔══════════════════════════════════════╗"
    echo "║      MoneroSim Simulation Runner     ║"
    echo "╚══════════════════════════════════════╝"
    echo -e "${NC}"

    install_signal_traps
    if [[ -n "$FINISH_DIR" ]]; then
        finish_run
        return
    fi

    if [[ "$PREFLIGHT_ONLY" == true ]]; then
        # Skip sweep_orphan_ramdisks too — it could delete a ramdisk used
        # by another in-flight run if its lsof check races.
        preflight_checks
        log_ok "Preflight complete (--preflight-only). Exiting without touching shadow.data, /tmp, or spawning shadow."
        exit 0
    fi

    sweep_orphan_ramdisks
    preflight_checks
    setup_ramdisk
    setup_daemon_stdout
    warn_log_rotation
    build_and_generate
    run_simulation
    end_of_run
}

# Everything after Shadow has exited: archive (or the --no-archive cleanup),
# summary, exit status. Shared by a normal run and --finish.
end_of_run() {
    if [[ "$NO_ARCHIVE" == true ]]; then
        log_step "Phase 5: Archive skipped (--no-archive)"
        log_warn "shadow.data/, daemon bitmonero.log files, peerlist_dump.jsonl,"
        log_warn "blockchain snapshots, monitoring data, and summary.txt are NOT"
        log_warn "being preserved. Pair with --no-clean to keep them in \$DAEMON_DATA_BASE."
        log_warn "Pre-run artifacts (input_config.yaml, shadow_agents.yaml,"
        log_warn "monerosim.log, shadow_run.log, build.log, memory_samples.csv)"
        log_warn "remain in $ARCHIVE_DIR."
        if [[ "$NO_CLEAN" == true ]]; then
            log_warn "shadow.data is being kept for inspection under $RUN_DIR (--no-clean)"
            if [[ "$DATA_DIR" != "$RUN_DIR/shadow.data" ]]; then
                log_warn "(and the scratch path $DATA_DIR)"
            fi
        else
            rm -rf "${RUN_DIR:?}/shadow.data"
            if [[ "$DATA_DIR" != "$RUN_DIR/shadow.data" && -d "$DATA_DIR" ]]; then
                rm -rf "${DATA_DIR:?}"
                rmdir "$(dirname "$DATA_DIR")" 2>/dev/null || true
            fi
        fi
        cleanup_tmp_monero  # internally respects --no-clean
        # The namespace stays (shared/). Mark why, so the next launch does not
        # report an ended run as "never archived".
        if [[ -n "$RUN_TMP_DIR" && -d "$RUN_TMP_DIR" ]]; then
            echo "kept by --no-archive: run $RUN_ID, $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$RUN_TMP_DIR/.no_archive" || true
        fi
    else
        archive_results
    fi
    # Before the summary, so that a Ctrl-C during it does not leave an archived
    # run asking for --finish. After a failed archive --finish can try again.
    [[ "${ARCHIVE_FAILED:-false}" == true ]] || mark_run_over

    # "|| true": the summary is only for show. One that trips over an odd report
    # must not cost the lines below, or decide the exit status.
    print_summary || true
    report_kept_ramdisk

    # Propagate simulation failure to the caller. run_sim.sh previously warned
    # about a non-zero Shadow exit and then fell off the end returning 0, so
    # setup.sh's `if ./run_sim.sh ...` printed "Test simulation completed
    # successfully" after a SIGABRT, and CI or any automation saw a pass.
    if [[ "${SIM_FAILED:-false}" == true ]]; then
        exit 1
    fi
    # Archiving failed (full disk, unwritable --archive-dir): the data was left where it was.
    if [[ "${ARCHIVE_FAILED:-false}" == true ]]; then
        exit 1
    fi
}

# --finish <run_dir>: take over a run whose run_sim.sh is gone. Wait for its
# Shadow (.shadow_pid, start time checked) to exit, then end_of_run with the
# paths and options the run recorded in shadow_output/run_env.sh.
finish_run() {
    local dir="$FINISH_DIR" env_file line shadow_was_running=false
    [[ -d "$dir" ]] || { log_err "--finish: not a directory: $dir"; exit 2; }
    dir=$(readlink -f "$dir")
    env_file="$dir/shadow_output/run_env.sh"

    if run_dir_owner_is_live "$dir"; then
        read -r line < "$dir/.owner_pid"
        log_err "--finish: this run's run_sim.sh is still alive (pid ${line%% *}); it will archive the run itself."
        exit 1
    fi
    # .shadow_pid too: summary.txt is written before the last archive steps.
    if [[ -f "$dir/summary.txt" && ! -f "$dir/.shadow_pid" ]]; then
        log_err "--finish: $dir is already archived (summary.txt exists)."
        exit 1
    fi
    if [[ ! -f "$dir/.shadow_pid" ]] && grep -q '^MONEROSIM_NO_ARCHIVE="true"' "$env_file" 2>/dev/null; then
        # end_of_run removed .shadow_pid: the run ended, and --no-archive kept nothing to archive.
        line=$(grep -oPm1 '^MONEROSIM_RUN_TMP_DIR="\K[^"]+' "$env_file" || true)
        log_err "--finish: this run already ended with --no-archive: there is nothing to finish."
        if [[ -n "$line" && -d "$line" ]]; then
            log_err "  Its /tmp namespace $line (shared/) was kept on purpose. Remove it with"
            log_err "  scripts/sweep_stale_runs.sh --delete (lists first without --delete), or rm -rf it."
        fi
        exit 1
    fi
    if [[ ! -f "$dir/.shadow_pid" ]]; then
        log_err "--finish: no .shadow_pid in $dir: the run never started Shadow, was already finished, or was started by a run_sim.sh from before --finish existed."
        exit 1
    fi
    # "<pid> <starttime>" or nothing: with one token missing or malformed
    # (a full disk at launch leaves the file empty) there is no telling
    # whether that Shadow still runs, and archiving under a live Shadow
    # deletes its daemons' files.
    if ! [[ "$(cat "$dir/.shadow_pid" 2>/dev/null)" =~ ^[0-9]+\ [0-9]+$ ]]; then
        log_err "--finish: $dir/.shadow_pid is empty or malformed (expected '<pid> <starttime>'):"
        log_err "  cannot tell whether this run's Shadow is still running, so nothing was archived."
        log_err "  Once you are sure it has exited (./scripts/check_sim.sh $dir), write '0 0' into that file and run --finish again."
        exit 1
    fi
    # shellcheck source=/dev/null
    [[ -f "$env_file" ]] && source "$env_file"
    if [[ -z "${MONEROSIM_START_TIME:-}" || -z "${MONEROSIM_RUN_ID:-}" ]]; then
        log_err "--finish: $env_file is missing or does not record the run's options."
        exit 1
    fi

    RUN_DIR="$dir"; ARCHIVE_DIR="$dir"
    RUN_ID="$MONEROSIM_RUN_ID"
    RUN_NAME="$MONEROSIM_RUN_NAME"
    DATA_DIR="$MONEROSIM_SHADOW_DATA_DIR"
    SHADOW_OUTPUT="$dir/shadow_output"
    DAEMON_DATA_BASE="$MONEROSIM_DAEMON_DATA_DIR"
    SHARED_DIR="$MONEROSIM_SHARED_DIR"
    RUN_TMP_DIR="$MONEROSIM_RUN_TMP_DIR"
    SHADOW_LOG="$dir/shadow_run.log"
    CONFIG="$dir/input_config.yaml"
    START_TIME="$MONEROSIM_START_TIME"
    STOP_TIME_SECS="${MONEROSIM_STOP_TIME_SECS:-0}"
    NO_ARCHIVE="${MONEROSIM_NO_ARCHIVE:-false}"
    NO_CLEAN="${MONEROSIM_NO_CLEAN:-false}"
    RUN_ANALYZE="${MONEROSIM_RUN_ANALYZE:-false}"
    BLOCKCHAIN_ARCHIVE_PCT="${MONEROSIM_BLOCKCHAIN_ARCHIVE_PCT:-}"
    RAMDISK_PATH="${MONEROSIM_RAMDISK_PATH:-}"
    export MONEROSIM_RUN_DIR="$RUN_DIR"
    # The daemons' logs and chain data are what there is to archive. Without
    # them a "finished" run would read complete and hold nothing.
    if [[ -n "$RAMDISK_PATH" ]] && ! compgen -G "$RAMDISK_PATH/monero-*" > /dev/null; then
        log_err "--finish: the data in this run's ramdisk $RAMDISK_PATH is gone (a reboot empties it, and so can a full logout): no daemon logs or chain data are left."
        log_err "  Nothing was archived. What is left of the run: $dir and ${RUN_TMP_DIR:-<no /tmp namespace>}"
        exit 1
    fi
    if [[ ! -d "$DAEMON_DATA_BASE" ]]; then
        log_err "--finish: this run's daemon data dir $DAEMON_DATA_BASE is missing: there are no daemon logs or chain data to archive."
        log_err "  Nothing was archived. What is left of the run: $dir"
        exit 1
    fi
    read -r SHADOW_PID SHADOW_START < "$dir/.shadow_pid"

    # This process owns the run now: other tools see it live through
    # .owner_pid, and a second --finish refuses.
    write_owner_pid "$dir/.owner_pid"
    [[ -n "$RUN_TMP_DIR" && -f "$RUN_TMP_DIR/.owner_pid" ]] && write_owner_pid "$RUN_TMP_DIR/.owner_pid"

    log_step "Finishing run $RUN_ID"
    if shadow_is_running; then
        shadow_was_running=true
        log_info "Waiting for Shadow (PID $SHADOW_PID) to exit. Follow it with: tail -f $SHADOW_LOG"
        while shadow_is_running; do
            sleep 2
        done
    fi
    # Wall time ends when Shadow did: now if we watched it go, else the last
    # write to its log.
    END_TIME=$(date +%s)
    if [[ "$shadow_was_running" != true ]]; then
        END_TIME=$(stat -c %Y "$SHADOW_LOG" 2>/dev/null || echo "$END_TIME")
    fi
    # Shadow was not this process's child, so its exit status is not ours to
    # collect. Shadow's own last line settles success; a log that reached the
    # end of the simulation otherwise means its usual exit 1 (processes still
    # running at stop time); anything else is a failure of unknown status.
    if tail -n 5 "$SHADOW_LOG" 2>/dev/null | grep -q '^\*\* Shadow completed successfully'; then
        SHADOW_EXIT=0
    elif grep -q "Finished simulation\|managed processes in unexpected final state" "$SHADOW_LOG" 2>/dev/null; then
        SHADOW_EXIT=1
    else
        SHADOW_EXIT=-1
        log_warn "Shadow's exit status is unknown (it was not this process's child) and its log does not reach the end of the simulation: recorded as -1."
    fi
    report_simulation_end
    end_of_run
}

main
