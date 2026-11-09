"""Find and read a Shadow host's daemon log files in a run directory."""
import gzip
from fnmatch import fnmatch
from pathlib import Path

from scripts.run_dirs import daemon_log_dir

_LOG_PATTERNS = ("bitmonero.log", "bitmonero.log.gz", "bitmonero.log-*")


def _old_stdout(run_dir: Path, host: str) -> set[Path]:
    """Pre-2026-11 console logs. The `-quiet` files are the discard wrapper's
    always-empty stdout and are never returned."""
    host_dir = run_dir / "shadow.data" / "hosts" / host
    return {p for pat in ("monerod*.stdout", "monerod*.stdout.gz")
            for p in host_dir.glob(pat) if "-quiet." not in p.name}


def daemon_log_files(run_dir: Path, host: str) -> list[Path]:
    """The daemon's log files for one Shadow host, sorted. First choice:
    monero-<host>/bitmonero.log, bitmonero.log-* and their .gz forms in
    run_dirs.daemon_log_dir(run_dir): the archived daemon_logs/, else the live
    daemon data dir named in the run's run_env.sh. Fallback, for archives made
    before daemon stdout was discarded (2026-11):
    <run_dir>/shadow.data/hosts/<host>/monerod*.stdout and .gz, never the
    empty monerod-quiet.* files. Empty list if neither exists."""
    run_dir = Path(run_dir)
    log_root = daemon_log_dir(run_dir)
    found = set()
    if log_root is not None:
        found = {p for pat in _LOG_PATTERNS
                 for p in (log_root / f"monero-{host}").glob(pat)}
    return sorted(found or _old_stdout(run_dir, host))


def daemon_hosts(run_dir: Path, host_glob: str) -> list[str]:
    """Sorted host names matching host_glob (fnmatch) that have daemon log
    files: the union of hosts with a monero-<host> directory in the log
    directory and hosts under shadow.data/hosts/ with old monerod*.stdout."""
    run_dir = Path(run_dir)
    log_root = daemon_log_dir(run_dir)
    names = set()
    if log_root is not None:
        names |= {p.name[len("monero-"):] for p in log_root.glob("monero-*")}
    names |= {p.name for p in (run_dir / "shadow.data" / "hosts").glob("*")}
    return sorted(n for n in names
                  if fnmatch(n, host_glob) and daemon_log_files(run_dir, n))


def open_text(path: Path):
    """Text handle, gzip-transparent, errors='replace'."""
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", errors="replace")
    return open(path, errors="replace")
