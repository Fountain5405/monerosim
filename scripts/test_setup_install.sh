#!/usr/bin/env bash
# test_setup_install.sh - setup.sh's install paths against a throwaway checkout
# whose build tools are stand-ins (scripts/fixture_install_lib.sh): nothing is
# compiled, pip-installed or copied into the real ~/.monerosim.
#   RUN-8 (b)  setup.sh --sim-binary-only: monerod-sim only, one shared build
#   RUN-8 (a)  refuses to replace binaries under this user's live runs (--force)
#   RUN-8      atomic installs (a running binary can be replaced)
#   RUN-15     --yes / EOF prompts, step 8 leaves nothing behind, live checks
#
# Usage: ./scripts/test_setup_install.sh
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

echo "== RUN-8(b): --sim-binary-only builds and installs monerod-sim, nothing else"
run_setup --sim-binary-only
check "exits 0" '[[ $rc -eq 0 ]]'
check "monerod-sim installed and executable" '[[ -x "$BIN/monerod-sim" ]]'
check "monerod-sim is the stub build" '"$BIN/monerod-sim" | grep -q "Monero stub"'
check "monerod-hf alias is a symlink to monerod-sim" '[[ "$(readlink "$BIN/monerod-hf")" == monerod-sim ]]'
check "provenance records base and patch hash" 'grep -q "^base: v0.test" "$BIN/monerod-sim.provenance" && grep -q "^patch_sha256: " "$BIN/monerod-sim.provenance"'
check "configure has setup.sh flags (no Trezor, no HIDAPI)" 'grep -q "^cmake .*-DUSE_DEVICE_TREZOR=OFF .*-DCMAKE_DISABLE_FIND_PACKAGE_HIDAPI=TRUE" "$STUB_LOG"'
check "only the daemon target is built" 'grep "^make " "$STUB_LOG" | grep -q " daemon" && ! grep "^make " "$STUB_LOG" | grep -q wallet_rpc_server'
check "no pip / cargo / sudo / curl" '! grep -qE "^(pip|pip3|cargo|sudo|curl|rustup) " "$STUB_LOG"'
check "no primary monerod or wallet-rpc installed" '[[ ! -e "$BIN/monerod" && ! -e "$BIN/monero-wallet-rpc" ]]'
check "no prompts (nothing asked)" '! grep -q "(Y/n)\|(y/N)" <<<"$out"'
check "no half-written temp file left in bin" '! ls "$BIN" | grep -q "\.new\."'
check "no venv work, no shadow_output, no cuprate" '[[ ! -d shadow_output ]] && ! grep -q "^cargo" "$STUB_LOG"'

echo "== RUN-8(b): a patch that no longer applies fails and leaves the old binary alone"
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"; chmod +x "$BIN/monerod-sim"
cp patches/series "$T/series.bak"
fx_bad_patch "$ROOT"
run_setup --sim-binary-only
check "exits non-zero" '[[ $rc -ne 0 ]]'
check "says which patch" 'grep -q "bad.patch no longer applies" <<<"$out"'
check "installed binary untouched" '[[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'
cp "$T/series.bak" patches/series

echo "== RUN-8(b): a failing build fails and leaves the old binary alone"
STUB_MAKE_FAIL=1 run_setup --sim-binary-only
check "exits non-zero" '[[ $rc -ne 0 ]]'
check "installed binary untouched" '[[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'

echo "== RUN-8(a): live runs of this user block the install, --force overrides"
pid=$(fx_live_run "$ROOT" 20260101_000000_campaign); pids+=("$pid")
: > "$STUB_LOG"
run_setup --sim-binary-only
check "refuses (exit 1)" '[[ $rc -eq 1 ]]'
check "names the live run" 'grep -q "20260101_000000_campaign" <<<"$out"'
check "mentions --force" 'grep -q -- "--force" <<<"$out"'
check "built nothing, replaced nothing" '! grep -q "^cmake" "$STUB_LOG" && [[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'
run_setup --sim-binary-only --force
check "--force installs anyway" '[[ $rc -eq 0 && "$("$BIN/monerod-sim")" == *"Monero stub"* ]]'
check "--force still names the live run" 'grep -q "20260101_000000_campaign" <<<"$out"'
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"

echo "== RUN-8(a): a live /tmp namespace counts too; dead or reused-pid runs do not"
kill "$pid"; wait "$pid" 2>/dev/null
rm -rf "${ROOT:?}/archived_runs/20260101_000000_campaign"
mkdir -p "$ROOT/archived_runs/20260101_000001_dead" "$MONEROSIM_TMP_ROOT/monerosim-20260101_000002_ns"
echo "999999 1" > "$ROOT/archived_runs/20260101_000001_dead/.owner_pid"
sleep 600 </dev/null >/dev/null 2>&1 & pid2=$!; pids+=("$pid2")
echo "$pid2 $(proc_starttime "$pid2")" > "$MONEROSIM_TMP_ROOT/monerosim-20260101_000002_ns/.owner_pid"
run_setup --sim-binary-only
check "tmp namespace with a live owner blocks" '[[ $rc -eq 1 ]] && grep -q "20260101_000002_ns" <<<"$out"'
echo "$pid2 1" > "$MONEROSIM_TMP_ROOT/monerosim-20260101_000002_ns/.owner_pid"
run_setup --sim-binary-only
check "same pid with another start time (pid reuse) does not block" '[[ $rc -eq 0 ]]'
echo "$pid2 $(proc_starttime "$pid2")" > "$MONEROSIM_TMP_ROOT/monerosim-20260101_000002_ns/.owner_pid"
# A run whose run_sim.sh is gone but whose Shadow lives (.shadow_pid, RUN-4):
# live once run_dirs.run_state reads it. Skipped until that lands.
rm -rf "${MONEROSIM_TMP_ROOT:?}/monerosim-20260101_000002_ns"
mkdir -p "$ROOT/archived_runs/20260101_000003_detached"
echo "999999 1" > "$ROOT/archived_runs/20260101_000003_detached/.owner_pid"
echo "$pid2 $(proc_starttime "$pid2")" > "$ROOT/archived_runs/20260101_000003_detached/.shadow_pid"
if (cd "$ROOT/scripts" && python3 -I -c 'import sys; sys.path.insert(0, "."); import run_dirs, pathlib; sys.exit(0 if run_dirs.run_state(pathlib.Path("../archived_runs/20260101_000003_detached")) == "live" else 1)'); then
    run_setup --sim-binary-only
    check "a detached Shadow (.shadow_pid) blocks" '[[ $rc -eq 1 ]] && grep -q "20260101_000003_detached" <<<"$out"'
else
    echo "  SKIP detached-Shadow case: run_dirs.run_state does not read .shadow_pid yet (RUN-4)"
fi
kill "$pid2" 2>/dev/null; wait "$pid2" 2>/dev/null
rm -rf "${ROOT:?}/archived_runs"

echo "== I-3: a Shadow of this user blocks the install even with no run dir or namespace here"
# A run on a scratch pool or from another checkout leaves no breadcrumb this
# checkout can see. Stand-in: a copy of sleep named shadow.
cp "$(command -v sleep)" "$T/shadow"
"$T/shadow" 600 </dev/null >/dev/null 2>&1 & pidS=$!; pids+=("$pidS")
sleep 0.2
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"; : > "$STUB_LOG"
MONEROSIM_GUARD_SHADOW_NAME=shadow run_setup --sim-binary-only
check "refuses (exit 1)" '[[ $rc -eq 1 ]]'
check "names the Shadow pid" 'grep -q "Shadow.*\b$pidS\b" <<<"$out"'
check "mentions --force" 'grep -q -- "--force" <<<"$out"'
check "built nothing, replaced nothing" '! grep -q "^cmake" "$STUB_LOG" && [[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'
MONEROSIM_GUARD_SHADOW_NAME=shadow run_setup --sim-binary-only --force
check "--force installs anyway, naming the pid" '[[ $rc -eq 0 && "$("$BIN/monerod-sim")" == *"Monero stub"* ]] && grep -q "\b$pidS\b" <<<"$out"'
kill "$pidS" 2>/dev/null; wait "$pidS" 2>/dev/null
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"

echo "== RUN-8: installs are atomic (a running binary can be replaced)"
mkdir -p "$T/atomic"
cp "$(command -v sleep)" "$T/atomic/monerod"
"$T/atomic/monerod" 600 </dev/null >/dev/null 2>&1 & pid3=$!; pids+=("$pid3")
sleep 0.2
printf '#!/bin/bash\necho NEW\n' > "$T/atomic/src"
if ( source "$ROOT/scripts/build_lib.sh" 2>/dev/null && install_atomic "$T/atomic/src" "$T/atomic/monerod" ); then
    check "install over a running binary succeeds" '[[ "$("$T/atomic/monerod")" == NEW ]]'
else
    fail "install_atomic over a running binary"
fi
check "the running process was not disturbed" 'kill -0 "$pid3" 2>/dev/null'
check "no temp files left" '[[ "$(ls "$T/atomic")" == $'"'"'monerod\nsrc'"'"' ]]'
kill "$pid3" 2>/dev/null; wait "$pid3" 2>/dev/null
check "no direct cp/rm into the bin dir outside install_atomic" \
    '! grep -nE "(cp|ln) (-[a-z]+ )*[^ ]+ \"?\\\$MONEROSIM_BIN|rm -f \"?\\\$MONEROSIM_BIN" "$ROOT/setup.sh" "$ROOT/update.sh"'

echo "== $fails failure(s)"
exit $fails
