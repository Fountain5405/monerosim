//! The generator's pre-run cleanup must only delete what it wrote itself:
//! entries it generates in `--output`, a `general.shared_dir` it marked, and
//! `monero-<agent id>` under `general.daemon_data_dir`. Anything else makes it
//! fail before touching the disk. Runs the real binary (tests/fixtures/quickstart.yaml).

use std::fs;
use std::path::Path;
use std::process::{Command, Output};
use tempfile::TempDir;

/// Run the monerosim binary against the quickstart fixture with its shared
/// and daemon-data dirs pinned inside `base`.
fn run(base: &Path, output: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_monerosim"))
        .args(["--config", "tests/fixtures/quickstart.yaml", "--output"])
        .arg(output)
        .env("MONEROSIM_SHARED_DIR", base.join("shared"))
        .env("MONEROSIM_DAEMON_DATA_DIR", base.join("daemon"))
        .output()
        .expect("run monerosim")
}

fn stderr(o: &Output) -> String {
    String::from_utf8_lossy(&o.stderr).to_string()
}

/// The run must fail and say which directory and which entry caused it.
fn assert_refused(o: &Output, dir: &Path, entry: &str) {
    assert!(!o.status.success(), "generator must refuse: {}", stderr(o));
    let e = stderr(o);
    assert!(e.contains(&dir.display().to_string()), "names dir: {e}");
    assert!(e.contains(entry), "names entry: {e}");
    assert!(e.contains("new or empty"), "says what to do: {e}");
}

#[test]
fn yaml_form_refuses_dir_with_unrelated_file() {
    let tmp = TempDir::new().unwrap();
    let victim = tmp.path().join("victim");
    fs::create_dir_all(victim.join("sub")).unwrap();
    fs::write(victim.join("notes.txt"), "precious").unwrap();
    fs::write(victim.join("sub/data.csv"), "precious").unwrap();

    let o = run(tmp.path(), &victim.join("out.yaml"));
    assert!(!o.status.success(), "must refuse: {}", stderr(&o));
    let e = stderr(&o);
    assert!(e.contains(&victim.display().to_string()), "names dir: {e}");
    assert!(
        e.contains("notes.txt") || e.contains("sub"),
        "names an entry: {e}"
    );
    assert!(e.contains("new or empty"), "says what to do: {e}");
    assert_eq!(
        fs::read_to_string(victim.join("notes.txt")).unwrap(),
        "precious"
    );
    assert_eq!(
        fs::read_to_string(victim.join("sub/data.csv")).unwrap(),
        "precious"
    );
    assert!(!victim.join("out.yaml").exists());
    assert!(
        !tmp.path().join("shared").exists(),
        "nothing written before the refusal"
    );
}

#[test]
fn dir_form_refuses_dir_with_unrelated_file() {
    let tmp = TempDir::new().unwrap();
    let out = tmp.path().join("out");
    fs::create_dir_all(&out).unwrap();
    fs::write(out.join("notes.txt"), "precious").unwrap();

    let o = run(tmp.path(), &out);
    assert_refused(&o, &out, "notes.txt");
    assert_eq!(
        fs::read_to_string(out.join("notes.txt")).unwrap(),
        "precious"
    );
    assert!(!out.join("shadow_agents.yaml").exists());
}

#[test]
fn regenerating_into_the_same_output_succeeds() {
    for form in ["dir", "yaml"] {
        let tmp = TempDir::new().unwrap();
        let out = tmp.path().join("out");
        let target = if form == "dir" {
            out.clone()
        } else {
            out.join("my_config.yaml")
        };
        for pass in 0..2 {
            let o = run(tmp.path(), &target);
            assert!(o.status.success(), "{form} pass {pass}: {}", stderr(&o));
        }
        let cfg = if form == "dir" {
            out.join("shadow_agents.yaml")
        } else {
            target
        };
        assert!(cfg.is_file());
        assert!(out.join("scripts").is_dir());
        assert!(out.join("topology.gml").is_file());
    }
}

#[test]
fn shared_dir_without_marker_is_refused() {
    let tmp = TempDir::new().unwrap();
    let shared = tmp.path().join("shared");
    fs::create_dir_all(&shared).unwrap();
    fs::write(shared.join("mine.txt"), "precious").unwrap();
    let out = tmp.path().join("out");

    let o = run(tmp.path(), &out);
    assert!(!o.status.success(), "must refuse: {}", stderr(&o));
    assert!(
        stderr(&o).contains(&shared.display().to_string()),
        "names dir"
    );
    assert_eq!(
        fs::read_to_string(shared.join("mine.txt")).unwrap(),
        "precious"
    );
    assert!(
        !out.exists(),
        "nothing written or deleted before the refusal"
    );
}

#[test]
fn shared_dir_gets_a_marker_and_is_reusable() {
    let tmp = TempDir::new().unwrap();
    fs::create_dir_all(tmp.path().join("shared")).unwrap(); // empty: fine
    let out = tmp.path().join("out");
    for pass in 0..2 {
        let o = run(tmp.path(), &out);
        assert!(o.status.success(), "pass {pass}: {}", stderr(&o));
        assert!(tmp.path().join("shared/.monerosim_shared_dir").is_file());
        assert!(tmp.path().join("shared/agent_registry.json").is_file());
    }
}

#[test]
fn daemon_data_cleanup_only_removes_agent_dirs() {
    let tmp = TempDir::new().unwrap();
    let daemon = tmp.path().join("daemon");
    fs::create_dir_all(daemon.join("monero-not-an-agent")).unwrap();
    fs::write(daemon.join("monero-not-an-agent/keep.txt"), "precious").unwrap();
    fs::create_dir_all(daemon.join("monero-miner-001")).unwrap();
    fs::write(daemon.join("monero-miner-001/stale.txt"), "stale").unwrap();

    let o = run(tmp.path(), &tmp.path().join("out"));
    assert!(o.status.success(), "{}", stderr(&o));
    assert!(daemon.join("monero-not-an-agent/keep.txt").is_file());
    assert!(!daemon.join("monero-miner-001").exists());
}
