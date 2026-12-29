#!/usr/bin/env bash
# test_ramdisk_end.sh - a ramdisk after launch: what deletes it, and what keeps it.
#
# A ramdisk can hold the only copy of a run's data. The rule: after launch it is
# deleted in one place, cleanup_tmp_monero, by the process that has just
# archived the run. Runs run_sim.sh's real functions on plain directories:
#   - cleanup_tmp_monero: deletes the ramdisk whole, unless --no-clean;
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
for f in cleanup_tmp_monero report_kept_ramdisk remove_ramdisk start_ramdisk_keeper; do
    body=$(fn_body "$f"); [[ -n "$body" ]] || { echo "FAIL cannot extract $f from $RUN_SIM"; exit 1; }
    eval "$body"
done
log_warn() { echo "$*" >> "$T/msgs"; }; log_err() { log_warn "$@"; }; log_info() { :; }; log_ok() { :; }
msg() { grep -qF -- "$1" "$T/msgs"; }

# newcase NAME -> a run whose Shadow has exited, its daemon data still in the ramdisk
newcase() {
    CASE="$T/$1"; RUN_ID="$1"; : > "$T/msgs"
    RUN_DIR="$CASE/run"; RUN_TMP_DIR="$CASE/ns"; RAMDISK_PATH="$CASE/monerosim_ramdisk_1.abc"
    DAEMON_DATA_BASE="$RAMDISK_PATH"; NO_CLEAN=false; ARCHIVE_FAILED=false
    mkdir -p "$RUN_DIR" "$RUN_TMP_DIR/shared" "$RAMDISK_PATH/monero-a"
    echo db > "$RAMDISK_PATH/monero-a/data.mdb"
    echo "run_dir=$RUN_DIR" > "$RAMDISK_PATH/.monerosim_run"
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

echo "== the archive failed, with no namespace to put a .keep marker in: kept"
newcase failed; ARCHIVE_FAILED=true; rm -rf "${RUN_TMP_DIR:?}"; end_run report
check "kept" kept
check "says why" msg "could not be archived"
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

echo "== the keeper"
newcase keeper; RAMDISK_CREATED=true
exec 9> "$CASE/lock"; flock -x 9      # run_sim.sh starts it with the CPU-plan lock on fd 9
start_ramdisk_keeper; KP=$!; PIDS+=("$KP")
exec 9>&-
check "does not keep the launch lock" flock -w 3 -x "$CASE/lock" true
check "the pre-launch cleanup no longer owns the ramdisk" [ "$RAMDISK_CREATED" = false ]
check "a session of its own: Ctrl-C and a closed terminal do not reach it" [ "$(ps -o sid= -p "$KP" | tr -d ' ')" = "$KP" ]
check "still part of the login session (same cgroup)" [ "$(cat "/proc/$KP/cgroup")" = "$(cat "/proc/$$/cgroup")" ]
check "can be recognised in ps" bash -c 'grep -q "monerosim_ramdisk_keeper $2" <<<"$(ps -o args= -p "$1")"' _ "$KP" "$RAMDISK_PATH"
rm -rf "${RUN_DIR:?}"; rm -rf "${RUN_TMP_DIR:?}"; sleep 6     # longer than its poll
check "run dir and namespace gone: still there" kill -0 "$KP"
check "run dir and namespace gone: deleted nothing" kept
rm -rf "${RAMDISK_PATH:?}"
for ((i = 0; i < 80; i++)); do kill -0 "$KP" 2>/dev/null || break; sleep 0.1; done
check "ends once the ramdisk is gone" bash -c '! kill -0 "$1" 2>/dev/null' _ "$KP"

echo "== $fails failure(s)"
exit $fails
