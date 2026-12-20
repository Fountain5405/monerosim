"""AGT-15: a height is credited to the miner whose locally added block is the
main chain's block there (by hash), not to the first miner whose log is read.
Locally added blocks that lost are counted as orphans of that miner.
"""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.simulation_monitor import SimulationMonitorAgent
from agents.simulation_monitor.log_parser import parse_local_blocks

FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "C"


@pytest.fixture(autouse=True)
def _stub_agent_discovery(mocker):
    mocker.patch("agents.simulation_monitor.AgentDiscovery.__init__", return_value=None)


@pytest.fixture
def agent(shared_dir):
    return SimulationMonitorAgent(agent_id="simulation-monitor", shared_dir=shared_dir, attributes=[])


def H(name):
    """A 64-hex block id for a readable name."""
    return name.encode().hex().ljust(64, "0")


def add_block(log, thread, height, block_hash):
    with open(log, "a") as f:
        for tail in ("+++++ BLOCK SUCCESSFULLY ADDED", f"id:\t<{block_hash}>", f"PoW:\t<{'b' * 64}>",
                     f"HEIGHT {height}, difficulty:\t5"):
            f.write(f"2000-01-01 00:00:01.000\t[{thread}]\tINFO\tblockchain\tsrc/x.cpp:1\t{tail}\n")


def read_logs(agent, tmp_path, logs):
    """logs: ordered {agent_id: [(thread, height, hash), ...]}; the monitor polls them in that order."""
    agent.daemon_log_files, agent.log_file_positions = {}, {}
    for agent_id, blocks in logs.items():
        log = tmp_path / f"{agent_id}.log"
        for b in blocks:
            add_block(log, *b)
        agent.daemon_log_files[agent_id] = str(log)
        agent.log_file_positions[str(log)] = 0
    agent._parse_daemon_logs_for_mining()


def reference(agent, chain, tip=None):
    """A reference daemon whose main chain is {height: hash}; get_info height = tip + 1."""
    ref = MagicMock()
    ref.get_block_header_by_height.side_effect = lambda h: {"hash": chain.get(h, "")}
    agent.reference_daemon, agent.reference_agent_id = ref, "ref"
    tip = max(chain) if tip is None else tip
    return {"ref": {"daemon": {"height": tip + 1, "synced": True}}}


def test_log_parser_returns_the_hash_of_the_added_block():
    assert parse_local_blocks((FIX / "quickstart_miner-001.rpc_added.log").read_text()) == [
        (7, "184f79df76a40b6ed8dd5ae15943a665c673b18979b4a2c78590888a0568dd23")]
    native = parse_local_blocks((FIX / "mainnet_smoke_miner-001.native_added.log").read_text())
    assert len(native) == 1 and native[0][0] == 7 and len(native[0][1]) == 64
    assert parse_local_blocks((FIX / "quickstart_miner-001.p2p_added.log").read_text()) == []


def test_fork_the_miner_whose_block_is_on_the_main_chain_gets_the_height(agent, tmp_path):
    # miner-001 is polled first and lost the race at height 5; old rule: it got the height.
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5")), ("RPC0", 7, H("a7"))],
                                "miner-002": [("RPC0", 5, H("b5")), ("RPC0", 6, H("b6"))]})
    nd = reference(agent, {5: H("b5"), 6: H("b6"), 7: H("a7"), 8: H("x8")})
    agent._credit_local_blocks(nd)
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1, "miner-002": 2}
    assert agent.orphaned_blocks_by_agent == {"miner-001": 1}
    assert agent.blocks_mined_by_height == {5: "miner-002", 6: "miner-002", 7: "miner-001"}
    assert not agent.pending_local_blocks


def test_second_polled_miner_keeps_credit_for_its_main_chain_blocks(agent, tmp_path):
    # Both blocks at height 5 are on the main chain's side of a different split:
    # heights 5 and 6 are miner-002's, 7 miner-001's, none of them orphaned.
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 7, H("a7"))],
                                "miner-002": [("miner 0", 5, H("b5")), ("miner 0", 6, H("b6"))]})
    agent._credit_local_blocks(reference(agent, {5: H("b5"), 6: H("b6"), 7: H("a7"), 8: H("x8")}))
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1, "miner-002": 2}
    assert agent.orphaned_blocks_by_agent == {}


def test_sum_of_credits_is_the_number_of_main_chain_blocks_mined(agent, tmp_path):
    read_logs(agent, tmp_path, {
        "miner-001": [("RPC0", h, H(f"a{h}")) for h in range(1, 11)],
        "miner-002": [("RPC0", h, H(f"b{h}")) for h in range(5, 15)]})
    chain = {h: H(f"a{h}") if (h < 5 or (h % 3 and h <= 10)) else H(f"b{h}") for h in range(1, 15)}
    chain[15] = H("x")
    agent._credit_local_blocks(reference(agent, chain))
    assert sum(agent.total_blocks_mined_by_agent.values()) == 14
    assert sum(agent.total_blocks_mined_by_agent.values()) + sum(agent.orphaned_blocks_by_agent.values()) == 20


def test_a_block_waits_for_its_successor_unless_final(agent, tmp_path):
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5"))]})
    nd = reference(agent, {5: H("a5")})            # tip is 5: no block on top of it yet
    agent._credit_local_blocks(nd)
    assert agent.total_blocks_mined_by_agent == {} and len(agent.pending_local_blocks) == 1
    agent._credit_local_blocks(nd, final=True)
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1} and not agent.pending_local_blocks


def test_nothing_is_decided_without_a_reference_daemon(agent, tmp_path):
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5"))]})
    agent._credit_local_blocks({})
    assert agent.total_blocks_mined_by_agent == {} and len(agent.pending_local_blocks) == 1


def test_a_failing_reference_daemon_is_dropped_and_the_block_stays_pending(agent, tmp_path):
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5"))]})
    nd = reference(agent, {5: H("a5"), 6: H("x")})
    agent.reference_daemon.get_block_header_by_height.side_effect = RuntimeError("refused")
    agent._credit_local_blocks(nd)
    assert agent.reference_daemon is None and len(agent.pending_local_blocks) == 1


def test_a_block_read_twice_is_counted_once(agent, tmp_path):
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5"))]})
    for block in parse_local_blocks((tmp_path / "miner-001.log").read_text()):
        agent._record_block_mined("miner-001", *block)      # a rotated piece read again
    agent._credit_local_blocks(reference(agent, {5: H("a5"), 6: H("x")}))
    assert agent.total_blocks_mined_by_agent == {"miner-001": 1}


def test_per_node_figure_and_summary_field(agent, tmp_path):
    read_logs(agent, tmp_path, {"miner-001": [("RPC0", 5, H("a5"))], "miner-002": [("RPC0", 5, H("b5"))]})
    nd = reference(agent, {5: H("b5"), 6: H("x")})
    for m in ("miner-001", "miner-002"):
        nd[m] = {"daemon": {"height": 6, "blocks_mined_total": 0}}
    agent._credit_local_blocks(nd)
    assert nd["miner-002"]["daemon"]["blocks_mined_total"] == 1
    assert nd["miner-001"]["daemon"]["blocks_mined_total"] == 0
    agent._record_history_cycle({"timestamp": 1.0, "cycle": 1, "simulation_time": "t",
                                 "network_metrics": {"total_nodes": 3}, "node_data": {}})
    s = agent._generate_summary()
    assert s["orphaned_blocks_by_miner"] == {"miner-001": 1, "miner-002": 0}


def test_final_poll_rereads_the_logs_before_crediting(shared_dir, mocker):
    from agents.test_simulation_monitor_final_poll import make_agent, run_until_stop
    agent, clock, polls = make_agent(shared_dir, mocker, 3600, cycle_s=120)
    run_until_stop(agent, clock, 3600)
    # one read per cycle, plus one more on the final cycle
    assert agent._parse_daemon_logs_for_mining.call_count == len(polls) + 1
