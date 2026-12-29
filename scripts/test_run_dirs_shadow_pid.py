"""run_dirs.py: a run is live while its Shadow (.shadow_pid) lives, whatever
happened to its run_sim.sh (.owner_pid). Fake /proc, like test_run_dirs.py."""
import pytest

from scripts.run_dirs import list_live_runs, live_pid, run_state


@pytest.fixture
def proc(tmp_path):
    p = tmp_path / "proc"
    p.mkdir()
    return p


def _alive(proc_root, pid, starttime):
    d = proc_root / str(pid)
    d.mkdir()
    rest = "S 1 1 1 0 -1 4194304 0 0 0 0 0 0 0 0 20 0 1 0 " + str(starttime)
    (d / "stat").write_text(f"{pid} (shadow) {rest}\n")


def _run(base, name, *, owner=None, shadow=None, complete=False):
    d = base / name
    d.mkdir(parents=True)
    if owner is not None:
        (d / ".owner_pid").write_text(f"{owner}\n")
    if shadow is not None:
        (d / ".shadow_pid").write_text(f"{shadow}\n")
    if complete:
        (d / "summary.txt").write_text("Exit code: 0\n")
    return d


def test_dead_owner_live_shadow_is_live(tmp_path, proc):
    _alive(proc, 700, 5000)
    d = _run(tmp_path, "20260101_000000_a", owner="600 4000", shadow="700 5000")
    assert run_state(d, proc) == "live"
    assert live_pid(d, proc) == 700


def test_live_owner_wins_over_shadow(tmp_path, proc):
    _alive(proc, 600, 4000)
    _alive(proc, 700, 5000)
    d = _run(tmp_path, "20260101_000000_a", owner="600 4000", shadow="700 5000")
    assert live_pid(d, proc) == 600


def test_shadow_pid_reused_by_another_process_is_not_live(tmp_path, proc):
    _alive(proc, 700, 9999)   # same pid, later start: not the run's Shadow
    d = _run(tmp_path, "20260101_000000_a", owner="600 4000", shadow="700 5000")
    assert run_state(d, proc) == "incomplete"
    assert live_pid(d, proc) is None


def test_both_gone_with_summary_is_complete_once_shadow_pid_is_removed(tmp_path, proc):
    d = _run(tmp_path, "20260101_000000_a", owner="600 4000", shadow="700 5000", complete=True)
    assert run_state(d, proc) == "incomplete"     # the archive failed or was cut short
    (d / ".shadow_pid").unlink()                    # run_sim.sh: the run is archived
    assert run_state(d, proc) == "complete"


def test_shadow_start_zero_is_never_live(tmp_path, proc):
    """write_pid_file records start 0 for a pid that was already gone."""
    _alive(proc, 700, 5000)
    d = _run(tmp_path, "20260101_000000_a", shadow="700 0")
    assert run_state(d, proc) == "incomplete"


def test_list_live_runs_includes_a_detached_shadow(tmp_path, proc):
    _alive(proc, 700, 5000)
    _alive(proc, 800, 6000)
    base = tmp_path / "archived_runs"
    tmp_root = tmp_path / "tmp"
    # run dir + namespace, run_sim.sh gone, Shadow alive
    _run(base, "20260101_000000_detached", owner="600 4000", shadow="700 5000")
    _run(tmp_root, "monerosim-20260101_000000_detached", owner="600 4000", shadow="700 5000")
    # namespace only (another checkout), Shadow alive
    _run(tmp_root, "monerosim-20260101_010000_other", owner="601 4000", shadow="800 6000")
    # both gone
    _run(base, "20260101_020000_dead", owner="602 4000", shadow="900 7000")

    runs = list_live_runs(base, tmp_root=tmp_root, proc_root=proc)
    assert [(r.run_id, r.pid, r.source) for r in runs] == [
        ("20260101_000000_detached", 700, "archive"),
        ("20260101_010000_other", 800, "tmp"),
    ]


def test_list_live_runs_still_excludes_the_callers_own_run(tmp_path, proc):
    _alive(proc, 600, 4000)
    _alive(proc, 700, 5000)
    base = tmp_path / "archived_runs"
    (tmp_path / "tmp").mkdir()
    _run(base, "20260101_000000_me", owner="600 4000", shadow="700 5000")
    assert list_live_runs(base, tmp_root=tmp_path / "tmp", exclude_pid=600, proc_root=proc) == []


# A malformed or empty pid file must read the same in bash (run_dir_lib.sh,
# pid_file_is_live) and here. Real /proc, this test process as the pid.
_MALFORMED = [
    ("", False),                 # empty (disk full at launch)
    ("\n", False),
    ("{pid}", True),             # legacy one-token file: existence only
    ("{pid} {start}", True),
    ("{pid} 1", False),          # another start time
    ("{pid} x", True),           # malformed start: existence only
    ("x {start}", False),        # malformed pid
    ("{pid} {start} extra", True),
    ("{pid} 1 extra", False),    # a third token does not hide the start time
    ("{pid}\n1\n", False),       # nor does a newline
]


@pytest.mark.parametrize("template,live", _MALFORMED)
def test_malformed_pid_file_reads_the_same_in_bash_and_python(tmp_path, template, live):
    import os
    import subprocess
    from pathlib import Path

    from scripts.run_dirs import proc_start_time

    pid = os.getpid()
    d = tmp_path / "20260101_000000_a"
    d.mkdir()
    (d / ".shadow_pid").write_text(template.format(pid=pid, start=proc_start_time(pid)))
    lib = Path(__file__).resolve().parent / "run_dir_lib.sh"
    bash = subprocess.run(
        ["bash", "-c", 'source "$1"; pid_file_is_live "$2"', "_", str(lib), str(d / ".shadow_pid")]
    ).returncode == 0
    assert (live_pid(d) is not None) == live
    assert bash == live
