#!/usr/bin/env bash
# test_ramdisk_end.sh - a ramdisk after launch: what deletes it, and what keeps it.
#
# A ramdisk can hold the only copy of a run's data. The rule: after launch it is
# deleted in one place, cleanup_tmp_monero, by the process that has just
# archived the run. Runs run_sim.sh's real functions on plain directories:
#   - cleanup_tmp_monero: deletes the ramdisk whole, unless --no-clean. First it
#     removes .shadow_pid: while that file is there, --finish takes the run, so
#     nothing may have been deleted yet;
#   - report_kept_ramdisk, at the end of a run: a ramdisk still there was kept on
#     purpose or could not be archived; says so and deletes nothing;
#   - start_ramdisk_keeper: a detached process that keeps the login session open,
#     because systemd-logind deletes a user's /dev/shm files at their last
#     logout. It lives as long as the folder does, and deletes nothing.
#
# Usage: ./scripts/test_ramdisk_end.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
T=$(mktemp -d "${TMPDIR:-/tmp}/ramend.XXXX") || { echo "mktemp failed" >&2; exit 1; }
PIDS=()
trap 'for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

fn_body() { awk -v f="$1" '$0 ~ "^"f"\\(\\) \\{"{p=1} p{print} p&&/^\}/{exit}' "$RUN_SIM"; }
for f in cleanup_tmp_monero report_kept_ramdisk note_ramdisk mark_run_over end_of_run remove_ramdisk start_ramdisk_keeper; do
    body=$(fn_body "$f"); [[ -n "$body" ]] || { echo "FAIL cannot extract $f from $RUN_SIM"; exit 1; }
    eval "$body"
done
log_warn() { echo "$*" >> "$T/msgs"; }; log_err() { log_warn "$@"; }; log_info() { :; }; log_ok() { :; }
msg() { grep -qF -- "$1" "$T/msgs"; }

# newcase NAME -> a run whose Shadow has exited, its daemon data still in the ramdisk
newcase() {
    CASE="$T/$1"; RUN_ID="$1"; : > "$T/msgs"
    RUN_DIR="$CASE/run"; RUN_TMP_DIR="$CASE/ns"; RAMDISK_PATH="$CASE/monerosim_ramdisk_1.abc"
    DAEMON_DATA_BASE="$RAMDISK_PATH"; NO_CLEAN=false; NO_ARCHIVE=false; ARCHIVE_FAILED=false
    mkdir -p "$RUN_DIR" "$RUN_TMP_DIR/shared" "$RAMDISK_PATH/monero-a"
    echo db > "$RAMDISK_PATH/monero-a/data.mdb"
    echo "run_dir=$RUN_DIR" > "$RAMDISK_PATH/.monerosim_run"
    echo "999999 1" > "$RUN_DIR/.shadow_pid"; echo "999999 1" > "$RUN_TMP_DIR/.shadow_pid"
}
# The two steps as end_of_run runs them, under set -e: a failing one would leave
# no `returned`. "cleanup" only runs when the archive had no failed step.
end_run() {
    ( set -euo pipefail
      for step in "$@"; do
          case $step in cleanup) cleanup_tmp_monero --full ;; cleanup-no-archive) cleanup_tmp_monero ;; report) report_kept_ramdisk ;; esac
      done
      : > "$CASE/returned" )
}
returned() { [[ -e "$CASE/returned" ]]; }
kept() { [[ -s "$RAMDISK_PATH/monero-a/data.mdb" ]]; }
gone() { [[ ! -e "$RAMDISK_PATH" ]]; }
reason() { grep -q "^kept=.*$1" "$RAMDISK_PATH/.monerosim_run"; }

echo "== archived: the ramdisk goes, with everything in it"
newcase archived
mkdir "$RAMDISK_PATH/cuprate-b"; echo x > "$RAMDISK_PATH/cuprate-b/Cuprated.toml"     # the generator's, for a Cuprate node
end_run cleanup report
check "deleted" gone
check "nothing to say" [ ! -s "$T/msgs" ]
check "namespace removed" [ ! -e "$RUN_TMP_DIR" ]

echo "== --no-archive: the ramdisk goes, the namespace stays"
newcase noarchive; end_run cleanup-no-archive report
check "deleted" gone
check "nothing to say" [ ! -s "$T/msgs" ]
check "namespace kept" [ -d "$RUN_TMP_DIR/shared" ]

echo "== --no-clean: kept, with what to do"
newcase noclean; NO_CLEAN=true; end_run cleanup report
check "kept" kept
check "says how to delete it" msg "rm -rf ${RAMDISK_PATH:?}"
check "says that a reboot loses it" msg "reboot"
check "no sudo in what it says" bash -c '! grep -q sudo "$1"' _ "$T/msgs"
check "the reason is recorded for later launches" reason "--no-clean"
check "the record still names the run" grep -qx "run_dir=$RUN_DIR" "$RAMDISK_PATH/.monerosim_run"
check "namespace marked .keep" grep -q "kept by --no-clean" "$RUN_TMP_DIR/.keep"

echo "== pinned daemon_data_dir, archived at the second try: the mark of the first one goes, the namespace stays"
pinned() { newcase "$1"; RAMDISK_PATH=""; DAEMON_DATA_BASE="$CASE/pinned"; mkdir "$DAEMON_DATA_BASE"
           echo "kept after failed archive (daemon logs): run $RUN_ID" > "$RUN_TMP_DIR/.keep"; }
pinned retried; end_run cleanup
check "archived" [ ! -e "$RUN_TMP_DIR/.keep" -a -d "$RUN_TMP_DIR/shared" ]
pinned retried_noclean; NO_CLEAN=true; end_run cleanup
check "archived with --no-clean" [ ! -e "$RUN_TMP_DIR/.keep" -a -d "$RUN_TMP_DIR/shared" ]

echo "== the archive failed, with no namespace to put a .keep marker in: kept"
newcase failed; ARCHIVE_FAILED=true; rm -rf "${RUN_TMP_DIR:?}"; end_run report
check "kept" kept
check "says why" msg "could not be archived"
check "says to try again with --finish" msg "./run_sim.sh --finish $RUN_DIR"
check "does not say to delete it" bash -c '! grep -q "rm -r" "$1"' _ "$T/msgs"
check "the reason is recorded" reason "could not be archived"
check "the end of the run goes on" returned

echo "== the run dir is gone too (renamed, or its disk dropped out): kept"
newcase norundir; ARCHIVE_FAILED=true; rm -rf "${RUN_DIR:?}"; end_run report
check "kept" kept
check "the end of the run goes on" returned

echo "== the archive read another daemon data dir: kept"
newcase elsewhere; mkdir -p "$CASE/other/monero-a"; DAEMON_DATA_BASE="$CASE/other"; end_run cleanup report
check "kept" kept
check "says how to delete it" msg "rm -rf ${RAMDISK_PATH:?}"

echo "== the reason cannot be recorded (a full ramdisk): kept all the same"
newcase norecord; NO_CLEAN=true; rm -f "$RAMDISK_PATH/.monerosim_run"; mkdir "$RAMDISK_PATH/.monerosim_run"; end_run cleanup report 2>/dev/null
check "kept" kept
check "the end of the run goes on" returned

echo "== no ramdisk, or one that is already gone: nothing to do"
newcase none; RAMDISK_PATH=""; end_run cleanup report
check "no ramdisk: the end of the run goes on" returned
newcase nofolder; rm -rf "${RAMDISK_PATH:?}"; end_run cleanup report
check "already gone: the end of the run goes on" returned
check "already gone: silent" [ ! -s "$T/msgs" ]

# The real end_of_run, with stand-ins for the archive steps (ok | failed) and for
# a summary that trips. CUT=1: the clean-up is interrupted at its first delete.
whole_end() {
    local mode="$1"
    ( set -euo pipefail
      SIM_FAILED=false; ARCHIVE_DIR="$RUN_DIR"; DATA_DIR="$RUN_DIR/shadow.data"
      log_step() { :; }
      archive_results() { ARCHIVE_FAILED=false; if [[ "$mode" == failed ]]; then ARCHIVE_FAILED=true; else cleanup_tmp_monero --full; fi; }
      print_summary() { [[ ! -e "$RUN_DIR/.shadow_pid" ]] || echo "open during the summary" >> "$CASE/order"; return 1; }
      rm() {
          if [[ "$*" == *monero-* ]]; then
              [[ ! -e "$RUN_DIR/.shadow_pid" && ! -e "$RUN_TMP_DIR/.shadow_pid" ]] || echo "open during the delete" >> "$CASE/order"
              [[ -z "${CUT:-}" ]] || exit 130
          fi
          command rm "$@"
      }
      end_of_run )
    rc=$?
}
open_run() { [[ -s "$RUN_DIR/.shadow_pid" && -s "$RUN_TMP_DIR/.shadow_pid" ]]; }

echo "== end_of_run, archived"
newcase end_ok; whole_end ok
check "a summary that trips does not decide the exit status (rc=$rc)" [ "$rc" = 0 ]
check "ramdisk deleted" gone
check "the run is closed (.shadow_pid) before anything is deleted, and before the summary" [ ! -e "$CASE/order" ]
check "the run is closed" [ ! -e "$RUN_DIR/.shadow_pid" ]
check "nothing to say" [ ! -s "$T/msgs" ]

echo "== end_of_run, the archive failed: the run stays open, and a second try works"
newcase end_failed; whole_end failed
check "exits 1 (rc=$rc)" [ "$rc" = 1 ]
check "ramdisk kept" kept
check "the run stays open for --finish" open_run
check "says to try again with --finish" msg "./run_sim.sh --finish $RUN_DIR"
whole_end ok
check "second try: exits 0 (rc=$rc)" [ "$rc" = 0 ]
check "second try: ramdisk deleted" gone
check "second try: the run is closed" [ ! -e "$RUN_DIR/.shadow_pid" ]

echo "== end_of_run, --no-clean and --no-archive"
newcase end_noclean; NO_CLEAN=true; whole_end ok
check "--no-clean: exits 0 (rc=$rc)" [ "$rc" = 0 ]
check "--no-clean: ramdisk kept" kept
check "--no-clean: the run is closed" [ ! -e "$RUN_DIR/.shadow_pid" ]
check "--no-clean: says how to delete it" msg "rm -rf ${RAMDISK_PATH:?}"
newcase end_noarchive; NO_ARCHIVE=true; whole_end ok
check "--no-archive: exits 0 (rc=$rc)" [ "$rc" = 0 ]
check "--no-archive: ramdisk deleted" gone
check "--no-archive: closed before anything is deleted" [ ! -e "$CASE/order" ]

echo "== the clean-up is interrupted: what is left is not taken for a run to archive"
newcase end_cut; CUT=1; whole_end ok; unset CUT
check "stopped in the clean-up (rc=$rc)" [ "$rc" = 130 ]
check "the run is closed" [ ! -e "$RUN_DIR/.shadow_pid" ]
check "a later launch can say why the ramdisk is there" reason "interrupted"

echo "== the keeper"
newcase keeper
exec 9> "$CASE/lock"; flock -x 9      # run_sim.sh starts it with the CPU-plan lock on fd 9
exec 8> "$CASE/caller.lock"; flock -x 8     # the caller's own, as with: flock -n FILE ./run_sim.sh ...
start_ramdisk_keeper; KP=$!; PIDS+=("$KP")
exec 9>&- 8>&-
# From /proc: ps cuts its lines at 80 columns when it cannot tell the width (under pytest).
cmdline() { tr '\0' ' ' < "/proc/$KP/cmdline" 2>/dev/null; }
for ((i = 0; i < 50; i++)); do [[ "$(cmdline)" == *monerosim_ramdisk_keeper* ]] && break; sleep 0.1; done     # until setsid and bash have started
check "does not keep the launch lock" flock -w 3 -x "$CASE/lock" true
check "does not keep a lock of the caller" flock -w 3 -x "$CASE/caller.lock" true
check "a session of its own: Ctrl-C and a closed terminal do not reach it" [ "$(ps -o sid= -p "$KP" | tr -d ' ')" = "$KP" ]
check "still part of the login session (same cgroup)" [ "$(cat "/proc/$KP/cgroup")" = "$(cat "/proc/$$/cgroup")" ]
[[ "$(cmdline)" == *"monerosim_ramdisk_keeper $RAMDISK_PATH"* ]] && pass "its command line names it and the ramdisk" || fail "command line: $(cmdline)"
rm -rf "${RUN_DIR:?}"; rm -rf "${RUN_TMP_DIR:?}"; sleep 6     # longer than its poll
check "run dir and namespace gone: still there" kill -0 "$KP"
check "run dir and namespace gone: deleted nothing" kept
rm -rf "${RAMDISK_PATH:?}"
for ((i = 0; i < 80; i++)); do kill -0 "$KP" 2>/dev/null || break; sleep 0.1; done
check "ends once the ramdisk is gone" bash -c '! kill -0 "$1" 2>/dev/null' _ "$KP"

echo "== $fails failure(s)"
exit $fails
