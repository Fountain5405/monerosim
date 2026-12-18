"""MEAS-10: log readers must see a node's whole daemon log, however it is stored.

A run's bitmonero.log may be plain, gzipped (scripts/compress_archives.sh) or
rotated into pieces (bitmonero.log-<time>, oldest first, then bitmonero.log).
Each reader must give the same answer for all three layouts of the same text.
The text is twelve real block-add records copied from a quickstart miner log
(tests/fixtures/B2/), split in two halves, plus a few lines in the documented
format of the PoP/SoP messages the uncle and stranding readers look for.
"""
import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import (attacker_stranding, compare_chains, honest_chain_from_log,
                     selfish_mining_analysis, uncle_attribution)

REPO = Path(__file__).resolve().parent.parent
FIX = REPO / "tests" / "fixtures" / "B2"
HALF_A = (FIX / "miner_blocks_a.txt").read_text()      # heights 0-5
HALF_B = (FIX / "miner_blocks_b.txt").read_text()      # heights 6-11
VARIANTS = ["plain", "gz", "rotated", "rotated_gz"]

PFX = "2000-01-01 00:20:30.000\t[P2P1]\tINFO\tblockchain\tsrc/x.cpp:1\t"
UNCLE_1 = PFX + "SIM-PoP: uncle <" + "a" * 64 + "> at height 5 COUNTED\n"
UNCLE_2 = PFX + "SIM-PoP: uncle <" + "b" * 64 + "> at height 9 COUNTED\n"
EMBED_1 = PFX + "SIM-PoP: embedding uncle header (80 B) at height 4\n"      # parent: block at 3
EMBED_2 = PFX + "SIM-PoP: embedding uncle header (80 B) at height 9\n"      # parent: block at 8
FORK_1 = PFX + "SIM-PoP: fork 5 alt 5/12 vs main 5/9 -> KEEP\n"
FORK_2 = PFX + "SIM-PoP: fork 8 alt 8/13 vs main 8/9 -> KEEP\n"
ABANDON_1 = PFX + "REORGANIZE on height: 3 of 15\n"
ABANDON_2 = PFX + "REORGANIZE on height: 6 of 18\n"
REORG_1 = PFX + "REORGANIZE SUCCESS! on height: 4, new blockchain size: 9\n"

CONFIG = """\
agents:
  honest-001: {script: agents.autonomous_miner, hashrate: 50}
  attacker-miner: {script: agents.selfish_miner, hashrate: 50}
  attacker-bridge: {script: agents.selfish_bridge}
"""


def put_log(run: Path, node: str, first: str, second: str, variant: str) -> None:
    d = run / "daemon_logs" / f"monero-{node}"
    d.mkdir(parents=True, exist_ok=True)
    if variant == "plain":
        (d / "bitmonero.log").write_text(first + second)
    elif variant == "gz":
        with gzip.open(d / "bitmonero.log.gz", "wt") as f:
            f.write(first + second)
    elif variant == "rotated":
        (d / "bitmonero.log-20000101-001500").write_text(first)
        (d / "bitmonero.log").write_text(second)
    else:
        with gzip.open(d / "bitmonero.log-20000101-001500.gz", "wt") as f:
            f.write(first)
        with gzip.open(d / "bitmonero.log.gz", "wt") as f:
            f.write(second)


def make_run(tmp_path: Path, variant: str) -> Path:
    """Same run, stored as `variant`; the directory name does not depend on it."""
    run = tmp_path / variant / "20261218_000000_cell"
    run.mkdir(parents=True, exist_ok=True)
    (run / "input_config.yaml").write_text(CONFIG)
    put_log(run, "honest-001", HALF_A + UNCLE_1 + EMBED_1 + FORK_1,
            HALF_B + UNCLE_2 + EMBED_2 + FORK_2, variant)
    put_log(run, "attacker-bridge", HALF_A + REORG_1, HALF_B, variant)
    put_log(run, "attacker-miner", HALF_A + ABANDON_1, HALF_B + ABANDON_2, variant)
    return run


def run_script(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *map(str, args)], cwd=REPO, capture_output=True, text=True)


@pytest.mark.parametrize("variant", VARIANTS)
def test_block_time_analysis_reads_every_piece(tmp_path, variant):
    want = run_script("scripts/block_time_analysis.py", make_run(tmp_path, "plain"))
    got = run_script("scripts/block_time_analysis.py", make_run(tmp_path, variant))
    assert "11 blocks" in want.stdout and "no miner log" not in want.stdout
    assert got.stdout == want.stdout


@pytest.mark.parametrize("variant", VARIANTS)
def test_honest_chain_from_log_reads_every_piece(tmp_path, variant):
    out = tmp_path / f"{variant}.json"
    r = run_script("scripts/honest_chain_from_log.py", make_run(tmp_path, variant), "--out", out)
    assert r.returncode == 0, r.stderr
    chain = json.loads(out.read_text())["chain"]
    assert [b["height"] for b in chain] == list(range(1, 12))


@pytest.mark.parametrize("variant", VARIANTS)
def test_uncle_attribution_reads_every_piece(tmp_path, variant):
    res = uncle_attribution.attribute(make_run(tmp_path, variant))
    assert res["uncles_counted"] == 2
    assert res["per_node"]["honest-001"]["embedded"] == 2


@pytest.mark.parametrize("variant", VARIANTS)
def test_uncle_parents_reads_every_piece(tmp_path, variant):
    r = run_script("scripts/uncle_parents.py", make_run(tmp_path, variant))
    assert r.returncode == 0, r.stderr
    assert r.stdout == "cell embeddings by (parent miner, sibling miners): {('?', '-'): 2}\n"


@pytest.mark.parametrize("variant", VARIANTS)
def test_attacker_stranding_reads_every_piece(tmp_path, variant):
    row = attacker_stranding.run_row(make_run(tmp_path, variant), 10)
    assert row["runs"] == 2 and row["abandoned_runs"] == 2 and row["bridge_max_reorg"] == 5


@pytest.mark.parametrize("variant", VARIANTS)
def test_selfish_honest_reference_reads_every_piece(tmp_path, variant):
    run = make_run(tmp_path, variant)
    cfg = selfish_mining_analysis.load_raw_config(run / "input_config.yaml")
    ref = selfish_mining_analysis.honest_reference(run, cfg, {}, {"attacker-miner"}, [])
    assert ref["blocks"] == 11 and ref["tip"] == 11


@pytest.mark.parametrize("variant", VARIANTS)
def test_compare_chains_reads_every_piece(tmp_path, variant):
    plain, other = make_run(tmp_path, "plain"), make_run(tmp_path, variant)
    results = compare_chains.compare_runs(plain, other)
    assert results and all(r.identical and r.common == 12 for r in results), results
    # and the reverse direction, so a truncated side cannot hide in either slot
    assert all(r.common == 12 for r in compare_chains.compare_runs(other, plain))


def test_compare_chains_takes_the_later_piece_when_a_height_repeats(tmp_path):
    """A reorganization re-adds a height in the newer piece; the newer id wins."""
    run = tmp_path / "r"
    newer = HALF_B.replace(HALF_B.splitlines()[1].split("<")[1][:8], "deadbeef", 1)
    put_log(run, "n", HALF_A + HALF_B, newer, "rotated")
    chain = compare_chains.chain_from_logs(compare_chains.node_logs(run, "monero-n"))
    assert chain[6].startswith("deadbeef")


def test_honest_chain_text_helper_orders_pieces_oldest_first(tmp_path):
    put_log(tmp_path, "n", "first\n", "second\n", "rotated")
    assert honest_chain_from_log.daemon_log_text(tmp_path, "n") == "first\nsecond\n"
    assert honest_chain_from_log.daemon_log_text(tmp_path, "absent") is None
