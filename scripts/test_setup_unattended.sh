#!/usr/bin/env bash
# test_setup_unattended.sh - RUN-15's setup.sh items, against a throwaway
# checkout whose build tools are stand-ins (scripts/fixture_install_lib.sh):
#   - one copy of the monerod-sim build and of the monero configure flags
#   - no dead `if [[ $? ... ]]` checks; the failure messages they promised are live
#   - without --yes, EOF on a prompt names the prompt and exits 1
#   - --yes takes every prompt's default, and step 8 leaves nothing behind
#
# Usage: ./scripts/test_setup_unattended.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T=$(mktemp -d "${TMPDIR:-/tmp}/setupinst.XXXX") || { echo "mktemp failed" >&2; exit 1; }
pids=()
cleanup() { local p; for p in "${pids[@]:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null; done; rm -rf "${T:?}"; }
trap cleanup EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi; }
# shellcheck source=fixture_install_lib.sh
source "$REPO/scripts/fixture_install_lib.sh"
# shellcheck source=run_dir_lib.sh
source "$REPO/scripts/run_dir_lib.sh"

ROOT="$T/root"
fx_make_root "$ROOT"
BIN="$HOME/.monerosim/bin"
cd "$ROOT" || exit 1

run_setup() { out=$(bash ./setup.sh "$@" </dev/null 2>&1); rc=$?; }

echo "== RUN-15: one copy of the monerod-sim build and of the configure flags"
check "setup.sh and update.sh have no worktree/patch loop of their own" \
    '! grep -q "worktree add\|apply --check" "$ROOT/setup.sh" "$ROOT/update.sh"'
check "the Trezor/HIDAPI flags live only in build_lib.sh" \
    '[[ "$(grep -l USE_DEVICE_TREZOR "$ROOT/setup.sh" "$ROOT/update.sh" "$ROOT/scripts/build_lib.sh" 2>/dev/null)" == "$ROOT/scripts/build_lib.sh" ]]'
check "no dead '\$? -ne 0' checks after set -e commands" \
    '! grep -nE "if \[\[ \\\$\? -(ne|eq) 0 \]\]" "$ROOT/setup.sh" "$ROOT/update.sh"'

echo "== RUN-15: unattended setup. Without --yes, EOF names the prompt and exits 1"
run_setup
check "exit 1" '[[ $rc -eq 1 ]]'
check "names the prompt that needed an answer" 'grep -q "Proceed with setup" <<<"$out" && grep -qi "no answer\|stdin" <<<"$out"'
check "tells how to run unattended" 'grep -q -- "--yes" <<<"$out"'
check "did nothing before asking" '! grep -q "^cargo\|^pip" "$STUB_LOG"'

echo "== RUN-15: --yes takes every default; step 8 leaves nothing behind"
: > "$STUB_LOG"
run_setup --yes
check "exit 0" '[[ $rc -eq 0 ]]'
check "built monerosim and installed monerod + wallet-rpc" 'grep -q "^cargo build --release" "$STUB_LOG" && [[ -x "$BIN/monerod" && -x "$BIN/monero-wallet-rpc" ]]'
check "the test-simulation prompt took its default (N)" 'grep -q "Skipping test simulation" <<<"$out"'
check "step 8 did not generate into ./shadow_output" '[[ ! -e shadow_output ]]'
check "step 8 generated into a temp dir and used private namespaces" \
    'grep -q "^gen-env DAEMON=[^ ]\+ SHARED=[^ ]\+" "$STUB_LOG" && ! grep -q "^gen-env DAEMON= " "$STUB_LOG"'
check "no monerosim-* namespace left in the tmp root" '[[ -z "$(ls "$MONEROSIM_TMP_ROOT")" ]]'
gen_dirs=$(grep "^monerosim " "$STUB_LOG" | sed 's/.*--output //')
check "step 8's temp dir was removed" '[[ -n "$gen_dirs" && ! -e "$gen_dirs" ]]'

echo "== RUN-15: live checks. A failing cmake or cargo is reported, not silently fatal"
STUB_CMAKE_FAIL=1 run_setup --yes
check "cmake failure: exit non-zero with the message" '[[ $rc -ne 0 ]] && grep -q "Failed to configure Monero" <<<"$out"'
STUB_CARGO_FAIL=1 run_setup --yes
check "cargo failure: exit non-zero with the message" '[[ $rc -ne 0 ]] && grep -q "Failed to build MoneroSim" <<<"$out"'
STUB_MAKE_FAIL=1 run_setup --yes
check "make failure: exit non-zero with the message" '[[ $rc -ne 0 ]] && grep -q "Failed to build Monero binaries" <<<"$out"'

echo "== N-7: a run that goes live during the Shadow build blocks its install"
echo v0.old > "$HOME/.monerosim/SHADOWFORMONERO_VERSION"; : > "$STUB_LOG"     # stale stamp: setup.sh reinstalls Shadow
pidL=$(fx_live_run "$T/staged" 20260101_000009_late); pids+=("$pidL")
export STUB_SHADOW_BUILD_HOOK="mkdir -p '$ROOT/archived_runs' && mv '$T/staged/archived_runs/20260101_000009_late' '$ROOT/archived_runs/'"
run_setup --yes
unset STUB_SHADOW_BUILD_HOOK
check "exit non-zero, names the run" '[[ $rc -ne 0 ]] && grep -q "20260101_000009_late" <<<"$out"'
check "built, but did not install" 'grep -q "^shadow-setup build" "$STUB_LOG" && ! grep -q "^shadow-setup install" "$STUB_LOG"'
check "version stamp untouched" '[[ "$(cat "$HOME/.monerosim/SHADOWFORMONERO_VERSION")" == v0.old ]]'
kill "$pidL" 2>/dev/null; wait "$pidL" 2>/dev/null; rm -rf "${ROOT:?}/archived_runs/20260101_000009_late"

echo "== $fails failure(s)"
exit $fails
