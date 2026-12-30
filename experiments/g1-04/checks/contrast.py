"""Independent, offline-only audit. Uses raw responses, no imports from the lab."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1] / "evidence"
FIELDS = ("project", "worktree")
MODES = ("joint", "strict", "links")
EXTRA = ("plain_swap", "noisy_cross", "nested_cross")


def require(condition):
    if not condition:
        raise ValueError("evidence mismatch")


def read(folder, name):
    return json.loads((folder / name).read_bytes())


def identity(row):
    return row["pid"], row["created_ft"]


def guess(row, key, policy):
    fact = row["fields"][key]
    if policy == "single" and fact["status"] == "candidate" and len(fact["values"]) == 1:
        return fact["values"][0]
    if policy == "unguarded" and row["fields"]["entry"]["reason"] == "absolute_argv":
        entry = row["contexts"]["entry"]
        if key == "project" and len(entry["projects"]) == 1:
            return entry["projects"][0]
        if key == "worktree" and key in entry:
            return entry[key]
    if fact["status"] == "confirmed":
        value, = fact["values"]
        return value


def measure(name):
    require(re.fullmatch(r"series-\d{8}-\d{6}-[0-9a-f]{8}", name))
    series = ROOT / name
    index = read(series, "index.json")
    summary = read(series, "summary.json")
    rounds = index["planned"]
    require(len(set(index["runs"])) == rounds and rounds > 0)
    policies = (*MODES, "single", "unguarded")
    out = {group: {policy: {key: Counter(valid=0, confirmed=0, correct=0, wrong=0, negative=0,
                                         false_positive=0, added_correct=0, lost_correct=0)
                           for key in FIELDS} for policy in policies}
           for group in ("original", "challenge")}
    seen = set()
    for run_id in index["runs"]:
        require(re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", run_id))
        folder = ROOT / run_id
        log, targets = read(folder, "run.json"), read(folder, "truth.json")
        require(log["accepted"] and log["clean"] and len(targets) == 54)
        rows = {mode: {} for mode in MODES}
        for query in log["queries"]:
            path = folder / query["raw"]
            require(path.resolve().parent == folder / "raw")
            data = path.read_bytes()
            require(hashlib.sha256(data).hexdigest() == query["stdout_sha256"])
            packet = json.loads(data)
            require(len(packet["rows"]) == 6 and packet["mode"] == query["mode"])
            table = rows[packet["mode"]]
            for row in packet["rows"]:
                require(identity(row) not in table)
                table[identity(row)] = row
        for target in targets:
            k = identity(target)
            require(k not in seen and target["verified"])
            seen.add(k)
            cohort = "challenge" if target["case"] in EXTRA else "original"
            for key in FIELDS:
                truth = target["expected"][key]
                old = guess(rows["joint"][k], key, "joint")
                for policy in policies:
                    row = rows[policy if policy in MODES else "joint"][k]
                    value = guess(row, key, policy)
                    counts = out[cohort][policy][key]
                    if truth is None:
                        counts["negative"] += 1
                        counts["false_positive"] += value is not None
                        continue
                    counts["valid"] += 1
                    counts["added_correct"] += old != truth and value == truth
                    counts["lost_correct"] += old == truth and value != truth
                    if value is not None:
                        counts["confirmed"] += 1
                        counts["correct" if value == truth else "wrong"] += 1
                        if value != truth:
                            counts["wrong_" + target["case"]] += 1
    for cohort, modes in out.items():
        for policy, fields in modes.items():
            for key, counts in fields.items():
                if policy in MODES:
                    recorded = summary[cohort][policy][key]
                    require(all(counts[f] == recorded[f] for f in
                                ("correct", "wrong", "valid", "confirmed", "false_positive")))
    return dict(rounds=rounds, **out)


if __name__ == "__main__":
    print(json.dumps(measure(sys.argv[1]), indent=2))
