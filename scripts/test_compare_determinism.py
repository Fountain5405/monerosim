"""compare_determinism.py: wall-clock time is metadata, never part of the comparison (MEAS-11)."""
import copy
import json

import pytest

from scripts.compare_determinism import compare_fingerprints, main

BASE = {
    "version": 1,
    "summary": {"num_nodes": 15, "total_blocks_mined": 179, "total_txs_created": 195,
                "total_txs_included": 195},
    "block_heights": {"mined": [1, 2, 3], "max_height": 179},
    "per_node_counts": {"miner-001": {"blocks_mined": 32, "txs_created": 6}},
    "overall_success": True,
    "metadata": {"wall_clock_seconds": 1523.4, "wall_clock_formatted": "25m 23s"},
}


def test_fingerprints_differing_only_in_wall_clock_match():
    other = copy.deepcopy(BASE)
    other["metadata"] = {"wall_clock_seconds": 9999.1, "wall_clock_formatted": "2h 46m 39s"}
    assert compare_fingerprints(BASE, other) == (True, [])


def test_old_format_fingerprints_with_wall_clock_in_summary_also_match():
    a, b = copy.deepcopy(BASE), copy.deepcopy(BASE)
    del a["metadata"], b["metadata"]
    a["summary"].update(wall_clock_seconds=1.5, wall_clock_formatted="1s")
    b["summary"].update(wall_clock_seconds=2.5, wall_clock_formatted="2s")
    assert compare_fingerprints(a, b) == (True, [])


def test_a_real_difference_still_mismatches():
    other = copy.deepcopy(BASE)
    other["summary"]["total_txs_created"] = 191
    match, diffs = compare_fingerprints(BASE, other)
    assert not match and diffs == ["summary.total_txs_created: 195 != 191"]


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    other = copy.deepcopy(BASE)
    other["metadata"]["wall_clock_seconds"] = 5.0
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(BASE))
    b.write_text(json.dumps(other))
    monkeypatch.setattr("sys.argv", ["compare_determinism.py", str(a), str(b)])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 0 and "RESULT: MATCH" in capsys.readouterr().out
    other["summary"]["num_nodes"] = 14
    b.write_text(json.dumps(other))
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
