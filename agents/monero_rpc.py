"""
Monero RPC client wrappers for daemon and wallet communication.
Provides a clean interface for agents to interact with Monero processes.
"""

import json
import time
import logging
from typing import Dict, Any, Optional, List
import requests


class RPCError(Exception):
    """Custom exception for RPC-related errors"""
    pass


class MethodNotAvailableError(RPCError):
    """Exception raised when an RPC method is not available"""
    pass


class WalletError(RPCError):
    """Exception raised for wallet-specific errors"""
    pass


class BaseRPC:
    """Base class for RPC communication"""
    
    def __init__(self, host: str, port: int, timeout: int = 60):
        self.url = f"http://{host}:{port}/json_rpc"
        self.timeout = timeout
        self.session = self._create_session()
        self.logger = logging.getLogger(self.__class__.__name__)
        self.available_methods = {}
        
    def _create_session(self) -> requests.Session:
        """Create a requests session."""
        session = requests.Session()
        return session
        
    def reset_session(self):
        """Reset the HTTP session to recover from stale/broken connections.

        This is needed after daemon restarts (e.g., during upgrades) where
        the persistent HTTP connection becomes stale and all requests timeout.
        """
        try:
            self.session.close()
        except (OSError, requests.RequestException):
            # Tear-down: if the underlying socket was already broken, we don't care.
            pass
        self.session = self._create_session()
        self.logger.info("HTTP session reset - new connection will be established")

    def _make_request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Make an RPC request"""
        payload = {
            "jsonrpc": "2.0",
            "id": "0",
            "method": method
        }
        if params:
            payload["params"] = params
            
        try:
            response = self.session.post(
                self.url,
                json=payload,
                timeout=self.timeout,
                headers={"Content-Type": "application/json"}
            )
            response.raise_for_status()
            
            result = response.json()
            if "error" in result:
                raise RPCError(f"RPC error: {result['error']}")
                
            if "result" not in result:
                raise RPCError(f"Malformed {method} reply (no result, no error): {result!r}")
            return result["result"]
            
        except requests.exceptions.RequestException as e:
            raise RPCError(f"Request failed: {str(e)}") from e

    @staticmethod
    def _require(reply: Dict[str, Any], key: str, method: str):
        """reply[key], or RPCError when a malformed reply lacks it (never a silent 0)."""
        try:
            return reply[key]
        except (KeyError, TypeError):
            raise RPCError(f"{method} reply has no '{key}': {reply!r}") from None

    def is_ready(self) -> bool:
        """Check if the RPC service is ready"""
        try:
            # For wallets, we just need to check if we can make any RPC call
            # We'll use get_version which doesn't require a wallet to be loaded
            self._make_request("get_version")
            return True
        except RPCError as e:
            self.logger.debug(f"RPC service not ready: {e}")
            return False
    
    def detect_available_methods(self, methods_to_check: List[str]) -> Dict[str, bool]:
        """
        Detect which RPC methods are available in this Monero instance.
        
        Args:
            methods_to_check: List of method names to check
            
        Returns:
            Dictionary mapping method names to availability (True/False)
        """
        result = {}
        for method in methods_to_check:
            try:
                # Make a minimal request to check if the method exists
                # We use empty params or minimal required params
                if method == "start_mining":
                    # start_mining is a legacy (non-json_rpc) endpoint; probe
                    # via mining_status instead, which is cheap and has no
                    # side effects, to confirm the legacy transport works.
                    self._make_legacy_request("mining_status")
                elif method == "generateblocks":
                    # generateblocks requires wallet_address and amount_of_blocks
                    self._make_request(method, {"wallet_address": "dummy", "amount_of_blocks": 1})
                else:
                    # For other methods, try with empty params
                    self._make_request(method, {})
                result[method] = True
            except RPCError as e:
                # Check if the error indicates method not found vs other errors
                error_str = str(e).lower()
                if "method not found" in error_str or "unknown method" in error_str or "404" in error_str:
                    result[method] = False
                else:
                    # If we get other errors, the method exists but had parameter issues
                    result[method] = True
            except (AttributeError, TypeError, KeyError):
                # Malformed JSON-RPC response shape (non-dict result, missing keys, etc.)
                # — assume the method is not available.
                result[method] = False
        
        self.available_methods.update(result)
        self.logger.info(f"Detected available methods: {result}")
        return result
            
    def wait_until_ready(self, max_wait: int = 120, check_interval: int = 1):
        """Wait until the RPC service is ready with exponential backoff"""
        start_time = time.time()
        attempt = 0
        while time.time() - start_time < max_wait:
            if self.is_ready():
                self.logger.info(f"RPC service ready at {self.url}")
                return
            # Exponential backoff with jitter
            delay = min(check_interval * (2 ** attempt), 10)  # Cap at 10 seconds
            self.logger.debug(f"RPC service not ready, retrying in {delay:.1f}s (attempt {attempt + 1})")
            time.sleep(delay)
            attempt += 1
        raise RPCError(f"RPC service not ready after {max_wait} seconds")


class MoneroRPC(BaseRPC):
    """Monero daemon RPC client"""
    
    def __init__(self, host: str, port: int, timeout: int = 60):
        super().__init__(host, port, timeout)
        # Initialize with common methods to check
        self.mining_methods = ["start_mining", "stop_mining", "mining_status", "generateblocks"]

    def _make_legacy_request(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """POST to a non-json_rpc daemon endpoint (e.g. /start_mining).

        Legacy endpoints answer with a flat object carrying "status"
        ("OK", "BUSY", "Failed, ...") instead of a json_rpc envelope.
        Raises RPCError on transport failure, a non-JSON reply, or any
        status other than "OK" (a missing status included).
        """
        url = self.url.replace("/json_rpc", f"/{endpoint}")
        try:
            response = self.session.post(
                url,
                json=params or {},
                timeout=self.timeout,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            result = response.json()
        except requests.exceptions.RequestException as e:
            raise RPCError(f"Request to /{endpoint} failed: {e}")
        except ValueError as e:
            raise RPCError(f"Non-JSON reply from /{endpoint}: {e}")
        status = result.get("status") if isinstance(result, dict) else None
        if status != "OK":
            raise RPCError(f"/{endpoint} status: {status}")
        return result

    def get_info(self) -> Dict[str, Any]:
        """Get general daemon information"""
        return self._make_request("get_info")
        
    def get_height(self) -> int:
        """Get current blockchain height"""
        info = self.get_info()
        return self._require(info, "height", "get_info")
        
    def get_connection_count(self) -> int:
        """Get total number of peer connections (incoming + outgoing)."""
        info = self.get_info()
        return (self._require(info, "incoming_connections_count", "get_info")
                + self._require(info, "outgoing_connections_count", "get_info"))

    # Unused in current agents — kept as client API surface (1:1 with monerod/wallet-rpc endpoints).
    def get_peer_list(self) -> Dict[str, Any]:
        """Get list of peers"""
        return self._make_request("get_peer_list")
        
    def start_mining(self, wallet_address: str, threads: int = 1) -> Dict[str, Any]:
        """Start mining. Legacy endpoint, not json_rpc: POST /start_mining."""
        params = {
            "miner_address": wallet_address,
            "threads_count": threads,
            "do_background_mining": False,
            "ignore_battery": True
        }
        try:
            return self._make_legacy_request("start_mining", params)
        except RPCError as e:
            error_str = str(e).lower()
            if "method not found" in error_str or "unknown method" in error_str:
                self.logger.warning("start_mining method not available")
                self.available_methods["start_mining"] = False
                raise MethodNotAvailableError("start_mining method not available")
            raise

    def stop_mining(self) -> Dict[str, Any]:
        """Stop mining. Legacy endpoint, not json_rpc: POST /stop_mining."""
        try:
            return self._make_legacy_request("stop_mining")
        except RPCError as e:
            error_str = str(e).lower()
            if "method not found" in error_str or "unknown method" in error_str:
                self.logger.warning("stop_mining method not available")
                self.available_methods["stop_mining"] = False
                raise MethodNotAvailableError("stop_mining method not available")
            raise

    def mining_status(self) -> Dict[str, Any]:
        """Get mining status. Legacy endpoint, not json_rpc: POST /mining_status."""
        try:
            return self._make_legacy_request("mining_status")
        except RPCError as e:
            error_str = str(e).lower()
            if "method not found" in error_str or "unknown method" in error_str:
                self.logger.warning("mining_status method not available")
                self.available_methods["mining_status"] = False
                raise MethodNotAvailableError("mining_status method not available")
            raise
        
    # Unused in current agents — kept as client API surface (1:1 with monerod/wallet-rpc endpoints).
    def get_block_count(self) -> int:
        """Get block count"""
        result = self._make_request("get_block_count")
        return self._require(result, "count", "get_block_count")
        
    def sync_info(self) -> Dict[str, Any]:
        """Get synchronization info"""
        return self._make_request("sync_info")
        
    def get_alternate_chains(self) -> List[Dict[str, Any]]:
        """Get alternate chains"""
        result = self._make_request("get_alternate_chains")
        return result.get("chains", [])

    def get_block(self, height: Optional[int] = None, block_hash: Optional[str] = None) -> Dict[str, Any]:
        """
        Get block information by height or hash.

        Args:
            height: Block height (optional if hash provided)
            block_hash: Block hash (optional if height provided)

        Returns:
            Dictionary with block info including:
            - block_header: Header information
            - tx_hashes: List of transaction hashes in the block
            - miner_tx_hash: Hash of the miner (coinbase) transaction
        """
        params = {}
        if height is not None:
            params["height"] = height
        if block_hash is not None:
            params["hash"] = block_hash

        if not params:
            raise RPCError("Either height or hash must be provided")

        return self._make_request("get_block", params)

    def get_block_header_by_height(self, height: int) -> Dict[str, Any]:
        """
        Get block header by height.

        Args:
            height: Block height

        Returns:
            Dictionary with block header information
        """
        params = {"height": height}
        result = self._make_request("get_block_header_by_height", params)
        return result.get("block_header", {})

    def get_block_headers_range(self, start_height: int, end_height: int) -> List[Dict]:
        """
        Get block headers for a range of heights (both bounds inclusive).

        Args:
            start_height: First block height in the range (inclusive)
            end_height: Last block height in the range (inclusive)

        Returns:
            List of block header dictionaries
        """
        params = {"start_height": start_height, "end_height": end_height}
        result = self._make_request("get_block_headers_range", params)
        return result.get("headers", [])

    def submit_block(self, block_blob: str) -> Dict[str, Any]:
        """Submit a single mined block (hex blob) to the daemon.

        submit_block's params is a POSITIONAL array of block blobs, unlike the
        object-params of other json_rpc methods; _make_request forwards a list
        verbatim. On success the daemon adds the block and (if it enters the
        main chain) relays it to peers exactly as a P2P block.

        A rejection is NOT a json-rpc error: monerod answers with HTTP 200 and
        the reason in `result.status` (BUSY while unsynchronized — the silent
        failure mode that ate five eclipse-composition iterations; "Block not
        accepted" for verbatim rejections). Treat a missing or non-OK
        status as RPCError so callers see failures instead of black holes.
        """
        result = self._make_request("submit_block", [block_blob])
        status = self._require(result, "status", "submit_block")
        if status != "OK":
            raise RPCError(f"submit_block status: {status}")
        return result

    def pop_blocks(self, nblocks: int) -> Dict[str, Any]:
        """Remove the top `nblocks` blocks from the main chain. Legacy
        endpoint, unrestricted RPC only: POST /pop_blocks. The reply carries
        the new chain height. Any non-OK status raises RPCError (checked in
        _make_legacy_request)."""
        return self._make_legacy_request("pop_blocks", {"nblocks": int(nblocks)})

    def flush_alt_blocks(self) -> Dict[str, Any]:
        """Drop every stored alternative block (monerod-sim only: the
        selfish-relay patch's `sim_alt_blocks` field on flush_cache,
        unrestricted RPC). A daemon without the patch ignores the unknown
        field and still answers OK, so the reply must confirm
        `sim_alt_blocks_dropped` or this raises RPCError."""
        result = self._make_request("flush_cache", {"sim_alt_blocks": True})
        if not (result or {}).get("sim_alt_blocks_dropped"):
            raise RPCError("flush_cache: sim_alt_blocks not confirmed (monerod-sim without the alt-flush patch?)")
        return result

    def sim_get_workshares(self, prev_id: str = "", min_height: int = 0) -> List[Dict[str, Any]]:
        """The Share-or-Perish workshares in this daemon's pool at
        `min_height` or above, and on parent `prev_id` if given (monerod-sim
        only: the sim-pop patch's sim_get_workshares, unrestricted RPC,
        2026-10-19). Entries carry id, height, prev_id, slot, recv_ms, local
        and blob (hex), in slot order. A daemon without --sim-share-or-perish
        answers with an RPC error, and one without the patch with "Method not
        found"."""
        params = {"min_height": int(min_height)}
        if prev_id:
            params["prev_id"] = prev_id
        result = self._make_request("sim_get_workshares", params) or {}
        if result.get("status") != "OK":
            raise RPCError(f"sim_get_workshares status: {result.get('status')}")
        return result.get("workshares", [])        # epee leaves an empty array out

    def sim_submit_workshare(self, blob: str, height: int, relay: bool = False) -> bool:
        """Hand this daemon a workshare (hex blob, as sim_get_workshares lists
        it) as if a peer had gossiped it: the same checks, pooled, and the
        miner's template rebuilt when it is on the tip; never relayed
        (monerod-sim only: the sim-pop patch's sim_submit_workshare,
        unrestricted RPC, 2026-10-19). relay=True: the daemon also relays it
        when it extends its main tip (2026-10-21). True if the share was new
        to the pool."""
        params = {"blob": blob, "height": int(height)}
        if relay:
            params["relay"] = True
        result = self._make_request("sim_submit_workshare", params) or {}
        if result.get("status") != "OK":
            raise RPCError(f"sim_submit_workshare status: {result.get('status')}")
        return bool(result.get("fresh"))

    def get_transaction_pool(self) -> Dict[str, Any]:
        """
        Get information about the transaction pool (mempool).

        Returns:
            Dictionary with transactions in the pool
        """
        # This endpoint uses a different path, not json_rpc
        try:
            url = self.url.replace("/json_rpc", "/get_transaction_pool")
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            result = response.json()
        except requests.exceptions.RequestException as e:
            raise RPCError(f"Failed to get transaction pool: {e}")
        except ValueError as e:
            raise RPCError(f"Non-JSON reply from /get_transaction_pool: {e}")
        status = result.get("status") if isinstance(result, dict) else None
        if status != "OK":
            raise RPCError(f"/get_transaction_pool status: {status}")
        return result
        
    def generate_block(self, wallet_address: str, amount_of_blocks: int = 1) -> Dict[str, Any]:
        """
        Generate a new block on the network. This is a restricted RPC call.
        Requires monerod to be run with --regtest and --confirm-external-bind,
        or with RPC authentication.
        """
        params = {
            "amount_of_blocks": amount_of_blocks,
            "wallet_address": wallet_address,
            "pre_pow_blob": "sim"  # Special value for simulation to prevent hanging
        }
        try:
            return self._make_request("generateblocks", params)
        except RPCError as e:
            error_str = str(e).lower()
            if "method not found" in error_str or "unknown method" in error_str:
                self.logger.warning("generateblocks method not available")
                self.available_methods["generateblocks"] = False
                raise MethodNotAvailableError("generateblocks method not available")
            raise
    
    def ensure_mining(self, wallet_address: str, threads: int = 1) -> Dict[str, Any]:
        """
        Generate one block via generateblocks. start_mining is deliberately
        NOT used here: on a stock daemon it launches an unthrottled hash
        loop that stalls simulated time; native mining calls start_mining
        explicitly instead.

        Args:
            wallet_address: The wallet address to mine to
            threads: Number of mining threads

        Returns:
            Dictionary with mining status

        Raises:
            MethodNotAvailableError: If no mining methods are available
        """
        # Check if we've already detected available methods
        if not self.available_methods:
            self.detect_available_methods(self.mining_methods)

        if self.available_methods.get("generateblocks", True):
            try:
                self.logger.info(f"Attempting to generate blocks using generateblocks method")
                result = self.generate_block(wallet_address, 1)
                height = result.get("height", 0)
                blocks = result.get("blocks", [])
                block_hash = blocks[0] if blocks else "unknown"
                self.logger.info(f"Block generated successfully via generateblocks height={height} hash={block_hash}")
                return {"status": "OK", "method": "generateblocks", "result": result}
            except MethodNotAvailableError:
                self.logger.warning("generateblocks method not available")
            except RPCError as e:
                self.logger.warning(f"generateblocks failed: {e}")
        
        # If we get here, no mining methods are available
        error_msg = "No mining methods available (tried: generateblocks)"
        self.logger.error(error_msg)
        raise MethodNotAvailableError(error_msg)


class WalletRPC(BaseRPC):
    """Monero wallet RPC client"""

    def __init__(self, host: str, port: int, timeout: int = 180):
        super().__init__(host, port, timeout)
        self.current_wallet = None
        
    def create_wallet(self, filename: str, password: str = "", language: str = "English") -> Dict[str, Any]:
        """Create a new wallet"""
        params = {
            "filename": filename,
            "password": password,
            "language": language
        }
        try:
            result = self._make_request("create_wallet", params)
            self.current_wallet = filename
            return result
        except RPCError as e:
            error_str = str(e).lower()
            if "already exists" in error_str:
                self.logger.info(f"Wallet '{filename}' already exists, trying to open it")
                return self.open_wallet(filename, password)
            raise WalletError(f"Failed to create wallet '{filename}': {e}")
        
    def open_wallet(self, filename: str, password: str = "") -> Dict[str, Any]:
        """Open an existing wallet"""
        params = {
            "filename": filename,
            "password": password
        }
        try:
            result = self._make_request("open_wallet", params)
            self.current_wallet = filename
            return result
        except RPCError as e:
            error_str = str(e).lower()
            if "no such file or directory" in error_str or "wallet file not found" in error_str:
                self.logger.info(f"Wallet '{filename}' not found, trying to create it")
                return self.create_wallet(filename, password)
            raise WalletError(f"Failed to open wallet '{filename}': {e}")
        
    def close_wallet(self) -> Dict[str, Any]:
        """Close the current wallet"""
        return self._make_request("close_wallet")
        
    def get_address(self, account_index: int = 0, address_index: int = 0) -> str:
        """Get the primary address of the wallet, with retries for 'No wallet file' error."""
        max_retries = 10
        retry_delay = 5  # seconds
        for i in range(max_retries):
            try:
                params = {
                    "account_index": account_index,
                    "address_index": [address_index]
                }
                response = self._make_request("get_address", params)
                if "addresses" in response and response["addresses"]:
                    return response["addresses"][0]["address"]
                else:
                    self.logger.warning(f"get_address response did not contain an address: {response}")
            except RPCError as e:
                error_str = str(e)
                if "No wallet file" in error_str or "wallet not loaded" in error_str.lower():
                    if i < max_retries - 1:
                        self.logger.warning(f"Wallet file not yet available, retrying in {retry_delay}s... ({i+1}/{max_retries})")
                        time.sleep(retry_delay)
                        
                        # Try to open the wallet if it's not loaded
                        if self.current_wallet:
                            try:
                                self.logger.info(f"Attempting to reopen wallet '{self.current_wallet}'")
                                self.open_wallet(self.current_wallet)
                            except RPCError as open_err:
                                self.logger.warning(f"Failed to reopen wallet: {open_err}")
                        
                        continue
                    else:
                        self.logger.error(f"Wallet file not available after {max_retries} retries. Aborting.")
                        raise WalletError(f"Wallet file not available after {max_retries} retries: {e}")
                else:
                    raise
            except (KeyError, IndexError, TypeError) as e:
                # Malformed get_address response (missing 'addresses' key, empty list, wrong type).
                self.logger.error(f"An unexpected error occurred in get_address: {e}")
                raise

        raise WalletError("Failed to get wallet address after multiple retries.")
    
    def get_balance(self, account_index: int = 0) -> Dict[str, Any]:
        """Get wallet balance"""
        params = {"account_index": account_index}
        return self._make_request("get_balance", params)
        
    def refresh(self, start_height: Optional[int] = None) -> Dict[str, Any]:
        """Refresh wallet from blockchain"""
        params = {}
        if start_height is not None:
            params["start_height"] = start_height
        return self._make_request("refresh", params)
        
    def get_height(self) -> int:
        """Get wallet's blockchain height"""
        result = self._make_request("get_height")
        return self._require(result, "height", "get_height")
        
    def transfer(self, destinations: List[Dict[str, Any]], priority: int = 0,
                 get_tx_key: bool = True, do_not_relay: bool = False) -> Dict[str, Any]:
        """Send a transaction"""
        params = {
            "destinations": destinations,
            "priority": priority,
            "get_tx_key": get_tx_key,
            "do_not_relay": do_not_relay
        }
        return self._make_request("transfer", params)

    def transfer_split(self, destinations: List[Dict[str, Any]], priority: int = 0,
                       get_tx_key: bool = True, do_not_relay: bool = False,
                       new_algorithm: bool = True) -> Dict[str, Any]:
        """
        Send a transaction, automatically splitting if too large.

        Unlike transfer(), this method will split the transaction into multiple
        smaller transactions if necessary to fit within Monero's size limits.

        Args:
            destinations: List of {address, amount} dicts
            priority: Transaction priority (0-3)
            get_tx_key: Whether to return tx keys
            do_not_relay: If True, don't relay to network
            new_algorithm: Use new transaction splitting algorithm

        Returns:
            Dict with tx_hash_list, tx_key_list, fee_list, amount_list
        """
        params = {
            "destinations": destinations,
            "priority": priority,
            "get_tx_key": get_tx_key,
            "do_not_relay": do_not_relay,
            "new_algorithm": new_algorithm
        }
        return self._make_request("transfer_split", params)

    def get_transfers(self, in_: bool = True, out: bool = True, pending: bool = True,
                     failed: bool = True, pool: bool = True) -> Dict[str, Any]:
        """Get list of transfers"""
        params = {
            "in": in_,
            "out": out,
            "pending": pending,
            "failed": failed,
            "pool": pool
        }
        return self._make_request("get_transfers", params)
        
    # Unused in current agents — kept as client API surface (1:1 with monerod/wallet-rpc endpoints).
    def incoming_transfers(self, transfer_type: str = "all") -> Dict[str, Any]:
        """Get incoming transfers"""
        params = {"transfer_type": transfer_type}
        return self._make_request("incoming_transfers", params)
        
    def store(self) -> Dict[str, Any]:
        """Save wallet file"""
        return self._make_request("store")
        
    def stop_wallet(self) -> Dict[str, Any]:
        """Stop wallet RPC server"""
        return self._make_request("stop_wallet")
        
    def rescan_blockchain(self) -> Dict[str, Any]:
        """Rescan blockchain from scratch"""
        return self._make_request("rescan_blockchain")
        
    def set_daemon(self, address: str, trusted: bool = True) -> Dict[str, Any]:
        """Set daemon connection"""
        params = {
            "address": address,
            "trusted": trusted
        }
        return self._make_request("set_daemon", params)