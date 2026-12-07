#!/usr/bin/env python3
"""Write the results note of the race-replay readout of 2026-12-07 from the readout's JSON, so that no
number in it is typed by hand.

    python3 -I make_note_20261207.py RACE_READOUT.json OUT.md "<UTC time>" "<US Eastern time>" INPUT_TARBALL_SHA256

The prose states alphas and counts; every gain, standard error and count of a replay comes from the
JSON that race_readout.py wrote, which crosscheck_batch_20261207.py read again from the replay lines.
Writes one file; contacts no network.
"""
import json
import pathlib
import statistics
import sys

ANN, NOMT, OFF = 'announce', 'announce, no match tie', 'option off'
ORDER = {ANN: 0, NOMT: 1, OFF: 2}


def f5(x: float) -> str:
    return f'{x:+.5f}' if x < 0 else f'+{x:.5f}'


def g5(x: float) -> str:
    return f'{x:.5f}'


def gain_se(gain: float, se: float) -> str:
    return f'{f5(gain)} ({g5(se)})'


def table(head: list, rows: list) -> str:
    out = ['| ' + ' | '.join(head) + ' |', '|' + '|'.join(' --- ' for _ in head) + '|']
    out += ['| ' + ' | '.join(row) + ' |' for row in rows]
    return '\n'.join(out)


def main(argv) -> int:
    if len(argv) != 6:
        sys.exit(__doc__)
    source, out, utc, et, input_sha256 = pathlib.Path(argv[1]), pathlib.Path(argv[2]), argv[3], argv[4], argv[5]
    if len(input_sha256) != 64 or any(c not in '0123456789abcdef' for c in input_sha256):
        sys.exit('the sixth argument is not a sha256')
    j = json.loads(source.read_text(encoding='utf-8'))
    S, P, T, ET, E, PL = j['summaries'], j['paired'], j['thresholds'], j['exact_thresholds'], j['beside_exact'], j['plain']
    exact = {r['name']: r for r in E}
    names = sorted(S, key=lambda n: (S[n]['alpha'], ORDER[S[n]['series']], n))
    plain_by_alpha = {round(s['alpha'], 4): (k, s) for k, s in PL.items()}

    # table 1: the gain over alpha, per policy, with the exact game and the published plain policy beside it
    rows = []
    for n in names:
        s, e = S[n], exact[n]
        diff = e['race_gain'] - e['exact_gain']
        z = diff / (e['race_se'] ** 2 + e['exact_se'] ** 2) ** 0.5
        plain = plain_by_alpha.get(round(s['alpha'], 4))
        plain_text = 'no published record at hp5' if plain is None else (
            f"{gain_se(plain[1]['gain'], plain[1]['gain_se'])}, {plain[1]['n']} seeds")
        rows.append([f"{s['alpha']:.3f}", s['series'], f"{s['n']}", gain_se(s['gain'], s['gain_se']),
                     f"{s['gain_over_se']:.1f}", gain_se(e['exact_gain'], e['exact_se']),
                     f'{f5(diff)}, {z:+.2f}', plain_text])
    table1 = table(['alpha', 'series', 'seeds', 'race model: gain (se)', 'gain / se', 'exact game: gain (se)',
                    'race minus exact, in times its standard error', 'published plain policy, option off: gain (se)'],
                   rows)

    # table 2: paired by seed
    rows = []
    for p in P:
        if 'difference' not in p:
            rows.append([f"{p['alpha']:.3f}", p['what'], '0', 'no published plain policy at this alpha', ''])
            continue
        rows.append([f"{p['alpha']:.3f}", p['what'], str(p['n']), gain_se(p['difference'], p['se']),
                     f"{p['over_se']:.1f}"])
    table2 = table(['alpha', 'difference, by seed', 'seeds', 'mean difference (se)', 'times its standard error'], rows)

    # table 3: the thresholds
    def threshold_text(t, series, rule) -> str:
        row = next(r for r in t if r['series'] == series and r['rule'] == rule)
        below = '' if row['below'] is None else f"; the alpha below, {row['below']:.3f}, " + (
            'gives ' + gain_se(row['below_gain'], row['below_se']) if row.get('below_gain') is not None else 'does not qualify')
        return f"{row['alpha']:.3f} on ({row['alphas']} alpha{'s' if row['alphas'] != 1 else ''} in the series{below})"
    rows = [[series, rule, threshold_text(T, series, rule), threshold_text(ET, series, rule)]
            for series in (ANN, NOMT, OFF) for rule in ('sign', 'clear')]
    table3 = table(['series', 'rule', 'race model', 'exact game'], rows)

    # table 4: what the replays did
    rows = [[f"{S[n]['alpha']:.3f}", S[n]['series'], f"{S[n]['reveals']:.0f}", f"{S[n]['in_window']:.0f}",
             f"{S[n]['by_rule']['k_gt_u']:.0f}", f"{S[n]['by_rule']['tie_taller']:.0f}",
             f"{S[n]['by_rule']['tie_match']:.0f}", f"{S[n]['replaced_in_window']:.0f}",
             f"{S[n]['replaced_other']:.0f}", str(S[n]['max_reorg']), f"{S[n]['reorgs_11plus']:.1f}"]
            for n in names]
    table4 = table(['alpha', 'series', 'reveals', 'in-window reveals', 'k > u', 'tie, taller', 'tie, equal height',
                    'replaced in the window', 'replaced elsewhere', 'longest reorg', 'reorgs of 11 blocks or more'],
                   rows)

    def z_of(r) -> float:
        return (r['race_gain'] - r['exact_gain']) / (r['race_se'] ** 2 + r['exact_se'] ** 2) ** 0.5

    tie = [p for p in P if p['what'] == 'announce minus no match tie']
    rest = [p for p in P if p['what'] == 'no match tie minus plain, option off']
    over_plain = [p for p in P if p['what'] == 'announce minus plain, option off' and 'difference' in p]
    control = next(n for n in names if S[n]['series'] == OFF)
    zs = sorted(E, key=lambda r: -abs(z_of(r)))
    biggest, second = zs[0], zs[1]
    by_chance = 1 - (1 - 2 * (1 - statistics.NormalDist().cdf(abs(z_of(biggest))))) ** len(E)
    total = sum(s['n'] for s in S.values())
    replaced_in_window = sum(s['replaced_in_window'] * s['n'] for s in S.values())
    largest_plain = max(over_plain, key=lambda p: p['difference'])
    low = lambda group: [p for p in group if p['alpha'] <= 0.40 + 1e-9]   # noqa: E731
    at_41 = lambda group: next(p for p in group if round(p['alpha'], 3) == 0.41)   # noqa: E731
    plain_41 = plain_by_alpha[0.41][1]
    plain_415 = plain_by_alpha[0.415][1]

    text = f"""AI DISCLAIMER: All of the text in this file was generated by AI.

Status: current (written {utc}, {et}). Race-model replays of the 18 saved announce policies: the readout of the batch that the selfishmining agent ran on 2026-12-07. It completes the exact-game readout of the same policies (`announce-readout-20261207.md`); nothing there is withdrawn.

# The announce option in the race model: 18 policies, nine seeds each

## In short

1. **The race model gives the same two thresholds as the exact game.** With the match tie on, the attacker's gain over alpha is clear (two standard errors, and so at every higher alpha) from alpha {threshold_text(T, ANN, 'clear').split(' on')[0]}; with the tie off, from {threshold_text(T, NOMT, 'clear').split(' on')[0]}.
2. **Up to 0.400 the whole gain is the match tie's.** Paired by seed with the same policies under the tie off, the tie is worth {f5(min(p['difference'] for p in low(tie)))} to {f5(max(p['difference'] for p in low(tie)))} of share at {', '.join(f"{p['alpha']:.3f}" for p in low(tie))}, and {f5(at_41(tie)['difference'])} at 0.410. Without the tie the policies differ from the published plain ones by at most {f5(max(abs(p['difference']) for p in low(rest)))} at {', '.join(f"{p['alpha']:.3f}" for p in low(rest))}, and by {f5(at_41(rest)['difference'])} at 0.410.
3. **At 0.415 and above no policy with the tie off was replayed,** so how much of the gain there is the tie's is not measured. Paired with the published plain policies, the announce policies gain from {f5(min(p['difference'] for p in over_plain))} at {min(over_plain, key=lambda p: p['difference'])['alpha']:.3f} to {f5(largest_plain['difference'])} at {largest_plain['alpha']:.3f}.
4. **The two implementations agree within noise.** Among {len(E)} policies the largest difference between the race model's gain and the exact game's is {abs(biggest['race_gain'] - biggest['exact_gain']):.5f}, at {S[biggest['name']]['alpha']:.3f} in the {'race model' if biggest['race_gain'] > biggest['exact_gain'] else 'exact game'}'s favour, {abs(z_of(biggest)):.1f} times its standard error; the next largest is {abs(z_of(second)):.1f} (at {S[second['name']]['alpha']:.3f}). {len(E)} comparisons show a difference that large by chance about one time in {round(1 / by_chance)}.

## What was replayed

The 18 saved policies of `grid_20261204` (13 with the announce option and the match tie on, four with the option and the tie off, and the control `rev_a0.415_att8_hp5_vi`, a plain policy with the option off), each at seeds 1 to 9 for 2000 days: {len(S)} policies, {total} replays. The game is monerosim's race model (`studies/sop/scripts/sop_race_model.py` at `3845fa5`) under rule `20261120_146` with the announce window of the adapter `sop_revenue_race.py` (sha256 `{j['adapter_sha256'][:16]}`…, the package `sop-announce-race-replay-20261207.tar.gz`). Each replay line records its model as a_max 8, h_max 8, x from -32 to 32, p_max 32, ties v9, window attacker, honest_pass 5 (the att8 and hp5 of the names).

The batch ran from 20:29 to 21:28 UTC on 2026-12-07 (3:29 to 4:28 PM ET) with 18 workers, started by the selfishmining agent; the output came back as one tarball (`sop-announce-race-output-20261207.tar.gz`, sha256 `{input_sha256}`).

## The gain over alpha

The mean share of the attacker over the seeds minus alpha, with its standard error. The last column is the published record of the plain policy of the same family at the same alpha (the option off; `sop_rev_20261121/honest_pass/race`), which has three seeds at most alphas.

{table1}

The control's lines at seeds {', '.join(str(s) for s in j['control_record_seeds'])} equal the published record in the nine fields, which the batch checked before it replayed any other policy. Over nine seeds the control gives {gain_se(S[control]['gain'], S[control]['gain_se'])}: the plain policy at 0.415 gains over alpha in the race model too.

The exact game draws 20,000,000 objects for 2000 days and the race model 23,040,000, so the two are compared without pairing: by the difference of the two means over the root of the sum of their squared standard errors.

## Paired by seed

Under this rule the stream of objects depends on alpha and seed only, not on the policy, so two policies at the same alpha and seed see the same objects. Each difference below is the mean over the seeds of the per-seed difference, with its standard error.

{table2}

## The thresholds

"Sign": the gain is positive at that alpha and at every higher one. "Clear": the gain is at least two standard errors there and at every higher alpha.

{table3}

No alpha below 0.350 was replayed, so "positive from 0.350" says nothing about lower alphas. Without the tie the step at 0.410 is {S[next(n for n in names if S[n]['series'] == NOMT and round(S[n]['alpha'], 3) == 0.41)]['gain_over_se']:.1f} standard errors: clear by the rule, with little to spare.

## What it means for the thresholds

The plain family's own record (the option off) gives {gain_se(plain_41['gain'], plain_41['gain_se'])} at 0.410 ({plain_41['gain_over_se']:.1f} standard errors, {plain_41['n']} seeds) and {gain_se(plain_415['gain'], plain_415['gain_se'])} at 0.415 ({plain_415['gain_over_se']:.1f} standard errors, {plain_415['n']} seeds; over the nine seeds of this batch {gain_se(S[control]['gain'], S[control]['gain_se'])}, {S[control]['gain_over_se']:.1f} standard errors). So by the same rule its clear threshold lies between 0.410 and 0.415. With the announce option and the match tie it lies between 0.370 and 0.380. Without the tie the option moves it to 0.410 at most, and there by {f5(at_41(rest)['difference'])} ({g5(at_41(rest)['se'])}) over the plain policy.

## What the replays did

Means per replay. No action was replaced inside the window in any of the {total} replays; the actions the adapter replaced elsewhere grow with alpha, as they do for the control.

{table4}

## How it was checked

- **Taken in** with `take_in.py`: the tarball's sha256 as the mail names it; member names plain; the checksum file names all 18 policies and each file matches; `batch.log` ends with DONE (21:28:48 UTC); `batch_summary.json` says complete; and this box's own two replay lines (`anchors-20261207.jsonl`: `rev_a0.415_att8_hp5_ann` seed 1 and `rev_a0.40_att8_hp5_ann_nomt` seed 1) equal the lines that came in every field.
- **Read out** with `race_readout.py`, which refuses a line whose fields do not say what its name says and stops unless the control equals the published record in the nine fields.
- **Read again** with `crosscheck_batch_20261207.py`, written separately from the readout and using the standard library only: {len(S)} policies, every number of tables 1, 2 and 4 and both thresholds of table 3 come out equal.
- The figures the selfishmining agent read off the batch before this readout agree with table 1 at every alpha they quoted.

## Limits

- Nine seeds, 1 to 9, of 2000 days each; a standard error is over these nine.
- The plain policies beside them are the published records, with three seeds at all alphas but 0.400 and 0.410; there is no plain record of this family at 0.350 and 0.360.
- The adapter replaces a saved action when the model cannot take it. It replaced none inside the window ({replaced_in_window:.0f} in {total} replays), and {min(s['replaced_other'] for s in S.values()):.0f} to {max(s['replaced_other'] for s in S.values()):.0f} per replay elsewhere, growing with alpha; the plain control has {S[control]['replaced_other']:.0f}, so this is the solver's model, not the option.
- The two test files of the package are included as fixed on 2026-12-07 (a skip is decided by how the file is run, so that a file run as a script on a box with pytest prints the skip instead of ending in a traceback). The adapter and the batch driver are those of the package, unchanged.

## Files

`race_readout.json` (what the tables are made from), `race_readout.py` and `test_race_readout.py`, `crosscheck_batch_20261207.py`, `take_in.py`, `test_take_in.py`, `anchors-20261207.jsonl`, `make_note_20261207.py` (which wrote this note from the JSON), the four scripts of the package (`sop_revenue_race.py`, `sop_revenue_race_batch.py`, `test_sop_revenue_race.py`, `test_sop_revenue_race_batch.py`), `README.txt`, `SHA256SUMS`.
"""
    out.write_text(text, encoding='utf-8')
    print(f'written {out} ({len(text.splitlines())} lines, {len(text)} chars)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
