# SoP study: status

Status as of 2026-11-28; paths are relative to the repository root. The study is
active and works on main. Since 2026-11-13 it follows Rucknium's research
directions (one MDP framework for all countermeasures, revenue and disruption
objectives, reorg-depth output): plan and results in
`studies/sop/docs/20261113_countermeasure_mdp_plan.md`. The MDP code lives in
<https://github.com/Fountain5405/pow-countermeasure-mdp> since 2026-11-16.

The question: does Share-or-Perish (MRL #146) raise the hashrate a selfish
miner needs to profit, and what does it cost honest miners?

How this file is ordered:
1. **SoP under MRL #146's current rules**, from the models (MDPs and the race
   model). These are the findings of record.
2. **Every countermeasure in one MDP framework**: SoP against the others.
3. **Shadow simulations of our modified monerod** (October 2026). They play an
   earlier reading of SoP, not #146's current text; their numbers are for that
   reading. Write-up: `studies/sop/docs/20261026_sop_attacker_search.md`,
   items 1-11.
4. **Superseded model results**, kept for the record.

## 1. SoP under MRL #146's current rules (models)

"#146's current rules" here means the issue text as of v9 (2026-11-20), as
our models read it, with K=3 and w=16:
- a chain's score counts its own pending tip shares at a reveal;
- honest shares found on the fork point fit the attacker's rival first block
  too (the slot rule, as tevador's appendix simulator plays it);
- a tie in score goes to the chain with more blocks since the fork, then to a
  hash of the tips (section 5.1, v9).

The tools are pow-countermeasure-mdp's exact MDPs (`sop_tight` for
disruption, `sop_revenue` for revenue) and monerosim's race model
(`studies/sop/scripts/sop_race_model.py`, preset `20261120_146`). Both have
one honest miner and no propagation delay. Our modified monerod does not
implement these rules (section 3), so none of this is measured in Shadow.

- **Revenue: an attacker profits from between 0.41 and 0.415 of hashrate
  (2026-11-22).** Without SoP the optimal attacker needs 0.329 in the same
  model, so SoP raises the bar by about 0.08.
  - What the MDP's best policies earn minus alpha (share of the main chain):

    | alpha | 0.40 | 0.41 | 0.415 | 0.42 | 0.43 | 0.44 | 0.45 |
    |---|---|---|---|---|---|---|---|
    | gain | 0.0000 | +0.0003 | +0.0010 | +0.002 | +0.007 | +0.023 | +0.065 |

    At 0.40 the figure comes from nine race seeds; +0.0003 at 0.41 is 1.6
    standard errors. At 0.45 the attacker takes 0.517 of the main chain.
  - Each policy is replayed in pcmdp's exact SoP game and in the race model.
    These are two separately written implementations, and they agree to
    0.002. The replay is what the policy earns: the MDP cannot track #146's
    window exactly, so the policies come from approximations of it, and a
    policy is judged only by its replay.
  - The best policies come from a model that counts the honest side past the
    window at its fifth block (`--honest-pass 5`, caps 8 blocks). Its own
    value is within 0.001 of what its policy earns. Below 0.40 its optimum is
    honest mining. Caps 9 instead of 8 add at most 0.0008 (0.40-0.43).
  - **It is a lower bound on the attacker.** Better policies (larger caps, a
    better model of the window) can only lower the threshold. The MDP gives
    no useful upper bound on revenue yet: the relaxed window's optimum is
    above alpha down to 0.30.
  - **The tie rule is not the cause (2026-11-23).** The same model under ties
    to the honest chain, the rule of the 2026-11-18 report and search,
    profits by 0.0000 / +0.0003 / +0.0016 / +0.0058 at 0.40 / 0.41 / 0.42 /
    0.43. Under v8's hash ties it profits by +0.0002 / +0.0006 / +0.0021 /
    +0.0076, and under v9 by +0.0001 / +0.0005 / +0.0019 / +0.0071.
  - **It replaces the race-model search's 0.455-0.456** (section 4), which
    was set by a weak strategy family. At alpha 0.45 that family's best
    earns 0.430.
  - Code: pcmdp e803066 / 4676f8d, monerosim c41a1d9f / 4c6ac638
    (`studies/sop/scripts/sop_revenue_race.py`). Data and tables:
    `studies/sop/data/countermeasures/sop_rev_20261121/`.
- **Disruption: reorgs of 11+ blocks, attacker maximising them (#146 v9,
  2026-11-22).** Per block interval, with plain Nakamoto (gamma 0) beside it:

  | alpha | 0.25 | 0.30 | 0.33 | 0.35 | 0.40 | 0.45 |
  |---|---|---|---|---|---|---|
  | SoP | 3.7e-8 | 8.9e-7 | 5.7e-6 | 2.0e-5 | 5.5e-4 | 9.4e-3 |
  | one per | ~100 y | 4.3 y | 8 months | 68 days | 2.5 days | 3.5 h |
  | Nakamoto, gamma 0 | 8.5e-4 | 3.1e-3 | 5.6e-3 | 7.8e-3 | 1.5e-2 | 2.6e-2 |

  - SoP cuts these reorgs 23,000x at alpha 0.25, 970x at 0.33, 28x at 0.40
    and 2.7x at 0.45 (Nakamoto values from the plan doc's SoP table). That is the largest cut of any countermeasure here.
  - **The tie rule barely matters for this attacker.** v9's rates are within
    0-2 % of giving every tie to the honest chain (2026-11-18 runs): 0.00 %
    up to alpha 0.25, +0.08 % at 0.33, +1.3 % at 0.40, +2.0 % at 0.45. v8's
    hash ties (2026-11-18 to 11-20) had raised them by 4-22 % at 0.15-0.45,
    and 3x at 0.10.
  - Checks:
    - The optimal policies replayed in the exact SoP game, with and without
      the window, agree within about 1 sigma at 0.38-0.48.
    - tevador's own fixed attacker, played per object in his simulator's
      logic and evaluated in our model, agrees within 2 sigma under v9 and
      v8 (0.1-0.9 % with ties to the honest chain).
    - The caps do not bind. x +-48 and +-56 agree to 1e-4; the clamp on the
      block lead at 4, 8 and 12 agrees to 0.08 %. x +-64 exceeds SuperLU's
      32-bit index at 3.6 M states.
  - Without the honest shares on the fork point (race-model "Model B") the
    attacker is weaker: 2.4e-7 at 0.33 and 1.4e-4 at 0.40, with ties to the
    honest chain. (Corrected 2026-11-18: this said our 12-daemon sims'
    attacker uses no honest shares; the October threshold cells' attacker
    did, `use_honest_shares: 'true'`.)
  - Data: `studies/sop/data/countermeasures/sop_v9_20261121/` (v9),
    `sop_dt_20261119/` (v8), `sop_hs_20261118/` (ties to the honest chain).
    Details: "SoP: the attacker uses the honest shares on the fork point"
    and the v8/v9 section in
    `studies/sop/docs/20261113_countermeasure_mdp_plan.md`.
- **How deep the revenue attacker's reorgs are (2026-11-23, race model, v9).**
  - They are mostly 2-7 blocks deep, mean 4.4-4.8, at every alpha.
  - With caps 12 at alpha 0.45, 2.1 % are 11-12 blocks deep. That is 1.15e-3
    reorgs of 11+ per block interval (one per about 29 hours), 12 % of the
    disruption-optimal attacker's rate. It is a lower bound because the caps
    cut the tail.
  - The policies with caps 8-9 stop near 9 blocks.
  - Data: `studies/sop/data/countermeasures/sop_rev_20261121/depth/`.

## 2. Every countermeasure in one MDP framework

- **Nakamoto disruption baseline** (countermeasure MDPs, step 1).
  - Under plain Nakamoto, an attacker maximising reorgs of 11+ blocks gets
    one per 886 main-chain blocks at alpha 0.25, per 228 at 0.30, per 84 at
    0.35 and per 22 at 0.45 (gamma 0; gamma 0.5 adds at most 12 %).
  - Low gamma does not protect against it.
  - A revenue-maximiser at gamma 0 causes 1.7e-3 such reorgs per block at
    alpha 0.35.
- **Every countermeasure, revenue and disruption (2026-11-18 grid, 804
  exact solves).** Plan doc, Steps 3 and 4.
  - Revenue matches Zhang & Preneel's published values at all 71 points to
    8e-5.
  - RS and PRS raise the revenue threshold (first profitable grid alpha at
    gamma 0: 0.33 to 0.38 and 0.40). But they leave deep reorgs where
    Nakamoto has them, and make them cheaper: the attacker keeps 0.25 / 0.19
    of the block rewards while causing them at alpha 0.33, against 0.10.
    (Corrected 2026-11-18: this said "of the chain"; under RS and PRS
    orphaned work is paid, so their revenue is a share of rewards, not of
    main-chain blocks.)
  - Subchains is profitable at every alpha, and Fruitchains from alpha 0.10.
  - The tie-breaking rules (UTB, UDTB, SHTB) raise deep reorgs over Nakamoto
    at gamma 0: by 49-52 % at alpha 0.25, 26-29 % at 0.33 and 8-14 % at 0.45.
    At alpha 0.25-0.45 they are within 10 % of Nakamoto at gamma 1.
    (Corrected 2026-11-18: this said 17-52 %, which holds only for alpha
    0.25-0.38.)
  - Subchains and PoP cut deep reorgs 2.4-7x at alpha 0.25-0.33.
  - SoP: section 1.
- **The revenue-optimal attacker's deep reorgs (second stage, 2026-11-18).**
  - At gamma 0 the value is unique: 8.0e-4 per block interval at alpha 0.33
    (Nakamoto), one per 42 hours, 14 % of the disruption optimum. For SoP
    under #146 the share is 12 % at 0.45 (section 1).
  - At gamma 0.5 and 1, policies with the same optimal revenue span from
    none or almost none to most of the disruption optimum. There the number
    is a free choice of the attacker and has to be quoted as a range.
- **Published baselines (2026-11-17, two separate re-checks run by AI
  agents (Claude) on our side, one blind; not external reviews).** Three
  published numbers differ from what the authors' own models give when
  solved exactly.
  - Aumayr et al.'s Bitcoin baseline is a capped upper bound: their code
    stores 0.8589 at alpha 0.45, gamma 0.5, where the exact value is 0.7596.
    PRS still beats Bitcoin there, by 0.07 rather than 0.17.
  - Zhang & Preneel's PoP threshold is 0.2640 in their own model, not the
    0.2500 in their paper.
  - Their SHTB value 0.0652 is labelled an upper bound and holds, but
    loosely: the exact threshold is 0.0580, and 0.0652 is where their
    script's tolerance first detects a profit.
  - pto's PTOSolver is unusable for rates below about 1e-6 per block, a
    regime its authors did not target (part of the cause is the 2025
    mdptoolbox-roi release). So every disruption result here uses exact
    policy iteration (howard).
  - (Corrected 2026-11-18: this said "two independent reviews" and "three
    errors".) Details are under "Independent reviews" in
    `studies/sop/docs/20261113_countermeasure_mdp_plan.md`.

## 3. Shadow simulations of our modified monerod (October 2026)

These cells ran real monerod processes in Shadow, with our SoP patch
(`studies/sop/patches/monero-sim-pop.patch`), two honest miners, K=3 and
w=16. The patched daemon runs the fork choice only when a block arrives (the
timing tevador confirmed at the 2026-10-21 MRL meeting). So the pending
shares a revealing chain publishes with its block never count for that
decision. #146's scoring text and tevador's simulator count them, as our
models in section 1 do. Section 1's later rule changes (the slot rule as
modelled there, v8/v9 ties) are not in the daemon either.

The numbers below are for the daemon's reading. The deployment findings (the
relay cascade, the bans in mixed networks) come from how monerod relays and
scores peers, not from the scoring rule. Whether they carry over to #146's
text has not been measured.

- **Threshold (daemon's reading).** SoP raises the profitability threshold
  from 0.369 to 0.4635 of hashrate, against the strongest attacker the
  search found.
  - The race model, played under the daemon's rule, agrees within 0.01
    (0.4693).
  - Four honest pools instead of two lower it by another 0.013.
  - Under SoP the classic Eyal-Sirer miner never earns more than its
    hashrate.
  - Under #146's current rules the threshold is 0.41-0.415 (section 1).
- **Network advantage.** When the honest path is slower than d, SoP loses
  0.03-0.21 of protection. It still beats the stock rule by 0.15-0.2 below
  alpha 0.45, and ties it at 0.45.
- **Slow honest miners lose about twice what they lose under stock:**
  10.7-14.7 % against 5.0-5.8 % on a 6 s path.
  - The cause is a lateness cascade along relay chains, because monerod
    relays only blocks on the relayer's main chain.
  - A longer d does not fix it (item 9).
- **Partial adoption** (item 10) is worse than either end for someone at every
  step tested (alpha 0.30 and 0.45).
  - Stock nodes ban their SoP peers for 24 h.
  - With the bans removed (`--sim-no-drop-score`) there is no partition, but
    the attacker takes 0.991 of the single chain.
  - SoP needs a flag day.

## 4. Superseded model results (kept for the record)

- **Threshold under MRL #146's rule (2026-11-18, race model).** [SUPERSEDED
  2026-11-22 by section 1: the revenue MDP finds attackers that profit
  from 0.41-0.415; 0.456 holds only for this search family. Under #146 v9 the
  same search gives 0.4548, `studies/sop/data/sop_search/rule146v9_*.jsonl`.]
  The strongest attacker found profits from 0.456 of hashrate, against 0.469
  under our daemon's rule on the same grid and seeds.
  - Under #146 a reveal counts the attacker's own pending tip shares. The
    0.012 comes from an attacker whose reveal test counts them too (search
    knob O=1). With O=0 the #146 rule gives exactly the daemon rule's
    crossing (0.4684 both).
  - At alpha 0.45 the best attacker's share is 0.426 under #146 and 0.393
    under the daemon's rule.
  - Search: the same family with perish, M=1, Z=1, G 3-12, R 1-2, L 0-1,
    O 0-1, alpha 0.36-0.48, 2000 d x 3 seeds. Then the best four give-ups
    were rerun at 0.0025 steps with six new seeds: 0.4563 (G=6; G 4-8
    within 0.0012) against 0.4687. The share's standard error is about
    0.0003.
  - Code: commit 06f83f48 (preset `20261020_146`). Data:
    `studies/sop/data/sop_search/rule146_*.jsonl`.
  - Not measured in Shadow: our daemon does not implement #146's rule.
    Under the daemon's rule Shadow ran 0.006 below the race model (0.4635
    against 0.4693), and four honest pools another 0.013 below two.
  - It is a search result: a stronger attacker could profit below it (and
    does: see section 1).
- **MDP bounds for the October attacker (Model B).** These bound only the
  October Model B attacker (our daemon's reading: own pending shares
  ignored, no honest shares), not #146.
  - At alpha 0.45 the optimal attack lies between 0.45 (lower) and 0.7265
    (upper, 4/4 caps).
  - At 5/5 caps (195 M states, box90, 65.7 h, 2026-11-24) the upper bound
    is 0.6968.
  - The solver matches pymdptoolbox and the HiGHS LP, and it reproduces the
    epsilon-OPT column of SSZ's Bitcoin table (item 11). The SSZ upper-bound
    column is not reproduced.
- **SoP against a disruption attacker** (countermeasure MDPs, step 2b, tight
  model). [SUPERSEDED 2026-11-18 by the disruption bullet in section 1:
  these rates leave out the attacker's use of the honest shares on the fork
  point.]
  - Its policies agree with the exact SoP game within noise at 0.40 and
    0.45.
  - Reorgs of 11+ blocks per block interval, attacker maximising them:
    - Nakamoto (gamma 0): 8.5e-4 / 3.1e-3 / 5.6e-3 / 7.8e-3 / 1.5e-2 /
      2.6e-2 at alpha 0.25 / 0.30 / 0.33 / 0.35 / 0.40 / 0.45 (one every
      39 h ... 78 min).
    - SoP: 1.1e-11 / 2.1e-9 / 4.95e-8 / 4.0e-7 / 6.3e-5 / 3.8e-3 (one every
      ~340,000 years / 1,800 years / 77 years / 9.5 years / 22 days / 8.7 h).
  - The 3-block case (MRL #146's example) needs the window model.
  - Corrected 2026-11-17: these SoP rates use our patched daemon's
    acceptance rule, which rejects a reveal that needs the attacker's own
    pending tip shares. MRL #146's text (2026-10-20) counts those shares.
    - Under the text's rule the tight model gives 7.6e-7 at alpha 0.33 (one
      every ~5 years, 15x more) and 5.2e-4 at 0.40 (one every ~2.7 days,
      8x more).
    - For that 0.40 policy the exact game gives 3.3e-4 with the window and
      6.7e-4 without it. The model's count variant is off by up to 27 %
      there, not yet explained.
    - tevador's own simulator (fixed stubborn attacker, gamma 0.5) gives
      3.9e-7 per block interval at depth 11, alpha 1/3: below our optimal
      attacker, as it should be.
    - Against Nakamoto, SoP still cuts these reorgs ~7,000-fold at 0.33 and
      ~30-fold at 0.40, less than stated above.
  - From 2026-11-17 SoP is scored by #146's text ("count"; owner: canonical
    monerod, the published literature and #146 are the references).
    Details: "SoP acceptance convention" in
    `studies/sop/docs/20261113_countermeasure_mdp_plan.md`.

## Limits

Models (sections 1, 2 and 4):
- One honest miner and no propagation delay. An independent simulator on #146
  finds that delay multiplies SoP's rate of 10+ reorgs 4.5-fold at 1 s and
  81-fold at 3 s.
- **The SoP revenue threshold under #146's rules is a model number only**:
  0.41-0.415 from the revenue MDP's policies (2026-11-22); the 2026-11-18
  search gave 0.456. Shadow cannot measure it with our daemon: its fork
  choice runs only when a block arrives, so the attacker's own pending shares
  never count at a reveal.
  - The race-model search already gave the attacker the honest shares on
    the fork point (`equal_start`, `early_honest_shares`,
    `positional_shares`), and so did the October Shadow threshold cells'
    attacker (`use_honest_shares: 'true'`). (Corrected 2026-11-18: this
    said the Shadow attacker had none.)
  - Preset `20261020_146` fixes the race model's double counting of the
    published pending shares (as pcmdp 08fb4b4 did in the MDP). Preset
    `20261020` keeps it so that earlier results reproduce.
  - The MDP bounds (`sop_mdp.py`) are the weaker Model B attacker on both
    counts. The lower bound (honest mining) stays valid; the upper bounds
    (0.7265 at 4/4, 0.6968 at 5/5) cover only that attacker.
- The revenue MDP approximates #146's window. Its policies are lower bounds
  on the attacker; there is no upper bound on revenue under #146 yet.
- SuperLU's 32-bit index limits the solves to about 3.6-9 M states,
  depending on the model.

Shadow (section 3):
- The d-sweep cells are one seed each; the attacker-side ones sit inside the
  d = 5 seed spread.
- The adoption cells are 14-node networks.
- How often real Monero nodes sit behind a run of late relays is not measured.

## Superseded docs

Each of the study's dated docs starts with a status line. Superseded:
`studies/sop/docs/20260923_sop_design.md`, `studies/sop/docs/20260925_e4_code_data_review.md` (its SoP
numbers), `studies/sop/docs/20260926_dev_branch_handoff.md`, `studies/sop/docs/20260926_sop_h10_rerun.md`,
`studies/sop/docs/20260926_exact_uncles_and_sop_controls.md` §2,
`studies/sop/docs/20261007_sop_campaign7_results.md`, `studies/sop/docs/20261019_sop_campaign8_results.md`,
`studies/sop/docs/20261022_sop_v4_results.md` and `studies/sop/docs/20261028_mrl_status.md`. SoP
findings 9 and 10 in `studies/sop/docs/20260922_selfish_mining_manuscript.md` are
superseded too. `studies/sop/docs/review/20261008_review_report.md` is the independent
review of campaign 7 (2026-10-08), with its prompt next to it; both are
historical. `studies/sop/docs/20261118_mrl_status.md` has dated corrections
(2026-11-22) to its SoP threshold.

## Open decisions (owner)

- Telling MRL that the 2026-11-18 report's SoP threshold (0.456) is
  superseded by 0.41-0.415.
- An upper bound on the attacker's revenue under #146 (a tighter model of the
  window), and more than one honest miner in the models.
- A daemon patch that scores as #146's text does, so Shadow can test section 1.
- The large-network adoption ladder, on a 256 GB box. (The 5/5 MDP caps were
  run on 2026-11-24: 0.6968.)
- A block-granular MDP for a tight bound.
- A relay-fix experiment: forward competing tip blocks whatever the local
  fork choice.
- The attacker agent's tie reaction (polling to block notifications).
- A transaction-load cell for the first-seen knob.
- Multi-node arrival data from the stressnet monitoring hub.

## Code and daemon

- The fixes that were only on `sop-research` are on main now: the attacker's
  pool-share count on an empty branch (`61969161`), the `window_rule` 20261020
  fix (`eb070be4`), the two daemon flags (`facf47d5`, `df22d181`), the
  race-model counting changes (`b9242908`, `316bb786`) and the matrix-runner
  overlays (`96a9aede`).
- `monerod-sim` is built from `patches/series` (15 patches). SoP's PoP patch
  (`studies/sop/patches/monero-sim-pop.patch`, sha256 `3f321bde...`, the 10-30 build with
  `--sim-sop-seen-at-notify` and `--sim-no-drop-score`) is the fifth.
  `SWITCHOVER.md` says which boxes need a rebuild.
