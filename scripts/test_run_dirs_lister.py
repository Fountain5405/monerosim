"""Tests for run_dirs.list_archived_runs (the wizard menus' one lister)."""
from scripts.run_dirs import list_archived_runs


def test_lists_links_and_dirs_newest_first_with_target_size(tmp_path):
    base, pool = tmp_path / "base", tmp_path / "pool"
    (base / "20260101_000001_a").mkdir(parents=True)
    (base / "20260101_000001_a" / "summary.txt").write_text("x")
    (pool / "20260101_000002_b").mkdir(parents=True)
    (pool / "20260101_000002_b" / "f").write_bytes(b"0" * 10000)
    (base / "20260101_000002_b").symlink_to(pool / "20260101_000002_b")
    (base / "20260101_000003_gone").symlink_to(pool / "missing")
    (base / "stray_file").write_text("not a run")

    runs = list_archived_runs(base)
    assert [r.run_id for r in runs] == ["20260101_000003_gone", "20260101_000002_b", "20260101_000001_a"]
    gone, linked, plain = runs
    assert (gone.state, gone.size) == ("incomplete", 0)
    assert linked.is_link and linked.resolved == (pool / "20260101_000002_b").resolve()
    assert linked.size >= 10000
    assert plain.state == "complete" and not plain.is_link


def test_missing_base_is_empty(tmp_path):
    assert list_archived_runs(tmp_path / "nope") == []
