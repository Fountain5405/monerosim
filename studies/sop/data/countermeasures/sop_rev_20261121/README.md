# SoP under MRL #146 v9, revenue: the #146 revenue MDP (2026-11-21)

Status: partial. The caps-8 sweep and the window-free runs at 0.40 and 0.45
are done; the caps-12 sweep, the cap checks and window-free runs at
0.42-0.44 are running (box90, `~/mdp_work/sop_rev_20261121/`).

Rucknium's gist asks for the revenue-maximising attacker of every
countermeasure; SoP was the one protocol without a revenue MDP. Code:
pow-countermeasure-mdp e803066 (`pcmdp.sop_revenue`; its module docstring has
the model), monerosim c41a1d9f (`studies/sop/scripts/sop_revenue_race.py`).
Rules: #146 v9 as our models read it (own pending shares count, honest
shares on the fork point, level restarts, a won tie publishes one share
fewer, v9 ties).

## What the numbers are

- `share` (the model's optimum) is OPTIMISTIC. #146's window (no reveal until
  a branch has 32 objects of weight past its first block) cannot be tracked
  exactly in an MDP, so the model relaxes it in the attacker's favour:
  `--window none` drops it; `--window attacker` tracks the attacker's side
  exactly and counts the honest side past the window at its second block.
  The block caps (forced settlement) and the x clamp act the other way.
- `exact_window.share`: the optimal policy played in pcmdp's exact game
  (sop_rules) with the true window, 20 M objects. `race/<name>.jsonl`: the
  same policy in monerosim's race model (preset 20261120_146, the attacker
  search's environment), 2000 d, seeds 1-3. Two separately written games;
  they agree to about 0.001 everywhere. This is what that attacker EARNS: a
  lower bound on the optimal attacker's revenue.
- `exact_no_window.share`: the policy in the exact game without the window,
  a check of the model (it matches `share` to 0.001).

## Results so far (`rev_table.py`)

| alpha | run | model (optimistic) | earns: exact / race (3 seeds) | earns - alpha |
|---|---|---|---|---|
| 0.30 | att8 | 0.3001 | 0.2996 / 0.2990 | -0.001 |
| 0.33 | att8 | 0.3306 | 0.3250 / 0.3248 | -0.005 |
| 0.35 | att8 | 0.3520 | 0.3414 / 0.3411 | -0.009 |
| 0.38 | att8 | 0.3908 | 0.3487 / 0.3482 | -0.032 |
| 0.40 | att8 | 0.4306 | 0.3316 / 0.3312 | -0.069 |
| 0.40 | none12 | 0.5180 | 0.2526 / 0.2518 | -0.148 |
| 0.42 | att8 | 0.4958 | 0.3457 / 0.3450 | -0.075 |
| 0.43 | att8 | 0.5405 | 0.3825 / 0.3817 | -0.048 |
| 0.44 | att8 | 0.5918 | 0.4372 / 0.4354 | -0.005 |
| 0.45 | att8 | 0.6496 | 0.4984 / 0.4973 | **+0.047** |
| 0.45 | none12 | 0.7242 | 0.5136 / 0.5124 | **+0.062** |

att8: `--window attacker`, caps 8/8 blocks, x +-32, pending 32 (2.0 M
states). none12: `--window none`, caps 12/12, x +-48, pending 48 (1.6 M).

- **At alpha 0.45 these attackers profit**: 0.497-0.513 of the main chain.
  The race-model search's best attacker earns 0.430 there and puts the
  threshold at 0.455 (`../sop_v9_20261121/`), so that threshold was set by a
  weak family. With these policies the crossing is between 0.44 and 0.45
  (about 0.441 by linear interpolation of the att8 runs).
- Below about 0.44 the policies of the relaxed models earn less than honest
  mining in the true game: they count on reveals the window forbids. An
  attacker can always mine honestly, so these runs say nothing about whether
  a profitable attack exists there.
- The model's optimistic share exceeds alpha down to 0.30, so it gives no
  useful lower bound on the threshold: the honest-side relaxation is nearly
  as generous as no window at all (the model's share and the policy's
  window-free exact share agree). A tighter model of the honest window is
  the open problem.
- The attacker's reorgs average 4.1-4.8 blocks (race model); the longest per run is 6-12 blocks.
