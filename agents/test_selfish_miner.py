from unittest.mock import MagicMock
import pytest
from agents.selfish_miner import SelfishMinerAgent
from agents.monero_rpc import RPCError


def _make_agent(strategy="eyal_sirer", start_height=0, reaction_ms=200, extra=()):
    a = SelfishMinerAgent(
        agent_id="attacker-miner",
        attributes=[["strategy", strategy],
                    ["bridge_agent", "attacker-bridge"],
                    ["attack_start_height", str(start_height)],
                    ["reaction_delay_ms", str(reaction_ms)]] + [list(kv) for kv in extra],
    )
    a.logger = MagicMock()
    # Own daemon (offline miner) and bridge daemon are mocked.
    a.daemon_rpc = MagicMock()
    a.bridge_rpc = MagicMock()
    a.bridge_rpcs = [a.bridge_rpc]
    a.native_started = True            # skip real start_mining
    a._native_run_iteration = MagicMock(return_value=1.0)
    a._ensure_strategy(0)
    return a


def test_reads_attributes():
    a = _make_agent(strategy="eyal_sirer", start_height=5, reaction_ms=150)
    assert a.strategy_name == "eyal_sirer"
    assert a.bridge_agent_ids == ["attacker-bridge"]
    assert a.attack_start_height == 5
    assert abs(a._reaction_interval_s() - 0.15) < 1e-9


def test_connect_bridge_reads_registry(monkeypatch):
    a = SelfishMinerAgent(
        agent_id="attacker-miner",
        attributes=[["strategy", "honest"], ["bridge_agent", "attacker-bridge"]],
    )
    a.logger = MagicMock()
    a.read_shared_state = MagicMock(return_value={
        "agents": [
            {"id": "attacker-miner", "ip_addr": "11.0.0.1", "daemon_rpc_port": 28081},
            {"id": "attacker-bridge", "ip_addr": "11.0.0.2", "daemon_rpc_port": 28082},
        ]
    })
    assert a._connect_bridges() is True
    assert a.bridge_rpc.url == "http://11.0.0.2:28082/json_rpc"


def test_connect_bridge_missing_returns_false():
    a = SelfishMinerAgent(agent_id="attacker-miner",
                          attributes=[["bridge_agent", "nope"]])
    a.logger = MagicMock()
    a.read_shared_state = MagicMock(return_value={"agents": []})
    assert a._connect_bridges() is False
    assert a.bridge_rpcs == []


def test_forward_public_blocks_submits_new_honest_blocks():
    a = _make_agent()
    a.bridge_rpc.get_block.side_effect = lambda height: {"blob": f"pub{height}"}
    a._forward_public_blocks(pub_height=3)   # indexes 0,1,2
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["pub0", "pub1", "pub2"]
    assert a._forwarded_index == 2
    # Idempotent: a second call with no new blocks submits nothing more.
    a.daemon_rpc.submit_block.reset_mock()
    a._forward_public_blocks(pub_height=3)
    a.daemon_rpc.submit_block.assert_not_called()


# --- use_honest_shares (2026-10-19) ---------------------------------------

def _share(i, tip="aa", height=5):
    """One sim_get_workshares entry: share s<i> on parent `tip`."""
    return {"id": f"s{i}", "height": height, "prev_id": tip, "slot": 1 + i,
            "recv_ms": 1000 + i, "local": False, "blob": f"blob{i}"}


def _sharing_agent():
    return _make_agent(extra=[("use_honest_shares", "true")])


def _loop_agent(use_honest_shares, miner_tip, bridge_tip):
    """run_iteration with both chains at height 5 and the strategy and the
    block feed stubbed out, so only the share relay reaches the share RPCs."""
    a = _sharing_agent() if use_honest_shares else _make_agent()
    a._start_synced = True
    a.strategy = MagicMock()
    a.strategy.update.return_value = MagicMock(release_to=None, forward_to=None, adopt_public=False)
    a._forward_public_blocks = MagicMock()
    a.bridge_rpc.get_info.return_value = {"height": 5, "top_block_hash": bridge_tip}
    a.daemon_rpc.get_info.return_value = {"height": 5, "top_block_hash": miner_tip}
    a.bridge_rpc.sim_get_workshares.return_value = [_share(0), _share(1)]
    return a


def test_use_honest_shares_is_off_by_default():
    assert _make_agent().use_honest_shares is False
    assert _sharing_agent().use_honest_shares is True


def test_run_iteration_reads_no_shares_when_off():
    a = _loop_agent(False, "aa", "aa")
    a.run_iteration()
    a.bridge_rpc.sim_get_workshares.assert_not_called()
    a.daemon_rpc.sim_submit_workshare.assert_not_called()


def test_run_iteration_hands_the_bridge_shares_on_the_public_tip_to_the_miner():
    a = _loop_agent(True, "aa", "aa")
    a.run_iteration()
    a.bridge_rpc.sim_get_workshares.assert_called_once_with(prev_id="aa", min_height=5)
    assert [c.args for c in a.daemon_rpc.sim_submit_workshare.call_args_list] == [("blob0", 5), ("blob1", 5)]


def test_run_iteration_reads_no_shares_while_the_miner_tip_is_private():
    # The miner's tip is not the bridge's: it is mining on its own private
    # block, and a share fits only a child of the block it was mined on.
    a = _loop_agent(True, "priv", "aa")
    a.run_iteration()
    a.bridge_rpc.sim_get_workshares.assert_not_called()
    a.daemon_rpc.sim_submit_workshare.assert_not_called()


def test_relay_honest_shares_hands_each_share_over_once_per_tip():
    a = _sharing_agent()
    a.bridge_rpc.sim_get_workshares.return_value = [_share(0), _share(1)]
    a._relay_honest_shares(5, "aa", "aa")
    a.bridge_rpc.sim_get_workshares.return_value = [_share(0), _share(1), _share(2)]
    a._relay_honest_shares(5, "aa", "aa")          # next tick: only s2 is new
    assert [c.args[0] for c in a.daemon_rpc.sim_submit_workshare.call_args_list] == ["blob0", "blob1", "blob2"]
    a.bridge_rpc.sim_get_workshares.return_value = [_share(7, tip="bb", height=6)]
    a._relay_honest_shares(6, "bb", "bb")          # a new public tip
    assert a.daemon_rpc.sim_submit_workshare.call_args_list[-1].args == ("blob7", 6)
    assert a._hs_submitted == 4


def test_relay_honest_shares_retries_a_share_whose_submit_failed():
    a = _sharing_agent()
    a.bridge_rpc.sim_get_workshares.return_value = [_share(0)]
    a.daemon_rpc.sim_submit_workshare.side_effect = [RPCError("Request failed: timeout"), True]
    a._relay_honest_shares(5, "aa", "aa")
    a._relay_honest_shares(5, "aa", "aa")
    assert a.daemon_rpc.sim_submit_workshare.call_count == 2
    assert a._hs_submitted == 1
    assert a.use_honest_shares is True


def test_relay_honest_shares_stops_loudly_on_a_daemon_without_the_share_rpcs():
    a = _sharing_agent()
    a.bridge_rpc.sim_get_workshares.side_effect = RPCError(
        "RPC error: {'code': -32601, 'message': 'Method not found'}")
    a._relay_honest_shares(5, "aa", "aa")
    assert a.use_honest_shares is False
    a.logger.error.assert_called_once()
    a.daemon_rpc.sim_submit_workshare.assert_not_called()


def test_sim_workshare_rpcs_build_their_requests(monkeypatch):
    from agents.monero_rpc import MoneroRPC
    rpc = MoneroRPC("127.0.0.1", 1)
    calls = []
    replies = iter([{"status": "OK", "workshares": [_share(0)]},
                    {"status": "OK"},                       # epee drops an empty array
                    {"status": "OK", "fresh": True}])
    monkeypatch.setattr(rpc, "_make_request", lambda m, p=None: calls.append((m, p)) or next(replies))
    assert rpc.sim_get_workshares(prev_id="aa", min_height=5) == [_share(0)]
    assert rpc.sim_get_workshares() == []
    assert rpc.sim_submit_workshare("blob0", 5) is True
    assert calls == [("sim_get_workshares", {"min_height": 5, "prev_id": "aa"}),
                     ("sim_get_workshares", {"min_height": 0}),
                     ("sim_submit_workshare", {"blob": "blob0", "height": 5})]


def test_sim_workshare_rpcs_raise_on_a_non_ok_status(monkeypatch):
    from agents.monero_rpc import MoneroRPC
    rpc = MoneroRPC("127.0.0.1", 1)
    monkeypatch.setattr(rpc, "_make_request", lambda m, p=None: {"status": "BUSY"})
    with pytest.raises(RPCError):
        rpc.sim_get_workshares(prev_id="aa")
    with pytest.raises(RPCError):
        rpc.sim_submit_workshare("blob0", 5)


def test_release_up_to_submits_private_blocks_to_bridge():
    a = _make_agent()
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"priv{height}"}
    a.bridge_rpcs = [a.bridge_rpc]
    a._release_up_to(1, 3)   # release_from=1 -> indexes 1,2,3
    submitted = [c.args[0] for c in a.bridge_rpc.submit_block.call_args_list]
    assert submitted == ["priv1", "priv2", "priv3"]
    assert a._released_index == 3


def test_release_tolerates_rejected_alt():
    a = _make_agent()
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a.bridge_rpc.submit_block.side_effect = [RPCError("Block not accepted"), {"status": "OK"}]
    a.bridge_rpcs = [a.bridge_rpc]
    a._release_up_to(0, 1)   # index 0 rejected (alt), index 1 accepted -> no raise
    assert a._released_index == 1


def test_run_iteration_reveal_win_releases_to_bridge():
    """Integration guard for review C1: a reveal-and-win must actually submit the
    withheld blocks to the bridge. With the pre-fix code (release range read from
    the post-update strategy.fork) this submitted nothing."""
    a = _make_agent(strategy="eyal_sirer")
    a.daemon_rpc.get_block.side_effect = lambda height: {
        "blob": f"priv{height}", "block_header": {"hash": f"ph{height}"}}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"pub{height}", "block_header": {"hash": f"hh{height}"}}

    # Tick 1: attacker 2 ahead (pub=1, priv=3) -> withhold, nothing to the bridge.
    a.bridge_rpc.get_info.return_value = {"height": 1}
    a.daemon_rpc.get_info.return_value = {"height": 3}
    a.run_iteration()
    assert a.bridge_rpc.submit_block.call_count == 0

    # Tick 2: honest catches to within one (pub=2, priv=3) -> reveal and win.
    a.bridge_rpc.get_info.return_value = {"height": 2}
    a.daemon_rpc.get_info.return_value = {"height": 3}
    a.run_iteration()
    assert a.bridge_rpc.submit_block.call_count >= 1   # winning blocks released


def test_forwarder_reforwards_on_honest_reorg():
    """Review C3: when an already-forwarded honest height changes hash (reorg),
    the forwarder must re-submit it to the offline miner."""
    a = _make_agent()
    hashes = {0: "x0", 1: "x1", 2: "x2"}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"b{height}.{hashes[height]}", "block_header": {"hash": hashes[height]}}
    a._forward_public_blocks(3, tip_hash="x2")   # forwards indexes 0,1,2
    a.daemon_rpc.submit_block.reset_mock()
    hashes[2] = "y2"                              # height 2 reorged (same height)
    a._forward_public_blocks(3, tip_hash="y2")
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["b2.y2"]                 # only the reorged block re-forwarded


def test_forwarder_reorg_forwards_parent_before_child():
    """Review C3 ordering (re-review): a reorg that RAISES the height
    (…,X1 -> …,Y1,Y2) must forward the new parent Y1 before child Y2, or the
    miner orphans Y2 and wedges. The pre-fix code forwarded Y2 first."""
    a = _make_agent()
    chain = {0: "g", 1: "X1"}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"b{height}.{chain[height]}", "block_header": {"hash": chain[height]}}
    a._forward_public_blocks(2, tip_hash="X1")    # forward g, X1
    a.daemon_rpc.submit_block.reset_mock()
    chain = {0: "g", 1: "Y1", 2: "Y2"}            # reorg: X1 replaced AND height grows
    a._forward_public_blocks(3, tip_hash="Y2")
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["b1.Y1", "b2.Y2"]        # parent Y1 strictly before child Y2


def test_forwarder_idle_tick_does_no_rpc_when_tip_unchanged():
    """The reorg rescan is gated on the tip hash, so a tick with no new block
    and an unchanged tip must not fetch anything (review perf note)."""
    a = _make_agent()
    chain = {0: "g", 1: "X1"}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"b{height}.{chain[height]}", "block_header": {"hash": chain[height]}}
    a._forward_public_blocks(2, tip_hash="X1")
    a.bridge_rpc.get_block.reset_mock()
    a._forward_public_blocks(2, tip_hash="X1")    # same tip, nothing new
    a.bridge_rpc.get_block.assert_not_called()


def test_bridges_attribute_parsed_as_list():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1, b2 ,b3"]])
    a.logger = MagicMock()
    assert a.bridge_agent_ids == ["b1", "b2", "b3"]


def test_bridge_agent_is_single_element_alias():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridge_agent", "only"]])
    a.logger = MagicMock()
    assert a.bridge_agent_ids == ["only"]


def test_connect_bridges_all_and_read_source():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1,b2"]])
    a.logger = MagicMock()
    a.read_shared_state = MagicMock(return_value={"agents": [
        {"id": "b1", "ip_addr": "10.0.0.1", "daemon_rpc_port": 28081},
        {"id": "b2", "ip_addr": "10.0.0.2", "daemon_rpc_port": 28082}]})
    assert a._connect_bridges() is True
    assert [r.url for r in a.bridge_rpcs] == [
        "http://10.0.0.1:28081/json_rpc", "http://10.0.0.2:28082/json_rpc"]
    assert a.bridge_rpc.url == "http://10.0.0.1:28081/json_rpc"


def test_connect_bridges_retries_missing():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1,b2"]])
    a.logger = MagicMock()
    a.read_shared_state = MagicMock(return_value={"agents": [
        {"id": "b1", "ip_addr": "10.0.0.1", "daemon_rpc_port": 28081}]})
    assert a._connect_bridges() is False and len(a.bridge_rpcs) == 1
    a.read_shared_state = MagicMock(return_value={"agents": [
        {"id": "b1", "ip_addr": "10.0.0.1", "daemon_rpc_port": 28081},
        {"id": "b2", "ip_addr": "10.0.0.2", "daemon_rpc_port": 28082}]})
    assert a._connect_bridges() is True and len(a.bridge_rpcs) == 2


def test_release_submits_to_all_bridges():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1,b2"]])
    a.logger = MagicMock(); a.daemon_rpc = MagicMock()
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    b1, b2 = MagicMock(), MagicMock(); a.bridge_rpcs = [b1, b2]; a.bridge_rpc = b1
    a._release_up_to(0, 1)
    assert [c.args[0] for c in b1.submit_block.call_args_list] == ["p0", "p1"]
    assert [c.args[0] for c in b2.submit_block.call_args_list] == ["p0", "p1"]


def test_forward_to_caps_forwarding():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1"]])
    a.logger = MagicMock(); a.daemon_rpc = MagicMock(); a.bridge_rpc = MagicMock()
    a.bridge_rpcs = [a.bridge_rpc]
    a.bridge_rpc.get_block.side_effect = lambda height: {"blob": f"h{height}"}
    a._forward_public_blocks(pub_height=5, tip_hash=None, forward_to=2)  # cap at index 1
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["h0", "h1"]          # indexes 0,1 only (forward_to=2 => heights <2)
    assert a._forwarded_index == 1


def test_trail_depth_attribute_flows_to_strategy():
    # Phase-2 gap fix: trail_depth from attributes must reach SelfishStrategy,
    # else stub_trail.yaml's trail_depth is inert (defaults to 1).
    a = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "trail_stubborn"], ["trail_depth", "2"], ["bridges", "b1"]])
    a.logger = MagicMock()
    assert a.trail_depth == 2
    a._ensure_strategy(0)
    assert a.strategy.trail_depth == 2 and a.strategy.name == "trail_stubborn"


def test_trail_depth_defaults_to_one():
    a = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "trail_stubborn"], ["bridges", "b1"]])
    a.logger = MagicMock()
    assert a.trail_depth == 1


def _make_island_agent():
    a = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "eyal_sirer"], ["bridges", "b1"], ["islands", "i1,i2"]])
    a.logger = MagicMock()
    a.daemon_rpc = MagicMock()
    a.bridge_rpc = MagicMock()
    a.bridge_rpcs = [a.bridge_rpc]
    a.native_started = True
    a._native_run_iteration = MagicMock(return_value=1.0)
    a.daemon_rpc.get_info.return_value = {"height": 0}
    i1, i2 = MagicMock(), MagicMock()
    i1.get_info.return_value = {"height": 0}
    i2.get_info.return_value = {"height": 0}
    a.island_rpcs = [i1, i2]
    a._connected_island_ids = {"i1", "i2"}
    a._island_pulled = [0, 0]
    a._ensure_strategy(0)
    return a, i1, i2


def test_islands_attribute_parses():
    a, _, _ = _make_island_agent()
    assert a.island_agent_ids == ["i1", "i2"]


def test_connect_islands_reads_registry():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1"], ["islands", "i1"]])
    a.logger = MagicMock()
    a.read_shared_state = MagicMock(return_value={"agents": [
        {"id": "b1", "ip_addr": "10.0.0.1", "daemon_rpc_port": 28081},
        {"id": "i1", "ip_addr": "10.0.0.9", "daemon_rpc_port": 28089}]})
    assert a._connect_islands() is True
    assert a.island_rpcs[0].url == "http://10.0.0.9:28089/json_rpc"
    assert a._island_pulled == [0]


def test_mirror_pushes_own_chain_to_every_island():
    a, i1, i2 = _make_island_agent()
    a.strategy.fork = 2                     # everything committed: gate transparent
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a._mirror_private_blocks(priv_height=2)            # count 2: indexes 0,1
    assert [c.args[0] for c in i1.submit_block.call_args_list] == ["p0", "p1"]
    assert [c.args[0] for c in i2.submit_block.call_args_list] == ["p0", "p1"]
    assert a._mirrored_index == 2
    # Watermark: no re-push of already-mirrored indexes
    i1.submit_block.reset_mock()
    a._mirror_private_blocks(priv_height=2)
    assert i1.submit_block.call_args_list == []


def test_mirror_resets_watermark_on_own_reorg():
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 2                     # everything committed: gate transparent
    a._mirrored_index = 3
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a._mirror_private_blocks(priv_height=2)      # own chain shrank: count 2
    assert a._mirrored_index == 2
    assert [c.args[0] for c in i1.submit_block.call_args_list] == ["p0", "p1"]


def test_pull_submits_island_main_chain_into_miner():
    # COUNT CONVENTION: get_info heights are counts; block indexes 0..count-1.
    a, i1, i2 = _make_island_agent()
    a.daemon_rpc.get_info.return_value = {"height": 0}   # miner has nothing
    i1.get_info.return_value = {"height": 2}             # island indexes 0,1
    i2.get_info.return_value = {"height": 1}             # island indexes 0
    i1.get_block.side_effect = lambda height: {"blob": f"v{height}", "block_header": {"hash": f"h{height}"}}
    i2.get_block.side_effect = lambda height: {"blob": f"w{height}", "block_header": {"hash": f"g{height}"}}
    a._pull_island_blocks()
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["v0", "v1", "w0"]
    assert a._island_pulled == [2, 1]                    # next index needed per island
    # Next tick with one new island block: only the new one moves.
    a.daemon_rpc.submit_block.reset_mock()
    i1.get_info.return_value = {"height": 3}
    a._pull_island_blocks()
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["v2"]


def test_run_iteration_pulls_islands_before_strategy_decision():
    # Order matters: victim blocks pulled in BEFORE the strategy update grow
    # the private lead the strategy reasons about.
    from agents.selfish_strategy import ReleaseDecision
    a, i1, _ = _make_island_agent()
    calls = []

    def fake_update(pub, priv, branch_weights=None, now_ms=None):
        calls.append(("strategy", pub, priv))
        return ReleaseDecision()

    a._pull_island_blocks = MagicMock(side_effect=lambda: calls.append("pull"))
    a._mirror_private_blocks = MagicMock(side_effect=lambda h: calls.append("mirror"))
    a._forward_public_blocks = MagicMock(side_effect=lambda *args, **kw: calls.append("forward"))
    a.strategy.update = MagicMock(side_effect=fake_update)
    a.bridge_rpc.get_info.return_value = {"height": 5, "top_block_hash": "t5"}
    heights = iter([{"height": 3}, {"height": 4}])   # before pull, after pull
    a.daemon_rpc.get_info.side_effect = lambda: next(heights)
    a.run_iteration()
    # pull victim blocks, mirror the merged chain out, THEN decide: the
    # strategy must see the post-pull height (4), not the pre-pull one (3).
    assert calls[0] == "pull" and calls[1] == "mirror"
    assert calls[2] == ("strategy", 5, 4)
    assert calls[3] == "forward"


def test_island_cash_out_fires_at_lead_and_commits():
    a, i1, i2 = _make_island_agent()
    a.strategy.fork = 10
    a._island_heights = [14, 12]          # max island height 14, pub 12 -> lead 2
    # chains agree through height 10 (fork == true ancestor), bridge adopts
    def blk(prefix):
        return lambda height: {"blob": f"{prefix}{height}",
                               "block_header": {"hash": f"{prefix}h{height}"}}
    a.daemon_rpc.get_block.side_effect = blk("m")
    a.bridge_rpc.get_block.side_effect = blk("m")
    a.bridge_rpc.get_info.return_value = {"height": 14}
    a._release_up_to = MagicMock()
    fired = a._island_cash_out(pub_height=12, priv_height=14)
    assert fired is True
    a._release_up_to.assert_called_once_with(11, 13)   # true ancestor (11), priv-1
    assert a.strategy.fork == 14                        # the win commits


def test_island_cash_out_holds_below_lead():
    a, _, _ = _make_island_agent()
    a.strategy.fork = 10
    a._island_heights = [13]             # lead 1 < 2
    a._release_up_to = MagicMock()
    assert a._island_cash_out(pub_height=12, priv_height=13) is False
    a._release_up_to.assert_not_called()
    assert a.strategy.fork == 10


def test_island_cash_out_noop_when_already_committed():
    a, _, _ = _make_island_agent()
    a.strategy.fork = 14                 # already at priv: nothing divergent
    a._island_heights = [16]
    a._release_up_to = MagicMock()
    assert a._island_cash_out(pub_height=12, priv_height=14) is False
    a._release_up_to.assert_not_called()


def test_island_cash_lead_attribute_default_and_override():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["bridges", "b1"], ["islands", "i1"]])
    assert a.island_cash_lead == 2
    b = SelfishMinerAgent(agent_id="atk", attributes=[
        ["bridges", "b1"], ["islands", "i1"], ["island_cash_lead", "3"]])
    b.logger = MagicMock()
    assert b.island_cash_lead == 3


def test_pull_submits_divergent_branch_heads_below_miner_tip():
    # v5/v8 (count convention): a victim-led branch's FIRST block sits at an
    # index the miner already holds its own block at. The v4 rule skipped it
    # ("stale"), orphaning the whole branch; the divergence-aware rule submits
    # it so monerod can adopt the branch when it is longer.
    a, i1, _ = _make_island_agent()
    a.daemon_rpc.get_info.return_value = {"height": 3}   # miner indexes 0-2
    i1.get_info.return_value = {"height": 3}
    i1.get_block.side_effect = lambda height: {"blob": f"x{height}", "block_header": {"hash": f"h{height}"}}
    a._pull_island_blocks()
    # first tick primes seen (below-count submits are harmless already-haves)
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["x0", "x1", "x2"]
    # island wins a race at index 3 with a victim branch 3,4 while the miner
    # also has its own 3 (count 4): the divergent head MUST be submitted
    a.daemon_rpc.get_info.return_value = {"height": 4}
    a.daemon_rpc.submit_block.reset_mock()
    i1.get_info.return_value = {"height": 5}
    def blk_at(height):
        if height >= 3:                      # the victim branch diverges at 3
            return {"blob": f"v{height}", "block_header": {"hash": f"vh{height}"}}
        return {"blob": f"x{height}", "block_header": {"hash": f"h{height}"}}
    i1.get_block.side_effect = blk_at
    a._pull_island_blocks()
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["v3", "v4"]
    # steady state: the miner ADOPTED the branch (count now 5) — nothing new,
    # nothing above the tip, nothing resubmitted
    a.daemon_rpc.submit_block.reset_mock()
    a.daemon_rpc.get_info.return_value = {"height": 5}
    a._pull_island_blocks()
    assert a.daemon_rpc.submit_block.call_args_list == []


def test_pull_detects_island_reorg_via_tip_hash():
    # The island's main flips to a different branch (mirror won a reorg
    # there): the tip-hash change triggers a rescan and re-pull of the
    # changed suffix, parent-first.
    a, i1, _ = _make_island_agent()
    a.daemon_rpc.get_info.return_value = {"height": 0}
    chain = {0: "a0", 1: "a1", 2: "a2"}
    i1.get_info.return_value = {"height": 3, "top_block_hash": "a2"}
    i1.get_block.side_effect = lambda height: {"blob": f"b{height}.{chain[height]}",
                                               "block_header": {"hash": chain[height]}}
    a._pull_island_blocks()
    # island reorgs: index 1's hash changes, tip becomes c2
    chain[1] = "c1"
    chain[2] = "c2"
    a.daemon_rpc.submit_block.reset_mock()
    i1.get_info.return_value = {"height": 3, "top_block_hash": "c2"}
    a._pull_island_blocks()
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["b1.c1", "b2.c2"]


def test_mirror_is_extension_only_from_island_count():
    # v4/v8: never push an index the island already has (first-seen would
    # file it as an alt and silently lose the victim's block there), and
    # never SKIP the index the island needs next — a skip orphans every
    # later block (monerod answers orphaned submits with status OK).
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 6                     # everything committed: gate transparent
    a._island_heights = [4]                        # island count 4: needs index 4
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a._mirror_private_blocks(priv_height=6)        # miner count 6: indexes 0-5
    assert [c.args[0] for c in i1.submit_block.call_args_list] == ["p4", "p5"]
    assert a._mirrored_index == 6


def test_mine_after_height_gates_native_start():
    # v6: an eclipsed victim must not mine before its daemon has synced the
    # island chain (any pre-sync block forks genesis and first-seen keeps
    # that fork forever). Default 0 = ungated (every existing miner).
    a = _make_agent()
    a.native_started = False
    a.wallet_address = "addr"
    a.daemon_rpc.get_info.return_value = {"height": 1}
    a.daemon_rpc.start_mining.return_value = {"status": "OK"}
    a.attributes["mine_after_height"] = "3"
    assert a._native_try_start() is False          # below the gate: no mining
    a.daemon_rpc.start_mining.assert_not_called()
    a.daemon_rpc.get_info.return_value = {"height": 3}
    assert a._native_try_start() is True           # synced: mine away
    a.daemon_rpc.start_mining.assert_called_once()
    b = _make_agent()
    b.native_started = False
    b.wallet_address = "addr"
    b.daemon_rpc.start_mining.return_value = {"status": "OK"}
    assert b._native_try_start() is True           # default: ungated


def test_cash_out_releases_from_hash_verified_ancestor():
    # v11: the miner may sit on a stale branch the strategy's fork no longer
    # describes; the release must start where the chains actually agree.
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 25                       # bookkeeping says 25
    a._island_heights = [50]
    a._released_index = 40
    # chains actually agree only through height 5
    def mine_blk(height):
        return {"blob": f"m{height}", "block_header": {"hash": f"mh{height}" if height > 5 else f"sh{height}"}}
    def pub_blk(height):
        return {"blob": f"p{height}", "block_header": {"hash": f"ph{height}" if height > 5 else f"sh{height}"}}
    a.daemon_rpc.get_info.return_value = {"height": 48}
    a.daemon_rpc.get_block.side_effect = mine_blk
    a.bridge_rpc.get_block.side_effect = pub_blk
    a.daemon_rpc.get_info.side_effect = [{"height": 48}, {"height": 48}]
    a._release_up_to = MagicMock()
    a.bridge_rpc.get_info.return_value = {"height": 48}   # bridge adopts fully
    fired = a._island_cash_out(pub_height=30, priv_height=48)
    assert fired is True
    a._release_up_to.assert_called_once_with(5, 47)       # from the TRUE ancestor
    assert a._released_index == 5                         # watermark reset to retry
    assert a.strategy.fork == 48


def test_cash_out_does_not_commit_without_adoption():
    # v11: a submitted branch the network does not adopt leaves fork and the
    # release watermark alone — the next tick re-releases the same range.
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 10
    a._island_heights = [40]
    a.daemon_rpc.get_info.side_effect = [{"height": 38}, {"height": 38}]
    a.daemon_rpc.get_block.side_effect = lambda height: {
        "blob": f"m{height}", "block_header": {"hash": f"mh{height}"}}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"p{height}", "block_header": {"hash": f"ph{height}"}}
    a._release_up_to = MagicMock()
    a.bridge_rpc.get_info.return_value = {"height": 12}   # bridge did NOT adopt
    assert a._island_cash_out(pub_height=12, priv_height=38) is False
    a._release_up_to.assert_called_once_with(0, 37)       # still released (retry path)
    assert a.strategy.fork == 10                          # NOT committed


def test_mirror_is_gated_at_strategy_fork():
    # v12 rest window: the island gets the committed prefix + the private
    # suffix ONLY — never honest blocks the miner adopted above the fork
    # (that stream made the victim race 9 h/s and lose every fork: v11).
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 5
    a._island_heights = [2]                 # island needs indexes 2..
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a._mirror_private_blocks(priv_height=12)   # miner main is 12 tall (incl. honest)
    # pushes only indexes 2..4 (up to the fork, exclusive) — the private
    # suffix 5..11 stays OFF the island so the victim owns that range
    assert [c.args[0] for c in i1.submit_block.call_args_list] == ["p2", "p3", "p4"]
    assert a._mirrored_index == 5


def test_mirror_pushes_nothing_when_island_at_fork():
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 5
    a._island_heights = [5]                 # island already at the fork
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"p{height}"}
    a._mirror_private_blocks(priv_height=9)
    assert i1.submit_block.call_args_list == []


def test_island_mode_caps_honest_feed_at_fork_while_withholding():
    # v13: with islands, honest forwards into the miner stop at the fork —
    # otherwise the miner's main compounds (honest adoptions + its own
    # blocks) and the victim's branch can never overtake it (v12's stall).
    # Without islands the feed is unchanged (base behavior byte-identical).
    a, i1, _ = _make_island_agent()
    a.strategy.fork = 5                      # withholding: committed through 5
    a.bridge_rpc.get_block.side_effect = lambda height: {"blob": f"h{height}"}
    a.bridge_rpc.get_info.return_value = {"height": 6, "top_block_hash": "t6"}
    a.daemon_rpc.get_info.return_value = {"height": 8}   # priv 8 vs pub 6: a=3,h=1 -> withhold
    a._pull_island_blocks = MagicMock()
    a._mirror_private_blocks = MagicMock()
    a._island_cash_out = MagicMock(return_value=False)
    a.run_iteration()
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    # cap at fork 5 (exclusive); index 0 (genesis) is common to every daemon
    # and, since the 2026-09-26 start sync, never (re-)forwarded.
    assert submitted == ["h1", "h2", "h3", "h4"]
    # concession path: fork = pub re-opens the feed fully
    a.daemon_rpc.submit_block.reset_mock()
    a.strategy.fork = 6
    a.bridge_rpc.get_info.return_value = {"height": 7, "top_block_hash": "t7"}
    a.run_iteration()
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert "h5" in submitted and "h6" in submitted       # past the old fork now


# --- first-tick synchronisation on a shared (chain-snapshot) chain, 2026-09-26 ---

def _chain_mocks(a, common: dict, pub_extra: dict, priv_extra: dict):
    """get_block(height) on both daemons: `common` heights share a hash,
    `pub_extra` / `priv_extra` diverge; unknown heights raise like monerod."""
    def pub(height):
        h = pub_extra.get(height, common.get(height))
        if h is None:
            raise RPCError("out of range")
        return {"blob": f"pub{height}", "block_header": {"hash": h}}

    def priv(height):
        h = priv_extra.get(height, common.get(height))
        if h is None:
            raise RPCError("out of range")
        return {"blob": f"priv{height}", "block_header": {"hash": h}}
    a.bridge_rpc.get_block.side_effect = pub
    a.daemon_rpc.get_block.side_effect = priv


def test_first_tick_on_shared_chain_syncs_fork_and_watermarks():
    """With chain_snapshot every daemon boots on the same 336-block chain.
    The pre-fix first tick saw fork=0, i.e. a 337-block private branch TIED
    with a 337-block honest branch: ~700 already-have submits, and if the
    attacker found the next block first it was released at once (lead 1
    over a phantom honest branch) instead of withheld. The fork must start
    at the hash-verified common tip."""
    a = _make_agent()
    common = {h: f"c{h}" for h in range(0, 337)}
    _chain_mocks(a, common, {}, {})
    a.bridge_rpc.get_info.return_value = {"height": 337, "top_block_hash": "c336"}
    a.daemon_rpc.get_info.return_value = {"height": 337, "top_block_hash": "c336"}
    a.run_iteration()
    assert a.strategy.fork == 337
    assert a._forwarded_index == 336 and a._released_index == 336
    a.bridge_rpc.submit_block.assert_not_called()
    a.daemon_rpc.submit_block.assert_not_called()
    # Attacker finds the next block: h == 0 -> withhold, fork unmoved.
    _chain_mocks(a, common, {}, {337: "p337"})
    a.daemon_rpc.get_info.return_value = {"height": 338, "top_block_hash": "p337"}
    a.run_iteration()
    a.bridge_rpc.submit_block.assert_not_called()
    assert a.strategy.fork == 337


def test_first_tick_honest_already_ahead_forwards_only_new_blocks():
    """If honest blocks landed before the attacker's first tick, adopt them
    and forward exactly those — not the whole grafted prefix."""
    a = _make_agent()
    common = {h: f"c{h}" for h in range(0, 337)}
    _chain_mocks(a, common, {337: "h337", 338: "h338"}, {})
    a.bridge_rpc.get_info.return_value = {"height": 339, "top_block_hash": "h338"}
    a.daemon_rpc.get_info.return_value = {"height": 337, "top_block_hash": "c336"}
    a.run_iteration()
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert submitted == ["pub337", "pub338"]
    assert a.strategy.fork == 339
    a.bridge_rpc.submit_block.assert_not_called()


def test_first_tick_attacker_already_ahead_withholds():
    """A private block found before the first tick is a real lead of 1 over
    an honest branch of 0: withhold (pre-fix: released as a tie-break)."""
    a = _make_agent()
    common = {h: f"c{h}" for h in range(0, 337)}
    _chain_mocks(a, common, {}, {337: "p337"})
    a.bridge_rpc.get_info.return_value = {"height": 337, "top_block_hash": "c336"}
    a.daemon_rpc.get_info.return_value = {"height": 338, "top_block_hash": "p337"}
    a.run_iteration()
    a.bridge_rpc.submit_block.assert_not_called()
    assert a.strategy.fork == 337
    assert a._released_index == 336


def test_pull_island_growth_is_not_reported_as_reorg():
    """Review 2026-09-26: the rescan's high bound was `pulled` (the NEXT index
    needed), which is never in `seen`, so every island growth logged
    'island N reorg at height <tip>' and rescanned the window for nothing."""
    a, i1, _ = _make_island_agent()
    a.daemon_rpc.get_info.return_value = {"height": 0}
    chain = {0: "a0", 1: "a1", 2: "a2"}
    i1.get_info.return_value = {"height": 3, "top_block_hash": "a2"}
    i1.get_block.side_effect = lambda height: {"blob": f"b{height}.{chain[height]}",
                                               "block_header": {"hash": chain[height]}}
    a._pull_island_blocks()
    a.logger.reset_mock()
    i1.get_block.reset_mock()
    a.daemon_rpc.submit_block.reset_mock()
    chain[3] = "a3"                                                  # island grew by one
    i1.get_info.return_value = {"height": 4, "top_block_hash": "a3"}
    a._pull_island_blocks()
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["b3.a3"]
    assert not any("reorg" in str(c) for c in a.logger.info.call_args_list)
    fetched = sorted(c.kwargs.get("height", c.args[0] if c.args else None) for c in i1.get_block.call_args_list)
    assert fetched == [1, 2, 3]      # rescan covers the held window 1..2 plus the new block; never a phantom idx 3 mismatch


# --- rejection-aware attacker (2026-09-28) ---
# The strategy assumes every reveal wins. A bridge running the countermeasure
# rejects a late reveal and never announces it, so the textbook attacker kept
# racing a dead branch for up to ~50 blocks (results doc §6). With
# `reject_aware` the agent checks adoption after a cash-out reveal and, if the
# bridge's tip is not the attacker's, pops its branch and mines on the public
# chain.

def _reject_aware_agent():
    a = SelfishMinerAgent(
        agent_id="attacker-miner",
        attributes=[["strategy", "eyal_sirer"], ["bridge_agent", "attacker-bridge"],
                    ["reject_aware", "true"]],
    )
    a.logger = MagicMock()
    a.daemon_rpc = MagicMock()
    a.bridge_rpc = MagicMock()
    a.bridge_rpcs = [a.bridge_rpc]
    a.native_started = True
    a._native_run_iteration = MagicMock(return_value=1.0)
    a._ensure_strategy(0)
    return a


def test_reject_aware_attribute_defaults_off_and_parses():
    assert _make_agent().reject_aware is False
    assert _reject_aware_agent().reject_aware is True


def _withhold_then_reveal(a, bridge_adopts: bool):
    """Shared chain c0..c9 (count 10). Tick 1: the attacker holds p10,p11
    (a=2, h=0) and withholds. Tick 2: honest h10 lands (a=2, h=1), so ES
    reveals p10,p11. The bridge adopts them or keeps h10."""
    common = {h: f"c{h}" for h in range(10)}
    _chain_mocks(a, common, {}, {10: "p10", 11: "p11"})
    a.bridge_rpc.get_info.return_value = {"height": 10, "top_block_hash": "c9"}
    a.daemon_rpc.get_info.return_value = {"height": 12, "top_block_hash": "p11"}
    a.run_iteration()
    assert a.strategy.fork == 10
    public = {10: "p10", 11: "p11"} if bridge_adopts else {10: "h10"}
    _chain_mocks(a, common, public, {10: "p10", 11: "p11"})
    a.bridge_rpc.get_info.return_value = {"height": 12 if bridge_adopts else 11,
                                          "top_block_hash": "p11" if bridge_adopts else "h10"}
    # tick 2 reads the pre-release public height (honest h10 just landed)
    a.bridge_rpc.get_info.side_effect = [{"height": 11, "top_block_hash": "h10"},
                                         a.bridge_rpc.get_info.return_value]
    a.daemon_rpc.submit_block.reset_mock()
    a.daemon_rpc.pop_blocks.reset_mock()
    a.run_iteration()


def test_reject_aware_withholding_does_not_feed_honest_blocks_past_the_fork():
    # Honest blocks above the fork would sit in the miner's alt DB, and after a
    # concession pop monerod would refuse them as already-have.
    a = _reject_aware_agent()
    common = {h: f"c{h}" for h in range(10)}
    _chain_mocks(a, common, {10: "h10"}, {10: "p10", 11: "p11", 12: "p12"})
    a.bridge_rpc.get_info.return_value = {"height": 11, "top_block_hash": "h10"}
    a.daemon_rpc.get_info.return_value = {"height": 13, "top_block_hash": "p12"}
    a.run_iteration()                          # a=3, h=1: withhold
    submitted = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert "pub10" not in submitted


def test_rejected_reveal_pops_the_branch_and_mines_on_the_public_chain():
    a = _reject_aware_agent()
    _withhold_then_reveal(a, bridge_adopts=False)
    released = [c.args[0] for c in a.bridge_rpc.submit_block.call_args_list]
    assert released == ["priv10", "priv11"]    # the reveal still went out
    a.daemon_rpc.pop_blocks.assert_called_once_with(2)
    names = [c[0] for c in a.daemon_rpc.method_calls]
    subs = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert subs == ["pub10"]                   # honest h10 forwarded once, after the pop
    # flush the alt DB, then pop, then forward: honest blocks already held as
    # alternatives could otherwise never be connected after the pop
    assert names.index("flush_alt_blocks") < names.index("pop_blocks") < names.index("submit_block")
    assert a.strategy.fork == 11               # conceded to the public chain
    assert a._released_index == 10 and a._forwarded_index == 10


def test_adopted_reveal_keeps_the_branch():
    a = _reject_aware_agent()
    _withhold_then_reveal(a, bridge_adopts=True)
    a.daemon_rpc.pop_blocks.assert_not_called()
    assert a.strategy.fork == 12


def test_without_reject_aware_a_rejected_reveal_is_not_noticed():
    # Legacy behavior stays byte-identical: no adoption check, no pop.
    a = _make_agent()
    _withhold_then_reveal(a, bridge_adopts=False)
    a.daemon_rpc.pop_blocks.assert_not_called()
    assert a.strategy.fork == 12


def test_rejected_reveal_with_failed_pop_leaves_state_alone():
    # If the pop fails the miner is still on its branch; moving the fork would
    # desynchronize the bookkeeping from the daemon.
    a = _reject_aware_agent()
    a.daemon_rpc.pop_blocks.side_effect = RPCError("pop_blocks status: Failed")
    _withhold_then_reveal(a, bridge_adopts=False)
    assert a.strategy.fork == 12
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == []


def _committed_then_reverted(a):
    """Common c0..c355. The attacker's reveal p356,p357 was adopted (fork 358)
    and it holds p358 privately. The bridge has since switched back to honest
    h356..h358 (smoke 2026-09-28: PoP det-tie flipped the bridge 5 min later)."""
    common = {h: f"c{h}" for h in range(356)}
    _chain_mocks(a, common, {356: "h356", 357: "h357", 358: "h358"},
                 {356: "p356", 357: "p357", 358: "p358"})
    a._start_synced = True
    a.strategy.fork = 358
    a._forwarded_index = 355
    a._released_index = 357
    a._forwarded_hashes = {h: f"c{h}" for h in range(350, 356)}   # as a live agent records them
    a._last_pub_tip_hash = "p357"
    a.bridge_rpc.get_info.return_value = {"height": 359, "top_block_hash": "h358"}
    a.daemon_rpc.get_info.return_value = {"height": 359, "top_block_hash": "p358"}


def test_reverted_commit_is_conceded_before_any_honest_block_is_forwarded():
    # Honest blocks forwarded onto the attacker's branch land in the miner's alt
    # DB; after a pop monerod cannot connect them ("main blockchain wrong
    # height": an alt chain may not start at the main tip) and the miner mines
    # on a stale parent. So the concession must come first.
    a = _reject_aware_agent()
    _committed_then_reverted(a)
    a.run_iteration()
    a.daemon_rpc.pop_blocks.assert_called_once_with(3)
    names = [c[0] for c in a.daemon_rpc.method_calls]
    subs = [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list]
    assert subs == ["pub356", "pub357", "pub358"]
    assert names.index("pop_blocks") < names.index("submit_block")
    assert a.strategy.fork == 359


def test_strategy_concession_pops_instead_of_forwarding_onto_the_branch():
    # ES adopts when honest is taller. With reject_aware the miner leaves its
    # branch by pop + forward, never by honest blocks piling up as alt blocks.
    a = _reject_aware_agent()
    common = {h: f"c{h}" for h in range(10)}
    _chain_mocks(a, common, {10: "h10", 11: "h11"}, {10: "p10"})
    a._start_synced = True
    a.strategy.fork = 10
    a._forwarded_index = 9
    a._released_index = 9
    a._last_pub_tip_hash = "c9"
    a._forwarded_hashes = {h: f"c{h}" for h in range(4, 10)}
    a.bridge_rpc.get_info.return_value = {"height": 12, "top_block_hash": "h11"}
    a.daemon_rpc.get_info.return_value = {"height": 11, "top_block_hash": "p10"}
    a.run_iteration()                          # a=1 < h=2: adopt
    a.daemon_rpc.pop_blocks.assert_called_once_with(1)
    names = [c[0] for c in a.daemon_rpc.method_calls]
    assert [c.args[0] for c in a.daemon_rpc.submit_block.call_args_list] == ["pub10", "pub11"]
    assert names.index("pop_blocks") < names.index("submit_block")
    assert a.strategy.fork == 12


def test_concession_without_alt_flush_changes_nothing():
    # A daemon without the flush (old binary) would wedge after the pop, so the
    # agent must not pop at all.
    a = _reject_aware_agent()
    a.daemon_rpc.flush_alt_blocks.side_effect = RPCError("flush_cache: sim_alt_blocks not confirmed")
    _withhold_then_reveal(a, bridge_adopts=False)
    a.daemon_rpc.pop_blocks.assert_not_called()
    assert a.strategy.fork == 12


def test_strategy_concession_with_nothing_to_pop_still_flushes():
    # Smoke 2026-09-28: the miner's own block and the forwarded honest block at
    # the same height raced; the honest one sat in the alt DB at the main tip
    # and every later forward was refused (306 no-op concessions).
    a = _reject_aware_agent()
    common = {h: f"c{h}" for h in range(10)}
    _chain_mocks(a, common, {10: "h10"}, {})
    a._start_synced = True
    a.strategy.fork = 10
    a._forwarded_index = 9
    a._released_index = 9
    a._last_pub_tip_hash = "c9"
    a._forwarded_hashes = {h: f"c{h}" for h in range(4, 10)}
    a.bridge_rpc.get_info.return_value = {"height": 11, "top_block_hash": "h10"}
    a.daemon_rpc.get_info.return_value = {"height": 10, "top_block_hash": "c9"}
    a.run_iteration()                          # a=0, h=1: adopt
    a.daemon_rpc.pop_blocks.assert_not_called()
    names = [c[0] for c in a.daemon_rpc.method_calls]
    assert names.index("flush_alt_blocks") < names.index("submit_block")


def test_concession_pops_from_the_daemon_height_at_pop_time():
    # Campaign 6 (2026-09-29, pop_sop2_h10_reject_rep es_sop2 02:20:05): the
    # native miner added two blocks between the tick's height read and the
    # concession; pop_blocks(n) from the stale height removed only those two
    # and left part of the private branch in place.
    a = _reject_aware_agent()
    common = {h: f"c{h}" for h in range(10)}
    _chain_mocks(a, common, {10: "h10", 11: "h11"}, {10: "p10", 11: "p11", 12: "p12"})
    a._start_synced = True
    a.strategy.fork = 10
    a._forwarded_index = 9
    a._released_index = 9
    a._forwarded_hashes = {h: f"c{h}" for h in range(4, 10)}
    a.bridge_rpc.get_info.return_value = {"height": 12, "top_block_hash": "h11"}
    a.daemon_rpc.get_info.return_value = {"height": 13, "top_block_hash": "p12"}   # grew since the tick read 11
    assert a._concede(11, "strategy conceded")
    a.daemon_rpc.pop_blocks.assert_called_once_with(3)                           # 13 - (9 + 1)


# --- window_stubborn attributes and _branch_weights (SoP attack, MRL #146, 2026-09-30) ---

def test_window_stubborn_attributes_parse_with_defaults():
    a = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "window_stubborn"], ["bridges", "b1"]])
    a.logger = MagicMock()
    assert a.window_objects == 48
    assert a.give_up_depth == 2
    assert a.embedded_shares is False
    assert a.weigh == "sop"
    assert a.sop_w == 16
    a._ensure_strategy(0)
    assert a.strategy.window_objects == 48 and a.strategy.give_up_depth == 2


def test_window_stubborn_attributes_parse_overrides():
    a = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "window_stubborn"], ["bridges", "b1"],
        ["window_objects", "10"], ["give_up_depth", "3"],
        ["embedded_shares", "true"], ["weigh", "difficulty"], ["sop_w", "8"]])
    a.logger = MagicMock()
    assert a.window_objects == 10
    assert a.give_up_depth == 3
    assert a.embedded_shares is True
    assert a.weigh == "difficulty"
    assert a.sop_w == 8
    a._ensure_strategy(0)
    assert a.strategy.window_objects == 10 and a.strategy.give_up_depth == 3


def test_give_up_objects_attribute_default_off_and_override():
    a = SelfishMinerAgent(agent_id="atk", attributes=[["strategy", "window_stubborn"], ["bridges", "b1"]])
    a.logger = MagicMock()
    assert a.give_up_objects == -1
    a._ensure_strategy(0)
    assert a.strategy.give_up_objects == -1
    b = SelfishMinerAgent(agent_id="atk", attributes=[
        ["strategy", "window_stubborn"], ["bridges", "b1"], ["give_up_objects", "5"]])
    b.logger = MagicMock()
    assert b.give_up_objects == 5
    b._ensure_strategy(0)
    assert b.strategy.give_up_objects == 5
    assert SelfishMinerAgent.strategy_kwargs({})["give_up_objects"] == -1


def test_give_up_objects_rejects_difficulty_weigh():
    with pytest.raises(ValueError):
        SelfishMinerAgent(agent_id="atk", attributes=[
            ["strategy", "window_stubborn"], ["bridges", "b1"],
            ["give_up_objects", "5"], ["weigh", "difficulty"]])


def test_branch_weights_sop_mode_without_embedded_shares():
    a = _make_agent(strategy="window_stubborn")
    assert a.embedded_shares is False
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 2},
        {"difficulty": 32, "major_version": 16, "minor_version": 16 + 3},
        {"difficulty": 48, "major_version": 16, "minor_version": 16 + 4},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 5},
        {"difficulty": 32, "major_version": 16, "minor_version": 16 + 1},
    ]
    result = a._branch_weights(5, 8, 7)
    # attacker shares ignored (embedded_shares off): objects=3, weight=1+2+3=6
    # honest shares always counted: unit*(1+m) = 1*6 + 2*2 = 10
    assert result == (3, 6, 10, 2, 2, 3, 8, 8)   # totals: no tip_shares -> branch objects; [7] honest objects
    a.daemon_rpc.get_block_headers_range.assert_called_once_with(5, 7)
    a.bridge_rpc.get_block_headers_range.assert_called_once_with(5, 6)


def test_branch_weights_sop_mode_with_embedded_shares():
    a = _make_agent(strategy="window_stubborn")
    a.embedded_shares = True
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 2},
        {"difficulty": 32, "major_version": 16, "minor_version": 16 + 3},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = []
    result = a._branch_weights(5, 7, 5)
    # objects = (1+2)+(1+3) = 7; weight = 1*3 + 2*4 = 11; honest range empty -> 0
    assert result == (7, 11, 0, 4, 0, 7, 0, 0)
    a.bridge_rpc.get_block_headers_range.assert_not_called()


def test_branch_weights_difficulty_mode():
    a = _make_agent(strategy="window_stubborn")
    a.weigh = "difficulty"
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 100}, {"difficulty": 200},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = [{"difficulty": 150}]
    result = a._branch_weights(5, 7, 6)
    assert result == (2, 300, 150)


def test_branch_weights_wide_difficulty_fallback():
    a = _make_agent(strategy="window_stubborn")
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"wide_difficulty": "0x10", "major_version": 16, "minor_version": 16 + 0},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = []
    result = a._branch_weights(5, 6, 5)
    # difficulty 16 // sop_w(16) = 1, unit=max(1,1)=1, weight=1*(1+0)=1
    assert result == (1, 1, 0, 0, 0, 1, 0, 0)


def test_branch_weights_none_on_rpc_error_from_daemon():
    a = _make_agent(strategy="window_stubborn")
    a.daemon_rpc.get_block_headers_range.side_effect = RPCError("boom")
    assert a._branch_weights(5, 8, 6) is None


def test_branch_weights_none_on_rpc_error_from_bridge():
    a = _make_agent(strategy="window_stubborn")
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0}, {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    a.bridge_rpc.get_block_headers_range.side_effect = RPCError("boom")
    assert a._branch_weights(5, 8, 7) is None


def test_branch_weights_none_on_short_header_list():
    a = _make_agent(strategy="window_stubborn")
    a.daemon_rpc.get_block_headers_range.return_value = [{"difficulty": 16, "major_version": 16, "minor_version": 16 + 0}]
    assert a._branch_weights(5, 8, 5) is None   # expected 3 attacker headers, got 1


def test_branch_weights_empty_honest_range():
    a = _make_agent(strategy="window_stubborn")
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    result = a._branch_weights(5, 6, 5)   # pub_height == fork: empty honest range
    assert result == (1, 1, 0, 0, 0, 1, 0, 0)
    a.bridge_rpc.get_block_headers_range.assert_not_called()


def test_run_iteration_passes_branch_weights_to_strategy_update():
    a = _make_agent(strategy="window_stubborn")
    a.strategy.update = MagicMock(wraps=a.strategy.update)
    a.daemon_rpc.get_block.side_effect = lambda height: {
        "blob": f"priv{height}", "block_header": {"hash": f"ph{height}"}}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"pub{height}", "block_header": {"hash": f"hh{height}"}}
    a.bridge_rpc.get_info.return_value = {"height": 0}
    a.daemon_rpc.get_info.return_value = {"height": 1}
    a.run_iteration()
    args, kwargs = a.strategy.update.call_args
    assert kwargs.get("branch_weights") == a._branch_weights


def test_window_stubborn_reveal_is_logged():
    a = _make_agent(strategy="window_stubborn", start_height=0)
    a._start_synced = True   # skip first-tick ancestor sync; fork stays 0
    a.window_objects = 2
    a.give_up_depth = 2
    a.strategy.window_objects = 2
    a.strategy.give_up_depth = 2
    a.daemon_rpc.get_block.side_effect = lambda height: {
        "blob": f"priv{height}", "block_header": {"hash": f"ph{height}"}}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"pub{height}", "block_header": {"hash": f"hh{height}"}}
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0}, {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    # a=2 blocks (fork 0..1), h=1: objects=2==window -> weight att=1+1=2 > honest=1 -> reveal.
    a.bridge_rpc.get_info.return_value = {"height": 1}
    a.daemon_rpc.get_info.return_value = {"height": 2}
    a.run_iteration()
    messages = [c.args[0] for c in a.logger.info.call_args_list]
    assert any("window_stubborn: reveal fork=0 a=2 h=1 objects=2 weight=2 honest_weight=1" in m
               for m in messages)


# ---- tip shares (MRL #146 2026-10-20) ----
from agents.selfish_miner import sop_pool_count


def _s(slot, recv, i=0):
    return {"id": f"x{slot}_{i}", "slot": slot, "recv_ms": recv, "blob": "00", "height": 7}


class _FakeRPC:
    """A daemon whose chain is `base - 1` common blocks (no embedded shares)
    followed by `blocks` (embedded shares per block) from index `base`;
    get_block_headers_range serves exactly the requested indexes."""

    def __init__(self, blocks=(), pool=(), tip_hash="tip", base=100):
        self.blocks, self.pool, self.tip_hash, self.base = list(blocks), list(pool), tip_hash, base
        self.submitted = []

    def get_block_headers_range(self, lo, hi):
        out = []
        for idx in range(lo, hi + 1):
            n = self.blocks[idx - self.base] if self.base <= idx < self.base + len(self.blocks) else 0
            if idx >= self.base + len(self.blocks):
                raise RPCError(f"no block at index {idx}")
            out.append({"hash": f"h{idx}", "difficulty": 1600, "major_version": 16, "minor_version": 16 + n})
        return out

    def get_info(self):
        return {"top_block_hash": self.tip_hash}

    def sim_get_workshares(self, prev_id="", min_height=0):
        return [{**_s(slot, i), "height": min_height} for i, slot in enumerate(self.pool)]

    def sim_submit_workshare(self, blob, height, relay=False):
        self.submitted.append((blob, height, relay))
        return True


@pytest.fixture
def make_miner():
    def make(attributes=None, priv_blocks=(), pub_blocks=(), pub_pool=(), priv_pool=()):
        extra = [[k, v] for k, v in (attributes or {}).items()]
        a = _make_agent(strategy="window_stubborn", extra=extra)
        a.daemon_rpc = _FakeRPC(priv_blocks, priv_pool)
        a.bridge_rpc = _FakeRPC(pub_blocks, pub_pool)
        a.bridge_rpcs = [a.bridge_rpc]
        return a
    return make


def test_sop_pool_count_first_seen_per_slot():
    assert sop_pool_count([_s(16, 5), _s(16, 3, 1), _s(17, 9)], 16) == 2


def test_sop_pool_count_stops_at_gap():
    assert sop_pool_count([_s(16, 1), _s(18, 2)], 16) == 1


def test_branch_weights_tip_shares(make_miner):
    m = make_miner(attributes={"weigh": "sop", "embedded_shares": "true", "tip_shares": "true"},
                   priv_blocks=[15, 15], pub_blocks=[15, 15],
                   pub_pool=[16, 17, 18, 19, 20], priv_pool=[16, 17, 18])
    att_objects, att_w, hon_w, att_x1, hon_x1, att_tot, hon_tot, hon_objects = m._branch_weights(fork=100, priv_height=102, pub_height=102)
    assert (att_objects, att_x1, hon_x1, hon_objects) == (32, 16, 16, 32)
    assert att_w == 3200 + 300 and hon_w == 3200 + 500
    assert (att_tot, hon_tot) == (32 + 3, 32 + 5)     # give-up objects include the pending pool shares


def test_branch_weights_counts_the_attackers_pool_shares_on_an_empty_branch(make_miner):
    # 2026-10-26, cell a047: at a == 0 the agent read its own pending shares as 0 (the tip-pool
    # lookup needs a header and an empty branch has none), so every share race started at pa 0
    # where the race model has a median of 12 and 55% were abandoned at once. The empty branch's
    # tip is the fork block (index fork - 1); its pool shares are the attacker's pending.
    m = make_miner(attributes={"weigh": "sop", "embedded_shares": "true", "tip_shares": "true",
                               "count_own_tip_shares": "false"},
                   priv_blocks=[], pub_blocks=[15], pub_pool=[16, 17], priv_pool=[16, 17, 18])
    w = m._branch_weights(fork=100, priv_height=100, pub_height=101)
    assert w[0] == 0 and w[5] - w[0] == 3           # pa: three pending shares on the fork tip
    assert w[6] - w[7] == 2 and w[7] == 16          # ph 2; the honest block carries 15 shares
    assert w[1] == 0                                # own tip shares stay out of the reveal weight


def test_branch_weights_without_tip_shares_is_v3(make_miner):
    m = make_miner(attributes={"weigh": "sop", "embedded_shares": "true"},
                   priv_blocks=[15, 15], pub_blocks=[15, 15], pub_pool=[16, 17], priv_pool=[16])
    w = m._branch_weights(fork=100, priv_height=102, pub_height=102)
    assert w[1] == 3200 and w[2] == 3200


def test_branch_weights_own_tip_shares_excluded(make_miner):
    # count_own_tip_shares "false": the attacker's own tip shares leave the
    # reveal-test weight (they reach the bridge only after the switch, so the
    # bridge never counts them at reveal time); the honest side keeps its
    # pool shares on the public tip.
    m = make_miner(attributes={"weigh": "sop", "embedded_shares": "true", "tip_shares": "true",
                               "count_own_tip_shares": "false"},
                   priv_blocks=[15, 15], pub_blocks=[15, 15],
                   pub_pool=[16, 17, 18, 19, 20], priv_pool=[16, 17, 18])
    att_objects, att_w, hon_w, att_x1, hon_x1, att_tot, hon_tot, hon_objects = m._branch_weights(fork=100, priv_height=102, pub_height=102)
    assert att_w == 3200 and hon_w == 3200 + 500 and hon_tot - hon_objects == 5
    assert (att_tot, hon_tot) == (32 + 3, 32 + 5)     # own pool shares still count as the attacker's work


def test_tip_shares_wait_for_bridge_tip(make_miner):
    m = make_miner(attributes={"tip_shares": "true"}, priv_pool=[16, 17])
    m.bridge_rpc.tip_hash = "old"
    m._queue_tip_delivery("newtip", 103)
    m._deliver_tip_shares()
    assert m.bridge_rpc.submitted == []                      # bridge not on the tip yet
    m.bridge_rpc.tip_hash = "newtip"
    m._deliver_tip_shares()
    assert [r for (_, _, r) in m.bridge_rpc.submitted] == [True, True]
    m._deliver_tip_shares()
    assert len(m.bridge_rpc.submitted) == 2                  # delivered once


# ---- learned strategy plumbing (studies/sop/docs/superpowers/plans/2026-10-25-sop-rl-attacker.md, Task 5) ----

def test_branch_weights_eighth_field_is_honest_objects_without_pending():
    """Same fork as test_window_stubborn_reveal_is_logged (attacker 2 blocks,
    honest 1 block, no embedded shares, no tip shares): the new field [7] is
    the honest objects behind weights[2] (blocks + embedded shares, no
    pending), so weights[6] - weights[7] is the honest pending share count."""
    a = _make_agent(strategy="window_stubborn", start_height=0)
    a._start_synced = True
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 3},
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 1},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 2},
    ]
    a.embedded_shares = True
    w = a._branch_weights(0, 2, 1)
    assert len(w) == 8
    assert w[7] == 3                       # 1 block + 2 embedded shares
    assert w[6] - w[7] == 0                # no tip shares read: no pending
    assert w[0] == 6 and w[5] - w[0] == 0  # attacker: 2 blocks + 3 + 1 shares, no pending


def test_learned_strategy_attributes_are_plumbed(tmp_path):
    import gzip
    import json
    pf = tmp_path / "p.json.gz"
    with gzip.open(pf, "wt") as f:
        json.dump({"meta": {"alpha": 0.45, "env": "race"}, "key_clip": {"d": 128, "p": 48, "d_bin": 1},
                   "fallback": "sim_stubborn", "policy": {}}, f)
    a = _make_agent(strategy="learned", start_height=0,
                    extra=(("policy_file", str(pf)), ("alpha", "0.45"), ("window_rule", "20261020"),
                           ("window_objects", "32"), ("give_up_objects", "5"), ("weigh", "sop"),
                           ("count_own_tip_shares", "false")))
    a._ensure_strategy(0)
    assert a.strategy.name == "learned" and a.strategy.alpha == 0.45
    assert a.strategy.policy == {}


def test_param_stubborn_reveal_is_logged():
    # the check gate and the campaign scripts count reveals from the "<strategy>: reveal fork=" line;
    # the 6 h smoke of 2026-10-26 showed reveals=0 for a run that did reveal (only window_stubborn
    # and deep_hunt logged it)
    a = _make_agent(strategy="param_stubborn", start_height=0,
                    extra=(("window_rule", "20261020"), ("window_objects", "1"), ("give_up_objects", "8"),
                           ("weigh", "sop")))
    a._start_synced = True
    a.daemon_rpc.get_block.side_effect = lambda height: {
        "blob": f"priv{height}", "block_header": {"hash": f"ph{height}"}}
    a.bridge_rpc.get_block.side_effect = lambda height: {
        "blob": f"pub{height}", "block_header": {"hash": f"hh{height}"}}
    a.daemon_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    a.bridge_rpc.get_block_headers_range.return_value = [
        {"difficulty": 16, "major_version": 16, "minor_version": 16 + 0},
    ]
    # a=2 (fork 0..1), h=1: past the 1-object window, D 1 > ph 0 -> reveal
    a.bridge_rpc.get_info.return_value = {"height": 1}
    a.daemon_rpc.get_info.return_value = {"height": 2}
    a.run_iteration()
    messages = [c.args[0] for c in a.logger.info.call_args_list]
    assert any("param_stubborn: reveal fork=0 a=2 h=1 objects=2 weight=2 honest_weight=1" in m
               for m in messages), messages


def test_param_stubborn_attributes_are_plumbed_and_logged():
    a = _make_agent(strategy="param_stubborn", start_height=0,
                    extra=(("window_rule", "20261020"), ("window_objects", "32"), ("give_up_objects", "8"),
                           ("weigh", "sop"), ("publish_lead", "2"), ("reveal_margin", "3"), ("reveal_depth", "2"),
                           ("block_deficit", "4"), ("hold_shares", "1")))
    s = a.strategy
    assert (s.name, s.give_up_objects, s.publish_lead, s.reveal_margin, s.reveal_depth, s.block_deficit,
            s.hold_shares) == ("param_stubborn", 8, 2, 3, 2, 4, 1)
    messages = [c.args[0] for c in a.logger.info.call_args_list]
    assert any("param_stubborn: G=8 L=2 M=3 R=2 B=4 Z=1" in m for m in messages), messages


def test_learned_strategy_logs_the_policy_size_at_start(tmp_path):
    # a placeholder policy (empty diff) runs the stubborn attacker under the learned name; the only
    # place that shows is this line, so it must name the file, its entries, the meta env and alpha
    import gzip
    import json
    pf = tmp_path / "p.json.gz"
    with gzip.open(pf, "wt") as f:
        json.dump({"meta": {"alpha": 0.45, "env": "placeholder"}, "key_clip": {"d": 128, "p": 48, "d_bin": 1},
                   "fallback": "sim_stubborn", "policy": {"1,2,32,0,1,32,1": "hold"}}, f)
    a = _make_agent(strategy="learned", start_height=0,
                    extra=(("policy_file", str(pf)), ("alpha", "0.45"), ("window_rule", "20261020"),
                           ("window_objects", "32"), ("give_up_objects", "5"), ("weigh", "sop")))
    messages = [c.args[0] for c in a.logger.info.call_args_list]
    assert any("learned: policy" in m and "entries=1" in m and "env=placeholder" in m and "alpha=0.45" in m
               for m in messages), messages


def _two_bridge_agent(read_bridge=None):
    extra = [["bridges", "b1,b2"]] + ([["read_bridge", read_bridge]] if read_bridge else [])
    a = SelfishMinerAgent(agent_id="atk", attributes=[["strategy", "honest"]] + extra)
    a.logger = MagicMock()
    b1, b2 = MagicMock(name="b1"), MagicMock(name="b2")
    b1.get_info.return_value = {"height": 10, "top_block_hash": "a" * 64}
    b2.get_info.return_value = {"height": 12, "top_block_hash": "b" * 64}
    a.bridge_rpcs = [b1, b2]
    a.bridge_rpc = b1
    return a, b1, b2


def test_read_bridge_best_reads_from_the_bridge_that_is_ahead():
    """The network-advantage topology puts one bridge beside each honest
    group; `read_bridge: best` makes the attacker see the honest chain
    through whichever bridge is ahead this tick (height, then the current
    bridge on a tie), instead of the first bridge only."""
    a, b1, b2 = _two_bridge_agent("best")
    assert a._select_read_bridge() is b2 and a.bridge_rpc is b2
    b1.get_info.return_value = {"height": 12, "top_block_hash": "c" * 64}
    assert a._select_read_bridge() is b2          # tie: keep the current one
    b1.get_info.return_value = {"height": 13, "top_block_hash": "d" * 64}
    assert a._select_read_bridge() is b1
    b2.get_info.side_effect = RPCError("down")
    assert a._select_read_bridge() is b1          # an unreachable bridge is skipped


def test_read_bridge_defaults_to_the_first_bridge():
    a, b1, b2 = _two_bridge_agent()
    assert a.read_bridge == "first"
    assert a._select_read_bridge() is b1 and a.bridge_rpc is b1
    assert not b2.get_info.called


def test_release_feeds_missing_public_parents_to_an_isolated_bridge():
    """The network-advantage topology isolates bridge 1 from the public
    network (it peers only with the slow honest miner), so it lacks the public
    parents of the attacker's reveal and would reject it. With
    `feed_parents: true` the release first submits, from the attacker's own
    daemon, every public block from two below the bridge's height up to the
    fork (an already-known block is a harmless error), then the private ones."""
    a = _two_bridge_agent()[0]
    a.daemon_rpc = MagicMock()
    a.feed_parents = True
    b1, b2 = a.bridge_rpcs
    b1.get_info.return_value = {"height": 5}
    b2.get_info.return_value = {"height": 8}
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"blk{height}"}
    a._release_up_to(8, 9)
    assert [c.args[0] for c in b1.submit_block.call_args_list] == ["blk3", "blk4", "blk5", "blk6", "blk7", "blk8", "blk9"]
    assert [c.args[0] for c in b2.submit_block.call_args_list] == ["blk6", "blk7", "blk8", "blk9"]


def test_release_feeds_nothing_by_default():
    a = _two_bridge_agent()[0]
    a.daemon_rpc = MagicMock()
    assert a.feed_parents is False
    b1, b2 = a.bridge_rpcs
    a.daemon_rpc.get_block.side_effect = lambda height: {"blob": f"blk{height}"}
    a._release_up_to(8, 9)
    assert [c.args[0] for c in b1.submit_block.call_args_list] == ["blk8", "blk9"]
    assert not b1.get_info.called
