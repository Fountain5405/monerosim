#!/usr/bin/env bash
# test_signal_exit.sh - a signal must not let run_sim.sh fall through to the
# code after Shadow while Shadow lives.
#
# A driver script built from run_sim.sh's real functions (install_signal_traps,
# on_signal, shadow_is_running, wait_for_shadow, cleanup_ramdisk_pre_shadow)
# and its real ramdisk trap line launches a stand-in Shadow the way run_sim.sh
# does (setsid ... &), waits for it, then writes an "after Shadow" marker,
# which stands for archive_results. The driver receives TERM, INT or HUP:
#   - it must exit 143 / 130 / 129, run its EXIT trap, name --finish, and NOT write
#     the marker, while the stand-in lives on;
#   - before launch, a signal must end the script (no launch after cleanup);
#   - undisturbed, it writes the marker with the stand-in's exit status.
# The same driver on a pseudo-terminal that is then closed, so that HUP arrives
# and every later echo fails: exit 129, the stand-in alive after launch, and the
# ramdisk removed before it.
# Also: wait_for_shadow does not return while the pid is alive even when
# `wait` itself comes back early.
#
# Usage: ./scripts/test_signal_exit.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/run_dir_lib.sh"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
T=$(mktemp -d "${TMPDIR:-/tmp}/sigtest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

extract() { awk -v fn="^$1\\(\\) \\{" '$0 ~ fn {f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM"; }
{
    echo 'set -euo pipefail'
    echo "source '$SCRIPT_DIR/run_dir_lib.sh'"
    echo 'YELLOW=""; NC=""; log_warn(){ echo "WARN: $*"; }'
    for fn in install_signal_traps on_signal shadow_is_running wait_for_shadow remove_ramdisk cleanup_ramdisk_pre_shadow note_ramdisk report_kept_ramdisk; do
        body=$(extract "$fn")
        [[ -n "$body" ]] || { echo "FAIL cannot extract $fn from $RUN_SIM" >&2; exit 1; }
        echo "$body"
    done
    # The trap setup_ramdisk installs, verbatim.
    trapline=$(awk '/^setup_ramdisk\(\) \{/{f=1} f&&/^ *trap /{print; exit}' "$RUN_SIM")
    [[ -n "$trapline" ]] || { echo "FAIL no trap line in setup_ramdisk" >&2; exit 1; }
    cat <<DRIVER
D="\$1"; MODE="\$2"
RUN_DIR="\$D"; SHADOW_LOG="\$D/shadow_run.log"; RUN_ID=x; NO_CLEAN=true
RAMDISK_CREATED=true; RAMDISK_PATH="\$D/monerosim_ramdisk_1.abc"; mkdir -p "\$RAMDISK_PATH/monero-a"
trap 'echo exit-trap-ran > "\$D/exit_trap"' EXIT      # replaced just below when the ramdisk trap is EXIT
cleanup_ramdisk_pre_shadow_real=\$(declare -f cleanup_ramdisk_pre_shadow)
eval "\${cleanup_ramdisk_pre_shadow_real/cleanup_ramdisk_pre_shadow/_cleanup}"
cleanup_ramdisk_pre_shadow() { echo cleanup >> "\$D/cleanup_calls"; _cleanup; }
install_signal_traps
$trapline
if [[ "\$MODE" == prelaunch ]]; then
    echo ready > "\$D/ready"
    sleep 30 & wait \$! || true      # "build & generate"; a returning handler falls out of here
    echo launched > "\$D/launched_after_signal"
    exit 0
fi
if [[ "\$MODE" == archiving || "\$MODE" == ended ]]; then      # Shadow has exited; end_of_run is at work
    true & SHADOW_PID=\$!; SHADOW_START=1; wait \$!
    [[ "\$MODE" == ended ]] || echo "\$SHADOW_PID 1" > "\$D/.shadow_pid"     # end_of_run removes it once the run is archived
    RAMDISK_CREATED=false
    echo ready > "\$D/ready"
    sleep 30 & wait \$! || true
    exit 0
fi
setsid \$3 > /dev/null 2>&1 &
SHADOW_PID=\$!
SHADOW_START=\$(proc_starttime "\$SHADOW_PID")
echo "\$SHADOW_PID" > "\$D/standin_pid"
RAMDISK_CREATED=false       # it holds a run's data from here on
echo ready > "\$D/ready"
wait_for_shadow
echo "after-shadow exit=\$SHADOW_EXIT" > "\$D/after_shadow"
DRIVER
} > "$T/driver.sh" || exit 1
bash -n "$T/driver.sh" || { echo "FAIL driver does not parse"; exit 1; }

# run_case NAME MODE SIGNAL|none STANDIN_CMD -> starts the driver, signals it; sets D, rc
run_case() {
    local name="$1" mode="$2" sig="$3" cmd="$4" drv i
    D="$T/$name"; mkdir -p "$D"
    # A background job of a script starts with SIGINT ignored, and bash cannot
    # trap a signal it inherited as ignored: give the driver the default back.
    env --default-signal=INT bash "$T/driver.sh" "$D" "$mode" "$cmd" > "$D/out" 2>&1 &
    drv=$!; PIDS+=("$drv")
    for ((i = 0; i < 100; i++)); do [[ -f "$D/ready" ]] && break; sleep 0.1; done
    [[ -f "$D/standin_pid" ]] && PIDS+=("$(cat "$D/standin_pid")")
    sleep 0.3
    [[ "$sig" == none ]] || kill -s "$sig" "$drv"
    for ((i = 0; i < 100; i++)); do kill -0 "$drv" 2>/dev/null || break; sleep 0.1; done
    if kill -0 "$drv" 2>/dev/null; then rc=still-running; else wait "$drv"; rc=$?; fi
}

for sig in TERM INT HUP; do
    case $sig in INT) want=130 ;; HUP) want=129 ;; *) want=143 ;; esac
    echo "== $sig while waiting for Shadow"
    run_case "wait_$sig" run "$sig" "sleep 600"
    standin=$(cat "$D/standin_pid")
    check "driver exited $want (rc=$rc)" [ "$rc" = "$want" ]
    check "the code after Shadow did not run" [ ! -e "$D/after_shadow" ]
    check "the stand-in Shadow is still alive" kill -0 "$standin"
    check "the message names --finish" grep -q -- "--finish $D" "$D/out"
    check "the EXIT cleanup ran once" [ "$(wc -l < "$D/cleanup_calls" 2>/dev/null)" = 1 ]
    kill "$standin" 2>/dev/null
done

echo "== TERM before launch (with a ramdisk)"
run_case prelaunch prelaunch TERM "sleep 600"
check "driver exited 143 (rc=$rc)" [ "$rc" = 143 ]
check "nothing ran after the cleanup" [ ! -e "$D/launched_after_signal" ]
check "does not speak of a run to finish" bash -c '! grep -q -- "--finish\|stays" "$1"' _ "$D/out"
check "the ramdisk cleanup ran once" [ "$(wc -l < "$D/cleanup_calls" 2>/dev/null)" = 1 ]
check "the ramdisk was deleted" [ ! -d "$D/monerosim_ramdisk_1.abc" ]

echo "== TERM while the run is being archived"
run_case archiving archiving TERM -
check "driver exited 143 (rc=$rc)" [ "$rc" = 143 ]
check "says that the run is not archived, and names --finish" grep -q -- "--finish $D" "$D/out"
check "does not call the simulation running" bash -c '! grep -q "still running" "$1"' _ "$D/out"
check "names the ramdisk" grep -q "monerosim_ramdisk_1.abc stays" "$D/out"
check "the ramdisk is still there" [ -d "$D/monerosim_ramdisk_1.abc" ]

echo "== TERM once the run is archived"
run_case ended ended TERM -
check "driver exited 143 (rc=$rc)" [ "$rc" = 143 ]
check "does not ask for --finish" bash -c '! grep -q -- "--finish" "$1"' _ "$D/out"
check "says that the ramdisk is still there" grep -q "monerosim_ramdisk_1.abc stays: .*--no-clean" "$D/out"
check "leaves the reason in it" grep -q "^kept=.*--no-clean" "$D/monerosim_ramdisk_1.abc/.monerosim_run"

# pty.py DRIVER_ARGS...: run "bash ARGS" with a new pseudo-terminal as its
# controlling terminal, wait for D/ready, close the terminal, print the status.
cat > "$T/pty.py" <<'PY'
import fcntl, os, signal, subprocess, sys, termios, time
d = sys.argv[2]
master, slave = os.openpty()
def child():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
p = subprocess.Popen(["bash"] + sys.argv[1:], stdin=slave, stdout=slave, stderr=slave,
                     start_new_session=True, preexec_fn=child)
os.close(slave)
for _ in range(100):
    if os.path.exists(os.path.join(d, "ready")):
        break
    time.sleep(0.1)
time.sleep(0.3)
os.close(master)
try:
    rc = p.wait(10)
    print(rc if rc >= 0 else "signal%d" % -rc)
except subprocess.TimeoutExpired:
    p.kill()
    print("still-running")
PY
# close_case NAME MODE STANDIN_CMD: sets D, rc
close_case() {
    D="$T/$1"; mkdir -p "$D"
    rc=$(python3 "$T/pty.py" "$T/driver.sh" "$D" "$2" "$3")
    [[ -f "$D/standin_pid" ]] && PIDS+=("$(cat "$D/standin_pid")")
}

echo "== the terminal closes while waiting for Shadow"
close_case closed_wait run "sleep 600"
standin=$(cat "$D/standin_pid")
check "driver exited 129 (rc=$rc)" [ "$rc" = 129 ]
check "the code after Shadow did not run" [ ! -e "$D/after_shadow" ]
check "the stand-in Shadow is still alive" kill -0 "$standin"
kill "$standin" 2>/dev/null

echo "== the terminal closes before launch (with a ramdisk)"
close_case closed_prelaunch prelaunch "sleep 600"
check "driver exited 129 (rc=$rc)" [ "$rc" = 129 ]
check "nothing ran after the cleanup" [ ! -e "$D/launched_after_signal" ]
check "the ramdisk was deleted" [ ! -d "$D/monerosim_ramdisk_1.abc" ]

echo "== no signal: Shadow's exit status reaches the code after it"
printf '#!/bin/bash\nsleep 1\nexit 7\n' > "$T/exit7.sh"; chmod +x "$T/exit7.sh"
run_case clean run none "$T/exit7.sh"
check "driver exited 0 (rc=$rc)" [ "$rc" = 0 ]
check "after-Shadow code saw exit 7" grep -q "exit=7" "$D/after_shadow"

echo "== wait_for_shadow holds while the pid lives, even if wait returns early"
(
    source "$SCRIPT_DIR/run_dir_lib.sh"
    eval "$(extract shadow_is_running)"; eval "$(extract wait_for_shadow)"
    setsid sleep 600 & other=$!       # a live process that is NOT this shell's child:
    ( sleep 2; kill "$other" ) &      # `wait` on it returns 127 at once
    SHADOW_PID=$other; SHADOW_START=$(proc_starttime "$other")
    disown "$other"
    t0=$SECONDS; wait_for_shadow
    kill "$other" 2>/dev/null
    (( SECONDS - t0 >= 1 )) && ! [[ -d /proc/$other ]]
) && pass "returned only after the process was gone" || fail "returned while the process lived"

# The real plan_and_launch_shadow with a stand-in Shadow binary. The start-time
# readers are wrapped to send the signal on their first call, that is after the
# fork and before the pid files exist. "INT group" is a terminal's Ctrl-C: the
# signal goes to the whole process group, so a command substitution in the held
# region would die of it (its traps are reset) and lose the pid file. "HUP
# group" is a closed terminal or SSH session.
for case in "TERM self" "INT self" "INT group" "HUP self" "HUP group"; do
    read -r sig target <<< "$case"
    case $sig in INT) want=130 ;; HUP) want=129 ;; *) want=143 ;; esac
    echo "== $sig ($target) between the launch and the pid-file writes"
    D="$T/window_${sig}_$target"; mkdir -p "$D/run" "$D/ns" "$D/out" "$D/ramdisk"
    printf '#!/bin/bash\necho $$ > "%s/standin_pid"\nexec sleep 600\n' "$D" > "$D/shadow"; chmod +x "$D/shadow"
    {
        echo 'set -euo pipefail'
        echo "source '$SCRIPT_DIR/run_dir_lib.sh'"
        echo 'YELLOW=""; NC=""; log_warn(){ echo "WARN: $*"; }; log_info(){ :; }; log_ok(){ :; }'
        for fn in install_signal_traps on_signal shadow_is_running record_finish_options plan_and_launch_shadow; do extract "$fn"; done
        cat <<DRIVER
victim=\$\$; [[ $target == group ]] && victim=-\$\$
# Once the stand-in runs, so in its own session: before that a Ctrl-C ends it
# too, and there is no Shadow to keep track of.
send_once() { [[ -e "$D/sent" ]] || { until [[ -s "$D/standin_pid" ]]; do sleep 0.02; done; : > "$D/sent"; kill -s $sig -- "\$victim"; sleep 0.2; }; }
for fn in proc_starttime proc_starttime_into; do
    real=\$(declare -f "\$fn") || continue
    eval "_real_\$real"
    eval "\$fn() { send_once; _real_\$fn \"\\\$@\"; }"
done
start_ramdisk_keeper() { echo "\$RAMDISK_PATH" > "$D/keeper"; }
RAMDISK_PATH="$D/ramdisk"; RAMDISK_CREATED=true; RUN_NAME=x; NO_ARCHIVE=false; NO_CLEAN=false
RUN_ANALYZE=false; BLOCKCHAIN_ARCHIVE_PCT=10; STOP_TIME_SECS=60
trap 'echo "\$RAMDISK_CREATED" > "$D/created_at_exit"' EXIT
RUN_DIR="$D/run"; RUN_TMP_DIR="$D/ns"; ARCHIVE_DIR="$D/run"; SHADOW_OUTPUT="$D/out"; DATA_DIR="$D/data"
SHADOW_BIN="$D/shadow"; SCRIPT_DIR="$SCRIPT_DIR/.."; export MONEROSIM_SHADOW_CPU_PINNING=0
: > "$D/out/shadow_agents.yaml"
install_signal_traps
plan_and_launch_shadow
echo returned > "$D/returned"
DRIVER
    } > "$D/driver.sh"
    # setsid: a process group of its own, so the group signal stops there.
    setsid env --default-signal=INT bash "$D/driver.sh" > "$D/log" 2>&1 &
    drv=$!; PIDS+=("$drv")
    for ((i = 0; i < 150; i++)); do kill -0 "$drv" 2>/dev/null || break; sleep 0.1; done
    if kill -0 "$drv" 2>/dev/null; then rc=still-running; else wait "$drv"; rc=$?; fi
    standin=$(cat "$D/standin_pid" 2>/dev/null); [[ -n "$standin" ]] && PIDS+=("$standin")
    check "the signal was sent in the window" [ -e "$D/sent" ]
    check "driver exited $want (rc=$rc)" [ "$rc" = "$want" ]
    check "nothing ran after the handler" [ ! -e "$D/returned" ]
    check "the stand-in Shadow is still alive" kill -0 "$standin"
    check ".shadow_pid in the run dir names it, start time included" [ "$(cat "$D/run/.shadow_pid" 2>/dev/null)" = "$standin $(proc_starttime "$standin")" ]
    check "run_env.sh has what --finish needs" grep -qE '^MONEROSIM_START_TIME="[0-9]+"$' "$D/out/run_env.sh"
    check "the ramdisk keeper was started" [ "$(cat "$D/keeper" 2>/dev/null)" = "$D/ramdisk" ]
    check "the EXIT trap would not delete the ramdisk" [ "$(cat "$D/created_at_exit" 2>/dev/null)" = false ]
    check ".shadow_pid in the namespace too" [ -s "$D/ns/.shadow_pid" ]
    check "the message names the running Shadow and --finish" grep -q -- "still running (PID: $standin)" "$D/log"
    [[ -n "$standin" ]] && kill "$standin" 2>/dev/null
done

echo "== $fails failure(s)"
exit $fails
