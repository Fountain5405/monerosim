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

    // Parse the YAML content. Unknown keys are errors; a few dead keys that
    // older configs carry are accepted and reported by `config_warnings`.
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
