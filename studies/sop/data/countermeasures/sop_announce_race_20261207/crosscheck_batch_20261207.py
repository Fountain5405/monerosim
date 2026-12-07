#!/usr/bin/env python3
"""A second, independent reading of the race-replay batch of 2026-12-07, to cross-check race_readout.py.

    python3 -I crosscheck_batch_20261207.py BATCH_DIR PLAIN_DIR READOUT_JSON

Reads the replay lines again, with the standard library only and in code written separately from
race_readout.py, and compares with what that program wrote in READOUT_JSON:
- per policy: the seeds, the mean share, the standard deviation, the standard error, the minimum, the
  maximum and the gain over alpha;
- in every line: that no action was replaced inside the window, and that the three rules add up to the
  in-window reveals;
- every paired difference with its standard error, over the seeds the two share;
- the published plain policies: the seeds, the gain over alpha and its standard error;
- both thresholds of every series ("sign": the gain is positive at that alpha and at every higher one;
  "clear": the gain is at least two standard errors there). The readout's count of alphas beside a
  threshold is the number of alphas in the series, not the number from the threshold on.
The plain records compared with are those of the same family only (att8, hp5).
Numbers are equal when they differ by at most 1e-12, relative. Reads only; writes nothing; no network.
"""
import json
import math
import pathlib
import re
import statistics
import sys

TOL = 1e-12


def lines(path: pathlib.Path) -> list:
    return [json.loads(row) for row in path.read_text(encoding='utf-8').split('\n') if row.strip()]


def mean_sd_se(values: list):
    n = len(values)
    m = statistics.fmean(values)
    sd = statistics.stdev(values) if n > 1 else 0.0
    return m, sd, sd / math.sqrt(n)


def same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= TOL * max(1.0, abs(a), abs(b))
    return a == b


class Tally:
    def __init__(self, name):
        self.name, self.equal, self.total, self.first = name, 0, 0, []

    def look(self, what, a, b):
        self.total += 1
        if same(a, b):
            self.equal += 1
        elif len(self.first) < 4:
            self.first.append(f'{what}: read again {a!r}, readout {b!r}')

    def say(self) -> bool:
        ok = self.equal == self.total
        print(f'{"PASS" if ok else "FAIL"} {self.name}: {self.equal} of {self.total} numbers and lists equal')
        for row in self.first:
            print(f'     {row}')
        return ok


def thresholds(points: dict) -> dict:
    """points: {alpha: (gain, se)}. The lowest alpha from which the rule holds there and at every higher one."""
    alphas = sorted(points)
    out = {}
    for rule in ('sign', 'clear'):
        start = None
        for i, alpha in enumerate(alphas):
            holds = all((points[a][0] > 0) if rule == 'sign' else (points[a][0] >= 2 * points[a][1])
                        for a in alphas[i:])
            if holds:
                start = i
                break
        out[rule] = None if start is None else (alphas[start], len(alphas) - start,
                                                alphas[start - 1] if start else None)
    return out


def main(argv) -> int:
    if len(argv) != 4:
        sys.exit(__doc__)
    batch, plain_dir, readout = (pathlib.Path(a) for a in argv[1:])
    j = json.loads(readout.read_text(encoding='utf-8'))
    ok = True

    # 1. the policies of the batch
    data = {p.stem: lines(p) for p in sorted(batch.glob('*.jsonl'))}
    t1, t2 = Tally('per policy: seeds, mean, sd, se, min, max, gain'), Tally('every line: nothing replaced in the window, the rules add up')
    for name, s in j['summaries'].items():
        rows = data[name]
        shares = [r['share'] for r in rows]
        m, sd, se = mean_sd_se(shares)
        alpha = rows[0]['alpha']
        t1.look(f'{name} n', len(rows), s['n'])
        t1.look(f'{name} seeds', sorted(r['seed'] for r in rows), s['seeds'])
        t1.look(f'{name} alpha', alpha, s['alpha'])
        t1.look(f'{name} mean', m, s['share_mean'])
        t1.look(f'{name} sd', sd, s['share_sd'])
        t1.look(f'{name} se', se, s['share_se'])
        t1.look(f'{name} min', min(shares), s['share_min'])
        t1.look(f'{name} max', max(shares), s['share_max'])
        t1.look(f'{name} gain', m - alpha, s['gain'])
        t1.look(f'{name} replaced in window', sum(sum(r['replaced']['in_window'].values()) for r in rows), s['replaced_in_window'])
        for r in rows:
            t2.look(f"{name} seed {r['seed']}: replaced in the window", sum(r['replaced']['in_window'].values()), 0)
            t2.look(f"{name} seed {r['seed']}: rules add up", sum(r['in_window'].values()), r['in_window_reveals'])
            t2.look(f"{name} seed {r['seed']}: days", r['days'], 2000.0)
    print(f'{len(data)} files with {sum(len(v) for v in data.values())} lines; the readout sums up {len(j["summaries"])} policies')
    ok &= t1.say() and t2.say() and len(data) == len(j['summaries'])

    # 2. the pairs. The plain records of the same family only (att8, hp5): the directory holds other
    #    settings at the same alphas too (att9, att10, hp3, hp4, hp6, hp7), which are not the comparison.
    plain_rows = {}
    for p in sorted(plain_dir.glob('*.jsonl')):
        if not re.fullmatch(r'rev_a0\.\d+_att8_hp5(_s4-9)?\.jsonl', p.name):
            continue
        for r in lines(p):
            plain_rows.setdefault(r['alpha'], {})[r['seed']] = r['share']
    print(f'plain records of the same family: {len(plain_rows)} alphas, {sum(len(v) for v in plain_rows.values())} lines')
    t3 = Tally('paired differences over the shared seeds')
    for pair in j['paired']:
        a = {r['seed']: r['share'] for r in data[pair['a']]}
        if pair['b'] in data:
            b = {r['seed']: r['share'] for r in data[pair['b']]}
        else:
            b = plain_rows[pair['alpha']]
        seeds = sorted(set(a) & set(b))
        m, sd, se = mean_sd_se([a[s] - b[s] for s in seeds])
        t3.look(f"{pair['what']} at {pair['alpha']}: seeds", seeds, pair['seeds'])
        t3.look(f"{pair['what']} at {pair['alpha']}: difference", m, pair['difference'])
        t3.look(f"{pair['what']} at {pair['alpha']}: se", se, pair['se'])
    ok &= t3.say()

    # 3. the published plain policies
    t4 = Tally('published plain policies: seeds, gain, se')
    for key, s in j['plain'].items():
        by_seed = plain_rows[s['alpha']]
        m, sd, se = mean_sd_se(list(by_seed.values()))
        t4.look(f'plain {key}: seeds', sorted(by_seed), s['seeds'])
        t4.look(f'plain {key}: gain', m - s['alpha'], s['gain'])
        t4.look(f'plain {key}: se', se, s['gain_se'])
    ok &= t4.say()

    # 4. the thresholds
    t5 = Tally('thresholds per series')
    series = {}
    for name, s in j['summaries'].items():
        series.setdefault(s['series'], {})[s['alpha']] = (s['gain'], s['gain_se'])
    seen = set()
    for row in j['thresholds']:
        alpha, count, below = thresholds(series[row['series']])[row['rule']]
        t5.look(f"{row['series']} {row['rule']}: alpha", alpha, row['alpha'])
        t5.look(f"{row['series']} {row['rule']}: the alpha below", below, row['below'])
        t5.look(f"{row['series']} {row['rule']}: alphas in the series (as the readout counts them)",
                len(series[row['series']]), row['alphas'])
        seen.add((row['series'], row['rule']))
    for name in series:
        for rule in ('sign', 'clear'):
            t5.look(f'{name} {rule}: listed', True, (name, rule) in seen)
    ok &= t5.say()

    print('RESULT:', 'ALL PASS' if ok else 'FAILED')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
