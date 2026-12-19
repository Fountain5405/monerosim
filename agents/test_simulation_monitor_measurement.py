"""Measurement-correctness tests for agents.simulation_monitor (review 2026-12-18:
MEAS-7/8/10/13, AGT-1/4/7/10).

Log excerpts under tests/fixtures/C/ are verbatim lines from real runs:
quickstart 20261218_124932 (log-level 1, generateblocks mining) and the
mainnet_smoke 20260924_103501 run (native mining).
"""
import gzip
import json
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.alerts import check_alerts
from agents.simulation_monitor.log_parser import parse_mining_events

FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "C"


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)


@pytest.fixture
def agent(shared_dir):
    return SimulationMonitorAgent(agent_id="simulation-monitor",
                                  shared_dir=shared_dir, attributes=[])


# ---------------------------------------------------------------------------
# MEAS-8 / AGT-1: attribution by the thread tag of the ADDED line
# ---------------------------------------------------------------------------
def test_rpc_thread_block_is_attributed_despite_distant_generateblocks():
    # generateblocks is 8 lines before ADDED here (PERF lines between).
    assert parse_mining_events((FIX / "quickstart_miner-001.rpc_added.log").read_text()) == [7]


def test_p2p_thread_block_is_not_attributed():
    assert parse_mining_events((FIX / "quickstart_miner-001.p2p_added.log").read_text()) == []


def test_native_miner_thread_block_is_attributed():
    # "[miner 0]" is the daemon's own miner thread (native mining).
    assert parse_mining_events((FIX / "mainnet_smoke_miner-001.native_added.log").read_text()) == [7]


def test_genesis_is_not_attributed():
    line = ("2000-01-01 00:00:00.000\t[7ffff6ab7e80]\tINFO\tblockchain\tsrc/x.cpp:1\t+++++ BLOCK SUCCESSFULLY ADDED\n"
            "2000-01-01 00:00:00.000\t[7ffff6ab7e80]\tINFO\tblockchain\tsrc/x.cpp:1\tHEIGHT 0, difficulty:\t1\n")
    assert parse_mining_events(line) == []


def test_quickstart_per_miner_counts_match_ground_truth():
    counts = []
    heights = []
    for m in range(1, 6):
        with gzip.open(FIX / f"quickstart_miner-00{m}.added_height.log.gz", "rt") as f:
            hs = parse_mining_events(f.read())
        counts.append(len(hs))
        heights += hs
    assert counts == [32, 36, 36, 40, 35]
    assert sum(counts) == 179
    assert len(set(heights)) == 179  # no height claimed twice


def _write_added(path, thread, height, mode="a"):
    with open(path, mode) as f:
        f.write(f"2000-01-01 00:00:01.000\t[{thread}]\tINFO\tblockchain\tsrc/x.cpp:1\t+++++ BLOCK SUCCESSFULLY ADDED\n")
        f.write(f"2000-01-01 00:00:01.000\t[{thread}]\tINFO\tblockchain\tsrc/x.cpp:1\tid:\t<aa>\n")
        f.write(f"2000-01-01 00:00:01.000\t[{thread}]\tINFO\tblockchain\tsrc/x.cpp:1\tPoW:\t<bb>\n")
        f.write(f"2000-01-01 00:00:01.000\t[{thread}]\tINFO\tblockchain\tsrc/x.cpp:1\tHEIGHT {height}, difficulty:\t5\n")


def test_monitor_credits_miner_and_survives_chunk_split_and_rotation(agent, tmp_path):
    log = tmp_path / "bitmonero.log"
    _write_added(log, "RPC0", 5, "w")
    agent.daemon_log_files = {"miner-001": str(log)}
    agent.log_file_positions = {str(log): 0}
    agent._parse_daemon_logs_for_mining()
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1}

    # A poll that lands between ADDED and its HEIGHT line must not lose the block.
    with open(log, "a") as f:
        f.write("2000-01-01 00:00:02.000\t[RPC0]\tINFO\tblockchain\tsrc/x.cpp:1\t+++++ BLOCK SUCCESSFULLY ADDED\n")
        f.write("2000-01-01 00:00:02.000\t[RPC0]\tINFO\tblockchain\tsrc/x.cpp:1\tid:\t<cc>\n")
        f.write("2000-01-01 00:00:02.000\t[RPC0]\tINFO\tblockchain\tsrc/x.c")  # partial line
    agent._parse_daemon_logs_for_mining()
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1}
    with open(log, "a") as f:
        f.write("pp:1\tPoW:\t<dd>\n")
        f.write("2000-01-01 00:00:02.000\t[RPC0]\tINFO\tblockchain\tsrc/x.cpp:1\tHEIGHT 6, difficulty:\t5\n")
    agent._parse_daemon_logs_for_mining()
    assert agent.total_blocks_mined_by_agent == {"miner-001": 2}

    # MEAS-10: rotated (smaller) file -> offset resets to 0 and new content is read.
    _write_added(log, "RPC1", 7, "w")
    assert log.stat().st_size < agent.log_file_positions[str(log)]
    agent._parse_daemon_logs_for_mining()
    assert agent.total_blocks_mined_by_agent == {"miner-001": 3}


def _rotate(log, stamp):
    """monerod's rotation: the full file is renamed, a new bitmonero.log starts."""
    piece = log.with_name(f"bitmonero.log-{stamp}")
    log.rename(piece)
    return piece


def _mined(agent):
    return agent.total_blocks_mined_by_agent.get("miner-001", 0)


def _watch(agent, log):
    agent.daemon_log_files = {"miner-001": str(log)}
    agent.log_file_positions = {str(log): 0}
    agent._parse_daemon_logs_for_mining()


def test_rotation_with_unread_tail_credits_the_old_files_last_blocks(agent, tmp_path):
    # B2-4: blocks ADDED between the last poll and the rotation are in the
    # renamed piece; the new file is shorter than the old offset.
    log = tmp_path / "bitmonero.log"
    _write_added(log, "RPC0", 5, "w")
    _watch(agent, log)
    assert _mined(agent) == 1
    _write_added(log, "RPC0", 6)             # unread when the file rotates
    _write_added(log, "RPC0", 7)
    _rotate(log, "20261219-050000")
    _write_added(log, "RPC1", 8, "w")
    agent._parse_daemon_logs_for_mining()
    assert _mined(agent) == 4                # 5 (read), 6 and 7 (rotated tail), 8 (new file)
    agent._parse_daemon_logs_for_mining()
    assert _mined(agent) == 4                # nothing is read twice


def test_rotation_is_detected_when_the_new_file_already_outgrew_the_old_offset(agent, tmp_path):
    log = tmp_path / "bitmonero.log"
    _write_added(log, "RPC0", 5, "w")
    _watch(agent, log)
    _write_added(log, "RPC0", 6)             # unread tail of the old file
    _rotate(log, "20261219-050000")
    for h in (7, 8, 9, 10):                  # the new file is already longer than the old offset
        _write_added(log, "RPC1", h, "w" if h == 7 else "a")
    assert log.stat().st_size > agent.log_file_positions[str(log)]
    agent._parse_daemon_logs_for_mining()
    assert _mined(agent) == 6                # 5, 6 (tail), 7-10 (new file from 0)


def test_two_rotations_between_polls_lose_nothing(agent, tmp_path):
    log = tmp_path / "bitmonero.log"
    _write_added(log, "RPC0", 5, "w")
    _watch(agent, log)
    _write_added(log, "RPC0", 6)
    _rotate(log, "20261219-050000")
    _write_added(log, "RPC0", 7, "w")
    _rotate(log, "20261219-050100")
    _write_added(log, "RPC1", 8, "w")
    agent._parse_daemon_logs_for_mining()
    assert _mined(agent) == 4


def test_rotation_with_no_piece_found_still_reads_the_new_file(agent, tmp_path):
    log = tmp_path / "bitmonero.log"
    _write_added(log, "RPC0", 5, "w")
    _watch(agent, log)
    log.unlink()                             # piece removed (or never kept)
    _write_added(log, "RPC1", 6, "w")
    agent._parse_daemon_logs_for_mining()
    assert _mined(agent) == 2


# ---------------------------------------------------------------------------
# MEAS-7 / AGT-4: non-responding node
# ---------------------------------------------------------------------------
def _healthy(h=179):
    return {"agent_info": {"id": "x", "daemon": True},
            "daemon": {"height": h, "synced": True, "connections": 10, "tx_pool_size": 2},
            "wallet": {"no_wallet": True}}


def _fifteen_with_one_dead(agent):
    nd = {f"n{i:02d}": _healthy() for i in range(14)}
    nd["dead"] = {"agent_info": {"id": "dead", "daemon": True},
                  "daemon": {"info_error": "HTTPConnectionPool: Read timed out"},
                  "wallet": {"no_wallet": True}}
    return nd


def test_non_responding_node_is_counted_and_alerts(agent):
    nd = _fifteen_with_one_dead(agent)
    agent._analyze_network_health({**nd, "dead": _healthy()})   # it answered once, earlier
    m = agent._analyze_network_health(nd)
    assert m["total_nodes"] == 15
    assert m["responding_nodes"] == 14
    assert m["non_responding_nodes"] == ["dead"]
    assert any("dead" in e for e in m["errors"])
    types = {a["type"] for a in check_alerts(m)}
    assert "node_unresponsive" in types and "node_errors" in types


def test_node_that_never_answered_is_not_non_responding(agent):
    # B2-5: its log exists (so it is polled) before its RPC is up.
    nd = _fifteen_with_one_dead(agent)
    for _ in range(3):
        m = agent._analyze_network_health(nd)
        assert m["non_responding_nodes"] == []
        assert "node_unresponsive" not in {a["type"] for a in check_alerts(m)}
    assert m["responding_nodes"] == 14 and m["total_nodes"] == 15


def test_node_is_non_responding_only_from_its_first_answer_on(agent):
    nd = _fifteen_with_one_dead(agent)
    dead = nd["dead"]
    agent._analyze_network_health(nd)
    nd["dead"] = _healthy()
    assert agent._analyze_network_health(nd)["non_responding_nodes"] == []
    nd["dead"] = dead
    assert agent._analyze_network_health(nd)["non_responding_nodes"] == ["dead"]


def test_wallet_call_failures_are_recorded_as_errors(agent):
    nd = {"n": _healthy()}
    nd["n"]["wallet"] = {"balance_error": "boom"}
    m = agent._analyze_network_health(nd)
    assert any("balance_error" in e or "boom" in e for e in m["errors"])
    assert m["non_responding_nodes"] == []


def test_all_healthy_raises_no_node_alert(agent):
    m = agent._analyze_network_health({f"n{i}": _healthy() for i in range(3)})
    assert m["responding_nodes"] == 3
    assert {"node_unresponsive", "node_errors"}.isdisjoint(a["type"] for a in check_alerts(m))


# ---------------------------------------------------------------------------
# AGT-7: block range and reference daemon
# ---------------------------------------------------------------------------
def test_blocks_fetched_only_below_get_info_height(agent):
    ref = MagicMock()
    ref.get_block.return_value = {"tx_hashes": []}
    agent.reference_daemon = ref
    agent._extract_transactions_from_blocks(5)  # get_info.height=5 -> top block is 4
    fetched = [c.kwargs["height"] for c in ref.get_block.call_args_list]
    assert fetched == [2, 3, 4]
    assert agent.transaction_stats["last_processed_height"] == 4


def test_reference_daemon_is_repicked_after_failure(agent, mocker):
    bad = MagicMock()
    bad.get_block.side_effect = RuntimeError("connection refused")
    good = MagicMock()
    good.get_block.return_value = {"tx_hashes": ["t1"]}
    agent.reference_daemon = bad
    agent.reference_agent_id = "a"
    agent._extract_transactions_from_blocks(4)
    assert agent.reference_daemon is None  # dropped on failure

    nd = {"a": _healthy(10), "b": _healthy(12), "c": _healthy(11)}
    nd["b"]["daemon"]["synced"] = False   # tallest but not synced
    nd["c"]["agent_info"] = {"id": "c", "daemon": True, "daemon_rpc_port": 18081, "ip_addr": "1.2.3.4"}
    mocker.patch.object(agent, "_get_daemon_rpc", return_value=good)
    mocker.patch.object(agent, "_read_transaction_data")
    mocker.patch.object(agent, "_save_transaction_tracking_data")
    agent._track_transactions_and_blocks(nd)
    assert agent.reference_agent_id == "c"  # tallest SYNCED node
    assert agent.transaction_stats["included_txs"] == {"t1"}


# ---------------------------------------------------------------------------
# AGT-10
# ---------------------------------------------------------------------------
def test_pool_size_comes_from_get_info_and_wallet_transfers_not_pulled(agent, mocker):
    daemon = MagicMock()
    daemon.get_info.return_value = {"height": 10, "synchronized": True, "difficulty": 3,
                                    "tx_pool_size": 7, "incoming_connections_count": 2,
                                    "outgoing_connections_count": 3}
    mocker.patch.object(agent, "_get_daemon_rpc", return_value=daemon)
    d = agent._collect_daemon_data({"agent_id": "u", "host": "h", "daemon_rpc_port": 1})
    assert d["tx_pool_size"] == 7
    assert d["connections"] == 5
    assert daemon.get_info.call_count == 1  # once, not twice

    wallet = MagicMock()
    wallet.get_balance.return_value = {"balance": 1, "unlocked_balance": 1}
    mocker.patch.object(agent, "_get_wallet_rpc", return_value=wallet)
    w = agent._collect_wallet_data({"agent_id": "u", "host": "h", "wallet_rpc_port": 2})
    wallet.get_transfers.assert_not_called()
    assert "pool_size" not in w


def test_pool_size_metric_is_largest_node_pool_not_a_sum(agent):
    nd = {f"n{i}": _healthy() for i in range(15)}  # each node's pool holds the same 2 txs
    m = agent._analyze_network_health(nd)
    assert m["max_pool_size"] == 2
    assert "large_pool" not in {a["type"] for a in check_alerts(m)}


def test_pending_startup_counts_only_daemon_bearing_agents(agent, mocker):
    reg = {"agents": [
        {"id": "miner-001", "daemon": True, "daemon_rpc_port": 18081, "ip_addr": "1.1.1.1"},
        {"id": "miner-002", "daemon": True, "daemon_rpc_port": 18081, "ip_addr": "1.1.1.2"},
        {"id": "dist", "daemon": False, "user_script": "agents.miner_distributor"},
        {"id": "mon", "user_script": "agents.simulation_monitor"},
    ]}
    agent.discovery = MagicMock()
    agent.discovery.get_agent_registry.return_value = reg
    agent.daemon_log_files = {"miner-001": "/x"}
    mocker.patch.object(agent, "_collect_daemon_data", return_value={"height": 3})
    mocker.patch.object(agent, "_collect_wallet_data", return_value={"no_wallet": True})
    nd = agent._collect_node_data()
    assert list(nd) == ["miner-001"]
    assert agent._pending_agents_count == 1  # miner-002 only


def test_status_text_has_no_wrong_labels(agent, tmp_path):
    agent.status_file = str(tmp_path / "mon.log")
    nd = {"n": _healthy()}
    m = agent._analyze_network_health(nd)
    agent._pending_agents_count = 0
    agent._write_status_update(nd, m)
    agent._initialize_status_file()
    text = Path(agent.status_file).read_text()
    assert "UTC" not in text
    assert "Transactions Processed" not in text
    assert "Nodes with Transactions" not in text


def test_summary_has_no_dead_fields_and_labels_poll_time(agent):
    nd = _fifteen_with_one_dead(agent)
    agent._analyze_network_health({**nd, "dead": _healthy()})   # it answered once, earlier
    m = agent._analyze_network_health(nd)
    agent.cycle_count = 7
    agent.historical_data = [{"simulation_time": "2000-01-01 05:55:04.000", "cycle": 7,
                              "network_metrics": m, "node_data": nd}]
    s = agent._generate_summary()
    assert "total_transactions_processed" not in s
    assert "nodes_with_transactions" not in s
    assert s["last_poll_sim_time"] == "2000-01-01 05:55:04.000"
    assert s["last_poll_cycle"] == 7
    assert s["total_nodes"] == 15
    assert s["responding_nodes"] == 14
    assert s["non_responding_nodes"] == ["dead"]
    assert s["alert_count"] >= 1


# ---------------------------------------------------------------------------
# summary.txt rendering (scripts/run_sim_helpers.py) keeps the lines
# scripts/smoke_assertions.parse_summary reads, and adds the new ones.
# ---------------------------------------------------------------------------
def _render(tmp_path, summary, hist):
    from scripts import run_sim_helpers
    report = tmp_path / "final_report.json"
    report.write_text(json.dumps({"summary": summary, "transaction_stats": {"tx_created_by_node": {"user-001": 4}},
                                  "historical_data": hist}))
    out = tmp_path / "summary.txt"
    args = run_sim_helpers.build_parser().parse_args([
        "write-summary-report", "--report", str(report), "--out", str(out),
        "--run-name", "r", "--wall-time", "1h 2m", "--exit-code", "0"])
    assert args.func(args) == 0
    return out


def test_summary_text_reports_responding_nodes_and_poll_time(tmp_path):
    from scripts.smoke_assertions import parse_summary
    summary = {"success_criteria": {"blocks_created": True}, "total_nodes": 15, "responding_nodes": 14,
               "non_responding_nodes": ["dead"], "avg_sync_percentage": 93.0, "max_height": 179,
               "total_blocks_mined": 178, "alert_count": 1, "total_transactions_created": 5,
               "total_transactions_in_blocks": 5, "last_poll_sim_time": "2000-01-01 05:55:04.000",
               "last_poll_cycle": 71}
    hist = [{"node_data": {"u1": {"daemon": {"height": 179, "tx_pool_size": 3}, "wallet": {"balance": 0}},
                           "dead": {"daemon": {"info_error": "timeout"}, "wallet": {}}}}]
    out = _render(tmp_path, summary, hist)
    text = out.read_text()
    assert "Nodes polled:     15" in text
    assert "Not responding:   dead" in text
    assert "Figures as of:    2000-01-01 05:55:04.000 sim time (last monitor poll, cycle 71)" in text
    p = parse_summary(out)
    assert p["nodes_online"] == 14          # responding, not registered
    assert p["block_height"] == 179 and p["blocks_mined"] == 178 and p["alerts"] == 1
    assert p["tx_created"] == 5 and p["tx_in_blocks"] == 5
    assert p["per_agent_tx"] == {"user-001": 4}
    # The dead node's "-" height is kept as None so the smoke gate's height check
    # FAILs on it (MEAS-6) instead of silently dropping the row.
    assert p["per_node_height"] == {"dead": None, "u1": 179}


def test_summary_text_from_old_report_still_renders(tmp_path):
    from scripts.smoke_assertions import parse_summary
    out = _render(tmp_path, {"total_nodes": 15, "max_height": 10}, [])
    assert parse_summary(out)["nodes_online"] == 15
