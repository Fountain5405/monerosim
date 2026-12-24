#!/bin/bash
#
# cargo_lib.sh - which cargo builds monerosim. Sourced by run_sim.sh, update.sh
# and scripts/scaling_test.sh.

# use_setup_cargo CARGO_TOML
# setup.sh installs Rust with rustup when the system has none, or one that is
# too old. Only a new login shell has ~/.cargo/bin on PATH, so in the terminal
# setup.sh ran in, `cargo` is still missing or still the old one. Put
# ~/.cargo/bin first when that is so; a recent enough cargo of the user's own
# is left alone.
use_setup_cargo() {
    local ours="$HOME/.cargo/bin" need have
    [[ -x "$ours/cargo" ]] || return 0
    if command -v cargo > /dev/null 2>&1; then
        [[ "$(command -v cargo)" != "$ours/cargo" ]] || return 0
        need=$(sed -n 's/^rust-version *= *"\([0-9.]*\)".*/\1/p' "$1")
        have=$(rustc --version 2>/dev/null) || have=""
        [[ "$need" =~ ^([0-9]+)\.([0-9]+) ]] || return 0
        need=$((BASH_REMATCH[1] * 1000 + BASH_REMATCH[2]))
        [[ "$have" =~ ([0-9]+)\.([0-9]+) ]] || return 0
        (( BASH_REMATCH[1] * 1000 + BASH_REMATCH[2] < need )) || return 0
    fi
    export PATH="$ours:$PATH"
}
