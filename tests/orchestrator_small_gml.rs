// tests/orchestrator_small_gml.rs
//
// GEN-10: a GML with fewer than 6 nodes (and a few other small sizes) used to
// place agents on node ids the topology does not have.
use monerosim::{config_loader, orchestrator};
use tempfile::TempDir;

fn tiny_gml(nodes: usize) -> String {
    let mut s = String::from("graph [\n  directed 1\n");
    for i in 0..nodes {
        s.push_str(&format!(
            "  node [\n    id {i}\n    AS \"{i}\"\n    bandwidth \"100Mbit\"\n  ]\n"
        ));
    }
    for i in 0..nodes {
        let j = (i + 1) % nodes;
        s.push_str(&format!(
            "  edge [\n    source {i}\n    target {j}\n    latency \"20ms\"\n    bandwidth \"500Mbit\"\n  ]\n"
        ));
    }
    s.push_str("]\n");
    s
}

/// `network_node_id` of every generated host.
fn node_ids(nodes: usize, strategy: &str) -> Result<Vec<u64>, String> {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let gml = tmp.path().join("tiny.gml");
    std::fs::write(&gml, tiny_gml(nodes)).unwrap();
    let mut yaml = format!(
        "general:\n  stop_time: 10m\n  simulation_seed: 7\nnetwork:\n  path: {}\n  peer_mode: Dynamic\n  distribution:\n    strategy: {strategy}\nagents:\n  miner-001:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n    script: agents.autonomous_miner\n    start_time: 0s\n    hashrate: 100\n",
        gml.display()
    );
    for i in 1..=6 {
        yaml.push_str(&format!(
            "  relay-{i:03}:\n    daemon: monerod\n    start_time: 10s\n"
        ));
    }
    let config_path = tmp.path().join("config.yaml");
    std::fs::write(&config_path, yaml).unwrap();
    let output_yaml = tmp.path().join("shadow_agents.yaml");
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();

    let mut config = config_loader::load_config(&config_path).map_err(|e| format!("{e:?}"))?;
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    orchestrator::generate_agent_shadow_config(&config, &output_yaml)
        .map_err(|e| format!("{e:?}"))?;
    let doc: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    Ok(doc["hosts"]
        .as_mapping()
        .unwrap()
        .values()
        .map(|h| h["network_node_id"].as_u64().unwrap())
        .collect())
}

#[test]
fn three_node_gml_generates_only_existing_node_ids() {
    for strategy in ["Global", "Weighted", "Sequential"] {
        let ids = node_ids(3, strategy).expect("generates");
        assert!(ids.len() >= 7, "{strategy}: hosts {ids:?}");
        assert!(
            ids.iter().all(|&n| n < 3),
            "{strategy}: node id past the 3 existing nodes: {ids:?}"
        );
    }
}
