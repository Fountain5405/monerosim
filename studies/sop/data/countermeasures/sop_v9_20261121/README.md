# SoP under MRL #146 v9 (height-first ties), disruption and threshold (2026-11-21)

Status: complete (2026-11-22 22:30 UTC). The validation, the race-model
threshold search (superseded as a threshold by `../sop_rev_20261121/`) and
the `pcmdp.sop_tight` table at x +-48 with its cap checks. Written up in
`studies/sop/STATUS.md` (2026-11-22).

tevador edited #146 on 2026-11-20 (v9): section 5.1 first drops the tied
chains whose tip is below the highest, then breaks what is left by the hash.
Since the fork both chains share their height, so a tie goes to the chain
with more blocks since the fork, and only equal block counts go to the hash.
Code: pow-countermeasure-mdp 04f324b (`--ties v9`), monerosim 43567378
(race-model preset `20261120_146`). `run_all.sh` ran everything in order;
`queue.log` and `search/queue.log` have the stage times, `STATUS` one line per job.

## tevador's fixed attacker: his logic against the model

`tevador_events_v9.txt`: his simulator's logic for v9 (LONGER_CHAIN_WINS_TIES
and DETERMINISTIC_TIES), played per object
(`validation/sop_honest_shares_20261118/tevador_events.py --v9`, 144 runs,
`te_jobs.txt`). `stub_a<alpha>_[dt_|v9_]q0.json`: the same attacker in the
model (`stubborn_check.py --q-max 0`, with ties to the honest chain, v8's hash
ties, v9's ties). Reorgs of 11+ blocks per block interval (`te_table.py`):

| alpha | his logic, v9 | model, v9 | ratio | model, v8 | his logic, v8 (`../sop_dt_20261119/`) | model, ties to honest |
|---|---|---|---|---|---|---|
| 0.45 | 6.203e-3 +- 7.9e-6 | 6.213e-3 | 0.998 | 6.346e-3 | 6.338e-3 +- 8e-6 | 4.327e-3 |
| 0.40 | 2.108e-4 +- 7.3e-7 | 2.094e-4 | 1.006 | 2.284e-4 | 2.296e-4 +- 7.6e-7 | 1.240e-4 |
| 0.3333 | 6.10e-7 +- 1.0e-8 | 6.14e-7 | 0.994 | 7.61e-7 | 7.63e-7 +- 1.1e-8 | 3.28e-7 |

- The model matches his logic within 2 sigma under v9 and under v8 (the v8
  model check crashed in SuperLU at q_max 48 and is done here at q_max 0).
- q_max 0 is exact under these rules: the ties-to-honest runs match the old
  q_max 48 runs (`../sop_dt_20261119/` era, `stub_a<alpha>.json` on box90) to
  1e-13 at 0.40 and 0.45. At 1/3 they differ by 0.3 % because the old run
  used alpha = 1/3 and these 0.3333.
- For his attacker v9 gives fewer deep reorgs than v8 (-2 % at 0.45, -8 % at
  0.40, -20 % at 1/3), in line with tevador's comment that v9 performs
  slightly better, and still more than ties to the honest chain.

## The race-model threshold search under v9

`../../sop_search/rule146v9_stage1.jsonl` (56 knob combos x 13 alphas
0.36-0.48 x seeds 1-3, 2000 d, `--rule 20261120_146 --perish --fixed "Z=1 O=1"
--grid "G=3,4,5,6,8,10,12 R=1,2 L=0,1 M=0,1"`) and
`../../sop_search/rule146v9_refine.jsonl` (the 4 lowest crossings, 6 alphas
around them, seeds 4-9; `search/out/refine_plan.txt`).

- Stage 1: lowest crossings 0.4563 (G=10 L=1 M=0 R=1/2).
- Refine: 0.4548 (G=6 and G=8, R=1), 0.4549 (R=2). Under the earlier rules
  the same search gave 0.456.
- **This is not the threshold.** The #146 revenue MDP (`../sop_rev_20261121/`)
  finds attackers that earn 0.497-0.513 at alpha 0.45, where this family's
  best earns 0.430 (G=6 L=1 M=0 R=1, 6 seeds; its share rises steeply
  between 0.45 and 0.46, hence the crossing at 0.455).

## The sop_tight solves

2026-11-21 22:30 UTC: the x +-64 solves fail at the second policy iteration
(SuperLU "gstrf was called with invalid arguments", its 32-bit index, at
3.6 M states), so the table is rerun at x +-48 (`jobs_x48.txt`, 2.05 M
states). All twelve alphas done (`out/v9_a<alpha>_x48.json`, 2026-11-22
07:15 UTC). The optimal rate of reorgs of 11+ per block interval (profile = g
in each), against the same model with ties to the honest chain
(`../sop_hs_20261118/`) and with v8's hash ties (`../sop_dt_20261119/`), both
at x +-128, and the policy in the exact game with the window (20 M objects;
reorgs counted):

| alpha | v9, x +-48 | ties to honest | v8 | v9 vs honest | v9 vs v8 | exact game |
|---|---|---|---|---|---|---|
| 0.10 | 8.593e-18 | 8.593e-18 | 2.576e-17 | 0.00 % | -66.6 % | |
| 0.15 | 1.4731e-11 | 1.4731e-11 | 1.7979e-11 | 0.00 % | -18.1 % | |
| 0.20 | 1.0625e-9 | 1.0625e-9 | 1.2429e-9 | 0.00 % | -14.5 % | |
| 0.25 | 3.6853e-8 | 3.6853e-8 | 4.1833e-8 | 0.00 % | -11.9 % | |
| 0.30 | 8.9334e-7 | 8.9321e-7 | 9.9628e-7 | +0.01 % | -10.3 % | |
| 0.33 | 5.7460e-6 | 5.7417e-6 | 6.3583e-6 | +0.08 % | -9.6 % | |
| 0.35 | 2.0254e-5 | 2.0213e-5 | 2.2323e-5 | +0.20 % | -9.3 % | |
| 0.38 | 1.4407e-4 | 1.4308e-4 | 1.5703e-4 | +0.69 % | -8.3 % | 1.35e-4 (169) |
| 0.40 | 5.4692e-4 | 5.4009e-4 | 5.8633e-4 | +1.27 % | -6.7 % | 5.62e-4 (703) |
| 0.42 | 1.9484e-3 | 1.9133e-3 | 2.0479e-3 | +1.83 % | -4.9 % | 2.00e-3 (2,499) |
| 0.45 | 9.4424e-3 | 9.2584e-3 | 9.6524e-3 | +1.99 % | -2.2 % | 9.51e-3 (11,893) |
| 0.48 | 2.6186e-2 | 2.5861e-2 | 2.6392e-2 | +1.26 % | -0.8 % | 2.63e-2 (32,922) |

- Under v9 the optimal deep-reorg attacker gains almost nothing from the tie
  rule: nothing measurable up to 0.25, +0.08 % at 0.33, +2 % at 0.45. v8's
  hash ties gave it +4 % to +22 % (3x at 0.10). The height-first rule takes
  back what the hash rule gave.
- The exact game agrees with g within about 1 sigma of its sampling error
  (1/sqrt(reorgs)) at every alpha checked.
- b_max 12 against 8 at 0.45 (x +-48): 9.44252e-3 against 9.44240e-3, so the
  clamp on the block lead does not bind; at 0.40 5.469251e-4 against
  5.469215e-4. b_max 4 at x +-64: 5.473408e-4 at 0.40, 9.439015e-3 at 0.45
  (x +-64 runs at b_max 4 fit SuperLU; they agree with b_max 8, x +-48 to
  0.08 % and 0.04 %).
- x +-32 against x +-48: 5.468e-6 at 0.33 and 9.371e-3 at 0.45. With ties to
  the honest chain x +-64 and +-128 agree to 11 digits at 0.30, and x +-48
  matches them to 0.003 % or better up to 0.25, so x +-48 looks converged at
  low alpha. x +-56 (2.78 M states) confirms it: 5.746072e-6 at 0.33 and
  9.443428e-3 at 0.45, against 5.746036e-6 and 9.442401e-3 at x +-48.



`jobs.txt`: 12 alphas at x +-64, pending 64, b_max 8 (3.6 M states; about
2.4 h per policy iteration); clamp checks b_max 4 at 0.40 and 0.45. The
b_max 12 checks at x +-64 (5.2 M states) failed with a SuperLU MemoryError
(the LU's fill, not the box's memory) and were rerun at x +-48
(`jobs_b12x48.txt`, against b_max 8 at x +-48).
