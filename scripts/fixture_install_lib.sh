#!/usr/bin/env bash
# fixture_install_lib.sh - fixture for test_setup_install.sh, test_setup_unattended.sh and test_update_sh.sh.
#
# Builds a throwaway "monerosim checkout" in a temp dir: copies of setup.sh,
# update.sh and the scripts they source, a real git repo with a local bare
# origin, tiny real sibling repos (monero, shadowformonero, cuprate), two toy
# patches, and stand-ins for every tool that would build or install
# (cmake, make, cargo, pip, sudo, ...) first on PATH. Nothing here compiles,
# pip-installs or touches the real ~/.monerosim: HOME points into the fixture.
#
# Sourced, not run. The caller sets T (temp dir) and REPO (the real checkout)
# and has pass/fail helpers.

# fx_stubs DIR: tool stand-ins. Each logs "<tool> <args>" to $STUB_LOG.
fx_stubs() {
    local d="$1"; mkdir -p "$d"
    local t
    for t in pip pip3 curl rustup apt-get dnf yum pacman zypper; do
        printf '#!/bin/bash\necho "%s $*" >> "$STUB_LOG"\nexit 0\n' "$t" > "$d/$t"
    done
    # sudo must never run anything: log it, succeed, do nothing.
    printf '#!/bin/bash\necho "sudo $*" >> "$STUB_LOG"\nexit 0\n' > "$d/sudo"
    printf '#!/bin/bash\necho "pkg-config $*" >> "$STUB_LOG"\nexit 0\n' > "$d/pkg-config"
    printf '#!/bin/bash\nexit 0\n' > "$d/clang"
    printf '#!/bin/bash\necho "rustc 1.90.0 (stub)"\n' > "$d/rustc"
    cat > "$d/cmake" <<'EOS'
#!/bin/bash
echo "cmake $*" >> "$STUB_LOG"
[[ "$1" == "--version" ]] && { echo "cmake version 3.28.0"; exit 0; }
[[ -n "${STUB_CMAKE_FAIL:-}" ]] && exit 1
exit 0
EOS
    cat > "$d/make" <<'EOS'
#!/bin/bash
echo "make $*" >> "$STUB_LOG"
[[ -n "${STUB_MAKE_FAIL:-}" ]] && exit 1
mkdir -p bin
for b in monerod monero-wallet-rpc; do
    printf '#!/bin/bash\necho "Monero stub v0.test %s"\n' "${STUB_BUILD_TAG:-built}" > "bin/$b"
    chmod +x "bin/$b"
done
exit 0
EOS
    cat > "$d/cargo" <<'EOS'
#!/bin/bash
echo "cargo $*" >> "$STUB_LOG"
[[ -n "${STUB_CARGO_FAIL:-}" ]] && exit 1
mkdir -p target/release
printf '#!/bin/bash\necho "monerosim $*" >> "$STUB_LOG"\necho "gen-env DAEMON=${MONEROSIM_DAEMON_DATA_DIR:-} SHARED=${MONEROSIM_SHARED_DIR:-}" >> "$STUB_LOG"\nwhile [[ $# -gt 0 ]]; do [[ "$1" == --output ]] && out="$2"; shift; done\nmkdir -p "$out" && echo cfg > "$out/shadow_agents.yaml"\n[[ -z "${MONEROSIM_DAEMON_DATA_DIR:-}" ]] && mkdir -p "${MONEROSIM_TMP_ROOT:-/tmp}/monerosim-stub-$$"\n[[ -n "${MONEROSIM_DAEMON_DATA_DIR:-}" ]] && mkdir -p "$MONEROSIM_DAEMON_DATA_DIR"\nexit 0\n' > target/release/monerosim
printf '#!/bin/bash\necho cuprated stub\n' > target/release/cuprated
chmod +x target/release/monerosim target/release/cuprated
exit 0
EOS
    chmod +x "$d"/*
}

# fx_git_repo DIR [TAG]: a git repo at DIR with a local bare origin
# (DIR.origin.git), one commit, tag TAG (default v0.test), branch main.
fx_git_repo() {
    local dir="$1" tag="${2:-v0.test}"
    git init -q -b main "$dir"
    git -C "$dir" config user.email t@example.invalid
    git -C "$dir" config user.name t
    [[ -e "$dir/README" ]] || echo base > "$dir/README"
    git -C "$dir" add -A
    git -C "$dir" commit -q -m base
    git -C "$dir" tag "$tag"
    git init -q --bare -b main "$dir.origin.git"
    git -C "$dir" remote add origin "$dir.origin.git"
    git -C "$dir" push -q origin main --tags
}

# fx_upstream_commit DIR: push one more commit to DIR's origin from a clone;
# prints the new tip.
fx_upstream_commit() {
    local dir="$1" c="$1.up"
    rm -rf "${c:?}"
    git clone -q "$dir.origin.git" "$c"
    git -C "$c" config user.email t@example.invalid
    git -C "$c" config user.name t
    echo more >> "$c/README"
    git -C "$c" commit -q -am upstream
    git -C "$c" push -q origin main
    git -C "$c" rev-parse HEAD
}

# fx_make_root ROOT: build the fixture checkout. Sets HOME, PATH, STUB_LOG.
fx_make_root() {
    local r="$1"
    mkdir -p "$r/scripts" "$r/patches" "$r/src" "$T/home" "$T/stubs"
    cp "$REPO/setup.sh" "$REPO/update.sh" "$r/"
    cp "$REPO"/scripts/*.sh "$REPO/scripts/run_sim_helpers.py" "$REPO/scripts/run_dirs.py" "$r/scripts/"
    rm -f "$r"/scripts/test_*.sh "$r/scripts/fixture_install_lib.sh"
    echo v0.test > "$r/monero.pin"
    echo v0.test > "$r/shadowformonero.pin"
    echo v0.test > "$r/cuprate.pin"
    touch "$r/Cargo.toml" "$r/scripts/requirements.txt"
    # Two toy patches; the second is only listed on demand (fx_bad_patch).
    cat > "$r/patches/p1.patch" <<'EOP'
diff --git a/sim.txt b/sim.txt
new file mode 100644
--- /dev/null
+++ b/sim.txt
@@ -0,0 +1 @@
+sim
EOP
    cat > "$r/patches/bad.patch" <<'EOP'
diff --git a/README b/README
--- a/README
+++ b/README
@@ -1 +1 @@
-no such line
+x
EOP
    printf 'patches/p1.patch\tcore\t-\ttoy patch\n' > "$r/patches/series"
    # Fake venv so setup.sh does not create one; pip is a stand-in.
    mkdir -p "$r/venv/bin"; : > "$r/venv/bin/activate"
    # Sibling repos: tiny real git repos (monero, shadowformonero, cuprate).
    mkdir -p "$r/sibling_repos/monero" "$r/sibling_repos/shadowformonero" "$r/sibling_repos/cuprate"
    # STUB_SHADOW_BUILD_HOOK: shell text run during "setup build" (a run that goes live meanwhile).
    printf '#!/bin/bash\necho "shadow-setup $*" >> "$STUB_LOG"\n[[ -n "${STUB_SHADOW_FAIL:-}" ]] && exit 1\n[[ "$1" == build && -n "${STUB_SHADOW_BUILD_HOOK:-}" ]] && eval "$STUB_SHADOW_BUILD_HOOK"\nexit 0\n' > "$r/sibling_repos/shadowformonero/setup"
    chmod +x "$r/sibling_repos/shadowformonero/setup"
    fx_git_repo "$r/sibling_repos/monero"
    fx_git_repo "$r/sibling_repos/shadowformonero"
    fx_git_repo "$r/sibling_repos/cuprate"
    # The checkout itself, last: it ignores the sibling repos.
    printf 'sibling_repos/\nvenv/\n' > "$r/.gitignore"
    fx_git_repo "$r"
    # An installed shadow that matches the pin, so setup.sh asks nothing.
    mkdir -p "$T/home/.monerosim/bin"
    printf '#!/bin/bash\necho "Shadow 3.3.0 - v0.2.5-0-gdeadbee"\n' > "$T/home/.monerosim/bin/shadow"
    chmod +x "$T/home/.monerosim/bin/shadow"
    echo v0.test > "$T/home/.monerosim/SHADOWFORMONERO_VERSION"

    fx_stubs "$T/stubs"
    export HOME="$T/home" STUB_LOG="$T/stub.log"
    export PATH="$T/stubs:$PATH"
    export MONEROSIM_TMP_ROOT="$T/tmp"; mkdir -p "$MONEROSIM_TMP_ROOT"
    # The live-runs guard also refuses under any Shadow process of this user,
    # and the box may be running real ones: look for a name nothing has.
    export MONEROSIM_GUARD_SHADOW_NAME="no-such-shadow"
    : > "$STUB_LOG"
}

# fx_bad_patch ROOT: list a patch that does not apply, after p1.
fx_bad_patch() {
    printf 'patches/bad.patch\tcore\t-\tbroken\n' >> "$1/patches/series"
}

# fx_live_run ROOT ID: a live run dir (archived_runs/ID with .owner_pid) owned
# by a stand-in sleep process; echoes the stand-in's pid. The caller kills it.
fx_live_run() {
    local root="$1" id="$2" pid
    mkdir -p "$root/archived_runs/$id"
    sleep 600 </dev/null >/dev/null 2>&1 &
    pid=$!
    echo "$pid $(awk '{sub(/^.*\) /,""); print $20}' "/proc/$pid/stat")" > "$root/archived_runs/$id/.owner_pid"
    echo "$pid"
}
