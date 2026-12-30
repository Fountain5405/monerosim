"""compress_archives.sh gzips finished runs' daemon logs in place and never touches a live run."""
import gzip
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "compress_archives.sh"
DEAD = 2**31 - 1  # a pid that cannot exist


def _run_dir(base, name, *, owner, nodes=("monero-miner-001", "monero-relay-001"), dump=False):
    a = base / name
    for n in nodes:
        d = a / "daemon_logs" / n
        d.mkdir(parents=True)
        (d / "bitmonero.log").write_text(f"{n} log line\n" * 1000)
        if dump:
            (d / "peerlist_dump.jsonl").write_text('{"t": 1, "white": []}\n' * 100)
    (a / ".owner_pid").write_text(str(owner))
    return a


def _run(args, base=None):
    env = dict(os.environ)
    if base is not None:
        env["MONEROSIM_ARCHIVE_BASE"] = str(base)
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, cwd=ROOT, env=env)


def _log(a, node="monero-relay-001"):
    return a / "daemon_logs" / node / "bitmonero.log"


def test_finished_run_is_compressed_in_place(tmp_path):
    a = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    r = _run([str(a)])
    assert r.returncode == 0, r.stderr
    for node in ("monero-miner-001", "monero-relay-001"):
        gz = Path(str(_log(a, node)) + ".gz")
        assert not _log(a, node).exists()
        assert gzip.open(gz, "rt").read() == f"{node} log line\n" * 1000


def test_live_run_is_untouched(tmp_path):
    a = _run_dir(tmp_path, "20261004_120000_live", owner=os.getpid())
    r = _run([str(a)])
    assert "LIVE" in r.stderr
    assert _log(a).exists() and not Path(str(_log(a)) + ".gz").exists()


def _unarchived(a, *, daemon_data_dir):
    (a / ".shadow_pid").write_text(f"{DEAD - 1} 1\n")
    (a / "shadow_output").mkdir()
    (a / "shadow_output" / "run_env.sh").write_text(f'MONEROSIM_DAEMON_DATA_DIR="{daemon_data_dir}"\n')


def test_run_whose_daemon_data_is_gone_is_compressed(tmp_path):
    # Killed, never archived, /tmp cleared since: --finish refuses it, so there is nothing to wait for.
    a = _run_dir(tmp_path, "20261004_120000_killed", owner=DEAD)
    _unarchived(a, daemon_data_dir=tmp_path / "gone")
    r = _run([str(a)])
    assert r.returncode == 0 and "--finish" not in r.stderr
    assert not _log(a).exists() and Path(str(_log(a)) + ".gz").exists()


def test_run_that_is_not_archived_is_untouched(tmp_path):
    # --finish still has to move the whole log over what is here.
    a = _run_dir(tmp_path, "20261004_120000_failed", owner=DEAD)
    _unarchived(a, daemon_data_dir=tmp_path)
    b = _run_dir(tmp_path, "20261004_130000_done", owner=DEAD)
    r = _run([str(a), str(b)])
    assert "--finish" in r.stderr
    assert _log(a).exists() and not Path(str(_log(a)) + ".gz").exists()
    assert not _log(b).exists() and Path(str(_log(b)) + ".gz").exists()


def test_dry_run_changes_nothing(tmp_path):
    a = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    r = _run(["--dry-run", str(a)])
    assert r.returncode == 0, r.stderr
    assert "WOULD COMPRESS 2 files" in r.stdout
    assert _log(a).exists() and not Path(str(_log(a)) + ".gz").exists()


def test_no_args_covers_every_run_under_the_archive_base(tmp_path):
    done = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    live = _run_dir(tmp_path, "20261004_130000_live", owner=os.getpid())
    r = _run([], base=tmp_path)
    assert r.returncode == 0, r.stderr
    assert not _log(done).exists() and Path(str(_log(done)) + ".gz").exists()
    assert _log(live).exists()


def test_compresses_a_run_reached_through_a_link_and_skips_a_dangling_one(tmp_path):
    target = _run_dir(tmp_path / "pool", "20261004_120000_done", owner=DEAD)
    base = tmp_path / "archived_runs"
    base.mkdir()
    (base / "20261004_120000_done").symlink_to(target)
    (base / "20261004_130000_gone").symlink_to(tmp_path / "pool" / "missing")
    r = _run([], base=base)
    assert r.returncode == 0, r.stderr
    assert not _log(target).exists() and Path(str(_log(target)) + ".gz").exists()


def test_peerlist_dumps_only_with_flag(tmp_path):
    a = _run_dir(tmp_path, "20261004_120000_ecl", owner=DEAD, dump=True)
    dump = a / "daemon_logs" / "monero-relay-001" / "peerlist_dump.jsonl"
    _run([str(a)])
    assert dump.exists()
    r = _run(["--peerlist-dumps", str(a)])
    assert r.returncode == 0, r.stderr
    assert not dump.exists() and Path(str(dump) + ".gz").exists()


def test_rotated_logs_compressed_existing_gz_kept_and_rerun_is_noop(tmp_path):
    a = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    d = a / "daemon_logs" / "monero-relay-001"
    (d / "bitmonero.log-2026-10-04-01-00-00").write_text("rotated\n" * 100)
    (d / "bitmonero.log-2026-10-03-01-00-00.gz").write_bytes(gzip.compress(b"older\n"))
    assert _run([str(a)]).returncode == 0
    assert (d / "bitmonero.log-2026-10-04-01-00-00.gz").exists()
    assert gzip.open(d / "bitmonero.log-2026-10-03-01-00-00.gz", "rt").read() == "older\n"
    assert not (d / "bitmonero.log-2026-10-03-01-00-00.gz.gz").exists()
    r = _run([str(a)])
    assert r.returncode == 0, r.stderr
    assert "nothing to compress" in r.stdout


def test_monerod_stdout_compressed_agent_stdout_kept(tmp_path):
    """Under Shadow monerod's console log lands in shadow.data/hosts/<host>/
    monerod.<pid>.stdout, a second copy of bitmonero.log. Agents' stdout is
    their only log and stays plain."""
    a = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    hosts = a / "shadow.data" / "hosts"
    for host, name in (("relay-001", "monerod.1000.stdout"),
                       ("miner-001", "monerod-sim.1000.stdout"),
                       ("miner-001", "bash.1001.stdout"),
                       ("eclipse-monitor", "python3.1000.stdout")):
        (hosts / host).mkdir(parents=True, exist_ok=True)
        (hosts / host / name).write_text(f"{host} {name}\n" * 500)
    r = _run([str(a)])
    assert r.returncode == 0, r.stderr
    assert gzip.open(hosts / "relay-001" / "monerod.1000.stdout.gz", "rt").read() == \
        "relay-001 monerod.1000.stdout\n" * 500
    assert (hosts / "miner-001" / "monerod-sim.1000.stdout.gz").exists()
    assert (hosts / "miner-001" / "bash.1001.stdout").exists()
    assert (hosts / "eclipse-monitor" / "python3.1000.stdout").exists()


def test_quiet_wrapper_stdout_left_alone(tmp_path):
    """monerod-quiet.<pid>.stdout is the discard wrapper's always-empty file."""
    a = _run_dir(tmp_path, "20261004_120000_done", owner=DEAD)
    h = a / "shadow.data" / "hosts" / "relay-001"
    h.mkdir(parents=True)
    (h / "monerod-quiet.1000.stdout").write_text("")
    r = _run([str(a)])
    assert r.returncode == 0, r.stderr
    assert (h / "monerod-quiet.1000.stdout").exists()
    assert not (h / "monerod-quiet.1000.stdout.gz").exists()
