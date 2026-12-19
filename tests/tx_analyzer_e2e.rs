//! End-to-end test: run the `tx-analyzer` binary on a small committed run
//! (tests/fixtures/A/run: real log excerpts of miner-001, user-01 and user-02,
//! a registry with a fourth daemon that has no log and a script-only agent)
//! and pin the headline numbers.
//!
//! Hand values for the fixture's one transaction (aed06186..., created at
//! 02:33:07.886): first receipts at 02:33:08.086 (miner-001), 02:33:10.316
//! (user-01) and 02:33:12.276 (user-02), so it reached all three nodes
//! 4190 ms after the first one (the last duplicate relay, 02:33:13.536, would
//! make it 5450 ms); block 76 including it was first added at 02:34:51.964,
//! 104.078 s after creation.

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

fn fixture_run() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/A/run")
}

fn run(out_dir: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_tx-analyzer"))
        .current_dir(out_dir)
        .env_remove("MONEROSIM_RUN_DIR")
        .env_remove("MONEROSIM_SHARED_DIR")
        .env_remove("MONEROSIM_DAEMON_DATA_DIR")
        .env_remove("MONEROSIM_ARCHIVE_BASE")
        .arg("--no-cache")
        .arg("--run-dir")
        .arg(fixture_run())
        .arg("-o")
        .arg(out_dir.join("out"))
        .args(args)
        .output()
        .expect("run tx-analyzer")
}

fn stdout(o: &Output) -> String {
    String::from_utf8_lossy(&o.stdout).into_owned()
}

#[test]
fn full_pins_propagation_confirmation_and_node_set() {
    let tmp = tempfile::tempdir().unwrap();
    let o = run(tmp.path(), &["full"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));

    let report: serde_json::Value =
        serde_json::from_slice(&std::fs::read(tmp.path().join("out/full_report.json")).unwrap())
            .unwrap();
    let prop = &report["propagation_analysis"];
    let tx = &prop["per_tx_analysis"][0];

    // MEAS-1: first receipt per node, not the last duplicate relay
    assert!((prop["average_propagation_ms"].as_f64().unwrap() - 4190.0).abs() < 0.5);
    assert!((prop["median_propagation_ms"].as_f64().unwrap() - 4190.0).abs() < 0.5);
    assert!((tx["median_propagation_ms"].as_f64().unwrap() - 2230.0).abs() < 0.5);
    // MEAS-2: delay to the block that includes the tx, positive
    let delay = tx["confirmation_delay_sec"].as_f64().unwrap();
    assert!((delay - 104.078).abs() < 0.01, "delay {delay}");
    // MEAS-3: coverage over the nodes that have a log; relay-001 has none and
    // miner-distributor runs no daemon
    assert_eq!(tx["nodes_observed"], 3);
    assert_eq!(tx["total_nodes"], 3);
    assert!((tx["propagation_coverage"].as_f64().unwrap() - 1.0).abs() < 1e-9);

    let conn = &report["resilience_analysis"]["connectivity"];
    assert_eq!(conn["total_nodes"], 4);
    assert_eq!(conn["nodes_without_log"], serde_json::json!(["relay-001"]));
    assert_eq!(conn["isolated_nodes"], serde_json::json!([]));
    assert_eq!(
        report["resilience_analysis"]["partition_risk"]["connected_components"],
        1
    );
    assert_eq!(report["metadata"]["total_nodes"], 4);
}

#[test]
fn summary_counts_daemons_miners_and_labels_blocks() {
    let tmp = tempfile::tempdir().unwrap();
    let o = run(tmp.path(), &["summary"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let s = stdout(&o);
    assert!(s.contains("Agents: 5"), "{s}");
    assert!(s.contains("Daemon nodes: 4"), "{s}");
    assert!(s.contains("Miners: 1"), "{s}"); // miner-distributor is not a miner
    assert!(s.contains("Blocks with transactions: 1"), "{s}");
    assert!(s.contains("Chain height: 76"), "{s}");
    assert!(s.contains("Log data parsed: 3 nodes"), "{s}");
}

#[test]
fn network_graph_honours_expected_outbound_and_splits_durations() {
    let tmp = tempfile::tempdir().unwrap();
    let o = run(tmp.path(), &["network-graph", "--expected-outbound", "1"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let s = stdout(&o);
    assert!(s.contains("Validation (expected max outbound: 1)"), "{s}");
    // 6 connection endpoints are open at the end of the logs: 4 connections
    // (miner-001<->user-02 and user-01<->user-02 are logged at both ends, 2
    // each; the two endpoints to relay-001, which has no log, count once each,
    // B2-3); 12 endpoints closed earlier (measured separately)
    assert!(s.contains("Active connections: 4 (6 endpoints)"), "{s}");
    assert!(s.contains("Closed connections: 12 measured"), "{s}");
    assert!(s.contains("Still open: 4 connections"), "{s}");
    assert!(s.contains("No log (not analysed): relay-001"), "{s}");
    assert!(!s.contains("Isolated nodes"), "{s}");
    // times are relative to the simulation start, not hours since 1970
    assert!(s.contains("Final Network State (t=0h51m"), "{s}");
}

#[test]
fn network_graph_expected_outbound_defaults_to_12() {
    let tmp = tempfile::tempdir().unwrap();
    let o = run(tmp.path(), &["network-graph"]);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let s = stdout(&o);
    assert!(s.contains("Validation (expected max outbound: 12)"), "{s}");
    assert!(s.contains("Within limits: YES"), "{s}");
}

/// MEAS-10: a run whose logs were compressed must fail loudly, naming the
/// files, not report an empty network and exit 0.
#[test]
fn compressed_logs_exit_nonzero_naming_the_files() {
    let tmp = tempfile::tempdir().unwrap();
    let run_dir = tmp.path().join("run");
    let registry = run_dir.join("transaction_registry");
    std::fs::create_dir_all(&registry).unwrap();
    for f in [
        "agent_registry.json",
        "transactions.json",
        "blocks_with_transactions.json",
    ] {
        std::fs::copy(
            fixture_run().join("transaction_registry").join(f),
            registry.join(f),
        )
        .unwrap();
    }
    for node in ["miner-001", "user-01", "user-02"] {
        let d = run_dir.join(format!("daemon_logs/monero-{node}"));
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("bitmonero.log.gz"), [0x1f, 0x8b, 8, 0]).unwrap();
    }
    let o = Command::new(env!("CARGO_BIN_EXE_tx-analyzer"))
        .current_dir(tmp.path())
        .env_remove("MONEROSIM_RUN_DIR")
        .env_remove("MONEROSIM_SHARED_DIR")
        .env_remove("MONEROSIM_DAEMON_DATA_DIR")
        .args(["--no-cache", "--run-dir"])
        .arg(&run_dir)
        .arg("-o")
        .arg(tmp.path().join("out"))
        .arg("summary")
        .output()
        .unwrap();
    assert!(!o.status.success());
    let err = String::from_utf8_lossy(&o.stderr);
    assert!(err.contains("monero-user-01/bitmonero.log.gz"), "{err}");
}

fn copy_dir(from: &Path, to: &Path) {
    std::fs::create_dir_all(to).unwrap();
    for e in std::fs::read_dir(from).unwrap().flatten() {
        let dest = to.join(e.file_name());
        if e.path().is_dir() {
            copy_dir(&e.path(), &dest);
        } else {
            std::fs::copy(e.path(), dest).unwrap();
        }
    }
}

/// RUN-1: `--data-dir <run>/shadow.data` without `--run-dir` analyses that
/// run, not the newest one. The archive base here is empty, so a fallback to
/// "the newest run" cannot succeed, while the data dir's parent is a run dir.
#[test]
fn data_dir_inside_a_run_selects_that_run() {
    let tmp = tempfile::tempdir().unwrap();
    let run = tmp.path().join("20261218_000000_picked");
    copy_dir(&fixture_run(), &run);
    std::fs::create_dir_all(run.join("shadow_output")).unwrap();
    std::fs::create_dir_all(run.join("shadow.data")).unwrap();
    let empty_base = tmp.path().join("archived_runs");
    std::fs::create_dir_all(&empty_base).unwrap();
    let o = Command::new(env!("CARGO_BIN_EXE_tx-analyzer"))
        .current_dir(tmp.path())
        .env_remove("MONEROSIM_RUN_DIR")
        .env_remove("MONEROSIM_SHARED_DIR")
        .env_remove("MONEROSIM_DAEMON_DATA_DIR")
        .env("MONEROSIM_ARCHIVE_BASE", &empty_base)
        .arg("--no-cache")
        .arg("--data-dir")
        .arg(run.join("shadow.data"))
        .arg("-o")
        .arg(tmp.path().join("out"))
        .arg("summary")
        .output()
        .unwrap();
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    let s = stdout(&o);
    assert!(
        s.contains("20261218_000000_picked/transaction_registry"),
        "{s}"
    );
    assert!(s.contains("Log data parsed: 3 nodes"), "{s}");
}

/// RUN-1: a `--data-dir` that is not inside a run directory must not silently
/// fall back to the newest run.
#[test]
fn data_dir_outside_a_run_refuses_the_newest_run_fallback() {
    let tmp = tempfile::tempdir().unwrap();
    // a newest run exists under the archive base
    let base = tmp.path().join("archived_runs");
    copy_dir(&fixture_run(), &base.join("20261218_999999_newest"));
    std::fs::create_dir_all(base.join("20261218_999999_newest/shadow_output")).unwrap();
    let stray = tmp.path().join("elsewhere/shadow.data");
    std::fs::create_dir_all(&stray).unwrap();
    let o = Command::new(env!("CARGO_BIN_EXE_tx-analyzer"))
        .current_dir(tmp.path())
        .env_remove("MONEROSIM_RUN_DIR")
        .env_remove("MONEROSIM_SHARED_DIR")
        .env_remove("MONEROSIM_DAEMON_DATA_DIR")
        .env("MONEROSIM_ARCHIVE_BASE", &base)
        .arg("--no-cache")
        .arg("--data-dir")
        .arg(&stray)
        .arg("-o")
        .arg(tmp.path().join("out"))
        .arg("summary")
        .output()
        .unwrap();
    assert!(!o.status.success());
    let err = String::from_utf8_lossy(&o.stderr);
    assert!(err.contains("--run-dir"), "{err}");
}

/// RUN-1: the wizard's "Rust analysis" passes the selected run's --run-dir.
#[test]
fn wizard_passes_the_selected_run_dir() {
    let sh = std::fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join("start_here.sh"))
        .unwrap();
    assert!(
        sh.contains(r#"local -a args=(--run-dir "$target" --data-dir "$data_dir""#),
        "start_here.sh must pass --run-dir \"$target\" to tx-analyzer"
    );
}

/// B2-1: an explicit `--run-dir` that does not resolve is a hard error naming
/// the path. It must not fall back to the newest run (here: $MONEROSIM_RUN_DIR
/// and an archive base that would both resolve).
#[test]
fn a_mistyped_run_dir_is_an_error_not_the_newest_run() {
    let tmp = tempfile::tempdir().unwrap();
    let base = tmp.path().join("archived_runs");
    let newest = base.join("20261218_999999_newest");
    copy_dir(&fixture_run(), &newest);
    std::fs::create_dir_all(newest.join("shadow_output")).unwrap();
    let typo = base.join("20261218_999999_newesX");
    for env_run in [None, Some(&newest)] {
        let mut c = Command::new(env!("CARGO_BIN_EXE_tx-analyzer"));
        c.current_dir(tmp.path())
            .env_remove("MONEROSIM_RUN_DIR")
            .env_remove("MONEROSIM_SHARED_DIR")
            .env_remove("MONEROSIM_DAEMON_DATA_DIR")
            .env("MONEROSIM_ARCHIVE_BASE", &base);
        if let Some(r) = env_run {
            c.env("MONEROSIM_RUN_DIR", r);
        }
        let o = c
            .arg("--no-cache")
            .arg("--run-dir")
            .arg(&typo)
            .arg("-o")
            .arg(tmp.path().join("out"))
            .arg("summary")
            .output()
            .unwrap();
        let err = String::from_utf8_lossy(&o.stderr);
        assert!(!o.status.success(), "must fail: {}{err}", stdout(&o));
        assert!(err.contains("20261218_999999_newesX"), "names the path: {err}");
        assert!(!stdout(&o).contains("Log data parsed"), "analysed a run");
    }
}

fn cached_run(cwd: &Path, run: &Path, env_run: bool) -> Output {
    let mut c = Command::new(env!("CARGO_BIN_EXE_tx-analyzer"));
    c.current_dir(cwd)
        .env_remove("MONEROSIM_RUN_DIR")
        .env_remove("MONEROSIM_SHARED_DIR")
        .env_remove("MONEROSIM_DAEMON_DATA_DIR")
        .env_remove("MONEROSIM_ARCHIVE_BASE");
    if env_run {
        c.env("MONEROSIM_RUN_DIR", run);
    } else {
        c.arg("--run-dir").arg(run);
    }
    c.arg("-o")
        .arg(cwd.join("out"))
        .arg("summary")
        .output()
        .unwrap()
}

fn cache_files(dir: &Path) -> Vec<PathBuf> {
    let mut v: Vec<PathBuf> = std::fs::read_dir(dir)
        .map(|r| r.flatten().map(|e| e.path()).collect())
        .unwrap_or_default();
    v.retain(|p| {
        p.file_name()
            .is_some_and(|n| n.to_string_lossy().starts_with("parsed_logs"))
    });
    v
}

/// P-4: the parse cache is written to the run that was analysed, not to
/// ./shadow.data of the working directory, when the run comes from
/// $MONEROSIM_RUN_DIR; and a cache built for run A is never served for run B.
#[test]
fn the_parse_cache_belongs_to_its_run() {
    let tmp = tempfile::tempdir().unwrap();
    let a = tmp.path().join("20261218_000001_a");
    let b = tmp.path().join("20261218_000002_b");
    for r in [&a, &b] {
        copy_dir(&fixture_run(), r);
        std::fs::create_dir_all(r.join("shadow_output")).unwrap();
    }
    let cwd = tmp.path().join("cwd");
    std::fs::create_dir_all(&cwd).unwrap();

    // run A from the environment: the cache lands in A, not in cwd
    let o = cached_run(&cwd, &a, true);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    assert!(stdout(&o).contains("Log data parsed: 3 nodes"));
    assert!(!cwd.join("shadow.data").exists(), "cache written to cwd");
    let a_cache: Vec<PathBuf> = cache_files(&a)
        .into_iter()
        .chain(cache_files(&a.join("shadow.data")))
        .collect();
    assert_eq!(a_cache.len(), 1, "cache in the analysed run: {a_cache:?}");

    // B has one daemon log fewer; plant A's cache where B would look for its
    // own (newer than B's logs, so a freshness check on mtime alone accepts it)
    std::fs::remove_dir_all(b.join("daemon_logs/monero-user-02")).unwrap();
    for dest in [b.clone(), b.join("shadow.data"), cwd.join("shadow.data")] {
        std::fs::create_dir_all(&dest).unwrap();
        std::fs::copy(&a_cache[0], dest.join(a_cache[0].file_name().unwrap())).unwrap();
    }
    let o = cached_run(&cwd, &b, false);
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    assert!(
        stdout(&o).contains("Log data parsed: 2 nodes"),
        "served A's cache for B: {}",
        stdout(&o)
    );
}
