# Disk footprint of long runs: scratch pool, daemon stdout, shared blob store

Design, 2026-11-08. Status: approved by the owner on 2026-11-08 (decisions in
section 8); nothing built yet.
Three independent parts, each on its own short feature branch, merged to
main by fast-forward when done. Core work (runner, generator, a core patch).

## 1. Intent

Long, transaction-heavy runs are bounded by disk. On this box the root
filesystem is 92% full with 288 GB free, and a 3,000-node, 16-hour run
occupied about 700 GB while it ran. The owner's question was whether the
daemons could share one chain database. They cannot (section 2), but the
measurements point at three changes that together cut the footprint by
roughly an order of magnitude without changing what the simulated network
does:

- **A. A compressed ZFS scratch pool** for everything a run writes, created
  once, grown on demand, used by a run only when asked (`--zfs-scratch`).
  Logs compress 13-23x; nothing is lost.
- **B. Discard the daemons' console output**, a strict subset of their log
  file, behind a config flag.
- **C. A shared blob store for the chain database**: block and transaction
  bytes, identical on every node, stored once per run; each node keeps only
  its own indices. About a quarter of today's per-node database.

## 2. Evidence (measured 2026-11-08 on archived runs)

Per-node database sizes are allocated bytes of the one database archived per
node type (the three archived per run agree within 5%), multiplied by node
count. Log sizes for the 3k run are apparent sizes read back from the ZFS
archive, i.e. what they occupied on this ext4 box.

| run | nodes | txs in blocks | height | DB per node | DB all nodes | daemon logs | daemon stdout copies |
|---|---|---|---|---|---|---|---|
| mainnet replica, 16 h | 1,104 | 4,768 (monitor count; the DB holds 8,637 non-coinbase txs) | 1,837 | 28 MB | 31 GB | 58 GB | 32 GB |
| scale ladder 3k, 16 h | 3,011 | 34,815 | 496 | 116 MB | 349 GB | 224 GB | 131 GB |

Other measurements, same runs:

- **Compressibility.** 200 MB of a miner's `bitmonero.log`: zstd-1 whole
  stream 36x, gzip-1 19x; per ZFS record, gzip-6 23x at 128K and 13x at 16K,
  lz4 13.5x at 128K and 8.6x at 16K. One node's `data.mdb`: zstd-1 1.2x
  (hashes and proofs; effectively incompressible).
- **Cross-node identity of LMDB pages.** Of ~7,000 non-zero 4 KB pages per
  node, 8% are byte-identical between any two nodes of the same run. The
  content is the same; the page layout follows each node's insertion history.
  Filesystem dedup and copy-on-write clones would recover almost nothing.
- **What a node's database is made of** (`mdb_stat` on the replica miner's
  28.7 MB file): `txs_prunable` 61% (ring signatures, range proofs),
  `txs_pruned` 11%, `blocks` 2%, pool blobs 1%: 75% immutable content keyed by
  hash, identical on every node. The remaining 25% is indices (`output_*`,
  `spent_keys`, `tx_indices`, `tx_outputs`, `block_info`, `hf_versions`):
  deterministic functions of the chain, laid out per node.
- **Daemon stdout vs log file.** On the replica miner, 2,754,113 stdout lines;
  all but 196 match a `bitmonero.log` line after normalizing the console
  format. The 196 are blank banner lines and one libunbound warning printed
  before logging is configured. Event counts agree exactly (63,340
  `NOTIFY_NEW_FLUFFY_BLOCK`, 94 `Found block`). stderr (5 KB of DNS-shim
  lines) is a separate file and is kept.
- **Why not one shared database.** Each daemon's LMDB is that node's view of
  the chain, tx pool included; a shared file would make every block exist
  everywhere at once (no propagation, sync, reorg or fork to measure). LMDB
  also allows one writer per environment. Rejected.
- **Why not stock pruning.** `--prune-blockchain` keeps an eighth of the
  prunable data, but only below `CRYPTONOTE_PRUNING_TIP_BLOCKS` = 5500 from
  the tip; our runs never get that deep. A sim flag lowering it would save
  ~53% per pruned node but changes pruned-node P2P behaviour. Not pursued
  here; noted as a possible later per-node option.

## 3. Goals, non-goals, anti-goals (all parts)

Goals: a 3k-node, 16-hour, tx-heavy run fits comfortably on this box; the
archive of such a run is small enough to copy to the NAS; the operator sees a
disk problem hours before it bites.

Non-goals: automated shipping of archives to the NAS (documented procedure
only); sharing the index part of the database (the full custom backend);
cross-run sharing; crash consistency of the blob store; agents' own output.

Anti-goals (failure even if it "works"): any change to what the simulated
network does with the new flags off; the runner holding root or installing
sudo policy; losing any log line that exists today; changing the bytes of an
existing daemon patch; a run that silently writes to the wrong place.

## 4. Part A: the ZFS scratch pool

### A.1 Lifecycle: created once, used by the runs that ask for it

A pool is a persistent system object, like a disk. It is created once with
root, by a new `scripts/zfs_scratch.sh`; runs started with `--zfs-scratch` then
write under its mountpoint without privileges. Subcommands:

- `create --file PATH --size SIZE --mount DIR [--pool NAME] [--arc-max SIZE]`:
  checks `zpool`/`zfs` exist (Ubuntu: `zfsutils-linux`; the kernel module
  2.2.2 is already present on this box) and that the module loads;
  **preallocates** the backing file with `fallocate` (a sparse file that
  outgrows the host filesystem suspends the pool and hangs every run on it;
  preallocation makes the host filesystem refuse up front); creates the pool
  on the file with one dataset: `compression=zstd` (fallback `lz4` if zstd is
  unavailable), `recordsize=16K`, `atime=off`; writes `zfs_arc_max` to
  `/etc/modprobe.d/zfs.conf` and sets it live, default 8 GiB (the 3k runs are
  memory-bound; the user may raise it); chowns the mountpoint to the invoking
  user. Idempotent: an existing pool of that name is reported, not recreated.
- `mount`: imports the pool after a reboot (`zpool import -d <dir of file>`;
  file-backed pools are not found automatically) and mounts it.
- `grow +SIZE`: extends the backing file by SIZE with `fallocate`, then
  `zpool online -e POOL FILE`. Online; writers never notice. Refuses if the
  host filesystem would be left with less than 50 GB free.
- `status`: pool size, free, compression ratio (`zfs get compressratio`),
  backing-file path, host-filesystem free.

Pool name default `monerosim-scratch`. The record size is a compromise:
LMDB writes 4 KB pages, and 128K records would turn each into a
read-modify-write of 128 KB; logs at 16K still compress 13x (gzip-6
measurement). The owner may raise `recordsize` later if LMDB write
amplification proves irrelevant; it only affects new files.

### A.2 Per run: `--zfs-scratch`, opt-in

`run_sim.sh --zfs-scratch [MOUNTPOINT]`. The pool is used only by runs that
ask for it; without the flag the runner behaves exactly as today. A bare
`--zfs-scratch` takes the mountpoint from `MONEROSIM_SCRATCH` (set in the
shell profile; the setup script prints the line). The flag supplies the
three paths a run writes, each still individually overridable by its
existing flag or config key:

| what | today | under `--zfs-scratch` |
|---|---|---|
| Shadow data (`--data-dir`) | `<run dir>/shadow.data` | `<scratch>/runs/<run_id>/shadow.data` |
| daemon dirs (`general.daemon_data_dir`) | per-run `/tmp` dir | `<scratch>/daemons/<run_id>` via the existing `rewrite-daemon-data-dir` helper, as `--ramdisk` does |
| archive base (`--archive-dir`) | `<repo>/archived_runs` | `<scratch>/archived_runs` |

All three on one filesystem means the archive step's `mv` of each
`bitmonero.log` and of `shadow.data` stays a rename. If the archive base is
pointed elsewhere (`--archive-dir` on ext4) the move becomes a copy and the
logs re-inflate to raw size; the preflight warns when `--zfs-scratch` is
set but the archive base is not on the same filesystem. The run records
`scratch: <mountpoint>` in `source_state.txt` and `MONEROSIM_SCRATCH` in
`run_env.sh`, like `clock_mode`. `--zfs-scratch` and `--ramdisk` are
mutually exclusive.

Tools must still find runs where they always have. A scratch run's archive
lives at `<scratch>/archived_runs/<run_id>`, and the runner creates a
symlink to it at `<archive base>/<run_id>` (normally
`<repo>/archived_runs/<run_id>`), so `scripts/run_dirs.py`'s "newest run"
resolution, the smoke test, the analysis scripts and the scripts that
hard-code the repo path all see the run in its usual place. The builder
verifies that `run_dirs.py`, the `live-runs` helper,
`scripts/sweep_stale_runs.sh` and `scripts/compress_archives.sh` follow a
symlinked run directory correctly, and that deleting a shelved run removes
the dangling link. `--run-dir-file` reports the real path.

### A.3 Preflight

In `check_disk_space()`, when scratch is active:

1. The mountpoint is a mounted ZFS filesystem (`stat -f -c %T` = `zfs`) with
   compression on (`zfs get -H -o value compression`). If it is not, the
   preflight prints the `zfs_scratch.sh create` (or `mount`, if the pool
   exists but is not imported) command for that path; attached to a terminal
   it offers to run it there, and `sudo` prompts. Otherwise exit 1. The flag
   does everything needed for the run to use the pool; it never silently
   falls back to the plain layout.
2. The estimate splits in two. `estimate_disk_mb` already learns per-host-type
   MB/hour from the latest complete archive, aggregating hosts, daemon logs
   and the sampled chain sizes; it gains a chain/log split so the chain part
   is counted raw and the log part divided by `SCRATCH_LOG_RATIO`, default
   8 (below both measured 16K figures). The estimator sizes files by
   allocated blocks (`st_blocks * 512`), which on a compressed pool is the
   compressed size; the split therefore measures logs and host output by
   `st_size` (raw bytes, the same on any filesystem) and the chain by
   allocated blocks (the database is sparse, and does not compress).
3. Free space on the pool below the split estimate: exit 1 with the exact
   command, `sudo scripts/zfs_scratch.sh grow +<N>G`, N rounded up to the
   shortfall plus 10% of the pool. `--zfs-scratch-ignore-space` proceeds anyway.
4. The headroom line also states the assumptions (ratio, rates source).

### A.4 During the run: watch, then grow

`live_progress_monitor()` reads the pool's free space every tick and keeps a
rolling 30-minute fill rate, reporting headroom in hours as well as GB. The
threshold `--zfs-scratch-min-free` defaults to the larger of 10% of the pool and
20 GB. Below it, one attempt per 10 minutes:

1. Compute the grow size: the larger of (remaining estimate minus free) and
   10% of the pool. If the host filesystem cannot give that plus 50 GB, show
   a banner saying so (the host disk is the real limit) and stop trying.
2. `sudo -n scripts/zfs_scratch.sh grow +SIZE`. On a box with passwordless
   sudo this succeeds, attended or not, and the pool grows by itself.
3. If that fails and the runner has a controlling terminal (`[ -t 0 ]`), run
   the same command with `sudo` interactively: sudo prompts, the user types
   the password, the pool grows. The status board pauses while the prompt
   waits; the simulation does not, Shadow being a separate process.
4. Otherwise (detached runs, the normal way long runs are launched here):
   print the banner with the command every tick and write the command to
   `<run dir>/SCRATCH_GROW_NEEDED`. The user runs it from any shell. The
   banner and marker clear once free space is back above the threshold.

Every attempt and its outcome go to `monerosim.log`. The runner never
configures sudo; the box's policy decides how much happens unattended.

A pool that fills anyway loses the run, as a full disk does today (Shadow's
logger thread panics on ENOSPC and a worker waits forever), which is why the
threshold is generous and the preflight refuses rather than warns.

### A.5 Archive and long-term storage

The pool is scratch. The archive of a finished run sits on it, compressed
13x or better, until it is shelved:

1. `scripts/compress_archives.sh <run dir>` gzips the daemon logs in place
   (whole-file gzip beats per-record ZFS, so files shrink when they leave the
   pool); most readers open `.gz` transparently.
2. Copy the run directory to the NAS. Bytes on the wire are the compressed
   bytes; the NAS's ZFS leaves gzip output alone.
3. Delete the run from the pool.

This procedure goes into `docs/RUNNING_SIMULATIONS.md` (and the scratch
section of `docs/PERFORMANCE_AND_SCALE.md`). A ZFS-native path
(`zfs send` of a snapshot) is noted but not pursued: it needs root on the NAS.

### A.6 Deliverables and tests

- `scripts/zfs_scratch.sh` with `--dry-run`, tested by
  `scripts/test_zfs_scratch.sh` using fake `zpool`/`zfs`/`fallocate` on PATH
  (as `test_clock_mode.sh` fakes Shadow).
- `run_sim.sh`: `--zfs-scratch`, preflight, monitor, records, symlink; tested by
  `scripts/test_scratch_pool.sh` extracting the functions with awk and faking
  `df`, `stat`, `zfs`, `sudo` and a TTY check.
- `scripts/run_sim_helpers.py`: chain/log split in `estimate_disk_mb`, tests.
- Docs: `RUNNING_SIMULATIONS.md`, `PERFORMANCE_AND_SCALE.md`, `CONFIGURATION.md`
  (nothing in YAML changes), `CHANGELOG.md`, `run_sim.sh --help`.
- Acceptance on this box: pool created from a file; quickstart runs on it end
  to end and archives by rename; a run with `--zfs-scratch-min-free` set
  artificially high shows the banner, and with the password typed at the
  prompt the pool grows and the run completes; `./scripts/smoke_test.sh`
  unchanged.

### A.7 Left to the builder

Banner wording; the rolling-window implementation; whether `mount` uses a
cachefile or `-d`; dataset properties beyond the three named; how the
`live-runs` helper and `sweep_stale_runs.sh` learn about runs under the pool.

## 5. Part B: discard the daemons' console output

### B.1 Config

`general.daemon_stdout: discard | keep`, default `discard`. `run_sim.sh
--daemon-stdout keep|discard` overrides it through a config rewrite, as
`--ramdisk` rewrites `daemon_data_dir`. Applies to every daemon process
(`monerod`, `monerod-sim`, `monerod-hf`, `cuprated`); wallets and agents are
untouched. Recorded in `source_state.txt` and `run_env.sh`.

### B.2 Mechanism

Shadow writes every process's stdout to
`hosts/<host>/<exe>.<id>.stdout` unconditionally; its process options have no
switch (checked in `shadowformonero` `src/main/host/process.rs` and
`configuration.rs`). Shadow does accept a shebang script as a process
`path` (it verifies the interpreter is a dynamic ELF) and names the
process's files after the script, with symlinks resolved. So a daemon
process entry becomes `path: <scripts_dir>/<binary>-quiet`, a generated
script whose body is `exec "$@" >/dev/null`, with the daemon's own path and
arguments as the process args. `exec` keeps the Shadow process identity, so
`shutdown_signal` and `expected_final_state` behave as before. stderr is not
redirected. The daemon's process entries are built in
`src/agent/user_agents.rs` (the three `ShadowProcess` pushes near lines
1345, 1504 and 1517; 1633 is the wallet). Consequence: the daemons' Shadow
files are named `<binary>-quiet.<id>.stdout` (empty) and
`<binary>-quiet.<id>.stderr` (DNS-shim lines), e.g. `monerod-sim-quiet.1000.stderr`.

### B.3 What moves with it

Three scripts read `shadow.data/hosts/<host>/monerod*.stdout` for `Found
block` lines: `scripts/selfish_mining_analysis.py`,
`scripts/native_daa_analysis.py`, `scripts/native_mining_check.py`. The same
lines are in `daemon_logs/monero-<agent_id>/bitmonero.log[.gz]` (94 of 94 on
the replica miner); they are ported to read the log, keeping the stdout path
as a fallback for old archives. `scripts/sop_health_check.py` scans
`bash.*.stdout` and `bash.*.stderr` as agent output; the daemons' files are
named `<binary>-quiet.*`, so it is unaffected.
Seven scripts of the SoP study (`studies/sop/dot-claude/campaign8/`,
`campaign9/`) read the same files for lines the PoP patch logs; the core
change pins `general.daemon_stdout: keep` into the SoP configs those scripts
are run against, one line each, and notes it in `studies/sop/STATUS.md` for
the study to port at its own pace (owner's decision, section 8).
`scripts/compress_archives.sh`'s header and glob for `monerod*.stdout` are
updated. The four `tests/golden/*.yaml` snapshots are regenerated under the
new default; a unit test covers `keep`. The disk estimator learns the smaller
host rates by itself from the first archived run.

### B.4 Acceptance

Quickstart with the default: the daemons' `<binary>-quiet.<id>.stdout` files are empty, the
daemons' `bitmonero.log` are unchanged in content, `./scripts/smoke_test.sh`
passes, and the three ported scripts give the same answers on the archived
replica run as before (fallback path) and on the new run (log path).
Quickstart with `keep` reproduces today's files. `cargo test --release` and
pytest green.

## 6. Part C: shared blob store for the chain database (hybrid)

### C.1 Scope

A new core patch, `patches/monero-sim-shared-blob-store.patch`, appended to
`patches/series`, adding `--sim-shared-blob-store=DIR` to `monerod-sim`.
Unset, the daemon is byte-for-byte today's: every change is inside
`if (m_shared_store)`. `scripts/stock_equivalence.sh` must pass with the new
series. Only the blob values of three LMDB tables move to the store:
`txs_pruned`, `txs_prunable` and `blocks`. Everything else stays in LMDB as
today: all indices, `txs_prunable_hash`, the tx pool tables, `alt_blocks`,
`hf_*`, `properties`. The expected result is a per-node `data.mdb` about a
quarter of today's, plus one shared copy of the blobs per run.

### C.2 The store

A directory per run, shared by all daemons of that run:
`<daemon_data_dir>/shared_blobs/`. Content-addressed, append-only, no locks:

- `tx/<hh>/<txhash>`: one file per transaction, a small fixed header giving
  the pruned length, then the pruned bytes, then the prunable bytes
  (the txpool blob, pruned + prunable concatenated, is not stored here; the
  pool stays in LMDB).
- `block/<hh>/<blockhash>`: the block blob.
- Writes go to `tmp/<hash>.<pid>.<n>` then `rename` to the final path. If the
  final path already exists another node got there first; the temp file is
  unlinked. Content is canonical per hash, so last-writer-wins is safe.
- Reads: open, pread, close. A missing file for a hash the node's LMDB
  references is a `DB_ERROR` (store corruption).
- `<hh>` is the first two hex characters of the hash (256 fan-out).

### C.3 The LMDB side

- `txs_pruned` value becomes the 32-byte tx hash (the key is the node-local
  tx id; the store is keyed by hash, and `tx_indices` only maps hash to id).
- `txs_prunable` value becomes empty; the row stays so iteration and pruning
  code keep their shape. `--prune-blockchain` with the store deletes rows
  only and saves no disk (the blob is shared); documented.
- `blocks` value becomes the 32-byte block hash.
- `properties` gets `sim_shared_blob_store = 1`, written when the flag opens
  an empty database. Opening a marked database without the flag, or an
  unmarked non-empty one with it, is a fatal error at startup. Consequently
  chain-snapshot-seeded runs (`general.mining.chain_snapshot`) cannot use
  the store in phase 1; the generator rejects the combination at config
  time. Phase 2, a follow-up outside this design, adds an import on first
  open: read the seeded LMDB, write its blobs to the store, rewrite the
  rows, mark the database.
- Code paths touched in `src/blockchain_db/lmdb/db_lmdb.cpp`: `add_block`,
  `remove_block`, `add_transaction_data`, `remove_transaction_data`,
  `get_block_blob`, `get_block_blob_from_height`, `get_blocks_from`,
  `get_pruned_tx_blob`, `get_pruned_tx_blobs_from`, `get_prunable_tx_blob`,
  the `for_all_*` iterators that read blobs, and the open/flag plumbing.
  `remove_*` on reorg deletes the LMDB row and leaves the store file (other
  nodes may reference it; the run's deletion is the cleanup).

### C.4 Generator and runner

- YAML `general.shared_blob_store: true | false`, default `false`. When true,
  every monerod-family node gets `--sim-shared-blob-store=<daemon_data_dir>/shared_blobs`.
  Nodes declared `monerod` are substituted with `monerod-sim`, with a log
  line, exactly as native mining substitutes today
  (`scripts/run_sim_helpers.py`, the native-mining substitution); `monerod-hf`
  is a symlink to `monerod-sim` on this box and is accepted as is. The
  capability gate (`daemon-capabilities`, reading the flag from
  `patches/series`) still verifies the installed binary has the flag.
  Cuprate nodes are unaffected. A config that also sets a chain snapshot is
  rejected (phase 1; C.3).
- Archive: `archive_blockchain_snapshots()` also copies `shared_blobs/` to
  `<run>/blockchain/shared_blobs/` for a store run. Any tool that opens an
  archived database (`scripts/compare_block_timeline.py fetch_headers`)
  detects that directory and starts `monerod-sim` with the flag instead of
  stock `monerod`.
- Recorded in `source_state.txt`.

### C.5 Step 0: the Shadow passthrough spike (throwaway)

Before any patch work, a small program run under Shadow on two hosts, each
creating files by exclusive-create plus rename into one shared directory
and reading the other's files. It must show: files land on the host
filesystem, `rename` is atomic, and a file created by one host is readable
by the other immediately. If Shadow does not pass these through, stop and
report; the store design changes and that is the owner's decision.

### C.6 Acceptance

1. `./scripts/stock_equivalence.sh` PASS with the new series (flag unset);
   row appended to `tests/baselines/stock_equivalence_history.csv`.
2. Same binary, flag on vs flag off, quickstart: identical block timeline
   (`scripts/compare_block_timeline.py`: timestamp, block versions,
   difficulty at every common height; transaction totals within 2%) and
   `smoke_assertions.py` passing on the flag-on run. Block ids are not the
   gate: the store adds syscalls to every block add and read, which shifts
   the daemons' shared random stream and with it every coinbase key, the
   same mechanism that makes two binaries never share ids
   (`docs/20261103_sim_patch_inertness_audit.md`, "Why not block ids").
   Store integrity is checked directly instead: every transaction and block
   of the flag-on run fetched over RPC hashes to its id.
3. Per-node `data.mdb` of the flag-on run at most 35% of the flag-off run's
   on quickstart and on one 300-node, 2-hour, transaction-heavy config.
4. Wall time of the flag-on run within 10% of flag-off on the same configs;
   a larger slowdown is reported before merging, not fixed silently.
5. `cargo test --release`, pytest, goldens green; provenance rebuilt with
   `./setup.sh --sim-binary`; patch added to `patches/series` with owner
   `core` and its flag.

### C.7 Left to the builder

The file header layout; error types; batching in `get_pruned_tx_blobs_from`
and `get_blocks_from`; which 300-node config; how `fetch_headers` finds
`monerod-sim`; the position of the flag in `monerod-sim --help` output.

## 7. Order and branches

B first (smallest, and it shrinks what the pool must hold), then A (needs
root on the box once), then C (the long one; its spike can run any time).
Each part is built on a feature branch (`feat/daemon-stdout`,
`feat/scratch-pool`, `feat/shared-blob-store`) and merged to main by
fast-forward push. The repository rule is a branch merged within a day, and
C will take longer than that, so C merges in slices that each leave main
green and inert: (1) the spike's findings and the patch file alone, not yet
listed in `patches/series`, so it is neither built nor applied; (2) the
generator and runner support, which does nothing until the series row
exists; (3) the series row, the provenance rebuild and the equivalence run.
Each slice is its own short branch.

## 8. Decisions made in this document (the owner's unless marked)

- No shared database; hybrid blob store instead. Owner.
- File-backed pool, created once, location chosen by the user; grows on
  demand; the runner never holds root; grow via `sudo -n`, then an
  interactive prompt, then a banner. Owner.
- The pool is opt-in per run (`--zfs-scratch`); without the flag the runner
  behaves exactly as today. Owner.
- SoP configs get `daemon_stdout: keep` pinned; the study ports its scripts
  later. Owner.
- Snapshot-seeded runs are outside phase 1 of the store; import on first
  open is the phase-2 follow-up. Owner.
- `daemon_stdout` default `discard`. Owner.
- Single dataset at `recordsize=16K`, `compression=zstd`, ARC cap 8 GiB
  default, preallocated backing file, 50 GB host reserve, threshold
  max(10%, 20 GB), log ratio 8, one grow attempt per 10 minutes. Author's
  calls; change freely.
- Store layout (one file per tx, hash fan-out, rename protocol), what stays in
  LMDB, the `properties` marker and the snapshot restriction. Author's calls.
- Order B, A, C; C merged in three inert slices. Author's calls.
- `monerod` substituted by `monerod-sim` under `shared_blob_store`, as native
  mining does. Author's call, following the existing precedent.
- The flag-on/flag-off gate for C is the block timeline, not block ids.
  Author's call, from the inertness audit's finding.
- A scratch run is reachable through a per-run symlink in the usual archive
  base; no tool learns a new variable. Author's call.

## 9. Follow-ups (not in this design)

- Phase 2 of the blob store: import a chain-snapshot-seeded database into
  the store on first open, so the mainnet replica and the SoP selfish
  configs can use it.
- A `--sim-pruning-tip-blocks` flag, as a per-node option, if pruned-node
  behaviour is ever wanted in a run.
- Automated shipping of shelved runs to the NAS.
- The SoP study porting its campaign scripts from daemon stdout to
  `bitmonero.log`, after which the pinned `keep` lines can go.
