//! GEN-11: one validation pass after load (code review 2026-12-18).

use monerosim::{config_loader, orchestrator};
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

/// Generate shadow_agents.yaml from `yaml`; returns (result, output text).
fn generate(yaml: &str) -> (Result<(), String>, String) {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let mut config = load(yaml).expect("config loads");
    let shared = tmp.path().join("shared");
    std::fs::create_dir_all(&shared).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();
    config.general.shared_dir = shared.to_string_lossy().to_string();
    config.general.daemon_data_dir = tmp.path().join("dd").to_string_lossy().to_string();
    let out = tmp.path().join("shadow_agents.yaml");
    let r =
        orchestrator::generate_agent_shadow_config(&config, &out).map_err(|e| format!("{:#}", e));
    let text = std::fs::read_to_string(&out).unwrap_or_default();
    (r, text)
}

// --------------------------------------------------------------- GEN-11

#[test]
fn wallet_phases_are_validated_like_daemon_phases() {
    // The review's `wphase`: wallet_0, wallet_1, wallet_3, no start/stop.
    let agents = "  user-001:\n    daemon: monerod\n    wallet_0: monero-wallet-rpc\n    \
                  wallet_1: monero-wallet-rpc\n    wallet_3: monero-wallet-rpc\n    start_time: 10m\n";
    let e = load_err(&doc("", agents));
    assert!(e.contains("user-001"), "{e}");
    assert!(e.contains("wallet"), "{e}");
}

#[test]
fn wallet_phase_gap_and_missing_stop_are_errors() {
    let missing_stop = "  user-001:\n    daemon: monerod\n    wallet_0: monero-wallet-rpc\n    wallet_0_start: 10m\n    \
                        wallet_1: monero-wallet-rpc\n    wallet_1_start: 20m\n";
    let e = load_err(&doc("", missing_stop));
    assert!(
        e.contains("user-001") && e.contains("wallet") && e.contains("stop"),
        "{e}"
    );
    let small_gap = "  user-001:\n    daemon: monerod\n    wallet_0: monero-wallet-rpc\n    wallet_0_start: 10m\n    \
                     wallet_0_stop: 20m\n    wallet_1: monero-wallet-rpc\n    wallet_1_start: 1201s\n";
    let e = load_err(&doc("", small_gap));
    assert!(
        e.contains("user-001") && e.contains("wallet") && e.contains("gap"),
        "{e}"
    );
}

#[test]
fn integer_seconds_are_accepted_wherever_a_duration_is() {
    // `daemon_0_stop: 600` used to fail with "Invalid duration format: ''".
    let agents =
        "  relay-001:\n    daemon_0: monerod\n    daemon_0_start: 0\n    daemon_0_stop: 600\n    \
                  daemon_1: monerod\n    daemon_1_start: 700\n";
    let c = load(&doc("", agents)).expect("integer phase times load");
    let p = c.agents.agents["relay-001"].daemon_phases.as_ref().unwrap();
    assert_eq!(p[&0].stop.as_deref(), Some("600s"));
    assert_eq!(p[&1].start.as_deref(), Some("700s"));
    // `start_time: 600` used to fail with a serde type error naming no agent.
    let c = load(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    start_time: 600\n",
    ))
    .expect("int start_time");
    assert_eq!(
        c.agents.agents["relay-001"].start_time.as_deref(),
        Some("600s")
    );
    // and stop_time
    let y = "general:\n  stop_time: 3600\nnetwork:\n  type: 1_gbit_switch\nagents:\n".to_string()
        + RELAY;
    load(&y).expect("integer stop_time");
}

#[test]
fn unparseable_start_time_is_an_error_not_a_fallback() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    start_time: \"2 hours\"\n",
    ));
    assert!(e.contains("relay-001") && e.contains("start_time"), "{e}");
}

#[test]
fn start_time_at_or_after_stop_time_is_an_error() {
    let e = load_err(&doc(
        "",
        "  relay-001:\n    daemon: monerod\n    start_time: 5h\n",
    ));
    assert!(
        e.contains("relay-001") && e.contains("start_time") && e.contains("stop_time"),
        "{e}"
    );
    // script-only agents are covered too
    let e = load_err(&doc(
        "",
        &format!("{RELAY}  mon-001:\n    script: agents.simulation_monitor\n    start_time: 1h\n"),
    ));
    assert!(e.contains("mon-001"), "{e}");
}

#[test]
fn default_start_at_or_after_stop_time_is_an_error() {
    // A relay with no start_time defaults to 7200 s, after a 1 h stop_time.
    let (r, _) = generate(&doc("", "  relay-001:\n    daemon: monerod\n"));
    let e = r.expect_err("the relay would never run");
    assert!(e.contains("relay-001") && e.contains("start_time"), "{e}");
    // The same agent with a longer run is fine.
    let y = "general:\n  stop_time: 3h\nnetwork:\n  type: 1_gbit_switch\nagents:\n  relay-001:\n    daemon: monerod\n";
    generate(y).0.expect("default start 7200 s < 3 h");
    // An explicit start_time suppresses the check.
    generate(&doc("", RELAY)).0.expect("explicit start");
}

#[test]
fn fractions_must_be_in_unit_range() {
    for (g, field) in [
        ("  reachable_fraction: 7.5\n", "reachable_fraction"),
        ("  hidden_fraction: -3\n", "hidden_fraction"),
        ("  reachable_by_role:\n    user: 1.5\n", "reachable_by_role"),
        (
            "  turnover:\n    mean_session: 2h\n    mean_downtime: 30m\n    fraction: 9\n",
            "turnover.fraction",
        ),
        (
            "  node_implementations:\n    cuprated: 2.0\n",
            "node_implementations",
        ),
    ] {
        let e = load_err(&doc(g, RELAY));
        assert!(e.contains(field), "{field}: {e}");
    }
    let e = load_err(&format!(
        "{}  \n",
        "general:\n  stop_time: 1h\nnetwork:\n  path: x.gml\n  distribution:\n    prefix_sharing:\n      fraction: 2\n      per_prefix: 5\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m"
    ));
    assert!(e.contains("prefix_sharing.fraction"), "{e}");
}

#[test]
fn turnover_means_must_be_positive() {
    for field in ["mean_session", "mean_downtime"] {
        let (s, d) = if field == "mean_session" {
            ("0s", "30m")
        } else {
            ("2h", "0")
        };
        let e = load_err(&doc(
            &format!("  turnover:\n    mean_session: {s}\n    mean_downtime: {d}\n"),
            RELAY,
        ));
        assert!(e.contains(field) && e.contains("> 0"), "{field}: {e}");
    }
    let e = load_err(&doc(
        "  turnover:\n    mean_session: soon\n    mean_downtime: 30m\n",
        RELAY,
    ));
    assert!(e.contains("mean_session"), "{e}");
}

#[test]
fn agent_ids_must_be_shadow_host_names() {
    for bad in ["user_001", "bad id/x", "-relay", "relay-", "Relay-1"] {
        let e = load_err(&doc(
            "",
            &format!("  \"{bad}\":\n    daemon: monerod\n    start_time: 10m\n"),
        ));
        assert!(e.contains(bad) && e.contains("host name"), "{bad}: {e}");
    }
    let long = "a".repeat(64);
    let e = load_err(&doc(
        "",
        &format!("  {long}:\n    daemon: monerod\n    start_time: 10m\n"),
    ));
    assert!(e.contains("63"), "{e}");
    let ok = "a".repeat(63);
    load(&doc(
        "",
        &format!("  {ok}:\n    daemon: monerod\n    start_time: 10m\n"),
    ))
    .expect("63 chars ok");
}

#[test]
fn network_enum_errors_name_the_field() {
    let e = load_err("general:\n  stop_time: 1h\nnetwork:\n  type: 1_gbit_switch\n  peer_mode: dynamic\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n");
    assert!(e.contains("network.peer_mode"), "{e}");
    assert!(e.contains("unknown variant `dynamic`"), "{e}");
    assert!(e.contains("`Dynamic`"), "{e}");
    let e = load_err("general:\n  stop_time: 1h\nnetwork:\n  path: x.gml\n  distribution:\n    strategy: weighted\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n");
    assert!(e.contains("strategy"), "{e}");
    assert!(e.contains("unknown variant `weighted`"), "{e}");
}

#[test]
fn network_needs_exactly_one_of_path_or_type() {
    let e = load_err("general:\n  stop_time: 1h\nnetwork:\n  path: x.gml\n  type: 1_gbit_switch\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n");
    assert!(
        e.contains("network") && e.contains("path") && e.contains("type"),
        "{e}"
    );
    let e = load_err("general:\n  stop_time: 1h\nnetwork:\n  peer_mode: Dynamic\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n");
    assert!(
        e.contains("network") && e.contains("path") && e.contains("type"),
        "{e}"
    );
}

#[test]
fn network_unknown_key_is_an_error() {
    let e = load_err("general:\n  stop_time: 1h\nnetwork:\n  type: 1_gbit_switch\n  peermode: Dynamic\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n");
    assert!(e.contains("peermode"), "{e}");
}

#[test]
fn both_network_shapes_still_parse() {
    use monerosim::config::Network;
    let c = load(&doc("", RELAY)).unwrap();
    assert!(matches!(c.network, Some(Network::Switch { .. })));
    let y = "general:\n  stop_time: 1h\nnetwork:\n  path: x.gml\n  peer_mode: Dynamic\n  distribution:\n    strategy: Weighted\n    weights: {europe: 3}\nagents:\n  relay-001:\n    daemon: monerod\n    start_time: 1m\n";
    let c = load(y).unwrap();
    assert!(matches!(c.network, Some(Network::Gml { .. })));
}

// ------------------------------------- F4: processes that start after the stop

#[test]
fn a_process_starting_after_the_stop_fails_generation() {
    // miner-distributor's wait_time (4200 s) is past stop_time (1 h): the
    // agent has no start_time of its own, so only the generated process shows it.
    let agents = format!(
        "{RELAY}  miner-distributor:\n    script: agents.miner_distributor\n    wait_time: 4200\n"
    );
    let (r, _) = generate(&doc("", &agents));
    let e = r.expect_err("the distributor would start after the stop");
    assert!(
        e.contains("miner-distributor") && e.contains("4200") && e.contains("3600"),
        "{e}"
    );
    // With wait_time inside the run it generates.
    let ok = agents.replace("4200", "3000");
    generate(&doc("", &ok)).0.expect("wait_time 3000 s < 1 h");
}

// ------------------------------------------- review P-1: phase args and env

#[test]
fn numbers_and_bools_in_phase_args_and_env_become_strings() {
    // `["--out-peers", 8]` used to emit a bare `--out-peers`, and
    // `{FOO: 1}` lost FOO, without a word.
    let agents = "  relay-001:\n    daemon_0: monerod\n    daemon_0_start: 0s\n    \
                  daemon_0_args: [\"--out-peers\", 8, \"--limit-rate-up=100\", true, 1.5]\n    \
                  daemon_0_env: {FOO: 1, BAR: baz, FLAG: true}\n    \
                  wallet_0: monero-wallet-rpc\n    wallet_0_start: 0s\n    wallet_0_args: [\"--x\", 3]\n";
    let c = load(&doc("", agents)).expect("scalar args load");
    let a = &c.agents.agents["relay-001"];
    let d = &a.daemon_phases.as_ref().unwrap()[&0];
    assert_eq!(
        d.args.as_deref(),
        Some(&["--out-peers", "8", "--limit-rate-up=100", "true", "1.5"].map(String::from)[..])
    );
    let env = d.env.as_ref().unwrap();
    assert_eq!(env["FOO"], "1");
    assert_eq!(env["BAR"], "baz");
    assert_eq!(env["FLAG"], "true");
    let w = &a.wallet_phases.as_ref().unwrap()[&0];
    assert_eq!(w.args.as_deref(), Some(&["--x", "3"].map(String::from)[..]));
}

#[test]
fn phase_args_and_env_that_are_not_scalars_are_errors() {
    for (field, bad) in [
        ("daemon_0_args", "[\"--a\", {x: 1}]"),
        ("daemon_0_args", "[\"--a\", [1, 2]]"),
        ("daemon_0_args", "[\"--a\", null]"),
        ("daemon_0_args", "\"--a\""),
        ("daemon_0_env", "{FOO: [1]}"),
        ("daemon_0_env", "{FOO: {a: 1}}"),
        ("daemon_0_env", "\"FOO=1\""),
    ] {
        let agents = format!(
            "  relay-001:\n    daemon_0: monerod\n    daemon_0_start: 0s\n    {field}: {bad}\n"
        );
        let e = load_err(&doc("", &agents));
        assert!(
            e.contains("relay-001") && e.contains(field),
            "{field}: {bad}: {e}"
        );
    }
}

// ------------------------------------- review N-1: switch settings, early

#[test]
fn bad_switch_settings_fail_at_load_before_anything_is_written() {
    for (network, field) in [
        ("{type: 10_gbit_switch}", "network.type"),
        (
            "{type: 1_gbit_switch, bandwidth: fast}",
            "network.bandwidth",
        ),
        ("{type: 1_gbit_switch, latency: 50}", "network.latency"),
    ] {
        let y = format!("general:\n  stop_time: 1h\nnetwork: {network}\nagents:\n{RELAY}");
        let e = load_err(&y);
        assert!(e.contains(field), "{network}: {e}");
    }
    load(&doc("", RELAY)).expect("the default switch loads");
}
