//! One validation pass over a loaded `Config` (code review GEN-11).
//!
//! Runs before any generation work. Every message names the agent and the
//! field, so a bad value is found from the message alone. Checks that need
//! the agent's computed default start (an agent with no `start_time` that
//! would start after `stop_time`) live where that default is computed, in
//! `agent/user_agents.rs`.

use std::collections::BTreeMap;

use crate::utils::duration::parse_duration_to_seconds;

use super::agent_config::{OptionValue, IGNORED_AGENT_KEYS};
use super::phases::MIN_PHASE_GAP_SECONDS;
use super::types::{Config, Network};

/// What a regular user (agents/regular_user.py) uses for an amount bound the
/// config leaves out. The miner distributor does not use these keys.
const DEFAULT_MIN_TX_AMOUNT: f64 = 0.1;
const DEFAULT_MAX_TX_AMOUNT: f64 = 1.0;

/// Problems worth telling the user about that are not errors.
pub fn config_warnings(config: &Config) -> Vec<String> {
    const OFFSET: &str = "sim-timestamp-offset";
    let has = |options: &Option<BTreeMap<String, OptionValue>>| {
        options.as_ref().is_some_and(|o| o.contains_key(OFFSET))
    };
    let shifted = has(&config.general.daemon_defaults)
        || config.agents.agents.values().any(|a| {
            let phase_args = (a.daemon_phases.iter())
                .flat_map(|phases| phases.values())
                .filter_map(|phase| phase.args.as_ref());
            has(&a.daemon_options)
                || (a.daemon_args.iter().chain(phase_args).flatten())
                    .any(|arg| arg.contains(OFFSET))
        });
    let senders: Vec<&str> = config
        .agents
        .agents
        .iter()
        .filter(|(_, a)| match a.script.as_deref() {
            Some(s) => s == "agents.regular_user" || s == "agents.miner_distributor",
            None => a.has_wallet() && !a.is_miner(),
        })
        .map(|(id, _)| id.as_str())
        .collect();
    let mut warnings = ignored_key_warnings(config);
    if shifted && !senders.is_empty() {
        warnings.push(format!(
            "{OFFSET} shifts block timestamps into the past, and {} agent(s) send transactions \
             (first: {}). After a transfer times out, an agent looks for it in its wallet by \
             time and will not find it once it is mined: the transfer is recorded as not sent, \
             and the miner distributor may pay the same recipients twice. The offset is meant \
             for generating chain snapshots, with miners only.",
            senders.len(),
            senders[0]
        ));
    }
    warnings
}

/// One warning for each key the config sets that never had an effect.
fn ignored_key_warnings(config: &Config) -> Vec<String> {
    let mut warnings = Vec::new();
    if config.general.sets_fresh_blockchain {
        warnings.push(
            "general.fresh_blockchain is ignored: it never did anything. Every run starts from \
             an empty chain unless general.mining.chain_snapshot is set (see \
             docs/CHAIN_SNAPSHOT.md). Delete the key."
                .to_string(),
        );
    }
    if config.general.sets_log_level {
        warnings.push(
            "general.log_level is ignored: it never had an effect. Use general.agent_log_level \
             for the Python agents, general.daemon_defaults.log-level (or an agent's \
             daemon_options) for monerod, general.wallet_defaults.log-level for \
             monero-wallet-rpc, and general.shadow_log_level for Shadow. Delete the key."
                .to_string(),
        );
    }
    for key in IGNORED_AGENT_KEYS {
        let agents = &config.agents.agents;
        let mut ids = (agents.iter()).filter(|(_, a)| a.ignored_keys.contains(&key));
        let Some((first, _)) = ids.next() else {
            continue;
        };
        let count = 1 + ids.count();
        let misplaced = |default: &str| {
            format!(
                "an agent reads it only under `attributes:`, so this value never took effect \
                 (without one there, the default is {default}). Delete the key to keep that, or \
                 move it under `attributes:`, as a quoted string, to use it."
            )
        };
        let why = match key {
            "tx_send_probability" => misplaced("0.75"),
            "md_funding_cycle_interval" => misplaced("300 s"),
            _ => "the miner distributor never used it. Delete the key.".to_string(),
        };
        warnings.push(format!(
            "{key} is ignored on {count} agent(s) (first: {first}): {why}"
        ));
    }
    warnings
}

/// Validate everything about `config` that does not need the topology or the
/// installed binaries. Returns the first problem found.
pub fn validate_config(config: &Config) -> Result<(), String> {
    let general = &config.general;

    let stop = duration("general.stop_time", &general.stop_time)?;

    if !["DEBUG", "INFO", "WARNING", "ERROR"].contains(&general.agent_log_level.as_str()) {
        return Err(format!(
            "general.agent_log_level: must be one of DEBUG, INFO, WARNING, ERROR, got '{}'",
            general.agent_log_level
        ));
    }

    fraction("general.reachable_fraction", general.reachable_fraction)?;
    fraction("general.hidden_fraction", general.hidden_fraction)?;
    for (role, v) in general.reachable_by_role.iter().flatten() {
        fraction(&format!("general.reachable_by_role.{role}"), *v)?;
    }
    for (implementation, v) in &general.node_implementations {
        fraction(
            &format!("general.node_implementations.{implementation}"),
            *v,
        )?;
    }
    if let Some(t) = &general.turnover {
        fraction("general.turnover.fraction", t.fraction)?;
        for (name, value) in [
            ("mean_session", &t.mean_session),
            ("mean_downtime", &t.mean_downtime),
        ] {
            let field = format!("general.turnover.{name}");
            if duration(&field, value)? == 0 {
                return Err(format!("{field}: must be > 0, got '{value}'"));
            }
        }
        for (name, value) in [
            ("min_session", &t.min_session),
            ("max_session", &t.max_session),
            ("min_downtime", &t.min_downtime),
        ] {
            if let Some(value) = value {
                duration(&format!("general.turnover.{name}"), value)?;
            }
        }
    }

    // The switch's type, bandwidth and latency: the generator parses them
    // again when it writes the graph, but a bad value must fail before any
    // wrapper or registry is written.
    if let Some(Network::Switch {
        network_type,
        bandwidth,
        latency,
        ..
    }) = &config.network
    {
        crate::topology::switch::parse_switch_link(
            network_type,
            bandwidth.as_deref(),
            latency.as_deref(),
        )?;
    }

    for (id, agent) in &config.agents.agents {
        host_name(id)?;

        if let Some(start) = &agent.start_time {
            let secs = duration(&format!("agent '{id}': start_time"), start)?;
            if secs >= stop {
                return Err(format!(
                    "agent '{id}': start_time '{start}' is at or after general.stop_time \
                     '{}': the agent would never run",
                    general.stop_time
                ));
            }
        }

        let amount = |name: &str, v: &Option<String>| -> Result<Option<f64>, String> {
            let Some(v) = v else { return Ok(None) };
            match v.trim().parse::<f64>() {
                Ok(x) if x.is_finite() && x > 0.0 => Ok(Some(x)),
                _ => Err(format!(
                    "agent '{id}': {name}: must be a number > 0, got '{v}'"
                )),
            }
        };
        let min_amount = amount("min_transaction_amount", &agent.min_transaction_amount)?;
        let max_amount = amount("max_transaction_amount", &agent.max_transaction_amount)?;
        // An agent runs regular_user unless its script says otherwise.
        let runs_regular_user = agent
            .script
            .as_deref()
            .map_or(true, |s| s == "agents.regular_user");
        match (min_amount, max_amount) {
            (Some(min), Some(max)) if min > max => {
                return Err(format!(
                    "agent '{id}': min_transaction_amount ({min}) is greater than \
                     max_transaction_amount ({max})"
                ));
            }
            // One side alone is compared with the other side's default in
            // regular_user.py (0.1 / 1.0); other scripts ignore the keys.
            (Some(min), None) if runs_regular_user && min > DEFAULT_MAX_TX_AMOUNT => {
                return Err(format!(
                    "agent '{id}': min_transaction_amount {min:?} is greater than the default \
                     max_transaction_amount {DEFAULT_MAX_TX_AMOUNT:?}; set max_transaction_amount too"
                ));
            }
            (None, Some(max)) if runs_regular_user && max < DEFAULT_MIN_TX_AMOUNT => {
                return Err(format!(
                    "agent '{id}': max_transaction_amount {max:?} is less than the default \
                     min_transaction_amount {DEFAULT_MIN_TX_AMOUNT:?}; set min_transaction_amount too"
                ));
            }
            _ => {}
        }

        if let Some(phases) = &agent.daemon_phases {
            let rows: Vec<Row> = phases
                .iter()
                .map(|(n, p)| (*n, p.path.as_str(), p.start.as_deref(), p.stop.as_deref()))
                .collect();
            check_phases("daemon", id, &rows)?;
        }
        if let Some(phases) = &agent.wallet_phases {
            let rows: Vec<Row> = phases
                .iter()
                .map(|(n, p)| (*n, p.path.as_str(), p.start.as_deref(), p.stop.as_deref()))
                .collect();
            check_phases("wallet", id, &rows)?;
        }
    }

    Ok(())
}

fn fraction(field: &str, v: f64) -> Result<(), String> {
    if (0.0..=1.0).contains(&v) {
        Ok(())
    } else {
        Err(format!("{field}: must be in [0.0, 1.0], got {v}"))
    }
}

fn duration(field: &str, value: &str) -> Result<u64, String> {
    parse_duration_to_seconds(value).map_err(|e| format!("{field}: {e}"))
}

/// Shadow host names are DNS labels: lowercase letters, digits and `-`, not
/// starting or ending with `-`, at most 63 characters.
fn host_name(id: &str) -> Result<(), String> {
    let ok_chars = id
        .bytes()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
    if id.is_empty() || id.len() > 63 || !ok_chars || id.starts_with('-') || id.ends_with('-') {
        return Err(format!(
            "agent '{id}': not a valid Shadow host name; use lowercase letters, digits and '-', \
             not starting or ending with '-', at most 63 characters"
        ));
    }
    Ok(())
}

/// (phase number, binary path, start, stop)
type Row<'a> = (u32, &'a str, Option<&'a str>, Option<&'a str>);

/// Checks shared by daemon and wallet phases: numbered 0, 1, 2, ... with no
/// gaps; every phase has a binary and a start; every non-final phase has a
/// stop; durations parse; each phase starts at least `MIN_PHASE_GAP_SECONDS`
/// after the previous one stops.
fn check_phases(kind: &str, id: &str, rows: &[Row]) -> Result<(), String> {
    for (i, (num, ..)) in rows.iter().enumerate() {
        if *num != i as u32 {
            return Err(format!(
                "agent '{id}': {kind} phases must be numbered 0, 1, 2, ... without gaps: \
                 expected {kind}_{i}, found {kind}_{num}"
            ));
        }
    }
    let mut prev_stop: Option<(u32, u64)> = None;
    for (i, (num, path, start, stop)) in rows.iter().enumerate() {
        if path.is_empty() {
            return Err(format!("agent '{id}': {kind}_{num} has no binary path"));
        }
        let Some(start) = start else {
            return Err(format!("agent '{id}': {kind}_{num}_start is missing"));
        };
        let start_s = duration(&format!("agent '{id}': {kind}_{num}_start"), start)?;
        if let Some((prev, prev_stop_s)) = prev_stop {
            if start_s < prev_stop_s + MIN_PHASE_GAP_SECONDS {
                return Err(format!(
                    "agent '{id}': {kind}_{num}_start ({start}) is less than the minimum gap of \
                     {MIN_PHASE_GAP_SECONDS}s after {kind}_{prev}_stop"
                ));
            }
        }
        prev_stop = None;
        match stop {
            Some(stop) => {
                prev_stop = Some((
                    *num,
                    duration(&format!("agent '{id}': {kind}_{num}_stop"), stop)?,
                ));
            }
            None if i + 1 < rows.len() => {
                return Err(format!(
                    "agent '{id}': {kind}_{num}_stop is missing (a phase that is followed by \
                     another phase must have a stop time)"
                ));
            }
            None => {}
        }
    }
    Ok(())
}
