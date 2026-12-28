#!/usr/bin/env bash
# test_update_sh.sh - update.sh (RUN-7, and its half of RUN-8) against a
# throwaway checkout with a local origin and stand-in build tools
# (scripts/fixture_install_lib.sh). Nothing is pulled from the network, compiled
# or copied into the real ~/.monerosim.
#   - pulls only when asked: a component flag or a detached HEAD means --no-pull
#   - --pull forces a pull; on a detached HEAD it never pulls or switches branch
#   - every rebuild failure exits non-zero and never prints "Update complete!"
#   - help text says monero is pinned by monero.pin
#   - refuses to install over binaries under live runs unless --force
#
# Usage: ./scripts/test_update_sh.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T=$(mktemp -d "${TMPDIR:-/tmp}/updatesh.XXXX") || { echo "mktemp failed" >&2; exit 1; }
pids=()
cleanup() { local p; for p in "${pids[@]:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null; done; rm -rf "${T:?}"; }
trap cleanup EXIT
fails=0
pass(){ echo "  PASS $*"; }
fail(){ echo "  FAIL $*"; fails=$((fails+1)); }
check(){ if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi; }
# shellcheck source=fixture_install_lib.sh
source "$REPO/scripts/fixture_install_lib.sh"

ROOT="$T/root"
fx_make_root "$ROOT"
BIN="$HOME/.monerosim/bin"
mkdir -p "$BIN"
cd "$ROOT" || exit 1

run_update() { out=$(bash ./update.sh "$@" </dev/null 2>&1); rc=$?; }
head_of() { git -C "$ROOT" rev-parse HEAD; }
reset_root() { git -C "$ROOT" checkout -q main 2>/dev/null; git -C "$ROOT" reset -q --hard "$BASE"; }
BASE=$(head_of)
TIP=$(fx_upstream_commit "$ROOT")

echo "== default (no component flag, on a branch): pulls"
run_update
check "exit 0" '[[ $rc -eq 0 ]]'
check "HEAD moved to origin's tip" '[[ "$(head_of)" == "$TIP" ]]'

echo "== a component flag means --no-pull"
for flag in --sim-binary --shadow --monero --cuprate; do
    reset_root
    run_update "$flag"
    check "$flag: exit 0, HEAD unchanged" '[[ $rc -eq 0 && "$(head_of)" == "$BASE" ]]'
done
reset_root
run_update --hardfork
check "--hardfork (synonym of --sim-binary): HEAD unchanged" '[[ $rc -eq 0 && "$(head_of)" == "$BASE" ]]'

echo "== --no-pull and --pull"
reset_root
run_update --no-pull
check "--no-pull alone: HEAD unchanged" '[[ $rc -eq 0 && "$(head_of)" == "$BASE" ]]'
run_update --pull --sim-binary
check "--pull with a component flag pulls" '[[ $rc -eq 0 && "$(head_of)" == "$TIP" ]]'

echo "== detached HEAD (a pinned worktree): never switches branch, never pulls"
reset_root
git -C "$ROOT" checkout -q --detach
run_update
check "no flags: exit 0, still detached at the same commit" '[[ $rc -eq 0 && "$(head_of)" == "$BASE" && -z "$(git -C "$ROOT" branch --show-current)" ]]'
check "says it is not pulling" 'grep -qi "detached" <<<"$out"'
run_update --sim-binary
check "with a component flag: same" '[[ $rc -eq 0 && "$(head_of)" == "$BASE" && -z "$(git -C "$ROOT" branch --show-current)" ]]'
run_update --pull
check "--pull on a detached HEAD fails loudly and moves nothing" '[[ $rc -ne 0 && "$(head_of)" == "$BASE" && -z "$(git -C "$ROOT" branch --show-current)" ]]'
reset_root

echo "== on another branch, declining the switch must not pull main into it"
git -C "$ROOT" checkout -q -b topic
run_update
check "topic branch untouched (no prompt answer = no switch, no pull)" '[[ "$(git -C "$ROOT" rev-parse HEAD)" == "$BASE" ]]'
reset_root; git -C "$ROOT" branch -q -D topic

echo "== help text"
out=$(bash ./update.sh --help);
check "monero is described as pinned by monero.pin, not 'branch: master'" '! grep -q "branch: master" <<<"$out" && grep -q "monero.pin" <<<"$out"'
check "documents --no-pull, --pull and --force" 'grep -q -- "--no-pull" <<<"$out" && grep -q -- "--pull" <<<"$out" && grep -q -- "--force" <<<"$out"'

echo "== --sim-binary --rebuild: shared build, same configure flags as setup.sh"
: > "$STUB_LOG"
run_update --sim-binary --rebuild
check "exit 0 and 'Update complete!'" '[[ $rc -eq 0 ]] && grep -q "Update complete!" <<<"$out"'
check "monerod-sim installed, alias and provenance" '[[ -x "$BIN/monerod-sim" && "$(readlink "$BIN/monerod-hf")" == monerod-sim ]] && grep -q "^patch_sha256: " "$BIN/monerod-sim.provenance"'
check "configure has the Trezor/HIDAPI flags (RUN-15)" 'grep -q "^cmake .*-DUSE_DEVICE_TREZOR=OFF .*-DCMAKE_DISABLE_FIND_PACKAGE_HIDAPI=TRUE" "$STUB_LOG"'
check "HEAD unchanged (no pull)" '[[ "$(head_of)" == "$BASE" ]]'

echo "== rebuild failures exit non-zero, never 'Update complete!'"
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"
cp patches/series "$T/series.bak"
fx_bad_patch "$ROOT"
run_update --sim-binary --rebuild
check "patch no longer applies: exit non-zero" '[[ $rc -ne 0 ]]'
check "  and no 'Update complete!'" '! grep -q "Update complete" <<<"$out"'
check "  and the old binary is untouched" '[[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'
cp "$T/series.bak" patches/series
STUB_MAKE_FAIL=1 run_update --sim-binary --rebuild
check "make fails: exit non-zero, no 'Update complete!'" '[[ $rc -ne 0 ]] && ! grep -q "Update complete" <<<"$out"'
STUB_CMAKE_FAIL=1 run_update --sim-binary --rebuild
check "cmake fails: exit non-zero, no 'Update complete!'" '[[ $rc -ne 0 ]] && ! grep -q "Update complete" <<<"$out"'
STUB_SHADOW_FAIL=1 run_update --shadow --rebuild
check "shadow build fails: exit non-zero, no 'Update complete!'" '[[ $rc -ne 0 ]] && ! grep -q "Update complete" <<<"$out"'
STUB_CARGO_FAIL=1 run_update --cuprate --rebuild
check "cuprated build fails: exit non-zero, no 'Update complete!'" '[[ $rc -ne 0 ]] && ! grep -q "Update complete" <<<"$out"'
STUB_MAKE_FAIL=1 run_update --monero --rebuild
check "monero build fails: exit non-zero, no 'Update complete!'" '[[ $rc -ne 0 ]] && ! grep -q "Update complete" <<<"$out"'
mv "$ROOT/sibling_repos/monero" "$T/monero.away"
run_update --sim-binary --rebuild
check "monero checkout missing: exit non-zero, says so" '[[ $rc -ne 0 ]] && grep -q "Monero checkout not found\|monero checkout not found" <<<"$out" && ! grep -q "Update complete" <<<"$out"'
mv "$T/monero.away" "$ROOT/sibling_repos/monero"

echo "== --rebuild successes still complete"
run_update --cuprate --rebuild
check "cuprated rebuild: exit 0, installed" '[[ $rc -eq 0 && -x "$BIN/cuprated" ]] && grep -q "Update complete!" <<<"$out"'
: > "$STUB_LOG"
run_update --monero --rebuild
check "monero rebuild: exit 0, monerod and wallet-rpc installed" '[[ $rc -eq 0 && -x "$BIN/monerod" && -x "$BIN/monero-wallet-rpc" ]] && grep -q "Update complete!" <<<"$out"'
check "monero configure has the Trezor/HIDAPI flags too (RUN-15)" 'grep "^cmake " "$STUB_LOG" | head -1 | grep -q -- "-DUSE_DEVICE_TREZOR=OFF"'
check "no half-written temp files in bin" '! ls "$BIN" | grep -q "\.new\."'

echo "== in the terminal setup.sh ran in, the rebuild uses the Rust it installed"
# An old Rust on PATH, a recent one only in ~/.cargo/bin, which logs as rustup-cargo.
mkdir -p "$HOME/.cargo/bin" "$T/oldrust"
printf '#!/bin/bash\necho "rustc 1.75.0 (stub)"\n' > "$T/oldrust/rustc"
printf '#!/bin/bash\necho "rustc 1.90.0 (stub)"\n' > "$HOME/.cargo/bin/rustc"
printf '#!/bin/bash\necho "rustup-cargo $*" >> "$STUB_LOG"\nSTUB_LOG=/dev/null exec "%s/stubs/cargo" "$@"\n' "$T" > "$HOME/.cargo/bin/cargo"
chmod +x "$T/oldrust/rustc" "$HOME/.cargo/bin/rustc" "$HOME/.cargo/bin/cargo"
reset_root; cp "$REPO/Cargo.toml" Cargo.toml; : > "$STUB_LOG"
PATH="$T/oldrust:$PATH" run_update --all --no-pull --rebuild
check "exit 0" '[[ $rc -eq 0 ]]'
check "monerosim built with ~/.cargo/bin/cargo" 'grep -qx "rustup-cargo build --release" "$STUB_LOG"'
check "nothing built with the old one" '! grep -q "^cargo " "$STUB_LOG"'
git -C "$ROOT" checkout -q -- Cargo.toml
mv "$HOME/.cargo" "$T/cargo.used"      # the cases below have no rustup

echo "== RUN-8(a): live runs block a rebuild's install, --force overrides"
printf '#!/bin/bash\necho OLD-BINARY\n' > "$BIN/monerod-sim"
pid=$(fx_live_run "$ROOT" 20260101_000000_campaign); pids+=("$pid")
: > "$STUB_LOG"
run_update --sim-binary --rebuild
check "refuses: exit non-zero, names the run, mentions --force" '[[ $rc -ne 0 ]] && grep -q "20260101_000000_campaign" <<<"$out" && grep -q -- "--force" <<<"$out"'
check "built nothing, replaced nothing" '! grep -q "^cmake" "$STUB_LOG" && [[ "$("$BIN/monerod-sim")" == OLD-BINARY ]]'
run_update --sim-binary
check "no --rebuild installs nothing, so live runs do not block it" '[[ $rc -eq 0 ]]'
run_update --sim-binary --rebuild --force
check "--force installs" '[[ $rc -eq 0 && "$("$BIN/monerod-sim")" == *"Monero stub"* ]]'

echo "== P-1: a failed checkout or pull is an error, not 'already up to date'"
kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null      # no live run: the guard is not what stops these
reset_root
echo v9.nope > shadowformonero.pin; : > "$STUB_LOG"
run_update --shadow --rebuild
check "shadow pin that cannot be checked out: exit non-zero" '[[ $rc -ne 0 ]]'
check "says the checkout failed" 'grep -q "Could not check out shadowformonero v9.nope" <<<"$out"'
check "not reported as already there, not 'Update complete!'" '! grep -q "already at\|Update complete" <<<"$out"'
check "nothing built or installed" '! grep -q "^shadow-setup" "$STUB_LOG"'
check "version stamp untouched" '[[ "$(cat "$HOME/.monerosim/SHADOWFORMONERO_VERSION")" == v0.test ]]'
git -C "$ROOT" checkout -q -- shadowformonero.pin
for comp in monero cuprate; do
    echo v9.nope > "$comp.pin"; : > "$STUB_LOG"
    run_update "--$comp" --rebuild
    check "$comp pin that cannot be checked out: exit non-zero, nothing built" '[[ $rc -ne 0 ]] && ! grep -qE "^(make|cmake|cargo) " "$STUB_LOG" && ! grep -q "Update complete" <<<"$out"'
    git -C "$ROOT" checkout -q -- "$comp.pin"
done
url=$(git -C "$ROOT" remote get-url origin)
git -C "$ROOT" remote set-url origin "$T/no-such-remote"
run_update --pull
check "a pull that fails: exit non-zero" '[[ $rc -ne 0 ]]'
check "says the pull failed" 'grep -q "Could not pull monerosim" <<<"$out"'
check "not 'already up to date', not 'Update complete!'" '! grep -q "already up to date\|Update complete" <<<"$out"'
git -C "$ROOT" remote set-url origin "$url"
run_update --pull
check "with the remote back, the pull works again" '[[ $rc -eq 0 && "$(head_of)" == "$TIP" ]]'

echo "== N-7: a run that goes live during the Shadow build blocks its install"
reset_root; : > "$STUB_LOG"
pidL=$(fx_live_run "$T/staged" 20260101_000009_late); pids+=("$pidL")
export STUB_SHADOW_BUILD_HOOK="mkdir -p '$ROOT/archived_runs' && mv '$T/staged/archived_runs/20260101_000009_late' '$ROOT/archived_runs/'"
run_update --shadow --rebuild
unset STUB_SHADOW_BUILD_HOOK
check "exit non-zero, names the run" '[[ $rc -ne 0 ]] && grep -q "20260101_000009_late" <<<"$out"'
check "built, but did not install" 'grep -q "^shadow-setup build" "$STUB_LOG" && ! grep -q "^shadow-setup install" "$STUB_LOG"'
check "version stamp untouched" '[[ "$(cat "$HOME/.monerosim/SHADOWFORMONERO_VERSION")" == v0.test ]]'
kill "$pidL" 2>/dev/null; wait "$pidL" 2>/dev/null; rm -rf "${ROOT:?}/archived_runs/20260101_000009_late"

echo "== $fails failure(s)"
exit $fails
