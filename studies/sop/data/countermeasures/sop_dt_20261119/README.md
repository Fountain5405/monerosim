# SoP under MRL #146 with deterministic (hash) ties, disruption (2026-11-19/20)

tevador edited #146 on 2026-11-18 (18:37 UTC): section 5.1 broke ties by a
hash of the sorted tip hashes instead of at random. These are the
`pcmdp.sop_tight` runs for that rule, at pow-countermeasure-mdp 0141087, with
`--own-pending count --honest-shares --ties deterministic --q-max 0
--min-depth 11`. They are otherwise the runs of `../sop_hs_20261118/`, which
gave every tie to the honest chain.

**Superseded as a rule:** #146 v9 (2026-11-20) breaks a tie first by height
(the chain with more blocks since the fork wins), then by the hash. These
runs record the 2026-11-18 version and are not yet written up.

- `dt_a<alpha>_x128.json`: caps x +-128, attacker pending 128. `g` is the
  optimal rate of reorgs of 11+ blocks per block interval, `profile.rate` its
  stationary check, and at alpha >= 0.38 `exact_no_window` / `exact_window`
  the policy in the exact SoP game (20 M objects).
- `dt_a<alpha>_x64.json` (alpha 0.30, 0.35, 0.40, 0.45): caps x +-64,
  pending 64. They agree with x +-128 to 1.6e-6 relative or better.
- `STATUS`: one line per run.
- `tevador_events_det_ties.txt`: tevador's fixed stubborn attacker under his
  updated simulator's logic (DETERMINISTIC_TIES), played per object
  (`validation/sop_honest_shares_20261118/tevador_events.py --det-ties`).
  His attacker gains much more from the rule than the optimal one (it now
  races on through a lost tie instead of giving up). The model-side check of
  that attacker (`stubborn_check.py --det-ties`) crashed in SuperLU at 17 M
  states; rerun it with `--q-max 0`.

| alpha | ties to honest (`../sop_hs_20261118/`) | hash ties | change |
|---|---|---|---|
| 0.25 | 3.685e-8 | 4.183e-8 | +14 % |
| 0.33 | 5.742e-6 | 6.358e-6 | +11 % |
| 0.40 | 5.401e-4 | 5.863e-4 | +9 % |
| 0.45 | 9.258e-3 | 9.652e-3 | +4 % |
