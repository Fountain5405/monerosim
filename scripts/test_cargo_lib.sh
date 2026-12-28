#!/usr/bin/env bash
# test_cargo_lib.sh - run_sim.sh and update.sh build with the Rust setup.sh
# installed, also in the terminal setup.sh ran in, whose PATH does not have it.
#
# use_setup_cargo against a fake HOME and stand-in toolchains, then the real
# prebuild_generator of run_sim.sh and the real build step of scaling_test.sh.
#
# Usage: ./scripts/test_cargo_lib.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T=$(mktemp -d "${TMPDIR:-/tmp}/cargotest.XXXX") || { echo "mktemp failed" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT
fails=0
check(){ local what="$1" got="$2" want="$3"; if [[ "$got" == "$want" ]]; then echo "  PASS $what"; else echo "  FAIL $what: got '$got', want '$want'"; fails=$((fails+1)); fi; }

toolchain() {   # DIR NAME VERSION
    mkdir -p "$1"
    printf '#!/bin/bash\necho "%s $*" >> "%s/calls"\n' "$2" "$T" > "$1/cargo"
    printf '#!/bin/bash\necho "rustc %s (stand-in)"\n' "$3" > "$1/rustc"
    chmod +x "$1/cargo" "$1/rustc"
}
toolchain "$T/home/.cargo/bin" rustup 1.100.1
toolchain "$T/old" old 1.75.0
toolchain "$T/new" new 1.80.0
toolchain "$T/v181" v181 1.81.0
toolchain "$T/v182" v182 1.82.0
mkdir -p "$T/nohome" "$T/repo/scripts" "$T/base"
for c in bash sed mktemp rm tail env mkdir dirname; do ln -s "$(command -v "$c")" "$T/base/$c"; done
printf '[package]\nname = "x"\nrust-version = "1.80"\n' > "$T/repo/Cargo.toml"

# which PATH HOME [CARGO_TOML]: the cargo that would build
which_cargo() { env -i PATH="$1" HOME="$2" bash -c 'set -euo pipefail; source "$1"; use_setup_cargo "$2"; command -v cargo || echo none' _ "$REPO/scripts/cargo_lib.sh" "${3:-$T/repo/Cargo.toml}"; }
R="$T/home/.cargo/bin"
echo "== use_setup_cargo"
check "no cargo on PATH: the one setup.sh installed" "$(which_cargo "$T/base" "$T/home")" "$R/cargo"
check "an old system cargo: the one setup.sh installed" "$(which_cargo "$T/old:$T/base" "$T/home")" "$R/cargo"
check "on PATH behind an old one: put first" "$(which_cargo "$T/old:$T/base:$R" "$T/home")" "$R/cargo"
check "a recent enough one of the user's own is kept" "$(which_cargo "$T/new:$T/base" "$T/home")" "$T/new/cargo"
check "already first: kept" "$(which_cargo "$R:$T/base" "$T/home")" "$R/cargo"
check "nothing from setup.sh: unchanged" "$(which_cargo "$T/old:$T/base" "$T/nohome")" "$T/old/cargo"

echo "== the minimum of this checkout"
toml_min=$(sed -n 's/^rust-version *= *"\([0-9]*\.[0-9]*\).*/\1/p' "$REPO/Cargo.toml")
setup_min=$(sed -n 's/^MIN_RUST_VERSION="\([0-9]*\.[0-9]*\).*/\1/p' "$REPO/setup.sh")
check "Cargo.toml and setup.sh name the same Rust" "$toml_min" "${setup_min:-no MIN_RUST_VERSION}"
check "a system Rust 1.81 is too old" "$(which_cargo "$T/v181:$T/base" "$T/home" "$REPO/Cargo.toml")" "$R/cargo"
check "a system Rust 1.82 is kept" "$(which_cargo "$T/v182:$T/base" "$T/home" "$REPO/Cargo.toml")" "$T/v182/cargo"

fn() { awk -v fn="^$2\\(\\) \\{" '$0 ~ fn {f=1} f{print} f&&/^\}/{exit}' "$REPO/$1"; }
echo "== the scripts that build"
env -i PATH="$T/old:$T/base" HOME="$T/home" bash -c 'set -euo pipefail; source "$1"; eval "$2"
    log_info(){ :; }; log_ok(){ :; }; log_err(){ :; }; DO_BUILD=true; SCRIPT_DIR="$3"; cd "$3"; prebuild_generator' \
    _ "$REPO/scripts/cargo_lib.sh" "$(fn run_sim.sh prebuild_generator)" "$T/repo"
check "run_sim.sh:prebuild_generator" "$(cat "$T/calls" 2>/dev/null)" "rustup build --release"
check "run_sim.sh sources cargo_lib.sh" "$(grep -cE '^source .*cargo_lib\.sh"' "$REPO/run_sim.sh")" 1

# The real script, up to its build: both cargos fail, which ends it there.
# (update.sh is run for real by test_update_sh.sh.)
toolchain "$T/home_fail/.cargo/bin" rustup-scaling 1.100.1
toolchain "$T/old_fail" old-scaling 1.75.0
echo 'exit 1' >> "$T/home_fail/.cargo/bin/cargo"
echo 'exit 1' >> "$T/old_fail/cargo"
: > "$T/calls"
env -i PATH="$T/old_fail:$T/base" HOME="$T/home_fail" VIRTUAL_ENV=none \
    bash "$REPO/scripts/scaling_test.sh" --agents 10 --duration 60 --timeout 60 > /dev/null 2>&1
check "scaling_test.sh" "$(cat "$T/calls")" "rustup-scaling build --release"

echo "== $fails failure(s)"
exit $((fails > 0))
