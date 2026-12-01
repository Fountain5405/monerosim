#!/usr/bin/env python3
"""Per-cell fork detail for finished sop146 cost cells. Run from a monerosim checkout:
  venv/bin/python cellforks.py <spec-name> [...]
Prints honest-001's chain switches (October's measure), all nodes' switches, the SIM-SoP-DEC
records by trigger/regime/result and by tie draw, and sop_oracle mismatches."""
import collections, json, subprocess, sys
from pathlib import Path

sys.path.insert(0, ".")
from scripts.sop_health_check import check_run  # noqa: E402

root = Path.home() / "runs/sop146_cost/matrix_runs"
for spec in sys.argv[1:]:
    print(f"== {spec}")
    for f in sorted((root / spec / "cells").glob("*.json")):
        cell = json.load(open(f))
        rd = Path(cell["run_dir"])
        rep = check_run(rd)
        n = rep["nodes"]
        h1 = n.get("honest-001", {}).get("reorg_success")
        allsw = sum(v["reorg_success"] for v in n.values())
        dec = collections.Counter()
        ties = collections.Counter()
        for log in rd.glob("daemon_logs/*/bitmonero.log"):
            for line in open(log, errors="replace"):
                if "SIM-SoP-DEC" not in line:
                    continue
                r = json.loads(line[line.index("{"):])
                dec[(r.get("trigger"), r.get("regime"), r.get("result"))] += 1
                if r.get("tie_draw"):
                    ties[r["tie_draw"]] += 1
        out = subprocess.run([sys.executable, "studies/sop/scripts/sop_oracle.py", "check", str(rd)],
                             capture_output=True, text=True).stdout
        mism = sum(int(t.split("=")[1]) for line in out.splitlines()
                   for t in line.split() if t.startswith("mismatches="))
        print(f"{cell['cell']:28s} h001_switch={h1} all_switch={allsw} ties={dict(ties)} oracle_mismatch={mism}")
        for k, v in sorted(dec.items(), key=str):
            print(f"    {k}: {v}")
