//! Network topology management, peer connections, and agent distribution.
//!
//! Supports switch-based and GML-based topologies with dynamic, hardcoded,
//! or hybrid peer discovery.

pub mod connections;
pub mod distribution;
pub mod peer_connections;
pub mod placement;
pub mod prefix_sharing;
pub mod switch;
pub mod types;

pub use connections::{template_edges, template_neighbours, validate_template_size};
pub use distribution::distribute_agents_across_topology;
pub use peer_connections::{
    build_peer_topology, firewalled_links_warning, is_template_member, validate_network_modes,
    AgentEntry, PeerTopology,
};
pub use prefix_sharing::{apply_prefix_sharing, runs_poolable_daemon};
pub use types::Topology;
