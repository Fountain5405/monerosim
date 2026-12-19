"""analyze_network_connectivity.py reads the run's own registry and logs (MEAS-5, MEAS-10)."""
import gzip
import json
import shutil
from pathlib import Path

from scripts.analyze_network_connectivity import (
    NetworkConnectivityAnalyzer, main, resolve_registry_dir)

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "B1"


def _run(tmp_path):
    run = tmp_path / "20261218_000000_fixture"
    shutil.copytree(FIXTURES / "run", run)
    return run


def _config(tmp_path, gml=None):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"network:\n  path: {gml}\n" if gml else "general: {}\n")
    return str(cfg)


def _edges(run):
    out = run / "analysis_output" / "network_connectivity" / "network_graph.json"
    data = json.loads(out.read_text())
    return {n["id"] for n in data["nodes"]}, {frozenset((e["source"], e["target"])) for e in data["edges"]}


def test_finds_the_runs_nodes_and_their_connections(tmp_path):
    run = _run(tmp_path)
    assert main(["--config", _config(tmp_path), "--run-dir", str(run)]) == 0
    nodes, edges = _edges(run)
    assert nodes == {"miner-001", "miner-002", "user-01"}          # not miner-distributor (no daemon)
    assert edges == {frozenset(p) for p in
                     [("miner-001", "miner-002"), ("miner-001", "user-01"), ("miner-002", "user-01")]}


def test_gzipped_logs_give_the_same_graph(tmp_path):
    run = _run(tmp_path)
    for log in (run / "daemon_logs").glob("monero-*/bitmonero.log"):
        with open(log, "rb") as src, gzip.open(str(log) + ".gz", "wb") as dst:
            shutil.copyfileobj(src, dst)
        log.unlink()
    assert main(["--config", _config(tmp_path), "--run-dir", str(run)]) == 0
    assert len(_edges(run)[1]) == 3


def test_zero_edges_exits_nonzero(tmp_path):
    run = _run(tmp_path)
    for log in (run / "daemon_logs").glob("monero-*/bitmonero.log"):
        log.write_text("".join(l for l in log.read_text().splitlines(keepends=True)
                               if "handshaked" not in l))
    assert main(["--config", _config(tmp_path), "--run-dir", str(run)]) == 1


def test_zero_nodes_exits_nonzero(tmp_path):
    run = _run(tmp_path)
    shutil.rmtree(run / "daemon_logs")
    assert main(["--config", _config(tmp_path), "--run-dir", str(run)]) == 1


def test_registry_comes_from_the_run_not_the_default_shared_dir(tmp_path):
    run = _run(tmp_path)
    assert resolve_registry_dir(run) == run / "transaction_registry"
    shutil.move(str(run / "transaction_registry"), str(tmp_path / "live_shared"))
    (run / "shadow_output").mkdir()
    (run / "shadow_output" / "run_env.sh").write_text(f'MONEROSIM_SHARED_DIR="{tmp_path / "live_shared"}"\n')
    assert resolve_registry_dir(run) == tmp_path / "live_shared"


def test_repo_style_gml_with_unlabelled_integer_nodes_loads(tmp_path):
    cfg = _config(tmp_path, FIXTURES / "tiny.gml")
    a = NetworkConnectivityAnalyzer(cfg, str(tmp_path), str(tmp_path / "out"))
    g = a._load_gml_graph()
    assert g is not None and sorted(g.nodes()) == [0, 1] and g.number_of_edges() == 2


# --- B2-2: --logs never borrows the newest run -------------------------------

def _newest_run_env(tmp_path, monkeypatch):
    """A newest run under the archive base, reachable only by the 'newest' fallback."""
    base = tmp_path / "base"
    base.mkdir()
    shutil.copytree(FIXTURES / "run", base / "20261218_000000_newest")
    monkeypatch.setenv("MONEROSIM_ARCHIVE_BASE", str(base))
    monkeypatch.delenv("MONEROSIM_RUN_DIR", raising=False)
    return base / "20261218_000000_newest"


def test_logs_without_run_dir_is_an_error_not_the_newest_run(tmp_path, monkeypatch, capsys):
    newest = _newest_run_env(tmp_path, monkeypatch)
    out = tmp_path / "out"
    assert main(["--config", _config(tmp_path), "--logs", str(newest / "daemon_logs"),
                 "--output", str(out)]) == 2
    assert "--run-dir" in capsys.readouterr().err
    assert not out.exists()


def test_logs_with_registry_dir_needs_no_run(tmp_path, monkeypatch):
    newest = _newest_run_env(tmp_path, monkeypatch)
    other = _run(tmp_path)                       # the run the logs and registry belong to
    out = tmp_path / "out"
    assert main(["--config", _config(tmp_path), "--logs", str(other / "daemon_logs"),
                 "--registry-dir", str(other / "transaction_registry"), "--output", str(out)]) == 0
    assert not (newest / "analysis_output").exists()
    data = json.loads((out / "network_graph.json").read_text())
    assert {n["id"] for n in data["nodes"]} == {"miner-001", "miner-002", "user-01"}


def test_empty_logs_dir_is_an_error_and_never_falls_back_to_the_runs_logs(tmp_path):
    run = _run(tmp_path)                         # the run has good logs of its own
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["--config", _config(tmp_path), "--run-dir", str(run), "--logs", str(empty)]) == 1


def test_logs_dir_that_does_not_exist_is_an_error(tmp_path):
    run = _run(tmp_path)
    assert main(["--config", _config(tmp_path), "--run-dir", str(run),
                 "--logs", str(tmp_path / "nope")]) == 2


def test_logs_with_run_dir_still_uses_those_logs(tmp_path):
    run = _run(tmp_path)
    moved = tmp_path / "elsewhere"
    shutil.move(str(run / "daemon_logs"), str(moved))
    assert main(["--config", _config(tmp_path), "--run-dir", str(run), "--logs", str(moved)]) == 0
    assert len(_edges(run)[1]) == 3
