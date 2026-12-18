"""Tests for scripts/native_mining_check.py reading daemon logs."""
import gzip

from scripts.daemon_output import daemon_log_files
from scripts.native_mining_check import parse_found

LOG_LINE = ("2000-01-01 00:07:27.703\t[miner 0]\tINFO\tglobal\t"
            "src/cryptonote_basic/miner.cpp:648\tFound block "
            "<3eea1d78dd8f9cb0673f56a34cc881751f8574d8f3cff3a010a3ec4de3adcc1a> "
            "at height 1541 for difficulty: 6624\n")


def test_parse_found_reads_gzipped_daemon_log(tmp_path):
    d = tmp_path / "daemon_logs" / "monero-miner-001"
    d.mkdir(parents=True)
    with gzip.open(d / "bitmonero.log.gz", "wt") as f:
        f.write(LOG_LINE)
    (path,) = daemon_log_files(tmp_path, "miner-001")
    blocks = parse_found(path)
    assert [(h, diff) for h, _, diff in blocks] == [(1541, 6624)]
