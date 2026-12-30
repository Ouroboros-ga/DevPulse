"""Independent G1-02 hybrid review. Candidate streams never receive controller truth."""
from collections import Counter, defaultdict
import argparse
import hashlib
import json
import re
import secrets
from statistics import median
import subprocess
import sys

import audit
from audit import EVIDENCE, HERE, percentiles, read, require


MIX = ("kernelMix10", "kernelMix25", "kernelMix100")
ORDER = ("timer10", MIX[0], "baseline", MIX[1], "timer5", MIX[2])


def validate_schedule(rounds, plan, trials):
    require(1 <= rounds <= 6, "invalid schedule length")
    expected = []
    jobs = [("permission", 0, mode) for mode in MIX]
    for case, n in (("matrix", rounds), ("boundary", min(4, rounds)), ("gap", 1)):
        for i in range(n):
            modes = [m for m in ORDER[i:] + ORDER[:i] if case != "gap" or m != "baseline"]
            expected.append(dict(case=case, seed=12300+i, modes=modes))
            jobs.extend((case, 12300+i, m) for m in modes)
    require(plan == expected and jobs == [(t["case"], t["seed"], t["mode"]) for t in trials],
            "incomplete or modified schedule")


def paired(series, reference):
    controls = {log["seed"]: log["cost"] for log in reference}
    require(len(series) == len(reference) == len(controls)
            and {log["seed"] for log in series} == controls.keys(), "unpaired seed")
    differences = defaultdict(list)
    for log in series:
        a, b = log["cost"], controls[log["seed"]]
        for key in ("cpu_ms", "write_bytes", "elapsed_ms"):
            differences[key].append(a[key] - b[key])
        for key in ("cpu_ms", "write_bytes", "rss_bytes", "peak_bytes"):
            differences["observer_" + key].append(a["candidate"][key] - b["candidate"][key])
    return {k: dict(low=min(v), mid=median(v), high=max(v)) for k, v in differences.items()}


def verify_layers(events, observed):
    """Replay the identical observation window with classic notifications withheld."""
    import tempfile
    from pathlib import Path
    records = [row for row in events if row["op"] not in ("kstart", "kstop")]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "snapshots.jsonl"
        path.write_text("".join(json.dumps(e) + "\n" for e in records), encoding="ascii")
        raw = subprocess.check_output([sys.executable, "-IBS", str(HERE / "query.py"), str(path)])
    expected = dict(observed)
    removed = len(expected.pop("signals", []))
    expected["unlinked"] -= removed
    require(json.loads(raw) == expected, "snapshot replay changed confirmed evidence or gaps")
    return removed


def annotate(truth, details, signals):
    # Weak notifications remain unlinked. Only the lab knows which PID is unique.
    matched, counts = audit.signal_checks(truth, signals)
    rows = []
    for d, weak in zip(details, matched, strict=True):
        require(d["bucket"] == weak["bucket"] and d["scenario"] == weak["scenario"]
                and d["lifetime_ms"] == weak["lifetime_ms"], "truth classification changed")
        rows.append(dict(d, notice_ms=weak["start_ms"], notice_exit_ms=weak["stop_ms"],
                         offset=weak.get("start_offset_ms")))
    return rows, counts


def summary(rows):
    result = audit.metrics(rows)
    notices = [r for r in rows if r["notice_ms"] is not None]
    stops = [r for r in rows if r["notice_exit_ms"] is not None]
    extra = [r for r in notices if not r.get("start")]
    paired = [r for r in extra if r["notice_exit_ms"] is not None]
    earlier = [r for r in notices if r.get("start") and r["notice_ms"] < r["discovery_ms"]]
    result["offset_p50"], result["offset_p95"] = percentiles(r["offset"] for r in notices)
    result.update(stamp_equal=sum(r["offset"] == 0 for r in notices),
                  notice=len(notices), notice_exit=len(stops), extra=len(extra), extra_pair=len(paired),
                  extra_live=sum(r["notice_ms"] < r["lifetime_ms"] for r in extra),
                  earlier=len(earlier), seen_either=result["start"] + len(extra),
                  notice_late=sum(r["notice_ms"] >= r["lifetime_ms"] for r in notices),
                  before=result["start"] - result["late"],
                  within10_live=sum(bool(r.get("start") and r["discovery_ms"] <= 10 and
                                         r["discovery_ms"] < r["lifetime_ms"]) for r in rows),
                  both=sum(bool(r.get("start") and r.get("exit")) for r in rows))
    for label, part, key in (("notice", notices, "notice_ms"), ("notice_exit", stops, "notice_exit_ms"),
                             ("extra", extra, "notice_ms")):
        result[label + "_p50"], result[label + "_p95"] = percentiles(r[key] for r in part)
    return result


def cohort(rows):
    post = [r for r in rows if r["scenario"] != "preexisting"]
    return dict(total=summary(post),
                buckets={b: summary([r for r in post if r["bucket"] == b]) for b in audit.BUCKETS},
                scenarios={s: summary([r for r in rows if r["scenario"] == s])
                           for s in sorted({r["scenario"] for r in rows})})


def check_index(index):
    require(index["finished"] and index.get("hybrid") and not index.get("error")
            and index["helper_exit"] == (0 if index["enhanced"] else None), "unfinished batch or helper")
    trials = index["trials"]
    validate_schedule(index["rounds"], index["plan"], trials)
    require(len({t["run"] for t in trials}) == len(trials), "repeated trial")
    return trials


def review(name):
    require(re.fullmatch(r"batch-\d{8}-\d{6}-[a-f0-9]{8}", name), "invalid batch")
    path = EVIDENCE / name / "batch.json"
    require(path.resolve() == path, "redirected batch")
    index = read(path)
    require(index["batch"] == name, "batch mismatch")
    trials = check_index(index)
    hashes, sources, workloads = {}, {}, {}
    logs = defaultdict(lambda: defaultdict(list))
    all_rows, rounds, last = defaultdict(list), defaultdict(list), defaultdict(list)
    deliveries = defaultdict(Counter)
    verified = targets = reused = 0

    def retain(file):
        require(file.resolve() == file, "redirected raw file")
        hashes[str(file.relative_to(EVIDENCE))] = hashlib.sha256(file.read_bytes()).hexdigest()

    retain(path)
    for t in trials:
        log, truth, details = audit.check_run(t["run"])
        folder = EVIDENCE / t["run"]
        for f in folder.iterdir():
            retain(f)
        targets += len(truth)
        reused += len(truth) - len({x["pid"] for x in truth})
        mode, case, seed = log["mode"], log["case"], log["seed"]
        require(all(t[k] == log[k] for k in ("mode", "case", "seed", "ready", "clean", "complete")),
                "index disagrees with run")
        for key, value in log["sha256"].items():
            require(sources.setdefault(key, value) == value, "changed source or binary")
        if index["enhanced"]:
            require(log["sha256"][r"g1-02\.local\observer.exe"] == index["requested_sha256"],
                    "unexpected observer hash")
        probe = case == "permission"
        blocked = probe and index["enhanced"]
        require(t["blocked"] == bool(log.get("blocked")) == blocked and
                t["rc"] == log.get("open", {}).get("rc", 0) == (5 if blocked else 0),
                "permission or startup mismatch")
        if mode != "baseline":
            require(log["open"]["elevated"] == int(index["enhanced"] and mode in MIX and not probe),
                    "unexpected observer token")
        if probe:
            continue
        key = case, mode
        logs[case][mode].append(log)
        plan = (log.get("planned"), [(x["scenario"], x["sleep_ms"], x["requested_code"]) for x in truth])
        require(workloads.setdefault((case, seed), plan) == plan, "unpaired workload")
        require(truth[0]["scenario"] == "preexisting", "preexisting service missing")
        if case == "boundary":
            require(Counter(x["scenario"] for x in truth[1:]) == dict(immediate=24, brief=24),
                    "short populations changed")
        if mode == "baseline":
            continue
        lines = (folder / "stream.jsonl").read_bytes().splitlines(keepends=True)
        if case == "boundary":
            audit.validate_cost(log["cost"], truth, log["close"], sum(map(len, lines)), len(lines[-1]))
            require(sum(t["created_ft"] < log["open"]["at"] for t in truth) == 1
                    and max(t["exited_ft"] for t in truth) < log["close"]["at"], "boundary window")
        view = read(folder / "candidate.json")
        signals = view.get("signals", [])
        if mode in MIX:
            require(verify_layers([json.loads(line) for line in lines], view) == len(signals),
                    "signals changed")
            verified += 1
        else:
            require(not signals, "unexpected timer notification")
        rows, counts = annotate(truth, details, signals)
        deliveries[key].update(counts)
        all_rows[key].extend(rows)
        last[key].extend(audit.last_observations(truth, view["instances"]))
        post = [r for r in rows if r["scenario"] != "preexisting"]
        rounds[key].append(dict(seed=seed, total=summary(post),
                                short=summary([r for r in post if r["bucket"] == "<10"])))
    results = {}
    for case, group in logs.items():
        audit.validate_pairs(group)
        controls = {r["seed"]: r for r in group.get("baseline", [])}
        results[case] = {}
        for mode, series in group.items():
            key = case, mode
            record = results[case][mode] = {}
            if case != "gap":
                record["cost"] = audit.costs(series, controls)
                if mode != "baseline":
                    record["vs10"] = paired(series, group["timer10"])
            if mode == "baseline":
                continue
            record.update(cohort(all_rows[key]), deliveries=deliveries[key], rounds=rounds[key],
                          last=audit.last_summary(last[key]),
                          trace={k: sum(x["close"][k] for x in series) for k in
                                 ("delivered", "lost", "buffers_lost", "decode_errors", "inaccessible")})
    return dict(batch=name, trials=len(trials), launches=targets, enhanced=index["enhanced"],
                reused=reused, replays=verified, cases=results, sources=sources, hashes=hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch")
    args = parser.parse_args()
    result = review(args.batch)
    out = EVIDENCE / ("audit-" + secrets.token_hex(6) + ".json")
    with out.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(out.name, audit.verify_files(out.name), "files", result["trials"], "trials",
          result["launches"], "launches", result["replays"], "replays")
