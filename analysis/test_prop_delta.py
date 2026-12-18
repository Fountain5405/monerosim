"""analysis/prop_delta.py: simulated-midnight latencies (MEAS-12) and logs that
are gzipped or rotated (MEAS-10).

tests/fixtures/B2/midnight/ holds two one-line logs of the same block received at
2000-01-01 23:59:59.900 and 2000-01-02 00:00:00.100 (a true latency of 0.2 s).
tests/fixtures/B2/relay_{a,b}.txt are real lines from a quickstart relay's
XX
first.
"""
import gzip
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prop_delta  # noqa: E402

FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "B2"


def test_parse_ts_keeps_the_date():
    day1 = prop_delta.parse_ts("2000-01-01 23:59:59.900\t[P2P1]\tINFO")
    day2 = prop_delta.parse_ts("2000-01-02 00:00:00.100\t[P2P1]\tINFO")
    assert day2 - day1 == pytest.approx(0.2)
    # cuprate's "2000-01-02T00:00:00.100000Z" form carries the date too
    assert prop_delta.parse_ts("2000-01-02T00:00:00.100000Z  INFO x") - day1 == pytest.approx(0.2)
    assert prop_delta.parse_ts("no timestamp here") is None


def test_parse_ts_on_the_first_day_is_still_seconds_of_day():
    # the CSV's ts column for runs shorter than a day does not change
    assert prop_delta.parse_ts("2000-01-01 01:02:03.500\tx") == 3723.5


def test_latency_across_midnight_is_the_true_latency(tmp_path):
    for node, name in (("monero-a", "a"), ("monero-b", "b")):
        d = tmp_path / node
        d.mkdir()
        shutil.copy(FIX / "midnight" / f"{name}_bitmonero_log.txt", d / "bitmonero.log")
    stats = prop_delta.analyze_run(tmp_path)["stats"]["block"]
    assert stats["n_hashes_multi"] == 1
    assert stats["latency_all"]["max"] == pytest.approx(0.2)


def _relay_run(root: Path, variant: str) -> Path:
    a, b = (FIX / "relay_a.txt").read_text(), (FIX / "relay_b.txt").read_text()
    d = root / variant / "monero-relay-001"
    d.mkdir(parents=True)
    if variant == "plain":
        (d / "bitmonero.log").write_text(a + b)
    elif variant == "gz":
        with gzip.open(d / "bitmonero.log.gz", "wt") as f:
            f.write(a + b)
    else:
        (d / "bitmonero.log-20000101-000100").write_text(a)
        (d / "bitmonero.log").write_text(b)
    return d.parent


@pytest.mark.parametrize("variant", ["gz", "rotated"])
def test_every_piece_of_a_node_log_is_read(tmp_path, variant):
    want = prop_delta.analyze_run(_relay_run(tmp_path, "plain"))
    got = prop_delta.analyze_run(_relay_run(tmp_path, variant))
    assert got["node_counts"] == {"monerod": 1, "cuprate": 0}
    assert len(want["observations"]["block"]) == 1
    assert got["observations"] == want["observations"]
