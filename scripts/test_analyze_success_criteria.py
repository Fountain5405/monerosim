"""Run-directory path resolution for analyze_success_criteria.py."""
from pathlib import Path

from scripts.analyze_success_criteria import resolve_run_paths


def _run(tmp_path):
    run = tmp_path / "20260904_120000_a"
    (run / "shadow.data" / "hosts").mkdir(parents=True)
    return run


def test_archived_daemon_logs_preferred(tmp_path):
    run = _run(tmp_path)
    (run / "daemon_logs").mkdir()
    log_dir, shadow, out = resolve_run_paths(run)
    assert (log_dir, shadow, out) == (run / "daemon_logs", run / "shadow.data", run / "analysis_output")


def test_live_namespace_from_run_env(tmp_path):
    run = _run(tmp_path)
    live = tmp_path / "ns"
    (live / "monero-miner-001").mkdir(parents=True)
    (live / "monero-miner-001" / "bitmonero.log").write_text("x")
    (run / "shadow_output").mkdir()
    (run / "shadow_output" / "run_env.sh").write_text(f'MONEROSIM_DAEMON_DATA_DIR="{live}"\n')
    assert resolve_run_paths(run)[0] == live


def test_falls_back_to_hosts_dir(tmp_path):
    run = _run(tmp_path)
    assert resolve_run_paths(run)[0] == run / "shadow.data" / "hosts"


# --- MEAS-4 / MEAS-10: ledger-sourced tx counts, producer-credited blocks, rotated and gzipped logs ---
import gzip
import shutil

from scripts.analyze_success_criteria import (
    analyze_simulation, generate_determinism_fingerprint, main as analyze_main)

FIXTURE_RUN = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "B1" / "run"


def _fixture_run(tmp_path):
    run = tmp_path / "20261218_000000_fixture"
    shutil.copytree(FIXTURE_RUN, run)
    return run


def _analyse(run, **kw):
    return analyze_simulation(log_dir=str(run / "daemon_logs"),
                              registry_dir=run / "transaction_registry", **kw)


def test_created_txs_come_from_the_ledger(tmp_path):
    report = _analyse(_fixture_run(tmp_path))["report"]
    assert report["total_txs_created"] == 3          # 1 + 2 hashes in two ledger records
    assert report["criteria"]["transactions_created_broadcast"]["success"]
    assert report["criteria"]["transactions_in_blocks"]["details"].startswith("3/3")
    assert report["overall_success"]


def test_blocks_credited_to_the_producing_node_and_genesis_to_nobody(tmp_path):
    out = _analyse(_fixture_run(tmp_path))
    nodes = out["node_data"]
    assert {h for h, _ in nodes["miner-001"]["blocks_mined"]} == {1}
    assert {h for h, _ in nodes["miner-002"]["blocks_mined"]} == {2}
    assert not nodes["user-01"]["blocks_mined"]
    assert out["report"]["total_blocks_mined"] == 2
    assert out["report"]["blocks_mined_by_node"] == {"miner-001": 1, "miner-002": 1}
    assert all(h > 0 for n in nodes.values() for h, _ in n["blocks_received"])


def test_missing_ledger_is_a_failure_not_zero_created(tmp_path):
    run = _fixture_run(tmp_path)
    shutil.rmtree(run / "transaction_registry" / "transactions")
    report = _analyse(run)["report"]
    crit = report["criteria"]["transactions_created_broadcast"]
    assert not crit["success"] and "ledger" in crit["details"]
    assert not report["overall_success"]


def test_gzipped_logs_give_the_same_result(tmp_path):
    run = _fixture_run(tmp_path)
    want = _analyse(run)["report"]
    for log in (run / "daemon_logs").glob("monero-*/bitmonero.log"):
        with open(log, "rb") as src, gzip.open(str(log) + ".gz", "wb") as dst:
            shutil.copyfileobj(src, dst)
        log.unlink()
    got = _analyse(run, run_dir=run)["report"]
    for key in ("num_nodes", "total_blocks_mined", "total_txs_created", "total_txs_included",
                "blocks_mined_by_node"):
        assert got[key] == want[key]
    assert got["overall_success"]


def test_rotated_log_is_read_oldest_first_across_the_split(tmp_path):
    run = _fixture_run(tmp_path)
    want = _analyse(run)["report"]
    log = run / "daemon_logs" / "monero-miner-002" / "bitmonero.log"
    lines = log.read_text().splitlines(keepends=True)
    cut = 11                                  # inside the height-1 block record
    (log.parent / "bitmonero.log-2000-01-01-00-05-00").write_text("".join(lines[:cut]))
    log.write_text("".join(lines[cut:]))
    got = _analyse(run)["report"]
    assert got["blocks_mined_by_node"] == want["blocks_mined_by_node"]
    assert got["total_blocks_mined"] == want["total_blocks_mined"]


def test_no_daemon_logs_is_an_error(tmp_path):
    run = _fixture_run(tmp_path)
    shutil.rmtree(run / "daemon_logs")
    (run / "daemon_logs").mkdir()
    try:
        _analyse(run)
    except ValueError:
        return
    raise AssertionError("expected ValueError for a run with no daemon logs")


def test_cli_on_a_run_dir_reports_success(tmp_path, monkeypatch):
    run = _fixture_run(tmp_path)
    monkeypatch.setattr("sys.argv", ["analyze_success_criteria.py", "--run-dir", str(run)])
    result = analyze_main()
    assert result["success"] and result["overall_success"]
    assert (run / "analysis_output" / "success_analysis_report.json").is_file()


def test_fingerprint_keeps_wall_clock_out_of_the_summary(tmp_path):
    out = _analyse(_fixture_run(tmp_path))
    fp = generate_determinism_fingerprint(out["node_data"], out["report"])
    assert not [k for k in fp["summary"] if "wall_clock" in k]
    assert "metadata" in fp


# --- post_run_analysis.sh: runs from any directory, exits non-zero when an analysis fails ---
import os
import subprocess
import sys

POST_RUN = Path(__file__).resolve().parent / "post_run_analysis.sh"


def _post_run(run, cwd):
    env = dict(os.environ, PATH=f"{Path(sys.executable).parent}:{os.environ['PATH']}", VIRTUAL_ENV=sys.prefix)
    return subprocess.run(["bash", str(POST_RUN), str(run / "input_config.yaml"), str(run)],
                          cwd=cwd, env=env, capture_output=True, text=True)


def test_post_run_analysis_succeeds_on_a_good_run_from_any_directory(tmp_path):
    run = _fixture_run(tmp_path)
    r = _post_run(run, cwd=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (run / "analysis_output" / "network_connectivity" / "network_graph.json").is_file()


def test_post_run_analysis_fails_when_an_analysis_fails(tmp_path):
    run = _fixture_run(tmp_path)
    shutil.rmtree(run / "daemon_logs")
    r = _post_run(run, cwd=tmp_path)
    assert r.returncode != 0 and "FAILED" in r.stdout


def test_native_mining_blocks_count_as_mined():
    """A natively mined block is added on the daemon's own [miner N] thread
    (real lines from a native-mining run); like an [RPC N] generateblocks
    block, it is the node's own, not a received one."""
    fixture = Path(__file__).resolve().parent.parent / "tests/fixtures/C/mainnet_smoke_miner-001.native_added.log"
    added = [l for l in fixture.read_text().splitlines() if "BLOCK SUCCESSFULLY ADDED" in l]
    from scripts.analyze_success_criteria import parse_log_file
    events = parse_log_file(fixture)
    assert len(events["blocks_mined"]) == len(added) > 0, events
    assert events.get("blocks_received", []) == []


def test_received_block_is_counted_once_at_its_own_height():
    """Real lines for one block a node received (MEAS-2): the fluffy-block
    announcement carries the sender's chain height (21), one above the block,
    and the block is then added on a [P2P...] thread as HEIGHT 20. The block
    is received once, at height 20."""
    from scripts.analyze_success_criteria import parse_log_file
    fixture = Path(__file__).resolve().parent.parent / "tests/fixtures/B1/fluffy_then_added.log"
    events = parse_log_file(fixture)
    assert [h for h, _ in events.get("blocks_received", [])] == [20], events
    assert events.get("blocks_mined", []) == []


# --- N-5: the wall-clock line comes from what the run recorded, never from file times ---
import os
import time

from scripts.analyze_success_criteria import generate_summary_report


def _archived_with_copy_times(tmp_path):
    """An archived run whose Shadow files were just (re)written, as after a plain copy."""
    run = _fixture_run(tmp_path)
    sd = run / "shadow.data"
    sd.mkdir()
    (sd / "processed-config.yaml").write_text("x")
    (sd / "sim-stats.json").write_text("{}")
    now = time.time()
    for f in sd.iterdir():
        os.utime(f, (now, now))
    return run


def _wall_line(run):
    out = analyze_simulation(log_dir=str(run / "daemon_logs"), registry_dir=run / "transaction_registry",
                             shadow_data_dir=run / "shadow.data", run_dir=run)
    text = generate_summary_report(out["report"])
    return [l.strip() for l in text.splitlines() if "Wall clock" in l], text


def test_wall_clock_is_the_recorded_wall_time_not_file_times(tmp_path):
    run = _archived_with_copy_times(tmp_path)
    (run / "summary.txt").write_text("Run:            quickstart\nWall time:      12m 57s\nExit code:      0\n")
    lines, text = _wall_line(run)
    assert lines == ["Wall clock time: 12m 57s"]
    assert "Started:" not in text and "Ended:" not in text    # no times were recorded
    out = analyze_simulation(log_dir=str(run / "daemon_logs"), registry_dir=run / "transaction_registry",
                             shadow_data_dir=run / "shadow.data", run_dir=run)
    assert out["report"]["wall_clock_time"]["elapsed_seconds"] == 12 * 60 + 57


def test_wall_clock_is_na_when_the_run_recorded_nothing(tmp_path):
    run = _archived_with_copy_times(tmp_path)               # no summary.txt
    lines, text = _wall_line(run)
    assert lines == ["Wall clock time: n/a"]
    assert "0s" not in lines[0]


def test_wall_clock_hours_format(tmp_path):
    run = _archived_with_copy_times(tmp_path)
    (run / "summary.txt").write_text("Wall time:      3h 4m\n")
    assert _wall_line(run)[0] == ["Wall clock time: 3h 4m"]
