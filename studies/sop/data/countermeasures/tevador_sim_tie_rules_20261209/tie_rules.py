"""Pool the logs of tevador's v9 appendix simulator by tie rule (run_job.sh arms A-D).

Usage: python3 -I tie_rules.py logs/
Checks every log (config lines match the arm, the count of SUCCESS lines equals the
Attacks line), then prints per-arm totals and the differences paired by seed.
The arms share a seed's random stream until their first different decision, so
counts at one seed are correlated across arms: differences are taken per seed.
"""
import glob, math, os, re, sys

ARMS = {"A": ("True", "True", "v9: longer chain, then hash bit"),
        "B": ("False", "False", "coin flip (before 2026-11-18)"),
        "C": ("False", "True", "hash bit only (2026-11-18)"),
        "D": ("True", "False", "longer chain, then coin flip")}

def load(d):
    out = {}
    for f in sorted(glob.glob(os.path.join(d, "*.log"))):
        arm, seed = os.path.basename(f)[:-4].split("_")
        t = open(f).read()
        cfg = dict(re.findall(r"^(LONGER_CHAIN_WINS_TIES|DETERMINISTIC_TIES|STUBBORNNESS|W)=(\w+)", t, re.M))
        assert (cfg["LONGER_CHAIN_WINS_TIES"], cfg["DETERMINISTIC_TIES"]) == ARMS[arm][:2], f
        assert cfg["STUBBORNNESS"] == "10" and cfg["W"] == "16", f
        n = int(re.search(r"^Attacks: (\d+)", t, re.M).group(1))
        sec = int(re.search(r"^Time: (\d+)", t, re.M).group(1))
        assert len(re.findall(r"SUCCESS", t)) == n, f
        depths = [int(x) for x in re.findall(r"SUCCESS .*honest_blocks=(\d+)", t)]
        assert all(x >= 10 for x in depths), f
        out[(arm, int(seed))] = (n, sec, depths)
    return out

def main(d):
    r = load(d)
    seeds = sorted({s for _, s in r})
    assert all((a, s) in r for a in ARMS for s in seeds), "an arm is missing a seed"
    print(f"{len(r)} logs, {len(seeds)} seeds, every arm has every seed; 1,000,000 rounds each, MIN_REORG_DEPTH 10")
    print()
    print("arm  tie rule                           attacks   simulated days   days/attack   attacks/seed (sd)   mean depth")
    tot = {}
    for a, (_, _, name) in ARMS.items():
        ns = [r[(a, s)][0] for s in seeds]
        sec = sum(r[(a, s)][1] for s in seeds)
        dep = [x for s in seeds for x in r[(a, s)][2]]
        m = sum(ns) / len(ns)
        sd = math.sqrt(sum((x - m) ** 2 for x in ns) / (len(ns) - 1))
        tot[a] = (sum(ns), sec)
        print(f"{a}    {name:33s} {sum(ns):7d}   {sec/86400:12.0f}   {sec/86400/sum(ns):11.1f}   {m:6.2f} ({sd:.2f})       {sum(dep)/len(dep):.2f}")
    print()
    print("paired by seed: difference in attacks, summed over seeds (standard error from the per-seed differences)")
    for x, y in (("A", "B"), ("A", "D"), ("C", "B"), ("A", "C"), ("D", "B")):
        d_ = [r[(x, s)][0] - r[(y, s)][0] for s in seeds]
        m = sum(d_) / len(d_)
        sd = math.sqrt(sum((v - m) ** 2 for v in d_) / (len(d_) - 1))
        se = sd * math.sqrt(len(d_))
        same = sum(1 for s in seeds if r[(x, s)][:2] == r[(y, s)][:2])
        z = f"{sum(d_)/se:5.1f}" if se > 0 else "  n/a"
        print(f"{x} - {y}: {sum(d_):+5d}  (se {se:5.1f}, {z} se)   ratio of attacks {tot[x][0]/tot[y][0]:.3f}   seeds with identical runs: {same} of {len(seeds)}")

if __name__ == "__main__":
    main(sys.argv[1])
