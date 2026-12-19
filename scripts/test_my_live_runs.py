"""Tests for `run_sim_helpers.py my-live-runs`, the lister behind the live-runs
guard in setup.sh / update.sh (scripts/build_lib.sh: guard_live_runs).

It must list this user's live runs, from the archive and from /tmp namespaces,
once per run id, and decide liveness through run_dirs.run_state. The test
process itself is the stand-in "live" owner; nothing is signalled.
"""
import os
from pathlib import Path

from scripts import run_dirs
from scripts.run_sim_helpers import build_parser


def _run(capsys, base, tmp_root):
    args = build_parser().parse_args(
        ["my-live-runs", "--archive-base", str(base), "--tmp-root", str(tmp_root)])
    assert args.func(args) == 0
    return [line.split("\t") for line in capsys.readouterr().out.strip().splitlines()]


def _owner(d: Path, pid: int, start):
    d.mkdir(parents=True, exist_ok=True)
    (d / ".owner_pid").write_text(f"{pid} {start}\n")


def test_lists_live_runs_once_from_archive_and_tmp(tmp_path, capsys):
    base, tmp_root = tmp_path / "archived_runs", tmp_path / "tmp"
    me = os.getpid()
    start = run_dirs.proc_start_time(me)
    _owner(base / "20260101_000000_a", me, start)
    _owner(tmp_root / "monerosim-20260101_000000_a", me, start)      # same run: one line
    _owner(tmp_root / "monerosim-20260101_000001_other", me, start)  # started from another checkout
    _owner(base / "20260101_000002_dead", 999999, 1)                 # owner gone
    _owner(base / "20260101_000003_reused", me, start + 1)           # pid reused: start differs
    (base / "20260101_000004_done").mkdir()                          # no breadcrumb at all
    (base / "notarun").mkdir()
    rows = _run(capsys, base, tmp_root)
    assert [r[0] for r in rows] == ["20260101_000000_a", "20260101_000001_other"]
    assert rows[0][1] == str(me)
    assert rows[0][2] == str(base / "20260101_000000_a")             # the archive dir wins
    assert rows[1][2] == str(tmp_root / "monerosim-20260101_000001_other")


def test_nothing_live_prints_nothing(tmp_path, capsys):
    args = build_parser().parse_args(
        ["my-live-runs", "--archive-base", str(tmp_path / "nope"), "--tmp-root", str(tmp_path / "nada")])
    assert args.func(args) == 0
    assert capsys.readouterr().out == ""


def test_uses_run_state_so_a_new_breadcrumb_is_seen(tmp_path, capsys, monkeypatch):
    """Liveness is run_dirs.run_state's call, not this lister's: whatever it
    calls live is listed (e.g. a detached Shadow once run_state reads
    .shadow_pid), with pid '-' when .owner_pid names nothing."""
    base = tmp_path / "archived_runs"
    d = base / "20260101_000005_detached"
    d.mkdir(parents=True)
    monkeypatch.setattr(run_dirs, "run_state", lambda p, *a, **k: run_dirs.STATE_LIVE)
    rows = _run(capsys, base, tmp_path / "tmp")
    assert rows == [["20260101_000005_detached", "-", str(d)]]


def test_a_detached_run_prints_its_shadow_pid_not_the_dead_owner(tmp_path, capsys):
    """run_sim.sh gone, Shadow alive: the pid shown is the one that is alive."""
    base, tmp_root = tmp_path / "archived_runs", tmp_path / "tmp"
    me = os.getpid()
    d = base / "20260101_000000_detached"
    _owner(d, 999999, 1)                                             # dead run_sim.sh
    (d / ".shadow_pid").write_text(f"{me} {run_dirs.proc_start_time(me)}\n")
    rows = _run(capsys, base, tmp_root)
    assert [r[:2] for r in rows] == [["20260101_000000_detached", str(me)]]
