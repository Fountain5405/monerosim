//! Daemon stdout handling: by default every daemon launches through a generated
//! stdout-discarding wrapper; `daemon_stdout: keep` launches the binary directly.

use monerosim::config::DaemonStdout;
use monerosim::process::daemon_launch::QUIET_WRAPPER_BODY;
use monerosim::{config_loader, orchestrator};
use std::path::Path;
use tempfile::TempDir;

/// Generate the quickstart fixture; returns the tempdir and every process entry.
fn generate(mode: DaemonStdout) -> (TempDir, Vec<serde_yaml::Value>) {
    generate_fixture("quickstart", mode)
}

/// Same, for `tests/fixtures/<fixture>.yaml`.
fn generate_fixture(fixture: &str, mode: DaemonStdout) -> (TempDir, Vec<serde_yaml::Value>) {
    let (tmp, hosts) = generate_by_host(fixture, mode);
    (tmp, hosts.into_iter().flat_map(|(_, p)| p).collect())
}

fn generate_by_host(
    fixture: &str,
    mode: DaemonStdout,
) -> (TempDir, Vec<(String, Vec<serde_yaml::Value>)>) {
    let tmp = TempDir::new().unwrap();
    let output_yaml = tmp.path().join("shadow_agents.yaml");
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();

    let mut config = config_loader::load_config(Path::new(&format!("tests/fixtures/{fixture}.yaml")))
        .expect("fixture loads");
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    config.general.daemon_stdout = mode;

    orchestrator::generate_agent_shadow_config(&config, &output_yaml)
        .expect("orchestrator generates");

    let doc: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    let mut hosts = Vec::new();
    for (name, host) in doc["hosts"].as_mapping().unwrap() {
        let procs = host["processes"].as_sequence().unwrap().clone();
        hosts.push((name.as_str().unwrap().to_string(), procs));
    }
    (tmp, hosts)
}

fn path_of(p: &serde_yaml::Value) -> &str {
    p["path"].as_str().unwrap()
}

/// First element of a list-form `args`, or "" when args is a string.
fn arg0(p: &serde_yaml::Value) -> &str {
    p["args"]
        .as_sequence()
        .and_then(|a| a.first())
        .and_then(|v| v.as_str())
        .unwrap_or("")
}

#[test]
fn discard_by_default_wraps_every_daemon() {
    let (tmp, procs) = generate(DaemonStdout::Discard);
    let wrapped: Vec<_> = procs
        .iter()
        .filter(|p| arg0(p).ends_with("/monerod"))
        .collect();
    assert!(!wrapped.is_empty(), "fixture has daemons");
    for p in &wrapped {
        assert!(path_of(p).ends_with("/monerod-quiet"), "{}", path_of(p));
    }
    assert!(
        !procs.iter().any(|p| path_of(p).ends_with("/monerod")),
        "no daemon launches directly"
    );
    let body = std::fs::read_to_string(tmp.path().join("scripts/monerod-quiet")).unwrap();
    assert_eq!(body, QUIET_WRAPPER_BODY);
    assert!(procs
        .iter()
        .any(|p| path_of(p).ends_with("monero-wallet-rpc")));
    assert!(!procs
        .iter()
        .filter(|p| path_of(p).ends_with("monero-wallet-rpc") || path_of(p).ends_with("bash"))
        .any(|p| arg0(p).ends_with("-quiet")));
}

#[test]
fn keep_launches_daemons_directly() {
    let (tmp, procs) = generate(DaemonStdout::Keep);
    assert!(!procs.iter().any(|p| path_of(p).ends_with("-quiet")));
    assert!(procs.iter().any(|p| path_of(p).ends_with("/monerod")));
    let quiet: Vec<_> = std::fs::read_dir(tmp.path().join("scripts"))
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().to_string())
        .filter(|n| n.ends_with("-quiet"))
        .collect();
    assert!(quiet.is_empty(), "{quiet:?}");
}

/// Shared checks for restarting daemons: every daemon launches through the
/// wrapper, nothing launches a daemon binary directly, and a non-final
/// session keeps its `shutdown_time`. Returns, per host, the wrapped processes.
fn wrapped_by_host(fixture: &str) -> Vec<(String, Vec<serde_yaml::Value>)> {
    let (_tmp, hosts) = generate_by_host(fixture, DaemonStdout::Discard);
    let mut out = Vec::new();
    for (name, procs) in hosts {
        let wrapped: Vec<_> = procs
            .iter()
            .filter(|p| {
                let a = arg0(p);
                a.ends_with("/monerod") || a.ends_with("/monerod-sim") || a.ends_with("/monerod-hf")
            })
            .cloned()
            .collect();
        for p in &wrapped {
            assert!(path_of(p).ends_with("-quiet"), "{name}: {}", path_of(p));
        }
        for p in &procs {
            let path = path_of(p);
            assert!(
                !(path.ends_with("/monerod")
                    || path.ends_with("/monerod-sim")
                    || path.ends_with("/monerod-hf")),
                "{name} launches {path} directly"
            );
        }
        out.push((name, wrapped));
    }
    out
}

#[test]
fn discard_wraps_every_phase_daemon() {
    let hosts = wrapped_by_host("daemon_phases");
    let phased = &hosts.iter().find(|(n, _)| n == "relay-001").expect("relay-001 host").1;
    assert_eq!(phased.len(), 3, "one wrapped process per phase");
    assert!(phased.iter().any(|p| p.get("shutdown_time").is_some()));
}

#[test]
fn discard_wraps_every_turnover_session() {
    let hosts = wrapped_by_host("daemon_turnover");
    assert!(
        hosts.iter().any(|(_, w)| w.len() > 1),
        "some relay gets more than one session"
    );
    assert!(hosts
        .iter()
        .flat_map(|(_, w)| w)
        .any(|p| p.get("shutdown_time").is_some()));
}
