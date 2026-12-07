#!/usr/bin/env python3
"""Replay every saved policy of a grid in the race model, several seeds each (2026-12-07).

One process per policy runs sop_revenue_race.py, which loads the policy and its model once and
plays its seeds one after another; N policies run at the same time. The control policy goes
first and alone: its first three lines must equal the published race record in the nine fields a
replay fixes, or the batch stops before any other policy runs. Nothing is done twice: a policy
whose output already holds a line for a seed is not replayed for it, so an interrupted batch is
started again with the same command.

  PYTHONPATH=<pcmdp>:. python studies/sop/scripts/sop_revenue_race_batch.py --out runs/race --workers 18

Writes <out>/<policy>.jsonl (one line per seed, as sop_revenue_race.py prints them),
<out>/batch.log, <out>/batch_summary.json and, when every policy holds every seed, <out>/SHA256SUMS.
Exit status 0 only when every policy is complete.

For its checks the paths are arguments: --pol, --record, --control, --only and --python.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parents[3]
ADAPTER = pathlib.Path(__file__).resolve().with_name("sop_revenue_race.py")
POLICIES = ROOT / "studies/sop/data/countermeasures/sop_announce_rev_20261207/grid_20261204/pol"
RECORD = ROOT / "studies/sop/data/countermeasures/sop_rev_20261121/honest_pass/race/rev_a0.415_att8_hp5.jsonl"
# the fields of a line before 2026-12-07 that a replay fixes
NINE = ("share", "reveals", "mean_reorg", "max_reorg", "att_final", "hon_final", "att_orphaned", "days", "rule")
CONTROL = "rev_a0.415_att8_hp5_vi"


def lines_of(path: pathlib.Path) -> dict:
    """The lines of a policy's output that parse, by seed (the last one wins)."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                try:
                    row = json.loads(line)
                    out[int(row["seed"])] = row
                except (ValueError, KeyError, TypeError):
                    pass
    return out


def run_policy(name: str, seeds: list, args, log) -> dict:
    """Play the seeds a policy's output lacks, in one process, appending to the output."""
    out = args.out / f"{name}.jsonl"
    todo = [s for s in seeds if s not in lines_of(out)]
    if not todo:
        log(f"{name}: already holds every seed; not replayed")
        return {"policy": name, "status": "kept", "seeds": [], "seconds": 0.0}
    cmd = [args.python, str(ADAPTER), str(args.pol / f"{name}.npz"), "--days", str(args.days),
           "--seeds", *map(str, todo), "--rule", args.rule]
    t0 = time.time()
    with open(out, "a", encoding="utf-8") as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, text=True, env=dict(os.environ), cwd=str(ROOT))
    seconds = round(time.time() - t0, 1)
    have = lines_of(out)
    missing = [s for s in todo if s not in have]
    if r.returncode or missing:
        status = "failed"
        log(f"{name}: FAILED (exit {r.returncode}, {seconds} s, seeds missing {missing}) {r.stderr.strip()[-500:]}")
    else:
        status = "done"
        log(f"{name}: seeds {todo} played in {seconds} s")
    return {"policy": name, "status": status, "seeds": todo, "seconds": seconds, "exit": r.returncode,
            "stderr": r.stderr.strip()[-500:] if status == "failed" else ""}


def control_gate(args, log) -> list:
    """The control policy at the seeds of the published record, alone, before anything else."""
    wanted = [json.loads(line) for line in pathlib.Path(args.record).read_text(encoding="utf-8").split("\n")
              if line.strip()]
    seeds = [int(row["seed"]) for row in wanted][:args.gate_seeds]
    log(f"the control {args.control} first, alone, at seeds {seeds} against {args.record}")
    done = run_policy(args.control, seeds, args, log)
    got = lines_of(args.out / f"{args.control}.jsonl")
    bad = []
    for row in wanted:
        if int(row["seed"]) not in seeds:
            continue
        mine = got.get(int(row["seed"]))
        if mine is None:
            bad.append((row["seed"], "no line"))
        else:
            bad += [(row["seed"], f"{k}: replay {mine[k]!r}, record {row[k]!r}") for k in NINE if mine[k] != row[k]]
    if done["status"] != "done" and done["status"] != "kept" or bad:
        for seed, why in bad[:12]:
            log(f"  seed {seed}: {why}")
        log("STOPPED: the control does not reproduce the published race record; no other policy was started")
        raise SystemExit(3)
    log(f"  the control reproduces the record in the nine fields at seeds {seeds}")
    return wanted


def digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pol", type=pathlib.Path, default=POLICIES, help="the saved policies (*.npz)")
    ap.add_argument("--out", type=pathlib.Path, required=True, help="where the lines go (created)")
    ap.add_argument("--days", type=float, default=2000.0)
    ap.add_argument("--seeds", type=int, nargs="+", default=list(range(1, 10)))
    ap.add_argument("--rule", default="20261120_146")
    ap.add_argument("--workers", type=int, default=18, help="policies replayed at the same time")
    ap.add_argument("--control", default=CONTROL, help="the policy that has to reproduce the record first")
    ap.add_argument("--record", type=pathlib.Path, default=RECORD, help="the published race record of the control")
    ap.add_argument("--gate-seeds", type=int, default=3, help="how many of the record's seeds gate the batch")
    ap.add_argument("--only", nargs="*", default=None, help="these policies alone (the control is still gated)")
    ap.add_argument("--python", default=sys.executable, help="the interpreter that replays")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    log_path = args.out / "batch.log"

    def log(message):
        text = f"{datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')} {message}"
        print(text, flush=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    names = sorted(p.stem for p in args.pol.glob("*.npz"))
    if args.only is not None:
        names = [n for n in names if n in set(args.only) | {args.control}]
    if args.control not in names:
        log(f"STOPPED: the control policy {args.control} is not among {len(names)} policies of {args.pol}")
        return 2
    log(f"{len(names)} policies, seeds {args.seeds}, {args.days} days, rule {args.rule}, {args.workers} at a time")
    control_gate(args, log)
    # the control is in this list too: for the seeds the gate did not cover
    rest = names
    with ThreadPoolExecutor(max_workers=max(1, min(args.workers, len(rest) or 1))) as pool:
        results = [pool.submit(run_policy, n, args.seeds, args, log) for n in rest]
        summary = [r.result() for r in results]
    complete = all(s in lines_of(args.out / f"{n}.jsonl") for n in names for s in args.seeds)
    failed = [s["policy"] for s in summary if s["status"] == "failed"]
    (args.out / "batch_summary.json").write_text(json.dumps({
        "days": args.days, "seeds": args.seeds, "rule": args.rule, "policies": names, "failed": failed,
        "complete": complete, "adapter_sha256": digest(ADAPTER), "run": summary,
        "ended": datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}, indent=1), encoding="utf-8")
    if not complete:
        log(f"NOT COMPLETE: failed {failed}; start the same command again to replay what is missing")
        return 1
    (args.out / "SHA256SUMS").write_text("".join(f"{digest(args.out / (n + '.jsonl'))}  {n}.jsonl\n" for n in names),
                                        encoding="utf-8")
    log(f"DONE: {len(names)} policies, every seed; SHA256SUMS written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
