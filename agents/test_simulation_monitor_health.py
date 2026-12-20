"""AGT-4: the monitor reads the agent_health stream and reports agents that
ended the run in a failure state, plus the "agents_healthy" criterion."""
import pytest

from agents.base_agent import BaseAgent
from agents.simulation_monitor import SimulationMonitorAgent


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)
    mocker.patch.object(SimulationMonitorAgent, "_tx_workload_expected", return_value=True)


class _Writer(BaseAgent):
    def _setup_agent(self):
        pass

    def run_iteration(self):
        return 1.0


@pytest.fixture
def agent(shared_dir):
    a = SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir,
                               attributes=[], poll_interval=300)
    a._record_history_cycle({"timestamp": 1.0, "cycle": 1, "simulation_time": "t",
                             "network_metrics": {"total_nodes": 3}, "node_data": {}})
    return a


def health(shared_dir, agent_id, *events):
    w = _Writer(agent_id=agent_id, shared_dir=shared_dir)
    for e in events:
        w.record_health(e, "x")


def test_no_stream_is_healthy(agent):
    s = agent._generate_summary()
    assert s["success_criteria"]["agents_healthy"] is True
    assert (s["agents_failed_count"], s["agents_failed"], s["agents_with_failure_events"]) == (0, [], 0)


def test_agent_left_in_wallet_lost_is_counted(agent, shared_dir):
    health(shared_dir, "user-001", "setup_failed", "recovered")      # failed, then fine
    health(shared_dir, "user-002", "wallet_lost")                    # still lost at the end
    health(shared_dir, "user-003", "setup_failed")                   # never came up
    health(shared_dir, "user-004", "wallet_lost", "recovered", "wallet_lost")
    s = agent._generate_summary()
    assert s["agents_failed_count"] == 3
    assert s["agents_failed"] == ["user-002", "user-003", "user-004"]
    assert s["agents_with_failure_events"] == 4
    assert s["success_criteria"]["agents_healthy"] is False


def test_all_recovered_passes_but_failure_events_are_counted(agent, shared_dir):
    health(shared_dir, "user-001", "wallet_lost", "recovered")
    s = agent._generate_summary()
    assert s["agents_failed_count"] == 0
    assert s["agents_with_failure_events"] == 1
    assert s["success_criteria"]["agents_healthy"] is True
