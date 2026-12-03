# agents/test_share_announce_agent.py
"""Agent-side tests for the share_announce fan-out (MRL #146 2.3, 2026-12-03).

The strategy timeline is covered by test_selfish_strategy.py; these test the
RPC machinery in SelfishMinerAgent that delivers A1 and the withheld shares
to every registry node: target enumeration, per-node A1-before-shares
ordering (a share whose parent is unknown at the node is dropped before its
first-seen time is stamped), relay-off submission, retry on failure, and
the re-read that picks up shares mined after the announcement began."""
from unittest.mock import MagicMock

from agents.monero_rpc import RPCError
from agents.selfish_miner import SelfishMinerAgent


def _make_announce_agent(extra=()):
    a = SelfishMinerAgent(
        agent_id="attacker-miner",
        attributes=[["strategy", "share_announce"],
                    ["bridge_agent", "attacker-bridge"],
                    ["attack_start_height", "0"],
                    ["reaction_delay_ms", "200"]] + [list(kv) for kv in extra])
    a.logger = MagicMock()
    a.daemon_rpc = MagicMock()
    a.bridge_rpc = MagicMock()
    a.bridge_rpcs = [a.bridge_rpc]
    a.native_started = True
    a._native_run_iteration = MagicMock(return_value=1.0)
    return a


def _share(sid, blob, height):
    return {"id": sid, "blob": blob, "height": height, "slot": 0, "recv_ms": 1, "local": True}


def test_connect_announce_targets_takes_every_registry_node_but_self_and_islands():
    a = _make_announce_agent(extra=[["islands", "island-1"]])
    a.read_shared_state = MagicMock(return_value={"agents": [
        {"id": "attacker-miner", "ip_addr": "10.0.0.1", "daemon_rpc_port": 18081},
        {"id": "honest-1", "ip_addr": "10.0.0.2", "daemon_rpc_port": 18082},
        {"id": "relay-1", "ip_addr": "10.0.0.3", "daemon_rpc_port": 18083},
        {"id": "island-1", "ip_addr": "10.0.0.4", "daemon_rpc_port": 18084},
        {"id": "no-port-agent", "ip_addr": "10.0.0.5"},
    ]})
    a._connect_announce_targets()
    assert sorted(a._announce_connected_ids) == ["honest-1", "relay-1"]
    assert len(a._announce_rpcs) == 2


def test_start_share_announce_records_a1_tip_height_and_blob():
    a = _make_announce_agent()
    a.daemon_rpc.get_block.return_value = {"blob": "a1blob", "block_header": {"hash": "a1hash"}}
    a._start_share_announce(100)
    job = a._announce_job
    assert job is not None
    assert job["fork"] == 100 and job["tip"] == "a1hash" and job["height"] == 101
    assert job["a1_blob"] == "a1blob" and job["a1_sent"] == set() and job["done"] == {}


def test_start_share_announce_without_a_blob_sets_no_job():
    a = _make_announce_agent()
    a.daemon_rpc.get_block.return_value = {"block_header": {"hash": "a1hash"}}
    a._start_share_announce(100)
    assert a._announce_job is None
    a.daemon_rpc.get_block.side_effect = RPCError("read failed")
    a._start_share_announce(100)
    assert a._announce_job is None


def test_pump_submits_a1_then_each_share_with_relay_off_to_every_node():
    a = _make_announce_agent()
    a.daemon_rpc.get_block.return_value = {"blob": "a1blob", "block_header": {"hash": "a1hash"}}
    a._start_share_announce(100)
    n1, n2 = MagicMock(), MagicMock()
    a._announce_rpcs = [n1, n2]
    a._announce_connected_ids = {"honest-1", "relay-1"}
    a.daemon_rpc.sim_get_workshares.return_value = [_share("s1", "b1", 101), _share("s2", "b2", 101)]
    a._pump_share_announce()
    for n in (n1, n2):
        n.submit_block.assert_called_once_with("a1blob")
        assert [c.args for c in n.sim_submit_workshare.call_args_list] == [("b1", 101), ("b2", 101)]
        for c in n.sim_submit_workshare.call_args_list:
            assert c.kwargs.get("relay") is False
    # everything delivered: no re-submission on a second pump with no new shares
    n1.reset_mock()
    a._pump_share_announce()
    n1.submit_block.assert_not_called()
    n1.sim_submit_workshare.assert_not_called()


def test_pump_skips_shares_of_a_node_whose_a1_failed_and_retries_both():
    # Ordering is load-bearing: a share arriving before its parent A1 is
    # dropped BEFORE the first-seen stamp, defusing the attack at that node.
    a = _make_announce_agent()
    a.daemon_rpc.get_block.return_value = {"blob": "a1blob", "block_header": {"hash": "a1hash"}}
    a._start_share_announce(100)
    n1, n2 = MagicMock(), MagicMock()
    n1.submit_block.side_effect = RPCError("node down")
    a._announce_rpcs = [n1, n2]
    a.daemon_rpc.sim_get_workshares.return_value = [_share("s1", "b1", 101)]
    a._pump_share_announce()
    n1.sim_submit_workshare.assert_not_called()          # no share before its parent
    n2.submit_block.assert_called_once_with("a1blob")
    n2.sim_submit_workshare.assert_called_once_with("b1", 101, relay=False)
    # node recovers: both A1 and the share go through on the next pump
    n1.submit_block.side_effect = None
    n1.reset_mock()
    a._pump_share_announce()
    n1.submit_block.assert_called_once_with("a1blob")
    n1.sim_submit_workshare.assert_called_once_with("b1", 101, relay=False)


def test_pump_retries_a_failed_share_and_picks_up_shares_mined_since():
    a = _make_announce_agent()
    a.daemon_rpc.get_block.return_value = {"blob": "a1blob", "block_header": {"hash": "a1hash"}}
    a._start_share_announce(100)
    n1 = MagicMock()
    a._announce_rpcs = [n1]
    a.daemon_rpc.sim_get_workshares.return_value = [_share("s1", "b1", 101)]
    a._pump_share_announce()
    assert a._announce_job["done"][0] == {"s1"}
    # a later tick: s1's RPC fails once (already done, not resent), and a
    # share mined in the meantime appears in the re-read and is delivered
    a.daemon_rpc.sim_get_workshares.return_value = [_share("s1", "b1", 101), _share("s2", "b2", 101)]
    n1.sim_submit_workshare.side_effect = RPCError("busy")
    n1.reset_mock()
    a._pump_share_announce()
    n1.submit_block.assert_not_called()                                       # A1 already delivered
    n1.sim_submit_workshare.assert_called_once_with("b2", 101, relay=False)   # s1 not resent
    assert "s2" not in a._announce_job["done"][0]                             # failed: retried later
    n1.sim_submit_workshare.side_effect = None
    n1.reset_mock()
    a._pump_share_announce()
    n1.sim_submit_workshare.assert_called_once_with("b2", 101, relay=False)
    assert a._announce_job["done"][0] == {"s1", "s2"}


def test_pump_without_targets_or_registry_does_nothing():
    a = _make_announce_agent()
    a._announce_rpcs = []
    a.read_shared_state = MagicMock(return_value={})
    a._pump_share_announce()
    a.daemon_rpc.sim_get_workshares.assert_not_called()
