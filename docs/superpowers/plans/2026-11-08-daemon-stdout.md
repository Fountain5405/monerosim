# Daemon stdout off by default: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every daemon process (monerod, monerod-sim, monerod-hf, cuprated) runs with its stdout discarded unless the config says `general.daemon_stdout: keep`, and nothing that read daemon stdout breaks.

**Architecture:** The Rust generator gets one new `general` key and one new helper that turns a daemon launch into either today's direct `ShadowProcess` (`keep`) or a launch through a tiny shebang wrapper, `exec "$@" >/dev/null` (`discard`). Shadow accepts a shebang script as a process `path` and names the process's output files after the script, so the daemons' files become `<binary>-quiet.<id>.stdout` (empty) and `.stderr` (kept), and nothing that globs `bash.*` sees them. The runner gets a `--daemon-stdout` override, and the three analysis scripts that read daemon stdout read `bitmonero.log` instead, falling back to stdout for old archives.

**Tech Stack:** Rust (serde, color_eyre), bash, Python 3 (pytest), Shadow process config.

**Spec:** `docs/superpowers/specs/2026-11-08-disk-footprint-design.md`, section 5 (Part B); the evidence for "nothing is lost" is in its section 2.

## Global Constraints

- With `daemon_stdout: keep` the generated Shadow YAML is byte-identical to today's (goldens regenerated only for the `discard` default).
- Commits carry only the owner's identity; no `Co-Authored-By` or other attribution lines. Commit to the branch `feat/daemon-stdout`; never rebase or amend pushed commits.
- Core does not edit a study's scripts. The only study files touched are the SoP configs (`general.daemon_stdout: keep`, one line each) and `studies/sop/STATUS.md` (one note).
- No daemon patch changes; no change to what the simulated network does.
- Run `cargo test --release` and `venv/bin/python -m pytest -q agents scripts tests` before each commit that touches Rust or Python.

## Review Focus

1. A daemon binary path or argument containing a space or a quote must survive the wrapper: Shadow passes an argument list, the wrapper uses `"$@"`. Pinned in Task 2 (test with a path containing a space).
2. Turnover and phase daemons restart several times per host; every restart must go through the same launch helper so no restart leaks a direct launch under `discard`. Pinned in Task 3 (integration test counts wrapper launches against daemon count on a turnover-free fixture; the three push sites are the only ones, Task 3 step 1 greps for others).
3. A cuprate node under `discard` gets a `cuprated-quiet` wrapper; its own file log (DEBUG) already holds everything its stdout (INFO) had. Pinned in Task 2 (`quiet_wrapper_name`).
4. Archives made before this change have daemon stdout but may lack `daemon_logs/`; archives made after it have `daemon_logs/` and empty stdout. The readers must prefer the log and fall back to stdout, and give the same answers either way. Pinned in Task 5 (unit tests both ways; real-run comparison in Task 7).
5. `--daemon-stdout` on the command line must beat a `daemon_stdout:` in the config, and the recorded value must be the effective one. Pinned in Task 4.

---

### Task 1: The config key

**Files:**
- Modify: `src/config/types.rs` (GeneralConfig, near `fallback_seeds`; enum next to `MiningMode` at ~525)
- Modify: `docs/CONFIGURATION.md` (General Field Reference table, ~line 61-80)

**Interfaces:**
- Produces: `pub enum DaemonStdout { Discard, Keep }` with `#[serde(rename_all = "snake_case")]`, `#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]`, `#[default] Discard`; field `#[serde(default)] pub daemon_stdout: DaemonStdout` on `GeneralConfig`.

- [ ] **Step 1: Write the failing tests** in `src/config/types.rs`'s `#[cfg(test)] mod tests` (create the module if the file has none):

```rust
#[test]
fn daemon_stdout_defaults_to_discard() {
    let g: GeneralConfig = serde_yaml::from_str("stop_time: 1h\n").unwrap();
    assert_eq!(g.daemon_stdout, DaemonStdout::Discard);
}
#[test]
fn daemon_stdout_keep_parses() {
    let g: GeneralConfig = serde_yaml::from_str("stop_time: 1h\ndaemon_stdout: keep\n").unwrap();
    assert_eq!(g.daemon_stdout, DaemonStdout::Keep);
}
#[test]
fn daemon_stdout_rejects_unknown_value() {
    assert!(serde_yaml::from_str::<GeneralConfig>("stop_time: 1h\ndaemon_stdout: quiet\n").is_err());
}
```

If `GeneralConfig` has other required fields, add them to the YAML literals with their fixture values; the test must still be three lines of YAML or fewer per case.

- [ ] **Step 2: Run them to verify they fail**

Run: `cargo test --release daemon_stdout`
Expected: compile error, `DaemonStdout` not found.

- [ ] **Step 3: Add the enum and the field** as in Interfaces. Doc comment on the field: "Where the daemons' console output goes. `discard` (default): stdout to /dev/null via a wrapper; the daemon's log file has every line stdout had, stderr is kept. `keep`: today's behaviour, Shadow writes `<binary>.<id>.stdout`."

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cargo test --release daemon_stdout`
Expected: 3 passed. Then `cargo test --release` as a whole: all pass (the goldens still pass; nothing uses the field yet).

- [ ] **Step 5: Add the field to `docs/CONFIGURATION.md`**, one table row after `process_threads`: `daemon_stdout` | enum | `discard` | one sentence from the doc comment, plus "Analyses read `daemon_logs/<node>/bitmonero.log`; see `scripts/daemon_output.py`."

- [ ] **Step 6: Commit**

```bash
git add src/config/types.rs docs/CONFIGURATION.md
git commit -m "config: general.daemon_stdout (discard | keep), default discard"
```

### Task 2: The launch helper

**Files:**
- Create: `src/process/daemon_launch.rs`
- Modify: `src/process/mod.rs` (add `pub mod daemon_launch;`)

**Interfaces:**
- Consumes: `crate::config::DaemonStdout` (Task 1), `crate::shadow::{ShadowProcess, ProcessArgs, ExpectedFinalState}`.
- Produces:

```rust
pub const QUIET_WRAPPER_BODY: &str =
    "#!/bin/bash\n\
     # Generated by monerosim: launch a daemon with its stdout discarded\n\
     # (general.daemon_stdout: discard). Its log file has every line stdout\n\
     # had; stderr is kept by Shadow. exec keeps the Shadow process identity\n\
     # so shutdown signals reach the daemon.\n\
     exec \"$@\" >/dev/null\n";

/// `<basename of binary_path>-quiet`, e.g. "monerod-sim-quiet".
pub fn quiet_wrapper_name(binary_path: &str) -> String;

/// One daemon launch. `Keep`: the direct ShadowProcess, field for field as
/// today. `Discard`: writes `<scripts_dir>/<quiet_wrapper_name>` (0755,
/// QUIET_WRAPPER_BODY; rewritten if present) and returns a ShadowProcess
/// whose path is that script and whose args are [binary_path, args...].
pub fn daemon_process(
    scripts_dir: &Path,
    mode: DaemonStdout,
    binary_path: String,
    args: Vec<String>,
    environment: BTreeMap<String, String>,
    start_time: String,
    shutdown_time: Option<String>,
    expected_final_state: Option<ExpectedFinalState>,
) -> color_eyre::eyre::Result<ShadowProcess>;
```

- [ ] **Step 1: Write the failing tests** in the same file:

```rust
#[test] fn wrapper_name_is_basename_dash_quiet()  // "/x/y/monerod-sim" -> "monerod-sim-quiet"; "/opt/cuprated" -> "cuprated-quiet"
#[test] fn keep_returns_the_direct_process()      // path == binary, args == args, env/start/shutdown/final equal, shutdown_signal None
#[test] fn discard_launches_through_the_wrapper()  // tempdir scripts_dir; path == scripts_dir/"monerod-quiet"; args == ["/tmp/has space/monerod", "--regtest"]; file exists, content == QUIET_WRAPPER_BODY, mode & 0o777 == 0o755; env/start/shutdown/final equal
#[test] fn discard_twice_writes_one_wrapper()      // two calls, same binary: one file, still QUIET_WRAPPER_BODY
```

Use `tempfile::TempDir` (already a dev-dependency: the golden tests use it).

- [ ] **Step 2: Run them to verify they fail**

Run: `cargo test --release daemon_launch`
Expected: compile error, module not found.

- [ ] **Step 3: Implement `daemon_launch.rs`** per Interfaces; register in `src/process/mod.rs`. `ShadowProcess.args` is `ProcessArgs::List`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cargo test --release daemon_launch`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/process/daemon_launch.rs src/process/mod.rs
git commit -m "generator: daemon_process() launches a daemon directly or through a stdout-discarding wrapper"
```

### Task 3: Wire the daemons through the helper; regenerate the goldens

**Files:**
- Modify: `src/agent/user_agents.rs` (`UserAgentProcessContext` ~line 40-80; the three `processes.push(crate::shadow::ShadowProcess { path: daemon_binary_path ...` sites at ~1345, ~1504, ~1517)
- Modify: `src/orchestrator.rs:863` (context construction: add `daemon_stdout: config.general.daemon_stdout,`)
- Create: `tests/orchestrator_daemon_stdout.rs`
- Modify: `tests/golden/*.yaml` (regenerated)

**Interfaces:**
- Consumes: `daemon_process` (Task 2), `DaemonStdout` (Task 1).
- Produces: `pub daemon_stdout: DaemonStdout` on `UserAgentProcessContext`.

- [ ] **Step 1: Confirm the push sites.** Run `grep -n "path: daemon_binary_path" src/agent/user_agents.rs` and `grep -rn "daemon_binary_path\|ShadowProcess {" src/ --include=*.rs | grep -v "user_agents.rs\|utils/script.rs\|process/wallet.rs\|daemon_launch.rs"`. Expected: exactly three sites in `user_agents.rs`, none elsewhere (wallets and agents are not daemons). If another daemon launch exists, it goes through the helper too.

- [ ] **Step 2: Write the failing integration test** `tests/orchestrator_daemon_stdout.rs`, modelled on `tests/orchestrator_quickstart.rs` (same fixture, `shared_dir` and `daemon_data_dir` pinned the same way; the scripts dir is `tmp/scripts`). Parse the output with `serde_yaml::Value` and walk `hosts.*.processes[]`:

```rust
#[test] fn discard_by_default_wraps_every_daemon()
// every process whose args[0] ends with "/monerod" (the fixture's daemon) has a path ending
// in "/monerod-quiet"; no process path ends with "/monerod"; count of such processes > 0;
// tmp/scripts/monerod-quiet exists with content == QUIET_WRAPPER_BODY;
// wallet processes (path ends with "monero-wallet-rpc") and bash agents are unchanged.
#[test] fn keep_launches_daemons_directly()
// config.general.daemon_stdout = DaemonStdout::Keep; no process path ends with "-quiet";
// at least one path ends with "/monerod"; tmp/scripts has no "*-quiet" file.
```

- [ ] **Step 3: Run it to verify it fails**

Run: `cargo test --release --test orchestrator_daemon_stdout`
Expected: `discard_by_default_wraps_every_daemon` FAILS (paths still end with `/monerod`); `keep_launches_daemons_directly` passes already (nothing is wrapped yet). Both are kept.

- [ ] **Step 4: Wire it.** Add the context field, pass it in `orchestrator.rs`, and replace each of the three pushes with `processes.push(crate::process::daemon_launch::daemon_process(ctx.scripts_dir, ctx.daemon_stdout, <same fields in the same order>)?)`, keeping the comments. The function already returns `Result`, so `?` is available; check the enclosing scope at each site.

- [ ] **Step 5: Run the integration test and then the whole suite**

Run: `cargo test --release --test orchestrator_daemon_stdout`
Expected: 2 passed.
Run: `cargo test --release`
Expected: the golden tests FAIL (expected: the default changed); everything else passes.

- [ ] **Step 6: Regenerate the goldens and read the diff**

Run: `UPDATE_GOLDEN=1 cargo test --release`, then `git diff tests/golden/`.
Expected: in each golden, every daemon process entry changes in exactly two places: its `path:` becomes `TMPDIR/scripts/<binary>-quiet` and its args gain the binary's path as the first element. Count the changed `path:` lines against the fixture's daemon count; no other line changes. If anything else differs, stop and find out why before committing.
Run: `cargo test --release`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add src/agent/user_agents.rs src/orchestrator.rs tests/orchestrator_daemon_stdout.rs tests/golden/
git commit -m "generator: daemons launch through the stdout-discarding wrapper by default"
```

### Task 4: The runner override and the run record

**Files:**
- Modify: `scripts/run_sim_helpers.py` (two handlers; register next to `rewrite-daemon-data-dir` ~line 1495)
- Modify: `scripts/test_run_sim_helpers.py`
- Modify: `run_sim.sh` (flag parsing next to `--ramdisk` ~255; a `setup_daemon_stdout()` called right after `setup_ramdisk`; `source_state.txt` block ~1246; `run_env.sh` block ~1322; help text)
- Create: `scripts/test_daemon_stdout_flag.sh`

**Interfaces:**
- Produces (helper subcommands): `rewrite-general-key --config C --key K --value V --dest D` (sets `general.K = V`, `yaml.dump(..., default_flow_style=False, sort_keys=False)` like `cmd_rewrite_daemon_data_dir`); `general-key --config C --key K [--default X]` (prints `general.K`, else the default, else empty).
- Produces (runner): `--daemon-stdout keep|discard` sets `DAEMON_STDOUT_REQUEST`; invalid value → `echo "Error: --daemon-stdout takes keep or discard" >&2; exit 1`. `source_state.txt` gets `daemon_stdout: <effective>`; `run_env.sh` gets `MONEROSIM_DAEMON_STDOUT="<effective>"`, where effective = `general-key --config "$CONFIG" --key daemon_stdout --default discard` evaluated after the rewrite.

- [ ] **Step 1: Write the failing helper tests** in `scripts/test_run_sim_helpers.py`, driven through `build_parser()` like the existing handler tests:

```python
def test_rewrite_general_key_sets_and_overrides(tmp_path):
    # config with general: {stop_time: 1h, daemon_stdout: discard}; rewrite key daemon_stdout value keep
    # -> dest yaml general.daemon_stdout == "keep", stop_time preserved
def test_rewrite_general_key_creates_general(tmp_path):
    # config without a general section -> dest has general: {daemon_stdout: keep}
def test_general_key_prints_value_or_default(tmp_path, capsys):
    # present -> "keep"; absent with --default discard -> "discard"; absent, no default -> ""
```

- [ ] **Step 2: Run them to verify they fail**

Run: `venv/bin/python -m pytest -q scripts/test_run_sim_helpers.py -k "general_key"`
Expected: FAIL, argparse rejects the unknown subcommand.

- [ ] **Step 3: Implement `cmd_rewrite_general_key` and `cmd_general_key`** and register both.

- [ ] **Step 4: Run them to verify they pass**

Run: `venv/bin/python -m pytest -q scripts/test_run_sim_helpers.py`
Expected: all pass.

- [ ] **Step 5: Write the failing shell test** `scripts/test_daemon_stdout_flag.sh`, copying the awk extraction of the argument loop from `scripts/test_clock_mode.sh` (lines 23-26, `parse_args`), with checks: no flag → `DAEMON_STDOUT_REQUEST` empty; `--daemon-stdout keep` → `keep`; `--daemon-stdout discard` → `discard`; `--daemon-stdout quiet` → exit 1; `--daemon-stdout` with no value → exit 1. Same PASS/FAIL output style as `test_clock_mode.sh`.

- [ ] **Step 6: Run it to verify it fails**

Run: `bash scripts/test_daemon_stdout_flag.sh`
Expected: FAIL (unknown option, or empty where `keep` expected).

- [ ] **Step 7: Implement in `run_sim.sh`:** the default `DAEMON_STDOUT_REQUEST=""` next to `RAMDISK_REQUEST`; the `--daemon-stdout)` case; `setup_daemon_stdout()` that, when the request is non-empty, rewrites `$CONFIG` to `/tmp/monerosim_stdout_$$_config.yaml` through `rewrite-general-key` and sets `CONFIG` to it (log_ok "Config rewritten with daemon_stdout=$DAEMON_STDOUT_REQUEST"), called immediately after `setup_ramdisk`; the two record lines; help text under `--ramdisk`: `--daemon-stdout MODE   keep or discard the daemons' console output (overrides general.daemon_stdout; default discard: the log file has every line, stderr is kept)`.

- [ ] **Step 8: Run the shell test and the clock-mode test**

Run: `bash scripts/test_daemon_stdout_flag.sh && bash scripts/test_clock_mode.sh`
Expected: ALL PASS for both.

- [ ] **Step 9: Commit**

```bash
git add scripts/run_sim_helpers.py scripts/test_run_sim_helpers.py run_sim.sh scripts/test_daemon_stdout_flag.sh
git commit -m "run_sim.sh: --daemon-stdout keep|discard; the run records the effective mode"
```

### Task 5: The readers read the log file

**Files:**
- Create: `scripts/daemon_output.py`, `scripts/test_daemon_output.py`
- Modify: `scripts/native_mining_check.py` (~line 53 miner glob; ~85 relay glob; docstring line 4), `scripts/native_daa_analysis.py` (`monerod_stdout_files` ~56, `parse_all_miners` ~190-201, docstring 4-5), `scripts/selfish_mining_analysis.py` (`parse_found_blocks` ~150-165)
- Modify: `scripts/test_native_daa_analysis.py`, `scripts/test_selfish_mining_analysis.py` (fixtures)

**Interfaces:**
- Produces, in `scripts/daemon_output.py`:

```python
def daemon_log_files(run_dir: Path, host: str) -> list[Path]:
    """The daemon's log files for one Shadow host, sorted. First choice:
    <run_dir>/daemon_logs/monero-<host>/bitmonero.log, bitmonero.log-* and
    their .gz forms. Fallback, for archives made before daemon stdout was
    discarded (2026-11): <run_dir>/shadow.data/hosts/<host>/monerod*.stdout
    and .gz. Empty list if neither exists."""
def daemon_hosts(run_dir: Path, host_glob: str) -> list[str]:
    """Host names matching host_glob (fnmatch) that have daemon log files,
    from daemon_logs/monero-* first, else shadow.data/hosts/*."""
def open_text(path: Path):
    """Text handle, gzip-transparent, errors='replace'."""
```

The host-to-node rule is the generator's: a host's daemon data dir is `monero-<agent_id>` and the Shadow host name is the agent id (`src/agent/user_agents.rs` ~1204, ~1900). `FOUND` in `native_mining_check.py` (`^(\S+ \S+)\t.*Found block ...`) matches both formats; this real log line is the fixture:
`2000-01-01 00:07:27.703\t[miner 0]\tINFO\tglobal\tsrc/cryptonote_basic/miner.cpp:648\tFound block <3eea1d78dd8f9cb0673f56a34cc881751f8574d8f3cff3a010a3ec4de3adcc1a> at height 1541 for difficulty: 6624`.

- [ ] **Step 1: Write the failing tests** `scripts/test_daemon_output.py`:

```python
def test_prefers_bitmonero_log_over_stdout(tmp_path)      # both present -> only daemon_logs files returned, rotated + .gz included, sorted
def test_falls_back_to_monerod_stdout(tmp_path)            # no daemon_logs -> hosts/<host>/monerod.1000.stdout and .gz
def test_empty_when_neither(tmp_path)
def test_daemon_hosts_glob(tmp_path)                       # daemon_logs/monero-relay-001, monero-relay-002, monero-miner-001 -> daemon_hosts(run, "relay-*") == ["relay-001", "relay-002"]
def test_found_regex_matches_log_format()                   # FOUND.match(<the fixture line>) groups: hash "<3eea...>", height "1541", difficulty "6624"
def test_open_text_reads_gzip(tmp_path)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `venv/bin/python -m pytest -q scripts/test_daemon_output.py`
Expected: ImportError.

- [ ] **Step 3: Implement `scripts/daemon_output.py`.**

- [ ] **Step 4: Run them to verify they pass**

Run: `venv/bin/python -m pytest -q scripts/test_daemon_output.py`
Expected: 6 passed.

- [ ] **Step 5: Write the failing reader tests.** In `scripts/test_selfish_mining_analysis.py` and `scripts/test_native_daa_analysis.py`, add one test each that builds the fixture as `daemon_logs/monero-<host>/bitmonero.log` with log-format lines (the fixture line above, varied hash/height) and expects the same parse result the existing stdout-fixture tests expect; keep the existing stdout tests unchanged (they are now the fallback path).

- [ ] **Step 6: Run them to verify they fail**

Run: `venv/bin/python -m pytest -q scripts/test_selfish_mining_analysis.py scripts/test_native_daa_analysis.py`
Expected: the new tests FAIL ("no monerod stdout found" / empty result); the old ones pass.

- [ ] **Step 7: Port the three readers.** `parse_found_blocks` and `parse_all_miners` iterate `daemon_log_files(run_dir, miner)` with `open_text`; `native_mining_check.py` uses `daemon_log_files` for miners and `for host in daemon_hosts(run_dir, "relay-*"): for f in daemon_log_files(run_dir, host)` for the PoW-rejection count, also through `open_text`. Delete `monerod_stdout_files` from `native_daa_analysis.py` (its tests move to `test_daemon_output.py`); update the three docstrings to name `daemon_logs/monero-<host>/bitmonero.log` and the fallback.

- [ ] **Step 8: Run the Python suite**

Run: `venv/bin/python -m pytest -q scripts`
Expected: all pass (the known pre-existing SoP failure `test_sop_does_not_score_a_peers_height_drop` aside; report it, do not fix it).

- [ ] **Step 9: Commit**

```bash
git add scripts/daemon_output.py scripts/test_daemon_output.py scripts/native_mining_check.py scripts/native_daa_analysis.py scripts/selfish_mining_analysis.py scripts/test_native_daa_analysis.py scripts/test_selfish_mining_analysis.py
git commit -m "analysis: read the daemons' bitmonero.log, with the old stdout as fallback"
```

### Task 6: Study configs, compressor, docs, changelog

**Files:**
- Modify: every `studies/sop/configs/*.yaml` (19 files): add `  daemon_stdout: keep` as the first line under `general:`
- Modify: `studies/sop/STATUS.md` (append under "## Code and daemon")
- Modify: `scripts/compress_archives.sh` header lines 6-13
- Modify: `docs/RUNNING_SIMULATIONS.md:99,126`, `docs/ARCHITECTURE.md:238`, `docs/SELFISH_MINING.md:200`, `docs/ANALYSIS_TOOLS.md:378`, `CHANGELOG.md` (Unreleased → Changed)

- [ ] **Step 1: Pin the SoP configs.** `for f in studies/sop/configs/*.yaml; do grep -q '^general:' "$f" || echo "NO general: $f"; done` must print nothing; then insert the line after each `^general:` line (sed). Verify: `grep -L "daemon_stdout: keep" studies/sop/configs/*.yaml` prints nothing, and `cargo run --release -- --config studies/sop/configs/selfish_micro_sop.yaml --output /tmp/x.yaml` still generates (or whichever generation command `run_sim.sh` uses; `--preflight-only` on one config is enough).

- [ ] **Step 2: STATUS note**, one bullet dated 2026-11: core now discards daemon stdout by default; these configs pin `daemon_stdout: keep` because `dot-claude/campaign8/tail_check.py` and the `campaign9/` scripts read `monerod*.stdout`; the same lines are in `daemon_logs/monero-<host>/bitmonero.log` (`scripts/daemon_output.py` finds either); drop the pins once ported.

- [ ] **Step 3: `compress_archives.sh` header:** the stdout bullet becomes "shadow.data/hosts/<host>/monerod*.stdout: monerod's console log, present only in runs with `general.daemon_stdout: keep` (before 2026-11 always)"; the readers sentence names `scripts/daemon_output.py`. The find at line 63 stays (it matches nothing in a `discard` run).

- [ ] **Step 4: Docs.** `RUNNING_SIMULATIONS.md` output table: daemon logs row → `daemon_logs/<node>/bitmonero.log` (archive) and the note that `hosts/<host>/<binary>-quiet.<id>.stdout` is empty by design, stderr beside it; line 126's troubleshooting item → "`daemon_logs/` missing `bitmonero.log` for many nodes" with `--daemon-stdout keep` as the way to get console output back. `ARCHITECTURE.md:238` → `<binary>-quiet.*.stderr  # daemon stderr (stdout discarded; see general.daemon_stdout)`. `SELFISH_MINING.md:200` and `ANALYSIS_TOOLS.md:378` → the log path. `CHANGELOG.md` Unreleased, Changed: one entry: daemons' stdout discarded by default (`general.daemon_stdout`, `run_sim.sh --daemon-stdout`), why (strict subset of `bitmonero.log`; 32 GB of the replica run's 121 GB, 131 GB of the 3k run), the wrapper mechanism and the new file names, the three ported scripts and `scripts/daemon_output.py`, SoP configs pinned to `keep`.

- [ ] **Step 5: Commit**

```bash
git add studies/sop/configs/ studies/sop/STATUS.md scripts/compress_archives.sh docs/RUNNING_SIMULATIONS.md docs/ARCHITECTURE.md docs/SELFISH_MINING.md docs/ANALYSIS_TOOLS.md CHANGELOG.md
git commit -m "daemon_stdout: SoP configs keep console output; docs and changelog"
```

### Task 7: End to end on this box

**Files:** none changed unless a step fails.

- [ ] **Step 1: Baseline the readers on a real archive, before the port is used.** On `main` (`git stash` is not needed: use `git worktree add /tmp/ds-base main` and run from there with the repo venv):
`venv/bin/python /tmp/ds-base/scripts/native_mining_check.py archived_runs/20261012_182622_mainnet_replica > /tmp/ds-base/nmc.txt; venv/bin/python /tmp/ds-base/scripts/native_daa_analysis.py archived_runs/20261012_182622_mainnet_replica --out /tmp/ds-base/daa > /tmp/ds-base/daa.txt` (adjust to each script's CLI; `--help`). Then the same from the branch into `/tmp/ds-new/`. Expected: `diff` of the two outputs is empty (the branch read `daemon_logs/…/bitmonero.log`, the base read stdout; same 94 found-block lines per miner). Remove the worktree afterwards.

- [ ] **Step 2: Quickstart with the default.** `./scripts/smoke_test.sh` on the branch. Expected: PASS. Then in the new run dir: `find shadow.data/hosts -name 'monerod-quiet.*.stdout' -size +0 | wc -l` → 0; `find shadow.data/hosts -name 'monerod-quiet.*.stderr' | wc -l` → number of daemons; `head -2` of one stderr shows DNS-shim lines; `ls daemon_logs | wc -l` → number of daemons; `grep -c "daemon_stdout: discard" source_state.txt` → 1; `grep -c 'MONEROSIM_DAEMON_STDOUT="discard"' shadow.data/run_env.sh` → 1 (path per `run_env.sh`'s location in the archive).

- [ ] **Step 3: Quickstart with `keep`.** `./run_sim.sh --config test_configs/quickstart.yaml --daemon-stdout keep` (or `scripts/smoke_test.sh` if it forwards extra flags). Expected: run completes; `hosts/*/monerod.*.stdout` non-empty as before; `source_state.txt` says `daemon_stdout: keep`.

- [ ] **Step 4: Record.** Append the two run ids and the three numbers (stdout bytes under `discard`, under `keep`, daemon count) to the CHANGELOG entry's last sentence, commit:

```bash
git add CHANGELOG.md
git commit -m "daemon_stdout: end-to-end check on quickstart recorded"
```

- [ ] **Step 5: Hand back.** Report: commits on `feat/daemon-stdout`, test results, the golden diff summary, the quickstart numbers, and the pre-existing SoP test failure. Merging to main (fast-forward push) is the owner's call.
