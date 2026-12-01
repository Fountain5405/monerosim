#!/usr/bin/env python3
"""Table of finished matrix cells: celltable.py <spec-name> [...]. Reads <worktree>/matrix_runs/<spec>/cells/*.json."""
import json, sys
from pathlib import Path

root = Path.home() / "runs/sop146_cost/matrix_runs"
H = ["cell", "share", "net_orph", "att_orph", "blocks", "forks", "reorg_ok", "split", "decisions", "subj", "ties", "health"]
for spec in sys.argv[1:]:
    print(f"== {spec}")
    print(" ".join(f"{h:>10s}" if i else f"{h:34s}" for i, h in enumerate(H)))
    for f in sorted((root / spec / "cells").glob("*.json")):
        d = json.load(open(f))
        h = d.get("health", {})
        vals = [d["cell"], f"{d.get('share', float('nan')):.4f}", f"{d.get('network_orphan_rate', float('nan')):.4f}",
                f"{d.get('attacker_orphan_rate', float('nan')):.4f}", d.get("canonical_blocks"), h.get("forks_seen"),
                h.get("reorg_success"), h.get("split_depth"), h.get("decisions"), h.get("sop_subjective"),
                d.get("n_ties"), h.get("summary")]
        print(" ".join(f"{str(v):>10s}" if i else f"{str(v):34s}" for i, v in enumerate(vals)))
