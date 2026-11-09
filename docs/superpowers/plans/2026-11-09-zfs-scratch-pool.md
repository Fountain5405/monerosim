# ZFS scratch pool (`--zfs-scratch`): implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run started with `run_sim.sh --zfs-scratch [MOUNTPOINT]` writes everything it produces onto a compressed, file-backed ZFS pool that grows on demand; without the flag the runner behaves exactly as today.

**Architecture:** A new root-only tool, `scripts/zfs_scratch.sh`, creates, mounts, grows and reports a pool that lives in one preallocated file. The runner never holds root. Its pool logic lives in a new library, `scripts/scratch_lib.sh`, which `run_sim.sh` sources as it sources `scripts/run_dir_lib.sh`. Under `--zfs-scratch` the runner:
- checks the pool is mounted before creating any directory;
- points the archive base, the per-run namespace and (when needed) the Shadow data base at the pool;
- links the run into the usual `archived_runs/`;
- sizes the run with logs counted at 1/8;
- watches free space during the run and grows the pool through `sudo -n`, then an interactive `sudo`, then a banner and a marker file.

**Tech Stack:** bash (run_sim.sh, `set -euo pipefail`), Python 3 (pytest), OpenZFS 2.2 CLI (`zpool`, `zfs`), util-linux `fallocate`, coreutils `numfmt`.

**Spec:** `docs/superpowers/specs/2026-11-08-disk-footprint-design.md`, section 4 (Part A), with sections 1 to 3 and 8 for intent, evidence and decisions.

## Global Constraints

- **No change without the flag.** Without `--zfs-scratch`, `run_sim.sh` behaves exactly as today. That covers its paths, the bytes it writes to `source_state.txt` and `run_env.sh`, the arguments it passes to the helpers, and its prompts. New code paths are guarded by `[[ -n "$SCRATCH_MOUNT" ]]` or the equivalent Python flag.
- **`run_sim.sh` stays thin.** Every scratch function lives in `scripts/scratch_lib.sh`, with the double-source guard of `scripts/run_dir_lib.sh`, sourced right after `run_sim.sh` line 21. `run_sim.sh` gains only flag parsing, usage lines, calls and the guarded one-liners named in Tasks 4 to 6. That is at most 80 added lines over Tasks 4 to 6, checked with `git diff --numstat 521d444a -- run_sim.sh`.
- **The runner never holds root and never configures sudo.** It runs `sudo -n`, then plain `sudo` only when `scratch_is_tty` is true; nothing writes sudoers. `scripts/zfs_scratch.sh` is the only code that runs as root. It never destroys a pool and never deletes or truncates a backing file.
- **Nothing outside the runner and its tools changes.** No YAML key, no Rust change, no daemon patch change, no change to what the simulated network does.
- **Units.** Sizes are binary: `G` = GiB, parsed with `numfmt --from=iec`, as `fallocate` reads them.
- **Values from the spec, verbatim:**
  - Pool name default `monerosim-scratch`.
  - `compression=zstd`, falling back to `lz4`; `recordsize=16K`; `atime=off`.
  - ARC cap default 8 GiB (`8589934592`).
  - 50 GiB host-filesystem reserve.
  - `SCRATCH_LOG_RATIO` 8.
  - Grow threshold max(10% of pool, 20 GiB).
  - One grow attempt per 10 minutes (600 s), over a rolling 30-minute (1800 s) fill-rate window.
  - Live grow size: max(remaining estimate minus free, 10% of pool).
  - Preflight grow size: shortfall plus 10% of pool, rounded up to whole GiB.
- **Commits and branches:**
  - Commits carry only the owner's identity (Fountain5405), with no `Co-Authored-By` or other trailer.
  - Work goes on branch `feat/scratch-pool` in the worktree `../monerosim_scratch_pool`. Merge only: never rebase, amend or force-push.
  - No push or merge to main without the owner's word.
- **Shared box.** Tests use fakes on `PATH` and never call the real `zpool`, `zfs`, `sudo` or `fallocate`. Process operations are scoped to the running user's own processes. Make no edits in a checkout with a live sim.
- **Public repo.** Examples use generic paths (`/srv/monerosim-scratch.img`, `/srv/scratch`). No host names, no real disk paths of this box, no credentials.
- **Tests to run before each commit:**
  - The new shell tests.
  - `venv/bin/python -m pytest -q agents scripts tests`.
  - The existing shell tests that extract functions from `run_sim.sh`: `scripts/test_clock_mode.sh`, `scripts/test_pinned_paths.sh`, `scripts/test_archive_shared.sh`, `scripts/test_smoke_run_dir.sh` and `scripts/test_sweep_stale_runs.sh`. Renamed or moved functions must not break their awk extraction.

## Author's calls where the plan departs from the spec's wording (owner to confirm at review)

1. **Per-run namespace on the pool.** The spec's "daemon dirs at `<scratch>/daemons/<run_id>`, via the rewrite helper" becomes the whole per-run namespace on the pool: `RUN_TMP_DIR=<scratch>/tmp/monerosim-<run_id>`, holding the daemon dirs and `shared/`.
   - The generator already takes `MONEROSIM_DAEMON_DATA_DIR` and `MONEROSIM_SHARED_DIR` as defaults that a config key or a pre-set variable overrides.
   - The ownership mkdir, `.owner_pid`, `.keep`, cleanup `--full`, `sweep_stale_runs.sh ROOT` and `live-runs --tmp-root` all work unchanged once the root changes.
   - The rewrite helper also drops YAML comments.
   - Cost if wrong: if wallet or agent I/O misbehaves on ZFS, `shared/` goes back to `/tmp` with one line.
2. **`shadow.data` placement.** It stays in the run dir when the archive base is on the pool, so there is no move at all. `<scratch>/runs/<run_id>/shadow.data` is used only when `--archive-dir` points off the pool, to keep Shadow's writes on the pool.
3. **Mount check timing.** The check runs before any directory is created, at top level right after the `--ksm` re-exec, not in `check_disk_space()`. Today the "Defaults" block does `mkdir -p "$ARCHIVE_BASE"` before preflight, which on an unmounted mountpoint would write onto the disk underneath.
4. **Link timing.** The `archived_runs/<run_id>` link is made when the run dir is allocated, not at archive time, so the live-run tools see a running scratch run.
5. **Pool record.** `create` writes `/etc/monerosim/scratch-<pool>.conf` (`POOL=`, `FILE=`, `MOUNT=`, mode 0644). `mount` needs it after a reboot, and the runner uses it to tell "pool exists, not imported" from "no pool".
6. **What the runner offers to run.** On a terminal it offers to run only `mount`. `create` needs a file path and size the runner cannot choose, so it prints a template.
7. **Estimate inputs.** When learning scratch rates, the estimator skips archives whose logs are already gzipped. Their sizes are not raw. The default rates are not divided by the ratio, which is conservative.
8. **Remaining estimate.** The live grow's "remaining estimate" is the run's estimate minus the pool space consumed since the run started. That needs no progress parsing and works with `--no-monitor`.
9. **`--no-monitor` runs.** They get a background watcher running the same tick, which is never interactive.
10. **Concurrent runs.** `live-runs` reserves nothing for a run whose directory is on another filesystem than the base being checked. A scratch run doesn't eat the host disk, and a host run doesn't eat the pool.

## Review Focus

1. **Pool not mounted at launch**, for example after a reboot. Nothing may be created under the mountpoint on the disk underneath; the run exits 1 and prints the `mount` (or `create`) command. Pinned in Task 4.
2. **Detached run, password-protected sudo.** No hang on a password prompt. The banner and `SCRATCH_GROW_NEEDED` appear and both clear once space is back. Pinned in Task 6.
3. **`create` on top of existing things.** An existing backing file or a non-empty mountpoint, with no pool of that name, must be refused before anything is allocated. Pinned in Task 1.
4. **A shelved scratch run whose link now dangles.** Newest-run resolution (Python and bash), `live-runs`, the estimator and `compress_archives.sh` skip it without error. Pinned in Task 3.
5. **Concurrent runs, one on the pool and one on the host disk.** Neither reserves the other's growth. Pinned in Task 3.

---

### Task 1: `scripts/zfs_scratch.sh`

**Files:**
- Create: `scripts/zfs_scratch.sh` (executable)
- Create: `scripts/test_zfs_scratch.sh` (executable)

**Interfaces:**
- Produces, used by Tasks 4 to 6:
  ```
  scripts/zfs_scratch.sh [--dry-run] create --file PATH --size SIZE --mount DIR [--pool NAME] [--arc-max SIZE]
  scripts/zfs_scratch.sh [--dry-run] mount [--pool NAME]
  scripts/zfs_scratch.sh [--dry-run] grow +SIZE [--pool NAME]
  scripts/zfs_scratch.sh status [--pool NAME]
  ```
- `--dry-run` may appear anywhere. It runs every read-only probe and check, prints each mutating command as `DRY-RUN: <command>`, and does not need root.
- Exit codes:

  | Code | Meaning |
  |---|---|
  | 0 | Done, or already in the requested state |
  | 1 | Refusal or error |
  | 2 | Usage error |
  | 3 | The host filesystem would be left with less than 50 GiB free; checked in `--dry-run` too |

- Record file: `${ZFS_SCRATCH_ETC:-/etc/monerosim}/scratch-<pool>.conf`, holding the three lines `POOL=`, `FILE=` and `MOUNT=`.
- Other overrides:
  - `ZFS_SCRATCH_MODPROBE_CONF` (default `/etc/modprobe.d/zfs.conf`).
  - `ZFS_SCRATCH_ARC_PARAM` (default `/sys/module/zfs/parameters/zfs_arc_max`).
  - `sudo` resets the environment, so these override only when the script runs without sudo, as the tests do.

- [ ] **Step 1: Write the test harness and failing cases.**
  - Follow `scripts/test_clock_mode.sh` style: plain bash, `pass`/`fail` counters, a summary line, and a nonzero exit on any failure.
  - Use a fake bin dir first on `PATH` with `zpool`, `zfs`, `fallocate`, `id`, `modprobe`, `chown`, `df` and `stat` (for `-c %s` only). Each fake appends its argv to `$T/calls.log`.
  - Fakes answer from small state files in `$T`:
    - Whether the pool exists.
    - The `df` available KB.
    - Whether `zfs set compression=zstd` fails.
    - `id -u` (0 by default).
  - Cases, each asserting on `calls.log`, the files written and the exit code:

| case | setup | expect |
|---|---|---|
| `create_dry_run_changes_nothing` | `--dry-run create --file $T/p.img --size 40G --mount $T/m` | rc 0, `DRY-RUN: fallocate -l 42949672960 $T/p.img` printed, no fallocate/zpool create in calls.log, no record file |
| `create_order` | create as above, `SUDO_USER=alice` | calls in order: `modprobe zfs`, `fallocate -l 42949672960 $T/p.img`, `zpool create -o ashift=12 -O recordsize=16K -O atime=off -m $T/m monerosim-scratch $T/p.img`, `zfs set compression=zstd monerosim-scratch`, `chown alice: $T/m`; ARC param file contains `8589934592`; record has `POOL=monerosim-scratch`, `FILE=$T/p.img`, `MOUNT=$T/m`; stdout contains `export MONEROSIM_SCRATCH=$T/m` |
| `create_keeps_other_modprobe_lines` | conf holds `options zfs zfs_prefetch_disable=1` and `options zfs zfs_arc_max=1` | conf holds the prefetch line and exactly one `options zfs zfs_arc_max=8589934592` |
| `create_falls_back_to_lz4` | `zfs set compression=zstd` fails | `zfs set compression=lz4 monerosim-scratch` called, rc 0 |
| `create_idempotent` | pool exists | rc 0, message names the pool, no `fallocate`, no `zpool create` |
| `create_refuses_existing_file` | `$T/p.img` exists, no pool | rc 1, no `fallocate`, file unchanged |
| `create_refuses_nonempty_mount` | `$T/m/x` exists, no pool | rc 1, no `fallocate` |
| `create_host_reserve` | df avail = 60 GiB, size 40G | rc 3, no `fallocate` |
| `create_needs_root` | `id -u` prints 1000 | rc 1, stderr contains `sudo` |
| `mount_imports` | record present, pool not imported | `zpool import -d $T monerosim-scratch` |
| `mount_noop` | pool imported, `zfs get -H -o value mounted` prints `yes` | rc 0, no `zpool import`, no `zfs mount` |
| `grow_extends_and_onlines` | record, file size 40 GiB, df avail 500 GiB, `grow +10G` | `fallocate -l 53687091200 $T/p.img`, then `zpool online -e monerosim-scratch $T/p.img` |
| `grow_host_reserve` | df avail 55 GiB, `grow +10G`, run with `--dry-run` and `id -u`=1000 | rc 3, no `fallocate` |
| `grow_bad_size` | `grow 10G` (no `+`) | rc 2 |
| `status_reports` | pool exists | stdout has size, free, `compressratio`, the backing file and the host free space |

- [ ] **Step 2: Run the tests to verify they fail.** Run `bash scripts/test_zfs_scratch.sh`. Expected: failures, because the script does not exist.

- [ ] **Step 3: Implement `scripts/zfs_scratch.sh`.**
  - **create**, in this order:
    1. Root check, skipped under `--dry-run`.
    2. `zpool` and `zfs` must be on `PATH`, or exit 1 with "install zfsutils-linux".
    3. `modprobe zfs`.
    4. If the pool exists (`zpool list -H -o name POOL`), report it and exit 0.
    5. Refuse an existing FILE, and a non-empty DIR.
    6. Host reserve check against `df` of `dirname FILE`.
    7. `fallocate`.
    8. `zpool create` with exactly the options in the table, then the compression set and fallback.
    9. ARC: rewrite or append the `zfs_arc_max` line in the modprobe conf, and write the byte count to the ARC param file. `--arc-max` overrides 8G.
    10. `chown "${SUDO_USER:-$(id -un)}": DIR`.
    11. Write the record, then print the `export MONEROSIM_SCRATCH=DIR` line with a note to add it to the shell profile.
  - **mount:** without a record, exit 1 pointing at `create`. If the pool is imported, run `zfs mount POOL` when `mounted` is `no`. Otherwise run `zpool import -d "$(dirname FILE)" POOL`.
  - **grow:** take FILE from the record. Read the current size with `stat -c %s`. Check the host reserve (avail minus added below 50 GiB gives exit 3). Run `fallocate -l <current+added> FILE`, then `zpool online -e POOL FILE`, then print the new pool size.
  - **status:** needs no root. It shows:
    - `zpool list -Hp -o size,free POOL`, printed human-readable.
    - `zfs get -H -o property,value compression,compressratio,recordsize POOL`.
    - FILE and the host free space.
  - A header comment documents usage, exit codes and the record file.

- [ ] **Step 4: Run the tests to verify they pass.** Run `bash scripts/test_zfs_scratch.sh`. Expected: every case passes, exit 0.

- [ ] **Step 5: Commit.** Stage both files with `git add`, and commit with the message `zfs_scratch.sh: create, mount, grow and status for a file-backed scratch pool`.

### Task 2: The estimator counts logs at 1/8 on the pool

**Files:**
- Modify: `scripts/run_sim_helpers.py`: `_disk_kb` and `estimate_disk_mb` at lines 428-518, `cmd_estimate_disk_mb` at 520-529, the `estimate-disk-mb` parser at 1530-1541.
- Test: `scripts/test_run_sim_helpers.py` (next to the `estimate_disk_mb` tests at 349-363).

**Interfaces:**
- Produces:
  - `SCRATCH_LOG_RATIO = 8.0`.
  - `_apparent_kb(path: str) -> float`, which sums `st_size`.
  - `estimate_disk_mb(archive_dir, num_miners, num_users, num_relays, num_hosts, sim_hours, scratch: bool = False) -> tuple[float, dict, str]`.
  - The CLI flag `estimate-disk-mb ... --scratch`. With it, stderr reads `RATES:<json>|SOURCE:<text>|LOG_RATIO:8`; without it, stderr is unchanged.
- With `scratch=True`:
  - Per host, the log part is `_apparent_kb` of `shadow.data/hosts/<h>` plus `daemon_logs/monero-<h>`. The chain part is `_disk_kb` of `blockchain/monero-<h>`.
  - Rate = (avg log MB / `SCRATCH_LOG_RATIO` + avg chain MB) / hours.
  - Archives with any `*.gz` under `daemon_logs/` or `shadow.data/hosts/` are skipped, and the next complete run is tried.
  - Defaults are not divided.
- With `scratch=False`: the code path and results are identical to today.

- [ ] **Step 1: Write the failing tests.**
  - `test_estimate_disk_mb_scratch_divides_logs_not_chain`:
    - Setup: an archive with an 8 MiB host file, an 8 MiB `daemon_logs/monero-miner-001/bitmonero.log`, a 2 MiB written `blockchain/monero-miner-001/data.mdb` and `stop_time: 2h`.
    - Assert: `rates["miner"] == approx((16/8 + 2) / 2)` and `est == approx(2.0 * 10 * 1.2)` for 1 miner over 10 h.
  - `test_estimate_disk_mb_scratch_measures_logs_by_apparent_size`:
    - Setup: the log is a sparse 8 MiB file made with `truncate`.
    - Assert: the scratch rate counts 1 MiB for it, and the default path counts about 0.
  - `test_estimate_disk_mb_scratch_skips_gzipped_archives`:
    - Setup: the newest complete run has `bitmonero.log.gz`, and the older one is plain.
    - Assert: the rate comes from the older run.
  - `test_estimate_disk_mb_scratch_defaults_undivided`:
    - Setup: no history.
    - Assert: `est == approx((4.0 + 2.0 + 1.25) * 1.2)` for 1 miner, 1 user, 1 relay over 1 h.
  - `test_estimate_disk_mb_cli_scratch_reports_ratio`:
    - Run `main(["estimate-disk-mb", ..., "--scratch"])` with capsys.
    - Assert: stderr ends with `|LOG_RATIO:8`. The same call without `--scratch` has no `LOG_RATIO`.

- [ ] **Step 2: Run the tests to verify they fail.** Run `venv/bin/python -m pytest -q scripts/test_run_sim_helpers.py -k estimate`. Expected: the new tests fail (unexpected keyword `scratch` or an unknown flag); the two existing tests pass.

- [ ] **Step 3: Implement** the interfaces above. Keep `_disk_kb` untouched.

- [ ] **Step 4: Run the tests to verify they pass.** Run the same command. Expected: all pass. Then run `venv/bin/python -m pytest -q agents scripts tests` and expect it green, apart from the known failure `scripts/test_monero_sim_patch.py::test_sop_does_not_score_a_peers_height_drop`, if present on this base.

- [ ] **Step 5: Commit.** Use the message `estimate-disk-mb --scratch: logs at raw size / 8, chain by allocated blocks`.

### Task 3: Live-run and run-dir tools across the pool link

**Files:**
- Modify: `scripts/run_dirs.py`, `list_live_runs` at lines 224-254.
- Modify: `scripts/run_sim_helpers.py`, `cmd_live_runs` at lines 531-579.
- Test: `scripts/test_run_dirs.py`, `scripts/test_run_dir_lib.py`, `scripts/test_run_sim_helpers.py` and `scripts/test_compress_archives.py`.

**Interfaces:**
- Consumes: `estimate_disk_mb(..., scratch=True)` from Task 2.
- Produces:
  - **Daemon-dir fallback.** `list_live_runs` gives a run found through `<base>` the tmp dir `<tmp_root>/monerosim-<id>` when that exists. Otherwise it uses `MONEROSIM_DAEMON_DATA_DIR` from the run's `run_env.sh` when that is a directory.
  - **Scratch estimates.** `cmd_live_runs` estimates a run with `scratch=True` when its `run_env.sh` has `MONEROSIM_SCRATCH`.
  - **Other filesystems.** A run whose resolved run dir is on another filesystem than `--archive-base` prints its estimate, remaining `0`, and source `other-fs`. Same-filesystem detection is a module function, `_same_fs(a: Path, b: Path) -> bool`, comparing `os.stat().st_dev`, so tests can monkeypatch it.

- [ ] **Step 1: Write the failing tests** (pytest; use `tmp_path` and symlinks into a second `tmp_path` subdir):
  - `test_run_dirs.py`:
    - `test_newest_run_dir_follows_a_linked_run`: an older real dir and a newer link give the link's path (`base/<name>`), not its target.
    - `test_newest_run_dir_skips_a_dangling_link`: a newer dangling link gives the older real dir.
    - `test_list_live_runs_finds_a_run_through_its_link_and_reads_its_daemon_dir`:
      - Setup: a live `.owner_pid` (current pid with its start time, as the existing live tests do) in the link target, and a `run_env.sh` naming a daemon dir.
      - Assert: one `LiveRun` with `run_dir` = the link path and `tmp_dir` = that daemon dir.
  - `test_run_dir_lib.py`: the bash twin of the two `newest_run_dir` cases.
  - `test_run_sim_helpers.py`:
    - `test_live_runs_scratch_run_uses_the_log_ratio`: the est column equals `estimate_disk_mb(..., scratch=True)` × 1024, rounded.
    - `test_live_runs_other_filesystem_reserves_nothing`: monkeypatch `_same_fs` to return False; the remaining column is `0` and the source is `other-fs`.
  - `test_compress_archives.py`: `test_compresses_a_run_reached_through_a_link_and_skips_a_dangling_one`, following that file's existing harness. The linked run's `bitmonero.log` becomes `.gz` in the target, and rc is 0 with the dangling link present.

- [ ] **Step 2: Run the tests to verify they fail.** Run `venv/bin/python -m pytest -q scripts/test_run_dirs.py scripts/test_run_dir_lib.py scripts/test_run_sim_helpers.py scripts/test_compress_archives.py`.
  - Expected: the daemon-dir, scratch-ratio and other-fs tests fail.
  - The link and dangling tests may already pass. Record which ones pass in the report; they stay as guards.

- [ ] **Step 3: Implement** the interfaces above.

- [ ] **Step 4: Run the tests to verify they pass.** Run the same command, then the full pytest command from the Global Constraints.

- [ ] **Step 5: Commit.** Use the message `live-runs and run dirs: follow a pool-linked run; no cross-filesystem reservation`.

### Task 4: `run_sim.sh --zfs-scratch`: flags, mount check, paths, link and records

**Files:**
- Modify: `run_sim.sh` in these places:
  - Globals near lines 37-61.
  - `usage()` at 64-167.
  - The argument loop at 171-274.
  - A new call after the `--ksm` block at 297 and before `# Defaults`.
  - The Defaults block at 300-312.
  - `build_and_generate()`: allocation at 1097-1120, `RUN_TMP_DIR` at 1129, the stale scan at 1146, `source_state.txt` at 1249-1265 and `run_env.sh` at 1319-1327.
- Create: `scripts/scratch_lib.sh`, holding every function below.
- Create: `scripts/test_scratch_pool.sh` (executable). It sources `scripts/scratch_lib.sh` directly. Only the argument loop and the allocation snippet come from `run_sim.sh`, extracted with the `extract()` pattern from `scripts/test_archive_shared.sh`.

**Interfaces:**
- **Globals:**
  - `SCRATCH_REQUEST=""`: empty, `env`, or a path.
  - `SCRATCH_MOUNT=""`, `SCRATCH_POOL=""` and `SCRATCH_LINK_BASE=""`.
  - `RUN_TMP_ROOT="/tmp"`.
  - `SCRATCH_MIN_FREE=""` and `SCRATCH_IGNORE_SPACE=false`.
- **Flags:**
  - `--zfs-scratch [MOUNTPOINT]` consumes the next argument when it exists and does not start with `-`.
  - `--zfs-scratch-min-free SIZE` and `--zfs-scratch-ignore-space`. A SIZE that `numfmt --from=iec` cannot read gives exit 1.
  - Exit 1 for `--zfs-scratch` with `--ramdisk`, and for either sub-flag without `--zfs-scratch`.
- **Functions**, all in `scripts/scratch_lib.sh`:
  - `scratch_is_tty()`, whose body is `[[ -t 0 ]]`.
  - `scratch_fs_ok MOUNT`: rc 0 when `stat -f -c %T MOUNT` is `zfs` and compression is not `off`. Compression is read from the dataset named by `zfs list -H -o name MOUNT`, with `zfs get -H -o value compression DATASET`.
  - `scratch_record_pool MOUNT`: prints the `POOL=` value of the `${ZFS_SCRATCH_ETC:-/etc/monerosim}/scratch-*.conf` whose `MOUNT=` equals MOUNT, or nothing.
  - `resolve_scratch`:
    1. Takes the mountpoint from the flag or `$MONEROSIM_SCRATCH`. If neither is set, exit 1 naming both.
    2. If `scratch_fs_ok` fails:
       - With a record: print `sudo <repo>/scripts/zfs_scratch.sh mount --pool P`. If `scratch_is_tty`, ask `Run it now? (yes/no)`; on yes, run it with `sudo` and re-check.
       - Without a record: print `sudo <repo>/scripts/zfs_scratch.sh create --file <backing file> --size <size> --mount MOUNT`.
       - Exit 1 unless the re-check passed.
    3. Sets `SCRATCH_MOUNT` (`readlink -f`) and `SCRATCH_POOL` (the first path component of the dataset name).
    4. If `ARCHIVE_BASE` is empty, sets `SCRATCH_LINK_BASE="${MONEROSIM_ARCHIVE_BASE:-$SCRIPT_DIR/archived_runs}"` and `ARCHIVE_BASE="$SCRATCH_MOUNT/archived_runs"`.
    5. Sets `RUN_TMP_ROOT="$SCRATCH_MOUNT/tmp"` and runs `mkdir -p` on it.
    6. Creates no other directory.
  - `scratch_place_data`, called right after the Defaults block canonicalizes `ARCHIVE_BASE`:
    - Canonicalizes `SCRATCH_LINK_BASE` (`mkdir -p` and `readlink -f`).
    - If `DATA_BASE` is empty and `stat -c %d "$ARCHIVE_BASE"` differs from `stat -c %d "$SCRATCH_MOUNT"`, sets `DATA_BASE="$SCRATCH_MOUNT/runs"` (then `mkdir -p` and `readlink -f`). It also warns that the archive base is off the pool, so archiving copies and the logs re-inflate.
- **`build_and_generate` changes:**
  - **The link.** After `RUN_DIR` is set, `run_sim.sh` calls `scratch_link_run "$RUN_DIR" "$RUN_ID"`. This library function returns 0 without doing anything when `SCRATCH_LINK_BASE` is empty; otherwise it runs `ln -sT "$RUN_DIR" "$SCRATCH_LINK_BASE/$RUN_ID"` and returns 1 if that fails. On 1, `run_sim.sh` `log_err`s that the name is taken, releases the run dir as the existing failure paths at line 1114 do, and exits 1.
  - **The namespace.** `RUN_TMP_DIR="$RUN_TMP_ROOT/monerosim-${RUN_ID}"`. The stale scan loops over `"$RUN_TMP_ROOT"/monerosim-*/`.
  - **The records.** `source_state.txt` gets the line `scratch: $SCRATCH_MOUNT` after `clock_mode`, and `run_env.sh` gets `MONEROSIM_SCRATCH="$SCRATCH_MOUNT"` as its last line, both only when `SCRATCH_MOUNT` is set.
  - **The run-dir file.** `--run-dir-file` still writes `$RUN_DIR`, which is the real path on the pool.
- **Usage text:** the three flags. Lines 148 and 154 of the usage text, which name `/tmp/monerosim-<run_id>/`, get "(on the pool under --zfs-scratch)".

- [ ] **Step 1: Write the failing tests** in `scripts/test_scratch_pool.sh`.
  - Fakes on `PATH`:
    - `stat`: `-f -c %T` and `-c %d` answer from state files; any other use passes through to `/usr/bin/stat`.
    - `zfs`: answers `list -H -o name`, and `get` for compression.
    - `sudo`: logs its argv and, when the state file says so, marks the pool mounted.
  - Override `scratch_is_tty` per case.
  - Run the argument loop the way `scripts/test_clock_mode.sh` does (awk from `while [[ $# -gt 0 ]]; do` to `done`).
  - Cases:

| case | expect |
|---|---|
| `unmounted_with_record` | not a TTY; rc 1; output has `zfs_scratch.sh mount --pool monerosim-scratch`; `$M/archived_runs` and `$M/tmp` do not exist |
| `no_pool_prints_create` | rc 1; output has `zfs_scratch.sh create --file` and `--mount $M` |
| `tty_offer_mounts_then_proceeds` | `scratch_is_tty` true, answer `yes` on stdin; sudo log has `zfs_scratch.sh mount --pool monerosim-scratch`; rc 0; `SCRATCH_MOUNT=$M` |
| `bare_flag_uses_env` | `MONEROSIM_SCRATCH=$M`; `ARCHIVE_BASE=$M/archived_runs`, `SCRATCH_LINK_BASE=<script dir>/archived_runs`, `RUN_TMP_ROOT=$M/tmp`, `DATA_BASE` empty |
| `bare_flag_no_env` | rc 1, message names `--zfs-scratch MOUNTPOINT` and `MONEROSIM_SCRATCH` |
| `archive_dir_off_pool` | `--archive-dir` on another device; `DATA_BASE=$M/runs`; warning mentions re-inflating; `SCRATCH_LINK_BASE` empty |
| `parse_consumes_path_not_flag` | `--zfs-scratch $M --config c.yaml` sets the path; `--zfs-scratch --config c.yaml` sets `env` and keeps `CONFIG=c.yaml` |
| `parse_conflicts` | `--zfs-scratch --ramdisk` rc 1; `--zfs-scratch-min-free 50G` alone rc 1 |
| `link_made_and_collision_refused` | extracted allocation snippet (as `test_smoke_run_dir.sh` extracts it): link `$LB/<id>` points at `$M/archived_runs/<id>`; with `$LB/<id>` pre-existing: rc 1 and `$M/archived_runs/<id>` removed |

- [ ] **Step 2: Run the tests to verify they fail.** Run `bash scripts/test_scratch_pool.sh`. Expected: failures (functions missing).

- [ ] **Step 3: Implement** the interfaces above. Every probe that can fail under `set -e` gets `|| true` or sits in an `if`.

- [ ] **Step 4: Run the tests to verify they pass.**
  - Run `bash scripts/test_scratch_pool.sh` and the five existing shell tests from the Global Constraints. All must pass.
  - Run `bash -n run_sim.sh`.
  - Check the guard in the real script: `./run_sim.sh --config test_configs/quickstart.yaml --zfs-scratch /nonexistent-scratch --preflight-only` exits 1, prints the `create` template, and leaves `/nonexistent-scratch` absent. No-flag behaviour is checked end to end in Task 8.

- [ ] **Step 5: Commit.** Use the message `run_sim.sh --zfs-scratch: mount check first, run on the pool, linked into archived_runs`.

### Task 5: Preflight sizing on the pool

**Files:**
- Modify: `run_sim.sh`, `check_disk_space()` at lines 931-1085.
- Modify: `scripts/scratch_lib.sh`: add `scratch_grow_gb` and `scratch_check_space`.
- Test: `scripts/test_scratch_pool.sh`, a new section.

**Interfaces:**
- Consumes:
  - `estimate-disk-mb --scratch` (Task 2).
  - `SCRATCH_MOUNT`, `SCRATCH_POOL`, `SCRATCH_LINK_BASE`, `RUN_TMP_ROOT` and `SCRATCH_IGNORE_SPACE` (Task 4).
- Produces:
  - `scratch_grow_gb SHORT_KB POOL_KB`, which prints ceil((SHORT_KB + POOL_KB/10) / 1048576).
  - `scratch_check_space ESTIMATED_KB EFFECTIVE_FREE_KB SOURCE`, which does items 4 and 5 below and sets the globals `SCRATCH_EST_KB` and `SCRATCH_FREE_AT_START_KB` for Task 6. `check_disk_space()` adds the extra helper arguments of items 1 to 3 and, when `SCRATCH_MOUNT` is set, calls `scratch_check_space` in place of its own verdict block (the `if`/`elif`/`else` at about line 1025).
- **When `SCRATCH_MOUNT` is set,** these change inside `check_disk_space()`; without it, every call and message is as today:
  1. **Estimator call.** The estimator gets `--scratch` and `--archive-dir "${SCRATCH_LINK_BASE:-$archive_dir}"`, so it learns from the usual archive, where pool runs appear as links.
  2. **Live runs.** `live-runs` gets `--tmp-root "$RUN_TMP_ROOT"`.
  3. **Sweep listing.** The sweep listing runs `sweep_stale_runs.sh "$RUN_TMP_ROOT"`.
  4. **Assumptions line.** One `log_info` line states the assumptions: `Scratch pool <POOL> at <MOUNT>: logs counted at 1/8 of raw size, rates <source>`.
  5. **Shortfall.** When the estimate exceeds effective free space:
     - Print the shortfall and `sudo <repo>/scripts/zfs_scratch.sh grow +<N>G --pool <POOL>`, where `N=$(scratch_grow_gb shortfall_kb pool_kb)` and the pool size comes from `zpool list -Hp -o size POOL`.
     - Exit 1. There is no "Continue anyway?" prompt and no sweep tips about `rm -rf archived_runs`.
     - With `SCRATCH_IGNORE_SPACE=true`, `log_warn` and continue instead.

- [ ] **Step 1: Write the failing tests.**
  - Extract `check_disk_space` from `run_sim.sh`, source `scripts/scratch_lib.sh`, and stub `log_*`, `format_kb`, `format_duration`.
  - Put a fake `python3` on `PATH`. It logs its argv; for `estimate-disk-mb` it prints a scripted MB number and writes `SOURCE:learned from previous run` to stderr, and for `live-runs` it prints nothing.
  - Fake `df` and `zpool` as before.
  - Cases:
    - `grow_gb_math`: `scratch_grow_gb 10485760 104857600` prints `20`, and `scratch_grow_gb 1 52428800` prints `6`.
    - `short_pool_exits_with_grow_command`:
      - Setup: free 50 GiB, estimate 60 GiB, pool 100 GiB.
      - Expect: rc 1, and the output contains `zfs_scratch.sh grow +20G --pool monerosim-scratch`.
      - The python3 log shows `estimate-disk-mb` called with `--scratch` and `--archive-dir $LB`, and `live-runs` with `--tmp-root $M/tmp`.
    - `ignore_space_continues`: the same setup with `SCRATCH_IGNORE_SPACE=true` gives rc 0 and a warning.
    - `enough_space_states_assumptions`: rc 0, the output contains `1/8`, `SCRATCH_EST_KB` is set, and `SCRATCH_FREE_AT_START_KB` equals the faked free KB.
    - `no_scratch_args_unchanged`: with `SCRATCH_MOUNT` empty, the python3 log has no `--scratch` and no `--tmp-root`.

- [ ] **Step 2: Run the tests to verify they fail.** Run `bash scripts/test_scratch_pool.sh`. Expected: the new section fails.

- [ ] **Step 3: Implement** the interfaces above.

- [ ] **Step 4: Run the tests to verify they pass.** Run the shell tests and the full pytest command.

- [ ] **Step 5: Commit.** Use the message `preflight on the pool: logs at 1/8, refuse with the exact grow command`.

### Task 6: Watch the pool during the run and grow it

**Files:**
- Modify: `scripts/scratch_lib.sh`: add the three functions below.
- Modify: `run_sim.sh`:
  - In `live_progress_monitor()` (1540-1801), one call per tick inside its loop, with its lines added to the board near the "Free disk" line at 1686.
  - In `run_simulation()` at 1440-1446: when `SHOW_MONITOR` is not true and `SCRATCH_MOUNT` is set, start `start_scratch_watch "$SHADOW_PID" &`.
- Test: `scripts/test_scratch_pool.sh`, a new section.

**Interfaces:**
- Consumes: `SCRATCH_MOUNT`, `SCRATCH_POOL`, `SCRATCH_MIN_FREE`, `SCRATCH_EST_KB`, `SCRATCH_FREE_AT_START_KB`, `RUN_DIR`, `ARCHIVE_DIR`, `SCRIPT_DIR` and `scratch_is_tty`.
- **`scratch_watch_tick NOW_EPOCH`** runs in the caller's shell, never inside `$(...)`, because it keeps state.
  - **Reads:**
    - Free space: `df -Pk "$SCRATCH_MOUNT" | awk 'NR==2{print $4}'`.
    - Pool size: `zpool list -Hp -o size "$SCRATCH_POOL"`, read every tick, since it grows.
  - **State globals:**
    - `SCRATCH_SAMPLES`, an array of `epoch:free_kb`, with samples older than NOW−1800 dropped.
    - `SCRATCH_LAST_ATTEMPT`, an epoch, initially 0.
    - `SCRATCH_GIVE_UP`, true or false.
  - **Output globals:** `SCRATCH_STATUS_LINE` and `SCRATCH_BANNER` (empty when there is nothing to show).
  - **Threshold:** `SCRATCH_MIN_FREE` (the flag's SIZE string) converted with `numfmt --from=iec` to KB when given; otherwise max(pool/10, 20 GiB).
  - **Rate:** (oldest free − free) / (NOW − oldest epoch) × 3600, shown only with at least two samples spanning 60 s or more and a positive rate. Headroom in hours = free / rate.
  - **Status line:** `Scratch:    <free> free of <pool> on <POOL>, filling <rate>/h, ~<h> h headroom`, or `, not filling`.
  - **Free at or above the threshold:**
    - Clear the banner and reset `SCRATCH_GIVE_UP`.
    - If `$RUN_DIR/SCRATCH_GROW_NEEDED` exists, remove it and log that space recovered.
  - **Free below the threshold,** when `SCRATCH_GIVE_UP` is false and NOW − `SCRATCH_LAST_ATTEMPT` ≥ 600:
    1. Set `SCRATCH_LAST_ATTEMPT=NOW`.
    2. remaining_kb = max(0, `SCRATCH_EST_KB` − (`SCRATCH_FREE_AT_START_KB` − free_kb)).
    3. G = max(ceil((remaining_kb − free_kb) / GiB), ceil(pool_kb / 10 / GiB)).
    4. Call `scratch_try_grow G`.
  - While below the threshold, the banner stays set every tick until space recovers.
- **`scratch_try_grow G`**, with `CMD=("$SCRIPT_DIR/scripts/zfs_scratch.sh" grow "+${G}G" --pool "$SCRATCH_POOL")`:
  1. Run `"${CMD[0]}" --dry-run "${CMD[@]:1}"`. On rc 3, set `SCRATCH_GIVE_UP=true` and set a banner saying the host disk is the limit, with the free space it needs. Log it and return.
  2. Run `sudo -n "${CMD[@]}"`. On rc 0, log it and return.
  3. If `scratch_is_tty`, run `sudo "${CMD[@]}"`. On rc 0, log it and return.
  4. Otherwise set the banner to the command (`sudo` + `CMD`), write the same line to `$RUN_DIR/SCRATCH_GROW_NEEDED`, and log it.
- **Logging:** every attempt and outcome is appended to `$ARCHIVE_DIR/monerosim.log` as `[scratch <UTC ISO-8601>] <text>`.
- **`start_scratch_watch PID`:** loops `scratch_watch_tick "$(date +%s)"` every `$MONITOR_INTERVAL` while `kill -0 PID`. It prints the banner when it is set. It runs in the background, so stdin is not a terminal and the interactive step never runs.

- [ ] **Step 1: Write the failing tests.**
  - Source `scripts/scratch_lib.sh`.
  - Fakes:
    - `df` reads the free KB from a state file.
    - `zpool` prints the pool size.
    - `sudo` logs its argv with or without `-n`, and returns rc from a state file per mode.
    - `$SCRIPT_DIR/scripts/zfs_scratch.sh` is a fake under a temp `SCRIPT_DIR`, returning rc from a state file for `--dry-run`.
  - Sizes below are in GiB; convert them to KB in the test.
  - Cases:

| case | setup | expect |
|---|---|---|
| `above_threshold_quiet` | pool 100, free 50 | no sudo call, banner empty, status line has `free of` |
| `rate_window` | ticks at t, t+600, t+1200 with free 60, 54, 48; then a tick at t+1900 with free 41 | rate 36 GiB/h after the third tick; after the fourth, the t sample is dropped and the rate is still 36 |
| `threshold_default` | pool 100 gives 20; pool 400 gives 40; `SCRATCH_MIN_FREE=50G` gives 50 | as stated |
| `grow_sudo_n_ok` | pool 100, free 5, EST 200, FREE_AT_START 95, sudo -n rc 0 | exactly one `sudo -n …/zfs_scratch.sh grow +105G --pool monerosim-scratch`; log line in `monerosim.log` |
| `no_second_attempt_within_10_min` | the same, a second tick at +300 s | no new sudo call; at +600 s one more |
| `interactive_when_tty` | sudo -n rc 1, `scratch_is_tty` true, sudo rc 0 | `sudo -n …` then `sudo …` without `-n` |
| `detached_banner_and_marker` | sudo -n rc 1, not a TTY | banner contains `sudo …/zfs_scratch.sh grow +105G --pool monerosim-scratch`; `$RUN_DIR/SCRATCH_GROW_NEEDED` holds the same; then free 50 gives banner empty, marker gone, a "recovered" log line |
| `host_full_gives_up` | dry-run rc 3 | no sudo call; banner mentions the host disk; later ticks below the threshold make no attempt |

- [ ] **Step 2: Run the tests to verify they fail.** Run `bash scripts/test_scratch_pool.sh`.

- [ ] **Step 3: Implement** the interfaces above, and wire the call into `live_progress_monitor` and `run_simulation`.

- [ ] **Step 4: Run the tests to verify they pass.** Run all shell tests and the full pytest command.

- [ ] **Step 5: Commit.** Use the message `scratch pool: rolling fill rate, grow via sudo -n, then a prompt, then a banner`.

### Task 7: Docs and changelog

**Files:**
- `docs/RUNNING_SIMULATIONS.md`: a new section `## Scratch pool (--zfs-scratch)` after `## Log File Locations` (93). It covers:
  - One-time setup: installing `zfsutils-linux`, `create` with an example, the `MONEROSIM_SCRATCH` line, and `mount` after a reboot.
  - Per-run use, the three sub-flags, and where things land (the table from spec A.2, as built).
  - What the preflight and the monitor do, and what to do with `SCRATCH_GROW_NEEDED`.
  - Shelving, as spec A.5: `scripts/compress_archives.sh <run dir>`, copy to the NAS, then delete both the run on the pool and its link in `archived_runs/`. Note that `zfs send` of a snapshot would also work but needs root on the NAS, so it is not the documented path.
- `docs/PERFORMANCE_AND_SCALE.md`: a subsection under `### Disk is the new ceiling` (438). It covers the measured ratios from spec section 2, the 16K choice, and the ARC cap and how to change it.
- `docs/CONFIGURATION.md`: one paragraph in `### Running several simulations at once` (84). It says there is no YAML key, and that concurrent runs can share one pool.
- `CHANGELOG.md`: one entry in the current section, in the house style.
- `run_sim.sh --help`: already done in Task 4. Check that it matches the docs.

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Check the docs.** Every command shown in them must run against `--dry-run` or `--help` as written: `bash scripts/zfs_scratch.sh --dry-run create --file /tmp/x.img --size 10G --mount /tmp/xm` exits 0 or 1 with a clear message on this box. Check the diff for host names, user names and real disk paths of this box; there must be none.
- [ ] **Step 3: Commit.** Use the message `docs: scratch pool setup, use, growth and shelving`.

### Task 8: Acceptance on this box (needs the owner for two sudo steps)

No code. The controller runs everything except the steps marked **owner**, and records results in the ledger.

- [ ] **Step 1 (owner):** `sudo apt install zfsutils-linux`.
- [ ] **Step 2 (owner):** create a 40G pool, with the file and mountpoint of the owner's choosing, and add the `MONEROSIM_SCRATCH` line:

  ```bash
  sudo scripts/zfs_scratch.sh create --file <FILE> --size 40G --mount <DIR>
  ```

  Then `scripts/zfs_scratch.sh status` shows `compression zstd`, `recordsize 16K`, and the backing file.
- [ ] **Step 3: Quickstart on the pool.**
  - Launch `setsid nohup ./run_sim.sh --config test_configs/quickstart.yaml --zfs-scratch --run-dir-file <scratchpad>/rd.txt` from this worktree. `rd.txt` must hold the real path under `<DIR>/archived_runs/`. While it runs, record `stat -c %i` of one `bitmonero.log` under `<DIR>/tmp/monerosim-<id>/`.
  - After the run:
    - The archived log has the same inode, so it was archived by rename.
    - `archived_runs/<id>` is a link to `<DIR>/archived_runs/<id>`.
    - `venv/bin/python -c 'from pathlib import Path; from scripts.run_dirs import newest_run_dir; print(newest_run_dir(Path("archived_runs")))'` prints the link path `archived_runs/<id>`.
    - `source_state.txt` has `scratch: <DIR>`, and `run_env.sh` has `MONEROSIM_SCRATCH`.
    - `<DIR>/tmp/monerosim-<id>` is gone.
    - `zfs get compressratio` is above 5.
    - The run's summary shows blocks mined and transactions, as `./scripts/smoke_test.sh` checks them.
- [ ] **Step 4: Detached growth.**
  - Relaunch quickstart detached with `--zfs-scratch-min-free` set 1G above the pool's current free space. Expect within one tick a banner in the nohup output, a `SCRATCH_GROW_NEEDED` file, and a `monerosim.log` line. That holds unless the owner has passwordless sudo, in which case expect a logged successful `sudo -n` grow.
  - **Owner:** run the printed command from a shell. Then the marker clears, `status` shows the larger pool, and the run completes.
- [ ] **Step 5 (owner): Interactive growth.** In the owner's own terminal, attached, run the same launch. At the sudo prompt the owner types the password; the pool grows and the run completes.
- [ ] **Step 6: No flag, unchanged.**
  - `./scripts/smoke_test.sh` passes.
  - Its run's `source_state.txt` has no `scratch:` line, and its `run_env.sh` has no `MONEROSIM_SCRATCH`.
  - Its daemon dirs were under `/tmp/monerosim-<id>`.
- [ ] **Step 7: Shelving dry run.** Run `scripts/compress_archives.sh` on the Step 3 run, through the link. Then delete the Step 4 run and its link, per the docs. `newest_run_dir` and `live-runs` still work, and the dangling-link case never arises because the link was removed too.
- [ ] **Step 8: Record and commit.** Record the measured compress ratio, the pool size before and after the grow, and the run ids in the `PERFORMANCE_AND_SCALE.md` subsection. Commit with the message `scratch pool: acceptance on quickstart recorded`.
