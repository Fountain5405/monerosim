"""Smoke tests for agents.base_agent helpers.

Covers the static/utility helpers that don't require live RPC: parse_bool,
retry_with_backoff, and write/read_shared_state round-trip.
"""
import pytest

from agents.base_agent import BaseAgent, retry_with_backoff


# ---------------------------------------------------------------------------
# parse_bool: pure data table test
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    # bool passthrough
    (True, True),
    (False, False),
    # numeric coercion
    (1, True),
    (0, False),
    (1.5, True),
    (0.0, False),
    # canonical truthy strings (case-insensitive)
    ("true", True),
    ("True", True),
    ("TRUE", True),
    ("1", True),
    ("yes", True),
    ("on", True),
    # canonical falsy strings
    ("false", False),
    ("False", False),
    ("0", False),
    ("no", False),
    ("off", False),
    # unrecognized -> default
    ("maybe", False),
    ("", False),
    (None, False),
    ([], False),
])
def test_parse_bool_table(value, expected):
    assert BaseAgent.parse_bool(value) is expected


def test_parse_bool_default_is_respected_for_unknown():
    # default=True should win when the string is unrecognized.
    assert BaseAgent.parse_bool("garbage", default=True) is True
    assert BaseAgent.parse_bool(None, default=True) is True


# ---------------------------------------------------------------------------
# retry_with_backoff: retries N times then re-raises the last exception
# ---------------------------------------------------------------------------

def test_retry_with_backoff_returns_on_success_first_try(mocker):
    sleep = mocker.patch("agents.base_agent.time.sleep")
    fn = mocker.Mock(return_value="ok")
    assert retry_with_backoff(fn, max_retries=3) == "ok"
    assert fn.call_count == 1
    sleep.assert_not_called()


def test_retry_with_backoff_retries_then_succeeds(mocker):
    sleep = mocker.patch("agents.base_agent.time.sleep")
    # Fail twice, succeed on third call.
    fn = mocker.Mock(side_effect=[RuntimeError("a"), RuntimeError("b"), "ok"])
    assert retry_with_backoff(fn, max_retries=3, initial_delay=1.0,
                              backoff_factor=2.0) == "ok"
    assert fn.call_count == 3
    # Two sleeps between three attempts: 1.0s then 2.0s (backoff).
    assert sleep.call_args_list == [mocker.call(1.0), mocker.call(2.0)]


def test_retry_with_backoff_reraises_after_max_retries(mocker):
    mocker.patch("agents.base_agent.time.sleep")
    fn = mocker.Mock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        retry_with_backoff(fn, max_retries=3)
    # Wrapped function was tried exactly max_retries times.
    assert fn.call_count == 3


# ---------------------------------------------------------------------------
# write_shared_state / read_shared_state: round-trip via tmp_path
# ---------------------------------------------------------------------------

class _MinimalAgent(BaseAgent):
    """Bare-bones concrete subclass for exercising shared-state helpers
    without going through setup() (which would touch RPC and disk)."""

    def _setup_agent(self):  # pragma: no cover - never invoked here
        pass

    def run_iteration(self):  # pragma: no cover - never invoked here
        return 1.0


def test_shared_state_round_trip(shared_dir):
    agent = _MinimalAgent(agent_id="t1", shared_dir=shared_dir)
    payload = {"hello": "world", "count": 3, "items": [1, 2, 3]}

    agent.write_shared_state("test_state.json", payload)
    assert (shared_dir / "test_state.json").exists()

    loaded = agent.read_shared_state("test_state.json")
    assert loaded == payload


def test_shared_state_read_missing_returns_none(shared_dir):
    agent = _MinimalAgent(agent_id="t2", shared_dir=shared_dir)
    assert agent.read_shared_state("does_not_exist.json") is None


# ---------------------------------------------------------------------------
# append_shared_record: per-writer JSONL, replaces append_shared_list
# ---------------------------------------------------------------------------

def test_append_shared_record_writes_per_writer_jsonl(shared_dir):
    agent = _MinimalAgent(agent_id="t3", shared_dir=shared_dir)
    tx_record = {"tx_hashes": ["abc"], "sender_id": "t3"}

    first = agent.append_shared_record("transactions", tx_record)
    second = agent.append_shared_record("transactions", tx_record)

    path = shared_dir / "transactions" / "t3.jsonl"
    assert path.exists()
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert first["seq"] == 1
    assert second["seq"] == 2
    assert first["writer_id"] == "t3"
    assert second["writer_id"] == "t3"
    # append_shared_record must not mutate the caller's dict.
    assert tx_record == {"tx_hashes": ["abc"], "sender_id": "t3"}


def test_append_shared_list_removed():
    assert not hasattr(BaseAgent, "append_shared_list")


def test_cleanup_closes_record_writers(shared_dir, mocker):
    from agents.shared_records import RecordWriter
    close_spy = mocker.spy(RecordWriter, "close")

    agent = _MinimalAgent(agent_id="t4", shared_dir=shared_dir)
    agent.append_shared_record("transactions", {"sender_id": "t4"})
    agent.cleanup()

    close_spy.assert_called_once()


# ---------------------------------------------------------------------------
# AGT-4: agent_health records, wallet ownership at shutdown, dead code gone
# ---------------------------------------------------------------------------

def _health_events(shared_dir, agent_id):
    from agents.shared_records import load_records
    return [r["event"] for r in load_records(shared_dir, "agent_health") if r["agent_id"] == agent_id]


def test_record_health_writes_only_state_changes(shared_dir):
    agent = _MinimalAgent(agent_id="h1", shared_dir=shared_dir)
    agent.record_health("recovered")              # nothing failed yet: not written
    agent.record_health("setup_failed", "x")
    agent.record_health("setup_failed", "x")      # repeat: not written
    agent.record_health("recovered")
    agent.record_health("recovered")
    agent.record_health("wallet_lost", "y")
    assert _health_events(shared_dir, "h1") == ["setup_failed", "recovered", "wallet_lost"]
    from agents.shared_records import load_records
    first = load_records(shared_dir, "agent_health")[0]
    assert {"agent_id", "event", "detail", "timestamp"} <= set(first)


def test_cleanup_stores_and_closes_only_a_wallet_this_agent_opened(shared_dir, mocker):
    wallet = mocker.MagicMock()
    agent = _MinimalAgent(agent_id="w1", shared_dir=shared_dir)
    agent.wallet_rpc = wallet
    agent.cleanup()                               # e.g. the autonomous miner on a miner host
    wallet.store.assert_not_called()
    wallet.close_wallet.assert_not_called()

    agent.owns_wallet = True                      # e.g. the regular user that opened it
    agent.cleanup()
    wallet.store.assert_called_once()
    wallet.close_wallet.assert_called_once()


def test_wallet_rpc_restart_code_is_gone():
    assert not hasattr(BaseAgent, "restart_wallet_rpc")
    assert not hasattr(BaseAgent, "_find_wallet_rpc_pid")
