"""depth_table.py [dir]: per replayed policy (race/<name>.jsonl, seeds pooled): share, reveals per block
interval, mean and max reorg depth, the share of reorgs at each depth, and reorgs of 11+ per block interval."""
import glob
import json
import os
import sys

os.chdir(sys.argv[1] if len(sys.argv) > 1 else ".")
for f in sorted(glob.glob("race/*.jsonl")):
    rows = [json.loads(line) for line in open(f)]
    hist = {}
    for r in rows:
        for d, n in r["depth_hist"].items():
            hist[int(d)] = hist.get(int(d), 0) + n
    tot = sum(hist.values())
    iv = sum(r["block_intervals"] for r in rows)
    deep = sum(n for d, n in hist.items() if d >= 11)
    share = sum(r["share"] for r in rows) / len(rows)
    mean = sum(d * n for d, n in hist.items()) / tot
    frac = " ".join(f"{d}:{100 * hist[d] / tot:.1f}" for d in sorted(hist))
    print(f"{os.path.basename(f)[:-6]:22s} a={rows[0]['alpha']:.3f} share={share:.4f} reveals/int={tot / iv:.4f} "
          f"mean={mean:.2f} max={max(hist)} 11+={deep} rate11={deep / iv:.2e} | {frac}")
