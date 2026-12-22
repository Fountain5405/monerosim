"""Tests for agents.transfer_outcome (timed-out transfer classification and reconciliation)."""
import json
import time

import pytest
import requests

from agents.monero_rpc import RPCError
from agents.transfer_outcome import (
    covered_addresses,
    is_transport_timeout,
    load_recorded_hashes,
    reconcile_transfers,
    WalletNotLoaded,
)

A1, A2 = "4" + "a" * 94, "4" + "b" * 94


def _wrapped(inner):
    err = RPCError(f"Request failed: {inner}")
    err.__cause__ = inner
    return err


def test_read_timeout_is_transport_timeout():
    assert is_transport_timeout(_wrapped(requests.exceptions.ReadTimeout("Read timed out. (read timeout=180)")))


def test_dropped_connection_is_transport_timeout():
    exc = requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed connection'))")
    assert is_transport_timeout(_wrapped(exc))


def test_nothing_sent_is_not_transport_timeout():
    assert not is_transport_timeout(_wrapped(requests.exceptions.ConnectTimeout("connect timeout")))
    assert not is_transport_timeout(_wrapped(requests.exceptions.ConnectionError(
        "Failed to establish a new connection: [Errno 111] Connection refused")))


def test_wallet_error_object_is_not_transport_timeout():
    assert not is_transport_timeout(RPCError("RPC error: {'code': -17, 'message': 'not enough money'}"))
    # Even if the wallet's message mentions a timeout, it was returned as an error object.
    assert not is_transport_timeout(RPCError("RPC error: {'code': -1, 'message': 'daemon timed out'}"))


def test_text_fallback_without_exception_chain():
    assert is_transport_timeout(RPCError("Request failed: HTTPConnectionPool(host='h', port=1): Read timed out. (read timeout=180)"))
    assert not is_transport_timeout(RPCError("Request failed: Max retries exceeded (connect timeout=180)"))


class _Wallet:
    def __init__(self, result=None, exc=None):
        self.result, self.exc = result, exc

    def get_transfers(self, **kw):
        if self.exc:
            raise self.exc
        return self.result


def _tx(txid, dests, ts=None):
    return {"txid": txid, "timestamp": ts or time.time(),
            "destinations": [{"address": a, "amount": n} for a, n in dests]}


DESTS = [{"address": A1, "amount": 5}, {"address": A1, "amount": 5}, {"address": A2, "amount": 5}]


def test_reconcile_unanswered_wallet_is_unknown():
    assert reconcile_transfers(_Wallet(exc=RPCError("Request failed: Read timed out")), DESTS, time.time(), set()) is None


def test_reconcile_no_wallet_loaded_raises_so_the_caller_can_reopen():
    for msg in ("-13 No wallet file", "No wallet file"):
        with pytest.raises(WalletNotLoaded):
            reconcile_transfers(_Wallet(exc=RPCError(msg)), DESTS, time.time(), set())


def test_reconcile_finds_and_excludes_recorded():
    wallet = _Wallet({"out": [_tx("old", [(A1, 10), (A2, 5)])], "pending": [_tx("new", [(A1, 10), (A2, 5)])]})
    found = reconcile_transfers(wallet, DESTS, time.time() - 1, {"old"})
    assert [t["txid"] for t in found] == ["new"]
    assert covered_addresses(found, DESTS) == {A1, A2}
    assert reconcile_transfers(wallet, DESTS, time.time() - 1, {"old", "new"}) == []


def test_reconcile_ignores_other_destinations_and_stale_transfers():
    wallet = _Wallet({"out": [_tx("other", [("4" + "c" * 94, 10)]),
                              _tx("stale", [(A1, 10)], ts=time.time() - 10000)], "pending": []})
    assert reconcile_transfers(wallet, DESTS, time.time(), set()) == []


def _no_dests(txid, amount, ts=None):
    """An entry the wallet rebuilt from the chain: amount known, no destinations."""
    return {"txid": txid, "timestamp": ts or time.time(), "amount": amount}


def test_reconcile_matches_a_transfer_whose_destinations_the_wallet_lost():
    wallet = _Wallet({"out": [_no_dests("lost", 15)], "pending": []})
    found = reconcile_transfers(wallet, DESTS, time.time() - 1, set())
    assert [t["txid"] for t in found] == ["lost"]
    assert covered_addresses(found, DESTS) == {A1, A2}
    assert reconcile_transfers(wallet, DESTS, time.time() - 1, {"lost"}) == []


def test_reconcile_without_destinations_needs_the_exact_total_and_time():
    wallet = _Wallet({"out": [_no_dests("other", 14), _no_dests("old", 15, ts=time.time() - 10000)]})
    assert reconcile_transfers(wallet, DESTS, time.time(), set()) == []


def test_reconcile_prefers_a_transfer_with_known_destinations():
    wallet = _Wallet({"out": [_no_dests("rebuilt", 15)], "pending": [_tx("known", [(A1, 10), (A2, 5)])]})
    found = reconcile_transfers(wallet, DESTS, time.time() - 1, set())
    assert [t["txid"] for t in found] == ["known"]


def test_reconcile_groups_split_parts():
    wallet = _Wallet({"out": [], "pending": [_tx("p1", [(A1, 10)]), _tx("p2", [(A2, 5)])]})
    found = reconcile_transfers(wallet, DESTS, time.time() - 1, set())
    assert {t["txid"] for t in found} == {"p1", "p2"}
    assert covered_addresses(found, DESTS) == {A1, A2}
    assert covered_addresses([t for t in found if t["txid"] == "p1"], DESTS) == {A1}


def test_load_recorded_hashes(tmp_path):
    d = tmp_path / "transactions"
    d.mkdir()
    (d / "w.jsonl").write_text(
        json.dumps({"tx_hashes": ["a", "b"]}) + "\n" + json.dumps({"tx_hash": "c"}) + "\n"
        + json.dumps({"status": "unknown", "tx_hashes": []}) + "\n" + '{"tx_hashes":["torn')
    assert load_recorded_hashes(tmp_path, "w") == {"a", "b", "c"}
    assert load_recorded_hashes(tmp_path, "missing") == set()


def test_readers_do_not_count_unknown_or_not_sent_entries(tmp_path):
    from agents.simulation_monitor.agent import summarize_transaction_records
    from scripts.analyze_success_criteria import load_created_txs

    tx_dir = tmp_path / "transactions"
    tx_dir.mkdir()
    records = [
        {"status": "unknown", "tx_hashes": [], "sender_id": "m1", "timestamp": 1.0},
        {"status": "reconciled", "tx_hashes": ["h1"], "sender_id": "m1", "timestamp": 2.0},
        {"status": "not_sent", "tx_hashes": [], "sender_id": "m2", "timestamp": 3.0},
        {"tx_hashes": ["h2"], "sender_id": "m1", "timestamp": 4.0},
    ]
    (tx_dir / "m1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    hashes, by_node, total = summarize_transaction_records(records)
    assert hashes == {"h1", "h2"} and by_node == {"m1": 2} and total == 2
    assert load_created_txs(tmp_path) == {"m1": {"h1", "h2"}}
