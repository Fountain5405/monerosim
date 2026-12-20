"""AGT-16: nodes that are offline by design (turnover, daemon phases, a late
start) are not polled, not "non-responding", not in alert_count; the registry's
`daemon_online_windows` says when each daemon is planned to run."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.base_agent import SHADOW_EPOCH
from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.agent import (
    DAEMON_START_GRACE_S,
    count_alert_conditions,
    daemon_expected_up,
)
from agents.simulation_monitor.alerts import check_alerts


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)


class Clock:
    def __init__(self, sim_s):
        self.sim_s = sim_s

    def time(self):
        return SHADOW_EPOCH + self.sim_s


G = DAEMON_START_GRACE_S


def agent_entry(agent_id, windows="absent"):
    a = {"id": agent_id, "daemon": True, "daemon_rpc_port": 18081, "ip_addr": "1.1.1.1"}
    if windows != "absent":
        a["daemon_online_windows"] = windows
    return a


@pytest.fixture
def mon(shared_dir, mocker):
    agent = SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir,
                                   attributes=[], poll_interval=300)
    agent.clock = Clock(0)
    mocker.patch("agents.simulation_monitor.agent.time", agent.clock)
    agent.discovery = MagicMock()
    agent.answers = {}   # agent id -> does its daemon answer get_info
    agent.polled = []

    def daemon(rpc_info):
        agent.polled.append(rpc_info["agent_id"])
        if agent.answers.get(rpc_info["agent_id"], True):
            return {"height": 10, "synced": True}
        return {"error": "timeout"}

    mocker.patch.object(agent, "_collect_daemon_data", side_effect=daemon)
    mocker.patch.object(agent, "_collect_wallet_data", return_value={"no_wallet": True})
    return agent


def poll(agent, at_s, *entries):
    """One monitor cycle at sim second `at_s`; returns the network metrics."""
    agent.clock.sim_s = at_s
    agent.discovery.get_agent_registry.return_value = {"agents": list(entries)}
    agent.daemon_log_files = {e["id"]: "/x" for e in entries}
    agent.polled.clear()
    nd = agent._collect_node_data()
    return agent._analyze_network_health(nd)


def alert_types(m):
    return {a["type"] for a in check_alerts(m)}


# ---- the rule (pure) -------------------------------------------------------
def test_expected_up_rule():
    w = [[100, 500], [800, None]]
    assert daemon_expected_up(w, 100 + G - 1) is False       # inside the start grace
    assert daemon_expected_up(w, 100 + G) is True
    assert daemon_expected_up(w, 499) is True
    assert daemon_expected_up(w, 500) is False               # window closed
    assert daemon_expected_up(w, 799) is False               # gap between sessions
    assert daemon_expected_up(w, 800 + G) is True            # open-ended window
    assert daemon_expected_up(w, 10**7) is True
    assert daemon_expected_up(w, 50) is False                # before the first window


@pytest.mark.parametrize("w", [None, [], "garbage", [1, 2], [["a"]]])
def test_no_or_malformed_windows_mean_always_expected_up(w):
    assert daemon_expected_up(w, 0) is True


# ---- the monitor -----------------------------------------------------------
def test_node_inside_its_window_that_stops_answering_alerts(mon):
    n = agent_entry("relay-001", [[0, None]])
    assert poll(mon, 100, n)["non_responding_nodes"] == []
    mon.answers["relay-001"] = False
    m = poll(mon, 400, n)
    assert m["non_responding_nodes"] == ["relay-001"]
    assert m["offline_by_design_nodes"] == []
    assert "node_unresponsive" in alert_types(m)
    assert count_alert_conditions(m) >= 1


def test_node_outside_its_windows_is_offline_by_design_not_polled_no_alert(mon):
    n = agent_entry("relay-001", [[0, 1000], [2000, None]])
    assert poll(mon, 500, n)["non_responding_nodes"] == []        # answered once
    mon.answers["relay-001"] = False
    m = poll(mon, 1500, n)                                        # in the gap
    assert mon.polled == []
    assert m["offline_by_design_nodes"] == ["relay-001"]
    assert m["non_responding_nodes"] == []
    assert m["total_nodes"] == 0
    assert "node_unresponsive" not in alert_types(m)
    assert count_alert_conditions({**m, "sync_percentage": 100, "active_miners": 1}) == 0


def test_node_within_the_start_grace_is_not_polled_and_not_an_alert(mon):
    n = agent_entry("relay-001", [[0, 1000], [2000, None]])
    poll(mon, 500, n)
    mon.answers["relay-001"] = False
    m = poll(mon, 2000 + G - 1, n)
    assert m["offline_by_design_nodes"] == ["relay-001"]
    assert "node_unresponsive" not in alert_types(m)
    m = poll(mon, 2000 + G + 1, n)                                # grace over: polled, silent
    assert m["non_responding_nodes"] == ["relay-001"]
    assert m["offline_by_design_nodes"] == []


def test_window_that_closes_during_the_poll_is_not_an_alert(mon, mocker):
    n = agent_entry("relay-001", [[0, 1000]])
    poll(mon, 500, n)

    def dies_at_1000(rpc_info):
        mon.clock.sim_s = 1001            # the poll straddled the shutdown time
        return {"error": "refused"}
    mocker.patch.object(mon, "_collect_daemon_data", side_effect=dies_at_1000)
    m = poll(mon, 999, n)
    assert m["offline_by_design_nodes"] == ["relay-001"]
    assert m["non_responding_nodes"] == []


@pytest.mark.parametrize("entry", [agent_entry("relay-001"), agent_entry("relay-001", None),
                                   agent_entry("relay-001", [])])
def test_node_without_windows_behaves_as_before(mon, entry):
    assert poll(mon, 100, entry)["non_responding_nodes"] == []
    mon.answers["relay-001"] = False
    m = poll(mon, 5000, entry)
    assert mon.polled == ["relay-001"]
    assert m["non_responding_nodes"] == ["relay-001"]
    assert m["offline_by_design_nodes"] == []
    assert "node_unresponsive" in alert_types(m)


def test_mixed_network_only_the_silent_in_window_node_alerts(mon):
    up = agent_entry("up", [[0, None]])
    silent = agent_entry("silent", [[0, None]])
    gap = agent_entry("gap", [[0, 100], [9000, None]])
    old = agent_entry("old")
    poll(mon, 50, up, silent, gap, old)
    mon.answers.update({"silent": False, "gap": False})
    m = poll(mon, 600, up, silent, gap, old)
    assert m["non_responding_nodes"] == ["silent"]
    assert m["offline_by_design_nodes"] == ["gap"]
    assert m["total_nodes"] == 3 and m["responding_nodes"] == 2


def test_status_file_and_summary_report_offline_by_design(mon, tmp_path):
    n = agent_entry("relay-001", [[0, 100], [9000, None]])
    m = poll(mon, 600, n)
    mon.status_file = str(tmp_path / "mon.log")
    mon._write_status_update({}, m)
    text = Path(mon.status_file).read_text()
    assert "Offline by design: 1 (relay-001)" in text
    assert "NOT RESPONDING" not in text
    mon._record_history_cycle({"simulation_time": "t", "cycle": 1, "timestamp": 1.0,
                               "network_metrics": m, "node_data": {}})
    s = mon._generate_summary()
    assert s["offline_by_design_nodes"] == ["relay-001"]
    assert s["non_responding_nodes"] == []
