#!/usr/bin/env python3
"""What the saved policies earn over several seeds in the exact game.

    python3 -I seed_readout.py --replay FILE.jsonl --grid DIR [--json OUT]

FILE.jsonl holds the lines of replay_seeds.py, one per policy and seed. DIR holds
the solves' records (`out/<name>.json`), for each policy's alpha and for the seed-1
control: the replay at the record's seed must show the record's share.

Per policy: the mean share over the seeds, the standard error of that mean, the
gain over alpha with its standard error and their ratio, the smallest and largest
share seen, and how many reveals and in-window reveals it made per 20 million
objects (with the in-window ones split by rule where the replay gives the split).

Paired by seed, which takes the common random stream out of the comparison:
announce against the same solve with the match tie switched off (same alpha), and
announce against the option-off solve where there is one.

Per series, the threshold as the published readout states it: the first alpha
where the gain is positive (sign), and the first where it is at least CLEAR
standard errors above zero (clear), each provided every higher alpha also has a
positive gain; the threshold then lies between that alpha and the one below it.

Standard library only. Reads; writes only --json. Contacts nothing.
"""
import argparse
import json
import math
import pathlib
import statistics
import sys

CLEAR = 2.0
RULES = ("k_gt_u", "k_eq_u_taller", "k_eq_u_equal_height")


def mean_se(values):
    """Mean, standard error of the mean (nan with one value), count."""
    if not values:
        return float("nan"), float("nan"), 0
    mean = statistics.fmean(values)
    return mean, (statistics.stdev(values) / math.sqrt(len(values)) if len(values) > 1 else float("nan")), len(values)


def load_replay(path):
    rows = [json.loads(line) for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    seen = set()
    for row in rows:
        pair = (row["name"], row["seed"])
        if pair in seen:
            raise SystemExit(f"{path}: policy {pair[0]} seed {pair[1]} appears twice")
        seen.add(pair)
    return rows


def load_grid(directory):
    grid = pathlib.Path(directory)
    records = {}
    for path in sorted((grid / "out").glob("*.json")):
        records[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return records


def series_of(name):
    """announce, no-match-tie or option-off."""
    if name.endswith("_ann_nomt"):
        return "announce, no match tie"
    if name.endswith("_ann"):
        return "announce"
    return "option off"


def summarise(name, rows, record):
    rows = sorted(rows, key=lambda row: row["seed"])
    alpha = record["alpha"]
    shares = [row["share"] for row in rows]
    mean, se, count = mean_se(shares)
    attacker = sum(row["attacker_blocks"] for row in rows)
    honest = sum(row["honest_blocks"] for row in rows)
    out = {
        "name": name, "series": series_of(name), "alpha": alpha, "n": count, "seeds": [row["seed"] for row in rows],
        "share_mean": mean, "share_se": se, "share_min": min(shares), "share_max": max(shares),
        "share_sd": statistics.stdev(shares) if count > 1 else float("nan"),
        "gain": mean - alpha, "gain_se": se,
        "pooled_share": attacker / (attacker + honest) if attacker + honest else float("nan"),
        "attacker_blocks": attacker, "honest_blocks": honest,
        "reveals": statistics.fmean(row["reveals"] for row in rows),
        "in_window": statistics.fmean(row.get("in_window_reveals", 0) for row in rows),
    }
    out["gain_over_se"] = out["gain"] / se if se and not math.isnan(se) else float("nan")
    if all("in_window_by_rule" in row for row in rows):
        out["by_rule"] = {rule: statistics.fmean(row["in_window_by_rule"].get(rule, 0) for row in rows) for rule in RULES}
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


def fmt(value, pattern="{:.5f}", missing="    n/a"):
    if isinstance(value, (int, float)) and not math.isnan(value) and not math.isinf(value):
        return pattern.format(value)
    return missing


def table(summaries):
    print(f"{'policy':28s} {'alpha':>5s} {'n':>2s} {'share':>8s} {'se':>8s} {'gain':>9s} {'gain/se':>7s} {'sd':>8s} "
          f"{'min':>8s} {'max':>8s} {'in-win/20M':>10s}  by rule: k>u / taller / equal")
    for s in sorted(summaries, key=lambda s: (s["series"], s["alpha"])):
        rule = (f"{s['by_rule']['k_gt_u']:8.0f} / {s['by_rule']['k_eq_u_taller']:6.0f} / {s['by_rule']['k_eq_u_equal_height']:6.0f}"
                if "by_rule" in s else "        not an announce policy")
        print(f"{s['name']:28s} {s['alpha']:5.3f} {s['n']:>2d} {fmt(s['share_mean']):>8s} {fmt(s['share_se']):>8s} "
              f"{fmt(s['gain'], '{:+.5f}'):>9s} {fmt(s['gain_over_se'], '{:.1f}'):>7s} {fmt(s['share_sd']):>8s} "
              f"{fmt(s['share_min']):>8s} {fmt(s['share_max']):>8s} {s['in_window']:>10.0f}  {rule}")


def main(argv):
    parser = argparse.ArgumentParser(description="What the saved policies earn over several seeds in the exact game.")
    parser.add_argument("--replay", required=True, help="the .jsonl of replay_seeds.py")
    parser.add_argument("--grid", required=True, help="the directory holding out/<name>.json")
    parser.add_argument("--json", help="also write everything computed to this file")
    args = parser.parse_args(argv)

    rows = load_replay(args.replay)
    records = load_grid(args.grid)
    by_name = {}
    for row in rows:
        by_name.setdefault(row["name"], []).append(row)
    unknown = sorted(set(by_name) - set(records))
    if unknown:
        raise SystemExit("no record for: " + ", ".join(unknown))

    controls = []
    for name, group in sorted(by_name.items()):
        record = records[name]
        at_record = [row for row in group if row["seed"] == record.get("seed")]
        if not at_record:
            controls.append(f"{name}: seed {record.get('seed')} was not replayed")
        elif at_record[0]["share"] != record["exact_window"]["share"]:
            controls.append(f"{name}: seed {record['seed']} gives {at_record[0]['share']:.6f}, the record {record['exact_window']['share']:.6f}")
    print(f"{len(by_name)} policies, {len(rows)} replays in {args.replay}")
    print("seed-1 control, replay against record: " + ("every policy matches" if not controls else "; ".join(controls)))

    summaries = {name: summarise(name, group, records[name]) for name, group in by_name.items()}
    table(summaries.values())

    print("\nPaired by seed (mean of the per-seed differences, with its standard error)")
    pairs = []
    for name, s in sorted(summaries.items(), key=lambda item: item[1]["alpha"]):
        if s["series"] != "announce":
            continue
        other = name + "_nomt"
        if other in by_name:
            result = paired(by_name[name], by_name[other])
            result.update({"a": name, "b": other, "alpha": s["alpha"]})
            pairs.append(result)
            print(f"  alpha {s['alpha']:.3f}  announce minus no match tie   {result['n']} seeds  "
                  f"{result['difference']:+.5f}  se {result['se']:.5f}  ratio {fmt(result['over_se'], '{:.1f}'):>5s}")
    for name, s in sorted(summaries.items(), key=lambda item: item[1]["alpha"]):
        if s["series"] != "announce":
            continue
        for other, o in summaries.items():
            if o["series"] == "option off" and o["alpha"] == s["alpha"]:
                result = paired(by_name[name], by_name[other])
                result.update({"a": name, "b": other, "alpha": s["alpha"]})
                pairs.append(result)
                print(f"  alpha {s['alpha']:.3f}  announce minus option off    {result['n']} seeds  "
                      f"{result['difference']:+.5f}  se {result['se']:.5f}  ratio {fmt(result['over_se'], '{:.1f}'):>5s}")

    print("\nThreshold per series (gain over alpha, mean over the seeds)")
    thresholds = []
    for series in ("announce", "announce, no match tie", "option off"):
        members = [s for s in summaries.values() if s["series"] == series]
        if not members:
            continue
        points = [(s["alpha"], s["gain"], s["gain_se"]) for s in members]
        for label, clear in (("sign", 0.0), ("clear", CLEAR)):
            reached = threshold(points, clear)
            entry = {"series": series, "rule": label, "alpha": reached[0] if reached else None,
                     "below": reached[1][0] if reached and reached[1] else None, "alphas": len(points)}
            thresholds.append(entry)
            if reached is None:
                print(f"  {series:24s} {label:5s}: no alpha qualifies ({len(points)} alphas)")
            elif reached[1] is None:
                print(f"  {series:24s} {label:5s}: gain positive from alpha {reached[0]:.3f} on ({len(points)} alphas, none below)")
            else:
                print(f"  {series:24s} {label:5s}: from alpha {reached[0]:.3f} on; below it {reached[1][0]:.3f} at "
                      f"{reached[1][1]:+.5f} (se {reached[1][2]:.5f}): threshold between {reached[1][0]:.3f} and {reached[0]:.3f}")

    if args.json:
        pathlib.Path(args.json).write_text(json.dumps({"summaries": summaries, "paired": pairs, "thresholds": thresholds},
                                                      indent=1) + "\n", encoding="utf-8")
    return 0 if not controls else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
