//! Miner distributor agent processing.
//!
//! This module handles the configuration and processing of miner distributor agents,
//! which manage the distribution of mining rewards and coordinate mining activities
//! across the network. Miner distributors typically start after block maturity
//! to handle reward distribution.

use crate::config::{AgentConfig, AgentDefinitions, PeerMode};
use crate::gml_parser::GmlGraph;
use crate::ip::{get_agent_ip, AgentType, AsSubnetManager, GlobalIpRegistry};
use crate::process::python_cmd::{effective_python_venv, flag, python_exec_line, python_path};
use crate::shadow::ShadowHost;
use crate::utils::script::write_wrapper_script;
use std::collections::BTreeMap;
use std::path::Path;

/// Process miner distributor agent
pub fn process_miner_distributor(
    agents: &AgentDefinitions,
    hosts: &mut BTreeMap<String, ShadowHost>,
    subnet_manager: &mut AsSubnetManager,
    ip_registry: &mut GlobalIpRegistry,
    environment: &BTreeMap<String, String>,
    shared_dir: &Path,
    current_dir: &str,
    python_venv: Option<&str>,
    gml_graph: Option<&GmlGraph>,
    using_gml_topology: bool,
    agent_offset: usize,
    _peer_mode: &PeerMode,
    scripts_dir: &Path,
) -> color_eyre::eyre::Result<()> {
    // Find miner_distributor agent in the named agents map
    let miner_distributor: Option<(&String, &AgentConfig)> =
        agents.agents.iter().find(|(id, config)| {
            id.contains("miner_distributor")
                || config
                    .script
                    .as_ref()
                    .map_or(false, |s| s.contains("miner_distributor"))
        });

    if let Some((agent_id, miner_distributor_config)) = miner_distributor {
        let miner_distributor_id = agent_id.as_str();
        // Assign miner distributor to node 0 (which has bandwidth info in GML)
        let network_node_id = 0;
        let miner_distributor_ip = get_agent_ip(
            AgentType::MinerDistributor,
            miner_distributor_id,
            agent_offset,
            network_node_id,
            gml_graph,
            using_gml_topology,
            subnet_manager,
            ip_registry,
            None,
        )?;
        let mut processes = Vec::new();

        let mut agent_args: Vec<String> = Vec::new();
        agent_args.extend(flag("--id", miner_distributor_id));
        agent_args.extend(flag("--shared-dir", shared_dir.to_string_lossy()));
        agent_args.extend(flag("--log-level", "DEBUG"));
        let attr = |name: &str, value: &dyn std::fmt::Display| {
            [
                "--attributes".to_string(),
                name.to_string(),
                value.to_string(),
            ]
        };

        // Pass all known miner distributor config fields as attributes
        // These are read by the Python agent via --attributes key value
        if let Some(v) = &miner_distributor_config.min_transaction_amount {
            agent_args.extend(attr("min_transaction_amount", v));
        }
        if let Some(v) = &miner_distributor_config.max_transaction_amount {
            agent_args.extend(attr("max_transaction_amount", v));
        }
        if let Some(v) = &miner_distributor_config.initial_fund_amount {
            agent_args.extend(attr("initial_fund_amount", v));
        }
        // md_* parameters for batch transaction sizing (max 16 outputs per tx in Monero)
        if let Some(v) = miner_distributor_config.md_n_recipients {
            agent_args.extend(attr("md_n_recipients", &v));
        }
        if let Some(v) = miner_distributor_config.md_out_per_tx {
            agent_args.extend(attr("md_out_per_tx", &v));
        }
        if let Some(v) = miner_distributor_config.md_output_amount {
            agent_args.extend(attr("md_output_amount", &v));
        }

        // Add any custom attributes from config
        if let Some(attrs) = &miner_distributor_config.attributes {
            for (key, value) in attrs {
                agent_args.extend(attr(key, value));
            }
        }

        let script = miner_distributor_config
            .script
            .clone()
            .unwrap_or_else(|| "agents.miner_distributor".to_string());
        let venv = effective_python_venv(
            python_venv,
            miner_distributor_config.python_venv.as_deref(),
            miner_distributor_id,
            current_dir,
        )?;
        let python_cmd = python_exec_line(venv.as_deref(), &script, &agent_args);

        // Resolve HOME for fully-qualified paths (no shell expansion needed)
        let home_dir = environment
            .get("HOME")
            .cloned()
            .unwrap_or_else(|| std::env::var("HOME").unwrap_or_else(|_| "/root".to_string()));

        // Include venv site-packages in PYTHONPATH so pip-installed deps (e.g. requests) are found
        let venv_sp = environment
            .get("VENV_SITE_PACKAGES")
            .map(String::as_str)
            .unwrap_or("");

        // Create wrapper script with fully-resolved paths
        let wrapper_script = format!(
            r#"#!/bin/bash
cd {}
export PYTHONPATH={}
export PATH="$PATH:{}/.monerosim/bin"

{} 2>&1
"#,
            current_dir,
            python_path(current_dir, venv_sp, venv.as_deref()),
            home_dir,
            python_cmd
        );

        // Determine execution start time from config's wait_time field
        // Default: 14400s (4h) to ensure sufficient blocks for unlock and ring signatures
        let wait_time_seconds = miner_distributor_config.wait_time.unwrap_or(14400);
        let start_time = format!("{}s", wait_time_seconds);

        let process = write_wrapper_script(
            scripts_dir,
            &format!("{}_wrapper.sh", miner_distributor_id),
            &wrapper_script,
            environment,
            start_time,
            None,
            Some(crate::shadow::ExpectedFinalState::Running),
        )?;
        processes.push(process);

        hosts.insert(
            miner_distributor_id.to_string(),
            ShadowHost {
                network_node_id, // Use the assigned GML node with bandwidth info
                ip_addr: Some(miner_distributor_ip),
                blocked_inbound_ports: None,
                processes,
                bandwidth_down: Some("1000000000".to_string()), // 1 Gbit/s
                bandwidth_up: Some("1000000000".to_string()),   // 1 Gbit/s
            },
        );
        // Note: next_ip is already incremented in get_agent_ip function
    }

    Ok(())
}
