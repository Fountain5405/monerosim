// tests/orchestrator_switch_ips.rs
//
// GEN-8: on a Switch network every host gets its own /16, whatever its agent
// id is called.
use monerosim::{config_loader, orchestrator};
use std::collections::HashSet;
use tempfile::TempDir;

/// Generate from inline YAML; returns `(host name, ip_addr)` for every host.
fn host_ips(yaml: &str) -> Vec<(String, String)> {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let config_path = tmp.path().join("config.yaml");
    std::fs::write(&config_path, yaml).unwrap();
    let output_yaml = tmp.path().join("shadow_agents.yaml");
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();
    let mut config = config_loader::load_config(&config_path).expect("config loads");
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    orchestrator::generate_agent_shadow_config(&config, &output_yaml).expect("generates");
    let doc: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    doc["hosts"]
        .as_mapping()
        .unwrap()
        .iter()
        .map(|(k, v)| {
            (
                k.as_str().unwrap().to_string(),
                v["ip_addr"].as_str().unwrap().to_string(),
            )
        })
        .collect()
}

fn slash16(ip: &str) -> String {
    ip.split('.').take(2).collect::<Vec<_>>().join(".")
}

const NAMES: &str = "\
general:
  stop_time: 10m
  simulation_seed: 1
  enable_dns_server: true
agents:
  alice:
    daemon: monerod
    start_time: 0s
  bob:
    daemon: monerod
    start_time: 0s
  carol:
    daemon: monerod
    start_time: 1s
  dave:
    daemon: monerod
    start_time: 1s
  node-001:
    daemon: monerod
    start_time: 2s
  node-002:
    daemon: monerod
    start_time: 2s
";

#[test]
fn arbitrary_agent_names_each_get_their_own_slash16_on_a_switch_network() {
    let hosts = host_ips(NAMES);
    for id in ["alice", "bob", "carol", "dave", "node-001", "node-002"] {
        assert!(hosts.iter().any(|(h, _)| h == id), "host {id} generated");
    }
    let ips: HashSet<&str> = hosts.iter().map(|(_, ip)| ip.as_str()).collect();
    assert_eq!(ips.len(), hosts.len(), "duplicate IP: {hosts:?}");
    let nets: HashSet<String> = hosts.iter().map(|(_, ip)| slash16(ip)).collect();
    assert_eq!(nets.len(), hosts.len(), "hosts share a /16: {hosts:?}");
    // The fallback range the old code dropped into.
    assert!(
        hosts.iter().all(|(_, ip)| !ip.starts_with("198.18.")),
        "{hosts:?}"
    );
}

#[test]
fn stock_and_odd_names_do_not_depend_on_their_numbers() {
    // user-1001 and miner-001 used to map to the same agent number.
    let yaml = NAMES
        .replace("alice", "user-1001")
        .replace("bob", "miner-001");
    let hosts = host_ips(&yaml);
    let nets: HashSet<String> = hosts.iter().map(|(_, ip)| slash16(ip)).collect();
    assert_eq!(nets.len(), hosts.len(), "hosts share a /16: {hosts:?}");
}
