"""Re-run the public CLI from frozen observations. Grade against creation operations only."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import subprocess
import sys
import math

from batch import digest, sources, ROOT, MODES, PLANS


def read(p):
    return json.loads(p.read_bytes())


def key(r):
    return [r["pid"], r["created"]]


def operation(chain):
    for r in chain:
        assert r["request"] <= r["created"] < r["ended"] and r["code"] == 0
        if "final_created" in r:
            assert r["final_created"] == r["created"]
    for child, parent in zip(chain, chain[1:]):
        assert child["parent"] == parent["pid"]
        assert parent["created"] <= child["request"] <= child["created"] < parent["ended"]


def response(probe, b):
    assert probe["response"] == [b["id"], str(b["service"]["pid"]), probe["nonce"]]
    assert b["service"]["created"] <= probe["at"] < b["service"]["ended"]


def score(chain, raw, reply):
    edges, nodes = reply["edges"], reply["nodes"]
    assert reply["action"] is None and len(edges) <= 3
    assert len(nodes) == len(edges)+1 and nodes[0]["state"] == "observed"
    assert reply["stop"]["depth"] == len(edges)+1
    assert reply["source"] == (dict(candidate=nodes[-1]["key"], basis="furthest_observed")
                               if edges else None)
    assert reply["gap"] == ([raw["pause"], raw["resume"]] if raw["resume"] else None)
    correct = []
    for i, e in enumerate(edges):
        correct.append(e["child"] == key(chain[i]) and e["parent"] == key(chain[i+1]))
        assert e["child"] == nodes[i]["key"] and e["parent"] == nodes[i+1]["key"]
        assert e["kind"] == ("ancestor" if i else "direct")
        assert e["relation"] == "inherited_parent"
        assert e["proof"] == ("exit" if nodes[i+1]["exit_ft"] else "pending_wait")
    for r, n in zip(chain, nodes):
        assert n["key"] == key(r)
        assert r["created"] <= n["first"] <= n["last"] <= raw["at"]
        assert n["origin"] == ("preexisting" if r["created"] < raw["start"] else
                               "gap" if raw["pause"] <= r["created"] < raw["resume"] else "window")
        if n["state"] == "exited":
            assert n["exit_ft"] == r["ended"] <= n["exit_seen_ft"] <= raw["at"]
        else:
            assert n["exit_ft"] is None and n["exit_seen_ft"] is None
            assert n["state"] in ("lost", "observed")
            if n["state"] == "observed":
                assert r["ended"] > raw["at"]
    assert all(correct), "wrong parent"
    return dict(edges=len(edges), direct=int(bool(edges)), full=int(len(edges)==3),
                inferred=int(reply["source"] is not None),
                exited=sum(n["state"] == "exited" for n in nodes),
                missed=sum(key(r) not in [key(s) for s in raw["rows"]] for r in chain),
                stop="scope" if len(edges)==3 else str(len(edges)+1)+"-"+reply["stop"]["reason"])


def review(path):
    t = read(path/"truth.json")
    mode, case = t["mode"], t["case"]
    branches = {b["id"]: b for b in t["branches"]}
    assert t["clean"] and not t["remaining"] and not (path/"scratch").exists()
    assert len(branches) == (2 if case == "parallel" else 1)
    assert t["job"]["processes"] >= 1+3*len(branches)
    assert (mode == "off") == ("observer" not in t)
    if mode != "off":
        assert t["observer"]["code"] == 0
    stages = {"retained": ["live", "after"], "live": ["live"], "parallel": ["live"],
              "middle": ["middle"]}.get(case, ["after"])
    assert Counter((c["id"], c["stage"]) for c in t["checks"]) == Counter(
        (tag, stage) for tag in branches for stage in stages)
    results = []
    for c in t["checks"]:
        b = branches[c["id"]]
        chain = [b["service"], b["launcher"], b["relay"], t["shell"]]
        operation(chain)
        for side in ("before", "after"):
            response(c[side], b)
        start, end = c["before"]["at"], c["after"]["at"]
        assert start <= end and c["before"]["nonce"] != c["after"]["nonce"]
        if c["stage"] == "live":
            assert all(r["created"] < start <= end < r["ended"]
                       for branch in branches.values() for r in
                       (branch["service"], branch["launcher"], branch["relay"], t["shell"]))
        elif c["stage"] == "middle":
            assert max(r["ended"] for r in chain[2:]) < start and chain[1]["ended"] > end
        else:
            assert max(r["ended"] for r in chain[1:]) < start
        if case in ("parallel", "live", "middle"):
            response(b["survived"], b)
            assert b["survived"]["at"] > max(r["ended"] for r in chain[1:])
        if mode == "off":
            assert "file" not in c
            continue
        data = (path/(c["file"]+".stream.json")).read_bytes()
        raw = json.loads(data)
        reply = read(path/(c["file"]+".query.json"))
        out = subprocess.check_output([sys.executable, "-IBS", ROOT/"query.py",
                                       *map(str, key(chain[0]))], input=data, timeout=10)
        assert json.loads(out) == reply
        assert start <= raw["at"] <= end
        if case == "late":
            assert raw["start"] > max(r["ended"] for r in chain[1:])
        if mode == "history" and case == "pause":
            assert raw["pause"] < chain[-1]["created"] < chain[0]["created"] < raw["resume"]
            assert max(r["ended"] for r in chain[1:]) < raw["resume"]
        stats = score(chain, raw, reply)
        if case in ("late", "pause") or (c["stage"] == "after" and mode == "current"):
            assert stats["edges"] == 0
        if c["stage"] == "live":
            assert stats["full"]
        if case == "retained" and mode == "history" and c["stage"] == "after":
            assert stats["full"] and stats["exited"] == 3
        if case == "middle" and mode == "current":
            assert stats["edges"] == 1
        samples = raw["samples"]
        if mode == "current":
            assert len(samples) == 1
        if c["stage"] == stages[-1]:
            results.append(dict(**stats, ms=c["capture_ms"]+c["cli_ms"], cli=c["cli_ms"],
                                intervals=[(y-x)*1000/raw["frequency"]
                                           for x, y in zip(samples, samples[1:])]))
    return t, results

def quant(values):
    values = sorted(values)
    return [round(statistics.median(values), 3), round(values[math.ceil(.95*len(values))-1], 3)]


def report(base):
    manifest = read(base/"manifest.json")
    assert manifest == {str(p.relative_to(base)): digest(p)
                        for p in base.rglob("*.json") if p.name != "manifest.json"}
    meta = read(base/"batch.json")
    assert meta["sources"] == sources(), "source files changed since measurement"
    for filename, value in meta["binaries"].items():
        assert digest(ROOT/".local"/base.name/filename) == value
    groups, costs, stats = defaultdict(list), defaultdict(list), {}
    expected = [f"{n+1}-{case}-{mode}" for n in range(meta["rounds"])
                for case in PLANS for mode in MODES
                if not meta["doctor"] or (case, mode) == ("retained", "history")]
    assert sorted(meta["trials"]) == sorted(expected)
    for label in expected:
        t, results = review(base/label)
        case, mode = t["case"], t["mode"]
        assert label.endswith(f"-{case}-{mode}")
        if results:
            groups[case, mode].extend(results)
            stats[label] = results
        obs = t.get("observer", {})
        cost = dict(elapsed=t["elapsed_ms"], job_cpu=t["job"]["cpu_ms"],
                    job_write=t["job"]["write"], cpu=obs.get("cpu_ms", 0),
                    rss=statistics.median(obs.get("rss", [0]))/1048576,
                    peak=obs.get("peak", 0)/1048576, write=obs.get("write", 0),
                    cli_cpu=sum(c.get("query_cpu_ms", 0) for c in t["checks"]))
        cost["Mcycles"] = obs.get("cycles", 0)/1e6
        cost["cli_write"] = sum(c.get("query_write", 0) for c in t["checks"])
        cost["combined_cpu"] = cost["job_cpu"]+cost["cpu"]+cost["cli_cpu"]
        costs[case, mode].append(cost)
    for (case, mode), rows in groups.items():
        print(case, mode, len(rows), *(sum(r[k] for r in rows)
              for k in ("direct", "edges", "full", "missed", "inferred", "exited")),
              dict(Counter(r["stop"] for r in rows)), quant(r["ms"] for r in rows))
    for mode in MODES:
        rows = [r for (case, m), values in groups.items() if m == mode for r in values]
        if rows:
            print(mode, len(rows), *(sum(r[k] for r in rows)
                  for k in ("direct", "edges", "full", "missed", "inferred", "exited")),
                  quant(r["ms"] for r in rows), quant(r["cli"] for r in rows))
        if mode == "history":
            print("interval_ms", quant(i for r in rows for i in r["intervals"]))
    for (case, mode), values in costs.items():
        print(case, mode, *(round(statistics.median(v[k] for v in values), 3)
                            for k in values[0]))
    for mode in MODES:
        values = [v for (_, m), vs in costs.items() if m == mode for v in vs]
        if values:
            print(mode, {k: quant(v[k] for v in values) for k in values[0]})
            if mode != "off" and not meta["doctor"]:
                print("paired", {k: quant(x[k]-y[k] for case in PLANS
                      for x, y in zip(costs[case, mode], costs[case, "off"]))
                      for k in ("elapsed", "combined_cpu")})
    print("verified", base.name, len(expected), len(manifest), "files")
    return stats


if __name__ == "__main__":
    assert sys.flags.optimize == 0
    report(ROOT/"evidence"/sys.argv[1])
