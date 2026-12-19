//! GEN-13: the `native_preemption` auto rule lives in the generator.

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

fn many_relays(n: usize) -> String {
    let mut s = String::new();
    for i in 0..n {
        s.push_str(&format!(
            "  relay-{i:03}:\n    daemon: monerod\n    start_time: 10m\n"
        ));
    }
    s
}

#[test]
fn native_preemption_turns_on_at_100_daemons_when_unset() {
    // 94 relays + the 6 injected fallback seeds is NOT 100 agents the way the
    // scenario parser counts (it counts before adding the seeds): off.
    let (r, out) = generate(&doc("", &many_relays(94)));
    r.unwrap();
    assert!(
        !out.contains("native_preemption"),
        "94 declared daemons: no auto-enable"
    );
    let (r, out) = generate(&doc("", &many_relays(100)));
    r.unwrap();
    assert!(
        out.contains("native_preemption_enabled: true"),
        "100 daemons: auto-enabled"
    );
}

#[test]
fn native_preemption_explicit_value_wins() {
    let (r, out) = generate(&doc("  native_preemption: false\n", &many_relays(100)));
    r.unwrap();
    assert!(
        out.contains("native_preemption_enabled: false"),
        "explicit false is kept"
    );
}

#[test]
fn native_preemption_counts_daemons_like_the_scenario_parser() {
    // The parser counts agents with `daemon`, `daemon_0` or `daemon_1`;
    // script-only and wallet-only-with-no-daemon agents do not count.
    let mut agents = many_relays(99);
    agents.push_str("  mon-001:\n    script: agents.simulation_monitor\n    start_time: 10m\n");
    let (r, out) = generate(&doc("", &agents));
    r.unwrap();
    assert!(
        !out.contains("native_preemption"),
        "99 daemons + a script-only agent"
    );
    agents.push_str("  relay-p:\n    daemon_0: monerod\n    daemon_0_start: 10m\n");
    let (r, out) = generate(&doc("", &agents));
    r.unwrap();
    assert!(
        out.contains("native_preemption_enabled: true"),
        "daemon_0 counts"
    );
}
