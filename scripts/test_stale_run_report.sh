#!/usr/bin/env bash
# test_stale_run_report.sh - what a launch says about the other runs' /tmp
# namespaces. Runs the report loop of run_sim.sh's build_and_generate against
# a fake RUN_TMP_ROOT:
#   - run_sim.sh alive                      -> concurrent run
#   - run_sim.sh gone, Shadow alive         -> still running, --finish (not --delete)
#   - both gone, Shadow had been launched   -> never archived, --finish
#   - gone before Shadow was launched       -> sweep_stale_runs.sh
#   - ended with --no-archive (.no_archive) -> kept by --no-archive, sweep
#   - .keep written by --no-clean           -> kept by --no-clean
#   - .keep written after a failed archive  -> kept because archiving failed
#
# Usage: ./scripts/test_stale_run_report.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
# shellcheck source=run_dir_lib.sh
source "$SCRIPT_DIR/run_dir_lib.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/stalerep.XXXX") || { echo "mktemp failed" >&2; exit 1; }
STANDIN=""
trap '[[ -n "$STANDIN" ]] && kill "$STANDIN" 2>/dev/null; rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

loop=$(awk '/^    for stale in "\$RUN_TMP_ROOT"/{f=1} f{print} f&&/^    done/{exit}' "$RUN_SIM")
[[ -n "$loop" ]] || { echo "FAIL cannot extract the stale-run report loop from $RUN_SIM"; exit 1; }
# The .keep text a failed archive writes, as archive_results writes it.
keepline=$(grep -m1 -o 'echo "kept after failed archive[^>]*' "$RUN_SIM")
[[ -n "$keepline" ]] || { echo "FAIL cannot find the failed-archive .keep line in $RUN_SIM"; exit 1; }

RUN_TMP_ROOT="$T"; RUN_TMP_DIR="$T/monerosim-me"
mkdir -p "$T"/monerosim-{me,concurrent,detached,unarchived,prelaunch,noclean,archfail,noarchive}
setsid sleep 600 & STANDIN=$!
write_owner_pid "$T/monerosim-concurrent/.owner_pid"
for d in detached unarchived prelaunch noclean archfail noarchive; do echo "999999 1" > "$T/monerosim-$d/.owner_pid"; done
write_pid_file "$T/monerosim-detached/.shadow_pid" "$STANDIN"
echo "999998 1" > "$T/monerosim-unarchived/.shadow_pid"
echo "kept by --no-clean: run x, 2026-01-01T00:00:00Z" > "$T/monerosim-noclean/.keep"
# As end_of_run leaves a --no-archive run's namespace: shared/ kept, no .shadow_pid.
echo "kept by --no-archive: run x, 2026-01-01T00:00:00Z" > "$T/monerosim-noarchive/.no_archive"
failed_steps=("daemon logs"); RUN_ID=x
eval "$keepline" > "$T/monerosim-archfail/.keep"; echo "999998 1" > "$T/monerosim-archfail/.shadow_pid"

OUT=""
log_info(){ OUT+="$*"$'\n'; }; log_warn(){ OUT+="$*"$'\n'; }
report() { local stale opid stale_size stale_id; eval "$loop"; }
report
line(){ grep "monerosim-$1/" <<<"$OUT" | head -1; }
after(){ grep -A1 "monerosim-$1/" <<<"$OUT" | tail -1; }
expect(){ local what="$1" text="$2" pat="$3"; if grep -q -- "$pat" <<<"$text"; then pass "$what"; else fail "$what: got '$text'"; fi; }
reject(){ local what="$1" text="$2" pat="$3"; if grep -q -- "$pat" <<<"$text"; then fail "$what: got '$text'"; else pass "$what"; fi; }

expect "own namespace not reported" "$(grep -c 'monerosim-me/' <<<"$OUT")" '^0$'
expect "live run_sim.sh: concurrent run" "$(line concurrent)" "concurrent run"
expect "detached: Shadow still running" "$(line detached)" "Shadow is still running"
expect "detached: names --finish" "$(after detached)" "run_sim.sh --finish"
reject "detached: does not suggest deleting" "$(line detached)$(after detached)" "--delete"
expect "unarchived: never archived" "$(line unarchived)" "never archived"
expect "unarchived: names --finish" "$(after unarchived)" "run_sim.sh --finish"
reject "unarchived: does not suggest deleting" "$(after unarchived)" "--delete"
expect "died before launch: sweep" "$(after prelaunch)" "sweep_stale_runs.sh"
expect "died before launch: or in its clean-up" "$(line prelaunch)" "failed before Shadow started, or its clean-up was interrupted"
expect "--no-archive: says so" "$(line noarchive)" "kept by --no-archive"
reject "--no-archive: not called never archived" "$(line noarchive)$(after noarchive)" "never archived\|--finish\|failed before"
expect "--no-archive: sweep reclaims it" "$(after noarchive)" "sweep_stale_runs.sh"
expect "--no-clean keep" "$(line noclean)" "kept by --no-clean"
expect "failed-archive keep" "$(line archfail)" "kept because archiving failed"
expect "failed-archive keep: names --finish" "$(after archfail)" "run_sim.sh --finish"
expect "failed-archive keep: and the run" "$(after archfail)" "run archfail"
reject "failed-archive keep is not called --no-clean" "$(line archfail)" "no-clean"

echo "== $fails failure(s)"
exit $fails
