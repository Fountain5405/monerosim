#!/usr/bin/env bash
#
# Hermetic test for scripts/scaling_sweep.sh leftover cleanup.
# Starts fake processes of its own whose argv names fake run paths, checks that
# only the one matching a run is selected and signalled, then kills its fakes.
# Never signals anything it did not start.
#
# Usage: scripts/test_scaling_sweep_cleanup.sh
#        SWEEP_SCRIPT=<path> scripts/test_scaling_sweep_cleanup.sh   # alternate script

set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SWEEP_SCRIPT="${SWEEP_SCRIPT:-$HERE/scaling_sweep.sh}"

FAKES=()
TMP=$(mktemp -d) || { echo "mktemp failed" >&2; exit 1; }
FINISHED=0
cleanup() {
    local p
    for p in "${FAKES[@]}"; do kill -KILL "$p" 2>/dev/null || true; done
    rm -rf "${TMP:?}"
    # Guards against a sourced script that exits early: no FINISHED, no pass.
    [[ "$FINISHED" == 1 ]] || { echo "FAIL: test did not run to completion" >&2; exit 1; }
}
trap cleanup EXIT

fails=0
check() {  # check <description> <expected> <actual>
    if [[ "$2" == "$3" ]]; then echo "ok   - $1"; else echo "FAIL - $1 (expected '$2', got '$3')"; fails=$((fails + 1)); fi
}

# shellcheck disable=SC1090
source "$SWEEP_SCRIPT" >/dev/null
declare -F sweep_find_leftovers >/dev/null || { echo "FAIL: sweep_find_leftovers is not defined in $SWEEP_SCRIPT" >&2; exit 1; }
declare -F sweep_cleanup_run >/dev/null || { echo "FAIL: sweep_cleanup_run is not defined in $SWEEP_SCRIPT" >&2; exit 1; }

spawn() {  # spawn <argv0> [args...]: sets SPAWNED to the pid of a stand-in whose argv is exactly that
    bash -c 'a=$1; shift; exec -a "$a" python3 -c "import time; time.sleep(300)" "$@"' x "$@" &
    SPAWNED=$!
    FAKES+=("$SPAWNED"); disown "$SPAWNED"
    local i
    for (( i = 0; i < 50; i++ )); do   # wait for the exec to replace the bash -c cmdline
        [[ "$(tr '\0' ' ' < "/proc/$SPAWNED/cmdline" 2>/dev/null)" == "$1 -c "* ]] && return
        sleep 0.1
    done
}

alive() { kill -0 "$1" 2>/dev/null && [[ "$(cat "/proc/$1/stat" 2>/dev/null | awk '{print $3}')" != Z ]] && echo yes || echo no; }

A="$TMP/fake/a"; B="$TMP/fake/b"; A10="$TMP/fake/a10"
spawn shadow -d "$A/shadow.data"; PA=$SPAWNED
spawn shadow -d "$B/shadow.data"; PB=$SPAWNED
spawn shadow -d "$A10/shadow.data"; PA10=$SPAWNED   # shares a prefix with A

check "selects only the process naming run A" "$PA" "$(sweep_find_leftovers "$A/shadow.data")"
check "selects only the process naming run B" "$PB" "$(sweep_find_leftovers "$B/shadow.data")"
check "a path is not matched as a prefix of a longer one" "$PA10" "$(sweep_find_leftovers "$A10/shadow.data")"
check "unknown path selects nothing" "" "$(sweep_find_leftovers "$TMP/fake/none/shadow.data")"
check "empty and / selects nothing" "" "$(sweep_find_leftovers "" "/")"
check "regex characters in a path are literal" "" "$(sweep_find_leftovers "$TMP/fake/.")"

# Only the run's own kinds of process are selected, whatever else names its paths (N-3).
C="$TMP/fake/c"; mkdir -p "$C/shadow.data"; : > "$C/shadow.data/log"
tail -f "$C/shadow.data/log" & TAIL=$!; FAKES+=("$TAIL"); disown "$TAIL"
spawn less "$C/shadow.data/log"; PLESS=$SPAWNED
spawn python3 analyze.py "$C/shadow.data"; PANA=$SPAWNED
spawn /usr/local/bin/shadow -d "$C/shadow.data"; PSH=$SPAWNED
spawn monerod-sim --data-dir="$C/shadow.data/monero-a"; PMD=$SPAWNED
spawn monero-wallet-rpc --wallet-dir "$C/shadow.data/w"; PWR=$SPAWNED
spawn python3 -m agents.regular_user --shared-dir "$C/shadow.data"; PAG=$SPAWNED
spawn /bin/bash "$C/shadow.data/scripts/agent_a_wrapper.sh"; PWRAP=$SPAWNED
check "tail -f on the run's files is not selected" "no" "$(grep -qx "$TAIL" <<<"$(sweep_find_leftovers "$C/shadow.data")" && echo yes || echo no)"
check "an editor/pager on the run's files is not selected" "no" "$(grep -qx "$PLESS" <<<"$(sweep_find_leftovers "$C/shadow.data")" && echo yes || echo no)"
check "a user's python script naming the run is not selected" "no" "$(grep -qx "$PANA" <<<"$(sweep_find_leftovers "$C/shadow.data")" && echo yes || echo no)"
check "the run's shadow, monerod, wallet-rpc, agent and agent wrapper are selected" \
    "$(printf '%s\n' "$PSH" "$PMD" "$PWR" "$PAG" "$PWRAP" | sort -n | tr '\n' ' ')" \
    "$(sweep_find_leftovers "$C/shadow.data" | tr '\n' ' ')"
sweep_cleanup_run "$C" >/dev/null   # no run_env.sh: paths = $C/shadow.data
sleep 0.3
check "cleanup left tail -f alone" "yes" "$(alive "$TAIL")"
check "cleanup left the user's python script alone" "yes" "$(alive "$PANA")"
check "cleanup stopped the run's fake shadow" "no" "$(alive "$PSH")"

# sweep_cleanup_run: reads run_env.sh, TERMs run A's process only.
mkdir -p "$A/shadow_output"
printf 'MONEROSIM_SHADOW_DATA_DIR="%s/shadow.data"\n' "$A" > "$A/shadow_output/run_env.sh"
sweep_cleanup_run "$A" >/dev/null
sleep 0.3
check "cleanup stopped run A's process" "no" "$(alive "$PA")"
check "cleanup left run B's process alone" "yes" "$(alive "$PB")"
check "cleanup left the prefix-sharing process alone" "yes" "$(alive "$PA10")"

FINISHED=1
if (( fails )); then echo "$fails check(s) failed"; exit 1; fi
echo "all checks passed"
