"""Independent fault injection on copies. No process IDs here are used for OS calls."""
import argparse
import copy
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "evidence"


def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def check(condition):
    if not condition:
        raise ValueError("control result did not match its independently specified outcome")


def exercise(truth, events, dest):
    # Pick the first two non-overlapping, individually evidenced restart lifetimes.
    def matches(e, item):
        return e.get("pid") == item["pid"] and e["born"] == item["created_ft"]

    selected = []
    for item in truth:
        if item["scenario"] != "restart":
            continue
        ops = {e["op"] for e in events if matches(e, item)}
        if ops & {"wait", "stop"} and ops & {"sample", "start"}:
            selected.append(item)
        if len(selected) == 2:
            break
    check(len(selected) == 2 and selected[0]["exited_ft"] < selected[1]["created_ft"])
    pid = selected[0]["pid"]
    pair = [dict(pid=pid, created_ft=t["created_ft"], exited_ft=t["exited_ft"], code=t["code"],
                 scenario="replay") for t in selected]
    first, second = [[dict(e, pid=pid) for e in events if matches(e, t)] for t in selected]
    # The delayed old stop arrives after the first evidence for the new generation.
    later = min(e["at"] for e in second if e["op"] in ("sample", "start")) + 1
    for event in first:
        if event["op"] in ("stop", "wait"):
            event["at"] = max(event["at"], later)
    summary = {}

    def run(name, export=None, drop=(), targets=pair):
        folder = dest / name
        folder.mkdir()
        if export is None:
            stream = [dict(op="open", at=events[0]["at"])]
            stream += sorted([e for e in first if e not in drop] + second, key=lambda e: e["at"])
            if drop:
                stream.append(dict(op="loss", since=min(e["at"] for e in drop),
                                   at=max(e["at"] for e in drop) + 1, count=len(drop)))
            stream.append(dict(op="close", at=events[-1]["at"]))
            stream_path = folder / "stream.jsonl"
            stream_path.write_text("".join(json.dumps(e) + "\n" for e in stream), encoding="utf-8")
            raw = subprocess.check_output([sys.executable, "-IBS", str(HERE / "query.py"),
                                           str(stream_path)])
            (folder / "candidate.json").write_bytes(raw)
            export = json.loads(raw)
        else:
            save(folder / "candidate.json", export)
        save(folder / "truth.json", targets)
        scored = subprocess.run([sys.executable, "-IBS", str(HERE / "score.py"),
                                 str(folder / "truth.json"), str(folder / "candidate.json")],
                                capture_output=True)
        (folder / "score.json").write_bytes(scored.stdout)
        report = json.loads(scored.stdout)
        check(scored.returncode == (0 if name == "reuse" else 1))
        summary[name] = dict(complete=report["complete"], exit_code=scored.returncode, **report["total"])
        return export

    original = run("reuse")
    damaged = run("drop_exit", drop=[e for e in first if e["op"] in ("stop", "wait")])
    check(damaged["instances"][0]["exit_ft"] is None and damaged["gaps"])
    run("drop_lifetime", drop=first)
    splice = copy.deepcopy(original)
    for field in ("exit_ft", "exit_seen_ft", "exit_code"):
        splice["instances"][0][field] = splice["instances"][1][field]
    run("splice", splice)
    duplicate = copy.deepcopy(original)
    duplicate["instances"].append(duplicate["instances"][1])
    run("duplicate", duplicate)
    run("empty", original, targets=[])
    check(summary["reuse"]["correct"] == summary["reuse"]["exits"] == 2)
    check(summary["drop_exit"]["exits"] == 1 and summary["drop_lifetime"]["missing"] == 1)
    check(summary["splice"]["wrong"] == 1 and summary["duplicate"]["duplicates"] == 1)
    check(all(summary["empty"][k] is None for k in ("coverage", "accuracy", "wrong_link")))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    args = parser.parse_args()
    check(re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{10}", args.run))
    source = EVIDENCE / args.run
    check(source.resolve() == source and json.loads((source / "run.json").read_bytes())["clean"])
    directory = EVIDENCE / ("controls-" + secrets.token_hex(6))
    directory.mkdir()
    cases = exercise(json.loads((source / "truth.json").read_bytes()),
                     [json.loads(line) for line in (source / "stream.jsonl").read_bytes().splitlines()],
                     directory)
    save(directory / "index.json", dict(source=args.run, replay=True, cases=cases))
    print(json.dumps(dict(controls=directory.name, source=args.run, checks=len(cases))))
