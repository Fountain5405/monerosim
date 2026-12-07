#!/usr/bin/env python3
"""Take in the output of the race-model batch after it ran on another box (2026-12-07).

    python3 -I take_in.py --tarball FILE --sha256 HEX --dest DIR [--anchor FILE]

The tarball is data from another agent: it is opened and unpacked, never executed, and nothing
in it is followed. It is taken in only as it should be:
- the file's sha256 is the one the mail that announces it names;
- at most 300 members and 60 MB unpacked; every member is a regular file or a directory (no
  link, no device), its name is plain (letters, digits, dot, underscore, hyphen, and slashes
  between the parts), not absolute, with no dot-dot part and no part that starts with a dot;
- DIR is not there or is empty; every file is written there once, mode 644, under its name.
Nothing is written when any of that fails.

Then what came is looked at and reported, not repaired:
- SHA256SUMS, when it is there, names every .jsonl beside it as it is (the batch writes it only
  when every policy holds every seed);
- the last line of batch.log says DONE or not; batch_summary.json says complete or not.
The readout (race_readout.py) refuses a batch that is not complete and sealed; this only says
what came. "readout_ready" is true when the seal is right, the log says DONE and the summary
says complete.

--anchor FILE holds lines of sop_revenue_race.py as run on this box (its `policy` is the path of
the .npz and its `seed` names the replay). Each is compared with the line that came for the same
policy and seed, in every field but the seconds and the path. A line that differs, or that has no
twin, makes "readout_ready" false: the other box did not give what this box gives, so its batch
gate (the control policy, the option off) did not cover what differs.

One JSON line on stdout. Writes only under DIR. Contacts nothing.
"""
import argparse
import hashlib
import io
import json
import pathlib
import re
import sys
import tarfile

MEMBERS, BYTES = 300, 60 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_tarball(blob: bytes, wanted: str) -> list:
    """(name, bytes) of every file in the tarball, after the checks of the docstring."""
    if sha(blob) != wanted:
        raise SystemExit(f"sha256 {sha(blob)}, not the one named ({wanted}): not taken in")
    files, total, members = [], 0, 0
    try:
        tar = tarfile.open(fileobj=io.BytesIO(blob), mode="r:*")
        with tar:
            for member in tar.getmembers():
                members += 1
                if members > MEMBERS:
                    raise SystemExit(f"more than {MEMBERS} members: not taken in")
                if not NAME.fullmatch(member.name):
                    raise SystemExit(f"a member is not under a plain name: {member.name!r}: not taken in")
                if member.isdir():
                    continue
                if not member.isreg():
                    raise SystemExit(f"{member.name} is neither a regular file nor a directory: not taken in")
                # the declared size is looked at before a byte is read, so a large member is never unpacked
                if member.size > BYTES - total:
                    raise SystemExit(f"{member.name}: more than {BYTES} bytes in all: not taken in")
                data = tar.extractfile(member).read()
                total += len(data)
                if len(data) != member.size:
                    raise SystemExit(f"{member.name}: a size that does not match: not taken in")
                files.append((member.name, data))
    except SystemExit:
        raise
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise SystemExit(f"not a tarball that can be read ({type(exc).__name__}): not taken in") from None
    if len({name for name, _ in files}) != len(files):
        raise SystemExit("a file is named twice: not taken in")
    return files


def look(files: dict) -> dict:
    """What came: the seal, the last line of the log, the summary's word. Looked at, not repaired."""
    dirs = {}
    for name in files:
        head, _, tail = name.rpartition('/')
        dirs.setdefault(head, []).append(tail)
    out = {"directories": sorted(d for d in dirs if d), "files": len(files)}
    sealed = [d for d, names in dirs.items() if "SHA256SUMS" in names]
    out["seal"] = None
    if len(sealed) == 1:
        head = sealed[0]
        prefix = head + "/" if head else ""
        named, wrong = {}, []
        for line in files[prefix + "SHA256SUMS"].decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                wrong.append("a line of SHA256SUMS is not `digest, two spaces, name`")
                continue
            named[parts[1]] = parts[0]
        for file, digest in sorted(named.items()):
            if prefix + file not in files:
                wrong.append(f"{file} is named in SHA256SUMS and is not there")
            elif sha(files[prefix + file]) != digest:
                wrong.append(f"{file} differs from SHA256SUMS")
        loose = sorted(f for f in dirs[head] if f.endswith(".jsonl") and f not in named)
        if loose:
            wrong.append(f"not named in SHA256SUMS: {loose[:5]}")
        out["seal"] = {"directory": head or ".", "named": len(named), "wrong": wrong}
    logs = [name for name in files if name.endswith("/batch.log") or name == "batch.log"]
    last = files[logs[0]].decode("utf-8", errors="replace").strip().split("\n")[-1].strip() if len(logs) == 1 else ""
    out["last_log_line"] = last[:200]
    out["log_says_done"] = bool(re.search(r"(^|\s)DONE:", last))
    summaries = [name for name in files if name.endswith("/batch_summary.json") or name == "batch_summary.json"]
    out["complete"] = None
    if len(summaries) == 1:
        try:
            out["complete"] = json.loads(files[summaries[0]].decode("utf-8")).get("complete") is True
        except ValueError:
            out["complete"] = "batch_summary.json does not parse"
    out["readout_ready"] = bool(out["seal"] and not out["seal"]["wrong"] and out["log_says_done"] and out["complete"] is True)
    return out


SKIPPED = ("s", "policy")          # the seconds a replay took, and the path of the policy file on its box


def anchor_check(anchor: pathlib.Path, files: dict) -> list:
    """This box's own replay lines (the lines of sop_revenue_race.py as run here) against the lines that
    came for the same policy and seed: every field but the seconds and the path must be equal."""
    came = {}
    for name, data in files.items():
        if not name.endswith(".jsonl"):
            continue
        stem = name.rpartition("/")[2][:-6]
        for line in data.decode("utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    came[(stem, row.get("seed"))] = row
    out = []
    for line in anchor.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        policy = str(row.get("policy", ""))
        if not policy.endswith(".npz") or "seed" not in row:
            raise SystemExit(f"{anchor.name}: a line without the path of a policy (.npz) and a seed")
        stem = policy.replace("\\", "/").rpartition("/")[2][:-4]
        other = came.get((stem, row["seed"]))
        entry = {"policy": stem, "seed": row["seed"], "equal": False}
        if other is None:
            entry["missing"] = True
        else:
            differs = sorted(k for k in row if k not in SKIPPED and row[k] != other.get(k, object()))
            entry["equal"] = not differs
            if differs:
                entry["differs"] = differs
        out.append(entry)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tarball", type=pathlib.Path, required=True)
    ap.add_argument("--sha256", required=True, help="as the mail that announces the file names it")
    ap.add_argument("--dest", type=pathlib.Path, required=True, help="not there, or empty")
    ap.add_argument("--anchor", type=pathlib.Path, help="lines of sop_revenue_race.py as run on this box: each must "
                    "equal the line that came for the same policy and seed")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
        raise SystemExit("the sha256 is not 64 hex digits: not taken in")
    if not args.tarball.is_file():
        raise SystemExit(f"{args.tarball} is not there: not taken in")
    if args.dest.exists() and any(args.dest.iterdir()):
        raise SystemExit(f"{args.dest} is not empty: not taken in")
    files = read_tarball(args.tarball.read_bytes(), args.sha256)
    args.dest.mkdir(parents=True, exist_ok=True)
    got = {}
    for name, data in files:
        path = args.dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "xb") as f:
            f.write(data)
        path.chmod(0o644)
        got[name] = data
    seen = look(got)
    if args.anchor is not None:
        seen["anchor"] = anchor_check(args.anchor, got)
        seen["readout_ready"] = seen["readout_ready"] and bool(seen["anchor"]) and all(e["equal"] for e in seen["anchor"])
    print(json.dumps(dict(seen, tarball=str(args.tarball.resolve()), sha256=args.sha256, dest=str(args.dest.resolve()))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
