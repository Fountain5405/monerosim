#!/usr/bin/env bash
# test_run_prelaunch.sh - run_sim.sh before Shadow starts and after it ends:
#   RUN-10  preflight counts come from `monerosim --summary`; --daemon-stdout and
#           --ramdisk rewrite no config (the generator takes them as flags)
#   RUN-15  a failure before launch keeps the run dir (marked, logs intact) and
#           removes the /tmp namespace; run_analysis does not report success
#           after a failed analysis and never runs a script outside the checkout
#
# Extracts the functions from run_sim.sh (RUN_SIM_SH overrides the file) and runs
# them against stand-ins (a fake generator, a fake cargo) in a temp dir.
#
# Usage: ./scripts/test_run_prelaunch.sh   (from the repo root or anywhere)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
RUN_SIM="${RUN_SIM_SH:-$REPO/run_sim.sh}"
# shellcheck source=run_dir_lib.sh
source "$REPO/scripts/run_dir_lib.sh"
# shellcheck source=cargo_lib.sh
source "$REPO/scripts/cargo_lib.sh"
SCRIPT_DIR="$REPO"
T=$(mktemp -d "${TMPDIR:-/tmp}/prelaunch.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }

have=""
for fn in load_config_summary prebuild_generator setup_daemon_stdout fail_before_launch run_analysis; do
    src=$(awk -v n="$fn" '$0 ~ "^"n"\\(\\) \\{"{f=1} f{print} f&&/^\}/{exit}' "$RUN_SIM")
    if [[ -n "$src" ]]; then eval "$src"; have+=" $fn"; else fail "$RUN_SIM has no $fn()"; fi
done
has() { [[ " $have " == *" $1 "* ]]; }

WARNS=""; ERRS=""; OKS=""; INFOS=""
log_warn(){ WARNS+="$*"$'\n'; }; log_err(){ ERRS+="$*"$'\n'; }
log_ok(){ OKS+="$*"$'\n'; };     log_info(){ INFOS+="$*"$'\n'; echo "$*" >> "$T/info.log"; }
reset() { WARNS=""; ERRS=""; OKS=""; INFOS=""; }

# ---- RUN-10: counts from the generator ----
echo "== preflight counts come from monerosim --summary"
cat > "$T/gen_ok" <<'GEN'
#!/bin/bash
echo "$*" > "$GEN_ARGS"
echo "INFO noise on a line before the answer"
echo "13 5 3 2 6 0 1h 30m"
GEN
cat > "$T/gen_bad" <<'GEN'
#!/bin/bash
echo "Error: general.fallback_seeds: unknown variant" >&2
exit 1
GEN
cat > "$T/gen_old" <<'GEN'
#!/bin/bash
echo "error: unexpected argument '--summary' found" >&2
exit 2
GEN
chmod +x "$T/gen_ok" "$T/gen_bad" "$T/gen_old"
export GEN_ARGS="$T/gen_args"
if has load_config_summary; then
    reset; DO_BUILD=false; CONFIG=cfg.yaml; MONEROSIM_BIN="$T/gen_ok"
    load_config_summary
    [[ "$CFG_TOTAL $CFG_MINERS $CFG_USERS $CFG_RELAYS $CFG_FALLBACK_SEEDS $CFG_PARALLELISM" == "13 5 3 2 6 0" ]] \
        && pass "counts read from the generator's last line" || fail "counts: $CFG_TOTAL $CFG_MINERS $CFG_USERS $CFG_RELAYS $CFG_FALLBACK_SEEDS $CFG_PARALLELISM"
    [[ "$STOP_TIME_RAW" == "1h 30m" ]] && pass "stop_time is the rest of the line" || fail "stop_time '$STOP_TIME_RAW'"
    [[ "$(cat "$GEN_ARGS")" == "--config cfg.yaml --summary" ]] && pass "generator called with --config X --summary" || fail "args: $(cat "$GEN_ARGS")"

    reset; MONEROSIM_BIN="$T/gen_bad"
    out=$( (load_config_summary) 2>&1 ); rc=$?
    [[ $rc -eq 1 ]] && pass "an invalid config exits 1" || fail "rc $rc"
    [[ "$out" == *"unknown variant"* ]] && pass "the generator's reason is shown" || fail "no reason: $out"

    MONEROSIM_BIN="$T/gen_old"; : > "$T/info.log"
    out=$( (load_config_summary) 2>&1 )
    [[ "$out$(cat "$T/info.log")" == *"predates --summary"* ]] && pass "an old binary says to rebuild" || fail "no hint: $out"

    MONEROSIM_BIN="$T/none"
    out=$( (load_config_summary) 2>&1 ); rc=$?
    [[ $rc -eq 1 ]] && pass "a missing generator exits 1" || fail "missing generator rc $rc"
fi

echo "== the generator is built before it is asked"
if has prebuild_generator; then
    mkdir "$T/okbin" "$T/badbin"
    printf '#!/bin/bash\necho "cargo $*" >> "$CARGO_LOG"; echo compiling\n' > "$T/okbin/cargo"
    printf '#!/bin/bash\necho "error[E0425]: no value" ; exit 101\n' > "$T/badbin/cargo"
    chmod +x "$T/okbin/cargo" "$T/badbin/cargo"
    export CARGO_LOG="$T/cargo.log"; : > "$CARGO_LOG"
    reset; DO_BUILD=true; TMPDIR="$T"
    ( PATH="$T/okbin:$PATH"; prebuild_generator )
    [[ "$(cat "$CARGO_LOG")" == "cargo build --release" ]] && pass "cargo build --release ran" || fail "cargo: $(cat "$CARGO_LOG")"
    [[ -z "$(ls "$T"/monerosim_build_*.log 2>/dev/null)" ]] && pass "a good build leaves no temp log behind" || fail "temp log left: $(ls "$T"/monerosim_build_*.log)"
    : > "$CARGO_LOG"; DO_BUILD=false
    ( PATH="$T/okbin:$PATH"; prebuild_generator )
    [[ ! -s "$CARGO_LOG" ]] && pass "--no-build does not build" || fail "built under --no-build"
    DO_BUILD=true
    out=$( PATH="$T/badbin:$PATH"; prebuild_generator 2>&1 ); rc=$?
    [[ $rc -eq 1 && "$out" == *"error[E0425]"* ]] && pass "a failed build exits 1 and shows the compiler's tail" || fail "failed build rc $rc: $out"
    [[ -n "$(ls "$T"/monerosim_build_*.log 2>/dev/null)" ]] && pass "a failed build keeps its full log" || fail "no log kept"
fi

echo "== --daemon-stdout rewrites nothing"
if has setup_daemon_stdout; then
    mkdir -p "$T/shim"; printf '#!/bin/bash\necho called >> "$SHIM_LOG"\n' > "$T/shim/python3"; chmod +x "$T/shim/python3"
    export SHIM_LOG="$T/shim.log"; : > "$SHIM_LOG"
    reset; CONFIG="orig.yaml"; DAEMON_STDOUT_REQUEST=keep
    ( PATH="$T/shim:$PATH"; setup_daemon_stdout; echo "$CONFIG" > "$T/cfg_after" )
    [[ "$(cat "$T/cfg_after")" == "orig.yaml" ]] && pass "CONFIG still names the user's file" || fail "CONFIG became $(cat "$T/cfg_after")"
    [[ ! -s "$SHIM_LOG" ]] && pass "no python helper ran" || fail "python ran"
fi
if ! grep -qE "rewrite-(daemon-data-dir|general-key)|monerosim_(ramdisk|stdout)_.*_config\.yaml" "$RUN_SIM"; then
    pass "run_sim.sh has no config rewrite left"
else
    fail "run_sim.sh still rewrites a config: $(grep -nE 'rewrite-(daemon-data-dir|general-key)|monerosim_(ramdisk|stdout)_.*_config\.yaml' "$RUN_SIM" | head -3)"
fi

# ---- RUN-15: pre-Shadow failure ----
echo "== a failure before launch keeps the run dir and removes the namespace"
if has fail_before_launch; then
    mk_run() {  # -> fresh RUN_DIR + RUN_TMP_DIR under $T/case
        rm -rf "${T:?}/case"; mkdir -p "$T/case/runs/20260101_000000_x" "$T/case/tmp/monerosim-20260101_000000_x/shared" "$T/case/data/20260101_000000_x"
        RUN_ID=20260101_000000_x; RUN_DIR="$T/case/runs/$RUN_ID"; RUN_TMP_ROOT="$T/case/tmp"
        RUN_TMP_DIR="$RUN_TMP_ROOT/monerosim-$RUN_ID"; DATA_BASE="$T/case/data"
        echo "build log" > "$RUN_DIR/build.log"; echo "gen log" > "$RUN_DIR/monerosim.log"
        # As run_sim.sh writes them: this process, with its start time.
        write_owner_pid "$RUN_DIR/.owner_pid"; write_owner_pid "$RUN_TMP_DIR/.owner_pid"
        echo x > "$RUN_TMP_DIR/shared/registry.json"
    }
    mk_run; reset
    out=$( (fail_before_launch "Config generation failed!") 2>&1 ); rc=$?
    [[ $rc -eq 1 ]] && pass "exits 1" || fail "rc $rc"
    [[ -s "$RUN_DIR/build.log" && -s "$RUN_DIR/monerosim.log" ]] && pass "build.log and monerosim.log kept" || fail "logs lost"
    grep -q "Config generation failed" "$RUN_DIR/.failed_before_launch" 2>/dev/null && pass "run dir marked .failed_before_launch with the reason" || fail "no marker"
    [[ ! -e "$RUN_DIR/.owner_pid" ]] && pass "run dir no longer claims a live owner" || fail ".owner_pid left"
    [[ ! -e "$RUN_TMP_DIR" ]] && pass "/tmp namespace removed" || fail "namespace left: $(ls "$RUN_TMP_DIR")"
    [[ ! -e "$DATA_BASE/$RUN_ID" ]] && pass "empty scratch data dir removed" || fail "scratch dir left"

    mk_run; rm -f "$RUN_TMP_DIR/.owner_pid"      # a pinned path: this run did not create it
    ( fail_before_launch "x" ) >/dev/null 2>&1
    [[ -e "$RUN_TMP_DIR/shared/registry.json" ]] && pass "a namespace this run did not create is left alone" || fail "removed a path it does not own"

    mk_run; echo "1 2" > "$RUN_TMP_DIR/.owner_pid"   # another run's namespace with the same id
    ( fail_before_launch "x" ) >/dev/null 2>&1
    [[ -e "$RUN_TMP_DIR/shared/registry.json" ]] && pass "a namespace owned by another process is left alone" || fail "removed another run's namespace"
    mk_run; echo "$$ 1" > "$RUN_TMP_DIR/.owner_pid"  # our pid, another start time: a reused pid
    ( fail_before_launch "x" ) >/dev/null 2>&1
    [[ -e "$RUN_TMP_DIR/shared/registry.json" ]] && pass "our pid with another start time is not ours" || fail "removed a namespace by pid alone"

    mk_run; RUN_TMP_DIR="$T/case/elsewhere"; mkdir -p "$RUN_TMP_DIR"; write_owner_pid "$RUN_TMP_DIR/.owner_pid"
    ( fail_before_launch "x" ) >/dev/null 2>&1
    [[ -e "$RUN_TMP_DIR/.owner_pid" ]] && pass "never removes a directory outside RUN_TMP_ROOT/monerosim-*" || fail "removed $RUN_TMP_DIR"
fi

echo "== run_analysis"
if has run_analysis; then
    mkdir -p "$T/checkout/scripts" "$T/scale_run_logs" "$T/arch"
    SCRIPT_DIR="$T/checkout"; ARCHIVE_DIR="$T/arch"; CONFIG=c.yaml
    printf '#!/bin/bash\ntouch "%s/ran_outside"\n' "$T" > "$T/scale_run_logs/analyze_scaling_test.sh"
    printf '#!/bin/bash\necho "analysis blew up"; exit 3\n' > "$T/checkout/scripts/post_run_analysis.sh"
    reset; run_analysis; rc=$?
    [[ $rc -ne 0 ]] && pass "a failed analysis returns non-zero" || fail "rc $rc"
    [[ "$OKS" != *"Analysis complete"* ]] && pass "no 'Analysis complete' after a failure" || fail "claimed success: $OKS"
    [[ "$WARNS$ERRS" == *"analysis.log"* ]] && pass "the failure points at analysis.log" || fail "no pointer: $WARNS$ERRS"
    [[ ! -e "$T/ran_outside" ]] && pass "nothing outside the checkout is executed" || fail "ran ../scale_run_logs/analyze_scaling_test.sh"
    printf '#!/bin/bash\nexit 0\n' > "$T/checkout/scripts/post_run_analysis.sh"
    reset; run_analysis; rc=$?
    [[ $rc -eq 0 && "$OKS" == *"Analysis complete"* ]] && pass "success is reported on success" || fail "rc $rc oks: $OKS"
fi

echo
if (( fails == 0 )); then echo "ALL PASS"; else echo "$fails FAILED"; exit 1; fi
