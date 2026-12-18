import os
import re
from collections import defaultdict
from pathlib import Path
import json
from typing import Dict, Set, Tuple, List
import concurrent.futures
import threading
from datetime import datetime
import sys

# Add parent directory to path for imports
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents.shared_records import iter_records
from agents.simulation_monitor.log_parser import is_local_block_thread
from scripts.daemon_output import _LOG_PATTERNS, _oldest_first, daemon_hosts, daemon_log_files, open_text
from scripts.monero_verification import log_info
from scripts.run_dirs import RunDirNotFound, announce, daemon_log_dir, resolve_run_dir

# Define data structures
Block = Tuple[int, str]  # (height, hash)

# Constants
DEFAULT_MAX_WORKERS = 4
TIMESTAMP_PATTERN = r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}.\d{3}\s*'


def parse_log_file(file_paths) -> Dict[str, List]:
    """
    Parse one daemon's log for Monero events: a path, or its pieces oldest
    first (rotated and .gz pieces are read as one continuous log).
    Normalizes lines by stripping timestamp and normalizing spaces.
    Returns dict with keys: 'blocks_received', 'blocks_mined', 'tx_received', 'tx_included', 'tx_in_pool'
    Each value is a list of relevant tuples or dicts.

    A block the node produced itself is added on an [RPC...] thread (generateblocks,
    submit_block) or, in native mining, on its [miner N] thread; one it received is
    added on a [P2P...] thread (agents.simulation_monitor.log_parser.is_local_block_thread). Genesis (height 0,
    added on the main thread) is nobody's.
    """
    events = defaultdict(list)
    if isinstance(file_paths, (str, os.PathLike)):
        file_paths = [file_paths]

    lines = []
    try:
        for file_path in file_paths:
            with open_text(Path(file_path)) as f:
                lines.extend(f.readlines())
    except Exception as e:
        log_info("analyze_success_criteria", f"Error reading file {file_paths}: {e}")
        return dict(events)

    normalized_lines = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        # Strip timestamp prefix
        line = re.sub(TIMESTAMP_PATTERN, '', line)
        # Normalize multiple spaces/tabs to single space
        line = re.sub(r'\s+', ' ', line).strip()
        normalized_lines.append(line)

    last_height = 0
    for i, line in enumerate(normalized_lines):
        # Block mined (native mining)
        mined_match = re.search(r'mined new block.*height=(\d+).*hash=([0-9a-f]{64})', line, re.IGNORECASE)
        if mined_match:
            height, block_hash = int(mined_match.group(1)), mined_match.group(2)
            events['blocks_mined'].append((height, block_hash))
            last_height = height
            continue

        # Block generated via generateblocks RPC
        gen_match = re.search(r'Block generated successfully via generateblocks height=(\d+) hash=([0-9a-f]{64})', line)
        if gen_match:
            height, block_hash = int(gen_match.group(1)), gen_match.group(2)
            events['blocks_mined'].append((height, block_hash))
            last_height = height
            continue

        # Block received/propagated
        received_match = re.search(r'Received NOTIFY_NEW_FLUFFY_BLOCK <([0-9a-f]{64})> \(height (\d+),', line, re.IGNORECASE)
        if received_match:
            block_hash, height = received_match.group(1), int(received_match.group(2))
            events['blocks_received'].append((height, block_hash))
            last_height = height
            continue

        # Block added (+++++ BLOCK SUCCESSFULLY ADDED)
        if '+++++ BLOCK SUCCESSFULLY ADDED' in line:
            if i + 1 < len(normalized_lines):
                next_line = normalized_lines[i + 1]
                id_match = re.search(r'id: <([0-9a-f]{64})>', next_line, re.IGNORECASE)
                if id_match:
                    block_hash = id_match.group(1)
                    # Extract height from nearby lines
                    height = last_height
                    for j in range(i, min(i + 5, len(normalized_lines))):
                        height_match = re.search(r'HEIGHT (\d+)', normalized_lines[j], re.IGNORECASE)
                        if height_match:
                            height = int(height_match.group(1))
                            break
                    if height > 0:
                        tag = re.match(r'\[([^\]]+)\]', line)
                        local = bool(tag) and is_local_block_thread(tag.group(1))
                        kind = 'blocks_mined' if local else 'blocks_received'
                        events[kind].append((height, block_hash))
                    last_height = height
            continue

        # Transaction added to pool (could be local or received - used for pool tracking)
        tx_pool_match = re.search(r'Transaction added to pool: txid <([0-9a-f]{64})>', line, re.IGNORECASE)
        if tx_pool_match:
            tx_hash = tx_pool_match.group(1)
            events['tx_in_pool'].append(tx_hash)
            continue

        # Transaction received (NOTIFY_NEW_TRANSACTIONS)
        tx_notify_match = re.search(r'Received NOTIFY_NEW_TRANSACTIONS \((\d+) txes\)', line, re.IGNORECASE)
        if tx_notify_match:
            # Look for txid in nearby lines (within 5 lines before/after)
            for j in range(max(0, i-5), min(len(normalized_lines), i+6)):
                if j != i:
                    nearby_match = re.search(r'txid <([0-9a-f]{64})>', normalized_lines[j], re.IGNORECASE)
                    if nearby_match:
                        tx_hash = nearby_match.group(1)
                        events['tx_received'].append(tx_hash)
                        break
            continue

        # Transaction inclusion
        include_match = re.search(r'Including transaction <([0-9a-f]{64})>', line, re.IGNORECASE)
        if include_match:
            tx_hash = include_match.group(1)
            events['tx_included'].append((tx_hash, last_height))
            continue

    return dict(events)


def get_wall_clock_time(shadow_data_dir: Path) -> Dict:
    """
    Calculate wall clock time for the simulation by comparing file timestamps.
    Returns dict with start_time, end_time, elapsed_seconds, and formatted duration.
    """
    result = {
        'start_time': None,
        'end_time': None,
        'elapsed_seconds': None,
        'formatted_duration': None
    }

    # Start time: processed-config.yaml creation (written at simulation start)
    processed_config = shadow_data_dir / 'processed-config.yaml'
    # End time: sim-stats.json modification (written at simulation end)
    sim_stats = shadow_data_dir / 'sim-stats.json'

    try:
        if processed_config.exists() and sim_stats.exists():
            start_stat = processed_config.stat()
            end_stat = sim_stats.stat()

            # Use birth time if available, otherwise modify time
            start_time = start_stat.st_birthtime if hasattr(start_stat, 'st_birthtime') else start_stat.st_mtime
            end_time = end_stat.st_mtime

            result['start_time'] = datetime.fromtimestamp(start_time).strftime("%Y-%m-%d %H:%M:%S")
            result['end_time'] = datetime.fromtimestamp(end_time).strftime("%Y-%m-%d %H:%M:%S")
            result['elapsed_seconds'] = end_time - start_time

            # Format duration as HH:MM:SS
            elapsed = int(result['elapsed_seconds'])
            hours, remainder = divmod(elapsed, 3600)
            minutes, seconds = divmod(remainder, 60)
            if hours > 0:
                result['formatted_duration'] = f"{hours}h {minutes}m {seconds}s"
            elif minutes > 0:
                result['formatted_duration'] = f"{minutes}m {seconds}s"
            else:
                result['formatted_duration'] = f"{seconds}s"
    except Exception as e:
        log_info("get_wall_clock_time", f"Error getting wall clock time: {e}")

    return result


def resolve_run_paths(run_dir: Path) -> Tuple[Path, Path, Path]:
    """(log_dir, shadow_data_dir, out_dir) for a run directory.

    log_dir: <run>/daemon_logs (archived) > live /tmp namespace from
    shadow_output/run_env.sh (while the run is live) > shadow.data/hosts.
    All analysis outputs go under <run>/analysis_output/ so concurrent runs
    never write into the checkout root.
    """
    log_dir = daemon_log_dir(run_dir) or (run_dir / 'shadow.data' / 'hosts')
    return log_dir, run_dir / 'shadow.data', run_dir / 'analysis_output'


def find_host_logs(log_path: Path, run_dir: Path = None) -> Dict[str, List[Path]]:
    """{host: its daemon log files, oldest first}. With run_dir, the shared
    daemon_output lookup (daemon_logs/, the live namespace, or the pre-2026-11
    monerod*.stdout files); otherwise log_path/monero-<host>/bitmonero.log*,
    .gz and rotated pieces included."""
    if run_dir is not None:
        return {h: _oldest_first(daemon_log_files(run_dir, h)) for h in daemon_hosts(run_dir, '*')}
    found = {}
    for d in sorted(log_path.glob('monero-*')):
        files = [f for pat in _LOG_PATTERNS for f in d.glob(pat)]
        if files:
            found[d.name[len('monero-'):]] = _oldest_first(files)
    return found


def load_created_txs(registry_dir) -> Dict[str, Set[str]]:
    """{sender: tx hashes} from the run's transaction ledger: the per-writer
    transactions/*.jsonl, else the materialized transactions.json. None when the
    run has neither (no ledger is not the same as no transactions)."""
    if registry_dir is None:
        return None
    registry_dir = Path(registry_dir)
    records = list(iter_records(registry_dir, 'transactions'))
    legacy = registry_dir / 'transactions.json'
    if not records and legacy.is_file():
        records = json.loads(legacy.read_text())
    elif not records and not (registry_dir / 'transactions').is_dir():
        return None
    created = defaultdict(set)
    for r in records:
        hashes = r.get('tx_hashes') or ([r['tx_hash']] if r.get('tx_hash') else [])
        created[r.get('sender_id', 'unknown')].update(hashes)
    return dict(created)


def analyze_simulation(log_dir=None, max_workers=DEFAULT_MAX_WORKERS, shadow_data_dir=None,
                       registry_dir=None, run_dir=None) -> Dict:
    """
    Analyze all host logs in the directory using multi-threading.
    Returns aggregated data and success report.
    If log_dir is None, auto-detects logs from the daemon data base dir
    ({MONEROSIM_DAEMON_DATA_DIR:-/tmp}/monero-*; run_sim.sh namespaces the
    base per run) or shadow.data/hosts/.
    registry_dir: the run's transaction_registry/ (or live shared dir), the
    source of "transactions created". run_dir: read each host's logs through
    scripts.daemon_output (needed for pre-2026-11 stdout archives).
    """
    if log_dir is None:
        # Auto-detect: try the daemon data base first (live run), then
        # shadow.data/hosts (legacy)
        daemon_base = Path(os.environ.get("MONEROSIM_DAEMON_DATA_DIR", "/tmp"))
        tmp_logs = list(daemon_base.glob("monero-*/bitmonero.log"))
        if tmp_logs:
            log_path = daemon_base
        else:
            workspace = Path('.')
            current_shadow_path = workspace / 'shadow.data' / 'hosts'
            if current_shadow_path.exists():
                log_path = current_shadow_path
            else:
                raise ValueError(
                    f"No daemon logs found in {daemon_base}/monero-* or shadow.data/hosts/")
    else:
        log_path = Path(log_dir)
        # Handle legacy shadow.data path
        if log_path.name == 'shadow.data' and (log_path / 'hosts').exists():
            log_path = log_path / 'hosts'
        if not log_path.exists():
            raise ValueError(f"Log directory {log_dir} not found.")

    log_info("analyze_simulation", f"Using log directory: {log_path}")

    node_data = {}
    all_blocks_mined = set()
    all_blocks_received = defaultdict(set)
    all_txs_received = defaultdict(set)
    all_txs_included = defaultdict(set)  # tx_hash -> set of heights

    host_logs = find_host_logs(log_path, Path(run_dir) if run_dir else None)
    if not host_logs:
        raise ValueError(f"No daemon logs found under {log_path}")
    log_files_to_process = list(host_logs.items())

    # Process log files in parallel
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all tasks
        future_to_file = {
            executor.submit(parse_log_file, log_file): (host_name, log_file)
            for host_name, log_file in log_files_to_process
        }

        # Process results as they complete
        host_events = defaultdict(lambda: {'blocks_mined': set(), 'blocks_received': set(),
                                        'tx_created': set(), 'tx_received': set(), 'tx_included': {}})

        for future in concurrent.futures.as_completed(future_to_file):
            host_name, log_file = future_to_file[future]
            try:
                events = future.result()

                # Aggregate for this host
                host_events[host_name]['blocks_mined'].update(events.get('blocks_mined', []))
                host_events[host_name]['blocks_received'].update(events.get('blocks_received', []))
                host_events[host_name]['tx_received'].update(events.get('tx_received', []))
                for tx_h, height in events.get('tx_included', []):
                    if tx_h not in host_events[host_name]['tx_included']:
                        host_events[host_name]['tx_included'][tx_h] = set()
                    host_events[host_name]['tx_included'][tx_h].add(height)

            except Exception as exc:
                print(f'Error processing {log_file}: {exc}')

    # Transactions created: the run's ledger, not any agent's stdout
    created_by = load_created_txs(registry_dir)
    all_txs_created = set().union(*created_by.values()) if created_by else set()
    for sender, hashes in (created_by or {}).items():
        if sender in host_events:
            host_events[sender]['tx_created'] = set(hashes)

    # Global aggregation
    for host_name, events in host_events.items():
        all_blocks_mined.update(events['blocks_mined'])
        all_blocks_received[host_name] = events['blocks_received']
        all_txs_received[host_name] = events['tx_received']
        for tx_h, heights in events['tx_included'].items():
            all_txs_included[tx_h].update(heights)

        node_data[host_name] = events

    # Get wall clock time
    # Shadow metadata (processed-config.yaml, sim-stats.json) lives in the
    # run's shadow.data/; derive it from log_path only for legacy calls.
    if shadow_data_dir is None:
        shadow_data_dir = Path('shadow.data')
        if log_path.name == 'hosts' and log_path.parent.name == 'shadow.data':
            shadow_data_dir = log_path.parent
    wall_clock = get_wall_clock_time(Path(shadow_data_dir))

    # Verify success criteria
    report = {
        'num_nodes': len(node_data),
        'total_blocks_mined': len(all_blocks_mined),
        'blocks_mined_by_node': {h: len(e['blocks_mined']) for h, e in sorted(node_data.items())
                                 if e['blocks_mined']},
        'total_txs_created': len(all_txs_created),
        'total_txs_included': len(all_txs_included),
        'wall_clock_time': wall_clock,
        'criteria': {}
    }

    # 1. Blocks created: At least one block mined
    blocks_created = len(all_blocks_mined) > 0
    report['criteria']['blocks_created'] = {
        'success': blocks_created,
        'details': f"{len(all_blocks_mined)} blocks mined" if blocks_created else "No blocks mined"
    }

    # 2. Blocks propagated: Blocks are propagated to all user nodes
    user_blocks_received = {node: received for node, received in all_blocks_received.items() if node.startswith('user')}
    blocks_propagated = blocks_created and all(len(received) > 0 for received in user_blocks_received.values())
    report['criteria']['blocks_propagated'] = {
        'success': blocks_propagated,
        'details': f"{len(user_blocks_received)} user nodes received blocks" if blocks_propagated else "Not all user nodes received blocks"
    }

    # 3. Transactions created and broadcast: Transactions are created and broadcast to all user nodes
    txs_created_broadcast = len(all_txs_created) > 0
    user_txs_received = {node: received for node, received in all_txs_received.items() if node.startswith('user')}
    has_user_nodes = len(user_txs_received) > 0
    txs_propagated = txs_created_broadcast and all(len(received) > 0 for received in user_txs_received.values())
    if has_user_nodes:
        tx_broadcast_success = txs_created_broadcast and txs_propagated
        tx_broadcast_details = (f"{len(all_txs_created)} transactions created and propagated to {len(user_txs_received)} user nodes"
                                if tx_broadcast_success else "Transactions not properly created or propagated")
        if created_by is None:
            tx_broadcast_details = "No transaction ledger found (transaction_registry/transactions); cannot count created transactions"
    else:
        # No user nodes — no transactions expected
        tx_broadcast_success = True
        tx_broadcast_details = "No user nodes — transaction check skipped"
    report['criteria']['transactions_created_broadcast'] = {
        'success': tx_broadcast_success,
        'details': tx_broadcast_details
    }

    # 4. Transactions in blocks: All created txs are included in some block
    included_txs = set(all_txs_included.keys())
    txs_in_blocks = True  # True if no txs created
    if txs_created_broadcast:
        if not all_txs_created.issubset(included_txs):
            txs_in_blocks = False
    report['criteria']['transactions_in_blocks'] = {
        'success': txs_in_blocks,
        'details': f"{len(included_txs)}/{len(all_txs_created)} transactions included in blocks" if txs_created_broadcast else "No transactions created"
    }

    # Overall success
    overall_success = all(crit['success'] for crit in report['criteria'].values())
    report['overall_success'] = overall_success

    return {'node_data': node_data, 'report': report}


def generate_determinism_fingerprint(node_data: Dict, report: Dict) -> Dict:
    """
    Generate a determinism fingerprint that captures structural simulation behavior
    while ignoring non-deterministic elements like block/transaction hashes.

    This fingerprint can be compared across runs to verify determinism.
    """
    # Wall-clock time is metadata: it differs between any two runs, so it stays
    # out of the compared fields (compare_determinism.py skips 'metadata').
    wall_clock = report.get('wall_clock_time', {})

    fingerprint = {
        'version': 1,  # Fingerprint format version
        'summary': {
            'num_nodes': report['num_nodes'],
            'total_blocks_mined': report['total_blocks_mined'],
            'total_txs_created': report['total_txs_created'],
            'total_txs_included': report['total_txs_included'],
        },
        'metadata': {
            'wall_clock_seconds': wall_clock.get('elapsed_seconds'),
            'wall_clock_formatted': wall_clock.get('formatted_duration'),
        },
        'block_heights': {
            'mined': [],      # List of heights where blocks were mined
            'max_height': 0,  # Maximum block height achieved
        },
        'per_node_counts': {},  # Per-node event counts (sorted by node name)
        'propagation': {
            'blocks_propagated_to_all_users': report['criteria']['blocks_propagated']['success'],
            'txs_propagated_to_all_users': report['criteria']['transactions_created_broadcast']['success'],
        },
        'success_criteria': {
            criterion: data['success']
            for criterion, data in report['criteria'].items()
        },
        'overall_success': report['overall_success'],
    }

    # Extract block heights (ignoring hashes)
    all_heights_mined = set()
    all_heights_received = set()

    for node_name, events in sorted(node_data.items()):
        # Count events per node
        blocks_mined = events.get('blocks_mined', set())
        blocks_received = events.get('blocks_received', set())
        txs_created = events.get('tx_created', set())
        txs_received = events.get('tx_received', set())
        txs_included = events.get('tx_included', {})

        # Extract heights from block tuples (height, hash)
        mined_heights = [h for h, _ in blocks_mined] if blocks_mined else []
        received_heights = [h for h, _ in blocks_received] if blocks_received else []

        all_heights_mined.update(mined_heights)
        all_heights_received.update(received_heights)

        fingerprint['per_node_counts'][node_name] = {
            'blocks_mined': len(blocks_mined),
            'blocks_received': len(blocks_received),
            'txs_created': len(txs_created),
            'txs_received': len(txs_received),
            'txs_included': len(txs_included),
            'mined_heights': sorted(mined_heights),
            'max_height_seen': max(mined_heights + received_heights) if (mined_heights or received_heights) else 0,
        }

    # Aggregate block height info
    fingerprint['block_heights']['mined'] = sorted(all_heights_mined)
    fingerprint['block_heights']['max_height'] = max(all_heights_mined | all_heights_received) if (all_heights_mined or all_heights_received) else 0

    return fingerprint


def save_determinism_fingerprint(fingerprint: Dict, filename: str = None) -> str:
    """
    Save the determinism fingerprint to a JSON file.
    """
    if filename is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"determinism_fingerprint_{timestamp}.json"

    with open(filename, 'w') as f:
        json.dump(fingerprint, f, indent=2, sort_keys=True)

    print(f"Determinism fingerprint saved to: {filename}")
    return filename


def generate_summary_report(report: Dict) -> str:
    """
    Generate a clean summary report with less granular data.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    summary = []
    summary.append("Monerosim Simulation Success Analysis Report")
    summary.append("=" * 50)
    summary.append(f"Generated: {timestamp}")
    summary.append("")

    # Basic statistics
    summary.append("Simulation Overview:")
    summary.append(f"  Number of nodes analyzed: {report['num_nodes']}")
    summary.append(f"  Total blocks mined: {report['total_blocks_mined']}")
    for node, n in report.get('blocks_mined_by_node', {}).items():
        summary.append(f"    {node}: {n}")
    summary.append(f"  Total unique transactions created: {report['total_txs_created']}")
    summary.append(f"  Total transactions included in blocks: {report['total_txs_included']}")

    # Wall clock time
    wall_clock = report.get('wall_clock_time', {})
    if wall_clock.get('formatted_duration'):
        summary.append(f"  Wall clock time: {wall_clock['formatted_duration']}")
        if wall_clock.get('start_time') and wall_clock.get('end_time'):
            summary.append(f"    Started: {wall_clock['start_time']}")
            summary.append(f"    Ended:   {wall_clock['end_time']}")
    summary.append("")

    # Success criteria
    summary.append("Success Criteria Results:")
    summary.append("")

    for criterion, data in report['criteria'].items():
        status = "PASS" if data['success'] else "FAIL"
        summary.append(f"  • {criterion.replace('_', ' ').title()}: {status}")
        summary.append(f"    {data['details']}")
        summary.append("")

    # Overall success
    summary.append("Overall Result:")
    overall_status = "SUCCESS" if report['overall_success'] else "FAILURE"
    summary.append(f"  {overall_status}")
    summary.append("")

    # Recommendations
    if not report['overall_success']:
        summary.append("Recommendations:")
        summary.append("  • Check network connectivity between nodes")
        summary.append("  • Verify mining configuration")
        summary.append("  • Ensure transaction broadcasting is working")
        summary.append("  • Check block propagation timing")

    return "\n".join(summary)


def save_summary_report(report: Dict, filename: str = None):
    """
    Save the summary report to a file.
    """
    if filename is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"simulation_summary_report_{timestamp}.txt"

    summary = generate_summary_report(report)

    with open(filename, 'w') as f:
        f.write(summary)

    print(f"Summary report saved to: {filename}")
    return filename


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Analyze Monerosim simulation results')
    parser.add_argument('--fingerprint-only', action='store_true',
                       help='Only generate determinism fingerprint (for comparison)')
    parser.add_argument('--fingerprint-file', type=str, default=None,
                       help='Output filename for determinism fingerprint')
    parser.add_argument('--log-dir', type=str, default=None,
                       help='Path to daemon log directory (default: auto-detect from /tmp or shadow.data)')
    parser.add_argument('--run-dir', type=str, default=None,
                       help='Run directory (default: $MONEROSIM_RUN_DIR, else newest under archived_runs/). '
                            'Ignored when --log-dir is given.')
    parser.add_argument('--registry-dir', type=str, default=None,
                       help='Directory holding the transaction ledger (default: <run>/transaction_registry). '
                            'Needed with --log-dir, which names no run.')
    args = parser.parse_args()

    shadow_data_dir = None
    out_dir = Path('.')
    log_dir = args.log_dir
    run_dir = None
    registry_dir = args.registry_dir
    if log_dir is None:
        try:
            run_dir = resolve_run_dir(args.run_dir)
        except RunDirNotFound as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return {'success': False, 'error': str(e)}
        announce(run_dir)
        log_dir, shadow_data_dir, out_dir = resolve_run_paths(run_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        log_dir = str(log_dir)
        registry_dir = registry_dir or str(run_dir / 'transaction_registry')

    try:
        print("Starting simulation analysis with multi-threading support...")
        analysis = analyze_simulation(log_dir=log_dir, max_workers=DEFAULT_MAX_WORKERS,
                                      shadow_data_dir=shadow_data_dir, registry_dir=registry_dir,
                                      run_dir=run_dir)
        report = analysis['report']
        node_data = analysis['node_data']

        # Always generate determinism fingerprint
        fingerprint = generate_determinism_fingerprint(node_data, report)
        fingerprint_file = save_determinism_fingerprint(
            fingerprint, args.fingerprint_file or str(out_dir / f"determinism_fingerprint_{datetime.now():%Y%m%d_%H%M%S}.json"))

        if args.fingerprint_only:
            # Only output fingerprint for determinism comparison
            return {
                'success': True,
                'fingerprint_file': fingerprint_file,
                'overall_success': report['overall_success']
            }

        # Print clean summary to console
        summary = generate_summary_report(report)
        print("\n" + summary)

        # Save summary report to file
        summary_file = save_summary_report(
            report, str(out_dir / f"simulation_summary_report_{datetime.now():%Y%m%d_%H%M%S}.txt"))

        # Save detailed report to JSON (maintain existing functionality)
        report_json = out_dir / 'success_analysis_report.json'
        with open(report_json, 'w') as f:
            json.dump(analysis, f, indent=2, default=str)
        print(f"\nDetailed report saved to {report_json}")

        return {
            'success': True,
            'summary_file': summary_file,
            'detailed_file': str(report_json),
            'fingerprint_file': fingerprint_file,
            'overall_success': report['overall_success']
        }

    except Exception as e:
        print(f"Error during analysis: {e}")
        import traceback
        traceback.print_exc()
        return {'success': False, 'error': str(e)}


if __name__ == "__main__":
    result = main()
    if not result or not result.get('success') or not result.get('overall_success'):
        sys.exit(1)