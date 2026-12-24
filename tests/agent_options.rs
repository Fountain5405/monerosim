//! Review batch 5 (AGT-3, AGT-8, AGT-14): what the generator hands the Python
//! agents. A user's amount range, the agent log level, and the two things
//! that are no longer passed (`--tx-frequency`, `WALLET_RPC_CMD`).

use monerosim::{config_loader, orchestrator};
use std::collections::BTreeMap;
use tempfile::TempDir;

fn load(yaml: &str) -> Result<monerosim::config::Config, String> {
    let tmp = TempDir::new().unwrap();
    let path = tmp.path().join("c.yaml");
    std::fs::write(&path, yaml).unwrap();
    config_loader::load_config(&path).map_err(|e| format!("{:#}", e))
}

fn load_err(yaml: &str) -> String {
    match load(yaml) {
        Ok(_) => panic!("expected an error, but the config loaded:\n{yaml}"),
        Err(e) => e,
    }
}

fn doc(extra_general: &str, agents: &str) -> String {
    format!(
        "general:\n  stop_time: 3h\n{extra_general}network:\n  type: 1_gbit_switch\nagents:\n{agents}"
    )
}

/// Every wrapper script the generator writes for `yaml`, by file name.
fn wrappers(yaml: &str) -> BTreeMap<String, String> {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let mut config = load(yaml).expect("config loads");
    let shared = tmp.path().join("shared");
    std::fs::create_dir_all(&shared).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();
    config.general.shared_dir = shared.to_string_lossy().to_string();
    config.general.daemon_data_dir = tmp.path().join("dd").to_string_lossy().to_string();
    let out = tmp.path().join("shadow_agents.yaml");
    orchestrator::generate_agent_shadow_config(&config, &out).expect("generates");
    std::fs::read_dir(tmp.path().join("scripts"))
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().is_some_and(|x| x == "sh"))
        .map(|p| {
            (
                p.file_name().unwrap().to_string_lossy().to_string(),
                std::fs::read_to_string(&p).unwrap(),
            )
        })
        .collect()
}

const RELAY: &str = "  relay-001:\n    daemon: monerod\n    start_time: 10m\n";

/// A user line plus `extra` (4-space-indented agent keys).
fn user(extra: &str) -> String {
    format!(
        "{RELAY}  user-001:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n    \
         script: agents.regular_user\n    start_time: 20m\n{extra}"
    )
}

/// One of every Python agent kind the generator launches.
fn every_agent_kind() -> String {
    format!(
        "{}  miner-001:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n    \
         script: agents.autonomous_miner\n    hashrate: 50\n    start_time: 5m\n  \
         miner-distributor:\n    script: agents.miner_distributor\n    wait_time: 1800\n  \
         simulation-monitor:\n    script: agents.simulation_monitor\n    poll_interval: 300\n    \
         start_time: 1h\n  script-001:\n    script: agents.pure_script\n    start_time: 30m\n",
        user("    transaction_interval: 60\n")
    )
}

// ------------------------------------------------------------- AGT-3

/// The agent-level key stays without effect: only `attributes:` reaches the
/// script, and the generated wrappers are the same as without the dead keys.
#[test]
fn dead_agent_keys_never_reach_a_wrapper() {
    let distributor = |extra: &str| {
        format!("  miner-distributor:\n    script: agents.miner_distributor\n    wait_time: 1800\n{extra}")
    };
    let clean = format!("{}{}", user("    transaction_interval: 60\n"), distributor(""));
    let old = format!(
        "{}{}",
        user("    transaction_interval: 60\n    tx_send_probability: 0.6\n"),
        distributor("    md_funding_cycle_interval: 10m\n    initial_fund_amount: \"1.0\"\n")
    );
    // Paths differ per call (temp dirs), so compare the agent arguments.
    let attributes = |yaml: &str| -> BTreeMap<String, Vec<String>> {
        wrappers(yaml)
            .into_iter()
            .map(|(name, text)| {
                let found = text
                    .split("--attributes ")
                    .skip(1)
                    .map(|a| a.split_whitespace().take(2).collect::<Vec<_>>().join(" "))
                    .collect();
                (name, found)
            })
            .collect()
    };
    let a = attributes(&doc("  log_level: debug\n  fresh_blockchain: true\n", &old));
    assert!(a.values().any(|v| !v.is_empty()), "{a:?}");
    assert_eq!(a, attributes(&doc("", &clean)));
}

#[test]
fn a_users_amount_range_reaches_the_agent() {
    let w = wrappers(&doc(
        "",
        &user("    min_transaction_amount: \"0.2\"\n    max_transaction_amount: \"3.5\"\n"),
    ));
    let line = &w["agent_user-001_wrapper.sh"];
    assert!(
        line.contains("--attributes min_transaction_amount 0.2"),
        "{line}"
    );
    assert!(
        line.contains("--attributes max_transaction_amount 3.5"),
        "{line}"
    );
}

#[test]
fn a_user_without_a_range_gets_no_amount_attributes() {
    let w = wrappers(&doc("", &user("")));
    assert!(!w["agent_user-001_wrapper.sh"].contains("_transaction_amount"));
}

#[test]
fn a_bad_amount_range_is_an_error_naming_the_agent() {
    for (extra, what) in [
        (
            "    min_transaction_amount: \"2.0\"\n    max_transaction_amount: \"1.0\"\n",
            "greater than",
        ),
        ("    min_transaction_amount: \"0\"\n", "> 0"),
        ("    max_transaction_amount: \"-1\"\n", "> 0"),
        ("    max_transaction_amount: \"lots\"\n", "> 0"),
    ] {
        let e = load_err(&doc("", &user(extra)));
        assert!(e.contains("user-001"), "{e}");
        assert!(e.contains(what), "{e}");
    }
}

#[test]
fn one_sided_amount_is_checked_against_the_default_of_the_other_side() {
    // The agents default to 0.1 .. 1.0.
    for extra in [
        "    min_transaction_amount: \"0.5\"\n",
        "    min_transaction_amount: \"1.0\"\n",
        "    max_transaction_amount: \"0.1\"\n",
        "    max_transaction_amount: \"5.0\"\n",
    ] {
        load(&doc("", &user(extra))).unwrap_or_else(|e| panic!("{extra}: {e}"));
    }
    let e = load_err(&doc("", &user("    min_transaction_amount: \"2.0\"\n")));
    assert!(e.contains("user-001"), "{e}");
    assert!(e.contains("min_transaction_amount 2.0"), "{e}");
    assert!(e.contains("default max_transaction_amount 1.0"), "{e}");
    assert!(e.contains("set max_transaction_amount too"), "{e}");
    let e = load_err(&doc("", &user("    max_transaction_amount: \"0.05\"\n")));
    assert!(e.contains("user-001"), "{e}");
    assert!(e.contains("max_transaction_amount 0.05"), "{e}");
    assert!(e.contains("default min_transaction_amount 0.1"), "{e}");
    assert!(e.contains("set min_transaction_amount too"), "{e}");
}

#[test]
fn a_distributor_with_only_one_amount_key_loads_because_its_keys_do_nothing() {
    // The one-sided default comparison belongs to regular users only.
    for extra in [
        "    min_transaction_amount: \"2.0\"\n",
        "    max_transaction_amount: \"0.05\"\n",
    ] {
        let md =
            format!("{RELAY}  miner-distributor:\n    script: agents.miner_distributor\n{extra}");
        load(&doc("", &md)).unwrap_or_else(|e| panic!("{extra}: {e}"));
        // ...but a non-number, or min above max, is still an error for any agent.
        let both = format!(
            "{RELAY}  miner-distributor:\n    script: agents.miner_distributor\n    \
             min_transaction_amount: \"2.0\"\n    max_transaction_amount: \"1.0\"\n"
        );
        assert!(load_err(&doc("", &both)).contains("greater than"));
    }
    let bad = format!(
        "{RELAY}  miner-distributor:\n    script: agents.miner_distributor\n    \
         min_transaction_amount: \"0\"\n"
    );
    assert!(load_err(&doc("", &bad)).contains("> 0"));
}

// ------------------------------------------------------------- AGT-8

#[test]
fn every_python_agent_defaults_to_info() {
    let w = wrappers(&doc("  enable_dns_server: true\n", &every_agent_kind()));
    for name in [
        "agent_user-001_wrapper.sh",
        "mining_agent_miner-001_wrapper.sh",
        "agent_miner-001_wrapper.sh",
        "miner-distributor_wrapper.sh",
        "simulation-monitor_wrapper.sh",
        "script-001_wrapper.sh",
        "dns_server_wrapper.sh",
    ] {
        let t = w.get(name).unwrap_or_else(|| panic!("no {name} in {:?}", w.keys()));
        assert!(t.contains("--log-level INFO"), "{name}: {t}");
    }
    for (name, t) in &w {
        if t.contains("--log-level") {
            assert!(!t.contains("--log-level DEBUG"), "{name}: {t}");
        }
    }
}

#[test]
fn general_agent_log_level_reaches_every_python_agent() {
    let w = wrappers(&doc(
        "  agent_log_level: WARNING\n  enable_dns_server: true\n",
        &every_agent_kind(),
    ));
    let with_flag: Vec<_> = w.iter().filter(|(_, t)| t.contains("--log-level")).collect();
    assert!(with_flag.len() == 7, "{:?}", w.keys());
    for (name, t) in with_flag {
        assert!(t.contains("--log-level WARNING"), "{name}: {t}");
    }
}

#[test]
fn agent_log_level_must_be_a_known_level() {
    let e = load_err(&doc("  agent_log_level: LOUD\n", RELAY));
    assert!(e.contains("agent_log_level") && e.contains("LOUD"), "{e}");
    assert!(e.contains("DEBUG, INFO, WARNING, ERROR"), "{e}");
}

// ------------------------------------------------------------ AGT-14

#[test]
fn users_get_transaction_interval_but_not_tx_frequency() {
    let w = wrappers(&doc("", &user("    transaction_interval: 90\n")));
    let t = &w["agent_user-001_wrapper.sh"];
    assert!(t.contains("--attributes transaction_interval 90"), "{t}");
    assert!(!t.contains("--tx-frequency"), "{t}");
}

#[test]
fn wallet_rpc_cmd_is_not_exported() {
    let w = wrappers(&doc("", &every_agent_kind()));
    assert!(!w.is_empty());
    for (name, t) in &w {
        assert!(!t.contains("WALLET_RPC_CMD"), "{name}: {t}");
    }
}

// ------------------------------------------------------------ B-1 (final review)

#[test]
fn timestamp_offset_with_senders_is_a_warning() {
    use monerosim::config::config_warnings;
    let offset = "  daemon_defaults:\n    sim-timestamp-offset: 2400\n";
    let warned = |general: &str, agents: &str| config_warnings(&load(&doc(general, agents)).unwrap());
    let w = warned(offset, &user(""));
    assert!(w.len() == 1 && w[0].contains("sim-timestamp-offset") && w[0].contains("user-001"), "{w:?}");
    assert!(warned(offset, RELAY).is_empty(), "no agent sends");
    assert!(warned("", &user("")).is_empty(), "no offset");
    let own = user("    daemon_options:\n      sim-timestamp-offset: 2400\n");
    assert_eq!(warned("", &own).len(), 1, "set on one agent");
    let phase = "  user-001:\n    daemon_0: monerod\n    daemon_0_start: 0s\n    \
                 daemon_0_args: [\"--sim-timestamp-offset=2400\"]\n    wallet: monero-wallet-rpc\n    \
                 script: agents.regular_user\n    start_time: 20m\n";
    assert_eq!(warned("", phase).len(), 1, "set on one daemon phase");
}
