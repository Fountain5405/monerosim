# SoP under MRL #146 v9 (height-first ties), disruption and threshold (2026-11-21)

Status: partial. The validation and the race-model threshold search are
done; the `pcmdp.sop_tight` solves are still running (box90,
`~/mdp_work/sop_v9_20261121/`, about 1-3 days each).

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

## The sop_tight solves (running)

2026-11-21 22:30 UTC: the x +-64 solves fail at the second policy iteration
(SuperLU "gstrf was called with invalid arguments", its 32-bit index, at
3.6 M states), so the table is rerun at x +-48 (`jobs_x48.txt`, 2.05 M
states). Done so far (`out/`), the optimal rate of reorgs of 11+ per block
interval (profile = g in each):

| alpha | x +-32 | x +-48 | exact game, x +-48 policy (window / none) |
|---|---|---|---|
| 0.33 | 5.468e-6 | 5.746e-6 (converged, profile running) | |
| 0.45 | 9.371e-3 | 9.442e-3 | 9.514e-3 / 9.515e-3 (11,893 reorgs, 20 M objects) |

The x cap matters more than under v8 (x +-32 to +-48: +5 % at 0.33, +0.75 %
at 0.45), so x +-56 runs at both (`jobs_x56.txt`); x +-48 may still be a few
per cent low at 0.33. Compare at 0.33: v8 6.358e-6 and ties to honest
5.742e-6 (both x +-128).


`jobs.txt`: 12 alphas at x +-64, pending 64, b_max 8 (3.6 M states; about
2.4 h per policy iteration); clamp checks b_max 4 at 0.40 and 0.45. The
b_max 12 checks at x +-64 (5.2 M states) failed with a SuperLU MemoryError
(the LU's fill, not the box's memory) and were rerun at x +-48
(`jobs_b12x48.txt`, against b_max 8 at x +-48).
