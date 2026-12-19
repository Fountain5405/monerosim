//! GEN-5 (code review 2026-12-18): unknown config keys are errors, and the
//! removed `general.fresh_blockchain` key gets a specific message.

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

#[test]
fn fresh_blockchain_gets_a_specific_removal_error() {
    let e = load_err(&doc("  fresh_blockchain: true\n", RELAY));
    assert!(e.contains("fresh_blockchain"), "{e}");
    assert!(e.contains("removed"), "{e}");
    assert!(e.contains("empty chain"), "{e}");
    assert!(e.contains("mining.chain_snapshot"), "{e}");
    assert!(e.contains("Delete the key"), "{e}");
}
