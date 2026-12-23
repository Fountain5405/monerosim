//! Top-level configuration data types: `Config`, `GeneralConfig`, `Network`,
//! and the small enums/structs they compose (peer modes, topology shapes,
//! distribution strategies, daemon configs, agent definitions, etc.).

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

use super::agent_config::{
    deserialize_duration_string, deserialize_duration_string_option, AgentConfig, OptionValue,
};
use super::defaults::{
    default_agent_log_level, default_daemon_data_dir, default_difficulty_cache_ttl,
    default_model_unblocked_syscall_latency, default_parallelism, default_shadow_log_level,
    default_shared_dir, default_simulation_seed,
};
use super::errors::ValidationError;

/// Daemon-node count at which `native_preemption` turns on when unset.
pub const LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD: usize = 100;

/// Peer mode options for network configuration
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq)]
pub enum PeerMode {
    Dynamic,
    Hardcoded,
    Hybrid,
}

/// How to populate the in-sim hosts at Monero's hardcoded fallback seed IPs
/// (the IPs baked into monerod at src/p2p/net_node.inl).
///
/// - `Auto`: monerosim auto-injects 6 daemon-only hosts named
///   `monero-seed-001..006`, each pinned to one fallback IP.
/// - `Custom`: user declares agents named `monero-seed-NNN` in the YAML;
///   monerosim pins their IPs to the fallback list in declaration order.
/// - `Off`: no fallback seeds; miners alone serve the seed-node role
///   (current legacy behavior). Some monerod fallback warnings may appear.
///
/// Distinct from `network.seed_nodes` (a list of agent ids that replaces the
/// miners as the seed list in Dynamic and Hybrid modes; Hardcoded rejects it).
/// This field controls Monero's hardcoded *fallback* IPs; that field
/// configures explicit peer seeds.
#[derive(Debug, Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum FallbackSeedsMode {
    Auto,
    Custom,
    Off,
}

impl Default for FallbackSeedsMode {
    fn default() -> Self {
        FallbackSeedsMode::Auto
    }
}

/// Topology templates for peer connections
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq)]
pub enum Topology {
    Star,
    Mesh,
    Ring,
    Dag,
}

/// Strategy for distributing agents across network topology nodes.
///
/// The GML topology represents a synthetic Internet with nodes numbered 0 to N-1.
/// These are remapped from real AS numbers (which can range from small values to 400,000+)
/// to contiguous IDs because Shadow requires sequential node IDs and real AS numbers
/// have large gaps. The region mapping divides these synthetic AS numbers proportionally
/// across 6 geographic regions.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq, Default)]
pub enum DistributionStrategy {
    /// Distribute agents proportionally across all 6 geographic regions (default).
    /// Agents are spread across North America, Europe, Asia, South America, Africa,
    /// and Oceania based on their proportion of the total topology.
    #[default]
    Global,
    /// Sequential assignment to nodes 0, 1, 2, ... (legacy behavior).
    /// All agents end up in the first region (typically North America).
    Sequential,
    /// Custom weights per region. Use with `weights` field to specify
    /// how many agents should go to each region.
    Weighted,
}

/// Region weight configuration for weighted distribution strategy.
/// Values are relative weights (not percentages). If not specified,
/// regions use their default proportions from the topology.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq, Default)]
#[serde(deny_unknown_fields)]
pub struct RegionWeights {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub north_america: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub europe: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub asia: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub south_america: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub africa: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub oceania: Option<u32>,
}

/// Honest-node /24 co-location knob (gap G5,
/// `docs/superpowers/specs/2026-09-23-mainnet-replica-design.md` §3/§7).
///
/// Mainnet honest nodes are concentrated: Kirschner 2026 (S11) finds 12% of
/// BGP prefixes hold 55% of nodes, about 11 per dense prefix. monerosim gives
/// each GML node its own /24 (`src/ip/as_manager.rs`), so this moves a
/// fraction of eligible honest daemons onto shared GML nodes, `per_prefix` at
/// a time, inside their home region. Applied after the base distribution and
/// before per-agent `topology_node` pins (which always win). Absent = today's
/// behavior (every honest node keeps its own /24).
#[derive(Debug, Serialize, Deserialize, Clone, Copy, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PrefixSharingConfig {
    /// Fraction of eligible honest daemons to co-locate. Must be in `[0.0, 1.0]`.
    pub fraction: f64,
    /// How many co-located agents share one GML node (one /24). Must be in
    /// `[2, 200]`; 11 is the S11 dense-prefix figure, itself an upper bound
    /// since a BGP prefix is often wider than a /24.
    pub per_prefix: u32,
}

/// Distribution configuration for GML network topologies.
///
/// Controls how simulation agents are placed across the network topology nodes.
/// By default, agents are distributed globally across all geographic regions
/// to simulate a realistic Internet deployment.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Distribution {
    /// The distribution strategy to use
    #[serde(default)]
    pub strategy: DistributionStrategy,
    /// Custom region weights (only used with Weighted strategy)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub weights: Option<RegionWeights>,
    /// Honest-node /24 co-location (gap G5). Absent = no sharing (default).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub prefix_sharing: Option<PrefixSharingConfig>,
}

impl Default for Distribution {
    fn default() -> Self {
        Self {
            strategy: DistributionStrategy::Global,
            weights: None,
            prefix_sharing: None,
        }
    }
}

/// Unified configuration that supports only agent mode
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub general: GeneralConfig,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub network: Option<Network>,
    pub agents: AgentDefinitions,
    /// Optional performance-tuning knobs that don't fit neatly into
    /// `general:`. Existing perf fields (runahead, parallelism, process_threads,
    /// shadow_log_level) stay in `general:` for backward compat — this
    /// stanza is for additions, currently just one Shadow-level toggle.
    #[serde(default)]
    pub performance: PerformanceConfig,
    /// Machine-readable description written by `scripts/generate_config.py`
    /// for analysis tools. The generator never reads it; it is accepted so
    /// `deny_unknown_fields` does not reject those files.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub metadata: Option<serde_yaml::Value>,
}

/// Shadow / sim-engine performance knobs. All fields default to the
/// safer / more accurate setting; flip them to trade accuracy for
/// wall-time speedup when you've decided you don't need the precision.
#[derive(Debug, Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct PerformanceConfig {
    /// When true (default), Shadow charges simulated time for every
    /// syscall — even ones that don't actually block in the host
    /// kernel. Setting to false skips that cost for non-blocking
    /// syscalls. Faster sim, slightly looser syscall-timing fidelity.
    /// Safe for Monero workloads — they don't hinge on sub-microsecond
    /// syscall accuracy.
    #[serde(default = "default_model_unblocked_syscall_latency")]
    pub model_unblocked_syscall_latency: bool,
    /// Simulated time Shadow charges per vDSO call (clock_gettime and
    /// friends), e.g. "100ns". Unset = Shadow's default (10 ns). Passed
    /// through as experimental.unblocked_vdso_latency.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_latency: Option<String>,
    /// Once a thread has made more than this many vDSO calls in a row with no
    /// other syscall in between (a busy loop on the clock), charge
    /// `unblocked_vdso_busy_latency` per call instead. Unset or 0 = off.
    /// Needs shadowformonero >= v0.2.5. Passed through as
    /// experimental.unblocked_vdso_busy_threshold; `--bootfast` sets it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_busy_threshold: Option<u64>,
    /// Simulated time charged per vDSO call past the busy threshold, e.g.
    /// "1 us". Passed through as experimental.unblocked_vdso_busy_latency.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_busy_latency: Option<String>,
}

impl Default for PerformanceConfig {
    fn default() -> Self {
        PerformanceConfig {
            model_unblocked_syscall_latency: default_model_unblocked_syscall_latency(),
            unblocked_vdso_latency: None,
            unblocked_vdso_busy_threshold: None,
            unblocked_vdso_busy_latency: None,
        }
    }
}

impl Config {
    /// Validate the configuration
    pub fn validate(&self) -> Result<(), ValidationError> {
        // Validate general settings
        if self.general.stop_time.is_empty() {
            return Err(ValidationError::InvalidGeneral(
                "stop_time cannot be empty".to_string(),
            ));
        }

        // Validate network settings
        if let Some(network) = &self.network {
            match network {
                Network::Gml {
                    path,
                    peer_mode,
                    seed_nodes,
                    distribution,
                    ..
                } => {
                    if path.is_empty() {
                        return Err(ValidationError::InvalidNetwork(
                            "GML path cannot be empty".to_string(),
                        ));
                    }
                    Self::validate_peer_config(peer_mode, seed_nodes)?;
                    if let Some(dist) = distribution {
                        Self::validate_prefix_sharing(dist.prefix_sharing.as_ref())?;
                    }
                }
                Network::Switch {
                    network_type,
                    peer_mode,
                    seed_nodes,
                    ..
                } => {
                    if network_type.is_empty() {
                        return Err(ValidationError::InvalidNetwork(
                            "Network type cannot be empty for Switch".to_string(),
                        ));
                    }
                    Self::validate_peer_config(peer_mode, seed_nodes)?;
                }
            }
        }

        Ok(())
    }

    /// Daemon nodes, counted the way `scripts/scenario_parser.py` counted them
    /// for its (now removed) native_preemption rule: an agent with a `daemon`
    /// key, or a `daemon_0` / `daemon_1` phase. Script-only agents do not
    /// count, and neither do the fallback seed hosts monerosim adds in `auto`
    /// mode (the parser added those after counting).
    pub fn daemon_node_count(&self) -> usize {
        let auto_seed = |id: &str| {
            self.general.fallback_seeds == FallbackSeedsMode::Auto
                && id.strip_prefix("monero-seed-").is_some_and(|n| {
                    n.len() == 3 && n.parse::<u32>().is_ok_and(|n| (1..=6).contains(&n))
                })
        };
        self.agents
            .agents
            .iter()
            .filter(|(id, a)| {
                !auto_seed(id)
                    && (a.daemon.is_some()
                        || a.daemon_phases
                            .as_ref()
                            .is_some_and(|p| p.contains_key(&0) || p.contains_key(&1)))
            })
            .count()
    }

    /// The counts run_sim.sh's preflight needs, on one line (`--summary`):
    /// `<agents> <miners> <users> <relays> <fallback seed hosts> <parallelism>
    /// <stop_time>`. Agents are the `agents:` entries (the fallback seeds the
    /// generator adds in `auto` mode are not among them); miners are the agents
    /// with a `hashrate`; users and relays are counted by the `user-` and
    /// `relay-` id prefixes the config generators use; `parallelism` 0 = auto.
    /// `stop_time` comes last because a duration may contain spaces.
    pub fn summary_line(&self) -> String {
        let agents = &self.agents.agents;
        let prefixed = |p: &str| agents.keys().filter(|id| id.starts_with(p)).count();
        let seed_hosts = match self.general.fallback_seeds {
            FallbackSeedsMode::Auto => 6,
            FallbackSeedsMode::Custom => prefixed("monero-seed-"),
            FallbackSeedsMode::Off => 0,
        };
        format!(
            "{} {} {} {} {} {} {}",
            agents.len(),
            agents.values().filter(|a| a.is_miner()).count(),
            prefixed("user-"),
            prefixed("relay-"),
            seed_hosts,
            self.general.parallelism,
            self.general.stop_time
        )
    }

    /// `Some(daemon count)` when `general.native_preemption` is unset and the
    /// config is large enough that the generator turns it on by itself.
    /// Cooperative scheduling can freeze a whole sim when a monerod hits an
    /// LMDB map resize at scale (see `scripts/timing_constants.py`).
    pub fn auto_native_preemption(&self) -> Option<usize> {
        if self.general.native_preemption.is_some() {
            return None;
        }
        let n = self.daemon_node_count();
        (n >= LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD).then_some(n)
    }

    /// Validate `peer_mode` against `seed_nodes` (a list of agent ids). The
    /// checks that need the agents (unknown ids, template sizes, ...) are in
    /// `topology::validate_network_modes`.
    fn validate_peer_config(
        peer_mode: &Option<PeerMode>,
        seed_nodes: &Option<Vec<String>>,
    ) -> Result<(), ValidationError> {
        if let Some(nodes) = seed_nodes {
            if nodes.is_empty() {
                return Err(ValidationError::InvalidNetwork(
                    "seed_nodes cannot be an empty list".to_string(),
                ));
            }
            if matches!(peer_mode, Some(PeerMode::Hardcoded)) {
                return Err(ValidationError::InvalidNetwork(
                    "seed_nodes cannot be used with peer_mode Hardcoded: that mode has no \
                     peer discovery"
                        .to_string(),
                ));
            }
        }

        Ok(())
    }

    /// Validate `network.distribution.prefix_sharing` ranges (gap G5).
    fn validate_prefix_sharing(
        prefix_sharing: Option<&PrefixSharingConfig>,
    ) -> Result<(), ValidationError> {
        if let Some(ps) = prefix_sharing {
            if !(0.0..=1.0).contains(&ps.fraction) {
                return Err(ValidationError::InvalidNetwork(format!(
                    "distribution.prefix_sharing.fraction must be in [0.0, 1.0], got {}",
                    ps.fraction
                )));
            }
            if !(2..=200).contains(&ps.per_prefix) {
                return Err(ValidationError::InvalidNetwork(format!(
                    "distribution.prefix_sharing.per_prefix must be in [2, 200], got {}",
                    ps.per_prefix
                )));
            }
        }
        Ok(())
    }
}

/// Shared general configuration
#[derive(Debug, Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct GeneralConfig {
    #[serde(deserialize_with = "deserialize_duration_string")]
    pub stop_time: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub python_venv: Option<String>,
    #[serde(default = "default_simulation_seed")]
    pub simulation_seed: u64,
    /// `--log-level` of every Python agent: DEBUG, INFO, WARNING or ERROR
    /// (default INFO).
    #[serde(default = "default_agent_log_level")]
    pub agent_log_level: String,
    /// Shadow parallelism: number of worker threads
    /// - 0 = auto-detect CPU cores (default, fastest)
    /// - 1 = single-threaded (required for deterministic runs)
    /// - N = use N worker threads
    #[serde(default = "default_parallelism")]
    pub parallelism: u32,
    /// Enable DNS server for monerod peer discovery
    /// When enabled, a DNS server agent is created and monerod uses DNS_PUBLIC to connect to it
    #[serde(skip_serializing_if = "Option::is_none")]
    pub enable_dns_server: Option<bool>,
    /// TTL in seconds for difficulty caching in autonomous miners
    /// Reduces RPC calls by caching difficulty (default: 30 seconds)
    #[serde(default = "default_difficulty_cache_ttl")]
    pub difficulty_cache_ttl: u32,
    /// Shadow log level (trace, debug, info, warn, error)
    /// Lower levels reduce I/O overhead (default: "info")
    #[serde(default = "default_shadow_log_level")]
    pub shadow_log_level: String,
    /// Shadow runahead duration (e.g., "1ms", "10ms")
    /// Experimental: may improve simulation speed at cost of accuracy
    #[serde(skip_serializing_if = "Option::is_none")]
    pub runahead: Option<String>,
    /// Bootstrap end time - Shadow provides high bandwidth/no packet loss until this time
    /// Useful for allowing network to settle before applying realistic constraints
    /// Format: e.g., "7200s" or "2h"
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bootstrap_end_time: Option<String>,
    /// Show simulation progress on stderr (default: true for visibility)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub progress: Option<bool>,
    /// Thread-pool size inside each simulated daemon: monerod gets
    /// --max-concurrency=N --prep-blocks-threads=N, cuprated pins its pools to N.
    /// Not applied to wallet-rpc or agents, and NOT Shadow's worker threads
    /// (that is `parallelism`); cost scales with N x daemons.
    /// - None: 1 (orchestrator default)
    /// - 0: omit the monerod flags, so every node sizes its pools from the
    ///   host core count (cuprated falls back to 2)
    /// - 1: single-threaded (deterministic)
    /// - 2+: use specified thread count
    #[serde(skip_serializing_if = "Option::is_none")]
    pub process_threads: Option<u32>,

    /// Enable Shadow native preemption for CPU-bound threads.
    /// Helps prevent thread starvation but breaks determinism.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub native_preemption: Option<bool>,

    /// Default daemon options applied to all agents (can be overridden per-agent)
    /// Example: { "log-level": 1, "no-zmq": true, "db-sync-mode": "fastest" }
    #[serde(skip_serializing_if = "Option::is_none")]
    pub daemon_defaults: Option<BTreeMap<String, OptionValue>>,

    /// Default wallet options applied to all agents (can be overridden per-agent)
    /// Example: { "log-level": 1 }
    #[serde(skip_serializing_if = "Option::is_none")]
    pub wallet_defaults: Option<BTreeMap<String, OptionValue>>,

    /// Directory for inter-agent communication files (registries, wallets, locks).
    #[serde(default = "default_shared_dir")]
    pub shared_dir: String,

    /// Base directory for per-agent monerod data directories.
    /// Each agent gets `{daemon_data_dir}/monero-{agent_id}`.
    #[serde(default = "default_daemon_data_dir")]
    pub daemon_data_dir: String,

    /// How to populate hosts at Monero's hardcoded fallback seed IPs.
    /// See `FallbackSeedsMode` for semantics.
    ///
    /// Note: this is **distinct from `network.seed_nodes`** (a list of agent
    /// ids that selects the seed list in Dynamic and Hybrid modes; Hardcoded
    /// rejects it). This field is a mode enum controlling Monero's hardcoded
    /// *fallback* IPs. Both fields can coexist in one config.
    #[serde(default)]
    pub fallback_seeds: FallbackSeedsMode,

    /// Where the daemons' console output goes. `discard` (default): stdout to
    /// /dev/null via a wrapper; the daemon's log file has every line stdout
    /// had, stderr is kept. `keep`: today's behaviour, Shadow writes
    /// `<binary>.<id>.stdout`.
    #[serde(default)]
    pub daemon_stdout: DaemonStdout,

    /// Fraction of non-seed nodes (per role) that accept inbound P2P
    /// connections. `1.0` (default) = every node reachable — the historical
    /// "perfect network". Lower values make the complement unreachable with
    /// a synthetic firewall: Shadow's `blocked_inbound_ports` on the host
    /// drops new inbound connections to its P2P port, while the node still
    /// dials out and forms its outbound peers. This mimics mainnet's NAT
    /// majority (~15% reachable). Whether such a node also stops advertising
    /// its port (monerod `--hide-my-port`) is the separate `hidden_fraction`.
    /// Seeds and miners are ALWAYS reachable (bootstrap backbone) regardless.
    /// Selection of which nodes are unreachable is deterministic from
    /// `simulation_seed`. Overridable by `--reachable` on the CLI.
    /// See docs/20260618_mainnet_topology_targets.md.
    #[serde(default = "default_reachable_fraction")]
    pub reachable_fraction: f64,

    /// Per-role overrides for `reachable_fraction`. OVERRIDE semantics, not
    /// multiply: a role listed here REPLACES the global for that role (what
    /// you write is what you get). Roles: `user`, `relay`. (Seeds/miners are
    /// always reachable, so listing them has no effect.)
    /// Example: `{ user: 0.15, relay: 0.10 }`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reachable_by_role: Option<BTreeMap<String, f64>>,

    /// Fraction of non-seed/miner nodes that run `--hide-my-port` (the daemon
    /// flag: monerod stops advertising its P2P port, but still accepts inbound
    /// if dialed). Independent of `reachable_fraction` (which is now the
    /// physical firewall): it is a fraction of the same pool, however many
    /// nodes are firewalled. Default 0.0 = nobody hidden. Hidden nodes are
    /// drawn from the same seeded ordering as the firewalled set, so when
    /// `hidden_fraction <= 1 - reachable_fraction` every hidden node is also
    /// firewalled (a node hides because it is unreachable). With
    /// `reachable_by_role` the hidden nodes are taken from the firewalled ones
    /// first, then from the other eligible nodes, so they nest inside the
    /// firewalled set whenever they fit in it.
    #[serde(default = "default_hidden_fraction")]
    pub hidden_fraction: f64,

    /// Peer-turnover configuration. When present, eligible relay nodes cycle
    /// offline/online during the run: the daemon is stopped via Shadow
    /// `shutdown_time` (SIGTERM → graceful exit) and a fresh daemon is
    /// restarted on the SAME data-dir, so chain state persists across the
    /// restart — exactly a real node leaving and rejoining. This breaks peer
    /// recurrence: no relay stays in another node's connection rotation for
    /// the whole run, capping the tx-gap connection-duration metric and (the
    /// hypothesis under test) collapsing the over-heavy >6h tail toward
    /// mainnet's ~1.5%. Turnover covers every non-seed, non-miner daemon node
    /// (relays AND users) not pinned always-on via `hide-my-port: false`
    /// (e.g. supernodes). For a user only the daemon cycles — its wallet-rpc
    /// and tx-agent stay up and reconnect on restart. Miners, seeds and
    /// pinned supernodes stay always-on (continuous block production +
    /// bootstrap backbone). Selection and per-session lengths are
    /// deterministic from `simulation_seed`.
    /// None = no turnover (historical behavior). Enable/override on the CLI with
    /// `--turnover-session`. See docs/20260618_mainnet_topology_targets.md.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub turnover: Option<TurnoverConfig>,

    /// Node-implementation selection. Maps an implementation id (e.g.
    /// `"cuprated"`) to the FRACTION of eligible relay-class nodes that should
    /// run it; the remainder run monerod (the implicit default). Generalizes to
    /// a third node type by adding another entry. Fractions are of the total
    /// eligible pool and should sum to <= 1.0. Default empty = every node runs
    /// monerod (generated output unchanged). Assignment is deterministic from
    /// `simulation_seed`. cuprate nodes are relay-class (no wallet/mining) and
    /// are gated until the P3b seed override — see `experimental_cuprate_boot`.
    /// Design: docs/20260723_multi_node_type_architecture.md.
    #[serde(default)]
    pub node_implementations: BTreeMap<String, f64>,

    /// Opt into placing cuprate nodes before their seed override lands (P3b):
    /// they boot under Shadow but find no peers (FakeChain ships no configurable
    /// seeds yet), so this is for boot-testing only. Default false = selecting
    /// cuprate is rejected at generation time with a clear error.
    #[serde(default)]
    pub experimental_cuprate_boot: bool,

    /// Block-production mode. Absent = `generateblocks` (historical). See
    /// docs/NATIVE_MINING.md and docs/superpowers/specs/2026-09-10-native-mining-design.md.
    #[serde(default)]
    pub mining: MiningConfig,

    /// Block-reward schedule. Absent = stock emission (fresh-chain ~35 XMR
    /// rewards). `mode: tail` = mainnet's tail emission (0.6 XMR/block) from
    /// `from_height` on. See docs/TAIL_EMISSION.md.
    #[serde(default)]
    pub emission: EmissionConfig,

    /// Whether the config sets `fresh_blockchain`, a key that never did
    /// anything. Accepted so older configs load; `config_warnings` reports it.
    #[serde(
        default,
        rename = "fresh_blockchain",
        skip_serializing,
        deserialize_with = "key_is_set"
    )]
    pub sets_fresh_blockchain: bool,

    /// The same for `log_level`, which nothing ever read.
    #[serde(
        default,
        rename = "log_level",
        skip_serializing,
        deserialize_with = "key_is_set"
    )]
    pub sets_log_level: bool,
}

/// `true` for a key that is present, whatever its value.
fn key_is_set<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<bool, D::Error> {
    serde::de::IgnoredAny::deserialize(deserializer).map(|_| true)
}

/// Default reachable fraction: 1.0 = all nodes reachable (perfect network).
fn default_reachable_fraction() -> f64 {
    1.0
}

/// Default hidden fraction: 0.0 = no node runs --hide-my-port.
fn default_hidden_fraction() -> f64 {
    0.0
}

/// Peer-turnover parameters (see `GeneralConfig::turnover`). Online sessions and
/// offline gaps are drawn from exponential distributions (memoryless turnover)
/// around the given means, seeded deterministically per node + session index.
#[derive(Debug, Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct TurnoverConfig {
    /// Mean ONLINE session length, e.g. "2h". Exponentially distributed.
    #[serde(deserialize_with = "deserialize_duration_string")]
    pub mean_session: String,
    /// Mean OFFLINE gap between sessions, e.g. "30m". Exponentially distributed.
    #[serde(deserialize_with = "deserialize_duration_string")]
    pub mean_downtime: String,
    /// Fraction of eligible nodes that cycle (default 1.0 = all). The
    /// complement stays always-on. Selected deterministically by seed.
    #[serde(default = "default_turnover_fraction")]
    pub fraction: f64,
    /// Optional floor on any single session (default 300s) so a restarting
    /// node has time to sync and serve before it leaves again.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "deserialize_duration_string_option"
    )]
    pub min_session: Option<String>,
    /// Optional ceiling on any single session (e.g. "6h"). Omit to let the
    /// exponential tail run free (the >6h share then emerges from the mean
    /// rather than being clamped); set it to hard-bound the tail.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "deserialize_duration_string_option"
    )]
    pub max_session: Option<String>,
    /// Optional floor on offline gaps (default 30s) — long enough for the
    /// stopped daemon to release its P2P/RPC ports before the next start
    /// (matches the proven phase-gap minimum).
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "deserialize_duration_string_option"
    )]
    pub min_downtime: Option<String>,
}

/// Default turnover participation fraction: 1.0 = every eligible node cycles.
fn default_turnover_fraction() -> f64 {
    1.0
}

/// Disposition of daemon stdout (`general.daemon_stdout`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum DaemonStdout {
    #[default]
    Discard,
    Keep,
}

/// Block-production mode (see docs/NATIVE_MINING.md).
#[derive(Debug, Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum MiningMode {
    /// A Python agent per miner fires the `generateblocks` RPC on a seeded
    /// Poisson schedule (historical behaviour; `hashrate` is a weight).
    Generateblocks,
    /// monerod's own miner thread mines, throttled by
    /// `--sim-hash-interval-ms` (patches/monero-sim-mining.patch); `hashrate`
    /// is LITERAL hashes per second and monerod's difficulty algorithm drives
    /// block timing. Miners run `monerod-sim`.
    Native,
}

impl Default for MiningMode {
    fn default() -> Self {
        MiningMode::Generateblocks
    }
}

/// Block-reward schedule (see docs/TAIL_EMISSION.md).
#[derive(Debug, Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Default)]
#[serde(rename_all = "snake_case")]
pub enum EmissionMode {
    /// Stock Monero emission for a fresh chain.
    #[default]
    Stock,
    /// Flat tail-emission base reward (0.6 XMR) from `from_height` on, via
    /// `--sim-tail-emission-height` (patches/monero-sim-tail-emission.patch).
    Tail,
}

/// Height at which tail emission starts: a literal block height, or `auto`.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq, Eq)]
#[serde(untagged)]
pub enum EmissionHeight {
    Height(u64),
    /// The string "auto": enough full-emission blocks to fund every user.
    Keyword(String),
}

/// `general.emission` — the block-reward schedule.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq, Default)]
#[serde(deny_unknown_fields)]
pub struct EmissionConfig {
    #[serde(default)]
    pub mode: EmissionMode,
    /// Tail mode only. Absent = `auto`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from_height: Option<EmissionHeight>,
}

impl EmissionConfig {
    pub fn is_tail(&self) -> bool {
        self.mode == EmissionMode::Tail
    }
}

/// `general.mining` — how blocks get produced.
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MiningConfig {
    #[serde(default)]
    pub mode: MiningMode,
    /// Native mode only: allocate the full ~2 GB RandomX dataset per miner
    /// (~1-2 ms/hash) instead of light mode (~20 ms/hash). Default true —
    /// with literal hashrates light mode is too slow (spec §7).
    #[serde(default = "default_rx_full_dataset")]
    pub rx_full_dataset: bool,
    /// Difficulty-preload chain snapshot (native mode only). `off`
    /// (default) = no preload, unconditionally — the cold-start warm-up
    /// every config had before presets existed. It is the default since
    /// 2026-09-26: `auto` was, and the moment a preset matching a common
    /// hashrate landed (`h10`, 10 h/s) every legacy 10 h/s config silently
    /// started at height 336 on an established difficulty instead of at
    /// genesis, with an INFO line as the only signal. `auto` (soft) = pick
    /// the repo preset under `chain_snapshots/` whose `total_hashrate` and
    /// `monero_pin` match this run; if none exists, warns and continues
    /// without a snapshot rather than erroring — several matches is still
    /// a hard error. Configs that want a preset say so. Anything else
    /// names a preset directly (a bare name resolves to
    /// `chain_snapshots/<name>/`, anything containing `/` is used as a path
    /// as-is) and is a hard error if missing/mismatched. YAML booleans are
    /// accepted as aliases (`false` == `off`, `true` == `auto`) since
    /// `scripts/scenario_parser.py`'s PyYAML round-trip can turn an
    /// unquoted `off` into one. See docs/CHAIN_SNAPSHOT.md.
    #[serde(
        default = "default_chain_snapshot",
        deserialize_with = "deserialize_chain_snapshot"
    )]
    pub chain_snapshot: String,
}

fn default_rx_full_dataset() -> bool {
    true
}

fn default_chain_snapshot() -> String {
    "off".to_string()
}

/// Accept a plain string (`"auto"`, `"off"`, a preset name/path) or a YAML
/// boolean alias (`false` == `off`, `true` == `auto`) — see
/// `chain_snapshot`'s doc comment.
fn deserialize_chain_snapshot<'de, D>(deserializer: D) -> Result<String, D::Error>
where
    D: serde::Deserializer<'de>,
{
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum StringOrBool {
        Bool(bool),
        String(String),
    }
    Ok(match StringOrBool::deserialize(deserializer)? {
        StringOrBool::Bool(true) => "auto".to_string(),
        StringOrBool::Bool(false) => "off".to_string(),
        StringOrBool::String(s) => s,
    })
}

impl Default for MiningConfig {
    fn default() -> Self {
        Self {
            mode: MiningMode::default(),
            rx_full_dataset: default_rx_full_dataset(),
            chain_snapshot: default_chain_snapshot(),
        }
    }
}

impl MiningConfig {
    pub fn is_native(&self) -> bool {
        self.mode == MiningMode::Native
    }
}

/// Agent definitions - named map of agents
/// Each key is the agent ID (e.g., "miner_001", "user_001")
#[derive(Debug, Serialize)]
pub struct AgentDefinitions {
    /// Named agents map - agent_id -> AgentConfig
    #[serde(flatten)]
    pub agents: BTreeMap<String, AgentConfig>,
}

/// Read the agents map entry by entry so that an error inside one agent
/// (unknown key, bad type) names the agent. A derived `#[serde(flatten)]`
/// map buffers its values and reports the error at "agents" with no id.
impl<'de> Deserialize<'de> for AgentDefinitions {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        use serde::de::{Error, MapAccess, Visitor};

        struct AgentsVisitor;
        impl<'de> Visitor<'de> for AgentsVisitor {
            type Value = AgentDefinitions;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a mapping of agent id to agent definition")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
                let mut agents = BTreeMap::new();
                while let Some(id) = map.next_key::<String>()? {
                    let agent: AgentConfig = map
                        .next_value()
                        .map_err(|e| A::Error::custom(format!("agent '{id}': {e}")))?;
                    if agents.insert(id.clone(), agent).is_some() {
                        return Err(A::Error::custom(format!("agent '{id}' is defined twice")));
                    }
                }
                Ok(AgentDefinitions { agents })
            }
        }
        deserializer.deserialize_map(AgentsVisitor)
    }
}

/// Daemon selection strategy for wallet-only agents connecting to remote public nodes
#[derive(Debug, Serialize, Deserialize, Clone, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum DaemonSelectionStrategy {
    /// Randomly select from available public nodes
    Random,
    /// Use the first available public node
    First,
    /// Round-robin through available public nodes
    RoundRobin,
}

impl Default for DaemonSelectionStrategy {
    fn default() -> Self {
        DaemonSelectionStrategy::Random
    }
}

impl DaemonSelectionStrategy {
    /// Convert the strategy to its string representation for CLI arguments
    pub fn as_str(&self) -> &'static str {
        match self {
            DaemonSelectionStrategy::Random => "random",
            DaemonSelectionStrategy::First => "first",
            DaemonSelectionStrategy::RoundRobin => "round_robin",
        }
    }
}

/// Daemon configuration supporting local daemon, remote daemon, or no daemon
#[derive(Debug, Serialize, Deserialize, Clone)]
#[serde(untagged, deny_unknown_fields)]
pub enum DaemonConfig {
    /// Local daemon - runs monerod on the agent (e.g., "monerod")
    Local(String),
    /// Remote daemon - connects to another daemon for wallet-only agents
    Remote {
        /// "auto" for automatic discovery from public nodes, or specific "ip:port"
        address: String,
        /// Selection strategy when address is "auto"
        #[serde(skip_serializing_if = "Option::is_none")]
        strategy: Option<DaemonSelectionStrategy>,
    },
}

/// Network configuration, supporting different topology types.
///
/// Deserialized by key presence (`path` means GML, `type` means switch), see
/// the `Deserialize` impl below, so an inner error names its field instead of
/// "data did not match any variant of untagged enum Network".
#[derive(Debug, Serialize, Clone)]
#[serde(untagged)]
pub enum Network {
    Switch {
        #[serde(rename = "type")]
        network_type: String, // e.g., "1_gbit_switch"
        #[serde(skip_serializing_if = "Option::is_none")]
        bandwidth: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        latency: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        peer_mode: Option<PeerMode>,
        #[serde(skip_serializing_if = "Option::is_none")]
        seed_nodes: Option<Vec<String>>,
        #[serde(skip_serializing_if = "Option::is_none")]
        topology: Option<Topology>,
    },
    Gml {
        path: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        peer_mode: Option<PeerMode>,
        #[serde(skip_serializing_if = "Option::is_none")]
        seed_nodes: Option<Vec<String>>,
        #[serde(skip_serializing_if = "Option::is_none")]
        topology: Option<Topology>,
        /// Agent distribution strategy across the GML topology.
        /// Defaults to Global (distribute across all regions).
        #[serde(skip_serializing_if = "Option::is_none")]
        distribution: Option<Distribution>,
    },
}

impl<'de> Deserialize<'de> for Network {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        use serde::de::{Error, MapAccess, Visitor};

        struct NetworkVisitor;
        impl<'de> Visitor<'de> for NetworkVisitor {
            type Value = Network;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a mapping with `path` (GML topology) or `type` (switch)")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Network, A::Error> {
                let mut path: Option<String> = None;
                let mut network_type: Option<String> = None;
                let mut bandwidth: Option<String> = None;
                let mut latency: Option<String> = None;
                let mut peer_mode: Option<PeerMode> = None;
                let mut seed_nodes: Option<Vec<String>> = None;
                let mut topology: Option<Topology> = None;
                let mut distribution: Option<Distribution> = None;
                while let Some(key) = map.next_key::<String>()? {
                    match key.as_str() {
                        "path" => path = Some(map.next_value()?),
                        "type" => network_type = Some(map.next_value()?),
                        "bandwidth" => bandwidth = map.next_value()?,
                        "latency" => latency = map.next_value()?,
                        "peer_mode" => peer_mode = map.next_value()?,
                        "seed_nodes" => seed_nodes = map.next_value()?,
                        "topology" => topology = map.next_value()?,
                        "distribution" => distribution = map.next_value()?,
                        other => {
                            return Err(A::Error::custom(format!(
                                "unknown key `{other}` in network; a GML network takes path, \
                                 peer_mode, seed_nodes, topology, distribution; a switch takes \
                                 type, bandwidth, latency, peer_mode, seed_nodes, topology"
                            )))
                        }
                    }
                }
                match (path, network_type) {
                    (Some(_), Some(_)) => Err(A::Error::custom(
                        "set `path` (GML topology) or `type` (switch), not both",
                    )),
                    (None, None) => Err(A::Error::custom(
                        "needs `path` (a GML topology file) or `type` (e.g. 1_gbit_switch)",
                    )),
                    (Some(path), None) => {
                        for (key, set) in [
                            ("bandwidth", bandwidth.is_some()),
                            ("latency", latency.is_some()),
                        ] {
                            if set {
                                return Err(A::Error::custom(format!(
                                    "`{key}` only applies to a switch network (`type`), not a GML `path`"
                                )));
                            }
                        }
                        Ok(Network::Gml {
                            path,
                            peer_mode,
                            seed_nodes,
                            topology,
                            distribution,
                        })
                    }
                    (None, Some(network_type)) => {
                        if distribution.is_some() {
                            return Err(A::Error::custom(
                                "`distribution` only applies to a GML network (`path`), not a switch `type`",
                            ));
                        }
                        Ok(Network::Switch {
                            network_type,
                            bandwidth,
                            latency,
                            peer_mode,
                            seed_nodes,
                            topology,
                        })
                    }
                }
            }
        }
        deserializer.deserialize_map(NetworkVisitor)
    }
}

/// Default implementations
impl Default for GeneralConfig {
    fn default() -> Self {
        Self {
            stop_time: "1h".to_string(),
            python_venv: None,
            simulation_seed: default_simulation_seed(),
            agent_log_level: default_agent_log_level(),
            parallelism: default_parallelism(),
            enable_dns_server: None,
            difficulty_cache_ttl: default_difficulty_cache_ttl(),
            shadow_log_level: default_shadow_log_level(),
            runahead: None,
            bootstrap_end_time: None,
            progress: Some(true),     // Default to showing progress
            process_threads: Some(1), // Default to single-threaded for determinism
            native_preemption: None,  // Shadow default (false) applies when unset
            daemon_defaults: None,    // No daemon defaults by default
            wallet_defaults: None,    // No wallet defaults by default
            shared_dir: default_shared_dir(),
            daemon_data_dir: default_daemon_data_dir(),
            fallback_seeds: FallbackSeedsMode::default(),
            daemon_stdout: DaemonStdout::default(),
            reachable_fraction: default_reachable_fraction(),
            reachable_by_role: None,
            hidden_fraction: default_hidden_fraction(),
            turnover: None,
            node_implementations: BTreeMap::new(),
            experimental_cuprate_boot: false,
            mining: MiningConfig::default(),
            emission: EmissionConfig::default(),
            sets_fresh_blockchain: false,
            sets_log_level: false,
        }
    }
}

impl Default for Network {
    fn default() -> Self {
        Network::Switch {
            network_type: "1_gbit_switch".to_string(),
            bandwidth: None,
            latency: None,
            peer_mode: Some(PeerMode::Dynamic),
            seed_nodes: None,
            topology: Some(Topology::Dag), // Default to DAG for backward compatibility
        }
    }
}

#[cfg(test)]
mod mining_config_tests {
    use super::*;

    #[test]
    fn mining_defaults_to_generateblocks_with_full_dataset() {
        let yaml = "stop_time: 1h\n";
        let g: GeneralConfig = serde_yaml::from_str(yaml).unwrap();
        assert_eq!(g.mining.mode, MiningMode::Generateblocks);
        assert!(g.mining.rx_full_dataset);
        assert!(!g.mining.is_native());
    }

    #[test]
    fn mining_native_parses_and_overrides_dataset() {
        let yaml = "stop_time: 1h\nmining:\n  mode: native\n  rx_full_dataset: false\n";
        let g: GeneralConfig = serde_yaml::from_str(yaml).unwrap();
        assert_eq!(g.mining.mode, MiningMode::Native);
        assert!(!g.mining.rx_full_dataset);
        assert!(g.mining.is_native());
    }

    #[test]
    fn mining_rejects_unknown_mode() {
        let yaml = "stop_time: 1h\nmining:\n  mode: socket\n";
        assert!(serde_yaml::from_str::<GeneralConfig>(yaml).is_err());
    }

    #[test]
    fn chain_snapshot_defaults_to_off() {
        // A preset matching a common hashrate must never graft itself into a
        // config that did not ask for one (2026-09-26: h10 vs 22 legacy
        // 10 h/s configs).
        let yaml = "stop_time: 1h\nmining:\n  mode: native\n";
        let g: GeneralConfig = serde_yaml::from_str(yaml).unwrap();
        assert_eq!(g.mining.chain_snapshot, "off");
    }

    #[test]
    fn chain_snapshot_parses_explicit_value() {
        let yaml = "stop_time: 1h\nmining:\n  mode: native\n  chain_snapshot: off\n";
        let g: GeneralConfig = serde_yaml::from_str(yaml).unwrap();
        assert_eq!(g.mining.chain_snapshot, "off");
    }

    #[test]
    fn chain_snapshot_accepts_quoted_off_and_auto() {
        let g: GeneralConfig = serde_yaml::from_str(
            "stop_time: 1h\nmining:\n  mode: native\n  chain_snapshot: \"off\"\n",
        )
        .unwrap();
        assert_eq!(g.mining.chain_snapshot, "off");
        let g: GeneralConfig = serde_yaml::from_str(
            "stop_time: 1h\nmining:\n  mode: native\n  chain_snapshot: \"auto\"\n",
        )
        .unwrap();
        assert_eq!(g.mining.chain_snapshot, "auto");
    }

    #[test]
    fn chain_snapshot_accepts_yaml_bool_aliases() {
        // `false` == off — this is what scripts/scenario_parser.py's PyYAML
        // round-trip turns an unquoted `off` into.
        let g: GeneralConfig = serde_yaml::from_str(
            "stop_time: 1h\nmining:\n  mode: native\n  chain_snapshot: false\n",
        )
        .unwrap();
        assert_eq!(g.mining.chain_snapshot, "off");
        // `true` == auto.
        let g: GeneralConfig = serde_yaml::from_str(
            "stop_time: 1h\nmining:\n  mode: native\n  chain_snapshot: true\n",
        )
        .unwrap();
        assert_eq!(g.mining.chain_snapshot, "auto");
    }
}

#[cfg(test)]
mod daemon_stdout_tests {
    use super::*;

    #[test]
    fn daemon_stdout_defaults_to_discard() {
        let g: GeneralConfig = serde_yaml::from_str("stop_time: 1h\n").unwrap();
        assert_eq!(g.daemon_stdout, DaemonStdout::Discard);
    }
    #[test]
    fn daemon_stdout_keep_parses() {
        let g: GeneralConfig =
            serde_yaml::from_str("stop_time: 1h\ndaemon_stdout: keep\n").unwrap();
        assert_eq!(g.daemon_stdout, DaemonStdout::Keep);
    }
    #[test]
    fn daemon_stdout_rejects_unknown_value() {
        assert!(
            serde_yaml::from_str::<GeneralConfig>("stop_time: 1h\ndaemon_stdout: quiet\n").is_err()
        );
    }
}
