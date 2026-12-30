"""Offline verification of materialized observations, controller files and paired batches."""
from collections import Counter, defaultdict
import argparse
import hashlib
import json
from math import ceil
from pathlib import Path
import re
import secrets
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "evidence"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def delivered_records(events):
    """Rebuild the active observation window from the controller acknowledgments."""
    begin, end = events[0]["at"], events[-1]["at"]
    edges = [(e["op"], e["at"]) for e in events if e["op"] in ("pause", "resume")]
    require(all(edge == ("resume" if i % 2 else "pause") for i, (edge, _) in enumerate(edges)),
            "unexpected pause transitions")
    stops = [at for _, at in edges]
    pauses = list(zip(stops[::2], stops[1::2] + [end]))
    for e in sorted(events, key=lambda x: x["at"]):
        if e["op"] not in ("kstart", "kstop", "sample", "start", "stop", "wait"):
            continue
        stamp = e["born"] if e["op"] == "start" else e.get("stamp", e.get("end", e["at"]))
        if begin <= e["at"] < end and not any(
                lo <= e["at"] < hi or lo <= stamp < hi for lo, hi in pauses):
            yield e


def crosscheck(events, query):
    """Independently verify the public history, including unlinked deliveries."""
    require(events[0]["op"] == "open" and events[-1]["op"] == "close", "incomplete stream")
    require((query["begin_ft"], query["end_ft"]) == (events[0]["at"], events[-1]["at"]),
            "window changed")
    histories = defaultdict(list)
    signals = []
    for e in delivered_records(events):
        if e["op"] in ("kstart", "kstop"):
            signals.append(e)
        else:
            require(e["pid"] > 0 and e["born"] > 0, "weak identity requires inspection")
            histories[e["pid"], e["born"]].append(e)
    require(signals == query.get("signals", []) and len(signals) == query["unlinked"],
            "kernel signal altered or linked")
    require(len(histories) == len(query["instances"]), "instance count changed")
    for row in query["instances"]:
        source = histories.pop((row["pid"], row["created_ft"]), [])
        require(source, "unsubstantiated instance")
        samples = [e["at"] for e in source if e["op"] in ("sample", "start")]
        require((min(samples, default=None), max(samples, default=None)) ==
                (row["first_ft"], row["last_ft"]), "observation times changed")
        require(any(e["op"] == "start" for e in source) == row["start_event"], "created vs found")
        stops = [e for e in source if e["op"] in ("wait", "stop")]
        evidence = {(e["end"], e["code"]) for e in stops}
        exit_fields = row["exit_ft"], row["exit_code"], row["exit_seen_ft"]
        if len(evidence) > 1:
            require(row["verdict"] == "unknown" and exit_fields == (None, None, None),
                    "conflicting exit collapsed")
        else:
            expected = (*next(iter(evidence), (None, None)), min((e["at"] for e in stops), default=None))
            require(row["verdict"] == "confirmed" and exit_fields == expected, "exit evidence changed")


def percentiles(samples):
    ordered = sorted(s for s in samples if s is not None)
    if not ordered:
        return None, None
    return median(ordered), ordered[ceil(0.95 * len(ordered)) - 1]


def last_observations(truth, instances):
    """Delivery can trail real exit, even for a snapshot. An observation is not a liveness probe."""
    ends = {(x["pid"], x["created_ft"]): x["exited_ft"] for x in truth}
    rows = []
    for r in instances:
        end = ends.get((r["pid"], r["created_ft"]))
        if end is None or r["first_ft"] is None or r["verdict"] != "confirmed":
            continue
        rows.append(dict(first_late=r["first_ft"] >= end, delta=(r["last_ft"] - end) / 10000,
                         already_exited=r["exit_seen_ft"] is not None and r["last_ft"] >= r["exit_seen_ft"]))
    return rows


def last_summary(rows):
    lags = [x["delta"] for x in rows if x["delta"] >= 0]
    p50, p95 = percentiles(lags)
    return dict(observed=len(rows), first_late=sum(x["first_late"] for x in rows),
                last_late=len(lags), p50=p50, p95=p95, max=max(lags, default=None),
                already_exited=sum(x["already_exited"] for x in rows))


def metrics(details):
    counts = Counter(x["status"] for x in details)
    observed = [r for r in details if r.get("start")]
    exits = [r for r in details if r.get("exit")]
    p50, p95 = percentiles(d["discovery_ms"] for d in observed)
    e50, e95 = percentiles(d["exit_delay_ms"] for d in exits)
    return dict(n=len(details) - counts["no_truth"], start=len(observed), exit=len(exits),
                late=sum(d["discovery_ms"] >= d["lifetime_ms"] for d in observed),
                events=sum(bool(d.get("event")) for d in observed),
                p50=p50, p95=p95, exit_p50=e50, exit_p95=e95,
                confirmed=counts["correct"] + counts["wrong"],
                duplicates=sum(d.get("duplicates", 0) for d in details),
                **{k: counts[k] for k in ("correct", "wrong", "candidate", "unknown", "missing",
                                          "duplicate", "no_truth", "not_applicable")})


def read(path):
    return json.loads(path.read_bytes())


def verify_files(name):
    require(re.fullmatch(r"audit-[0-9a-f]{12}\.json", name), "invalid audit name")
    manifest = EVIDENCE / name
    require(manifest.resolve() == manifest, "redirected audit")
    hashes = read(manifest)["hashes"]
    require(isinstance(hashes, dict) and hashes, "empty audit")
    for filename, expected in hashes.items():
        path = EVIDENCE / filename
        require(path.is_relative_to(EVIDENCE) and path.resolve() == path, "invalid evidence path")
        require(hashlib.sha256(path.read_bytes()).hexdigest() == expected, "evidence changed")
    return len(hashes)


def validate_close(mode, close):
    require(close["process_rc"] == close["stop_rc"] == 0, "consumer or cleanup failure")
    if mode.startswith(("etw", "mix", "kernel")):
        require(close["check_rc"] == 4201, "ETW session not confirmed absent")
        if "callbacks" in close:
            require(0 <= close["decode_errors"] <= close["delivered"] <= close["provider_records"]
                    and 0 <= close["markers"] <= close["callbacks"] - close["provider_records"],
                    "inconsistent ETW counters")


def validate_cost(cost, truth, close=None, stream_bytes=0, footer_bytes=0):
    """Check group totals without adding observer working sets captured at different times."""
    samples = cost["samples"]
    rss = [row[1] for row in samples]
    require(rss and min(rss) > 0 and median(rss) == cost["rss_bytes"] and max(rss) == cost["peak_bytes"],
            "workload memory differs from timed samples")
    cpu, written = cost["workload_cpu_ms"], cost["workload_write_bytes"]
    require(cpu >= sum(t["cpu_ms"] for t in truth) and written >= sum(t["written"] for t in truth),
            "workload excludes a target")
    observer = cost["candidate"]
    if close is None:
        require(observer is None and all(r[2] == r[3] == 0 for r in samples), "baseline has observer")
    else:
        actual = dict(cpu_ms=close["cpu_ft"] / 10000, rss_bytes=close["resident"],
                      peak_bytes=close["peak"], samples=close["rss_samples"],
                      write_bytes=close["write_bytes"] + footer_bytes)
        require(actual["write_bytes"] == stream_bytes and observer and
                all(observer[k] == v for k, v in actual.items()), "observer counters differ from stream")
        cpu += actual["cpu_ms"]
        written += actual["write_bytes"]
    require(cpu == cost["cpu_ms"] and written == cost["write_bytes"], "group cost mismatch")


def check_run(name):
    require(re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{10}", name), "invalid run name")
    root = EVIDENCE / name
    require(root.resolve() == root, "redirected directory")
    log, truth = read(root / "run.json"), read(root / "truth.json")
    require(log["run"] == name and log["ready"] and log["clean"] and not log.get("error"),
            "incomplete trial " + name)
    require(not log["elevated"] and log["doctor"]["challenge"] == log["doctor"]["response"],
            "bad controller or service challenge")
    if log["case"] == "continuity":
        require(all(a["exited_ft"] <= b["created_ft"] for a, b in zip(truth, truth[1:])),
                "overlapping continuity jobs")
        repeated = len({x["pid"] for x in truth}) < len(truth)
        require(repeated == log["natural_reuse"] and 2 <= len(truth) <= log["limit"] + 1,
                "unverified PID reuse")
        expected = len(truth) if repeated else log["limit"] + 1
    else:
        expected = 1 if log.get("blocked") or log["mode"] == "doctor" else {
            "matrix": 48, "gap": 6, "check": 4, "permission": 1,
            "transient": 25, "boundary": 49}[log["case"]]
    require(len(truth) == expected, "unexpected number of launches")
    require(len({(t["pid"], t["created_ft"]) for t in truth}) == expected, "duplicate truth")
    if log["case"] in ("transient", "boundary"):
        require(all(a["exited_ft"] <= b["created_ft"] for a, b in zip(truth, truth[1:]))
                and all(t["sleep_ms"] == 0 and t["requested_code"] == 0 for t in truth),
                "unexpected short workload")
    for t in truth:
        require(t["launched"] and t["response"] == t["challenge"]
                and t["request_ft"] <= t["created_ft"] <= t["returned_ft"] <= t["ready_ft"] <= t["waited_ft"]
                and t["exited_ft"] <= t["waited_ft"]
                and t["created_ft"] == t["final_created_ft"] < t["exited_ft"]
                and t["code"] == t["requested_code"] and not Path(t["exe"]).parent.exists(),
                "fixture identity, cleanup or lifetime not verified")
    if log["mode"] in ("baseline", "doctor") or log.get("blocked"):
        if log["mode"] == "baseline":
            validate_cost(log["cost"], truth)
        require(log["complete"] is None and not (root / "score.json").exists(),
                "invalid capability result")
        if log.get("blocked"):
            require(log["open"]["op"] == "blocked" and log["open"]["rc"] > 0 and
                    log["open"]["stop_rc"] == 0, "permission denial unverified")
        return log, truth, []
    stream = root / "stream.jsonl"
    lines = stream.read_bytes().splitlines(keepends=True)
    events = [json.loads(line) for line in lines]
    require(events[0] == log["open"] and events[-1] == log["close"], "stream boundaries")
    close = log["close"]
    validate_close(log["mode"], close)
    if log["case"] == "permission":
        return log, truth, []
    if log["case"] == "matrix":
        validate_cost(log["cost"], truth, close, stream.stat().st_size, len(lines[-1]))
        require(sum(t["created_ft"] < events[0]["at"] for t in truth) == 1,
                "missing pre-existing instance")
        require(max(t["exited_ft"] for t in truth) < close["at"], "exit outside window")
        restarts = [t for t in truth if t["scenario"] == "restart"]
        require(len(restarts) == 6 and all(a["exited_ft"] <= b["created_ft"]
                                          for a, b in zip(restarts, restarts[1:])), "bad restart")
        group = [t for t in truth if t["scenario"] == "concurrent"]
        require(len(group) == 3 and max(t["created_ft"] for t in group) <
                min(t["exited_ft"] for t in group), "missing same-image concurrency")
    export = read(root / "candidate.json")
    raw = subprocess.check_output([sys.executable, "-IBS", str(HERE / "query.py"), str(stream)])
    require(json.loads(raw) == export, "history cannot be reproduced")
    crosscheck(events, export)
    if log["case"] == "gap":
        gaps = [g for g in export["gaps"] if g["reason"] == "pause"]
        a, b = log["pause"]["at"], log["resume"]["at"]
        require(gaps == [dict(reason="pause", begin_ft=a, end_ft=b)], "missing pause")
        by_case = {t["scenario"]: t for t in truth}
        require(a <= by_case["inside_pause"]["created_ft"] < by_case["inside_pause"]["exited_ft"] < b
                and a <= by_case["lost_in_pause"]["exited_ft"] < b
                and a <= by_case["born_in_pause"]["created_ft"] < b
                and by_case["outlives"]["exited_ft"] > close["at"], "wrong pause workload")
        require(not any(a <= e["at"] < b for e in events if "pid" in e), "observation inside pause")
    require(any(g["reason"] == "loss" for g in export["gaps"]) ==
            bool(close["lost"] or close["buffers_lost"] or close["decode_errors"]), "hidden loss")
    scored = subprocess.run([sys.executable, "-IBS", str(HERE / "score.py"),
                             str(root / "truth.json"), str(root / "candidate.json")], capture_output=True)
    report = read(root / "score.json")
    require(scored.returncode == int(not report["complete"]) and json.loads(scored.stdout) == report
            and log["complete"] == report["complete"] and not report["unexpected"], "score changed")
    starts = {(e["pid"], e["born"]) for e in events if e["op"] == "start"}
    for item, d in zip(truth, report["details"], strict=True):
        duration = item["exited_ft"] - item["created_ft"]
        require(d["lifetime_ms"] == duration / 10000, "planned instead of measured lifetime")
        d["event"] = (item["pid"], item["created_ft"]) in starts
    recomputed = metrics(report["details"])
    for key, raw_key in (("n", "valid_truth"), ("start", "starts"), ("exit", "exits"),
                         ("confirmed", "confirmed"), ("wrong", "wrong"), ("duplicates", "duplicates")):
        require(recomputed[key] == report["total"][raw_key], "count discrepancy")
    return log, truth, report["details"]


BUCKETS = ("<10", "10-100", "100-1000", "1000-10000", "10000+")


def signal_checks(truth, signals):
    """Check classic notifications against the isolated fixture, never as confirmed instances."""
    pids = Counter(t["pid"] for t in truth)
    occurrences = Counter((e["pid"], e["op"]) for e in signals)
    index = {(e["pid"], e["op"]): e for e in signals}
    counts = Counter(start=0, stop=0, received=len(signals),
                     repeated=sum(n - 1 for n in occurrences.values()),
                     ambiguous=sum(pids[e["pid"]] > 1 for e in signals))
    rows = []
    for t in truth:
        lifetime = t["exited_ft"] - t["created_ft"]
        bucket = BUCKETS[sum(lifetime >= edge * 10000 for edge in (10, 100, 1000, 10000))]
        row = dict(bucket=bucket, scenario=t["scenario"], start_ms=None, stop_ms=None,
                   lifetime_ms=lifetime / 10000)
        rows.append(row)
        if pids[t["pid"]] != 1:
            continue
        for kind, ref, low, high in (("start", "created_ft", "request_ft", "ready_ft"),
                                     ("stop", "exited_ft", "ready_ft", "waited_ft")):
            key = t["pid"], "k" + kind
            if occurrences[key] != 1:
                continue
            event = index[key]
            if (t[low] <= event["stamp"] <= min(t[high], event["at"]) and event["at"] >= t[ref]
                    and (kind == "start" or event["code"] == t["code"])):
                row[kind + "_ms"] = (event["at"] - t[ref]) / 10000
                row[kind + "_offset_ms"] = (event["stamp"] - t[ref]) / 10000
                counts[kind] += 1
    counts["rejected"] = len(signals) - counts["start"] - counts["stop"]
    return rows, counts


def notification_summary(rows):
    def stats(group):
        result = dict(n=len(group), late=sum(d["start_ms"] is not None and
                                            d["start_ms"] >= d["lifetime_ms"] for d in group))
        for name in ("start", "stop"):
            values = [d[name + "_ms"] for d in group if d[name + "_ms"] is not None]
            result[name] = len(values)
            result[name + "_p50"], result[name + "_p95"] = percentiles(values)
            offsets = [d.get(name + "_offset_ms") for d in group]
            result[name + "_offset_p50"], result[name + "_offset_p95"] = percentiles(offsets)
            result[name + "_exact"] = offsets.count(0)
        return result

    active = [d for d in rows if d["scenario"] != "preexisting"]
    return dict(total=stats(rows), after_open=stats(active),
                buckets={b: stats([d for d in active if d["bucket"] == b]) for b in BUCKETS},
                scenarios={s: stats([d for d in rows if d["scenario"] == s])
                           for s in sorted({d["scenario"] for d in rows})})


def summarize(details):
    # Exclude pre-existing runs only from creation-to-discovery distributions.
    active = [d for d in details if d["scenario"] != "preexisting"]
    return dict(total=metrics(details), after_open=metrics(active),
                buckets={key: metrics([x for x in active if x["bucket"] == key]) for key in BUCKETS},
                all_buckets={key: metrics([x for x in details if x["bucket"] == key]) for key in BUCKETS},
                scenarios={s: metrics([x for x in details if x["scenario"] == s])
                           for s in sorted({x["scenario"] for x in details})})


def sample_intervals(events):
    last = {}
    steps = []
    for event in events:
        if event["op"] != "sample":
            continue
        key = event["pid"], event["born"]
        if key in last:
            steps.append((event["at"] - last[key]) / 10000)
        last[key] = event["at"]
    return steps


def launch_summary(workloads):
    times = [(t["ready_ft"] - t["request_ft"]) / 10000
             for work in workloads for t in work if t["scenario"] != "preexisting"]
    require(all(t >= 0 for t in times), "wall clock moved before launch request")
    p50, p95 = percentiles(times)
    return dict(launch_n=len(times), launch_p50_ms=p50, launch_p95_ms=p95)


def costs(logs, baselines):
    def mid(field):
        return median(field(r) for r in logs)

    def delta(key):
        return mid(lambda r: r["cost"][key] - baselines[r["seed"]]["cost"][key])

    record = dict(rounds=len(logs), elapsed_ms=mid(lambda r: r["cost"]["elapsed_ms"]),
                  cpu_ms=mid(lambda r: r["cost"]["cpu_ms"]),
                  write_bytes=mid(lambda r: r["cost"]["write_bytes"]),
                  group_rss=mid(lambda r: r["cost"]["rss_bytes"]),
                  group_peak=mid(lambda r: r["cost"]["peak_bytes"]),
                  extensions=sum(r.get("extension_ms", 0) > 0 for r in logs))
    record.update(launch_summary(read(EVIDENCE / log["run"] / "truth.json") for log in logs))
    if logs[0]["mode"] == "baseline":
        return record
    steps = []
    for log in logs:
        data = (EVIDENCE / log["run"] / "stream.jsonl").read_bytes().splitlines()
        steps.extend(sample_intervals(json.loads(line) for line in data))
    if steps:
        record["interval_p50_ms"], record["interval_p95_ms"] = percentiles(steps)
        record["interval_mean_ms"] = sum(steps) / len(steps)
    record.update({k: mid(lambda r: r["cost"]["candidate"][k]) for k in
                   ("rss_bytes", "peak_bytes", "samples")})
    record.update(candidate_cpu=mid(lambda r: r["cost"]["candidate"]["cpu_ms"]),
                  candidate_write=mid(lambda r: r["cost"]["candidate"]["write_bytes"]),
                  cpu_percent=mid(lambda r: 100 * r["cost"]["candidate"]["cpu_ms"]
                                  / r["cost"]["elapsed_ms"] / r["processors"]),
                  wall_delta_ms=delta("elapsed_ms"), cpu_delta_ms=delta("cpu_ms"),
                  write_delta=delta("write_bytes"), ready_ms=mid(lambda r: r["ready_ms"]),
                  query_ms=mid(lambda r: r["query_ms"]),
                  lost=sum(r["close"]["lost"] for r in logs),
                  buffers_lost=sum(r["close"]["buffers_lost"] for r in logs),
                  decode_errors=sum(r["close"]["decode_errors"] for r in logs),
                  inaccessible=sum(r["close"]["inaccessible"] for r in logs),
                  trace_pool_kib=mid(lambda r: r["close"]["allocated"] * r["close"]["buffer_kb"]))
    return record


def validate_pairs(logs):
    targets = {r["sha256"]["g1-02\\.local\\" + r.get("fixture", "target.exe")]
               for group in logs.values() for r in group}
    require(len(targets) == 1, "different fixture binaries")
    expected = None
    for group in logs.values():
        seeds = {r["seed"] for r in group}
        if expected is None:
            expected = seeds
        require(seeds and seeds == expected and len(group) == len(seeds), "unpaired or repeated seed")


def reuse_summary(truth, stream):
    """Controller stops at the first repeated PID. Check the public time filters too."""
    if len(truth) < 2:
        return None
    new = truth[-1]
    old = next((r for r in truth[:-1] if r["pid"] == new["pid"]), None)
    if old is None:
        return None
    require(old["exited_ft"] <= new["created_ft"], "overlapping generations")
    cut = str(min(old["exited_ft"] + 10000000, new["created_ft"]))
    expected = [(r["pid"], r["created_ft"], r["exited_ft"], r["code"]) for r in (old, new)]

    def select(*args):
        response = subprocess.check_output([sys.executable, "-IBS", str(HERE / "query.py"),
                                            str(stream), "--pid", str(new["pid"]), *args])
        return [(r["pid"], r["created_ft"], r["exit_ft"], r["exit_code"])
                for r in json.loads(response)["instances"]]

    slices = [select(), select("--until-ft", cut), select("--since-ft", cut)]
    return dict(slice_counts=list(map(len, slices)), gap_ms=(new["created_ft"] - old["exited_ft"])/10000,
                codes=[old["code"], new["code"]], verified=slices == [expected, expected[:1], expected[1:]])


def short_jobs(trials, case, expected, fixture):
    logs, rows, plans = defaultdict(list), defaultdict(list), {}
    for log, _, details in trials:
        require(log["case"] == case and log.get("fixture", "target.exe") == fixture,
                "wrong supplementary trial")
        names = [r["scenario"] for r in details]
        require(names[0] == "preexisting" and Counter(names[1:]) == expected
                and names == plans.setdefault(log["seed"], names), "unexpected short-lived cohort")
        logs[log["mode"]].append(log)
        rows[log["mode"]].extend(details[1:])
    require(set(logs) in ({"lite10", "lite25"}, {"timer10", "timer5"}), "missing short-lived comparison")
    validate_pairs(logs)
    return rows


def transient_summary(trials):
    rows = short_jobs(trials, "transient", {"transient": 24}, "target.exe")
    return {m: dict(metrics=metrics(group), min_ms=min(d["lifetime_ms"] for d in group),
                    max_ms=max(d["lifetime_ms"] for d in group)) for m, group in rows.items()}


def boundary_summary(trials):
    rows = short_jobs(trials, "boundary", {"immediate": 24, "brief": 24}, "target-windowless.exe")
    output = {}
    for mode, group in rows.items():
        result = output[mode] = summarize(group)
        for bucket, stats in result["buckets"].items():
            life = [d["lifetime_ms"] for d in group if d["bucket"] == bucket]
            stats.update(min_ms=min(life, default=None), max_ms=max(life, default=None))
    return output


def trace_counts(series):
    """Session traffic, marker pings and filtered target events have different denominators."""
    probes = [f for m, f, _ in series if m in ("etwProbe", "etwWide", "etwWide100", "mixWide")]
    ops = Counter(e["op"] for _, _, records in series for e in records)
    out = dict(rounds=len(series), marker_attempts=len(probes),
               marker_ok=sum(f["marker_rc"] == 0 for f in probes),
               starts=ops["start"] + ops["kstart"], stops=ops["stop"] + ops["kstop"])
    for key in ("callbacks", "provider_records", "delivered", "lost", "markers",
                "buffers_lost", "decode_errors", "buffers_written"):
        out[key] = sum(f[key] for _, f, _ in series) if all(key in f for _, f, _ in series) else None
    return out


def probe_result(t, log, enhanced, diagnostics):
    opening = log.get("open", {})
    require(t["blocked"] == bool(log.get("blocked")) and t["rc"] == opening.get("rc", 0),
            "permission status changed")
    permission = t["case"] == "permission"
    if t["mode"] != "baseline":
        require(opening["elevated"] == int(enhanced and not permission), "wrong token")
    if permission or (diagnostics and t["case"] == "check" and t["blocked"]):
        return dict(mode=t["mode"], case=t["case"], blocked=t["blocked"], rc=t["rc"],
                    elevated=opening["elevated"], stage=opening.get("stage"))
    require(not t["blocked"], "missing actual capture")
    return None


def review(names):
    groups = defaultdict(list)
    observations = defaultdict(list)
    traces, signals, signal_totals = defaultdict(list), defaultdict(list), defaultdict(Counter)
    logs = defaultdict(list)
    baseline = defaultdict(dict)
    workloads, permissions, files, reuse = {}, [], {}, []
    all_ids, all_keys, examined = set(), set(), set()

    def fingerprint(path):
        require(path.resolve() == path, "redirected evidence file")
        files[path.relative_to(EVIDENCE).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

    for name in names:
        require(re.fullmatch(r"batch-\d{8}-\d{6}-[0-9a-f]{8}", name), "invalid batch")
        manifest = EVIDENCE / name / "batch.json"
        index = read(manifest)
        fingerprint(manifest)
        require(index["batch"] == name and index["finished"] and "plan" in index, "unfinished batch")
        if index["enhanced"]:
            require(index["helper_exit"] == 0, "unverified helper exit")
        planned = [(job["seed"], mode) for job in index["plan"] for mode in job["modes"]]
        require(planned == [(t["seed"], t["mode"]) for t in index["trials"]
                            if t["case"] == "matrix"], "missing or out-of-order workload")
        require({m for _, m in planned} - {"baseline"} ==
                {t["mode"] for t in index["trials"] if t["case"] == "gap"}, "missing recovery trial")
        family = "timer" if index.get("timer") else "lite" if index.get("light") else "main"
        for t in index["trials"]:
            trial = t["run"]
            require(trial not in examined, "trial counted twice")
            examined.add(trial)
            log, truth, rows = check_run(trial)
            require(all(log[k] == t[k] for k in ("mode", "case", "seed", "ready", "clean", "complete")),
                    "batch and run disagree")
            for filename in ("truth.json", "run.json", "stream.jsonl", "candidate.json", "score.json"):
                path = EVIDENCE / trial / filename
                if path.exists():
                    fingerprint(path)
            case, mode, seed = t["case"], t["mode"], t["seed"]
            probe = probe_result(t, log, index["enhanced"], index.get("diagnostics", False))
            if case != "permission" and index["enhanced"]:
                require(log["sha256"]["g1-02\\.local\\observer.exe"] == index["requested_sha256"],
                        "helper version drift")
            if probe is not None:
                permissions.append(probe)
                continue
            if mode.startswith(("etw", "mix", "kernel")):
                stream = (EVIDENCE / trial / "stream.jsonl").read_bytes().splitlines()
                events = list(delivered_records([json.loads(line) for line in stream]))
                traces[case, mode].append((mode, log["close"], events))
                if mode == "kernel100":
                    checked, counts = signal_checks(truth, events)
                    signals[case, mode].extend(checked)
                    signal_totals[case, mode].update(counts)
            if case == "matrix":
                load = (log["planned"], [(x["scenario"], x["sleep_ms"], x["requested_code"])
                                         for x in truth])
                require(load == workloads.setdefault(seed, load), "unequal schedule")
                keys = {(x["pid"], x["created_ft"]) for x in truth}
                require(not all_keys.intersection(keys), "duplicate instance across runs")
                all_keys.update(keys)
                all_ids.update(pid for pid, _ in keys)
                for pid, n in Counter(x["pid"] for x in truth).items():
                    if n > 1:
                        reuse.append(dict(mode=mode, run=trial, generations=n,
                                          correct=sum(d["status"] == "correct" and d["pid"] == pid
                                                      for d in rows)))
                if mode == "baseline":
                    baseline[family][seed] = log
                    mode = "baseline-" + family
                else:
                    export = read(EVIDENCE / trial / "candidate.json")
                    observations[mode].extend(last_observations(truth, export["instances"]))
                logs[mode].append(log)
            if rows:
                groups[case, mode].extend(rows)
    result = dict(batches=names, trials=len(examined), matrix_targets=len(all_keys),
                  matrix_distinct_pids=len(all_ids), reuse=reuse, permissions=permissions,
                  costs={}, hashes=files, traces={}, notifications={},
                  last={m: last_summary(seen) for m, seen in observations.items()})
    for (case, mode), series in traces.items():
        result["traces"].setdefault(case, {})[mode] = trace_counts(series)
    for (case, mode), items in signals.items():
        info = notification_summary(items)
        info["counts"] = dict(signal_totals[case, mode])
        result["notifications"].setdefault(case, {})[mode] = info
    for (case, mode), rows in groups.items():
        result.setdefault(case, {})[mode] = summarize(rows)
    validate_pairs(logs)
    for mode, runs in logs.items():
        key = "timer" if mode.startswith("timer") else "lite" if mode.startswith("lite") else "main"
        if not mode.startswith("baseline"):
            require({r["seed"] for r in runs} == set(baseline[key]), "unpaired candidate")
        result["costs"][mode] = costs(runs, baseline[key])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--run")
    choice.add_argument("--transient", nargs="+")
    choice.add_argument("--boundary", nargs="+")
    choice.add_argument("--verify")
    parser.add_argument("batches", nargs="*")
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(dict(verified_files=verify_files(args.verify))))
    elif args.boundary:
        print(json.dumps(boundary_summary(check_run(name) for name in args.boundary)))
    elif args.transient:
        print(json.dumps(transient_summary(check_run(name) for name in args.transient)))
    elif args.run:
        run, targets, details = check_run(args.run)
        reuse = (reuse_summary(targets, EVIDENCE / args.run / "stream.jsonl")
                 if run["case"] == "continuity" else None)
        print(json.dumps(dict(mode=run["mode"], checked=len(targets), complete=run["complete"], reuse=reuse,
                              natural_reuse=run.get("natural_reuse"),
                              metrics=metrics(details) if details else None)))
    elif args.batches:
        result = review(args.batches)
        path = EVIDENCE / ("audit-" + secrets.token_hex(6) + ".json")
        path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(dict(audit=path.name, trials=result["trials"], targets=result["matrix_targets"],
                              files=len(result["hashes"]), reuse=len(result["reuse"]))))
    else:
        parser.error("supply --run ID or one or more batch IDs")
