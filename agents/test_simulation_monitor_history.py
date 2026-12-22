"""AGT-5: the monitor appends one JSONL line per cycle instead of rewriting its
whole history, and writes final_report.json without it, atomically.

The "old" functions below are the previous code's summary arithmetic, kept
here as the reference the running totals must reproduce.
"""
import json

import pytest

from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.agent import count_alert_conditions, write_json_atomic


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)
    mocker.patch.object(SimulationMonitorAgent, "_tx_workload_expected", return_value=True)


@pytest.fixture
def agent(shared_dir):
    return SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir,
                                  attributes=[], poll_interval=300)


def metrics(total=15, synced=15, max_height=10, variance=0.0, active_miners=5,
            silent=(), sync_pct=None, responding=None):
    return {"total_nodes": total, "responding_nodes": total - len(silent) if responding is None else responding,
            "non_responding_nodes": list(silent), "synced_nodes": synced, "max_height": max_height,
            "height_variance": variance, "active_miners": active_miners,
            "sync_percentage": (synced / total * 100 if total else 0) if sync_pct is None else sync_pct}


def node_data(n=3):
    return {f"n{i}": {"agent_info": {"id": f"n{i}"}, "daemon": {"height": 10, "tx_pool_size": i},
                      "wallet": {"balance": i}} for i in range(n)}


# ---- the old arithmetic, verbatim in effect ---------------------------------
# One change since: a cycle with no node expected up (total_nodes 0) is left
# out of the average and counts no alert conditions (B5-8).
def old_summary_numbers(entries):
    sync, heights, alerts = [], [], 0
    for e in entries:
        m = e["network_metrics"]
        heights.append(m.get("max_height", 0))
        if m.get("total_nodes", 0) == 0:
            continue
        sync.append(m.get("sync_percentage", 0))
        if m.get("sync_percentage", 0) < 90:
            alerts += 1
        if m.get("height_variance", 0) > 10:
            alerts += 1
        if m.get("active_miners", 0) == 0:
            alerts += 1
        if m.get("non_responding_nodes"):
            alerts += 1
    return (sum(sync) / len(sync) if sync else 0), max(heights), alerts


def old_propagated(entries):
    for entry in reversed(entries):
        m = entry.get("network_metrics", {})
        total = m.get("total_nodes", 0)
        if total <= 0:
            continue
        if total < 2:
            return "n/a"
        if m.get("max_height", 0) > 1:
            return m.get("synced_nodes", 0) >= 2
    return False


HISTORIES = {
    "healthy": [metrics(15, 15, h) for h in range(2, 9)],
    "mixed": [metrics(10, 3, 5, variance=12.5), metrics(10, 10, 6, silent=["a", "b"]),
              metrics(10, 9, 7, active_miners=0), metrics(10, 10, 8, sync_pct=89.9)],
    "single node": [metrics(1, 1, 5), metrics(1, 1, 6)],
    "nothing polled": [metrics(0, 0, 0), metrics(0, 0, 0)],
    "genesis then growth": [metrics(15, 15, 1), metrics(15, 4, 1), metrics(15, 14, 40)],
    "last cycle has no usable reading": [metrics(15, 15, 30), metrics(0, 0, 0)],
    "grown-only-to-genesis": [metrics(15, 15, 1), metrics(15, 15, 1)],
}


@pytest.mark.parametrize("name", HISTORIES)
def test_summary_and_alert_numbers_equal_the_old_code(agent, name):
    entries = [{"timestamp": float(i), "cycle": i + 1, "simulation_time": f"t{i}",
                "network_metrics": m, "node_data": {}} for i, m in enumerate(HISTORIES[name])]
    for e in entries:
        agent._record_history_cycle(e)
    s = agent._generate_summary()
    avg, mx, alerts = old_summary_numbers(entries)
    assert s["avg_sync_percentage"] == pytest.approx(avg)
    assert s["max_height"] == mx
    assert s["alert_count"] == alerts
    assert s["success_criteria"]["actual_blocks_propagated"] == old_propagated(entries)
    last = entries[-1]
    assert s["total_nodes"] == last["network_metrics"]["total_nodes"]
    assert s["non_responding_nodes"] == last["network_metrics"]["non_responding_nodes"]
    assert (s["last_poll_cycle"], s["last_poll_sim_time"]) == (last["cycle"], last["simulation_time"])


# ---- the JSONL file ----------------------------------------------------------
def test_n_cycles_write_n_jsonl_lines_and_no_json_history(agent, shared_dir):
    n = 7
    for i in range(n):
        agent.cycle_count = i + 1
        agent._store_historical_data(node_data(), metrics(max_height=i + 2))
    path = shared_dir / "monitoring" / "history.jsonl"
    lines = path.read_text().splitlines()           # readable while the agent is still alive
    assert len(lines) == n
    entries = [json.loads(line) for line in lines]
    assert [e["cycle"] for e in entries] == list(range(1, n + 1))
    assert entries[3]["network_metrics"]["max_height"] == 5
    assert set(entries[0]["node_data"]) == {"n0", "n1", "n2"}
    assert "\n" not in lines[0] and not lines[0].startswith("{\n")   # compact: one object per line
    assert not (shared_dir / "monitoring" / "historical_data.json").exists()


def test_memory_keeps_no_per_node_history(agent):
    for i in range(1500):                           # past the old 1000-cycle cap
        agent.cycle_count = i + 1
        agent._record_history_cycle({"timestamp": float(i), "cycle": i + 1, "simulation_time": "t",
                                     "network_metrics": metrics(max_height=i), "node_data": node_data(50)})
    assert agent.history_cycles == 1500
    assert "node_data" not in agent.history_last
    assert not hasattr(agent, "historical_data")
    assert agent._generate_summary()["max_height"] == 1499


# ---- the report --------------------------------------------------------------
def test_final_report_has_no_history_and_is_replaced_atomically(agent, shared_dir):
    agent.cycle_count = 1
    agent._store_historical_data(node_data(), metrics())
    report = shared_dir / "monitoring" / "final_report.json"
    r = json.loads(report.read_text())
    assert r["status"] == "running" and "historical_data" not in r
    assert r["summary"]["max_height"] == 10 and r["total_cycles"] == 1
    assert "pending_txs" not in r["transaction_stats"] and "total_broadcast" not in r["transaction_stats"]

    agent._generate_final_report()
    r = json.loads(report.read_text())
    assert r["status"] == "completed" and "historical_data" not in r and "end_time" in r
    assert [p.name for p in report.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_a_failed_dump_leaves_the_previous_file_whole(tmp_path):
    f = tmp_path / "final_report.json"
    write_json_atomic(f, {"status": "running"})
    with pytest.raises(TypeError):
        write_json_atomic(f, {"bad": object()})       # dies half way through the dump
    assert json.loads(f.read_text()) == {"status": "running"}


def test_other_rewritten_json_goes_through_a_temp_file(agent, shared_dir):
    agent.transaction_stats["tx_to_block_mapping"] = {3: ["t1"]}
    agent._save_transaction_tracking_data()
    assert json.loads(agent.tx_tracking_file.read_text())["last_processed_height"] == 0
    assert json.loads(agent.blocks_with_tx_file.read_text())[0]["height"] == 3
    assert [p for p in shared_dir.iterdir() if p.name.endswith(".tmp")] == []


# ---- AGT-14: dead keys -------------------------------------------------------
def test_total_broadcast_and_pending_txs_are_gone(agent):
    assert "total_broadcast" not in agent.transaction_stats
    assert "pending_txs" not in agent.transaction_stats


# ---- B5-8: a cycle with no node expected up judges nothing -------------------
def test_zero_node_cycle_counts_no_alert_conditions():
    m = metrics(0, 0, 0)
    assert (m["sync_percentage"], m["active_miners"]) == (0, 5)
    assert count_alert_conditions({**m, "active_miners": 0}) == 0
    assert count_alert_conditions({**m, "active_miners": 0, "non_responding_nodes": ["a"]}) == 0


def test_zero_node_first_cycle_leaves_alerts_and_average_alone(agent):
    first = metrics(0, 0, 0, active_miners=0)         # every node inside its start grace
    healthy = [metrics(15, 15, h) for h in (2, 3)] + [metrics(15, 12, 4)]
    for i, m in enumerate([first] + healthy):
        agent._record_history_cycle({"timestamp": float(i), "cycle": i + 1, "simulation_time": f"t{i}",
                                     "network_metrics": m, "node_data": {}})
    s = agent._generate_summary()
    assert s["alert_count"] == 1                      # only the 80 % cycle's sync < 90
    assert s["avg_sync_percentage"] == pytest.approx((100 + 100 + 80) / 3)
    assert agent.history_cycles == 4                  # still counts every cycle


def test_run_of_only_zero_node_cycles_averages_zero(agent):
    for i in range(2):
        agent._record_history_cycle({"timestamp": float(i), "cycle": i + 1, "simulation_time": "t",
                                     "network_metrics": metrics(0, 0, 0, active_miners=0), "node_data": {}})
    s = agent._generate_summary()
    assert (s["avg_sync_percentage"], s["alert_count"]) == (0, 0)


# ---- a cycle whose nodes could not be collected is an alert, not "nothing up" --
def test_failed_collection_counts_one_alert_and_no_average(agent):
    failed = {**metrics(0, 0, 0, active_miners=0), "collection_failed": True}
    assert count_alert_conditions(failed) == 1
    for i, m in enumerate([failed, metrics(15, 15, 3)]):
        agent._record_history_cycle({"timestamp": float(i), "cycle": i + 1, "simulation_time": "t",
                                     "network_metrics": m, "node_data": {}})
    s = agent._generate_summary()
    assert (s["alert_count"], s["avg_sync_percentage"]) == (1, 100)


@pytest.mark.parametrize("registry", [{"agents": {}}, {"agents": []}, RuntimeError("boom")])
def test_unreadable_or_empty_registry_marks_the_collection_failed(agent, registry):
    class Discovery:
        def get_agent_registry(self, force_refresh=False):
            if isinstance(registry, Exception):
                raise registry
            return registry
    agent.discovery = Discovery()
    assert agent._collect_node_data() == {}
    assert agent._collection_failed is True


def test_all_nodes_offline_by_design_is_not_a_failed_collection(agent):
    class Discovery:
        def get_agent_registry(self, force_refresh=False):
            return {"agents": [{"id": "a", "daemon_online_windows": [[1e12, None]]}]}
    agent.discovery = Discovery()
    agent.daemon_log_files = {"a": "x"}
    assert agent._collect_node_data() == {}
    assert agent._collection_failed is False
