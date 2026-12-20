// tests/orchestrator_online_windows.rs
//
// AGT-16: each agent that runs a daemon carries `daemon_online_windows` in
// agent_registry.json, equal to the start/shutdown times of the daemon
// processes the generator emitted for its host. The simulation monitor uses
// them to tell nodes that are offline by design from nodes that stopped
// answering.
use monerosim::config::DaemonStdout;
use monerosim::{config_loader, orchestrator};
use serde_json::{json, Value};
use std::path::Path;
use tempfile::TempDir;

/// Generate `tests/fixtures/<fixture>.yaml`; returns the registry's agents and
/// the emitted `(start, shutdown)` strings of each host's daemon processes.
fn generate(fixture: &str) -> (Vec<Value>, Vec<(String, Vec<(String, Option<String>)>)>) {
    let tmp = TempDir::new().unwrap();
    let output_yaml = tmp.path().join("shadow_agents.yaml");
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();

    let mut config = config_loader::load_config(Path::new(&format!("tests/fixtures/{fixture}.yaml")))
        .expect("fixture loads");
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    // Keep: the daemon is the process whose path is the binary itself.
    config.general.daemon_stdout = DaemonStdout::Keep;
    orchestrator::generate_agent_shadow_config(&config, &output_yaml).expect("generates");

    let doc: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    let mut emitted = Vec::new();
    for (name, host) in doc["hosts"].as_mapping().unwrap() {
        let daemons: Vec<(String, Option<String>)> = host["processes"]
            .as_sequence()
            .unwrap()
            .iter()
            .filter(|p| p["path"].as_str().unwrap().ends_with("/monerod"))
            .map(|p| {
                (
                    p["start_time"].as_str().unwrap().to_string(),
                    p["shutdown_time"].as_str().map(str::to_string),
                )
            })
            .collect();
        emitted.push((name.as_str().unwrap().to_string(), daemons));
    }
    let registry: Value =
        serde_json::from_str(&std::fs::read_to_string(shared_dir.join("agent_registry.json")).unwrap())
            .unwrap();
    (registry["agents"].as_array().unwrap().clone(), emitted)
}

fn secs(t: &str) -> u64 {
    monerosim::utils::duration::parse_duration_to_seconds(t).unwrap()
}

fn windows_of<'a>(agents: &'a [Value], id: &str) -> Option<&'a Value> {
    agents
        .iter()
        .find(|a| a["id"] == id)
        .unwrap_or_else(|| panic!("{id} in registry"))
        .get("daemon_online_windows")
}

#[test]
fn phases_windows_equal_the_emitted_daemon_processes() {
    let (agents, emitted) = generate("daemon_phases");
    // relay-001: 5m-2h, 125m-4h, 245m-end.
    assert_eq!(
        windows_of(&agents, "relay-001").unwrap(),
        &json!([[300, 7200], [7500, 14400], [14700, null]])
    );
    let procs = &emitted.iter().find(|(n, _)| n == "relay-001").unwrap().1;
    assert_eq!(procs.len(), 3);
    let from_procs: Vec<Value> = procs
        .iter()
        .map(|(s, e)| json!([secs(s), e.as_deref().map(secs)]))
        .collect();
    assert_eq!(windows_of(&agents, "relay-001").unwrap(), &Value::Array(from_procs));
    // A plain always-on miner: one open window from its start.
    assert_eq!(windows_of(&agents, "miner-001").unwrap(), &json!([[0, null]]));
}

#[test]
fn turnover_windows_equal_the_emitted_daemon_processes() {
    let (agents, emitted) = generate("daemon_turnover");
    let mut cycled = 0;
    for (name, procs) in &emitted {
        if procs.is_empty() {
            continue;
        }
        let from_procs: Vec<Value> = procs
            .iter()
            .map(|(s, e)| json!([secs(s), e.as_deref().map(secs)]))
            .collect();
        assert_eq!(
            windows_of(&agents, name).unwrap(),
            &Value::Array(from_procs),
            "{name}"
        );
        if procs.len() > 1 {
            cycled += 1;
        }
    }
    assert!(cycled > 0, "fixture should put at least one relay through turnover");
    // The miner never turns over.
    assert_eq!(windows_of(&agents, "miner-001").unwrap(), &json!([[0, null]]));
}

#[test]
fn agents_without_a_daemon_get_no_field() {
    let (agents, _) = generate("quickstart");
    let mut checked = 0;
    for a in &agents {
        if a["daemon"] == false {
            assert!(a.get("daemon_online_windows").is_none(), "{}", a["id"]);
            checked += 1;
        } else {
            assert!(a.get("daemon_online_windows").is_some(), "{}", a["id"]);
        }
    }
    assert!(checked > 0, "quickstart has script-only agents");
}
