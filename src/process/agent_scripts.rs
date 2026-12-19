//! Agent script process configuration.
//!
//! This file handles generation of Shadow process configurations
//! for Python agent scripts.

use super::python_cmd::{flag, python_exec_line, python_path};
use crate::shadow::ShadowProcess;
use crate::utils::duration::parse_duration_to_seconds;
use crate::utils::script::write_wrapper_script;
use std::collections::BTreeMap;
use std::path::Path;

/// Arguments for `add_user_agent_process`.
pub struct UserAgentProcessArgs<'a> {
    pub processes: &'a mut Vec<ShadowProcess>,
    pub agent_id: &'a str,
    pub agent_ip: &'a str,
    pub daemon_rpc_port: Option<u16>,
    pub wallet_rpc_port: Option<u16>,
    pub p2p_port: Option<u16>,
    pub script: &'a str,
    pub attributes: Option<&'a BTreeMap<String, String>>,
    pub environment: &'a BTreeMap<String, String>,
    pub shared_dir: &'a Path,
    pub current_dir: &'a str,
    pub index: usize,
    pub custom_start_time: Option<&'a str>,
    pub remote_daemon: Option<&'a str>,
    pub daemon_selection_strategy: Option<&'a str>,
    pub scripts_dir: &'a Path,
    pub wallet_rpc_cmd: Option<&'a str>,
    /// When set, Shadow SIGTERMs the agent at this time (issue #4: the
    /// agent's cleanup stores + closes its wallet while wallet-rpc is still
    /// alive) and the process is expected to exit 0 instead of Running.
    pub shutdown_time: Option<String>,
    /// Resolved Python virtualenv dir for this agent (see
    /// `python_cmd::effective_python_venv`); `None` = the repo's default wrapper.
    pub python_venv: Option<&'a str>,
}

/// Add a user agent process to the processes list
///
/// Supports full agents (local daemon + wallet), wallet-only agents (remote daemon),
/// and script-only agents (no daemon or wallet).
pub fn add_user_agent_process(args: UserAgentProcessArgs<'_>) {
    let mut agent_args: Vec<String> = Vec::new();
    agent_args.extend(flag("--id", args.agent_id));
    agent_args.extend(flag("--shared-dir", args.shared_dir.to_string_lossy()));
    agent_args.extend(flag("--rpc-host", args.agent_ip));
    agent_args.extend(flag("--log-level", "DEBUG"));

    // Add local daemon RPC port if available
    if let Some(port) = args.daemon_rpc_port {
        agent_args.extend(flag("--daemon-rpc-port", port));
    }

    // Add wallet RPC port if available
    if let Some(port) = args.wallet_rpc_port {
        agent_args.extend(flag("--wallet-rpc-port", port));
    }

    // Add P2P port if available
    if let Some(port) = args.p2p_port {
        agent_args.extend(flag("--p2p-port", port));
    }

    // Add remote daemon configuration for wallet-only agents
    if let Some(remote_addr) = args.remote_daemon {
        agent_args.extend(flag("--remote-daemon", remote_addr));
    }

    // Add daemon selection strategy if specified
    if let Some(strategy) = args.daemon_selection_strategy {
        agent_args.extend(flag("--daemon-selection-strategy", strategy));
    }

    // Add attributes from config as command-line arguments
    // This ensures attributes are available inside Shadow's isolated filesystem
    if let Some(attrs) = args.attributes {
        for (key, value) in attrs {
            // Map transaction_interval to --tx-frequency for backward compatibility
            if key == "transaction_interval" {
                agent_args.extend(flag("--tx-frequency", value));
            }
            // Pass ALL attributes as --attributes key value triples
            // This bypasses Shadow filesystem isolation issues
            agent_args.extend(["--attributes".to_string(), key.clone(), value.clone()]);
        }
    }

    let python_cmd = python_exec_line(args.python_venv, args.script, &agent_args);

    // Resolve HOME for fully-qualified paths (no shell expansion needed)
    let home_dir = args
        .environment
        .get("HOME")
        .cloned()
        .unwrap_or_else(|| std::env::var("HOME").unwrap_or_else(|_| "/root".to_string()));

    // Create wrapper script with fully-resolved paths.
    // No shell variable expansion needed - all paths are absolute.
    // Python agents handle their own RPC readiness retries via
    // wait_until_ready() with exponential backoff in base_agent.py.
    let wallet_export = match args.wallet_rpc_cmd {
        // Outer double-quotes make the assignment a single word; the inner
        // plain or single-quoted words produced by shell_quote_args are then
        // literal (no glob/word-split). Safe because our args never
        // contain $, ", \, or backtick.
        Some(cmd) => format!("export WALLET_RPC_CMD=\"{}\"\n", cmd),
        None => String::new(),
    };

    // Include venv site-packages in PYTHONPATH so pip-installed deps (e.g. requests) are found
    // (python_path drops them when the agent has its own python_venv)
    let venv_sp = args
        .environment
        .get("VENV_SITE_PACKAGES")
        .cloned()
        .unwrap_or_default();

    let wrapper_content = format!(
        r#"#!/bin/bash
cd {}
export PYTHONPATH={}
export PATH="$PATH:{}/.monerosim/bin"
{}
{} 2>&1
"#,
        args.current_dir,
        python_path(args.current_dir, &venv_sp, args.python_venv),
        home_dir,
        wallet_export,
        python_cmd
    );

    // Determine start time
    let start_time = if let Some(custom_time) = args.custom_start_time {
        if parse_duration_to_seconds(custom_time).is_ok() {
            custom_time.to_string()
        } else {
            format!("{}s", 65 + args.index * 2)
        }
    } else {
        format!("{}s", 65 + args.index * 2)
    };

    // With a scheduled shutdown the agent handles SIGTERM (base_agent.py),
    // runs cleanup, and exits 0; without one it runs to simulation end.
    let expected_final_state = if args.shutdown_time.is_some() {
        Some(crate::shadow::ExpectedFinalState::Exited(0))
    } else {
        Some(crate::shadow::ExpectedFinalState::Running)
    };
    match write_wrapper_script(
        args.scripts_dir,
        &format!("agent_{}_wrapper.sh", args.agent_id),
        &wrapper_content,
        args.environment,
        start_time,
        args.shutdown_time.clone(),
        expected_final_state,
    ) {
        Ok(process) => args.processes.push(process),
        Err(e) => log::error!(
            "Failed to write wrapper script for agent {}: {}",
            args.agent_id,
            e
        ),
    }
}

/// Arguments for `create_mining_agent_process`.
pub struct MiningAgentProcessArgs<'a> {
    pub agent_id: &'a str,
    pub ip_addr: &'a str,
    pub daemon_rpc_port: u16,
    pub wallet_rpc_port: Option<u16>,
    pub mining_script: &'a str,
    pub attributes: Option<&'a BTreeMap<String, String>>,
    pub environment: &'a BTreeMap<String, String>,
    pub shared_dir: &'a Path,
    pub current_dir: &'a str,
    pub index: usize,
    pub custom_start_time: Option<&'a str>,
    pub scripts_dir: &'a Path,
    pub wallet_rpc_cmd: Option<&'a str>,
    /// See `UserAgentProcessArgs::shutdown_time`.
    pub shutdown_time: Option<String>,
    /// See `UserAgentProcessArgs::python_venv`.
    pub python_venv: Option<&'a str>,
}

/// Create mining agent processes
///
/// This function generates Shadow process configurations for autonomous mining agents.
/// Mining agents use the `autonomous_miner.py` script and require specific arguments
/// for RPC connections and agent attributes.
pub fn create_mining_agent_process(args: MiningAgentProcessArgs<'_>) -> Vec<ShadowProcess> {
    // Build Python command with all required arguments
    let mut script_args: Vec<String> = Vec::new();
    script_args.extend(flag("--id", args.agent_id));
    script_args.extend(flag("--rpc-host", args.ip_addr));
    script_args.extend(flag("--daemon-rpc-port", args.daemon_rpc_port));
    script_args.extend(flag("--shared-dir", args.shared_dir.to_string_lossy()));
    script_args.extend(flag("--log-level", "DEBUG"));

    // Add wallet RPC port if provided
    if let Some(wallet_port) = args.wallet_rpc_port {
        script_args.extend(flag("--wallet-rpc-port", wallet_port));
    }

    // Add attributes as key-value pairs
    if let Some(attrs) = args.attributes {
        for (key, value) in attrs {
            script_args.extend(["--attributes".to_string(), key.clone(), value.clone()]);
        }
    }

    let python_cmd = python_exec_line(args.python_venv, args.mining_script, &script_args);

    // Resolve HOME for fully-qualified paths (no shell expansion needed)
    let home_dir = args
        .environment
        .get("HOME")
        .cloned()
        .unwrap_or_else(|| std::env::var("HOME").unwrap_or_else(|_| "/root".to_string()));

    // Create wrapper script with fully-resolved paths.
    let wallet_export = match args.wallet_rpc_cmd {
        // Outer double-quotes make the assignment a single word; the inner
        // plain or single-quoted words produced by shell_quote_args are then
        // literal (no glob/word-split). Safe because our args never
        // contain $, ", \, or backtick.
        Some(cmd) => format!("export WALLET_RPC_CMD=\"{}\"\n", cmd),
        None => String::new(),
    };

    // Include venv site-packages in PYTHONPATH so pip-installed deps (e.g. requests) are found
    // (python_path drops them when the agent has its own python_venv)
    let venv_sp = args
        .environment
        .get("VENV_SITE_PACKAGES")
        .cloned()
        .unwrap_or_default();

    let wrapper_content = format!(
        r#"#!/bin/bash
cd {}
export PYTHONPATH={}
export PATH="$PATH:{}/.monerosim/bin"
{}
{} 2>&1
"#,
        args.current_dir,
        python_path(args.current_dir, &venv_sp, args.python_venv),
        home_dir,
        wallet_export,
        python_cmd
    );

    // Determine start time
    let start_time = if let Some(custom_time) = args.custom_start_time {
        if parse_duration_to_seconds(custom_time).is_ok() {
            custom_time.to_string()
        } else {
            format!("{}s", 65 + args.index * 2)
        }
    } else {
        format!("{}s", 65 + args.index * 2)
    };

    let expected_final_state = if args.shutdown_time.is_some() {
        Some(crate::shadow::ExpectedFinalState::Exited(0))
    } else {
        Some(crate::shadow::ExpectedFinalState::Running)
    };
    match write_wrapper_script(
        args.scripts_dir,
        &format!("mining_agent_{}_wrapper.sh", args.agent_id),
        &wrapper_content,
        args.environment,
        start_time,
        args.shutdown_time.clone(),
        expected_final_state,
    ) {
        Ok(process) => vec![process],
        Err(e) => {
            log::error!(
                "Failed to write wrapper script for mining agent {}: {}",
                args.agent_id,
                e
            );
            Vec::new()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Command;

    /// The generated `exec python3 ...` line, run through bash with `exec
    /// python3` swapped for a function that prints its argv NUL-separated:
    /// what bash makes of the wrapper text is what the agent would receive.
    fn argv_of_exec_line(wrapper: &str) -> Vec<String> {
        let line = wrapper
            .lines()
            .find(|l| l.starts_with("exec "))
            .expect("wrapper has an exec line");
        let script = format!(
            "f() {{ printf '%s\\0' \"$@\"; }}\n{}",
            line.replacen("exec ", "f ", 1)
        );
        let out = Command::new("bash").arg("-c").arg(script).output().unwrap();
        assert!(out.status.success());
        // printf ends every word with NUL, so the split leaves one empty tail.
        let mut words: Vec<String> = out
            .stdout
            .split(|b| *b == 0)
            .map(|w| String::from_utf8(w.to_vec()).unwrap())
            .collect();
        words.pop();
        words
    }

    /// GEN-12: an attribute value with a space and a `;` is one argv word and
    /// the text after the `;` is not run as a command.
    #[test]
    fn attribute_with_shell_metacharacters_is_one_argv_word() {
        let tmp = tempfile::tempdir().unwrap();
        let scripts = tmp.path().join("scripts");
        std::fs::create_dir_all(&scripts).unwrap();
        let marker = tmp.path().join("pwned");
        let label = format!("group A; touch {}", marker.display());

        let mut attrs = BTreeMap::new();
        attrs.insert("label".to_string(), label.clone());
        attrs.insert("targets".to_string(), "a b".to_string());
        attrs.insert("empty".to_string(), String::new());
        let env = BTreeMap::new();
        let mut processes = Vec::new();
        add_user_agent_process(UserAgentProcessArgs {
            processes: &mut processes,
            agent_id: "user-001",
            agent_ip: "10.0.0.1",
            daemon_rpc_port: None,
            wallet_rpc_port: None,
            p2p_port: None,
            script: "agents.regular_user",
            attributes: Some(&attrs),
            environment: &env,
            shared_dir: Path::new("/tmp/shared"),
            current_dir: "/repo",
            index: 0,
            custom_start_time: None,
            remote_daemon: None,
            daemon_selection_strategy: None,
            scripts_dir: &scripts,
            wallet_rpc_cmd: None,
            shutdown_time: None,
            python_venv: None,
        });
        let wrapper = std::fs::read_to_string(scripts.join("agent_user-001_wrapper.sh")).unwrap();
        let argv = argv_of_exec_line(&wrapper);

        let pairs: Vec<&[String]> = argv.windows(3).filter(|w| w[0] == "--attributes").collect();
        assert!(pairs.iter().any(|w| w[1] == "label" && w[2] == label));
        assert!(pairs.iter().any(|w| w[1] == "targets" && w[2] == "a b"));
        assert!(pairs.iter().any(|w| w[1] == "empty" && w[2].is_empty()));
        assert!(!marker.exists(), "the text after ';' ran as a command");
        // Plain words are not quoted: the common wrapper keeps its old text.
        assert!(wrapper.contains("exec python3 -m agents.regular_user --id user-001 --shared-dir /tmp/shared --rpc-host 10.0.0.1 --log-level DEBUG "));
    }
}
