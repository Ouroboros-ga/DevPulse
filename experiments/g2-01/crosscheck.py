"""Second pass over raw evidence, independent of grade.py. No workstation identifiers printed."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parent


def load(p):
    return json.loads(p.read_bytes())


def check(batch):
    folder = ROOT/"evidence"/batch
    env = load(folder/"env.json")
    for name in ("bench.py", "worker.py", "observe.py"):
        data = (ROOT/name).read_bytes()
        assert env["sources"][name] in {
            sha256(data).hexdigest(), sha256(data.replace(b"\r\n", b"\n")).hexdigest()}
    score = load(folder/"score.json")
    for mode, result in score.items():
        counts = Counter()
        cpus, writes, ages, depths, frame_times = [], [], [], [], []
        for run in sorted(folder.glob("*-"+mode)):
            d = load(run/"truth.json")
            assert not (run/"scratch").exists() and d["clean"]
            counts["clean"] += len(d["lives"])
            assert all(v["exit"] >= v["birth"] and v["verified"] and v["code"] == 0
                       for v in d["lives"].values())
            if mode == "off":
                continue
            targets = {(v["pid"], str(v["birth"])): (k, str(v["exit"]))
                       for k, v in d["lives"].items() if k != "observer"}
            ages += [(v["exit"]-v["birth"])/10000 for k, v in d["lives"].items() if k == "short"]
            observer = d["lives"]["observer"]
            cpus.append(observer["cpu"]/10000)
            output = run/"public.jsonl"
            writes.append(output.stat().st_size)
            assert observer["write"] == writes[-1]
            frames = [json.loads(line) for line in output.read_bytes().splitlines()]
            assert len(frames) == d["count"]
            counts["frames"] += len(frames)
            frame_times.extend((b["at_ns"]-a["at_ns"])/1e6 for a, b in zip(frames, frames[1:]))
            identities, ends, pulse, recovery = set(), {}, [], []
            prior = set()
            for f in frames:
                active = {(v["pid"], str(v["birth"])) for label, v in d["lives"].items()
                          if label != "observer" and v["birth"] <= int(f["wall_ft"]) < v["exit"]}
                keys = {tuple(r[:2]) for r in f["rows"]}
                counts["at_wall"] += len(active)
                counts["found"] += len(active & keys)
                counts["outside"] += len((keys & targets.keys())-active)
                counts["windows"] += len(active & prior)
                prior = active
                depths.append(len(f["rows"]))
                for row in f["rows"]:
                    key = tuple(row[:2])
                    if key not in targets:
                        continue
                    identities.add(key)
                    if mode == "discover":
                        continue
                    if targets[key][0] == "work":
                        m = d["marks"]
                        if m["pulse"] <= f["at_ns"] < m["recover"]:
                            pulse.append(row[6])
                        if m["recover"] <= f["at_ns"] < m["done"]:
                            recovery.append(row[6])
                    t = f["at_ns"]
                    label = targets[key][0]
                    sample = min((x for x in d["samples"] if label in x[3]),
                                 key=lambda x: abs(x[0]+x[1]-2*t))
                    assert abs(sample[0]+sample[1]-2*t) <= 80_000_000
                    for idx, k in [(1, "ws"), (2, "private")]:
                        counts[k] += abs(sample[3][label][idx]-row[5+idx]) <= 1048576
                for pid, birth, _, _, end, _ in f["gone"]:
                    if (pid, birth) in targets:
                        assert (pid, birth) not in ends
                        ends[pid, birth] = end
            assert identities == set(ends)
            assert all(targets[k][1] == v for k, v in ends.items())
            counts["miss"] += len(targets)-len(identities)
            if pulse and recovery and max(pulse)-median(recovery) >= 12*1048576:
                counts["pulse_seen"] += 1
        for k in ("frames", "miss", "clean", "pulse_seen"):
            assert counts[k] == result["counts"].get(k, 0)
        for k in ("ws", "private"):
            if k in result["metrics"]:
                assert counts[k] == result["metrics"][k][0]
        for label, seq in [("interval", frame_times), ("write", writes), ("cpu_ms", cpus)]:
            if seq:
                assert round(median(seq), 5) == result["distributions"][label][0]
        print(batch, mode, dict(counts), "min/max rows, short ms",
              (min(depths), max(depths), min(ages), max(ages)) if depths else "n/a")


if __name__ == "__main__":
    if not __debug__ or not sys.argv[1:]:
        raise SystemExit("crosscheck.py BATCH [BATCH ...], assertions required")
    for batch_id in sys.argv[1:]:
        check(batch_id)
