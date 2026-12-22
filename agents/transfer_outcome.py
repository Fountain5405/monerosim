"""Outcome handling for a wallet transfer whose client call timed out.

When a ``transfer`` / ``transfer_split`` call dies on the client side (read
timeout, connection dropped after the request went out) the wallet-rpc may
still have built and relayed the transaction. The outcome is *unknown*: the
caller must not re-send the same destinations. Wallet-rpc serves one request
at a time, so a ``get_transfers`` issued afterwards is answered only after the
transfer finished, and its reply shows whether the transaction exists.

This module is independent of any agent. Typical use::

    try:
        wallet.transfer_split(destinations=dests)
    except Exception as exc:
        if not is_transport_timeout(exc):
            raise
        started = <time the call began>
        record_unknown(agent, sender_id, recipients, dests, started)
        found = reconcile_transfers(wallet, dests, started,
                                    load_recorded_hashes(agent.shared_dir, agent.agent_id))
        if found is None:      # get_transfers failed too: still unknown, retry later
            ...
        elif found:            # the transfer exists
            record_reconciled(agent, sender_id, recipients, [t["txid"] for t in found])
        else:                  # it never happened: safe to try again later
            record_not_sent(agent, sender_id, recipients)

Ledger entries written here go to the ``transactions`` stream through
``agent.append_shared_record``. Normal sends carry no ``status`` field; these
entries do. ``unknown`` and ``not_sent`` entries have an empty ``tx_hashes``
list and are not transactions (readers skip them: see ``NON_TX_STATUSES``);
``reconciled`` entries have the normal shape plus ``status`` and count as
transactions.
"""

import json
import time
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set

import requests

from .shared_records import records_dir

STATUS_UNKNOWN = "unknown"
STATUS_RECONCILED = "reconciled"
STATUS_NOT_SENT = "not_sent"
# Ledger statuses whose entries are not transactions.
NON_TX_STATUSES = (STATUS_UNKNOWN, STATUS_NOT_SENT)

# Text of a connection that died after the request was written (no response).
_DROPPED_AFTER_SEND = ("connection aborted", "connection reset", "remotedisconnected",
                       "remote end closed", "incompleteread")


class WalletNotLoaded(Exception):
    """``reconcile_transfers`` could not ask: the wallet-rpc has no wallet open
    (-13 / "No wallet file", e.g. after a restart). The caller re-opens the
    wallet and asks again; this is not an unanswered try."""


def _chain(exc: Optional[BaseException]):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def is_transport_timeout(exc: BaseException) -> bool:
    """True if ``exc`` is a client-side timeout or a connection that dropped
    after the request was sent, i.e. the wallet may have acted on it.

    False for wallet errors returned as RPC error objects ("not enough
    money", ...) and for failures that happened before anything was sent
    (connection refused, connect timeout).
    """
    for e in _chain(exc):
        if isinstance(e, requests.exceptions.ConnectTimeout):
            return False
        if isinstance(e, (requests.exceptions.ReadTimeout,
                          requests.exceptions.ChunkedEncodingError)):
            return True
        if isinstance(e, requests.exceptions.ConnectionError):
            return any(s in str(e).lower() for s in _DROPPED_AFTER_SEND)
        if isinstance(e, requests.exceptions.RequestException):
            return False
    # No requests exception in the chain (e.g. a bare RPCError): fall back to
    # the text monero_rpc produces for transport failures.
    msg = str(exc).lower()
    if not msg.startswith("request failed"):
        return False
    if "connect timeout" in msg or "failed to establish" in msg:
        return False
    return "read timed out" in msg or any(s in msg for s in _DROPPED_AFTER_SEND)


def load_recorded_hashes(shared_dir, writer_id: str) -> Set[str]:
    """Every tx hash already in ``writer_id``'s own ledger file."""
    path = records_dir(shared_dir, "transactions") / f"{writer_id}.jsonl"
    hashes: Set[str] = set()
    if not path.is_file():
        return hashes
    for line in path.read_text(encoding="utf-8").split("\n")[:-1]:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        hashes.update(h for h in (rec.get("tx_hashes") or []) if isinstance(h, str))
        if isinstance(rec.get("tx_hash"), str):
            hashes.add(rec["tx_hash"])
    return hashes


def _totals(destinations: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = defaultdict(int)
    for d in destinations:
        out[d["address"]] += int(d["amount"])
    return out


def reconcile_transfers(wallet, destinations: List[Dict[str, Any]], since: float,
                        recorded_hashes: Set[str], slack: float = 120.0
                        ) -> Optional[List[Dict[str, Any]]]:
    """Find the wallet's outgoing transfers that realise an attempted send.

    ``destinations`` are the attempted ``{address, amount(atomic)}`` entries;
    ``since`` is when the attempt started; ``recorded_hashes`` are hashes this
    writer already recorded (never matched again, so an older identical
    transfer cannot be mistaken for this attempt).

    Raises ``WalletNotLoaded`` when the wallet-rpc has no wallet open. Returns
    None when the wallet could not answer for any other reason (outcome still
    unknown), else the matching transfers, ``[]`` meaning nothing was sent. A transfer
    matches when it is an unrecorded outgoing or pending transfer, no older
    than ``since - slack`` (confirmed entries carry the block timestamp), whose
    destinations all lie among the attempted addresses. A wallet that was
    restarted before it stored the transfer rebuilds the entry from the chain,
    without destinations: if nothing else matches, such an entry for exactly the
    attempted total is taken as the attempt. A split transfer shows
    up as several such transfers; they match together, and
    ``covered_addresses`` says which attempted addresses they pay in full.
    """
    try:
        res = wallet.get_transfers(in_=False, out=True, pending=True, failed=False, pool=False)
    except Exception as e:
        if "-13" in str(e) or "No wallet file" in str(e):
            raise WalletNotLoaded(str(e)) from e
        return None
    wanted = _totals(destinations)
    found, seen, no_destinations = [], set(), []
    for t in list(res.get("out", [])) + list(res.get("pending", [])):
        txid = t.get("txid")
        if not txid or txid in recorded_hashes or txid in seen:
            continue
        if t.get("timestamp", 0) < since - slack:
            continue
        dests = t.get("destinations") or []
        if not dests:
            no_destinations.append(t)
        elif all(d.get("address") in wanted for d in dests):
            seen.add(txid)
            found.append(t)
    if not found:
        total = sum(wanted.values())
        for t in no_destinations:
            if t.get("amount") == total:   # what the recipients got, fee and change excluded
                return [{**t, "destinations": destinations}]
    return found


def covered_addresses(transfers: List[Dict[str, Any]], destinations: List[Dict[str, Any]]) -> Set[str]:
    """Attempted addresses that ``transfers`` pay at least the attempted total."""
    paid = _totals(d for t in transfers for d in (t.get("destinations") or []))
    return {a for a, amt in _totals(destinations).items() if paid.get(a, 0) >= amt}


def _record(agent, status: str, sender_id: str, recipients: List[Dict[str, Any]],
            tx_hashes: Iterable[str] = (), **extra) -> Dict[str, Any]:
    entry = {
        "status": status,
        "tx_hashes": list(tx_hashes),
        "sender_id": sender_id,
        "recipients": recipients,
        "total_amount": sum(r.get("amount", 0.0) for r in recipients),
        "timestamp": time.time(),
    }
    entry.update(extra)
    return agent.append_shared_record("transactions", entry)


def record_unknown(agent, sender_id, recipients, destinations, started):
    """Write an ``unknown`` entry: the send timed out and may have happened."""
    return _record(agent, STATUS_UNKNOWN, sender_id, recipients,
                   destinations=destinations, attempt_started=started)


def record_reconciled(agent, sender_id, recipients, tx_hashes):
    """Write a ``reconciled`` entry: the timed-out send was found on the wallet."""
    return _record(agent, STATUS_RECONCILED, sender_id, recipients, tx_hashes)


def record_not_sent(agent, sender_id, recipients):
    """Write a ``not_sent`` entry: the wallet shows the timed-out send never happened."""
    return _record(agent, STATUS_NOT_SENT, sender_id, recipients)
