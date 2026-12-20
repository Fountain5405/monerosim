"""Smoke tests for agents.regular_user.

Exercises the constructor and the transaction-parameter parser without
touching wallet/daemon RPC. The activity_start_time helper does
SHADOW_EPOCH arithmetic; we cover the past-epoch and future-epoch branches
plus the zero-disabled branch.
"""
import time

import pytest

from agents.base_agent import SHADOW_EPOCH
from agents.regular_user import RegularUserAgent


def test_constructor_does_not_raise(shared_dir):
    """A regular user constructs cleanly with empty attributes."""
    agent = RegularUserAgent(
        agent_id="user-01",
        shared_dir=shared_dir,
        tx_frequency=60,
        attributes=[],
    )
    assert agent.agent_id == "user-01"
    assert agent.is_miner is False
    # Deterministic seeding wired up.
    assert isinstance(agent.agent_seed, int)


def test_setup_transaction_parameters_reads_attributes(shared_dir):
    """_setup_transaction_parameters pulls min/max amounts and interval
    from agent attributes and exposes them as instance fields."""
    attrs = [
        ["min_transaction_amount", "0.5"],
        ["max_transaction_amount", "2.5"],
        ["transaction_interval", "120"],
        ["tx_send_probability", "0.5"],
    ]
    agent = RegularUserAgent(
        agent_id="user-02",
        shared_dir=shared_dir,
        attributes=attrs,
    )
    agent._setup_transaction_parameters()

    assert agent.min_tx_amount == pytest.approx(0.5)
    assert agent.max_tx_amount == pytest.approx(2.5)
    assert agent.tx_interval == 120
    assert agent.tx_send_probability == pytest.approx(0.5)
    # No activity_start_time means the agent is ready to transact.
    assert agent.waiting_for_activity_start is False
    assert agent.activity_start_time == 0


def test_setup_transaction_parameters_uses_defaults(shared_dir):
    """When attributes are missing the parser falls back to documented
    defaults (0.1 / 1.0 XMR, 60s interval, 0.75 send probability)."""
    agent = RegularUserAgent(
        agent_id="user-03",
        shared_dir=shared_dir,
        attributes=[],
    )
    agent._setup_transaction_parameters()
    assert agent.min_tx_amount == pytest.approx(0.1)
    assert agent.max_tx_amount == pytest.approx(1.0)
    assert agent.tx_interval == 60
    assert agent.tx_send_probability == pytest.approx(0.75)


def test_activity_start_time_in_future_sets_waiting_flag(shared_dir, mocker):
    """A future activity_start_time (sim seconds) sets waiting_for_activity_start."""
    # Pin time.time() to just-after SHADOW_EPOCH so a 3600s start is in the future.
    mocker.patch(
        "agents.regular_user.time.time",
        return_value=SHADOW_EPOCH + 100.0,
    )
    agent = RegularUserAgent(
        agent_id="user-04",
        shared_dir=shared_dir,
        attributes=[["activity_start_time", "3600"]],
    )
    agent._setup_transaction_parameters()
    # activity_start_time is recorded as the unix timestamp (SHADOW_EPOCH + 3600).
    assert agent.activity_start_time == SHADOW_EPOCH + 3600
    assert agent.waiting_for_activity_start is True


def test_activity_start_time_in_past_does_not_wait(shared_dir, mocker):
    """If sim time has already passed the activity_start_time, no wait."""
    # Pin time.time() well past the configured 60s start.
    mocker.patch(
        "agents.regular_user.time.time",
        return_value=SHADOW_EPOCH + 7200.0,
    )
    agent = RegularUserAgent(
        agent_id="user-05",
        shared_dir=shared_dir,
        attributes=[["activity_start_time", "60"]],
    )
    agent._setup_transaction_parameters()
    assert agent.waiting_for_activity_start is False


# ---------------------------------------------------------------------------
# AGT-2 / AGT-4 / AGT-14: stubbed wallets
# ---------------------------------------------------------------------------
import json

import requests

from agents.monero_rpc import RPCError
from agents.shared_records import load_records

PEER = "4" + "A" * 94


class StubWallet:
    """A wallet-rpc stand-in. ``fail_opens`` open_wallet calls fail first;
    ``transfers`` is what get_transfers reports (None: it raises)."""

    def __init__(self, fail_opens=0, balance=10**13):
        self.fail_opens, self.opened, self.balance = fail_opens, False, balance
        self.transfer_calls, self.transfers = [], {"out": []}
        self.store_calls = self.close_calls = 0
        self.transfer_error = None
        self.get_balance_error = None
        self.unloaded = False         # wallet-rpc restarted: no wallet open until open_wallet
        self.open_calls = 0
        self.open_error = None        # open_wallet raises this (when set)
        self.create_error = None      # create_wallet raises this (when set)

    def wait_until_ready(self, max_wait=0):
        pass

    def create_wallet(self, name, password=""):
        raise self.create_error

    def open_wallet(self, name, password=""):
        self.open_calls += 1
        if self.open_error:
            raise self.open_error
        if self.fail_opens > 0:
            self.fail_opens -= 1
            raise RPCError("Request failed: connection refused")
        self.opened = True
        self.unloaded = False

    def get_address(self):
        if not self.opened:
            raise RPCError("No wallet file")
        return "4" + "B" * 94

    def get_balance(self):
        if self.get_balance_error:
            raise self.get_balance_error
        return {"unlocked_balance": self.balance}

    def transfer(self, destinations, priority=1):
        self.transfer_calls.append(destinations)
        if self.transfer_error:
            raise self.transfer_error
        return {"tx_hash": f"tx{len(self.transfer_calls)}"}

    def get_transfers(self, **kw):
        if self.unloaded:
            raise RPCError("-13 No wallet file")
        if self.transfers is None:
            raise RPCError("Request failed: connection refused")
        return self.transfers

    def refresh(self):
        pass

    def get_height(self):
        return 1

    def reset_session(self):
        pass

    def set_daemon(self, *a, **kw):
        pass

    def store(self):
        self.store_calls += 1

    def close_wallet(self):
        self.close_calls += 1


@pytest.fixture
def clock(mocker):
    now = [1_000_000.0]
    mocker.patch("agents.regular_user.time.time", side_effect=lambda: now[0])
    mocker.patch("agents.regular_user.time.sleep")
    return now


def make_user(shared_dir, wallet, **attrs):
    attrs = {"tx_send_probability": "1.0", "transaction_interval": "60", **attrs}
    agent = RegularUserAgent(agent_id="user-01", shared_dir=shared_dir,
                             attributes=[[k, v] for k, v in attrs.items()])
    agent.wallet_rpc = wallet
    (shared_dir / "agent_registry.json").write_text(json.dumps(
        {"agents": [{"id": "user-02", "wallet_address": PEER}]}))
    return agent


def events(shared_dir):
    return [r["event"] for r in load_records(shared_dir, "agent_health")]


def ledger(shared_dir):
    return load_records(shared_dir, "transactions")


def test_failed_setup_is_retried_with_backoff_and_never_runs_transaction_code(shared_dir, clock):
    wallet = StubWallet(fail_opens=3)
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    assert agent._setup_ok is False
    assert events(shared_dir) == ["setup_failed"]

    sleeps = []
    for _ in range(10):                      # iterations until the wallet finally opens
        sleeps.append(agent.run_iteration())  # no AttributeError
        if agent._setup_ok:
            break
        clock[0] += sleeps[-1]
    # waits for the first retry (30 s), fails again (60 s), fails again (120 s), then succeeds
    assert sleeps[:4] == pytest.approx([30.0, 60.0, 120.0, 60.0])
    assert agent._setup_ok is True
    assert wallet.transfer_calls != []       # and it then sends
    assert events(shared_dir) == ["setup_failed", "recovered"]
    assert agent.tx_interval == 60           # parameters exist


def test_setup_retry_delay_stops_doubling_at_300(shared_dir, clock):
    agent = make_user(shared_dir, StubWallet(fail_opens=99))
    agent._setup_agent()
    delays = []
    for _ in range(8):
        clock[0] = agent._next_setup_at
        delays.append(agent.run_iteration())
    assert max(delays) == 300.0 and delays[-1] == 300.0
    assert events(shared_dir) == ["setup_failed"]   # one event, not one per retry


def test_user_info_carries_the_amounts(shared_dir, clock):
    agent = make_user(shared_dir, StubWallet(), min_transaction_amount="0.5", max_transaction_amount="2.5")
    agent._setup_agent()
    info = json.loads((shared_dir / "user-01_user_info.json").read_text())
    assert (info["min_tx_amount"], info["max_tx_amount"]) == (0.5, 2.5)


def test_only_the_agent_that_opened_the_wallet_stores_and_closes_it(shared_dir, clock):
    wallet = StubWallet()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    assert agent.owns_wallet is True
    agent.cleanup()
    assert (wallet.store_calls, wallet.close_calls) == (1, 1)

    failed = StubWallet(fail_opens=99)
    other = make_user(shared_dir, failed)
    other._setup_agent()
    other.cleanup()
    assert (failed.store_calls, failed.close_calls) == (0, 0)


def test_lost_wallet_is_reopened_with_backoff_and_reported_once(shared_dir, clock):
    wallet = StubWallet()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.get_balance_error = RPCError("-13 No wallet file")
    wallet.fail_opens = 3                    # the re-open fails three times
    sleeps = []
    for _ in range(4):
        sleeps.append(agent.run_iteration())
        clock[0] += sleeps[-1]
    assert sleeps == pytest.approx([30.0, 60.0, 120.0, 30.0])   # the 4th re-open worked
    assert events(shared_dir) == ["wallet_lost", "recovered"]
    wallet.get_balance_error = None
    assert agent.run_iteration() == 60.0
    assert events(shared_dir) == ["wallet_lost", "recovered"]


def timeout():
    return requests.exceptions.ReadTimeout("Read timed out. (read timeout=180)")


def test_timed_out_transfer_that_went_through_is_reconciled_not_resent(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.transfers = {"out": [{"txid": "ab" * 32, "timestamp": clock[0] + 1,
                                 "destinations": [{"address": PEER, "amount": 1}]}]}
    agent.run_iteration()
    entries = ledger(shared_dir)
    assert [e["status"] for e in entries] == ["unknown", "reconciled"]
    assert entries[0]["tx_hashes"] == [] and entries[1]["tx_hashes"] == ["ab" * 32]
    assert entries[1]["sender_id"] == "user-01"
    assert entries[1]["recipients"][0]["id"] == "user-02"
    assert len(wallet.transfer_calls) == 1


def test_timed_out_transfer_that_never_happened_is_recorded_not_sent(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    agent.run_iteration()
    assert [e["status"] for e in ledger(shared_dir)] == ["unknown", "not_sent"]
    assert agent._pending_attempt is None


def test_unanswered_reconcile_blocks_new_sends_and_gives_up_after_ten_tries(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.transfers = None                  # get_transfers cannot answer
    agent.run_iteration()                    # try 1, right after the timeout
    assert agent._pending_attempt["tries"] == 1
    for expected in range(2, 10):
        agent.run_iteration()
        assert agent._pending_attempt["tries"] == expected
    assert len(wallet.transfer_calls) == 1   # nothing new sent while open
    agent.run_iteration()                    # try 10: give up
    assert agent._pending_attempt is None
    assert [e["status"] for e in ledger(shared_dir)] == ["unknown"]
    assert len(wallet.transfer_calls) == 1
    agent.run_iteration()                    # now it may send again
    assert len(wallet.transfer_calls) == 2


def test_unanswered_reconcile_resolved_on_a_later_iteration(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.transfers = None
    agent.run_iteration()
    wallet.transfers = {"out": []}
    wallet.transfer_error = None
    agent.run_iteration()                    # reconciles to not_sent, sends nothing new this turn
    assert [e["status"] for e in ledger(shared_dir)] == ["unknown", "not_sent"]
    assert len(wallet.transfer_calls) == 1


def test_wallet_error_that_is_not_a_timeout_is_not_a_ledger_entry(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = RPCError("not enough money")
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    agent.run_iteration()
    assert ledger(shared_dir) == []
    assert agent._pending_attempt is None


# ---- B5-3: a pending reconcile re-opens a wallet that is not loaded ---------

def test_reconcile_reopens_a_wallet_that_is_not_loaded_and_retries_untallied(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.unloaded = True                   # wallet-rpc restarted during the transfer
    agent.run_iteration()                    # timeout -> unknown -> get_transfers says -13
    assert wallet.open_calls == 2            # setup + the re-open
    assert agent._pending_attempt["tries"] == 0
    agent.run_iteration()                    # reconciles on the re-opened wallet
    assert agent._pending_attempt is None
    assert [e["status"] for e in ledger(shared_dir)] == ["unknown", "not_sent"]


def test_reconcile_with_a_wallet_that_cannot_be_reopened_is_not_given_up(shared_dir, clock):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.unloaded = True
    wallet.fail_opens = 99
    for _ in range(15):                      # more than RECONCILE_MAX_TRIES
        agent.run_iteration()
    assert agent._pending_attempt["tries"] == 0
    wallet.fail_opens = 0
    agent.run_iteration()                    # re-open works
    agent.run_iteration()                    # reconcile answers
    assert agent._pending_attempt is None


def _unloaded_with_pending(shared_dir):
    wallet = StubWallet()
    wallet.transfer_error = timeout()
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    wallet.unloaded = True                   # wallet-rpc restarted during the transfer
    return wallet, agent


def test_reconcile_reopen_failure_is_reported_and_backs_off(shared_dir, clock):
    wallet, agent = _unloaded_with_pending(shared_dir)
    wallet.fail_opens = 2
    first = agent.run_iteration()            # timeout -> unknown -> -13 -> re-open fails
    assert first == 30.0
    assert agent._pending_attempt["tries"] == 0
    assert agent.run_iteration() == 60.0     # fails again: backoff doubled
    assert events(shared_dir) == ["wallet_lost"]   # reported once
    assert agent._pending_attempt["tries"] == 0

    assert agent.run_iteration() == 30.0     # re-open works
    assert events(shared_dir) == ["wallet_lost", "recovered"]
    assert agent._recover_delay == 30.0      # backoff reset
    assert agent.run_iteration() == 30.0     # reconcile answers
    assert agent._pending_attempt is None


def test_reconcile_reopen_success_at_once_writes_no_health_record(shared_dir, clock):
    wallet, agent = _unloaded_with_pending(shared_dir)
    assert agent.run_iteration() == 60.0     # re-opened inline: the normal transaction interval
    assert agent._recover_delay == 30.0
    assert events(shared_dir) == []


# ---- B5-4: the last-attempt path owns the wallet it found open --------------

def test_wallet_found_open_after_open_and_create_both_raised_is_owned(shared_dir, clock):
    wallet = StubWallet()
    wallet.open_error = RPCError("Failed to open wallet: Read timed out")
    wallet.create_error = RPCError("Request failed: Read timed out")
    wallet.opened = True                     # the stalled wallet-rpc did open it after all
    agent = make_user(shared_dir, wallet)
    agent._setup_agent()
    assert agent._setup_ok is True
    assert agent.owns_wallet is True
    agent.cleanup()
    assert (wallet.store_calls, wallet.close_calls) == (1, 1)
