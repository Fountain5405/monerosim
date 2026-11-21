"""rev_table.py [dir]: one line per sop_revenue run: model share, profile, exact game with and without
the window, race-model replays (mean, sd over seeds), gain over alpha, iterations, mean reorg."""
import glob
import json
import os
import statistics
import sys

os.chdir(sys.argv[1] if len(sys.argv) > 1 else ".")
for f in sorted(glob.glob("out/*.json")):
    d = json.load(open(f))
    n = os.path.basename(f)[:-5]
    rp = f"race/{n}.jsonl"
    race = [json.loads(line) for line in open(rp)] if os.path.exists(rp) else []
    rs = [r["share"] for r in race]
    rm = statistics.mean(rs) if rs else float("nan")
    sd = statistics.stdev(rs) if len(rs) > 1 else 0.0
    pr = d.get("profile", {}).get("rate", float("nan"))
    reorg = statistics.mean(r["mean_reorg"] for r in race) if race else float("nan")
    print(f"{n:20s} a={d['alpha']:.2f} n={d['states']:>8} model={d['share']:.5f} prof={pr:.5f} "
          f"exW={d['exact_window']['share']:.5f} exNoW={d['exact_no_window']['share']:.5f} "
          f"race={rm:.5f}+-{sd:.5f} gain={rm - d['alpha']:+.4f} it={d['iterations']} {d['solve_s']:.0f}s "
          f"reorg={reorg:.2f}")
