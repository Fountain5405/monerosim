"""Tests for scripts/run_sim_helpers.py.

Scope: the load-bearing pure functions and command handlers that run_sim.sh
depends on via `$(...)` command substitution - block-interval histogram math
with reorg dedupe, the two summary renderers (write-summary-report /
print-summary-kv), and the small numeric helpers. Handlers are driven directly
through the argparse layer (build_parser) so the exact stdout the shell parses
is exercised. No Shadow, no daemon, no live log tailing beyond a crafted file.
"""
import json
from pathlib import Path

import pytest

from scripts.run_sim_helpers import (
    build_parser,
    _histogram_bucket,
    _count_char,
    _histogram_axis_label,
    HIST_WIDTH,
    SUBCOLS_PER_MIN,
    parse_stop_time_hours,
    config_counts,
    estimate_disk_mb,
    disk_load,
)


def _run(capsys, argv):
    """Dispatch a subcommand through the real parser; return captured stdout."""
    args = build_parser().parse_args(argv)
    rc = args.func(args)
    out = capsys.readouterr().out
    return rc, out


# ---------------------------------------------------------------------------
# Pure histogram helpers.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("count, char", [
    (0, "0"), (-3, "0"), (1, "1"), (9, "9"),
    (10, "a"), (16, "g"), (17, "^"), (999, "^"),
])
def test_count_char(count, char):
    assert _count_char(count) == char


def test_histogram_bucket_15s_cells():
    # cells are 60/SUBCOLS_PER_MIN = 15s wide.
    assert _histogram_bucket(0) == 0
    assert _histogram_bucket(14) == 0
    assert _histogram_bucket(15) == 1
    assert _histogram_bucket(120) == 8      # 120s / 15 = column 8
    assert _histogram_bucket(-5) == 0       # negative clamps to 0


def test_histogram_bucket_overflow_clamps_to_last_column():
    assert _histogram_bucket(10_000_000) == HIST_WIDTH - 1


def test_histogram_axis_label_shape():
    axis = _histogram_axis_label()
    assert len(axis) == HIST_WIDTH
    assert axis[0] == "0"
    assert axis[SUBCOLS_PER_MIN] == "1"     # minute labels every Nth column
    assert set(axis) <= set("0123456789abcdefg-")


# ---------------------------------------------------------------------------
# hms-to-seconds
# ---------------------------------------------------------------------------
def test_hms_to_seconds(capsys):
    rc, out = _run(capsys, ["hms-to-seconds", "01:02:03"])
    assert rc == 0
    assert out.strip() == "3723"


# ---------------------------------------------------------------------------
# estimate-ramdisk-mb: max(2048, total * (100 + 10*hours))
# ---------------------------------------------------------------------------
def test_estimate_ramdisk_mb_floor(capsys):
    _, out = _run(capsys, ["estimate-ramdisk-mb", "--total-monerods", "10", "--sim-hours", "6.0"])
    # 10 * (100 + 60) = 1600 -> below 2048 floor.
    assert out.strip() == "2048"


def test_estimate_ramdisk_mb_scales_above_floor(capsys):
    _, out = _run(capsys, ["estimate-ramdisk-mb", "--total-monerods", "100", "--sim-hours", "6.0"])
    # 100 * (100 + 60) = 16000.
    assert out.strip() == "16000"


# ---------------------------------------------------------------------------
# chain-growth-stats: "max X mean Y median Z min W" with unit formatting.
# ---------------------------------------------------------------------------
def test_chain_growth_stats(capsys):
    _, out = _run(capsys, ["chain-growth-stats", "--deltas", "1048576,2097152,512,0"])
    # sorted [0,512,1048576,2097152]; mean=786560, median=(512+1048576)/2=524544.
    assert out.strip() == "max 2.0M  mean 768K  median 512K  min 0B"


def test_chain_growth_stats_empty_prints_nothing(capsys):
    rc, out = _run(capsys, ["chain-growth-stats", "--deltas", ""])
    assert rc == 0
    assert out == ""


# ---------------------------------------------------------------------------
# block-rate: histogram accumulation + reorg dedupe.
# ---------------------------------------------------------------------------
# A log where height 101 appears twice: first at +2m (real add) and again at
# +9m (reorg replay). Dedupe must keep the EARLIEST timestamp per height, so
# the 300s "interval" from the replay must NOT enter the histogram.
BLOCK_LOG = """\
2024-01-01 00:00:00.000\tstart
2024-01-01 00:00:10.000\tBLOCK SUCCESSFULLY ADDED
2024-01-01 00:00:10.000\tfoo HEIGHT 100, difficulty: 1000
2024-01-01 00:02:10.000\tBLOCK SUCCESSFULLY ADDED
2024-01-01 00:02:10.000\tfoo HEIGHT 101, difficulty: 1001
2024-01-01 00:04:10.000\tBLOCK SUCCESSFULLY ADDED
2024-01-01 00:04:10.000\tfoo HEIGHT 102, difficulty: 1002
2024-01-01 00:09:10.000\tBLOCK SUCCESSFULLY ADDED
2024-01-01 00:09:10.000\treorg-replay HEIGHT 101, difficulty: 1001
2024-01-01 00:10:00.000\ttail now line
"""


def _kv(out):
    """Parse KEY=VALUE / KEY="VALUE" lines into a dict."""
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k] = v.strip('"')
    return d


def test_block_rate_live_stats_no_state(tmp_path, capsys):
    log = tmp_path / "bitmonero.log"
    log.write_text(BLOCK_LOG)
    rc, out = _run(capsys, ["block-rate", "--log", str(log)])
    assert rc == 0
    kv = _kv(out)
    # LAST_HEIGHT is the last block event in log order (the replay of 101).
    assert kv["LAST_HEIGHT"] == "101"
    assert "RECENT_RATE_PER_MIN" in kv
    # No histogram emitted without a --state-file.
    assert "HISTOGRAM" not in kv


def test_block_rate_reorg_dedupe_histogram(tmp_path, capsys):
    log = tmp_path / "bitmonero.log"
    log.write_text(BLOCK_LOG)
    state = tmp_path / "state.json"
    rc, out = _run(capsys, ["block-rate", "--log", str(log), "--state-file", str(state)])
    assert rc == 0
    kv = _kv(out)
    # Only two real intervals (100->101, 101->102), both 120s. The replayed
    # 101 is deduped out, so total is 2 (not 3) and no 300s interval appears.
    assert kv["HISTOGRAM_TOTAL"] == "2"
    saved = json.loads(state.read_text())
    assert saved["last_seen_height"] == 102
    assert saved["recent_intervals"] == [120.0, 120.0]
    assert sum(saved["bucket_counts"]) == 2
    # both intervals land in the 120s bucket (column 8).
    assert saved["bucket_counts"][8] == 2


def test_block_rate_missing_log_is_silent_exit_0(tmp_path, capsys):
    rc, out = _run(capsys, ["block-rate", "--log", str(tmp_path / "nope.log")])
    assert rc == 0
    assert out == ""


# ---------------------------------------------------------------------------
# Summary renderers driven from a crafted final_report.json.
# ---------------------------------------------------------------------------
FINAL_REPORT = {
    "summary": {
        "success_criteria": {
            "blocks_created": True,
            "blocks_propagated": True,
            "transactions_created_broadcast": True,
            "transactions_in_blocks": False,
        },
        "total_nodes": 12,
        "avg_sync_percentage": 99.4,
        "max_height": 272,
        "total_blocks_mined": 271,
        "alert_count": 3,
        "total_transactions_created": 100,
        "total_transactions_in_blocks": 90,
    },
    "transaction_stats": {"tx_created_by_node": {"user-001": 5, "miner-001": 10}},
    "historical_data": [
        {"node_data": {
            "user-001": {"daemon": {"height": 272, "connections": 24},
                         "wallet": {"balance": 54_640_000_000_000, "pool_size": 2}},
            "miner-001": {"daemon": {"height": 265, "connections": 27},
                          "wallet": {"balance": 0, "pool_size": 0}},
        }}
    ],
}


@pytest.fixture
def report_file(tmp_path):
    p = tmp_path / "final_report.json"
    p.write_text(json.dumps(FINAL_REPORT))
    return p


def test_print_summary_kv(report_file, capsys):
    _, out = _run(capsys, ["print-summary-kv", "--report", str(report_file)])
    kv = _kv(out)
    assert kv["NODES"] == "12"
    assert kv["SYNC"] == "99"          # rounded to 0 dp
    assert kv["HEIGHT"] == "272"
    assert kv["BLOCKS"] == "271"
    assert kv["TX_CREATED"] == "100"
    assert kv["TX_IN_BLOCKS"] == "90"
    assert kv["ALERTS"] == "3"
    assert kv["ALL_PASS"] == "no"      # one FAIL sub-criterion
    assert kv["WALLETS_FUNDED"] == "1"  # only user-001 has balance > 0


def test_print_summary_kv_emits_one_criteria_line_each(report_file, capsys):
    _, out = _run(capsys, ["print-summary-kv", "--report", str(report_file)])
    criteria = [ln for ln in out.splitlines() if ln.startswith("CRITERIA=")]
    assert len(criteria) == 4
    assert "CRITERIA=Transactions in blocks: FAIL" in out


def test_write_summary_report_roundtrips_through_parse_summary(report_file, tmp_path, capsys):
    # The renderer's output is exactly what smoke_assertions.parse_summary reads,
    # so render -> parse must recover the key fields.
    from scripts.smoke_assertions import parse_summary

    out = tmp_path / "summary.txt"
    rc, _ = _run(capsys, [
        "write-summary-report",
        "--report", str(report_file),
        "--out", str(out),
        "--run-name", "testrun",
        "--wall-time", "1h 2m",
        "--exit-code", "0",
    ])
    assert rc == 0
    parsed = parse_summary(out)
    assert parsed["wall_time_seconds"] == 3720
    assert parsed["exit_code"] == 0
    assert parsed["nodes_online"] == 12
    assert parsed["block_height"] == 272
    assert parsed["all_success_criteria_pass"] is False
    assert parsed["per_agent_tx"] == {"miner-001": 10, "user-001": 5}
    assert parsed["per_node_height"] == {"miner-001": 265, "user-001": 272}


# AGT-5: the monitor's history moved from final_report.json's `historical_data`
# to history.jsonl beside it. Both layouts must give the same summary output.
def _old_and_new_reports(tmp_path, cycles):
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir(), new_dir.mkdir()
    base = {k: v for k, v in FINAL_REPORT.items() if k != "historical_data"}
    (old_dir / "final_report.json").write_text(json.dumps({**base, "historical_data": cycles}))
    (new_dir / "final_report.json").write_text(json.dumps(base))
    (new_dir / "history.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cycles))
    return old_dir / "final_report.json", new_dir / "final_report.json"


def _cycles(n):
    return [{"cycle": i, "node_data": {
        f"n{j}": {"daemon": {"height": 10 * i, "connections": j, "tx_pool_size": j},
                  "wallet": {"balance": (j % 2) * 10**12}} for j in range(3)}} for i in range(1, n + 1)]


def _both_outputs(report, tmp_path, capsys, tag):
    _, kv = _run(capsys, ["print-summary-kv", "--report", str(report)])
    out = tmp_path / f"summary-{tag}.txt"
    _run(capsys, ["write-summary-report", "--report", str(report), "--out", str(out),
                  "--run-name", "r", "--wall-time", "1h", "--exit-code", "0"])
    return kv, out.read_text()


def test_summary_readers_give_the_same_output_from_both_history_layouts(tmp_path, capsys):
    old, new = _old_and_new_reports(tmp_path, _cycles(4))
    kv_old, txt_old = _both_outputs(old, tmp_path, capsys, "old")
    kv_new, txt_new = _both_outputs(new, tmp_path, capsys, "new")
    assert kv_new == kv_old and txt_new == txt_old
    assert _kv(kv_new)["WALLETS_FUNDED"] == "1"          # n1 of the last cycle
    assert "n2" in txt_new and "     40" in txt_new      # last cycle's heights (cycle 4)


def test_new_layout_reads_the_last_line_even_when_it_is_cut_short_or_huge(tmp_path, capsys):
    cycles = _cycles(3)
    cycles[-1]["node_data"]["n0"]["pad"] = "x" * (3 << 20)   # a line longer than the first tail read
    _, new = _old_and_new_reports(tmp_path, cycles)
    from scripts.run_sim_helpers import last_history_entry
    assert last_history_entry(new, {})["cycle"] == 3
    # a stop mid-write leaves a partial last line: the cycle before it is used
    with open(new.with_name("history.jsonl"), "a") as f:
        f.write('{"cycle": 4, "node_da')
    assert last_history_entry(new, {})["cycle"] == 3


def test_no_history_anywhere_still_renders(tmp_path, capsys):
    p = tmp_path / "final_report.json"
    p.write_text(json.dumps({k: v for k, v in FINAL_REPORT.items() if k != "historical_data"}))
    _, out = _run(capsys, ["print-summary-kv", "--report", str(p)])
    assert _kv(out)["WALLETS_FUNDED"] == "0" and _kv(out)["NODES"] == "12"


# ---------------------------------------------------------------------------
# stop-time parsing, config_counts, completeness-gated disk learner
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw, hours", [
    ("6h", 6.0), ("90m", 1.5), ("23400s", 6.5), ("21600", 6.0), (21600, 6.0),
    ("", 0.0), ("soon", 0.0), (None, 0.0),
])
def test_parse_stop_time_hours(raw, hours):
    assert parse_stop_time_hours(raw) == pytest.approx(hours)


def test_config_counts_includes_parallelism_and_hours(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "general:\n  stop_time: 6h\n  parallelism: 4\n  fallback_seeds: auto\n"
        "agents:\n  miner-001: {hashrate: 10}\n  user-001: {}\n  relay-001: {}\n"
    )
    c = config_counts(str(cfg), generator=None)
    assert (c["total"], c["miners"], c["users"], c["relays"], c["fb_seeds"]) == (3, 1, 1, 1, 6)
    assert c["parallelism"] == 4 and c["sim_hours"] == 6.0


@pytest.mark.parametrize("general, expected", [
    ("", "- -"),
    ("  shared_dir: /tmp/monerosim_shared\n", "/tmp/monerosim_shared -"),
    ("  daemon_data_dir: /tmp\n", "- /tmp"),
    ("  shared_dir: ''\n  daemon_data_dir: /scratch\n", "- /scratch"),   # empty = unset
])
def test_pinned_paths(tmp_path, capsys, general, expected):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"general:\n  stop_time: 1h\n{general}agents: {{}}\n")
    _, out = _run(capsys, ["pinned-paths", str(cfg)])
    assert out.strip() == expected


def test_config_counts_parallelism_defaults_to_zero(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("general:\n  stop_time: 1h\nagents:\n  miner-001: {}\n")
    assert config_counts(str(cfg), generator=None)["parallelism"] == 0


# One counting rule (review N-2): the generator's --summary. config_counts asks
# the generator when a binary is at hand, else uses a Python port of its rules.
def test_config_counts_port_follows_the_generators_rules(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "general:\n  stop_time: 2h\n  fallback_seeds: custom\n"
        "metadata:\n  agents: {total: 99, miners: 42, users: 7}\n"      # ignored
        "agents:\n"
        "  miner-001: {hashrate: 10}\n"
        "  miner-201: {hashrate: 5}\n"        # a miner by hashrate, whatever its number
        "  selfish-a: {hashrate: 30}\n"       # and whatever its name
        "  miner-002: {}\n"                   # the name alone does not make a miner
        "  user-001: {}\n  relay-001: {}\n  monero-seed-1: {}\n"
    )
    c = config_counts(str(cfg), generator=None)
    assert (c["total"], c["miners"], c["users"], c["relays"], c["fb_seeds"]) == (7, 3, 1, 1, 1)
    assert c["sim_hours"] == 2.0


def test_config_counts_falls_back_to_the_port_without_a_generator(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("general:\n  stop_time: 1h\nagents:\n  a: {hashrate: 1}\n  user-1: {}\n")
    want = config_counts(str(cfg), generator=None)
    assert config_counts(str(cfg), generator=str(tmp_path / "no-such-binary")) == want
    broken = tmp_path / "old-generator"
    broken.write_text("#!/bin/sh\necho \"error: unexpected argument '--summary'\" >&2\nexit 2\n")
    broken.chmod(0o755)
    assert config_counts(str(cfg), generator=str(broken)) == want


def test_config_counts_uses_the_generator_when_it_answers(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("general:\n  stop_time: 1h\nagents: {}\n")
    fake = tmp_path / "generator"
    fake.write_text("#!/bin/sh\necho 'some log line'\necho '107 5 90 10 6 8 6h'\n")
    fake.chmod(0o755)
    assert config_counts(str(cfg), generator=str(fake)) == {
        "total": 107, "miners": 5, "users": 90, "relays": 10, "fb_seeds": 6,
        "parallelism": 8, "sim_hours": 6.0,
    }


_REPO = Path(__file__).resolve().parent.parent
_GENERATOR = _REPO / "target" / "release" / "monerosim"
_SHIPPED = [
    "test_configs/quickstart.yaml", "test_configs/refactor_gate.yaml",
    "test_configs/selfish_micro.yaml", "test_configs/par100_6h.yaml",
    "test_configs/native_micro.yaml", "test_configs/hf_smoke_5m2u.yaml",
    "test_configs/hashrate_join_300.yaml", "test_configs/1k_mainnet.yaml",
    "studies/sop/configs/selfish_micro_sop.yaml",
]


@pytest.mark.parametrize("rel", _SHIPPED)
def test_config_counts_port_agrees_with_the_generator_on_shipped_configs(rel):
    import subprocess
    cfg = _REPO / rel
    if not cfg.is_file():
        pytest.skip(f"{rel} is not in this checkout")
    if not _GENERATOR.is_file():
        pytest.skip("no target/release/monerosim (cargo build --release)")
    r = subprocess.run([str(_GENERATOR), "--config", str(cfg), "--summary"],
                       capture_output=True, text=True)
    if r.returncode != 0 and "unexpected argument" in r.stderr:
        pytest.skip("target/release/monerosim predates --summary")
    assert r.returncode == 0, r.stderr
    from_generator = config_counts(str(cfg), generator=str(_GENERATOR))
    assert from_generator["total"] == int(r.stdout.split()[0])
    assert config_counts(str(cfg), generator=None) == from_generator


def _archive(base, name, *, hours="2h", complete=True, host_kb=1024):
    run = base / name
    (run / "shadow.data" / "hosts" / "miner-001").mkdir(parents=True)
    (run / "shadow.data" / "hosts" / "miner-001" / "bash.1000.stdout").write_bytes(b"x" * host_kb * 1024)
    (run / "input_config.yaml").write_text(f"general:\n  stop_time: {hours}\nagents:\n  miner-001: {{}}\n")
    if complete:
        (run / "summary.txt").write_text("Exit code: 0\n")
    return run


def test_estimate_disk_mb_learns_only_from_complete_runs(tmp_path):
    # Newest archive is a LIVE/incomplete run with a tiny partial footprint;
    # the learner must skip it and use the older complete run instead.
    _archive(tmp_path, "20260904_120000_complete", host_kb=2048)   # 2 MB over 2h -> 1 MB/h
    _archive(tmp_path, "20260904_130000_live", complete=False, host_kb=1)
    est_mb, rates, source = estimate_disk_mb(str(tmp_path), 1, 0, 0, 1, 10.0)
    assert source == "learned from previous run"
    assert rates["miner"] == pytest.approx(1.0, rel=0.05)
    assert est_mb == pytest.approx(1.0 * 10 * 1.2, rel=0.05)


def test_estimate_disk_mb_defaults_without_history(tmp_path):
    est_mb, rates, source = estimate_disk_mb(str(tmp_path), 1, 1, 1, 3, 1.0)
    assert source == "default estimates"
    assert est_mb == pytest.approx((4.0 + 2.0 + 1.25) * 1.2)


def _scratch_archive(base, name, *, log_mb=8, host_mb=8, chain_mb=2, sparse=False, gz=False):
    run = _archive(base, name, host_kb=1)
    host = run / "shadow.data" / "hosts" / "miner-001" / "bash.1000.stdout"
    host.write_bytes(b"")
    if not sparse:
        host.write_bytes(b"x" * host_mb * 1024 * 1024)
    log_dir = run / "daemon_logs" / "monero-miner-001"
    log_dir.mkdir(parents=True)
    log = log_dir / ("bitmonero.log.gz" if gz else "bitmonero.log")
    if sparse:
        with open(log, "wb") as f:
            f.truncate(log_mb * 1024 * 1024)
    else:
        log.write_bytes(b"x" * log_mb * 1024 * 1024)
    chain = run / "blockchain" / "monero-miner-001"
    chain.mkdir(parents=True)
    (chain / "data.mdb").write_bytes(b"x" * chain_mb * 1024 * 1024)
    return run


def test_estimate_disk_mb_scratch_divides_logs_not_chain(tmp_path):
    _scratch_archive(tmp_path, "20260904_120000_a")
    est, rates, _ = estimate_disk_mb(str(tmp_path), 1, 0, 0, 1, 10.0, scratch=True)
    assert rates["miner"] == pytest.approx((16 / 8 + 2) / 2, rel=0.05)
    assert est == pytest.approx(2.0 * 10 * 1.2, rel=0.05)


def test_estimate_disk_mb_scratch_measures_logs_by_apparent_size(tmp_path):
    _scratch_archive(tmp_path, "20260904_120000_a", sparse=True, chain_mb=0)
    _, scratch_rates, _ = estimate_disk_mb(str(tmp_path), 1, 0, 0, 1, 1.0, scratch=True)
    _, plain_rates, _ = estimate_disk_mb(str(tmp_path), 1, 0, 0, 1, 1.0)
    assert scratch_rates["miner"] == pytest.approx(1.0 / 2, rel=0.05)  # 8 MiB / 8 over 2h
    assert plain_rates["miner"] < 0.01


def test_estimate_disk_mb_scratch_skips_gzipped_archives(tmp_path):
    _scratch_archive(tmp_path, "20260904_120000_old", log_mb=8, host_mb=0, chain_mb=0)
    _scratch_archive(tmp_path, "20260904_130000_gz", log_mb=1, host_mb=0, chain_mb=0, gz=True)
    _, rates, source = estimate_disk_mb(str(tmp_path), 1, 0, 0, 1, 1.0, scratch=True)
    assert source == "learned from previous run"
    assert rates["miner"] == pytest.approx(8 / 8 / 2, rel=0.05)


def test_estimate_disk_mb_scratch_defaults_undivided(tmp_path):
    est, _, source = estimate_disk_mb(str(tmp_path), 1, 1, 1, 3, 1.0, scratch=True)
    assert source == "default estimates"
    assert est == pytest.approx((4.0 + 2.0 + 1.25) * 1.2)


def test_estimate_disk_mb_cli_scratch_reports_ratio(tmp_path, capsys):
    from scripts.run_sim_helpers import main
    args = ["estimate-disk-mb", "--archive-dir", str(tmp_path), "--num-miners", "1",
            "--num-users", "0", "--num-relays", "0", "--num-hosts", "1", "--sim-hours", "1"]
    assert main(args + ["--scratch"]) == 0
    assert capsys.readouterr().err.strip().endswith("|LOG_RATIO:8")
    assert main(args) == 0
    assert "LOG_RATIO" not in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The disk model: transaction load and log level.
# ---------------------------------------------------------------------------
_CONFIGS = Path(__file__).resolve().parent.parent / "test_configs"
_GB = 1e9
# Measured peak bytes: sum over nodes of logs + chains (decimal).
_MEASURED = {
    "scale_ladder/1k_200u_800r.yaml": 180 * 2**30,  # 2026-12-28: 123 logs + 57 chains
    "scale_ladder/2k_400u_1600r.yaml": 311.3 * _GB,  # relays 0.1 MB, users 265, chains 100.2
    "scale_ladder/3k_600u_2400r.yaml": 602.2 * _GB,  # users 390, miners 557, chains 120.4
    "refactor_gate.yaml": 11.45 * _GB,  # relay 14, user 20.8, miner 21.5, chain 7
    "quickstart.yaml": 0.284 * _GB,  # 22.5 per daemon, seeds 10.5, chain 1.2
}


def _estimate(archive, cfg, **kw):
    c = config_counts(str(cfg), generator=None)
    return estimate_disk_mb(
        str(archive), c["miners"], c["users"], c["relays"], c["total"] + c["fb_seeds"],
        c["sim_hours"], load=disk_load(str(cfg), **kw.pop("load_kw", {})), **kw)


@pytest.mark.parametrize("name", sorted(_MEASURED))
def test_disk_model_matches_measured_runs(tmp_path, name):
    est, _, source = _estimate(tmp_path, _CONFIGS / name)
    ratio = est * 2**20 / _MEASURED[name]
    print(f"{name}: model/measured = {ratio:.2f}")
    assert source == "model"
    assert 0.9 <= ratio <= 1.7


def _cfg(path, *, users=2, interval="300", log="monitor", stop="16h", relays=10, extra=""):
    lines = [f"general:\n  stop_time: {stop}\n  fallback_seeds: \"off\"\n"
             f"  daemon_defaults: {{log-level: {log}}}\n{extra}agents:\n"
             "  miner-001: {daemon: monerod, hashrate: 100}\n"]
    for i in range(users):
        lines.append(f"  user-{i:03}: {{daemon: monerod, transaction_interval: {interval}, "
                     "activity_start_time: 4h}\n")
    for i in range(relays):
        lines.append(f"  relay-{i:03}: {{daemon: monerod}}\n")
    path.write_text("".join(lines))
    return path


def test_disk_load_counts(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "general:\n  stop_time: 2h\n  daemon_defaults: {log-level: monitor}\n"
        "agents:\n"
        "  miner-001: {daemon: monerod, hashrate: 1}\n"
        "  user-001: {daemon: monerod, transaction_interval: 2m, activity_start_time: 1h}\n"
        "  relay-001: {daemon: monerod, daemon_options: {log-level: 0}}\n"
        "  relay-002: {daemon_0: monerod, daemon_options: {log-level: 1}}\n"
        "  wallet-only: {daemon: {address: auto}}\n"
        "  monitor: {script: agents.simulation_monitor}\n")
    load = disk_load(str(cfg))
    # 6 injected seeds run at the default level; 30 txs * 0.8 + 2 funding.
    assert (load["log_full"], load["log_quiet"], load["log_verbose"]) == (8, 1, 1)
    assert load["daemons"] == 10 and load["hours"] == 2 and load["stdout_kept"] is False
    assert load["txs"] == pytest.approx(30 * 0.8 + 2)
    assert disk_load(str(cfg), "keep")["stdout_kept"] is True


def test_disk_load_unset_log_level_is_level_0(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("general: {stop_time: 1h, fallback_seeds: \"off\"}\nagents:\n  relay-001: {daemon: monerod}\n")
    assert disk_load(str(cfg))["log_quiet"] == 1


@pytest.mark.parametrize("level, key", [
    ("0", "log_quiet"), ('"0"', "log_quiet"),
    ("1", "log_verbose"), ('"1,net.cn:DEBUG"', "log_verbose"),
    # `monitor` written out, or level 0 plus categories: size it like `monitor`.
    ('"*:WARNING,txpool:INFO,net.p2p.msg:INFO"', "log_full"),
    ('"0,net.p2p.msg:INFO"', "log_full"),
])
def test_disk_load_log_level_forms(tmp_path, level, key):
    cfg = _cfg(tmp_path / "c.yaml", log=level, users=0, relays=0)
    assert disk_load(str(cfg))[key] == 1


def test_disk_model_relays_at_level_0_are_much_smaller(tmp_path):
    loud = _cfg(tmp_path / "loud.yaml", relays=100)
    quiet = tmp_path / "quiet.yaml"
    quiet.write_text(loud.read_text().replace(
        "{daemon: monerod}", "{daemon: monerod, daemon_options: {log-level: 0}}"))
    a, ra, _ = _estimate(tmp_path / "none", loud)
    b, rb, _ = _estimate(tmp_path / "none", quiet)
    assert rb["log_mb"] < 0.1 * ra["log_mb"] and b < 0.7 * a


def test_disk_model_kept_stdout_is_bigger(tmp_path):
    cfg = _cfg(tmp_path / "c.yaml")
    _, plain, _ = _estimate(tmp_path / "none", cfg)
    _, kept, _ = _estimate(tmp_path / "none", cfg, load_kw={"daemon_stdout": "keep"})
    assert kept["log_mb"] == pytest.approx(1.6 * plain["log_mb"])


def _archive_of(base, name, cfg, **kw):
    run = _scratch_archive(base, name, **kw)
    (run / "input_config.yaml").write_text(cfg.read_text())
    return run


def test_disk_model_learns_only_from_the_same_config(tmp_path):
    base = tmp_path / "archive"
    small = _cfg(tmp_path / "small.yaml", users=1, relays=0, stop="6h")
    big = _cfg(tmp_path / "big.yaml", users=20, relays=10)
    _archive_of(base, "20260901_000000_big", big)
    _archive_of(base, "20260902_000000_small", small)  # newer
    _, rates, source = _estimate(base, big)
    assert source == "learned from previous run" and "miner" in rates
    other = _cfg(tmp_path / "other.yaml", users=20, relays=10, interval="60")  # more txs
    assert _estimate(base, other)[2] == "model"
    quiet = _cfg(tmp_path / "quiet.yaml", users=20, relays=10, log="0")
    assert _estimate(base, quiet)[2] == "model"


def test_disk_model_skips_gzipped_archives(tmp_path):
    base = tmp_path / "archive"
    cfg = _cfg(tmp_path / "c.yaml")
    _archive_of(base, "20260901_000000_gz", cfg, gz=True)
    assert _estimate(base, cfg)[2] == "model"


def test_disk_model_scratch_divides_logs_only(tmp_path):
    cfg = _cfg(tmp_path / "c.yaml")
    a, ra, _ = _estimate(tmp_path / "none", cfg)
    b, rb, _ = _estimate(tmp_path / "none", cfg, scratch=True)
    assert rb["log_mb"] == pytest.approx(ra["log_mb"] / 8)
    assert rb["chain_mb"] == ra["chain_mb"] and rb["other_mb"] == ra["other_mb"]
    assert a - b == pytest.approx(ra["log_mb"] - rb["log_mb"])


@pytest.mark.parametrize("text", [
    None,  # no such file
    "general: [\n",
    "",
    "general: {stop_time: 2h}\nagents:\n  relay-001: {daemon: monerod}\n",
    "general:\nagents:\n  user-001: {transaction_interval: soon, activity_start_time: }\n",
])
def test_disk_estimate_cli_never_fails_on_a_config(tmp_path, capsys, text):
    from scripts.run_sim_helpers import main
    cfg = tmp_path / "c.yaml"
    if text is not None:
        cfg.write_text(text)
    assert main(["estimate-disk-mb", "--archive-dir", str(tmp_path), "--num-miners", "0",
                 "--num-users", "0", "--num-relays", "1", "--num-hosts", "1",
                 "--sim-hours", "2", "--config", str(cfg), "--daemon-stdout", "discard"]) == 0
    assert 0 <= int(capsys.readouterr().out) < 1000


def test_live_runs_uses_each_runs_own_load(tmp_path, capsys, monkeypatch):
    import scripts.run_sim_helpers as helpers
    base = tmp_path / "archived_runs"
    cfgs = {"20260904_120000_a": _cfg(tmp_path / "a.yaml"),
            "20260904_130000_b": _cfg(tmp_path / "b.yaml", log="0")}
    for name, cfg in cfgs.items():
        run = base / name
        run.mkdir(parents=True)
        (run / ".owner_pid").write_text("4242")
        (run / "input_config.yaml").write_text(cfg.read_text())
    monkeypatch.setattr(helpers.run_dirs, "pid_alive", lambda pid, proc_root=None, start=None: True)
    _, out = _run(capsys, ["live-runs", "--archive-base", str(base), "--exclude-pid", "1",
                           "--tmp-root", str(tmp_path / "tmp")])
    got = [float(line.split("\t")[5]) for line in out.strip().splitlines()]
    want = [_estimate(base, c)[0] * 1024 for c in cfgs.values()]
    assert got == pytest.approx(want, abs=1.0)
    assert got[0] > 3 * got[1]


def test_live_runs_tsv(tmp_path, capsys, monkeypatch):
    import scripts.run_sim_helpers as helpers
    base = tmp_path / "archived_runs"
    tmp_root = tmp_path / "tmp"
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    # Live run with a parseable config: 1 miner, 2h, parallelism 2, 1 MB used.
    run = base / "20260904_120000_a"
    (run / "shadow.data" / "hosts").mkdir(parents=True)
    (run / "big.bin").write_bytes(b"x" * 1024 * 1024)
    (run / ".owner_pid").write_text("4242")
    (run / "input_config.yaml").write_text(
        "general:\n  stop_time: 2h\n  parallelism: 2\n  fallback_seeds: \"off\"\nagents:\n  miner-001: {hashrate: 100}\n"
    )
    ns = tmp_root / "monerosim-20260904_120000_a"
    (ns / "monero-miner-001").mkdir(parents=True)
    (ns / ".owner_pid").write_text("4242")
    # Live run known only from /tmp (other checkout): no estimate.
    other = tmp_root / "monerosim-20260904_130000_other"
    other.mkdir()
    (other / ".owner_pid").write_text("4242")

    monkeypatch.setattr(helpers.run_dirs, "pid_alive", lambda pid, proc_root=None, start=None: (proc / str(pid)).exists())
    _, out = _run(capsys, ["live-runs", "--archive-base", str(base), "--exclude-pid", "1",
                           "--tmp-root", str(tmp_root)])
    rows = [line.split("\t") for line in out.strip().splitlines()]
    assert [r[0] for r in rows] == ["20260904_120000_a", "20260904_130000_other"]
    a, o = rows
    assert a[1] == "4242" and int(a[2]) >= 0 and a[3] == "1" and a[7] == "archive" and a[8] == "2"
    used_kb, est_kb, rem_kb = float(a[4]), float(a[5]), float(a[6])
    assert used_kb >= 1024                                  # the 1 MB file
    want, _, _ = helpers.estimate_disk_mb(str(base), 1, 0, 0, 1, 2.0,
                                          load=helpers.disk_load(str(run / "input_config.yaml")))
    assert est_kb == pytest.approx(want * 1024, abs=1.0)
    assert rem_kb == pytest.approx(max(0.0, est_kb - used_kb), abs=1.0)
    assert o[3] == "0" and o[5] == "-" and o[6] == "-" and o[7] == "tmp" and o[8] == "-"


def _scratch_live_run(tmp_path, env_lines):
    base = tmp_path / "archived_runs"
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    run = base / "20260904_120000_a"
    (run / "shadow_output").mkdir(parents=True)
    (run / ".owner_pid").write_text("4242")
    (run / "shadow_output" / "run_env.sh").write_text(env_lines)
    (run / "input_config.yaml").write_text(
        "general:\n  stop_time: 2h\n  parallelism: 2\n  fallback_seeds: \"off\"\nagents:\n  miner-001: {daemon: monerod, hashrate: 100}\n"
    )
    return base, proc


def test_live_runs_scratch_run_uses_the_log_ratio(tmp_path, capsys, monkeypatch):
    import scripts.run_sim_helpers as helpers
    base, proc = _scratch_live_run(tmp_path, 'MONEROSIM_SCRATCH="1"\n')
    _scratch_archive(base, "20260903_120000_prev", log_mb=64, host_mb=64)
    monkeypatch.setattr(helpers.run_dirs, "pid_alive", lambda pid, proc_root=None, start=None: (proc / str(pid)).exists())
    _, out = _run(capsys, ["live-runs", "--archive-base", str(base), "--exclude-pid", "1",
                           "--tmp-root", str(tmp_path / "tmp")])
    est_kb = out.strip().split("\t")[5]
    load = helpers.disk_load(str(base / "20260904_120000_a" / "input_config.yaml"))
    want, _, _ = helpers.estimate_disk_mb(str(base), 1, 0, 0, 1, 2.0, scratch=True, load=load)
    assert est_kb == f"{want * 1024:.0f}"
    plain, _, _ = helpers.estimate_disk_mb(str(base), 1, 0, 0, 1, 2.0, load=load)
    assert want < plain


def test_live_runs_other_filesystem_reserves_nothing(tmp_path, capsys, monkeypatch):
    import scripts.run_sim_helpers as helpers
    base, proc = _scratch_live_run(tmp_path, 'MONEROSIM_RUN_ID="x"\n')
    monkeypatch.setattr(helpers.run_dirs, "pid_alive", lambda pid, proc_root=None, start=None: (proc / str(pid)).exists())
    monkeypatch.setattr(helpers, "_same_fs", lambda a, b: False)
    _, out = _run(capsys, ["live-runs", "--archive-base", str(base), "--exclude-pid", "1",
                           "--tmp-root", str(tmp_path / "tmp")])
    cols = out.strip().split("\t")
    assert float(cols[5]) > 0 and cols[6] == "0" and cols[7] == "other-fs"


def test_daemon_capabilities_miner_means_hashrate_set(tmp_path):
    """Review 2026-09-26: miner-ness must match the orchestrator (`hashrate`
    set), not a `miner-` name prefix — a relay called miner-observer-001 was
    made to demand monerod-sim, and a miner called honest-001 was missed."""
    from scripts.run_sim_helpers import daemon_capabilities
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "general:\n  mining: {mode: native}\n"
        "agents:\n"
        "  honest-001: {daemon: monerod, wallet: monero-wallet-rpc, script: agents.autonomous_miner, hashrate: 3}\n"
        "  miner-observer-001: {daemon: monerod}\n"
        "  relay-001: {daemon: monerod}\n")
    entries = daemon_capabilities(str(cfg))
    agents = {a for e in entries for a in e["agents"]}
    assert "honest-001" in agents
    assert "miner-observer-001" not in agents and "relay-001" not in agents
    sim = [e for e in entries if "honest-001" in e["agents"]][0]
    assert sim["path"].endswith("monerod-sim") and "sim-hash-interval-ms" in sim["flags"]


def test_daemon_capabilities_cli_never_emits_an_empty_column(tmp_path, capsys):
    """An explicit patched binary that needs no flag used to print an empty
    flags field; bash's IFS=TAB read collapses adjacent tabs, so the agent
    name slid into the flags column and run_sim.sh demanded a flag named
    after the agent (2026-09-26: "does not support --attacker-bridge")."""
    import argparse
    from scripts.run_sim_helpers import cmd_daemon_capabilities
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sim = bin_dir / "monerod-sim"
    sim.write_text("#!/bin/sh\n")
    cfg = tmp_path / "c.yaml"
    cfg.write_text("agents:\n  attacker-bridge: {daemon: %s, script: agents.selfish_bridge}\n" % sim)
    cmd_daemon_capabilities(argparse.Namespace(config=str(cfg)))
    lines = [l for l in capsys.readouterr().out.splitlines() if l]
    assert len(lines) == 1
    cols = lines[0].split("\t")
    assert cols == ["1", str(sim), "-", "attacker-bridge"]
    assert all(c for c in cols)


def test_daemon_capabilities_keeps_a_miners_explicit_binary(tmp_path):
    """Native mining swaps the miner's daemon for monerod-sim only when the
    config names plain `monerod` (src/agent/user_agents.rs); a miner pointed
    at an explicit build must be probed at that path (2026-09-26)."""
    from scripts.run_sim_helpers import daemon_capabilities
    sim = tmp_path / "bin" / "monerod-sim"
    sim.parent.mkdir()
    sim.write_text("#!/bin/sh\n")
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "general:\n  mining: {mode: native}\n"
        "agents:\n"
        "  honest-001: {daemon: %s, script: agents.autonomous_miner, hashrate: 3}\n"
        "  honest-002: {daemon: monerod, script: agents.autonomous_miner, hashrate: 3}\n" % sim)
    entries = daemon_capabilities(str(cfg))
    by_agent = {a: e for e in entries for a in e["agents"]}
    assert by_agent["honest-001"]["path"] == str(sim) and by_agent["honest-001"]["explicit"]
    assert by_agent["honest-002"]["path"].endswith("monerod-sim") and not by_agent["honest-002"]["explicit"]
    assert "sim-hash-interval-ms" in by_agent["honest-001"]["flags"]


# ---------------------------------------------------------------------------
# mem-sample: PSS sampler over Shadow's process tree + memory-stall detection
# ---------------------------------------------------------------------------
from scripts.run_sim_helpers import (  # noqa: E402
    MEM_CSV_HEADER,
    collect_mem_sample,
    latest_sim_seconds,
    load_mem_samples,
    mem_stall_status,
)


def _fake_proc(root, procs, mem_total_kb=1000 * 1024, avail_kb=600 * 1024,
               swap_total_kb=0, swap_free_kb=0):
    """procs: {pid: (comm, ppid, pss_kb)} -> a minimal /proc tree under root."""
    for pid, (comm, ppid, pss) in procs.items():
        d = root / str(pid)
        d.mkdir()
        (d / 'comm').write_text(comm + '\n')
        (d / 'stat').write_text(f'{pid} ({comm}) S {ppid} {pid} {pid} 0 -1\n')
        (d / 'smaps_rollup').write_text(f'Rss:  {pss * 3} kB\nPss:  {pss} kB\n')
    (root / 'meminfo').write_text(
        f'MemTotal: {mem_total_kb} kB\nMemFree: 1 kB\nMemAvailable: {avail_kb} kB\n'
        f'SwapTotal: {swap_total_kb} kB\nSwapFree: {swap_free_kb} kB\n')
    (root / 'self').mkdir()


def test_collect_mem_sample_scopes_to_shadow_tree_and_buckets(tmp_path):
    proc = tmp_path / 'proc'
    proc.mkdir()
    _fake_proc(proc, {
        100: ('shadow', 1, 10 * 1024),
        101: ('monerod', 100, 300 * 1024),
        102: ('bash', 100, 4 * 1024),
        103: ('python3', 102, 50 * 1024),       # agent: grandchild via wrapper
        104: ('monero-wallet-r', 100, 20 * 1024),
        105: ('a) b (c', 100, 1024),            # parens/spaces in comm
        200: ('monerod', 1, 999 * 1024),        # another run: must be excluded
    }, swap_total_kb=8 * 1024 * 1024, swap_free_kb=6 * 1024 * 1024)
    log = tmp_path / 'shadow.log'
    log.write_text('Progress: 1% — simulated: 01:02:03.4/10:00:00, realtime: 1\n')

    s = collect_mem_sample(100, str(log), proc=str(proc), now=1_000_000)

    assert (s['shadow_mb'], s['daemon_mb'], s['wallet_mb'], s['agents_mb'], s['other_mb']) \
        == (10, 300, 20, 50, 5)
    assert s['total_mb'] == 385
    assert s['nprocs'] == 6
    assert s['sim_s'] == 3723
    assert (s['ram_total_mb'], s['avail_mb'], s['used_pct'], s['swap_used_mb']) == (1000, 600, 40, 2048)


def test_latest_sim_seconds_uses_last_line_and_handles_missing(tmp_path):
    log = tmp_path / 'shadow.log'
    log.write_text('simulated: 00:00:05.0/1\nnoise\nsimulated: 42:06:48.7/50:00:00\n')
    assert latest_sim_seconds(str(log)) == 42 * 3600 + 6 * 60 + 48
    assert latest_sim_seconds(str(tmp_path / 'nope.log')) == -1
    (tmp_path / 'empty.log').write_text('starting\n')
    assert latest_sim_seconds(str(tmp_path / 'empty.log')) == -1


def _rows(phases, ram=1_000_000, step=30):
    """phases: [(n_samples, avail_mb_start, avail_mb_end, sim_rate)] -> rows."""
    rows, t, sim = [], 0, 0.0
    for n, a0, a1, rate in phases:
        for i in range(n):
            avail = a0 + (a1 - a0) * i // max(1, n - 1)
            rows.append({'timestamp': '', 'epoch': t, 'sim_s': int(sim),
                         'ram_total_mb': ram, 'avail_mb': avail, 'swap_used_mb': 0})
            t += step
            sim += rate * step
    return rows


def test_mem_stall_critical_when_ram_exhausted_growing_and_stalled():
    rows = _rows([(120, 600_000, 300_000, 1.0),     # healthy, sim 1x
                  (120, 80_000, 20_000, 0.05)])    # thrash: 2-8% avail, sim 0.05x
    level, msg = mem_stall_status(rows)
    assert level == 'critical'
    assert 'swap-thrashing' in msg


def test_mem_stall_warn_when_ram_exhausted_but_still_advancing():
    rows = _rows([(120, 600_000, 300_000, 1.0), (120, 80_000, 20_000, 0.8)])
    assert mem_stall_status(rows)[0] == 'warn'


def test_mem_stall_not_critical_without_a_stall():
    # normal attack-phase growth with RAM to spare: no alarm
    assert mem_stall_status(_rows([(240, 600_000, 300_000, 0.05)]))[0] == 'ok'
    # RAM tight and flat, sim keeping its healthy pace: warn, not critical
    assert mem_stall_status(_rows([(120, 600_000, 300_000, 1.0),
                                   (240, 50_000, 50_000, 0.9)]))[0] == 'warn'
    # too little history
    assert mem_stall_status(_rows([(10, 50_000, 10_000, 0.0)]))[0] == 'ok'
    assert mem_stall_status([])[0] == 'ok'


def test_mem_sample_cli_writes_header_once_and_status(tmp_path, capsys, monkeypatch):
    import scripts.run_sim_helpers as h
    fake = {k: 0 for k in h.MEM_CSV_FIELDS}
    fake.update(timestamp='12:00:00', epoch=1, sim_s=5, ram_total_mb=1000, avail_mb=900)
    monkeypatch.setattr(h, 'collect_mem_sample', lambda *a, **k: dict(fake))
    csv = tmp_path / 'memory_samples.csv'
    status = tmp_path / 'memory_status'
    argv = ['mem-sample', '--root-pid', '1', '--shadow-log', 'x',
            '--csv', str(csv), '--status-file', str(status)]
    assert _run(capsys, argv) == (0, 'ok\n')
    _run(capsys, argv)

    lines = csv.read_text().splitlines()
    assert lines[0] == MEM_CSV_HEADER and lines.count(MEM_CSV_HEADER) == 1
    assert len(load_mem_samples(str(csv))) == 2
    assert status.read_text() == 'ok|\n'


def test_load_mem_samples_rejects_legacy_format(tmp_path):
    legacy = tmp_path / 'm.csv'
    legacy.write_text('timestamp,shadow_rss_mb,monerod_rss_mb,wallet_rss_mb,total_rss_mb,'
                      'system_free_mb,system_used_pct\n12:00:00,1,2,3,4,5,6%\n')
    assert load_mem_samples(str(legacy)) == []


def test_mem_stall_critical_when_ram_pinned_and_stalled_even_without_growth():
    # The last ~5 h of the 20260928 run: RAM pinned, nothing left to grow into,
    # sim crawling at ~2% of its healthy pace. Must still alarm.
    rows = _rows([(120, 600_000, 300_000, 1.0), (120, 5_000, 5_000, 0.02)])
    assert mem_stall_status(rows)[0] == 'critical'


def test_mem_stall_alarm_holds_through_a_brief_recovery_blip():
    rows = _rows([(120, 600_000, 300_000, 1.0),
                  (120, 80_000, 20_000, 0.05),    # critical
                  (30, 20_000, 20_000, 1.0)])     # 15 min back at normal pace
    level, msg = mem_stall_status(rows)
    assert level == 'critical'
    assert msg.startswith('(as of ')



# ---- cpu-plan (Shadow worker count + which cores) ----

# 2 sockets x 2 cores x 2 threads. core_id repeats per socket (Shadow counts
# 2 cores); sibling sets do not (4 cores). cpus 4-7 are the SMT siblings.
_TWO_SOCKET = {0: ('0,4', 0, 0), 1: ('1,5', 0, 0), 2: ('2,6', 1, 1), 3: ('3,7', 1, 1),
               4: ('0,4', 0, 0), 5: ('1,5', 0, 0), 6: ('2,6', 1, 1), 7: ('3,7', 1, 1)}


def _fake_sys_cpu(root, layout=_TWO_SOCKET, name='core_cpus_list'):
    root.mkdir()
    (root / 'online').write_text('0-%d\n' % (len(layout) - 1))
    for cpu, (sib, pkg, node) in layout.items():
        topo = root / f'cpu{cpu}' / 'topology'
        topo.mkdir(parents=True)
        (topo / name).write_text(sib + '\n')
        (topo / 'physical_package_id').write_text(f'{pkg}\n')
        (topo / 'core_id').write_text(f'{cpu % 2}\n')
        (root / f'cpu{cpu}' / f'node{node}').mkdir()
    return str(root)


def _fake_shadow_proc(root, procs):
    """procs: {pid: (comm, {tid: (thread comm, Cpus_allowed_list)})}"""
    root.mkdir()
    for pid, (comm, tasks) in procs.items():
        d = root / str(pid)
        (d / 'task').mkdir(parents=True)
        (d / 'comm').write_text(comm + '\n')
        for tid, (tcomm, mask) in tasks.items():
            t = d / 'task' / str(tid)
            t.mkdir()
            (t / 'comm').write_text(tcomm + '\n')
            (t / 'status').write_text(f'Name:\t{tcomm}\nCpus_allowed_list:\t{mask}\n')
    return str(root)


def _plan(tmp_path, procs, parallelism=0, hosts=None, **kw):
    from scripts.run_sim_helpers import plan_shadow_cpus
    sys_cpu = _fake_sys_cpu(tmp_path / 'sys', **kw)
    proc = _fake_shadow_proc(tmp_path / 'proc', procs)
    return plan_shadow_cpus(parallelism, range(8), sys_cpu, proc, hosts=hosts)


def _shadow(pid, worker_cpus, main_mask='0-7'):
    tasks = {pid: ('shadow', main_mask)}
    tasks.update({pid + 1 + i: ('shadow-worker', str(c)) for i, c in enumerate(worker_cpus)})
    return {pid: ('shadow', tasks)}


def test_cpu_plan_alone_counts_both_sockets(tmp_path):
    """Nothing else running: no taskset, one worker per physical core (4, not Shadow's 2)."""
    cpus, workers, _ = _plan(tmp_path, {})
    assert (cpus, workers) == ('-', 4)


def test_cpu_plan_avoids_cores_of_another_run(tmp_path):
    """Another run pinned to socket 0 -> this run gets socket 1 and its siblings."""
    cpus, workers, note = _plan(tmp_path, _shadow(100, [0, 1]))
    assert (cpus, workers) == ('2-3,6-7', 2)
    assert '2 used by other Shadow runs' in note


def test_cpu_plan_explicit_parallelism_takes_that_many(tmp_path):
    cpus, workers, _ = _plan(tmp_path, _shadow(100, [0, 1]), parallelism=1)
    assert (cpus, workers) == ('2,6', 1)


def test_cpu_plan_sibling_pin_blocks_whole_core(tmp_path):
    cpus, workers, _ = _plan(tmp_path, _shadow(100, [4]))
    assert (cpus, workers) == ('1-3,5-7', 3)


def test_cpu_plan_sees_taskset_reservation_before_workers_exist(tmp_path):
    cpus, workers, _ = _plan(tmp_path, _shadow(100, [], main_mask='2-3,6-7'))
    assert (cpus, workers) == ('0-1,4-5', 2)


def test_cpu_plan_ignores_unpinned_shadow_and_other_programs(tmp_path):
    procs = _shadow(100, [])                                   # starting, unrestricted
    procs[200] = ('monerod', {200: ('monerod', '0')})          # pinned, but not Shadow
    procs[300] = ('python3', {300: ('shadow-worker', '1')})    # thread name alone is not enough
    cpus, workers, _ = _plan(tmp_path, procs)
    assert (cpus, workers) == ('-', 4)


def test_cpu_plan_everything_taken_shares(tmp_path):
    cpus, workers, note = _plan(tmp_path, _shadow(100, [0, 1, 2, 3]))
    assert (cpus, workers) == ('-', 4)
    assert 'sharing' in note


def test_cpu_plan_parallelism_above_free_cores_warns(tmp_path):
    cpus, workers, note = _plan(tmp_path, _shadow(100, [0, 1, 2]), parallelism=2)
    assert (cpus, workers) == ('3,7', 2)
    assert 'will share' in note


def test_cpu_plan_small_run_alone_is_masked_to_its_hosts(tmp_path):
    """Shadow runs at most one worker per host; reserve no more, and mask even
    when alone so the next launch sees the reservation before workers exist."""
    cpus, workers, note = _plan(tmp_path, {}, hosts=2)
    assert (cpus, workers) == ('0-1,4-5', 2)
    assert 'capped at 2 hosts' in note


def test_cpu_plan_big_run_alone_takes_whole_machine_unmasked(tmp_path):
    cpus, workers, _ = _plan(tmp_path, {}, hosts=10)
    assert (cpus, workers) == ('-', 4)


def test_cpu_plan_back_to_back_small_runs_get_disjoint_cores(tmp_path):
    """Second launch while the first (masked by the planner) is still building hosts."""
    cpus, workers, _ = _plan(tmp_path, _shadow(100, [], main_mask='0-1,4-5'), hosts=2)
    assert (cpus, workers) == ('2-3,6-7', 2)


def test_cpu_plan_explicit_parallelism_capped_at_hosts(tmp_path):
    cpus, workers, note = _plan(tmp_path, {}, parallelism=4, hosts=1)
    assert (cpus, workers) == ('0,4', 1)
    assert 'capped at 1 hosts' in note and 'share' not in note


def test_count_shadow_hosts(tmp_path):
    from scripts.run_sim_helpers import count_shadow_hosts
    cfg = tmp_path / 'shadow.yaml'
    cfg.write_text('general:\n  parallelism: 0\nhosts:\n  dnsserver:\n    network_node_id: 0\n'
                   '    processes:\n    - path: /bin/bash\n  miner-001:\n    ip_addr: 1.0.0.1\n'
                   '  # comment: not a host\n  user-001:\n    ip_addr: 1.0.0.2\n')
    assert count_shadow_hosts(str(cfg)) == 3


def test_count_shadow_hosts_golden_quickstart():
    from scripts.run_sim_helpers import count_shadow_hosts
    assert count_shadow_hosts('tests/golden/quickstart.yaml') == 18


def test_cpu_plan_falls_back_to_thread_siblings(tmp_path):
    cpus, workers, _ = _plan(tmp_path, {}, name='thread_siblings_list')
    assert (cpus, workers) == ('-', 4)


def test_cpu_plan_missing_topology_raises(tmp_path):
    from scripts.run_sim_helpers import plan_shadow_cpus
    with pytest.raises(OSError):
        plan_shadow_cpus(0, {0}, str(tmp_path), str(tmp_path))


def test_cpu_list_round_trip():
    from scripts.run_sim_helpers import _cpu_list, _fmt_cpu_list
    assert _cpu_list('0-3,8,10-11') == {0, 1, 2, 3, 8, 10, 11}
    assert _fmt_cpu_list({0, 1, 2, 3, 8, 10, 11}) == '0-3,8,10-11'
    assert _fmt_cpu_list(set()) == ''


def test_cpu_plan_cli_on_this_host(capsys):
    rc, out = _run(capsys, ['cpu-plan', '--parallelism', '0'])
    cpus, workers, note = out.rstrip('\n').split('\t')
    assert rc == 0 and int(workers) >= 1 and note


def test_cpu_plan_cli_counts_shadow_config_hosts(capsys):
    rc, out = _run(capsys, ['cpu-plan', '--shadow-config', 'tests/golden/quickstart.yaml'])
    cpus, workers, note = out.rstrip('\n').split('\t')
    assert rc == 0 and 1 <= int(workers) <= 18


def test_general_key_prints_value_or_default(tmp_path, capsys):
    src = tmp_path / 'in.yaml'
    src.write_text('general:\n  daemon_stdout: keep\n')
    bare = tmp_path / 'bare.yaml'
    bare.write_text('agents: {}\n')
    base = ['general-key', '--key', 'daemon_stdout']
    rc, out = _run(capsys, base + ['--config', str(src)])
    assert rc == 0 and out == 'keep\n'
    rc, out = _run(capsys, base + ['--config', str(bare), '--default', 'discard'])
    assert rc == 0 and out == 'discard\n'
    rc, out = _run(capsys, base + ['--config', str(bare)])
    assert rc == 0 and out == '\n'


def test_general_key_null_prints_the_default(tmp_path, capsys):
    src = tmp_path / 'in.yaml'
    src.write_text('general:\n  daemon_stdout:\n')
    rc, out = _run(capsys, ['general-key', '--key', 'daemon_stdout', '--default', 'discard',
                            '--config', str(src)])
    assert rc == 0 and out == 'discard\n'


ROTATION_WARNING = (
    'general.daemon_defaults.max-log-file-size is not 0: monerod rotates bitmonero.log '
    'at 100 MB and deletes old pieces, and only bitmonero.log is archived, so with daemon '
    'stdout discarded early log lines are lost. Set max-log-file-size: 0, or run with '
    '--daemon-stdout keep.\n')


def _rotation(capsys, tmp_path, text):
    src = tmp_path / 'c.yaml'
    src.write_text(text)
    return _run(capsys, ['check-log-rotation', '--config', str(src)])


def test_check_log_rotation_silent_when_zero(tmp_path, capsys):
    for v in ('0', '"0"'):
        rc, out = _rotation(capsys, tmp_path,
                            f'general:\n  daemon_defaults:\n    max-log-file-size: {v}\n')
        assert rc == 0 and out == ''


def test_check_log_rotation_warns_when_unset(tmp_path, capsys):
    rc, out = _rotation(capsys, tmp_path, 'general:\n  daemon_defaults:\n    log-level: 1\n')
    assert rc == 0 and out == ROTATION_WARNING


def test_check_log_rotation_warns_without_daemon_defaults(tmp_path, capsys):
    rc, out = _rotation(capsys, tmp_path, 'general:\n  stop_time: 1h\n')
    assert rc == 0 and out == ROTATION_WARNING


def _wrapped_shadow(tmp_path, binaries, extra=()):
    import yaml
    hosts = {}
    for i, b in enumerate(binaries):
        hosts[f'h{i}'] = {'processes': [{'path': '/s/monerod-quiet', 'args': [str(b), '--x']}]}
    for j, p in enumerate(extra):
        hosts[f'x{j}'] = {'processes': [{'path': str(p), 'args': 'a b'}]}
    cfg = tmp_path / 'shadow_agents.yaml'
    cfg.write_text(yaml.safe_dump({'hosts': hosts}))
    return cfg


def test_check_wrapped_binaries_all_present(tmp_path, capsys):
    good = tmp_path / 'monerod'
    good.write_text('x')
    good.chmod(0o755)
    cfg = _wrapped_shadow(tmp_path, [good])
    rc, out = _run(capsys, ['check-wrapped-binaries', '--shadow-config', str(cfg)])
    assert rc == 0 and out == ''


def test_check_wrapped_binaries_reports_missing_and_not_executable(tmp_path, capsys):
    plain = tmp_path / 'plain'
    plain.write_text('x')
    plain.chmod(0o644)
    missing = tmp_path / 'missing'
    cfg = _wrapped_shadow(tmp_path, [missing, plain, missing])
    rc, out = _run(capsys, ['check-wrapped-binaries', '--shadow-config', str(cfg)])
    assert rc == 1
    assert out.splitlines() == [
        f'daemon binary not found or not executable: {missing} (host h0)',
        f'daemon binary not found or not executable: {plain} (host h1)']


def test_check_wrapped_binaries_ignores_unwrapped_processes(tmp_path, capsys):
    cfg = _wrapped_shadow(tmp_path, [], extra=[tmp_path / 'nope'])
    rc, out = _run(capsys, ['check-wrapped-binaries', '--shadow-config', str(cfg)])
    assert rc == 0 and out == ''


def test_check_wrapped_binaries_string_args(tmp_path, capsys):
    import yaml
    cfg = tmp_path / 's.yaml'
    cfg.write_text(yaml.safe_dump({'hosts': {'h': {'processes': [
        {'path': '/s/monerod-quiet', 'args': f'{tmp_path}/gone --y'}]}}}))
    rc, out = _run(capsys, ['check-wrapped-binaries', '--shadow-config', str(cfg)])
    assert rc == 1 and f'{tmp_path}/gone (host h)' in out


# AGT-4: the summary shows the agent-health figures and the "Agents healthy"
# criterion; reports without them (older runs) render as before.
def _health_report(tmp_path, **summary_extra):
    base = {k: v for k, v in FINAL_REPORT.items() if k != "historical_data"}
    sc = {"blocks_created": True, "transactions_in_blocks": True, **summary_extra.pop("sc", {})}
    report = {**base, "summary": {**base["summary"], "success_criteria": sc, **summary_extra}}
    p = tmp_path / "final_report.json"
    p.write_text(json.dumps(report))
    return p


def _summary_text(report, tmp_path, capsys):
    out = tmp_path / "summary.txt"
    _run(capsys, ["write-summary-report", "--report", str(report), "--out", str(out),
                  "--run-name", "r", "--wall-time", "1h", "--exit-code", "0"])
    return out.read_text()


def test_summary_prints_failed_agents_and_the_failing_criterion(tmp_path, capsys):
    report = _health_report(tmp_path, agents_failed_count=2, agents_failed=["user-003", "user-009"],
                            agents_with_failure_events=3, sc={"agents_healthy": False})
    text = _summary_text(report, tmp_path, capsys)
    assert "  Agents healthy                 FAIL" in text
    assert "Agents failed:    2 (user-003, user-009)" in text
    assert "Agents with failure events: 3" in text
    assert "Result: SOME CHECKS FAILED" in text
    _, out = _run(capsys, ["print-summary-kv", "--report", str(report)])
    assert "CRITERIA=Agents healthy: FAIL" in out
    assert _kv(out)["ALL_PASS"] == "no"


def test_summary_lists_agents_failed_offline_by_design(tmp_path, capsys):
    report = _health_report(tmp_path, agents_failed_count=0, agents_failed=[],
                            agents_failed_offline_by_design=["user-005", "user-012"],
                            agents_with_failure_events=0, sc={"agents_healthy": True})
    text = _summary_text(report, tmp_path, capsys)
    assert "Agents failed offline by design (not counted): user-005, user-012" in text


def test_summary_prints_a_passing_agents_healthy(tmp_path, capsys):
    report = _health_report(tmp_path, agents_failed_count=0, agents_failed=[],
                            agents_with_failure_events=1, sc={"agents_healthy": True})
    text = _summary_text(report, tmp_path, capsys)
    assert "  Agents healthy                 PASS" in text
    assert "Agents failed:    0\n" in text
    assert "Agents with failure events: 1" in text
    assert "Result: ALL CHECKS PASSED" in text


def test_summary_of_an_older_report_has_no_agent_lines(tmp_path, capsys):
    report = _health_report(tmp_path)
    text = _summary_text(report, tmp_path, capsys)
    assert "Agents" not in text
    assert "Result: ALL CHECKS PASSED" in text
    _, out = _run(capsys, ["print-summary-kv", "--report", str(report)])
    assert "Agents healthy" not in out
    assert _kv(out)["ALL_PASS"] == "yes"
