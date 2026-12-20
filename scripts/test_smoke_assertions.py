"""Tests for scripts/smoke_assertions.py (Tier-2 archived-run assertions).

Scope: parse_summary (extract fields from a summary.txt) and the wall-time
branch of assert_metrics, pinned with small crafted fixtures plus one real
archived summary.txt if present. No Shadow, no daemon, no run execution.

The recently-fixed behavior being pinned: a "Wall time: unknown" line parses to
wall_time_seconds=None (not 0), and a wall_time_seconds_max assertion against a
None wall time FAILS rather than passing as an instant 0s run.
"""
import gzip
import json
import shutil
from pathlib import Path

import pytest

from scripts.smoke_assertions import parse_summary, assert_metrics, Assertions


# A compact summary.txt covering every field parse_summary extracts. Format
# mirrors run_sim_helpers.cmd_write_summary_report output.
SUMMARY_TEXT = """\
============================================================
MONEROSIM SIMULATION SUMMARY
============================================================

Run:            testrun
Wall time:      1h 2m 3s
Exit code:      0

SUCCESS CRITERIA
----------------------------------------
  Blocks created                 PASS
  Blocks propagated              PASS
  Transactions broadcast         PASS
  Transactions in blocks         FAIL

  Result: SOME CHECKS FAILED

NETWORK
----------------------------------------
  Nodes online:     12
  Sync:             99%
  Block height:     272
  Blocks mined:     271
  Alerts:           3

TRANSACTIONS
----------------------------------------
  Created:          100
  In blocks:        90

  Created by:
    miner-001              10 txs
    user-001                5 txs
    user-002                7 txs

NODE STATUS (final)
----------------------------------------
  Node                  Height      Balance  Conns  Pool TXs
  miner-001                265            -     27         0
  user-001                 272    54.64 XMR     24         2
  user-002                 270    48.85 XMR     27         1

============================================================
"""


@pytest.fixture
def summary_file(tmp_path):
    p = tmp_path / "summary.txt"
    p.write_text(SUMMARY_TEXT)
    return p


# ---------------------------------------------------------------------------
# parse_summary field extraction
# ---------------------------------------------------------------------------
def test_parse_summary_scalar_fields(summary_file):
    d = parse_summary(summary_file)
    assert d["wall_time_seconds"] == 3723
    assert d["wall_time_str"] == "1h 2m 3s"
    assert d["exit_code"] == 0
    assert d["nodes_online"] == 12
    assert d["block_height"] == 272
    assert d["blocks_mined"] == 271
    assert d["alerts"] == 3
    assert d["tx_created"] == 100
    assert d["tx_in_blocks"] == 90


def test_parse_summary_success_criteria(summary_file):
    d = parse_summary(summary_file)
    assert d["success_criteria"] == {
        "blocks_created": True,
        "blocks_propagated": True,
        "transactions_created_broadcast": True,
        "transactions_in_blocks": False,
    }
    assert d["all_success_criteria_pass"] is False


def test_parse_summary_per_agent_tx(summary_file):
    d = parse_summary(summary_file)
    assert d["per_agent_tx"] == {"miner-001": 10, "user-001": 5, "user-002": 7}


def test_parse_summary_per_node_height(summary_file):
    d = parse_summary(summary_file)
    assert d["per_node_height"] == {"miner-001": 265, "user-001": 272, "user-002": 270}


def test_parse_summary_wall_time_unknown_is_none(tmp_path):
    # Recently-fixed: an unparseable wall-time line -> None, key present.
    text = SUMMARY_TEXT.replace("Wall time:      1h 2m 3s", "Wall time:      unknown")
    p = tmp_path / "summary.txt"
    p.write_text(text)
    d = parse_summary(p)
    assert d["wall_time_str"] == "unknown"
    assert d["wall_time_seconds"] is None


# ---------------------------------------------------------------------------
# assert_metrics: the wall-time None -> FAIL branch (recently fixed).
# ---------------------------------------------------------------------------
def test_wall_time_none_fails_max_assertion(tmp_path):
    text = SUMMARY_TEXT.replace("Wall time:      1h 2m 3s", "Wall time:      unknown")
    p = tmp_path / "summary.txt"
    p.write_text(text)
    parsed = parse_summary(p)
    a = Assertions()
    assert_metrics(parsed, {"wall_time_seconds_max": 100000}, a)
    # Even though the limit is huge, an unparseable wall time must FAIL, not
    # sneak through as a 0s "instant" run.
    assert a.failures == 1
    assert a.passes == 0


def test_wall_time_parseable_passes_when_under_limit(summary_file):
    parsed = parse_summary(summary_file)
    a = Assertions()
    assert_metrics(parsed, {"wall_time_seconds_max": 7200}, a)  # 3723 <= 7200
    assert a.failures == 0
    assert a.passes == 1


def test_assert_metrics_all_success_criteria_fail_reported(summary_file):
    parsed = parse_summary(summary_file)
    a = Assertions()
    assert_metrics(parsed, {"all_success_criteria_pass": True}, a)
    # fixture has one FAIL sub-criterion, so the assertion fails.
    assert a.failures == 1


def test_assert_metrics_wallets_funded_exact(summary_file):
    parsed = parse_summary(summary_file)
    a = Assertions()
    # 3 senders appear in the "Created by:" section.
    assert_metrics(parsed, {"wallets_funded_exact": 3}, a)
    assert a.failures == 0


def test_assert_metrics_height_range_uses_per_node_heights(summary_file):
    parsed = parse_summary(summary_file)
    a = Assertions()
    # heights 265/272/270 -> spread 7. Limit 10 passes, limit 5 fails.
    assert_metrics(parsed, {"all_nodes_within_height_range": 10}, a)
    assert a.failures == 0
    a2 = Assertions()
    assert_metrics(parsed, {"all_nodes_within_height_range": 5}, a2)
    assert a2.failures == 1


# ---------------------------------------------------------------------------
# Real archived summary.txt (if one is present) - format-drift guard.
# ---------------------------------------------------------------------------
REAL_SUMMARY = (
    Path(__file__).resolve().parent.parent
    / "archived_runs" / "20260609_153322_captest_cap4" / "summary.txt"
)


@pytest.mark.skipif(not REAL_SUMMARY.is_file(), reason="archived captest_cap4 run not present")
def test_parse_real_archived_summary():  # optional extra: the 1011-node archive, when present
    d = parse_summary(REAL_SUMMARY)
    assert d["wall_time_seconds"] == 38520          # "10h 42m"
    assert d["exit_code"] == 0
    assert d["all_success_criteria_pass"] is True
    assert d["nodes_online"] == 1011
    assert d["tx_created"] == 13688
    assert d["per_agent_tx"]["miner-001"] == 137
    # 5 miners + 200 users listed as senders.
    assert len(d["per_agent_tx"]) == 205
    # 1011 nodes in the final status table.
    assert len(d["per_node_height"]) == 1011


def test_parse_committed_real_summary():
    """Format-drift guard that runs everywhere: the first 61 lines of a real
    quickstart summary.txt (archived run 20261002_112653_quickstart), verbatim."""
    d = parse_summary(Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "E" / "quickstart_summary.txt")
    assert d["wall_time_seconds"] == 993            # "16m 33s"
    assert d["exit_code"] == 0
    assert d["all_success_criteria_pass"] is True
    assert d["nodes_online"] == 15
    assert d["block_height"] == 179 and d["blocks_mined"] == 178
    assert d["tx_created"] == 191 and d["tx_in_blocks"] == 191
    assert d["per_agent_tx"]["miner-001"] == 6
    assert len(d["per_agent_tx"]) == 8              # 5 miners + 3 users
    assert len(d["per_node_height"]) == 15


def test_main_resolves_run_dir_from_env(tmp_path, monkeypatch, capsys):
    """--run-dir is optional: $MONEROSIM_RUN_DIR is used, and the chosen run is announced."""
    from scripts.smoke_assertions import main, EXIT_NO_SUMMARY
    run = tmp_path / "20260904_120000_x"
    run.mkdir()
    monkeypatch.setenv("MONEROSIM_RUN_DIR", str(run))
    monkeypatch.setattr("sys.argv", ["smoke_assertions.py"])
    assert main() == EXIT_NO_SUMMARY
    err = capsys.readouterr().err
    assert f"run: {run.resolve()} (incomplete)" in err and "missing summary.txt" in err


# ---------------------------------------------------------------------------
# MEAS-6: missing data must FAIL, not pass.
# ---------------------------------------------------------------------------
FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "D"
BASELINE = Path(__file__).resolve().parent.parent / "tests" / "baselines" / "quickstart_metrics.json"


def _fails(parsed, expected):
    a = Assertions()
    assert_metrics(parsed, expected, a)
    return [n for n, ok, _ in a.results if not ok]


def test_missing_alerts_and_wall_time_fail():
    parsed = parse_summary(FIX / "summary_missing_lines.txt")
    assert "alerts" not in parsed and "wall_time_seconds" not in parsed
    assert _fails(parsed, {"max_alerts": 0, "wall_time_seconds_max": 2040}) == [
        "max_alerts", "wall_time_seconds_max"]


def test_missing_counts_fail_min_checks():
    assert _fails({}, {"block_height_min": 1, "blocks_mined_min": 1, "tx_created_min": 1}) == [
        "block_height_min", "blocks_mined_min", "tx_created_min"]


def test_nodes_online_exact_checks_line_and_rows():
    good = parse_summary(FIX / "summary_quickstart_good.txt")
    assert _fails(good, {"nodes_online_exact": 15}) == []
    assert _fails(good, {"nodes_online_exact": 16}) == ["nodes_online_exact"]
    short = dict(good, per_node_height={k: 179 for k in list(good["per_node_height"])[:14]})
    assert _fails(short, {"nodes_online_exact": 15}) == ["nodes_online_exact"]
    assert _fails({}, {"nodes_online_exact": 15}) == ["nodes_online_exact"]


def test_non_integer_height_row_fails_height_spread():
    parsed = parse_summary(FIX / "summary_missing_lines.txt")
    assert parsed["per_node_height"]["miner-002"] is None
    assert _fails(parsed, {"all_nodes_within_height_range": 2}) == ["all_nodes_within_height_range"]


def test_good_summary_passes_baseline_metrics():
    parsed = parse_summary(FIX / "summary_quickstart_good.txt")
    expected = json.loads(BASELINE.read_text())["expected"]
    assert expected["nodes_online_exact"] == 15
    assert _fails(parsed, expected) == []


def _make_run(tmp_path, summary, log_gz=True, extra_log_line=None):
    run = tmp_path / "20261218_000000_quickstart"
    run.mkdir()
    shutil.copy(FIX / summary, run / "summary.txt")
    lines = (FIX / "daemon_log_lines.txt").read_text()
    if extra_log_line:
        lines += extra_log_line + "\n"
    d = run / "daemon_logs" / "monero-miner-001"
    d.mkdir(parents=True)
    if log_gz:
        with gzip.open(d / "bitmonero.log.gz", "wt") as fh:
            fh.write(lines)
    else:
        (d / "bitmonero.log").write_text(lines)
    agent = run / "shadow.data" / "hosts" / "user-01"
    agent.mkdir(parents=True)
    (agent / "python.1000.stdout").write_text("agent ok\n")
    return run


def _run_main(run, monkeypatch, capsys):
    from scripts.smoke_assertions import main
    monkeypatch.setattr("sys.argv", ["smoke_assertions.py", "--run-dir", str(run),
                                     "--baseline", str(BASELINE)])
    code = main()
    return code, capsys.readouterr().out


def test_main_scans_gzipped_daemon_log(tmp_path, monkeypatch, capsys):
    run = _make_run(tmp_path, "summary_quickstart_good.txt")
    code, out = _run_main(run, monkeypatch, capsys)
    assert code == 0, out
    assert "scanning 2 log file(s)" in out


def test_main_finds_pattern_inside_gzipped_log(tmp_path, monkeypatch, capsys):
    run = _make_run(tmp_path, "summary_quickstart_good.txt", extra_log_line="boom SIGABRT here")
    code, out = _run_main(run, monkeypatch, capsys)
    assert code == 1
    assert "[FAIL] log_pattern: 'SIGABRT'" in out


def test_main_fails_when_no_log_file_scanned(tmp_path, monkeypatch, capsys):
    run = _make_run(tmp_path, "summary_quickstart_good.txt")
    shutil.rmtree(run / "daemon_logs")
    shutil.rmtree(run / "shadow.data")
    code, out = _run_main(run, monkeypatch, capsys)
    assert code == 1
    assert "[FAIL] log_files_scanned" in out
    assert "[PASS] log_pattern" not in out


def test_main_fails_on_summary_with_missing_lines(tmp_path, monkeypatch, capsys):
    run = _make_run(tmp_path, "summary_missing_lines.txt")
    code, out = _run_main(run, monkeypatch, capsys)
    assert code == 1
    for name in ("max_alerts", "wall_time_seconds_max", "all_nodes_within_height_range",
                 "nodes_online_exact"):
        assert f"[FAIL] {name}" in out


# AGT-4: "Agents healthy" is a success criterion. A run that ends with an agent
# in a failure state fails all_success_criteria_pass; a summary without the
# line (an older run) is judged on the other criteria as before.
_ALL_PASS = SUMMARY_TEXT.replace("Transactions in blocks         FAIL", "Transactions in blocks         PASS")


def _with_agents_healthy(text, mark):
    return text.replace("  Transactions in blocks         PASS\n",
                        f"  Transactions in blocks         PASS\n  Agents healthy                 {mark}\n")


@pytest.mark.parametrize("mark,expected", [("PASS", True), ("FAIL", False)])
def test_agents_healthy_criterion_counts_in_the_verdict(tmp_path, mark, expected):
    p = tmp_path / "summary.txt"
    p.write_text(_with_agents_healthy(_ALL_PASS, mark))
    d = parse_summary(p)
    assert d["success_criteria"]["agents_healthy"] is expected
    assert d["all_success_criteria_pass"] is expected
    a = Assertions()
    assert_metrics(d, {"all_success_criteria_pass": True}, a)
    assert (a.passes, a.failures) == ((1, 0) if expected else (0, 1))   # still one assertion


def test_summary_without_agents_healthy_is_judged_as_before(tmp_path):
    p = tmp_path / "summary.txt"
    p.write_text(_ALL_PASS)
    d = parse_summary(p)
    assert "agents_healthy" not in d["success_criteria"]
    assert d["all_success_criteria_pass"] is True
