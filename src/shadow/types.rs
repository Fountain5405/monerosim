//! Shadow-specific type definitions.
//!
//! This module contains type definitions for Shadow network simulator
//! configurations, including host definitions, process configurations,
//! network topology structures, and agent/miner registry types.

use serde::Serialize;
use std::collections::BTreeMap;

// ============================================================================
// Registry Types
// ============================================================================

/// Information about a miner agent in the simulation.
///
/// This structure contains details about miners that are used by the block
/// controller to manage mining operations and reward distribution.
#[derive(Serialize, Debug)]
pub struct MinerInfo {
    /// Unique identifier for the miner agent
    pub agent_id: String,
    /// IP address of the miner
    pub ip_addr: String,
    /// Wallet address for receiving mining rewards (populated at runtime)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub wallet_address: Option<String>,
    /// Mining weight/hashrate percentage (should sum to 100 across all miners)
    pub weight: f64,
}

/// Registry of all miners in the simulation.
///
/// This is written to `<shared_dir>/miners.json` (general.shared_dir) for use by
/// the block controller and mining coordination agents.
#[derive(Serialize, Debug)]
pub struct MinerRegistry {
    /// List of all miner agents
    pub miners: Vec<MinerInfo>,
}

/// Information about any agent (user, miner, or script) in the simulation.
///
/// This structure provides a comprehensive view of each agent's configuration,
/// network location, and capabilities.
///
/// Supports four agent types:
/// - Full agents: daemon=true, wallet=true
/// - Daemon-only: daemon=true, wallet=false
/// - Wallet-only: daemon=false, wallet=true, remote_daemon=Some(...)
/// - Script-only: daemon=false, wallet=false
#[derive(Serialize, Debug)]
pub struct AgentInfo {
    /// Unique identifier for the agent
    pub id: String,
    /// IP address assigned to the agent
    pub ip_addr: String,
    /// Whether this agent runs a local Monero daemon
    pub daemon: bool,
    /// Whether this agent has a wallet
    pub wallet: bool,
    /// Python script module path for agent behavior (if applicable)
    pub user_script: Option<String>,
    /// Custom attributes for agent configuration
    pub attributes: BTreeMap<String, String>,
    /// RPC port for wallet service
    #[serde(skip_serializing_if = "Option::is_none")]
    pub wallet_rpc_port: Option<u16>,
    /// RPC port for daemon service (None for wallet-only and script-only agents)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub daemon_rpc_port: Option<u16>,
    /// Whether this agent's daemon is available as a public node
    #[serde(skip_serializing_if = "Option::is_none")]
    pub is_public_node: Option<bool>,
    /// Remote daemon address for wallet-only agents (e.g., "auto" or "192.168.1.10:18081")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remote_daemon: Option<String>,
    /// Daemon selection strategy for wallet-only agents using "auto" (e.g., "random", "first", "round_robin")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub daemon_selection_strategy: Option<String>,
    /// Simulated-second windows `[start, end]` during which this agent's
    /// daemon is planned to be running (`end` null = until the end of the
    /// run): one per daemon process, sorted by start. Only agents with a
    /// local daemon carry it. The simulation monitor uses it to tell a node
    /// that is offline by design (turnover, daemon phases, a late start)
    /// from one that stopped answering.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub daemon_online_windows: Option<Vec<(u64, Option<u64>)>>,
}

/// Registry of all agents in the simulation.
///
/// This is written to `<shared_dir>/agent_registry.json` (general.shared_dir) for use by
/// all agents to discover each other and coordinate activities.
#[derive(Serialize, Debug)]
pub struct AgentRegistry {
    /// List of all agents in the simulation
    pub agents: Vec<AgentInfo>,
}

/// Information about a public node available for wallet-only agents.
///
/// Public nodes are daemon agents that have `is_public_node: true` attribute
/// and can accept connections from wallet-only agents.
#[derive(Serialize, Debug)]
pub struct PublicNodeInfo {
    /// Agent ID of the public node
    pub agent_id: String,
    /// IP address of the public node
    pub ip_addr: String,
    /// RPC port for daemon connections (typically 18081 for mainnet/regtest)
    pub rpc_port: u16,
    /// P2P port for network connections (typically 18080 for mainnet/regtest)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub p2p_port: Option<u16>,
    /// Status of the node (e.g., "available", "busy", "offline")
    pub status: String,
    /// Timestamp when this node was registered (Unix timestamp)
    pub registered_at: f64,
    /// Custom attributes from the agent configuration
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attributes: Option<BTreeMap<String, String>>,
}

/// Registry of public nodes available for wallet-only agents.
///
/// This is written to `<shared_dir>/public_nodes.json` (general.shared_dir) for use by
/// wallet-only agents to discover daemons they can connect to.
#[derive(Serialize, Debug)]
pub struct PublicNodeRegistry {
    /// List of all public nodes
    pub nodes: Vec<PublicNodeInfo>,
    /// Registry format version
    pub version: u32,
}

// ============================================================================
// Shadow Configuration Types
// ============================================================================

/// Main Shadow simulator configuration.
///
/// This is the root structure that gets serialized to YAML and consumed
/// by the Shadow network simulator.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowConfig {
    /// General simulation settings
    pub general: ShadowGeneral,
    /// Network topology configuration
    pub network: ShadowNetwork,
    /// Experimental Shadow features
    pub experimental: ShadowExperimental,
    /// Map of hostname to host configuration
    pub hosts: BTreeMap<String, ShadowHost>,
}

/// General Shadow simulation settings.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowGeneral {
    /// Simulation stop time in seconds
    pub stop_time: u64,
    /// Random seed for deterministic simulation
    /// Shadow uses this to seed all random number generators
    pub seed: u64,
    /// Number of parallel worker threads (1 = single-threaded for determinism)
    pub parallelism: u32,
    /// Whether to model unblocked syscall latency
    pub model_unblocked_syscall_latency: bool,
    /// Log level for Shadow (trace, debug, info, warn, error)
    pub log_level: String,
    /// Bootstrap end time - during bootstrap period, Shadow enables high bandwidth and no packet loss
    /// This helps networks settle before applying realistic constraints
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bootstrap_end_time: Option<String>,
    /// Show simulation progress on stderr
    pub progress: bool,
}

/// Experimental Shadow features configuration.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowExperimental {
    /// Runahead duration (optional, e.g., "1ms")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub runahead: Option<String>,
    /// Whether to use dynamic runahead
    pub use_dynamic_runahead: bool,
    /// Enable native preemption so CPU-bound threads don't starve other threads.
    /// Without this, monero-wallet-rpc's ring signature computation can monopolize
    /// the host and prevent the RPC handler thread from responding.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub native_preemption_enabled: Option<bool>,
    /// Simulated latency per vDSO call (Shadow default 10 ns when unset).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_latency: Option<String>,
    /// Consecutive vDSO calls after which `unblocked_vdso_busy_latency`
    /// applies (shadowformonero >= v0.2.5; off when unset).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_busy_threshold: Option<u64>,
    /// Simulated latency per vDSO call in a busy loop on the clock.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unblocked_vdso_busy_latency: Option<String>,
}

/// Shadow network configuration.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowNetwork {
    /// Network graph/topology definition
    pub graph: ShadowGraph,
    /// DNS server IP address for resolving unknown hostnames.
    /// When set, Shadow's getaddrinfo() will send UDP DNS queries to this address.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dns_server: Option<String>,
}

/// Shadow network graph definition.
///
/// Can represent either a simple switch network or a complex GML-based topology.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowGraph {
    /// Type of network graph (e.g., "1_gbit_switch" or "gml")
    #[serde(rename = "type")]
    pub graph_type: String,
    /// Path to GML file (for GML-based topologies)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub file: Option<ShadowFileSource>,
    /// Inline node definitions (for non-GML topologies)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub nodes: Option<Vec<ShadowNetworkNode>>,
    /// Inline edge definitions (for non-GML topologies)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub edges: Option<Vec<ShadowNetworkEdge>>,
}

/// Reference to an external GML topology file.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowFileSource {
    /// Path to the GML file
    pub path: String,
}

/// Network node definition for inline topologies.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowNetworkNode {
    /// Unique node ID
    pub id: u32,
    /// Download bandwidth (e.g., "1Gbit")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bandwidth_down: Option<String>,
    /// Upload bandwidth (e.g., "1Gbit")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bandwidth_up: Option<String>,
    /// Packet loss rate (e.g., "0.01" for 1%)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub packet_loss: Option<String>,
}

/// Network edge (link) definition for inline topologies.
#[derive(Serialize, Debug, Clone)]
pub struct ShadowNetworkEdge {
    /// Source node ID
    pub source: u32,
    /// Target node ID
    pub target: u32,
    /// Link latency (e.g., "10ms")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub latency: Option<String>,
    /// Link bandwidth (e.g., "100Mbit")
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bandwidth: Option<String>,
    /// Packet loss rate on this link
    #[serde(skip_serializing_if = "Option::is_none")]
    pub packet_loss: Option<String>,
}

/// Shadow host definition.
///
/// Represents a simulated host in the Shadow network, which can run multiple
/// processes (e.g., monerod, monero-wallet-rpc, agent scripts).
#[derive(Serialize, Debug, Clone)]
pub struct ShadowHost {
    /// ID of the network node this host is attached to
    pub network_node_id: u32,
    /// IP address assigned to this host
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ip_addr: Option<String>,
    /// Inbound TCP ports on which this host drops NEW connections (SYN) — a
    /// synthetic firewall / NAT. Maps to Shadow's `blocked_inbound_ports`
    /// host option. `None` = no filtering.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub blocked_inbound_ports: Option<Vec<u16>>,
    /// List of processes to run on this host
    pub processes: Vec<ShadowProcess>,
    /// Download bandwidth for this host
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bandwidth_down: Option<String>,
    /// Upload bandwidth for this host
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bandwidth_up: Option<String>,
}

/// Expected final state for a Shadow process.
///
/// Used to tell Shadow what state a process should be in when the simulation
/// ends, to avoid spurious error reports for intentionally-killed processes.
///
/// Shadow expects format like:
/// ```yaml
/// expected_final_state:
///   signaled: SIGTERM
/// ```
#[derive(Debug, Clone)]
pub enum ExpectedFinalState {
    /// Process exited with the given exit code
    Exited(i32),
    /// Process was terminated by the given signal
    Signaled(String),
    /// Process is still running when simulation ends
    Running,
}

impl serde::Serialize for ExpectedFinalState {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        use serde::ser::SerializeMap;
        match self {
            ExpectedFinalState::Exited(code) => {
                let mut map = serializer.serialize_map(Some(1))?;
                map.serialize_entry("exited", code)?;
                map.end()
            }
            ExpectedFinalState::Signaled(signal) => {
                let mut map = serializer.serialize_map(Some(1))?;
                map.serialize_entry("signaled", signal)?;
                map.end()
            }
            ExpectedFinalState::Running => serializer.serialize_str("running"),
        }
    }
}

/// Process arguments for a Shadow process.
///
/// Mirrors Shadow's own `ProcessArgs` enum: arguments can be either a
/// single shell-style string (which Shadow tokenizes internally) or a
/// list of pre-tokenized strings (passed straight to execve, no parsing).
///
/// Prefer `List` for binaries we launch directly — it sidesteps any
/// disagreement between bash/Shadow tokenizers on quoting and globbing.
/// Use `Str` for the wrapper-script case where the single arg is just
/// the script path.
#[derive(Debug, Clone)]
pub enum ProcessArgs {
    /// Single string; Shadow's parser tokenizes it into argv.
    Str(String),
    /// Pre-tokenized argv; passed straight to execve.
    List(Vec<String>),
}

impl Default for ProcessArgs {
    fn default() -> Self {
        ProcessArgs::Str(String::new())
    }
}

impl serde::Serialize for ProcessArgs {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            ProcessArgs::Str(s) => serializer.serialize_str(s),
            ProcessArgs::List(v) => v.serialize(serializer),
        }
    }
}

impl From<String> for ProcessArgs {
    fn from(s: String) -> Self {
        ProcessArgs::Str(s)
    }
}

impl From<&str> for ProcessArgs {
    fn from(s: &str) -> Self {
        ProcessArgs::Str(s.to_string())
    }
}

impl From<Vec<String>> for ProcessArgs {
    fn from(v: Vec<String>) -> Self {
        ProcessArgs::List(v)
    }
}

/// Shadow process definition.
///
/// Represents a single process to be executed within a Shadow host.
#[derive(Serialize, Debug, Default, Clone)]
pub struct ShadowProcess {
    /// Path to the executable
    pub path: String,
    /// Command-line arguments
    pub args: ProcessArgs,
    /// Environment variables for the process
    pub environment: BTreeMap<String, String>,
    /// Start time for the process (e.g., "0s", "10s", "1m")
    pub start_time: String,
    /// Shutdown time - when to send the `shutdown_signal` to the process
    #[serde(skip_serializing_if = "Option::is_none")]
    pub shutdown_time: Option<String>,
    /// Signal to send at `shutdown_time`. Shadow defaults to SIGTERM
    /// when this field is omitted; we only emit it when overriding
    /// (e.g. SIGKILL for non-final wallet phases that may deadlock and
    /// not service SIGTERM in time for the next phase to bind).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub shutdown_signal: Option<String>,
    /// Expected final state when simulation ends (to avoid spurious errors)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expected_final_state: Option<ExpectedFinalState>,
    /// True for a daemon process (built by `daemon_launch::daemon_process`).
    /// Not part of the Shadow config; the agent registry reads it to derive
    /// `daemon_online_windows`.
    #[serde(skip)]
    pub is_daemon: bool,
}
