//! Network graph analysis module.
//!
//! Provides detailed analysis of the P2P network topology including:
//! - Connection state tracking over time
//! - Degree distribution (inbound/outbound)
//! - Time-based topology snapshots
//! - GraphViz DOT output for visualization

use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};

use super::types::*;

/// A snapshot of the network graph at a specific point in time
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NetworkSnapshot {
    /// Simulation time of this snapshot
    pub timestamp: SimTime,
    /// Human-readable time description
    pub time_label: String,
    /// Number of active connections: a connection between two nodes with
    /// parsed logs is logged at both ends (half the endpoints, rounded up); a
    /// connection to a node with no parsed log (cuprated, missing log) has one
    /// endpoint and counts once
    pub total_connections: usize,
    /// Number of active connection endpoints (one per node-side of a connection)
    #[serde(default)]
    pub active_endpoints: usize,
    /// Per-node connection counts
    pub node_degrees: HashMap<String, NodeDegree>,
    /// Average outbound connections
    pub avg_outbound: f64,
    /// Average inbound connections
    pub avg_inbound: f64,
    /// Nodes with no connections
    pub isolated_nodes: Vec<String>,
}

/// Degree information for a single node
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeDegree {
    pub node_id: String,
    pub outbound: usize,
    pub inbound: usize,
    pub total: usize,
}

/// A directed edge in the network graph
#[derive(Debug, Clone, Hash, Eq, PartialEq)]
pub struct Edge {
    pub from_node: String,
    pub to_node: String,
}

/// Active connection with metadata
#[derive(Debug, Clone)]
struct ActiveConnection {
    peer_node: Option<String>,
    direction: ConnectionDirection,
    open_time: SimTime,
}

/// Full network graph analysis report
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NetworkGraphReport {
    /// Analysis metadata
    pub total_daemon_nodes: usize,
    /// Daemon nodes with no parsed log (not analysed)
    #[serde(default)]
    pub nodes_without_log: Vec<String>,
    pub total_unique_connections: usize,
    pub analysis_duration_sec: f64,

    /// Snapshots at key points in time
    pub snapshots: Vec<NetworkSnapshot>,

    /// Final state analysis
    pub final_state: NetworkSnapshot,

    /// Degree distribution at end of simulation
    pub degree_distribution: DegreeDistribution,

    /// Connection churn statistics
    pub churn_stats: ConnectionChurnStats,

    /// Validation against expected Monero defaults
    pub validation: NetworkValidation,
}

/// Degree distribution statistics
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DegreeDistribution {
    /// Outbound degree histogram (degree -> count of nodes)
    pub outbound_histogram: HashMap<usize, usize>,
    /// Inbound degree histogram
    pub inbound_histogram: HashMap<usize, usize>,
    /// Total degree histogram
    pub total_histogram: HashMap<usize, usize>,
    /// Statistical summary
    pub outbound_stats: DegreeStats,
    pub inbound_stats: DegreeStats,
}

/// Statistical summary of degrees
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DegreeStats {
    pub min: usize,
    pub max: usize,
    pub mean: f64,
    pub median: f64,
    pub std_dev: f64,
}

/// Connection churn statistics
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ConnectionChurnStats {
    /// Total connection open events
    pub total_opens: usize,
    /// Total connection close events
    pub total_closes: usize,
    /// Closed connection endpoints with a measured duration
    #[serde(default)]
    pub closed_measured: usize,
    /// Average duration in seconds of connections that were closed. Still-open
    /// connections are not in this figure (see the open ages below).
    pub avg_duration_sec: f64,
    /// Median duration of closed connections
    pub median_duration_sec: f64,
    /// Average age at the end of the log of connections still open
    #[serde(default)]
    pub avg_open_age_sec: f64,
    /// Median age of connections still open at the end of the log
    #[serde(default)]
    pub median_open_age_sec: f64,
    /// Connections still open at the end of the log (counted as
    /// `NetworkSnapshot::total_connections`)
    pub long_lived_connections: usize,
    /// Short-lived connections (< 60 seconds)
    pub short_lived_connections: usize,
}

/// Validation against expected network properties
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NetworkValidation {
    /// Expected max outbound (from --expected-outbound, else the run's
    /// out-peers, else the Monero default of 12)
    pub expected_max_outbound: usize,
    /// Actual max outbound observed
    pub actual_max_outbound: usize,
    /// Is outbound within expected limits?
    pub outbound_valid: bool,
    /// Nodes exceeding outbound limit
    pub nodes_exceeding_outbound: Vec<String>,
    /// Findings
    pub findings: Vec<String>,
}

/// Analyze the network graph from connection events
pub fn analyze_network_graph(
    log_data: &HashMap<String, NodeLogData>,
    agents: &[AnalysisAgentInfo],
    snapshot_times: Option<Vec<SimTime>>,
    expected_max_outbound: usize,
) -> NetworkGraphReport {
    // Build IP to node mapping (only for daemon nodes)
    let daemon_agents: Vec<&AnalysisAgentInfo> = agents.iter().filter(|a| a.has_daemon).collect();

    let ip_to_node: HashMap<&str, &str> = daemon_agents
        .iter()
        .map(|a| (a.ip_addr.as_str(), a.id.as_str()))
        .collect();

    // Degrees and isolation are judged only for nodes whose log was parsed; a
    // daemon with no log is "no log", not isolated. Its IP still counts as a
    // daemon peer for the nodes that connect to it.
    let daemon_node_ids: HashSet<&str> = daemon_agents
        .iter()
        .map(|a| a.id.as_str())
        .filter(|id| log_data.contains_key(*id))
        .collect();
    let mut nodes_without_log: Vec<String> = daemon_agents
        .iter()
        .filter(|a| !log_data.contains_key(&a.id))
        .map(|a| a.id.clone())
        .collect();
    nodes_without_log.sort();

    // Collect all connection events sorted by time
    let mut all_events: Vec<(SimTime, &str, &ConnectionEvent)> = Vec::new();

    for (node_id, node_data) in log_data {
        if !daemon_node_ids.contains(node_id.as_str()) {
            continue;
        }
        for event in &node_data.connection_events {
            all_events.push((event.timestamp, node_id.as_str(), event));
        }
    }

    all_events.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));

    // Determine simulation time range
    let start_time = all_events.first().map(|(t, _, _)| *t).unwrap_or(0.0);
    let end_time = all_events.last().map(|(t, _, _)| *t).unwrap_or(0.0);
    let duration = end_time - start_time;

    // Default snapshot times if not provided
    let snapshot_times = snapshot_times.unwrap_or_else(|| {
        let mut times = vec![start_time];
        // Add snapshots at 25%, 50%, 75%, and 100% of simulation
        for pct in [0.25, 0.5, 0.75, 1.0] {
            times.push(start_time + duration * pct);
        }
        times
    });

    // Track connection state over time
    // node_id -> connection_id -> ActiveConnection
    let mut connection_state: HashMap<String, HashMap<String, ActiveConnection>> = HashMap::new();

    // Initialize all nodes
    for agent in &daemon_agents {
        connection_state.insert(agent.id.clone(), HashMap::new());
    }

    // Track connection durations for churn analysis
    let mut connection_durations: Vec<f64> = Vec::new();
    let mut total_opens = 0usize;
    let mut total_closes = 0usize;

    // Track snapshots
    let mut snapshots: Vec<NetworkSnapshot> = Vec::new();
    let mut snapshot_idx = 0;

    // Process events in chronological order
    for (timestamp, node_id, event) in &all_events {
        // Take snapshot if we've passed the snapshot time
        while snapshot_idx < snapshot_times.len() && *timestamp >= snapshot_times[snapshot_idx] {
            let snapshot = create_snapshot(
                snapshot_times[snapshot_idx],
                &connection_state,
                &ip_to_node,
                &daemon_node_ids,
            );
            snapshots.push(snapshot);
            snapshot_idx += 1;
        }

        let node_connections = connection_state.entry(node_id.to_string()).or_default();

        if event.is_open {
            total_opens += 1;

            // Resolve peer IP to node ID
            let peer_node = ip_to_node
                .get(event.peer_ip.as_str())
                .map(|s| s.to_string());

            // Only track connections to other daemon nodes
            if peer_node.is_some() {
                node_connections.insert(
                    event.connection_id.clone(),
                    ActiveConnection {
                        peer_node,
                        direction: event.direction,
                        open_time: *timestamp,
                    },
                );
            }
        } else {
            total_closes += 1;

            // Record duration if we were tracking this connection
            if let Some(conn) = node_connections.remove(&event.connection_id) {
                let duration = timestamp - conn.open_time;
                connection_durations.push(duration);
            }
        }
    }

    // Create final snapshot
    let final_state = create_snapshot(end_time, &connection_state, &ip_to_node, &daemon_node_ids);

    // Calculate degree distribution from final state
    let degree_distribution = calculate_degree_distribution(&final_state);

    // Calculate churn statistics
    let churn_stats = calculate_churn_stats(
        total_opens,
        total_closes,
        &connection_durations,
        &connection_state,
        &daemon_node_ids,
        end_time,
    );

    // Validate against the expected outbound limit
    let validation = validate_network(&final_state, expected_max_outbound);

    // Count unique connections ever observed
    let mut unique_edges: HashSet<(String, String)> = HashSet::new();
    for (node_id, node_data) in log_data {
        for event in &node_data.connection_events {
            if event.is_open {
                if let Some(&peer_node) = ip_to_node.get(event.peer_ip.as_str()) {
                    unique_edges.insert((node_id.clone(), peer_node.to_string()));
                }
            }
        }
    }

    NetworkGraphReport {
        total_daemon_nodes: daemon_agents.len(),
        nodes_without_log,
        total_unique_connections: unique_edges.len(),
        analysis_duration_sec: duration,
        snapshots,
        final_state,
        degree_distribution,
        churn_stats,
        validation,
    }
}

/// Connections from endpoint counts. `logged_peer`: endpoints whose peer has
/// a parsed log, so the connection is seen from both ends (halved).
/// `unlogged_peer`: endpoints whose peer has none, the only end there is.
fn connection_count(logged_peer: usize, unlogged_peer: usize) -> usize {
    logged_peer.div_ceil(2) + unlogged_peer
}

/// Create a network snapshot at a specific point in time
fn create_snapshot(
    timestamp: SimTime,
    connection_state: &HashMap<String, HashMap<String, ActiveConnection>>,
    _ip_to_node: &HashMap<&str, &str>,
    daemon_nodes: &HashSet<&str>,
) -> NetworkSnapshot {
    let mut node_degrees: HashMap<String, NodeDegree> = HashMap::new();
    let mut active_endpoints = 0usize;
    let mut unlogged_peer_endpoints = 0usize;

    // Initialize all daemon nodes
    for &node_id in daemon_nodes {
        node_degrees.insert(
            node_id.to_string(),
            NodeDegree {
                node_id: node_id.to_string(),
                outbound: 0,
                inbound: 0,
                total: 0,
            },
        );
    }

    // Count connections per node
    for (node_id, connections) in connection_state {
        if !daemon_nodes.contains(node_id.as_str()) {
            continue;
        }

        for conn in connections.values() {
            // Only count connections to other daemon nodes
            let Some(peer) = conn.peer_node.as_deref() else {
                continue;
            };

            active_endpoints += 1;
            if !daemon_nodes.contains(peer) {
                unlogged_peer_endpoints += 1;
            }

            let degree = node_degrees.entry(node_id.clone()).or_insert(NodeDegree {
                node_id: node_id.clone(),
                outbound: 0,
                inbound: 0,
                total: 0,
            });

            match conn.direction {
                ConnectionDirection::Outbound => degree.outbound += 1,
                ConnectionDirection::Inbound => degree.inbound += 1,
            }
            degree.total += 1;
        }
    }

    // Calculate averages
    let outbound_sum: usize = node_degrees.values().map(|d| d.outbound).sum();
    let inbound_sum: usize = node_degrees.values().map(|d| d.inbound).sum();
    let node_count = node_degrees.len();

    let avg_outbound = if node_count > 0 {
        outbound_sum as f64 / node_count as f64
    } else {
        0.0
    };

    let avg_inbound = if node_count > 0 {
        inbound_sum as f64 / node_count as f64
    } else {
        0.0
    };

    // Find isolated nodes
    let isolated_nodes: Vec<String> = node_degrees
        .iter()
        .filter(|(_, d)| d.total == 0)
        .map(|(id, _)| id.clone())
        .collect();

    // Human-readable label, relative to the simulation start (Shadow's clock
    // starts at SHADOW_EPOCH, 2000-01-01), not hours since 1970
    let since_start = (timestamp - crate::SHADOW_EPOCH).max(0.0);
    let hours = (since_start / 3600.0) as u32;
    let minutes = ((since_start % 3600.0) / 60.0) as u32;
    let time_label = format!("t={}h{}m", hours, minutes);

    NetworkSnapshot {
        timestamp,
        time_label,
        total_connections: connection_count(
            active_endpoints - unlogged_peer_endpoints,
            unlogged_peer_endpoints,
        ),
        active_endpoints,
        node_degrees,
        avg_outbound,
        avg_inbound,
        isolated_nodes,
    }
}

/// Calculate degree distribution statistics
fn calculate_degree_distribution(snapshot: &NetworkSnapshot) -> DegreeDistribution {
    let mut outbound_histogram: HashMap<usize, usize> = HashMap::new();
    let mut inbound_histogram: HashMap<usize, usize> = HashMap::new();
    let mut total_histogram: HashMap<usize, usize> = HashMap::new();

    let mut outbound_values: Vec<usize> = Vec::new();
    let mut inbound_values: Vec<usize> = Vec::new();

    for degree in snapshot.node_degrees.values() {
        *outbound_histogram.entry(degree.outbound).or_insert(0) += 1;
        *inbound_histogram.entry(degree.inbound).or_insert(0) += 1;
        *total_histogram.entry(degree.total).or_insert(0) += 1;

        outbound_values.push(degree.outbound);
        inbound_values.push(degree.inbound);
    }

    DegreeDistribution {
        outbound_histogram,
        inbound_histogram,
        total_histogram,
        outbound_stats: calculate_stats(&outbound_values),
        inbound_stats: calculate_stats(&inbound_values),
    }
}

/// Calculate statistical summary
fn calculate_stats(values: &[usize]) -> DegreeStats {
    if values.is_empty() {
        return DegreeStats {
            min: 0,
            max: 0,
            mean: 0.0,
            median: 0.0,
            std_dev: 0.0,
        };
    }

    let mut sorted = values.to_vec();
    sorted.sort();

    let min = *sorted
        .first()
        .expect("invariant: sorted is non-empty (checked above)");
    let max = *sorted
        .last()
        .expect("invariant: sorted is non-empty (checked above)");
    let floats: Vec<f64> = sorted.iter().map(|&v| v as f64).collect();
    let mean = super::stats::mean(&floats);
    let median = super::stats::median(&floats);

    let variance: f64 = floats
        .iter()
        .map(|&v| {
            let diff = v - mean;
            diff * diff
        })
        .sum::<f64>()
        / floats.len() as f64;

    let std_dev = variance.sqrt();

    DegreeStats {
        min,
        max,
        mean,
        median,
        std_dev,
    }
}

/// Calculate connection churn statistics
fn calculate_churn_stats(
    total_opens: usize,
    total_closes: usize,
    durations: &[f64],
    final_state: &HashMap<String, HashMap<String, ActiveConnection>>,
    daemon_nodes: &HashSet<&str>,
    end_time: SimTime,
) -> ConnectionChurnStats {
    let avg_duration_sec = super::stats::mean(durations);
    // Even-length inputs are now averaged (the previous bare `[len / 2]`
    // returned the upper-middle element).
    let median_duration_sec = super::stats::median(durations);

    // Connections still open at the end: their age so far, reported apart
    // from the durations of closed ones (which would otherwise be a
    // survivor-biased mean of the short-lived connections only)
    let open_ages: Vec<f64> = final_state
        .values()
        .flat_map(|conns| conns.values())
        .map(|c| end_time - c.open_time)
        .collect();
    let unlogged_peer = final_state
        .values()
        .flat_map(|conns| conns.values())
        .filter(|c| {
            c.peer_node
                .as_deref()
                .is_some_and(|p| !daemon_nodes.contains(p))
        })
        .count();
    let long_lived = connection_count(open_ages.len() - unlogged_peer, unlogged_peer);

    // Count short-lived connections (< 60 seconds)
    let short_lived = durations.iter().filter(|&&d| d < 60.0).count();

    ConnectionChurnStats {
        total_opens,
        total_closes,
        closed_measured: durations.len(),
        avg_duration_sec,
        median_duration_sec,
        avg_open_age_sec: super::stats::mean(&open_ages),
        median_open_age_sec: super::stats::median(&open_ages),
        long_lived_connections: long_lived,
        short_lived_connections: short_lived,
    }
}

/// Validate network against expected properties
fn validate_network(snapshot: &NetworkSnapshot, expected_max_outbound: usize) -> NetworkValidation {
    let actual_max_outbound = snapshot
        .node_degrees
        .values()
        .map(|d| d.outbound)
        .max()
        .unwrap_or(0);

    let nodes_exceeding: Vec<String> = snapshot
        .node_degrees
        .iter()
        .filter(|(_, d)| d.outbound > expected_max_outbound)
        .map(|(id, _)| id.clone())
        .collect();

    let outbound_valid = nodes_exceeding.is_empty();

    let mut findings = Vec::new();

    if !outbound_valid {
        findings.push(format!(
            "{} nodes exceed expected outbound limit of {}",
            nodes_exceeding.len(),
            expected_max_outbound
        ));
    }

    if snapshot.isolated_nodes.len() > 0 {
        findings.push(format!(
            "{} nodes are isolated (no connections)",
            snapshot.isolated_nodes.len()
        ));
    }

    let avg_total = snapshot.avg_outbound + snapshot.avg_inbound;
    if avg_total < 4.0 {
        findings.push(format!(
            "Low average peer count ({:.1}) may indicate connectivity issues",
            avg_total
        ));
    }

    if findings.is_empty() {
        findings.push("Network topology appears healthy".to_string());
    }

    NetworkValidation {
        expected_max_outbound,
        actual_max_outbound,
        outbound_valid,
        nodes_exceeding_outbound: nodes_exceeding,
        findings,
    }
}

/// Generate GraphViz DOT format for visualization
pub fn generate_dot(snapshot: &NetworkSnapshot, _agents: &[AnalysisAgentInfo]) -> String {
    let mut dot = String::new();
    dot.push_str("digraph MoneroNetwork {\n");
    dot.push_str("    rankdir=LR;\n");
    dot.push_str("    node [shape=circle];\n");
    dot.push_str(&format!(
        "    label=\"Network at {}\";\n",
        snapshot.time_label
    ));
    dot.push_str("    labelloc=t;\n\n");

    // Create node labels with degree info
    for (node_id, degree) in &snapshot.node_degrees {
        let color = if degree.total == 0 {
            "red"
        } else if node_id.starts_with("miner") {
            "gold"
        } else {
            "lightblue"
        };

        dot.push_str(&format!(
            "    \"{}\" [label=\"{}\\n({}/{})\", fillcolor={}, style=filled];\n",
            node_id, node_id, degree.outbound, degree.inbound, color
        ));
    }

    dot.push_str("\n");

    // Note: We don't have edge information in the snapshot
    // For full edge visualization, we'd need to pass the connection state

    dot.push_str("}\n");
    dot
}

#[cfg(test)]
mod tests {
    use super::*;

    fn agent(id: &str, ip: &str) -> AnalysisAgentInfo {
        AnalysisAgentInfo {
            id: id.to_string(),
            ip_addr: ip.to_string(),
            rpc_port: 18081,
            script_type: String::new(),
            wallet_address: None,
            has_daemon: true,
            is_miner: false,
        }
    }

    fn ev(
        t: f64,
        peer_ip: &str,
        id: &str,
        dir: ConnectionDirection,
        open: bool,
    ) -> ConnectionEvent {
        ConnectionEvent {
            timestamp: crate::SHADOW_EPOCH + t,
            peer_ip: peer_ip.to_string(),
            peer_port: 18080,
            connection_id: id.to_string(),
            direction: dir,
            is_open: open,
        }
    }

    fn two_nodes(a: Vec<ConnectionEvent>, b: Vec<ConnectionEvent>) -> NetworkGraphReport {
        let agents = vec![agent("a", "1.0.0.1"), agent("b", "1.0.0.2")];
        let mut da = NodeLogData::new("a".into());
        da.connection_events = a;
        let mut db = NodeLogData::new("b".into());
        db.connection_events = b;
        let log_data: HashMap<String, NodeLogData> =
            [("a".to_string(), da), ("b".to_string(), db)].into();
        analyze_network_graph(&log_data, &agents, None, 12)
    }

    use ConnectionDirection::{Inbound, Outbound};

    /// MEAS-9: --expected-outbound is the limit used, not a constant 8.
    #[test]
    fn outbound_limit_is_the_expected_outbound_argument() {
        let agents = vec![agent("a", "1.0.0.1"), agent("b", "1.0.0.2")];
        let mut da = NodeLogData::new("a".into());
        for i in 0..10 {
            da.connection_events
                .push(ev(1.0, "1.0.0.2", &format!("c{i}"), Outbound, true));
        }
        let log_data: HashMap<String, NodeLogData> = [("a".to_string(), da)].into();

        let r8 = analyze_network_graph(&log_data, &agents, None, 8);
        assert!(!r8.validation.outbound_valid);
        assert_eq!(r8.validation.expected_max_outbound, 8);
        let r12 = analyze_network_graph(&log_data, &agents, None, 12);
        assert!(r12.validation.outbound_valid);
        assert_eq!(r12.validation.actual_max_outbound, 10);
    }

    /// MEAS-9: both ends of a connection log it; count it once.
    #[test]
    fn a_connection_is_counted_once_not_once_per_endpoint() {
        let r = two_nodes(
            vec![ev(1.0, "1.0.0.2", "u1", Outbound, true)],
            vec![ev(1.1, "1.0.0.1", "u2", Inbound, true)],
        );
        assert_eq!(r.final_state.active_endpoints, 2);
        assert_eq!(r.final_state.total_connections, 1);
        assert_eq!(r.churn_stats.long_lived_connections, 1);
    }

    /// B2-3: a connection whose peer has no parsed log (cuprated, missing log)
    /// has one endpoint only: it counts once, not half. a-b is logged at both
    /// ends; a-c and b-c only at the logged end. That is 3 connections.
    #[test]
    fn a_connection_to_a_node_without_a_log_is_counted_once() {
        let agents = vec![
            agent("a", "1.0.0.1"),
            agent("b", "1.0.0.2"),
            agent("c", "1.0.0.3"),
        ];
        let mut da = NodeLogData::new("a".into());
        da.connection_events = vec![
            ev(1.0, "1.0.0.2", "ab", Outbound, true),
            ev(1.0, "1.0.0.3", "ac", Outbound, true),
        ];
        let mut db = NodeLogData::new("b".into());
        db.connection_events = vec![
            ev(1.1, "1.0.0.1", "ba", Inbound, true),
            ev(1.1, "1.0.0.3", "bc", Outbound, true),
        ];
        let log_data: HashMap<String, NodeLogData> =
            [("a".to_string(), da), ("b".to_string(), db)].into();
        let r = analyze_network_graph(&log_data, &agents, None, 12);
        assert_eq!(r.nodes_without_log, vec!["c".to_string()]);
        assert_eq!(r.final_state.active_endpoints, 4);
        assert_eq!(r.final_state.total_connections, 3);
        assert_eq!(r.churn_stats.long_lived_connections, 3);
    }

    /// MEAS-9: closed-connection durations and the ages of still-open ones
    /// are separate figures; the open ones are not dropped from the picture.
    #[test]
    fn closed_durations_and_open_ages_are_reported_separately() {
        let r = two_nodes(
            vec![
                ev(0.0, "1.0.0.2", "short", Outbound, true),
                ev(10.0, "1.0.0.2", "short", Outbound, false),
                ev(5.0, "1.0.0.2", "long", Outbound, true),
                ev(105.0, "1.0.0.2", "late", Outbound, true),
            ],
            vec![],
        );
        // closed: one connection of 10 s
        assert_eq!(r.churn_stats.closed_measured, 1);
        assert!((r.churn_stats.avg_duration_sec - 10.0).abs() < 1e-9);
        // open at t=105 (end of the log): "long" is 100 s old, "late" is 0 s
        assert!((r.churn_stats.avg_open_age_sec - 50.0).abs() < 1e-9);
        assert!((r.churn_stats.median_open_age_sec - 50.0).abs() < 1e-9);
        assert_eq!(r.final_state.active_endpoints, 2);
    }

    /// MEAS-9: snapshot times print relative to the simulation start.
    #[test]
    fn time_label_is_relative_to_the_simulation_start() {
        let r = two_nodes(
            vec![
                ev(9187.886, "1.0.0.2", "x", Outbound, true),
                ev(9187.886, "1.0.0.2", "y", Outbound, true),
            ],
            vec![],
        );
        assert_eq!(r.final_state.time_label, "t=2h33m");
        assert!(r
            .snapshots
            .iter()
            .all(|s| s.time_label.starts_with("t=2h33m")));
    }

    /// MEAS-3 for the graph: a daemon with no parsed log is not "isolated".
    #[test]
    fn daemon_without_a_log_is_not_isolated() {
        let agents = vec![agent("a", "1.0.0.1"), agent("b", "1.0.0.2")];
        let mut da = NodeLogData::new("a".into());
        da.connection_events
            .push(ev(1.0, "1.0.0.2", "x", Outbound, true));
        let log_data: HashMap<String, NodeLogData> = [("a".to_string(), da)].into();
        let r = analyze_network_graph(&log_data, &agents, None, 12);
        assert_eq!(r.nodes_without_log, vec!["b".to_string()]);
        assert!(r.final_state.isolated_nodes.is_empty());
        assert_eq!(r.final_state.node_degrees.len(), 1);
    }
}
