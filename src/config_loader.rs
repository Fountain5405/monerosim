use crate::config::{validate_config, Config};
use crate::utils::validation::{
    validate_agent_daemon_config, validate_chain_snapshot_config, validate_mining_config,
};
use color_eyre::eyre::{eyre, WrapErr};
use color_eyre::Result;
use log::info;
use std::path::Path;

/// Load and parse configuration from a YAML file
pub fn load_config(config_path: &Path) -> Result<Config> {
    info!("Loading configuration from: {:?}", config_path);

    let text = std::fs::read_to_string(config_path)
        .wrap_err_with(|| format!("Failed to open config file: {}", config_path.display()))?;

    // A removed key gets its own message; unknown keys are otherwise rejected
    // by the config structs (`deny_unknown_fields`) with a generic one.
    reject_removed_keys(&text)
        .wrap_err_with(|| format!("Invalid configuration in {}", config_path.display()))?;

    // Parse the YAML content
    let config: Config = serde_yaml::from_str(&text)
        .wrap_err_with(|| format!("Failed to parse YAML config: {}", config_path.display()))?;

    // Log that we're using agent mode
    info!("Detected agent-based configuration");

    // Validate the configuration structure
    config
        .validate()
        .wrap_err_with(|| format!("Invalid configuration in {}", config_path.display()))?;

    // Value checks that need only the config itself: durations, fractions,
    // agent ids, daemon and wallet phases (see config/validate.rs).
    validate_config(&config)
        .map_err(|e| eyre!("Invalid configuration in {}: {}", config_path.display(), e))?;

    // Validate agent configurations
    validate_agent_daemon_config(&config.agents.agents)
        .map_err(|e| eyre!("Agent configuration error: {}", e))?;

    validate_mining_config(&config.agents.agents, config.general.mining.mode)
        .map_err(|e| eyre!("Mining configuration error: {}", e))?;

    validate_chain_snapshot_config(
        config.general.mining.mode,
        &config.general.mining.chain_snapshot,
    )
    .map_err(|e| eyre!("Mining configuration error: {}", e))?;

    info!("Configuration validated successfully");

    Ok(config)
}

/// Keys that used to be accepted and have been removed. Each gets an error
/// that says what to do, not just "unknown field".
fn reject_removed_keys(text: &str) -> Result<()> {
    let doc: serde_yaml::Value = match serde_yaml::from_str(text) {
        Ok(v) => v,
        // Not parseable as YAML at all: the real parse reports it.
        Err(_) => return Ok(()),
    };
    if doc
        .get("general")
        .and_then(|g| g.get("fresh_blockchain"))
        .is_some()
    {
        return Err(eyre!(
            "general.fresh_blockchain was removed: it never did anything. Every run starts from \
             an empty chain unless general.mining.chain_snapshot is set (see docs/CHAIN_SNAPSHOT.md). \
             Delete the key."
        ));
    }
    if doc
        .get("general")
        .and_then(|g| g.get("log_level"))
        .is_some()
    {
        return Err(eyre!(
            "general.log_level was removed: it never had an effect. Use general.agent_log_level \
             for the Python agents, general.daemon_defaults.log-level (or an agent's \
             daemon_options) for monerod, general.wallet_defaults.log-level for \
             monero-wallet-rpc, and general.shadow_log_level for Shadow. Delete the key."
        ));
    }
    if let Some(agents) = doc.get("agents").and_then(|a| a.as_mapping()) {
        for (id, agent) in agents {
            if agent.get("initial_fund_amount").is_some() {
                return Err(eyre!(
                    "agent '{}': initial_fund_amount was removed: the miner distributor never \
                     used it. Delete the key.",
                    id.as_str().unwrap_or("?")
                ));
            }
        }
    }
    Ok(())
}
