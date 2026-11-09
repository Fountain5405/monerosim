"""Find and read a Shadow host's daemon log files in a run directory."""
import gzip
from fnmatch import fnmatch
from pathlib import Path


def daemon_log_files(run_dir: Path, host: str) -> list[Path]:
    """The daemon's log files for one Shadow host, sorted. First choice:
    <run_dir>/daemon_logs/monero-<host>/bitmonero.log, bitmonero.log-* and
    their .gz forms. Fallback, for archives made before daemon stdout was
    discarded (2026-11): <run_dir>/shadow.data/hosts/<host>/monerod*.stdout
    and .gz. Empty list if neither exists."""
    run_dir = Path(run_dir)
    log_dir = run_dir / "daemon_logs" / f"monero-{host}"
    found = {p for pat in ("bitmonero.log", "bitmonero.log.gz", "bitmonero.log-*")
             for p in log_dir.glob(pat)}
    if not found:
        host_dir = run_dir / "shadow.data" / "hosts" / host
        found = {p for pat in ("monerod*.stdout", "monerod*.stdout.gz")
                 for p in host_dir.glob(pat)}
    return sorted(found)


def daemon_hosts(run_dir: Path, host_glob: str) -> list[str]:
    """Host names matching host_glob (fnmatch) that have daemon log files,
    from daemon_logs/monero-* first, else shadow.data/hosts/*."""
    run_dir = Path(run_dir)
    names = [p.name[len("monero-"):] for p in (run_dir / "daemon_logs").glob("monero-*")]
    if not names:
        names = [p.name for p in (run_dir / "shadow.data" / "hosts").glob("*")]
    return sorted(n for n in names
                  if fnmatch(n, host_glob) and daemon_log_files(run_dir, n))


def open_text(path: Path):
    """Text handle, gzip-transparent, errors='replace'."""
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", errors="replace")
    return open(path, errors="replace")
