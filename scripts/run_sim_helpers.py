"""
run_sim_helpers.py - Python helpers extracted from run_sim.sh.

run_sim.sh used to embed a dozen non-trivial `python3 -c "..."` heredocs for
YAML parsing, JSON parsing, math, and stats. Each was a separate subprocess
with implicit dependencies on PyYAML, json, statistics, etc., and none were
testable in isolation. This module collects the substantial heredocs behind
a single argparse subcommand CLI.

Each subcommand prints to stdout exactly what the original heredoc printed,
because run_sim.sh consumes the output via `$(...)` command substitution and
is sensitive to whitespace/format.

Usage (from run_sim.sh):
    python3 scripts/run_sim_helpers.py <subcommand> <args...>

Trivial heredocs (single-line `print(f'...')` formatters, simple max/min
arithmetic) are intentionally left inline in run_sim.sh — extracting them
adds subprocess and import overhead without a readability or testability
benefit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Iterable

from datetime import datetime, timezone
from pathlib import Path

# Run as a file, scripts/ is sys.path[0] and `scripts` would resolve to the
# editable install's checkout (the main one, even in a pinned worktree).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:  # imported as scripts.run_sim_helpers (tests)
    from scripts import run_dirs
except ImportError:  # invoked as `python3 scripts/run_sim_helpers.py`
    import run_dirs  # type: ignore


def _config_yaml():
    """The shared monerosim-config YAML module, imported on first use (it
    imports PyYAML; the help text must work without it)."""
    try:
        from scripts import monerosim_yaml
    except ImportError:  # invoked as `python3 scripts/run_sim_helpers.py`
        import monerosim_yaml  # type: ignore
    return monerosim_yaml


# ============================================================
# Helpers: ramdisk math
# ============================================================

NA_VALUES = ("n/a", "na", "not_applicable")


def criterion_mark(value) -> str:
    """Render a tri-state criterion value as PASS / FAIL / N/A."""
    if isinstance(value, str) and value.strip().lower() in NA_VALUES:
        return "N/A"
    return "PASS" if value else "FAIL"


def applicable_criteria(sc: dict) -> dict:
    """Drop criteria marked not-applicable.

    IMPORTANT: "n/a" is a truthy string, so a bare all(sc.values()) would count
    a skipped criterion as a pass. Always filter through this first.
    """
    return {
        k: v for k, v in sc.items()
        if not (isinstance(v, str) and v.strip().lower() in NA_VALUES)
    }


def criteria_verdict(sc: dict) -> str:
    """Overall verdict line, honest about skipped criteria."""
    applicable = applicable_criteria(sc)
    if not applicable:
        return "NO APPLICABLE CHECKS"
    if not all(applicable.values()):
        return "SOME CHECKS FAILED"
    return "ALL CHECKS PASSED" if len(applicable) == len(sc) else "ALL APPLICABLE CHECKS PASSED"


CRITERIA_LABELS = {
    "blocks_created": "Blocks created",
    "nodes_funded": "Nodes funded",
    "actual_blocks_propagated": "Blocks propagated (actual)",
    "transactions_created_broadcast": "Transactions broadcast",
    "transactions_in_blocks": "Transactions in blocks",
    # Reports written before 2026-12-20 have no such key; it is then not shown.
    "agents_healthy": "Agents healthy",
    # Legacy only: reports archived before 2026-09-20 carry "blocks_propagated",
    # which measured funded nodes rather than propagation. Kept so old runs still
    # render, under its original label so existing parsers keep matching. The
    # current monitor never emits this key.
    "blocks_propagated": "Blocks propagated",
}

def cmd_estimate_ramdisk_mb(args: argparse.Namespace) -> int:
    """Estimate ramdisk size (MB) needed for monerod LMDBs over the sim duration.

    Per-host: 100 MB base + 10 MB per simulated hour. Min 2 GB total.
    Replaces the heredoc in `estimate_ramdisk_mb()` of run_sim.sh.
    """
    total = args.total_monerods
    hours = args.sim_hours
    per_host = 100 + (10 * hours)
    est = max(2048, total * per_host)
    print(int(est))
    return 0


# ============================================================
# Helpers: YAML config parsing
# ============================================================
def cmd_general_key(args: argparse.Namespace) -> int:
    """Print general.<key> from a config YAML, else --default, else empty."""
    with open(args.config) as f:
        cfg = _config_yaml().load(f)
    value = (cfg.get('general') or {}).get(args.key)
    print(args.default if value is None else value)
    return 0


_ROTATION_WARNING = (
    'general.daemon_defaults.max-log-file-size is not 0: monerod rotates bitmonero.log '
    'at 100 MB and deletes old pieces, and only bitmonero.log is archived, so with '
    'daemon stdout discarded early log lines are lost. Set max-log-file-size: 0, or '
    'run with --daemon-stdout keep.')


def cmd_check_log_rotation(args: argparse.Namespace) -> int:
    """Print one warning line unless general.daemon_defaults max-log-file-size is 0."""
    with open(args.config) as f:
        cfg = _config_yaml().load(f) or {}
    defaults = (cfg.get('general') or {}).get('daemon_defaults') or {}
    if str(defaults.get('max-log-file-size')) != '0':
        print(_ROTATION_WARNING)
    return 0


def cmd_check_wrapped_binaries(args: argparse.Namespace) -> int:
    """Check the binary behind every `-quiet` wrapper process exists and is
    executable (Shadow only validates the wrapper). Exit 1 if any is not."""
    import shlex
    import yaml
    with open(args.shadow_config) as f:
        cfg = yaml.safe_load(f) or {}
    bad: dict[str, str] = {}
    for host, h in (cfg.get('hosts') or {}).items():
        for p in h.get('processes') or []:
            if not str(p.get('path', '')).endswith('-quiet'):
                continue
            argv = p.get('args')
            if isinstance(argv, str):
                argv = shlex.split(argv)
            binary = str(argv[0]) if argv else ''
            if binary not in bad and not (os.path.isfile(binary)
                                          and os.access(binary, os.X_OK)):
                bad[binary] = host
    for binary, host in bad.items():
        print(f'daemon binary not found or not executable: {binary} (host {host})')
    return 1 if bad else 0


_STOP_TIME_RE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*([hms]?)\s*$')


def parse_stop_time_hours(value) -> float:
    """'6h' -> 6.0, '90m' -> 1.5, '23400s' -> 6.5, bare number = seconds; else 0.0."""
    m = _STOP_TIME_RE.match(str(value if value is not None else ''))
    if not m:
        return 0.0
    n, unit = float(m.group(1)), m.group(2)
    if unit == 'h':
        return n
    if unit == 'm':
        return n / 60
    return n / 3600


# The generator binary of this checkout: `--summary` is the one counting rule
# (src/config/types.rs, summary_line). run_sim.sh's preflight reads it too.
GENERATOR_BIN = Path(__file__).resolve().parent.parent / 'target' / 'release' / 'monerosim'


def _generator_summary(config_path: str, generator: str) -> Optional[dict]:
    """Counts from `<generator> --config <path> --summary`, or None when the
    binary is missing, predates --summary or rejects the config."""
    try:
        r = subprocess.run([generator, '--config', config_path, '--summary'],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    # "<agents> <miners> <users> <relays> <seed hosts> <parallelism> <stop_time>"
    f = r.stdout.strip().splitlines()[-1].split(None, 6)
    try:
        total, miners, users, relays, fb_seeds, parallelism = (int(x) for x in f[:6])
    except ValueError:
        return None
    if len(f) < 7:
        return None
    return {
        'total': total, 'miners': miners, 'users': users, 'relays': relays,
        'fb_seeds': fb_seeds, 'parallelism': parallelism,
        'sim_hours': parse_stop_time_hours(f[6]),
    }


def config_counts(config_path: str, generator: Optional[str] = str(GENERATOR_BIN)) -> dict:
    """Agent counts + Shadow parallelism + sim hours of a config.

    Keys: total, miners, users, relays, fb_seeds, parallelism (0 = unset/auto),
    sim_hours (0.0 if stop_time is missing or unparseable).

    The counting rule is the generator's `--summary`, which run_sim.sh's
    preflight uses for a run's own estimate: the answer comes from `generator`
    when that binary answers, else (generator=None, no binary, an old one) from
    the Python port below. Keep the port equal to summary_line in
    src/config/types.rs; scripts/test_run_sim_helpers.py cross-checks them on
    shipped configs. The rules: total = the entries of `agents:` (the fallback
    seeds the generator adds are not among them, `metadata.agents` is ignored);
    miners = agents with a `hashrate`; users and relays by the `user-` and
    `relay-` id prefixes; seed hosts 6 (auto), the `monero-seed-` agents
    (custom) or 0 (off).
    """
    if generator:
        counts = _generator_summary(config_path, generator)
        if counts is not None:
            return counts
    with open(config_path) as f:
        cfg = _config_yaml().load(f) or {}
    general = cfg.get('general', {}) or {}
    agents = cfg.get('agents', {}) or {}
    miners = sum(1 for a in agents.values()
                 if isinstance(a, dict) and a.get('hashrate') is not None)
    fb_mode = (general.get('fallback_seeds') or 'auto').lower()
    if fb_mode == 'off':
        fb_seeds = 0
    elif fb_mode == 'custom':
        fb_seeds = sum(1 for a in agents if a.startswith('monero-seed-'))
    else:
        fb_seeds = 6
    try:
        parallelism = int(general.get('parallelism') or 0)
    except (TypeError, ValueError):
        parallelism = 0
    return {
        'total': len(agents), 'miners': miners,
        'users': sum(1 for a in agents if a.startswith('user-')),
        'relays': sum(1 for a in agents if a.startswith('relay-')),
        'fb_seeds': fb_seeds, 'parallelism': parallelism,
        'sim_hours': parse_stop_time_hours(general.get('stop_time', '')),
    }


# patches/series: the one ordered list of the patches built into monerod-sim.
# setup.sh and update.sh read it through scripts/patch_series.sh.
PATCH_SERIES = Path(__file__).resolve().parent.parent / 'patches' / 'series'


def read_patch_series(path: Path = PATCH_SERIES) -> list[dict]:
    """The series rows in apply order, each {path, owner, flags, summary}.

    Lines are TAB-separated; `flags` lists the daemon flags the patch adds
    ('--name', comma-separated in the file, '-' for none).
    """
    rows = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip() or line.startswith('#'):
            continue
        cols = line.split('\t')
        if len(cols) != 4:
            raise ValueError(f'{path}:{n}: expected 4 TAB-separated columns, got {len(cols)}')
        rel, owner, flags, summary = cols
        rows.append({'path': rel, 'owner': owner,
                     'flags': [] if flags == '-' else flags.split(','),
                     'summary': summary})
    return rows


_SIM_FLAG_OPTIONS: dict[str, str] | None = None


def sim_flag_options() -> dict[str, str]:
    """Options that only a patched monerod understands: every flag a series
    patch adds. Key = the daemon_options key a config sets; value = the string
    that must appear in `monerod --help`.

    Read from patches/series on first use, not at import: a missing or
    malformed series then breaks only the checks that need it, not every
    helper run_sim.sh calls (mem-sample, cpu-plan, write-summary-report, ...).
    """
    global _SIM_FLAG_OPTIONS
    if _SIM_FLAG_OPTIONS is None:
        _SIM_FLAG_OPTIONS = {flag[2:]: flag[2:]
                             for row in read_patch_series() for flag in row['flags']}
    return _SIM_FLAG_OPTIONS


def __getattr__(name: str):
    # `from scripts.run_sim_helpers import SIM_FLAG_OPTIONS` keeps working,
    # and still reads the series only when it is first asked for.
    if name == 'SIM_FLAG_OPTIONS':
        return sim_flag_options()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def sim_provenance_mismatch(binary: str, series: Path = PATCH_SERIES) -> str | None:
    """Why `binary` was not built from patches/series, or None when it was.

    setup.sh writes <binary>.provenance next to monerod-sim, one
    `patch_sha256:` line per patch in apply order. Compared by sha256 and
    order, not by path: a patch keeps its identity when it moves. The
    monerod-hf alias is a symlink, so the real binary's provenance is read.
    """
    prov = os.path.realpath(binary) + '.provenance'
    if not os.path.isfile(prov):
        return f'{prov} is missing (the binary was not built by setup.sh --sim-binary)'
    with open(prov) as f:
        recorded = [line.split(':', 1)[1].strip() for line in f if line.startswith('patch_sha256:')]
    root = Path(series).resolve().parent.parent
    rows = read_patch_series(series)
    expected = [hashlib.sha256((root / r['path']).read_bytes()).hexdigest() for r in rows]
    for i, (have, want) in enumerate(zip(recorded, expected)):
        if have != want:
            return (f"patch {i + 1} of patches/series ({rows[i]['path']}) has sha256 "
                    f"{want[:12]}, but {prov} records {have[:12]}")
    if len(recorded) != len(expected):
        return f'{prov} records {len(recorded)} patches; patches/series lists {len(expected)}'
    return None


# general.mining.mode: native drives miners through the sim-mining patch.
NATIVE_MINING_FLAG = 'sim-hash-interval-ms'
# Shorthand names setup.sh installs; naming one means the config expects the
# patched build to exist even if it sets no patched option itself.
PATCHED_DAEMON_NAMES = ('monerod-sim', 'monerod-hf')
DEFAULT_BIN_DIR = '.monerosim/bin'


def _resolve_daemon(daemon: str) -> tuple[str, bool]:
    """Map a config `daemon:` value to (path, explicit).

    Mirrors src/utils/binary.rs: a bare name is shorthand for
    ~/.monerosim/bin/<name>; anything containing a separator is a path the
    user chose deliberately. `explicit` drives how strictly the version pin is
    enforced -- a researcher pointing at their own build (a countermeasure
    patch, say) should not be blocked by our pin.
    """
    daemon = os.path.expanduser(daemon.strip())
    if os.sep in daemon:
        return os.path.abspath(daemon), True
    return os.path.join(os.path.expanduser('~'), DEFAULT_BIN_DIR, daemon), False


def daemon_capabilities(config_path: str) -> list[dict]:
    """Which binaries this config uses, and which patched flags each needs.

    The check has to follow the config rather than assume ~/.monerosim/bin:
    a config may point any agent at its own monerod by path, and that binary
    is the one whose capabilities actually matter. Returns one entry per
    distinct binary, each {path, explicit, flags, agents}, sorted by path.
    Binaries needing nothing are omitted so ordinary runs stay ungated.
    """
    with open(config_path) as f:
        cfg = _config_yaml().load(f) or {}
    general = cfg.get('general', {}) or {}
    defaults = general.get('daemon_defaults', {}) or {}
    mining = general.get('mining', {}) or {}
    native = str(mining.get('mode', '')).strip().lower() == 'native'

    found: dict[str, dict] = {}
    for name, spec in (cfg.get('agents', {}) or {}).items():
        if not isinstance(spec, dict):
            continue
        # Pure script agents run no daemon at all, so daemon_defaults never
        # reach them (src/agent/pure_scripts.rs: "a script but no daemon or
        # wallet"). Counting them made a monitor agent demand a patched build.
        if spec.get('script') and not spec.get('daemon') and not spec.get('wallet'):
            continue
        daemon = str(spec.get('daemon') or 'monerod')
        if 'cuprated' in os.path.basename(daemon):
            continue  # the cuprate pin gate owns those
        opts = dict(defaults)
        opts.update(spec.get('daemon_options', {}) or {})
        flags = {flag for key, flag in sim_flag_options().items() if key in opts}
        # Native mining REPLACES a miner's daemon with monerod-sim regardless of
        # what the config says (src/agent/user_agents.rs), so probe that binary
        # rather than the one the config names. "Miner" means exactly what the
        # orchestrator means: `hashrate` is set (review 2026-09-26: a name
        # prefix heuristic demanded the patched build for a relay called
        # miner-observer-001 and would miss a miner called honest-001).
        is_miner = 'hashrate' in spec
        if native and is_miner:
            flags.add(NATIVE_MINING_FLAG)
            # The orchestrator substitutes only when the config says exactly
            # `monerod` (or nothing); a miner that names another binary by
            # path or name runs THAT binary, so probe it (2026-09-26: the
            # probe checked ~/.monerosim/bin while a scratch smoke's miners
            # ran the explicit scratch build).
            if daemon == 'monerod':
                daemon = 'monerod-sim'
        named_patched = os.path.basename(daemon) in PATCHED_DAEMON_NAMES
        if not flags and not named_patched:
            continue
        path, explicit = _resolve_daemon(daemon)
        entry = found.setdefault(
            path, {'path': path, 'explicit': explicit, 'flags': set(), 'agents': []})
        entry['flags'] |= flags
        entry['agents'].append(name)
    return [
        {'path': e['path'], 'explicit': e['explicit'],
         'flags': sorted(e['flags']), 'agents': sorted(e['agents'])}
        for e in sorted(found.values(), key=lambda e: e['path'])
    ]


def cmd_daemon_capabilities(args: argparse.Namespace) -> int:
    """Emit one TAB-separated line per binary for run_sim.sh's gate.

        <explicit 0|1>\t<path>\t<comma-separated flags>\t<example agent>

    Flags may be empty: the config named a patched binary without setting a
    patched option, so only its existence is checked. An empty field is
    written as "-": bash's `IFS=$'\\t' read` treats TAB as IFS whitespace and
    collapses adjacent tabs, so an empty flags field shifted the agent name
    into the flags column and the gate demanded a flag called after the agent
    ("does not support --attacker-bridge", 2026-09-26).
    """
    for e in daemon_capabilities(args.config):
        print("%d\t%s\t%s\t%s" % (
            1 if e['explicit'] else 0, e['path'], ",".join(e['flags']) or "-",
            e['agents'][0] if e['agents'] else '-'))
    return 0


def cmd_sim_provenance_check(args: argparse.Namespace) -> int:
    """Exit 0 when the binary's recorded patches match patches/series, else print why and exit 1."""
    why = sim_provenance_mismatch(args.binary)
    if why is None:
        return 0
    print(f'{why} (patches/series is the build list; rebuild: ./setup.sh --sim-binary)')
    return 1


def pinned_paths(config_path: str) -> dict:
    """The shared_dir / daemon_data_dir a config pins EXPLICITLY, or None.

    run_sim.sh gives every run its own /tmp/monerosim-<run_id>/ namespace by
    exporting MONEROSIM_SHARED_DIR / MONEROSIM_DAEMON_DATA_DIR as the
    generator's defaults — but an explicit `general.shared_dir` /
    `general.daemon_data_dir` in the YAML beats those defaults, opting the
    run out of isolation. Empty strings count as unset.
    """
    with open(config_path) as f:
        cfg = _config_yaml().load(f) or {}
    general = cfg.get('general', {}) or {}
    out = {}
    for key in ('shared_dir', 'daemon_data_dir'):
        v = general.get(key)
        out[key] = str(v) if v not in (None, '') else None
    return out


def cmd_pinned_paths(args: argparse.Namespace) -> int:
    """Print "<shared_dir> <daemon_data_dir>" as pinned in the YAML, "-" for unset.

    Consumed by run_sim.sh's check_pinned_paths:
    `read -r CFG_PIN_SHARED CFG_PIN_DAEMON`.
    """
    p = pinned_paths(args.config)
    print(f"{p['shared_dir'] or '-'} {p['daemon_data_dir'] or '-'}")
    return 0


# ============================================================
# Helpers: disk usage estimator (preflight_checks)
# ============================================================
def _disk_kb(path: str) -> float:
    """Sum st_blocks * 512 for every file under `path`, return KB.

    Use `st_blocks * 512` (actual disk allocation) instead of `st_size` so
    sparse LMDB files (1 GB apparent / few MB allocated) are sized correctly.
    """
    total = 0
    for dp, _, fns in os.walk(path):
        for fn in fns:
            try:
                total += os.stat(os.path.join(dp, fn)).st_blocks * 512
            except (OSError, FileNotFoundError):
                pass
    return total / 1024


SCRATCH_LOG_RATIO = 8.0  # zstd on the scratch pool shrinks logs about 8x


def _apparent_kb(path: str) -> float:
    """Sum st_size for every file under `path`, return KB (raw, uncompressed size)."""
    total = 0
    for dp, _, fns in os.walk(path):
        for fn in fns:
            try:
                total += os.stat(os.path.join(dp, fn)).st_size
            except (OSError, FileNotFoundError):
                pass
    return total / 1024


def _has_gz(*dirs: str) -> bool:
    return any(fn.endswith('.gz') for d in dirs for _, _, fns in os.walk(d) for fn in fns)


# Disk model, decimal MB per node. Fitted to the runs in the tests (1k/2k/3k
# scale ladder, refactor_gate, quickstart).
CHAIN_MB_BASE, CHAIN_MB_PER_TX = 1.0, 0.0032  # chains: 60 MB at 19k txs (1k), 120 MB at 40k (3k)
LOG_MB_PER_TX = 0.0085  # monitor logs grow with txs: 130 MB at 19k (1k), 390 MB at 40k (3k)
LOG_MB_PER_HOUR_MONITOR = 0.3  # refactor_gate: 14 MB per relay in 8 h with 1.9k txs
LOG_MB_PER_HOUR_VERBOSE = 4.0  # quickstart at level 1: 22 MB per daemon in 6 h
LOG_MB_QUIET = 0.1  # level-0 relays in the 2k and 3k runs
STDOUT_LOG_SHARE = 0.6  # kept console output repeats this much of the log
OTHER_MB_PER_HOST = 0.5  # Shadow's data dir and the shared dir, under 0.5 MB in the 1k run
TX_DUTY_FACTOR = 0.8  # share of the users' intervals that produced a tx (1k: 19k)
FUNDING_TXS_PER_USER = 2


def disk_load(config_path: str, daemon_stdout: str | None = None) -> dict:
    """What a config will write: transactions, sim hours, daemons by log level.

    Keys: txs, hours, log_full (`monitor` or another category list), log_quiet
    (level 0 or unset, which is monerod's default), log_verbose (level >= 1),
    daemons, stdout_kept.
    Raises on an unreadable config.
    """
    with open(config_path) as f:
        cfg = _config_yaml().load(f) or {}
    general = cfg.get('general') or {}
    agents = cfg.get('agents') or {}
    hours = parse_stop_time_hours(general.get('stop_time'))
    default_level = (general.get('daemon_defaults') or {}).get('log-level')
    levels = []
    txs = 0.0
    for a in agents.values():
        a = a or {}
        interval = parse_stop_time_hours(a.get('transaction_interval')) * 3600
        if interval > 0:
            start = parse_stop_time_hours(a.get('activity_start_time')) * 3600
            txs += TX_DUTY_FACTOR * max(0.0, hours * 3600 - start) / interval + FUNDING_TXS_PER_USER
        # A string is a local daemon (a mapping is someone else's); daemon_N are phases.
        if isinstance(a.get('daemon'), str) or any(re.fullmatch(r'daemon_\d+', k) for k in a):
            levels.append((a.get('daemon_options') or {}).get('log-level', default_level))
    # The generator adds the fallback seeds that `agents:` does not declare.
    peer_mode = str((cfg.get('network') or {}).get('peer_mode') or '')
    if str(general.get('fallback_seeds') or 'auto').lower() == 'auto' and peer_mode != 'Hardcoded':
        declared = sum(1 for a in agents if a.startswith('monero-seed-'))
        levels += [default_level] * max(0, 6 - declared)

    load = {'txs': txs, 'hours': hours, 'log_full': 0, 'log_quiet': 0, 'log_verbose': 0,
            'daemons': len(levels),
            'stdout_kept': (daemon_stdout or general.get('daemon_stdout')) == 'keep'}
    for level in levels:
        text = '0' if level is None else str(level).strip()
        if text == '0':
            load['log_quiet'] += 1
        elif re.match(r'[1-9]', text):
            load['log_verbose'] += 1
        else:  # `monitor`, or a category list: sized like `monitor`
            load['log_full'] += 1
    return load


def _model_disk_mb(load: dict, num_hosts: int, scratch: bool) -> tuple[float, dict]:
    """The disk model for a load; (MiB, totals in MiB), as the caller prints them."""
    txs, hours = load['txs'], load['hours']
    chain = load['daemons'] * (CHAIN_MB_BASE + CHAIN_MB_PER_TX * txs)
    logs = (load['log_full'] * (LOG_MB_PER_HOUR_MONITOR * hours + LOG_MB_PER_TX * txs)
            + load['log_verbose'] * (LOG_MB_PER_HOUR_VERBOSE * hours + LOG_MB_PER_TX * txs)
            + load['log_quiet'] * LOG_MB_QUIET)
    if load['stdout_kept']:
        logs *= 1 + STDOUT_LOG_SHARE
    if scratch:
        logs /= SCRATCH_LOG_RATIO
    mib = 1e6 / 2**20
    rates = {'txs': round(txs), 'chain_mb': chain * mib, 'log_mb': logs * mib,
             'other_mb': num_hosts * OTHER_MB_PER_HOST * mib}
    return rates['chain_mb'] + rates['log_mb'] + rates['other_mb'], rates


def _same_load(cfg_path: str, load: dict, counts: tuple) -> bool:
    """True when the config at cfg_path has these node counts and this load."""
    c = config_counts(cfg_path, generator=None)
    if (c['miners'], c['users'], c['relays'], c['total'] + c['fb_seeds']) != counts:
        return False
    other = disk_load(cfg_path)
    return (abs(other.pop('txs') - load['txs']) <= 0.1 * load['txs']
            and other == {k: v for k, v in load.items() if k != 'txs'})


def estimate_disk_mb(archive_dir: str, num_miners: int, num_users: int,
                     num_relays: int, num_hosts: int, sim_hours: float,
                     scratch: bool = False, *,
                     load: dict | None = None) -> tuple[float, dict, str]:
    """Estimate disk usage (MB) for a run; returns (estimate_mb, rates, source).

    Learns per-host-type MB/hour rates from the most recent COMPLETE archive
    under `archive_dir` (one that has summary.txt — live and crashed runs
    are never samples), aggregating shadow.data/hosts, daemon_logs and the
    sampled blockchain snapshots. Falls back to conservative defaults.

    scratch=True sizes for the compressed scratch pool: logs count at raw
    size / SCRATCH_LOG_RATIO, the chain by allocated blocks, and archives
    with gzipped logs are skipped (their sizes are not raw).

    With `load` (see disk_load), rates are learned only from an archive of the
    same load and node counts with raw logs; otherwise the disk model answers,
    and `rates` holds its totals (txs, chain_mb, log_mb, other_mb).
    """
    defaults = {'miner': 4.0, 'user': 2.0, 'relay': 1.25, 'other': 0.5}
    learned: dict[str, float] = {}
    listing: Iterable[str] = (
        sorted(os.listdir(archive_dir), reverse=True) if os.path.isdir(archive_dir) else []
    )
    for run_name in listing:
        run_path = os.path.join(archive_dir, run_name)
        hosts_dir = os.path.join(run_path, 'shadow.data', 'hosts')
        daemon_logs_dir = os.path.join(run_path, 'daemon_logs')
        blockchain_dir = os.path.join(run_path, 'blockchain')
        cfg_path = os.path.join(run_path, 'input_config.yaml')
        if not os.path.isfile(os.path.join(run_path, 'summary.txt')):
            continue  # live or crashed run: partial footprint would skew the rate
        if not os.path.isdir(hosts_dir) or not os.path.isfile(cfg_path):
            continue
        try:
            with open(cfg_path) as f:
                cfg = _config_yaml().load(f) or {}
            h = parse_stop_time_hours((cfg.get('general', {}) or {}).get('stop_time', ''))
            if h <= 0:
                continue
            # Hours first: _same_load parses the config again.
            if load is not None and (h != load['hours'] or not _same_load(
                    cfg_path, load, (num_miners, num_users, num_relays, num_hosts))):
                continue
        except Exception:
            continue
        if (scratch or load is not None) and _has_gz(daemon_logs_dir, hosts_dir):
            continue
        by_type_log: dict[str, list[float]] = {}
        by_type_chain: dict[str, list[float]] = {}
        for host in os.listdir(hosts_dir):
            host_path = os.path.join(hosts_dir, host)
            if not os.path.isdir(host_path):
                continue
            size_fn = _apparent_kb if scratch else _disk_kb
            size_kb = size_fn(host_path)
            log_path = os.path.join(daemon_logs_dir, 'monero-' + host)
            if os.path.isdir(log_path):
                size_kb += size_fn(log_path)
            chain_path = os.path.join(blockchain_dir, 'monero-' + host)
            chain_kb = _disk_kb(chain_path) if os.path.isdir(chain_path) else None
            if host.startswith('miner-'):
                t = 'miner'
            elif host.startswith('user-'):
                t = 'user'
            elif host.startswith('relay-'):
                t = 'relay'
            else:
                t = 'other'
            by_type_log.setdefault(t, []).append(size_kb)
            if chain_kb is not None:
                by_type_chain.setdefault(t, []).append(chain_kb)
        for t, sizes in by_type_log.items():
            avg_mb = (sum(sizes) / len(sizes)) / 1024
            if scratch:
                avg_mb /= SCRATCH_LOG_RATIO
            chain_sizes = by_type_chain.get(t, [])
            if chain_sizes:
                avg_mb += (sum(chain_sizes) / len(chain_sizes)) / 1024
            rate = avg_mb / h
            if t not in learned or len(sizes) > 10:
                learned[t] = rate
        break  # most recent complete run only

    if load is not None and not learned:
        est, rates = _model_disk_mb(load, num_hosts, scratch)
        return est, rates, 'model'

    rates = {**defaults, **learned}
    source = 'learned from previous run' if learned else 'default estimates'
    others = max(0, num_hosts - num_miners - num_users - num_relays)
    est = (
        num_miners * rates['miner'] + num_users * rates['user']
        + num_relays * rates['relay'] + others * rates['other']
    ) * sim_hours * 1.2
    return est, rates, source


def cmd_estimate_disk_mb(args: argparse.Namespace) -> int:
    """Print estimated MB to stdout; `RATES:<json>|SOURCE:<text>` to stderr."""
    counts = (args.archive_dir, args.num_miners, args.num_users, args.num_relays,
              args.num_hosts, args.sim_hours)
    try:
        load = disk_load(args.config, args.daemon_stdout) if args.config else None
        est, rates, source = estimate_disk_mb(*counts, scratch=args.scratch, load=load)
    except Exception:  # a preflight estimate must never stop a launch
        est, rates, source = estimate_disk_mb(*counts, scratch=args.scratch)
    print(f'{est:.0f}')
    ratio = f'|LOG_RATIO:{SCRATCH_LOG_RATIO:g}' if args.scratch else ''
    print(f'RATES:{json.dumps(rates)}|SOURCE:{source}{ratio}', file=sys.stderr)
    return 0


def _same_fs(a: Path, b: Path) -> bool:
    return os.stat(a).st_dev == os.stat(b).st_dev


def cmd_live_runs(args: argparse.Namespace) -> int:
    """One TSV line per live run_sim.sh run on this box other than --exclude-pid.

    run_id  pid  elapsed_s  daemons  used_kb  est_total_kb|-  remaining_kb|-  source  parallelism|-

    Consumed by check_disk_space() in run_sim.sh to reserve the other runs'
    projected growth before comparing free space with this run's estimate.
    Numeric columns are whole KB (run_sim.sh does integer arithmetic on them).
    A run on another filesystem than --archive-base (a scratch-pool run, or a
    host run seen from the pool) reserves nothing: remaining 0, source other-fs.
    """
    runs = run_dirs.list_live_runs(
        Path(args.archive_base), tmp_root=Path(args.tmp_root), exclude_pid=args.exclude_pid,
    )
    now = datetime.now()

    def fmt(v):
        return '-' if v is None else f'{v:.0f}'

    for r in runs:
        elapsed = int((now - r.started).total_seconds()) if r.started else -1
        daemons = len(list(r.tmp_dir.glob('monero-*'))) if r.tmp_dir else 0
        used_kb = 0.0
        if r.run_dir:
            used_kb += _disk_kb(str(r.run_dir))
        if r.tmp_dir:
            used_kb += _disk_kb(str(r.tmp_dir))
        est_kb = rem_kb = par = None
        source = r.source
        cfg_path = r.run_dir / 'input_config.yaml' if r.run_dir else None
        if cfg_path and cfg_path.is_file():
            try:
                c = config_counts(str(cfg_path))
                hosts = c['total'] + c['fb_seeds']
                est_mb, _, _ = estimate_disk_mb(
                    args.archive_base, c['miners'], c['users'], c['relays'], hosts,
                    max(1.0, c['sim_hours']),
                    scratch=bool(run_dirs.read_run_env(r.run_dir).get('MONEROSIM_SCRATCH')),
                    load=disk_load(str(cfg_path)),
                )
                est_kb = est_mb * 1024
                rem_kb = max(0.0, est_kb - used_kb)
                if not _same_fs(r.run_dir.resolve(), Path(args.archive_base)):
                    rem_kb, source = 0.0, 'other-fs'
                par = c['parallelism']
            except Exception:
                est_kb = rem_kb = par = None
        print('\t'.join([
            r.run_id, str(r.pid), str(elapsed), str(daemons), f'{used_kb:.0f}',
            fmt(est_kb), fmt(rem_kb), source, '-' if par is None else str(par),
        ]))
    return 0


# ============================================================
# Helpers: Shadow CPU plan (worker count + which cores)
# ============================================================
def _cpu_list(text: str) -> set[int]:
    """Parse a kernel CPU list such as "0-3,8,10-11"."""
    cpus = set()
    for part in text.strip().split(','):
        if not part:
            continue
        lo, _, hi = part.partition('-')
        cpus.update(range(int(lo), int(hi or lo) + 1))
    return cpus


def _fmt_cpu_list(cpus: Iterable[int]) -> str:
    """Inverse of _cpu_list, for taskset -c."""
    out, run = [], []
    for c in sorted(cpus):
        if run and c == run[-1] + 1:
            run.append(c)
            continue
        if run:
            out.append(f'{run[0]}-{run[-1]}' if len(run) > 1 else str(run[0]))
        run = [c]
    if run:
        out.append(f'{run[0]}-{run[-1]}' if len(run) > 1 else str(run[0]))
    return ','.join(out)


def _cpu_topology(allowed: Iterable[int], sys_cpu: str) -> dict[int, tuple]:
    """cpu -> (node, package, sibling cpus) for each CPU we may run on."""
    topo = {}
    for cpu in allowed:
        d = Path(sys_cpu) / f'cpu{cpu}'
        sib = None
        for name in ('core_cpus_list', 'thread_siblings_list'):
            try:
                sib = frozenset(_cpu_list((d / 'topology' / name).read_text()))
                break
            except OSError:
                continue
        if sib is None:
            raise OSError(f'no sibling list under {d}/topology')
        try:
            pkg = int((d / 'topology' / 'physical_package_id').read_text())
        except (OSError, ValueError):
            pkg = 0
        nodes = sorted(int(n.name[4:]) for n in d.glob('node[0-9]*'))
        topo[cpu] = (nodes[0] if nodes else 0, pkg, sib)
    return topo


def _shadow_pinned_cpus(online: set[int] | None, proc: str = '/proc') -> set[int]:
    """CPUs claimed by live Shadow processes of ANY user on this box.

    Shadow pins each worker thread (and the managed processes it runs) to
    one CPU, choosing from its own affinity mask, lowest CPU first. A
    worker's one-CPU mask marks that CPU; a Shadow main thread launched
    under taskset marks its whole mask (it holds that reservation before
    its workers exist). An unrestricted, not-yet-pinned Shadow shows
    nothing to avoid.
    """
    busy = set()
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            if Path(proc, pid, 'comm').read_text().strip() != 'shadow':
                continue
            tasks = os.listdir(Path(proc, pid, 'task'))
        except OSError:
            continue
        for tid in tasks:
            t = Path(proc, pid, 'task', tid)
            try:
                comm = (t / 'comm').read_text().strip()
                mask = next(_cpu_list(line.split(':', 1)[1])
                            for line in (t / 'status').read_text().splitlines()
                            if line.startswith('Cpus_allowed_list:'))
            except (OSError, StopIteration, ValueError):
                continue
            if comm == 'shadow-worker' and len(mask) == 1:
                busy |= mask
            elif tid == pid and online is not None and mask < online:
                busy |= mask
    return busy


def count_shadow_hosts(path: str) -> int:
    """Number of hosts in a Shadow config: the keys under top-level `hosts:`."""
    n, in_hosts = 0, False
    with open(path) as f:
        for line in f:
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            if not line.startswith(' '):
                in_hosts = line.rstrip() == 'hosts:'
            elif in_hosts and re.match(r'  [^ -]', line):
                n += 1
    return n


def plan_shadow_cpus(parallelism: int, allowed: Iterable[int] | None = None,
                     sys_cpu: str = '/sys/devices/system/cpu',
                     proc: str = '/proc', hosts: int | None = None) -> tuple[str, int, str]:
    """Choose the CPUs and worker count for a new Shadow run.

    Shadow's own `parallelism: 0` dedupes CPUs on topology/core_id, which
    Linux numbers per socket, so a 2 x 64-core box gets 64 workers, a
    quarter of its 256 hardware threads (count_physical_cores in Shadow's
    src/main/core/cpu.rs; unfixed upstream as of 2026-10). Here a physical
    core is a set of hyperthread siblings, which is right on any socket
    count. Shadow's pinning numbers cores system-wide (lscpu), so N workers
    in an N-core mask land one per core.

    Returns (taskset cpu list or '-', workers, note). Whole physical cores
    already used by other Shadow runs are skipped, so concurrent runs split
    the box instead of all pinning to CPUs 0..N-1 (each Shadow process picks
    lowest-numbered CPUs first and knows nothing about the others). Cores are
    taken in NUMA-node order to keep a run's memory local. parallelism 0
    takes every free core; N takes N of them (a run can be capped this way
    to leave room for the next). Either way at most `hosts` cores: Shadow
    runs min(parallelism, hosts) workers, so an 18-host run never needs more
    than 18.

    Any plan short of the whole machine is a taskset mask, even with nothing
    else running: the mask makes the reservation visible to the next launch
    at once, while an unrestricted Shadow shows nothing until it has built
    every host and pinned its workers (seconds to minutes). '-' means no
    restriction: the run takes every core, or nothing is free (then runs
    share cores; wall clock suffers, results do not).
    """
    if allowed is None:
        allowed = os.sched_getaffinity(0)
    topo = _cpu_topology(allowed, sys_cpu)
    if not topo:
        raise OSError('empty CPU affinity mask')
    cores = {}
    for cpu, (node, pkg, sib) in topo.items():
        cores.setdefault(sib, (node, pkg, min(sib)))
    try:
        online = _cpu_list(Path(sys_cpu, 'online').read_text())
    except OSError:
        online = None
    busy = _shadow_pinned_cpus(online, proc)
    free = sorted((k for k in cores if not (k & busy)), key=lambda k: cores[k])
    n_all = len(cores)
    want = parallelism or len(free) or n_all
    capped = bool(hosts) and want > hosts
    if capped:
        want = hosts
    if not free:
        return '-', want, f'all {n_all} physical cores are used by other Shadow runs; sharing them'
    take = free[:want]
    used = n_all - len(free)
    note = (f'{len(take)} of {len(free)} free physical cores '
            f'({used if used else "none"} used by other Shadow runs)')
    if capped:
        note += f'; capped at {hosts} hosts'
    if want > len(free):
        note += f'; {want} workers > free cores, workers will share'
    if len(take) == n_all:
        return '-', want, note
    return _fmt_cpu_list(set().union(*take) & set(topo)), want, note


def cmd_cpu_plan(args: argparse.Namespace) -> int:
    """Print "<taskset list or -><TAB><workers><TAB><note>" for run_sim.sh."""
    try:
        hosts = count_shadow_hosts(args.shadow_config) if args.shadow_config else args.hosts
        cpus, workers, note = plan_shadow_cpus(args.parallelism, hosts=hosts or None)
    except OSError as e:
        print(f'cpu-plan: {e}', file=sys.stderr)
        return 1
    print(f'{cpus}\t{workers}\t{note}')
    return 0


# ============================================================
# Helpers: live progress monitor
# ============================================================
def cmd_hms_to_seconds(args: argparse.Namespace) -> int:
    """Convert "HH:MM:SS" timestamp to total seconds.

    Replaces the heredoc that parses Shadow's `simulated: HH:MM:SS` log line.
    """
    parts = args.timestamp.split(':')
    print(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
    return 0


# ---------------------------------------------------------------------------
# Memory sampler (start_memory_monitor in run_sim.sh calls mem-sample every
# MEMORY_SAMPLE_INTERVAL seconds).
#
# Two bugs in the old bash sampler made memory_samples.csv unusable for
# diagnosing the 2026-10-01 eclipse OOM:
#   1. it summed RSS over every process the user owned (other runs included);
#   2. RSS counts shared pages once per mapper, and Shadow shares memory with
#      every managed process, so total_rss_mb reached 6.7 TB on a 1 TB box.
# This version sums PSS (shared pages divided among their mappers, so the
# buckets add up) over Shadow's process tree only, gives Python agents their
# own bucket, and records wall epoch + sim seconds so a growth-while-stalled
# condition can be detected from the CSV alone.
# ---------------------------------------------------------------------------

MEM_CSV_FIELDS = (
    'timestamp', 'epoch', 'sim_s',
    'shadow_mb', 'daemon_mb', 'wallet_mb', 'agents_mb', 'other_mb', 'total_mb',
    'nprocs', 'ram_total_mb', 'avail_mb', 'used_pct', 'swap_used_mb',
)
MEM_CSV_HEADER = ','.join(MEM_CSV_FIELDS)

_SIM_TIME_RE = re.compile(rb'simulated: (\d+):(\d{2}):(\d{2})')


def _mem_bucket(comm: str) -> str:
    """Bucket a process by /proc/<pid>/comm (kernel-truncated to 15 chars)."""
    if comm == 'shadow' or comm.startswith('shadow-'):
        return 'shadow'
    if comm.startswith('monerod') or comm.startswith('cuprated'):
        return 'daemon'
    if comm.startswith('monero-wallet'):
        return 'wallet'
    if comm.startswith('python'):
        return 'agents'
    return 'other'


def _proc_tree(root_pid: int, proc: str = '/proc') -> list[int]:
    """root_pid plus all its descendants, from one scan of /proc/*/stat."""
    children: dict[int, list[int]] = {}
    for entry in os.listdir(proc):
        if not entry.isdigit():
            continue
        try:
            with open(f'{proc}/{entry}/stat', 'rb') as fh:
                stat = fh.read()
        except OSError:
            continue
        # comm is parenthesised and may contain spaces/parens: split after the LAST ')'
        rest = stat[stat.rfind(b')') + 2:].split()
        if len(rest) < 2:
            continue
        children.setdefault(int(rest[1]), []).append(int(entry))
    tree, todo = [], [root_pid]
    while todo:
        pid = todo.pop()
        tree.append(pid)
        todo.extend(children.get(pid, ()))
    return tree


def _pss_kb(pid: int, proc: str = '/proc') -> int:
    try:
        with open(f'{proc}/{pid}/smaps_rollup') as fh:
            for line in fh:
                if line.startswith('Pss:'):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _meminfo_kb(proc: str = '/proc') -> dict:
    out = {}
    try:
        with open(f'{proc}/meminfo') as fh:
            for line in fh:
                key, _, val = line.partition(':')
                out[key] = int(val.split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return out


def latest_sim_seconds(shadow_log: str, tail_bytes: int = 256 * 1024) -> int:
    """Sim seconds from the last Shadow 'simulated: HH:MM:SS' line, -1 if none."""
    try:
        with open(shadow_log, 'rb') as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - tail_bytes))
            matches = _SIM_TIME_RE.findall(fh.read())
    except OSError:
        return -1
    if not matches:
        return -1
    h, m, s = matches[-1]
    return int(h) * 3600 + int(m) * 60 + int(s)


def collect_mem_sample(root_pid: int, shadow_log: str, proc: str = '/proc',
                       now: float | None = None) -> dict:
    kb = {'shadow': 0, 'daemon': 0, 'wallet': 0, 'agents': 0, 'other': 0}
    tree = _proc_tree(root_pid, proc)
    for pid in tree:
        try:
            with open(f'{proc}/{pid}/comm') as fh:
                comm = fh.read().strip()
        except OSError:
            continue
        kb[_mem_bucket(comm)] += _pss_kb(pid, proc)
    mi = _meminfo_kb(proc)
    total = mi.get('MemTotal', 0)
    avail = mi.get('MemAvailable', 0)
    now = time.time() if now is None else now
    return {
        'timestamp': datetime.fromtimestamp(now).strftime('%H:%M:%S'),
        'epoch': int(now),
        'sim_s': latest_sim_seconds(shadow_log),
        **{f'{k}_mb': v // 1024 for k, v in kb.items()},
        'total_mb': sum(kb.values()) // 1024,
        'nprocs': len(tree),
        'ram_total_mb': total // 1024,
        'avail_mb': avail // 1024,
        'used_pct': (100 * (total - avail) // total) if total else 0,
        'swap_used_mb': (mi.get('SwapTotal', 0) - mi.get('SwapFree', 0)) // 1024,
    }


def load_mem_samples(csv_path: str) -> list[dict]:
    """Rows of a memory_samples.csv as int dicts; [] for a legacy-format file."""
    try:
        with open(csv_path) as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    if not lines or lines[0] != MEM_CSV_HEADER:
        return []
    rows = []
    for line in lines[1:]:
        parts = line.split(',')
        if len(parts) != len(MEM_CSV_FIELDS):
            continue
        try:
            rows.append({k: (v if k == 'timestamp' else int(v))
                         for k, v in zip(MEM_CSV_FIELDS, parts)})
        except ValueError:
            continue
    return rows


def _sim_rate(rows: list[dict]) -> float | None:
    """Sim seconds per wall second across rows (None if not measurable)."""
    rows = [r for r in rows if r['sim_s'] >= 0]
    if len(rows) < 2 or rows[-1]['epoch'] <= rows[0]['epoch']:
        return None
    return (rows[-1]['sim_s'] - rows[0]['sim_s']) / (rows[-1]['epoch'] - rows[0]['epoch'])


def _classify_mem_window(rows: list[dict], end: int, window_s: int,
                         low_avail_frac: float, healthy_avail_frac: float,
                         stall_ratio: float) -> tuple[str, str]:
    """mem_stall_status for the window ending at rows[end] (see there)."""
    last = rows[end]
    recent = [r for r in rows[:end + 1] if r['epoch'] >= last['epoch'] - window_s]
    if last['epoch'] - recent[0]['epoch'] < window_s * 0.9 or not last['ram_total_mb']:
        return 'ok', ''
    # Median, not the last sample: page-cache reclaim makes MemAvailable jitter
    # under pressure and a single bump must not clear the alarm.
    fracs = sorted(r['avail_mb'] / r['ram_total_mb'] for r in recent)
    if fracs[len(fracs) // 2] >= low_avail_frac:
        return 'ok', ''

    def used(r):
        return r['ram_total_mb'] - r['avail_mb'] + r['swap_used_mb']

    growth = used(last) - used(recent[0])
    mins = window_s // 60
    pressure = (f"RAM {100 - 100 * last['avail_mb'] / last['ram_total_mb']:.0f}% used, "
                f"swap {last['swap_used_mb'] / 1024:.1f} GB in use, "
                f"memory {growth / 1024:+.1f} GB over the last {mins} min")

    recent_rate = _sim_rate(recent)
    healthy = [r for r in rows[:end + 1]
               if r['epoch'] < recent[0]['epoch']
               and r['avail_mb'] >= healthy_avail_frac * r['ram_total_mb']]
    baseline_rate = None
    if healthy:
        base = [r for r in healthy if r['epoch'] >= healthy[-1]['epoch'] - window_s]
        baseline_rate = _sim_rate(base)
    if recent_rate is not None and baseline_rate and recent_rate < stall_ratio * baseline_rate:
        return 'critical', (
            f"{pressure}; sim advanced only {recent_rate * window_s:.0f} sim-s in the last "
            f"{mins} min ({100 * recent_rate / baseline_rate:.0f}% of its pace while memory "
            f"was healthy). Likely swap-thrashing toward an OOM kill.")
    return 'warn', pressure + '; sim still advancing for now.'


def mem_stall_status(rows: list[dict], window_s: int = 1800,
                     low_avail_frac: float = 0.10, healthy_avail_frac: float = 0.20,
                     stall_ratio: float = 0.25,
                     hold_s: int = 1800) -> tuple[str, str]:
    """Classify memory pressure from memory_samples rows.

    'critical': RAM nearly exhausted across the last window_s (median
                MemAvailable < low_avail_frac) AND the sim rate fell below
                stall_ratio x its rate in the last healthy window (MemAvailable
                >= healthy_avail_frac). Memory growth/swap is reported but not
                required: once RAM is pinned, growth moves into swap or stops
                while the sim still crawls. The 20260928 eclipse run sat in this
                state for ~24 h before its OOM kill.
    'warn':     RAM nearly exhausted, sim still advancing.
    'ok':       anything else, including too little history to judge.

    The worst level seen at any sample in the last hold_s is reported (with
    its time if not the latest), so an alarm cannot flicker off between two
    monitor refreshes while the run is still in trouble.
    """
    if not rows:
        return 'ok', ''
    rank = {'ok': 0, 'warn': 1, 'critical': 2}
    best, best_i = ('ok', ''), len(rows) - 1
    i = len(rows) - 1
    while i >= 0 and rows[i]['epoch'] >= rows[-1]['epoch'] - hold_s:
        cur = _classify_mem_window(rows, i, window_s, low_avail_frac,
                                   healthy_avail_frac, stall_ratio)
        if rank[cur[0]] > rank[best[0]]:
            best, best_i = cur, i
        if best[0] == 'critical':
            break
        i -= 1
    level, msg = best
    if level != 'ok' and best_i != len(rows) - 1:
        msg = f"(as of {rows[best_i]['timestamp']}) " + msg
    return level, msg


# Alert levels, mildest first. mem_stall_status owns ok/warn/critical (memory
# pressure); stall_status adds 'stalled', disk_status adds 'disk'. The status
# file has one line per active condition, the most severe first (status_lines):
# the conditions are independent, and a standing one must not hide another.
ALERT_RANK = {'ok': 0, 'warn': 1, 'stalled': 2, 'critical': 3, 'disk': 4}

# Sim time that has not moved for this many wall minutes is a hang. Shadow logs a
# progress line about every wall second and even a 1000-node run advances its
# whole-second sim clock every few wall seconds, so a quarter of an hour without
# one is a hang, not slowness. MONEROSIM_STALL_MINUTES overrides it.
STALL_MINUTES_DEFAULT = 15
# Free space under max(DISK_MIN_FRAC of the filesystem, DISK_MIN_GB) raises 'disk'
# (MONEROSIM_DISK_ALERT_GB overrides the GB figure). Capped at a quarter of the
# filesystem so a small tmpfs is not alarmed from the first sample.
DISK_MIN_GB_DEFAULT = 20.0
DISK_MIN_FRAC_DEFAULT = 0.02
DISK_CAP_FRAC = 0.25


def _hms(sim_s: int) -> str:
    return f'{sim_s // 3600:02d}:{sim_s % 3600 // 60:02d}:{sim_s % 60:02d}'


def stall_status(rows: list[dict], stall_s: int, stop_s: int = 0) -> tuple[str, str]:
    """'stalled' when the sim clock has shown the same second for stall_s wall seconds.

    Needs a first progress line (sim_s >= 0); before that start-up may take long
    and nothing is judged. A run whose sim time reached stop_s (when known) is
    finishing, and Shadow's teardown can take many minutes, so it is never stalled.
    """
    if not rows or rows[-1]['sim_s'] < 0:
        return 'ok', ''
    last = rows[-1]
    if stop_s and last['sim_s'] >= stop_s:
        return 'ok', ''
    since = last
    for r in reversed(rows):
        if r['sim_s'] != last['sim_s']:
            break
        since = r
    frozen = last['epoch'] - since['epoch']
    if frozen < stall_s:
        return 'ok', ''
    return 'stalled', (
        f"simulated time has been stuck at {_hms(last['sim_s'])} for {frozen // 60} min "
        f"of wall time (since {since['timestamp']}). Check free disk space and the "
        f"memory line; the run is not being stopped.")


def _existing_ancestor(path: str, exists=os.path.exists) -> str:
    path = os.path.abspath(path)
    while not exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def disk_status(paths: Iterable[str], min_free_gb: float = DISK_MIN_GB_DEFAULT,
                min_free_frac: float = DISK_MIN_FRAC_DEFAULT,
                statvfs=os.statvfs, st_dev=lambda p: os.stat(p).st_dev,
                exists=os.path.exists) -> tuple[str, str]:
    """'disk' when any filesystem holding `paths` has less than
    max(min_free_frac of its size, min_free_gb) free (capped at DISK_CAP_FRAC of
    it). A path that does not exist yet (Shadow creates shadow.data itself) is
    measured at its nearest existing parent; a filesystem is reported once.
    A full disk hangs Shadow with every other sign of health intact."""
    gb = 1024 ** 3
    seen, low = set(), []
    for p in paths:
        probe = _existing_ancestor(p, exists)
        try:
            dev = st_dev(probe)
            vfs = statvfs(probe)
        except OSError:
            continue
        if dev in seen:
            continue
        seen.add(dev)
        total = vfs.f_blocks * vfs.f_frsize
        free = vfs.f_bavail * vfs.f_frsize
        floor = min(max(min_free_frac * total, min_free_gb * gb), DISK_CAP_FRAC * total)
        if total and free < floor:
            low.append(f'{p}: {free / gb:.1f} GB free of {total / gb:.0f} GB '
                       f'({100 * free / total:.1f}%), under the {floor / gb:.0f} GB floor')
    if not low:
        return 'ok', ''
    return 'disk', ('DISK NEARLY FULL: ' + '; '.join(low)
                    + '. A full disk hangs Shadow silently; free space now.')


def combine_status(parts: Iterable[tuple[str, str]]) -> tuple[str, str]:
    """The worst level of `parts` and the messages of every non-ok one."""
    parts = [(lv, m) for lv, m in parts if lv != 'ok']
    if not parts:
        return 'ok', ''
    return (max((lv for lv, _ in parts), key=ALERT_RANK.__getitem__),
            ' ; '.join(m for _, m in parts))


def status_lines(parts: Iterable[tuple[str, str]]) -> list[str]:
    """'<level>|<message>' for every non-ok part, most severe first; ['ok|'] if none."""
    active = sorted(((lv, m) for lv, m in parts if lv != 'ok'),
                    key=lambda p: -ALERT_RANK[p[0]])
    return [f'{lv}|{m}' for lv, m in active] or ['ok|']


def cmd_mem_sample(args: argparse.Namespace) -> int:
    """Append one sample to --csv (writing the header first if the file is
    new) and write the current status to --status-file, one '<level>|<message>'
    line per active condition, most severe first ('ok|' when there is none):
    memory pressure (mem_stall_status), a frozen sim clock (stall_status) and a
    nearly full disk (disk_status, one --disk-path per place the run writes).
    Prints the most severe level on stdout; run_sim.sh reads the file to log
    each condition when it starts and when it clears."""
    csv_path = Path(args.csv)
    sample = collect_mem_sample(args.root_pid, args.shadow_log)
    new = not csv_path.exists() or csv_path.stat().st_size == 0
    with open(csv_path, 'a') as fh:
        if new:
            fh.write(MEM_CSV_HEADER + '\n')
        fh.write(','.join(str(sample[k]) for k in MEM_CSV_FIELDS) + '\n')
    rows = load_mem_samples(str(csv_path))
    lines = status_lines([
        mem_stall_status(rows),
        stall_status(rows, int(args.stall_minutes * 60), args.stop_secs),
        disk_status(args.disk_path, args.disk_min_gb, args.disk_min_frac),
    ])
    if args.status_file:
        tmp = args.status_file + '.tmp'
        with open(tmp, 'w') as fh:
            fh.write('\n'.join(lines) + '\n')
        os.replace(tmp, args.status_file)
    print(lines[0].split('|', 1)[0])
    return 0


def cmd_proc_counts(args: argparse.Namespace) -> int:
    """Print '<monerod> <wallet-rpc> <shadow>' counted in --root-pid's process
    tree only, so a box with several runs does not show their sum."""
    counts = {'monerod': 0, 'wallet': 0, 'shadow': 0}
    for pid in _proc_tree(args.root_pid, args.proc):
        try:
            with open(f'{args.proc}/{pid}/comm') as fh:
                comm = fh.read().strip()
        except OSError:
            continue
        if comm == 'shadow':
            counts['shadow'] += 1
        elif comm.startswith('monerod'):
            counts['monerod'] += 1
        elif comm.startswith('monero-wallet'):
            counts['wallet'] += 1
    print(f"{counts['monerod']} {counts['wallet']} {counts['shadow']}")
    return 0


# ---------------------------------------------------------------------------
# binary_provenance.txt: every executable a run uses (run_sim.sh, build_and_generate)
# ---------------------------------------------------------------------------

def _wrapped_executables(shadow_config: str) -> list[str]:
    """Distinct executables named in a generated shadow_agents.yaml, in first-use
    order. A `*-quiet` wrapper is replaced by the binary it execs (its args[0]):
    the wrapper is generated per run, the binary is what needs a hash."""
    import shlex
    import yaml
    with open(shadow_config) as f:
        cfg = yaml.safe_load(f) or {}
    seen: dict[str, None] = {}
    for h in (cfg.get('hosts') or {}).values():
        for p in h.get('processes') or []:
            path = str(p.get('path', ''))
            if path.endswith('-quiet'):
                argv = p.get('args')
                if isinstance(argv, str):
                    argv = shlex.split(argv)
                path = str(argv[0]) if argv else path
            if path and os.sep not in path:
                path = shutil.which(path) or path
            if path:
                seen.setdefault(path)
    return list(seen)


def _tool_version(binary: str) -> str:
    try:
        r = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=20)
        out = (r.stdout or r.stderr).strip().splitlines()
        return out[0] if out else 'no version output'
    except (OSError, subprocess.SubprocessError) as e:
        return f'version unavailable ({e})'


def _binary_line(path: str, label: str = '', version: bool = False) -> tuple[str | None, str | None]:
    """('<name>: sha256=.. mtime=.. path=..[ real=..][ version=..]', None) or (None, warning)."""
    if not os.path.isfile(path):
        return None, f'WARNING: {path} not found'
    if not os.access(path, os.X_OK):
        return None, f'WARNING: {path} is not executable'
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    mtime = datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    real = os.path.realpath(path)
    line = f'{label or os.path.basename(path)}: sha256={h.hexdigest()} mtime={mtime} path={path}'
    if real != path:
        line += f' real={real}'
    if version:
        line += f' version={_tool_version(path)}'
    return line, None


def generator_staleness(binary: str, repo_root: str) -> str | None:
    """A warning when `binary` is older than the newest git-tracked file under
    src/ of `repo_root` (a --no-build run uses whatever was built last), else
    None. Silent outside a git checkout."""
    try:
        r = subprocess.run(['git', '-C', repo_root, 'ls-files', '-z', 'src'],
                           capture_output=True, text=True, timeout=30)
        names = [n for n in r.stdout.split('\0') if n] if r.returncode == 0 else []
        newest = max(((os.stat(os.path.join(repo_root, n)).st_mtime, n) for n in names
                      if os.path.isfile(os.path.join(repo_root, n))), default=None)
        built = os.stat(binary).st_mtime
    except (OSError, subprocess.SubprocessError):
        return None
    if newest and built < newest[0]:
        return (f'generator {binary} is older than {newest[1]}: the run generates with code that '
                'is not the checkout\'s. Run without --no-build to rebuild it.')
    return None


def cmd_provenance(args: argparse.Namespace) -> int:
    """Print binary_provenance.txt: the generator and Shadow (with versions),
    every executable named in the generated shadow config (wrappers resolved to
    the binary they exec), the agents' python3, any --also binaries that exist,
    and the .provenance file beside each. A binary that is missing is a WARNING
    line (also on stderr), never a silent skip."""
    warnings: list[str] = []
    lines = [f"archived_at: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"]
    listed: list[str] = []

    def add(path, label='', version=False):
        line, warn = _binary_line(path, label, version)
        if warn:
            warnings.append(warn)
        else:
            lines.append(line)
            listed.append(path)

    add(args.generator, 'generator', version=True)
    if args.stale_check_repo:
        stale = generator_staleness(args.generator, args.stale_check_repo)
        if stale:
            warnings.append('WARNING: ' + stale)
    add(args.shadow_bin, 'shadow', version=True)
    exes = _wrapped_executables(args.shadow_config)
    python = shutil.which('python3')
    exes += [x for x in (python,) if x and x not in exes]
    exes += [a for a in args.also if os.path.exists(a) and a not in exes]
    for exe in sorted(exes):
        add(exe)
    lines += warnings
    done = set()
    for path in listed:
        real = os.path.realpath(path)
        prov = real + '.provenance'
        if real not in done and os.path.isfile(prov):
            done.add(real)
            lines += [f'--- {os.path.basename(prov)} ---', Path(prov).read_text().rstrip('\n')]
    print('\n'.join(lines))
    for w in warnings:
        print(w, file=sys.stderr)
    return 0


# Compact histogram dimensions. 4 columns per sim-minute, so each cell
# is a 15-second bucket. 17 hex-style minute labels (0..g) sit at every
# 4th column with '-' fillers between them — the axis row and the data
# row are exactly the same width and line up 1:1.
SUBCOLS_PER_MIN = 4
HIST_MAX_MIN = 16    # last column = "16+ min" implicit overflow
HIST_WIDTH = HIST_MAX_MIN * SUBCOLS_PER_MIN + 1   # 65 cols total
HIST_AXIS_CHARS = '0123456789abcdefg'             # 17 minute labels
HIST_RECENT_N = 30   # sliding window for the "last N blocks" row


def _count_char(c: int) -> str:
    """Render a bucket count to a single character: 0-9 a-g ^.

    Uses literal '0' for empty cells so the data row's column widths
    visually match the axis row's labels (which include '0' at the
    leftmost minute). In monospace fonts '.' and '0' are the same
    width, but '0' reads as a number in context.
    """
    if c <= 0:
        return '0'
    if c <= 9:
        return str(c)
    if c <= 16:
        return chr(ord('a') + c - 10)
    return '^'


def _histogram_bucket(interval_sec: float) -> int:
    """Map a block-interval (sec) to a histogram column.

    Cells are 60/SUBCOLS_PER_MIN seconds wide (15s at SUBCOLS_PER_MIN=4).
    The final column is the overflow for any interval >= HIST_MAX_MIN min.
    """
    if interval_sec < 0:
        return 0
    sec_per_col = 60.0 / SUBCOLS_PER_MIN
    col = int(interval_sec // sec_per_col)
    if col >= HIST_WIDTH:
        return HIST_WIDTH - 1
    return col


def _histogram_axis_label() -> str:
    """Axis row: minute labels at every Nth column with '-' fillers.

    Example (SUBCOLS_PER_MIN=4):
      "0---1---2---3---4---5---6---7---8---9---a---b---c---d---e---f---g"
    """
    chars = ['-'] * HIST_WIDTH
    for i, label_char in enumerate(HIST_AXIS_CHARS):
        pos = i * SUBCOLS_PER_MIN
        if pos < HIST_WIDTH:
            chars[pos] = label_char
    return ''.join(chars)


def cmd_block_rate(args: argparse.Namespace) -> int:
    """Emit live block-rate stats parsed from a monerod bitmonero.log tail.

    Reads only the tail of the log (extending up to 32 MB if no events are
    found in the initial window) and emits shell-friendly KEY=VALUE lines
    the live monitor loop in run_sim.sh consumes.

    With --state-file, the helper also maintains a small JSON state file
    that accumulates a per-bucket histogram of every block interval seen
    across the entire run. Each call processes only NEW blocks (height >
    last seen) so the histogram grows monotonically. The state file lives
    inside shadow.data/ by convention and is archived with the run.

    Outputs nothing (exit 0) when the log is missing, empty, or has no
    block events in the tail — callers should just skip the section.
    """
    import json
    import re
    from datetime import datetime
    from pathlib import Path

    log_path = Path(args.log)
    try:
        size = log_path.stat().st_size
    except (OSError, FileNotFoundError):
        return 0
    if size == 0:
        return 0

    # Read a sliding tail. Block events are sparse in a busy log (lots of
    # per-block churn after each one), so start at 2 MB and grow if we
    # don't see at least 2 events. Cap at 32 MB to bound the worst case.
    ts_re = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)')
    height_re = re.compile(r'HEIGHT (\d+), difficulty:')

    def parse_tail(window: int) -> list[tuple[datetime, int]]:
        with log_path.open('rb') as f:
            f.seek(max(0, size - window))
            tail_bytes = f.read()
        out: list[tuple[datetime, int]] = []
        pending: datetime | None = None
        for line in tail_bytes.decode('utf-8', errors='ignore').split('\n'):
            if 'BLOCK SUCCESSFULLY ADDED' in line:
                m = ts_re.match(line)
                if m:
                    try:
                        pending = datetime.strptime(m.group(1)[:23],
                                                    "%Y-%m-%d %H:%M:%S.%f")
                    except ValueError:
                        pending = None
            elif pending and 'HEIGHT' in line and 'difficulty:' in line:
                mh = height_re.search(line)
                if mh:
                    out.append((pending, int(mh.group(1))))
                    pending = None
        return out

    window = 2_000_000
    events: list[tuple[datetime, int]] = parse_tail(window)
    while len(events) < 2 and window < 32_000_000 and window < size:
        window *= 4
        events = parse_tail(window)

    if not events:
        return 0
    tail_bytes_used = min(window, size)
    # We need the "now sim time" line scan too; redo a small tail just for that.
    with log_path.open('rb') as f:
        f.seek(max(0, size - 100_000))
        tail_for_now = f.read().decode('utf-8', errors='ignore')

    last_ts, last_h = events[-1]

    # "Now" in sim time = the most recent timestamp anywhere in the tail.
    now_sim = last_ts
    for line in reversed(tail_for_now.split('\n')):
        m = ts_re.match(line)
        if m:
            try:
                now_sim = datetime.strptime(m.group(1)[:23],
                                            "%Y-%m-%d %H:%M:%S.%f")
                break
            except ValueError:
                continue

    time_since_last_block = (now_sim - last_ts).total_seconds()
    print(f'LAST_HEIGHT={last_h}')
    print(f'LAST_BLOCK_AGO_SEC={int(max(time_since_last_block, 0))}')

    if len(events) >= 2:
        oldest_ts, oldest_h = events[0]
        span_sec = (last_ts - oldest_ts).total_seconds()
        grew = last_h - oldest_h
        if span_sec >= 60 and grew >= 1:
            rate_per_min = grew / (span_sec / 60.0)
            min_per_block = (span_sec / 60.0) / grew
            print(f'RECENT_RATE_PER_MIN={rate_per_min:.2f}')
            print(f'RECENT_MIN_PER_BLOCK={min_per_block:.2f}')
            print(f'RECENT_RATE_WINDOW_SEC={int(span_sec)}')
            print(f'RECENT_RATE_BLOCKS={grew}')

    # Stateful histogram: load → process new blocks since last call → save.
    # No state file means we just emit live stats above with no histogram.
    if args.state_file:
        state_path = Path(args.state_file)
        state: dict = {
            'last_seen_height': -1,
            'last_seen_block_time_iso': None,
            'bucket_counts': [0] * HIST_WIDTH,
            'recent_intervals': [],  # rolling window of last N interval seconds
        }
        if state_path.is_file():
            try:
                with state_path.open() as f:
                    loaded = json.load(f)
                # Defensive: only accept state with the expected shape and
                # width — otherwise reset rather than crashing or producing
                # garbage if the bucket count was tuned mid-run.
                if (isinstance(loaded, dict)
                        and 'bucket_counts' in loaded
                        and len(loaded['bucket_counts']) == HIST_WIDTH):
                    state = loaded
                    state.setdefault('recent_intervals', [])
            except (json.JSONDecodeError, OSError):
                pass

        # Process new blocks (height > last_seen_height) deduped by height.
        #
        # The same HEIGHT can appear in the log multiple times — once for the
        # original add, and again every time the daemon replays
        # handle_block_to_main_chain() during a reorg. We want the EARLIEST
        # timestamp for each height (the moment the chain first reached it),
        # so sort by (height, timestamp) ascending and keep the first seen
        # per height.
        candidates = sorted(
            [(t, h) for (t, h) in events if h > state['last_seen_height']],
            key=lambda e: (e[1], e[0]),
        )
        new_events: list[tuple[datetime, int]] = []
        seen_heights: set[int] = set()
        for ts, h in candidates:
            if h in seen_heights:
                continue
            seen_heights.add(h)
            new_events.append((ts, h))
        prev_ts: datetime | None = None
        if state['last_seen_block_time_iso']:
            try:
                prev_ts = datetime.fromisoformat(state['last_seen_block_time_iso'])
            except ValueError:
                prev_ts = None
        for ts, h in new_events:
            if prev_ts is not None:
                interval_sec = (ts - prev_ts).total_seconds()
                state['bucket_counts'][_histogram_bucket(interval_sec)] += 1
                state['recent_intervals'].append(interval_sec)
            prev_ts = ts
            state['last_seen_height'] = h
            state['last_seen_block_time_iso'] = ts.isoformat()

        # Trim the recent-intervals window to the last N blocks.
        if len(state['recent_intervals']) > HIST_RECENT_N:
            state['recent_intervals'] = state['recent_intervals'][-HIST_RECENT_N:]

        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            with state_path.open('w') as f:
                json.dump(state, f)
        except OSError:
            pass

        axis_str = _histogram_axis_label()
        hist_str = ''.join(_count_char(c) for c in state['bucket_counts'])

        # Build the "last N blocks" histogram fresh from the rolling window.
        recent_counts = [0] * HIST_WIDTH
        for sec in state['recent_intervals']:
            recent_counts[_histogram_bucket(sec)] += 1
        hist_recent_str = ''.join(_count_char(c) for c in recent_counts)
        n_recent = len(state['recent_intervals'])

        # Quote values that contain spaces (HISTOGRAM_AXIS has '-' fillers
        # but no whitespace; quoting just for safety / shell-eval clarity).
        print(f'HISTOGRAM="{hist_str}"')
        print(f'HISTOGRAM_AXIS="{axis_str}"')
        print(f'HISTOGRAM_TOTAL={sum(state["bucket_counts"])}')
        print(f'HISTOGRAM_RECENT="{hist_recent_str}"')
        print(f'HISTOGRAM_RECENT_N={n_recent}')
        print(f'HISTOGRAM_RECENT_WINDOW={HIST_RECENT_N}')
    return 0


def cmd_chain_growth_stats(args: argparse.Namespace) -> int:
    """Print "max X mean Y median Z min W" for a list of byte deltas.

    Replaces the heredoc in `live_progress_monitor()` that summarizes
    LMDB growth across all monitored nodes.
    """
    deltas = sorted(args.deltas)
    n = len(deltas)
    if n == 0:
        return 0
    mx = max(deltas)
    mn = min(deltas)
    mean = sum(deltas) / n
    median = deltas[n // 2] if n % 2 else (deltas[n // 2 - 1] + deltas[n // 2]) / 2

    def fmt(b: float) -> str:
        if b >= 1048576:
            return f'{b / 1048576:.1f}M'
        if b >= 1024:
            return f'{b / 1024:.0f}K'
        return f'{b}B'

    print(f'max {fmt(mx)}  mean {fmt(mean)}  median {fmt(median)}  min {fmt(mn)}')
    return 0


def last_history_entry(report_path: str | Path, report: dict) -> dict | None:
    """The monitor's last completed cycle (its simulation_time, node_data, ...).

    Reports written since AGT-5 carry no history; it is the last line of
    history.jsonl next to final_report.json. A line cut short by a stop is
    skipped for the one before it. Older reports embed `historical_data`.
    """
    embedded = report.get('historical_data')
    if embedded:
        return embedded[-1]
    path = Path(report_path).with_name('history.jsonl')
    try:
        size = path.stat().st_size
        chunk = 1 << 20
        with path.open('rb') as f:
            while True:
                start = max(0, size - chunk)
                f.seek(start)
                lines = f.read().split(b'\n')
                if start:
                    lines = lines[1:]  # the first piece is the end of a longer line
                for line in reversed(lines):
                    if not line.strip():
                        continue
                    try:
                        return json.loads(line)
                    except ValueError:
                        continue
                if start == 0:
                    return None
                chunk *= 4
    except OSError:
        return None


# ============================================================
# Helpers: post-run summary text + KEY=VALUE printout
# ============================================================
def cmd_write_summary_report(args: argparse.Namespace) -> int:
    """Render the simulation summary text file.

    Reads the monitor's final_report.json and writes a formatted text
    summary to `--out`. Replaces the heredoc in `generate_summary_report()`.
    """
    with open(args.report) as f:
        d = json.load(f)

    s = d.get('summary', {})
    ts = d.get('transaction_stats', {})
    sc = s.get('success_criteria', {})
    last_cycle = last_history_entry(args.report, d)

    lines: list[str] = []
    lines.append('=' * 60)
    lines.append('MONEROSIM SIMULATION SUMMARY')
    lines.append('=' * 60)
    lines.append('')

    # Run info
    lines.append(f'Run:            {args.run_name}')
    lines.append(f'Wall time:      {args.wall_time}')
    lines.append(f'Exit code:      {args.exit_code}')
    lines.append('')

    # Success criteria (tri-state: PASS / FAIL / N/A)
    lines.append('SUCCESS CRITERIA')
    lines.append('-' * 40)
    for key, label in CRITERIA_LABELS.items():
        if key not in sc:
            continue
        lines.append(f'  {label:30s} {criterion_mark(sc[key])}')
    lines.append('')
    lines.append(f'  Result: {criteria_verdict(sc) if sc else "SOME CHECKS FAILED"}')
    lines.append('')

    # Network
    lines.append('NETWORK')
    lines.append('-' * 40)
    # "Nodes online" counts nodes whose daemon answered the last poll; older
    # reports have no responding_nodes and fall back to the polled count.
    polled = s.get("total_nodes", "?")
    lines.append(f'  Nodes online:     {s.get("responding_nodes", polled)}')
    if "responding_nodes" in s:
        lines.append(f'  Nodes polled:     {polled}')
    if s.get("non_responding_nodes"):
        lines.append(f'  Not responding:   {", ".join(s["non_responding_nodes"])}')
    lines.append(f'  Sync:             {s.get("avg_sync_percentage", 0):.0f}%')
    lines.append(f'  Block height:     {s.get("max_height", 0)}')
    lines.append(f'  Blocks mined:     {s.get("total_blocks_mined", 0)}')
    lines.append(f'  Alerts:           {s.get("alert_count", 0)}')
    if "agents_failed_count" in s:
        failed = s.get("agents_failed") or []
        lines.append(f'  Agents failed:    {s["agents_failed_count"]}'
                     + (f' ({", ".join(failed)})' if failed else ''))
        lines.append(f'  Agents with failure events: {s.get("agents_with_failure_events", 0)}')
        if s.get("agents_failed_offline_by_design"):
            lines.append('  Agents failed offline by design (not counted): '
                         + ", ".join(s["agents_failed_offline_by_design"]))
    if s.get("last_poll_sim_time"):
        lines.append(f'  Figures as of:    {s["last_poll_sim_time"]} sim time '
                     f'(last monitor poll, cycle {s.get("last_poll_cycle", "?")})')
    lines.append('')

    # Transactions
    lines.append('TRANSACTIONS')
    lines.append('-' * 40)
    lines.append(f'  Created:          {s.get("total_transactions_created", 0)}')
    lines.append(f'  In blocks:        {s.get("total_transactions_in_blocks", 0)}')
    created_by = ts.get('tx_created_by_node', {})
    if created_by:
        lines.append('')
        lines.append('  Created by:')
        for node, count in sorted(created_by.items()):
            lines.append(f'    {node:20s} {count:>4} txs')
    lines.append('')

    # Per-node status from last monitoring cycle
    if last_cycle:
        node_data = last_cycle.get('node_data', {})
        if node_data:
            lines.append('NODE STATUS (final)')
            lines.append('-' * 40)
            lines.append(
                f'  {"Node":20s} {"Height":>7} {"Balance":>12} {"Conns":>6} {"Pool TXs":>9}'
            )
            for nid in sorted(node_data.keys()):
                ndata = node_data[nid]
                daemon = ndata.get('daemon', {})
                wallet = ndata.get('wallet', {})
                height = daemon.get('height', '-')
                conns = daemon.get('connections', '-')
                pool = daemon.get('tx_pool_size', wallet.get('pool_size', '-'))
                bal = wallet.get('balance', 0)
                if isinstance(bal, (int, float)) and bal > 0:
                    bal_str = f'{bal / 1e12:.2f} XMR'
                else:
                    bal_str = '-'
                lines.append(
                    f'  {nid:20s} {str(height):>7} {bal_str:>12} {str(conns):>6} {str(pool):>9}'
                )
            lines.append('')

    lines.append('=' * 60)

    with open(args.out, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    return 0


def cmd_print_summary_kv(args: argparse.Namespace) -> int:
    """Extract simulation results from final_report.json as KEY=VALUE lines.

    Output format (consumed by `grep '^KEY=' | cut -d= -f2` in run_sim.sh):
        NODES=<int>
        SYNC=<float, 0 dp>
        HEIGHT=<int>
        BLOCKS=<int>
        TX_CREATED=<int>
        TX_IN_BLOCKS=<int>
        WALLETS_FUNDED=<int>
        ALERTS=<int>
        ALL_PASS=yes|no
        CRITERIA=<label>: PASS|FAIL    (one line per success criterion)

    Replaces the heredoc in `print_summary()`.
    """
    try:
        with open(args.report) as f:
            d = json.load(f)
        s = d.get('summary', {})
        ts = d.get('transaction_stats', {})
        sc = s.get('success_criteria', {})

        nodes = s.get('total_nodes', '?')
        sync = s.get('avg_sync_percentage', 0)
        height = s.get('max_height', 0)
        blocks = s.get('total_blocks_mined', 0)
        tx_created = s.get('total_transactions_created', 0)
        tx_in_blocks = s.get('total_transactions_in_blocks', 0)
        alerts = s.get('alert_count', 0)

        # Success criteria (tri-state: PASS / FAIL / N/A)
        all_pass = bool(applicable_criteria(sc)) and all(applicable_criteria(sc).values())
        criteria_lines = []
        for key, label in CRITERIA_LABELS.items():
            if key not in sc:
                continue
            criteria_lines.append(f'{label}: {criterion_mark(sc[key])}')

        # Count wallets that received funds (balance > 0) from last monitoring cycle
        wallets_funded = 0
        last_cycle = last_history_entry(args.report, d)
        if last_cycle:
            for ndata in last_cycle.get('node_data', {}).values():
                w = ndata.get('wallet', {})
                if w and w.get('balance', 0) > 0:
                    wallets_funded += 1

        print(f'NODES={nodes}')
        print(f'SYNC={sync:.0f}')
        print(f'HEIGHT={height}')
        print(f'BLOCKS={blocks}')
        print(f'TX_CREATED={tx_created}')
        print(f'TX_IN_BLOCKS={tx_in_blocks}')
        print(f'WALLETS_FUNDED={wallets_funded}')
        print(f'ALERTS={alerts}')
        print(f'ALL_PASS={"yes" if all_pass else "no"}')
        for line in criteria_lines:
            print(f'CRITERIA={line}')
    except Exception as e:
        print(f'ERROR={e}', file=sys.stderr)
    return 0


# ============================================================
# Argparse plumbing
# ============================================================
def _parse_int_csv(s: str) -> list[int]:
    """Argparse type: comma-separated list of ints. Empty string -> []."""
    s = s.strip()
    if not s:
        return []
    return [int(x) for x in s.split(',')]


def cmd_my_live_runs(args: argparse.Namespace) -> int:
    """One TSV line `run_id  pid  dir` per live run owned by the invoking user.

    Consumed by scripts/build_lib.sh (guard_live_runs): setup.sh and update.sh
    refuse to replace ~/.monerosim/bin under these. Unlike `live-runs` (every
    user's runs, with disk estimates, for the preflight), this lists only this
    user's runs (binaries are per user) and decides liveness with
    run_dirs.run_state, the one place that knows every pid breadcrumb. It looks
    in --archive-base (this checkout's run dirs) and in --tmp-root's
    monerosim-<run_id> namespaces (runs started from any checkout);
    run_id is the dedup key; pid is the process that keeps the run live
    (run_dirs.live_pid): its run_sim.sh, or its Shadow when run_sim.sh is gone.
    """
    uid = os.getuid()
    found: dict[str, tuple[str, Path]] = {}

    def consider(d: Path, run_id: str) -> None:
        if run_id in found:
            return
        try:
            if d.stat().st_uid != uid:
                return
        except OSError:
            return
        if run_dirs.run_state(d) == run_dirs.STATE_LIVE:
            pid = run_dirs.live_pid(d)
            found[run_id] = ('-' if pid is None else str(pid), d)

    base = Path(args.archive_base)
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if d.is_dir() and run_dirs.is_run_dir_name(d.name):
                consider(d, d.name)
    tmp = Path(args.tmp_root)
    if tmp.is_dir():
        for d in sorted(tmp.glob(f'{run_dirs.TMP_PREFIX}*')):
            if d.is_dir():
                consider(d, d.name[len(run_dirs.TMP_PREFIX):])
    for run_id in sorted(found):
        pid, d = found[run_id]
        print(f'{run_id}\t{pid}\t{d}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='run_sim_helpers',
        description='Python helpers extracted from run_sim.sh.',
    )
    sub = p.add_subparsers(dest='cmd', required=True, metavar='<subcommand>')

    # estimate-ramdisk-mb
    p_ram = sub.add_parser(
        'estimate-ramdisk-mb',
        help='Print MB needed for monerod LMDB ramdisk (max(2048, total*per_host)).',
    )
    p_ram.add_argument('--total-monerods', type=int, required=True)
    # Accept float because run_sim.sh passes Python true-division output
    # (e.g. "6.0" from `21600 / 3600`); the original heredoc used it as a
    # plain numeric in `per_host = 100 + (10 * hours)` and `total * per_host`.
    p_ram.add_argument('--sim-hours', type=float, required=True)
    p_ram.set_defaults(func=cmd_estimate_ramdisk_mb)

    # general-key
    p_gk = sub.add_parser(
        'general-key',
        help='Print general.<key> from a config YAML (else --default, else empty).',
    )
    p_gk.add_argument('--config', required=True)
    p_gk.add_argument('--key', required=True)
    p_gk.add_argument('--default', default='')
    p_gk.set_defaults(func=cmd_general_key)

    # check-log-rotation
    p_cl = sub.add_parser(
        'check-log-rotation',
        help='Print a warning line unless general.daemon_defaults.max-log-file-size is 0.',
    )
    p_cl.add_argument('--config', required=True)
    p_cl.set_defaults(func=cmd_check_log_rotation)

    # check-wrapped-binaries
    p_cw = sub.add_parser(
        'check-wrapped-binaries',
        help='Exit 1 and list daemon binaries behind -quiet wrappers that are missing or not executable.',
    )
    p_cw.add_argument('--shadow-config', required=True)
    p_cw.set_defaults(func=cmd_check_wrapped_binaries)

    # pinned-paths
    p_pp = sub.add_parser(
        'pinned-paths',
        help='Print "<shared_dir> <daemon_data_dir>" pinned explicitly in the config YAML ("-" = unset).',
    )
    p_pp.add_argument('config')
    p_pp.set_defaults(func=cmd_pinned_paths)

    # estimate-disk-mb
    p_disk = sub.add_parser(
        'estimate-disk-mb',
        help='Estimate disk usage (MB) for the upcoming run.',
    )
    p_disk.add_argument('--archive-dir', required=True)
    p_disk.add_argument('--num-miners', type=int, required=True)
    p_disk.add_argument('--num-users', type=int, required=True)
    p_disk.add_argument('--num-relays', type=int, required=True)
    p_disk.add_argument('--num-hosts', type=int, required=True)
    # See estimate-ramdisk-mb: sim-hours can be a float ("6.0").
    p_disk.add_argument('--sim-hours', type=float, required=True)
    p_disk.add_argument('--scratch', action='store_true',
                        help='Size for the compressed scratch pool (logs at 1/8).')
    p_disk.add_argument('--config', help="Size from this config's transactions and log levels.")
    p_disk.add_argument('--daemon-stdout', help='keep|discard, overriding the config.')
    p_disk.set_defaults(func=cmd_estimate_disk_mb)

    # live-runs
    p_lr = sub.add_parser(
        'live-runs',
        help='TSV of other live run_sim.sh runs on this box (for the concurrency-aware preflight).',
    )
    p_lr.add_argument('--archive-base', required=True)
    p_lr.add_argument('--exclude-pid', type=int, default=None)
    p_lr.add_argument('--tmp-root', default='/tmp')
    p_lr.set_defaults(func=cmd_live_runs)

    # hms-to-seconds
    p_hms = sub.add_parser(
        'hms-to-seconds',
        help='Convert HH:MM:SS to total seconds.',
    )
    p_hms.add_argument('timestamp')
    p_hms.set_defaults(func=cmd_hms_to_seconds)

    # cpu-plan
    p_cp = sub.add_parser(
        'cpu-plan',
        help='CPUs (taskset list) and worker count for a new Shadow run, '
             'avoiding cores pinned by other live Shadow runs.',
    )
    p_cp.add_argument('--parallelism', type=int, default=0)
    p_cp.add_argument('--hosts', type=int, default=0,
                      help='Host count (estimate) to cap the cores at; 0 = unknown.')
    p_cp.add_argument('--shadow-config', default='',
                      help='Generated Shadow config: count its hosts exactly (overrides --hosts).')
    p_cp.set_defaults(func=cmd_cpu_plan)

    # mem-sample
    p_ms = sub.add_parser(
        'mem-sample',
        help="Append one PSS memory sample of Shadow's process tree to a CSV "
             'and update the memory-stall status file.',
    )
    p_ms.add_argument('--root-pid', type=int, required=True)
    p_ms.add_argument('--shadow-log', required=True)
    p_ms.add_argument('--csv', required=True)
    p_ms.add_argument('--status-file', default='')
    p_ms.add_argument('--stall-minutes', type=float,
                      default=float(os.environ.get('MONEROSIM_STALL_MINUTES', STALL_MINUTES_DEFAULT)),
                      help='Wall minutes of unchanged sim time that count as a stall '
                           '(default 15, or $MONEROSIM_STALL_MINUTES).')
    p_ms.add_argument('--stop-secs', type=int, default=0,
                      help='Configured stop time in sim seconds; a run at or past it is finishing, not stalled.')
    p_ms.add_argument('--disk-path', action='append', default=[],
                      help='A path the run writes to; alert when its filesystem is nearly full (repeatable).')
    p_ms.add_argument('--disk-min-gb', type=float,
                      default=float(os.environ.get('MONEROSIM_DISK_ALERT_GB', DISK_MIN_GB_DEFAULT)))
    p_ms.add_argument('--disk-min-frac', type=float, default=DISK_MIN_FRAC_DEFAULT)
    p_ms.set_defaults(func=cmd_mem_sample)

    # provenance
    p_pv = sub.add_parser(
        'provenance',
        help='Print binary_provenance.txt for a generated run: hashes of every executable it names.',
    )
    p_pv.add_argument('--shadow-config', required=True, help='generated shadow_agents.yaml')
    p_pv.add_argument('--generator', required=True, help='the monerosim binary that generated it')
    p_pv.add_argument('--shadow-bin', required=True)
    p_pv.add_argument('--also', action='append', default=[],
                      help='Another binary to record if it exists (repeatable).')
    p_pv.add_argument('--stale-check-repo', default='',
                      help='Warn if the generator is older than the newest tracked file in this checkout\'s src/.')
    p_pv.set_defaults(func=cmd_provenance)

    # proc-counts
    p_pc = sub.add_parser(
        'proc-counts',
        help="Print 'monerod wallet-rpc shadow' counts for one process tree.",
    )
    p_pc.add_argument('--root-pid', type=int, required=True)
    p_pc.add_argument('--proc', default='/proc', help=argparse.SUPPRESS)
    p_pc.set_defaults(func=cmd_proc_counts)

    # chain-growth-stats
    p_cg = sub.add_parser(
        'chain-growth-stats',
        help='Compute "max X mean Y median Z min W" stats over byte deltas.',
    )
    p_cg.add_argument(
        '--deltas',
        type=_parse_int_csv,
        required=True,
        help='Comma-separated list of byte deltas.',
    )
    p_cg.set_defaults(func=cmd_chain_growth_stats)

    # block-rate
    p_br = sub.add_parser(
        'block-rate',
        help='Emit KEY=VALUE block-rate stats from a bitmonero.log tail.',
    )
    p_br.add_argument(
        '--log',
        required=True,
        help='Path to a live monerod bitmonero.log file.',
    )
    p_br.add_argument(
        '--state-file',
        default=None,
        help='Optional JSON file used to accumulate the run-wide block-interval '
             'histogram across ticks. Created on first call. Without this flag '
             'the helper only emits the live rate stats and skips the histogram.',
    )
    p_br.set_defaults(func=cmd_block_rate)

    # write-summary-report
    p_sr = sub.add_parser(
        'write-summary-report',
        help='Render simulation summary text from final_report.json.',
    )
    p_sr.add_argument('--report', required=True)
    p_sr.add_argument('--out', required=True)
    p_sr.add_argument('--run-name', required=True)
    p_sr.add_argument('--wall-time', required=True, help='Pre-formatted human duration.')
    p_sr.add_argument('--exit-code', required=True)
    p_sr.set_defaults(func=cmd_write_summary_report)

    # print-summary-kv
    p_kv = sub.add_parser(
        'print-summary-kv',
        help='Print KEY=VALUE simulation summary lines from final_report.json.',
    )
    p_kv.add_argument('--report', required=True)
    p_kv.set_defaults(func=cmd_print_summary_kv)

    p_dc = sub.add_parser(
        'daemon-capabilities',
        help='Per-binary patched-flag requirements implied by a config.',
    )
    p_dc.add_argument('--config', required=True)
    p_dc.set_defaults(func=cmd_daemon_capabilities)

    p_sp = sub.add_parser(
        'sim-provenance-check',
        help="Exit 1 (and say why) if a monerod-sim's provenance differs from patches/series.",
    )
    p_sp.add_argument('--binary', required=True)
    p_sp.set_defaults(func=cmd_sim_provenance_check)

    # my-live-runs
    p_mlr = sub.add_parser(
        'my-live-runs',
        help="TSV (run_id, pid, dir) of this user's live runs; setup.sh/update.sh refuse to replace binaries under them.",
    )
    p_mlr.add_argument('--archive-base', required=True)
    p_mlr.add_argument('--tmp-root', default='/tmp')
    p_mlr.set_defaults(func=cmd_my_live_runs)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == '__main__':
    sys.exit(main())
