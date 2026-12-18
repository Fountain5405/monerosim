"""analysis/conn_matrix.py reads every piece of a monerod node's log (MEAS-10).

The log is plain, gzipped (scripts/compress_archives.sh) or rotated into
bitmonero.log-<time> pieces plus bitmonero.log. tests/fixtures/B2/relay_{a,b}.txt
are real lines from a quickstart relay's bitmonero.log (peer tokens such as
`[1.0.0.10:18080 OUT]`), the older piece first.
"""
import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conn_matrix  # noqa: E402

FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "B2"
PEERS = {"1.0.0.10": {"OUT"}, "2.0.0.10": {"OUT"}, "192.99.8.110": {"OUT"},
         "176.9.0.187": {"IN"}, "177.0.0.10": {"IN"}}


def node_dir(root: Path, variant: str) -> Path:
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
    return d


@pytest.mark.parametrize("variant", ["plain", "gz", "rotated"])
def test_every_piece_of_a_monerod_log_is_read(tmp_path, variant):
    impl, logs = conn_matrix.detect_impl_and_logs(node_dir(tmp_path, variant))
    assert impl == "monerod"
    assert conn_matrix.peers_for_node(impl, logs) == PEERS


@pytest.mark.parametrize("variant", ["gz", "rotated"])
def test_time_window_applies_to_gzipped_and_rotated_logs(tmp_path, variant):
    impl, logs = conn_matrix.detect_impl_and_logs(node_dir(tmp_path, variant))
    peers = conn_matrix.peers_for_node(impl, logs, r"^2000-01-01 00:06:")
    assert set(peers) == {"1.0.0.10", "2.0.0.10", "192.99.8.110"}


def test_detect_impl_and_log_still_returns_one_path_for_plain_logs(tmp_path):
    # analysis/topology_metrics.py opens the path it gets
    d = node_dir(tmp_path, "plain")
    assert conn_matrix.detect_impl_and_log(d) == ("monerod", d / "bitmonero.log")
