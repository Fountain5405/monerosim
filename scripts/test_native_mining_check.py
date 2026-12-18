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


# --- no relay log read: n/a, not PASS (MEAS-14) ---------------------------------

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _found(h):
    return LOG_LINE.replace("at height 1541", f"at height {h}").replace(
        "00:07:27.703", f"00:{h % 60:02d}:27.703").replace("for difficulty: 6624", "for difficulty: 240")


def _run(tmp_path, with_relay):
    d = tmp_path / "daemon_logs" / "monero-miner-001"
    d.mkdir(parents=True)
    (d / "bitmonero.log").write_text("".join(_found(h) for h in range(1, 12)))
    if with_relay:
        r = tmp_path / "daemon_logs" / "monero-relay-001"
        r.mkdir()
        (r / "bitmonero.log").write_text("2000-01-01 00:01:00.000\t[P2P0]\tINFO\tglobal\tsrc/x.cpp:1\tfine\n")
    p = subprocess.run([sys.executable, "scripts/native_mining_check.py", str(tmp_path),
                        "--miners", "miner-001:2", "--last", "5"],
                       cwd=REPO, capture_output=True, text=True)
    return next(line for line in p.stdout.splitlines() if line.startswith("PoW rejections on relays"))


def test_no_relay_logs_is_not_a_pass(tmp_path):
    line = _run(tmp_path, with_relay=False)
    assert "n/a (no relay logs)" in line and "PASS" not in line


def test_a_clean_relay_log_is_a_pass(tmp_path):
    assert _run(tmp_path, with_relay=True).rstrip().endswith("PASS")
