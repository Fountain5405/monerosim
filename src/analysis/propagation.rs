//! Transaction propagation timing analysis.
//!
//! Analyzes how quickly transactions propagate through the network and
//! identifies bottleneck nodes.

use std::collections::HashMap;

use super::stats::{mean, median, percentile};
use super::types::*;

/// Analyze propagation timing for all transactions
pub fn analyze_propagation(
    transactions: &[Transaction],
    blocks: &[BlockInfo],
    log_data: &HashMap<String, NodeLogData>,
    total_nodes: usize,
) -> PropagationReport {
    // Build TX hash to block inclusion time mapping
    let mut tx_to_block: HashMap<String, (u64, SimTime)> = HashMap::new();

    // We need to estimate block times from log data
    // Collect all block observations and find the earliest time for each height
    let mut block_times: HashMap<u64, SimTime> = HashMap::new();
    for (_, node_data) in log_data {
        for obs in &node_data.block_observations {
            block_times
                .entry(obs.height)
                .and_modify(|t| {
                    if obs.timestamp < *t {
                        *t = obs.timestamp;
                    }
                })
                .or_insert(obs.timestamp);
        }
    }

    // Map TX hashes to their block inclusion time
    for block in blocks {
        if let Some(&block_time) = block_times.get(&block.height) {
            for tx_hash in &block.transactions {
                tx_to_block.insert(tx_hash.clone(), (block.height, block_time));
            }
        }
    }

    // Build TX hash to observations mapping
    let mut tx_observations: HashMap<String, Vec<&TxObservation>> = HashMap::new();
    for (_, node_data) in log_data {
        for obs in &node_data.tx_observations {
            tx_observations
                .entry(obs.tx_hash.clone())
                .or_default()
                .push(obs);
        }
    }

    // Analyze each transaction
    let analyses: Vec<PropagationAnalysis> = transactions
        .iter()
        .filter_map(|tx| {
            let observations = tx_observations.get(&tx.tx_hash)?;
            Some(analyze_single_tx_propagation(
                tx,
                observations,
                tx_to_block.get(&tx.tx_hash).cloned(),
                total_nodes,
            ))
        })
        .collect();

    // Calculate aggregate statistics
    let propagation_times: Vec<f64> = analyses
        .iter()
        .map(|a| a.network_propagation_time_ms)
        .collect();

    let confirmation_delays: Vec<f64> = analyses
        .iter()
        .filter_map(|a| a.confirmation_delay_sec)
        .collect();

    // Find bottleneck nodes
    let bottleneck_nodes = identify_bottlenecks(&analyses, &tx_observations);

    PropagationReport {
        total_transactions: transactions.len(),
        analyzed_transactions: analyses.len(),
        average_propagation_ms: mean(&propagation_times),
        median_propagation_ms: median(&propagation_times),
        p95_propagation_ms: percentile(&propagation_times, 95.0),
        average_confirmation_delay_sec: mean(&confirmation_delays),
        bottleneck_nodes,
        per_tx_analysis: analyses,
    }
}

/// Reduce a transaction's observations to the first receipt per node, sorted
/// by time. A node logs one NOTIFY_NEW_TRANSACTIONS receipt per peer that
/// relays the tx to it; only the earliest says when the node got the tx.
fn first_receipts<'a>(observations: &[&'a TxObservation]) -> Vec<&'a TxObservation> {
    let mut first: HashMap<&str, &'a TxObservation> = HashMap::new();
    for &obs in observations {
        first
            .entry(obs.node_id.as_str())
            .and_modify(|best| {
                if obs.timestamp < best.timestamp {
                    *best = obs;
                }
            })
            .or_insert(obs);
    }
    let mut sorted: Vec<&TxObservation> = first.into_values().collect();
    sorted.sort_by(|a, b| {
        a.timestamp
            .partial_cmp(&b.timestamp)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.node_id.cmp(&b.node_id))
    });
    sorted
}

/// Analyze propagation for a single transaction
fn analyze_single_tx_propagation(
    tx: &Transaction,
    observations: &[&TxObservation],
    block_info: Option<(u64, SimTime)>,
    total_nodes: usize,
) -> PropagationAnalysis {
    // One observation per node (its first receipt), earliest first
    let sorted_obs = first_receipts(observations);

    let first_seen_time = sorted_obs.first().map(|o| o.timestamp);
    let last_seen_time = sorted_obs.last().map(|o| o.timestamp);

    // Calculate propagation times relative to first observation
    let propagation_times: Vec<f64> = sorted_obs
        .iter()
        .map(|o| (o.timestamp - first_seen_time.unwrap_or(o.timestamp)) * 1000.0)
        .collect();

    let network_propagation_time_ms = match (first_seen_time, last_seen_time) {
        (Some(first), Some(last)) => (last - first) * 1000.0,
        _ => 0.0,
    };

    // Calculate confirmation delay
    let (block_inclusion_time, confirmation_delay_sec) = match block_info {
        Some((_, block_time)) => (Some(block_time), Some(block_time - tx.timestamp)),
        None => (None, None),
    };

    // Observations are already one per node
    let nodes_observed = sorted_obs.len();

    let propagation_coverage = if total_nodes > 0 {
        nodes_observed as f64 / total_nodes as f64
    } else {
        0.0
    };

    PropagationAnalysis {
        tx_hash: tx.tx_hash.clone(),
        creation_time: tx.timestamp,
        first_seen_time,
        block_inclusion_time,
        confirmation_delay_sec,
        network_propagation_time_ms,
        median_propagation_ms: median(&propagation_times),
        p95_propagation_ms: percentile(&propagation_times, 95.0),
        nodes_observed,
        total_nodes,
        propagation_coverage,
    }
}

/// Identify nodes that are consistently slow to receive transactions
fn identify_bottlenecks(
    _analyses: &[PropagationAnalysis],
    tx_observations: &HashMap<String, Vec<&TxObservation>>,
) -> Vec<BottleneckNode> {
    // For each node, calculate average time to receive TXs relative to first seen
    let mut node_delays: HashMap<String, Vec<f64>> = HashMap::new();

    for (_tx_hash, observations) in tx_observations {
        if observations.is_empty() {
            continue;
        }

        // First receipt per node; the earliest of those is the reference time
        let firsts = first_receipts(observations);
        let first_time = firsts.first().map(|o| o.timestamp).unwrap_or(0.0);

        for obs in firsts {
            let delay = (obs.timestamp - first_time) * 1000.0;
            node_delays
                .entry(obs.node_id.clone())
                .or_default()
                .push(delay);
        }
    }

    // Find nodes with consistently high delays
    let mut bottlenecks: Vec<BottleneckNode> = node_delays
        .into_iter()
        .filter(|(_, delays)| delays.len() >= 3) // Need at least 3 observations
        .map(|(node_id, delays)| {
            let avg_delay = mean(&delays);
            BottleneckNode {
                node_id,
                average_delay_ms: avg_delay,
                observations: delays.len(),
            }
        })
        .filter(|b| b.average_delay_ms > 200.0) // Threshold for "slow"
        .collect();

    // Sort by average delay (highest first)
    bottlenecks.sort_by(|a, b| {
        b.average_delay_ms
            .partial_cmp(&a.average_delay_ms)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    bottlenecks.truncate(10);

    bottlenecks
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::analysis::log_parser::parse_log_file;
    use std::path::PathBuf;

    const TX: &str = "aed06186e6963a39be99e7d1201ccf0695781d7f1f3783f9216bd798cdb1d34f";

    /// Parsed real log excerpts (tests/fixtures/A/run): each of miner-001,
    /// user-01 and user-02 receives TX three times (first receipts at
    /// 02:33:08.086, 02:33:10.316 and 02:33:12.276; the last duplicate is at
    /// 02:33:13.536), and block 76 (the one that includes TX) is announced as
    /// "(height 77" and added as "HEIGHT 76".
    fn fixture_log_data() -> HashMap<String, NodeLogData> {
        let root =
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/A/run/daemon_logs");
        ["miner-001", "user-01", "user-02"]
            .iter()
            .map(|n| {
                let p = root.join(format!("monero-{n}/bitmonero.log"));
                (n.to_string(), parse_log_file(&p, n).unwrap())
            })
            .collect()
    }

    fn fixture_tx() -> Transaction {
        Transaction {
            tx_hash: TX.to_string(),
            sender_id: "miner-004".into(),
            recipient_id: "user-01".into(),
            amount: 30.0,
            // 02:33:07.886 after SHADOW_EPOCH
            timestamp: crate::SHADOW_EPOCH + 9187.886,
        }
    }

    #[test]
    fn propagation_time_uses_first_receipt_per_node_not_last_duplicate() {
        let log_data = fixture_log_data();
        let report = analyze_propagation(&[fixture_tx()], &[], &log_data, 3);
        let a = &report.per_tx_analysis[0];
        assert_eq!(a.nodes_observed, 3);
        // first receipts: 0, 2230 and 4190 ms after the earliest one
        assert!(
            (a.network_propagation_time_ms - 4190.0).abs() < 0.5,
            "time to reach all nodes = {} (last duplicate would be 5450)",
            a.network_propagation_time_ms
        );
        assert!((a.median_propagation_ms - 2230.0).abs() < 0.5);
        assert!((a.p95_propagation_ms - 4190.0).abs() < 0.5);
        assert!((report.average_propagation_ms - 4190.0).abs() < 0.5);
    }

    #[test]
    fn bottleneck_averages_use_first_receipts_only() {
        // One node, three txs: first receipt on time (0 ms) but a duplicate
        // relay 5 s later each time. Only the first receipts may count.
        let mk = |tx: &str, node: &str, t: f64| TxObservation {
            tx_hash: tx.to_string(),
            node_id: node.to_string(),
            timestamp: t,
            source_ip: String::new(),
            source_port: 0,
            direction: ConnectionDirection::Inbound,
        };
        let mut obs: HashMap<String, Vec<TxObservation>> = HashMap::new();
        for (i, tx) in ["a", "b", "c"].iter().enumerate() {
            let t0 = 100.0 * (i as f64 + 1.0);
            obs.insert(
                tx.to_string(),
                vec![
                    mk(tx, "fast", t0),
                    mk(tx, "slow", t0 + 1.0),
                    mk(tx, "slow", t0 + 6.0), // duplicate relay
                    mk(tx, "fast", t0 + 7.0), // duplicate relay
                ],
            );
        }
        let refs: HashMap<String, Vec<&TxObservation>> = obs
            .iter()
            .map(|(k, v)| (k.clone(), v.iter().collect()))
            .collect();
        let b = identify_bottlenecks(&[], &refs);
        let slow = b.iter().find(|n| n.node_id == "slow").unwrap();
        assert!((slow.average_delay_ms - 1000.0).abs() < 0.5, "{slow:?}");
        assert_eq!(slow.observations, 3);
        assert!(b.iter().all(|n| n.node_id != "fast"));
    }

    #[test]
    fn confirmation_delay_runs_to_the_block_that_includes_the_tx() {
        let log_data = fixture_log_data();
        let block = BlockInfo {
            height: 76,
            transactions: vec![TX.to_string()],
            tx_count: 1,
        };
        let report = analyze_propagation(&[fixture_tx()], &[block], &log_data, 3);
        let delay = report.per_tx_analysis[0].confirmation_delay_sec.unwrap();
        // tx created 02:33:07.886, block 76 first added 02:34:51.964 (the
        // fluffy announcement of block 75, "(height 76", is at 02:32:50)
        assert!((delay - 104.078).abs() < 0.01, "delay = {delay}");
        assert!(report.average_confirmation_delay_sec > 0.0);
    }
}
