"""MEAS-13: one last poll shortly before the stop time, then a final report.

Shadow stops processes without running their cleanup, so the monitor's own
cleanup path (which wrote status "completed") never ran and final_report.json
said "running" with figures up to one poll interval old.
"""
import json

import pytest

from agents.base_agent import SHADOW_EPOCH
from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.agent import (
    FINAL_POLL_MIN_LEAD_S,
    final_poll_start,
    next_poll_delay,
)


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)


# ---------------------------------------------------------------------------
# The scheduling rule (pure)
# ---------------------------------------------------------------------------
def test_final_poll_starts_twice_the_last_cycle_before_the_stop():
    assert final_poll_start(1000.0, 100.0) == 800.0


def test_final_poll_lead_has_a_30s_floor():
    assert final_poll_start(1000.0, 0.0) == 1000.0 - FINAL_POLL_MIN_LEAD_S
    assert final_poll_start(1000.0, 10.0) == 970.0   # 2 x 10 < 30


def test_regular_poll_is_replaced_by_the_final_one_when_it_would_land_after_it():
    # 300 s interval, final poll starts in 100 s: sleep to it, not 300 s
    assert next_poll_delay(now=0, poll_interval=300, final_at=100) == 100
    # a regular poll fits before the final one
    assert next_poll_delay(now=0, poll_interval=300, final_at=500) == 300
    # already past the final start: no negative sleep
    assert next_poll_delay(now=200, poll_interval=300, final_at=100) == 0
    # no stop time: unchanged behaviour
    assert next_poll_delay(now=0, poll_interval=300, final_at=None) == 300


# ---------------------------------------------------------------------------
# The agent loop, on a fake clock
# ---------------------------------------------------------------------------
class Clock:
    def __init__(self, start):
        self.now = start

    def time(self):
        return self.now


def make_agent(shared_dir, mocker, stop_time, cycle_s, poll_interval=300):
    """An agent whose every poll takes `cycle_s` sim seconds and does nothing else."""
    agent = SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir,
                                   attributes=[], poll_interval=poll_interval,
                                   stop_time=stop_time)
    clock = Clock(SHADOW_EPOCH + 5)
    mocker.patch("agents.simulation_monitor.agent.time", clock)
    polls = []

    def collect():
        polls.append(clock.now)
        clock.now += cycle_s
        return {}

    mocker.patch.object(agent, "_discover_daemon_log_files")
    mocker.patch.object(agent, "_parse_daemon_logs_for_mining")
    mocker.patch.object(agent, "_collect_node_data", side_effect=collect)
    mocker.patch.object(agent, "_analyze_network_health", return_value={})
    mocker.patch.object(agent, "_track_transactions_and_blocks")
    mocker.patch.object(agent, "_write_status_update")
    # a regular poll leaves a "running" report, as the real one does
    mocker.patch.object(agent, "_store_historical_data",
                        side_effect=lambda *_: agent._update_final_report())
    return agent, clock, polls


def run_until_stop(agent, clock, stop_time):
    """Mimic BaseAgent.run's loop until Shadow's stop time."""
    stop = SHADOW_EPOCH + stop_time
    while clock.now < stop:
        sleep = agent.run_iteration() or 1.0
        clock.now += sleep


def report(shared_dir):
    return json.loads((shared_dir / "monitoring" / "final_report.json").read_text())


@pytest.mark.parametrize("stop_time,cycle_s", [(3600, 5), (3600, 120), (7200, 40), (100, 5)])
def test_final_poll_finishes_before_the_stop_and_report_is_final(
        shared_dir, mocker, stop_time, cycle_s):
    agent, clock, polls = make_agent(shared_dir, mocker, stop_time, cycle_s)
    run_until_stop(agent, clock, stop_time)

    stop = SHADOW_EPOCH + stop_time
    last_start = polls[-1]
    # the final poll started at least max(2 x cycle, 30 s) before the stop ...
    assert last_start <= stop - max(2 * cycle_s, 30) + 1.0
    # ... and so was over before it, with at least one more cycle of room
    assert last_start + cycle_s <= stop - cycle_s
    r = report(shared_dir)
    assert r["status"] == "completed"
    assert r["total_cycles"] == len(polls)
    # nothing polls (and overwrites the report) after the final poll
    assert len(polls) == agent.cycle_count


def test_regular_polls_keep_their_interval_until_the_final_one(shared_dir, mocker):
    agent, clock, polls = make_agent(shared_dir, mocker, 3600, cycle_s=5)
    run_until_stop(agent, clock, 3600)
    gaps = [round(b - a) for a, b in zip(polls, polls[1:])]
    assert gaps[0] == 305                  # 300 s sleep + the 5 s the cycle took
    assert all(g == 305 for g in gaps[:-1])
    assert gaps[-1] <= 305                 # the last gap is shortened to the final poll


def test_report_is_running_before_the_final_poll(shared_dir, mocker):
    agent, clock, polls = make_agent(shared_dir, mocker, 3600, cycle_s=5)
    agent.run_iteration()                  # first poll, well before the stop
    assert report(shared_dir)["status"] == "running"


def test_without_a_stop_time_nothing_changes(shared_dir, mocker):
    agent, clock, polls = make_agent(shared_dir, mocker, None, cycle_s=5)
    assert agent.run_iteration() == 300
    assert report(shared_dir)["status"] == "running"


def test_stop_time_shorter_than_the_lead_makes_the_first_poll_final(shared_dir, mocker):
    agent, clock, polls = make_agent(shared_dir, mocker, 20, cycle_s=1)
    agent.run_iteration()
    assert report(shared_dir)["status"] == "completed"
    assert len(polls) == 1


def test_cli_accepts_stop_time():
    args = SimulationMonitorAgent.create_argument_parser().parse_args(
        ["--id", "m", "--stop-time", "21600"])
    assert args.stop_time == 21600.0
    assert SimulationMonitorAgent.create_argument_parser().parse_args(["--id", "m"]).stop_time is None
