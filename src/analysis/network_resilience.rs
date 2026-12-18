//! Network resilience analysis.
//!
//! Analyzes network connectivity, centralization metrics, and partition risk
//! based on connection patterns observed in simulation logs.

use std::collections::{HashMap, HashSet};

use super::stats::gini;
use super::types::*;

/// Analyze network resilience based on connection topology
pub fn analyze_resilience(
    log_data: &HashMap<String, NodeLogData>,
    agents: &[AnalysisAgentInfo],
) -> ResilienceMetrics {
    // Build adjacency graph from connection events
    let graph = build_connection_graph(log_data, agents);

    // Connectivity metrics
    let connectivity = analyze_connectivity(&graph, log_data, agents);

    // Centralization metrics
    let centralization = analyze_centralization(log_data, agents);

    // Partition risk
    let partition_risk = analyze_partition_risk(&graph);

    ResilienceMetrics {
        connectivity,
        centralization,
        partition_risk,
    }
}

/// Build a graph of active connections (node_id -> set of connected peer IPs)
fn build_connection_graph(
    log_data: &HashMap<String, NodeLogData>,
    agents: &[AnalysisAgentInfo],
) -> HashMap<String, HashSet<String>> {
    let mut graph: HashMap<String, HashSet<String>> = HashMap::new();

    // Initialize all nodes
    for agent in agents {
        graph.insert(agent.id.clone(), HashSet::new());
    }

    // Build IP to node ID mapping
    let ip_to_node: HashMap<&str, &str> = agents
        .iter()
        .map(|a| (a.ip_addr.as_str(), a.id.as_str()))
        .collect();

    for (node_id, node_data) in log_data {
        // Track active connections by connection_id
        let mut active_connections: HashMap<String, String> = HashMap::new();

        for event in &node_data.connection_events {
            if event.is_open {
                active_connections.insert(event.connection_id.clone(), event.peer_ip.clone());
            } else {
                active_connections.remove(&event.connection_id);
            }
        }

        // Add final active connections to graph
        let node_connections = graph.entry(node_id.clone()).or_default();
        for peer_ip in active_connections.values() {
            // Convert IP to node ID if possible
            if let Some(&peer_id) = ip_to_node.get(peer_ip.as_str()) {
                node_connections.insert(peer_id.to_string());
            } else {
                node_connections.insert(peer_ip.clone());
            }
        }
    }

    // A node without a parsed log has no adjacency of its own; mirror the
    // edges its peers report so it is not split off into a component.
    let no_log: HashSet<&str> = agents
        .iter()
        .map(|a| a.id.as_str())
        .filter(|id| !log_data.contains_key(*id))
        .collect();
    let mirrored: Vec<(String, String)> = graph
        .iter()
        .flat_map(|(node, peers)| {
            peers
                .iter()
                .filter(|p| no_log.contains(p.as_str()))
                .map(move |p| (p.clone(), node.clone()))
        })
        .collect();
    for (no_log_node, peer) in mirrored {
        graph.entry(no_log_node).or_default().insert(peer);
    }

    graph
}

/// Analyze connectivity metrics
fn analyze_connectivity(
    graph: &HashMap<String, HashSet<String>>,
    log_data: &HashMap<String, NodeLogData>,
    agents: &[AnalysisAgentInfo],
) -> ConnectivityMetrics {
    // Only nodes whose log was parsed have a peer count; the others are
    // reported as "no log", not as isolated.
    let mut nodes_without_log: Vec<String> = agents
        .iter()
        .filter(|a| !log_data.contains_key(&a.id))
        .map(|a| a.id.clone())
        .collect();
    nodes_without_log.sort();
    let graph: HashMap<&String, &HashSet<String>> = graph
        .iter()
        .filter(|(id, _)| !nodes_without_log.contains(id))
        .collect();

    let peer_counts: Vec<usize> = graph.values().map(|peers| peers.len()).collect();

    let min_peer_count = peer_counts.iter().min().copied().unwrap_or(0);
    let max_peer_count = peer_counts.iter().max().copied().unwrap_or(0);
    let average_peer_count = if peer_counts.is_empty() {
        0.0
    } else {
        peer_counts.iter().sum::<usize>() as f64 / peer_counts.len() as f64
    };

    // Find isolated nodes
    let mut isolated_nodes: Vec<String> = graph
        .iter()
        .filter(|(_, peers)| peers.is_empty())
        .map(|(node_id, _)| (*node_id).clone())
        .collect();
    isolated_nodes.sort();

    // Build peer count distribution
    let peer_count_distribution: HashMap<String, usize> = graph
        .iter()
        .map(|(node_id, peers)| ((*node_id).clone(), peers.len()))
        .collect();

    ConnectivityMetrics {
        total_nodes: agents.len(),
        average_peer_count,
        min_peer_count,
        max_peer_count,
        isolated_nodes,
        nodes_without_log,
        peer_count_distribution,
    }
}

/// Analyze centralization metrics
fn analyze_centralization(
    log_data: &HashMap<String, NodeLogData>,
    agents: &[AnalysisAgentInfo],
) -> CentralizationMetrics {
    // Count first-seen observations per node
    let mut first_seen_counts: HashMap<String, usize> = HashMap::new();
    let mut tx_first_seen: HashMap<String, (String, SimTime)> = HashMap::new(); // tx_hash -> (node_id, timestamp)

    // Find which node saw each TX first
    for (node_id, node_data) in log_data {
        for obs in &node_data.tx_observations {
            tx_first_seen
                .entry(obs.tx_hash.clone())
                .and_modify(|(existing_node, existing_time)| {
                    if obs.timestamp < *existing_time {
                        *existing_node = node_id.clone();
                        *existing_time = obs.timestamp;
                    }
                })
                .or_insert((node_id.clone(), obs.timestamp));
        }
    }

    // Count first-seen per node
    for (_, (node_id, _)) in &tx_first_seen {
        *first_seen_counts.entry(node_id.clone()).or_insert(0) += 1;
    }

    // Calculate Gini coefficient
    let counts: Vec<f64> = first_seen_counts.values().map(|&c| c as f64).collect();
    let first_seen_gini = gini(&counts);

    // Find dominant observers (>15% of first-sees)
    let total_txs = tx_first_seen.len();
    let threshold = total_txs as f64 * 0.15;
    let dominant_observers: Vec<String> = first_seen_counts
        .iter()
        .filter(|(_, &count)| count as f64 > threshold)
        .map(|(node_id, _)| node_id.clone())
        .collect();

    // Calculate miner first-seen ratio
    let miner_ids: HashSet<&str> = agents
        .iter()
        .filter(|a| a.is_miner)
        .map(|a| a.id.as_str())
        .collect();

    let miner_first_seen: usize = tx_first_seen
        .values()
        .filter(|(node_id, _)| miner_ids.contains(node_id.as_str()))
        .count();

    let miner_first_seen_ratio = if total_txs > 0 {
        miner_first_seen as f64 / total_txs as f64
    } else {
        0.0
    };

    CentralizationMetrics {
        first_seen_gini,
        dominant_observers,
        miner_first_seen_ratio,
    }
}

/// Analyze partition risk
fn analyze_partition_risk(graph: &HashMap<String, HashSet<String>>) -> PartitionRiskMetrics {
    // Find connected components using simple BFS
    let components = find_connected_components(graph);

    // Find bridge nodes (simplified: nodes with high betweenness)
    let bridge_nodes = find_bridge_nodes(graph);

    PartitionRiskMetrics {
        bridge_nodes,
        connected_components: components.len(),
    }
}

/// Find connected components using BFS
fn find_connected_components(graph: &HashMap<String, HashSet<String>>) -> Vec<HashSet<String>> {
    let mut visited: HashSet<String> = HashSet::new();
    let mut components: Vec<HashSet<String>> = Vec::new();

    for start_node in graph.keys() {
        if visited.contains(start_node) {
            continue;
        }

        let mut component: HashSet<String> = HashSet::new();
        let mut queue: Vec<String> = vec![start_node.clone()];

        while let Some(node) = queue.pop() {
            if visited.contains(&node) {
                continue;
            }

            visited.insert(node.clone());
            component.insert(node.clone());

            if let Some(neighbors) = graph.get(&node) {
                for neighbor in neighbors {
                    if !visited.contains(neighbor) && graph.contains_key(neighbor) {
                        queue.push(neighbor.clone());
                    }
                }
            }
        }

        if !component.is_empty() {
            components.push(component);
        }
    }

    components
}

/// Find bridge nodes (simplified heuristic: nodes with connections to multiple distinct groups)
fn find_bridge_nodes(graph: &HashMap<String, HashSet<String>>) -> Vec<String> {
    // Simplified approach: find nodes whose removal would increase component count
    // For efficiency, we just identify nodes with unique connections

    let mut bridge_candidates: Vec<(String, usize)> = Vec::new();

    for (node_id, neighbors) in graph {
        if neighbors.len() < 2 {
            continue;
        }

        // Count how many of this node's neighbors are NOT connected to each other
        let mut unconnected_pairs = 0;
        let neighbor_list: Vec<&String> = neighbors.iter().collect();

        for i in 0..neighbor_list.len() {
            for j in (i + 1)..neighbor_list.len() {
                let n1 = neighbor_list[i];
                let n2 = neighbor_list[j];

                // Check if n1 and n2 are connected (excluding through node_id)
                let n1_neighbors = graph.get(n1);
                let connected = n1_neighbors.map(|ns| ns.contains(n2)).unwrap_or(false);

                if !connected {
                    unconnected_pairs += 1;
                }
            }
        }

        if unconnected_pairs > 0 {
            bridge_candidates.push((node_id.clone(), unconnected_pairs));
        }
    }

    // Sort by bridge score (higher = more bridging)
    bridge_candidates.sort_by(|a, b| b.1.cmp(&a.1));

    // Return top candidates
    bridge_candidates
        .into_iter()
        .take(5)
        .map(|(node_id, _)| node_id)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn agent(id: &str, ip: &str, is_miner: bool) -> AnalysisAgentInfo {
        AnalysisAgentInfo {
            id: id.to_string(),
            ip_addr: ip.to_string(),
            rpc_port: 18081,
            script_type: String::new(),
            wallet_address: None,
            has_daemon: true,
            is_miner,
        }
    }

    fn open_conn(peer_ip: &str, id: &str) -> ConnectionEvent {
        ConnectionEvent {
            timestamp: 1.0,
            peer_ip: peer_ip.to_string(),
            peer_port: 18080,
            connection_id: id.to_string(),
            direction: ConnectionDirection::Outbound,
            is_open: true,
        }
    }

    /// MEAS-3: a daemon whose log was not parsed is "no log", not isolated,
    /// and does not split the network into components or drag down the peer
    /// average.
    #[test]
    fn node_without_log_is_not_isolated() {
        let agents = vec![
            agent("a", "1.0.0.1", true),
            agent("b", "1.0.0.2", false),
            agent("c", "1.0.0.3", false), // no log
        ];
        let mut a = NodeLogData::new("a".into());
        a.connection_events.push(open_conn("1.0.0.2", "u1"));
        a.connection_events.push(open_conn("1.0.0.3", "u2"));
        let mut b = NodeLogData::new("b".into());
        b.connection_events.push(open_conn("1.0.0.1", "u3"));
        let log_data: HashMap<String, NodeLogData> =
            [("a".to_string(), a), ("b".to_string(), b)].into();

        let r = analyze_resilience(&log_data, &agents);
        assert_eq!(r.connectivity.total_nodes, 3);
        assert_eq!(r.connectivity.nodes_without_log, vec!["c".to_string()]);
        assert!(r.connectivity.isolated_nodes.is_empty());
        assert_eq!(r.partition_risk.connected_components, 1);
        // peer counts over the two parsed nodes only: (2 + 1) / 2
        assert!((r.connectivity.average_peer_count - 1.5).abs() < 1e-9);
    }

    #[test]
    fn parsed_node_with_no_connections_is_isolated() {
        let agents = vec![agent("a", "1.0.0.1", false), agent("b", "1.0.0.2", false)];
        let log_data: HashMap<String, NodeLogData> = [
            ("a".to_string(), NodeLogData::new("a".into())),
            ("b".to_string(), NodeLogData::new("b".into())),
        ]
        .into();
        let r = analyze_resilience(&log_data, &agents);
        assert_eq!(r.connectivity.isolated_nodes, vec!["a", "b"]);
        assert!(r.connectivity.nodes_without_log.is_empty());
    }

    #[test]
    fn miner_first_seen_matches_the_is_miner_attribute() {
        let mut m = agent("m", "1.0.0.1", true);
        m.script_type = "agents.autonomous_miner".into();
        let mut d = agent("d", "1.0.0.2", false);
        d.script_type = "agents.miner_distributor".into();
        let tx = |node: &str| TxObservation {
            tx_hash: "t".into(),
            node_id: node.into(),
            timestamp: 5.0,
            source_ip: String::new(),
            source_port: 0,
            direction: ConnectionDirection::Inbound,
        };
        let mut md = NodeLogData::new("d".into());
        md.tx_observations.push(tx("d"));
        let log_data: HashMap<String, NodeLogData> = [
            ("d".to_string(), md),
            ("m".to_string(), NodeLogData::new("m".into())),
        ]
        .into();
        let r = analyze_resilience(&log_data, &[m, d]);
        assert_eq!(r.centralization.miner_first_seen_ratio, 0.0);
    }
}
