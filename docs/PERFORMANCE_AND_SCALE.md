# Performance and Scale Limits

This document describes the knobs that affect how fast a Monerosim simulation
runs on wall-clock time, and the practical scale limits on different hardware.

The core metric is the **wall-to-sim ratio**:

```
ratio = sim_time_reached / wall_time_elapsed
```

A ratio of `1` means the sim takes exactly as long to run as the simulated
duration. A ratio of `5` means a 6-hour sim finishes in 1h 12m. A ratio
below `1` means you are watching simulated time crawl slower than your
wristwatch. This used to be read as a hard wall ("the cliff" at N=1000); the
2026-10 scale ladder ran 3,011 nodes at an overall ratio of 0.44 — dropping to
~0.19 during the peak-transaction hours — with zero failed processes. Ratios
well below 1 are normal at scale and are not, by themselves, a stall. See
[Scale limits and the 2026-10 scale ladder](#scale-limits-and-the-2026-10-scale-ladder).

## What makes a simulation slower

These knobs **increase wall time** (reduce ratio):

| Knob | Effect | Notes |
|---|---|---|
| **N user agents** | ~linear in N | Biggest single factor. Each user runs a monerod + wallet + Python agent. |
| **M total nodes** (users + relays + miners) | Scheduler cost per tick | Shadow advances every host every tick. More hosts = slower. |
| `transaction_interval` below the storm floor | Shadow chokes on tx propagation events | Auto-config raises this to `N × M × K / C` (see `calibrate.py`). |
| `poll_interval` on `simulation-monitor` too low | Monitor RPC-polls every node each cycle | Auto-config uses `M / (C × rate)` with a 300s floor. |
| `md_funding_cycle_interval` on `miner-distributor` too low (default 300s) | Funding cycle sends a batch tx every interval; too frequent overloads the network | Default 5min is sane; only override if you need denser funding. |

These knobs **decrease wall time** (improve ratio) but come with tradeoffs:

| Knob | Effect | Tradeoff |
|---|---|---|
| `runahead: 500ms` (default 100ms) | Shadow batches more events before sync | Slightly less accurate timing between hosts |
| `process_threads: 2` (default 1) | Thread-pool size inside each simulated daemon (monerod `--max-concurrency`/`--prep-blocks-threads`; cuprated pools). Not wallet-rpc, not Python agents, and **not** Shadow's worker threads (`parallelism`) | `1` = deterministic but slow. Cost scales with N x daemons: large values (the eclipse templates once used 64-192) multiply per-daemon thread state across every node. `0` = monerod sizes its pools from the host core count (256 here) in every node |
| `native_preemption: false` (Shadow default; auto `true` at >= 100 agents) | Skips the per-syscall preemption-timer bookkeeping | ~7% less wall time measured; a busy loop without syscalls can then freeze the run. See [Native preemption](#native-preemption) |
| `daemon_defaults.log-level: monitor` (default 1) | Cuts monerod log volume substantially while keeping the lines the live monitor and post-run analyzer parse | See [Tuning monerod log-level](#tuning-monerod-log-level). `log-level: 0` would silence the monitor; `monitor` is the safe perf knob. |
| `shadow_log_level: error` (default warning) | Drops Shadow's own log spam | Lose some Shadow diagnostics |
| `performance.model_unblocked_syscall_latency: false` (default true) | Skips per-syscall sim-time bookkeeping for non-blocking calls | **Don't enable.** See [Modeling syscall latency](#modeling-syscall-latency) — empirically stalls Monerosim runs even at quickstart scale. |
| `run_sim.sh --bootfast` (the default; `--no-bootfast` turns it off; needs shadowformonero >= v0.2.5) | Every monero process start drops from ~16 to ~0.4 wall-s | None measurable: only a thread that reads the clock more than 10,000 times in a row is charged more. See [Start-up cost](#start-up-cost) |
| `run_sim.sh --allfast` (= `performance.unblocked_vdso_latency: 1 us`) | Same start-up cut | Every clock read in every process charges 1 µs of sim time instead of 10 ns (~0.1 ms per block hop). See [Start-up cost](#start-up-cost) |
| Mount `/tmp` on tmpfs (system-side, not YAML) | LMDB writes go to RAM, not disk | Costs RAM proportional to chain size; for fakechain runs that's small |
| **KSM enabled** (machine-level, plus `scripts/ksm_exec.py` wrapper) | ~10× less RAM per node; the single biggest scale enabler | Needs root once per boot; no wall-time cost measured. See [KSM](#ksm-kernel-same-page-merging) |

## Modeling syscall latency

The `performance.model_unblocked_syscall_latency` knob is worth a dedicated
section because it tends to give a real wall-time win on Monero workloads
at near-zero cost in fidelity, and it's the perf knob people most often
misunderstand.

### What it is

A Shadow modeling decision: when a simulated process makes a syscall that
*doesn't actually block* — `getpid()`, `gettimeofday()`, a `read()` on a
buffer that already has data ready, an `epoll_wait` returning immediately
— should Shadow advance the simulated clock by the few microseconds that
syscall would cost on real hardware?

- `true` (default): yes, charge ~1.4 µs of sim-time per non-blocking syscall.
- `false`: no, treat non-blocking syscalls as instantaneous in sim-time.

Blocking syscalls (`recv` on a quiet socket, `nanosleep`, `read` on an
empty pipe, `epoll_wait` with no ready events) are *always* modeled
regardless — the simulated process is properly suspended until whatever
it's waiting on materializes. The toggle only affects the cheap,
non-blocking calls.

### Why the default is `true`

Real syscalls cost real CPU time even when they don't block: kernel
transition, argument copy, table lookup, return. If you skip that cost
in the model, processes that issue millions of cheap syscalls (logging,
time reads, epoll churn) tear through wall-time without ever advancing
sim-time, which:

1. Lets them starve out other processes in the work queue.
2. Produces unrealistic timing — a real Linux kernel does slow you down
   per syscall.
3. Can hide "syscall storm" pathologies that would matter on real hardware.

Shadow's safe default is therefore to model the cost.

### Why turning it off speeds things up

Per syscall, Shadow does extra bookkeeping: compute the latency, apply
it to the process's clock, possibly reschedule. Skipping that for
non-blocking syscalls means less per-syscall work in the simulator and
fewer "tiny" sim-time advances, which means fewer event-queue rebalances.

monerod is *very* talkative. Every socket read/write, every epoll cycle,
every log line involves multiple syscalls. Across 1000 hosts × hours of
sim-time you're talking billions of non-blocking calls. A 48h / 1k-host
run typically reports tens of billions of `Event` objects in
`sim-stats.json`, substantially driven by this. Removing the per-call
cost is one of Shadow's biggest available knobs.

### Why turning it off breaks Monerosim runs

Empirically, setting this to `false` stalls Monerosim simulations —
even at quickstart scale (11 hosts). Sim time stays at `00:00:00.000`
indefinitely while monerod processes burn 100% real CPU.

The mechanism (profiled 2026-10-03, `docs/20261003_startup_cost.md`):
every monero binary (monerod and monero-wallet-rpc) runs a static
initializer before `main()`, `ticks_per_ns = get_ticks_per_ns()` in
`src/common/perf_timer.cpp`, that busy-waits on `steady_clock` until
100 ms have passed. Under Shadow that clock is simulated time, and a
clock read only moves it forward by the modeled per-call latency. With
the modeling off, the loop never sees time pass, so the first daemon
never gets to `main()` and the clock freezes at zero. (An earlier
version of this section blamed a "CPU-bound startup"; that was never
measured, and the profile shows it was this loop.)

This contradicts the earlier guidance in this section that said the
knob was "essentially free for Monero." That guidance was wrong:
Shadow can only advance simulated time when *something* is willing to
block or is charged latency, and this loop does neither without the
modeling.

With the modeling on, the loop still ends only after 100 ms / 10 ns =
10 million clock reads, and with `native_preemption: true` each read
costs ~1.6 µs of real time. That is the ~16-17 wall-seconds every
monero process start costs; see [Start-up cost](#start-up-cost).

### Verdict

**Leave `model_unblocked_syscall_latency` at the default (`true`).**

Don't include it in the `performance:` block of your scenario YAML.
The other perf knobs (`runahead`, `process_threads`, `native_preemption`,
`daemon_defaults.log-level: monitor`, `shadow_log_level: error`) are
the safe ones; this one is a foot-gun.

## Native preemption

`native_preemption` is a safety switch against hangs, not a speed knob:
turning it on makes runs slightly *slower*. (Earlier versions of this
section said the opposite; that was never measured, and the 2026-10 A/B
below contradicts it.)

### What it is

Shadow only gets control back from a managed process when that process
makes a syscall. Code that runs without one keeps its Shadow worker, and
because simulated time only advances when processes block or are charged
latency, a loop that never makes a syscall freezes the whole simulation.

- `false` (Shadow's default, and what the scale ladders use): Shadow
  waits for the next syscall.
- `true` (set in `quickstart`, the eclipse templates, and automatically
  for configs with >= 100 agents unless set): after 100 ms of native CPU
  without returning control (`native_preemption_native_interval`),
  Shadow interrupts the code via a timer signal and moves its simulated
  time forward 10 ms (`native_preemption_sim_interval`).

### Why it exists here

A 1,011-node upgrade run in May 2026 froze at sim 6 h 07 when one daemon
hit "DB resize needed" and spun on a futex (`archived_runs/20260504_104925_large_upgrade_short/`).
That is why `scripts/scenario_parser.py` turns preemption on for >= 100
agents (`LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD` in
`scripts/timing_constants.py`). Setting `general.native_preemption: false`
explicitly overrides it. Every scale-ladder rung does: the 1k/2k/3k
rungs on the 128-core box and the 125/250/500 rungs on the 32 GB box all
finished with 0 failed processes and no freeze. The risk is still real in
principle; a freeze shows up as simulated time stuck in the live monitor,
not as a crash.

### What it costs

- **Every syscall gets slower.** Each entry into Shadow's shim disables
  the preemption timer and each return re-enables it (`setitimer` +
  `rt_sigprocmask`), about 4 extra real syscalls per emulated one. Before
  `--bootfast` this made every monero process start take ~17 s instead of
  ~3 s (`docs/20261003_startup_cost.md`).
- **Measured on a full run: ~7% more wall time.** The 250-node rung of the
  32 GB ladder (`test_configs/scale_ladder_box32/250_50u_200r{,_preempt}.yaml`,
  identical except for this line; 8 h sim, `--bootfast --ksm`, 16 workers):

  | `native_preemption` | Wall | Ratio | Failed procs | Blocks | Txs created / in blocks |
  |---|---|---|---|---|---|
  | `false` | 1 h 13 m | 6.6 | 0 | 224 | 1,337 / 1,314 |
  | `true` | 1 h 18 m | 6.2 | 0 | 240 | 1,353 / 1,335 |

  The difference came from the boot and funding phase (sim ~1:45-5:00:
  3 h 20 m of sim in 20 wall-min with `false`, 2 h 55 m with `true`); the
  transaction phase ran at the same pace (~2 h 35 m of sim per 30 wall-min
  in both). One pair, so treat ~7% as indicative.
- **No strict reproducibility.** The preemption point depends on real CPU
  time, so two runs with the same seed can interleave differently (the
  block counts above differ for this reason, and because
  `process_threads: 2` already makes runs non-deterministic).

### Which to use

- Short or well-trodden runs (the ladder workload): `false` is a little
  faster and has not frozen in any measured run.
- Long runs on unusual code paths (upgrades, hard forks, restarts, anything
  that may resize LMDB or busy-wait), or any run you cannot babysit: `true`
  is cheap insurance against losing the run to a freeze.
- Strict reproducibility: `false`, with the recipe below.

### Interaction with `process_threads`

| `process_threads` | `native_preemption` | Result |
|---|---|---|
| `0` | `true` | Fully non-deterministic; every monerod sizes its pools from the host core count -- avoid |
| `2` | `true` | Non-deterministic, small per-node pools (our quickstart and eclipse default) |
| `0` | `false` | Non-deterministic; avoid (see the `0` row above) |
| `1` | `false` | Deterministic, slow — pick this for strict reproducibility |
| `1` | `true` | Determinism guarantee is broken; treat as effectively non-deterministic |

If you actually need bit-for-bit reproducibility (e.g., reproducing a
known-good run for a paper), set `process_threads: 1` *and*
`native_preemption: false`.

## Start-up cost

Every monerod and monero-wallet-rpc start used to hold the simulation for
~17 wall-seconds, and the start-time stagger puts starts in a row, so start-up
dominated large runs (a 2232-host run: ~6 wall-hours for the first ~1.1
sim-hours) and did not speed up with more workers. Measured and profiled in
`docs/20261003_startup_cost.md`:

- ~15.5 s: monero's `get_ticks_per_ns()` static initializer busy-waits for
  100 ms of `steady_clock` (see [above](#why-turning-it-off-breaks-monerosim-runs)).
  At Shadow's default `unblocked_vdso_latency` of 10 ns that is 10 million
  clock reads, each ~1.55 µs of real time with `native_preemption: true`.
- ~1.2 s: the RSA-4096 certificate monerod and wallet-rpc generate for RPC SSL.
  Turning it off (`rpc-ssl: disabled`) saves this but breaks wallet sync once
  transactions flow (`docs/20261009_rpc_ssl_off_wallet_stall.md`), so monerosim
  leaves it at the stock `autodetect` (see `docs/CONFIGURATION.md`).
- ~0.3 s: everything else.

Per start on a 70-host test (median, wall-seconds): 17.3 as before, 16.2
with SSL off. Two `run_sim.sh` flags remove the busy-wait cost (explained in
plain language in [`explain_clock_mods.md`](explain_clock_mods.md)):

| Flag | Simulated time a clock read costs | Relay start | Shadow wall (70 hosts) | Normal operation |
|---|---|---|---|---|
| none | 10 ns (Shadow's default) | 16.1 s | 1106 s | as before |
| `--bootfast` | 10 ns, except each read in a row past the 10,000th (no other syscall in between): 1 µs | 0.43 s | 93 s | unchanged: the longest such run in a full quickstart was 371 reads |
| `--allfast` | 1 µs, always | 0.42 s | 93 s | slightly slower in sim time, see below |

```bash
./run_sim.sh --config my.yaml                 # --bootfast is the default
./run_sim.sh --config my.yaml --no-bootfast   # Shadow's default clock
```

`--bootfast` is the default. It needs shadowformonero >= v0.2.5: run_sim.sh
checks before it generates anything, and with an older Shadow it warns and
runs with the default clock (or refuses, if `--bootfast` was given
explicitly). `--allfast` works with any Shadow. Both also speed up
daemons that restart mid-run (turnover, upgrade phases), which pay the start
cost again on every restart. The flags override these config knobs, which you
can also set directly (the scenario parser passes `performance:` through):

```yaml
performance:
  unblocked_vdso_busy_threshold: 10000   # what --bootfast sets
  unblocked_vdso_busy_latency: 1 us
  # unblocked_vdso_latency: 1 us         # what --allfast sets
```

What `--allfast` costs: every clock read in every simulated process charges
1 µs of sim time instead of 10 ns, the same as Shadow already charges for a
non-blocking syscall. Measured over a full quickstart, a monerod reads the
clock 110-180 times per simulated second, about as often as it makes syscalls
Shadow already charges 1 µs for; half its busy periods (from waking up to
blocking again) contain one read and 99.9% at most 31; handling a block gets
0.05-0.1 ms later per hop, against 25-95 ms link latencies. Runs are not
seed-for-seed comparable with runs made without it. `--bootfast` charges
none of this: below 10,000 reads in a row it charges exactly what Shadow
charges without it (verified with a test program reading the clock in fixed
patterns).

## Tuning monerod log-level

monerod is the loudest process in the simulation. Per-host stdout
typically dominates archive size (often >99% — see the prune-archives
docs), and writing all those bytes through Shadow's syscall layer
isn't free at runtime either. Cutting log volume is one of the
biggest available perf wins.

But monerod's `--log-level 0` silences the very lines our tooling
needs:

- The live monitor (`agents/simulation_monitor/`) counts blocks by
  parsing `+++++ BLOCK SUCCESSFULLY ADDED` from `bitmonero.log`. That's
  `MINFO()` on the `blockchain` category, which `*:WARNING` (level 0)
  suppresses. Result: post-run summary reports 0 blocks regardless of
  what the chain actually did.
- The Rust post-run analyzer (`src/analysis/log_parser.rs`) needs
  `Received NOTIFY_NEW_FLUFFY_BLOCK`, `Received NOTIFY_NEW_TRANSACTIONS`,
  `NEW CONNECTION`, `Including transaction <HASH>`, and several other
  patterns. All on `net.p2p.msg`, `net.cn`, or `txpool` categories.
  All hidden at level 0.

### Three ways to set `daemon_defaults.log-level`

| Value | What monerod gets | When to use |
|---|---|---|
| `1` (default) | All `MINFO` everywhere — verbose | Default. Safe; enough granularity for debugging an individual host post-mortem. |
| `monitor` | Curated category string: `*:WARNING,blockchain:INFO,txpool:INFO,net.p2p.msg:INFO,daemon.rpc:INFO,...` | Best perf-with-monitoring tradeoff. Keeps every line the live monitor and post-run analyzer parse, drops the bulk noise (peer-conn lifecycle, verify, perf, serialization). |
| Literal category string, e.g. `"*:WARNING,blockchain:INFO,daemon.rpc:INFO"` | Passed through verbatim | Power-user override. You're on your own to keep what your tooling needs. |
| `0` | All `MINFO` suppressed; only WARNING+ globally | **Avoid unless you don't care about per-host data.** The live block counter and post-run analyzer go silent. Useful only for pure Shadow-throughput benchmarking where the simulation summary is irrelevant. |

One documented large-scale exception: from 2k nodes up, the scale ladder
runs **relays** at `daemon_options: log-level: 0` while users and miners
keep `monitor`. At those sizes the relay `net.p2p.msg` firehose dominates
disk (see [Disk is the new ceiling](#disk-is-the-new-ceiling)), and the
rungs are compared on the user+miner observer set only.

YAML caveat: the literal-string form must be quoted because a leading
`*` is a YAML alias marker:

```yaml
daemon_defaults:
  log-level: "*:WARNING,blockchain:INFO,daemon.rpc:INFO"
```

### What `log-level: monitor` keeps

The curated string lives in `src/utils/options.rs` as
`MONITOR_LOG_CATEGORIES` and currently expands to:

```
*:WARNING,blockchain:INFO,txpool:INFO,net.p2p.msg:INFO,daemon.rpc:INFO,
global:INFO,stacktrace:INFO,logging:INFO,msgwriter:INFO,
verify:FATAL,serialization:FATAL,perf.*:FATAL
```

That set is calibrated against the patterns parsed by
`agents/simulation_monitor/` and `src/analysis/log_parser.rs`. If
either gains a new pattern that needs a different category, the
`monitor` string should be updated alongside.

### Wallet RPC

`wallet_defaults.log-level: monitor` is coerced to `0` (WARNING) at
config-generation time — `monitor` is a monerod-only shortcut and the
wallet-rpc binary doesn't recognize it. The intent ("be quiet") is
preserved.

## Scale limits and the 2026-10 scale ladder

### The old N=1000 "cliff" was a misdiagnosis

Earlier versions of this section capped users at ~600 and warned of a
reliable stall at N=1000 "even with abundant RAM and cores". Two real bugs
produced those freezes, and both are fixed:

- **The agents' blocking `flock`** on the shared transaction ledger hung
  Shadow's worker threads in the kernel (fixed 2026-09-12: lock-free
  per-writer JSONL; the same signature had silently killed at least four
  earlier long runs that were written off as one-offs).
- **Shadow's worker count on 2-socket boxes** counted 64 cores twice
  (core_id repeats per socket), so `parallelism: 0` under-planned workers
  and concurrent runs stacked on the same CPUs (fixed 2026-10-02:
  run_sim.sh computes a CPU plan and tasksets each run).

With those, plus `--bootfast`, `monitor`-level logging, and KSM, the scale
ladder (2026-10) ran three fully tx-loaded rungs cleanly:

| Rung | Nodes | Wall (16 h sim) | Overall ratio | Peak RAM | User txs (senders) | Tx latency med / max | Peers / node |
|---|---|---|---|---|---|---|---|
| 1k (200u / 800r) | 1,011 | 9.4 h | 1.7 | 98 GB | 18,953 (200/200) | 4.1 / 13.8 s | 86–90 |
| 2k (400u / 1600r) | 2,011 | 20.4 h | 0.78 | 300 GB | 33,586 (400/400) | 3.8 / 13.8 s | 94–96 |
| 3k (600u / 2400r) | 3,011 | 36.5 h | 0.44 | 438 GB | 39,969 (600/600) | 4.2 / 14.6 s | 91–93 |

All three: native mining (5 × 20 h/s), 5k-node CAIDA GML topology, RPC SSL
`autodetect`, KSM on, 128 workers, users+miners at `monitor` and relays at
`0`, 1 tx/user/300 s. **0 failed processes on every rung; every distinct tx
hash reached every observer node** (205/405/605 observers). Configs:
`test_configs/scale_ladder/`; run data:
`/mnt/remote_spinny/20261007_monerosim_scale_ladder/` (the 1k/2k entries
without `_ssl` are an earlier RPC-SSL-off attempt whose transaction load
collapsed — see `docs/20261009_rpc_ssl_off_wallet_stall.md` — treat them as
under-loaded).

The headline: **network behavior is flat across a 3× node count.** Tx
latency moves ~0.1 s at the median, propagation reaches everyone, peer
counts hold ~90. Wall time grows ×~2 per rung because the relay work grows
as txs × nodes (quadratic when users scale with nodes); Shadow's event
throughput did not degrade (515k → 687k events/wall-s, 1k → 3k). RAM is
sub-linear with KSM. See "Transaction rate vs block capacity" below. There is no observed algorithmic wall at 3k
nodes; the binding constraints are now, in order: **disk (log volume),
wall time, then RAM without KSM**.

The same envelope holds for **synthetic (legacy) mining**: the fixes that
unlocked the ladder — the flock hang, the worker count, `--bootfast`, the
RPC SSL stall — are all mining-mode-independent, and per-monerod memory
measured the same ~295 MB/daemon class on the 2,232-host eclipse
reproduction (1,210 actual monerods; see the KSM section for the
host-count trap). That config's 2026-10 rerun completed 50 sim-hours in
15.6 wall-hours with `--bootfast` and no KSM at 374 GB peak.

### Transaction rate vs block capacity

Keep the network-wide tx rate under the chain's capacity unless congestion
is what you are studying. At low (default) fees blocks stay near the
300 kB penalty-free minimum — about 150 txs, so **~4,500 txs per sim-hour
at 2-min blocks**. The dynamic block size barely moves: miners only
overshoot the median by what fees pay for (~1.5 kB here), so the median
grew ~1.5% over 4 sim-hours of full blocks.

The 3k rung (600 users × 12 tx/h ≈ 5,300/sim-h sent) crossed that line:
from sim ~13 h the mempool backlog grew to ~3,000 txs and wall time per
sim-hour doubled (190 → 368 min) at a constant send rate, because every
node holds and re-announces every pending tx. Below capacity (1k rung)
pace is flat. Analysis: `docs/20261012_3k_slowdown_decomposition.md`.

### Turnover catch-up is serial

With turnover on, every returning daemon downloads and fully verifies the
blocks it missed before it relays anything again (stock monerod ignores
new txs while syncing). In simulated time that takes only the network
round trips, because CPU costs no sim time. In wall time it is one host's
crypto on one Shadow worker, and every other host waits at the round
barrier, so all 128 workers show ~100% CPU, mostly kernel spin-waiting.
Cost per restart ≈ txs missed while offline × verification cost, so it grows
with downtime × tx rate.

Measured on the full mainnet replica (2026-10-13; 1,107 hosts, 1 h on /
1 h off turnover, ~500 restarts per sim-hour, ~850 txs per sim-hour):
pace 2.2× before user activity, 0.25–0.4× after. The busiest host in every
sampled minute was a daemon restarted 1–5 sim-minutes earlier. Example:
relay-320 caught up 55 blocks / ~1,600 txs in 25 sim-s, using ~60 native
CPU-s. The managed processes together used only ~2–3% of the box's CPU.
The 118-host smoke run (8× fewer restarts, ~30× fewer txs per catch-up)
ran at 7.4×. Budget wall time for turnover runs from downtime × tx rate,
not from node count alone.

### Disk is the new ceiling

~97% of run bytes are `net.p2p.msg` transaction-relay lines, and their
volume scales as txs × nodes (peers/node itself grows with network size).
In the final sim hours — when every user is transacting at full rate —
the 3k rung burned 25–30 GB/h and the ratio dropped to ~0.19 (the
"peak-log phase"; decomposed and design options in
`docs/20261011_peak_log_phase_design_notes.md`). From 2k up, the ladder
runs relays at `daemon_options: log-level: 0` while users+miners keep
`monitor` — that is the documented mitigation, trading relay-node log
detail for ~5× less disk. Budget roughly 130 GB (1k) / 180 GB (2k) /
365 GB (3k) of run storage with that split, and pre-flight against the
measured *peak* write rate, not the average — a full disk hangs Shadow
silently rather than failing loudly.

That budget counts archived run directories, which keep 1% of the chains.
During the run every daemon also holds its own LMDB, ~3.2 KB per transaction
per node: roughly 60 / 215 / 385 GB in all at the 1k / 2k / 3k rungs' tx
counts, about as much as the logs from 2k up. Logs compress ~20x and chains
~1.4x with zstd, while page-level dedup of the chains falls to ~1.2x once
transactions flow. About 78% of a chain is tx and block blobs that every node
holds identically, so a shared blob store (a sim patch) could cut chains ~4x:
`docs/20261020_storage_dedup_zfs.md`.

#### ZFS scratch pool

`run_sim.sh --zfs-scratch` (see `docs/RUNNING_SIMULATIONS.md`) puts the run
on a file-backed ZFS pool with compression. Measured on archived runs
(2026-11-08), 200 MB of a miner's `bitmonero.log` compresses per ZFS record
at 8.6x (lz4) / 13x (gzip-6) with a 16K record, and 13.5x / 23x with 128K;
zstd over a whole stream gets 36x. One node's `data.mdb` gets only 1.2x, and
only 8% of LMDB pages are byte-identical between two nodes, so dedup is not
worth enabling. The pool therefore mostly shrinks logs, not chains.

The record size is 16K (not 128K) because LMDB writes 4 KB pages, and a
128K record turns each page write into a read-modify-write of 128 KB; the
cost is a lower log ratio (above). It only affects new files, so it can be
raised later with `zfs set recordsize=` if LMDB write amplification proves
irrelevant. The pool uses zstd (lz4 fallback). Preflight
counts logs at 1/8 of raw size, which is the conservative end of these ratios.

The pool uses 512-byte sectors (`ashift=9`), and this matters as much as the
record size. A compressed record still occupies whole sectors, so with 4K
sectors a 16K record can never shrink below 4K: the ratio is capped at 4x.
The first acceptance pool (2026-11-12, `ashift=12`) measured 3.9x on
quickstart's daemon logs, at that cap. Zstd-3 per record over the same 272 MB
of logs, rounded to whole sectors:

| recordsize | ashift=9 | ashift=12 |
|-----------:|---------:|----------:|
| 16K        | 8.8x     | 4.0x      |
| 64K        | 13.7x    | 9.3x      |
| 128K       | 15.5x    | 11.8x     |
| 1M         | 17.4x    | 16.9x     |

`ashift` is fixed when the pool is created; `recordsize` can be raised at any
time.

ZFS keeps its cache (ARC) in RAM, which the simulation also needs. The pool
caps the ARC at 8 GiB through `options zfs zfs_arc_max=8589934592` in
`/etc/modprobe.d/zfs.conf`, plus the live parameter. Choose another cap at
creation with `--arc-max SIZE`; to change it later, edit that line and write
the new value in bytes to `/sys/module/zfs/parameters/zfs_arc_max` as root.

**Acceptance on quickstart (2026-11-13, 40G file-backed pool, `ashift=9`,
`recordsize=16K`, zstd).** Run `20261113_120754_quickstart`: pool
`compressratio` 7.41x (440 MB logical in 61 MB); daemon logs 259 MB in 31 MB
(8.4x, against 8.8x predicted above); 19/19 smoke assertions, wall 749 s, the
same as a run without the flag (767 s). Archiving kept each log's inode, so
logs move by rename. `compress_archives.sh` through the run's link then took
the run from 61 MB to 22 MB allocated on the pool. Growth, run
`20261113_172648_quickstart` with `--zfs-scratch-min-free` 1G above free
space: the watcher grew the pool by 4G (40G to 44G, ceiling of 10% of the
pool) through `sudo -n` about a minute after launch, and the run passed
19/19. Without sudo rights the same tick wrote the banner, the
`SCRATCH_GROW_NEEDED` marker and the log lines, and retried 600 s later.

### KSM (kernel same-page merging)

The single biggest RAM lever. Each monerod holds ~300 MB of private
anonymous memory, of which one 256 MB region is the RandomX light
(verification) cache — byte-identical in every node because the genesis
seed is shared. KSM deduplicates those pages across processes:

- **~10× less RAM.** Measured on the 1k rung at sim 4 h: 30 GB with KSM
  vs 305 GB without (~30 MB/node vs ~305). Full 16 h tx-loaded runs
  peaked at 98 / 300 / 438 GB for 1k / 2k / 3k — i.e. ~100–150 MB/node
  once unmergeable per-node state (blockchain, peerlists) has grown.
- **No wall-time cost measured** (wall to sim 4 h: 1.39 h vs 1.42 h); the
  `ksmd` kernel thread used ~0.4 core.
- **The ~10× should apply to synthetic-mining runs too.** Correctly
  re-measured, the 2,232-host eclipse reproduction (synthetic mining) ran
  **1,210 actual monerods** — the other ~1,050 hosts are lightweight
  fake-peer/injector agents with no daemon — at **~295 MB/daemon**, the
  same class as native's ~305. The RandomX cache region is evidently
  allocated there as well (the preloaded chain carries real PoW that gets
  verified at startup), so `--ksm` should merge it just the same —
  unmeasured for synthetic, but the per-daemon sizes match. Two traps this
  corrects: divide the daemon bucket by the **daemon count**, not the
  process count (an earlier pass here divided by all 2,276 processes,
  fake peers included, and wrongly read ~156 MB/daemon); and in
  eclipse-style configs, extrapolate scale by daemons — the 1,000
  fake-peer hosts cost ~26 GB in total, nearly free.

KSM needs two things, both of which must be true:

1. **Root enables it on the machine.** It is compiled into the kernel but
   off by default, and it resets at every reboot:

   ```bash
   sudo sh -c 'echo 20000 > /sys/kernel/mm/ksm/pages_to_scan && echo 20 > /sys/kernel/mm/ksm/sleep_millisecs && echo 1 > /sys/kernel/mm/ksm/run'
   ```

   The scan rate is `pages_to_scan` × 4 KB per `sleep_millisecs`;
   20000 pages every 20 ms is ~4 GB/s. The defaults are far too slow, and
   "enabled" alone is not enough: kernel 100 pages / 20 ms is ~20 MB/s, and
   Ubuntu 6.8 ships `sleep_millisecs=200`, so even `pages_to_scan=10000`
   gives only ~200 MB/s there.

   **Merge lag grows with node count.** A new page merges after about two
   full scans, and a scan covers ~300 MB per monerod, so a new daemon's
   RandomX cache stays unmerged for ~2 × N × 300 MB / rate: ~2 min at 455
   daemons and 10000 pages; at 4000, ~20 min at 10000 and ~10 min at 20000.
   The backlog is then starts per wall-minute × lag × 256 MB. On the X0 pilot of 2026-10-20 (~455 daemons,
   relays starting ~9 per wall-minute) 10000 pages left ~20 relays' caches
   unmerged (~5 GB); 20000 cut that to ~11 and free RAM rose from 7.5 to
   11.9 GB, with ksmd under one core. ksmd is a single kernel thread, so past
   roughly one core of scanning only slower starts help (the 256 GB ladder
   rungs start at most 10 nodes per sim-minute). `scripts/ksm_check.sh
   --nodes N` prints the expected lag. Without root you can still *check* it:
   `scripts/ksm_check.sh` reports run, scan rate, and the fix, including a
   `/etc/tmpfiles.d` entry that reapplies the settings at every boot.
   `run_sim.sh --ksm` runs it in preflight and `setup.sh` at the end.

2. **Every process opts in.** Merging is per-process opt-in via
   `prctl(PR_SET_MEMORY_MERGE, 1)`, which survives `execve` and `fork` —
   so `run_sim.sh --ksm` re-execs itself through the unprivileged wrapper
   `scripts/ksm_exec.py`, covering Shadow and everything it starts:

   ```bash
   ./run_sim.sh --config my.yaml --bootfast --ksm
   ```

   The preflight reports whether the kernel side is enabled and scanning
   fast enough (and prints the fix if not); the run proceeds either way, just with
   ~10× the RAM. The wrapper can also be used directly for other commands.

Per-machine guidance, updated for measured per-node costs (full-load
figures assume a 16 h tx-loaded run; boot/light phases are ~3–5× cheaper
per node):

| RAM | Nodes without KSM (~320 MB/node) | Nodes with KSM, full load (~100–150 MB/node) | With KSM, light/short runs |
|---|---|---|---|
| 16 GB | ~40 | ~100–140 | ~300–400 |
| 32 GB | ~85 | **~500 measured** (2026-10 32 GB ladder; 600 did not fit) | ~500: the boot-phase peak binds, not the tx load |
| 64 GB | ~180 | ~500–600 | ~1,200 |
| 128 GB | ~380 | ~1,000–1,200 | ~2,500 |
| 1 TB | ~2,800 | ~6,000+ (disk and wall time bind first) | — |

Cores add a second cap: `3 × cores` simulated hosts. Shadow's per-host
scheduler degrades past ~3 hosts per physical core; the 3k rung ran
3,011 hosts on 128 physical cores (~24:1) with preemption off, at the
cost of the peak-phase slowdown above.

### The 32 GB ladder (2026-10-19)

A Ryzen 9 5900XT (16 cores / 32 threads, 31 GB RAM) ran the 1k rung's
workload scaled down (`test_configs/scale_ladder_box32/`: same seed,
native mining 5 x 20 h/s, 5k CAIDA GML, RPC SSL on, 1 tx/user/300 s,
users+miners at `monitor`, relays at `0`, `--bootfast --ksm`, KSM at
10000 pages / 20 ms, 16 workers; each rung runs until every user has sent
for >= 2 h). Run data: `archived_runs/box32_ladder_20261019/`.

| Rung | Users / relays | Sim | Wall | Ratio | Peak RAM | KSM saved | Txs created / in blocks | Failed procs |
|---|---|---|---|---|---|---|---|---|
| 125 | 25 / 100 | 8 h | 51 m | 9.5 | ~8.6 GB | ~45 GB | 753 / 739 | 0 |
| 250 | 50 / 200 | 8 h | 1 h 13 m | 6.6 | ~13 GB | ~79 GB | 1,337 / 1,314 | 0 |
| 500 | 100 / 400 | 9 h | 2 h 36 m | 3.5 | ~23 GB | ~145 GB | 2,994 / 2,982 | 0 |
| 600 | 120 / 480 | stopped at 2.5 h | 47 m | — | 29.4 GB + swap | ~147 GB | — | — |
| 750 | 150 / 600 | stopped at 2.5 h | 50 m | — | >29 GB + swap | ~149 GB | — | — |

The ceiling is RAM, at about 500 nodes, and it is set by the end of the
boot phase (all relays up, users joining, ~45 min wall in), not by the
transaction load: RAM stayed flat through the 500 rung's transaction
hours. 600 and 750 were stopped by the ladder driver when free RAM fell
below 1.5 GB (testing on a box that also hosts other services). Per
node, 500 nodes used ~45 MB with KSM against the ~320 MB it would take
without. CPU and disk were not binding (500 rung: 4.1 GB of run data).

**The boot peak may be partly the start schedule.** These rungs use
`start_time_stagger: auto`, which is batched: waves double up to 200 agents
5 s apart. With `--bootfast` a start costs almost no wall time, so a wave
lands within wall minutes, and the new daemons' 256 MB RandomX caches stay
unmerged until KSM catches up. The X0 pilot of 2026-10-20
(`archived_runs/20261020_130027_x0_legacy_none_s12345`, ~320 daemons) ran
this box out of RAM that way: each memory spike matched a relay wave, and
between waves the daemons held ~45 MB each. Rerun with relays one per 30 s,
its free RAM stayed above 8.8 GB. The 600 and 750 rungs may fit with linear
starts; that is unmeasured.

### Swap as headroom (2026-10-21)

The same 32 GB box ran the X0 pilot cell (419 daemons and 85 wallets, 8 sim
hours, `--bootfast --ksm`, KSM at 20000 pages / 20 ms) twice: uncapped, and
inside a 12 GB cgroup with a 24 GB swap file on the NVMe (the box's own swap
is a 4 GB file):

```bash
systemd-run --user --scope -p MemoryMax=12G -p MemorySwapMax=infinity \
    ./run_sim.sh --config studies/antiproxy/configs/x0/cells/x0_legacy_none_s12345.yaml --bootfast --ksm --no-monitor
```

| | Uncapped | 12 GB cap |
|---|---|---|
| Wall | 1 h 53 m | 2 h 1 m (+7%) |
| Peak anonymous memory | ~16 GB | 16.0 GB: 11.0 GB in RAM, 5.0 GB in swap |
| Read back from swap | — | 5.0 M pages (19.6 GB) over the run: ~700/s on average, ~1,000/s in the tx hours |
| Time fully stalled on memory (PSI `full`) | — | 16 s in total |

About a third of the footprint was cold enough to sit in swap, and paging it
back cost ~7-10% of wall time at every sim hour, the tx-heavy ones included.
The slowdown is roughly the page-in rate times the device's latency (NAND
~100 µs), so a lower-latency swap device (Optane) should cost proportionally
less at the same page-in rate; that is an expectation, not a measurement.
Not tested: caps below 12 GB (more than ~1.3× oversubscription), where the
hot set may start to be paged. The run's result moved slightly (light-node
outbound spy share 0.1335 against 0.1318, 1,919 txs against 1,822) as any
two runs of a cell do.

### Running the ladder on another box

`scripts/run_scale_ladder.sh` runs rungs smallest first and stops at the
first that fails or aborts. Rungs of 1000 to 4000 nodes, with the same
workload, are in `test_configs/scale_ladder_256g/`. For example:

```
scripts/ksm_check.sh        # must say ready; see "KSM" below
setsid nohup scripts/run_scale_ladder.sh ~/ladder_$(date +%Y%m%d) \
    test_configs/scale_ladder_256g/*.scenario.yaml > ~/ladder.driver.out 2>&1 &
```

- **Linear starts.** The 256 GB rungs start users one per 15 s from 40 min
  and relays one per 10 s from 20 min, at most 10 starts per sim-minute,
  instead of the batched `auto` (up to 24), so the boot peak measures the
  network rather than the waves (see above). Bootstrap end and the users'
  activity window are unchanged; the 4000 rung's last relay starts at 9.2 h
  instead of 7.1 h. Their 1000 rung is therefore not the box32 one.

- **Per-box expansion.** Each rung is expanded on the box that runs it. The
  users' activity stagger comes from that box's
  `~/.monerosim/calibration.json`, so the driver sets `stop_time` itself:
  the last user's activity start + 2 h, at least 8 h. On this 32-thread box
  that is 13 h at 1000 nodes and 19 h at 1500, and it grows faster than
  linearly.
- **Capping long rungs.** RAM peaks at the end of the boot phase, so
  `--max-stop HOURS` answers "does it fit" without the full transaction
  phase. The latest users then never transact.
- **Aborts.** A rung is aborted, with SIGINT and then SIGKILL to that rung's
  `shadow` only, when MemAvailable falls below max(1.5 GB, 2% of RAM), when
  swap grows by more than 1.5 GB, or when free disk falls below 50 GB.
- **Output.** `ladder.log` holds a START, END or ABORT line per rung, with
  the minimum MemAvailable. There is also a samples CSV per rung (RAM, swap,
  KSM pages, disk, load every 30 s), the run log, and the expanded config
  that ran.

### Auto-config caps predate the ladder

The guardrail table the auto-config uses (and its `N > cap` warnings) was
calibrated before the flock and worker-count fixes and before KSM; it is
conservative by roughly an order of magnitude on machines where KSM is
enabled. Treat its warnings as advisory, not as measured limits — the
ladder numbers above are the current measured capability.

## Auto-config guardrails

When agents use `auto` values for `transaction_interval`,
`activity_start_time`, `poll_interval`, or `start_time_stagger`, the
scenario parser will:

1. **Calibrate once** per machine using `calibrate.py`, which benchmarks
   CLSAG and Bulletproofs+ verification time (the actual crypto your sim
   will hammer per-tx).
2. **Compute a safe `transaction_interval`** using the measured p95 and
   the Shadow-storm floor `N × M × K / C`.
3. **Estimate wall time** using `p95 × pessimistic_coefficient × N`.
4. **Warn** if the estimated wall time exceeds `stop_time`, or if `N`
   exceeds the per-machine safe cap.

Example output at `N=1000` on a 6-hour sim:

```
Resolved transaction_interval=auto to 11777s (calibrated for 1000 users × 1005 nodes).
Estimated wall time for N=1000 users: ~1038 min (stop_time=360 min, predicted ratio ≈ 0.35).
⚠ Warning: estimated wall time exceeds stop_time.
⚠ Warning: N=1000 exceeds the per-machine safe cap (~600 for this hardware).
```

(The cap that produced that warning predates the flock/worker-count fixes
and KSM; see [Auto-config caps predate the
ladder](#auto-config-caps-predate-the-ladder).)

Power users who know their machine can bypass the guardrail by setting
`transaction_interval` (and related fields) to explicit values per agent.

## Empirical baseline

Cross-machine scaling sweep (all at `stop_time=6h`, 3 miners, no relays):

| Machine | cores | RAM | N | wall | ratio | notes |
|---|---|---|---|---|---|---|
| beryllium | 24 | 59 GB | 100 | 1069 s | 20× | fastest CPU we tested |
| beryllium | 24 | 59 GB | 300 | 1283 s | 17× | |
| phantom | 24 | 31 GB | 100 | 3667 s | 5.9× | |
| phantom | 24 | 31 GB | 160 | 6619 s | 3.3× | |
| r7525 | 256 | 1 TB | 300 | 10 410 s | 2.1× | |
| r7525 | 256 | 1 TB | 500 | 16 440 s | 1.3× | |
| r7525 | 256 | 1 TB | 1000 | timeout | 0.06× | **"the cliff" — later shown to be the flock hang + worker-count bug, not a Shadow limit; see [above](#the-old-n1000-cliff-was-a-misdiagnosis)** |
| ffcmp | 12 | 8 GB | 30 | 6395 s | 3.4× | swap-bound |

Key observations:

- Wall time grows roughly linearly with N **within** a single machine.
- The per-user slope varies **~12×** across machines and is **not**
  predicted by cores, RAM, sysbench CPU score, or crypto p95 alone.
  Memory bandwidth and NUMA likely dominate.
- Therefore Monerosim does not attempt a universal wall-time formula.
  The auto-config estimator is deliberately pessimistic; actual runs
  are usually faster than the warning suggests.

## When to override the auto-config

Set explicit values per agent (bypassing `auto`) when:

- You know your machine handles larger N than the guardrail suggests
  (e.g., beryllium-class hardware that easily handles N=300).
- You need a specific `transaction_interval` for research (e.g.,
  reproducing a known-good run).
- You're OK with a ratio below 1 because the run is short.

To override, replace `transaction_interval: auto` with an explicit
value (in seconds), and do the same for `activity_start_time`,
`poll_interval`, and `start_time_stagger` if you want full manual
control.
