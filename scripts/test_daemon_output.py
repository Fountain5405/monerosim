"""Tests for scripts/daemon_output.py (finding a host's daemon log files)."""
import gzip

from scripts.daemon_output import daemon_hosts, daemon_log_files, open_text
from scripts.native_mining_check import FOUND

LOG_LINE = ("2000-01-01 00:07:27.703\t[miner 0]\tINFO\tglobal\t"
            "src/cryptonote_basic/miner.cpp:648\tFound block "
            "<3eea1d78dd8f9cb0673f56a34cc881751f8574d8f3cff3a010a3ec4de3adcc1a> "
            "at height 1541 for difficulty: 6624")


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return path


def test_prefers_bitmonero_log_over_stdout(tmp_path):
    d = tmp_path / "daemon_logs" / "monero-miner-001"
    want = [_touch(d / n) for n in
            ("bitmonero.log", "bitmonero.log-20000101", "bitmonero.log-20000102.gz")]
    _touch(tmp_path / "shadow.data" / "hosts" / "miner-001" / "monerod.1000.stdout")
    assert daemon_log_files(tmp_path, "miner-001") == sorted(want)


def test_falls_back_to_monerod_stdout(tmp_path):
    h = tmp_path / "shadow.data" / "hosts" / "miner-001"
    want = [_touch(h / "monerod.1000.stdout"), _touch(h / "monerod.1000.stdout.gz")]
    _touch(h / "monerod.1000.stderr")
    assert daemon_log_files(tmp_path, "miner-001") == sorted(want)


def test_empty_when_neither(tmp_path):
    assert daemon_log_files(tmp_path, "miner-001") == []


def test_daemon_hosts_glob(tmp_path):
    for n in ("relay-001", "relay-002", "miner-001"):
        _touch(tmp_path / "daemon_logs" / f"monero-{n}" / "bitmonero.log")
    assert daemon_hosts(tmp_path, "relay-*") == ["relay-001", "relay-002"]


def test_daemon_hosts_falls_back_to_shadow_hosts(tmp_path):
    for n in ("relay-001", "miner-001"):
        _touch(tmp_path / "shadow.data" / "hosts" / n / "monerod.1000.stdout")
    _touch(tmp_path / "shadow.data" / "hosts" / "relay-002" / "other.txt")
    assert daemon_hosts(tmp_path, "relay-*") == ["relay-001"]


def test_found_regex_matches_log_format():
    m = FOUND.match(LOG_LINE)
    assert m.group(2) == "<3eea1d78dd8f9cb0673f56a34cc881751f8574d8f3cff3a010a3ec4de3adcc1a>"
    assert m.group(3) == "1541"
    assert m.group(4) == "6624"


def test_open_text_reads_gzip(tmp_path):
    p = tmp_path / "a.log.gz"
    with gzip.open(p, "wt") as f:
        f.write("hello\n")
    with open_text(p) as fh:
        assert fh.read() == "hello\n"
    q = tmp_path / "b.log"
    q.write_text("plain\n")
    with open_text(q) as fh:
        assert fh.read() == "plain\n"


def test_quiet_stdout_is_never_returned(tmp_path):
    _touch(tmp_path / "shadow.data" / "hosts" / "miner-001" / "monerod-quiet.1000.stdout")
    assert daemon_log_files(tmp_path, "miner-001") == []
    assert daemon_hosts(tmp_path, "*") == []


def test_live_run_reads_the_daemon_data_dir(tmp_path):
    data = tmp_path / "live_data"
    want = _touch(data / "monero-miner-001" / "bitmonero.log")
    env = tmp_path / "shadow_output" / "run_env.sh"
    env.parent.mkdir()
    env.write_text(f'MONEROSIM_DAEMON_DATA_DIR="{data}"\n')
    _touch(tmp_path / "shadow.data" / "hosts" / "miner-001" / "monerod-quiet.1000.stdout")
    assert daemon_log_files(tmp_path, "miner-001") == [want]
    assert daemon_hosts(tmp_path, "miner-*") == ["miner-001"]


def test_daemon_hosts_merges_logs_and_old_stdout(tmp_path):
    _touch(tmp_path / "daemon_logs" / "monero-relay-001" / "bitmonero.log")
    _touch(tmp_path / "shadow.data" / "hosts" / "relay-002" / "monerod.1000.stdout")
    assert daemon_hosts(tmp_path, "relay-*") == ["relay-001", "relay-002"]
