// tests/orchestrator_reachability.rs
//
// The synthetic firewall and the hidden set (review 2026-12-18, TD-10):
// `general.reachable_fraction`, `reachable_by_role`, `hidden_fraction` and the
// `--reachable` flag, on tests/fixtures/reachability.yaml (see its header for
// the pool). A firewalled host has `blocked_inbound_ports: [18080]` in the
// generated Shadow config; a hidden node has `--hide-my-port` in its monerod
// arguments. The pinned sets below are for simulation_seed 4242: a change to
// the seeded order (or to which agents are in the pool) changes them, and the
// run-to-run reproducibility of mainnet-realism runs with it.
use monerosim::{config_loader, orchestrator};
use std::collections::BTreeSet;
use std::path::Path;
use tempfile::TempDir;

const FIXTURE: &str = "tests/fixtures/reachability.yaml";
const P2P_PORT: u64 = 18080;

/// The pool, by role, as the fixture defines it.
const N_RELAY: usize = 18;
const N_USER: usize = 12;
/// Every host that must never be firewalled or hidden.
fn excluded() -> Vec<String> {
    let mut v: Vec<String> = [
        "miner-001",
        "miner-002",
        "miner-003",
        "seed-001",
        "seed-002",
        "hub-001",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    v.extend((1..=4).map(|i| format!("wallet-{:03}", i)));
    v
}

struct Generated {
    doc: serde_yaml::Value,
    _tmp: TempDir,
}

/// Generate the fixture with `tweak` applied to the loaded config.
fn generate(tweak: impl FnOnce(&mut monerosim::config::GeneralConfig)) -> Generated {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let out_dir = tmp.path().join("out");
    std::fs::create_dir_all(out_dir.join("scripts")).unwrap();
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    let output_yaml = out_dir.join("shadow_agents.yaml");

    let mut config = config_loader::load_config(Path::new(FIXTURE)).expect("fixture loads");
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = tmp.path().join("dd").to_string_lossy().to_string();
    tweak(&mut config.general);
    orchestrator::generate_agent_shadow_config(&config, &output_yaml).expect("generates");
    let doc = serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    Generated { doc, _tmp: tmp }
}

impl Generated {
    fn hosts(&self) -> &serde_yaml::Mapping {
        self.doc.get("hosts").and_then(|h| h.as_mapping()).unwrap()
    }

    /// Hosts whose P2P port is blocked; asserts the port list is exactly [18080].
    fn firewalled(&self) -> BTreeSet<String> {
        let mut out = BTreeSet::new();
        for (k, v) in self.hosts() {
            if let Some(ports) = v.get("blocked_inbound_ports") {
                let ports: Vec<u64> = ports
                    .as_sequence()
                    .unwrap()
                    .iter()
                    .map(|p| p.as_u64().unwrap())
                    .collect();
                assert_eq!(ports, vec![P2P_PORT], "{k:?}");
                out.insert(k.as_str().unwrap().to_string());
            }
        }
        out
    }

    /// Hosts with a `--hide-my-port` argument on any process.
    fn hidden(&self) -> BTreeSet<String> {
        let mut out = BTreeSet::new();
        for (k, v) in self.hosts() {
            let hit = v["processes"].as_sequence().unwrap().iter().any(|p| {
                p["args"].as_sequence().map_or(false, |a| {
                    a.iter().any(|x| x.as_str() == Some("--hide-my-port"))
                })
            });
            if hit {
                out.insert(k.as_str().unwrap().to_string());
            }
        }
        out
    }
}

fn of_role<'a>(set: &'a BTreeSet<String>, prefix: &str) -> BTreeSet<&'a String> {
    set.iter().filter(|h| h.starts_with(prefix)).collect()
}

fn set(ids: &[&str]) -> BTreeSet<String> {
    ids.iter().map(|s| s.to_string()).collect()
}

/// The documented count: `round((1 - r) * n)`, `r` clamped to [0, 1].
fn firewalled_count(r: f64, n: usize) -> usize {
    (((1.0 - r.clamp(0.0, 1.0)) * n as f64).round() as usize).min(n)
}

/// Pool agents that are in `set`, by role.
fn split(set: &BTreeSet<String>) -> (usize, usize) {
    (of_role(set, "relay-").len(), of_role(set, "user-").len())
}

fn assert_in_pool(name: &str, set: &BTreeSet<String>) {
    for h in set {
        assert!(
            h.starts_with("relay-") || h.starts_with("user-"),
            "{name}: {h} is outside the pool: {set:?}"
        );
    }
    for h in excluded() {
        assert!(!set.contains(&h), "{name}: excluded {h} is in {set:?}");
    }
}

#[test]
fn the_fixture_pins_the_firewalled_and_the_hidden_set() {
    let g = generate(|_| {});
    let fw = g.firewalled();
    let hidden = g.hidden();

    // relay at the global 0.7: round(0.3 * 18) = 5; user at its own 0.5: 6.
    assert_eq!(
        fw,
        set(&[
            "relay-006",
            "relay-008",
            "relay-012",
            "relay-015",
            "relay-018",
            "user-004",
            "user-006",
            "user-007",
            "user-008",
            "user-010",
            "user-012",
        ]),
        "firewalled"
    );
    assert_eq!(split(&fw), (5, 6));

    // k = round(0.2 * 18) + round(0.2 * 12) = 6, the first 6 of the firewalled
    // ones in seeded order (with reachable_by_role they are not split by role).
    assert_eq!(
        hidden,
        set(&[
            "relay-006",
            "relay-008",
            "relay-012",
            "relay-015",
            "relay-018",
            "user-004"
        ]),
        "hidden"
    );
    assert!(hidden.is_subset(&fw));

    assert_in_pool("firewalled", &fw);
    assert_in_pool("hidden", &hidden);
}

#[test]
fn the_excluded_hosts_are_reachable_and_visible() {
    // Everything that can be firewalled and hidden is: reachable_fraction 0,
    // hidden_fraction 1, no per-role override.
    let g = generate(|g| {
        g.reachable_fraction = 0.0;
        g.reachable_by_role = None;
        g.hidden_fraction = 1.0;
    });
    let (fw, hidden) = (g.firewalled(), g.hidden());
    assert_eq!(split(&fw), (N_RELAY, N_USER));
    assert_eq!(fw, hidden);
    assert_eq!(
        fw.len(),
        30,
        "the 30 pool nodes, no miner, seed, hub or wallet-only: {fw:?}"
    );
    // The hub pins `hide-my-port: false` and keeps it: no flag on its daemon.
    assert!(!hidden.contains("hub-001"));
    assert_in_pool("firewalled", &fw);
}

#[test]
fn defaults_firewall_and_hide_nobody() {
    let g = generate(|g| {
        g.reachable_fraction = 1.0;
        g.reachable_by_role = None;
        g.hidden_fraction = 0.0;
    });
    assert!(g.firewalled().is_empty(), "{:?}", g.firewalled());
    assert!(g.hidden().is_empty(), "{:?}", g.hidden());
}

#[test]
fn a_role_in_reachable_by_role_replaces_the_global_fraction() {
    use std::collections::BTreeMap;
    let by_role = |pairs: &[(&str, f64)]| {
        Some(
            pairs
                .iter()
                .map(|(k, v)| (k.to_string(), *v))
                .collect::<BTreeMap<_, _>>(),
        )
    };
    // Replace, not multiply: global 0.9 but relay 0.0 -> every relay firewalled;
    // user unlisted -> the global 0.9: round(0.1 * 12) = 1.
    let g = generate(|g| {
        g.reachable_fraction = 0.9;
        g.reachable_by_role = by_role(&[("relay", 0.0)]);
        g.hidden_fraction = 0.0;
    });
    assert_eq!(split(&g.firewalled()), (N_RELAY, 1));

    // Global 0.0 but user 1.0 -> no user firewalled, every relay is.
    let g = generate(|g| {
        g.reachable_fraction = 0.0;
        g.reachable_by_role = by_role(&[("user", 1.0)]);
        g.hidden_fraction = 0.0;
    });
    assert_eq!(split(&g.firewalled()), (N_RELAY, 0));

    // Seeds and miners have no role: listing them changes nothing.
    let g = generate(|g| {
        g.reachable_fraction = 1.0;
        g.reachable_by_role = by_role(&[("miner", 0.0), ("seed", 0.0)]);
        g.hidden_fraction = 0.0;
    });
    assert!(g.firewalled().is_empty(), "{:?}", g.firewalled());
}

/// Documented rules over several seeds and fractions.
#[test]
fn counts_and_nesting_follow_the_documented_rules_over_seeds() {
    use std::collections::BTreeMap;
    let seeds = [1u64, 7, 42, 4242, 31337, 99999];
    // (reachable_fraction, hidden_fraction): includes the .5 rounding cases
    // (0.25 of 18 = 13.5) and both sides of h <= 1 - r.
    let cases = [
        (0.85, 0.0),
        (0.85, 0.1),
        (0.5, 0.5),
        (0.5, 0.8),
        (1.0, 0.3),
        (0.0, 1.0),
        (0.25, 0.25),
        (0.25, 0.5),
    ];
    let mut firewalled_by_seed = BTreeSet::new();
    for seed in seeds {
        for (r, h) in cases {
            // No per-role map: both sets are per-role prefixes of one order.
            let g = generate(|g| {
                g.simulation_seed = seed;
                g.reachable_fraction = r;
                g.reachable_by_role = None;
                g.hidden_fraction = h;
            });
            let (fw, hidden) = (g.firewalled(), g.hidden());
            let ctx = format!("seed {seed} r {r} h {h}");
            assert_in_pool(&ctx, &fw);
            assert_in_pool(&ctx, &hidden);
            assert_eq!(
                split(&fw),
                (firewalled_count(r, N_RELAY), firewalled_count(r, N_USER)),
                "{ctx}: firewalled per role"
            );
            assert_eq!(
                split(&hidden),
                (
                    firewalled_count(1.0 - h, N_RELAY),
                    firewalled_count(1.0 - h, N_USER)
                ),
                "{ctx}: hidden per role"
            );
            if h <= 1.0 - r {
                assert!(hidden.is_subset(&fw), "{ctx}: hidden {hidden:?} fw {fw:?}");
            } else {
                // Not promised by the docs, but what the shared order gives.
                assert!(fw.is_subset(&hidden), "{ctx}: fw {fw:?} hidden {hidden:?}");
            }
            if (r, h) == (0.85, 0.0) {
                firewalled_by_seed.insert(fw);
            }
        }

        // With a per-role map: the firewalled counts are per role, the hidden
        // count is the total of the global draw, firewalled ones first.
        for (r, by_user, h) in [
            (0.7, 0.5, 0.2),
            (0.7, 0.5, 0.6),
            (0.4, 1.0, 0.3),
            (0.9, 0.0, 0.1),
        ] {
            let g = generate(|g| {
                g.simulation_seed = seed;
                g.reachable_fraction = r;
                g.reachable_by_role = Some(BTreeMap::from([("user".to_string(), by_user)]));
                g.hidden_fraction = h;
            });
            let (fw, hidden) = (g.firewalled(), g.hidden());
            let ctx = format!("seed {seed} r {r} user {by_user} h {h}");
            assert_in_pool(&ctx, &fw);
            assert_in_pool(&ctx, &hidden);
            assert_eq!(
                split(&fw),
                (
                    firewalled_count(r, N_RELAY),
                    firewalled_count(by_user, N_USER)
                ),
                "{ctx}: firewalled per role"
            );
            let k = firewalled_count(1.0 - h, N_RELAY) + firewalled_count(1.0 - h, N_USER);
            assert_eq!(hidden.len(), k, "{ctx}: hidden total");
            if k <= fw.len() {
                assert!(hidden.is_subset(&fw), "{ctx}: hidden {hidden:?} fw {fw:?}");
            } else {
                assert!(fw.is_subset(&hidden), "{ctx}: fw {fw:?} hidden {hidden:?}");
            }
        }
    }
    // The seed picks the nodes: six seeds do not all give one set.
    assert!(firewalled_by_seed.len() > 1, "the seed does not matter");

    // Same seed, same nodes.
    let again = |s: u64| generate(|g| g.simulation_seed = s).firewalled();
    assert_eq!(again(31337), again(31337));
}

// ---- run_sim.sh --reachable reaches the generator as `monerosim --reachable` ----

fn run_binary(extra: &[&str]) -> (std::process::Output, Option<Generated>) {
    let tmp = TempDir::new().unwrap();
    let out = tmp.path().join("out");
    let o = std::process::Command::new(env!("CARGO_BIN_EXE_monerosim"))
        .args(["--config", FIXTURE, "--output"])
        .arg(&out)
        .args(extra)
        .env("MONEROSIM_SHARED_DIR", tmp.path().join("shared"))
        .env("MONEROSIM_DAEMON_DATA_DIR", tmp.path().join("daemon"))
        .output()
        .expect("run monerosim");
    let doc = std::fs::read_to_string(out.join("shadow_agents.yaml"))
        .ok()
        .map(|t| serde_yaml::from_str(&t).unwrap());
    (o, doc.map(|doc| Generated { doc, _tmp: tmp }))
}

#[test]
fn reachable_flag_overrides_the_global_fraction_only() {
    // No flag: the fixture's 0.7 gives 5 relays.
    let (o, g) = run_binary(&[]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let fw = g.unwrap().firewalled();
    assert_eq!(split(&fw), (5, 6));

    // --reachable 0.0 replaces the global 0.7: every relay. The fixture's
    // reachable_by_role user 0.5 still wins for users.
    let (o, g) = run_binary(&["--reachable", "0.0"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let g = g.unwrap();
    let fw = g.firewalled();
    assert_eq!(split(&fw), (N_RELAY, 6));
    assert_in_pool("firewalled", &fw);
    assert_in_pool("hidden", &g.hidden());

    // --reachable 1.0: relays all reachable; users still firewalled by role.
    let (o, g) = run_binary(&["--reachable", "1.0"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    assert_eq!(split(&g.unwrap().firewalled()), (0, 6));
}

#[test]
fn reachable_flag_outside_zero_to_one_is_rejected() {
    for bad in ["1.5", "-0.1"] {
        // `=` form: clap reads a bare "-0.1" as a flag.
        let (o, _) = run_binary(&[&format!("--reachable={bad}")]);
        let e = String::from_utf8_lossy(&o.stderr);
        assert!(!o.status.success(), "{bad} accepted: {e}");
        assert!(
            e.contains("--reachable must be in [0.0, 1.0]"),
            "{bad}: {e}"
        );
    }
}
