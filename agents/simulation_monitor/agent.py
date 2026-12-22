#!/usr/bin/env python3
"""
Simulation Monitor Agent for Monerosim

This agent provides real-time monitoring capabilities for Monerosim simulations.
It periodically polls all Monero nodes via RPC to collect status information
and writes continuously updating status reports to monerosim_monitor.log.
"""

import argparse
import gzip
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Set, Tuple

from ..base_agent import BaseAgent, DEFAULT_SHARED_DIR, SHADOW_EPOCH
from ..agent_discovery import AgentDiscovery
from ..monero_rpc import MoneroRPC, WalletRPC, RPCError
from ..shared_records import load_records, records_dir

from .alerts import check_alerts, write_alerts
from .log_parser import consumable_length, parse_local_blocks
from .metadata import get_git_commit_hash, get_config_metadata
from .status_paths import find_shadow_data_hosts


# The last poll starts this long (sim seconds) before the stop time, at least.
FINAL_POLL_MIN_LEAD_S = 30.0
# A wake-up this much before the planned start still counts as the final poll
# (Shadow's sleep granularity), so a hair-early wake never wastes a full poll.
FINAL_POLL_SLACK_S = 1.0
LOG_HEAD_BYTES = 256  # first bytes of a daemon log kept to tell a replaced file from a grown one
# A locally added block is credited (or counted as an orphan) once the reference
# daemon's chain is this many blocks taller than it, so a one-block race that the
# next block settles is not decided on the loser. The final poll uses 0.
BLOCK_SETTLE_DEPTH = 1
# A node whose planned daemon window opened less than this many sim seconds ago
# is not expected to answer yet. A fresh monerod serves RPC 0.1 s of sim time
# after its process starts (419 turnover restarts in the archived run
# 20261012_171842_mainnet_replica_smoke: "core RPC server started ok" 0.0-0.002 s
# after the first log line, which is 0.1 s after the scheduled start; 511 first
# starts in 20261219_141904_refactor_gate: at most 0.002 s). 10 s is 100x that,
# and a monitor RPC call itself costs about 0.25 s.
DAEMON_START_GRACE_S = 10.0
# An agent failure (setup_failed / wallet_lost) counts against "Agents healthy"
# only if the agent's own daemon was planned up for at least this long (sim
# seconds) after the later of the failure and the daemon's return: an in-flight
# wallet call can block 180 s (monero_rpc timeout) and the user's retry backoff
# reaches 300 s (regular_user.RETRY_DELAY_MAX), plus margin.
HEALTH_RECOVERY_ALLOWANCE_S = 600.0


def write_json_atomic(path: Path, obj: Any, indent: Optional[int] = 2) -> None:
    """Write `obj` as JSON through a temp file and os.replace, so a reader (or a
    stop during the dump) never sees a truncated file."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=indent)
    os.replace(tmp, path)


def count_alert_conditions(metrics: Dict[str, Any]) -> int:
    """How many of the summary's four alert conditions one poll's metrics meet
    (a simplified count, not the alerts check_alerts raises). A poll with no
    node expected up (total_nodes 0: all offline by design, e.g. inside the
    start grace before the first daemon) has nothing to judge and counts 0;
    a poll that could not find out which nodes there are counts 1."""
    if metrics.get("collection_failed"):
        return 1
    if metrics.get("total_nodes", 0) == 0:
        return 0
    return ((metrics.get("sync_percentage", 0) < 90)
            + (metrics.get("height_variance", 0) > 10)
            + (metrics.get("active_miners", 0) == 0)
            + bool(metrics.get("non_responding_nodes")))


def daemon_expected_up(windows: Optional[List[Any]], sim_now: float,
                       grace: float = DAEMON_START_GRACE_S) -> bool:
    """Should this node's daemon be answering RPC at `sim_now` (sim seconds)?

    `windows` is the registry's `daemon_online_windows`: `[start, end]` pairs,
    `end` null for "until the end". A node without windows (older registries,
    unannotated agents) is always expected up. With windows it is expected up
    inside one of them, once `grace` seconds have passed since it opened.
    """
    if not windows:
        return True
    try:
        for start, end in windows:
            if start + grace <= sim_now and (end is None or sim_now < end):
                return True
    except (TypeError, ValueError):
        return True   # malformed field: behave as if it were absent
    return False


def daemon_settled_between(windows: Optional[List[Any]], a: float, b: float,
                           allowance: float = HEALTH_RECOVERY_ALLOWANCE_S) -> bool:
    """Was the daemon planned up, and past `allowance` seconds of its return,
    for some part of [a, b] (sim seconds)?

    True if some window `[start, end]` (`end` null = open) has
    `max(a, start + allowance) < min(b, end)`. No windows, or malformed ones,
    give True (as in `daemon_expected_up`: behave as if absent).
    """
    if not windows:
        return True
    try:
        for start, end in windows:
            if max(a, start + allowance) < (b if end is None else min(b, end)):
                return True
    except (TypeError, ValueError):
        return True
    return False


def final_poll_start(stop_epoch: float, last_cycle_s: float) -> float:
    """Sim time (epoch seconds) at which the final poll starts.

    One last poll runs before Shadow stops the process (Shadow stops it
    without running its cleanup, so without this the last report is whatever
    the previous regular poll saw, up to one poll interval stale). It must
    finish before the stop, so it starts ``max(2 x last cycle, 30 s)`` early:
    twice the duration of the latest cycle leaves room for a poll that is
    slower than the last one (the chain and the node count only grow), and the
    30 s floor covers a first cycle that was unusually fast.
    """
    return stop_epoch - max(2.0 * last_cycle_s, FINAL_POLL_MIN_LEAD_S)


def next_poll_delay(now: float, poll_interval: float, final_at: Optional[float]) -> float:
    """Seconds to sleep after a regular cycle: the poll interval, but never past
    the final poll's start (a regular poll that would land after it is
    replaced by the final poll). ``final_at`` is None when the stop time is
    unknown."""
    if final_at is None or now + poll_interval < final_at:
        return poll_interval
    return max(final_at - now, 0.0)


def summarize_transaction_records(
    records: List[Dict[str, Any]],
) -> Tuple[Set[str], Dict[str, int], int]:
    """Extract on-chain tx-hash counts from a list of ledger records.

    Pure/stateless (no agent instance needed) so it's unit-testable on its
    own. Records come from either the per-writer ``transactions/`` JSONL
    directory or the legacy ``transactions.json`` array -- both decode to
    the same list-of-dict shape. Current schema is one entry per logical
    transfer with a ``tx_hashes`` list (issues #6/#7); legacy entries with
    a single ``tx_hash`` are still accepted.

    Returns (unique_tx_hashes, tx_created_by_node, total_created).
    """
    unique_hashes: Set[str] = set()
    tx_created_by_node: Dict[str, int] = {}
    total_created = 0

    for tx in records:
        if not isinstance(tx, dict):
            continue
        # Timed-out-transfer bookkeeping entries (agents/transfer_outcome.py) are not transactions.
        if tx.get("status") in ("unknown", "not_sent"):
            continue
        hashes = tx.get("tx_hashes")
        if not isinstance(hashes, list):
            legacy = tx.get("tx_hash")
            if isinstance(legacy, dict) and "tx_hash" in legacy:
                legacy = legacy["tx_hash"]
            hashes = [legacy] if isinstance(legacy, str) else []
        hashes = [h for h in hashes if isinstance(h, str)]
        total_created += len(hashes)
        unique_hashes.update(hashes)

        # Track transactions created per sender node
        if "sender_id" in tx:
            sender = tx["sender_id"]
            tx_created_by_node[sender] = tx_created_by_node.get(sender, 0) + (len(hashes) or 1)

    return unique_hashes, tx_created_by_node, total_created


class SimulationMonitorAgent(BaseAgent):
    """
    Simulation Monitor Agent that provides real-time monitoring of Monerosim simulations.

    This agent periodically polls all Monero nodes via RPC to collect status information
    and writes continuously updating status reports to monerosim_monitor.log.
    """

    def __init__(self, agent_id: str,
                 shared_dir: Optional[Path] = None,
                 poll_interval: int = 300,
                 output_dir: Optional[str] = None,
                 status_file: str = "monerosim_monitor.log",
                 enable_alerts: bool = True,
                 detailed_logging: bool = False,
                 log_level: str = "INFO",
                 stop_time: Optional[float] = None,
                 **kwargs):
        """
        Initialize the Simulation Monitor Agent.

        Args:
            agent_id: Unique identifier for this agent
            shared_dir: Directory for shared state files
            poll_interval: Polling interval in seconds (default: 300)
            output_dir: Shadow output directory for daemon log discovery
            status_file: Path to the real-time status file
            enable_alerts: Whether to enable alert generation
            detailed_logging: Whether to enable detailed logging
            log_level: Logging level
            stop_time: Simulation stop time in seconds since simulation start. When
                set, one final poll runs shortly before it and writes the
                final report with status "completed" (see ``final_poll_start``).
            **kwargs: Additional arguments passed to BaseAgent
        """
        super().__init__(agent_id=agent_id, shared_dir=shared_dir,
                         log_level=log_level, **kwargs)

        self.poll_interval = poll_interval
        self.output_dir = Path(output_dir) if output_dir else None
        self.status_file = status_file
        self.enable_alerts = enable_alerts
        self.detailed_logging = detailed_logging
        # detailed_logging forces the monitor's logger to DEBUG regardless of
        # the configured log level (previously the attribute was stored but
        # never read).
        if self.detailed_logging:
            self.logger.setLevel(logging.DEBUG)
        self.cycle_count = 0
        self.stop_epoch = SHADOW_EPOCH + stop_time if stop_time is not None else None
        self._last_cycle_s = 0.0       # sim-time duration of the latest cycle
        self._final_poll_done = False

        # Initialize agent discovery
        self.discovery = AgentDiscovery(str(self.shared_dir))

        # Per-cycle history goes to monitoring/history.jsonl (one line per
        # cycle). Memory keeps only what later cycles and the summary need.
        self.history_cycles = 0
        self.history_first_timestamp = None
        self.history_sync_sum = 0.0
        self.history_judged_cycles = 0    # cycles with at least one node expected up
        self.history_max_height = 0
        self.history_alert_count = 0
        self.history_last = None          # the latest cycle's simulation_time, cycle, network_metrics
        self.history_propagated = False   # see _actual_blocks_propagated

        # RPC connections cache
        self.rpc_cache = {}

        # Transaction tracking
        self.transaction_stats = {
            "total_created": 0,
            "total_in_blocks": 0,
            "unique_tx_hashes": set(),
            "blocks_mined": 0,
            "last_block_height": 0,
            "last_processed_height": 0,  # Track last block we've processed for tx extraction
            "nodes_with_balance": {},  # node_id -> polling cycles seen funded; len() = distinct funded nodes (NOT a per-node tx count)
            "tx_created_by_node": {},  # Track transactions created per sender node
            "tx_to_block_mapping": {},  # Track which block contains which tx (height -> tx_hashes)
            "included_txs": set()  # Track transactions already included in blocks
        }

        # Block transaction tracking files
        self.blocks_with_tx_file = self.shared_dir / "blocks_with_transactions.json"
        self.tx_tracking_file = self.shared_dir / "transaction_tracking.json"

        # Reference daemon for block queries: the tallest synced node, re-picked
        # whenever it stops answering or fails a block query.
        self.reference_daemon = None
        self.reference_agent_id = None
        self.reference_height = 0

        # Mining tracking
        self.miner_registry = {}  # agent_id -> miner info (weight, ip_addr, etc.)
        self.miner_block_counts = {}  # agent_id -> blocks mined (from log parsing)
        self.last_heights = {}  # agent_id -> last seen height
        self.network_difficulty = 0

        # Real-time log parsing for mining detection
        self.log_file_positions = {}  # file_path -> last read position
        self.log_file_inodes = {}  # file_path -> inode that position belongs to
        self.log_file_heads = {}  # file_path -> first bytes of the file that position belongs to
        self.answered_get_info = set()  # agent ids whose get_info has succeeded at least once
        self.daemon_log_files = {}  # agent_id -> log file path
        self.recent_blocks_mined = {}  # agent_id -> list of (height, timestamp) tuples
        self.total_blocks_mined_by_agent = {}  # agent_id -> locally added blocks that are on the main chain
        self.blocks_mined_by_height = {}  # height -> agent_id whose locally added block is the main chain's
        self.orphaned_blocks_by_agent = {}  # agent_id -> locally added blocks that are not on the main chain
        self.local_blocks = {}  # agent_id -> {block hash: height} of every block it added locally
        self.pending_local_blocks = {}  # block hash -> (agent_id, height), not yet compared with the main chain
        self.last_daemon_discovery_time = 0  # Track when we last discovered daemon logs
        self.daemon_discovery_interval = 60  # Re-discover daemon logs every 60 seconds

        # Live block-rate tracking: snapshot (sim_time_sec, max_height) each
        # polling cycle so the live monitor can report a rolling rate and
        # time-since-last-block. Sim-time only — Shadow's intercepted clock.
        self.height_history = []          # list of (sim_time, max_height) tuples
        self.last_height_change_time = None
        self.last_known_max_height = -1

        self.logger.info(f"SimulationMonitorAgent initialized with poll_interval={poll_interval}s")
        self.logger.info(f"Status file: {self.status_file}")

    def _setup_agent(self):
        """Set up the monitor agent."""
        self.logger.info("Setting up Simulation Monitor Agent")

        # Discover daemon log files for real-time mining detection
        self._discover_daemon_log_files()

        # Try to relocate status file to shadow.data for convenience
        self._relocate_status_file_to_shadow_data()

        # Ensure the status file directory exists
        os.makedirs(os.path.dirname(self.status_file), exist_ok=True)

        # Initialize status file with header
        self._initialize_status_file()

        # Create monitoring directory for historical data
        monitoring_dir = self.shared_dir / "monitoring"
        monitoring_dir.mkdir(exist_ok=True)

        # Load miner registry
        self._load_miner_registry()

        self.logger.info("Simulation Monitor Agent setup complete")

    def _find_shadow_data_hosts(self) -> Optional[Path]:
        """Find the shadow.data/hosts directory.

        Shadow creates shadow.data/ in its working directory (the project
        root), not inside the output directory. Check both locations.

        Returns:
            Path to hosts directory, or None if not found.
        """
        return find_shadow_data_hosts(self.output_dir)

    def _relocate_status_file_to_shadow_data(self):
        """Move status file to shadow.data directory if found."""
        hosts_dir = self._find_shadow_data_hosts()
        if not hosts_dir:
            return

        # shadow.data is parent of hosts
        shadow_data_dir = hosts_dir.parent
        self.status_file = str(shadow_data_dir / "monerosim_monitor.log")
        self.logger.info(f"Status file: {self.status_file}")

    def _load_miner_registry(self):
        """
        Load miner configuration from miners.json and agent registry.
        This identifies which nodes are miners and their hashrate weights.
        """
        try:
            # Load miners.json for weight/hashrate distribution
            miners_file = self.shared_dir / "miners.json"
            if miners_file.exists():
                with open(miners_file, 'r') as f:
                    miners_data = json.load(f)

                for miner in miners_data.get("miners", []):
                    agent_id = miner.get("agent_id")
                    if agent_id:
                        self.miner_registry[agent_id] = {
                            "ip_addr": miner.get("ip_addr"),
                            "weight": miner.get("weight", 0),
                            "is_miner": True,
                            "blocks_produced": 0
                        }

                self.logger.info(f"Loaded {len(self.miner_registry)} miners from registry")

            # Also check agent registry for is_miner attribute
            agent_registry = self.discovery.get_agent_registry(force_refresh=True)
            for agent in agent_registry.get("agents", []):
                agent_id = agent.get("id")
                is_miner = self.parse_bool(agent.get("attributes", {}).get("is_miner"))

                if is_miner and agent_id not in self.miner_registry:
                    self.miner_registry[agent_id] = {
                        "ip_addr": agent.get("ip_addr"),
                        "weight": 0,  # Unknown weight
                        "is_miner": True,
                        "blocks_produced": 0
                    }

        except Exception as e:
            self.logger.error(f"Error loading miner registry: {e}")

    def _discover_daemon_log_files(self):
        """
        Discover daemon log files (bitmonero.log) for all nodes.
        Searches {MONEROSIM_DAEMON_DATA_DIR:-/tmp}/monero-*/bitmonero.log for
        live simulation logs (run_sim.sh namespaces the base dir per run).
        """
        try:
            tmp_dir = Path(os.environ.get("MONEROSIM_DAEMON_DATA_DIR", "/tmp"))
            for node_dir in sorted(tmp_dir.glob("monero-*")):
                if not node_dir.is_dir():
                    continue

                log_file = node_dir / "bitmonero.log"
                if not log_file.exists():
                    continue

                # Extract agent name: monero-miner-001 -> miner-001
                host_name = node_dir.name.replace("monero-", "", 1)

                self.daemon_log_files[host_name] = str(log_file)
                # Initialize file position
                if str(log_file) not in self.log_file_positions:
                    self.log_file_positions[str(log_file)] = 0
                    if self.last_daemon_discovery_time != 0:
                        self.logger.info(f"Discovered new daemon log for late-joining agent: {host_name}")

            self.logger.info(f"Discovered daemon logs for {len(self.daemon_log_files)} hosts")

        except Exception as e:
            self.logger.error(f"Error discovering daemon log files: {e}")

    def _parse_daemon_logs_for_mining(self):
        """
        Parse daemon logs for mining events (blocks produced locally).
        This reads new content since last check (like tail -f).
        """
        for agent_id, log_file in self.daemon_log_files.items():
            try:
                if not os.path.exists(log_file):
                    continue

                st = os.stat(log_file)
                current_size = st.st_size
                last_position = self.log_file_positions.get(log_file, 0)
                known_inode = self.log_file_inodes.get(log_file)
                known_head = self.log_file_heads.get(log_file, b"")
                with open(log_file, 'rb') as f:
                    head = f.read(LOG_HEAD_BYTES)
                self.log_file_inodes[log_file] = st.st_ino

                # monerod rotates by renaming bitmonero.log to bitmonero.log-<ts>
                # and starting a new file. The replaced file is told by its inode
                # or, as inode numbers get reused, by its first bytes (a file that
                # only grew still starts with what we saw): the new file may
                # already be longer than our offset, or the same size. What we had
                # not read yet is the tail of the piece.
                replaced = ((known_inode is not None and known_inode != st.st_ino)
                            or head[:len(known_head)] != known_head
                            or len(head) < len(known_head))
                self.log_file_heads[log_file] = head
                if replaced:
                    self.logger.info(f"Log {log_file} was rotated; reading the rest of "
                                     f"the old file, then the new one from the start")
                    self._read_rotated_tail(agent_id, log_file, known_inode, last_position)
                    last_position = 0
                    self.log_file_positions[log_file] = 0
                elif current_size < last_position:
                    # Truncated in place: start again from the top.
                    self.logger.info(f"Log {log_file} shrank ({last_position} -> "
                                     f"{current_size} bytes); re-reading from the start")
                    last_position = 0
                    self.log_file_positions[log_file] = 0

                # Skip if no new content
                if current_size == last_position:
                    continue

                # Read new content as bytes (offsets are byte offsets) and
                # consume only whole lines / whole block records; a partial
                # tail is re-read on the next poll.
                with open(log_file, 'rb') as f:
                    f.seek(last_position)
                    raw = f.read(current_size - last_position)
                n = consumable_length(raw)
                if n == 0:
                    continue
                new_content = raw[:n].decode('utf-8', errors='ignore')

                # Update position
                self.log_file_positions[log_file] = last_position + n

                # Parse for mining events ((height, hash) of blocks added by
                # a local producer thread in this chunk).
                for height, block_hash in parse_local_blocks(new_content):
                    self._record_block_mined(agent_id, height, block_hash)

            except Exception as e:
                self.logger.warning(f"Error parsing log for {agent_id}: {e}")

    def _read_rotated_tail(self, agent_id: str, log_file: str, old_inode: int, offset: int):
        """Credit the blocks in the rotated pieces of `log_file` that were not read yet.

        The piece that is the file we were reading (same inode, rename keeps it) is read
        from `offset`; pieces rotated after it, from 0. Without an inode match (a gzipped
        piece, or one already deleted) only the newest piece is tried, from `offset`.
        A rotated piece is final, so all of it is consumed."""
        log_dir = Path(log_file).parent
        pieces = sorted(p for p in log_dir.glob(Path(log_file).name + "-*"))
        start = next((i for i, p in enumerate(pieces)
                      if not p.name.endswith(".gz") and p.stat().st_ino == old_inode), None)
        todo = [(p, offset if i == start else 0) for i, p in enumerate(pieces)
                if start is not None and i >= start]
        if start is None and pieces:
            todo = [(pieces[-1], offset)]
        for piece, from_byte in todo:
            try:
                opener = gzip.open if piece.name.endswith(".gz") else open
                with opener(piece, 'rb') as f:
                    f.seek(from_byte)
                    text = f.read().decode('utf-8', errors='ignore')
            except OSError as e:
                self.logger.warning(f"Cannot read rotated log {piece}: {e}")
                continue
            for height, block_hash in parse_local_blocks(text):
                self._record_block_mined(agent_id, height, block_hash)

    def _record_block_mined(self, agent_id: str, height: int, block_hash: Optional[str]):
        """
        Record that an agent added a block locally (a generateblocks RPC or its
        own miner thread produced it).

        The block is remembered by hash. Whether it is credited to the agent
        (it is the main chain's block at that height) or counted as an orphan
        is decided later by _credit_local_blocks, against the reference daemon.

        Args:
            agent_id: The agent that added the block
            height: The block height
            block_hash: The block's id from the log, or None if the log had none
        """
        if block_hash is None:
            self.logger.warning(f"Block at height {height} added by {agent_id} has no id in its "
                                f"log; it cannot be attributed")
            return
        blocks = self.local_blocks.setdefault(agent_id, {})
        if block_hash in blocks:
            return  # the same block read twice (log re-read, rotation)
        blocks[block_hash] = height
        self.pending_local_blocks[block_hash] = (agent_id, height)

        # Recent activity (with timestamp for rate calculation) counts every
        # locally added block, orphaned or not: the miner did produce it.
        current_time = time.time()
        self.recent_blocks_mined.setdefault(agent_id, []).append((height, current_time))

        # Keep only recent blocks (last 10 minutes worth)
        cutoff_time = current_time - 600
        self.recent_blocks_mined[agent_id] = [
            (h, t) for h, t in self.recent_blocks_mined[agent_id]
            if t > cutoff_time
        ]

        self.logger.debug(f"Block {block_hash} added locally by {agent_id} at height {height}")

    def _credit_local_blocks(self, node_data: Dict[str, Any], final: bool = False):
        """Decide each pending locally added block against the main chain.

        The reference daemon's block at that height is the main chain's. A
        block whose hash equals it is credited to the miner that added it
        (total_blocks_mined_by_agent, blocks_mined_by_height); any other block
        is an orphan of that miner (orphaned_blocks_by_agent). A block stays
        pending until the reference daemon's chain is BLOCK_SETTLE_DEPTH blocks
        past it (0 when `final`), and while there is no reference daemon.
        """
        self._refresh_reference(node_data)
        if self.pending_local_blocks and self.reference_daemon is not None:
            settled_tip = self.reference_height - 1 - (0 if final else BLOCK_SETTLE_DEPTH)
            for block_hash, (agent_id, height) in sorted(self.pending_local_blocks.items(),
                                                         key=lambda kv: kv[1][1]):
                if height > settled_tip:
                    continue
                try:
                    main_hash = self.reference_daemon.get_block_header_by_height(height).get("hash")
                except Exception as e:
                    self.logger.warning(f"Failed to get block header {height} from "
                                        f"{self.reference_agent_id}: {e}")
                    self.reference_daemon = None  # re-picked next cycle
                    break
                if not main_hash:
                    continue
                del self.pending_local_blocks[block_hash]
                if main_hash.lower() == block_hash:
                    self.total_blocks_mined_by_agent[agent_id] = \
                        self.total_blocks_mined_by_agent.get(agent_id, 0) + 1
                    self.blocks_mined_by_height[height] = agent_id
                else:
                    self.orphaned_blocks_by_agent[agent_id] = \
                        self.orphaned_blocks_by_agent.get(agent_id, 0) + 1
        # The per-node figures were filled in before this poll's credits.
        for agent_id, data in node_data.items():
            daemon = data.get("daemon", {})
            if "blocks_mined_total" in daemon:
                daemon["blocks_mined_total"] = self.total_blocks_mined_by_agent.get(agent_id, 0)

    def _get_git_commit_hash(self) -> str:
        """Get the current git commit hash of the monerosim codebase."""
        return get_git_commit_hash()

    def _get_config_metadata(self) -> Dict[str, Any]:
        """Read metadata from the monerosim config file."""
        return get_config_metadata(self.shared_dir, self.logger)

    def _initialize_status_file(self):
        """Create and initialize the status file with header."""
        try:
            # Ensure directory exists
            os.makedirs(os.path.dirname(self.status_file), exist_ok=True)

            # Get config metadata and git commit
            metadata = self._get_config_metadata()
            git_commit = self._get_git_commit_hash()

            # Write initial header
            with open(self.status_file, 'w') as f:
                f.write("=" * 70 + "\n")
                f.write("  MoneroSim Simulation Monitor\n")
                f.write("=" * 70 + "\n\n")

                # Git commit info
                f.write(f"Monerosim Version: git commit {git_commit}\n")
                f.write(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (simulated time)\n")
                f.write(f"Poll Interval: {self.poll_interval} seconds\n\n")

                # Config metadata if available
                if metadata:
                    f.write("-" * 70 + "\n")
                    f.write("Configuration Metadata:\n")
                    f.write("-" * 70 + "\n")

                    # Basic info
                    if 'user_request' in metadata:
                        f.write(f"  Request: {metadata.get('user_request', 'N/A')}\n")
                    if 'scenario' in metadata:
                        f.write(f"  Scenario Type: {metadata.get('scenario', 'N/A')}\n")
                    if 'generator' in metadata:
                        f.write(f"  Generator: {metadata.get('generator', 'N/A')} v{metadata.get('version', '?')}\n")

                    # Agent counts
                    agents = metadata.get('agents', {})
                    if agents:
                        f.write(f"  Agents: {agents.get('total', 'N/A')} total\n")
                        f.write(f"    - Miners: {agents.get('miners', 0)}\n")
                        f.write(f"    - Users: {agents.get('users', 0)}\n")
                        f.write(f"    - Spy Nodes: {agents.get('spy_nodes', 0)}\n")

                    # Timing info
                    timing = metadata.get('timing', {})
                    if timing:
                        f.write("  Timing:\n")
                        duration_h = timing.get('duration_s', 0) / 3600
                        bootstrap_h = timing.get('bootstrap_end_s', 0) / 3600
                        f.write(f"    - Duration: {duration_h:.1f}h ({timing.get('duration_s', 0)}s)\n")
                        f.write(f"    - Bootstrap End: {bootstrap_h:.1f}h ({timing.get('bootstrap_end_s', 0)}s)\n")
                        if 'user_spawn_start_s' in timing:
                            spawn_start = timing.get('user_spawn_start_s', 0)
                            spawn_end = timing.get('user_spawn_end_s', spawn_start)
                            f.write(f"    - User Spawn: {spawn_start}s - {spawn_end}s\n")
                        if 'activity_start_s' in timing:
                            f.write(f"    - Activity Start: {timing.get('activity_start_s', 0)}s\n")

                    # Settings
                    settings = metadata.get('settings', {})
                    if settings:
                        f.write("  Settings:\n")
                        f.write(f"    - Network: {settings.get('network', 'N/A')}\n")
                        f.write(f"    - Peer Mode: {settings.get('peer_mode', 'N/A')}\n")
                        f.write(f"    - Seed: {settings.get('seed', 'N/A')}\n")

                    f.write("\n")

                f.write("=" * 70 + "\n")
                f.write("Waiting for first status update...\n\n")
                f.flush()

            self.logger.info(f"Initialized status file: {self.status_file}")

        except Exception as e:
            self.logger.error(f"Failed to initialize status file: {e}")
            raise

    def _final_poll_at(self) -> Optional[float]:
        """Sim time at which the final poll starts, or None without a stop time."""
        if self.stop_epoch is None:
            return None
        return final_poll_start(self.stop_epoch, self._last_cycle_s)

    def run_iteration(self) -> float:
        """
        Main monitoring loop iteration.

        Returns:
            float: Time to sleep before next iteration (in seconds)
        """
        if self._final_poll_done:
            # The final report is written; Shadow stops the process without
            # running cleanup, so just wait for it (a later poll would
            # overwrite the final report with a "running" one).
            return self.poll_interval

        self.cycle_count += 1
        self.logger.debug(f"Starting monitoring cycle {self.cycle_count}")
        cycle_start = time.time()
        final_at = self._final_poll_at()
        is_final = final_at is not None and cycle_start >= final_at - FINAL_POLL_SLACK_S

        try:
            # Periodically re-discover daemon log files to pick up late-joining agents
            current_time = time.time()
            if current_time - self.last_daemon_discovery_time > self.daemon_discovery_interval:
                self._discover_daemon_log_files()
                self.last_daemon_discovery_time = current_time

            # Parse daemon logs for mining activity (real-time detection)
            self._parse_daemon_logs_for_mining()

            # Collect data from all nodes
            node_data = self._collect_node_data()

            # Credit the blocks the miners added locally to those on the main chain.
            # The logs were read before the (slow) node collection; on the final
            # poll read what they gained meanwhile, so the report's per-miner
            # totals cover every block up to the chain tip it saw.
            if is_final:
                self._parse_daemon_logs_for_mining()
            self._credit_local_blocks(node_data, final=is_final)

            # Analyze network status
            network_metrics = self._analyze_network_health(node_data)

            # Track transactions and blocks
            self._track_transactions_and_blocks(node_data)

            # Write real-time status to file (includes alerts)
            self._write_status_update(node_data, network_metrics)

            # Store detailed data for final report
            self._store_historical_data(node_data, network_metrics)

            self.logger.debug(f"Completed monitoring cycle {self.cycle_count}")

        except Exception as e:
            self.logger.error(f"Error in monitoring cycle {self.cycle_count}: {e}", exc_info=True)

        self._last_cycle_s = time.time() - cycle_start
        if is_final:
            self.logger.info(
                f"Final poll (cycle {self.cycle_count}) done {self._last_cycle_s:.0f}s after it "
                f"started, {self.stop_epoch - time.time():.0f}s before the stop time")
            self._generate_final_report()
            self._final_poll_done = True
            return self.poll_interval
        return next_poll_delay(time.time(), self.poll_interval, self._final_poll_at())

    def _collect_node_data(self) -> Dict[str, Any]:
        """
        Collect data from all discovered agents via RPC.

        Only polls agents that have daemon log files (meaning monerod has started).
        This prevents wasting time on RPC timeouts for agents not yet running.

        Returns:
            Dictionary containing data from all nodes
        """
        node_data = {}
        # Set once the registry has been read: an empty result then means "no
        # node expected up", not "could not collect" (count_alert_conditions).
        self._collection_failed = True

        try:
            # Get all agents from the registry
            registry = self.discovery.get_agent_registry(force_refresh=True)
            agents = registry.get("agents", [])

            if isinstance(agents, dict):
                agents = list(agents.values())

            # The generator lists every agent, this monitor included, so an
            # empty list is a registry that was absent or unreadable.
            if not agents:
                self.logger.error("Agent registry is empty or unreadable: no nodes polled this cycle")
                return {}

            # Filter to only agents that have daemon log files (i.e., monerod has started)
            online_agents = []
            offline_by_design = []
            pending_count = 0
            for agent in agents:
                agent_id = agent.get("id", "unknown")
                # Check if this agent has a daemon log file
                if agent_id in self.daemon_log_files:
                    if not self._expected_up(agent):
                        offline_by_design.append(agent_id)
                        continue
                    online_agents.append(agent)
                elif self._has_daemon(agent):
                    # Waiting for its monerod to start. Script-only agents
                    # (distributor, monitor, ...) never get a daemon log and
                    # are not "pending".
                    pending_count += 1

            if pending_count > 0:
                self.logger.info(f"Collecting data from {len(online_agents)} online agents ({pending_count} pending startup)")
            else:
                self.logger.info(f"Collecting data from {len(online_agents)} agents")

            for agent in online_agents:
                agent_id = agent.get("id", "unknown")

                try:
                    # Get RPC connection for this agent
                    rpc_info = self._get_agent_rpc_info(agent)
                    if not rpc_info:
                        self.logger.warning(f"No RPC information for agent {agent_id}")
                        continue

                    # Collect data from daemon
                    daemon_data = self._collect_daemon_data(rpc_info)

                    # A serial poll takes sim time: a daemon whose window
                    # closed meanwhile is down by design, not silent.
                    if "height" not in daemon_data and not self._expected_up(agent):
                        offline_by_design.append(agent_id)
                        continue

                    # Collect data from wallet if available
                    wallet_data = self._collect_wallet_data(rpc_info)

                    # Combine data
                    node_data[agent_id] = {
                        "agent_info": agent,
                        "daemon": daemon_data,
                        "wallet": wallet_data,
                        "timestamp": time.time()
                    }

                except Exception as e:
                    self.logger.warning(f"Failed to collect data from agent {agent_id}: {e}")
                    # Still store basic agent info
                    node_data[agent_id] = {
                        "agent_info": agent,
                        "daemon": {"error": str(e)},
                        "wallet": {"error": str(e)},
                        "timestamp": time.time()
                    }

            # Store pending count for status reporting
            self._pending_agents_count = pending_count
            self._offline_by_design_nodes = sorted(offline_by_design)
            self._collection_failed = False

            self.logger.info(f"Successfully collected data from {len(node_data)} nodes")
            return node_data

        except Exception as e:
            self.logger.error(f"Failed to collect node data: {e}")
            return {}

    def _expected_up(self, agent: Dict[str, Any]) -> bool:
        """Is this agent's daemon planned to be running now (sim time)?"""
        return daemon_expected_up(agent.get("daemon_online_windows"),
                                  time.time() - SHADOW_EPOCH)

    def _has_daemon(self, agent: Dict[str, Any]) -> bool:
        """True if the registry entry describes an agent that runs a monerod."""
        if "daemon" in agent:
            return self.parse_bool(agent["daemon"])
        return bool(agent.get("daemon_rpc_port") or agent.get("rpc_port"))

    def _get_agent_rpc_info(self, agent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Extract RPC connection information from agent data.

        Args:
            agent: Agent dictionary from registry

        Returns:
            Dictionary with RPC connection info or None if not available
        """
        try:
            daemon_rpc_port = agent.get("daemon_rpc_port") or agent.get("rpc_port")

            wallet_rpc_port = agent.get("wallet_rpc_port")

            if not daemon_rpc_port:
                return None

            return {
                "host": agent.get("ip_addr", "127.0.0.1"),
                "daemon_rpc_port": daemon_rpc_port,
                "wallet_rpc_port": wallet_rpc_port,
                "agent_id": agent.get("id", "unknown")
            }

        except Exception as e:
            self.logger.error(f"Error extracting RPC info from agent: {e}")
            return None

    def _collect_daemon_data(self, rpc_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        Collect data from a Monero daemon via RPC.

        Args:
            rpc_info: RPC connection information

        Returns:
            Dictionary containing daemon data
        """
        try:
            # Get or create RPC connection
            daemon_rpc = self._get_daemon_rpc(rpc_info)
            if not daemon_rpc:
                return {"error": "Failed to create RPC connection"}

            agent_id = rpc_info.get("agent_id", "unknown")

            # Collect daemon information
            data = {}

            try:
                info = daemon_rpc.get_info()
                current_height = info.get("height", 0)
                difficulty = info.get("difficulty", 0)

                data.update({
                    "height": current_height,
                    "connections": (info.get("incoming_connections_count", 0)
                                    + info.get("outgoing_connections_count", 0)),
                    "synced": info.get("synchronized", False),
                    "difficulty": difficulty,
                    "target_height": info.get("target_height", 0),
                    "incoming_connections": info.get("incoming_connections_count", 0),
                    "outgoing_connections": info.get("outgoing_connections_count", 0),
                    "network_height": info.get("height_without_bootstrap", 0),
                    # This daemon's own mempool size (the pool is per node).
                    "tx_pool_size": info.get("tx_pool_size", 0)
                })

                # Update network difficulty
                if difficulty > 0:
                    self.network_difficulty = difficulty

            except Exception as e:
                data["info_error"] = str(e)

            # Determine mining status from registry and actual log parsing
            is_registered_miner = agent_id in self.miner_registry
            miner_info = self.miner_registry.get(agent_id, {})
            weight = miner_info.get("weight", 0)

            # Get actual mining activity from log parsing
            total_blocks_mined = self.total_blocks_mined_by_agent.get(agent_id, 0)
            recent_blocks = self.recent_blocks_mined.get(agent_id, [])

            # Calculate recent mining rate (blocks per 10 minutes)
            recent_block_count = len(recent_blocks)

            # A miner is "actively mining" if they've mined blocks recently or are registered
            is_actively_mining = recent_block_count > 0 or is_registered_miner

            # Effective hashrate = this miner's share of the total registered
            # mining weight, expressed as a percentage (the "weight percentage").
            # Was previously left as the raw weight, ignoring total_weight.
            total_weight = sum(m.get("weight", 0) for m in self.miner_registry.values())
            if total_weight > 0 and weight > 0:
                effective_hashrate = (weight / total_weight) * 100
            else:
                effective_hashrate = 0

            data.update({
                "mining_active": is_actively_mining,
                "mining_hashrate": effective_hashrate,
                "mining_weight": weight,
                "is_registered_miner": is_registered_miner,
                "blocks_mined_total": total_blocks_mined,
                "blocks_mined_recent": recent_block_count,
                "is_actively_mining": recent_block_count > 0
            })

            return data

        except Exception as e:
            return {"error": str(e)}

    def _collect_wallet_data(self, rpc_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        Collect data from a Monero wallet via RPC.

        Args:
            rpc_info: RPC connection information

        Returns:
            Dictionary containing wallet data
        """
        try:
            wallet_rpc_port = rpc_info.get("wallet_rpc_port")
            if not wallet_rpc_port:
                return {"no_wallet": True}

            # Get or create wallet RPC connection
            wallet_rpc = self._get_wallet_rpc(rpc_info)
            if not wallet_rpc:
                return {"error": "Failed to create wallet RPC connection"}

            # Collect wallet information
            data = {}

            try:
                balance = wallet_rpc.get_balance()
                data.update({
                    "balance": balance.get("balance", 0),
                    "unlocked_balance": balance.get("unlocked_balance", 0),
                    "blocks_to_unlock": balance.get("blocks_to_unlock", 0)
                })
            except Exception as e:
                data["balance_error"] = str(e)

            return data

        except Exception as e:
            return {"error": str(e)}

    def _get_daemon_rpc(self, rpc_info: Dict[str, Any]) -> Optional[MoneroRPC]:
        """
        Get or create a daemon RPC connection.

        Args:
            rpc_info: RPC connection information

        Returns:
            MoneroRPC instance or None if connection fails
        """
        cache_key = f"{rpc_info['host']}:{rpc_info['daemon_rpc_port']}"

        if cache_key in self.rpc_cache:
            return self.rpc_cache[cache_key]

        try:
            daemon_rpc = MoneroRPC(rpc_info["host"], rpc_info["daemon_rpc_port"])
            if daemon_rpc.is_ready():
                self.rpc_cache[cache_key] = daemon_rpc
                return daemon_rpc
        except Exception as e:
            self.logger.warning(f"Failed to connect to daemon RPC at {cache_key}: {e}")

        return None

    def _get_wallet_rpc(self, rpc_info: Dict[str, Any]) -> Optional[WalletRPC]:
        """
        Get or create a wallet RPC connection.

        Args:
            rpc_info: RPC connection information

        Returns:
            WalletRPC instance or None if connection fails
        """
        wallet_rpc_port = rpc_info.get("wallet_rpc_port")
        if not wallet_rpc_port:
            return None

        cache_key = f"{rpc_info['host']}:{wallet_rpc_port}"

        if cache_key in self.rpc_cache:
            return self.rpc_cache[cache_key]

        try:
            wallet_rpc = WalletRPC(rpc_info["host"], wallet_rpc_port)
            if wallet_rpc.is_ready():
                self.rpc_cache[cache_key] = wallet_rpc
                return wallet_rpc
        except Exception as e:
            self.logger.warning(f"Failed to connect to wallet RPC at {cache_key}: {e}")

        return None

    def _analyze_network_health(self, node_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Analyze network health metrics from collected node data.

        Args:
            node_data: Dictionary containing data from all nodes

        Returns:
            Dictionary containing network health metrics
        """
        # Calculate total blocks mined from log parsing
        total_blocks_from_logs = sum(self.total_blocks_mined_by_agent.values())
        actively_mining_count = sum(1 for blocks in self.recent_blocks_mined.values() if len(blocks) > 0)

        metrics = {
            # Nodes polled this cycle (registered agents whose monerod has
            # started). Not all of them necessarily answered:
            # responding_nodes / non_responding_nodes say which did.
            "total_nodes": len(node_data),
            "responding_nodes": 0,
            "non_responding_nodes": [],
            # Registered daemons planned to be down now (turnover gap, phase
            # gap, ...); not polled, so not in total_nodes or non_responding.
            "offline_by_design_nodes": list(getattr(self, "_offline_by_design_nodes", [])),
            # The nodes could not be listed this cycle: total_nodes 0 is not a reading.
            "collection_failed": getattr(self, "_collection_failed", False),
            "synced_nodes": 0,
            "active_miners": 0,
            "actively_mining": actively_mining_count,  # From log parsing
            "registered_miners": len(self.miner_registry),
            "total_connections": 0,
            "heights": [],
            "mining_hashrates": [],
            "mining_weights": [],
            "total_mining_weight": 0,
            "network_difficulty": self.network_difficulty,
            "total_blocks_mined": total_blocks_from_logs,  # From log parsing
            "total_balance": 0,
            "total_unlocked_balance": 0,
            # Largest single-node mempool (get_info tx_pool_size). Every node
            # holds roughly the same pool, so summing across nodes would count
            # each transaction once per node.
            "max_pool_size": 0,
            "errors": []
        }

        for node_id, data in node_data.items():
            daemon = data.get("daemon", {})
            wallet = data.get("wallet", {})

            # A node responded if its get_info call succeeded (it has a height).
            if "height" in daemon:
                metrics["responding_nodes"] += 1
                self.answered_get_info.add(node_id)
            elif node_id in self.answered_get_info:
                metrics["non_responding_nodes"].append(node_id)
            # else: it has not answered yet. Its log exists (so it is polled)
            # before its RPC is up, and the monitor cannot tell a node that is
            # down by design (turnover, phase gap) from one that is slow to
            # start: neither is "non-responding" until it has answered once.

            # Check synchronization status
            if daemon.get("synced", False):
                metrics["synced_nodes"] += 1

            # Check mining status (from log parsing for actual activity)
            is_actively_mining = daemon.get("is_actively_mining", False)
            is_registered = daemon.get("is_registered_miner", False)

            if is_actively_mining or is_registered:
                metrics["active_miners"] += 1
                weight = daemon.get("mining_weight", 0)
                metrics["mining_hashrates"].append(daemon.get("mining_hashrate", 0))
                metrics["mining_weights"].append(weight)
                metrics["total_mining_weight"] += weight

            # Collect height information
            height = daemon.get("height", 0)
            if height > 0:
                metrics["heights"].append(height)

            # Collect connection information
            connections = daemon.get("connections", 0)
            if connections > 0:
                metrics["total_connections"] += connections

            # Collect balance information
            balance = wallet.get("balance", 0)
            unlocked_balance = wallet.get("unlocked_balance", 0)
            if balance > 0:
                metrics["total_balance"] += balance
                metrics["total_unlocked_balance"] += unlocked_balance

            # Collect pool size
            metrics["max_pool_size"] = max(metrics["max_pool_size"], daemon.get("tx_pool_size", 0))

            # Collect errors: whole-call failures ("error") and per-call
            # failures (info_error, balance_error, ...).
            for kind, part in (("daemon", daemon), ("wallet", wallet)):
                for key, value in part.items():
                    if key == "error" or key.endswith("_error"):
                        metrics["errors"].append(f"{node_id} {kind} {key}: {value}")

        # Calculate derived metrics
        if metrics["heights"]:
            metrics["avg_height"] = sum(metrics["heights"]) / len(metrics["heights"])
            metrics["max_height"] = max(metrics["heights"])
            metrics["min_height"] = min(metrics["heights"])
            metrics["height_variance"] = sum((h - metrics["avg_height"]) ** 2 for h in metrics["heights"]) / len(metrics["heights"])
        else:
            metrics["avg_height"] = 0
            metrics["max_height"] = 0
            metrics["min_height"] = 0
            metrics["height_variance"] = 0

        if metrics["mining_hashrates"]:
            metrics["total_hashrate"] = sum(metrics["mining_hashrates"])
            metrics["avg_hashrate"] = metrics["total_hashrate"] / len(metrics["mining_hashrates"])
        else:
            metrics["total_hashrate"] = 0
            metrics["avg_hashrate"] = 0

        metrics["sync_percentage"] = (metrics["synced_nodes"] / metrics["total_nodes"] * 100) if metrics["total_nodes"] > 0 else 0

        return metrics


    def _tx_workload_expected(self) -> bool:
        """Does this run have any agent that could send transactions?

        Heuristic: a wallet-bearing agent that is not a miner. Miners carry
        wallets to receive block rewards, so their presence says nothing about a
        transaction workload; a `regular_user` style agent is what does.

        Errs toward True. If the registry cannot be read, the criteria are
        evaluated normally, so this can never mask a genuine failure -- it only
        suppresses criteria that are meaningless for the config.
        """
        try:
            registry = self.discovery.get_agent_registry()
            for agent in registry.get("agents", []):
                if not agent.get("wallet_rpc_port"):
                    continue
                if self.parse_bool(agent.get("attributes", {}).get("is_miner")):
                    continue
                return True
            return False
        except Exception as e:  # pragma: no cover - defensive
            self.logger.warning(
                f"Could not determine transaction workload ({e}); "
                "evaluating transaction criteria normally"
            )
            return True

    def _actual_blocks_propagated(self):
        """Did blocks actually reach nodes beyond their producer?

        True when, in the most recent cycle with a usable reading, at least two
        nodes are synced at a chain taller than genesis. Returns "n/a" for
        single-node runs, where there is nothing to propagate to. Kept up to
        date by _record_history_cycle.
        """
        return self.history_propagated

    def _track_transactions_and_blocks(self, node_data: Dict[str, Any]):
        """
        Track transactions and blocks across the network by querying daemon RPC
        and reading the shared state files.

        Args:
            node_data: Dictionary containing data from all nodes
        """
        try:
            # Read transaction data from shared state file
            self._read_transaction_data()

            # Find current max height
            current_max_height = 0

            self._refresh_reference(node_data)

            for node_id, data in node_data.items():
                daemon = data.get("daemon", {})
                wallet = data.get("wallet", {})

                # Track block height
                height = daemon.get("height", 0)
                if height > current_max_height:
                    current_max_height = height

                # Record which nodes have a positive balance (received funds).
                # Only the KEY SET is meaningful downstream (len() = distinct
                # funded nodes); the value counts polling cycles the node was
                # seen funded, NOT the number of transactions it received.
                if wallet.get("balance", 0) > 0 or wallet.get("unlocked_balance", 0) > 0:
                    self.transaction_stats["nodes_with_balance"][node_id] = (
                        self.transaction_stats["nodes_with_balance"].get(node_id, 0) + 1
                    )

            # Update block statistics
            self.transaction_stats["last_block_height"] = current_max_height
            self.transaction_stats["blocks_mined"] = max(0, current_max_height - 1)  # Subtract genesis block

            # Query new blocks for transaction data via RPC
            # Query the reference daemon only up to its own tip: another node
            # may be one block taller.
            self._extract_transactions_from_blocks(self.reference_height or current_max_height)

            # Save enhanced tracking data
            self._save_transaction_tracking_data()

        except Exception as e:
            self.logger.error(f"Error tracking transactions and blocks: {e}")

    def _refresh_reference(self, node_data: Dict[str, Any]):
        """Re-pick the reference daemon if it did not answer this cycle, and read
        its height. Safe to call more than once per cycle."""
        if (self.reference_daemon is not None
                and "height" not in node_data.get(self.reference_agent_id, {}).get("daemon", {})):
            self.logger.warning(f"Reference daemon {self.reference_agent_id} not responding; re-picking")
            self.reference_daemon = None
        self._pick_reference_daemon(node_data)
        self.reference_height = node_data.get(self.reference_agent_id, {}).get("daemon", {}).get("height", 0)

    def _pick_reference_daemon(self, node_data: Dict[str, Any]):
        """If there is no reference daemon, pick the tallest synced responding
        node (tallest responding node if none is synced)."""
        if self.reference_daemon is not None:
            return
        candidates = [(n, d) for n, d in node_data.items() if "height" in d.get("daemon", {})]
        synced = [c for c in candidates if c[1]["daemon"].get("synced", False)]
        for node_id, data in sorted(synced or candidates,
                                    key=lambda c: c[1]["daemon"]["height"], reverse=True):
            rpc_info = self._get_agent_rpc_info(data.get("agent_info", {}))
            rpc = self._get_daemon_rpc(rpc_info) if rpc_info else None
            if rpc:
                self.reference_daemon = rpc
                self.reference_agent_id = node_id
                self.logger.info(f"Reference daemon for block queries: {node_id}")
                return

    def _extract_transactions_from_blocks(self, current_height: int):
        """
        Extract transaction hashes from blocks via daemon RPC.

        Args:
            current_height: get_info "height" = number of blocks in the chain,
                so the tip is block current_height - 1
        """
        if not self.reference_daemon:
            self.logger.debug("No reference daemon available for block queries")
            return

        last_processed = self.transaction_stats["last_processed_height"]

        # Process new blocks since last check
        # Start from height 2 (skip genesis block) or last processed + 1
        start_height = max(2, last_processed + 1)

        tip = current_height - 1
        if start_height > tip:
            return  # No new blocks to process

        self.logger.debug(f"Processing blocks {start_height} to {tip}")

        for height in range(start_height, tip + 1):
            try:
                block_info = self.reference_daemon.get_block(height=height)

                # Extract transaction hashes from block
                tx_hashes = block_info.get("tx_hashes", [])

                if tx_hashes:
                    self.transaction_stats["tx_to_block_mapping"][height] = tx_hashes
                    self.transaction_stats["included_txs"].update(tx_hashes)
                    self.logger.debug(f"Block {height}: {len(tx_hashes)} transactions")

                self.transaction_stats["last_processed_height"] = height

            except Exception as e:
                self.logger.warning(f"Failed to get block {height} from {self.reference_agent_id}: {e}")
                # Don't update last_processed_height so we retry this block
                # next time, from a freshly picked reference daemon.
                self.reference_daemon = None
                break

        # Update total transactions in blocks count
        self.transaction_stats["total_in_blocks"] = len(self.transaction_stats["included_txs"])

    def _read_transaction_data(self):
        """Read transaction data from the shared transactions ledger.

        Prefers the per-writer ``transactions/`` JSONL directory; falls
        back to the legacy ``transactions.json`` array when the directory
        is absent (old runs, mixed versions).
        """
        try:
            transactions_dir = records_dir(self.shared_dir, "transactions")
            legacy_file = self.shared_dir / "transactions.json"
            if transactions_dir.exists():
                transactions = load_records(self.shared_dir, "transactions")
            elif legacy_file.exists():
                with open(legacy_file, 'r') as f:
                    transactions = json.load(f)
            else:
                return

            unique_hashes, tx_created_by_node, total_created = \
                summarize_transaction_records(transactions)

            # Reset per-node creation counts (full rescan every cycle).
            self.transaction_stats["tx_created_by_node"] = tx_created_by_node
            self.transaction_stats["unique_tx_hashes"].update(unique_hashes)
            self.transaction_stats["total_created"] = total_created

            self.logger.debug(f"Read {len(transactions)} transactions from shared state")

        except Exception as e:
            self.logger.error(f"Error reading transaction data: {e}")

    def _save_transaction_tracking_data(self):
        """Save enhanced transaction tracking data to shared files."""
        try:
            # Convert tx_to_block_mapping keys to strings for JSON serialization
            # (keys are block heights as integers)
            tx_mapping_serializable = {
                str(k): v for k, v in self.transaction_stats["tx_to_block_mapping"].items()
            }

            # Save transaction tracking data
            tracking_data = {
                "tx_to_block_mapping": tx_mapping_serializable,
                "included_txs": list(self.transaction_stats["included_txs"]),
                "total_in_blocks": self.transaction_stats["total_in_blocks"],
                "last_processed_height": self.transaction_stats["last_processed_height"],
                "blocks_mined": self.transaction_stats["blocks_mined"],
                "last_updated": time.time()
            }

            write_json_atomic(self.tx_tracking_file, tracking_data)

            # Generate enhanced blocks data from RPC-collected data
            enhanced_blocks = []
            for height, tx_hashes in sorted(self.transaction_stats["tx_to_block_mapping"].items()):
                enhanced_block = {
                    "height": height,
                    "transactions": tx_hashes,
                    "tx_count": len(tx_hashes)
                }
                enhanced_blocks.append(enhanced_block)

            if enhanced_blocks:
                write_json_atomic(self.blocks_with_tx_file, enhanced_blocks)
                self.logger.debug(f"Updated enhanced blocks file with {len(enhanced_blocks)} blocks")

        except Exception as e:
            self.logger.error(f"Error saving transaction tracking data: {e}")

    def _write_status_update(self, node_data: Dict[str, Any], network_metrics: Dict[str, Any]):
        """
        Write real-time status update to the monitor file.

        Args:
            node_data: Dictionary containing data from all nodes
            network_metrics: Dictionary containing network health metrics
        """
        try:
            with open(self.status_file, 'a') as f:
                # Write header with timestamp
                sim_time = self._get_simulation_time()
                f.write(f"\n{'='*60}\n")
                f.write(f"=== MoneroSim Simulation Monitor ===\n")
                f.write(f"Sim Time: {sim_time} | Cycle: {self.cycle_count}\n\n")

                # Write network status
                f.write("NETWORK STATUS:\n")
                pending = getattr(self, '_pending_agents_count', 0)
                offline = network_metrics.get('offline_by_design_nodes', [])
                total_registered = network_metrics['total_nodes'] + pending + len(offline)
                responding = network_metrics.get('responding_nodes', network_metrics['total_nodes'])
                f.write(f"- Online Nodes: {responding}/{total_registered}")
                if pending > 0:
                    f.write(f" ({pending} pending startup)\n")
                else:
                    f.write("\n")
                if offline:
                    shown = ', '.join(offline[:10]) + (', ...' if len(offline) > 10 else '')
                    f.write(f"- Offline by design: {len(offline)} ({shown})\n")
                silent = network_metrics.get('non_responding_nodes', [])
                if silent:
                    f.write(f"- NOT RESPONDING: {len(silent)} ({', '.join(silent)})\n")
                f.write(f"- Synchronized: {network_metrics['synced_nodes']}/{network_metrics['total_nodes']} "
                       f"({network_metrics['sync_percentage']:.1f}%)\n")
                f.write(f"- Average Height: {network_metrics['avg_height']:.0f}\n")
                f.write(f"- Height Variance: {network_metrics['height_variance']:.2f}\n")

                # Show mining status with both registered and actively mining counts
                registered = network_metrics.get('registered_miners', 0)
                actively_mining = network_metrics.get('actively_mining', 0)
                total_blocks = network_metrics.get('total_blocks_mined', 0)
                f.write(f"- Registered Miners: {registered}\n")
                f.write(f"- Actively Mining: {actively_mining} (detected {total_blocks} blocks from logs)\n\n")

                # Write node details table
                self._write_node_table(f, node_data)

                # Write transaction status
                self._write_transaction_status(f, network_metrics)

                # Write blockchain status
                self._write_blockchain_status(f, network_metrics)

                # Write alerts if any (only when alerting is enabled)
                if self.enable_alerts:
                    alerts = self._check_alerts(network_metrics)
                    if alerts:
                        self._write_alerts(f, alerts)

                f.write(f"\n=== End Status Update ===\n")
                f.flush()  # Ensure immediate visibility for tail -f

        except Exception as e:
            self.logger.error(f"Failed to write status update: {e}")

    def _write_node_table(self, f, node_data: Dict[str, Any]):
        """Write formatted node details table."""
        f.write("NODE DETAILS:\n")
        f.write("(Heights polled serially - variance expected during active mining)\n\n")

        # Table header - showing Blocks mined, Weight, and TXs created
        f.write("┌─────────────┬───────┬───────┬──────────┬────────┬────────┬─────────┬──────┐\n")
        f.write("│ Node        │ Height│ Sync  │ Mining   │ Blocks │ Weight │ Conns   │ TXs  │\n")
        f.write("├─────────────┼───────┼───────┼──────────┼────────┼────────┼─────────┼──────┤\n")

        # Table rows
        for node_id, data in node_data.items():
            agent_info = data.get("agent_info", {})
            daemon = data.get("daemon", {})

            # Determine node type based on miner registry
            is_miner = node_id in self.miner_registry
            if not is_miner:
                is_miner = self.parse_bool(agent_info.get("attributes", {}).get("is_miner"))
            node_type = "miner" if is_miner else "user"

            # Format values
            height = daemon.get("height", 0)
            sync_status = "✓" if daemon.get("synced", False) else "✗"

            # Mining status - show if actively mining (from log parsing)
            is_actively_mining = daemon.get("is_actively_mining", False)
            blocks_mined = daemon.get("blocks_mined_total", 0)

            if is_actively_mining:
                mining_status = "✓ Active"
            elif is_miner:
                mining_status = "◐ Idle"
            else:
                mining_status = "- N/A"

            # Show blocks mined for miners
            if is_miner:
                blocks_str = str(blocks_mined)
            else:
                blocks_str = "-"

            # Show weight for miners
            weight = daemon.get("mining_weight", 0)
            if is_miner and weight > 0:
                weight_str = f"{weight}"
            elif is_miner:
                weight_str = "-"
            else:
                weight_str = "-"

            connections = daemon.get("connections", 0)

            # Get transactions created by this node
            tx_created = self.transaction_stats["tx_created_by_node"].get(node_id, 0)
            tx_str = str(tx_created) if tx_created > 0 else "-"

            # Truncate node ID if needed
            node_display = f"{node_id} ({node_type})"
            if len(node_display) > 11:
                node_display = node_display[:11]

            f.write(f"│ {node_display:<11} │ {height:>5} │ {sync_status:<5} │ {mining_status:<8} │ {blocks_str:>6} │ {weight_str:>6} │ {connections:>7} │ {tx_str:>4} │\n")

        f.write("└─────────────┴───────┴───────┴──────────┴────────┴────────┴─────────┴──────┘\n\n")

    def _write_transaction_status(self, f, network_metrics: Dict[str, Any]):
        """Write transaction status information."""
        f.write("TRANSACTION STATUS:\n")
        f.write(f"- Largest Node Pool Size: {network_metrics['max_pool_size']}\n")

        # Write comprehensive transaction statistics
        f.write(f"- Total Transactions Created: {self.transaction_stats['total_created']}\n")
        f.write(f"- Total Transactions in Blocks: {self.transaction_stats['total_in_blocks']}\n")
        f.write(f"- Blockchain Height: {self.transaction_stats['blocks_mined']} (excluding genesis)\n")
        f.write(f"- Wallets with Balance: {len(self.transaction_stats['nodes_with_balance'])}\n")
        f.write(f"- Total Balance: {network_metrics['total_balance']/1e12:.6f} XMR\n")
        f.write(f"- Unlocked Balance: {network_metrics['total_unlocked_balance']/1e12:.6f} XMR\n\n")

    def _write_blockchain_status(self, f, network_metrics: Dict[str, Any]):
        """Write blockchain status information."""
        f.write("BLOCKCHAIN STATUS:\n")
        f.write(f"- Average Height: {network_metrics['avg_height']:.0f}\n")
        f.write(f"- Height Range: {network_metrics['min_height']:.0f} - {network_metrics['max_height']:.0f}\n")

        # Update block-rate tracking and emit derived metrics.
        max_h = int(network_metrics.get('max_height', 0))
        now_sim = time.time()  # Shadow intercepts; this is sim seconds
        self.height_history.append((now_sim, max_h))
        # Keep only the last hour of sim time
        cutoff = now_sim - 3600
        self.height_history = [(t, h) for (t, h) in self.height_history if t >= cutoff]
        if max_h > self.last_known_max_height:
            self.last_height_change_time = now_sim
            self.last_known_max_height = max_h

        if len(self.height_history) >= 2:
            oldest_t, oldest_h = self.height_history[0]
            span = now_sim - oldest_t
            grew = max_h - oldest_h
            if span >= 60 and grew >= 0:
                rate_per_min = grew / (span / 60.0)
                f.write(f"- Recent Block Rate: {grew} blocks in last "
                        f"{span/60:.0f} min ({rate_per_min:.2f}/min, target 0.5/min)\n")
        if self.last_height_change_time is not None:
            since = now_sim - self.last_height_change_time
            if since >= 0:
                f.write(f"- Time Since Last Block: {since:.0f}s ({since/60:.1f} min)\n")

        # Show difficulty
        difficulty = network_metrics.get('network_difficulty', 0)
        if difficulty > 0:
            f.write(f"- Network Difficulty: {difficulty:,}\n")

        # Show total mining weight instead of hashrate
        total_weight = network_metrics.get('total_mining_weight', 0)
        if total_weight > 0:
            f.write(f"- Total Mining Weight: {total_weight}\n")

        f.write(f"- Total Connections: {network_metrics['total_connections']}\n\n")

    def _check_alerts(self, network_metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Check for alert conditions in the network metrics.

        Args:
            network_metrics: Dictionary containing network health metrics

        Returns:
            List of alert dictionaries
        """
        return check_alerts(network_metrics)

    def _write_alerts(self, f, alerts: List[Dict[str, Any]]):
        """Write alerts to the status file."""
        write_alerts(f, alerts)

    def _get_simulation_time(self) -> str:
        """
        Get the current simulation time.

        Returns:
            Formatted simulation time string
        """
        # Shadow intercepts datetime.now() to return simulated time
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")

    def _store_historical_data(self, node_data: Dict[str, Any], network_metrics: Dict[str, Any]):
        """
        Append this cycle to monitoring/history.jsonl and fold it into the
        running summary state.

        Args:
            node_data: Dictionary containing data from all nodes
            network_metrics: Dictionary containing network health metrics
        """
        try:
            historical_entry = {
                "timestamp": time.time(),
                "cycle": self.cycle_count,
                "simulation_time": self._get_simulation_time(),
                "node_data": node_data,
                "network_metrics": network_metrics
            }

            self._record_history_cycle(historical_entry)
            self._append_history(historical_entry)

            # Update final report periodically (every poll_interval)
            if self.cycle_count == 1 or (time.time() - getattr(self, '_last_report_update', 0)) >= self.poll_interval:
                self._update_final_report()
                self._last_report_update = time.time()
                self.logger.info(f"Updated final report at cycle {self.cycle_count}")

        except Exception as e:
            self.logger.error(f"Failed to store historical data: {e}")

    def _record_history_cycle(self, entry: Dict[str, Any]):
        """Fold one cycle into what the summary and later cycles need."""
        metrics = entry.get("network_metrics", {})
        if self.history_first_timestamp is None:
            self.history_first_timestamp = entry["timestamp"]
        self.history_cycles += 1
        if metrics.get("total_nodes", 0) > 0:
            self.history_judged_cycles += 1
            self.history_sync_sum += metrics.get("sync_percentage", 0)
        self.history_max_height = max(self.history_max_height, metrics.get("max_height", 0))
        self.history_alert_count += count_alert_conditions(metrics)
        self.history_last = {"simulation_time": entry.get("simulation_time"),
                             "cycle": entry.get("cycle"),
                             "network_metrics": metrics}
        # Did blocks reach nodes beyond their producer? The latest cycle with a
        # usable reading decides: no nodes polled says nothing, one node is
        # "n/a", two or more at a chain past genesis say whether two are synced.
        total = metrics.get("total_nodes", 0)
        if total == 1:
            self.history_propagated = "n/a"
        elif total >= 2 and metrics.get("max_height", 0) > 1:
            self.history_propagated = metrics.get("synced_nodes", 0) >= 2

    def _append_history(self, entry: Dict[str, Any]):
        """Append one JSON line for this cycle to monitoring/history.jsonl."""
        try:
            monitoring_dir = self.shared_dir / "monitoring"
            monitoring_dir.mkdir(exist_ok=True)
            with open(monitoring_dir / "history.jsonl", 'a') as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
                f.flush()
        except Exception as e:
            self.logger.error(f"Failed to append to history.jsonl: {e}")

    def _write_final_report(self, status: str, time_key: str):
        """Write monitoring/final_report.json (no per-cycle history; that is in
        history.jsonl) through a temp file, so a stop never leaves it truncated."""
        monitoring_dir = self.shared_dir / "monitoring"
        monitoring_dir.mkdir(exist_ok=True)

        # Convert sets to lists for JSON serialization
        tx_stats_copy = self.transaction_stats.copy()
        tx_stats_copy["unique_tx_hashes"] = list(self.transaction_stats["unique_tx_hashes"])
        tx_stats_copy["included_txs"] = list(self.transaction_stats["included_txs"])

        final_report = {
            "agent_id": self.agent_id,
            "start_time": self.history_first_timestamp if self.history_first_timestamp is not None else time.time(),
            time_key: time.time(),
            "total_cycles": self.cycle_count,
            "transaction_stats": tx_stats_copy,
            "summary": self._generate_summary(),
            "status": status
        }

        report_file = monitoring_dir / "final_report.json"
        write_json_atomic(report_file, final_report)
        return report_file

    def _update_final_report(self):
        """Update the final report with current data."""
        try:
            self._write_final_report("running", "last_update")
            self.logger.debug(f"Updated final report after {self.history_cycles} cycles")

        except Exception as e:
            self.logger.error(f"Failed to update final report: {e}")

    def _cleanup_agent(self):
        """Clean up resources before shutdown."""
        self.logger.info("Cleaning up Simulation Monitor Agent")

        try:
            # Generate final report
            self._generate_final_report()

            self.rpc_cache.clear()

            # Write shutdown message to status file
            with open(self.status_file, 'a') as f:
                f.write(f"\n=== MoneroSim Simulation Monitor Stopped ===\n")
                f.write(f"Stopped: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (simulated time)\n")
                f.write(f"Total Cycles: {self.cycle_count}\n")
                f.write("=== End Monitor Session ===\n")
                f.flush()

        except Exception as e:
            self.logger.error(f"Error during cleanup: {e}")

    def _generate_final_report(self):
        """Generate a comprehensive final report."""
        try:
            report_file = self._write_final_report("completed", "end_time")
            self.logger.info(f"Generated final report: {report_file}")

        except Exception as e:
            self.logger.error(f"Failed to generate final report: {e}")

    # agent_health events (agents/base_agent.py record_health) that mean the agent is failing.
    HEALTH_FAILURE_EVENTS = ("setup_failed", "wallet_lost")

    def _agent_health(self) -> Dict[str, Any]:
        """Read the agent_health stream. A failure interval runs from a failure
        event to the next `recovered` (or to now). It counts only if the
        agent's own daemon was settled up during it (`daemon_settled_between`),
        so planned daemon downtime is not a failure. Returns the agents whose
        last interval is an open failure that counts (`failed`), the number of
        agents with any counting failure (`ever_failed`), and agents left in a
        failure that does not count (`failed_offline_by_design`). An absent
        stream (nothing failed, or an older run) gives zeros."""
        now = time.time() - SHADOW_EPOCH
        events: Dict[str, List[Any]] = {}
        try:
            for rec in load_records(self.shared_dir, "agent_health"):
                agent_id = rec.get("agent_id") or rec.get("writer_id")
                if agent_id:
                    events.setdefault(agent_id, []).append(
                        (rec.get("timestamp", 0.0) - SHADOW_EPOCH, rec.get("event")))
        except Exception as e:
            self.logger.error(f"Error reading agent_health records: {e}")
        windows_by_agent: Dict[str, Any] = {}
        if events:
            try:
                for a in self.discovery.get_agent_registry(force_refresh=True).get("agents", []):
                    windows_by_agent[a.get("id")] = a.get("daemon_online_windows")
            except Exception as e:
                self.logger.warning(f"No registry for agent health windows: {e}")
        failed, by_design, ever_failed = [], [], 0
        for agent_id, evs in events.items():
            windows = windows_by_agent.get(agent_id)
            start = None   # start of the open failure interval
            counted = False
            open_counts = False
            for t, ev in evs:
                if ev in self.HEALTH_FAILURE_EVENTS:
                    if start is None:
                        start = t
                elif ev == "recovered" and start is not None:
                    counted |= daemon_settled_between(windows, start, t)
                    start = None
            if start is not None:
                open_counts = daemon_settled_between(windows, start, now)
                counted |= open_counts
                (failed if open_counts else by_design).append(agent_id)
            ever_failed += counted
        return {"failed": sorted(failed), "ever_failed": ever_failed,
                "failed_offline_by_design": sorted(by_design)}

    def _generate_summary(self) -> Dict[str, Any]:
        """Generate a summary of the monitoring session."""
        if not self.history_cycles:
            return {}

        # Whether the transaction criteria apply to this run at all.
        tx_workload_expected = self._tx_workload_expected()
        health = self._agent_health()

        summary = {
            "total_nodes": 0,
            "avg_sync_percentage": 0,
            "max_height": 0,
            "alert_count": 0,
            # Add comprehensive transaction statistics
            "total_blocks_mined": self.transaction_stats["blocks_mined"],
            "total_transactions_created": self.transaction_stats["total_created"],
            "total_transactions_in_blocks": self.transaction_stats["total_in_blocks"],
            "wallets_with_balance": len(self.transaction_stats["nodes_with_balance"]),
            # Agents whose last agent_health event is a failure (setup_failed /
            # wallet_lost), and agents that had any failure event.
            "agents_failed_count": len(health["failed"]),
            "agents_failed": health["failed"],
            # Left in a failure while their own daemon was offline by design (or
            # within HEALTH_RECOVERY_ALLOWANCE_S of its return): not counted.
            "agents_failed_offline_by_design": health["failed_offline_by_design"],
            "agents_with_failure_events": health["ever_failed"],
            # Locally added blocks that are not on the main chain, per miner.
            "orphaned_blocks_by_miner": {a: self.orphaned_blocks_by_agent.get(a, 0)
                                         for a in sorted(self.local_blocks)},
            # Criteria are TRI-STATE: True / False / "n/a".
            # "n/a" means the criterion cannot apply to this run (e.g. transaction
            # checks on a config with no transaction workload). It is NOT a pass:
            # consumers must exclude "n/a" before computing an overall verdict.
            "success_criteria": {
                "blocks_created": self.transaction_stats["blocks_mined"] > 0,
                # Renamed from "blocks_propagated" (2026-09-20): this counts nodes
                # observed holding a balance, which is wallet funding, not block
                # propagation. The real check is "actual_blocks_propagated" below.
                # The old key is deliberately NOT reused, so a consumer reading
                # "blocks_propagated" fails loudly instead of silently comparing
                # funded-node counts against propagation results.
                "nodes_funded": len(self.transaction_stats["nodes_with_balance"]) > 0,
                "actual_blocks_propagated": self._actual_blocks_propagated(),
                "transactions_created_broadcast": (
                    self.transaction_stats["total_created"] > 0
                    if tx_workload_expected else "n/a"
                ),
                "transactions_in_blocks": (
                    self.transaction_stats["total_in_blocks"] > 0
                    if tx_workload_expected else "n/a"
                ),
                # No agent ended the run in a failure state (absent stream: pass).
                "agents_healthy": not health["failed"],
            }
        }

        last = self.history_last
        last_metrics = last.get("network_metrics", {})
        summary["total_nodes"] = last_metrics.get("total_nodes", 0)
        summary["responding_nodes"] = last_metrics.get("responding_nodes", summary["total_nodes"])
        summary["non_responding_nodes"] = last_metrics.get("non_responding_nodes", [])
        summary["offline_by_design_nodes"] = last_metrics.get("offline_by_design_nodes", [])
        # Every figure here is as of the last completed poll, not of the
        # end of the run; say when that was (simulated time).
        summary["last_poll_sim_time"] = last.get("simulation_time")
        summary["last_poll_cycle"] = last.get("cycle")
        if self.history_judged_cycles:
            summary["avg_sync_percentage"] = self.history_sync_sum / self.history_judged_cycles
        summary["max_height"] = self.history_max_height
        summary["alert_count"] = self.history_alert_count

        return summary

    @staticmethod
    def create_argument_parser() -> argparse.ArgumentParser:
        """Create argument parser for the simulation monitor agent."""
        parser = BaseAgent.create_argument_parser(
            description="MoneroSim Simulation Monitor Agent",
            default_shared_dir=DEFAULT_SHARED_DIR
        )

        parser.add_argument('--poll-interval', type=int, default=300,
                          help='Polling interval in seconds (default: 300)')
        parser.add_argument('--output-dir', type=str, default=None,
                          help='Shadow output directory for daemon log discovery')
        parser.add_argument('--status-file', type=str,
                          default='monerosim_monitor.log',
                          help='Path to the real-time status file')
        parser.add_argument('--enable-alerts', action='store_true', default=False,
                          help='Enable alert generation. Default off; the '
                               'orchestrator passes this flag when the '
                               'enable_alerts config attribute is true, so that '
                               'attribute actually controls alerting.')
        parser.add_argument('--detailed-logging', action='store_true', default=False,
                          help='Enable detailed logging')
        parser.add_argument('--stop-time', type=float, default=None,
                          help='Simulation stop time in seconds since simulation '
                               'start. One last poll runs shortly before it and '
                               'writes the final report (status "completed"); '
                               'Shadow stops the process without running cleanup.')

        return parser


def main():
    """Main entry point for the simulation monitor agent."""

    parser = SimulationMonitorAgent.create_argument_parser()
    args = parser.parse_args()

    try:
        # Create and run the agent
        agent = SimulationMonitorAgent(
            agent_id=args.id,
            shared_dir=args.shared_dir,
            daemon_rpc_port=args.daemon_rpc_port,
            wallet_rpc_port=args.wallet_rpc_port,
            p2p_port=args.p2p_port,
            rpc_host=args.rpc_host,
            log_level=args.log_level,
            attributes=args.attributes,
            poll_interval=args.poll_interval,
            output_dir=args.output_dir,
            status_file=args.status_file,
            enable_alerts=args.enable_alerts,
            detailed_logging=args.detailed_logging,
            stop_time=args.stop_time
        )

        agent.run()

    except KeyboardInterrupt:
        print("\nReceived keyboard interrupt, shutting down...")
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
