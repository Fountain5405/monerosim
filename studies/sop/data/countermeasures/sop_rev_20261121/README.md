# SoP under MRL #146 v9, revenue: the #146 revenue MDP (2026-11-21)

Status: complete (2026-11-23 10:30 UTC); written up in `studies/sop/STATUS.md`
("Threshold under MRL #146 v9"). Under #146 v9 the attacker profits from
between 0.41 and 0.415 of hashrate, with policies of the honest-pass-5 model
replayed in the exact game and the race model. Failed and not rerun (SuperLU
limits, 8.9-12.4 M states, and hp7 at 6.2 M): caps 12 at x +-64, hp5 at caps
10, hp7 at 0.42. Policies (`pol/`) stay on box90
(`~/mdp_work/sop_rev_20261121/`, `~/mdp_work/sop_revhp_20261121/`).

## How deep the revenue attacker's reorgs are (2026-11-23, `depth/`)

The policies replayed again in the race model (v9, 2000 d x 3 seeds) with the
depth of every reorg (honest blocks orphaned per reveal; monerosim 86231f59,
`depth/depth_table.py`). The caps-12 policies were replayed with pcmdp
4676f8d, whose default is the model e803066 solved.

| policy | alpha | share | reveals per block | mean depth | depths 11+ | reorgs of 11+ per block interval |
|---|---|---|---|---|---|---|
| hp5, caps 9 | 0.40 | 0.4001 | 0.0003 | 4.74 | 0 | 0 |
| hp5, caps 9 | 0.42 | 0.4221 | 0.0039 | 4.63 | 1 | 2.3e-7 |
| hp5, caps 9 | 0.43 | 0.4379 | 0.014 | 4.57 | 3 | 6.9e-7 |
| hp5, caps 8 | 0.44 | 0.4631 | 0.031 | 4.40 | 8 | 1.9e-6 |
| att12 | 0.44 | 0.4460 | 0.046 | 4.66 | 1.7 % | 8.0e-4 |
| hp5, caps 8 | 0.45 | 0.5098 | 0.051 | 4.37 | 6 | 1.4e-6 |
| att12 | 0.45 | 0.5154 | 0.055 | 4.80 | 2.1 % | 1.15e-3 |
| none12 | 0.45 | 0.5124 | 0.055 | 4.78 | 2.1 % | 1.15e-3 |

- The revenue attacker's reorgs are mostly 2-7 blocks (3-5 most often;
  mean 4.4-4.8) at every alpha. The 10-block spend lock is reached only in
  the tail.
- The tail is cut by the policy's caps: with caps 8-9 almost nothing goes
  past 9 blocks; with caps 12, 2.1 % of the reorgs at 0.45 are 11 or 12
  blocks deep, 1.15e-3 reorgs of 11+ per block interval (one per about 29
  hours), 12 % of the disruption-optimal attacker's 9.44e-3 under v9. With
  caps 12 binding at 12 this is a lower bound for that policy family. Under
  Nakamoto at gamma 0 the revenue-optimal attacker's share was 14 % at 0.33
  (plan doc, Step 4).
- att12 at 0.43 is shown in `depth/` but earns 0.3896, less than honest
  mining: a revenue-maximiser would not run it.

## The tie rule's share of the result (2026-11-23, `ties/`)

The same model (hp5, caps 8) solved under ties to the honest chain (#146 as
of 2026-10-20, the rule of the 2026-11-18 MRL report; race preset
`20261020_146`) and under v8's hash ties (`--ties deterministic`, preset
`20261118_146`), each policy replayed in the race model under its own rule
(3 seeds) and in the exact game. Earned minus alpha, race model:

| alpha | ties to honest | v8 | v9 (`honest_pass/`) |
|---|---|---|---|
| 0.40 | -0.0000 | +0.0002 | +0.0001 |
| 0.41 | +0.0003 | +0.0006 | +0.0005 |
| 0.42 | +0.0016 | +0.0021 | +0.0019 |
| 0.43 | +0.0058 | +0.0076 | +0.0071 |
| 0.45 | +0.0529 | +0.0618 | +0.0598 |

- The tie rule moves the gain by 0.0003-0.009; the profitable range starts
  near 0.41-0.42 under all three. The drop from the search's 0.456 comes
  from the better attacker, not from the tie rule, and holds for the rule
  the MRL report used.
- Order at every alpha: ties to honest < v9 < v8.
- The exact game agrees with the race model to 0.002 (its single seed runs
  0.0002-0.0007 above it at 0.40-0.43). The ties-to-honest race spread is
  0.0007-0.0009 per seed, against 0.0003-0.0004 under v8 and v9.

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

## Results so far (`rev_table.py`, run in this directory or in `honest_pass/`)

What the policies earn in the true game, exact game / race model (3 seeds;
the race spread is 0.0001-0.002), minus alpha:

| alpha | att8 | att12 | none12 | hp3 (caps 8) | hp4 (caps 8) |
|---|---|---|---|---|---|
| 0.30 | 0.2996 / 0.2990 (-0.001) | 0.2996 / 0.2990 (-0.001) | | | |
| 0.33 | 0.3250 / 0.3248 (-0.005) | 0.3250 / 0.3248 (-0.005) | | | |
| 0.35 | 0.3414 / 0.3411 (-0.009) | 0.3414 / 0.3411 (-0.009) | | | |
| 0.38 | 0.3487 / 0.3482 (-0.032) | 0.3488 / 0.3483 (-0.032) | | 0.3775 / 0.3769 (-0.003) | 0.3805 / 0.3798 (-0.000) |
| 0.40 | 0.3316 / 0.3312 (-0.069) | 0.3325 / 0.3321 (-0.068) | 0.2526 / 0.2518 (-0.148) | 0.3877 / 0.3876 (-0.012) | 0.3995 / 0.3991 (-0.001) |
| 0.41 | 0.3461 / 0.3452 (-0.065) | 0.3482 / 0.3473 (-0.063) | | | |
| 0.42 | 0.3457 / 0.3450 (-0.075) | 0.3488 / 0.3484 (-0.072) | 0.3206 / 0.3204 (-0.100) | 0.3991 / 0.3984 (-0.022) | 0.4197 / 0.4192 (-0.001) |
| 0.43 | 0.3825 / 0.3817 (-0.048) | 0.3904 / 0.3896 (-0.040) | 0.3730 / 0.3724 (-0.058) | 0.4117 / 0.4116 (-0.018) | **0.4340 / 0.4339 (+0.004)** |
| 0.435 | | | | 0.4265 / 0.4254 (-0.010) | **0.4434 / 0.4430 (+0.008)** |
| 0.44 | 0.4372 / 0.4354 (-0.005) | **0.4481 / 0.4461 (+0.006)** | 0.4370 / 0.4355 (-0.004) | **0.4517 / 0.4504 (+0.010)** | **0.4611 / 0.4602 (+0.020)** |
| 0.45 | 0.4984 / 0.4973 (+0.047) | **0.5169 / 0.5154 (+0.065)** | 0.5136 / 0.5124 (+0.062) | 0.5047 / 0.5032 (+0.053) | 0.5103 / 0.5097 (+0.060) |

The models' own shares at 0.45: att8 0.6496, att12 0.6590, none12 0.7242
(optimistic), hp3 0.5857, hp4 0.5396 (heuristics, not bounds). The stationary
check (`profile`) matches every model share. For the att and none runs the
policy's window-free exact share matches the model's share to 0.0014 (for
hp3 and hp4 the two are different games by design).

att8 / att12: `--window attacker` (honest side past the window at its second
block), caps 8/8 blocks, x +-32, pending 32 (2.0 M states) / caps 12, x +-48,
pending 48 (7.0 M). none12: `--window none`, caps 12 (1.6 M). hp3 / hp4:
`--honest-pass 3` / `4` (pcmdp 4676f8d): the honest side counts as past the
window only at its third / fourth block, a heuristic (2.9 M / 3.7 M states).

- **The attack profits from alpha 0.43**: the hp4 policy earns 0.434 there
  (+0.004; the race spread over seeds is 0.0007), 0.460-0.461 at 0.44, and
  at 0.45 the att12 policy earns 0.515-0.517. The race-model search's best
  earns 0.430 at 0.45 and puts the threshold at 0.455
  (`../sop_v9_20261121/`): that threshold was set by a weak family.
  Interpolating hp4 between 0.42 (-0.0008) and 0.43 (+0.0039), the
  profitable range starts at about 0.422. Better policies can only lower it.
- **2026-11-22 04:30 UTC: honest-pass 5 policies profit from about 0.40-0.42.**
  They earn (exact / race, 3 seeds) 0.4007 / 0.4001 at 0.40 (+0.0001,
  break-even), 0.4223 / 0.4219 at 0.42 (+0.002), 0.4377 / 0.4371 at 0.43
  (+0.007), 0.4484 / 0.4481 at 0.435 (+0.013), 0.4632 / 0.4631 at 0.44
  (+0.023), 0.5100 / 0.5098 at 0.45 (+0.060); `honest_pass/out/*hp5*`. The
  hp5 model's own share is within 0.001 of what its policy earns, so passing
  the honest side at its fifth block is close to the true window for these
  policies. hp5 at 0.37-0.41, hp6, hp7 and hp5 at caps 10 are running. Caps
  16 against 12 at 0.40 (att): no change (0.3326 against 0.3325).
- 2026-11-23 01:15 UTC: hp5 at caps 9 (6.5 M states) against caps 8: model
  0.40012 / 0.41052 against 0.40010 / 0.41047 at 0.40 / 0.41; earned 0.4007 /
  0.4001 and 0.4109 / 0.4106 (exact / race), the same within noise. The caps
  do not move the threshold. At 0.415 and 0.42 caps 9 add 0.0001-0.0003
  (+0.0011 and +0.0021 earned in the race model), 0.0008 at 0.43 (+0.0079).
- **2026-11-22 19:15 UTC: the threshold is between 0.41 and 0.415.** hp5
  at 0.415 earns 0.4165 / 0.4160 (exact / race, 3 seeds; +0.0010, about 4
  standard errors). The other heuristics do no better: hp6 +0.0003 at 0.41
  and -0.0001 at 0.38; hp4 at caps 10 0.0000 at 0.42; hp4 at 0.425 -0.0010.
  hp7 at 0.42 (6.2 M states) failed in SuperLU (MemoryError) and is not
  rerun: hp6 already does worse than hp5. hp5 at caps 9 is running (its
  model share at 0.41 moves from 0.41047 at caps 8 to 0.41051).
- **2026-11-22 13:15 UTC: the threshold is between 0.41 and 0.42.** Nine
  race seeds (2000 d each; `race/<name>.jsonl` and `race/<name>_s4-9.jsonl`)
  for the hp5 policies: 0.39995 at 0.40 (-0.00005, standard error 0.00016),
  0.41028 at 0.41 (+0.00028, 1.6 standard errors). At 0.42 the gain is
  +0.0019 (about 9 standard errors). hp6 does slightly worse than hp5:
  -0.0001 at 0.39, +0.0001 at 0.40, +0.0015 at 0.42, +0.0059 at 0.43. hp5 at
  caps 10 (8.9 M states) fails in SuperLU (MemoryError) and runs at caps 9
  instead (`jobs6.txt`).
- **2026-11-22 10:15 UTC: the hp5 curve puts the threshold near 0.41.** What
  hp5 (caps 8) earns, exact / race (3 seeds), minus alpha: 0.37 0.3702 /
  0.3700 (0.0000), 0.38 0.3806 / 0.3799 (-0.0001), 0.39 0.3907 / 0.3900
  (-0.0001), 0.40 0.4007 / 0.4001 (+0.0001), 0.41 0.4109 / 0.4105 (+0.0005),
  0.42 0.4223 / 0.4219 (+0.0019), 0.43 0.4377 / 0.4371 (+0.0071). Up to 0.39
  its optimum is honest mining (model 0.3700, 0.3800, 0.3900); the gain turns
  on at 0.40-0.41 and is clear from 0.42. The exact game uses one seed for
  every alpha (its errors move together, about 0.0004 per run); the race
  spread per seed is 0.0002-0.0004. More race seeds at 0.40 and 0.41, hp5 at
  0.415 and at caps 10 are running. hp4 at caps 10, 0.43: +0.0064 (caps 8:
  +0.0039).
- 2026-11-22 07:15 UTC: hp6 at 0.40 is break-even too (0.4006 / 0.4001,
  +0.0001). At 0.37 the hp5 model's optimum is honest mining (0.3700). hp3
  at caps 10 against caps 8: 0.4594 / 0.4582 at 0.44 (+0.018, was +0.010),
  0.5188 / 0.5163 at 0.45 (+0.066), still below hp5 at 0.42-0.43. hp5 at
  0.38-0.41, hp6 at 0.39-0.43, hp7 and hp4/hp5 at caps 10 are running.
- The later the model lets the honest side pass the window, the better its
  policy does in the true game below 0.44: from honest-pass 2 (att) to 3 to 4
  the shortfall at 0.40 (caps 8) goes from -0.069 to -0.012 to -0.001, i.e. to honest
  mining. Honest-pass 5 and 6 are running.
- The model's optimistic share exceeds alpha down to 0.30, so it gives no
  useful lower bound on the threshold: the relaxation (the honest side past
  the window at its second block) is nearly as generous as no window at all.
  A tighter model of the honest window is the open problem.
- Caps 12 instead of 8 change what the policies earn by 0.0021 or less at
  0.30-0.41, by +0.003 to +0.011 at 0.42-0.44 and by +0.018 at 0.45: the
  caps matter near the crossing, so hp4 at caps 10 is running.
- The attacker's reorgs average 4.1-4.8 blocks (race model); the longest per
  run is 6-12 blocks.
