//! Daemon stdout handling: by default every daemon launches through a generated
//! stdout-discarding wrapper; `daemon_stdout: keep` launches the binary directly.

use monerosim::config::DaemonStdout;
use monerosim::process::daemon_launch::QUIET_WRAPPER_BODY;
use monerosim::{config_loader, orchestrator};
use std::path::Path;
use tempfile::TempDir;

/// Generate the quickstart fixture; returns the tempdir and every process entry.
fn generate(mode: DaemonStdout) -> (TempDir, Vec<serde_yaml::Value>) {
    let tmp = TempDir::new().unwrap();
    let output_yaml = tmp.path().join("shadow_agents.yaml");
    let shared_dir = tmp.path().join("shared");
    std::fs::create_dir_all(&shared_dir).unwrap();
    std::fs::create_dir_all(tmp.path().join("scripts")).unwrap();

    let mut config = config_loader::load_config(Path::new("tests/fixtures/quickstart.yaml"))
        .expect("quickstart fixture loads");
    config.general.shared_dir = shared_dir.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    config.general.daemon_stdout = mode;

    orchestrator::generate_agent_shadow_config(&config, &output_yaml)
        .expect("orchestrator generates");

    let doc: serde_yaml::Value =
        serde_yaml::from_str(&std::fs::read_to_string(&output_yaml).unwrap()).unwrap();
    let mut procs = Vec::new();
    for (_, host) in doc["hosts"].as_mapping().unwrap() {
        for p in host["processes"].as_sequence().unwrap() {
            procs.push(p.clone());
        }
    }
    (tmp, procs)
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
