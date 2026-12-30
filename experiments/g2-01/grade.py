"""Recompute public frames against independent raw controls, without importing the observer."""
import collections
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parent
M = 1048576
median = statistics.median


def read(path):
    return json.loads(path.read_bytes())


def stats(a):
    a = sorted(a)
    return [round(x, 5) for x in (median(a), a[math.ceil(.95*len(a))-1], max(a))] if a else []


class Score:
    def __init__(self):
        self.n = collections.Counter()
        self.errors = collections.defaultdict(list)
        self.series = collections.defaultdict(list)
        self.outliers = []
        self.hits = collections.Counter()

    def measure(self, name, value, truth, tolerance, tag):
        self.n[name+"_eligible"] += 1
        if truth is None or value is None:
            return
        error = value-truth
        self.errors[name].append(error)
        if abs(error) <= tolerance:
            self.hits[name] += 1
        else:
            self.outliers.append([tag, name, error, tolerance])

    def summary(self):
        return dict(counts=self.n, metrics={k: [self.hits[k], len(v), self.n[k+"_eligible"],
                    round(statistics.mean(v), 6), *stats(list(map(abs, v)))[1:]]
                    for k, v in self.errors.items()},
                    distributions={k: stats(v) for k, v in self.series.items()},
                    failures=self.outliers)


def expected(value, reference, scale=1):
    assert abs(value-reference) <= .000501*scale, (value, reference)


def rate_check(row, previous, at, cores):
    if row[10] != "ok":
        assert all(x is None for x in row[11:])
        return
    before, old = previous
    assert before == row[11] and at > before
    seconds = (at-before)/1e9
    expected(row[12], (row[5]-old[5])/1e5/seconds/cores)
    for i in (0, 1):
        assert row[13+i] == row[8+i]-old[8+i] >= 0
        expected(row[15+i], row[13+i]/seconds)


def align(all_samples, at, label):
    sample = min(all_samples, key=lambda x: abs((x[0]+x[1])//2-at))
    t = (sample[0]+sample[1])//2
    if abs(t-at) > 40e6:
        return None
    return t, (sample[3][label] if label else sample[2])


def compare(s, tag, key, row, at, cores, ref, prev, birth):
    take = s.measure
    vals = ref[1] if ref else None
    for name, i, j in (("ws", 6, 1), ("private", 7, 2)):
        take(name, row[i]/M, vals[j]/M if vals else None, 1, tag)
    take("age", row[3], (ref[2]-birth)/1e4 if ref else None, 50, tag)
    if not prev:
        return
    old_at, old = prev
    seconds = (at-old_at)/1e9
    cpu = rd = wr = None
    tol = 0
    if old and ref:
        duration = (ref[0]-old[0])/1e9
        assert duration > 0
        cpu = (vals[0]-old[1][0])/1e5/duration/cores
        tol = .01+(31.25+(abs(at-ref[0])+abs(old_at-old[0]))/1e6)/10/seconds/cores
        rd, wr = (vals[i]-old[1][i] for i in (3, 4))
    take("cpu", row[12], cpu, tol, tag)
    for name, idx, truth in (("read", 13, rd), ("write", 14, wr)):
        take(name, row[idx], truth, 4096, tag)
        take(name+"Rate", row[idx+2], truth/seconds if truth is not None else None,
             4096/seconds, tag)
    if key == "work" and cpu is not None:
        if cpu > 0:
            take("busyCPU", row[12], cpu, tol, tag)
        if rd >= M or wr >= M:
            take("ioRead", row[13], rd, 4096, tag)
            take("ioWrite", row[14], wr, 4096, tag)


def peaks(s, truth, observed, marks):
    def split(points):
        def stage(begin, end, col):
            return [v[col] for t, v in points if marks[begin] <= t < marks[end]]
        def largest(begin, end, col):
            return max(stage(begin, end, col), default=-math.inf)
        def inc(begin, end, col, base):
            if not stage("idle", "commit", col):
                return False
            return largest(begin, end, col) >= median(stage("idle", "commit", col))+base
        ws = largest("touch", "release", 1)
        recovered = stage("recover", "done", 1)
        return dict(commit=inc("commit", "touch", 2, 12*M),
                    touch=inc("touch", "release", 1, 12*M),
                    drop=bool(recovered) and ws-min(recovered) >= 12*M,
                    pulse=bool(recovered) and largest("pulse", "recover", 1)-median(recovered) >= 12*M,
                    work=inc("io", "done", 0, 1_000_000),
                    read=inc("io", "done", 3, 2*M), write=inc("io", "done", 4, 2*M))
    ref, actual = split(truth), split(observed)
    for name, valid in ref.items():
        s.n[name+"_true"] += valid
        s.n[name+"_seen"] += valid and actual[name]
    for name in ("commit", "touch", "release", "pulse", "recover"):
        s.series[name+"_ms"].append((marks[name]-marks["idle"])/1e6)
    s.series["pulse_width"].append((marks["recover"]-marks["pulse"])/1e6)
    if not observed:
        return
    for name, points in [("truth", truth), ("observed", observed)]:
        # Endpoint moving averages, shortest reference span 200 ms, one core = 100%.
        speeds = []
        for i, (t, counters) in enumerate(points):
            if marks["io"] <= t < marks["done"]:
                for before, prev in reversed(points[:i]):
                    if t-before >= 200_000_000:
                        speeds.append((counters[0]-prev[0])*1e4/(t-before))
                        break
        if speeds:
            s.series[name+"_peak_one_core"].append(max(speeds))


def audit_round(folder, s):
    d, ctrl = read(folder/"truth.json"), read(folder/"controller.json")
    mode, lives, samples = d["mode"], d["lives"], d["samples"]
    n, series = s.n, s.series
    assert d["clean"] and not d["error"] and not (folder/"scratch").exists()
    assert all(v["verified"] and not v["code"] and v["birth"] < v["exit"] for v in lives.values())
    assert lives["twin"]["exit"] <= lives["restart"]["birth"]
    assert len({v["pid"] for v in lives.values()}) == len(lives)
    n["rounds"] += 1
    n["clean"] += len(lives)
    n["planned"] += d["count"]
    series["duration"].append((ctrl["finish"]-d["start"])/1e9)
    series["short_ms"].append((lives["short"]["exit"]-lives["short"]["birth"])/10000)
    series["controller_cpu"].append(ctrl["cpu"]/1e4)
    series["controller_peak"].append(ctrl["peak"]/M)
    series["controller_write"].append(ctrl["write"])
    series["controller_ws"].append(median(x[3]["self"][1] for x in samples)/M)
    def points(label):
        return [x for x in samples if label in x[3]]
    reference = [((x[0]+x[1])//2, x[3]["work"]) for x in points("work")]
    if mode == "off":
        assert not d["arrivals"] and not (folder/"public.jsonl").exists()
        peaks(s, reference, [], d["marks"])
        return
    cost = lives.pop("observer")
    mem = points("observer")
    series["cpu_ms"].append(cost["cpu"]/1e4)
    series["cpu_pct"].append(100*cost["cpu"]/(cost["exit"]-cost["birth"])/ENV["cores"])
    series["write"].append(cost["write"])
    series["ws"].append(median(x[3]["observer"][1] for x in mem)/M)
    series["peak"].append(max(x[3]["observer"][5] for x in mem)/M)
    series["ws_growth"].append((mem[-1][3]["observer"][1]-mem[len(mem)//2][3]["observer"][1])/M)
    by_pid = {v["pid"]: label for label, v in lives.items()}
    groups = {k: points(k) for k in lives}
    last = last_host = host_ref = None
    previous, refs, first = {}, {}, {}
    seen, exited, wrong, unknown = set(), set(), set(), set()
    observed = []
    full = mode != "discover"
    lines = (folder/"public.jsonl").read_bytes().splitlines(keepends=True)
    assert len(lines) == d["count"] == len(d["arrivals"])
    for i, (line, (arrival, length)) in enumerate(zip(lines, d["arrivals"])):
        f = json.loads(line)
        assert len(line) == length and f["seq"] == i and f["version"] == "g2.1"
        at, cores = f["at_ns"], f["cores"]
        assert cores == ENV["cores"] and f["start_ns"] <= at <= f["end_ns"] <= f["ready_ns"] <= arrival
        n["frames"] += 1
        n["gaps"] += bool(f["gap"])
        if last:
            dt = (at-last)/1e6
            assert dt > 0
            series["interval"].append(dt)
            series["jitter"].append(abs(dt-d["interval"]))
        else:
            series["cold_ms"].append((arrival-cost["launch"])/1e6)
        series["query"].append((f["end_ns"]-f["start_ns"])/1e6)
        series["output"].append((arrival-f["start_ns"])/1e6)
        series["delivery"].append((arrival-f["ready_ns"])/1e6)
        series["population"].append(len(f["rows"]))
        tag = f"{folder.name}/{i}"
        host = f["system"]
        if full:
            ref = align(samples, at, None)
            for k, name in enumerate(("available_B", "commit_B"), 2):
                s.measure(name, host[name]/M, ref[1][k]/M if ref else None, 64, tag)
            if last_host:
                val = None
                if host_ref and ref:
                    idle, total = (ref[1][j]-host_ref[1][j] for j in (0, 1))
                    val = 100*(1-idle/total)
                s.measure("hostCPU", host["cpu_pct"], val, 3, tag)
                if host["state"] == "ok":
                    assert host["from_ns"] == last
                    expected(host["cpu_pct"], 100*(host["busy_100ns"]-last_host["busy_100ns"])/
                             (host["total_100ns"]-last_host["total_100ns"]))
                    for k in ("read", "write"):
                        change = host[k+"_B"]-last_host[k+"_B"]
                        assert change >= 0 and change == host[k+"_delta_B"]
                        expected(host[k+"_Bps"], change*1e9/(at-last))
                    n["host_checked"] += 1
            else:
                assert host["state"] == "first" and host["cpu_pct"] is None
            host_ref, last_host = ref, host
        current, current_refs = {}, {}
        for r in f["rows"]:
            key = tuple(r[:2])
            assert key not in current
            current[key] = at, r
            n["rows"] += 1
            n["watch_"+r[4]] += 1
            n["state_"+r[10]] += 1
            if full:
                rate_check(r, previous.get(key), at, cores)
            if key[1]:
                if key not in previous:
                    first[key] = at
                    assert r[10] != "ok"
                assert r[2] == first[key]
            if r[0] not in by_pid:
                n["uncontrolled"] += 1
                continue
            label = by_pid[r[0]]
            v = lives[label]
            if r[1] is None:
                unknown.add(label)
                continue
            if int(r[1]) != v["birth"]:
                wrong.add(label)
                continue
            assert label not in exited
            seen.add(label)
            n["controlled_rows"] += 1
            if not full:
                continue
            aligned = align(groups[label], at, label)
            if aligned:
                x = min(groups[label], key=lambda x: abs((x[0]+x[1])//2-at))
                aligned = (*aligned, x[2][4])
                series["alignment"].append(abs(at-aligned[0])/1e6)
            compare(s, tag+"/"+label, label, r, at, cores, aligned, refs.get(key), v["birth"])
            current_refs[key] = at, aligned
            if label == "work":
                observed.append((at, r[5:10]))
        for pid, birth, start, stop, end, state in f["gone"]:
            assert (pid, birth) in previous and stop == last and first[pid, birth] == start
            assert (end is None) == (state == "lost")
            n[state] += 1
            if pid in by_pid and end:
                label = by_pid[pid]
                v = lives[label]
                assert label in seen and label not in exited
                assert (int(birth), int(end)) == (v["birth"], v["exit"])
                exited.add(label)
        previous, refs, last = current, current_refs, at
    for label in lives:
        n[label+"_confirmed"] += label in seen
        n[label+"_exit"] += label in exited
    n["wrong"] += len(wrong)
    n["unknown"] += len(unknown-seen)
    n["miss"] += len(set(lives)-seen-unknown-wrong)
    n["truth"] += len(lives)
    if full:
        peaks(s, reference, observed, d["marks"])
    assert not wrong


def audit(path):
    global ENV
    ENV = read(path/"env.json")
    assert not ENV["admin"] and ENV["temp_lock"]
    manifest = read(path/"manifest.json")
    for name, sha in manifest.items():
        assert hashlib.sha256((path/name).read_bytes()).hexdigest() == sha
    scores = collections.defaultdict(Score)
    for p in sorted(path.iterdir()):
        if p.is_dir():
            audit_round(p, scores[p.name.split("-")[1]])
    assert set(scores) == ({"soak"} if ENV["soak"] else {"off", "discover", "500", "1000", "2000"})
    assert all(v.n["rounds"] == ENV["rounds"] for v in scores.values())
    return {k:v.summary() for k,v in scores.items()}


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    path = ROOT/"evidence"/sys.argv[1]
    summary = audit(path)
    target = path/"score.json"
    if target.exists():
        assert read(target) == summary
    else:
        target.write_text(json.dumps(summary, indent=2), encoding="ascii")
    for k, v in summary.items():
        print(k, "rounds", v["counts"]["rounds"], "outliers", len(v["failures"]))
