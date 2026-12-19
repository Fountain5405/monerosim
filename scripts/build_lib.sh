#!/bin/bash
# shellcheck shell=bash
#
# build_lib.sh - the install-side pieces setup.sh and update.sh share:
# the monero configure flags, the monerod-sim build, atomic installs into
# ~/.monerosim/bin, and the "live runs" guard.
#
# Sourced by setup.sh and update.sh. The caller sets MONEROSIM_HOME,
# MONEROSIM_BIN and BUILD_JOBS (and FORCE=true for --force). Every function
# here returns non-zero on failure and never calls exit; the caller decides.
# MONEROSIM_TMP_ROOT (default /tmp) is where the guard looks for run
# namespaces; tests point it at a temp dir.

if [[ -n "${MONEROSIM_BUILD_LIB_SOURCED:-}" ]]; then
    return 0 2>/dev/null || exit 0
fi
MONEROSIM_BUILD_LIB_SOURCED=1

BUILD_LIB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$BUILD_LIB_ROOT/scripts/log_lib.sh"
source "$BUILD_LIB_ROOT/scripts/patch_series.sh"
source "$BUILD_LIB_ROOT/scripts/run_dir_lib.sh"

# Hardware-wallet support (Trezor, Ledger) is irrelevant inside Shadow and pulls
# the protobuf toolchain plus ~25 extra translation units into the wallet build.
# USE_DEVICE_TREZOR=OFF turns device_trezor into a stub (monero's own CheckTrezor
# option); CMAKE_DISABLE_FIND_PACKAGE_HIDAPI is CMake's generic off-switch for an
# optional find_package, and every Ledger source/define/link in monero is gated
# on HIDAPI_FOUND. Verified 2026-09-26: wallet_rpc_server links none of hidapi,
# libusb, udev or protobuf. monerod is unaffected either way.
MONERO_CMAKE_FLAGS=(-DCMAKE_BUILD_TYPE=Release -DUSE_DEVICE_TREZOR=OFF -DCMAKE_DISABLE_FIND_PACKAGE_HIDAPI=TRUE)

# install_atomic SRC DEST: copy SRC to a temp name in DEST's directory, then
# rename it over DEST. A process that starts meanwhile sees the old file or the
# new one, never a half-written one, and replacing a running binary cannot fail
# with "Text file busy" (a process that already exec'd keeps its old inode).
# rename() also replaces DEST itself when it is a symlink, rather than writing
# through it to the target.
install_atomic() {
    local src="$1" dest="$2" tmp
    tmp=$(mktemp "$dest.new.XXXXXX") || return 1
    if ! cp -f "$src" "$tmp" || ! chmod 755 "$tmp" || ! mv -f "$tmp" "$dest"; then
        rm -f "$tmp"
        return 1
    fi
}

# install_symlink_atomic TARGET DEST: point symlink DEST at TARGET (relative to
# DEST's directory) without a moment where DEST does not exist.
install_symlink_atomic() {
    local target="$1" dest="$2" tmp
    tmp="$dest.new.$$"
    rm -f "$tmp"
    ln -s "$target" "$tmp" && mv -fT "$tmp" "$dest" || { rm -f "$tmp"; return 1; }
}

# install_text_atomic DEST: DEST becomes stdin, atomically.
install_text_atomic() {
    local dest="$1" tmp
    tmp=$(mktemp "$dest.new.XXXXXX") || return 1
    if ! cat > "$tmp" || ! chmod 644 "$tmp" || ! mv -f "$tmp" "$dest"; then
        rm -f "$tmp"
        return 1
    fi
}

# guard_live_runs: ~/.monerosim/bin is shared by every checkout and worktree of
# this user, so replacing a binary affects every live run: daemons that start
# later (stagger, turnover, upgrade restarts) exec the new file, and the run's
# binary_provenance.txt describes the old one. Lists this user's live runs
# (scripts/run_sim_helpers.py my-live-runs) and this user's Shadow processes,
# and returns 1 naming them, unless FORCE=true. If the listing itself breaks
# it warns and goes by the Shadow processes alone.
guard_live_runs() {
    local live rc=0 shadows
    live=$(python3 "$BUILD_LIB_ROOT/scripts/run_sim_helpers.py" my-live-runs \
        --archive-base "$(run_dir_archive_base)" \
        --tmp-root "${MONEROSIM_TMP_ROOT:-/tmp}" 2>&1) || rc=$?
    if (( rc != 0 )); then
        log_warn "could not check for live runs (exit $rc): $live"
        live=""
    fi
    # The listing sees this checkout's archive base and /tmp. A run of another
    # checkout on a scratch pool, or with its daemon data dir pinned, leaves no
    # breadcrumb in either, but its Shadow is a process of this user.
    # MONEROSIM_GUARD_SHADOW_NAME: the process name looked for (tests).
    shadows=$(pgrep -u "$(id -u)" -x "${MONEROSIM_GUARD_SHADOW_NAME:-shadow}" | tr '\n' ' ' || true)
    shadows=${shadows% }
    [[ -n "$live" || -n "$shadows" ]] || return 0
    local run_id pid where say=log_err
    if [[ "${FORCE:-false}" == "true" ]]; then
        say=log_warn
        log_warn "--force: replacing binaries under live runs:"
    else
        log_err "Refusing to replace binaries in $MONEROSIM_BIN: these runs are live"
        log_err "(daemons they start later would exec the new build):"
    fi
    if [[ -n "$live" ]]; then
        while IFS=$'\t' read -r run_id pid where; do "$say" "  $run_id (pid $pid) $where"; done <<< "$live"
    fi
    [[ -z "$shadows" ]] || "$say" "  Shadow processes of this user are running: pid $shadows"
    [[ "${FORCE:-false}" == "true" ]] && return 0
    log_info "Wait for them to finish, or re-run with --force to replace the binaries anyway."
    return 1
}

# build_sim_monerod MONERO_DIR: build monerod-sim = vanilla monero (monero.pin)
# plus every patch in patches/series, applied in its order, and install it as
# $MONEROSIM_BIN/monerod-sim with the alias monerod-hf and the provenance file
# run_sim.sh checks. Nothing in $MONEROSIM_BIN changes until the build has
# succeeded; the live-runs guard runs again right before the install.
build_sim_monerod() {
    local monero_dir="$1"
    local patches=()
    mapfile -t patches < <(patch_series_paths "$BUILD_LIB_ROOT")
    if [[ ${#patches[@]} -eq 0 ]]; then
        log_err "patches/series lists no patches"
        return 1
    fi
    local p
    for p in "${patches[@]}"; do
        if [[ ! -f "$p" ]]; then
            log_err "Patch not found: $p"
            return 1
        fi
    done
    if [[ ! -d "$monero_dir/.git" ]]; then
        log_err "Monero checkout not found at $monero_dir (run the main ./setup.sh first)"
        return 1
    fi
    local monero_ref
    monero_ref=$(tr -d '[:space:]' < "$BUILD_LIB_ROOT/monero.pin")
    log_info "Building monerod-sim ($monero_ref + vendored patches)..."

    # Build in a DETACHED WORKTREE of the pinned checkout. The patches are
    # applied there and only there: the main checkout (and the primary
    # monerod built from it) stays byte-for-byte vanilla. Recreated from
    # scratch every run so no stale patch state can survive; ccache keeps the
    # rebuild cheap.
    local sim_build_dir="$MONEROSIM_HOME/build/monero-sim"
    mkdir -p "$MONEROSIM_HOME/build"
    local d
    for d in "$sim_build_dir" "$MONEROSIM_HOME/build/monero-hf"; do
        if [[ -d "$d" ]]; then
            git -C "$monero_dir" worktree remove --force "$d" 2>/dev/null || rm -rf "${d:?}"
        fi
    done
    git -C "$monero_dir" worktree prune 2>/dev/null || true
    git -C "$monero_dir" fetch --tags --force origin >/dev/null 2>&1 || true
    if ! git -C "$monero_dir" worktree add --detach "$sim_build_dir" "$monero_ref"; then
        log_err "Could not create monero worktree at $monero_ref (see monero.pin)"
        return 1
    fi

    # Tripwire: when monero.pin moves past what a patch applies to, fail
    # loudly here instead of drifting silently. Patches are applied in order,
    # so each check runs against the tree with the earlier ones already in.
    for p in "${patches[@]}"; do
        if ! git -C "$sim_build_dir" apply --check "$p"; then
            log_err "${p#"$BUILD_LIB_ROOT"/} no longer applies to monero $monero_ref"
            log_err "The patch must be rebased onto the new pin (or upstreamed)."
            return 1
        fi
        git -C "$sim_build_dir" apply "$p" || return 1
    done
    (cd "$sim_build_dir" && git submodule update --init --recursive) || return 1

    log_info "Building patched monerod (monerod-sim, -j${BUILD_JOBS}) - this takes a while..."
    if ! (cd "$sim_build_dir" && mkdir -p build/release && cd build/release \
          && cmake "${MONERO_CMAKE_FLAGS[@]}" ../.. > cmake.log 2>&1 \
          && nice -n10 make -j"$BUILD_JOBS" daemon); then
        log_err "monerod-sim build failed (see $sim_build_dir/build/release/cmake.log)"
        return 1
    fi

    guard_live_runs || return 1
    mkdir -p "$MONEROSIM_BIN"
    install_atomic "$sim_build_dir/build/release/bin/monerod" "$MONEROSIM_BIN/monerod-sim" || {
        log_err "Could not install $MONEROSIM_BIN/monerod-sim"
        return 1
    }
    # Alias for configs that predate the combined build (daemon: monerod-hf);
    # the hard fork and eclipse scenarios both name it.
    install_symlink_atomic monerod-sim "$MONEROSIM_BIN/monerod-hf" || return 1
    rm -f "$MONEROSIM_BIN/monerod-hf.provenance"
    {
        echo "binary: monerod-sim (alias: monerod-hf)"
        echo "base: $monero_ref (monero.pin)"
        for p in "${patches[@]}"; do
            echo "patch: ${p#"$BUILD_LIB_ROOT"/}"
            echo "patch_sha256: $(sha256sum "$p" | cut -d' ' -f1)"
        done
        echo "built: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } | install_text_atomic "$MONEROSIM_BIN/monerod-sim.provenance" || return 1
    log_ok "Installed monerod-sim to $MONEROSIM_BIN/monerod-sim (alias monerod-hf)"
}
