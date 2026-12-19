//! IP address allocation logic.
//!
//! This file contains the core IP allocation algorithms, including
//! geographic distribution across continents and subnet management
//! for different network configurations.

use super::as_manager::AsSubnetManager;
use super::registry::{AgentType, GlobalIpRegistry};
use crate::gml_parser::{GmlGraph, GmlNode};

/// Get AS number from a GML node
fn get_node_as_number(gml_node: &GmlNode) -> Option<String> {
    gml_node
        .attributes
        .get("AS")
        .or_else(|| gml_node.attributes.get("as"))
        .cloned()
}

/// The /24 (as "a.b.c") that AS-aware allocation hands out on GML node
/// `node_id`. `None` when the node is unknown, has no AS number, or carries a
/// pre-allocated `ip` (the allocator then uses that address instead).
pub(crate) fn node_subnet_base(gml: &GmlGraph, node_id: u32) -> Option<String> {
    let node = gml.nodes.iter().find(|n| n.id == node_id)?;
    if node.get_ip().is_some() {
        return None;
    }
    AsSubnetManager::get_subnet_base(&get_node_as_number(node)?, gml.nodes.len())
}

/// Get IP address for an agent using the centralized Global IP Registry
/// Priority order:
/// 0) Pre-registered IP (e.g., Monero fallback seed pinning) — honored unconditionally
/// 1) Subnet group (if specified) - agents with the same group share a /24 subnet
/// 2) Pre-allocated GML IP
/// 3) AS-aware IP
/// 4) Switch network (no GML): counter-based, one /16 per host
/// 5) Dynamic IP assignment (GML fallback)
pub fn get_agent_ip(
    agent_type: AgentType,
    agent_id: &str,
    agent_index: usize,
    network_node_id: u32,
    gml_graph: Option<&GmlGraph>,
    using_gml_topology: bool,
    subnet_manager: &mut AsSubnetManager,
    ip_registry: &mut GlobalIpRegistry,
    subnet_group: Option<&str>,
) -> color_eyre::eyre::Result<String> {
    // Priority 0: Honor any IP that was pre-registered for this agent before
    // the main allocation loop ran (e.g., Monero fallback seed IP pinning).
    if let Some(pre_registered) = ip_registry.get_ip_for_agent(agent_id).cloned() {
        log::debug!(
            "Using pre-registered IP {} for agent {}",
            pre_registered,
            agent_id
        );
        return Ok(pre_registered);
    }

    // Priority 1: If subnet_group is specified, use subnet group allocation
    if let Some(group) = subnet_group {
        match ip_registry.assign_subnet_group_ip(group, agent_id) {
            Ok(ip) => {
                log::info!(
                    "Assigned subnet group IP {} to agent {} (group: {})",
                    ip,
                    agent_id,
                    group
                );
                return Ok(ip);
            }
            Err(e) => {
                log::warn!("Failed to assign subnet group IP for agent {}: {}. Falling back to default allocation.", agent_id, e);
                // Fall through to default allocation
            }
        }
    }
    // For GML topologies, try pre-allocated and AS-aware assignment first
    if using_gml_topology {
        if let Some(gml) = gml_graph {
            // Find the GML node with the matching network_node_id
            if let Some(gml_node) = gml.nodes.iter().find(|node| node.id == network_node_id) {
                // Priority 1: Check for pre-allocated IP from GML node
                if let Some(pre_allocated_ip) = gml_node.get_ip() {
                    // Validate IP format
                    if !GmlNode::is_valid_ip(pre_allocated_ip) {
                        log::warn!(
                            "Invalid pre-allocated IP '{}' for node {} in GML file",
                            pre_allocated_ip,
                            network_node_id
                        );
                    } else {
                        // Check for conflicts with existing assignments
                        if let Some(conflicting_agent) =
                            ip_registry.get_agent_for_ip(pre_allocated_ip)
                        {
                            if conflicting_agent != agent_id {
                                log::warn!("IP conflict detected: {} already assigned to agent {}, agent {} (node {}) will use fallback IP",
                                           pre_allocated_ip, conflicting_agent, agent_id, network_node_id);
                                // Continue to fallback instead of panicking
                            } else {
                                log::debug!(
                                    "Using pre-allocated IP {} for agent {} (node {})",
                                    pre_allocated_ip,
                                    agent_id,
                                    network_node_id
                                );
                                return Ok(pre_allocated_ip.to_string());
                            }
                        } else {
                            // Register this IP in our central registry
                            if let Err(conflict) =
                                ip_registry.register_pre_allocated_ip(pre_allocated_ip, agent_id)
                            {
                                log::error!(
                                    "Failed to register pre-allocated IP {} for agent {}: {}",
                                    pre_allocated_ip,
                                    agent_id,
                                    conflict
                                );
                                // Continue to fallback
                            } else {
                                log::info!(
                                    "Assigned pre-allocated IP {} to agent {} (node {})",
                                    pre_allocated_ip,
                                    agent_id,
                                    network_node_id
                                );
                                return Ok(pre_allocated_ip.to_string());
                            }
                        }
                    }
                }

                // Priority 2: Try AS-aware assignment using the legacy AS subnet manager
                if let Some(as_number) = get_node_as_number(gml_node) {
                    // A GML past what the per-AS /16 layout covers must not
                    // quietly drop to the dynamic registry (shared /16s).
                    let total_nodes = gml.nodes.len();
                    if AsSubnetManager::get_subnet_base(&as_number, total_nodes).is_none()
                        && as_number.parse::<u32>().is_ok()
                    {
                        return Err(color_eyre::eyre::eyre!(
                            "GML topology with {} nodes is too large for per-AS /16 address \
                             allocation: AS {} (node {}) does not fit its region's address table",
                            total_nodes,
                            as_number,
                            network_node_id
                        ));
                    }
                    if let Some(as_ip) =
                        subnet_manager.assign_as_aware_ip(&as_number, gml.nodes.len())
                    {
                        // Check if this AS IP conflicts with our registry
                        if let Some(conflicting_agent) = ip_registry.get_agent_for_ip(&as_ip) {
                            if conflicting_agent != agent_id {
                                log::warn!("AS-aware IP {} for agent {} conflicts with existing assignment to {}", as_ip, agent_id, conflicting_agent);
                            } else {
                                log::debug!(
                                    "Using AS-aware IP {} for agent {} (AS {}, node {})",
                                    as_ip,
                                    agent_id,
                                    as_number,
                                    network_node_id
                                );
                                return Ok(as_ip);
                            }
                        } else {
                            // Register this IP in our central registry
                            if let Err(conflict) =
                                ip_registry.register_pre_allocated_ip(&as_ip, agent_id)
                            {
                                log::warn!(
                                    "Failed to register AS-aware IP {} for agent {}: {}",
                                    as_ip,
                                    agent_id,
                                    conflict
                                );
                                // Continue to fallback
                            } else {
                                log::info!(
                                    "Assigned AS-aware IP {} to agent {} (AS {}, node {})",
                                    as_ip,
                                    agent_id,
                                    as_number,
                                    network_node_id
                                );
                                return Ok(as_ip);
                            }
                        }
                    }
                }
            } else {
                return Err(color_eyre::eyre::eyre!(
                    "Agent '{}' is assigned to node {} which doesn't exist in the GML topology \
                     ({} nodes)",
                    agent_id,
                    network_node_id,
                    gml.nodes.len()
                ));
            }
        }
    }

    // Priority 3a: Switch network (no GML): one address per host from a
    // counter, one /16 each, independent of the agent id.
    if !using_gml_topology {
        return match ip_registry.assign_switch_ip(agent_id) {
            Ok(ip) => {
                log::info!("Assigned switch IP {} to agent {}", ip, agent_id);
                Ok(ip)
            }
            Err(error) => Err(color_eyre::eyre::eyre!(error)),
        };
    }

    // Priority 3: Use the centralized IP registry for dynamic assignment
    match ip_registry.assign_ip(agent_type, agent_id) {
        Ok(ip) => {
            log::info!(
                "Assigned dynamic IP {} to agent {} using global registry",
                ip,
                agent_id
            );
            Ok(ip)
        }
        Err(error) => {
            // Fallback to legacy assignment if centralized registry fails
            log::warn!(
                "IP registry assignment failed for {}: {}. Using geographic fallback.",
                agent_id,
                error
            );

            // Fallback range: 198.18.0.0/15 (RFC 2544 benchmarking).
            // Public per epee::is_ip_local, so monerod accepts it
            // without --allow-local-ip. Easy to recognize as "test".
            let fallback_ip = match agent_type {
                AgentType::UserAgent => format!("198.18.10.{}", 10 + (agent_index % 245)),
                AgentType::MinerDistributor => format!("198.18.20.{}", 10 + (agent_index % 245)),
                AgentType::PureScriptAgent => format!("198.18.30.{}", 10 + (agent_index % 245)),
                AgentType::Infrastructure => format!("198.18.40.{}", 10 + (agent_index % 245)),
            };

            // Try to register the fallback IP. If it's already owned by a
            // *different* agent, returning it would assign one IP to two
            // hosts — that is a hard error rather than a silent duplicate.
            if let Some(conflicting_agent) = ip_registry.get_agent_for_ip(&fallback_ip) {
                if conflicting_agent != agent_id {
                    return Err(color_eyre::eyre::eyre!(
                        "Cannot assign a unique IP to agent '{}': geographic fallback {} is already assigned to agent '{}' (registry error: {})",
                        agent_id, fallback_ip, conflicting_agent, error
                    ));
                }
                // Same agent already owns it — safe to reuse.
            } else {
                // Newly-free IP: register it (cannot conflict, just checked).
                let _ = ip_registry.register_pre_allocated_ip(&fallback_ip, agent_id);
            }

            log::info!("Assigned fallback IP {} to agent {}", fallback_ip, agent_id);
            Ok(fallback_ip)
        }
    }
}
