#!/usr/bin/env python3
"""Replay saved SoP revenue policies in the exact game at other seeds.

    python3 -I replay_seeds.py --pkg DIR --grid DIR --plan
    python3 -I replay_seeds.py --pkg DIR --grid DIR --check [--jobs J]
    python3 -I replay_seeds.py --pkg DIR --grid DIR [--names N ... | --pattern RE]
                                       [--seeds 2-9] [--objects N] [--jobs J] [--out FILE] [--resume]

--pkg holds the package (`pcmdp/`). --grid holds `out/<name>.json`, the record of a
solve, and `pol/<name>.npz`, the policy it saved with its arguments.

Each replay runs the policy in the exact game with the true window, as the solve's
own `--exact-objects` run did, and gives one JSON line:

    {"name": ..., "seed": ..., "objects": ..., "attacker_blocks": ..., "honest_blocks": ...,
     "reveals": ..., "share": ..., "in_window_reveals": ..., "in_window_by_rule": {...}, "s": ...}

For a policy solved with the announce option, `in_window_by_rule` splits its
in-window reveals by the rule that accepted each: `k_gt_u` (the announced weight
past the attacker's first block is above u), `k_eq_u_taller` (equal, and the
attacker has two or more blocks), `k_eq_u_equal_height` (equal, one block each:
the match tie when the tie rule is v9). The three must add up to
`in_window_reveals`; a replay that does not add up stops with an error.

--plan lists the policies and what their records hold. --check replays each policy
at its record's seed and object count and compares the counts with the record's
`exact_window`; it exits 1 on any difference. That is the acceptance check: it has
to pass before a number at a new seed counts for anything.

Without --seeds the record's seed is used; without --objects the record's object
count. --out appends the lines to a file as well; with --resume the (policy, seed)
pairs already in it are skipped.

Memory: a process holds about 0.8 GB while it replays a policy of this grid
(the policy array alone is 471 MB for 58.9 million states); the 18 replays of
--check in one process peaked at 800 MB (2026-12-07, after the repair below).
Before that repair each finished replay kept its model and policy until
Python's cycle collector ran: a process grew by 471 MB per replay, 7.1 GB in
fifteen, and four such processes on a 12 GB box shared with other services
got a service beside them killed by the kernel six times. Measure a process
over its whole run before choosing --jobs, and watch the memory, not only the
load. A worker that is killed stops the batch with an error; --resume then
continues from the lines already written.

Needs numpy and scipy: run it with an interpreter that has them. Reads the
package, the records and the policies; writes only --out. No network.
"""
import argparse
import concurrent.futures
import fnmatch
import json
import pathlib
import sys
import time

try:
    import numpy as np
except ImportError:     # pragma: no cover
    raise SystemExit("replay_seeds.py needs numpy: run it with an interpreter that has numpy and scipy")

COUNTS = ("objects", "attacker_blocks", "honest_blocks", "reveals", "in_window_reveals")
RULES = ("k_gt_u", "k_eq_u_taller", "k_eq_u_equal_height")


class Watched(np.ndarray):
    """A policy that remembers the last action read from it."""
    last = None

    def __getitem__(self, key):
        value = super().__getitem__(key)
        if np.ndim(value) == 0:
            self.last = int(value)
        return value


def count_by_rule(model, policy):
    """Wrap the model's in-window rule so that every in-window reveal the policy makes is counted by rule.
    exact_share asks the rule only for a reveal that the policy asked for and the ordinary rule refused
    inside the window, so each `yes` it gets back is one in-window reveal."""
    from pcmdp.sop_revenue import REVEAL

    tally = dict.fromkeys(RULES, 0)
    rule = model.accept_in_window

    def counted(a, h, k, u, t):
        ok = bool(rule(a, h, k, u, t))
        if ok and policy.last == REVEAL:
            if k > u:
                tally["k_gt_u"] += 1
            elif a >= 2:
                tally["k_eq_u_taller"] += 1
            else:
                tally["k_eq_u_equal_height"] += 1
        return ok

    model.accept_in_window = counted
    return tally


def parse_seeds(tokens):
    """`2 3 5`, `2-9` and `2,3` in any mix, to a sorted list without repeats."""
    seeds = set()
    for token in tokens:
        for part in token.replace(",", " ").split():
            if "-" in part:
                first, last = (int(value) for value in part.split("-", 1))
                seeds.update(range(first, last + 1))
            else:
                seeds.add(int(part))
    return sorted(seeds)


def package_path(value):
    path = pathlib.Path(value).resolve()
    if not (path / "pcmdp" / "sop_revenue.py").is_file():
        raise SystemExit(f"--pkg: {path} holds no pcmdp/sop_revenue.py")
    return path


def read_record(grid, name):
    return json.loads((grid / "out" / f"{name}.json").read_text(encoding="utf-8"))


def load_policy(grid, name):
    """(policy, the arguments of the solve that saved it)."""
    with np.load(grid / "pol" / f"{name}.npz", allow_pickle=False) as saved:
        policy = saved["policy"].astype(np.int64)
        raw = saved["args"][()]
    args = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
    return policy, args


def build_model(args):
    """The model as sop_revenue's main() builds it from the same command line."""
    from pcmdp.sop_revenue import RevenueSoP

    return RevenueSoP(args["alpha"], a_max=args["a_max"], h_max=args["h_max"], x_min=args["x_min"],
                      x_max=args["x_max"], p_max=args["p_max"], ties=args["ties"], window=args["window"],
                      honest_pass=args["honest_pass"], announce=args.get("announce", False),
                      match_tie=not args.get("no_match_tie", False))


def replay(task):
    """One (policy, seed) in the exact game with the true window."""
    name, seed, objects, pkg, grid = task
    started = time.time()
    if str(pkg) not in sys.path:
        sys.path.insert(0, str(pkg))
    policy, args = load_policy(grid, name)
    model = build_model(args)
    if len(policy) != model.n:
        raise ValueError(f"{name}: the policy has {len(policy)} states, the model {model.n}")
    tally = None
    if model.announce:
        policy = policy.view(Watched)
        tally = count_by_rule(model, policy)
    from pcmdp.sop_revenue import exact_share

    try:
        result = exact_share(model, policy, objects, seed=seed, window=True)
        if tally is not None:
            counted = sum(tally.values())
            if counted != result["in_window_reveals"]:
                raise ValueError(f"{name}: {counted} in-window reveals counted by rule, "
                                 f"{result['in_window_reveals']} made")
            result["in_window_by_rule"] = dict(tally)
        return {"name": name, "seed": seed, **result, "s": round(time.time() - started, 1)}
    finally:
        if tally is not None:
            # count_by_rule put a closure on the model that refers back to the model and holds
            # the policy: a reference cycle. Left alone it kept every replay's model and its
            # policy (471 MB) until the cycle collector happened to run, so a process grew by
            # one policy per replay: 7.1 GB after fifteen (2026-12-07).
            del model.accept_in_window


def done_pairs(path):
    """(policy, seed) pairs already in an output file."""
    pairs = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                pairs.add((row["name"], row["seed"]))
    return pairs


def emit(line, out):
    text = json.dumps(line)
    print(text, flush=True)
    if out is not None:
        with out.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def run_pool(tasks, jobs):
    """The results of the tasks, as they finish. A worker that dies (the kernel's out-of-memory
    killer, say) stops the batch with an error: a `multiprocessing.Pool` would wait for that
    worker's result for ever (2026-12-07)."""
    if jobs <= 1 or len(tasks) <= 1:
        for task in tasks:
            yield replay(task)
        return
    with concurrent.futures.ProcessPoolExecutor(max_workers=min(jobs, len(tasks))) as pool:
        for future in concurrent.futures.as_completed([pool.submit(replay, task) for task in tasks]):
            yield future.result()


def main(argv):
    parser = argparse.ArgumentParser(description="Replay saved SoP revenue policies in the exact game at other seeds.")
    parser.add_argument("--pkg", required=True, help="directory that holds the package pcmdp")
    parser.add_argument("--grid", required=True, help="directory with out/<name>.json and pol/<name>.npz")
    parser.add_argument("--names", nargs="+", help="policies by name (default: every policy that has a record)")
    parser.add_argument("--pattern", default="*", help="shell pattern on the policy names")
    parser.add_argument("--seeds", nargs="+", help="seeds, as 2 3 5 or 2-9 (default: the record's seed)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="replay each record's seed and compare the counts")
    mode.add_argument("--plan", action="store_true", help="list the policies and what their records hold")
    parser.add_argument("--objects", type=int, help="objects per replay (default: the record's)")
    parser.add_argument("--jobs", type=int, default=1, help="processes at a time")
    parser.add_argument("--out", help="also append the lines to this file")
    parser.add_argument("--resume", action="store_true", help="skip the pairs already in --out")
    args = parser.parse_args(argv)

    pkg = package_path(args.pkg)
    grid = pathlib.Path(args.grid).resolve()
    if not (grid / "out").is_dir() or not (grid / "pol").is_dir():
        raise SystemExit(f"--grid: {grid} holds no out/ and pol/")
    if args.names:
        names = list(dict.fromkeys(args.names))
        absent = [name for name in names
                  if not (grid / "pol" / f"{name}.npz").is_file() or not (grid / "out" / f"{name}.json").is_file()]
        if absent:
            raise SystemExit("no saved policy with a record for: " + ", ".join(absent))
    else:
        names = [path.stem for path in sorted((grid / "pol").glob("*.npz"))
                 if fnmatch.fnmatch(path.stem, args.pattern) and (grid / "out" / f"{path.stem}.json").is_file()]
    if not names:
        raise SystemExit(f"no policy with a record under {grid}" + (f" matching {args.pattern}" if args.pattern != "*" else ""))
    records = {name: read_record(grid, name) for name in names}
    sys.path.insert(0, str(pkg))

    if args.plan:
        for name in names:
            record, exact = records[name], records[name].get("exact_window") or {}
            print(f"{name} alpha {record['alpha']} states {record['states']} record seed {record.get('seed')} "
                  f"objects {exact.get('objects')} attacker_blocks {exact.get('attacker_blocks')} "
                  f"honest_blocks {exact.get('honest_blocks')} reveals {exact.get('reveals')} "
                  f"in_window_reveals {exact.get('in_window_reveals', 'none')}")
        return 0

    if args.check:
        tasks, bad = [], 0
        for name in names:
            exact = records[name].get("exact_window")
            if not exact or "seed" not in records[name]:
                print(f"NO REPLAY {name}: its record holds no exact_window or no seed")
                bad += 1
            else:
                tasks.append((name, int(records[name]["seed"]), int(exact["objects"]), pkg, grid))
        for line in run_pool(tasks, args.jobs):
            exact = records[line["name"]]["exact_window"]
            fields = [key for key in COUNTS if key in exact]
            wrong = [f"{key}: record {exact[key]}, replay {line.get(key)}" for key in fields if line.get(key) != exact[key]]
            if wrong:
                bad += 1
                print(f"MISMATCH {line['name']} (seed {line['seed']}): " + "; ".join(wrong), flush=True)
            else:
                by_rule = line.get("in_window_by_rule")
                print(f"OK {line['name']} (seed {line['seed']}, {line['objects']} objects, {line['s']} s"
                      + (f", by rule {by_rule['k_gt_u']}/{by_rule['k_eq_u_taller']}/{by_rule['k_eq_u_equal_height']}"
                         if by_rule else "") + ")", flush=True)
        print(f"check: {len(names) - bad} of {len(names)} policies reproduce their record's exact_window", flush=True)
        return 1 if bad else 0

    seeds = parse_seeds(args.seeds) if args.seeds else sorted({int(record["seed"]) for record in records.values()})
    skip = done_pairs(pathlib.Path(args.out)) if args.resume and args.out else set()
    tasks = []
    for name in names:
        objects = args.objects or int(records[name]["exact_window"]["objects"])
        tasks += [(name, seed, objects, pkg, grid) for seed in seeds if (name, seed) not in skip]
    out = pathlib.Path(args.out) if args.out else None
    if not tasks:
        print(f"nothing to do: every ({len(names)} policies x {len(seeds)} seeds) pair is in {out} already", flush=True)
    for line in run_pool(tasks, args.jobs):
        emit(line, out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
