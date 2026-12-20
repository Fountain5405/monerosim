"""B5-1: a failure while the agent's own daemon is offline by design, or within
HEALTH_RECOVERY_ALLOWANCE_S of its return, does not count toward "Agents healthy"."""
from unittest.mock import MagicMock

import pytest

from agents.base_agent import BaseAgent, SHADOW_EPOCH
from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.agent import HEALTH_RECOVERY_ALLOWANCE_S, daemon_settled_between

WINDOWS = [[1000, 5000], [9000, None]]


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)
    mocker.patch.object(SimulationMonitorAgent, "_tx_workload_expected", return_value=True)


class _Writer(BaseAgent):
    def _setup_agent(self):
        pass

    def run_iteration(self):
        return 1.0


class Clock:
    def __init__(self, sim_s):
        self.sim_s = sim_s

    def time(self):
        return SHADOW_EPOCH + self.sim_s


@pytest.fixture
def mon(shared_dir, mocker):
    a = SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir,
                               attributes=[], poll_interval=300)
    a._record_history_cycle({"timestamp": 1.0, "cycle": 1, "simulation_time": "t",
                             "network_metrics": {"total_nodes": 3}, "node_data": {}})
    mocker.patch("agents.simulation_monitor.agent.time", Clock(20000))
    a.discovery = MagicMock()
    return a


def run(mon, shared_dir, windows, *events, agent_id="user-001"):
    """events: (sim_seconds, event) pairs, written as agent_health records."""
    entry = {"id": agent_id}
    if windows != "absent":
        entry["daemon_online_windows"] = windows
    mon.discovery.get_agent_registry.return_value = {"agents": [entry]}
    w = _Writer(agent_id=agent_id, shared_dir=shared_dir)
    for t, ev in events:
        w.append_shared_record("agent_health", {"agent_id": agent_id, "event": ev, "detail": "",
                                                "timestamp": SHADOW_EPOCH + t})
    return mon._agent_health()


def test_a_left_for_good_is_offline_by_design(mon, shared_dir):
    h = run(mon, shared_dir, [[1000, 5000]], (6000, "wallet_lost"))
    assert h == {"failed": [], "ever_failed": 0, "failed_offline_by_design": ["user-001"]}


def test_b_recovered_after_the_daemon_came_back(mon, shared_dir):
    h = run(mon, shared_dir, WINDOWS, (6000, "wallet_lost"), (9300, "recovered"))
    assert h == {"failed": [], "ever_failed": 0, "failed_offline_by_design": []}


def test_c_still_lost_long_after_the_daemon_returned(mon, shared_dir):
    h = run(mon, shared_dir, WINDOWS, (6000, "wallet_lost"))
    assert h == {"failed": ["user-001"], "ever_failed": 1, "failed_offline_by_design": []}


def test_d_failure_with_the_daemon_up_counts_even_if_recovered(mon, shared_dir):
    h = run(mon, shared_dir, WINDOWS, (3000, "wallet_lost"), (3100, "recovered"))
    assert h == {"failed": [], "ever_failed": 1, "failed_offline_by_design": []}


def test_e_daemon_back_less_than_the_allowance_ago(mon, shared_dir):
    h = run(mon, shared_dir, [[19500, None]], (19800, "wallet_lost"))
    assert h == {"failed": [], "ever_failed": 0, "failed_offline_by_design": ["user-001"]}


@pytest.mark.parametrize("windows", ["absent", None, []])
def test_f_no_windows_every_failure_counts(mon, shared_dir, windows):
    h = run(mon, shared_dir, windows, (6000, "wallet_lost"))
    assert h == {"failed": ["user-001"], "ever_failed": 1, "failed_offline_by_design": []}


def test_f_agent_missing_from_the_registry_counts(mon, shared_dir):
    run(mon, shared_dir, WINDOWS, (6000, "wallet_lost"), agent_id="user-002")
    mon.discovery.get_agent_registry.return_value = {"agents": []}
    assert mon._agent_health()["failed"] == ["user-002"]


def test_g_setup_failed_follows_the_same_rules(mon, shared_dir):
    assert run(mon, shared_dir, [[1000, 5000]], (6000, "setup_failed"))["failed"] == []
    assert run(mon, shared_dir, WINDOWS, (6000, "setup_failed"), agent_id="user-002")["failed"] == ["user-001", "user-002"]


def test_summary_carries_the_offline_by_design_ids(mon, shared_dir):
    run(mon, shared_dir, [[1000, 5000]], (6000, "wallet_lost"))
    s = mon._generate_summary()
    assert s["agents_failed_offline_by_design"] == ["user-001"]
    assert s["agents_failed"] == [] and s["success_criteria"]["agents_healthy"] is True


def test_daemon_settled_between():
    f = daemon_settled_between
    assert HEALTH_RECOVERY_ALLOWANCE_S == 600.0
    assert f(None, 0, 1) and f([], 0, 1)
    assert f("junk", 0, 1) and f([["a", None]], 0, 1)          # malformed: as absent
    assert f([[0, None]], 700, 701)
    assert not f([[0, None]], 100, 600)                         # within the allowance
    assert not f([[0, 1000]], 1100, 5000)                       # window closed before a
    assert f([[0, 1000]], 100, 5000)
