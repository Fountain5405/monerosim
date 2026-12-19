//! Generated Python wrappers: `general.python_venv` / per-agent `python_venv`
//! (which interpreter and PYTHONPATH each wrapper gets), and the simulation
//! monitor's `--stop-time`.
use monerosim::{config_loader, orchestrator};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use tempfile::TempDir;

/// A directory with an executable `bin/python3`.
fn fake_venv(root: &Path, name: &str) -> PathBuf {
    let bin = root.join(name).join("bin");
    std::fs::create_dir_all(&bin).unwrap();
    let py = bin.join("python3");
    std::fs::write(&py, "#!/bin/sh\n").unwrap();
    std::fs::set_permissions(&py, std::fs::Permissions::from_mode(0o755)).unwrap();
    root.join(name)
}

/// One of every Python host the generator emits: DNS server, user and mining
/// agents, miner distributor, simulation monitor and a pure script agent.
fn yaml(general_extra: &str, user_extra: &str, monitor_extra: &str) -> String {
    format!(
        "\
general:
  stop_time: 10m
  simulation_seed: 12345
  enable_dns_server: true
{general_extra}network:
  path: gml_processing/1200_nodes_caida_with_loops.gml
  peer_mode: Dynamic
agents:
  miner-001:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.autonomous_miner
    start_time: 0s
    hashrate: 100
  user-001:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.regular_user
    start_time: 300s
{user_extra}  miner-distributor:
    script: agents.miner_distributor
    wait_time: 120
  simulation-monitor:
    script: agents.simulation_monitor
{monitor_extra}  fake-001:
    script: agents.eclipse_fakepeer
    start_time: 60s
"
    )
}

/// Generate; return the scripts dir (kept alive by the TempDir) or the error.
fn generate(yaml: &str) -> Result<(TempDir, PathBuf), String> {
    std::env::set_var("MONEROSIM_SKIP_SIM_BINARY_CHECK", "1");
    let tmp = TempDir::new().unwrap();
    let config_path = tmp.path().join("config.yaml");
    std::fs::write(&config_path, yaml).unwrap();
    let out = tmp.path().join("out").join("shadow_agents.yaml");
    let shared = tmp.path().join("shared");
    std::fs::create_dir_all(&shared).unwrap();
    std::fs::create_dir_all(out.parent().unwrap()).unwrap();
    let mut config = config_loader::load_config(&config_path).map_err(|e| format!("{e:?}"))?;
    config.general.shared_dir = shared.to_string_lossy().to_string();
    config.general.daemon_data_dir = "/tmp".to_string();
    orchestrator::generate_agent_shadow_config(&config, &out).map_err(|e| format!("{e:?}"))?;
    let scripts = out.parent().unwrap().join("scripts");
    Ok((tmp, scripts))
}

/// (exec line, PYTHONPATH line) of a wrapper.
fn lines(scripts: &Path, wrapper: &str) -> (String, String) {
    let text =
        std::fs::read_to_string(scripts.join(wrapper)).unwrap_or_else(|e| panic!("{wrapper}: {e}"));
    let find = |prefix: &str| {
        text.lines()
            .find(|l| l.starts_with(prefix))
            .unwrap_or_else(|| panic!("{wrapper} has no {prefix} line:\n{text}"))
            .to_string()
    };
    (find("exec "), find("export PYTHONPATH="))
}

const WRAPPERS: [&str; 7] = [
    "dns_server_wrapper.sh",
    "agent_miner-001_wrapper.sh",
    "mining_agent_miner-001_wrapper.sh",
    "agent_user-001_wrapper.sh",
    "miner-distributor_wrapper.sh",
    "simulation-monitor_wrapper.sh",
    "fake-001_wrapper.sh",
];

#[test]
fn unset_keeps_the_repo_wrapper() {
    let (_tmp, scripts) = generate(&yaml("", "", "")).expect("generates");
    for w in WRAPPERS {
        let (exec, pp) = lines(&scripts, w);
        assert!(exec.starts_with("exec python3 "), "{w}: {exec}");
        // repo dir, then the repo venv's site-packages
        assert!(
            pp.contains(":") && pp.contains("site-packages"),
            "{w}: {pp}"
        );
    }
}

#[test]
fn general_key_applies_to_every_python_host() {
    let tmp = TempDir::new().unwrap();
    let venv = fake_venv(tmp.path(), "envs/general");
    let g = format!("  python_venv: {}\n", venv.display());
    let (_t, scripts) = generate(&yaml(&g, "", "")).expect("generates");
    for w in WRAPPERS {
        let (exec, pp) = lines(&scripts, w);
        let want = format!("exec {}/bin/python3 ", venv.display());
        assert!(exec.starts_with(&want), "{w}: {exec}");
        // only the repo dir: no site-packages of the repo venv
        assert!(
            !pp.contains(':') && !pp.contains("site-packages"),
            "{w}: {pp}"
        );
    }
}

#[test]
fn agent_key_overrides_general_for_that_agent_only() {
    let tmp = TempDir::new().unwrap();
    let general = fake_venv(tmp.path(), "envs/general");
    let own = fake_venv(tmp.path(), "envs/own");
    let g = format!("  python_venv: {}\n", general.display());
    let u = format!("    python_venv: {}\n", own.display());
    let m = format!("    python_venv: {}\n", own.display());
    let (_t, scripts) = generate(&yaml(&g, &u, &m)).expect("generates");

    let own_py = format!("exec {}/bin/python3 ", own.display());
    let gen_py = format!("exec {}/bin/python3 ", general.display());
    for w in ["agent_user-001_wrapper.sh", "simulation-monitor_wrapper.sh"] {
        assert!(lines(&scripts, w).0.starts_with(&own_py), "{w}");
    }
    for w in [
        "agent_miner-001_wrapper.sh",
        "dns_server_wrapper.sh",
        "fake-001_wrapper.sh",
    ] {
        assert!(lines(&scripts, w).0.starts_with(&gen_py), "{w}");
    }
}

#[test]
fn per_agent_key_alone_leaves_other_agents_default() {
    let tmp = TempDir::new().unwrap();
    let own = fake_venv(tmp.path(), "envs/own");
    let u = format!("    python_venv: {}\n", own.display());
    let (_t, scripts) = generate(&yaml("", &u, "")).expect("generates");
    assert!(lines(&scripts, "agent_user-001_wrapper.sh")
        .0
        .starts_with(&format!("exec {}/bin/python3 ", own.display())));
    assert!(lines(&scripts, "agent_miner-001_wrapper.sh")
        .0
        .starts_with("exec python3 "));
}

#[test]
fn missing_interpreter_is_an_error_naming_the_key() {
    let tmp = TempDir::new().unwrap();
    let empty = tmp.path().join("no_venv_here");
    std::fs::create_dir_all(&empty).unwrap();

    let g = format!("  python_venv: {}\n", empty.display());
    let err = generate(&yaml(&g, "", "")).err().expect("must fail");
    assert!(err.contains("general.python_venv"), "{err}");
    assert!(err.contains("bin/python3"), "{err}");

    let u = format!("    python_venv: {}\n", empty.display());
    let err = generate(&yaml("", &u, "")).err().expect("must fail");
    assert!(err.contains("agents.user-001.python_venv"), "{err}");

    let m = format!("    python_venv: {}\n", empty.display());
    let err = generate(&yaml("", "", &m)).err().expect("must fail");
    assert!(
        err.contains("agents.simulation-monitor.python_venv"),
        "{err}"
    );
}

/// MEAS-13: the monitor is told the real stop time (in seconds) so it can poll
/// once more before Shadow stops it; no other wrapper gets the flag.
#[test]
fn monitor_gets_the_stop_time_in_seconds() {
    let (_tmp, scripts) = generate(&yaml("", "", "")).expect("generates"); // stop_time: 10m
    let (exec, _) = lines(&scripts, "simulation-monitor_wrapper.sh");
    let words = exec.split_whitespace().collect::<Vec<_>>();
    let at = words.iter().position(|w| *w == "--stop-time").expect(&exec);
    assert_eq!(words[at + 1], "600", "{exec}");
    for w in WRAPPERS
        .iter()
        .filter(|w| **w != "simulation-monitor_wrapper.sh")
    {
        assert!(!lines(&scripts, w).0.contains("--stop-time"), "{w}");
    }
}
