"""G1-04 offline scorer. Only input is a truth document and a public CLI response."""
from collections import Counter
import json
from pathlib import Path
import sys

FIELDS = ("cwd", "entry", "project", "repo", "worktree", "branch", "loaded")


def identity(row):
    return row["pid"], row["created_ft"]


def metrics(results):
    counts = {key: sum(r["status"] == key for r in results)
              for key in ("correct", "wrong", "candidate", "unknown", "not_applicable",
                          "no_truth", "duplicate", "missing", "inapplicable_truth")}
    negatives = Counter(r["reported"] for r in results if r["status"] == "inapplicable_truth")
    counts.update(false_positive=negatives["confirmed"], negative_missing=negatives["missing"],
                  negative_duplicate=negatives["duplicate"])
    hits = sum(r["status"] == "candidate" and r["expected"] in r["values"] for r in results)
    total = len(results) - counts["no_truth"] - counts["inapplicable_truth"]
    confirms = counts["correct"] + counts["wrong"]
    undefined = {} if confirms else {"accuracy": "no confirmations"}
    if not total:
        undefined.update(coverage="no valid truth", wrong_link="no valid truth")
    return dict(**counts, valid=total, confirmed=confirms, undefined=undefined, candidate_hits=hits,
                rates=dict(accuracy=counts["correct"] / confirms if confirms else None,
                           coverage=confirms / total if total else None,
                           wrong_link=counts["wrong"] / total if total else None))


def check_reverse(truth, export):
    requested = Counter()
    for row in export["rows"]:
        tree = row["fields"].get("worktree", {})
        if tree.get("status") in ("confirmed", "candidate"):
            for value in tree["values"]:
                requested[(*identity(row), value, tree["status"])] += 1
    actual = Counter((*identity(ref), ref["worktree"], ref["status"]) for ref in export["reverse"])
    correct = {(*identity(t), t["expected"].get("worktree")) for t in truth if t.get("verified")}
    hits = Counter(status for pid, stamp, tree, status in actual if (pid, stamp, tree) in correct)
    refs = Counter(ref["status"] for ref in export["reverse"])
    return dict(missing=list((requested - actual).elements()), extra=list((actual - requested).elements()),
                confirmed_refs=refs["confirmed"], candidate_refs=refs["candidate"],
                confirmed_hits=hits["confirmed"], candidate_hits=hits["candidate"])


def compare(truth, export):
    for row in export["rows"]:
        for key, fact in row["fields"].items():
            status, values = fact["status"], fact["values"]
            if (key not in FIELDS or status not in ("confirmed", "candidate", "unknown", "not_applicable")
                    or not isinstance(values, list) or not all(isinstance(s, str) and s for s in values)
                    or len(values) != len(set(values))
                    or bool(values) != (status in ("confirmed", "candidate"))
                    or status == "confirmed" and len(values) != 1):
                raise ValueError("invalid claim")
    details = []
    for target in truth or export["rows"]:
        if (target.get("verified") is not True
                or sum(identity(r) == identity(target) for r in truth) != 1
                or any(type(n) is not int or n <= 0 for n in identity(target))):
            details.append(dict(pid=target["pid"], created_ft=target["created_ft"],
                                case="invalid", runtime="unknown",
                                fields={k: dict(status="no_truth") for k in FIELDS}))
            continue
        rows = [r for r in export["rows"] if identity(r) == identity(target)]
        fields = {}
        for field in FIELDS:
            expected = target["expected"].get(field, "")
            if expected is not None and (not isinstance(expected, str) or not expected.strip()):
                fields[field] = dict(status="no_truth", reason="missing ground truth")
                continue
            if expected is None:
                fact = rows[0]["fields"].get(field, {}) if len(rows) == 1 else {}
                fields[field] = dict(expected=None, status="inapplicable_truth",
                                     reported="duplicate" if len(rows) > 1 else fact.get("status", "missing"),
                                     values=fact.get("values", []))
                continue
            if len(rows) != 1 or field not in rows[0]["fields"]:
                fields[field] = dict(expected=expected, values=[],
                                     status="duplicate" if len(rows) > 1 else "missing")
                continue
            row = rows[0]
            values = row["fields"][field]["values"]
            status = row["fields"][field]["status"]
            if status == "confirmed":
                status = "correct" if values == [expected] else "wrong"
            fields[field] = dict(expected=expected, values=values, status=status)
            if field == "branch" and status == "correct" and fields["worktree"]["status"] != "correct":
                fields[field].update(status="wrong", reason="tree not confirmed correctly")
        details.append(dict(pid=target["pid"], created_ft=target["created_ft"],
                            case=target["case"], runtime=target["runtime"], fields=fields))
    totals = {name: metrics([d["fields"][name] for d in details]) for name in FIELDS}
    unexpected = sorted(set(map(identity, export["rows"])) - set(map(identity, truth)))
    passed = bool(truth) and not unexpected and all(
        not (m["false_positive"] or m["negative_missing"] or m["negative_duplicate"])
        and m["correct"] + m["inapplicable_truth"] == len(truth)
        for m in totals.values())
    reverse = check_reverse(truth, export)
    return dict(passed=passed and not reverse["extra"] and not reverse["missing"],
                metrics=totals, details=details, unexpected=unexpected, reverse=reverse)


if __name__ == "__main__":
    try:
        result = compare(*(json.loads(Path(name).read_bytes()) for name in sys.argv[1:]))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps(dict(passed=False, error=type(exc).__name__)))
        sys.exit(2)
    print(json.dumps(result))
    sys.exit(0 if result["passed"] else 1)
