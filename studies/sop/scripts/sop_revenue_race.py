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

2026-12-07, the announce option (pcmdp 177036f, monerosim 3845fa5). A policy
saved with `announce` is played with the race model's in-window reveal on
(`race_env(in_window=True, match_tie=...)`, the two switches taken from the
policy's own saved arguments), and its state is looked up with the
environment's `u`. Each line then also carries the accepted in-window reveals
by rule, and the count of decisions at which the policy's action was illegal
in the race model and `legal_fallback` replaced it, split by the states inside
the window and the others, with the first such state. A policy saved without
`announce` is played as before: the option stays off and `u` is 0. The policy
array is read as stored (int8) instead of being cast to int64: 59 MB against
471 MB for a policy with the option, and the lookup does not need the cast.
test_sop_revenue_race.py beside this file holds the checks.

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

from studies.sop.scripts.sop_race_model import ACTION_NAMES, GIVE_UP, HOLD, PUBLISH, REVEAL  # noqa: E402
from studies.sop.scripts.sop_rl import legal_fallback, race_env, rollout  # noqa: E402

# pcmdp's action values (sop_tight: hold 0, reveal 1, give_up 2, publish 3) to the race model's
TO_RACE = {0: HOLD, 1: REVEAL, 2: GIVE_UP, 3: PUBLISH}


def load(path: str):
    """The model a saved policy was solved on, the policy as stored, and its saved arguments."""
    from pcmdp.sop_revenue import RevenueSoP
    z = np.load(path)
    a = json.loads(str(z["args"]))
    announce = a.get("announce", False)
    if not isinstance(announce, bool):
        raise ValueError(f"{path}: announce is {announce!r}, not a Boolean")
    m = RevenueSoP(a["alpha"], a_max=a["a_max"], h_max=a["h_max"], x_min=a["x_min"], x_max=a["x_max"],
                   p_max=a["p_max"], ties=a["ties"], window=a["window"],
                   honest_pass=a.get("honest_pass", 2),
                   # 2026-12-07: the switches the policy was solved with
                   announce=announce, match_tie=not a.get("no_match_tie", False))
    policy = z["policy"]
    if len(policy) != m.n:
        raise ValueError(f"{path}: {len(policy)} actions for {m.n} states")
    if int(policy.min()) < 0 or int(policy.max()) > 3:
        raise ValueError(f"{path}: actions outside 0..3")
    return m, policy, a


def play(m, policy, days: float, seed: int, rule: str,
         announce: bool = False, match_tie: bool = True) -> dict:
    env = race_env(m.alpha, days, seed, perish=True, rule=rule, in_window=announce, match_tie=match_tie)
    window = env.window_obs
    replaced = {"in_window": {}, "other": {}}
    first = None

    def act(o, legal):
        nonlocal first
        # u is read only where the solver's state keeps it (h <= 1, k < window); 0 elsewhere
        u = env.u if announce and o[4] <= 1 and o[2] < window else 0
        want = TO_RACE[int(policy[m.from_exact(tuple(o), int(env.tie_bit), u)])]
        if legal[want]:
            return want
        # the race model forbids what the policy asked for: where is this state, and what is it
        if announce and o[0] >= 1 and o[4] == 1 and o[2] < window:
            place = "in_window"
        else:
            place = "other"
        name = ACTION_NAMES[want]
        replaced[place][name] = replaced[place].get(name, 0) + 1
        if first is None:
            first = {"objects": env.objects, "obs": list(o), "u": env.u, "tie": int(env.tie_bit),
                     "action": name, "in_window_rule": env.in_window_rule() if announce else None,
                     "legal": [ACTION_NAMES[i] for i in range(4) if legal[i]]}
        return legal_fallback(want, legal)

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
            "reorgs_11plus": deep, "rate_11plus": deep / intervals,
            # 2026-12-07: the announce option. An accepted in-window reveal counts in `reveals` and in
            # the reorg depths as before, and here once more by the rule that accepted it.
            "announce": bool(announce), "match_tie": bool(match_tie),
            "in_window_reveals": sum(env.in_window.values()), "in_window": dict(env.in_window),
            "decisions": res["decisions"], "replaced": replaced, "first_replaced": first,
            "s": round(time.time() - t0, 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("policy", help="a sop_revenue --save-policy .npz")
    ap.add_argument("--days", type=float, default=2000.0)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1])
    ap.add_argument("--rule", default="20261120_146")
    args = ap.parse_args(argv)
    m, policy, margs = load(args.policy)
    announce, match_tie = bool(margs.get("announce", False)), not margs.get("no_match_tie", False)
    for seed in args.seeds:
        out = play(m, policy, args.days, seed, args.rule, announce, match_tie)
        out["policy"] = args.policy
        out["model"] = {k: margs.get(k, 2 if k == "honest_pass" else None)
                        for k in ("a_max", "h_max", "x_min", "x_max", "p_max", "ties", "window", "honest_pass")}
        print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
