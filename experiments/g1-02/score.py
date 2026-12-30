"""Independent comparison. Inputs are a controller export and a public history query."""
from collections import Counter

BUCKETS = ("<10", "10-100", "100-1000", "1000-10000", "10000+")
ABSTAIN = ("candidate", "unknown", "not_applicable")


def bucket(duration_ft):
    return BUCKETS[sum(duration_ft >= ms * 10000 for ms in (10, 100, 1000, 10000))]


def summarize(details):
    counts = Counter(d["status"] for d in details)
    total = len(details) - counts["no_truth"]
    confirmed = counts["correct"] + counts["wrong"]
    starts = sum(bool(d.get("start")) for d in details)
    exits = sum(bool(d.get("exit")) for d in details)
    undefined = {}
    if not total:
        for field in ("coverage", "wrong_link", "start_rate", "exit_rate"):
            undefined[field] = "no valid truth"
    if not confirmed:
        undefined["accuracy"] = "no confirmations"
    return dict(valid_truth=total, confirmed=confirmed, starts=starts, exits=exits,
                **{s: counts[s] for s in ("correct", "wrong", "missing", "no_truth",
                                          "duplicate", *ABSTAIN)},
                duplicates=sum(d.get("duplicates", 0) for d in details),
                accuracy=counts["correct"] / confirmed if confirmed else None,
                coverage=confirmed / total if total else None,
                wrong_link=counts["wrong"] / total if total else None,
                start_rate=starts / total if total else None,
                exit_rate=exits / total if total else None, undefined=undefined)


def differences(item, row, output):
    diff = {}
    begin, end = output["begin_ft"], output["end_ft"]
    born, died = item["created_ft"], item["exited_ft"]

    def paused(t):
        return any(g["reason"] == "pause" and g["begin_ft"] <= t < g["end_ft"]
                   for g in output["gaps"])

    origin = "in_window"
    if born < begin:
        origin = "preexisting"
    elif any(g["begin_ft"] <= born < g["end_ft"] for g in output["gaps"]):
        origin = "gap"
    if origin != row.get("origin"):
        diff["origin"] = [origin, row.get("origin")]
    first, last = row["first_ft"], row["last_ft"]
    if first is None and (last is not None or row["exit_ft"] is None or row["start_event"]):
        diff["first_ft"] = ["positive observation required", None]
    for key in ("first_ft", "last_ft", "exit_seen_ft"):
        t = row[key]
        if t is not None and (not max(begin, born) <= t < end or paused(t)):
            diff[key] = ["inside active window", t]
    if first is not None and (last is None or last < first):
        diff["last_ft"] = ["at or after first observation", last]
    if row["exit_ft"] is not None:
        for key, expected in [("exit_ft", died), ("exit_code", item["code"])]:
            if row[key] != expected:
                diff[key] = [expected, row[key]]
        if row["exit_seen_ft"] is None or row["exit_seen_ft"] < died or paused(died):
            diff["exit_seen_ft"] = ["valid exit evidence", row["exit_seen_ft"]]
    elif row["exit_seen_ft"] is not None or row["exit_code"] is not None:
        diff["exit_ft"] = ["exit evidence required", None]
    return diff


def controller_valid(item):
    # Replay fixtures can carry just a literal identity, times and code. Once
    # launch evidence is present the whole handle/challenge chain is required.
    if item.keys() & {"request_ft", "returned_ft", "ready_ft", "waited_ft"}:
        timeline = [item.get(k) for k in ("request_ft", "created_ft", "returned_ft", "ready_ft", "waited_ft")]
        if (not all(type(t) is int and t > 0 for t in timeline) or sorted(timeline) != timeline or
                type(item.get("exited_ft")) is not int or item["exited_ft"] > timeline[-1]):
            return False
    if not item.keys() & {"launched", "challenge", "response", "requested_code",
                          "request_ft", "final_created_ft", "exe"}:
        return True
    return (item.get("launched") is True and type(item.get("challenge")) is int
            and item.get("response") == item["challenge"]
            and item.get("created_ft") == item.get("final_created_ft")
            and item.get("code") == item.get("requested_code"))


def compare(truth, output):
    rows = output["instances"]
    details = []
    used = set()
    pids = Counter(t.get("pid") for t in truth)
    signal_pids = {s["pid"] for s in output.get("signals", [])}
    keys = Counter((t.get("pid"), t.get("created_ft")) for t in truth)
    for item in truth:
        d = dict(scenario=item.get("scenario", "invalid"), status="no_truth", bucket=None)
        details.append(d)
        if (not controller_valid(item) or not all(type(item.get(k)) is int and item[k] > 0
                    for k in ("pid", "created_ft", "exited_ft"))
                or type(item.get("code")) is not int
                or item["exited_ft"] <= item["created_ft"]
                or keys[item["pid"], item["created_ft"]] != 1):
            continue
        pid, born, end = item["pid"], item["created_ft"], item["exited_ft"]
        d.update(pid=pid, created_ft=born, bucket=bucket(end - born), lifetime_ms=(end - born) / 10000)
        matches = [i for i, r in enumerate(rows) if r["pid"] == pid
                   and (r.get("created_ft") == born or pids[pid] == 1)]
        used.update(matches)
        if not matches:
            d.update(status="unknown" if pid in signal_pids and pids[pid] == 1 else "missing")
            continue
        if len(matches) > 1:
            d.update(status="duplicate", duplicates=len(matches) - 1)
            continue
        row = rows[matches[0]]
        if row["verdict"] in ABSTAIN:
            d.update(status=row["verdict"])
            continue
        if row["verdict"] != "confirmed":
            raise ValueError("invalid verdict")
        if row.get("created_ft") != born:
            d.update(status="wrong", diff=dict(created_ft=[born, row.get("created_ft")]))
            continue
        diff = differences(item, row, output)
        if diff:
            d.update(status="wrong", diff=diff)
            continue
        first = row["first_ft"]
        exited = row["exit_ft"] == end and row["exit_code"] == item["code"]
        d.update(status="correct", start=first is not None, exit=exited,
                 discovery_ms=(first - born) / 10000 if first is not None else None,
                 exit_delay_ms=(row["exit_seen_ft"] - end) / 10000 if exited else None)
    total = summarize(details)
    unexpected = sorted(set(range(len(rows))) - used)
    unresolved = output.get("unlinked", 0)
    if type(unresolved) is not int or unresolved < len(output.get("signals", [])):
        raise ValueError("invalid unlinked count")
    complete = (bool(details) and not unexpected and not unresolved
                and total["starts"] == total["exits"] == len(truth))
    result = dict(complete=complete, details=details, total=total, unexpected=unexpected,
                  scenarios={s: summarize([d for d in details if d["scenario"] == s])
                             for s in sorted({d["scenario"] for d in details})},
                  buckets={b: summarize([d for d in details if d["bucket"] == b]) for b in BUCKETS})
    if unresolved:
        result["unlinked_events"] = unresolved
    return result


if __name__ == "__main__":
    import json
    from pathlib import Path
    import sys

    try:
        truth_file, candidate_file = sys.argv[1:]
        report = compare(json.loads(Path(truth_file).read_bytes()),
                         json.loads(Path(candidate_file).read_bytes()))
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        print(json.dumps(dict(complete=False, error="invalid evidence")))
        sys.exit(2)
    print(json.dumps(report))
    sys.exit(0 if report["complete"] else 1)
