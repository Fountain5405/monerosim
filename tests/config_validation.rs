//! GEN-5 (code review 2026-12-18): unknown config keys are errors, except the
//! few that older configs carry and that never had an effect: those load, are
//! ignored, and give a warning.

use monerosim::config_loader;
use tempfile::TempDir;

/// Full error chain of loading `yaml`, or the loaded config.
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

/// A config that loads and generates, with `extra_general` and `agents`
/// spliced in (indent: general lines by 2, agents by 2).
fn doc(extra_general: &str, agents: &str) -> String {
    format!(
        "general:\n  stop_time: 1h\n{extra_general}network:\n  type: 1_gbit_switch\nagents:\n{agents}"
    )
}

const RELAY: &str = "  relay-001:\n    daemon: monerod\n    start_time: 10m\n";

#[test]
fn the_baseline_doc_loads() {
    let y = doc("", RELAY);
    load(&y).expect("loads");
}

// ---------------------------------------------------------------- GEN-5

#[test]
fn misspelled_top_level_key_is_an_error() {
    let y = format!("{}netwrok:\n  path: nope.gml\n", doc("", RELAY));
    let e = load_err(&y);
    assert!(e.contains("netwrok"), "{e}");
}

#[test]
fn misspelled_general_and_nested_keys_are_errors() {
    let e = load_err(&doc("  simulaton_seed: 7\n", RELAY));
    assert!(e.contains("simulaton_seed"), "{e}");
    let e = load_err(&doc("  mining:\n    mod: native\n", RELAY));
    assert!(e.contains("mod"), "{e}");
    let e = load_err(&doc(
        "  turnover:\n    mean_session: 2h\n    mean_downtime: 30m\n    fractoin: 0.5\n",
        RELAY,
    ));
    assert!(e.contains("fractoin"), "{e}");
    let e = load_err(&format!(
        "{}performance:\n  model_unblocked_syscal_latency: false\n",
        doc("", RELAY)
    ));
    assert!(e.contains("model_unblocked_syscal_latency"), "{e}");
    let e = load_err(&doc(
        "  emission:\n    mode: tail\n    from_hieght: 5\n",
        RELAY,
    ));
    assert!(e.contains("from_hieght"), "{e}");
}

#[test]
fn misspelled_agent_key_names_the_agent_and_the_key() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    start_tme: 10m\n",
    ));
    assert!(e.contains("relay-001"), "{e}");
    assert!(e.contains("start_tme"), "{e}");
}

#[test]
fn misspelled_peers_key_is_an_error() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    peers:\n      exclusiv: [a]\n",
    ));
    assert!(e.contains("exclusiv"), "{e}");
}

#[test]
fn phase_keys_and_free_form_maps_stay_accepted() {
    let agents = "  relay-001:\n    daemon_0: monerod\n    daemon_0_start: 0s\n    daemon_0_stop: 20m\n    \
                  daemon_0_args: [--foo]\n    daemon_0_env: {A: b}\n    daemon_1: monerod\n    daemon_1_start: 21m\n    \
                  attributes: {anything_goes: x}\n    daemon_options: {whatever-flag: 1}\n";
    load(&doc("  daemon_defaults:\n    some-flag: true\n", agents)).expect("loads");
}

#[test]
fn a_type_key_is_an_unknown_key() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    type: relay\n    daemon: monerod\n",
    ));
    assert!(e.contains("type"), "{e}");
}

#[test]
fn bogus_phase_key_is_an_error() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    daemon_0_stoop: 5m\n",
    ));
    assert!(e.contains("daemon_0_stoop"), "{e}");
}

/// The warnings the generator prints for `yaml`, which must load.
fn warnings(yaml: &str) -> Vec<String> {
    monerosim::config::config_warnings(&load(yaml).expect("loads"))
}

#[test]
fn dead_general_keys_are_ignored_with_a_warning() {
    assert!(warnings(&doc("", RELAY)).is_empty());

    let w = warnings(&doc("  fresh_blockchain: true\n", RELAY));
    assert_eq!(w.len(), 1, "{w:?}");
    for part in ["general.fresh_blockchain", "ignored", "empty chain", "mining.chain_snapshot", "Delete the key"] {
        assert!(w[0].contains(part), "{part}: {w:?}");
    }

    let w = warnings(&doc("  log_level: debug\n", RELAY));
    assert_eq!(w.len(), 1, "{w:?}");
    for part in [
        "general.log_level", "ignored", "general.agent_log_level", "daemon_defaults.log-level",
        "wallet_defaults.log-level", "general.shadow_log_level", "Delete the key",
    ] {
        assert!(w[0].contains(part), "{part}: {w:?}");
    }

    // Whatever the value is, even none at all.
    for value in ["", " [a, b]", " {a: 1}"] {
        let y = doc(&format!("  log_level:{value}\n  fresh_blockchain:{value}\n"), RELAY);
        assert_eq!(warnings(&y).len(), 2, "value `{value}`");
    }
}

#[test]
fn dead_agent_keys_are_ignored_with_one_warning_per_key() {
    let user = |id: &str| {
        format!(
            "  {id}:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n    \
             script: agents.regular_user\n    start_time: 20m\n    tx_send_probability: 0.6\n"
        )
    };
    let agents = format!(
        "{RELAY}{}{}  miner-distributor:\n    script: agents.miner_distributor\n    \
         md_funding_cycle_interval: 10m\n    initial_fund_amount: \"1.0\"\n",
        user("user-001"),
        user("user-002")
    );
    let w = warnings(&doc("", &agents));
    assert_eq!(w.len(), 3, "{w:?}");
    let about = |key: &str| {
        let hits: Vec<_> = w.iter().filter(|m| m.starts_with(key)).collect();
        assert_eq!(hits.len(), 1, "{key}: {w:?}");
        hits[0].clone()
    };
    let m = about("tx_send_probability");
    assert!(m.contains("2 agent(s)") && m.contains("user-001"), "{m}");
    assert!(m.contains("0.75") && m.contains("attributes"), "{m}");
    let m = about("md_funding_cycle_interval");
    assert!(m.contains("1 agent(s)") && m.contains("miner-distributor"), "{m}");
    assert!(m.contains("300") && m.contains("attributes"), "{m}");
    let m = about("initial_fund_amount");
    assert!(m.contains("miner-distributor") && m.contains("Delete the key"), "{m}");
}

#[test]
fn a_dead_key_does_not_hide_a_typo_next_to_it() {
    let e = load_err(&doc("  log_level: info\n  simulaton_seed: 7\n", RELAY));
    assert!(e.contains("simulaton_seed") && e.contains("line"), "{e}");
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    tx_send_probability: 0.6\n    start_tme: 10m\n",
    ));
    assert!(e.contains("relay-001") && e.contains("start_tme"), "{e}");
    // The dead keys are known only where old configs have them.
    for y in [
        doc("  tx_send_probability: 0.6\n", RELAY),
        doc("", "  relay-001:\n    daemon: monerod\n    log_level: info\n"),
    ] {
        load_err(&y);
    }
}

#[test]
fn a_correctly_placed_attribute_gives_no_warning() {
    let agents = "  user-001:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n    \
                  script: agents.regular_user\n    start_time: 20m\n    \
                  attributes: {tx_send_probability: \"0.6\"}\n";
    assert!(warnings(&doc("", agents)).is_empty());
}
