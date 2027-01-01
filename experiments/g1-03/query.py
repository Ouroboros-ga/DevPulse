"""Read one public observation on stdin. FILETIME values are integers, in 100 ns ticks."""
import argparse
import json
import sys
from collections import Counter, defaultdict


def identity(row):
    return [row["pid"], row["created"]]


def query(stream, pid, created):
    by_pid = defaultdict(list)
    sequences = Counter()
    keys = Counter()
    for r in stream["rows"]:
        by_pid[r["pid"]].append(r)
        sequences[r["seq"]] += 1
        keys[tuple(identity(r))] += 1
    pause, resume = stream["pause"], stream["resume"]

    def valid(r):
        birth, first, last, pending, end, seen = (
            r[k] for k in ("created", "first", "last", "pending", "ended", "seen"))
        return (r["seq"] > 0 and sequences[r["seq"]] == keys[tuple(identity(r))] == 1
                and 0 < birth <= first <= last <= stream["at"]
                and first >= stream["start"] and (not pending or first <= pending <= stream["at"])
                and not any(pause <= t < resume for t in (first, last, pending, seen) if t)
                and ((not end and not seen and (not r["current"] or pending >= last))
                     or (not r["current"] and birth <= end <= seen <= stream["at"]
                         and last <= seen and not (pause <= end < resume))))

    def node(r):
        return dict(key=identity(r), first=r["first"], last=r["last"],
                    origin=("preexisting" if r["created"] < stream["start"] else
                            "gap" if pause <= r["created"] < resume else "window"),
                    state="exited" if r["ended"] else "observed" if r["current"] else "lost",
                    exit_ft=r["ended"] or None, exit_seen_ft=r["seen"] or None)

    nodes, edges = [], []
    result = dict(nodes=nodes, edges=edges, source=None, action=None,
                  gap=[pause, resume] if resume else None)

    def stop(reason):
        result["stop"] = dict(depth=len(edges)+1, reason=reason)
        if edges:
            result["source"] = dict(candidate=nodes[-1]["key"], basis="furthest_observed")
        return result

    candidates = [r for r in by_pid[pid] if r["created"] == created]
    if not candidates:
        return stop("unavailable" if pid in stream["unavailable"] else "target_missing")
    if len(candidates) != 1 or not valid(candidates[0]):
        return stop("conflict")
    child = candidates[0]
    nodes.append(node(child))
    visited = {tuple(identity(child))}
    while len(edges) < 32:
        parent_pid = child["parent"]
        if not parent_pid:
            return stop("no_parent")
        rows = by_pid[parent_pid]
        if not rows:
            if parent_pid in stream["unavailable"]:
                return stop("unavailable")
            return stop({"gap": "gap", "preexisting": "before_window"}.get(
                nodes[-1]["origin"], "missing"))
        if any(not valid(r) for r in rows):
            return stop("conflict")
        if parent_pid == child["pid"] or any(tuple(identity(r)) in visited for r in rows):
            return stop("cycle")
        possible = [r for r in rows if r["created"] < child["created"]
                    and r["seq"] < child["seq"]
                    and (not r["ended"] or r["ended"] > child["created"])]
        if not possible:
            return stop("time_or_sequence")
        if len(possible) != 1:
            return stop("ambiguous")
        parent = possible[0]
        # Last positive snapshot is NOT a lower bound on lifetime. Prefer the final handle time over an earlier unsignaled wait.
        if (parent["ended"] or parent["pending"]) <= child["created"]:
            return stop("lifetime_unknown")
        edges.append(dict(child=identity(child), parent=identity(parent),
                          kind="direct" if not edges else "ancestor",
                          proof="exit" if parent["ended"] else "pending_wait",
                          relation="inherited_parent"))
        child = parent
        visited.add(tuple(identity(child)))
        nodes.append(node(child))
    return stop("limit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pid", type=int)
    parser.add_argument("created", type=int)
    args = parser.parse_args()
    print(json.dumps(query(json.load(sys.stdin), args.pid, args.created)))
