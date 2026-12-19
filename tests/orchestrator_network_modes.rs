// tests/orchestrator_network_modes.rs
//
// The documented network settings (review 2026-12-18, GEN-7): peer modes
// Dynamic / Hardcoded / Hybrid, the topology templates, `network.seed_nodes`
// and the Switch `bandwidth` / `latency` keys.
use monerosim::{config_loader, orchestrator};
use std::collections::BTreeMap;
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

/// Two miners, two relays, one user with a daemon, one wallet-only user:
/// five template members, in this order.
fn six_agents() -> Vec<(&'static str, &'static str)> {
    vec![
        ("miner-001", MINER),
        ("miner-002", MINER),
        ("relay-001", RELAY),
        ("relay-002", RELAY),
        ("user-001", USER),
        ("user-002", WALLET_ONLY),
    ]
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

fn err_of(yaml: &str) -> String {
    match generate(yaml) {
        Ok(_) => panic!("expected an error, generation succeeded"),
        Err(e) => e,
    }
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

    /// The peer flags of `host`'s daemon, with each address replaced by the
    /// id of the host that owns it: `--add-exclusive-node=relay-001`.
    fn peer_flags(&self, host: &str) -> Vec<String> {
        let by_ip: BTreeMap<String, String> = self
            .hosts()
            .iter()
            .filter_map(|(k, v)| {
                Some((v["ip_addr"].as_str()?.to_string(), k.as_str()?.to_string()))
            })
            .collect();
        self.args(host)
            .iter()
            .filter(|a| {
                a.starts_with("--add-exclusive-node=")
                    || a.starts_with("--add-priority-node=")
                    || a.starts_with("--seed-node=")
            })
            .map(|a| {
                let (flag, addr) = a.split_once('=').unwrap();
                let ip = addr.strip_suffix(":18080").expect("p2p port");
                let id = by_ip.get(ip).cloned().unwrap_or_else(|| addr.to_string());
                format!("{}={}", flag, id)
            })
            .collect()
    }
}

fn flags(list: &[&str]) -> Vec<String> {
    list.iter().map(|s| s.to_string()).collect()
}

// ---------------------------------------------------------------- Hardcoded

#[test]
fn hardcoded_ring_is_exactly_the_template() {
    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hardcoded, topology: Ring}",
        &six_agents(),
    ))
    .unwrap();
    // Members in agent order: miner-001, miner-002, relay-001, relay-002, user-001.
    let x = "--add-exclusive-node";
    assert_eq!(
        g.peer_flags("miner-001"),
        flags(&[&format!("{x}=miner-002"), &format!("{x}=user-001")])
    );
    assert_eq!(
        g.peer_flags("miner-002"),
        flags(&[&format!("{x}=miner-001"), &format!("{x}=relay-001")])
    );
    assert_eq!(
        g.peer_flags("relay-001"),
        flags(&[&format!("{x}=miner-002"), &format!("{x}=relay-002")])
    );
    assert_eq!(
        g.peer_flags("relay-002"),
        flags(&[&format!("{x}=relay-001"), &format!("{x}=user-001")])
    );
    assert_eq!(
        g.peer_flags("user-001"),
        flags(&[&format!("{x}=miner-001"), &format!("{x}=relay-002")])
    );
    // fallback_seeds defaults to auto: none are injected in this mode.
    assert!(
        !g.host_ids().iter().any(|h| h.starts_with("monero-seed-")),
        "no fallback-seed hosts in Hardcoded mode: {:?}",
        g.host_ids()
    );
}

#[test]
fn hardcoded_star_dag_and_mesh() {
    let x = "--add-exclusive-node";
    let star = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hardcoded, topology: Star}",
        &six_agents(),
    ))
    .unwrap();
    assert_eq!(
        star.peer_flags("miner-001"),
        flags(&[
            &format!("{x}=miner-002"),
            &format!("{x}=relay-001"),
            &format!("{x}=relay-002"),
            &format!("{x}=user-001"),
        ])
    );
    for spoke in ["miner-002", "relay-001", "relay-002", "user-001"] {
        assert_eq!(star.peer_flags(spoke), flags(&[&format!("{x}=miner-001")]));
    }

    // No `topology` key: Dag, a binary tree. m1 and m2 hang off m0; m3 and m4 off m1.
    let dag = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hardcoded}",
        &six_agents(),
    ))
    .unwrap();
    assert_eq!(
        dag.peer_flags("miner-001"),
        flags(&[&format!("{x}=miner-002"), &format!("{x}=relay-001")])
    );
    assert_eq!(
        dag.peer_flags("miner-002"),
        flags(&[
            &format!("{x}=miner-001"),
            &format!("{x}=relay-002"),
            &format!("{x}=user-001"),
        ])
    );
    assert_eq!(
        dag.peer_flags("relay-001"),
        flags(&[&format!("{x}=miner-001")])
    );
    assert_eq!(
        dag.peer_flags("relay-002"),
        flags(&[&format!("{x}=miner-002")])
    );
    assert_eq!(
        dag.peer_flags("user-001"),
        flags(&[&format!("{x}=miner-002")])
    );

    let mesh = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hardcoded, topology: Mesh}",
        &six_agents(),
    ))
    .unwrap();
    assert_eq!(
        mesh.peer_flags("relay-001"),
        flags(&[
            &format!("{x}=miner-001"),
            &format!("{x}=miner-002"),
            &format!("{x}=relay-002"),
            &format!("{x}=user-001"),
        ])
    );
}

#[test]
fn hardcoded_adds_exclusive_pins_and_skips_eclipsed_agents() {
    let mut agents = six_agents();
    agents[3] = (
        "relay-002",
        "{daemon: monerod, peers: {exclusive: [miner-001, relay-001]}}",
    );
    agents.push((
        "victim-001",
        "{daemon: monerod, attributes: {eclipsed: 'true'}, peers: {exclusive: [relay-001]}}",
    ));
    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hardcoded, topology: Ring}",
        &agents,
    ))
    .unwrap();
    let x = "--add-exclusive-node";
    // Ring neighbours relay-001 and user-001, then the pins; the duplicate is dropped.
    assert_eq!(
        g.peer_flags("relay-002"),
        flags(&[
            &format!("{x}=relay-001"),
            &format!("{x}=user-001"),
            &format!("{x}=miner-001"),
        ])
    );
    // The eclipsed agent is no member: only its own pin, and nobody dials it.
    assert_eq!(
        g.peer_flags("victim-001"),
        flags(&[&format!("{x}=relay-001")])
    );
    for h in [
        "miner-001",
        "miner-002",
        "relay-001",
        "relay-002",
        "user-001",
    ] {
        assert!(!g.peer_flags(h).iter().any(|f| f.ends_with("=victim-001")));
    }
}

// ------------------------------------------------------------------- Hybrid

#[test]
fn hybrid_is_dynamic_wiring_plus_priority_template_links() {
    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, peer_mode: Hybrid, topology: Ring}",
        &six_agents(),
    ))
    .unwrap();
    let p = "--add-priority-node";
    let s = "--seed-node";
    // Miner ring link (miner-002, once) + ring-template neighbours.
    assert_eq!(
        g.peer_flags("miner-001"),
        flags(&[&format!("{p}=miner-002"), &format!("{p}=user-001")])
    );
    assert_eq!(
        g.peer_flags("miner-002"),
        flags(&[&format!("{p}=miner-001"), &format!("{p}=relay-001")])
    );
    // Regular daemons: the miners as --seed-node, then the template as priority.
    assert_eq!(
        g.peer_flags("relay-001"),
        flags(&[
            &format!("{s}=miner-001"),
            &format!("{s}=miner-002"),
            &format!("{p}=miner-002"),
            &format!("{p}=relay-002"),
        ])
    );
    assert_eq!(
        g.peer_flags("user-001"),
        flags(&[
            &format!("{s}=miner-001"),
            &format!("{s}=miner-002"),
            &format!("{p}=miner-001"),
            &format!("{p}=relay-002"),
        ])
    );
    // Fallback seeds (auto) are injected, keep today's seed wiring and are
    // no template members.
    assert_eq!(
        g.peer_flags("monero-seed-001"),
        flags(&[&format!("{p}=miner-001"), &format!("{p}=miner-002")])
    );
    for h in [
        "miner-001",
        "miner-002",
        "relay-001",
        "relay-002",
        "user-001",
    ] {
        assert!(!g.peer_flags(h).iter().any(|f| f.contains("monero-seed")));
    }
}

#[test]
fn hybrid_seed_nodes_replace_the_miners_as_seed_list() {
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n",
        "{type: 1_gbit_switch, peer_mode: Hybrid, topology: Star, seed_nodes: [relay-001]}",
        &six_agents(),
    ))
    .unwrap();
    let p = "--add-priority-node";
    let s = "--seed-node";
    // The listed seed: priority to every miner (the hub link is the same flag).
    assert_eq!(
        g.peer_flags("relay-001"),
        flags(&[&format!("{p}=miner-001"), &format!("{p}=miner-002")])
    );
    assert_eq!(
        g.peer_flags("relay-002"),
        flags(&[&format!("{s}=relay-001"), &format!("{p}=miner-001")])
    );
}

// ------------------------------------------------------------------ Dynamic

#[test]
fn dynamic_seed_nodes_replace_the_miners_as_seed_list() {
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n",
        "{type: 1_gbit_switch, seed_nodes: [relay-001, relay-002]}",
        &six_agents(),
    ))
    .unwrap();
    let p = "--add-priority-node";
    let s = "--seed-node";
    // Miners keep their ring (two miners: the same neighbour twice, as before).
    assert_eq!(
        g.peer_flags("miner-001"),
        flags(&[&format!("{p}=miner-002"), &format!("{p}=miner-002")])
    );
    // Listed seeds: priority to every miner, no --seed-node list.
    for seed in ["relay-001", "relay-002"] {
        assert_eq!(
            g.peer_flags(seed),
            flags(&[&format!("{p}=miner-001"), &format!("{p}=miner-002")])
        );
    }
    // Every other daemon bootstraps from the listed seeds, not the miners.
    assert_eq!(
        g.peer_flags("user-001"),
        flags(&[&format!("{s}=relay-001"), &format!("{s}=relay-002")])
    );
}

#[test]
fn dynamic_without_seed_nodes_still_seeds_from_the_miners() {
    let g = generate(&config_yaml(
        "  fallback_seeds: off\n",
        "{type: 1_gbit_switch}",
        &six_agents(),
    ))
    .unwrap();
    assert_eq!(
        g.peer_flags("relay-001"),
        flags(&["--seed-node=miner-001", "--seed-node=miner-002"])
    );
}

// ------------------------------------------------------------------- Errors

fn net(extra: &str) -> String {
    format!("{{type: 1_gbit_switch, {}}}", extra)
}

#[test]
fn topology_needs_hardcoded_or_hybrid() {
    let e = err_of(&config_yaml("", &net("topology: Ring"), &six_agents()));
    assert!(
        e.contains("network.topology applies only to peer_mode Hardcoded or Hybrid"),
        "{e}"
    );
    let e = err_of(&config_yaml(
        "",
        &net("peer_mode: Dynamic, topology: Mesh"),
        &six_agents(),
    ));
    assert!(e.contains("network.topology applies only to"), "{e}");
}

#[test]
fn seed_nodes_entries_are_checked() {
    let mut agents = six_agents();
    agents.push((
        "victim-001",
        "{daemon: monerod, attributes: {eclipsed: 'true'}}",
    ));
    agents.push(("monitor-001", "{script: agents.simulation_monitor}"));
    let cases = [
        ("relay-009", "unknown agent"),
        ("victim-001", "eclipsed"),
        ("user-002", "no local daemon"),
        ("monitor-001", "no local daemon"),
        ("10.0.0.1:18080", "takes agent ids"),
    ];
    for (entry, want) in cases {
        let e = err_of(&config_yaml(
            "",
            &net(&format!("seed_nodes: ['{}']", entry)),
            &agents,
        ));
        assert!(e.contains(want) && e.contains(entry), "{entry}: {e}");
    }
    let e = err_of(&config_yaml("", &net("seed_nodes: []"), &agents));
    assert!(e.contains("seed_nodes"), "{e}");
}

#[test]
fn hardcoded_rejects_what_it_cannot_honour() {
    let hard = "peer_mode: Hardcoded";
    let e = err_of(&config_yaml(
        "",
        &net(&format!("{hard}, seed_nodes: [relay-001]")),
        &six_agents(),
    ));
    assert!(e.contains("seed_nodes") && e.contains("Hardcoded"), "{e}");

    let mut agents = six_agents();
    agents[2] = (
        "relay-001",
        "{daemon: monerod, peers: {priority: [miner-001]}}",
    );
    let e = err_of(&config_yaml("", &net(hard), &agents));
    assert!(
        e.contains("relay-001") && e.contains("peers.priority"),
        "{e}"
    );

    let e = err_of(&config_yaml(
        "  fallback_seeds: custom\n",
        &net(hard),
        &six_agents(),
    ));
    assert!(
        e.contains("fallback_seeds") && e.contains("Hardcoded"),
        "{e}"
    );
}

#[test]
fn templates_need_enough_members() {
    // Two members (the wallet-only user is none): too few for a ring.
    let two = [
        ("miner-001", MINER),
        ("relay-001", RELAY),
        ("user-001", WALLET_ONLY),
    ];
    let e = err_of(&config_yaml(
        "",
        &net("peer_mode: Hardcoded, topology: Ring"),
        &two,
    ));
    assert!(
        e.contains("Ring") && e.contains("at least 3") && e.contains("2"),
        "{e}"
    );
    let e = err_of(&config_yaml(
        "",
        &net("peer_mode: Hybrid, topology: Ring"),
        &two,
    ));
    assert!(e.contains("Ring") && e.contains("at least 3"), "{e}");

    let one = [("miner-001", MINER), ("user-001", WALLET_ONLY)];
    for topo in ["Star", "Dag", "Mesh"] {
        let e = err_of(&config_yaml(
            "",
            &net(&format!("peer_mode: Hardcoded, topology: {topo}")),
            &one,
        ));
        assert!(e.contains(topo) && e.contains("at least 2"), "{topo}: {e}");
    }
    // Two members are enough for those three.
    for topo in ["Star", "Dag", "Mesh"] {
        generate(&config_yaml(
            "",
            &net(&format!("peer_mode: Hardcoded, topology: {topo}")),
            &two,
        ))
        .unwrap();
    }
}

#[test]
fn hardcoded_and_hybrid_reject_cuprated_members() {
    let general = "  experimental_cuprate_boot: true\n  node_implementations: {cuprated: 0.5}\n";
    for mode in ["Hardcoded", "Hybrid"] {
        let e = err_of(&config_yaml(
            general,
            &net(&format!("peer_mode: {mode}")),
            &six_agents(),
        ));
        assert!(
            e.contains("not supported with cuprated nodes"),
            "{mode}: {e}"
        );
    }
}

// ------------------------------------------------------------------- Switch

#[test]
fn switch_without_bandwidth_or_latency_is_the_builtin_graph() {
    let g = generate(&config_yaml("", "{type: 1_gbit_switch}", &six_agents())).unwrap();
    let graph = &g.doc["network"]["graph"];
    assert_eq!(graph["type"].as_str(), Some("1_gbit_switch"));
    assert!(graph.get("file").is_none());
    assert_eq!(
        g.hosts()["relay-001"]["bandwidth_down"].as_str(),
        Some("1000000000")
    );
    assert!(!g.tmp.path().join("out/topology.gml").exists());
}

#[test]
fn switch_bandwidth_and_latency_become_a_one_node_graph() {
    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, bandwidth: '10 Mbit', latency: '50 ms'}",
        &six_agents(),
    ))
    .unwrap();
    let graph = &g.doc["network"]["graph"];
    assert_eq!(graph["type"].as_str(), Some("gml"));
    let path = graph["file"]["path"].as_str().expect("graph file path");
    let gml = std::fs::read_to_string(path).unwrap();
    let squashed: String = gml.split_whitespace().collect::<Vec<_>>().join(" ");
    assert_eq!(
        squashed,
        "graph [ directed 0 node [ id 0 host_bandwidth_down \"10 Mbit\" \
         host_bandwidth_up \"10 Mbit\" ] edge [ source 0 target 0 latency \"50 ms\" \
         packet_loss 0.0 ] ]"
    );
    // Every host, daemons and script hosts alike, gets the switch's bandwidth.
    assert!(g.host_ids().len() >= 6);
    for h in g.host_ids() {
        let host = &g.hosts()[h.as_str()];
        assert_eq!(host["bandwidth_down"].as_str(), Some("10000000"), "{h}");
        assert_eq!(host["bandwidth_up"].as_str(), Some("10000000"), "{h}");
        assert_eq!(host["network_node_id"].as_u64(), Some(0), "{h}");
    }
}

#[test]
fn switch_one_key_set_defaults_the_other() {
    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, latency: 200us}",
        &six_agents(),
    ))
    .unwrap();
    let path = g.doc["network"]["graph"]["file"]["path"].as_str().unwrap();
    let gml = std::fs::read_to_string(path).unwrap();
    assert!(gml.contains("latency \"200 us\""), "{gml}");
    assert!(gml.contains("host_bandwidth_down \"1 Gbit\""), "{gml}");
    assert_eq!(
        g.hosts()["relay-001"]["bandwidth_up"].as_str(),
        Some("1000000000")
    );

    let g = generate(&config_yaml(
        "",
        "{type: 1_gbit_switch, bandwidth: 500Kbit}",
        &six_agents(),
    ))
    .unwrap();
    let path = g.doc["network"]["graph"]["file"]["path"].as_str().unwrap();
    let gml = std::fs::read_to_string(path).unwrap();
    assert!(gml.contains("latency \"1 ms\""), "{gml}");
    assert!(gml.contains("host_bandwidth_up \"500 Kbit\""), "{gml}");
    assert_eq!(
        g.hosts()["relay-001"]["bandwidth_down"].as_str(),
        Some("500000")
    );
}

#[test]
fn switch_settings_are_parsed_strictly() {
    let e = err_of(&config_yaml("", "{type: 10_gbit_switch}", &six_agents()));
    assert!(
        e.contains("10_gbit_switch") && e.contains("1_gbit_switch"),
        "{e}"
    );
    for bad in ["fast", "10", "10 MB", "1.5 Gbit", "0 Mbit", "-1 Mbit"] {
        let e = err_of(&config_yaml(
            "",
            &format!("{{type: 1_gbit_switch, bandwidth: '{bad}'}}"),
            &six_agents(),
        ));
        assert!(
            e.contains("network.bandwidth") && e.contains(bad),
            "{bad}: {e}"
        );
    }
    for bad in ["soon", "50", "50 min", "0 ms", "2.5 ms"] {
        let e = err_of(&config_yaml(
            "",
            &format!("{{type: 1_gbit_switch, latency: '{bad}'}}"),
            &six_agents(),
        ));
        assert!(
            e.contains("network.latency") && e.contains(bad),
            "{bad}: {e}"
        );
    }
}

// ----------------------------------------- Hardcoded with firewalled members

/// Run the generator binary on `yaml`; its stdout (the warnings go there).
fn generator_stdout(yaml: &str) -> String {
    let tmp = TempDir::new().unwrap();
    let config_path = tmp.path().join("config.yaml");
    std::fs::write(&config_path, yaml).unwrap();
    let o = std::process::Command::new(env!("CARGO_BIN_EXE_monerosim"))
        .arg("--config")
        .arg(&config_path)
        .arg("--output")
        .arg(tmp.path().join("out"))
        .env("MONEROSIM_SHARED_DIR", tmp.path().join("shared"))
        .env("MONEROSIM_DAEMON_DATA_DIR", tmp.path().join("dd"))
        .env("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1")
        .output()
        .expect("run monerosim");
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    String::from_utf8_lossy(&o.stdout).to_string()
}

#[test]
fn hardcoded_warns_about_template_links_between_two_firewalled_members() {
    // Review N-3. Ring over miner-001, miner-002, relay-001, relay-002,
    // user-001: with reachable_fraction 0 the three non-miners are firewalled,
    // and the links relay-001 - relay-002 and relay-002 - user-001 cannot form.
    let network = "{type: 1_gbit_switch, peer_mode: Hardcoded, topology: Ring}";
    let out = generator_stdout(&config_yaml(
        "  fallback_seeds: off\n  reachable_fraction: 0.0\n",
        network,
        &six_agents()[..5],
    ));
    let warning = out
        .lines()
        .find(|l| l.contains("Warning") && l.contains("firewalled"))
        .unwrap_or_else(|| panic!("no firewalled-links warning in:\n{out}"));
    assert!(
        warning.contains("3 of 5") && warning.contains("2 template link"),
        "{warning}"
    );

    // Nobody firewalled, or a mode with peer discovery: no warning.
    for (general, network) in [
        ("  fallback_seeds: off\n", network),
        (
            "  fallback_seeds: off\n  reachable_fraction: 0.0\n",
            "{type: 1_gbit_switch, peer_mode: Hybrid, topology: Ring}",
        ),
    ] {
        let out = generator_stdout(&config_yaml(general, network, &six_agents()[..5]));
        assert!(!out.contains("firewalled"), "{out}");
    }
}
