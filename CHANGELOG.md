# Changelog

## [Unreleased]

### Added

- **Stock-equivalence test for `monerod-sim`** (`scripts/stock_equivalence.sh`).
  Every patch in `patches/series` is gated by a `--sim-*` style flag and must
  be inert without it. The test runs quickstart twice with the same seed, on
  stock `monerod` and on `monerod-sim` with no flag set, and passes only when
  both runs pass the smoke assertions and have the same block timeline: for
  every archived chain, the same timestamp, block version and difficulty at
  every height both reached, and transaction totals within 2 %
  (`scripts/compare_block_timeline.py`, headers read from the archived chain
  databases with a stock `monerod` started offline). Block ids are not
  compared: the coinbase key is drawn from the daemon's random stream, which
  any change to the binary shifts, so the first attempt at a block-id
  criterion failed at height 1 on every node while timestamps, versions,
  difficulty and transaction totals matched at all 180 heights. Each run
  appends a row (commit, binary sha256, patch count, verdict, first
  difference) to `tests/baselines/stock_equivalence_history.csv`. Run it
  after changing the series or a patch. `scripts/compare_chains.py` compares
  block ids per height from `daemon_logs/*/bitmonero.log`, for two runs of
  the same binary. The audit of the 15 current patches that motivated the
  test, with what each leaves on the default path, is
  `docs/20261103_sim_patch_inertness_audit.md`. Tests:
  `scripts/test_compare_block_timeline.py`, `scripts/test_compare_chains.py`,
  `scripts/test_stock_equivalence.sh`.

### Changed

- **Daemons' stdout is discarded by default.** `general.daemon_stdout:
  discard | keep` (default `discard`) and `run_sim.sh --daemon-stdout
  keep|discard` choose; the run records the effective mode. The stdout is a
  strict subset of `bitmonero.log` (32 GB of the replica run's 121 GB, 131 GB
  of the 3k run). Daemons launch through a generated wrapper script
  `<scripts_dir>/<binary>-quiet` (`exec "$@" >/dev/null`), so Shadow's files
  are now `<binary>-quiet.<id>.stdout` (empty) and `<binary>-quiet.<id>.stderr`.
  `native_mining_check.py`, `native_daa_analysis.py` and
  `selfish_mining_analysis.py` read `daemon_logs/monero-<host>/bitmonero.log`
  through the new `scripts/daemon_output.py`, with the old
  `monerod*.stdout` as fallback; `python -m scripts.daemon_output hosts|cat`
  does the same for shell scripts. The SoP study's campaign drivers read the
  daemon logs the same way, so its configs use the default.
  Under `discard`, `run_sim.sh` warns when
  `daemon_defaults.max-log-file-size` is not 0 (monerod rotates
  `bitmonero.log` and only that file is archived). After generation it checks
  that every wrapped daemon binary exists and is executable, because Shadow
  validates only the wrapper. Analyses read a live run's logs from the daemon
  data dir named in `run_env.sh`.
  Checked on quickstart (15 daemons): with `discard` (run
  `20261109_063840_quickstart`) the daemons wrote 0 bytes of stdout and
  270 MB of `bitmonero.log`; with `keep` (run
  `20261109_061625_quickstart`) 152 MB of stdout beside 269 MB of log. Both
  runs give the same smoke metrics as the run before the change. A run with
  peer turnover (`20261109_065130_quickstart`) started 55 daemon sessions on
  4 hosts through the wrapper, each stopping cleanly.

- **`run_sim.sh` uses `--bootfast` by default.** Fast monero process starts
  (each ~0.4 instead of ~16 wall-s, nothing else in the simulation changed)
  no longer need the flag; `--no-bootfast` restores Shadow's default clock
  for one run, `--allfast` is unchanged, and `--bootfast` is still accepted.
  With a Shadow older than v0.2.5 the implied default falls back to the
  default clock with a warning; an explicit `--bootfast` is still an error.
  Every run now records its clock mode in `source_state.txt` (`clock_mode:`)
  and `shadow_output/run_env.sh` (`MONEROSIM_CLOCK_MODE`), so runs made
  before and after this change can be told apart. `--ksm` stays opt-in.
  Test: `scripts/test_clock_mode.sh`.
- **Research moved out of the core folders into `studies/`**
  (`docs/20261101_repo_reorganization.md`). The two research branches,
  `sop-research` and `feat/spy-relay-log`, are merged into main. Each study's
  files now live in its own folder: `studies/sop/` (Share-or-Perish),
  `studies/antiproxy/` (spy and proxy nodes) and `studies/eclipse/`
  (closed). `studies/MOVES.tsv` maps every moved file, old path to new. Paths
  to change in your own configs and commands:
  - `test_configs/matrix/` is now `studies/sop/configs/matrix/`. SoP's own
    configs (`selfish_micro_sop*`, `selfish_n40_sop`, `sop_*`, `pop_*`,
    `dev_snapshot_sop_smoke`, `selfish_long`, `selfish_micro_honest`) are now
    in `studies/sop/configs/`, and `data/` is now `studies/sop/data/`.
  - `scripts/sop_*.py` (except `sop_policy.py` and `sop_health_check.py`,
    which core uses), `scripts/selfish_mining/`, `make_sop_scale_base.py`
    and `gml_add_slow_nodes.py` are now in `studies/sop/scripts/`. Their
    modules changed with them: `scripts.sop_rl` is now
    `studies.sop.scripts.sop_rl`; run them as
    `python3 -m studies.sop.scripts.<name>` from the repo root.
    `test_configs/matrix/pipeline_smoke.yaml`, the matrix runner's own smoke,
    stays.
  - `test_configs/x0/` is now `studies/antiproxy/configs/x0/`;
    `analysis/spy/` is now `studies/antiproxy/analysis/spy/`;
    `docs/spy_journal/` is now `studies/antiproxy/docs/spy_journal/`.
    `analysis/mainnet/` stays, except the study's monitor tools
    (`collect_monitors.sh`, `monitor_series.py`, `pull_observer.sh`), now in
    `studies/antiproxy/analysis/mainnet/`.
  - `test_configs/eclipse_*.scenario.yaml` are now in `studies/eclipse/configs/`.
  - Agents did not move. `agents.selfish_miner`, `agents.selfish_bridge`,
    `agents.eclipse_*` and `agents.spy_*` keep their module names, so configs
    that name them need no change. The core selfish-mining configs
    (`selfish_micro.yaml`, `selfish_sweep/`, `selfish_phase2-4/`, ...) stay
    in `test_configs/`.
- **One patch list, `patches/series`.** `setup.sh --sim-binary`, `update.sh`,
  `setup.sh --help` and run_sim.sh's capability gate all read it. Study
  patches moved to `studies/<study>/patches/`. `monerod-sim` is now 15 patches:
  the core five, SoP's PoP patch and nine of the antiproxy study's ten, each
  flag-gated. The tenth, id-consistency, is listed but commented out: it
  includes a header that the patch does not contain, so it does not compile.
  `update.sh` used to rebuild `monerod-sim` from only 2 patches and with other
  cmake flags; it now builds what `setup.sh` builds. Rebuild with
  `./setup.sh --sim-binary`.
- **BREAKING: `run_sim.sh` refuses a mismatched `monerod-sim`.** Every
  existing install fails this check until rebuilt with
  `./setup.sh --sim-binary`. When a config needs
  `monerod-sim` (or its `monerod-hf` alias), the patches recorded in
  `~/.monerosim/bin/monerod-sim.provenance` must match `patches/series`, by
  sha256 and order. `MONEROSIM_SKIP_PROVENANCE_CHECK=1` runs it anyway. A
  binary the config names by path only gets a warning.
- **Each run archive records its source state** in `source_state.txt`: the
  checkout's commit, and whether tracked files had uncommitted changes (listed
  when they did).
- **`CLAUDE.md` files are tracked.** There is a root `CLAUDE.md`, and each
  study has its own `CLAUDE.md` and a `STATUS.md`, the one place its current
  findings are stated. `CLAUDE.local.md` stays local. **Before pulling this
  into a checkout that has its own (ignored) `CLAUDE.md`, rename it:
  `mv CLAUDE.md CLAUDE.local.md`** (and the same for any
  `studies/*/CLAUDE.md`). Git replaces an ignored file with the tracked one on
  pull or checkout, without a warning.

### Fixed

- **Golden-file tests failed outside a Python 3.12 venv or under `/tmp`**
  (`tests/orchestrator_{native,quickstart,smoke,selfish}.rs`). The goldens
  embedded the venv's `python3.12` site-packages path, so a checkout whose venv
  uses another Python (Ubuntu 22.04 ships 3.10) or has no venv failed all four,
  and a checkout under `/tmp/<dir>/` had its repo path turned into `TMPDIR/...`
  before the repo-root replacement could match. The five copies of the
  normalizer are now one helper, `tests/common/mod.rs` (tested in
  `tests/golden_normalize.rs`), which replaces the repo root first and masks the
  Python version as `python3.X`.

## [0.4.0] — 2026-10-24

Faster, leaner and larger runs, plus native mining. Shadow now gets every free
physical core (on a two-socket box it used only half) and concurrent runs no
longer share CPUs. The opt-in `--bootfast`/`--allfast` cut a relay's monerod
start from 16.1 s to 0.43 s (a 70-host run: 1106 s -> 93 s of Shadow wall time),
and the opt-in `--ksm` stores each node's identical RandomX cache once (1k nodes:
30 GB instead of 305 GB). Scale-ladder configs reach 4000 nodes, and agents no
longer deadlock Shadow on a blocking file lock. New simulation features: native
mining (`general.mining.mode: native`, on a `monerod-sim` built from the vendored
`patches/`), mainnet tail emission, chain-snapshot preloads and a lock-free
per-writer transaction ledger. The selfish-mining, eclipse and spy research
tooling is included as well.

### Upgrading from 0.3.1

- **Rebuild the binaries.** This release pins Shadow fork `v0.2.5` (0.3.1 pinned
  `v0.2.4`), and `run_sim.sh` exits when the installed Shadow does not match
  `shadowformonero.pin`. Run `./update.sh --all --rebuild`; add `--sim-binary` if
  you use native mining, tail emission or the hard-fork schedule (it builds
  `monerod-sim`). `monero.pin` stays at `v0.18.5.1`.
- **Host floors.** cmake >= 3.18.4 and kernel >= 5.10 are now required:
  `setup.sh` gates cmake and warns on the kernel, and `run_sim.sh` refuses an
  older kernel. `scripts/check_host.sh` checks a host before you clone.
- **Transaction ledger.** During a run, transactions are written to
  `shared/transactions/<agent_id>.jsonl`, one file per writer. Archives still
  contain `transaction_registry/transactions.json`, so only tools that read the
  live shared directory mid-run need changes.
- **`memory_samples.csv` columns changed.** It now records PSS in MB for the run's
  own process tree, by category (`shadow_mb`, `daemon_mb`, `wallet_mb`,
  `agents_mb`, ...; full list under Changed). Scripts that parse the old columns
  need updating.

### Added
- **Proxy spy agent** (`agents.spy_proxy`, variant P): a simulation-only
  Levin front-end that proxies a backend monerod's real chain state and
  reproduces documented proxy fingerprints (peer-id mismatch on ping, support-flag
  presence, fleet+backend peer list, dial budget), for the mainnet-replica spy
  class and stage-3 privacy measurements. Shared responder gained optional
  `ping_peer_id`/`support_flags` (`agents.eclipse_injector`). Tests in
  `agents/test_spy_proxy.py`.

- **Chain-snapshot difficulty preload for native mining** (`general.mining.chain_snapshot:
  off | auto | <preset name or path>`, default `off`, native mode only): grafts a
  pre-mined chain — already at the target equilibrium difficulty with a full
  720-block DAA window — onto every node before Shadow starts, skipping the
  ~24h cold-start warm-up a fresh regtest chain otherwise needs. A run
  preloads only when its config says so (`auto`, a preset name, or a path):
  with `auto` as the default, a committed 10 h/s preset would have silently
  started every legacy 10 h/s config at height 336. `auto` is a
  soft mode: with no matching preset it warns and continues without a
  snapshot rather than erroring (several matches, or an explicit preset
  name/path that's missing or mismatched, are still hard errors); YAML
  booleans are accepted as aliases (`false` == `off`, `true` == `auto`).
  `patches/monero-sim-mining.patch` gained a generation-only
  `--sim-timestamp-offset <seconds>` flag (mined block templates timestamped
  `now - offset`, so a snapshot's tip can land safely before a consumer run's
  Shadow epoch; the offset is also applied on the cached-template refresh path,
  which at first shifted only the first ~2 blocks);
  `scripts/chain_snapshot.py` exports a generator run's chain
  into a git-trackable preset (`blocks.jsonl.gz` + `manifest.json`) and
  materializes a machine-local LMDB template cache from one (real PoW
  re-verified via `submit_block`), keyed by
  `sha256(D0, monero_pin, hf_schedule, network_id, height)`;
  `src/utils/chain_snapshot.rs` resolves/preflights/copies at config-generation
  time. `test_configs/preload_chain.scenario.yaml` is the generator recipe
  (machinery only — the real preset + committed blobs are a follow-up).
  See `docs/CHAIN_SNAPSHOT.md`.
- **`analysis/topology_metrics.py`** (Gap G1): stage-2 validation metrics
  for the mainnet-replica scenario, computed on connection-graph snapshots
  sampled from monitor-level daemon logs (reusing `conn_matrix.py`'s
  connection-token regex and host loader) and observer
  `peerlist_dump.jsonl` files. Reports outbound-degree class shares
  (absolute and N-scaled thresholds), connection share of the top 13.2% of
  nodes, hub coverage and hub-neighbour overlap, degree assortativity,
  modularity (networkx, when importable), inbound connections per reachable
  honest node, and spy share of honest inbound/outbound slots and of
  peerlist entries, against the literature targets in
  `docs/20260923_mainnet_topology_literature.md`. Markdown table to stdout
  plus `--json`; `analysis/README.md` documents usage;
  `analysis/test_topology_metrics.py` covers every metric against a
  hand-built graph fixture plus a log-parser smoke test.
- **Mainnet observation tools** (`analysis/mainnet/`): measure the live
  Monero mainnet with the same metrics used on the simulator, for stage-2
  replica validation (`docs/superpowers/specs/2026-09-23-mainnet-replica-design.md`).
  `poll_node.py` polls a monerod's RPC (`get_info`/`get_connections`/
  `/get_peer_list`) into daily, gzip-rolled-over JSONL, state-free and safe
  under `systemd-run --user` for a week. `crawl.py` is a BFS crawler that
  Levin-handshakes real mainnet peers (`agents/levin_lib.py`, extended with
  initiator request/response helpers and peerlist/network-address parsing)
  and records reachability, RTT, peer_id, top height, support-flags
  presence and the peerlist-adjacency graph. `enrich_asn.py` does bulk
  ASN/country lookup via Team Cymru's whois, cached on disk. `summarize.py`
  turns a crawl+poll+ban-list+ASN dataset into `report.md`/`report.json`:
  reachable count, three-way spy-label overlap (ban list / peer-ID mismatch
  / absent support flags), spy and honest /24-ASN-country concentration, our
  node's connection/spy-slot shares over time, poll-derived
  connection-duration distribution, and crawl degree/hub-coverage stats —
  the mainnet counterparts of the replica spec's §6 table. Validated live:
  a bad default `top_version` in the handshake (not the current hard-fork
  version) made every real mainnet node look like a "genesis trick" spy
  decoy (0/200 reachable); fixed by fetching `hard_fork_info` (148/200
  reachable after the fix). Tests in `test_mainnet_tools.py` run with no
  network access.
- **Per-agent `turnover` override** (Gap G2): a per-agent `turnover: true|false`
  key (`AgentConfig::turnover`) overrides `general.turnover`'s default sampling
  for that agent. `true` forces the agent's daemon into the offline/online
  turnover cycle regardless of `fraction` — including nodes that pin
  `hide-my-port: false` (normally exempt as an always-reachable hub) — so a
  "medium" reachability class can be pinned reachable yet still cycle.
  `false` always excludes it, `fraction` notwithstanding. Miners and seed
  nodes stay always-on either way. Unset preserves prior behaviour
  (`src/agent/user_agents.rs`, `compute_turnover_set`).
- **Honest prefix sharing** (gap G5, `network.distribution.prefix_sharing:
  {fraction, per_prefix}`): co-locates a fraction of eligible honest daemons
  (non-miner, non-seed, unpinned) onto shared GML nodes — `per_prefix` per
  node, inside their region — so mainnet's BGP-prefix concentration
  (Kirschner 2026 / S11: 12% of prefixes hold 55% of nodes) is reproducible
  under monerod's `/24` outbound dedup. Runs after the base distribution and
  before per-agent `topology_node` pins, which always win.
  `src/topology/prefix_sharing.rs`; `seeded_hash`/`finalize_hash` factored
  into `src/utils/seeded_hash.rs` (shared with the other seeded selections in
  `src/agent/user_agents.rs`). Absent config = unchanged behavior.

- **`general.emission: {mode: tail, from_height: auto|<H>}`**: mainnet's tail
  emission (flat 0.6 XMR base reward) from block H on. New
  `patches/monero-sim-tail-emission.patch` (`--sim-tail-emission-height`,
  built into monerod-sim) switches the reward inside `get_block_reward`, so
  coinbase validation, block-template filling and the dynamic fee all follow
  (fees drop ~60× to mainnet's ~20 nanoXMR/byte). Consensus-relevant: the
  generator injects the same height into every daemon and runs them all on
  monerod-sim; refused together with cuprate nodes. `auto` = enough ~35 XMR
  blocks to fund every user; with a chain snapshot, `auto` counts from the snapshot
  tip (its coinbases belong to the generator run's wallets), e.g. h50 + 20 users ->
  height 1595, and a literal height at or below the tip warns. Requires
  `./setup.sh --sim-binary`. See
  docs/TAIL_EMISSION.md.
- **`run_sim.sh --bootfast` / `--allfast`**: fast monero process starts. Every
  monerod / monero-wallet-rpc start spent ~16 of its ~17 wall-s in monero's
  `get_ticks_per_ns()` static initializer, which spins on the clock until 100 ms
  of simulated time pass: 10 million reads at Shadow's 10 ns each.
  `--bootfast` charges 1 µs for each read in a row past the 10,000th; any other
  syscall restarts the count (normal operation: at most a few hundred in a row),
  so nothing else changes. `--allfast` charges every read 1 µs. Both: relay
  start 16.1 → 0.43 s, a 70-host run's Shadow wall time 1106 → 93 s. Neither is
  the default. Plain-language explanation: `docs/explain_clock_mods.md`.
  Config equivalents under `performance:`: `unblocked_vdso_busy_threshold` /
  `unblocked_vdso_busy_latency` (`--bootfast`) and `unblocked_vdso_latency`
  (`--allfast`). `--bootfast` needs **shadowformonero v0.2.5** (pin bumped; adds
  `experimental.unblocked_vdso_busy_threshold` / `_latency`); run_sim.sh checks.
  `scripts/selfish_matrix.py` takes `bootfast: true` in a matrix spec (or
  `--bootfast` on its command line), like `ksm`.
  Investigation, clock-read measurements and scripts:
  `docs/20261003_startup_cost.md`, `analysis/startup_cost/`.
- **`patches/monero-sim-selfish-relay.patch`** (`--sim-relay-alt-blocks`, off by
  default, sim-only): makes a daemon relay a **locally-submitted** block that was
  accepted only as an equal-height alternative, which stock monerod drops silently.
  Blocks received over P2P are never re-relayed through this path, so the change
  cannot cascade. Enables γ>0 selfish-mining experiments; wired per-agent via
  `daemon_options: {sim-relay-alt-blocks: true}` and gated at preflight so a config
  that needs it cannot run against a binary without it. Measured result: it does
  **not** lift γ (`docs/SELFISH_MINING.md` §9).
- **Per-agent topology placement**: `topology_node: <gml node id>` pins an agent to
  a chosen GML vertex (`src/topology/placement.rs`).
- **Eclipse-attack reproduction (Nyx/Moros)**: replication of Shi et al., "Are
  Unreachable Nodes Truly Safe? Fully Eclipsing Monero's P2P Network" (CCS 2026).
  py-Levin fake-peer and trash-injector attackers (`agents/eclipse_fakepeer.py`,
  `agents/eclipse_injector.py`, `agents/levin_lib.py`), the eclipse monitor/probe
  agents, the `test_configs/eclipse_*.scenario.yaml` scenarios (54 to ~2,200 hosts)
  and the analysis harness + derived per-run metrics under `analysis/eclipse/`.
  Eclipse-at-birth measured 12/12 at 126 and 963 nodes; write-up in
  `docs/eclipse_reproduction.md`. Raw run artifacts live outside the repo
  (`~/basement_monerosim/20260917_eclipse_reproduction/`).
- **`patches/monero-sim-peerlist-dump.patch`** (`--peerlist-dump-file`, off by
  default, measurement only): monerod appends a JSONL snapshot of its own
  white+gray peer list every 30 s, off the simulated network, because Shadow's
  simulated TCP stalls the large un-chunked `get_peer_list` RPC response.
  `./setup.sh --sim-binary` (`--hardfork` is a synonym) applies every vendored
  patch into the single `monerod-sim` build, with a per-patch tripwire and
  provenance; the primary `monerod` stays vanilla. With `--sim-binary`, setup's
  optional test simulation is `test_configs/native_micro.yaml` (2 miners at 20 +
  5 h/s, real RandomX, 2 stock relays validating the PoW, 3 h simulated) instead
  of the quickstart. The eclipse scenarios run only their dumping nodes on
  `monerod-hf` (the `monerod-sim` alias). Rationale
  in `docs/PEERLIST_DUMP_PATCH.md`.
- `gml_processing/5000_nodes_caida_with_loops.gml`: regenerated 5,000-node CAIDA
  topology (AS 0-4999) for >1,200-host runs.
- **Full-scale fake-peer Nyx result committed**: `analysis/eclipse/results/
  20260916_215526_nyx_onboardfirst/` (metrics + write-up) — 2,220 hosts, an
  *established* unreachable victim taken to **12/12** (first full eclipse at 633 min,
  seeds/miners displaced at 146 min, steady-state mean 11.45/12). Real-node Nyx at
  the same scale plateaus at 7/12; port diversity is what flips graylist
  domination. The run had previously existed only outside the repo.

- **Per-agent topology placement**: the `topology_node: <gml node id>` agent
  attribute pins an agent to a specific GML topology node, overriding index-based
  distribution (`src/topology/placement.rs`). Requires a GML topology; validated
  against the GML node ids; co-location allowed. Enables γ-vs-network-position
  selfish-mining experiments (the placement lever phase 2 lacked). See
  `docs/superpowers/specs/2026-09-13-per-agent-topology-placement-design.md`.

- **Native mining (opt-in)**: `general.mining.mode: native` makes miners run
  `monerod-sim`, whose miner thread mines with real RandomX throttled by
  `--sim-hash-interval-ms` (patches/monero-sim-mining.patch, plus
  `--sim-rx-full-dataset` by default for the full-speed RandomX dataset);
  monerod's own difficulty algorithm drives block timing and `hashrate` is
  read as literal hashes/second (not a weight, as in `generateblocks` mode).
  Fractional rates (e.g. `4.5`) are accepted; the interval is whole milliseconds,
  so a rate more than 2 % from `1000/round(1000/H)` is rejected at validation
  (also in the AI-config validator). Validators need no patch. Default stays
  `generateblocks`.
  See `docs/NATIVE_MINING.md`.
  Validated at 300 nodes over 10 sim-hours with a 200 h/s miner joining at
  4h: difficulty follows monerod's own window formula within 6% at every
  checkpoint, late-joiner share 65.2% vs 66.7% expected, 0 PoW rejections
  (`docs/NATIVE_MINING.md` §7).
  **Change:** `./setup.sh --hardfork` now builds `monerod-sim` (hard-fork +
  mining patches) and installs `monerod-hf` as a symlink alias; `--sim-binary`
  is the new spelling. `setup.sh` removes the `monerod-sim` slot before copying
  (`cp -f` through a symlink would overwrite its target), then points the
  `monerod-hf` symlink at it. `update.sh --sim-binary` (`--hardfork` is a synonym)
  rebuilds `monerod-sim`; `run_sim.sh` preflight probes `monerod-sim` (falling
  back to `monerod-hf`) for the hard-fork-schedule and/or native-mining flags the
  config actually needs.
  AI config generator: understands `general.mining.mode: native` (literal
  hashes/second, mirror guards, worked example); request extras via
  `AI_CONFIG_REQUEST_EXTRAS` (e.g. z.ai GLM thinking off; a malformed value
  prints an error and exits 1, not a traceback); Ollama-only body
  fields sent only to local endpoints.

- Selfish-mining apparatus (phase 1): an offline attacker miner + connected
  bridge + `SelfishMinerAgent` running Eyal-Sirer withholding over stock RPCs
  (no daemon patch); `scripts/selfish_mining_analysis.py` measures attacker
  revenue share vs the gamma=0 theory curve. See docs/SELFISH_MINING.md.

- Selfish-mining apparatus (phase 2): the attacker now floods a release to
  **every** bridge in a comma-separated `bridges` list (`bridge_agent` remains
  a one-element alias), which lifts gamma above the phase-1 single-bridge
  baseline by fan-out/connectivity rather than topology position (monerosim
  has no per-agent position control). `SelfishStrategy.update` gained
  `forward_to`, letting a strategy withhold the honest lead from the offline
  miner so it stays on a non-longest private branch (`honest`/`eyal_sirer`
  keep `forward_to=None`, unchanged); three stubborn variants use it:
  `trail_stubborn` (holds while behind by at most `trail_depth`),
  `equal_fork_stubborn` (never concedes straight out of a tie), and
  `lead_stubborn` (reveals only to the honest tip on the override step,
  keeping the top block hidden). `scripts/selfish_mining_analysis.py` now
  reports realized gamma, num ties, and revenue vs the Eyal-Sirer theory
  curve at that measured gamma, not just at gamma=0. New sweep/stubborn
  configs: `test_configs/selfish_phase2/fanout_{1,3,6}.yaml` and
  `stub_{trail,equalfork,lead}.yaml` (alpha=0.4, 3 miners + 12 relays so
  gamma is measurable). See docs/SELFISH_MINING.md §8.
- **Pinned-path guard** (`run_sim.sh`, `check_pinned_paths`): an explicit
  `general.shared_dir` / `general.daemon_data_dir` in the YAML (or a pre-set
  `MONEROSIM_SHARED_DIR` / `MONEROSIM_DAEMON_DATA_DIR`) opts a run out of the
  per-run `/tmp/monerosim-<run_id>/` isolation — the generator wipes that
  shared dir, and the archive/cleanup steps carry off and delete whatever
  is in it — but nothing said so at launch. Now: a loud warning whenever a
  path is pinned, and a refusal (before anything is created under `/tmp`)
  when the pinned path already holds another run's registry or `monero-*`
  dirs, unless `--allow-shared-paths` is passed. Other users' dirs were
  already protected by the generator's uid guard; this protects the
  caller's own concurrent runs. Helper `run_sim_helpers.py pinned-paths`;
  test `scripts/test_pinned_paths.sh`.
- **`scripts/compress_archives.sh`**: gzips finished runs' `daemon_logs/<node>/bitmonero.log`
  (and rotated `bitmonero.log-*`) in place, losing nothing. With no arguments it
  covers every run under the archive base and skips live runs; `--peerlist-dumps`
  also compresses eclipse peer-list dumps; `--dry-run` only reports. A log-level-1
  relay log measured 86 MB -> 6.2 MB; on one box the eleven finished eclipse runs
  held ~870 GB of plain daemon logs. `analysis/eclipse/analyze_peerlist_dumps.py`
  now finds `peerlist_dump.jsonl.gz` too (it could already read them). Archiving
  now keeps each node's dump as `daemon_logs/<node>/peerlist_dump.jsonl` (it used
  to be deleted with the daemon data dir), and the analyser reads that archived
  layout or a raw run tree. Tests `scripts/test_compress_archives.py`,
  `scripts/test_peerlist_dump_layouts.py`.
  Also compresses `shadow.data/hosts/<host>/monerod*.stdout`: monerod's console
  log, the same lines as `bitmonero.log` in a shorter format, ~127 MB per relay
  (140 GB in a 2232-host 50 h eclipse run); agents' stdout stays plain.
  `selfish_mining_analysis.py` and `native_daa_analysis.py` read `.gz` stdout;
  `native_mining_check.py` (left unchanged) does not, so run it before
  compressing. gzip -6 measured 67-79 MB/s per job on these logs (`--jobs N`,
  default 8).
- **`scripts/prune_archives.sh` recognises eclipse runs** (`eclipse_metrics.jsonl`,
  any `daemon_logs/*/peerlist_dump.jsonl`, or `agents.eclipse_*` in
  `shadow_agents.yaml`) and compresses them with `compress_archives.sh
  --peerlist-dumps` instead of deleting. Before, it skipped them for lacking
  `summary.txt` (eclipse configs have no simulation-monitor, which is what writes
  it), and `--force` would have kept only `monero-miner-001`'s logs, deleting every
  other node's peer-list dump, the study's measurement data.
- **`run_sim.sh --ksm` and `scripts/ksm_check.sh`** (kernel same-page merging):
  `--ksm` re-execs the run through `scripts/ksm_exec.py` (`prctl PR_SET_MEMORY_MERGE`),
  so Shadow and every managed process are mergeable and each monerod's identical
  256 MB RandomX cache is stored once (1k-node rung: 30 GB vs 305 GB, no wall cost).
  Preflight fails if the re-exec did not happen and reports the kernel state; with
  merging disabled it warns with the exact `sudo` line and the run proceeds at ~10x
  the RAM. `scripts/ksm_check.sh` (also called by `setup.sh`) catches a scan rate too
  slow to keep up (`pages_to_scan` x 4 KB / `sleep_millisecs`; Ubuntu 6.8 defaults
  merge ~2 MB/s), prints the one-off and `/etc/tmpfiles.d` fixes, recommends 20000
  pages / 20 ms, and `--nodes N` prints the merge lag to expect. See
  `docs/PERFORMANCE_AND_SCALE.md`.
- **Scale ladder**: `scripts/run_scale_ladder.sh <out_dir> <rung.scenario.yaml>...`
  runs rungs smallest first and stops at the first failure or abort. It expands each
  rung on the box, sets `stop_time` = last user's activity start + 2 h (at least 8 h;
  `--max-stop` caps it), runs with `--bootfast --ksm`, and a RAM / swap / disk
  watchdog signals only the rung's own Shadow. Rungs: `test_configs/scale_ladder_256g/`
  (1000-4000 nodes for a 256 GB box, 1 user : 4 relays, users start one per 15 s and
  relays one per 10 s so start waves do not outrun KSM); `test_configs/scale_ladder/`
  (1k/2k/2.5k/3k, native mining, 5k-node GML); `test_configs/scale_ladder_box32/`
  (125-1000 nodes for a 32-thread box).
- **Fallback seeds are written into the expanded config.** In `general.fallback_seeds:
  auto` mode (or unset) scenario expansion (`scripts/scenario_parser.py`) appends any
  `monero-seed-001..006` the scenario did not declare, with the Rust injector's values
  (stock `monerod`, start 0-5 s), after calibration so no other value changes;
  `custom` and `off` add nothing. The injector stays for hand-written YAMLs, and
  `tests/fallback_seed_parity.rs` pins that both give the same `shadow_agents.yaml`.
  A new warning (`src/agent/fallback_seeds.rs`) fires when the seeds run stock
  `monerod` but none of the other agents' local daemons does (e.g. all run
  `monerod-sim`): stock seeds can reject a modified network's blocks. See
  `docs/SCENARIO_FORMAT.md`.
- **SoP run health check catches more failures** (`scripts/sop_health_check.py`,
  research tooling that `run_sim.sh` does not call): stale-id blocks
  (`Found block <id>` equal to the node's earlier `SIM-SoP: share <id>`), end-of-run
  chain splits (each node's final chain rebuilt from its log and compared by PoW; a
  `split_depth` above 3 marks the run failed), and `Sent invalid chain` lines. Agent
  tracebacks are counted in each host's `bash.*.stdout`/`.stderr`, and any one marks
  the run failed (`AGENT-TB n`). A 240 h SoP run had split for 3.3 sim-days and a
  stock attacker had raised on every tick, and both read "ok".
- **`scripts/check_host.sh`**: read-only host preflight, runnable before cloning
  (`ssh HOST 'bash -s' < scripts/check_host.sh`); separates hard blockers (kernel
  < 5.10, tested by issuing `pidfd_open(PIDFD_NONBLOCK)`) from quick fixes (cmake,
  python) and what `setup.sh` handles. The README now lists the cmake >= 3.18.4 and
  kernel >= 5.10 floors (Ubuntu 20.04 meets neither). `setup.sh` preflight gates
  cmake >= 3.18.4 and warns on an old kernel; `run_sim.sh` refuses kernel < 5.10
  (`MONEROSIM_SKIP_KERNEL_CHECK=1` overrides). Both failures used to surface late
  (a Shadow SIGABRT ~30 s into a run).
- **`scripts/native_daa_analysis.py`**: reads a finished native-mining run's miner
  stdout, builds the accepted chain (stale finds excluded, same-height races
  deduplicated, checked against `summary.txt`), splits it at a late joiner and checks
  LWMA equilibrium, cadence and share expectations; emits `blocks.csv`, `report.md`
  and an optional PNG. End difficulty and last-2h cadence are compared with theory
  from monerod's own DAA window (still filling in a 10 h run), not a fixed band, and
  the end-difficulty verdict passes within +/-25% of the target. Tests in
  `scripts/test_native_daa_analysis.py`.
- **`scripts/matrix_pairs.py`**: pairs the draws of a replicated matrix (e.g.
  `pop_sop2_h10` + `pop_sop2_h10_rep`) into one table per cell.

### Fixed

- **`topology_node` was silently ignored on script-only agents** (e.g.
  `agents.eclipse_fakepeer`): each one was still spread onto its own GML node,
  so a fake-peer fleet could not be packed into shared /24s. Script agents now
  honour the pin, validated like a daemon pin (the node must exist; pinning needs
  a GML topology). Agents pinned to one node share its AS and so its /24. A
  node's /24 has 245 addresses (`.10`-`.254`); pinning more script agents onto
  one node is now an error instead of quietly giving the overflow an unrelated
  address. The generator logs how many pinned script agents went onto how many
  nodes, and warns when another host shares a pinned node. **Behaviour change:**
  a config that already pins script agents now places them as written.

- **`scripts/smoke_test.sh` graded the wrong run whenever another run from the
  same checkout was live.** It picked the most recently modified directory
  under `archived_runs/`, so two smoke tests running at once graded the same run
  (seen 2026-10-02: both tests of each pair wrote the same run_id to the
  history), and a smoke test beside any other run (a sweep, an A/B arm) could
  grade that run instead. It also ignored `MONEROSIM_ARCHIVE_BASE`. `run_sim.sh`
  has a new `--run-dir-file <path>` option that writes the run's directory to
  `<path>` as soon as it is allocated; `smoke_test.sh` passes a temp file and
  grades exactly that directory. If `run_sim.sh` fails before creating one, the
  smoke test now exits with `run_sim.sh`'s code instead of grading some other
  run. Test: `scripts/test_smoke_run_dir.sh` (fails 5 of 7 checks on the old
  code).
- **Shadow used only 64 of this box's 128 physical cores (25% of the CPUs in
  htop), and concurrent runs stacked on the same 64.** With `parallelism: 0`
  (the default), Shadow counts physical cores by `topology/core_id`, which Linux
  numbers per socket, so a 2 x 64-core machine got 64 worker threads (Shadow's
  `count_physical_cores`, unfixed upstream). Each Shadow process also pins its
  workers, and the processes they run, to the lowest-numbered CPUs it may use,
  knowing nothing of other runs, so every concurrent run sat on CPUs 0-63 and
  socket 1 stayed idle. `run_sim.sh` now plans the CPUs itself
  (`run_sim_helpers.py cpu-plan`). It treats each set of hyperthread siblings
  as one core and skips cores that other live Shadow runs, of any user, have
  pinned. It then launches Shadow under `taskset` with the free cores, in NUMA
  order. For `parallelism: 0` it also passes `--parallelism <free cores>`,
  which overrides the YAML. An explicit `parallelism: N` takes N cores, which
  leaves the rest of the machine to later runs. `shadow_agents.yaml` is
  unchanged, so the golden files stay machine-independent. The concurrency
  preflight reports the plan in place of the old `nproc` sum. Measured on a
  ~240-host run confined to one socket: two workers per physical core were
  1.29x slower than one, so no mode ever exceeds one; the same run took 75-77
  min with 16, 32 or 64 workers. The gain from 128 versus
  64 physical cores on a large run is not measured yet. The old "~63-core
  algorithmic ceiling" was very likely this bug. Running several simulations
  at once: set `parallelism` in each config (docs/CONFIGURATION.md). A run
  reserves at most one core per simulated host (Shadow's own worker cap), so
  the quickstart takes 18 cores, not every free one. It is also always
  launched under `taskset` unless it takes the whole machine: before that,
  a run started alone showed other launches nothing until Shadow had built
  its hosts and pinned its workers. And planning plus launching now happens
  under one lock for the whole box (`/tmp/monerosim.cpu-plan.lock`, any user,
  any checkout), held until the new Shadow is visible: two quickstarts started
  20 s apart from one checkout got the same 18 CPUs, because cargo's build lock
  released both onto the launch within 6 ms of each other after a rebuild.
  `MONEROSIM_SHADOW_CPU_PINNING=0` skips the plan and `taskset` and starts Shadow
  with `--use-cpu-pinning false` (worker count as configured), for many small
  concurrent runs that would otherwise stack on the same CPUs; each run records
  its CPU decision in `shadow_output/cpu_plan.txt`.
- **Eclipse probe dumps failed `gzip -d` ("unexpected end of file", issue #11).**
  `agents/eclipse_probe.py` held one gzip stream open for the whole run and only
  flushed it; the probe is always killed from outside, so the gzip trailer was never
  written (`zcat` still read every record). The probe now writes plain JSONL (one
  unbuffered append per record) and `run_sim.sh` compresses each file once at
  archive time (`compress_probe_dumps`), keeping the `raw_<id>.jsonl.gz` names at
  better-than-before compression (1.05 MB for a 27 MB target dump).
- **Eclipse fake-peer/injector memory growth.** Both agents ran a thread per inbound
  connection and re-parsed the whole agent registry on every handshake (the injector
  with no cache, the fake peer with an unlocked 30 s cache). With a dial-all fleet this
  allocation churn grew every process for the whole attack; the 2026-09-28 50 h run
  OOM-killed the box. They now serve all ports from one selector-loop thread
  (`serve_ports`, `levin_lib.pop_bucket`) with a locked 30 s `RegistryCache`: at
  1/10 scale 2 threads and a flat 19 MB per fake peer (was 11-42 threads, growing),
  with identical attacker-side behaviour.
- **`memory_samples.csv` could not attribute memory.** It summed RSS over every
  process of the user (other runs included), double-counting Shadow's shared memory
  (6.7 TB "total" on a 1 TB box). It now records PSS over the run's own process tree.
- **`process_threads` was misused and misdocumented.** It sizes the thread pools
  inside every simulated daemon (monerod `--max-concurrency`/`--prep-blocks-threads`,
  cuprated pools) -- not Shadow's worker threads (`parallelism`), not wallet-rpc.
  The eclipse templates set it to 48-128 as if it were a CPU cap and the quickstart
  and 8 other configs to 0 (host-core-sized pools in every node); all now use 2, and
  the docs agree the default is 1. A 192-vs-2 A/B showed no memory effect.

- **Crashed and `--no-clean` runs' raw data was deleted by the next launch.**
  `run_sim.sh` started every run by sweeping `/tmp/monerosim-*/` dirs whose
  `.owner_pid` was dead, as crash cleanup — but a finished `--no-clean` run
  looks identical (its `run_sim.sh` has exited), and a crashed run's dir is
  exactly where its `bitmonero.log`s, peer-list dumps and `shared/` still
  are, since none of that reached `archived_runs/`. The launch sweep now
  deletes nothing: it reports each dead-owner dir with its size and why it
  is there (`kept by --no-clean` via a new `.keep` marker written at the
  end of a `--no-clean` run, or `crashed/killed run`). Reclaiming space is
  an explicit step, `scripts/sweep_stale_runs.sh` (dry-run by default,
  `--delete` to act, `--include-kept` to widen; live, `.keep` and unowned
  dirs are never touched). A bare `monerosim --config` now leaves a
  `.generated_by` breadcrumb in the namespace it mints for itself (it
  writes no `.owner_pid` — the generator is gone the moment it exits), so
  those show up as reclaimable rather than "unknown"; one that holds daemon
  data (a sim run by hand against it) is treated like a kept dir. Test:
  `scripts/test_sweep_stale_runs.sh`.

- **Eclipse sidecars were deleted instead of archived.** `run_sim.sh`'s
  archive step is an allow-list (registry JSON, wallets, ringdbs, monitoring,
  daemon logs, peer-list dumps); anything else in the per-run shared dir went
  down with `cleanup_tmp_monero --full`. That silently dropped
  `eclipse_metrics.jsonl` (`agents.eclipse_monitor`) and `raw_probe/*.jsonl.gz`
  (`agents.eclipse_probe`) from every archived eclipse run — the only way to
  keep them was `--no-clean --no-archive` plus a manual copy out of `/tmp`.
  `eclipse_metrics.jsonl` now lands at the run-dir root (where the run index
  and `analysis/eclipse/analyze_run.py` look for it), and a new catch-all
  `archive_shared_leftovers` moves whatever is still in `shared/` into
  `archived_runs/<run_id>/shared/`, so a future agent type's output is
  preserved by default rather than lost until someone adds an archive line.
  Regression test: `scripts/test_archive_shared.sh` runs the real
  `archive_results()` against a fake layout.

- **BREAKING: seeded reachable/turnover/node-impl selections were contiguous id
  blocks, not a uniform sample.** `compute_node_impl_set`, `compute_unreachable_set`,
  and `compute_turnover_set` (`src/agent/user_agents.rs`) sorted candidate ids
  by the raw FNV-1a `seeded_hash` value and took a prefix. FNV-1a's high bits
  are dominated by an id's *leading* bytes, so the raw hash sorts ids into
  contiguous name/number blocks; a run with `--reachable 0.15` on
  `topo1k_supernodes` made exactly `relay-633..790` unreachable (not a random
  15%), and `mainnet_replica` put `medium-a` at 42/42 reachable and `medium-b`
  at 0/42. Fixed by running the hash through the existing splitmix64 finaliser
  (factored out of `seeded_unit` into `finalize_hash`) before sorting. Same
  seed still reproduces the same set, but **any prior run that used
  `reachable_fraction`/`reachable_by_role` < 1.0, `turnover`, or
  `node_implementations` will get a different (now correctly uniform)
  selection on re-run** — this is an intentional reshuffle, not a regression.
- **Bare binary invocations no longer default into a shared `/tmp` namespace.**
  With `MONEROSIM_SHARED_DIR` / `MONEROSIM_DAEMON_DATA_DIR` unset, the
  generator used to default `general.shared_dir` / `general.daemon_data_dir`
  to the fixed, unnamespaced `/tmp/monerosim_shared` / `/tmp` — a real hazard
  on a shared box (another user's `/tmp/monerosim_shared` from their own
  simulations sat at that exact path). It now mints one run id per process
  (`<UTC timestamp>_<config-file-stem>_<pid>`) and defaults to
  `/tmp/monerosim-<run id>` / `/tmp/monerosim-<run id>/shared`, the same
  per-run namespace shape `run_sim.sh` already sets up. Precedence unchanged:
  explicit config value > env var > this generated default. Belt-and-braces:
  `fix_permissions_recursive` / `remove_dir_with_permissions` now refuse
  (`PermissionDenied`) to chmod or `rm -rf` any existing directory not owned
  by the current uid, applied to the output dir, shared dir, and the
  `{daemon_data_dir}/monero-*` stale-cleanup loop. See
  `docs/20260721_per_run_tmp_namespacing.md` §6a.
- **`tx_analyzer` no longer defaults into that same fresh, empty per-process
  `/tmp` namespace, and now actually loads a finished run's data with no
  flags at all.** It used `monerosim::shared_dir()` /
  `default_daemon_data_dir()` as CLI defaults to locate a *finished* run's
  data; after the bare-binary fix above those functions mint a namespace no
  process ever wrote to, so the analyzer would silently look in an empty
  directory. It now resolves `--shared-dir` and the daemon log dir via the
  run-dir contract instead (new `src/run_dir.rs`, mirroring
  `scripts/run_dirs.py`): explicit flag > `--run-dir`/`$MONEROSIM_RUN_DIR`
  (else newest `archived_runs/<run_id>`)'s archived copy
  (`transaction_registry/`, `daemon_logs/` — what `run_sim.sh`'s own
  archiving leaves behind) > the live `shadow_output/run_env.sh` breadcrumb
  path *if it still exists* (a finished run has had it `rm -rf`'d) > a clear
  error naming both candidates tried. An exported `MONEROSIM_SHARED_DIR` /
  `MONEROSIM_DAEMON_DATA_DIR` that exists is honoured too (flag > exported dir >
  archived copy > live breadcrumb; a stale export is ignored), so the documented
  `export` workflow analyses the pinned dir, not the newest archived run. See
  `docs/20260721_per_run_tmp_namespacing.md` §6a.
- **Success criteria are tri-state and no longer misreport mining-only runs.**
  The monitor marked `transactions_created_broadcast` / `transactions_in_blocks`
  FAIL on any config without a transaction workload — 36 of 111 clean runs in the
  archive, every one of them a selfish-mining, eclipse or topology scenario that
  never had a transaction to send. Criteria may now be `true`, `false` or
  `"n/a"`, the verdict line reports `ALL APPLICABLE CHECKS PASSED`, and
  applicability is derived from whether the run has a wallet-bearing non-miner
  agent (erring toward evaluating, so a real failure can never be masked).
- **`blocks_propagated` was measuring the wrong thing.** It was
  `len(nodes_with_balance) > 0` — whether any wallet held a balance, not whether
  blocks propagated — so a mining run with no wallets failed it despite perfect
  propagation. The old check is renamed **`nodes_funded`**, and a real
  **`actual_blocks_propagated`** (at least two nodes synced above genesis) is
  added alongside. The `blocks_propagated` key is deliberately **not** reused, so
  a consumer reading it finds it absent on new runs instead of silently comparing
  funded-node counts against propagation results; it is still rendered for
  archived pre-2026-09-20 reports. Consumers updated: `run_sim_helpers.py`,
  `append_run_history.py`, `smoke_assertions.py`.
- Pure-script agents (script, no daemon/wallet) now honor their configured
  `start_time` instead of a hardcoded `6+2i` s, so late-joining attackers and
  monitors can be scheduled; unset falls back to the legacy formula. They are
  also spread across distinct GML nodes/subnets rather than all on node 0.
- A per-agent `rpc-bind-ip` in `daemon_options` no longer collides with the
  orchestrator's hardcoded flag (a node can bind `0.0.0.0`).
- AS numbers >= 1200 (GMLs with more than 1,200 nodes) mapped to loopback and
  CGNAT first octets, which Shadow's DNS rejects at init. The fallback now cycles
  the routable RIR octet tables and pins the third octet >= 1, so every AS gets
  its own routable /24 disjoint from the AS 0-1199 subnets. IPs for AS < 1200
  are unchanged (`gml_processing/AS_IP_ALLOCATION_NOTE.md`).
- Agents' shared-file locks (transactions.json, node registry, user/miner info, DNS
  records) no longer take a blocking `flock`. Under Shadow a blocking flock runs
  natively on the simulator's worker thread and deadlocks the whole simulation when
  the lock holder is a descheduled host — observed 2026-09-11 at sim-time 5h56m of a
  300-node native-mining run with `native_preemption: true` (gdb: one shadow-worker in
  `regularfile_flock`, 62 spinning). Locks now poll with `LOCK_NB` and sleep 50 ms
  between attempts (sleep yields simulated time), timing out after 120 s
  (`agents/file_locking.py`).
- **Preflight probed `~/.monerosim/bin`, not the daemons the config names**
  (`scripts/run_sim_helpers.py` `daemon_capabilities()`, `run_sim.sh`): a config
  pointing agents at its own patched build by path was hard-failed, and the only
  escape was an environment override that disabled the check entirely. Each
  distinct binary is now probed for the flags its own agents need (pure-script agents
  excluded; native miners probe `monerod-sim`); the version pin is enforced only for
  binaries we install. When the patched daemon is missing, the message names both
  `monerod-sim` and `monerod-hf` (missing, dangling symlink, not executable).
- **`run_sim.sh` could unmount another user's ramdisk.** `sweep_orphan_ramdisks`
  took a `/tmp/monerosim_ramdisk_*` mount with no open files for an orphan, but a
  non-root `lsof` cannot see other users' processes; mounts it does not own are skipped.
- **`SimulationMonitorAgent` ignored an explicit `shared_dir`**
  (`agents/simulation_monitor/agent.py`): it was never passed to `BaseAgent`, so the
  `MONEROSIM_SHARED_DIR` default replaced it. Harmless in real runs, wrong for callers
  and tests that pass the argument.
- **`peers:` pins to a daemon-less agent were accepted**
  (`src/topology/peer_connections.rs`):
  a wallet-only agent passed the check and the pinning node dialed a closed port
  forever. Only agents with a local daemon are pinnable now.
- Small `run_sim.sh` message fixes: the disk-shortfall tips name
  `scripts/sweep_stale_runs.sh` and list reclaimable dead-owner `/tmp` run dirs; the
  `--bootfast` preflight line says "past the 10,000th" read.

### Changed

- **RPC SSL is back to the stock default (`autodetect`):** the 2026-10-03 change that
  passed `--rpc-ssl=disabled` to every monerod and `--rpc-ssl=disabled
  --daemon-ssl=disabled` to every monero-wallet-rpc (`c77fe308`) is reverted.
  With SSL off, any plain-HTTP RPC reply over ~128 KiB never completes under
  Shadow; after the first transaction burst every wallet's `/getblocks.bin`
  reply crosses that size, the wallet times out and stops sending, so
  transaction load silently collapses (200-user A/B: 1,157-2,066 txs vs 3,027
  with SSL on; the 1k scale rung sent 2,685 vs 18,953). `autodetect` keeps the
  plain-`http://` Python agents working. Cost: ~1.1 wall-s more per process start.
  Net effect versus 0.3.1: none; 0.3.1 passed no `--rpc-ssl` flag and already used
  the stock default.
  Runs with no wallet traffic (e.g. the eclipse configs) can opt out with
  `rpc-ssl: disabled` (see `docs/CONFIGURATION.md`). Write-up and open Shadow
  questions: `docs/20261009_rpc_ssl_off_wallet_stall.md`. Results of runs made
  between 2026-10-03 and 2026-10-09 with wallets and transactions are suspect.
- **Corrected:** the sim-time-0 freeze with `model_unblocked_syscall_latency:
  false` (339e9431) is the `get_ticks_per_ns()` busy-wait never seeing time
  pass, not a "CPU-bound startup" (`docs/PERFORMANCE_AND_SCALE.md`).
- **`memory_samples.csv` columns (breaking for readers):** `timestamp, epoch, sim_s,
  shadow_mb, daemon_mb, wallet_mb, agents_mb, other_mb, total_mb, nprocs,
  ram_total_mb, avail_mb, used_pct, swap_used_mb` (PSS, MB).
- **Memory-stall warning:** when RAM stays nearly exhausted the live monitor (or the
  terminal, with `--no-monitor`) shows a warning, and a loud banner once the sim has
  also stalled (< 25% of its healthy pace); alerts go to `<run>/memory_alerts.log`
  and `check_sim.sh`. The run is never stopped.
- **Eclipse probe output during a run** is `shared/raw_probe/raw_<id>.jsonl` (plain);
  archived runs still contain `raw_<id>.jsonl.gz`.

- Transactions ledger is now one append-only `shared/transactions/<agent_id>.jsonl`
  per writer (fields unchanged plus `writer_id`, `seq`), with no file lock; the
  monitor and `tx_analyzer` read the directory and fall back to the old array; the
  archive still contains `transaction_registry/transactions.json` (materialized at
  archive time). Only tools that read `transactions.json` from the **live** shared
  directory during a run are affected.
- **Monero is built without Trezor/Ledger support** (`setup.sh`): both configure calls
  (vanilla monerod + monero-wallet-rpc, and the `monerod-sim` worktree) pass
  `-DUSE_DEVICE_TREZOR=OFF -DCMAKE_DISABLE_FIND_PACKAGE_HIDAPI=TRUE`. Hardware wallets
  cannot exist inside Shadow; Trezor pulled in the protobuf toolchain and ~20
  translation units, and Ledger support is gated on HIDAPI. No source patch; the built
  `monero-wallet-rpc` no longer links hidapi, libusb, udev or protobuf.

## [0.3.1] — 2026-09-05

- **Liveness check parity**: the bash resolver (`scripts/run_dir_lib.sh`)
  now treats a malformed start-time token in `.owner_pid` the same way the
  Python resolver does (existence-only fallback) instead of reporting the
  run dead; the user doc and design spec now describe the two-token
  `<pid> <starttime>` owner file and the start-time match that defeats
  pid reuse.
- **Acceptance test at scale**: `scripts/test_parallel_runs.sh [CONFIG] [N]` now
  launches N concurrent runs (and `--check CONFIG RUN_DIR...` re-asserts on
  finished ones), asserts equal block counts across runs and byte-identical
  chain snapshots when native preemption is off. Validated with three
  concurrent 105-agent runs (`test_configs/par100_6h.yaml`) plus a
  `--data-dir` run alongside them, then a batch covering the collision
  aborts, same-second launches, `--no-archive`/`--no-clean`, a
  cross-filesystem `--data-dir`, a custom archive base and the hard-fork,
  cuprate and turnover scenarios; see `docs/20260904_per_run_directories.md`.

## [0.3.0] — 2026-09-05

- **Per-run directories**: any number of `run_sim.sh` instances can now run
  concurrently from one checkout: each run gets its own
  `archived_runs/<run_id>/`, allocated before Shadow starts, instead of
  sharing `<checkout>/shadow.data` and `<checkout>/shadow_output`. Preflight
  reports other live runs on the box and reserves their projected disk
  growth. See `docs/20260904_per_run_directories.md`.
  **Breaking:** `--data-dir` now takes a base directory (the run's scratch
  data lands at `<base>/<run_id>/shadow.data`, then moves home unless
  `--no-archive`); `run_env.sh` moved from `<checkout>/shadow_output/` to
  `<run_dir>/shadow_output/`; analysers now write into
  `<run>/analysis_output/`; `run_sim_helpers.py config-summary` prints a
  sixth field (`parallelism`).

## [0.2.0] — 2026-06-27

_The v0.2.0 tag was re-cut on 2026-08-23 and also contains the July work below,
which had been listed as unreleased._

- **Full-codebase quality review**: `docs/20260711_code_quality_review.md` —
  AI-tell taxonomy, per-subsystem grades, prioritized fix list.
- **P0 fixes**: discarded print-loop side effect pinned all miner IPs to
  node 0's /24; `agent_registry.json` torn-read race between writer and
  readers; fabricated `t*0.9` significance fudge replaced with a real
  Student's t-test; structurally-~100% tx-relay fulfillment metric deleted
  (not derivable from logs) along with its phantom fallback fields;
  upgrade wizard emitting N+5 hosts for "N agents".
- **P1 fixes**: `start_here.sh` passing a rejected `--full-monero` flag;
  `post_run_analysis.sh` launching an analyzer without its required
  `--config`; `update.sh` missing RAM-capped build jobs and un-pinning
  setup.sh's ref pin; live geolocation lookups on simulated IPs replaced
  with a static placeholder; simulation-monitor metrics silently reading
  the wrong keys (always-0 counters, cycles miscounted as txs).
- Golden output-equivalence tests regenerated for `d21f971b`
  (max-connections-per-ip floor) — had been red since June.
- **P2 hygiene cleanup**: dead code removed, fallback chains hardened,
  parser fixes, and root-level doc/script hygiene (orphaned scripts
  deleted, stale session artifacts and config graveyard retired to
  `attic/`, CHANGELOG brought current).

- **`--reachable` knob** models mainnet's NAT-unreachable majority instead
  of the previous all-reachable default.
- **Peer turnover**: relays and users cycle offline/online during a run,
  with a `native_preemption` fix for the LMDB-resize livelock it exposed.
- **Turnover-robust Rucknium parser** — the prior xmrpeers-based parser
  crashed on restarted logs.
- **`max-connections-per-ip` floored at 4** and surfaced as a documented,
  overridable default (the old default-1 caused P2P reconnect loops at
  small/dense scale).
- **Network topology realism study**:
  [docs/20260620_network_topology_study.md](docs/20260620_network_topology_study.md)
  — reachability + turnover reproduce mainnet connection-duration stats.
- **Rucknium review response v2** — verified mechanisms, replication, and
  corrected scope.
- `setup.sh` prompts to reinstall when `shadowformonero` is stale or wrong.
- `run_sim.sh` gains `--no-archive` and `--no-clean` flags.

## [0.1.0] — 2026-05-12

**First public beta of monerosim.** Monerosim runs Monero network
simulations inside [Shadow](https://shadow.github.io/) using real
`monerod` and `monero-wallet-rpc` binaries. You write a YAML config
describing a network — miners, users, relays, topology, runtime —
and monerosim's Rust orchestrator generates the Shadow configuration
needed to execute it. Designed for protocol research, performance
benchmarking, and reproducible experiments at scales from a handful
of agents up to ~1000-node networks on a workstation.

### Highlights of this release

- **Full Monero protocol fidelity.** Real RandomX PoW is computed on
  every block; real ring signatures, real bulletproofs, real P2P
  propagation. The simulator runs `monerod` itself; only the cost of
  finding PoW is artificially lowered (regtest difficulty) so block
  arrivals are agent-rate-controlled rather than CPU-bound. See
  [docs/20260512_how_pow_works.md](docs/20260512_how_pow_works.md).

- **Realistic networks at scale.** CAIDA-based GML topologies with
  per-link bandwidth, latency, and packet loss; geographic IP
  allocation across 6 continents; batched agent spawning for large
  networks. The headline benchmark scenario runs 5 miners + 200
  users + 800 relays for 16 simulated hours.

- **Compact scenario format.** Write `user-{001..200}` and
  `start_time_stagger: auto` once instead of hand-rolling 200 agent
  blocks. See [docs/SCENARIO_FORMAT.md](docs/SCENARIO_FORMAT.md).

- **AI config generator.** Describe a scenario in natural language;
  the generator produces a valid YAML against a local Ollama-served
  Qwen3 model. See [docs/AI_CONFIG_GENERATOR.md](docs/AI_CONFIG_GENERATOR.md).

- **Calibrated safe defaults.** Per-machine RAM / core caps,
  auto-bumped `transaction_interval` based on user count and network
  size, and runtime guardrails warn before configurations that
  would overload the host.

- **End-to-end portability** verified on Ubuntu 24.04, Fedora 43,
  Debian 13, Rocky 10, and openSUSE 16. `setup.sh` auto-detects the
  package manager. See [PORTABILITY.md](PORTABILITY.md).

- **Live block-production telemetry.** `run_sim.sh`'s live monitor
  shows current block height, recent rate in min/block, time since
  the last block, and a single-line ASCII histogram of block-interval
  distribution accumulated across the run plus a sliding-window "last
  N blocks" view. Post-run, `summary.txt` gets the full mean/median/
  stdev/percentile-style breakdown plus a wider bucketed histogram.
  Both come from a new parser that reads the daemon log tail and
  dedupes by block height so reorg replays don't double-count.

- **Documented validity envelope.** The new
  [docs/20260512_how_pow_works.md](docs/20260512_how_pow_works.md)
  walks through how synthetic block production preserves real PoW
  while delegating producer election to the agent timer, and the
  README "Known limitations" now spells out what the simulator is
  validated for (protocol-level network research, with statistical
  evidence) and what it isn't (mining-economics research, reorg
  dynamics, mainnet-scale difficulty granularity).

### Install

```bash
git clone https://github.com/Fountain5405/monerosim.git
cd monerosim
./setup.sh                                # ~30-60 min build
./run_sim.sh --config test_configs/quickstart.yaml
```

`setup.sh` pins [shadowformonero](https://github.com/Fountain5405/shadowformonero)
(the Shadow fork carrying Monero-compatibility patches) to its matching
`v0.1.0` tag, so this monerosim release is reproducible from clone to result.

### Known limitations

This is a beta. Config schema and CLI flags may change on any 0.x.0
minor bump (patch bumps stay config-compatible). See the
[Known limitations](https://github.com/Fountain5405/monerosim#known-limitations)
section in the README for the full list — platform support
(glibc/Linux only; EL9 unsupported), resource appetite (16 GB RAM
minimum for real work), the `peer_mode: Dynamic`-is-tested caveat,
and the mid-cleanup `.unwrap()` density acknowledgement.

### For contributors

See [CONTRIBUTING.md](CONTRIBUTING.md) for the test-tier workflow
(orchestrator goldens / pytest / Shadow smoke), and `git log
v0.0.2..v0.1.0 -- :!CHANGELOG.md` if you want the
commit-by-commit detail of what landed in this release.

## v0.0.2 (2026-04-16)

Changes since v0.0.1 (2025-10-07). The section "Since last shared (Mar 11)"
highlights what changed after the project was shared externally.

### Key fix: transaction starvation in Shadow

Shadow is a discrete-event network simulator where all processes on the same
simulated host share a single real CPU thread, switching only at syscall
boundaries. Each user agent runs two processes on one host: `monerod` (daemon)
and `monero-wallet-rpc` (wallet). When one user broadcasts a transaction, it
propagates to every other daemon for verification — and Monero tx verification
is CPU-heavy (~140ms for CLSAG + Bulletproofs+). While a daemon is verifying,
the wallet on that same host is blocked from running.

This caused a "winner take all" failure: the first user to transact would
flood other daemons with verification work, starving their wallets of CPU time.
The wallets would time out (180s), and only one user would ever successfully
transact.

The fix has two parts:
1. **Stagger**: space out `activity_start_time` values so transaction
   generation is evenly distributed: `stagger = interval / num_users`.
   With 3 users and a 60s interval, users start 20s apart, producing one
   tx every 20s instead of three simultaneous txs.
2. **Calibration**: measure how fast this specific CPU can verify transactions
   (by benchmarking CLSAG and Bulletproofs+ natively), then enforce a minimum
   `transaction_interval` so the network is never asked to verify faster
   than the hardware can handle.

This is a **Shadow simulation artifact**, not a real Monero issue. On real
hardware each node has its own CPU. See `docs/shadow-tx-stagger.md` for the
full explanation.

### Since last shared (Mar 11)

#### Calibration system (new)
- **Native hardware calibration**: `python3 scripts/calibrate.py` runs Monero's
  built-in `performance_tests` binary to benchmark CLSAG ring signature and
  Bulletproofs+ range proof verification on the local machine (~30 seconds).
- Calibration auto-runs on first config generation if no data exists.
  Use `--no-calibrate` on `scenario_parser.py` or `generate_config.py` to skip.
- Results saved to `~/.monerosim/calibration.json` and used to set a floor on
  `transaction_interval` so simulations don't exceed what the hardware can handle.

#### Transaction stagger (rewrite)
- **Replaced complex activity batching** with simple formula:
  `stagger = transaction_interval / num_users`. Removed `activity_batch_size`,
  `activity_batch_interval_s`, `activity_batch_jitter` parameters.
- **Fixed "only one user transacts" bug**: all users now reliably send
  transactions when using staggered `activity_start_time`.
- `activity_start_time: auto` now uses `compute_stagger()` for proper spacing.

#### wallet-rpc stability (Mar 27-28)
- Removed broken wallet-rpc restart logic that caused more harm than good.
- Fixed transfer deadlock by removing `max-concurrency` limit on wallet-rpc.
- Settled on `process_threads: 1` + `native_preemption: true` after testing
  many runahead/threading combinations.

#### run_sim.sh improvements (Mar 26)
- Human-readable `summary.txt` generated in archive directory.
- `--archive-blockchain` flag for percentage-based blockchain archiving.
- Fixed intermittent 0% progress display.
- Archive monitoring data (`final_report.json`) with simulation results.
- Guard archive steps so one failure doesn't skip the rest.

#### Portability and setup (Mar 14-24)
- Duration strings (`4h`, `30m`, `300s`) accepted in all config time fields.
- Auto-activate venv in all shell scripts.
- Move dependency repos into `sibling_repos/` (no more sibling dir assumptions).
- `--shared-ringdb-dir` isolates ring database per simulation.
- Various NameError and path discovery fixes.

#### AI config and scenario parser (Mar-Apr)
- Health check for MoneroWorld LLM server before use.
- Scenario parser bug fixes and Shadow settings documentation in AI prompt.
- Fixed expansion reporting and LLM config updates.

#### Other fixes since Mar 11
- Removed `initial_wait_time` from miner distributor.
- Updated quickstart config: seed 12345, reduced to 6h/8h durations.
- Updated `docs/shadow-tx-stagger.md` for new calibration method.

---

### Earlier changes (v0.0.1 to Mar 11)

#### Simulation runner (Mar 8-10)
- Full simulation runner (`run_sim.sh`) with live progress monitor, archiving,
  and disk space checks.
- Daemon logging switched from stdout to native `bitmonero.log` files.
- Live progress monitor parses Shadow's simulated time correctly.

#### AI config generator (Jan-Mar)
- Scenario YAML compact format with expander (`scenario_parser.py`).
- MoneroWorld test server as default LLM backend.
- Interactive mode with modify/new prompt options.
- Semantic validation and benchmark suite.
- Qwen3:8b model support, think-tag stripping.
- Ollama 8K context requirement documented and enforced.
- Monero facts display while waiting for LLM responses.

#### Config and agents (Jan-Mar)
- Named agents with configurable defaults (daemon_defaults, wallet_defaults).
- `process_threads` convenience setting for monerod/wallet-rpc thread control.
- `native_preemption` configurable.
- Duration strings in config fields.
- Relay node agent support (daemon-only, no wallet).
- Configurable relay node spawn staggering.
- Miner distributor refactored with unified `md_` parameters.
- Wallet recovery and continuous funding for upgrade resilience.

#### Setup and portability (Jan-Mar)
- `--clean` flag for fresh start.
- `--full-monero-compile` flag.
- Auto-install `python3-venv` when missing.
- Monero build dependency checks and auto-install.
- tmux/screen recommendation in setup intro.

#### Determinism (Dec 2025 - Jan 2026)
- Pass `simulation_seed` to Shadow for deterministic RNG.
- Replace `HashMap` with `BTreeMap` for deterministic serialization.
- File locking for shared state files.
- Sort lists before random selection.
- Determinism fingerprint generation and comparison tools.

#### Scaling and performance (Jan)
- 1200-node GML topology for scaling tests.
- Removed unnecessary GML placeholder hosts (major scaling improvement).
- `runahead` support for ~19% speedup.
- Memory monitoring and GML auto-selection.
- Batched bootstrap for large-scale simulations.
- Realistic regional bandwidth (Ookla data) and region-based latencies.

#### Network upgrade simulation (Jan)
- Multi-binary daemon support for upgrade scenarios.
- Wallet phase support and gap validation.
- Upgrade impact analysis for comparing pre/post metrics.
- `--daemon-binary` flag for config generator.

#### Analysis tools (Jan)
- Transaction routing analysis tool (`tx-analyzer`) in Python and Rust.
- Dandelion++ stem path reconstruction.
- Network graph analysis module for P2P topology.
- TX relay v2 protocol analysis for PR #9933 testing.
- Bandwidth analysis with time-windowed upgrade comparison.

#### Code quality (Feb)
- Major refactoring: Rust readability, Python agent cleanup, infrastructure.
- Dead code removal, deduplication, constant extraction.
- Code review fixes across the codebase.
- Consolidated duplicated patterns (deterministic hash, interruptible sleep,
  parse_bool, retry).

## v0.0.1 (2025-10-07)

Initial tagged release. Basic simulation with autonomous miners, regular users,
DNS server, and CAIDA network topology generation.
