"""Sequential paired trials. Fixed length, no dropping unsuccessful attempts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

from audit import read
from matrix import render
from report import summarize

HERE = Path(__file__).resolve().parent
ROOT = HERE / "evidence"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def folder(name):
    check(re.fullmatch(r"(series-)?[0-9]{8}-[0-9]{6}-[0-9a-f]{8}", name), "invalid run ID")
    path = ROOT / name
    check(path.resolve() == path, "unsafe run path")
    return path


def capture(rounds, follow=False):
    check(rounds > 0 and rounds % 4 == 0, "choose a positive multiple of four rounds")
    target = folder(time.strftime("series-%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(4))
    target.mkdir()
    index = dict(planned=rounds, runs=[], files={}, sources={})
    for num in range(rounds):
        proc = subprocess.run([sys.executable, "-EBS", HERE / "experiment.py", "--offset", str(num % 4),
                               *(["--follow"] if follow else [])],
                              cwd=HERE, capture_output=True)
        row = json.loads(proc.stdout)
        print(json.dumps(dict(step=num + 1, series=target.name, **row)), flush=True)
        directory = folder(row["run"])
        index["runs"].append(directory.name)
        save(target / "index.json", index)
        check(proc.returncode == 0 and row["accepted"] and row["clean"], "incomplete trial")
        run = read(directory / "run.json")
        if num == 0:
            inputs = [HERE.parent / name for name in run["sha256"]]
            inputs.append(HERE.parent / "g1-01" / "requirements.txt")
            for source in inputs:
                relative = source.relative_to(HERE.parent)
                out = target / "source" / relative
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, out)
                index["sources"][str(relative)] = sha256(out)
        check(all(index["sources"].get(k) == v for k, v in run["sha256"].items()), "source drift")
        for path in directory.rglob("*.json"):
            index["files"][str(path.relative_to(ROOT))] = sha256(path)
        save(target / "index.json", index)
    summary = summarize([folder(name) for name in index["runs"]])
    save(target / "summary.json", summary)
    (target / "METRICS.md").write_text(render(summary), encoding="utf-8", newline="\n")
    return target


def replay(target):
    index = read(target / "index.json")
    check(len(index["runs"]) == index["planned"] and index["planned"] % 4 == 0, "incomplete series")
    for root, files in ((ROOT, index["files"]), (target / "source", index["sources"])):
        for name, expected in files.items():
            path = root / name
            check(path.resolve().is_relative_to(root) and sha256(path) == expected, "digest mismatch")
    directories = [folder(name) for name in index["runs"]]
    for i, directory in enumerate(directories):
        run = read(directory / "run.json")
        check(run["offset"] == i % 4 and run["run"] == directory.name, "order mismatch")
        check(all(index["sources"].get(k) == v for k, v in run["sha256"].items()), "mixed sources")
    summary = summarize(directories)
    check(summary == read(target / "summary.json") and len(summary["orders"]) == 4
          and set(summary["orders"].values()) == {len(directories) * len(summary["by_batch"]) // 4},
          "invalid summary")
    check((target / "METRICS.md").read_text(encoding="utf-8") == render(summary), "changed matrix")
    return dict(verified=True, series=target.name, instances=summary["instances"],
                queries=summary["queries"], files=len(index["files"]), sources=len(index["sources"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--follow", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--rounds", type=int)
    mode.add_argument("--verify")
    args = parser.parse_args()
    ROOT.mkdir(exist_ok=True)
    check(ROOT.resolve() == ROOT, "unsafe evidence path")
    print(json.dumps(replay(folder(args.verify) if args.verify else capture(args.rounds, args.follow))))
