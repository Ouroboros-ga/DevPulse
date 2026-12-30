"""Produce aggregate counters only. Local evidence remains outside the public report."""
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median
import sys

from audit import CASES, MODES, EXTRA, FOLLOW_MODES, read, verify
from score import FIELDS, identity, metrics

COUNTERS = ("cpu_ms", "elapsed_ms", "rss_bytes", "sample_peak_bytes", "write_bytes")


def distribution(values):
    series = sorted(values)
    return dict(median=median(series), p95=series[math.ceil(.95 * len(series)) - 1],
                min=series[0], max=series[-1])


def costs(groups, modes=MODES):
    result = {}
    for mode in ("baseline", *modes):
        windows = [batch[mode] for batch, _ in groups]
        data = dict(count=len(windows))
        data["whole"] = {k: distribution(w[k] for w in windows) for k in COUNTERS}
        if mode != "baseline":
            data["delta"] = {k: distribution(b[mode][k] - b["baseline"][k] for b, _ in groups)
                             for k in COUNTERS}
            children = [queries[b[mode]["query"]]["cost"] for b, queries in groups]
            data["child"] = {k: distribution(c[k] for c in children)
                             for k in (*COUNTERS[:3], "peak_bytes", "write_bytes")}
            data["samples"] = distribution(len(c["samples"]) for c in children)
        result[mode] = data
    return result


def summarize(directories):
    follow = read(directories[0] / "run.json").get("follow", False)
    modes = FOLLOW_MODES if follow else MODES
    cases = CASES + EXTRA if follow else CASES
    width = 9 if follow else 8
    batches, reports = [], {m: [] for m in modes}
    reverse = {m: Counter() for m in modes}
    ids, identities, versions, orders = set(), set(), set(), Counter()
    for folder in directories:
        run = read(folder / "run.json")
        if run.get("follow", False) != follow:
            raise ValueError("mixed trial designs")
        verified = verify(folder)
        if not verified["accepted"] or verified != read(folder / "audit.json") or not run["accepted"]:
            raise ValueError("unverified run")
        for t in read(folder / "truth.json"):
            if t["id"] in ids or identity(t) in identities:
                raise ValueError("repeated instance")
            ids.add(t["id"])
            identities.add(identity(t))
        for mode in modes:
            score = read(folder / (mode + "-score.json"))
            reports[mode].extend(score["details"])
            reverse[mode].update({k: v for k, v in score["reverse"].items()
                                  if k.endswith(("_hits", "_refs"))})
        versions.update(q["sha256"] for q in run["queries"])
        for i, batch in enumerate(run["costs"]):
            batches.append((batch, run["queries"]))
            orders["/".join(batch["order"])] += 1
    if not batches or len(versions) != 1:
        raise ValueError("need one measured candidate version")

    def slice_metrics(group=None, name=None, subset=cases):
        result = {}
        for mode, rows in reports.items():
            selected = [d["fields"] for d in rows if d["case"] in subset and (group is None or d[group] == name)]
            totals = {}
            for field in FIELDS:
                answers = [r[field] for r in selected]
                stats = metrics(answers)
                stats["n"] = len(selected)
                stats["negative"] = dict(Counter(a["reported"] for a in answers
                                                 if a["status"] == "inapplicable_truth"))
                totals[field] = stats
            result[mode] = totals
        return result

    additions = {}
    if follow:
        additions.update(original=slice_metrics(subset=CASES), challenge=slice_metrics(subset=EXTRA))
        additions["paired"] = {}
        for mode in ("strict", "links"):
            for cohort, group in (("original", CASES), ("challenge", EXTRA)):
                pairs = [(b, q) for i, (b, q) in enumerate(batches)
                         if (i % width == 7) == (group == EXTRA)]
                additions["paired"][mode + "_" + cohort] = {
                    k: distribution(b[mode][k] - b["joint"][k] for b, _ in pairs) for k in COUNTERS}
    return dict(rounds=len(directories), instances=len(ids), queries=len(batches) * len(modes),
                candidate_sha256=versions.pop(), orders=dict(orders), reverse=reverse, all=slice_metrics(),
                cases={case: slice_metrics("case", case) for case in cases},
                runtimes={kind: slice_metrics("runtime", kind) for kind in ("node", "python")},
                cost=costs(batches, modes), by_batch=[costs(batches[i::width], modes)
                                                     for i in range(width)], **additions)


if __name__ == "__main__":
    try:
        print(json.dumps(summarize([Path(p) for p in sys.argv[1:]])))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(json.dumps({"error": type(exc).__name__}))
        sys.exit(1)
