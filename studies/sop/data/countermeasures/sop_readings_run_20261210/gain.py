import json, sys, statistics as st, collections
def load(p):
    rows = collections.defaultdict(dict)
    for line in open(p):
        line = line.strip()
        if not line.startswith('{'): continue
        r = json.loads(line)
        if 'att_found' not in r: continue
        g = r['share'] - r['att_found'] / (r['att_found'] + r['hon_found'])
        rows[r['name']][r['seed']] = g
    return rows
files = sys.argv[1:]
data = {f.split('/')[-1]: load(f) for f in files}
names = sorted({n for d in data.values() for n in d if True}, key=lambda n: (n.endswith('nomt'), n))
print('policy'.ljust(32), *[f.split('/')[-1][:22].rjust(30) for f in files])
for n in names:
    cells = []
    for f in files:
        d = data[f.split('/')[-1]].get(n, {})
        v = [d[s] for s in sorted(d)]
        if len(v) >= 2:
            m = st.mean(v); se = st.stdev(v) / len(v) ** .5
            cells.append(f'{m:+.7f} ({se:.7f}) {m/se if se else float("nan"):5.1f} n{len(v)}')
        else:
            cells.append('-'.rjust(30))
    print(n.ljust(32), *[c.rjust(30) for c in cells])
