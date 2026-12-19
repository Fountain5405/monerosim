//! Agent distribution across network topology.
//!
//! This module handles the distribution of agents across different network
//! topologies. For GML topologies, it supports multiple distribution strategies:
//!
//! - **Global**: Distribute agents proportionally across all 6 geographic regions
//! - **Sequential**: Assign agents to nodes 0, 1, 2, ... (legacy behavior)
//! - **Weighted**: Custom weights per region
//!
//! The distribution ensures agents are spread across the simulated Internet
//! rather than clustering in a single region.

use log::{debug, info, warn};
use std::collections::BTreeMap;
use std::path::Path;

use crate::config::{DistributionStrategy, RegionWeights};
use crate::ip::as_manager::{calculate_region_boundaries, region_is_empty};
use crate::utils::seeded_hash::{finalize_hash, seeded_hash};

/// Role key prefix of an agent id: the id with its trailing digits removed,
/// then any trailing `-` or `_`.
/// `relay-001` -> `relay`, `spy-a-003` -> `spy-a`, `alice` -> `alice`.
fn group_prefix(id: &str) -> &str {
    id.trim_end_matches(|c: char| c.is_ascii_digit())
        .trim_end_matches(|c| c == '-' || c == '_')
}

/// Distributes agents across network topology nodes.
///
/// # Arguments
///
/// * `topology_path` - Optional path to GML topology file
/// * `agents` - `(agent id, is_miner)` of every agent to place, in the order
///   the result is returned in (the Weighted strategy groups them by role)
/// * `as_numbers` - Vector of AS numbers from GML (if available)
/// * `strategy` - Distribution strategy to use (defaults to Global)
/// * `weights` - Optional custom region weights (for Weighted strategy)
/// * `seed` - `general.simulation_seed` (the Weighted strategy's shuffles)
///
/// # Returns
///
/// * Vector of node assignments (indices for GML, empty for switch)
pub fn distribute_agents_across_topology(
    topology_path: Option<&Path>,
    agents: &[(&str, bool)],
    as_numbers: &[Option<String>],
    strategy: Option<&DistributionStrategy>,
    weights: Option<&RegionWeights>,
    seed: u64,
) -> Vec<Option<usize>> {
    let strategy = strategy.unwrap_or(&DistributionStrategy::Global);
    let total_nodes = as_numbers.len();
    let agent_count = agents.len();

    match topology_path {
        Some(path) => {
            info!(
                "Distributing {} agents across GML topology '{}' using {:?} strategy",
                agent_count,
                path.display(),
                strategy
            );
            distribute_agents_gml(agents, total_nodes, strategy, weights, seed)
        }
        None => {
            info!("Using switch-based topology with {} agents", agent_count);
            // For switch-based topology, there's no explicit distribution needed
            vec![None; agent_count]
        }
    }
}

/// Distributes agents across GML topology using the specified strategy.
///
/// # Arguments
///
/// * `agents` - `(agent id, is_miner)` of every agent to place
/// * `total_nodes` - Total number of nodes in the GML topology
/// * `strategy` - Distribution strategy to use
/// * `weights` - Optional custom region weights
/// * `seed` - `general.simulation_seed`
///
/// # Returns
///
/// * Vector of node assignments (indices in the GML file)
fn distribute_agents_gml(
    agents: &[(&str, bool)],
    total_nodes: usize,
    strategy: &DistributionStrategy,
    weights: Option<&RegionWeights>,
    seed: u64,
) -> Vec<Option<usize>> {
    let agent_count = agents.len();
    if total_nodes == 0 {
        warn!("No topology nodes available for distribution");
        return vec![None; agent_count];
    }

    match strategy {
        DistributionStrategy::Sequential => {
            info!("Using sequential distribution (nodes 0, 1, 2, ...)");
            distribute_sequential(agent_count, total_nodes)
        }
        DistributionStrategy::Global => {
            info!("Using global distribution across all regions");
            distribute_global(agent_count, total_nodes)
        }
        DistributionStrategy::Weighted => {
            info!("Using weighted distribution with custom region weights");
            distribute_weighted(agents, total_nodes, weights, seed)
        }
    }
}

/// Sequential distribution: assign agents to nodes 0, 1, 2, ...
/// This is the legacy behavior that clusters agents in the first region.
fn distribute_sequential(agent_count: usize, total_nodes: usize) -> Vec<Option<usize>> {
    (0..agent_count).map(|i| Some(i % total_nodes)).collect()
}

/// Global distribution: spread agents proportionally across all 6 regions.
///
/// Agents are distributed round-robin across regions, then spread within
/// each region. This ensures geographic diversity.
fn distribute_global(agent_count: usize, total_nodes: usize) -> Vec<Option<usize>> {
    let boundaries = calculate_region_boundaries(total_nodes);
    let mut assignments = Vec::with_capacity(agent_count);

    // Track how many agents we've placed in each region
    let mut region_counters = [0usize; 6];

    // Regions that hold at least one node (all six unless the topology has
    // fewer than 6 nodes).
    let live: Vec<usize> = (0..6)
        .filter(|&r| !region_is_empty(&boundaries[r]))
        .collect();

    for i in 0..agent_count {
        // Cycle through the non-empty regions round-robin
        let region_idx = live[i % live.len()];
        let (region, start, end) = boundaries[region_idx];
        let region_size = end - start + 1;

        // Calculate offset within the region
        let offset = region_counters[region_idx] % region_size;
        let node = start + offset;

        assignments.push(Some(node));
        region_counters[region_idx] += 1;

        debug!("Agent {} -> node {} ({:?})", i, node, region);
    }

    // Log distribution summary
    info!("Global distribution summary:");
    for (i, (region, _, _)) in boundaries.iter().enumerate() {
        if region_counters[i] > 0 {
            info!("  {:?}: {} agents", region, region_counters[i]);
        }
    }

    assignments
}

/// Weighted distribution: spread each role group over the regions in
/// proportion to the weights.
///
/// Agents are grouped by role key `(id prefix, is_miner)` (see
/// [`group_prefix`]). Within a group the members are ordered by a seeded hash
/// of their id, then placed by systematic sampling: member `k` of `n` goes to
/// the region whose cumulative-weight interval contains `(k + u) / n`, where
/// `u` in `[0, 1)` is a seeded per-group offset. Every group's count per
/// region is therefore within one of `n * weight`, a singleton group is a
/// weighted draw, and region does not follow agent-id order. Zero-weight
/// regions get nobody.
///
/// The node inside a region is `start + j % region_size` for the j-th agent
/// placed there, with agents taken in seeded-hash order (not id order).
fn distribute_weighted(
    agents: &[(&str, bool)],
    total_nodes: usize,
    weights: Option<&RegionWeights>,
    seed: u64,
) -> Vec<Option<usize>> {
    let boundaries = calculate_region_boundaries(total_nodes);

    // Get weights or use defaults
    let mut region_weights: [u32; 6] = match weights {
        Some(w) => [
            w.north_america.unwrap_or(17),
            w.europe.unwrap_or(25),
            w.asia.unwrap_or(25),
            w.south_america.unwrap_or(17),
            w.africa.unwrap_or(8),
            w.oceania.unwrap_or(8),
        ],
        None => [17, 25, 25, 17, 8, 8], // Default proportions
    };
    // A region with no node (topology under 6 nodes) cannot take agents.
    for r in 0..6 {
        if region_is_empty(&boundaries[r]) {
            region_weights[r] = 0;
        }
    }
    if region_weights.iter().sum::<u32>() == 0 {
        warn!("All region weights are zero; using the default proportions");
        region_weights = [17, 25, 25, 17, 8, 8];
        for r in 0..6 {
            if region_is_empty(&boundaries[r]) {
                region_weights[r] = 0;
            }
        }
    }
    let total_weight: u32 = region_weights.iter().sum();

    // Cumulative upper bounds C_r of the region intervals, normalised to 1.
    let mut cumulative = [0.0f64; 6];
    let mut running = 0u32;
    for r in 0..6 {
        running += region_weights[r];
        cumulative[r] = running as f64 / total_weight as f64;
    }
    // Last region with weight: the fallback for rounding at the top end.
    let last_weighted = (0..6).rev().find(|&r| region_weights[r] > 0).unwrap_or(0);

    let order_key = |id: &str| finalize_hash(seeded_hash(seed, &format!("region:{}", id)));

    // Role groups, in key order, each holding indices into `agents`.
    let mut groups: BTreeMap<(&str, bool), Vec<usize>> = BTreeMap::new();
    for (i, &(id, is_miner)) in agents.iter().enumerate() {
        groups
            .entry((group_prefix(id), is_miner))
            .or_default()
            .push(i);
    }

    let mut region_of = vec![0usize; agents.len()];
    for ((prefix, is_miner), mut members) in groups {
        members.sort_by_key(|&i| (order_key(agents[i].0), agents[i].0));
        let n = members.len() as f64;
        let key = format!("{}:{}", prefix, if is_miner { "miner" } else { "node" });
        let u = (finalize_hash(seeded_hash(seed, &format!("region-offset:{}", key))) >> 11) as f64
            / (1u64 << 53) as f64;
        for (k, &i) in members.iter().enumerate() {
            let x = (k as f64 + u) / n;
            region_of[i] = (0..6)
                .find(|&r| region_weights[r] > 0 && x < cumulative[r])
                .unwrap_or(last_weighted);
        }
    }

    // Node within the region: agents in seeded-hash order, round-robin over
    // the region's nodes.
    let mut by_hash: Vec<usize> = (0..agents.len()).collect();
    by_hash.sort_by_key(|&i| (order_key(agents[i].0), agents[i].0));
    let mut region_counters = [0usize; 6];
    let mut assignments = vec![None; agents.len()];
    for i in by_hash {
        let r = region_of[i];
        let (region, start, end) = boundaries[r];
        let region_size = end - start + 1;
        let node = start + region_counters[r] % region_size;
        region_counters[r] += 1;
        assignments[i] = Some(node);
        debug!("Agent {} -> node {} ({:?})", agents[i].0, node, region);
    }

    // Log distribution summary
    info!("Weighted distribution summary:");
    for (i, (region, _, _)) in boundaries.iter().enumerate() {
        if region_counters[i] > 0 {
            info!(
                "  {:?}: {} agents (weight {})",
                region, region_counters[i], region_weights[i]
            );
        }
    }

    assignments
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_sequential_distribution() {
        let result = distribute_sequential(10, 100);
        assert_eq!(result.len(), 10);
        for (i, node) in result.iter().enumerate() {
            assert_eq!(*node, Some(i));
        }
    }

    #[test]
    fn test_global_distribution_spreads_across_regions() {
        // With 12 agents and 1200 nodes, we should have 2 agents per region
        let result = distribute_global(12, 1200);
        assert_eq!(result.len(), 12);

        // Calculate boundaries for 1200 nodes
        let boundaries = calculate_region_boundaries(1200);

        // Check that agents are in different regions
        let mut region_counts = [0; 6];
        for node in result.iter() {
            if let Some(n) = node {
                for (i, (_, start, end)) in boundaries.iter().enumerate() {
                    if *n >= *start && *n <= *end {
                        region_counts[i] += 1;
                        break;
                    }
                }
            }
        }

        // Each region should have exactly 2 agents (12 agents / 6 regions)
        for count in region_counts {
            assert_eq!(count, 2);
        }
    }

    #[test]
    fn test_global_distribution_wraps_within_region() {
        // With 24 agents and 1200 nodes, regions should wrap
        let result = distribute_global(24, 1200);
        assert_eq!(result.len(), 24);

        // All assignments should be valid
        for node in result.iter() {
            assert!(node.is_some());
            assert!(node.unwrap() < 1200);
        }
    }

    #[test]
    fn test_weighted_distribution() {
        let weights = RegionWeights {
            north_america: Some(50), // 50% to North America
            europe: Some(50),        // 50% to Europe
            asia: Some(0),
            south_america: Some(0),
            africa: Some(0),
            oceania: Some(0),
        };

        let owned = owned_agents(&[("relay", 10, false)]);
        let result = distribute_weighted(&refs(&owned), 1200, Some(&weights), 7);
        assert_eq!(result.len(), 10);

        // All agents should be in North America (0-199) or Europe (200-499)
        let boundaries = calculate_region_boundaries(1200);
        let eu_end = boundaries[1].2;

        for node in result.iter() {
            if let Some(n) = node {
                assert!(*n <= eu_end, "Node {} should be in NA or EU", n);
            }
        }
    }

    // ---- GEN-1: Weighted placement must not follow agent-id order ----

    /// `(prefix, count, is_miner)` -> owned `(id, is_miner)` list in the
    /// BTreeMap (alphabetical) order the generator feeds the distributor.
    fn owned_agents(groups: &[(&str, usize, bool)]) -> Vec<(String, bool)> {
        let mut v: Vec<(String, bool)> = Vec::new();
        for &(prefix, n, miner) in groups {
            for i in 1..=n {
                v.push((format!("{}-{:03}", prefix, i), miner));
            }
        }
        v.sort();
        v
    }

    fn refs(v: &[(String, bool)]) -> Vec<(&str, bool)> {
        v.iter().map(|(id, m)| (id.as_str(), *m)).collect()
    }

    fn region_index(node: usize, total_nodes: usize) -> usize {
        calculate_region_boundaries(total_nodes)
            .iter()
            .position(|&(_, s, e)| node >= s && node <= e)
            .expect("node inside some region")
    }

    fn na_eu_as_oc() -> RegionWeights {
        RegionWeights {
            north_america: Some(58),
            europe: Some(30),
            asia: Some(9),
            south_america: Some(0),
            africa: Some(0),
            oceania: Some(3),
        }
    }

    /// The mainnet replica's role mix (miner 5, relay 640, user 200, six spy
    /// groups of 18, observer 20).
    fn replica_groups() -> Vec<(&'static str, usize, bool)> {
        vec![
            ("miner", 5, true),
            ("relay", 640, false),
            ("user", 200, false),
            ("spy-a", 18, false),
            ("spy-b", 18, false),
            ("spy-c", 18, false),
            ("spy-d", 18, false),
            ("spy-e", 18, false),
            ("spy-f", 18, false),
            ("observer", 20, false),
        ]
    }

    #[test]
    fn weighted_every_role_group_is_within_one_of_the_weights() {
        let weights = na_eu_as_oc();
        let w = [0.58, 0.30, 0.09, 0.0, 0.0, 0.03];
        let total_nodes = 5000;
        let owned = owned_agents(&replica_groups());
        for seed in [0u64, 1, 42, 12345] {
            let out = distribute_weighted(&refs(&owned), total_nodes, Some(&weights), seed);
            assert_eq!(out.len(), owned.len());
            for (prefix, n, _) in replica_groups() {
                let mut counts = [0usize; 6];
                for (i, (id, _)) in owned.iter().enumerate() {
                    if group_prefix(id) == prefix {
                        counts[region_index(out[i].unwrap(), total_nodes)] += 1;
                    }
                }
                for r in 0..6 {
                    let want = n as f64 * w[r];
                    assert!(
                        (counts[r] as f64 - want).abs() <= 1.0,
                        "seed {seed} group {prefix}: region {r} has {} want {want:.2} ({counts:?})",
                        counts[r]
                    );
                }
            }
        }
    }

    #[test]
    fn weighted_placement_is_not_in_agent_id_order() {
        // Old behaviour: alphabetically first agents all in NA, last ones in
        // the last non-zero region. The first 40 ids of one role must now
        // span several regions.
        let owned = owned_agents(&[("relay", 640, false)]);
        let out = distribute_weighted(&refs(&owned), 5000, Some(&na_eu_as_oc()), 42);
        let first: std::collections::HashSet<usize> = out[..40]
            .iter()
            .map(|n| region_index(n.unwrap(), 5000))
            .collect();
        assert!(
            first.len() >= 2,
            "first 40 relays all in one region: {first:?}"
        );
    }

    #[test]
    fn weighted_singleton_is_a_weighted_draw_not_the_heaviest_region() {
        // One agent per call, 300 seeds: NA (58%) must not win every time.
        let owned = vec![("solo".to_string(), false)];
        let mut counts = [0usize; 6];
        for seed in 0..300u64 {
            let out = distribute_weighted(&refs(&owned), 5000, Some(&na_eu_as_oc()), seed);
            counts[region_index(out[0].unwrap(), 5000)] += 1;
        }
        assert!(counts[0] > 120 && counts[0] < 230, "NA {counts:?}");
        assert!(counts[1] > 50, "EU {counts:?}");
        assert_eq!(counts[3] + counts[4], 0, "zero-weight regions got agents");
    }

    #[test]
    fn weighted_depends_on_the_seed() {
        let owned = owned_agents(&[("relay", 100, false)]);
        let a = distribute_weighted(&refs(&owned), 5000, Some(&na_eu_as_oc()), 1);
        let b = distribute_weighted(&refs(&owned), 5000, Some(&na_eu_as_oc()), 2);
        assert_ne!(a, b);
        assert_eq!(
            a,
            distribute_weighted(&refs(&owned), 5000, Some(&na_eu_as_oc()), 1)
        );
    }

    #[test]
    fn group_prefix_strips_digits_then_separators() {
        assert_eq!(group_prefix("relay-001"), "relay");
        assert_eq!(group_prefix("spy-a-003"), "spy-a");
        assert_eq!(group_prefix("alice"), "alice");
        assert_eq!(group_prefix("user_12"), "user");
        assert_eq!(group_prefix("user007"), "user");
    }

    // ---- Global and Sequential are pinned to the pre-GEN-1 output ----

    #[test]
    fn global_and_sequential_assignments_are_unchanged() {
        let owned = owned_agents(&[("relay", 8, false)]);
        let seq = distribute_agents_gml(
            &refs(&owned),
            1200,
            &DistributionStrategy::Sequential,
            None,
            7,
        );
        assert_eq!(seq, (0..8).map(Some).collect::<Vec<_>>());
        let glob =
            distribute_agents_gml(&refs(&owned), 1200, &DistributionStrategy::Global, None, 7);
        let want: Vec<Option<usize>> = [0, 200, 500, 800, 1000, 1100, 1, 201]
            .iter()
            .map(|&n| Some(n))
            .collect();
        assert_eq!(glob, want);

        let owned = owned_agents(&[("relay", 14, false)]);
        let glob = distribute_agents_gml(&refs(&owned), 30, &DistributionStrategy::Global, None, 7);
        let want: Vec<Option<usize>> = [0, 5, 13, 21, 26, 28, 1, 6, 14, 22, 27, 29, 2, 7]
            .iter()
            .map(|&n| Some(n))
            .collect();
        assert_eq!(glob, want);
    }

    #[test]
    fn tiny_gml_places_every_agent_on_an_existing_node() {
        // GEN-10: 3-node GML, 1 miner + 6 relays, every strategy.
        let owned = owned_agents(&[("miner", 1, true), ("relay", 6, false)]);
        for strategy in [
            DistributionStrategy::Global,
            DistributionStrategy::Sequential,
            DistributionStrategy::Weighted,
        ] {
            let out = distribute_agents_gml(&refs(&owned), 3, &strategy, None, 5);
            assert_eq!(out.len(), 7);
            for node in out {
                assert!(
                    node.unwrap() < 3,
                    "{strategy:?} placed an agent on node {node:?}"
                );
            }
        }
    }

    #[test]
    fn every_small_gml_size_places_agents_on_existing_nodes() {
        let owned = owned_agents(&[("miner", 2, true), ("relay", 25, false)]);
        for n in 1..=30usize {
            for strategy in [DistributionStrategy::Global, DistributionStrategy::Weighted] {
                let out = distribute_agents_gml(&refs(&owned), n, &strategy, None, 5);
                for node in out {
                    assert!(node.unwrap() < n, "N={n} {strategy:?}: node {node:?}");
                }
            }
        }
    }
}
