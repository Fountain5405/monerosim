"""Find and read a Shadow host's daemon log files in a run directory.

Command line, for shell scripts (run from the repository root):

    venv/bin/python -m scripts.daemon_output hosts RUN_DIR [HOST_GLOB]
    venv/bin/python -m scripts.daemon_output cat RUN_DIR HOST

`hosts` prints one daemon host per line; `cat` writes the host's whole
daemon log to stdout, oldest file first, gzip-transparent. Both work on an
archived run and on a live one, and on archives from before daemon stdout
was discarded. Both exit 1 with a message on stderr when they find nothing.
"""
import argparse
import gzip
import shutil
import sys
from fnmatch import fnmatch
from pathlib import Path

# Run as a file, scripts/ is sys.path[0] and `scripts` would resolve to the
# editable install's checkout; this checkout's root goes first.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.run_dirs import daemon_log_dir  # noqa: E402

LOG_PATTERNS = ("bitmonero.log", "bitmonero.log.gz", "bitmonero.log-*")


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
        found = {p for pat in LOG_PATTERNS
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


def oldest_first(files: list[Path]) -> list[Path]:
    """Rotated logs (bitmonero.log-<time>, which sort by time) before the
    current bitmonero.log; old stdout files in name order."""
    return sorted(files, key=lambda p: (p.name in ("bitmonero.log", "bitmonero.log.gz"), p.name))



# Old private names, kept for any outside importer.
_LOG_PATTERNS = LOG_PATTERNS
_oldest_first = oldest_first

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.daemon_output",
                                 description="List daemon hosts or print a host's daemon log.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hosts", help="daemon hosts with logs, one per line")
    h.add_argument("run_dir", type=Path)
    h.add_argument("host_glob", nargs="?", default="*")
    c = sub.add_parser("cat", help="a host's whole daemon log, oldest file first")
    c.add_argument("run_dir", type=Path)
    c.add_argument("host")
    a = ap.parse_args(argv)
    if a.cmd == "hosts":
        hosts = daemon_hosts(a.run_dir, a.host_glob)
        if not hosts:
            print(f"no daemon logs under {a.run_dir} for hosts {a.host_glob}", file=sys.stderr)
            return 1
        print("\n".join(hosts))
        return 0
    files = daemon_log_files(a.run_dir, a.host)
    if not files:
        print(f"no daemon logs for {a.host} under {a.run_dir}", file=sys.stderr)
        return 1
    for f in oldest_first(files):
        with open_text(f) as fh:
            shutil.copyfileobj(fh, sys.stdout)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:          # `... | head` closed the pipe early
        import os
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
