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

// ---- --summary, --daemon-stdout and --daemon-data-dir (run_sim.sh passes its
// overrides as flags instead of rewriting the config through Python) ----

const QUICKSTART: &str = "tests/fixtures/quickstart.yaml";

/// Run the binary with `args` and the three paths pointed into `tmp`.
fn run_in(tmp: &TempDir, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_monerosim"))
        .args(args)
        .env("MONEROSIM_SHARED_DIR", tmp.path().join("shared"))
        .env("MONEROSIM_DAEMON_DATA_DIR", tmp.path().join("daemon"))
        .output()
        .expect("run monerosim")
}

#[test]
fn summary_is_one_line_and_touches_nothing() {
    let tmp = TempDir::new().unwrap();
    let out = tmp.path().join("out");
    let o = run_in(&tmp, &["--config", QUICKSTART, "--output", out.to_str().unwrap(), "--summary"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    // total miners users relays fallback-seeds parallelism stop_time
    assert_eq!(String::from_utf8_lossy(&o.stdout), "11 5 3 1 6 0 6h\n");
    for p in ["out", "shared", "daemon"] {
        assert!(!tmp.path().join(p).exists(), "--summary created {p}");
    }
}

#[test]
fn summary_reads_yaml_one_point_two_booleans() {
    // `off` unquoted: PyYAML turns it into False; the generator keeps the string.
    let tmp = TempDir::new().unwrap();
    let cfg = tmp.path().join("off.yaml");
    let text = std::fs::read_to_string(QUICKSTART)
        .unwrap()
        .replace("general:\n", "general:\n  fallback_seeds: off\n");
    std::fs::write(&cfg, text).unwrap();
    let o = run_in(&tmp, &["--config", cfg.to_str().unwrap(), "--summary"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    assert_eq!(String::from_utf8_lossy(&o.stdout), "11 5 3 1 0 0 6h\n");
}

#[test]
fn summary_of_an_invalid_config_fails_with_the_reason() {
    let tmp = TempDir::new().unwrap();
    let cfg = tmp.path().join("bad.yaml");
    std::fs::write(&cfg, "general:\n  stop_time: 1h\n  bogus_key: 1\nagents: {}\n").unwrap();
    let o = run_in(&tmp, &["--config", cfg.to_str().unwrap(), "--summary"]);
    assert!(!o.status.success());
    assert!(String::from_utf8_lossy(&o.stderr).contains("bogus_key"));
}

/// Generate `config` (plus `extra` flags) and return shadow_agents.yaml.
fn generate_text(config: &str, extra: &[&str]) -> String {
    let tmp = TempDir::new().unwrap();
    let out = tmp.path().join("out");
    let mut args = vec!["--config", config, "--output", out.to_str().unwrap()];
    args.extend_from_slice(extra);
    let o = run_in(&tmp, &args);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    // Per-run temp paths differ between two generations; compare without them.
    std::fs::read_to_string(out.join("shadow_agents.yaml"))
        .unwrap()
        .replace(tmp.path().to_str().unwrap(), "TMP")
}

/// quickstart with `general.<key>: <value>` set (what run_sim.sh's Python rewrite produced).
fn quickstart_with(tmp: &TempDir, line: &str) -> String {
    let cfg = tmp.path().join("rewritten.yaml");
    let text = std::fs::read_to_string(QUICKSTART)
        .unwrap()
        .replace("general:\n", &format!("general:\n  {line}\n"));
    std::fs::write(&cfg, text).unwrap();
    cfg.to_str().unwrap().to_string()
}

#[test]
fn daemon_stdout_flag_equals_the_config_key() {
    let keep_dir = TempDir::new().unwrap();
    for mode in ["keep", "discard"] {
        let cfg = quickstart_with(&keep_dir, &format!("daemon_stdout: {mode}"));
        assert_eq!(
            generate_text(QUICKSTART, &["--daemon-stdout", mode]),
            generate_text(&cfg, &[]),
            "--daemon-stdout {mode}"
        );
    }
}

#[test]
fn daemon_stdout_flag_beats_the_config() {
    let d = TempDir::new().unwrap();
    let cfg = quickstart_with(&d, "daemon_stdout: keep");
    assert_eq!(
        generate_text(&cfg, &["--daemon-stdout", "discard"]),
        generate_text(QUICKSTART, &[]),
        "the flag must win over general.daemon_stdout"
    );
}

#[test]
fn daemon_stdout_flag_rejects_other_values() {
    let tmp = TempDir::new().unwrap();
    let o = run_in(&tmp, &["--config", QUICKSTART, "--daemon-stdout", "quiet"]);
    assert!(!o.status.success());
}

#[test]
fn daemon_data_dir_flag_beats_the_config() {
    let d = TempDir::new().unwrap();
    let dd = d.path().join("ramdisk");
    let pinned = quickstart_with(&d, "daemon_data_dir: /pinned/elsewhere");
    let via_flag = generate_text(&pinned, &["--daemon-data-dir", dd.to_str().unwrap()]);
    let via_key = generate_text(
        &quickstart_with(&d, &format!("daemon_data_dir: {}", dd.display())),
        &[],
    );
    assert_eq!(via_flag, via_key);
    assert!(via_flag.contains(&format!("{}/monero-", dd.display())), "{via_flag}");
    assert!(!via_flag.contains("/pinned/elsewhere"));
}
