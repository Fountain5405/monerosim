// tests/orchestrator_seeded_pools.rs
//
// The seeded pools (cuprate, turnover, reachability, hidden) hold only agents
// that run a local daemon (review 2026-12-18, GEN-4). An agent listed in
// network.seed_nodes is in none of them. hidden_fraction keeps its meaning
// (a fraction of the pool, independent of reachable_fraction); with
// reachable_by_role the hidden nodes are drawn from the firewalled ones first.
use monerosim::{config_loader, orchestrator};
use std::collections::BTreeSet;
use tempfile::TempDir;

// Public node: the wallet-only users' `address: auto` needs one.
const MINER: &str =
    "{daemon: monerod, wallet: monero-wallet-rpc, script: agents.autonomous_miner, \
                     hashrate: 50, attributes: {is_public_node: 'true'}}";
const RELAY: &str = "{daemon: monerod}";
const USER: &str = "{daemon: monerod, wallet: monero-wallet-rpc, script: agents.regular_user}";
const WALLET_ONLY: &str =
    "{daemon: {address: auto}, wallet: monero-wallet-rpc, script: agents.regular_user}";

/// A config: `general_extra` and `network` are YAML fragments, `agents` are
/// (id, inline YAML) pairs.
fn config_yaml(general_extra: &str, network: &str, agents: &[(&str, &str)]) -> String {
    let mut y = format!(
        "general:\n  stop_time: 3h\n  simulation_seed: 7\n{}network: {}\nagents:\n",
        general_extra, network
    );
    for (id, body) in agents {
        y.push_str(&format!("  {}: {}\n", id, body));
    }
    y
}

struct Generated {
    doc: serde_yaml::Value,
    tmp: TempDir,
}

fn generate(yaml: &str) -> Result<Generated, String> {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let config_path = tmp.path().join("config.yaml");
    std::fs::write(&config_path, yaml).unwrap();
    let out_dir = tmp.path().join("out");
    std::fs::create_dir_all(out_dir.join("scripts")).unwrap();
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    let output_yaml = out_dir.join("shadow_agents.yaml");

    let mut config = config_loader::load_config(&config_path).map_err(|e| format!("{e:#}"))?;
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = tmp.path().join("dd").to_string_lossy().to_string();
    orchestrator::generate_agent_shadow_config(&config, &output_yaml)
        .map_err(|e| format!("{e:#}"))?;
    let doc = serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    Ok(Generated { doc, tmp })
}

impl Generated {
    fn hosts(&self) -> &serde_yaml::Mapping {
        self.doc.get("hosts").and_then(|h| h.as_mapping()).unwrap()
    }

    fn host_ids(&self) -> Vec<String> {
        self.hosts()
            .keys()
            .map(|k| k.as_str().unwrap().to_string())
            .collect()
    }

    /// Every argument of every process on `host`.
    fn args(&self, host: &str) -> Vec<String> {
        let mut out = Vec::new();
        let procs = self.hosts()[host]["processes"].as_sequence().unwrap();
        for p in procs {
            out.push(p["path"].as_str().unwrap_or("").to_string());
            if let Some(args) = p["args"].as_sequence() {
                out.extend(args.iter().map(|a| a.as_str().unwrap_or("").to_string()));
            }
        }
        out
    }

    fn hosts_where(&self, pred: impl Fn(&Self, &str) -> bool) -> BTreeSet<String> {
        self.host_ids()
            .into_iter()
            .filter(|h| pred(self, h))
            .collect()
    }
}

/// The review's `wo` case: 1 miner, 10 relays, 10 wallet-only users.
fn wo_agents() -> Vec<(String, &'static str)> {
    let mut v = vec![("miner-001".to_string(), MINER)];
    for i in 1..=10 {
        v.push((format!("relay-{:03}", i), RELAY));
    }
    for i in 1..=10 {
        v.push((format!("user-{:03}", i), WALLET_ONLY));
    }
    v
}

fn wo_config(general_extra: &str) -> String {
    let agents = wo_agents();
    let refs: Vec<(&str, &str)> = agents.iter().map(|(id, b)| (id.as_str(), *b)).collect();
    config_yaml(
        &format!("  fallback_seeds: off\n{}", general_extra),
        "{type: 1_gbit_switch}",
        &refs,
    )
}

#[test]
fn cuprate_and_turnover_pools_hold_only_agents_with_a_daemon() {
    let g = generate(
        &wo_config(
            "  experimental_cuprate_boot: true\n  node_implementations: {cuprated: 0.5}\n  \
         turnover: {mean_session: 5m, mean_downtime: 1m, fraction: 0.5, min_session: 60s}\n",
        )
        .replace("stop_time: 3h", "stop_time: 6h"),
    )
    .unwrap();
    let cuprated = g.hosts_where(|g, h| g.args(h).iter().any(|a| a.ends_with("/cuprated")));
    assert_eq!(cuprated.len(), 5, "half of the 10 relays: {cuprated:?}");
    assert!(
        cuprated.iter().all(|h| h.starts_with("relay-")),
        "{cuprated:?}"
    );

    // A cycling daemon runs in more than one session: its host has more than
    // one daemon process. 5 of the 10 relays cycle; each has 2+ sessions in 6 h.
    let is_daemon = |a: &String| a.ends_with("/monerod") || a.ends_with("/cuprated");
    let cycling = g.hosts_where(|g, h| g.args(h).iter().filter(|a| is_daemon(a)).count() > 1);
    assert_eq!(cycling.len(), 5, "{cycling:?}");
    assert!(
        cycling.iter().all(|h| h.starts_with("relay-")),
        "{cycling:?}"
    );

    // No cuprate config directory for an agent without a daemon.
    let dd = g.tmp.path().join("dd");
    let cuprate_dirs: Vec<String> = std::fs::read_dir(&dd)
        .unwrap()
        .filter_map(|e| e.ok())
        .map(|e| e.file_name().to_string_lossy().to_string())
        .filter(|n| n.starts_with("cuprate-"))
        .collect();
    assert_eq!(cuprate_dirs.len(), 5, "{cuprate_dirs:?}");
    assert!(cuprate_dirs.iter().all(|n| n.starts_with("cuprate-relay-")));
}

#[test]
fn reachability_pool_holds_only_agents_with_a_daemon() {
    let g = generate(&wo_config("  reachable_fraction: 0.5\n")).unwrap();
    let blocked = g.hosts_where(|g, h| g.hosts()[h].get("blocked_inbound_ports").is_some());
    assert_eq!(blocked.len(), 5, "{blocked:?}");
    assert!(
        blocked.iter().all(|h| h.starts_with("relay-")),
        "{blocked:?}"
    );
}

#[test]
fn hidden_nodes_come_from_the_firewalled_ones_first() {
    // Relays are all reachable by override; users (with daemons) are half blocked.
    let mut agents: Vec<(String, &str)> = vec![("miner-001".to_string(), MINER)];
    for i in 1..=6 {
        agents.push((format!("relay-{:03}", i), RELAY));
        agents.push((format!("user-{:03}", i), USER));
    }
    let refs: Vec<(&str, &str)> = agents.iter().map(|(id, b)| (id.as_str(), *b)).collect();
    // 0.2 of each role is 1 node, 2 hidden in all: fewer than the 3 firewalled.
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n  reachable_fraction: 0.5\n  \
         reachable_by_role: {relay: 1.0}\n  hidden_fraction: 0.2\n",
        "{type: 1_gbit_switch}",
        &refs,
    ))
    .unwrap();
    let blocked = g.hosts_where(|g, h| g.hosts()[h].get("blocked_inbound_ports").is_some());
    let hidden = g.hosts_where(|g, h| g.args(h).iter().any(|a| a == "--hide-my-port"));
    assert_eq!(blocked.len(), 3);
    assert!(
        blocked.iter().all(|h| h.starts_with("user-")),
        "{blocked:?}"
    );
    assert_eq!(hidden.len(), 2, "{hidden:?}");
    assert!(
        hidden.is_subset(&blocked),
        "hidden {hidden:?} blocked {blocked:?}"
    );

    // More hidden than firewalled (0.5 of 12 is 6 > 3): the firewalled ones
    // are all hidden, the rest come from the other eligible nodes.
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n  reachable_fraction: 0.5\n  \
         reachable_by_role: {relay: 1.0}\n  hidden_fraction: 0.5\n",
        "{type: 1_gbit_switch}",
        &refs,
    ))
    .unwrap();
    let hidden = g.hosts_where(|g, h| g.args(h).iter().any(|a| a == "--hide-my-port"));
    assert_eq!(hidden.len(), 6, "{hidden:?}");
    assert!(
        blocked.is_subset(&hidden),
        "hidden {hidden:?} blocked {blocked:?}"
    );
}

#[test]
fn hidden_fraction_does_not_depend_on_reachable_fraction() {
    // reachable_fraction unset (1.0): nothing is firewalled, and half of the
    // 4 relays still run --hide-my-port.
    let agents: Vec<(String, &str)> = (1..=4)
        .map(|i| (format!("relay-{:03}", i), RELAY))
        .chain([("miner-001".to_string(), MINER)])
        .collect();
    let refs: Vec<(&str, &str)> = agents.iter().map(|(id, b)| (id.as_str(), *b)).collect();
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n  hidden_fraction: 0.5\n",
        "{type: 1_gbit_switch}",
        &refs,
    ))
    .unwrap();
    let blocked = g.hosts_where(|g, h| g.hosts()[h].get("blocked_inbound_ports").is_some());
    let hidden = g.hosts_where(|g, h| g.args(h).iter().any(|a| a == "--hide-my-port"));
    assert!(blocked.is_empty(), "{blocked:?}");
    assert_eq!(hidden.len(), 2, "{hidden:?}");
}

#[test]
fn a_listed_seed_is_in_none_of_the_seeded_pools() {
    // Review I-1. relay-001 is the only listed seed; every other relay is
    // firewalled, hidden, cycling and cuprate, the seed none of them.
    let mut agents: Vec<(String, &str)> = vec![("miner-001".to_string(), MINER)];
    for i in 1..=6 {
        agents.push((format!("relay-{:03}", i), RELAY));
    }
    let refs: Vec<(&str, &str)> = agents.iter().map(|(id, b)| (id.as_str(), *b)).collect();
    let network = "{type: 1_gbit_switch, seed_nodes: [relay-001]}";
    let is_daemon = |a: &String| a.ends_with("/monerod") || a.ends_with("/cuprated");
    let check = |name: &str, set: &BTreeSet<String>| {
        assert_eq!(set.len(), 5, "{name}: {set:?}");
        assert!(!set.contains("relay-001"), "listed seed in {name}: {set:?}");
    };

    // A cuprate node takes no --hide-my-port, so the cuprate pool has a run
    // of its own.
    let g = generate(
        &config_yaml(
            "  fallback_seeds: off\n  reachable_fraction: 0.0\n  hidden_fraction: 1.0\n  \
             turnover: {mean_session: 5m, mean_downtime: 1m, fraction: 1.0, min_session: 60s}\n",
            network,
            &refs,
        )
        .replace("stop_time: 3h", "stop_time: 6h"),
    )
    .unwrap();
    let blocked = g.hosts_where(|g, h| g.hosts()[h].get("blocked_inbound_ports").is_some());
    let hidden = g.hosts_where(|g, h| g.args(h).iter().any(|a| a == "--hide-my-port"));
    let cycling = g.hosts_where(|g, h| g.args(h).iter().filter(|a| is_daemon(a)).count() > 1);
    check("blocked", &blocked);
    check("hidden", &hidden);
    check("cycling", &cycling);

    let g = generate(&config_yaml(
        "  fallback_seeds: off\n  experimental_cuprate_boot: true\n  \
         node_implementations: {cuprated: 1.0}\n",
        network,
        &refs,
    ))
    .unwrap();
    let cuprated = g.hosts_where(|g, h| g.args(h).iter().any(|a| a.ends_with("/cuprated")));
    check("cuprated", &cuprated);
}
