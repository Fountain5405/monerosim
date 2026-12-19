//! Command-line overrides are validated like the config file: the checks run
//! again after `--turnover-*` is applied. Runs the real binary on
//! tests/fixtures/quickstart.yaml.

use std::process::{Command, Output};
use tempfile::TempDir;

fn run(extra: &[&str]) -> Output {
    let tmp = TempDir::new().unwrap();
    Command::new(env!("CARGO_BIN_EXE_monerosim"))
        .args(["--config", "tests/fixtures/quickstart.yaml", "--output"])
        .arg(tmp.path().join("out"))
        .args(extra)
        .env("MONEROSIM_SHARED_DIR", tmp.path().join("shared"))
        .env("MONEROSIM_DAEMON_DATA_DIR", tmp.path().join("daemon"))
        .output()
        .expect("run monerosim")
}

#[test]
fn a_zero_turnover_mean_from_the_command_line_is_rejected() {
    let o = run(&["--turnover-session", "0s"]);
    let e = String::from_utf8_lossy(&o.stderr);
    assert!(!o.status.success(), "must reject: {e}");
    assert!(
        e.contains("general.turnover.mean_session") && e.contains("> 0"),
        "{e}"
    );
}

#[test]
fn a_valid_turnover_override_still_generates() {
    let o = run(&["--turnover-session", "2h", "--turnover-downtime", "30m"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
}
