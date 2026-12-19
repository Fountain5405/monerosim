#!/bin/bash
# check_sim.sh - Quick status check for a MoneroSim simulation
#
# Usage: ./check_sim.sh [RUN_DIR]
#
# RUN_DIR resolves as: explicit argument > $MONEROSIM_RUN_DIR > newest under
# archived_runs/ ($MONEROSIM_ARCHIVE_BASE). A shadow.data/ path is accepted
# too. The chosen run is echoed as "run: <dir> (live|failed|complete|incomplete)".
# Daemon logs come from <run>/daemon_logs/ (archived) or the live /tmp
# namespace breadcrumbed in <run>/shadow_output/run_env.sh.

# Status checker: -e omitted so individual diagnostic checks (grep, ps,
# wc) can fail without aborting the dashboard.
set -uo pipefail

# Activate the virtual environment if not already active
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
if [[ -z "${VIRTUAL_ENV:-}" ]] && [[ -f "$PROJECT_ROOT/venv/bin/activate" ]]; then
    source "$PROJECT_ROOT/venv/bin/activate"
fi

# Colors + shared logging vocabulary
source "$(dirname "${BASH_SOURCE[0]}")/log_lib.sh"

SIM_EPOCH=946684800  # 2000-01-01 00:00:00 UTC (Shadow epoch)

# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"

# ============================================================
# Resolve the run directory
# ============================================================
ARG="${1:-}"
if [[ -n "$ARG" && -d "$ARG/hosts" && "$(basename "$(readlink -f "$ARG")")" == "shadow.data" ]]; then
    ARG="$(dirname "$(readlink -f "$ARG")")"
fi
RUN_DIR=$(resolve_run_dir "$ARG") || {
    log_info "Pass a run directory:  $0 archived_runs/<run_id>"
    exit 2
}
RUN_STATE=$(run_dir_state "$RUN_DIR")
LOG_SOURCE="$RUN_STATE"

# Breadcrumbs written by run_sim.sh (absent for hand-run Shadow invocations).
if [[ -f "$RUN_DIR/shadow_output/run_env.sh" ]]; then
    # shellcheck source=/dev/null
    source "$RUN_DIR/shadow_output/run_env.sh"
fi
SHADOW_DATA_DIR="${MONEROSIM_SHADOW_DATA_DIR:-$RUN_DIR/shadow.data}"
[[ -d "$SHADOW_DATA_DIR/hosts" ]] || SHADOW_DATA_DIR="$RUN_DIR/shadow.data"
HOSTS_DIR="$SHADOW_DATA_DIR/hosts"
if [[ "$RUN_STATE" == failed ]]; then
    log_err "Run failed before Shadow started: $(cat "$RUN_DIR/.failed_before_launch" 2>/dev/null)"
    log_info "Its build.log and monerosim.log are in $RUN_DIR; the directory can be deleted."
    exit 1
fi
if [[ ! -d "$HOSTS_DIR" ]]; then
    log_err "No shadow.data/hosts under $RUN_DIR (not started yet, pruned, or --no-archive)"
    exit 1
fi
HOSTS_DIR=$(readlink -f "$HOSTS_DIR")

# Daemon logs: archived copy, else the live namespace, else legacy /tmp.
if [[ -d "$RUN_DIR/daemon_logs" ]]; then
    DAEMON_DATA_BASE="$RUN_DIR/daemon_logs"
else
    DAEMON_DATA_BASE="${MONEROSIM_DAEMON_DATA_DIR:-/tmp}"
fi

CONFIG_FILE=""
[[ -f "$RUN_DIR/input_config.yaml" ]] && CONFIG_FILE=$(readlink -f "$RUN_DIR/input_config.yaml")

# THIS run's Shadow process (runs are concurrent: never "any shadow on the box").
# .shadow_pid (written by run_sim.sh at launch, start time checked) names it.
# Runs without one (hand-run Shadow, older run_sim.sh): match the argv, with
# anything between "shadow" and "-d" (run_sim.sh puts --parallelism N or
# --use-cpu-pinning false there).
SHADOW_PID=$(run_dir_shadow_pid "$RUN_DIR" || true)
if [[ -z "$SHADOW_PID" ]]; then
    SHADOW_PID=$(pgrep -u "$(id -u)" -f -- "shadow .*-d $SHADOW_DATA_DIR " 2>/dev/null | head -1 || true)
fi

# ============================================================
# Parse config for timeline milestones (if available)
# ============================================================
# Returns timeline as shell variables: DURATION_H, ACTIVITY_START_H, etc.
TIMELINE_INFO=""
if [ -n "$CONFIG_FILE" ]; then
    TIMELINE_INFO=$(python3 -c "
import yaml, sys
try:
    with open('$CONFIG_FILE') as f:
        cfg = yaml.safe_load(f)
    meta = cfg.get('metadata', {})
    timing = meta.get('timing', {})
    upgrade = meta.get('upgrade', {})
    general = cfg.get('general', {})
    agents_meta = meta.get('agents', {})

    # Duration
    dur_s = timing.get('duration_s', 0)
    if not dur_s:
        stop = general.get('stop_time', '')
        if isinstance(stop, str) and stop.endswith('h'):
            dur_s = float(stop.rstrip('h')) * 3600
    dur_h = dur_s / 3600 if dur_s else 0

    # Activity start
    act_s = timing.get('activity_start_s', 0)
    act_h = act_s / 3600 if act_s else 0

    # Bootstrap end
    boot_s = timing.get('bootstrap_end_s', 0)
    boot_h = boot_s / 3600 if boot_s else 0

    # Upgrade
    upg_start_s = upgrade.get('start_s', 0)
    upg_start_h = upg_start_s / 3600 if upg_start_s else 0
    upg_end_s = upgrade.get('complete_s', 0)
    upg_end_h = upg_end_s / 3600 if upg_end_s else 0

    # Agent counts
    n_miners = agents_meta.get('miners', 0)
    n_users = agents_meta.get('users', 0)
    n_total = agents_meta.get('total', 0)

    # Scenario
    scenario = meta.get('scenario', 'unknown')

    print(f'DURATION_H={dur_h:.1f}')
    print(f'ACTIVITY_START_H={act_h:.1f}')
    print(f'BOOTSTRAP_END_H={boot_h:.1f}')
    print(f'UPGRADE_START_H={upg_start_h:.1f}')
    print(f'UPGRADE_END_H={upg_end_h:.1f}')
    print(f'CFG_MINERS={n_miners}')
    print(f'CFG_USERS={n_users}')
    print(f'CFG_TOTAL={n_total}')
    print(f'SCENARIO={scenario}')
except Exception as e:
    print(f'# config parse error: {e}', file=sys.stderr)
" 2>/dev/null || true)
    eval "$TIMELINE_INFO" 2>/dev/null || true
fi

# ============================================================
# Process Status
# ============================================================
log_header "Process Status"
if [ -n "$SHADOW_PID" ]; then
    log_ok "Shadow running (PID $SHADOW_PID)"
    ELAPSED=$(ps -o etime= -p "$SHADOW_PID" 2>/dev/null | xargs)
    log_info "Wall-clock elapsed: ${ELAPSED:-unknown}"
    if ! run_dir_owner_is_live "$RUN_DIR" && [[ -f "$RUN_DIR/.shadow_pid" ]]; then
        log_warn "This run's run_sim.sh is gone. Archive the run when Shadow exits with: ./run_sim.sh --finish $RUN_DIR"
    fi
elif [[ "$RUN_STATE" == "live" ]]; then
    log_warn "run_sim.sh is alive (pid $(cat "$RUN_DIR/.owner_pid" | awk '{print $1}')) but no Shadow process for this run (starting up or archiving?)"
else
    log_info "Viewing $RUN_STATE run"
fi
log_info "Run dir:   $RUN_DIR ($RUN_STATE)"
log_info "Hosts dir: $HOSTS_DIR ($LOG_SOURCE)"
if [ -n "$CONFIG_FILE" ]; then
    log_info "Config: $CONFIG_FILE"
    if [ -n "${SCENARIO:-}" ]; then
        log_info "Scenario: $SCENARIO | Config agents: ${CFG_MINERS:-?} miners + ${CFG_USERS:-?} users = ${CFG_TOTAL:-?}"
    fi
fi

# ============================================================
# Simulation Time & Phase
# ============================================================
log_header "Simulation Time"

# Get sim time from daemon logs (bitmonero.log) or legacy shadow.data stdout files.
SIM_HOURS=""
LATEST_TS=""

_sample_logs=()
# Try bitmonero.log files first (new format)
for f in "$DAEMON_DATA_BASE"/monero-miner-0*/bitmonero.log; do
    [ -s "$f" ] && _sample_logs+=("$f")
    [ "${#_sample_logs[@]}" -ge 2 ] && break
done
# Also sample a user daemon log
for f in "$DAEMON_DATA_BASE"/monero-user-0*/bitmonero.log; do
    [ -s "$f" ] && _sample_logs+=("$f") && break
done

# Fallback to legacy shadow.data stdout
if [ "${#_sample_logs[@]}" -eq 0 ]; then
    for d in "$HOSTS_DIR"/miner-0*/; do
        [ -d "$d" ] || continue
        for f in "$d"/bash.*.stdout; do
            [ -s "$f" ] && _sample_logs+=("$f") && break
        done
        [ "${#_sample_logs[@]}" -ge 2 ] && break
    done
fi

if [ "${#_sample_logs[@]}" -gt 0 ]; then
    # Get the last timestamp from each sample log, then pick the max
    LATEST_TS=$(
        for _sl in "${_sample_logs[@]}"; do
            grep -oE "2000-01-[0-9]+ [0-9]+:[0-9]+:[0-9]+" "$_sl" 2>/dev/null | tail -1
        done | sort | tail -1
    )
fi

if [ -n "$LATEST_TS" ]; then
    SIM_HOURS=$(python3 -c "
from datetime import datetime
dt = datetime.strptime('$LATEST_TS', '%Y-%m-%d %H:%M:%S')
epoch = datetime(2000, 1, 1)
print(f'{(dt - epoch).total_seconds() / 3600:.2f}')
" 2>/dev/null || true)
    log_info "Sim time: $LATEST_TS (${SIM_HOURS}h)"
else
    log_warn "No timestamps found in agent logs"
fi

# Phase detection (uses config timeline if available)
if [ -n "$SIM_HOURS" ] && [ -n "$TIMELINE_INFO" ]; then
    PHASE=$(python3 -c "
hours = $SIM_HOURS
dur = ${DURATION_H:-0}
act = ${ACTIVITY_START_H:-0}
boot = ${BOOTSTRAP_END_H:-0}
upg_start = ${UPGRADE_START_H:-0}
upg_end = ${UPGRADE_END_H:-0}

# Build phase list from config milestones
if dur > 0 and hours >= dur:
    print('Simulation complete')
elif upg_end > 0 and hours >= upg_end:
    print('Post-upgrade observation')
elif upg_start > 0 and hours >= upg_start:
    print('UPGRADE IN PROGRESS')
elif act > 0 and hours >= act:
    if upg_start > 0:
        print('User activity (pre-upgrade)')
    else:
        print('User activity')
elif boot > 0 and hours >= boot:
    print('Distributor funding / pre-activity')
elif hours >= 1:
    print('Bootstrap / agents starting')
else:
    print('Initializing')
" 2>/dev/null || echo "unknown")
    log_info "Phase:      $PHASE"
fi

# ============================================================
# Discover agent types by scanning host directories
# ============================================================
# We identify miners, users, distributor, monitor by checking log content
MINER_DIRS=()
USER_DIRS=()
DIST_DIR=""
MONITOR_DIR=""

for d in "$HOSTS_DIR"/*/; do
    name=$(basename "$d")
    case "$name" in
        miner-0*|miner-1*|miner-2*|miner-3*|miner-4*|miner-5*|miner-6*|miner-7*|miner-8*|miner-9*)
            MINER_DIRS+=("$d") ;;
        miner-distributor*)
            DIST_DIR="$d" ;;
        simulation-monitor*)
            MONITOR_DIR="$d" ;;
        user-*|regular-*|node-*)
            USER_DIRS+=("$d") ;;
        dnsserver*) ;;  # skip
        *)
            # Unknown host type - could be a user or custom agent
            # Check if it has a Python agent log with RegularUser
            for f in "$d"/bash.*.stdout; do
                if grep -q "RegularUserAgent\|regular_user" "$f" 2>/dev/null; then
                    USER_DIRS+=("$d")
                    break
                elif grep -q "AutonomousMiner\|autonomous_miner" "$f" 2>/dev/null; then
                    MINER_DIRS+=("$d")
                    break
                fi
            done
            ;;
    esac
done

NUM_MINERS=${#MINER_DIRS[@]}
NUM_USERS=${#USER_DIRS[@]}

# ============================================================
# Miners
# ============================================================
log_header "Miners ($NUM_MINERS)"
for miner_dir in "${MINER_DIRS[@]}"; do
    miner=$(basename "$miner_dir")
    # Find the mining agent log by content
    agent_log=""
    for f in "$miner_dir"/bash.*.stdout; do
        if grep -q "New height\|AutonomousMiner" "$f" 2>/dev/null; then
            agent_log="$f"
            break
        fi
    done
    if [ -n "$agent_log" ]; then
        last_height=$(grep -oE "New height: [0-9]+" "$agent_log" 2>/dev/null | awk '{print $3}' | tail -1)
        if [ -n "$last_height" ]; then
            log_ok "$miner: height $last_height"
        else
            log_info "$miner: active (no height yet)"
        fi
    else
        log_info "$miner: no agent log"
    fi
done

# ============================================================
# Miner Distributor
# ============================================================
log_header "Miner Distributor"
if [ -n "$DIST_DIR" ] && [ -d "$DIST_DIR" ]; then
    DIST_LOG=""
    for f in "$DIST_DIR"/bash.*.stdout; do
        if [ -s "$f" ] && grep -q "distributor\|MinerDistributor\|Batch\|funding" "$f" 2>/dev/null; then
            DIST_LOG="$f"
            break
        fi
    done
    if [ -n "$DIST_LOG" ]; then
        BATCHES_OK=$(grep -c "Batch transaction sent successfully\|batch.*success" "$DIST_LOG" 2>/dev/null || true)
        BATCHES_FAIL=$(grep -c "Batch.*failed\|Failed to send batch\|real output" "$DIST_LOG" 2>/dev/null || true)
        LAST_TS=$(grep -oE "2000-01-[0-9]+ [0-9]+:[0-9]+:[0-9]+" "$DIST_LOG" 2>/dev/null | tail -1)
        log_ok "Active (last: ${LAST_TS:-unknown})"
        log_info "Successful batches: ${BATCHES_OK:-0} | Failed: ${BATCHES_FAIL:-0}"
    else
        log_warn "Not started yet (no agent log with content)"
    fi
else
    log_info "No miner-distributor host found"
fi

# ============================================================
# User Transactions
# ============================================================
log_header "User Transactions ($NUM_USERS users)"
if [ "$NUM_USERS" -gt 0 ]; then
    # Auto-detect the agent log filename by sampling the first user
    FIRST_USER="${USER_DIRS[0]}"
    AGENT_FILE=""
    for f in "$FIRST_USER"/bash.*.stdout; do
        if grep -q "RegularUserAgent\|regular_user\|UserAgent" "$f" 2>/dev/null; then
            AGENT_FILE=$(basename "$f")
            break
        fi
    done

    if [ -z "$AGENT_FILE" ]; then
        log_warn "Could not identify user agent log file (users may not have started)"
    else
        log_info "Agent log file: $AGENT_FILE"
        echo ""

        USERS_SENT=$(grep -rl "Sent transaction:" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        USERS_REAL_OUTPUT=$(grep -rl "real output" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        USERS_TIMEOUT=$(grep -rl "Read timed out" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        USERS_RING_SIZE=$(grep -rl "ring size" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        USERS_NOT_ENOUGH=$(grep -rl "not enough.*money" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)

        if [ "$USERS_SENT" -gt 0 ]; then
            log_ok "Users who sent >= 1 tx:        $USERS_SENT / $NUM_USERS"
        else
            log_info "Users who sent >= 1 tx:        $USERS_SENT / $NUM_USERS"
        fi
        [ "$USERS_REAL_OUTPUT" -gt 0 ] && log_warn "Users with 'real output' err:  $USERS_REAL_OUTPUT"
        [ "$USERS_TIMEOUT" -gt 0 ]     && err  "Users with timeout errors:     $USERS_TIMEOUT"
        [ "$USERS_RING_SIZE" -gt 0 ]   && err  "Users with ring size errors:   $USERS_RING_SIZE"
        [ "$USERS_NOT_ENOUGH" -gt 0 ]  && log_warn "Users with 'not enough money': $USERS_NOT_ENOUGH"

        TOTAL_SENT=$(grep -rh "Sent transaction:" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        TOTAL_FAILED=$(grep -rh "Failed to send" "$HOSTS_DIR"/user-*/"$AGENT_FILE" 2>/dev/null | wc -l)
        echo ""
        log_info "Total sent: $TOTAL_SENT | Total failed: $TOTAL_FAILED"
    fi
else
    log_info "No user hosts found"
fi

# ============================================================
# Chain Health (scan miner daemon logs)
# ============================================================
log_header "Chain Health"
if [ "$NUM_MINERS" -gt 0 ]; then
    ALT_BLOCKS=0
    REORGS=0
    for miner_dir in "${MINER_DIRS[@]}"; do
        miner_name=$(basename "$miner_dir")
        # Try bitmonero.log first (new format), then legacy bash.*.stdout
        daemon_log="$DAEMON_DATA_BASE/monero-${miner_name}/bitmonero.log"
        if [ ! -s "$daemon_log" ]; then
            daemon_log=""
            for f in "$miner_dir"/bash.*.stdout; do
                if [ -s "$f" ] && grep -q "BLOCK SUCCESSFULLY ADDED\|net.p2p\|Synced\|blockchain" "$f" 2>/dev/null; then
                    daemon_log="$f"
                    break
                fi
            done
        fi
        if [ -n "$daemon_log" ]; then
            cnt=$(grep -c "ALTERNATIVE" "$daemon_log" 2>/dev/null || true)
            ALT_BLOCKS=$((ALT_BLOCKS + ${cnt:-0}))
            cnt=$(grep -c "REORGANIZE" "$daemon_log" 2>/dev/null || true)
            REORGS=$((REORGS + ${cnt:-0}))
        fi
    done
    [ "$REORGS" -gt 0 ]     && err  "Chain reorgs (miners): $REORGS"
    [ "$ALT_BLOCKS" -gt 0 ] && log_warn "Alternative blocks (miners): $ALT_BLOCKS"
    [ "$REORGS" -eq 0 ] && [ "$ALT_BLOCKS" -eq 0 ] && log_ok "No forks detected in miner logs"
else
    log_info "No miner hosts to check"
fi

# ============================================================
# Resources
# ============================================================
log_header "Resources"
if [ -n "${RUN_DIR:-}" ]; then
    MEM_FILE="$RUN_DIR/memory_samples.csv"
    if [ -f "$MEM_FILE" ] && [ -s "$MEM_FILE" ]; then
        log_info "Memory samples: $(head -1 "$MEM_FILE")"
        log_info "Latest:         $(tail -1 "$MEM_FILE")"
    fi
    MEM_STATUS_FILE="$RUN_DIR/memory_status"
    if [ -s "$MEM_STATUS_FILE" ]; then
        # One line per active condition, most severe first: show them all.
        while IFS= read -r MEM_STATUS; do
            case "${MEM_STATUS%%|*}" in
                critical) log_err "MEMORY CRITICAL: ${MEM_STATUS#*|}" ;;
                warn)     log_warn "Memory warning: ${MEM_STATUS#*|}" ;;
                stalled)  log_err "SIM STALLED: ${MEM_STATUS#*|}" ;;
                disk)     log_err "DISK LOW: ${MEM_STATUS#*|}" ;;
            esac
        done < "$MEM_STATUS_FILE"
    fi
    if [ -s "$RUN_DIR/memory_alerts.log" ]; then
        log_warn "Memory alerts ($(wc -l < "$RUN_DIR/memory_alerts.log") total), latest 3:"
        tail -3 "$RUN_DIR/memory_alerts.log" | sed 's/^/    /'
    fi
fi
if [ -n "${SHADOW_PID:-}" ]; then
    RSS=$(ps -o rss= -p "$SHADOW_PID" 2>/dev/null | xargs || true)
    if [ -n "${RSS:-}" ]; then
        RSS_GB=$(python3 -c "print(f'{int($RSS) / 1048576:.1f}')" 2>/dev/null || echo "?")
        log_info "Shadow RSS: ${RSS_GB} GB"
    fi
fi

# ============================================================
# Footer
# ============================================================
echo ""
SCRIPT_DIR=$(dirname "$(readlink -f "$0")")
REPO_ROOT=$(dirname "$SCRIPT_DIR")
echo -e "${DIM}For detailed log analysis (ad-hoc, unmaintained):${NC}"
echo -e "${DIM}  PYTHONPATH=$REPO_ROOT python3 $REPO_ROOT/attic/log_processor.py --base-dir $HOSTS_DIR --chunk \"3,500\" --dry-run --max-workers 4${NC}"
echo ""
