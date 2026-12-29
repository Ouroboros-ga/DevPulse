"""Offline G1-01 comparison. The only inputs are two JSON arrays."""
import json
from pathlib import Path
import sys


FIELDS = ("protocol", "address", "pid", "created_ms", "exe", "cwd", "worktree")
ABSTAIN = ("candidate", "unknown", "not_applicable")


def invalid_reason(target):
    for key in ("pid", "created_ms", "port"):
        if type(target.get(key)) is not int or target[key] <= 0:
            return f"invalid {key}"
    if (target["port"] > 65535 or target.get("address") != "127.0.0.1"
            or target.get("protocol") != "tcp4"):
        return "invalid loopback endpoint"
    for key in ("exe", "cwd", "worktree", "service_id"):
        if not isinstance(target.get(key), str) or not target[key].strip():
            return f"missing {key}"
    if target["service_id"] != target.get("received_id"):
        return "service ID was not verified by client"


def compare(truth, rows):
    for group in (truth, rows):
        if not isinstance(group, list) or not all(isinstance(o, dict) for o in group):
            raise ValueError("expected an array of objects")
    if len(truth) > 2:
        raise ValueError("at most two truth slots")
    owners = {}
    for row in rows:
        if type(row.get("port")) is not int or not 1 <= row["port"] <= 65535:
            raise ValueError("invalid observation port")
        if row.get("verdict") not in ("confirmed", *ABSTAIN):
            raise ValueError("invalid or absent verdict")
        if (row["verdict"] == "confirmed" and type(row.get("pid")) is int
                and type(row.get("created_ms")) is int):
            owners.setdefault((row["pid"], row["created_ms"]), set()).add(row["port"])
    details = []
    collision = len(truth) == 2 and any(
        truth[0].get(k) is not None and truth[0].get(k) == truth[1].get(k)
        for k in ("pid", "port", "worktree", "service_id"))
    for slot in range(2):
        if slot >= len(truth):
            details.append(dict(slot=slot, status="no_truth", reason="no recorded target"))
            continue
        target = truth[slot]
        reason = "two distinct targets required" if collision else invalid_reason(target)
        if reason:
            details.append(dict(slot=slot, status="no_truth", reason=reason))
            continue
        port = target["port"]
        matches = [item for item in rows if item["port"] == port]
        if not matches:
            details.append(dict(port=port, status="missing", reason="no observation for port"))
            continue
        if len(matches) > 1:
            details.append(dict(port=port, status="duplicate", observations=len(matches),
                                reason="multiple rows for one port; none counted"))
            continue
        row = matches[0]
        if row.get("verdict") in ABSTAIN:
            details.append(dict(port=port, status=row["verdict"], reason="not confirmed"))
            continue
        diff = {key: dict(expected=target[key], actual=row.get(key))
                for key in FIELDS if target[key] != row.get(key)}
        details.append(dict(port=port, status="wrong" if diff else "correct", diff=diff))

    counts = {key: sum(d["status"] == key for d in details)
              for key in ("correct", "wrong", "missing", "duplicate", "no_truth", *ABSTAIN)}
    total = 2 - counts["no_truth"]
    confirmed = counts["correct"] + counts["wrong"]
    undefined = {}
    if not total:
        undefined.update(coverage="no valid truth", wrong_link="no valid truth")
    if not confirmed:
        undefined["accuracy"] = "no confirmations with valid truth"
    ports = {t["port"] for t in truth if type(t.get("port")) is int}
    unexpected = sorted({row["port"] for row in rows} - ports)
    repeated = [sorted(group) for group in owners.values() if len(group) > 1]
    return dict(passed=counts["correct"] == 2 and not unexpected and not repeated,
                details=details, repeated_instances=repeated,
                unexpected_ports=unexpected, undefined=undefined,
                counts=dict(valid_truth=total, confirmed=confirmed, **counts),
                rates=dict(accuracy=counts["correct"] / confirmed if confirmed else None,
                           coverage=confirmed / total if total else None,
                           wrong_link=counts["wrong"] / total if total else None))


if __name__ == "__main__":
    try:
        truth_file, export_file = sys.argv[1:]
        report = compare(json.loads(Path(truth_file).read_bytes()),
                         json.loads(Path(export_file).read_bytes()))
    except (ValueError, OSError) as error:
        print(json.dumps(dict(passed=False, error=str(error))))
        sys.exit(2)
    print(json.dumps(report))
    sys.exit(0 if report["passed"] else 1)
