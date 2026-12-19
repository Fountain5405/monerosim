//! Peer-topology builders for user agents.
//!
//! Classifies user agents into miners / seed nodes / regular agents,
//! allocates per-agent IPs, and builds the connection maps that the
//! user-agent daemons receive at startup. The three peer modes:
//!
//! * Dynamic: miners link in a ring (`--add-priority-node`); every other
//!   daemon gets the seed list as `--seed-node`; each seed gets
//!   `--add-priority-node` to every miner. The seed list is the miners, or
//!   the agents named in `network.seed_nodes`.
//! * Hybrid: Dynamic's wiring, plus `--add-priority-node` to each
//!   topology-template neighbour.
//! * Hardcoded: `--add-exclusive-node` to each template neighbour and
//!   nothing else, so the realised graph is the template.
//!
//! The templates themselves (Star / Mesh / Ring / Dag) are in
//! [`crate::topology::connections`]. Checked against monerod v0.18.5.1
//! (src/p2p/net_node.inl): with exclusive peers set, monerod dials only
//! those and skips priority peers and seeds, but still accepts inbound from
//! anyone. A member with no exclusive peer would run normal discovery, so
//! each template link is emitted on both of its endpoints; monerod then
//! holds one connection per direction for that link.

use crate::config::{AgentConfig, AgentDefinitions, FallbackSeedsMode, PeerMode, Topology};
use crate::gml_parser::GmlGraph;
use crate::ip::{get_agent_ip, AgentType, AsSubnetManager, GlobalIpRegistry};
use crate::topology::connections::{template_edges, template_neighbours, validate_template_size};
use std::collections::HashMap;

/// monerod's default `--out-peers` (P2P_DEFAULT_CONNECTIONS_COUNT).
pub const MONEROD_DEFAULT_OUT_PEERS: usize = 12;

fn has_true_attribute(cfg: &AgentConfig, key: &str) -> bool {
    cfg.attributes
        .as_ref()
        .map(|attrs| attrs.get(key).map_or(false, |v| v == "true"))
        .unwrap_or(false)
}

/// A fallback-seed host (`monero-seed-NNN`, auto-injected or declared).
fn is_fallback_seed_id(agent_id: &str) -> bool {
    agent_id.starts_with("monero-seed-")
}

/// Topology-template members: the non-eclipsed agents that run a local
/// daemon, fallback-seed hosts excepted. Wallet-only and script-only agents
/// listen on no P2P port, so they are never members.
pub fn is_template_member(agent_id: &str, cfg: &AgentConfig) -> bool {
    cfg.has_local_daemon() && !has_true_attribute(cfg, "eclipsed") && !is_fallback_seed_id(agent_id)
}

/// Check the network-mode settings against the agents as the config declares
/// them (before fallback seeds are injected). Returns warnings to print.
///
/// `out_peers` is the daemons' `--out-peers` limit (monerod's default is
/// [`MONEROD_DEFAULT_OUT_PEERS`]).
pub fn validate_network_modes(
    agents: &AgentDefinitions,
    peer_mode: &PeerMode,
    topology: Option<&Topology>,
    seed_ids: &[String],
    fallback_seeds: FallbackSeedsMode,
    out_peers: usize,
) -> Result<Vec<String>, String> {
    let mut warnings = Vec::new();

    for entry in seed_ids {
        let Some(cfg) = agents.agents.get(entry) else {
            if entry.contains(':') || entry.parse::<std::net::IpAddr>().is_ok() {
                return Err(format!(
                    "network.seed_nodes entry '{}' is an address: seed_nodes now takes agent ids (e.g. relay-001), not ip:port",
                    entry
                ));
            }
            return Err(format!(
                "network.seed_nodes entry '{}' is an unknown agent id",
                entry
            ));
        };
        if !cfg.has_local_daemon() {
            return Err(format!(
                "network.seed_nodes entry '{}' has no local daemon, so nothing would listen at its address",
                entry
            ));
        }
        if has_true_attribute(cfg, "eclipsed") {
            return Err(format!(
                "network.seed_nodes entry '{}' is an eclipsed agent: an eclipsed agent is in nobody's seed list",
                entry
            ));
        }
    }

    if matches!(peer_mode, PeerMode::Dynamic) {
        if topology.is_some() {
            return Err(
                "network.topology applies only to peer_mode Hardcoded or Hybrid".to_string(),
            );
        }
        return Ok(warnings);
    }

    if matches!(peer_mode, PeerMode::Hardcoded) {
        if !seed_ids.is_empty() {
            return Err(
                "network.seed_nodes cannot be used with peer_mode Hardcoded: that mode has no peer discovery"
                    .to_string(),
            );
        }
        for (id, cfg) in &agents.agents {
            if cfg.peers.as_ref().is_some_and(|p| p.priority.is_some()) {
                return Err(format!(
                    "Agent '{}': peers.priority cannot be used with peer_mode Hardcoded (monerod ignores priority nodes once exclusive nodes are set); use peers.exclusive",
                    id
                ));
            }
        }
        let declared_seed_host = agents.agents.keys().find(|id| is_fallback_seed_id(id));
        if matches!(fallback_seeds, FallbackSeedsMode::Custom) || declared_seed_host.is_some() {
            return Err(format!(
                "general.fallback_seeds: custom{} cannot be used with peer_mode Hardcoded: a seed host outside the template would dial into it",
                declared_seed_host.map_or(String::new(), |id| format!(" (agent '{}')", id))
            ));
        }
        let flagged: Vec<&str> = agents
            .agents
            .iter()
            .filter(|(_, cfg)| has_true_attribute(cfg, "is_seed_node"))
            .map(|(id, _)| id.as_str())
            .collect();
        if !flagged.is_empty() {
            warnings.push(format!(
                "attributes.is_seed_node has no effect in peer_mode Hardcoded (agents: {})",
                flagged.join(", ")
            ));
        }
    }

    let topology = topology.unwrap_or(&Topology::Dag);
    let members = agents
        .agents
        .iter()
        .filter(|(id, cfg)| is_template_member(id, cfg))
        .count();
    validate_template_size(topology, members)?;
    if matches!(topology, Topology::Mesh) && members > 50 {
        warnings.push(format!(
            "network.topology Mesh over {} members is {} links; not recommended above 50 members",
            members,
            members * (members - 1) / 2
        ));
    }
    // monerod dials no peer, exclusive and priority ones included, once it
    // holds --out-peers outgoing connections. A link still forms if either
    // endpoint dials it, so only links between two over-limit members are at
    // risk.
    let degree: Vec<usize> = template_neighbours(topology, members)
        .iter()
        .map(|n| n.len())
        .collect();
    let at_risk = template_edges(topology, members)
        .iter()
        .filter(|(a, b)| degree[*a] > out_peers && degree[*b] > out_peers)
        .count();
    if at_risk > 0 {
        warnings.push(format!(
            "network.topology {:?}: {} link(s) join two members that each have more template neighbours than out-peers ({}); monerod stops dialing at out-peers, so some of them will not form. Raise daemon_defaults.out-peers to at least {}.",
            topology,
            at_risk,
            out_peers,
            degree.iter().max().copied().unwrap_or(0)
        ));
    }
    Ok(warnings)
}

/// The warning for peer_mode Hardcoded when some template members are
/// firewalled (`reachable_fraction` / `reachable_by_role`): a link between
/// two firewalled members cannot form, because each end only dials and
/// neither accepts. `firewalled` is one flag per template member, in member
/// order. `None` when no template link has both ends firewalled (nothing
/// that cannot form).
pub fn firewalled_links_warning(topology: &Topology, firewalled: &[bool]) -> Option<String> {
    let blocked = firewalled.iter().filter(|f| **f).count();
    let dead = template_edges(topology, firewalled.len())
        .iter()
        .filter(|(a, b)| firewalled[*a] && firewalled[*b])
        .count();
    if dead == 0 {
        return None;
    }
    Some(format!(
        "peer_mode Hardcoded with {} of {} template members firewalled (reachable_fraction / \
         reachable_by_role below 1): a firewalled member accepts no inbound connection, so the \
         {} template link(s) between two firewalled members cannot form. Use peer_mode Hybrid \
         or Dynamic, or make the members reachable.",
        blocked,
        firewalled.len(),
        dead
    ))
}

/// Classification entry for a single user agent during peer-topology
/// construction. Carries enough state to drive ring/cross-link
/// connection maps and later be looked up by index/id from the main
/// emission loop.
pub struct AgentEntry {
    pub index: usize,
    pub is_seed_node: bool,
    pub id: String,
    pub ip: String,
    pub port: u16,
}

/// Output of `build_peer_topology`: classified agent groups, the full
/// IP list, and the precomputed initial-connection maps.
///
/// Ownership: all fields are owned so the result can outlive the
/// borrowed inputs (including `subnet_manager` / `ip_registry`).
pub struct PeerTopology {
    /// All user agents in input order (index matches `user_agents` slice).
    pub agent_info: Vec<AgentEntry>,
    /// Subset of `agent_info`: agents flagged `is_miner`.
    pub miners: Vec<AgentEntry>,
    /// Subset: seed nodes that are not miners: agents flagged
    /// `is_seed_node` and the agents listed in `network.seed_nodes`.
    pub seed_nodes: Vec<AgentEntry>,
    /// Subset: everything else that is not eclipsed.
    pub regular_agents: Vec<AgentEntry>,
    /// `agent_id -> [--add-priority-node=…]` for miners (the miner ring).
    /// Empty in Hardcoded mode.
    pub miner_connections: HashMap<String, Vec<String>>,
    /// `agent_id -> [--add-priority-node=…]` for seed nodes (a link to
    /// every miner). Empty in Hardcoded mode.
    pub seed_connections: HashMap<String, Vec<String>>,
    /// `agent_id -> [ip:port]` of each template member's template
    /// neighbours, in member order. Empty in Dynamic mode.
    pub template_connections: HashMap<String, Vec<String>>,
    /// `agent_id -> ip:port` for every user agent — resolves `peers:`
    /// agent-id references at render time.
    pub agent_endpoints: HashMap<String, String>,
}

/// Build ring connections among a group of agents.
/// Each agent connects to its predecessor and successor in the ring.
fn build_ring_connections(group: &[AgentEntry], flag: &str) -> HashMap<String, Vec<String>> {
    let mut connections = HashMap::new();
    for (i, entry) in group.iter().enumerate() {
        let mut conns = Vec::new();
        let prev = if i == 0 { group.len() - 1 } else { i - 1 };
        let next = if i == group.len() - 1 { 0 } else { i + 1 };
        if prev < group.len() && group[prev].ip != entry.ip {
            conns.push(format!("{}={}:{}", flag, group[prev].ip, group[prev].port));
        }
        if next < group.len() && group[next].ip != entry.ip {
            conns.push(format!("{}={}:{}", flag, group[next].ip, group[next].port));
        }
        connections.insert(entry.id.clone(), conns);
    }
    connections
}

/// Drop repeated entries, keeping the first of each.
pub fn dedup_keep_first(list: &mut Vec<String>) {
    let mut seen = std::collections::HashSet::new();
    list.retain(|item| seen.insert(item.clone()));
}

/// Classify user agents, allocate IPs, and build the peer-connection maps
/// for the peer mode (see the module docs).
///
/// Mutates `subnet_manager` / `ip_registry` via `get_agent_ip`.
///
/// # Arguments
/// * `user_agents` - Input agent slice (id, config) in registry order.
/// * `agent_node_assignments` - Pre-computed per-agent network-node IDs.
/// * `peer_mode` - Dynamic, Hardcoded or Hybrid.
/// * `topology` - The template for Hardcoded / Hybrid (default Dag).
/// * `gml_graph` - GML topology, if any (used by `get_agent_ip`).
/// * `using_gml_topology` - Whether the GML topology is actually in use.
/// * `subnet_manager` / `ip_registry` - IP allocation state (mutated).
/// * `seed_agents` - In: the agent ids of `network.seed_nodes` (empty = the
///   miners are the seed list). Out: the seed list as `IP:PORT`, which the
///   other daemons get as `--seed-node` (empty in Hardcoded mode).
#[allow(clippy::too_many_arguments)]
pub fn build_peer_topology(
    user_agents: &[(&String, &AgentConfig)],
    agent_node_assignments: &[u32],
    peer_mode: &PeerMode,
    topology: Option<&Topology>,
    gml_graph: Option<&GmlGraph>,
    using_gml_topology: bool,
    subnet_manager: &mut AsSubnetManager,
    ip_registry: &mut GlobalIpRegistry,
    seed_agents: &mut Vec<String>,
) -> color_eyre::eyre::Result<PeerTopology> {
    let configured_seed_ids: Vec<String> = std::mem::take(seed_agents);
    let hardcoded = matches!(peer_mode, PeerMode::Hardcoded);

    let mut agent_info: Vec<AgentEntry> = Vec::new();
    let mut miners: Vec<AgentEntry> = Vec::new();
    let mut seed_nodes: Vec<AgentEntry> = Vec::new();
    let mut regular_agents: Vec<AgentEntry> = Vec::new();
    let mut agent_endpoints: HashMap<String, String> = HashMap::new();
    // Template members as (agent id, ip:port), in agent order.
    let mut members: Vec<(String, String)> = Vec::new();

    for (i, (agent_id, agent_config)) in user_agents.iter().enumerate() {
        // An agent with no local daemon listens on no P2P port: it is never
        // a ring member or a seed, whatever its other keys say (GEN-7).
        let has_daemon = agent_config.has_local_daemon();
        let is_miner = agent_config.is_miner() && has_daemon;
        // Eclipsed agents (attributes.eclipsed: "true") are excluded from the
        // miner ring and from the seed lists everyone else bootstraps against:
        // no one learns their address unless a `peers:` pin dials them. This
        // is the isolation half of the eclipse-composition experiments; the
        // offline attacker seed noise is a separate, older caveat.
        let is_eclipsed = has_true_attribute(agent_config, "eclipsed");
        let is_listed_seed = configured_seed_ids.iter().any(|id| id == *agent_id);
        let is_seed_node = (is_miner && !is_eclipsed)
            || (has_daemon && has_true_attribute(agent_config, "is_seed_node"))
            || is_listed_seed;

        let network_node_id = if i < agent_node_assignments.len() {
            agent_node_assignments[i]
        } else {
            0
        };

        let subnet_group = user_agents
            .iter()
            .find(|(id, _)| id.as_str() == *agent_id)
            .and_then(|(_, config)| config.subnet_group.as_deref());
        let agent_ip = get_agent_ip(
            AgentType::UserAgent,
            agent_id,
            i,
            network_node_id,
            gml_graph,
            using_gml_topology,
            subnet_manager,
            ip_registry,
            subnet_group,
        )?;
        let agent_port = crate::MONERO_P2P_PORT;

        // Only agents that run a local daemon are pinnable: a wallet-only or
        // script-only agent has an IP but nothing listening on the P2P port,
        // and a `peers:` pin to it would dial a closed port forever — the
        // silent isolation the unknown-id hard error exists to prevent
        // (review 2026-09-26).
        if has_daemon {
            agent_endpoints.insert(agent_id.to_string(), format!("{}:{}", agent_ip, agent_port));
        }
        if is_template_member(agent_id, agent_config) {
            members.push((agent_id.to_string(), format!("{}:{}", agent_ip, agent_port)));
        }

        let entry = AgentEntry {
            index: i,
            is_seed_node,
            id: agent_id.to_string(),
            ip: agent_ip.clone(),
            port: agent_port,
        };

        if is_miner && !is_eclipsed {
            // Eclipsed miners mine (wallet, hashrate, knobs all intact) but
            // join neither the ring nor anyone's seed list.
            miners.push(entry);
        } else if is_seed_node {
            seed_nodes.push(entry);
        } else if !is_eclipsed {
            regular_agents.push(entry);
        }

        agent_info.push(AgentEntry {
            index: i,
            is_seed_node,
            id: agent_id.to_string(),
            ip: agent_ip,
            port: agent_port,
        });
    }

    // The seed list: the agents of network.seed_nodes in the order listed,
    // else the miners. Hardcoded mode has no discovery, so no seed list.
    if !hardcoded {
        if configured_seed_ids.is_empty() {
            for entry in &miners {
                seed_agents.push(format!("{}:{}", entry.ip, entry.port));
            }
        } else {
            for id in &configured_seed_ids {
                let endpoint = agent_endpoints.get(id).ok_or_else(|| {
                    color_eyre::eyre::eyre!(
                        "network.seed_nodes entry '{}' is not an agent with a local daemon",
                        id
                    )
                })?;
                if !seed_agents.contains(endpoint) {
                    seed_agents.push(endpoint.clone());
                }
            }
        }
    }

    // Miners connect in a ring among themselves.
    let mut miner_connections = if hardcoded {
        HashMap::new()
    } else {
        build_ring_connections(&miners, "--add-priority-node")
    };

    // Seed nodes connect to all miners as persistent priority peers.
    //
    // We deliberately use --add-priority-node, not --seed-node: a fallback
    // seed IS the bootstrap target for other peers, so it shouldn't be
    // bootstrapping from anyone itself. With --seed-node, monerod connects,
    // exchanges peer list, then disconnects ("pruning seed 0") — the
    // moment its outgoing slot frees up it reconnects, producing a forever
    // before_handshake reconnect loop with that miner.
    let mut seed_connections: HashMap<String, Vec<String>> = HashMap::new();
    if !hardcoded {
        let link_to_miners = |entry: &AgentEntry, conns: &mut Vec<String>| {
            for miner in &miners {
                if miner.ip != entry.ip {
                    conns.push(format!("--add-priority-node={}:{}", miner.ip, miner.port));
                }
            }
        };
        for entry in &seed_nodes {
            link_to_miners(entry, seed_connections.entry(entry.id.clone()).or_default());
        }
        // A miner listed in network.seed_nodes is a seed too: besides its
        // ring links it links to every other miner.
        for entry in &miners {
            if configured_seed_ids.contains(&entry.id) {
                let conns = miner_connections.entry(entry.id.clone()).or_default();
                link_to_miners(entry, conns);
                dedup_keep_first(conns);
            }
        }
    }

    // Template links for Hardcoded / Hybrid, on both endpoints of each link.
    let mut template_connections: HashMap<String, Vec<String>> = HashMap::new();
    if !matches!(peer_mode, PeerMode::Dynamic) {
        let topology = topology.unwrap_or(&Topology::Dag);
        for (i, neighbours) in template_neighbours(topology, members.len())
            .into_iter()
            .enumerate()
        {
            template_connections.insert(
                members[i].0.clone(),
                neighbours
                    .into_iter()
                    .map(|j| members[j].1.clone())
                    .collect(),
            );
        }
    }

    Ok(PeerTopology {
        agent_info,
        miners,
        seed_nodes,
        regular_agents,
        miner_connections,
        seed_connections,
        template_connections,
        agent_endpoints,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn agents(yaml: &str) -> AgentDefinitions {
        serde_yaml::from_str(yaml).expect("agents parse")
    }

    fn relays(n: usize) -> AgentDefinitions {
        let mut y = String::new();
        for i in 1..=n {
            y.push_str(&format!("relay-{:03}: {{daemon: monerod}}\n", i));
        }
        agents(&y)
    }

    fn check(
        a: &AgentDefinitions,
        mode: PeerMode,
        topology: Option<Topology>,
    ) -> Result<Vec<String>, String> {
        validate_network_modes(
            a,
            &mode,
            topology.as_ref(),
            &[],
            FallbackSeedsMode::Auto,
            MONEROD_DEFAULT_OUT_PEERS,
        )
    }

    #[test]
    fn members_run_a_daemon_and_are_neither_eclipsed_nor_fallback_seeds() {
        let a = agents(
            "relay-001: {daemon: monerod}\n\
             user-001: {daemon: {address: auto}, wallet: monero-wallet-rpc}\n\
             monitor: {script: agents.simulation_monitor}\n\
             victim-001: {daemon: monerod, attributes: {eclipsed: 'true'}}\n\
             monero-seed-001: {daemon: monerod}\n",
        );
        let members: Vec<&str> = a
            .agents
            .iter()
            .filter(|(id, cfg)| is_template_member(id, cfg))
            .map(|(id, _)| id.as_str())
            .collect();
        assert_eq!(members, vec!["relay-001"]);
    }

    #[test]
    fn error_messages_have_no_runs_of_spaces() {
        let seeds = |ids: &[&str], mode| {
            validate_network_modes(
                &relays(2),
                &mode,
                None,
                &ids.iter().map(|s| s.to_string()).collect::<Vec<_>>(),
                FallbackSeedsMode::Auto,
                MONEROD_DEFAULT_OUT_PEERS,
            )
            .unwrap_err()
        };
        let address = seeds(&["10.0.0.1:18080"], PeerMode::Dynamic);
        assert!(address.contains("not ip:port"), "{address}");
        let hardcoded = seeds(&["relay-001"], PeerMode::Hardcoded);
        for e in [address, hardcoded] {
            assert!(!e.contains("  "), "double space in: {e}");
        }
    }

    #[test]
    fn dynamic_with_defaults_has_nothing_to_say() {
        assert_eq!(check(&relays(1), PeerMode::Dynamic, None), Ok(vec![]));
    }

    #[test]
    fn small_templates_have_no_warnings() {
        for t in [
            Topology::Star,
            Topology::Ring,
            Topology::Mesh,
            Topology::Dag,
        ] {
            assert_eq!(check(&relays(13), PeerMode::Hardcoded, Some(t)), Ok(vec![]));
        }
        // A star's hub is over out-peers, but every spoke dials it.
        assert_eq!(
            check(&relays(40), PeerMode::Hybrid, Some(Topology::Star)),
            Ok(vec![])
        );
    }

    #[test]
    fn mesh_warns_when_out_peers_cannot_cover_it_and_above_50_members() {
        // 14 members: 13 neighbours each, monerod dials 12.
        let w = check(&relays(14), PeerMode::Hardcoded, Some(Topology::Mesh)).unwrap();
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(
            w[0].contains("out-peers") && w[0].contains("at least 13"),
            "{w:?}"
        );

        let w = check(&relays(51), PeerMode::Hybrid, Some(Topology::Mesh)).unwrap();
        assert_eq!(w.len(), 2, "{w:?}");
        assert!(w[0].contains("not recommended above 50"), "{w:?}");

        // With out-peers raised the mesh is whole again.
        let w = validate_network_modes(
            &relays(14),
            &PeerMode::Hardcoded,
            Some(&Topology::Mesh),
            &[],
            FallbackSeedsMode::Auto,
            13,
        )
        .unwrap();
        assert!(w.is_empty(), "{w:?}");
    }

    #[test]
    fn hardcoded_warns_about_is_seed_node_and_rejects_declared_seed_hosts() {
        let a = agents(
            "relay-001: {daemon: monerod, attributes: {is_seed_node: 'true'}}\n\
             relay-002: {daemon: monerod}\n",
        );
        let w = check(&a, PeerMode::Hardcoded, None).unwrap();
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(
            w[0].contains("is_seed_node") && w[0].contains("relay-001"),
            "{w:?}"
        );
        assert_eq!(check(&a, PeerMode::Hybrid, None), Ok(vec![]));

        let a = agents(
            "relay-001: {daemon: monerod}\nrelay-002: {daemon: monerod}\n\
             monero-seed-001: {daemon: monerod}\n",
        );
        let e = check(&a, PeerMode::Hardcoded, None).unwrap_err();
        assert!(
            e.contains("fallback_seeds") && e.contains("monero-seed-001"),
            "{e}"
        );
    }

    #[test]
    fn dedup_keeps_the_first_of_each() {
        let mut v = vec![
            "a".to_string(),
            "b".into(),
            "a".into(),
            "c".into(),
            "b".into(),
        ];
        dedup_keep_first(&mut v);
        assert_eq!(v, vec!["a", "b", "c"]);
    }

    /// N-1: the Hardcoded firewalled-links warning is for links that cannot
    /// form; with no link between two firewalled members there is nothing to
    /// warn about, however many members are firewalled.
    #[test]
    fn firewalled_links_warning_only_when_a_link_cannot_form() {
        // Star: member 0 is the hub, 1 and 2 are leaves; leaves are linked to
        // the hub only. Firewalled leaves behind a reachable hub: no dead link.
        assert_eq!(
            firewalled_links_warning(&Topology::Star, &[false, true, true]),
            None
        );
        // Nothing firewalled: still None.
        assert_eq!(
            firewalled_links_warning(&Topology::Star, &[false, false, false]),
            None
        );
        // Firewalled hub and one firewalled leaf: that one link cannot form.
        let w = firewalled_links_warning(&Topology::Star, &[true, true, false])
            .expect("a dead link warns");
        assert!(w.contains("the 1 template link(s)"), "{w}");
    }
}
