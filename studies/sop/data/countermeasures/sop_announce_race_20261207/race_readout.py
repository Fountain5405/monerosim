#!/usr/bin/env python3
"""What the saved policies earn in the race model over several seeds, from the output of
sop_revenue_race_batch.py (2026-12-07). The race-model counterpart of seed_readout.py.

    python3 -I race_readout.py --batch DIR --plain DIR --exact FILE [--json OUT]

--batch DIR is the output directory of the batch: <policy>.jsonl, batch.log,
batch_summary.json and SHA256SUMS. --plain DIR holds the published race records of the
plain policies (sop_rev_20261121/honest_pass/race). --exact FILE is the readout of the
exact game (seed_readout.json), to set beside it.

The batch directory is checked before anything is computed, and the readout stops at the
first thing that is wrong:
- batch_summary.json says the batch is complete, 2000 days, seeds 1 to 9, rule 20261120_146,
  and names the adapter of the package of 2026-12-07 by its sha256;
- SHA256SUMS is there, names every policy of the summary and nothing else, and every file
  is as it says;
- every policy's file has every seed once, every line parses and carries what its name says
  (the alpha, the option, the match tie), 2000 days and the rule;
- the control's lines at the seeds of the published race record equal the record in the nine
  fields a replay fixes.

Per policy, as seed_readout.py does for the exact game: the mean share over the seeds, the
standard error of that mean, the gain over alpha with its standard error and their ratio, the
smallest and largest share seen, the pooled share, and how many reveals it made per replay,
the in-window ones split by rule. New in the race model: the decisions per replay at which
the policy's action was illegal and was replaced, inside the window and elsewhere, the
largest reorg, and the reorgs of 11 blocks or more.

Paired by seed, which takes the common random stream out of the comparison (under rule
20261120_146 the race env draws two numbers per object and one per block, from alpha and the
seed only: the policy's actions draw nothing, so two policies at one alpha and seed see the
same objects): announce against the same solve with the match tie switched off, and each
announce policy against the published plain policy of the same alpha over the seeds the two
share. The published plain policies themselves are listed with their own gain, since the result
is to be set beside those figures.

Per series, the threshold as the published readout states it: the first alpha where the gain
is positive (sign), and the first where it is at least CLEAR standard errors above zero
(clear), each provided every higher alpha also has a positive gain; the threshold then lies
between that alpha and the one below it.

Standard library only. Reads; writes only --json. Contacts nothing.
"""
import argparse
import hashlib
import json
import math
import pathlib
import re
import statistics
import sys

CLEAR = 2.0
RULES = ("k_gt_u", "tie_taller", "tie_match")
NINE = ("share", "reveals", "mean_reorg", "max_reorg", "att_final", "hon_final", "att_orphaned", "days", "rule")
NEEDED = ("seed", "alpha", "announce", "match_tie", "share", "att_final", "hon_final", "reveals", "in_window_reveals",
          "in_window", "decisions", "replaced", "max_reorg", "reorgs_11plus", "rate_11plus", "days", "rule")
# sop_revenue_race.py as it is in the package sop-announce-race-replay-20261207.tar.gz
ADAPTER_SHA256 = "b803456629812172f58fa9d235bfe14c524a3bd851936f36ca3563890957462a"
DAYS, SEEDS, RULE = 2000.0, list(range(1, 10)), "20261120_146"
CONTROL, CONTROL_PLAIN = "rev_a0.415_att8_hp5_vi", "rev_a0.415_att8_hp5"
NAME = re.compile(r"^rev_a(0\.\d+)_att8_hp5(?:(?P<ann>_ann)(?P<nomt>_nomt)?|(?P<vi>_vi))?$")
OFF, ANN, NOMT = "option off", "announce", "announce, no match tie"


def mean_se(values):
    """Mean, standard error of the mean (nan with one value), count."""
    if not values:
        return float("nan"), float("nan"), 0
    mean = statistics.fmean(values)
    return mean, (statistics.stdev(values) / math.sqrt(len(values)) if len(values) > 1 else float("nan")), len(values)


def fmt(value, pattern="{:.5f}", missing="    n/a"):
    if isinstance(value, (int, float)) and not math.isnan(value) and not math.isinf(value):
        return pattern.format(value)
    return missing


def digest(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def parts_of(name):
    """(alpha, series) as the name of a policy says."""
    m = NAME.match(name)
    if not m:
        raise SystemExit(f"{name} is not a policy of the grid (rev_a<alpha>_att8_hp5[_ann][_nomt])")
    series = NOMT if m.group("nomt") else (ANN if m.group("ann") else OFF)
    return float(m.group(1)), series


def jsonl(path):
    rows = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                raise SystemExit(f"{pathlib.Path(path).name} holds a line that does not parse")
    return rows


def load_batch(directory):
    """The lines of every policy by name, sorted by seed, after the checks of the docstring."""
    d = pathlib.Path(directory)
    path = d / "batch_summary.json"
    if not path.is_file():
        raise SystemExit("no batch_summary.json in the batch directory: the batch did not finish its bookkeeping")
    summary = json.loads(path.read_text(encoding="utf-8"))
    if summary.get("complete") is not True:
        raise SystemExit("the batch is not complete: batch_summary.json says so")
    if summary.get("adapter_sha256") != ADAPTER_SHA256:
        raise SystemExit(f"the driver ran an adapter with sha256 {str(summary.get('adapter_sha256'))[:16]}, "
                         f"not the adapter of the package ({ADAPTER_SHA256[:16]})")
    if summary.get("days") != DAYS or summary.get("rule") != RULE:
        raise SystemExit(f"the batch ran {summary.get('days')} days under rule {summary.get('rule')}, "
                         f"not {DAYS:.0f} under {RULE}")
    if [int(s) for s in summary.get("seeds", [])] != SEEDS:
        raise SystemExit(f"the batch ran seeds {summary.get('seeds')}, not 1 to 9")
    names = summary.get("policies") or []
    if len(set(names)) != len(names):
        raise SystemExit("a policy is named twice in batch_summary.json")
    for name in names:
        parts_of(name)
    seal = d / "SHA256SUMS"
    if not seal.is_file():
        raise SystemExit("no SHA256SUMS: the batch did not end with every policy holding every seed")
    sealed = {}
    for line in seal.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            raise SystemExit("a line of SHA256SUMS is not `digest, two spaces, name`")
        sealed[parts[1]] = parts[0]
    wanted = sorted(f"{n}.jsonl" for n in names)
    if sorted(sealed) != wanted:
        raise SystemExit(f"SHA256SUMS names {len(sealed)} files and batch_summary.json {len(names)} policies, "
                         f"and not the same: {sorted(set(sealed) ^ set(wanted))[:6]}")
    extra = sorted(p.name for p in d.glob("*.jsonl") if p.name not in sealed)
    if extra:
        raise SystemExit(f"files of the batch directory that SHA256SUMS does not name: {extra[:6]}")
    for file, wanted_digest in sealed.items():
        if not (d / file).is_file():
            raise SystemExit(f"{file} is named in SHA256SUMS and is not in the batch directory")
        if digest(d / file) != wanted_digest:
            raise SystemExit(f"{file} differs from SHA256SUMS")
    by_name = {}
    for name in names:
        alpha, series = parts_of(name)
        rows = jsonl(d / f"{name}.jsonl")
        seen = set()
        for row in rows:
            seed = row.get("seed") if isinstance(row, dict) else None
            if seed in seen:
                raise SystemExit(f"{name}: seed {seed} appears twice")
            seen.add(seed)
            missing = [k for k in NEEDED if k not in row]
            if missing:
                raise SystemExit(f"{name}, seed {seed}: the line lacks {missing}")
            if row["days"] != DAYS or row["rule"] != RULE:
                raise SystemExit(f"{name}, seed {seed}: {row['days']} days under rule {row['rule']}")
            if abs(row["alpha"] - alpha) > 1e-12:
                raise SystemExit(f"{name}, seed {seed}: alpha {row['alpha']} in the line, {alpha} in the name")
            if row["announce"] is not (series != OFF) or row["match_tie"] is not (series != NOMT):
                raise SystemExit(f"{name}, seed {seed}: announce {row['announce']}, match tie {row['match_tie']}, "
                                 f"which the name does not say")
            # what the line says of itself must hold together
            rules = row["in_window"]
            if not isinstance(rules, dict) or not isinstance(row["replaced"], dict) or set(row["replaced"]) != {"in_window", "other"}:
                raise SystemExit(f"{name}, seed {seed}: `in_window` or `replaced` is not as the adapter writes them")
            if set(rules) - set(RULES):
                raise SystemExit(f"{name}, seed {seed}: in-window reveals by a rule that is not one of the three: "
                                 f"{sorted(set(rules) - set(RULES))}")
            if sum(rules.values()) != row["in_window_reveals"] or row["in_window_reveals"] > row["reveals"]:
                raise SystemExit(f"{name}, seed {seed}: {row['in_window_reveals']} in-window reveals counted and "
                                 f"{sum(rules.values())} by rule, or more than the {row['reveals']} reveals")
            if series == OFF and (row["in_window_reveals"] or row["replaced"]["in_window"]):
                raise SystemExit(f"{name}, seed {seed}: in-window reveals with the option off")
            if series == NOMT and rules.get("tie_match"):
                raise SystemExit(f"{name}, seed {seed}: reveals by the match tie with the match tie off")
        if sorted(seen) != SEEDS:
            raise SystemExit(f"{name}: the file holds seeds {sorted(seen)}, not 1 to 9")
        by_name[name] = sorted(rows, key=lambda row: row["seed"])
    return by_name, summary


def plain_name_of(name):
    """The published plain policy of the same alpha, as its record is named."""
    return CONTROL_PLAIN if name == CONTROL else re.sub(r"_ann(_nomt)?$", "", name)


def load_plain(directory):
    """The published race records of the plain policies: name -> rows sorted by seed."""
    out = {}
    for path in sorted(pathlib.Path(directory).glob("rev_a*_att8_hp5*.jsonl")):
        stem = path.name[:-6].replace("_s4-9", "")
        m = NAME.match(stem)
        if not m or m.group("ann") or m.group("nomt"):
            continue
        rows = jsonl(path)
        for row in rows:
            if row["days"] != DAYS or row["rule"] != RULE or abs(row["alpha"] - float(m.group(1))) > 1e-12:
                raise SystemExit(f"{path.name}, seed {row.get('seed')}: not a line of 2000 days under {RULE} "
                                 f"at alpha {m.group(1)}")
        out.setdefault(stem, []).extend(rows)
    result = {}
    for name, rows in out.items():
        seeds = [row["seed"] for row in rows]
        if len(set(seeds)) != len(seeds):
            raise SystemExit(f"the published record of {name} holds a seed twice: {sorted(seeds)}")
        result[name] = sorted(rows, key=lambda row: row["seed"])
    return result


def control_check(by_name, plain):
    """The control's lines at the seeds of the published record must equal the record."""
    if CONTROL not in by_name:
        raise SystemExit(f"the control {CONTROL} is not among the policies")
    record = plain.get(CONTROL_PLAIN)
    if not record:
        raise SystemExit(f"the published record of the control ({CONTROL_PLAIN}) is not among the plain records")
    mine = {row["seed"]: row for row in by_name[CONTROL]}
    bad = []
    for row in record:
        if row["seed"] not in mine:
            bad.append(f"seed {row['seed']}: not replayed")
            continue
        bad += [f"seed {row['seed']}: {k} replay {mine[row['seed']][k]!r}, record {row[k]!r}"
                for k in NINE if mine[row["seed"]][k] != row[k]]
    if bad:
        raise SystemExit("the control does not equal the published race record: " + "; ".join(bad[:4]))
    return [row["seed"] for row in record]


def summarise(name, rows):
    alpha, series = parts_of(name)
    shares = [row["share"] for row in rows]
    mean, se, count = mean_se(shares)
    attacker = sum(row["att_final"] for row in rows)
    honest = sum(row["hon_final"] for row in rows)

    def per_replay(key):
        return statistics.fmean(row[key] for row in rows)

    def replaced(place):
        return statistics.fmean(sum(row["replaced"][place].values()) for row in rows)

    out = {
        "name": name, "series": series, "alpha": alpha, "n": count, "seeds": [row["seed"] for row in rows],
        "share_mean": mean, "share_se": se, "share_min": min(shares), "share_max": max(shares),
        "share_sd": statistics.stdev(shares) if count > 1 else float("nan"),
        "gain": mean - alpha, "gain_se": se,
        "pooled_share": attacker / (attacker + honest) if attacker + honest else float("nan"),
        "attacker_blocks": attacker, "honest_blocks": honest,
        "reveals": per_replay("reveals"), "in_window": per_replay("in_window_reveals"),
        "by_rule": {rule: statistics.fmean(row["in_window"].get(rule, 0) for row in rows) for rule in RULES},
        "replaced_in_window": replaced("in_window"), "replaced_other": replaced("other"),
        "max_reorg": max(row["max_reorg"] for row in rows),
        "reorgs_11plus": per_replay("reorgs_11plus"),
        "rate_11plus": per_replay("rate_11plus"),
    }
    out["gain_over_se"] = out["gain"] / se if se and not math.isnan(se) else float("nan")
    return out


def paired(rows_a, rows_b):
    """Mean and standard error of the per-seed difference of the shares, over the common seeds."""
    b = {row["seed"]: row["share"] for row in rows_b}
    seeds = sorted(row["seed"] for row in rows_a if row["seed"] in b)
    a = {row["seed"]: row["share"] for row in rows_a}
    mean, se, count = mean_se([a[seed] - b[seed] for seed in seeds])
    return {"difference": mean, "se": se, "n": count, "seeds": seeds,
            "over_se": mean / se if se and not math.isnan(se) else float("nan")}


def threshold(points, clear):
    """(alpha reached, point below or None) for the first alpha with a gain that is positive, at least
    `clear` standard errors above zero and followed by positive gains only; else None."""
    points = sorted(points)
    for index, (alpha, gain, se) in enumerate(points):
        limit = clear * se if not math.isnan(se) else 0.0
        if gain > 0 and gain >= limit and all(later[1] > 0 for later in points[index + 1:]):
            return alpha, (points[index - 1] if index else None)
    return None


def thresholds_of(summaries):
    out = []
    for series in (ANN, NOMT, OFF):
        members = [s for s in summaries.values() if s["series"] == series]
        if not members:
            continue
        points = [(s["alpha"], s["gain"], s["gain_se"]) for s in members]
        for label, clear in (("sign", 0.0), ("clear", CLEAR)):
            reached = threshold(points, clear)
            out.append({"series": series, "rule": label, "alpha": reached[0] if reached else None,
                        "alphas": len(points),
                        "below": reached[1][0] if reached and reached[1] else None,
                        "below_gain": reached[1][1] if reached and reached[1] else None,
                        "below_se": reached[1][2] if reached and reached[1] else None})
    return out


def count(n):
    return f"{n} alpha{'s' if n != 1 else ''}"


def say_threshold(entry):
    """One line for a threshold. The exact readout's entries do not carry the gain below the threshold."""
    series, label = entry["series"], entry["rule"]
    if entry.get("alpha") is None:
        return f"  {series:24s} {label:5s}: no alpha qualifies ({count(entry.get('alphas'))})"
    if entry.get("below") is None:
        return (f"  {series:24s} {label:5s}: gain positive from alpha {entry['alpha']:.3f} on "
                f"({count(entry.get('alphas'))}, none below)")
    start = f"  {series:24s} {label:5s}: from alpha {entry['alpha']:.3f} on; below it {entry['below']:.3f}"
    if "below_gain" in entry:
        start += f" at {fmt(entry['below_gain'], '{:+.5f}')}"
        if "below_se" in entry:
            start += f" (se {fmt(entry['below_se'])})"
    return f"{start}: threshold between {entry['below']:.3f} and {entry['alpha']:.3f}"


def ordered(summaries):
    return sorted(summaries.values(), key=lambda s: (s["series"], s["alpha"]))


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batch", required=True, help="the output directory of sop_revenue_race_batch.py")
    ap.add_argument("--plain", required=True, help="the published race records of the plain policies")
    ap.add_argument("--exact", required=True, help="seed_readout.json, the readout of the exact game")
    ap.add_argument("--json", help="also write everything computed to this file")
    args = ap.parse_args(argv)
    by_name, summary = load_batch(args.batch)
    plain = load_plain(args.plain)
    record_seeds = control_check(by_name, plain)
    exact = json.loads(pathlib.Path(args.exact).read_text(encoding="utf-8"))
    summaries = {name: summarise(name, rows) for name, rows in by_name.items()}

    print(f"{len(by_name)} policies, {sum(len(r) for r in by_name.values())} replays in {args.batch}")
    print(f"checked: the batch is complete; the driver ran the adapter of the package (sha256 {ADAPTER_SHA256[:16]}); "
          f"SHA256SUMS names every file as it is; every line carries what its name says")
    print(f"control: the lines of {CONTROL} equal the published race record in the nine fields at seeds {record_seeds}")
    print(f"plain records beside them: {len(plain)} alphas, "
          f"{sum(len(r) for r in plain.values())} lines, in {args.plain}")

    print(f"\n{'policy':28s} {'series':24s} {'alpha':>5s} {'n':>2s} {'share':>8s} {'se':>8s} {'gain':>9s} {'gain/se':>7s} "
          f"{'sd':>8s} {'min':>8s} {'max':>8s} {'pooled':>8s}")
    for s in ordered(summaries):
        print(f"{s['name']:28s} {s['series']:24s} {s['alpha']:5.3f} {s['n']:>2d} {fmt(s['share_mean']):>8s} "
              f"{fmt(s['share_se']):>8s} {fmt(s['gain'], '{:+.5f}'):>9s} {fmt(s['gain_over_se'], '{:.1f}'):>7s} "
              f"{fmt(s['share_sd']):>8s} {fmt(s['share_min']):>8s} {fmt(s['share_max']):>8s} {fmt(s['pooled_share']):>8s}")

    print("\nThe published plain policies (the option off) in the same records: the gain over alpha, mean over the seeds")
    plain_summary = {}
    for plain_name in sorted(plain, key=lambda n: parts_of(n)[0]):
        rows = plain[plain_name]
        alpha = parts_of(plain_name)[0]
        mean, se, count = mean_se([row["share"] for row in rows])
        gain = mean - alpha
        plain_summary[plain_name] = {"alpha": alpha, "n": count, "seeds": [row["seed"] for row in rows], "gain": gain,
                                     "gain_se": se, "gain_over_se": gain / se if se and not math.isnan(se) else float("nan")}
        print(f"  {plain_name:28s} alpha {alpha:.3f}  {count} seeds  {fmt(gain, '{:+.5f}'):>9s}  se {fmt(se):>8s}  "
              f"ratio {fmt(plain_summary[plain_name]['gain_over_se'], '{:.1f}'):>5s}")

    print(f"\n{'policy':28s} {'reveals':>8s} {'in-window':>9s} {'k > u':>7s} {'taller':>7s} {'equal':>7s} "
          f"{'repl. in-win':>12s} {'repl. other':>11s} {'max reorg':>9s} {'reorgs 11+':>10s} {'per 1e6 blk':>11s}")
    for s in ordered(summaries):
        rule = s["by_rule"]
        print(f"{s['name']:28s} {s['reveals']:8.0f} {s['in_window']:9.0f} {rule['k_gt_u']:7.0f} {rule['tie_taller']:7.0f} "
              f"{rule['tie_match']:7.0f} {s['replaced_in_window']:12.1f} {s['replaced_other']:11.1f} "
              f"{s['max_reorg']:9d} {s['reorgs_11plus']:10.1f} {s['rate_11plus'] * 1e6:11.2f}")

    print("\nPaired by seed (mean of the per-seed differences, with its standard error)")
    pairs = []

    def show(label, name, other, rows_other):
        result = paired(by_name[name], rows_other)
        result.update({"a": name, "b": other, "alpha": summaries[name]["alpha"], "what": label})
        pairs.append(result)
        print(f"  alpha {result['alpha']:.3f}  {label:34s} {result['n']} seeds  {result['difference']:+.5f}  "
              f"se {fmt(result['se'])}  ratio {fmt(result['over_se'], '{:.1f}'):>5s}")

    for name in sorted(by_name, key=lambda n: (summaries[n]["alpha"], summaries[n]["series"])):
        series, alpha = summaries[name]["series"], summaries[name]["alpha"]
        plain_name = plain_name_of(name)
        if series == ANN and name + "_nomt" in by_name:
            show("announce minus no match tie", name, name + "_nomt", by_name[name + "_nomt"])
        if series == OFF or name == CONTROL:
            continue
        if plain_name in plain:
            show("announce minus plain, option off" if series == ANN else "no match tie minus plain, option off",
                 name, plain_name, plain[plain_name])
        else:
            print(f"  alpha {alpha:.3f}  {series}: no published plain policy at this alpha")

    print("\nThreshold per series (gain over alpha, mean over the seeds)")
    thresholds = thresholds_of(summaries)
    for entry in thresholds:
        print(say_threshold(entry))

    print("\nBeside the exact game (the gain over alpha, mean over the seeds, with its standard error)")
    print(f"{'policy':28s} {'race gain':>18s} {'exact gain':>18s}")
    beside = []
    for s in ordered(summaries):
        e = (exact.get("summaries") or {}).get(s["name"])
        if e:
            beside.append({"name": s["name"], "race_gain": s["gain"], "race_se": s["gain_se"], "race_n": s["n"],
                           "exact_gain": e["gain"], "exact_se": e["gain_se"], "exact_n": e["n"]})
            print(f"{s['name']:28s} {fmt(s['gain'], '{:+.5f}'):>10s} se {fmt(s['gain_se']):>7s}   "
                  f"{fmt(e['gain'], '{:+.5f}'):>10s} se {fmt(e['gain_se']):>7s}")
        else:
            print(f"{s['name']:28s} {fmt(s['gain'], '{:+.5f}'):>10s} se {fmt(s['gain_se']):>7s}   not in the exact readout")
    exact_thresholds = exact.get("thresholds") or []
    if exact_thresholds:
        print("  the thresholds of the exact game, as that readout states them:")
    for entry in exact_thresholds:
        print(say_threshold(entry))

    if args.json:
        pathlib.Path(args.json).write_text(json.dumps({
            "batch": str(pathlib.Path(args.batch).resolve()), "adapter_sha256": ADAPTER_SHA256,
            "control_record_seeds": record_seeds, "summaries": summaries, "plain": plain_summary, "paired": pairs,
            "thresholds": thresholds, "beside_exact": beside, "exact_thresholds": exact_thresholds},
            indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
