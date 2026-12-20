#!/usr/bin/env python3
"""
Regular User Agent for Monerosim

This agent simulates regular users in the Monero network who perform transactions.
It sets up a wallet, registers itself in shared state, and periodically sends
transactions to other agents (and serves the passive miner role when is_miner is set).
"""

import logging
import os
import time
import random
from typing import Optional, List, Dict, Any

from .base_agent import BaseAgent, SHADOW_EPOCH, retry_with_backoff
from .constants import DEFAULT_SIMULATION_SEED
from .shared_utils import make_deterministic_seed, xmr_to_atomic
from .transfer_outcome import (
    is_transport_timeout, load_recorded_hashes, reconcile_transfers,
    record_not_sent, record_reconciled, record_unknown, WalletNotLoaded,
)

# Retry delays for a failed wallet setup or wallet re-open: 30 s, doubling to 300 s.
RETRY_DELAY_INITIAL = 30.0
RETRY_DELAY_MAX = 300.0
# A timed-out transfer is reconciled this many times before giving up.
RECONCILE_MAX_TRIES = 10


class RegularUserAgent(BaseAgent):
    """Agent that simulates regular user behavior in the Monero network"""
    
    def __init__(self, agent_id: str, tx_frequency: Optional[int] = None, hash_rate: Optional[int] = None, **kwargs):
        """
        Initialize the RegularUserAgent.
        
        Args:
            agent_id: Unique identifier for this agent
            tx_frequency: Transaction frequency in seconds
            hash_rate: Hash rate for mining (if applicable)
            **kwargs: Additional arguments passed to BaseAgent
        """
        # Call parent constructor
        super().__init__(agent_id=agent_id, tx_frequency=tx_frequency, hash_rate=hash_rate, **kwargs)

        # Deterministic seeding for reproducibility
        self.global_seed = int(os.getenv('SIMULATION_SEED', str(DEFAULT_SIMULATION_SEED)))
        self.agent_seed = make_deterministic_seed(agent_id)
        random.seed(self.agent_seed)

        # Wallet refresh and error recovery state
        self._last_refresh_time = 0
        self._refresh_interval = 300  # Refresh wallet every 5 minutes
        self._consecutive_errors = 0

        # Setup state: the agent runs no wallet or transaction code until
        # setup has succeeded; a failed setup is retried with a backoff.
        self._setup_ok = False
        self._setup_error = ""
        self._setup_delay = RETRY_DELAY_INITIAL
        self._next_setup_at = 0.0
        # Delay before the next wallet re-open attempt after a mid-run loss.
        self._recover_delay = RETRY_DELAY_INITIAL
        # Open timed-out transfer: {destinations, recipients, started, tries}.
        self._pending_attempt: Optional[Dict[str, Any]] = None

    def _setup_agent(self):
        """Agent-specific setup logic"""
        if self.is_miner:
            self.logger.info("RegularUserAgent initialized as MINER")
        else:
            self.logger.info("RegularUserAgent initialized as REGULAR USER")
        self._try_setup()

    def _try_setup(self) -> bool:
        """Run the role's setup once and record the outcome (health stream,
        retry timing). Returns True when the agent is ready to run iterations."""
        self._setup_ok = self._setup_miner() if self.is_miner else self._setup_regular_user()
        if self._setup_ok:
            self._setup_delay = RETRY_DELAY_INITIAL
            self.record_health("recovered", "setup succeeded")
        else:
            self.logger.error(
                f"Setup failed ({self._setup_error}); not ready, retrying in {self._setup_delay:.0f}s"
            )
            self.record_health("setup_failed", self._setup_error)
            self._next_setup_at = time.time() + self._setup_delay
            self._setup_delay = min(self._setup_delay * 2, RETRY_DELAY_MAX)
        return self._setup_ok

    def _setup_wallet(self, wallet_type: str) -> bool:
        """Common wallet setup logic for both miners and regular users.

        Returns True when setup completed (or there is no wallet to set up),
        False when it failed; the reason is left in ``self._setup_error``.
        """
        self.logger.info(f"Setting up {wallet_type} functionality")
        if not self.wallet_rpc:
            self.logger.warning(f"No wallet RPC connection available for {wallet_type}")
            return True

        try:
            wallet_name = f"{self.agent_id}_wallet"
            self.wallet_address = self._ensure_wallet_exists(wallet_name)

            if self.wallet_address:
                self.logger.info(f"{wallet_type.title()} wallet address: {self.wallet_address}")
                if wallet_type == "miner":
                    self._register_miner_info()
                else:  # regular user
                    # Parameters first: user_info carries the amounts.
                    self._setup_transaction_parameters()
                    self._register_user_info()
                return True
            self._setup_error = f"no wallet address for {wallet_type} {self.agent_id}"
            self.logger.error(f"Failed to obtain wallet address for {wallet_type} {self.agent_id}")
        except Exception as e:
            self._setup_error = f"{wallet_type} setup: {e}"
            self.logger.error(f"Failed to setup {wallet_type}: {e}")
        return False

    def _ensure_wallet_exists(self, wallet_name: str) -> Optional[str]:
        """Ensure a wallet exists and return its address"""
        try:
            self.logger.info(f"Attempting to open wallet '{wallet_name}' for {self.agent_id}")
            self.wallet_rpc.wait_until_ready(max_wait=180)
            self.wallet_rpc.open_wallet(wallet_name, password="")
            self.owns_wallet = True
            address = self.wallet_rpc.get_address()
            self.logger.info(f"Successfully opened existing wallet '{wallet_name}'")
            return address
        except Exception as open_err:
            create_failed = False
            if "Wallet not found" in str(open_err) or "Failed to open wallet" in str(open_err):
                try:
                    self.logger.info(f"Wallet doesn't exist, creating '{wallet_name}'")
                    self.wallet_rpc.create_wallet(wallet_name, password="")
                    self.owns_wallet = True
                    address = self.wallet_rpc.get_address()
                    self.logger.info(f"Successfully created new wallet '{wallet_name}'")
                    return address
                except Exception as create_err:
                    create_failed = True
                    self.logger.error(f"Failed to create wallet: {create_err}")
            else:
                self.logger.warning(f"Error opening wallet: {open_err}")

            # Last attempt - get address from current wallet
            try:
                self.logger.warning("Attempting to get address from current wallet")
                self.wallet_rpc.wait_until_ready(max_wait=180)
                address = self.wallet_rpc.get_address()
                if create_failed:
                    self.owns_wallet = True   # open and create both raised, yet the wallet is open: ours
                return address
            except Exception as addr_err:
                self.logger.error(f"Failed to get address: {addr_err}")
                return None

    def _setup_miner(self) -> bool:
        """Setup logic for miner agents"""
        return self._setup_wallet("miner")

    def _setup_regular_user(self) -> bool:
        """Setup logic for regular user agents"""
        return self._setup_wallet("regular user")
    
    def _register_miner_info(self):
        """Register miner information for the block controller with atomic file operations"""
        if not self.wallet_address:
            self.logger.warning(f"No wallet address available for miner {self.agent_id}, skipping registration")
            return

        miner_info = {
            "agent_id": self.agent_id,
            "wallet_address": self.wallet_address,
            "hash_rate": self.hash_rate,
            "timestamp": time.time(),
            "agent_type": "miner"
        }

        try:
            retry_with_backoff(
                lambda: self.write_shared_state(f"{self.agent_id}_miner_info.json", miner_info),
                max_retries=3, logger=self.logger,
            )
            self.logger.info(f"Successfully registered miner info for {self.agent_id}")
        except Exception as e:
            self.logger.warning(f"Failed to register miner info after retries: {e}")
    
    def _register_user_info(self):
        """Register user information for the agent discovery system with atomic file operations"""
        if not self.wallet_address:
            self.logger.warning(f"No wallet address available for user {self.agent_id}, skipping registration")
            return

        user_info = {
            "agent_id": self.agent_id,
            "wallet_address": self.wallet_address,
            "timestamp": time.time(),
            "agent_type": "regular_user",
            "tx_frequency": getattr(self, 'tx_frequency', None),
            "min_tx_amount": getattr(self, 'min_tx_amount', None),
            "max_tx_amount": getattr(self, 'max_tx_amount', None)
        }

        try:
            retry_with_backoff(
                lambda: self.write_shared_state(f"{self.agent_id}_user_info.json", user_info),
                max_retries=3, logger=self.logger,
            )
            self.logger.info(f"Successfully registered user info for {self.agent_id}")
        except Exception as e:
            self.logger.warning(f"Failed to register user info after retries: {e}")
    
    def _setup_transaction_parameters(self):
        """Setup transaction parameters for regular users"""
        # Get transaction parameters from attributes
        self.min_tx_amount = float(self.attributes.get('min_transaction_amount', '0.1'))
        self.max_tx_amount = float(self.attributes.get('max_transaction_amount', '1.0'))
        self.tx_interval = int(self.attributes.get('transaction_interval', '60'))
        self.tx_send_probability = float(self.attributes.get('tx_send_probability', '0.75'))

        # Activity start time: config value is in simulation seconds (e.g. 108000 for 30h).
        # Shadow's time.time() returns Unix timestamps starting from 2000-01-01 00:00:00 UTC
        # (SHADOW_EPOCH), so we must convert simulation seconds to a Unix timestamp.
        activity_start_sim_s = int(self.attributes.get('activity_start_time', '0'))

        if activity_start_sim_s > 0:
            self.activity_start_time = SHADOW_EPOCH + activity_start_sim_s
            current_time = time.time()
            if current_time < self.activity_start_time:
                self.waiting_for_activity_start = True
                wait_remaining = self.activity_start_time - current_time
                self.logger.info(f"Transaction parameters: min={self.min_tx_amount}, max={self.max_tx_amount}, interval={self.tx_interval}, activity_starts_at={activity_start_sim_s}s (waiting {wait_remaining:.0f}s)")
            else:
                # Already past activity start time - start immediately
                self.waiting_for_activity_start = False
                self.logger.info(f"Transaction parameters: min={self.min_tx_amount}, max={self.max_tx_amount}, interval={self.tx_interval} (activity start time already passed)")
        else:
            self.activity_start_time = 0
            self.waiting_for_activity_start = False
            self.logger.info(f"Transaction parameters: min={self.min_tx_amount}, max={self.max_tx_amount}, interval={self.tx_interval}")
        
    def run_iteration(self) -> Optional[float]:
        """
        Single iteration of agent behavior.
        
        Returns:
            float: The recommended time to sleep (in seconds) before the next iteration.
        """
        if not self._setup_ok:
            wait = self._next_setup_at - time.time()
            if wait > 0:
                return wait
            if not self._try_setup():
                return self._next_setup_at - time.time()
        if self.is_miner:
            self.logger.debug("Miner iteration")
            return self._run_miner_iteration()
        else:
            self.logger.debug("Regular user iteration")
            return self._run_user_iteration()
    
    def _run_miner_iteration(self) -> Optional[float]:
        """
        Single iteration for miner behavior.
        
        Returns:
            float: The recommended time to sleep (in seconds) before the next iteration.
        """
        # Block production is driven by the dedicated autonomous_miner agent
        # (generateblocks RPC); a miner in this agent only monitors its wallet
        # balance and keeps its miner registration fresh.
        self.logger.debug("Miner running iteration - checking status")
        
        # Check if wallet is still available
        if not self.wallet_rpc:
            self.logger.warning("Wallet RPC not available for miner")
            return 30.0
            
        try:
            # Get wallet balance to monitor mining rewards
            balance_info = self.wallet_rpc.get_balance()
            self.logger.debug(f"Miner balance: {balance_info}")
            
            # Update miner info periodically
            self._register_miner_info()
            
            # Miners check status less frequently
            return 60.0
            
        except Exception as e:
            self.logger.error(f"Error in miner iteration: {e}")
            return 30.0
    
    def _run_user_iteration(self) -> Optional[float]:
        """
        Single iteration for regular user behavior.

        Returns:
            float: The recommended time to sleep (in seconds) before the next iteration.
        """
        # Check if we're still waiting for activity start (bootstrap period)
        bootstrap_wait = self._maybe_wait_for_activity_start()
        if bootstrap_wait is not None:
            return bootstrap_wait

        # Ensure wallet is synced before attempting any transactions
        sync_wait = self._ensure_wallet_synced()
        if sync_wait is not None:
            return sync_wait

        # Regular users perform transactions
        self.logger.debug("Regular user running iteration - checking for transaction opportunities")

        # Check if wallet is available
        if not self.wallet_rpc:
            self.logger.warning("Wallet RPC not available for regular user")
            return 30.0

        current_time = time.time()

        # An open timed-out transfer must be resolved before anything new is
        # sent; the iteration that resolves it (or gives up) sends nothing.
        if self._pending_attempt:
            return self._reconcile_pending() or 30.0

        # Periodic wallet refresh to stay synced with daemon (important during/after upgrades)
        self._periodic_wallet_refresh(current_time)

        try:
            delay = self._maybe_send_transaction()
            if delay is not None:      # a timed-out transfer's wallet is lost: back off
                return delay
            return self._on_iteration_success()
        except Exception as e:
            return self._on_iteration_error(e, current_time)

    def _maybe_wait_for_activity_start(self) -> Optional[float]:
        """
        If still in bootstrap delay, return the sleep duration.
        Returns None when the iteration should proceed.
        """
        if getattr(self, 'waiting_for_activity_start', False):
            current_time = time.time()
            if current_time < self.activity_start_time:
                remaining = self.activity_start_time - current_time
                self.logger.debug(f"Waiting {remaining:.0f}s before starting transactions")
                # Check every 5 minutes or when ready, whichever is sooner
                return min(300.0, remaining)
            else:
                self.logger.info("Activity start time reached, syncing wallet before transacting")
                self.waiting_for_activity_start = False
                self._wallet_synced = False
        return None

    def _ensure_wallet_synced(self) -> Optional[float]:
        """
        Ensure the wallet is synced with the blockchain after bootstrap.
        Returns a retry-sleep duration if not yet synced, or None to proceed.
        """
        if not getattr(self, '_wallet_synced', True):
            try:
                self.logger.info("Waiting for wallet to sync with blockchain...")
                self.wallet_rpc.refresh()
                wallet_height = self.wallet_rpc.get_height()
                self.logger.info(f"Wallet synced to height {wallet_height}")
                self._wallet_synced = True
                self._last_refresh_time = time.time()
            except Exception as e:
                self.logger.warning(f"Wallet not yet synced ({e}), retrying in 30s")
                return 30.0
        return None

    def _periodic_wallet_refresh(self, current_time: float):
        """Refresh the wallet if the refresh interval has elapsed."""
        if current_time - self._last_refresh_time >= self._refresh_interval:
            try:
                self.logger.debug("Performing periodic wallet refresh")
                self.wallet_rpc.refresh()
                self._last_refresh_time = current_time
                self.logger.debug("Wallet refresh completed")
            except Exception as e:
                self.logger.warning(f"Periodic wallet refresh failed: {e}")

    def _maybe_send_transaction(self) -> Optional[float]:
        """Inspect the wallet balance and probabilistically send a transaction.
        Returns a back-off delay only when a lost wallet could not be re-opened."""
        # Get wallet balance
        balance_info = self.wallet_rpc.get_balance()
        unlocked_balance = balance_info.get('unlocked_balance', 0)

        # Only send transactions if we have sufficient balance
        if unlocked_balance > 0:
            self.logger.debug(f"User has unlocked balance: {unlocked_balance}")

            # Randomly decide whether to send a transaction
            if self._should_send_transaction():
                return self._send_random_transaction()
        return None

    def _on_iteration_success(self) -> float:
        """Reset consecutive-error state and return the configured sleep interval."""
        # Success - reset consecutive error counter
        if self._consecutive_errors > 0:
            self.logger.info(f"Recovered after {self._consecutive_errors} consecutive errors")
        self._consecutive_errors = 0
        self._recover_delay = RETRY_DELAY_INITIAL
        self.record_health("recovered", "wallet answering again")

        # Use configured transaction interval
        return getattr(self, 'tx_interval', 60.0)

    def _on_iteration_error(self, e: Exception, current_time: float) -> float:
        """Handle an exception from the transaction step, recovering the wallet if needed."""
        self._consecutive_errors += 1
        self.logger.error(f"Error in user iteration (consecutive: {self._consecutive_errors}): {e}")

        # Detect "no wallet loaded" — happens after Shadow restarts the
        # wallet-rpc process at a binary-upgrade phase boundary (see
        # docs/UPGRADE_WALLET_SIGKILL.md). The new wallet-rpc binary is
        # listening on the RPC port but has no wallet open, so every call
        # returns -13 / "No wallet file" until we explicitly re-open.
        err_str = str(e)
        wallet_not_loaded = ("-13" in err_str) or ("No wallet file" in err_str)

        # Recovery: reset HTTP session, re-open wallet, reconnect daemon, refresh.
        if wallet_not_loaded or self._consecutive_errors >= 2:
            self.logger.warning(
                f"Persistent errors ({self._consecutive_errors}), "
                "resetting wallet connection"
                + (" (wallet not loaded — likely phase upgrade)" if wallet_not_loaded else "")
            )
            if self._recover_wallet_connection():
                self._last_refresh_time = current_time
                self._recover_delay = RETRY_DELAY_INITIAL
                self.record_health("recovered", "wallet re-opened")
                return 30.0
            self.record_health("wallet_lost", err_str)
            delay = self._recover_delay
            self._recover_delay = min(delay * 2, RETRY_DELAY_MAX)
            return delay

        return 30.0

    def _should_send_transaction(self) -> bool:
        """Determine if a transaction should be sent in this iteration"""
        return random.random() < self.tx_send_probability
    
    def _send_random_transaction(self) -> Optional[float]:
        """Send a random transaction to a random recipient. Returns the
        _reconcile_pending back-off delay, if any."""
        # Get list of other agents from shared state
        other_agents = self._get_other_agents()

        if not other_agents:
            self.logger.warning("No other agents found for transaction")
            return

        # Sort by agent ID for deterministic random selection
        # (registration order in agent_registry.json can vary between runs)
        other_agents.sort(key=lambda a: a.get('id', ''))

        # Select random recipient
        recipient = random.choice(other_agents)
        recipient_address = recipient.get('wallet_address')
        
        if not recipient_address:
            self.logger.warning(f"No wallet address for recipient {recipient.get('id')}")
            return
            
        # Generate random amount within configured range
        amount = random.uniform(self.min_tx_amount, self.max_tx_amount)
        destinations = [{'address': recipient_address, 'amount': xmr_to_atomic(amount)}]
        started = time.time()

        try:
            # Send transaction
            response = self.wallet_rpc.transfer(destinations=destinations, priority=1)
            tx_hash = response.get('tx_hash', '')

            if not tx_hash:
                self.logger.error(f"Transaction response missing tx_hash: {response}")
                return

            self.logger.info(f"Sent transaction: {tx_hash} to {recipient.get('id')} for {amount} XMR")

            # Record transaction in shared state
            self._record_transaction(tx_hash, recipient.get('id'), amount)
            
        except Exception as e:
            if not is_transport_timeout(e):
                self.logger.error(f"Failed to send transaction: {e}")
                return
            # The wallet may have built and relayed the transaction: never
            # re-send; record it as unknown and ask the wallet what happened.
            self.logger.warning(f"Transfer to {recipient.get('id')} timed out ({e}); outcome unknown, not re-sending")
            recipients = [{'id': recipient.get('id'), 'amount': amount}]
            record_unknown(self, self.agent_id, recipients, destinations, started)
            self._pending_attempt = {'destinations': destinations, 'recipients': recipients,
                                     'started': started, 'tries': 0}
            return self._reconcile_pending()
        return None

    def _reconcile_pending(self) -> Optional[float]:
        """Ask the wallet what became of the open timed-out transfer and write
        the reconciled or not_sent ledger entry. If the wallet cannot answer,
        the attempt stays open (retried on later iterations) until
        RECONCILE_MAX_TRIES tries, after which the unknown entry is left as is.
        Returns a back-off delay (like _on_iteration_error) when the wallet is
        not loaded and cannot be re-opened, else None."""
        attempt = self._pending_attempt
        try:
            found = reconcile_transfers(
                self.wallet_rpc, attempt['destinations'], attempt['started'],
                load_recorded_hashes(self.shared_dir, self.agent_id),
            )
        except WalletNotLoaded as e:
            # No wallet is open (wallet-rpc restarted): re-open it and ask again
            # next iteration. This try does not count toward RECONCILE_MAX_TRIES.
            self.logger.warning(f"Wallet not loaded while reconciling a timed-out transfer ({e}); re-opening")
            if self._recover_wallet_connection():
                self._last_refresh_time = time.time()
                self._recover_delay = RETRY_DELAY_INITIAL
                self.record_health("recovered", "wallet re-opened")
                return None
            self.record_health("wallet_lost", str(e))
            delay = self._recover_delay
            self._recover_delay = min(delay * 2, RETRY_DELAY_MAX)
            return delay
        attempt['tries'] += 1
        if found is None:
            if attempt['tries'] >= RECONCILE_MAX_TRIES:
                self.logger.error(f"Timed-out transfer still unresolved after {attempt['tries']} tries; "
                                  "leaving the unknown ledger entry")
                self._pending_attempt = None
            return
        self._pending_attempt = None
        if found:
            record_reconciled(self, self.agent_id, attempt['recipients'], [t['txid'] for t in found])
            self.logger.info(f"Timed-out transfer found on the wallet: {[t['txid'] for t in found]}")
        else:
            record_not_sent(self, self.agent_id, attempt['recipients'])
            self.logger.info("Timed-out transfer was not sent")
    
    def _get_other_agents(self) -> List[Dict[str, Any]]:
        """
        Get list of other agents from shared state.

        Wallet addresses are looked up from multiple sources:
        1. agent_registry.json (updated by base_agent._register_self)
        2. {agent_id}_user_info.json or {agent_id}_miner_info.json
        """
        registry = self.read_shared_state("agent_registry.json")
        agents = registry.get('agents', []) if registry else []

        other_agents = []
        for agent in agents:
            agent_id = agent.get('id')
            if agent_id == self.agent_id:
                continue

            # Try to get wallet address from multiple sources
            wallet_address = agent.get('wallet_address')

            # Fallback to user_info.json or miner_info.json
            if not wallet_address:
                user_info = self.read_shared_state(f"{agent_id}_user_info.json")
                if user_info:
                    wallet_address = user_info.get('wallet_address')

            if not wallet_address:
                miner_info = self.read_shared_state(f"{agent_id}_miner_info.json")
                if miner_info:
                    wallet_address = miner_info.get('wallet_address')

            if wallet_address:
                agent_with_address = agent.copy()
                agent_with_address['wallet_address'] = wallet_address
                other_agents.append(agent_with_address)

        return other_agents
    
    def _record_transaction(self, tx_hash: str, recipient_id: str, amount: float):
        """Record one logical transfer as a single registry entry.

        Schema (one entry per transfer, GitHub issues #6/#7):
          tx_hashes    — ALL on-chain tx hashes of this transfer (a plain
                         transfer() yields one; transfer_split yields several)
          recipients   — list of {id, amount} destinations
          total_amount — sum over recipients
        """
        tx_record = {
            'tx_hashes': [tx_hash],
            'sender_id': self.agent_id,
            'recipients': [{'id': recipient_id, 'amount': amount}],
            'total_amount': amount,
            'timestamp': time.time()
        }

        self.append_shared_record("transactions", tx_record)
        
    def _cleanup_agent(self):
        """Agent-specific cleanup logic"""
        self.logger.info("Cleaning up RegularUserAgent")


def main():
    """Main entry point for regular user agent"""
    parser = RegularUserAgent.create_argument_parser("Regular User Agent for Monerosim")
    
    # Add any agent-specific arguments here if needed
    args = parser.parse_args()
    
    # Create and run agent
    agent = RegularUserAgent(
        agent_id=args.id,
        shared_dir=args.shared_dir,
        rpc_host=args.rpc_host,
        daemon_rpc_port=args.daemon_rpc_port,
        wallet_rpc_port=args.wallet_rpc_port,
        p2p_port=args.p2p_port,
        log_level=args.log_level,
        attributes=args.attributes,
        tx_frequency=args.tx_frequency,
        hash_rate=args.hash_rate
    )
    
    agent.run()


if __name__ == "__main__":
    main()