"""Smoke tests for agents.monero_rpc.

Tests the JSON-RPC payload shape, error mapping, and is_ready() boundary.
We mock the underlying ``requests.Session.post`` so no network is touched.
"""
import requests
import pytest

from agents.monero_rpc import BaseRPC, MoneroRPC, RPCError, WalletRPC


def _fake_post_response(json_payload, status_code=200):
    """Build a Mock that quacks like requests.Response."""
    class _Resp:
        def __init__(self, payload, code):
            self._payload = payload
            self.status_code = code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")

        def json(self):
            return self._payload

    return _Resp(json_payload, status_code)


def test_make_request_builds_jsonrpc_payload(mocker):
    """_make_request POSTs a properly-shaped JSON-RPC 2.0 payload."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"result": {"height": 42}})

    rpc._make_request("get_info", {"foo": "bar"})

    assert post.call_count == 1
    _, kwargs = post.call_args
    payload = kwargs["json"]
    assert payload["jsonrpc"] == "2.0"
    assert payload["id"] == "0"
    assert payload["method"] == "get_info"
    assert payload["params"] == {"foo": "bar"}


def test_make_request_omits_params_when_none(mocker):
    """When params is None, no 'params' key is included in the payload."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"result": {}})

    rpc._make_request("get_version")

    _, kwargs = post.call_args
    payload = kwargs["json"]
    assert "params" not in payload


def test_make_request_raises_on_error_key(mocker):
    """A JSON response containing an "error" key turns into RPCError."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response(
        {"error": {"code": -1, "message": "method not found"}}
    )

    with pytest.raises(RPCError, match="method not found"):
        rpc._make_request("bogus_method")


def test_make_request_wraps_request_exception(mocker):
    """Network-layer exceptions propagate as RPCError, not raw requests.*."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.side_effect = requests.exceptions.ConnectionError("boom")

    with pytest.raises(RPCError, match="boom"):
        rpc._make_request("get_info")


def test_is_ready_true_on_successful_response(mocker):
    """is_ready returns True when get_version succeeds."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"result": {"version": 65555}})

    assert rpc.is_ready() is True


def test_is_ready_false_on_request_exception(mocker):
    """is_ready swallows a transport failure and returns False."""
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.side_effect = requests.exceptions.ConnectionError("connection refused")

    assert rpc.is_ready() is False


def test_start_mining_posts_to_legacy_endpoint(mocker):
    """start_mining POSTs to /start_mining (not /json_rpc) with miner_address
    and threads_count, and returns the flat reply as-is."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"status": "OK"})

    result = rpc.start_mining("4Axxxaddress", threads=2)

    assert post.call_count == 1
    args, kwargs = post.call_args
    url = args[0] if args else kwargs.get("url")
    assert url.endswith("/start_mining")
    assert not url.endswith("/json_rpc/start_mining")
    payload = kwargs["json"]
    assert payload["miner_address"] == "4Axxxaddress"
    assert payload["threads_count"] == 2
    assert result == {"status": "OK"}


def test_mining_status_posts_empty_body_to_legacy_endpoint(mocker):
    """mining_status POSTs to /mining_status with an empty JSON body."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"status": "OK", "active": True, "speed": 10})

    result = rpc.mining_status()

    assert post.call_count == 1
    args, kwargs = post.call_args
    url = args[0] if args else kwargs.get("url")
    assert url.endswith("/mining_status")
    assert kwargs["json"] == {}
    assert result == {"status": "OK", "active": True, "speed": 10}


def test_ensure_mining_never_calls_start_mining(mocker):
    """ensure_mining (generateblocks mode) must never hit start_mining: on a
    stock daemon that launches an unthrottled RandomX loop that stalls
    simulated time under Shadow. It should post exactly one generateblocks
    json_rpc request and nothing to /start_mining."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    # Skip detection so this test isolates ensure_mining's own call, not
    # detect_available_methods' probing.
    rpc.available_methods = {"generateblocks": True}
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response(
        {"result": {"status": "OK", "height": 11, "blocks": ["deadbeef"]}}
    )

    result = rpc.ensure_mining("4Axxxaddress")

    assert result["method"] == "generateblocks"
    assert post.call_count == 1
    args, kwargs = post.call_args
    url = args[0] if args else kwargs.get("url")
    assert url.endswith("/json_rpc")
    payload = kwargs["json"]
    assert payload["method"] == "generateblocks"
    posted_urls = [c.args[0] if c.args else c.kwargs.get("url") for c in post.call_args_list]
    assert not any(u.endswith("/start_mining") for u in posted_urls)


def test_legacy_request_transport_failure_becomes_rpc_error(mocker):
    """A RequestException from the session on a legacy endpoint becomes RPCError."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.side_effect = requests.exceptions.ConnectionError("connection refused")

    with pytest.raises(RPCError, match="connection refused"):
        rpc.mining_status()


def test_pop_blocks_posts_nblocks_to_legacy_endpoint(mocker):
    """pop_blocks POSTs {"nblocks": n} to /pop_blocks (unrestricted RPC only)
    and returns the flat reply with the new height."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"status": "OK", "height": 10})

    result = rpc.pop_blocks(2)

    args, kwargs = post.call_args
    url = args[0] if args else kwargs.get("url")
    assert url.endswith("/pop_blocks")
    assert kwargs["json"] == {"nblocks": 2}
    assert result == {"status": "OK", "height": 10}


def test_pop_blocks_raises_on_non_ok_status(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"status": "Failed"})
    with pytest.raises(RPCError):
        rpc.pop_blocks(1)


def test_flush_alt_blocks_sends_sim_field_and_requires_confirmation(mocker):
    """flush_cache with sim_alt_blocks=true; the patched daemon answers
    sim_alt_blocks_dropped=true. A daemon without the patch ignores the unknown
    field and still says OK, which must not pass silently."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    mk = mocker.patch.object(rpc, "_make_request",
                             return_value={"status": "OK", "sim_alt_blocks_dropped": True})
    assert rpc.flush_alt_blocks()["sim_alt_blocks_dropped"] is True
    mk.assert_called_once_with("flush_cache", {"sim_alt_blocks": True})
    mk.return_value = {"status": "OK"}
    with pytest.raises(RPCError):
        rpc.flush_alt_blocks()


def test_get_block_headers_range_returns_headers_list(mocker):
    """get_block_headers_range calls json_rpc with both bounds inclusive and
    returns result['headers']."""
    rpc = MoneroRPC("127.0.0.1", 18081)
    mk = mocker.patch.object(rpc, "_make_request",
                             return_value={"headers": [{"height": 3}, {"height": 4}]})

    result = rpc.get_block_headers_range(3, 4)

    mk.assert_called_once_with("get_block_headers_range",
                                {"start_height": 3, "end_height": 4})
    assert result == [{"height": 3}, {"height": 4}]


def test_get_block_headers_range_defaults_to_empty_list(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mocker.patch.object(rpc, "_make_request", return_value={})

    assert rpc.get_block_headers_range(0, 0) == []


def test_sim_submit_workshare_relay_param(mocker):
    rpc = MoneroRPC("127.0.0.1", 1)
    mk = mocker.patch.object(rpc, "_make_request", return_value={"status": "OK", "fresh": True})
    assert rpc.sim_submit_workshare("ab", 5, relay=True) is True
    mk.assert_called_with("sim_submit_workshare", {"blob": "ab", "height": 5, "relay": True})
    rpc.sim_submit_workshare("ab", 5)
    mk.assert_called_with("sim_submit_workshare", {"blob": "ab", "height": 5})


# --- AGT-13: a malformed reply must raise, never read as zeros / OK ---------

def test_make_request_raises_when_reply_has_no_result_and_no_error(mocker):
    rpc = BaseRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response({"id": "0", "jsonrpc": "2.0"})
    with pytest.raises(RPCError, match="Malformed"):
        rpc._make_request("get_info")


def test_get_height_raises_when_height_missing(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mocker.patch.object(rpc, "_make_request", return_value={"status": "OK"})
    with pytest.raises(RPCError, match="height"):
        rpc.get_height()


def test_get_connection_count_raises_when_counts_missing(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mk = mocker.patch.object(rpc, "_make_request", return_value={"incoming_connections_count": 3})
    with pytest.raises(RPCError, match="outgoing_connections_count"):
        rpc.get_connection_count()
    mk.return_value = {"incoming_connections_count": 3, "outgoing_connections_count": 4}
    assert rpc.get_connection_count() == 7


def test_get_block_count_raises_when_count_missing(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mocker.patch.object(rpc, "_make_request", return_value={})
    with pytest.raises(RPCError, match="count"):
        rpc.get_block_count()


def test_wallet_get_height_raises_when_height_missing(mocker):
    rpc = WalletRPC("127.0.0.1", 18082)
    mocker.patch.object(rpc, "_make_request", return_value={})
    with pytest.raises(RPCError, match="height"):
        rpc.get_height()


@pytest.mark.parametrize("reply", [{}, {"status": ""}, {"status": "BUSY"}])
def test_submit_block_raises_on_missing_or_non_ok_status(mocker, reply):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mocker.patch.object(rpc, "_make_request", return_value=reply)
    with pytest.raises(RPCError, match="submit_block"):
        rpc.submit_block("ab")


def test_submit_block_ok_status_passes(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    mocker.patch.object(rpc, "_make_request", return_value={"status": "OK"})
    assert rpc.submit_block("ab") == {"status": "OK"}


def test_get_transaction_pool_raises_without_ok_status(mocker):
    rpc = MoneroRPC("127.0.0.1", 18081)
    get = mocker.patch.object(rpc.session, "get")
    get.return_value = _fake_post_response({"transactions": []})
    with pytest.raises(RPCError, match="get_transaction_pool"):
        rpc.get_transaction_pool()
    get.return_value = _fake_post_response({"status": "OK", "transactions": []})
    assert rpc.get_transaction_pool()["transactions"] == []


@pytest.mark.parametrize("call", [
    lambda r: r.start_mining("4Axxx"),
    lambda r: r.stop_mining(),
    lambda r: r.mining_status(),
])
@pytest.mark.parametrize("reply", [{}, {"status": "BUSY"}])
def test_legacy_endpoints_raise_without_ok_status(mocker, call, reply):
    rpc = MoneroRPC("127.0.0.1", 18081)
    post = mocker.patch.object(rpc.session, "post")
    post.return_value = _fake_post_response(reply)
    with pytest.raises(RPCError, match="status"):
        call(rpc)
