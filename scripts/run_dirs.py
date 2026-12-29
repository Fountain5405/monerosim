"""
run_dirs.py - locate and classify monerosim run directories.

Since 2026-09 every run_sim.sh run lives, for its whole life, in one
directory: <archive base>/<run_id>/ where run_id = YYYYmmdd_HHMMSS_<name>[_N].
Out-of-band tools resolve "which run" through resolve_run_dir():

    1. an explicit path given by the caller;
    2. $MONEROSIM_RUN_DIR (run_sim.sh exports it to its children);
    3. the newest run directory under the archive base
       ($MONEROSIM_ARCHIVE_BASE, default <checkout>/archived_runs).

A run's state comes from the breadcrumbs run_sim.sh leaves:
    .owner_pid   -> "live" while /proc/<pid> exists AND, when .owner_pid's
                    second token (process start time) is present, that pid
                    still has that exact start time (guards against pid reuse)
    .shadow_pid  -> same format, for the run's Shadow: also "live", so a run
                    whose run_sim.sh died while Shadow runs on stays live
    .failed_before_launch -> "failed" when no pid is live: the build, generation
                    or a binary check failed before Shadow started; nothing ran
    summary.txt  -> "complete", unless .shadow_pid is still there: run_sim.sh
                    removes that once the run is archived
    none of these -> "incomplete" (crashed, killed, --no-archive, or an
                    archive that failed or was cut short)

scripts/run_dir_lib.sh is the bash twin of this module; keep them in sync.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping, Optional

ARCHIVE_BASE_ENV = "MONEROSIM_ARCHIVE_BASE"
RUN_DIR_ENV = "MONEROSIM_RUN_DIR"
RUN_ID_RE = re.compile(r"^(\d{8})_(\d{6})_")
OWNER_PID_FILE = ".owner_pid"
SHADOW_PID_FILE = ".shadow_pid"
COMPLETE_MARKER = "summary.txt"
FAILED_MARKER = ".failed_before_launch"
RUN_ENV_FILE = Path("shadow_output") / "run_env.sh"
TMP_PREFIX = "monerosim-"

STATE_LIVE = "live"
STATE_FAILED = "failed"
STATE_COMPLETE = "complete"
STATE_INCOMPLETE = "incomplete"


class RunDirNotFound(Exception):
    """No run directory could be resolved."""


def default_archive_base(env: Mapping[str, str] = os.environ) -> Path:
    override = env.get(ARCHIVE_BASE_ENV)
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "archived_runs"


def proc_start_time(pid: int, proc_root: Path = Path("/proc")) -> Optional[int]:
    """Field 22 of /proc/<pid>/stat (process start time in clock ticks since
    boot), or None if the pid or its stat file doesn't exist. comm (field 2)
    is parenthesized and may itself contain ") ", so the safe parse (per
    proc(5)) is to split on the LAST ") " in the line; starttime is then the
    20th field of what remains (fields 3..22 overall = 20 fields)."""
    try:
        text = (proc_root / str(pid) / "stat").read_text()
    except OSError:
        return None
    rest = text.rpartition(") ")[2]
    fields = rest.split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def pid_alive(pid: int, proc_root: Path = Path("/proc"), start: Optional[int] = None) -> bool:
    """True if a process with this pid exists. /proc rather than os.kill so a
    process owned by another user (EPERM) still counts as alive. When `start`
    is given (the recorded process start time), the pid must ALSO still have
    that exact start time -- guards against pid reuse; an unreadable stat
    file counts as dead in that case."""
    if not (proc_root / str(pid)).exists():
        return False
    if start is None:
        return True
    return proc_start_time(pid, proc_root) == start


def _pid_file(path: Path) -> tuple[Optional[int], Optional[int]]:
    """(pid, start time) from a "<pid> <starttime>" file; None for a token
    that is missing or malformed (a legacy file has no start time)."""
    try:
        tokens = path.read_text().split()
    except OSError:
        return None, None
    out: list[Optional[int]] = []
    for tok in (tokens + ["", ""])[:2]:
        try:
            out.append(int(tok))
        except ValueError:
            out.append(None)
    return out[0], out[1]


def owner_pid(run_dir: Path) -> Optional[int]:
    return _pid_file(run_dir / OWNER_PID_FILE)[0]


def owner_start(run_dir: Path) -> Optional[int]:
    """The recorded process start time (second token of .owner_pid), or None
    for legacy single-token files or an unreadable/malformed one."""
    return _pid_file(run_dir / OWNER_PID_FILE)[1]


def live_pid(run_dir: Path, proc_root: Path = Path("/proc")) -> Optional[int]:
    """The pid that keeps this run live: its run_sim.sh (.owner_pid) if that
    is alive, else its Shadow (.shadow_pid) if that is alive, else None."""
    for name in (OWNER_PID_FILE, SHADOW_PID_FILE):
        pid, start = _pid_file(run_dir / name)
        if pid is not None and pid_alive(pid, proc_root, start):
            return pid
    return None


def run_state(run_dir: Path, proc_root: Path = Path("/proc")) -> str:
    if live_pid(run_dir, proc_root) is not None:
        return STATE_LIVE
    if (run_dir / FAILED_MARKER).is_file():
        return STATE_FAILED
    if (run_dir / COMPLETE_MARKER).is_file() and not (run_dir / SHADOW_PID_FILE).exists():
        return STATE_COMPLETE
    return STATE_INCOMPLETE


def is_run_dir_name(name: str) -> bool:
    return RUN_ID_RE.match(name) is not None


def newest_run_dir(base: Path) -> Optional[Path]:
    if not base.is_dir():
        return None
    names = sorted(p.name for p in base.iterdir() if p.is_dir() and is_run_dir_name(p.name))
    return base / names[-1] if names else None


def resolve_run_dir(
    explicit: Optional[str] = None,
    *,
    base: Optional[Path] = None,
    env: Mapping[str, str] = os.environ,
) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_dir():
            raise RunDirNotFound(f"not a directory: {explicit}")
        return p
    from_env = env.get(RUN_DIR_ENV)
    if from_env:
        p = Path(from_env).resolve()
        if not p.is_dir():
            raise RunDirNotFound(f"${RUN_DIR_ENV}={from_env} is not a directory")
        return p
    base = base if base is not None else default_archive_base(env)
    newest = newest_run_dir(base)
    if newest is None:
        raise RunDirNotFound(
            f"no run directory: none given, ${RUN_DIR_ENV} unset, and nothing under {base}"
        )
    return newest.resolve()


def announce(run_dir: Path, file=None) -> str:
    """Print (and return) 'run: <dir> (<state>)'. `file` defaults to the
    *current* sys.stderr, looked up at call time rather than baked into the
    default argument, so it plays nicely with test capture fixtures that
    monkeypatch sys.stderr per-test."""
    if file is None:
        file = sys.stderr
    line = f"run: {run_dir} ({run_state(run_dir)})"
    print(line, file=file)
    return line


def run_id_started(run_id: str) -> Optional[datetime]:
    m = RUN_ID_RE.match(run_id)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def read_run_env(run_dir: Path) -> dict[str, str]:
    """Parse the KEY="value" lines run_sim.sh writes to <run>/shadow_output/run_env.sh."""
    out: dict[str, str] = {}
    try:
        text = (run_dir / RUN_ENV_FILE).read_text()
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r'^([A-Z_][A-Z0-9_]*)="(.*)"$', line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def daemon_log_dir(run_dir: Path) -> Optional[Path]:
    """Where this run's monero-*/bitmonero.log files are right now:
    the archived daemon_logs/ if present, else the live /tmp namespace
    named in run_env.sh if it already holds logs, else None."""
    archived = run_dir / "daemon_logs"
    if archived.is_dir():
        return archived
    live = read_run_env(run_dir).get("MONEROSIM_DAEMON_DATA_DIR")
    if live and any(Path(live).glob("monero-*/bitmonero.log")):
        return Path(live)
    return None


@dataclass
class LiveRun:
    run_id: str
    pid: int
    source: str                  # "archive" (run dir known) or "tmp" (namespace only)
    run_dir: Optional[Path]
    tmp_dir: Optional[Path]
    started: Optional[datetime]


def list_live_runs(
    base: Path,
    *,
    tmp_root: Path = Path("/tmp"),
    exclude_pid: Optional[int] = None,
    proc_root: Path = Path("/proc"),
) -> list[LiveRun]:
    """Every live run (run_sim.sh or Shadow alive, see live_pid) other than
    the one owned by exclude_pid, found via <base>/*/ and
    <tmp_root>/monerosim-*/, deduplicated by run id and sorted by run id.
    LiveRun.pid is the run_sim.sh pid, or the Shadow pid when run_sim.sh is
    gone."""
    found: dict[str, LiveRun] = {}
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if not d.is_dir() or not is_run_dir_name(d.name):
                continue
            pid = live_pid(d, proc_root)
            if pid is None or (exclude_pid is not None and owner_pid(d) == exclude_pid):
                continue
            tmp = tmp_root / f"{TMP_PREFIX}{d.name}"
            if not tmp.is_dir():
                # A pool-linked run keeps its namespace on the pool; run_env.sh names it.
                env_dir = read_run_env(d).get("MONEROSIM_DAEMON_DATA_DIR")
                tmp = Path(env_dir) if env_dir else tmp
            found[d.name] = LiveRun(d.name, pid, "archive", d, tmp if tmp.is_dir() else None,
                                    run_id_started(d.name))
    if tmp_root.is_dir():
        for d in sorted(tmp_root.glob(f"{TMP_PREFIX}*")):
            run_id = d.name[len(TMP_PREFIX):]
            if run_id in found or not d.is_dir():
                continue
            pid = live_pid(d, proc_root)
            if pid is None or (exclude_pid is not None and owner_pid(d) == exclude_pid):
                continue
            found[run_id] = LiveRun(run_id, pid, "tmp", None, d, run_id_started(run_id))
    return [found[k] for k in sorted(found)]


@dataclass
class ArchivedRun:
    run_id: str
    state: str                   # live | failed | complete | incomplete (via run_state)
    size: int                    # bytes of the resolved target (du -sb)
    path: Path                   # <base>/<run_id>; a symlink for --zfs-scratch runs
    resolved: Path               # where the data really is
    is_link: bool


def _tree_size(path: Path) -> int:
    """`du -sb` of path: apparent bytes, directory entries included, 0 when unreadable."""
    import subprocess
    try:
        out = subprocess.run(["du", "-sb", "--", str(path)], capture_output=True,
                             text=True, stdin=subprocess.DEVNULL).stdout
        return int(out.split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def list_archived_runs(base: Path, *, proc_root: Path = Path("/proc")) -> list[ArchivedRun]:
    """Every directory under base, symlinks (scratch-pool runs) included,
    newest first. A dangling link is listed (state incomplete, size 0) so it
    can be cleaned up. The one lister behind start_here.sh's archive menus."""
    runs: list[ArchivedRun] = []
    if not base.is_dir():
        return runs
    for d in base.iterdir():
        link = d.is_symlink()
        if not (d.is_dir() or link):
            continue
        resolved = Path(os.path.realpath(d))
        ok = resolved.is_dir()
        runs.append(ArchivedRun(
            d.name, run_state(d, proc_root) if ok else STATE_INCOMPLETE,
            _tree_size(resolved) if ok else 0, d, resolved, link))
    return sorted(runs, key=lambda r: r.run_id, reverse=True)


def _main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="TSV: id, state, size_bytes, path, resolved_path")
    ls.add_argument("--base", help="archive base (default: $MONEROSIM_ARCHIVE_BASE or <checkout>/archived_runs)")
    ls.add_argument("--sort", choices=("name", "size"), default="name",
                    help="name: newest first (default); size: largest first")
    args = ap.parse_args(argv)
    base = Path(args.base) if args.base else default_archive_base()
    runs = list_archived_runs(base)
    if args.sort == "size":
        runs.sort(key=lambda r: r.size, reverse=True)
    for r in runs:
        print(f"{r.run_id}\t{r.state}\t{r.size}\t{r.path}\t{r.resolved}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
