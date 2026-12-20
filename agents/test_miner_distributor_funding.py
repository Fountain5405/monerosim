"""Funding-path tests for agents.miner_distributor with a stubbed wallet-rpc.

Covers AGT-2 (timed-out transfers), AGT-3c (explicit md_output_amount),
AGT-11 (cycle index, non-retryable errors, balance strategy).
"""
import json
import time

import pytest
import requests

from agents.miner_distributor import MinerDistributorAgent
from agents.monero_rpc import RPCError

PREFIX = "4"
MINERS = ["miner-001", "miner-002"]
USERS = ["user-001", "user-002", "user-003", "user-004"]


def _addr(name):
    return PREFIX + name.replace("-", "x").ljust(94, "z")


def _timeout():
    err = RPCError("Request failed: HTTPConnectionPool: Read timed out. (read timeout=180)")
    err.__cause__ = requests.exceptions.ReadTimeout("Read timed out.")
    return err


class World:
    """Shared state behind every stubbed WalletRPC."""

    def __init__(self):
        self.split_calls = []          # (port, destinations)
        self.split_effects = {}        # port -> list of exceptions/None (consumed per call; None = succeed)
        self.transfers = {"out": [], "pending": []}
        self.transfers_exc = None
        self.unlocked = {}             # port -> atomic unlocked balance
        self.n_tx = 0


@pytest.fixture
def world(mocker):
    w = World()

    class FakeWallet:
        def __init__(self, host, port, timeout=180):
            self.port = port

        def wait_until_ready(self, **kw):
            return True

        def refresh(self, **kw):
            return {}

        def get_balance(self, account_index=0):
            return {"unlocked_balance": w.unlocked.get(self.port, 10**18), "balance": 10**18}

        def transfer_split(self, destinations, **kw):
            w.split_calls.append((self.port, destinations))
            effects = w.split_effects.get(self.port, [])
            effect = effects.pop(0) if effects else None
            if effect is not None:
                raise effect
            w.n_tx += 1
            return {"tx_hash_list": [f"hash{w.n_tx}"]}

        def get_transfers(self, **kw):
            if w.transfers_exc:
                raise w.transfers_exc
            return w.transfers

    for mod in ("agents.miner_distributor.agent", "agents.miner_distributor.funding",
                "agents.miner_distributor.selection"):
        mocker.patch(f"{mod}.WalletRPC", FakeWallet)
    mocker.patch("agents.miner_distributor.agent.time.sleep")
    return w


def _agent(shared_dir, attrs=None):
    agent = MinerDistributorAgent(agent_id="miner-distributor", shared_dir=shared_dir,
                                  attributes=attrs or [["miner_selection_strategy", "balance"]])
    agent._parse_configuration()
    agent.miners = [
        {"agent_id": m, "ip_addr": "10.0.0.1", "wallet_rpc_port": 1000 + i,
         "wallet_address": _addr(m), "weight": 1}
        for i, m in enumerate(MINERS)
    ]
    agent.write_shared_state("agent_registry.json", {"agents": [
        {"id": u, "ip_addr": "10.0.1.1", "wallet_rpc_port": 2000 + i, "wallet_address": _addr(u),
         "attributes": {"can_receive_distributions": "true"}}
        for i, u in enumerate(USERS)
    ]})
    agent._write_funding_status(list(USERS), [], True)
    return agent


def _ledger(agent):
    path = agent.shared_dir / "transactions" / f"{agent.agent_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _pending_transfer(agent, txid, users=USERS):
    """A wallet transfer that realises a full batch of `users` (2 outputs x 5 XMR each)."""
    dests = [{"address": _addr(u), "amount": 5 * 10**12} for u in users for _ in range(2)]
    return {"txid": txid, "timestamp": time.time(), "destinations": dests}


# ---- AGT-2 ---------------------------------------------------------------

def test_timeout_sends_once_and_does_not_fail_over(shared_dir, world):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [_timeout()]
    world.transfers_exc = _timeout()          # wallet cannot answer either: still unknown
    agent._run_funding_cycle()
    assert len(world.split_calls) == 1
    assert [e["status"] for e in _ledger(agent)] == ["unknown"]
    assert len(agent._unresolved) == 1
    assert agent._funding_cycle_index == 0    # nobody known funded
    # No new sends while the attempt is unresolved
    assert agent.run_iteration() == 30.0
    assert len(world.split_calls) == 1


def test_timeout_reconciled_counts_recipients_as_funded(shared_dir, world):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [_timeout()]
    world.transfers = {"out": [], "pending": [_pending_transfer(agent, "found1")]}
    agent._run_funding_cycle()
    assert len(world.split_calls) == 1
    ledger = _ledger(agent)
    assert [e["status"] for e in ledger] == ["unknown", "reconciled"]
    assert ledger[1]["tx_hashes"] == ["found1"]
    assert {r["id"] for r in ledger[1]["recipients"]} == set(USERS)
    assert agent._funding_cycle_index == 0    # whole batch funded, wrapped around 4 recipients
    assert agent._unresolved == []


def test_timeout_reconciled_in_initial_funding_marks_funded(shared_dir, world):
    agent = _agent(shared_dir)
    agent._write_funding_status([], [], False)
    agent.waiting_for_maturity = False
    world.split_effects[1000] = [_timeout()]
    world.transfers = {"out": [], "pending": [_pending_transfer(agent, "found1")]}
    agent._perform_initial_funding()
    assert len(world.split_calls) == 1
    status = agent._read_funding_status()
    assert sorted(status["funded_recipients"]) == USERS
    assert status["completed"] is True


def test_timeout_not_found_records_not_sent_and_retries_next_cycle(shared_dir, world):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [_timeout()]
    agent._run_funding_cycle()                # wallet answers: nothing was sent
    assert len(world.split_calls) == 1
    assert [e["status"] for e in _ledger(agent)] == ["unknown", "not_sent"]
    assert agent._unresolved == []
    agent._run_funding_cycle()                # later cycle: recipients eligible again
    assert len(world.split_calls) == 2
    ledger = _ledger(agent)
    assert ledger[-1]["tx_hashes"] == ["hash1"] and "status" not in ledger[-1]


def test_older_identical_transfer_in_ledger_is_not_matched(shared_dir, world):
    agent = _agent(shared_dir)
    agent.append_shared_record("transactions", {"tx_hashes": ["older"], "sender_id": "miner-001",
                                                "recipients": [], "total_amount": 0.0,
                                                "timestamp": time.time() - 5})
    world.split_effects[1000] = [_timeout()]
    world.transfers = {"out": [_pending_transfer(agent, "older")], "pending": []}
    agent._run_funding_cycle()
    assert [e.get("status") for e in _ledger(agent)] == [None, "unknown", "not_sent"]


def test_non_timeout_error_takes_normal_retry_path(shared_dir, world):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [RPCError("RPC error: {'code': -4, 'message': 'boom'}")] * 5
    agent._run_funding_cycle()
    assert [p for p, _ in world.split_calls] == [1000] * 5 + [1001]   # 5 retries, then failover
    assert [e.get("status") for e in _ledger(agent)] == [None]


# ---- AGT-3c --------------------------------------------------------------

def test_md_output_amount_below_min_transaction_amount_still_sends(shared_dir, world):
    agent = _agent(shared_dir, [["md_output_amount", "0.05"], ["min_transaction_amount", "0.1"]])
    ok, funded, failed = agent._send_batch_transaction(
        agent.miners[0], [{"id": u, "wallet_address": _addr(u)} for u in USERS[:2]])
    assert ok and funded == USERS[:2] and failed == []
    assert [d["amount"] for d in world.split_calls[0][1]] == [50_000_000_000] * 4


# ---- AGT-11 --------------------------------------------------------------

def test_cycle_index_advances_by_recipients_funded(shared_dir, world):
    agent = _agent(shared_dir)
    world.unlocked = {1000: 25 * 10**12, 1001: 25 * 10**12}   # fits 2 recipients (10 XMR each)
    agent._run_funding_cycle()
    assert [d["address"] for d in world.split_calls[0][1]][::2] == [_addr(u) for u in USERS[:2]]
    assert agent._funding_cycle_index == 2
    agent._run_funding_cycle()                                # the dropped tail comes next
    assert [d["address"] for d in world.split_calls[1][1]][::2] == [_addr(u) for u in USERS[2:]]
    assert agent._funding_cycle_index == 0


def test_cycle_index_unchanged_when_nobody_funded(shared_dir, world):
    agent = _agent(shared_dir)
    world.unlocked = {1000: 0, 1001: 0}
    agent._run_funding_cycle()
    assert agent._funding_cycle_index == 0 and world.split_calls == []


@pytest.mark.parametrize("message", [
    "RPC error: {'code': -19, 'message': 'not enough outputs to use Please use sweep_dust.'}",
    "RPC error: {'code': -17, 'message': 'tx not possible'}",
])
def test_unretryable_wallet_errors_fail_over_at_once(shared_dir, world, message):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [RPCError(message)]
    agent._run_funding_cycle()
    assert [p for p, _ in world.split_calls] == [1000, 1001]


def test_balance_strategy_picks_most_unlocked_ties_by_id(shared_dir, world):
    agent = _agent(shared_dir)
    world.unlocked = {1000: 5, 1001: 9}
    assert agent._select_miner_excluding(set())["agent_id"] == "miner-002"
    world.unlocked = {1000: 9, 1001: 9}
    assert agent._select_miner_excluding(set())["agent_id"] == "miner-001"
    assert agent._select_miner_excluding({"miner-001"})["agent_id"] == "miner-002"


# ---- follow-ups ----------------------------------------------------------

def test_cycle_batch_capped_at_recipient_count(shared_dir, world):
    agent = _agent(shared_dir, [["miner_selection_strategy", "balance"], ["md_n_recipients", "5"]])
    agent._write_funding_status(USERS[:3], [], True)
    agent._run_funding_cycle()
    assert len(world.split_calls) == 1
    addrs = [d["address"] for d in world.split_calls[0][1]]
    assert addrs[::2] == [_addr(u) for u in USERS[:3]]       # 3 distinct recipients, once each
    assert len(addrs) == 3 * 2                               # md_out_per_tx outputs each
    assert agent._funding_cycle_index == 0                   # wrapped past the last funded


def test_cycle_index_still_advances_with_cap_and_trim(shared_dir, world):
    agent = _agent(shared_dir, [["miner_selection_strategy", "balance"], ["md_n_recipients", "5"]])
    agent._write_funding_status(USERS[:3], [], True)
    world.unlocked = {1000: 25 * 10**12, 1001: 25 * 10**12}  # fits 2 of the 3
    agent._run_funding_cycle()
    assert agent._funding_cycle_index == 2
    agent._run_funding_cycle()
    assert [d["address"] for d in world.split_calls[1][1]][::2] == [_addr(USERS[2]), _addr(USERS[0])]


def test_partial_reconcile_records_only_covered_recipients(shared_dir, world):
    agent = _agent(shared_dir)
    agent._write_funding_status([], [], False)
    agent.waiting_for_maturity = False
    world.split_effects[1000] = [_timeout()]
    # The wallet shows a tx paying only user-001 (2 x 5 XMR)
    world.transfers = {"out": [], "pending": [_pending_transfer(agent, "half", USERS[:1])]}
    agent._perform_initial_funding()
    ledger = _ledger(agent)
    assert [e["status"] for e in ledger] == ["unknown", "reconciled"]
    assert ledger[1]["tx_hashes"] == ["half"]
    assert [r["id"] for r in ledger[1]["recipients"]] == [USERS[0]]
    status = agent._read_funding_status()
    assert status["funded_recipients"] == [USERS[0]]
    # The uncovered recipients are eligible again on the next pass
    world.transfers = {"out": [], "pending": []}
    agent._perform_initial_funding()
    assert len(world.split_calls) == 2
    assert {d["address"] for d in world.split_calls[1][1]} == {_addr(u) for u in USERS[1:]}


# ---- B5-2 ----------------------------------------------------------------

def test_early_return_does_not_see_a_stale_timed_out_flag(shared_dir, world, mocker):
    agent = _agent(shared_dir)
    world.split_effects[1000] = [_timeout()]
    world.transfers_exc = _timeout()
    agent._run_funding_cycle()
    assert agent._timed_out_last_send is True          # the timed-out send
    mocker.patch.object(agent, "_get_recipient_address", return_value=None)
    ok, funded, failed = agent._send_batch_transaction(agent.miners[0], [{"id": "user-001"}])
    assert (ok, funded, failed) == (False, [], ["user-001"])
    assert agent._timed_out_last_send is False         # an early return must not keep the old True


def test_unloaded_miner_wallet_is_an_unanswered_reconcile_try(shared_dir, world):
    # B5-3: the distributor cannot re-open a miner's wallet; -13 stays "unanswered".
    agent = _agent(shared_dir)
    world.split_effects[1000] = [_timeout()]
    world.transfers_exc = RPCError("-13 No wallet file")
    agent._run_funding_cycle()
    assert len(agent._unresolved) == 1
    for _ in range(agent._MAX_RESOLVE_TRIES):
        agent._resolve_unresolved()
    assert agent._unresolved == []
    assert [e["status"] for e in _ledger(agent)] == ["unknown"]
