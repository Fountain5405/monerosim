#!/usr/bin/env python3
"""Play a pow-countermeasure-mdp `sop_revenue` policy in the race model (2026-11-21).

pcmdp.sop_revenue solves the attacker's revenue under MRL #146 with the
window relaxed in the attacker's favour, and plays its optimum in pcmdp's
exact game (sop_rules). This plays the same saved policy in this repository's
race model, the environment of the attacker search (sop_rl.race_env: honest
shares by the slot rule, level restarts, honest shares perish on a publish,
`--rule`, default 20261120_146 = #146 v9), as a second, separately written
implementation of the game with the true window. Its share is what that
attacker earns: a lower bound on the optimal attacker's.

Needs pcmdp on PYTHONPATH. One JSON line per seed on stdout.

  PYTHONPATH=<pcmdp>:. python studies/sop/scripts/sop_revenue_race.py pol.npz --days 2000 --seeds 1 2
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from studies.sop.scripts.sop_race_model import GIVE_UP, HOLD, PUBLISH, REVEAL  # noqa: E402
from studies.sop.scripts.sop_rl import legal_fallback, race_env, rollout  # noqa: E402

# pcmdp's action values (sop_tight: hold 0, reveal 1, give_up 2, publish 3) to the race model's
TO_RACE = {0: HOLD, 1: REVEAL, 2: GIVE_UP, 3: PUBLISH}


def load(path: str):
    from pcmdp.sop_revenue import RevenueSoP
    z = np.load(path)
    a = json.loads(str(z["args"]))
    m = RevenueSoP(a["alpha"], a_max=a["a_max"], h_max=a["h_max"], x_min=a["x_min"], x_max=a["x_max"],
                   p_max=a["p_max"], ties=a["ties"], window=a["window"],
                   honest_pass=a.get("honest_pass", 2))
    policy = z["policy"].astype(int)
    if len(policy) != m.n:
        raise ValueError(f"{path}: {len(policy)} actions for {m.n} states")
    return m, policy, a


def play(m, policy, days: float, seed: int, rule: str) -> dict:
    env = race_env(m.alpha, days, seed, perish=True, rule=rule)

    def act(o, legal):
        return legal_fallback(TO_RACE[int(policy[m.from_exact(tuple(o), int(env.tie_bit))])], legal)

    t0 = time.time()
    res = rollout(env, act, env.n_objects)
    st = env.stats
    intervals = env.n_objects / env.cfg.w
    hist = {}
    for d in st.reorg_depths:
        hist[d] = hist.get(d, 0) + 1
    deep = sum(n for d, n in hist.items() if d >= 11)
    return {"alpha": m.alpha, "seed": seed, "days": days, "rule": rule, "share": res["share"],
            "reveals": res["reveals"], "mean_reorg": res["mean_reorg"], "max_reorg": res["max_reorg"],
            "att_final": st.att_final_blocks, "hon_final": st.hon_final_blocks,
            "att_orphaned": st.att_orphaned_blocks,
            # 2026-11-23: the reorg depths (honest blocks orphaned per reveal), for the gist's reorg
            # length and frequency; rate = reorgs of 11+ per block interval (w objects)
            "depth_hist": {str(d): hist[d] for d in sorted(hist)}, "block_intervals": intervals,
            "reorgs_11plus": deep, "rate_11plus": deep / intervals, "s": round(time.time() - t0, 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("policy", help="a sop_revenue --save-policy .npz")
    ap.add_argument("--days", type=float, default=2000.0)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1])
    ap.add_argument("--rule", default="20261120_146")
    args = ap.parse_args(argv)
    m, policy, margs = load(args.policy)
    for seed in args.seeds:
        out = play(m, policy, args.days, seed, args.rule)
        out["policy"] = args.policy
        out["model"] = {k: margs.get(k, 2 if k == "honest_pass" else None)
                        for k in ("a_max", "h_max", "x_min", "x_max", "p_max", "ties", "window", "honest_pass")}
        print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
