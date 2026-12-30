#!/usr/bin/env bash
# test_run_sim_args.sh - run_sim.sh's command line.
#   - an option missing its value says "<option> needs a value" and exits 2
#     (not bash's "$2: unbound variable");
#   - a --config path relative to the caller's directory is found, although
#     run_sim.sh works from the checkout;
#   - a --config path relative to the checkout still works from elsewhere;
#   - --reachable <f> reaches the generator as `--reachable <f>` (and is
#     absent without the flag), through a stand-in generator; the real
#     override is tested in tests/orchestrator_reachability.rs.
# The config cases run --preflight-only --no-build (starts nothing) and look
# only at preflight's "Config file" line; whatever preflight says later about
# this machine is not judged.
#
# Usage: ./scripts/test_run_sim_args.sh [path/to/run_sim.sh]
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SIM=$(readlink -f "${1:-$SCRIPT_DIR/../run_sim.sh}")
REPO=$(dirname "$RUN_SIM")
T=$(mktemp -d "${TMPDIR:-/tmp}/argstest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
export MONEROSIM_ARCHIVE_BASE="$T/archive"
strip(){ sed 's/\x1b\[[0-9;]*m//g'; }

echo "== an option missing its value"
for opt in --config --finish --name --reachable --turnover-session --turnover-downtime \
           --turnover-max-session --archive-dir --run-dir-file --archive-blockchain \
           --data-dir --zfs-scratch-min-free; do
    out=$(timeout 60 bash "$RUN_SIM" --no-build "$opt" 2>&1); rc=$?
    if [[ $rc -eq 2 ]] && grep -q -- "$opt needs a value" <<<"$out" && ! grep -q "unbound variable" <<<"$out"; then
        pass "$opt"
    else
        fail "$opt: rc=$rc: $(tail -1 <<<"$out")"
    fi
done

echo "== --archive-blockchain takes a percentage"
for v in 50% half 101 100.5 -5 ""; do
    out=$(timeout 60 bash "$RUN_SIM" --no-build --archive-blockchain "$v" --config "$T/none.yaml" 2>&1); rc=$?
    if [[ $rc -eq 2 ]] && grep -q -- "--archive-blockchain" <<<"$out"; then pass "'$v' is refused"
    else fail "'$v': rc=$rc: $(tail -1 <<<"$out")"; fi
done
for v in 0 12.5 100; do
    out=$(timeout 60 bash "$RUN_SIM" --no-build --archive-blockchain "$v" --config "$T/none.yaml" 2>&1); rc=$?
    if [[ $rc -ne 0 ]] && ! grep -q -- "--archive-blockchain" <<<"$out"; then pass "'$v' is taken (and the missing config is what stops it)"
    else fail "'$v': rc=$rc: $(tail -1 <<<"$out")"; fi
done

echo "== --config relative to the caller's directory"
mkdir -p "$T/elsewhere/sub"
cp "$REPO/test_configs/quickstart.yaml" "$T/elsewhere/sub/mine.yaml"
out=$(cd "$T/elsewhere" && timeout 300 bash "$RUN_SIM" --preflight-only --no-build --config sub/mine.yaml 2>&1 | strip)
if grep -q "Config file: $T/elsewhere/sub/mine.yaml" <<<"$out"; then pass "found from the caller's directory"
else fail "not found: $(grep -i 'config file' <<<"$out" | head -2)"; fi

echo "== --config relative to the checkout, called from elsewhere"
out=$(cd "$T/elsewhere" && timeout 300 bash "$RUN_SIM" --preflight-only --no-build --config test_configs/quickstart.yaml 2>&1 | strip)
if grep -q "Config file: test_configs/quickstart.yaml" <<<"$out"; then pass "still found in the checkout"
else fail "not found: $(grep -i 'config file' <<<"$out" | head -2)"; fi

echo "== --reachable reaches the generator"
# The real argument loop, then run_sim.sh's own generator-call block (from
# REACHABLE_ARGS=() to the fi that closes the call), against a fake generator
# that records its arguments.
ARG_LOOP=$(awk '/^while \[\[ \$# -gt 0 \]\]; do/{f=1} f{print} f&&/^done/{exit}' "$RUN_SIM")
BLOCK=$(awk '/^    REACHABLE_ARGS=\(\)/{f=1} f{print} f&&/^    if "\$MONEROSIM_BIN" --config/{g=1} g&&/^    fi$/{exit}' "$RUN_SIM")
if [[ -z "$ARG_LOOP" ]] || ! grep -q 'fail_before_launch' <<<"$BLOCK"; then
    fail "could not extract the argument loop or the generator call from $RUN_SIM"
else
    cat > "$T/fake_gen" <<'GEN'
#!/bin/bash
echo "$*" > "$GEN_ARGS"
GEN
    chmod +x "$T/fake_gen"
    export GEN_ARGS="$T/gen_args"
    mkdir -p "$T/gen_archive"
    generator_args() {   # run_sim.sh's arguments in "$@"; prints the generator's
        rm -f "$GEN_ARGS"
        (
            eval "parse_args() { $ARG_LOOP
}"
            eval "$(grep -E '^(CLOCK_MODE|CLOCK_EXPLICIT|DAEMON_STDOUT_REQUEST)=' "$RUN_SIM" | sed 's/ *#.*//')"
            CONFIG=""; RUN_NAME=""; REACHABLE=""; TURNOVER_SESSION=""; TURNOVER_DOWNTIME=""
            TURNOVER_MAX_SESSION=""; KSM_OPTIN=false; SHOW_MONITOR=true; RUN_ANALYZE=false
            DO_BUILD=true; BLOCKCHAIN_ARCHIVE_PCT=""; ARCHIVE_BASE=""; RUN_DIR_FILE=""
            PREFLIGHT_ONLY=false; NO_ARCHIVE=false; NO_CLEAN=false; ALLOW_SHARED_PATHS=false
            DATA_BASE=""; RAMDISK_REQUEST=""; RAMDISK_PATH=""
            YELLOW=""; NC=""; usage(){ exit 0; }
            parse_args "$@"
            SHADOW_OUTPUT="$T/gen_out"; ARCHIVE_DIR="$T/gen_archive"; MONEROSIM_BIN="$T/fake_gen"
            log_info(){ :; }; log_ok(){ :; }; fail_before_launch(){ echo "fail_before_launch $*" >&2; exit 1; }
            eval "$BLOCK"
        ) >/dev/null 2>&1
        cat "$GEN_ARGS" 2>/dev/null
        return 0
    }
    got=$(generator_args --config cfg.yaml --reachable 0.15)
    [[ "$got" == "--config cfg.yaml --output $T/gen_out --reachable 0.15"* ]] \
        && pass "--reachable 0.15 -> generator --reachable 0.15" || fail "got '$got'"
    got=$(generator_args --config cfg.yaml --reachable 0)
    [[ "$got" == "--config cfg.yaml --output $T/gen_out --reachable 0" || "$got" == "--config cfg.yaml --output $T/gen_out --reachable 0 "* ]] \
        && pass "--reachable 0 is passed on, not dropped" || fail "got '$got'"
    got=$(generator_args --config cfg.yaml)
    [[ "$got" == "--config cfg.yaml --output $T/gen_out"* && "$got" != *--reachable* ]] \
        && pass "no flag -> no --reachable" || fail "got '$got'"
fi

echo "== $fails failure(s)"
exit $fails
