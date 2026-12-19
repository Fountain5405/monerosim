#!/usr/bin/env bash
# test_run_sim_args.sh - run_sim.sh's command line.
#   - an option missing its value says "<option> needs a value" and exits 2
#     (not bash's "$2: unbound variable");
#   - a --config path relative to the caller's directory is found, although
#     run_sim.sh works from the checkout;
#   - a --config path relative to the checkout still works from elsewhere.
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

echo "== $fails failure(s)"
exit $fails
