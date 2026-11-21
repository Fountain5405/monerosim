"""te_table.py: tevador's fixed attacker per object (val/te_<alpha>_<seed>.txt) against the model's rate
for the same attacker (val/stub_a<alpha>_[dt_|v9_]q0.json)."""
import glob
import json
import math
import re

for a in ("0.3333", "0.40", "0.45"):
    att = iv = n = 0
    for f in glob.glob(f"val/te_{a}_*.txt"):
        m = re.search(r"intervals (\S+) attacks (\d+)", open(f).read())
        iv += float(m.group(1))
        att += int(m.group(2))
        n += 1
    rate = att / iv
    st = {v: json.load(open(f"val/stub_a{a}_{v}q0.json"))["rate"] for v in ("", "dt_", "v9_")}
    print(f"alpha {a}: tevador v9 per object {rate:.4e} +- {math.sqrt(att) / iv:.1e} ({att} attacks, {n} runs) | "
          f"model honest ties {st['']:.4e}, v8 {st['dt_']:.4e}, v9 {st['v9_']:.4e} | te/model(v9) {rate / st['v9_']:.4f}")
