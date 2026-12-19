# scripts/test_selfish_matrix.py
"""Unit tests for the matrix runner: config generation, cell planning, the
run/analyze pipeline (with the sim launch and analyzer mocked), and table
rendering. No simulation is ever started."""
from pathlib import Path

import copy
import pytest
import yaml

from scripts.selfish_matrix import (
    apply_overlay, build_config, plan_cells, render_table, run_cell,
    _sanitize,
)

BASE = {
    "general": {"stop_time": "6h", "simulation_seed": 12345,
                "mining": {"mode": "native"}},
    "agents": {
        "honest-001": {"daemon": "monerod", "script": "agents.autonomous_miner",
                       "hashrate": 3},
        "honest-002": {"daemon": "monerod", "script": "agents.autonomous_miner",
                       "hashrate": 3},
        "attacker-miner": {"daemon": "monerod", "script": "agents.selfish_miner",
                           "hashrate": 4,
                           "attributes": {"strategy": "honest",
                                          "bridge_agent": "attacker-bridge"}},
        "attacker-bridge": {"daemon": "monerod", "script": "agents.selfish_bridge"},
    },
}


def _spec(tmp_path, axes, **kw):
    base = tmp_path / "base.yaml"
    base.write_text(yaml.safe_dump(BASE))
    spec = {"name": "t", "base": str(base), "axes": axes}
    spec.update(kw)
    return spec


def test_build_config_merges_overlays(tmp_path):
    spec = _spec(tmp_path, {}, stop_time="2h", seed=99)
    cfg = build_config(spec, {"s": {
        "attacker": {"attributes": {"strategy": "eyal_sirer", "release_lead": "2"}},
        "honest": {"daemon_options": {"sim-publish-or-perish": True}},
    }})
    att = cfg["agents"]["attacker-miner"]
    # attributes MERGE: bridge_agent survives, strategy overridden, new key added
    assert att["attributes"] == {"strategy": "eyal_sirer", "release_lead": "2",
                                 "bridge_agent": "attacker-bridge"}
    for hid in ("honest-001", "honest-002"):
        assert cfg["agents"][hid]["daemon_options"] == {"sim-publish-or-perish": True}
    assert cfg["general"]["stop_time"] == "2h"
    assert cfg["general"]["simulation_seed"] == 99


def test_spec_general_daemon_stdout_reaches_the_cell_config(tmp_path):
    spec = _spec(tmp_path, {}, general={"daemon_stdout": "keep"})
    cfg = build_config(spec, {})
    assert cfg["general"]["daemon_stdout"] == "keep"
    assert cfg["general"]["stop_time"] == "6h"


def test_hashrate_split_scalar_and_list(tmp_path):
    spec = _spec(tmp_path, {})
    cfg = build_config(spec, {"a": {"attacker": {"hashrate": 5},
                                    "honest": {"hashrate": [4, 3]}}})
    assert cfg["agents"]["attacker-miner"]["hashrate"] == 5
    assert cfg["agents"]["honest-001"]["hashrate"] == 4
    assert cfg["agents"]["honest-002"]["hashrate"] == 3
    with pytest.raises(SystemExit, match="hashrate list of 1"):
        build_config(spec, {"a": {"honest": {"hashrate": [4]}}})


def test_overlay_targets_and_eclipsed_victims(tmp_path):
    base = yaml.safe_load(yaml.safe_dump(BASE))
    base["agents"]["victim-001"] = {
        "daemon": "monerod", "script": "agents.autonomous_miner", "hashrate": 2,
        "attributes": {"eclipsed": "true"}}
    p = tmp_path / "base2.yaml"
    p.write_text(yaml.safe_dump(base))
    cfg = yaml.safe_load(yaml.safe_dump(base))
    apply_overlay(cfg, {"honest": {"daemon_options": {"x": True}},
                        "bridges": {"daemon_options": {"y": True}},
                        "all": {"daemon_options": {"z": True}}}, "t")
    assert cfg["agents"]["victim-001"]["daemon_options"] == {"z": True}  # not x
    assert cfg["agents"]["honest-001"]["daemon_options"] == {"x": True, "z": True}
    assert cfg["agents"]["attacker-bridge"]["daemon_options"] == {"y": True, "z": True}
    with pytest.raises(SystemExit, match="unknown overlay target"):
        apply_overlay(cfg, {"islands": {}}, "t")


def test_overlay_target_may_name_one_agent():
    """Partial-adoption specs flag single daemons: an agent id is a target
    that reaches only that agent; a name that is neither a group nor an
    agent is still rejected."""
    cfg = yaml.safe_load(yaml.safe_dump(BASE))
    apply_overlay(cfg, {"honest-002": {"daemon_options": {"sop": True}},
                        "honest": {"daemon_options": {"w": 16}}}, "t")
    assert cfg["agents"]["honest-002"]["daemon_options"] == {"sop": True, "w": 16}
    assert cfg["agents"]["honest-001"]["daemon_options"] == {"w": 16}
    with pytest.raises(SystemExit, match="unknown overlay target"):
        apply_overlay(cfg, {"honest-009": {}}, "t")


def test_relays_target_reaches_only_forwarding_nodes():
    """SoP-style gossip specs must flip relays to monerod-sim (a vanilla
    monerod relay drops the workshare levin message) without touching the
    attacker, its bridge, or any miner."""
    from scripts.selfish_matrix import apply_overlay
    base = yaml.safe_load(yaml.safe_dump(BASE))
    base["agents"]["relay-001"] = {"daemon": "monerod", "start_time": "30s"}
    cfg = yaml.safe_load(yaml.safe_dump(base))
    apply_overlay(cfg, {"relays": {"daemon": "monerod-sim",
                                   "daemon_options": {"sim-share-or-perish": True}}}, "t")
    r = cfg["agents"]["relay-001"]
    assert r["daemon"] == "monerod-sim"
    assert r["daemon_options"] == {"sim-share-or-perish": True}
    # nobody else moved: attacker stock, bridge stock, honest miner untouched
    assert "daemon_options" not in cfg["agents"]["attacker-miner"]
    assert "daemon_options" not in cfg["agents"]["attacker-bridge"]
    assert "daemon_options" not in cfg["agents"]["honest-001"]


def test_plan_cells_product_and_exclude(tmp_path):
    axes = {
        "strategy": {"es": {}, "honest": {}},
        "cm": {"none": {}, "pop": {"honest": {"daemon_options": {"p": True}}}},
    }
    cells = plan_cells(_spec(tmp_path, axes))
    assert len(cells) == 4
    assert {c[0] for c in cells} == {"es_none", "es_pop", "honest_none", "honest_pop"}
    cells = plan_cells(_spec(tmp_path, axes, exclude=[{"strategy": "honest", "cm": "pop"}]))
    assert "honest_pop" not in {c[0] for c in cells}
    assert _sanitize("lead 2/ω=0.3") == "lead_2___0.3"   # per-char, like run_sim.sh


def _fake_analyze(run_dir, chain_path=None):
    return {"alpha": 0.4, "alpha_eff": 0.4, "release_lead": 1, "eclipse": False,
            "share": 0.47, "controlled": None, "gamma": 0.0, "n_ties": 3,
            "attacker_orphan_rate": 0.2, "network_orphan_rate": 0.25,
            "canonical_blocks": 180, "msb_max_z": 4.2,
            "theory": {"es_gamma0": 0.484}, "verdicts": [{"name": "v", "pass": True}]}


def test_run_cell_pipeline_and_resume(tmp_path, monkeypatch):
    spec = _spec(tmp_path, {"strategy": {"es": {}}})
    archive = tmp_path / "archive"
    archive.mkdir()
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        run_name = cmd[cmd.index("--name") + 1]
        (archive / f"20260922_000000_{run_name}").mkdir()

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()

    monkeypatch.setattr("scripts.selfish_matrix.subprocess.run", fake_run)
    monkeypatch.setattr("scripts.selfish_mining_analysis.analyze_run", _fake_analyze)

    row = run_cell(spec, "es", {"strategy": "es"}, {"strategy": {}},
                   tmp_path / "work", archive)
    assert row["share"] == 0.47 and row["all_verdicts_pass"] is True
    assert row["run_dir"].endswith("t__es")
    assert (tmp_path / "work" / "cells" / "es.json").exists()
    assert (tmp_path / "work" / "configs" / "es.yaml").exists()

    row2 = run_cell(spec, "es", {"strategy": "es"}, {"strategy": {}},
                    tmp_path / "work", archive)
    assert len(calls) == 1          # marker present -> no second launch


def test_run_cell_records_failure(tmp_path, monkeypatch):
    spec = _spec(tmp_path, {"strategy": {"es": {}}})

    def fake_run(cmd, **kw):
        class P:
            returncode = 1
            stdout = ""
            stderr = "preflight failed"
        return P()

    monkeypatch.setattr("scripts.selfish_matrix.subprocess.run", fake_run)
    row = run_cell(spec, "es", {"strategy": "es"}, {"strategy": {}},
                   tmp_path / "work", tmp_path)
    assert "error" in row and "preflight failed" in row["error"]


def test_render_table(tmp_path):
    spec = _spec(tmp_path, {"strategy": {"es": {}, "honest": {}}})
    rows = [
        {"cell": "es", "values": {}, "alpha": 0.4, "share": 0.47,
         "controlled": None, "gamma": 0.0, "attacker_orphan_rate": 0.2,
         "network_orphan_rate": 0.25, "msb_max_z": 4.2, "canonical_blocks": 180,
         "verdicts": [("v", True)], "all_verdicts_pass": True,
         "run_dir": "/x/archived_runs/20260922_000000_t__es"},
        {"cell": "honest", "values": {}, "error": "boom"},
    ]
    table = render_table(spec, rows)
    assert "PASS" in table and "0.470" in table and "t__es" in table
    assert "Failed cells" in table and "boom" in table


def test_render_table_two_axes_columns_align(tmp_path):
    """Review 2026-09-25 F6: with two axes the old renderer emitted one `cell`
    column under two axis headers, shifting every value one column left
    (gamma read as attacker orphan, ...). Each axis now gets its column."""
    spec = _spec(tmp_path, {"strategy": {"es": {}}, "countermeasure": {"sop2": {}, "stock": {}}})
    rows = [{"cell": "es_sop2", "values": {"strategy": "es", "countermeasure": "sop2"},
             "alpha": 0.4, "share": 0.0, "controlled": None, "gamma": 0.0,
             "attacker_orphan_rate": 1.0, "network_orphan_rate": 0.353,
             "msb_max_z": 1.417, "canonical_blocks": 66, "verdicts": [("v", False)],
             "all_verdicts_pass": False, "health": {"summary": "REORG 0/9; EXC 9"},
             "run_dir": "/x/archived_runs/20260925_000000_t__es_sop2"}]
    table = render_table(spec, rows)
    header, sep, row = [l for l in table.splitlines() if l.startswith("|")][:3]
    cols = [c.strip() for c in header.strip("|").split("|")]
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert len(cols) == len(cells)
    got = dict(zip(cols, cells))
    assert got["strategy"] == "es" and got["countermeasure"] == "sop2"
    assert got["gamma"] == "0.000" and got["att_orph"] == "1.000"
    assert got["net_orph"] == "0.353" and got["msb_z"] == "1.417"
    assert got["health"] == "REORG 0/9; EXC 9"


def test_main_dry_run_generates_overlaid_configs(tmp_path, monkeypatch, capsys):
    spec = {
        "name": "t", "base": str(tmp_path / "base.yaml"), "stop_time": "1h",
        "axes": {
            "strategy": {"es": {"attacker": {"attributes": {"strategy": "eyal_sirer"}}},
                         "honest": {}},
            "cm": {"none": {},
                   "relay": {"honest": {"daemon_options": {"sim-relay-alt-blocks": True}}}},
        },
    }
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(BASE))
    spec_path = tmp_path / "spec.yaml"
    spec_path.write_text(yaml.safe_dump(spec, sort_keys=False))   # axis order = cell-name order
    monkeypatch.setenv("MONEROSIM_MATRIX_WORKROOT", str(tmp_path / "mw"))
    monkeypatch.setattr("sys.argv", ["selfish_matrix.py", str(spec_path), "--dry-run"])
    import scripts.selfish_matrix as sm
    assert sm.main() == 0
    out = capsys.readouterr().out
    assert "4 cell(s) planned" in out
    cfg = yaml.safe_load((tmp_path / "mw" / "t" / "configs" / "es_relay.yaml").read_text())
    assert cfg["agents"]["attacker-miner"]["attributes"]["strategy"] == "eyal_sirer"
    assert cfg["agents"]["honest-001"]["daemon_options"] == {"sim-relay-alt-blocks": True}
    assert cfg["general"]["stop_time"] == "1h"


# --- review 2026-09-26: overlay mutation / aliasing; plumbing-failure flag ----

def test_build_config_does_not_mutate_spec_overlays(tmp_path):
    """_apply_hashrates popped `hashrate` out of the spec's shared overlay
    dict, so a hashrate axis value applied only to the FIRST cell using it
    (later cells silently ran at the base alpha)."""
    spec = _spec(tmp_path, {"s": {"es": {}}})
    overlay = {"honest": {"hashrate": [4, 3]}, "attacker": {"hashrate": 5}}
    cfg1 = build_config(spec, {"a": overlay})
    cfg2 = build_config(spec, {"a": overlay})
    for cfg in (cfg1, cfg2):
        assert cfg["agents"]["honest-001"]["hashrate"] == 4
        assert cfg["agents"]["honest-002"]["hashrate"] == 3
        assert cfg["agents"]["attacker-miner"]["hashrate"] == 5
    assert overlay == {"honest": {"hashrate": [4, 3]}, "attacker": {"hashrate": 5}}


def test_overlay_does_not_leak_through_yaml_aliases(tmp_path):
    """_merge_stanza updated the agent's sub-dict in place; with a YAML anchor
    shared between agents, an overlay aimed at `honest` rewrote every agent
    sharing the alias (a network-wide flag flip measured as 'honest only')."""
    base = tmp_path / "base.yaml"
    base.write_text(
        "general: {stop_time: 6h, mining: {mode: native}}\n"
        "agents:\n"
        "  honest-001: {daemon: monerod, script: agents.autonomous_miner, hashrate: 3,\n"
        "               daemon_options: &common {log-level: 1}}\n"
        "  relay-001: {daemon: monerod, daemon_options: *common}\n"
        "  attacker-miner: {daemon: monerod, script: agents.selfish_miner, hashrate: 4,\n"
        "                   daemon_options: *common,\n"
        "                   attributes: {strategy: honest, bridge_agent: attacker-bridge}}\n"
        "  attacker-bridge: {daemon: monerod, script: agents.selfish_bridge}\n")
    spec = {"name": "t", "base": str(base), "axes": {"c": {"x": {}}}}
    cfg = build_config(spec, {"c": {"honest": {"daemon_options": {"sim-publish-or-perish": True}}}})
    assert cfg["agents"]["honest-001"]["daemon_options"] == {"log-level": 1, "sim-publish-or-perish": True}
    assert cfg["agents"]["relay-001"]["daemon_options"] == {"log-level": 1}
    assert cfg["agents"]["attacker-miner"]["daemon_options"] == {"log-level": 1}
    from scripts.selfish_matrix import dump_config
    dump_config(cfg, tmp_path / "out" / "x.yaml")
    dumped = (tmp_path / "out" / "x.yaml").read_text()
    assert "&id" not in dumped and "*id" not in dumped      # no aliases in generated configs
    assert yaml.safe_load(dumped)["agents"]["relay-001"]["daemon_options"] == {"log-level": 1}


def test_run_cell_flags_cell_with_no_attacker_blocks(tmp_path, monkeypatch):
    """An attacker at 4 h/s that found ZERO blocks in 6 h did not run (bridge
    never connected, daemon never mined): the cell proves nothing and must not
    read as a clean share of 0.000."""
    spec = _spec(tmp_path, {"strategy": {"es": {}}})
    archive = tmp_path / "archive"
    archive.mkdir()

    def fake_run(cmd, **kw):
        run_name = cmd[cmd.index("--name") + 1]
        (archive / f"20260922_000000_{run_name}").mkdir()

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()

    def fake_analyze(run_dir, chain_path=None):
        r = dict(_fake_analyze(run_dir))
        r["share"] = 0.0
        r["orphan_stats"] = {"attacker_found": 0, "attacker_canonical": 0}
        r["preload_blocks"] = 336
        return r

    monkeypatch.setattr("scripts.selfish_matrix.subprocess.run", fake_run)
    monkeypatch.setattr("scripts.selfish_mining_analysis.analyze_run", fake_analyze)
    row = run_cell(spec, "es", {"strategy": "es"}, {"strategy": {}}, tmp_path / "work", archive)
    assert row["attacker_found"] == 0
    assert row["preload_blocks"] == 336
    assert row["health"]["ok"] is False
    assert "no-attacker-blocks" in row["health"]["summary"]


def test_reanalyze_rewrites_markers_without_launching(tmp_path, monkeypatch, capsys):
    """--reanalyze recomputes health + analysis from the archived run dirs
    (analysis fixes must never require re-running simulations)."""
    import json
    import sys
    from scripts.selfish_matrix import main
    spec_path = tmp_path / "spec.yaml"
    base = tmp_path / "base.yaml"
    base.write_text(yaml.safe_dump(BASE))
    spec_path.write_text(yaml.safe_dump({"name": "t", "base": str(base), "axes": {"strategy": {"es": {}}}}))
    work = tmp_path / "work" / "t"
    run_dir = tmp_path / "archive" / "20260926_000000_t__es"
    run_dir.mkdir(parents=True)
    (work / "cells").mkdir(parents=True)
    (work / "cells" / "es.json").write_text(json.dumps(
        {"cell": "es", "values": {"strategy": "es"}, "run_dir": str(run_dir), "returncode": 0, "share": 0.9}))

    def no_launch(cmd, *a, **k):
        if any("run_sim.sh" in str(c) for c in cmd):
            raise AssertionError("reanalyze must not launch run_sim.sh")

        class P:          # the commit stamp (`git rev-parse`) is fine
            returncode = 0
            stdout = "abc1234"
            stderr = ""
        return P()
    monkeypatch.setattr("scripts.selfish_matrix.subprocess.run", no_launch)

    def fake_analyze(rd, chain_path=None):
        r = dict(_fake_analyze(rd))
        r["share"] = 0.11
        r["share_honest_ref"] = 0.10
        r["orphan_stats"] = {"attacker_found": 40}
        return r
    monkeypatch.setattr("scripts.selfish_mining_analysis.analyze_run", fake_analyze)
    monkeypatch.setenv("MONEROSIM_MATRIX_WORKROOT", str(tmp_path / "work"))
    monkeypatch.setattr(sys, "argv", ["selfish_matrix.py", str(spec_path), "--reanalyze"])
    rc = main()
    row = json.loads((work / "cells" / "es.json").read_text())
    assert row["share"] == 0.11 and row["share_honest_ref"] == 0.10 and row["attacker_found"] == 40
    table = (work / "table.md").read_text()
    assert "share_h" in table and "0.110" in table and "0.100" in table
    assert rc in (0, 1)


def test_reanalyze_recovers_run_dir_from_run_name(tmp_path, monkeypatch):
    """A cell whose run_sim.sh exited non-zero AFTER archiving (2026-09-26:
    the script file was rewritten under 12 running instances) has a complete
    archive but a row with no run_dir; --reanalyze finds it by run name."""
    import json
    import sys
    from scripts.selfish_matrix import main
    spec_path = tmp_path / "spec.yaml"
    base = tmp_path / "base.yaml"
    base.write_text(yaml.safe_dump(BASE))
    spec_path.write_text(yaml.safe_dump({"name": "t", "base": str(base), "axes": {"strategy": {"es": {}}}}))
    work = tmp_path / "work" / "t"
    archive = tmp_path / "archive"
    run_dir = archive / "20260926_140803_t__es"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.txt").write_text("Exit code: 0\n")
    (work / "cells").mkdir(parents=True)
    (work / "cells" / "es.json").write_text(json.dumps(
        {"cell": "es", "values": {"strategy": "es"}, "run_name": "t__es", "returncode": 126,
         "error": "./run_sim.sh: line 2158: ...: Is a directory"}))

    def no_launch(cmd, *a, **k):
        assert not any("run_sim.sh" in str(c) for c in cmd)

        class P:
            returncode = 0
            stdout = "abc1234"
            stderr = ""
        return P()
    monkeypatch.setattr("scripts.selfish_matrix.subprocess.run", no_launch)
    monkeypatch.setattr("scripts.selfish_mining_analysis.analyze_run", _fake_analyze)
    monkeypatch.setenv("MONEROSIM_MATRIX_WORKROOT", str(tmp_path / "work"))
    monkeypatch.setenv("MONEROSIM_ARCHIVE_BASE", str(archive))
    monkeypatch.setattr(sys, "argv", ["selfish_matrix.py", str(spec_path), "--reanalyze"])
    main()
    row = json.loads((work / "cells" / "es.json").read_text())
    assert row["run_dir"] == str(run_dir) and row["recovered_run_dir"] is True
    assert row["share"] == 0.47 and "error" not in row


REPO = Path(__file__).resolve().parent.parent


def _plan_and_build(spec_name):
    from scripts.selfish_matrix import load_spec
    spec = load_spec(REPO / "studies" / "sop" / "configs" / "matrix" / f"{spec_name}.yaml")
    return spec, {cell: build_config(spec, overlays) for cell, _values, overlays in plan_cells(spec)}


def test_sop2_ctl_specs_unoffline_and_flag_the_attacker():
    """The upgrade-transition controls (2026-09-26) turn the attacker into a
    connected honest miner: `offline: false` (rendered as no flag by the
    orchestrator) and, for the upgraded cell only, the SoP flags; the sop2
    countermeasure stays as in pop_sop2_h10. The _rep draw has its own seed."""
    for name, seed in (("sop2_h10_ctl", 12345), ("sop2_h10_ctl_rep", 54321)):
        spec, cfgs = _plan_and_build(name)
        assert sorted(cfgs) == ["connected_sop2", "upgraded_sop2"]
        for cell, cfg in cfgs.items():
            assert cfg["general"]["simulation_seed"] == seed
            assert cfg["general"]["mining"]["chain_snapshot"] == "h10"
            att = cfg["agents"]["attacker-miner"]
            assert att["attributes"]["strategy"] == "honest"
            assert att["daemon_options"]["offline"] is False
            assert cfg["agents"]["honest-001"]["daemon_options"] == {"sim-share-or-perish": True, "sim-sop-w": 16}
            assert cfg["agents"]["relay-001"]["daemon"] == "monerod-sim"
            assert cfg["agents"]["attacker-bridge"]["daemon"] == "monerod-sim"
        assert cfgs["upgraded_sop2"]["agents"]["attacker-miner"]["daemon_options"]["sim-share-or-perish"] is True
        assert cfgs["upgraded_sop2"]["agents"]["attacker-miner"]["daemon_options"]["sim-sop-w"] == 16
        assert "sim-share-or-perish" not in cfgs["connected_sop2"]["agents"]["attacker-miner"]["daemon_options"]


def test_exact_specs_flag_honest_miners_only():
    """MRL #144 exact cells (2026-09-26): flags on the honest miners only, the
    attacker/bridge/relays stock; micro pairs with pop_sop2_h10's stock rows
    (same base and seeds), mid carries its own stock pairs."""
    flags = {"sim-publish-or-perish": True, "sim-pop-uncles-header": True, "sim-pop-det-tie": True}
    for name, seed, base in (("pop_exact_h10", 12345, "selfish_micro_sop.yaml"),
                             ("pop_exact_h10_rep", 54321, "selfish_micro_sop.yaml")):
        spec, cfgs = _plan_and_build(name)
        assert spec["base"].endswith(base)
        assert sorted(cfgs) == ["es_exact", "es_r2_exact", "honest_exact"]
        for cfg in cfgs.values():
            assert cfg["general"]["simulation_seed"] == seed
            assert cfg["agents"]["honest-001"]["daemon_options"] == flags
            assert cfg["agents"]["honest-002"]["daemon_options"] == flags
            assert cfg["agents"]["attacker-miner"]["daemon_options"] == {"offline": True}
            assert "daemon_options" not in cfg["agents"]["relay-001"]
        assert cfgs["es_r2_exact"]["agents"]["attacker-miner"]["attributes"]["release_lead"] == "2"
    for name, seed in (("pop_exact_mid", 12345), ("pop_exact_mid_rep", 54321)):
        spec, cfgs = _plan_and_build(name)
        assert sorted(cfgs) == ["es_exact", "es_none", "es_r2_exact", "es_r2_none", "honest_exact", "honest_none"]
        assert cfgs["es_exact"]["agents"]["honest-006"]["daemon_options"] == flags
        assert "daemon_options" not in cfgs["es_none"]["agents"]["honest-006"]
        assert cfgs["es_none"]["general"]["simulation_seed"] == seed


def test_dettie_mid_control_differs_from_exact_only_by_the_uncle_flag():
    """pop_dettie_mid{,_rep} (2026-09-27) isolate the uncle term: same base,
    seeds and strategies as pop_exact_mid, honest flags minus
    sim-pop-uncles-header."""
    for name, exact_name, seed in (("pop_dettie_mid", "pop_exact_mid", 12345),
                                   ("pop_dettie_mid_rep", "pop_exact_mid_rep", 54321)):
        spec, cfgs = _plan_and_build(name)
        _, exact = _plan_and_build(exact_name)
        assert sorted(cfgs) == ["es_dettie", "es_r2_dettie"]
        for strat in ("es", "es_r2"):
            d, e = cfgs[f"{strat}_dettie"], exact[f"{strat}_exact"]
            assert d["general"]["simulation_seed"] == seed == e["general"]["simulation_seed"]
            assert d["agents"]["attacker-miner"] == e["agents"]["attacker-miner"]
            eo = dict(e["agents"]["honest-001"]["daemon_options"])
            assert eo.pop("sim-pop-uncles-header") is True
            assert d["agents"]["honest-001"]["daemon_options"] == eo


def test_exact_relay_specs_put_the_relay_flag_on_the_bridge_in_every_cell():
    """pop_exact_relay{,_rep} (2026-09-27): the attacker bridge runs
    monerod-sim with sim-relay-alt-blocks in all six cells; the honest flags
    are the only other variable; nothing else relays alternatives."""
    for name, seed in (("pop_exact_relay", 12345), ("pop_exact_relay_rep", 54321)):
        spec, cfgs = _plan_and_build(name)
        assert sorted(cfgs) == sorted(f"{s}_{c}_relay" for s in ("es", "es_r2")
                                      for c in ("stock", "dettie", "exact"))
        for cell, cfg in cfgs.items():
            assert cfg["general"]["simulation_seed"] == seed
            assert cfg["general"]["mining"]["chain_snapshot"] == "h10"
            br = cfg["agents"]["attacker-bridge"]
            assert br["daemon"] == "monerod-sim" and br["daemon_options"] == {"sim-relay-alt-blocks": True}
            relaying = [a for a, v in cfg["agents"].items()
                        if (v.get("daemon_options") or {}).get("sim-relay-alt-blocks")]
            assert relaying == ["attacker-bridge"]
            assert cfg["agents"]["attacker-miner"]["daemon_options"] == {"offline": True}
        assert "daemon_options" not in cfgs["es_stock_relay"]["agents"]["honest-001"]
        assert "sim-pop-uncles-header" not in cfgs["es_dettie_relay"]["agents"]["honest-001"]["daemon_options"]
        assert cfgs["es_exact_relay"]["agents"]["honest-001"]["daemon_options"]["sim-pop-uncles-header"] is True


def test_fbridge_specs_differ_from_their_originals_only_in_the_bridge():
    """Stranding re-run (2026-09-27): each *_fbridge cell equals the same-named
    cell of its original matrix except that the attacker bridge runs the
    countermeasure rule (SoP: the relays' flag; PoP: the honest miners'
    flags). Seeds pair draw-for-draw."""
    pairs = [("pop_sop2_h10_fbridge", "pop_sop2_h10", {"sim-share-or-perish": True}),
             ("pop_exact_h10_fbridge", "pop_exact_h10", None),
             ("pop_exact_mid_fbridge", "pop_exact_mid", None)]
    for new, orig, bridge_opts in pairs:
        for suffix in ("", "_rep"):
            _, fb = _plan_and_build(new + suffix)
            _, og = _plan_and_build(orig + suffix)
            assert sorted(fb) and set(fb) <= set(og)
            for cell, cfg in fb.items():
                o = og[cell]
                want = bridge_opts or o["agents"]["honest-001"]["daemon_options"]
                br = cfg["agents"]["attacker-bridge"]
                assert br["daemon"] == "monerod-sim" and br["daemon_options"] == want
                assert cfg["general"] == o["general"]
                for aid in cfg["agents"]:
                    if aid != "attacker-bridge":
                        assert cfg["agents"][aid] == o["agents"][aid], (new + suffix, cell, aid)


def test_reject_specs_differ_from_their_predecessors_only_in_reject_aware():
    """Stranding-free re-run (2026-09-29): each *_reject cell equals the
    same-named cell of the flagged-bridge matrix (countermeasure cells) or of
    the original matrix (stock cells, micro only; the old ones ran on the
    pre-2026-09-29 h10 preset), except that the attacker is reject_aware.
    Seeds pair draw-for-draw."""
    pairs = [("pop_sop2_h10_reject", ["pop_sop2_h10_fbridge", "pop_sop2_h10"]),
             ("pop_exact_h10_reject", ["pop_exact_h10_fbridge"]),
             ("pop_exact_mid_reject", ["pop_exact_mid_fbridge"])]
    for new, preds in pairs:
        for suffix in ("", "_rep"):
            _, rj = _plan_and_build(new + suffix)
            cells = {}
            for p in preds:
                _, built = _plan_and_build(p + suffix)
                for c, cfg in built.items():
                    cells.setdefault(c, cfg)
            assert rj and all(c.startswith(("es_", "es_r2_")) for c in rj), sorted(rj)
            for cell, cfg in rj.items():
                o = cells[cell]
                att = dict(cfg["agents"]["attacker-miner"])
                att["attributes"] = dict(att["attributes"])
                assert att["attributes"].pop("reject_aware") == "true"
                assert att == o["agents"]["attacker-miner"], (new + suffix, cell)
                assert cfg["general"] == o["general"]
                for aid in cfg["agents"]:
                    if aid != "attacker-miner":
                        assert cfg["agents"][aid] == o["agents"][aid], (new + suffix, cell, aid)
    _, sop = _plan_and_build("pop_sop2_h10_reject")
    assert sorted(sop) == ["es_r2_sop2", "es_r2_stock", "es_sop2", "es_stock"]


def test_stubborn_specs_pin_arms_alphas_and_the_depth_sweep():
    """Stubborn-attacker campaign, corrected-binary run (2026-09-30): 12 cells
    (5 share_sop2, 2 block_sop2, 5 block_stock -- share is excluded against
    stock; block_sop2 is excluded at a030 and at d1/d3). Every cell keeps the
    10 h/s total so it grafts h10. The share arm flags the attacker's offline
    daemon and reads its own embedded share counts; the block arm does
    neither. weigh is `sop` on both arms except the stock countermeasure,
    which forces `weigh: difficulty, window_objects: "0"` (stock has no SoP
    concept of a window). The SoP overlay equals campaign 6's."""
    _, c6 = _plan_and_build("pop_sop2_h10_reject")
    c6_sop, c6_stock = c6["es_sop2"], c6["es_stock"]
    alphas = {"a030": (3, [3.5, 3.5]), "a040": (4, [3, 3]), "a045": (4.5, [2.75, 2.75])}
    for name, seed in (("stubborn_h10", 12345), ("stubborn_h10_rep", 54321)):
        _, cfgs = _plan_and_build(name)
        expected = ({f"share_sop2_{al}_d2" for al in alphas}
                    | {f"share_sop2_a040_{d}" for d in ("d1", "d3")}
                    | {f"block_sop2_{al}_d2" for al in ("a040", "a045")}
                    | {f"block_stock_{al}_d2" for al in alphas}
                    | {f"block_stock_a040_{d}" for d in ("d1", "d3")})
        assert len(expected) == 12
        assert set(cfgs) == expected, sorted(cfgs)
        for cell, cfg in cfgs.items():
            arm, cm, al, d = cell.split("_")
            assert cfg["general"]["simulation_seed"] == seed
            assert cfg["general"]["mining"]["chain_snapshot"] == "h10"
            att = cfg["agents"]["attacker-miner"]
            honest = [cfg["agents"][h]["hashrate"] for h in ("honest-001", "honest-002")]
            assert (att["hashrate"], honest) == alphas[al]
            assert att["hashrate"] + sum(honest) == 10
            assert cfg["agents"]["honest-001"]["hashrate"] == cfg["agents"]["honest-002"]["hashrate"]
            at = att["attributes"]
            assert at["strategy"] == "window_stubborn" and at["reject_aware"] == "true"
            assert at["give_up_depth"] == d[1:]
            if cell.startswith("share_sop2"):
                assert at["embedded_shares"] == "true"
                assert at["weigh"] == "sop" and at["window_objects"] == "48"
                assert att["daemon_options"] == {"offline": True, "sim-share-or-perish": True, "sim-sop-w": 16}
            elif cell.startswith("block_sop2"):
                assert "embedded_shares" not in at
                assert at["weigh"] == "sop" and at["window_objects"] == "48"
                assert att["daemon_options"] == {"offline": True}
            else:
                assert cell.startswith("block_stock")
                assert "embedded_shares" not in at
                assert at["weigh"] == "difficulty" and at["window_objects"] == "0"
                assert att["daemon_options"] == {"offline": True}
            ref = c6_sop if cm == "sop2" else c6_stock
            for aid in ("relay-001", "relay-002", "attacker-bridge"):
                assert cfg["agents"][aid] == ref["agents"][aid], (name, cell, aid)
            assert cfg["agents"]["honest-001"].get("daemon_options") == ref["agents"]["honest-001"].get("daemon_options")
            assert cfg["general"]["stop_time"] == ref["general"]["stop_time"]


def test_stubborn_rejudge_specs_add_one_flag_to_the_share_sop2_cells():
    """stubborn_h10_rejudge{,_rep} (2026-09-30): isolate monerod's native
    one-block-at-a-time re-judging of displaced blocks. Every cell equals
    stubborn_h10(_rep)'s share_sop2 cell at the same alpha and d2, once
    sim-sop-rejudge-displaced is popped from every non-attacker daemon's
    daemon_options -- and that flag is present on exactly those daemons."""
    for name, base_name in (("stubborn_h10_rejudge", "stubborn_h10"),
                            ("stubborn_h10_rejudge_rep", "stubborn_h10_rep")):
        _, cfgs = _plan_and_build(name)
        _, base = _plan_and_build(base_name)
        assert sorted(cfgs) == ["share_sop2_rejudge_a040_d2", "share_sop2_rejudge_a045_d2"]
        for cell, cfg in cfgs.items():
            ref = base[cell.replace("sop2_rejudge", "sop2")]
            must_have = ("honest-001", "honest-002", "relay-001", "relay-002", "attacker-bridge")
            assert cfg["agents"]["attacker-miner"] == ref["agents"]["attacker-miner"]
            for aid in cfg["agents"]:
                if aid == "attacker-miner":
                    continue
                do = dict(cfg["agents"][aid].get("daemon_options") or {})
                popped = do.pop("sim-sop-rejudge-displaced", None)
                if aid in must_have:
                    assert popped is True, (name, cell, aid)
                assert do == (ref["agents"][aid].get("daemon_options") or {}), (name, cell, aid)


def test_stubborn_long_specs_pin_alpha033_and_240h_otherwise_match_a040_d2():
    """stubborn_h10_long{,_rep} (2026-09-30): the MRL #146 alpha = 0.33 claim
    check ("about once per 10 days", "on average a 3-block reorg") at 240 h.
    Each cell equals stubborn_h10(_rep)'s same-arm, same-countermeasure
    a040_d2 cell once hashrate and stop_time are set aside."""
    for name, base_name in (("stubborn_h10_long", "stubborn_h10"),
                            ("stubborn_h10_long_rep", "stubborn_h10_rep")):
        _, cfgs = _plan_and_build(name)
        _, base = _plan_and_build(base_name)
        assert sorted(cfgs) == ["block_stock_a033_d2", "share_sop2_a033_d2"]
        for cell, cfg in cfgs.items():
            assert cfg["general"]["stop_time"] == "240h"
            assert cfg["agents"]["attacker-miner"]["hashrate"] == 3.3
            assert [cfg["agents"][h]["hashrate"] for h in ("honest-001", "honest-002")] == [3.35, 3.35]
            ref_cell = {"share_sop2_a033_d2": "share_sop2_a040_d2",
                        "block_stock_a033_d2": "block_stock_a040_d2"}[cell]
            ref = base[ref_cell]
            a = dict(cfg["agents"]["attacker-miner"]); a.pop("hashrate")
            r = dict(ref["agents"]["attacker-miner"]); r.pop("hashrate")
            assert a == r
            for aid in cfg["agents"]:
                if aid not in ("attacker-miner",):
                    c, b = dict(cfg["agents"][aid]), dict(ref["agents"][aid])
                    c.pop("hashrate", None)
                    b.pop("hashrate", None)
                    assert c == b, (name, cell, aid)


def test_pop_sop2_fixed_specs_match_reject_specs_cell_for_cell():
    """pop_sop2_h10_fixed{,_rep} (2026-09-30): campaign 6's SoP cells re-run on
    the corrected binary; configs identical to pop_sop2_h10_reject{,_rep},
    only the binary differs. Seeds already agree (pop_sop2_h10_reject has no
    explicit seed, so it takes the base config's 12345, same as this spec's
    explicit seed; the _rep pair both pin 54321)."""
    for name, ref_name in (("pop_sop2_h10_fixed", "pop_sop2_h10_reject"),
                           ("pop_sop2_h10_fixed_rep", "pop_sop2_h10_reject_rep")):
        _, cfgs = _plan_and_build(name)
        _, ref = _plan_and_build(ref_name)
        assert sorted(cfgs) == ["es_r2_sop2", "es_sop2"]
        for cell, cfg in cfgs.items():
            assert cfg == ref[cell], (name, cell)


def test_sop2_honest_specs_pin_cells_and_match_ctl_sop2_cells():
    """sop2_h10_honest{,_rep} (2026-09-30): honest controls on the corrected
    binary. upgraded_sop2 and connected_sop2 equal sop2_h10_ctl{,_rep}'s same
    cells; connected_stock carries no SoP flag anywhere."""
    for name, ctl_name in (("sop2_h10_honest", "sop2_h10_ctl"),
                           ("sop2_h10_honest_rep", "sop2_h10_ctl_rep")):
        _, cfgs = _plan_and_build(name)
        _, ctl = _plan_and_build(ctl_name)
        assert sorted(cfgs) == ["connected_sop2", "connected_stock", "upgraded_sop2"]
        assert cfgs["upgraded_sop2"] == ctl["upgraded_sop2"]
        assert cfgs["connected_sop2"] == ctl["connected_sop2"]
        cs = cfgs["connected_stock"]
        for aid, agent in cs["agents"].items():
            do = agent.get("daemon_options") or {}
            assert not any("sop" in str(k).lower() for k in do), (name, aid, do)


def test_stubborn_smoke_matches_stubborn_h10_cells_except_stop_time():
    """stubborn_h10_smoke (2026-09-30): its two cells (share_sop2_a045_d2,
    block_stock_a045_d2) equal stubborn_h10's same cells except stop_time."""
    _, cfgs = _plan_and_build("stubborn_h10_smoke")
    _, base = _plan_and_build("stubborn_h10")
    assert sorted(cfgs) == ["block_stock_a045_d2", "share_sop2_a045_d2"]
    for cell, cfg in cfgs.items():
        assert cfg["general"]["stop_time"] == "2h"
        ref = base[cell]
        c, b = dict(cfg["general"]), dict(ref["general"])
        c.pop("stop_time"); b.pop("stop_time")
        assert c == b
        assert cfg["agents"] == ref["agents"], cell


def test_every_matrix_cell_builds_its_attackers_strategy():
    """Every selfish-miner agent in every matrix cell gets a strategy that
    SelfishStrategy accepts, through the agent's own attribute parsing. The
    agent builds its strategy on its first tick. A rejected value
    (window_objects "0" in the stubborn smoke's stock cell, 2026-09-30) raised
    on every tick of the run, and the attacker never published."""
    from agents.selfish_miner import SelfishMinerAgent
    from agents.selfish_strategy import SelfishStrategy
    specs = sorted((REPO / "studies" / "sop" / "configs" / "matrix").glob("*.yaml"))
    built, bad = 0, []
    for path in specs:
        _, cfgs = _plan_and_build(path.stem)
        for cell, cfg in cfgs.items():
            for aid, agent in cfg["agents"].items():
                if not str(agent.get("script", "")).endswith("selfish_miner"):
                    continue
                at = agent.get("attributes") or {}
                try:
                    SelfishStrategy(at.get("strategy", "honest"), 0,
                                    **SelfishMinerAgent.strategy_kwargs(at))
                    built += 1
                except ValueError as e:
                    bad.append(f"{path.stem}/{cell}/{aid}: {e}")
    assert not bad, bad
    assert built > 0


def test_stale_id_stress_spec_flags_every_sop_node_at_w64_with_one_dominant_miner():
    """stale_id_stress (2026-10-03): the before/after check of the miner fix
    e2955754. One honest cell, 2 h. A dominant 8-of-10 h/s miner and w = 64 on
    every SoP node make the stale-id bug frequent, and the 10 h/s total still
    grafts h10."""
    _, cfgs = _plan_and_build("stale_id_stress")
    assert sorted(cfgs) == ["w64"]
    cfg = cfgs["w64"]
    assert cfg["general"]["stop_time"] == "2h" and cfg["general"]["simulation_seed"] == 12345
    assert cfg["general"]["mining"]["chain_snapshot"] == "h10"
    agents = cfg["agents"]
    att = agents["attacker-miner"]
    assert att["attributes"]["strategy"] == "honest" and att["daemon_options"]["offline"] is False
    assert att["hashrate"] == 8 and agents["honest-001"]["hashrate"] == 1 and agents["honest-002"]["hashrate"] == 1
    flagged = {aid for aid, a in agents.items() if (a.get("daemon_options") or {}).get("sim-share-or-perish")}
    assert {"attacker-miner", "honest-001", "honest-002", "attacker-bridge"} <= flagged
    assert any(aid.startswith("relay-") for aid in flagged)
    assert all(agents[aid]["daemon_options"]["sim-sop-w"] == 64 for aid in flagged), \
        {aid: agents[aid]["daemon_options"].get("sim-sop-w") for aid in flagged}


def test_third_draw_specs_equal_their_base_except_seed():
    """stubborn_h10_rep2 and stubborn_h10_long_rep2 (2026-10-04; the owner
    chose n = 3 for the headline cells). Every cell equals the base spec's
    same cell except the simulation seed, 24680. The other draws use 12345
    and 54321."""
    import copy
    for name, base_name in (("stubborn_h10_rep2", "stubborn_h10"), ("stubborn_h10_long_rep2", "stubborn_h10_long")):
        _, cfgs = _plan_and_build(name)
        _, base = _plan_and_build(base_name)
        assert sorted(cfgs) == sorted(base)
        for cell, cfg in cfgs.items():
            assert cfg["general"]["simulation_seed"] == 24680
            c, b = copy.deepcopy(cfg), copy.deepcopy(base[cell])
            c["general"].pop("simulation_seed")
            b["general"].pop("simulation_seed")
            assert c == b, (name, cell)


def test_long_depth_specs_vary_only_give_up_depth():
    """stubborn_h10_long_depth{,_rep} (2026-10-04, owner decision): the 240 h
    alpha 0.33 share_sop2 cell at give_up_depth 3 and 5. Model B says SoP's
    10+ block reorg rate rises steeply with depth. Each cell equals
    stubborn_h10_long(_rep)'s share_sop2_a033_d2 cell at the same seed,
    except that one attribute."""
    import copy
    for name, base_name in (("stubborn_h10_long_depth", "stubborn_h10_long"),
                            ("stubborn_h10_long_depth_rep", "stubborn_h10_long_rep")):
        _, cfgs = _plan_and_build(name)
        _, base = _plan_and_build(base_name)
        assert sorted(cfgs) == ["share_sop2_a033_d3", "share_sop2_a033_d5"]
        for cell, cfg in cfgs.items():
            assert cfg["agents"]["attacker-miner"]["attributes"]["give_up_depth"] == cell[-1]
            c, r = copy.deepcopy(cfg), copy.deepcopy(base["share_sop2_a033_d2"])
            c["agents"]["attacker-miner"]["attributes"].pop("give_up_depth")
            r["agents"]["attacker-miner"]["attributes"].pop("give_up_depth")
            assert c == r, (name, cell)


def test_banlog_specs_add_net_cn_debug_to_the_long_depth_d5_cell():
    """stubborn_h10_banlog{,_rep,_rep2} (2026-10-06, owner decision): the 240 h
    d5 cell again, to catch stubborn_h10_long_depth d5's P2P ban cascade in
    the act. Stock monero scores a peer down when its height drops ("Claims
    N, claimed M before") and drops it with ban score 5 on the second hit;
    both log to net.cn, which the monitor level hides. Every daemon adds
    net.cn:DEBUG after the monitor categories (the last matching category
    wins). Otherwise each cell equals the long_depth d5 cell, at seeds
    12345, 54321 and 24680."""
    import copy
    import re
    monitor = re.search(r'MONITOR_LOG_CATEGORIES: &str = "([^"]+)"',
                        (REPO / "src" / "utils" / "options.rs").read_text()).group(1)
    _, ref = _plan_and_build("stubborn_h10_long_depth")

    def strip(cfg):
        cfg = copy.deepcopy(cfg)
        cfg["general"].pop("simulation_seed")
        for agent in cfg["agents"].values():
            opts = agent.get("daemon_options")
            if opts is not None:
                opts.pop("log-level", None)
                if not opts:
                    agent.pop("daemon_options")
        return cfg

    for name, seed in (("stubborn_h10_banlog", 12345), ("stubborn_h10_banlog_rep", 54321),
                       ("stubborn_h10_banlog_rep2", 24680)):
        _, cfgs = _plan_and_build(name)
        assert sorted(cfgs) == ["share_sop2_a033_d5_netcn_debug"]
        cfg = cfgs["share_sop2_a033_d5_netcn_debug"]
        assert cfg["general"]["simulation_seed"] == seed
        daemons = [aid for aid, a in cfg["agents"].items() if "daemon" in a]
        assert len(daemons) == 12
        for aid in daemons:
            assert cfg["agents"][aid]["daemon_options"]["log-level"] == monitor + ",net.cn:DEBUG", aid
        assert strip(cfg) == strip(ref["share_sop2_a033_d5"]), name


def test_banfix_specs_equal_the_banlog_specs():
    """stubborn_h10_banfix{,_rep,_rep2} (2026-10-07, plan agreed 2026-10-06):
    the banlog cells again on monerod-sim with the SoP height-drop guard
    (hit_score in studies/sop/patches/monero-sim-pop.patch). Only the binary changes:
    same seeds, same net.cn:DEBUG, so the logs still show every height-drop
    hit and would show any scored drop or ban. Each spec builds exactly its
    banlog spec's cells."""
    for name, base_name in (("stubborn_h10_banfix", "stubborn_h10_banlog"),
                            ("stubborn_h10_banfix_rep", "stubborn_h10_banlog_rep"),
                            ("stubborn_h10_banfix_rep2", "stubborn_h10_banlog_rep2")):
        _, cfgs = _plan_and_build(name)
        _, base = _plan_and_build(base_name)
        assert cfgs == base, name


def test_run_sim_cmd_passes_ksm_and_bootfast():
    from scripts.selfish_matrix import run_sim_cmd
    base = ["nice", "-n10", "./run_sim.sh", "--config", "c.yaml", "--name", "r", "--no-monitor"]
    assert run_sim_cmd("c.yaml", "r") == base
    assert run_sim_cmd("c.yaml", "r", ksm=True) == base + ["--ksm"]
    assert run_sim_cmd("c.yaml", "r", ksm=True, bootfast=True) == base + ["--ksm", "--bootfast"]


def _load_spec(name):
    from scripts.selfish_matrix import load_spec
    return load_spec(REPO / "studies" / "sop" / "configs" / "matrix" / name)


def _cells(spec):
    return {cell: build_config(spec, overlays) for cell, _, overlays in plan_cells(spec)}


def _sop(cfg, aid):
    return bool(cfg["agents"][aid].get("daemon_options", {}).get("sim-share-or-perish"))


def _strip_chain(cfg):
    """The slow base's seven eclipsed chain relays and honest-002's pin /
    eclipse / exclusive peer, undone: what the micro base has."""
    ag = cfg["agents"]
    for k in range(1, 8):
        del ag[f"relay-chain-{k}"]
    for k in ("topology_node", "attributes", "peers"):
        ag["honest-002"].pop(k, None)
    ag["honest-002"].get("daemon_options", {}).pop("hide-my-port", None)
    if ag["honest-002"].get("daemon_options") == {}:
        del ag["honest-002"]["daemon_options"]
    return cfg


def test_slow_base_differs_from_the_micro_base_only_in_the_graph():
    """The slow-link base is the micro base on the derived graph plus a chain
    of 1.5 s relay hops (relay-chain-1..7 on nodes 1206..1212, each peering
    only with the previous) and honest-002 eclipsed behind it; every link's
    round trip stays under monerod's 5 s P2P timeouts."""
    base = yaml.safe_load((REPO / "studies/sop/configs/selfish_micro_sop.yaml").read_text())
    slow = yaml.safe_load((REPO / "studies/sop/configs/selfish_micro_sop_slow.yaml").read_text())
    assert slow["network"]["path"] == "studies/sop/data/gml/1200_nodes_caida_slow_links.gml"
    ag = slow["agents"]
    for k in range(1, 8):
        r = ag[f"relay-chain-{k}"]
        assert r["topology_node"] == 1205 + k and r["attributes"] == {"eclipsed": "true"}
        assert r["daemon_options"] == {"hide-my-port": True}
        assert r.get("peers") == ({"exclusive": [f"relay-chain-{k - 1}"]} if k > 1
                                  else {"priority": ["monero-seed-001", "monero-seed-002"]})
    assert ag["honest-002"]["attributes"] == {"eclipsed": "true"}
    assert ag["honest-002"]["daemon_options"] == {"hide-my-port": True}
    assert ag["honest-002"]["topology_node"] == 1207 and ag["honest-002"]["peers"] == {"exclusive": ["relay-chain-1"]}
    slow = _strip_chain(slow)
    slow["network"]["path"] = base["network"]["path"]
    assert slow == base


def test_slow_spec_pins_only_the_second_honest_miner():
    """sop_v4_slow_72h: honest-002 sits 2 / 4 / 8 hops down the chain (3 s /
    6 s / 12 s one way) peering only with the relay before it; being eclipsed
    its hashrate and SoP flag are set by name; everything else matches the
    control spec cell for cell."""
    cells = _cells(_load_spec("sop_v4_slow_72h.yaml"))
    ctl = _cells(_load_spec("sop_v4_control_72h.yaml"))
    assert len(cells) == 6
    for cell, cfg in cells.items():
        lat = cell.split("_")[-2]
        node, relay = {"l3": (1207, 1), "l6": (1209, 3), "l12": (1213, 7)}[lat]
        h2 = cfg["agents"]["honest-002"]
        assert h2["topology_node"] == node and h2["peers"] == {"exclusive": [f"relay-chain-{relay}"]}
        assert h2["hashrate"] == 2.65 and cfg["agents"]["honest-001"]["hashrate"] == 2.65
        sop = "_sop_" in cell
        assert _sop(cfg, "honest-002") is sop and _sop(cfg, "honest-001") is sop
        assert _sop(cfg, "relay-chain-1") is sop and _sop(cfg, "relay-chain-7") is sop
        assert cfg["agents"]["relay-chain-1"]["daemon"] == ("monerod-sim" if sop else "monerod")
        ref = ctl[cell.replace(f"_{lat}", "")]
        assert _strip_chain(cfg)["agents"] == ref["agents"]


def test_adopt_spec_flags_k_of_four_miners_and_half_the_fabric():
    """sop_v4_adopt_72h: adoption kN flags the first N honest miners; in a
    mixed network relay-001 and seeds 1-3 run SoP and relay-002 / seeds 4-6
    stay stock (relay-002 vanilla monerod, so it drops shares); k4 is the
    full countermeasure and k0 the stock network with a vanilla bridge."""
    cells = _cells(_load_spec("sop_v4_adopt_72h.yaml"))
    assert sorted(cells) == sorted([
        "share_k1_a045_s1", "share_k2_a045_s1", "share_k3_a045_s1",
        "share_k4_a045_s1", "d2_k0_a045_s1", "d2_k2_a045_s1", "honest_k2_a045_s1"])
    miners = ["honest-001", "honest-002", "honest-003", "honest-004"]
    for cell, cfg in cells.items():
        k = int(cell.split("_")[1][1])
        assert [_sop(cfg, m) for m in miners] == [i < k for i in range(4)], cell
        assert all(cfg["agents"][m]["hashrate"] == 1.375 for m in miners)
        assert cfg["agents"]["attacker-miner"]["hashrate"] == 4.5
        sop_fabric = {a for a in cfg["agents"] if a.startswith(("relay", "monero-seed")) and _sop(cfg, a)}
        if k == 0:
            assert sop_fabric == set()
            assert cfg["agents"]["attacker-bridge"]["daemon"] == "monerod"
            assert cfg["agents"]["relay-001"]["daemon"] == "monerod"
        elif k == 4:
            assert sop_fabric == {"relay-001", "relay-002", "monero-seed-001", "monero-seed-002",
                                  "monero-seed-003", "monero-seed-004", "monero-seed-005", "monero-seed-006"}
        else:
            assert sop_fabric == {"relay-001", "monero-seed-001", "monero-seed-002", "monero-seed-003"}
            assert cfg["agents"]["relay-001"]["daemon"] == "monerod-sim"
            assert cfg["agents"]["relay-002"]["daemon"] == "monerod"
        if k:
            assert cfg["agents"]["attacker-bridge"]["daemon"] == "monerod-sim" and _sop(cfg, "attacker-bridge")
        att = cfg["agents"]["attacker-miner"]["attributes"]
        if cell.startswith("honest"):
            assert att["strategy"] == "honest" and cfg["agents"]["attacker-miner"]["daemon_options"]["offline"] is False
        elif cell.startswith("d2"):
            assert att["strategy"] == "window_stubborn" and att["weigh"] == "difficulty" and att["give_up_depth"] == "2"
        else:
            assert att["strategy"] == "param_stubborn" and att["give_up_objects"] == "6"


def test_gamma_base_is_the_slow_base_plus_a_second_bridge_and_the_pins():
    """selfish_micro_sop_gamma.yaml: the slow-link base (chain left out) where
    honest-002 peers only with relay-slow-1 (1.5 s away, 1.5 s from node 0),
    relay-slow-2 and -3 extend that into a 6 s detour when a cell chains them,
    the attacker sits on node 1203 beside honest-002 and bridge 1, 0.5 s from
    node 0 where honest-001 and bridge 2 are. Nothing else differs."""
    slow = _strip_chain(yaml.safe_load((REPO / "studies/sop/configs/selfish_micro_sop_slow.yaml").read_text()))
    g = yaml.safe_load((REPO / "studies/sop/configs/selfish_micro_sop_gamma.yaml").read_text())
    ag = g["agents"]
    att = ag["attacker-miner"]
    assert att["attributes"]["bridges"] == "attacker-bridge,attacker-bridge-2"
    assert att["attributes"]["read_bridge"] == "best" and "bridge_agent" not in att["attributes"]
    assert att["attributes"]["feed_parents"] == "true"
    assert att["topology_node"] == 1203
    h2 = ag["honest-002"]
    assert h2["topology_node"] == 1203 and h2["attributes"] == {"eclipsed": "true"}
    assert h2["peers"] == {"exclusive": ["relay-slow-1"]}
    assert ag["attacker-bridge"]["topology_node"] == 1203
    assert ag["attacker-bridge"]["peers"] == {"exclusive": ["honest-002"]}
    assert ag["attacker-bridge"]["daemon_options"] == {"hide-my-port": True}
    assert ag["attacker-bridge-2"] == {"daemon": "monerod", "script": "agents.selfish_bridge",
                                       "start_time": "0s", "topology_node": 0,
                                       "peers": {"priority": ["honest-001"]}}
    hide = {"hide-my-port": True}
    assert ag["relay-slow-1"] == {"daemon": "monerod", "start_time": "0s", "topology_node": 1214,
                                  "attributes": {"eclipsed": "true"}, "daemon_options": hide,
                                  "peers": {"priority": ["monero-seed-001", "monero-seed-002"]}}
    assert ag["relay-slow-2"] == {"daemon": "monerod", "start_time": "0s", "topology_node": 1215,
                                  "attributes": {"eclipsed": "true"}, "daemon_options": hide,
                                  "peers": {"exclusive": ["relay-slow-3"]}}
    assert ag["relay-slow-3"] == {"daemon": "monerod", "start_time": "0s", "topology_node": 1216,
                                  "attributes": {"eclipsed": "true"}, "daemon_options": hide,
                                  "peers": {"priority": ["monero-seed-001", "monero-seed-002"]}}
    assert h2["daemon_options"] == hide
    assert ag["honest-001"]["topology_node"] == 0
    # Undo those and the (chain-less) slow base is what remains.
    for k in ("bridges", "read_bridge", "feed_parents"): att["attributes"].pop(k)
    att.pop("topology_node")
    att["attributes"]["bridge_agent"] = "attacker-bridge"
    for k in ("topology_node", "attributes", "peers", "daemon_options"): h2.pop(k)
    for k in ("peers", "topology_node", "daemon_options"): ag["attacker-bridge"].pop(k)
    for k in ("attacker-bridge-2", "relay-slow-1", "relay-slow-2", "relay-slow-3"): del ag[k]
    ag["honest-001"].pop("topology_node")
    assert g == slow


def test_gamma_spec_moves_the_slow_relay_and_flags_the_eclipsed_miner():
    """sop_v4_gamma_72h: stock d2 attacker at 0.30 / 0.35 / 0.45, SM1 (es) at
    0.30 / 0.35 / 0.45, SoP param attacker at 0.35 / 0.40 / 0.45, each with the honest path 3 s (f3: relay-slow-1
    peers normally) or 6 s (f6: relay-slow-1 -> 2 -> 3 chained). honest-002 is
    eclipsed (outside the `honest` target), so the spec sets its hashrate and
    SoP flag by name."""
    cells = _cells(_load_spec("sop_v4_gamma_72h.yaml"))
    assert sorted(cells) == sorted(
        [f"d2_stock_{a}_{l}_s1" for a in ("a030", "a035", "a045") for l in ("f3", "f6")]
        + [f"es_stock_{a}_{l}_s1" for a in ("a030", "a035", "a045") for l in ("f3", "f6")]
        + [f"share_sop_{a}_{l}_s1" for a in ("a035", "a040", "a045") for l in ("f3", "f6")])
    for cell, cfg in cells.items():
        ag = cfg["agents"]
        r1 = ag["relay-slow-1"]
        if "_f6_" in cell:
            assert r1["peers"] == {"exclusive": ["relay-slow-2"], "priority": []}
        else:
            assert r1["peers"] == {"priority": ["monero-seed-001", "monero-seed-002"]}
        assert ag["relay-slow-2"]["peers"] == {"exclusive": ["relay-slow-3"]}
        assert ag["relay-slow-3"]["peers"] == {"priority": ["monero-seed-001", "monero-seed-002"]}
        assert ag["honest-002"]["topology_node"] == ag["attacker-bridge"]["topology_node"] == 1203
        assert ag["attacker-miner"]["topology_node"] == 1203
        assert ag["honest-001"]["topology_node"] == 0 and ag["attacker-bridge-2"]["topology_node"] == 0
        alpha = int(cell.split("_")[2][1:]) / 100
        assert ag["attacker-miner"]["hashrate"] == pytest.approx(10 * alpha)
        assert ag["honest-001"]["hashrate"] == ag["honest-002"]["hashrate"] == pytest.approx(5 - 5 * alpha)
        sop = cell.startswith("share")
        for a in ("honest-001", "honest-002", "attacker-bridge", "attacker-bridge-2", "relay-001",
                  "relay-slow-1", "relay-slow-2", "relay-slow-3", "monero-seed-001"):
            assert _sop(cfg, a) is sop, (cell, a)
        for a in ("attacker-bridge", "relay-slow-1"):
            assert ag[a]["daemon"] == ("monerod-sim" if sop else "monerod")
        att = ag["attacker-miner"]["attributes"]
        assert att["bridges"] == "attacker-bridge,attacker-bridge-2" and att["read_bridge"] == "best"
        assert att["feed_parents"] == "true"
        assert att["strategy"] == {"share": "param_stubborn", "d2": "window_stubborn", "es": "eyal_sirer"}[cell.split("_")[0]]


def test_spec_general_overrides_merge_into_the_base_general_block(tmp_path):
    """A spec's `general:` mapping is deep-merged into the base config's
    general block (tail-emission reruns: every cell identical to its original
    except general.emission); existing keys the spec does not name survive."""
    spec = _spec(tmp_path, {"arm": {"x": {"attacker": {"attributes": {"strategy": "honest"}}}}},
                 general={"emission": {"mode": "tail", "from_height": "auto"},
                          "mining": {"extra": 1}})
    cfg = build_config(spec, {"arm": spec["axes"]["arm"]["x"]})
    assert cfg["general"]["emission"] == {"mode": "tail", "from_height": "auto"}
    assert cfg["general"]["mining"] == {"mode": "native", "extra": 1}
    assert cfg["general"]["stop_time"] == "6h" and cfg["general"]["simulation_seed"] == 12345


def test_tail_reruns_match_their_originals_except_the_emission_mode():
    """The tail-emission reruns of the pivotal cells (10-28): each cell of a
    *_tail_72h spec builds the same config as the same-named cell of its
    original spec, plus general.emission = tail from the snapshot."""
    pairs = {
        "sop_v4_param_tail_72h.yaml": "sop_v4_param_72h.yaml",
        "sop_v4_stock_d2_tail_72h.yaml": "sop_v4_stock_d2_72h.yaml",
        "sop_v4_param_1h_tail_72h.yaml": "sop_v4_param_1h_72h.yaml",
        "sop_v4_param_h4_tail_72h.yaml": "sop_v4_param_h4_72h.yaml",
        "sop_v4_control_tail_72h.yaml": "sop_v4_control_72h.yaml",
    }
    expected = {
        "sop_v4_param_tail_72h.yaml": {"share_sop2_param_a046_s1", "share_sop2_param_a047_s1"},
        "sop_v4_stock_d2_tail_72h.yaml": {"share_stockd2_a036_s1", "share_stockd2_a038_s1"},
        "sop_v4_param_1h_tail_72h.yaml": {"share_sop2_param_a047_s1"},
        "sop_v4_param_h4_tail_72h.yaml": {"share_sop2_param_a047_s1"},
        "sop_v4_control_tail_72h.yaml": {"honest_sop_a047_s1", "honest_stock_a047_s1"},
    }
    for tail, orig in pairs.items():
        t, o = _cells(_load_spec(tail)), _cells(_load_spec(orig))
        assert set(t) == expected[tail], tail
        for cell, cfg in t.items():
            ref = o[cell]
            assert cfg["general"]["emission"] == {"mode": "tail", "from_height": "auto"}, (tail, cell)
            stripped = {**cfg, "general": {k: v for k, v in cfg["general"].items() if k != "emission"}}
            assert stripped == ref, (tail, cell)


def test_dsweep_specs_differ_from_their_d5_cells_only_in_the_delay():
    """The d sweep (owner 2026-10-30): each sop_v4_dsweep_* cell is the d = 5
    cell of its source spec plus sim-sop-delay-s on exactly the daemons that
    run SoP (sim-share-or-perish), and nothing else changes."""
    pairs = {
        "sop_v4_dsweep_slow_72h.yaml": ("sop_v4_slow_72h.yaml", 4),
        "sop_v4_dsweep_gamma_72h.yaml": ("sop_v4_gamma_72h.yaml", 2),
        "sop_v4_dsweep_param_72h.yaml": ("sop_v4_param_72h.yaml", 4),
    }
    for sweep, (orig, n) in pairs.items():
        cells = _cells(_load_spec(sweep))
        base = _cells(_load_spec(orig))
        assert len(cells) == n, (sweep, sorted(cells))
        for name, cfg in cells.items():
            d = 10 if "_d10_" in name else 20
            assert f"_d{d}_" in name
            twin = base[name.replace(f"_d{d}_", "_")]
            stripped = copy.deepcopy(cfg)
            sop_hosts = 0
            for a, ag in stripped["agents"].items():
                opts = ag.get("daemon_options") or {}
                if opts.get("sim-share-or-perish"):
                    sop_hosts += 1
                    assert opts.pop("sim-sop-delay-s") == d, (name, a)
                else:
                    assert "sim-sop-delay-s" not in opts, (name, a)
            assert sop_hosts >= 4, (name, sop_hosts)
            assert stripped["agents"] == twin["agents"], name
            assert stripped["general"] == twin["general"], name


def test_seed2_and_lowalpha_specs_differ_from_their_twins_only_where_intended():
    """Second seeds (owner 2026-10-30): each cell equals its s1 twin except the
    attacker's sample attribute. Low-alpha adoption: each a030 cell equals its
    a045 twin except the miners' hashrates (attacker 3.0, honest pools 1.75)."""
    for spec, orig, n in (("sop_v4_seed2_gamma_72h.yaml", "sop_v4_gamma_72h.yaml", 2),
                          ("sop_v4_seed2_slow_72h.yaml", "sop_v4_slow_72h.yaml", 2),
                          ("sop_v4_seed2_adopt_72h.yaml", "sop_v4_adopt_72h.yaml", 2)):
        cells, base = _cells(_load_spec(spec)), _cells(_load_spec(orig))
        assert len(cells) == n and all(c.endswith("_s2") for c in cells), sorted(cells)
        for name, cfg in cells.items():
            twin = copy.deepcopy(base[name[:-3] + "_s1"])
            assert cfg["agents"]["attacker-miner"]["attributes"]["sample"] == "2"
            twin["agents"]["attacker-miner"]["attributes"]["sample"] = "2"
            assert cfg["agents"] == twin["agents"] and cfg["general"] == twin["general"], name
    cells = _cells(_load_spec("sop_v4_adopt_lowalpha_72h.yaml"))
    base = _cells(_load_spec("sop_v4_adopt_72h.yaml"))
    assert sorted(cells) == ["d2_k0_a030_s1", "share_k1_a030_s1", "share_k2_a030_s1"]
    miners = ["honest-001", "honest-002", "honest-003", "honest-004"]
    for name, cfg in cells.items():
        assert cfg["agents"]["attacker-miner"]["hashrate"] == 3.0
        assert [cfg["agents"][m]["hashrate"] for m in miners] == [1.75] * 4
        twin = copy.deepcopy(base[name.replace("a030", "a045")])
        twin["agents"]["attacker-miner"]["hashrate"] = 3.0
        for m in miners:
            twin["agents"][m]["hashrate"] = 1.75
        assert cfg["agents"] == twin["agents"], name


def test_adopt_nodrop_differs_from_k2_only_in_the_scoring():
    """sop_v4_adopt_nodrop_72h (2026-10-30): the 50 % adoption cell at 0.45 with
    --sim-no-drop-score on exactly the stock-rule daemons (honest-003 / 004,
    relay-002, seeds 4-6), relay-002 moved to monerod-sim to accept it, and
    nothing else changed."""
    cells = _cells(_load_spec("sop_v4_adopt_nodrop_72h.yaml"))
    assert sorted(cells) == ["share_k2_nodrop_a045_s1"]
    cfg = copy.deepcopy(cells["share_k2_nodrop_a045_s1"])
    twin = _cells(_load_spec("sop_v4_adopt_72h.yaml"))["share_k2_a045_s1"]
    flagged = {a for a, ag in cfg["agents"].items()
               if (ag.get("daemon_options") or {}).pop("sim-no-drop-score", False)}
    assert flagged == {"honest-003", "honest-004", "relay-002",
                       "monero-seed-004", "monero-seed-005", "monero-seed-006"}
    assert not any(_sop(cfg, a) for a in flagged)
    assert cfg["agents"]["relay-002"]["daemon"] == "monerod-sim"
    assert twin["agents"]["relay-002"]["daemon"] == "monerod"
    cfg["agents"]["relay-002"]["daemon"] = "monerod"
    for a in flagged:   # an emptied daemon_options mapping equals an absent one
        if cfg["agents"][a].get("daemon_options") == {} and "daemon_options" not in twin["agents"][a]:
            del cfg["agents"][a]["daemon_options"]
    assert cfg["agents"] == twin["agents"] and cfg["general"] == twin["general"]


def test_sop146_attack_spec_changes_only_the_rule():
    """sop146_attack_72h (2026-12-03): the October PARAM_STUBBORN attacker of
    sop_v4_param_72h, knobs unchanged, on the October rule (sop) and on #146 v9
    scoring (sop146). Every SoP daemon in a sop146 cell carries both #146 flags,
    none in a sop cell does, and the two arms run the same daemons."""
    _, cfgs = _plan_and_build("sop146_attack_72h")
    _, ref = _plan_and_build("sop_v4_param_72h")
    assert sorted(cfgs) == sorted(f"share_{cm}_{a}_{s}" for cm in ("sop", "sop146")
                                  for a in ("a045", "a047") for s in ("s1", "s2", "s3"))
    for a in ("a045", "a047"):
        for s in ("s1", "s2", "s3"):
            r = ref[f"share_sop2_param_{a}_{s}"]["agents"]
            for cm in ("sop", "sop146"):
                agents = cfgs[f"share_{cm}_{a}_{s}"]["agents"]
                assert agents["attacker-miner"]["attributes"] == r["attacker-miner"]["attributes"]
                assert {k: v.get("hashrate") for k, v in agents.items()} == \
                       {k: v.get("hashrate") for k, v in r.items()}
    for cell, cfg in cfgs.items():
        v9 = cell.startswith("share_sop146_")
        sop_daemons = set()
        for aid, agent in cfg["agents"].items():
            opts = agent.get("daemon_options") or {}
            if not opts.get("sim-share-or-perish"):
                continue
            sop_daemons.add(aid)
            assert opts.get("sim-sop-w") == 16, (cell, aid)
            assert bool(opts.get("sim-sop-v9-ties")) == v9, (cell, aid)
            assert bool(opts.get("sim-sop-share-fork-choice")) == v9, (cell, aid)
        twin = cell.replace("share_sop146_", "share_sop_") if v9 else cell
        assert {"attacker-miner", "honest-001", "honest-002", "attacker-bridge"} <= sop_daemons
        assert sop_daemons == {aid for aid, a in cfgs[twin]["agents"].items()
                               if (a.get("daemon_options") or {}).get("sim-share-or-perish")}


def test_sop146_attack_more_is_sop146_attack_with_samples_4_to_6():
    """sop146_attack_more_72h (2026-12-04): samples s4-s6 of sop146_attack_72h.
    Every cell must build the same config as its s1 twin in the original spec,
    except the attacker's sample attribute."""
    import copy
    _, more = _plan_and_build("sop146_attack_more_72h")
    _, orig = _plan_and_build("sop146_attack_72h")
    assert sorted(more) == sorted(f"share_{cm}_{a}_s{k}" for cm in ("sop", "sop146")
                                  for a in ("a045", "a047") for k in (4, 5, 6))
    for cell, cfg in more.items():
        k = cell.rsplit("_s", 1)[1]
        assert cfg["agents"]["attacker-miner"]["attributes"]["sample"] == k, cell
        twin = copy.deepcopy(orig[cell.rsplit("_s", 1)[0] + "_s1"])
        twin["agents"]["attacker-miner"]["attributes"]["sample"] = k
        assert cfg["agents"] == twin["agents"], cell



def test_spec_with_unquoted_off_writes_a_config_the_generator_reads_as_off(
        tmp_path, monkeypatch):
    """Review I-3: load_spec read the spec as YAML 1.1, so a bare `off` (in
    `general:` or as an axis label) became `false` and the generator rejected
    the cell config. The spec is read like every other monerosim config."""
    from scripts import monerosim_yaml
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(BASE))
    spec_path = tmp_path / "spec.yaml"
    spec_path.write_text(
        f"name: t\nbase: {tmp_path / 'base.yaml'}\n"
        "general:\n  fallback_seeds: off\n  mining: {chain_snapshot: off}\n"
        "axes:\n  sw:\n    'on': {}\n    off: {}\n")
    monkeypatch.setenv("MONEROSIM_MATRIX_WORKROOT", str(tmp_path / "mw"))
    monkeypatch.setattr("sys.argv", ["selfish_matrix.py", str(spec_path), "--dry-run"])
    import scripts.selfish_matrix as sm
    assert sm.main() == 0
    written = tmp_path / "mw" / "t" / "configs" / "off.yaml"
    cfg = monerosim_yaml.load(written.read_text())
    assert cfg["general"]["fallback_seeds"] == "off"
    assert cfg["general"]["mining"]["chain_snapshot"] == "off"
