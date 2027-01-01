"""Derive independent expectations before launching either UI."""
import csv
import json
from pathlib import Path
import sys
import hashlib
import re

CANARY = "G3" + "Sensitive13"


def prepare(folder):
    truth = {}
    for path in folder.glob("*.tsv"):
        raw = path.read_bytes()
        assert CANARY.encode() not in raw and "[已过滤]" in raw.decode()
        frames = {}
        for row in csv.DictReader(raw.decode().splitlines(), delimiter="\t"):
            t = row["tick"]
            f = frames.setdefault(t, {})
            assert row["pid"] not in f
            f[row["pid"]] = row
        lifetime = {}
        for t,f in frames.items():
            for pid,r in f.items():
                key = pid+"/"+r["created"]
                sample = lifetime.setdefault(key, {"first":int(t)})
                sample["last"] = int(t)
        for key, obs in lifetime.items():
            # Controlled source retires every displaced identity at the next tick.
            obs["synthetic_exit"] = obs["last"]+1 if obs["last"]+1<len(frames) else None
        expected = {}
        for t, f in frames.items():
            nodes = [r for r in f.values() if r["name"] == "node.exe"]
            assert len(f) == int(re.search(r"\d+$",path.stem)[0])
            expected[t] = {
                "count": len(f), "nodes": len(nodes),
                "cpu": max(nodes, key=lambda r: (int(r["cpu10"]), -int(r["pid"]))),
                "mem": max(nodes, key=lambda r: (int(r["mib"]), -int(r["pid"]))),
                "ports": {r["port"]: r for r in f.values() if 8106 <= int(r["port"]) <= 8110},
            }
        truth[path.stem] = dict(sha256=hashlib.sha256(raw).hexdigest(), frames=expected, identities=lifetime)
    (folder / "truth.json").write_text(json.dumps(truth, ensure_ascii=False), encoding="utf8")



def matches(text, r):
    parts = text.split()
    return (parts[:6] == [r["pid"], r["name"], f'{int(r["cpu10"])/10:.1f}%',
                          r["mib"], "MiB", ":"+r["port"]] and parts[6] == r["evidence"])


def detail(text, r):
    return text.split() == (f'{r["name"]} PID {r["pid"]} 创建 FILETIME {r["created"]} '
                            f'127.0.0.1:{r["port"]} {r["evidence"]} / {r["tree"]}').split()


def read_log(path):
    from collections import defaultdict
    raw = path.read_text(encoding="utf8")
    assert CANARY not in raw
    events = defaultdict(list)
    for line in raw.splitlines():
        event, *fields = line.split("\t")
        events[event].append(fields)
    return events


def grade(path, truth, measure):
    e = read_log(path)
    _, mode, size = path.stem.split("-")
    assert not e["error"] and not e["fallback"], "driver error"
    if mode == "base":
        assert len(e["baseline"]) == 4
        return
    expected = 2 if mode == "hot" else 1
    assert len(e["exit"]) == len(e["launch"]) == expected
    assert all(int(pid) and int(birth) and code == "0" for pid, birth, code in e["exit"])
    assert all(f"{size} / {size} 行" in a[3] for a in e["launch"])
    if mode == "hot":
        assert len(e["conflict"]) == len(e["released"]) == 1
        label, enabled = e["conflict"][0]
        assert "冲突" in label and enabled == "False"
        assert sorted(r[0] for r in e["wake"]) == sorted(["close","hide","min","repeat"]*3)
        assert all(r[4]=="True" and r[5].startswith("4000 ") for r in e["wake"])
        return
    live = mode == "live"
    name = ("live" if live else "fixed")+size
    frames = truth[name]["frames"]
    data = (path.parent/(name+".tsv")).read_bytes()
    assert hashlib.sha256(data).hexdigest() == truth[name]["sha256"]
    assert (e["launch"][0][4]=="True"), "initial focus"
    assert len(e["search"]) == len(e["detail"]) == (1 if mode=="doctor" else 5+int(live))
    for (term, ms, t, line, focus), (label, text) in zip(e["search"], e["detail"]):
        r = frames[t]["ports"][term.split(":")[-1]]
        assert matches(line, r) and label == term and focus == "True", term
        assert detail(text, r), term+" detail"
    if mode=="doctor":
        return
    for order in ["cpu", "mem"]:
        t, group, line = e[order][0]
        assert int(group.split()[-1]) == frames[t]["nodes"] and matches(line, frames[t][order]), order
    assert [a[1][0] for a in e["fold"]] == ["+", "−"]
    assert len(e["empty"]) == 1 and "没有匹配" in e["empty"][0][0]
    if live and measure:
        images = [hashlib.sha256(p.read_bytes()).digest() for p in path.parent.glob(path.name+".frame[0-3].png")]
        assert len(set(images)) == 4, "repeated raster"
        if e["pixelDelay"]:
            assert len(e["pixelDelay"]) == 5 and all(float(r[1]) < 700 for r in e["pixelDelay"])
            assert len(list(path.parent.glob(path.name+".*.stale.png"))) == sum(int(r[0])>1 for r in e["pixelDelay"])
    assert len(e["render"]) == 2 + (6 if e["pixelDelay"] else 5)*int(live and measure)
    for png, ok, dark, light in e["render"]:
        assert ok=="True" and int(dark)>1000 and int(light)>100
        assert (path.parent/Path(png).name).stat().st_size>4096
    assert e["begin"][0][1] != e["scroll"][0][1]
    visible = [e["begin"][0], e["scroll"][0]]
    if live:
        t, group, label = e["retained"][0]
        assert group.startswith("+") and f' {int(size)-frames[t]["nodes"]} /' in label
        visible.append(e["stable"][0])
        before, after = visible[-2:]
        assert before[2] == after[2] and int(after[0]) == int(before[0])+1
        assert abs(float(before[4])-float(after[4]))<=1, "scroll drift"
        old, new = frames["4"]["ports"]["8107"], frames["5"]["ports"]["8107"]
        assert old["pid"]==new["pid"] and old["created"]!=new["created"]
        assert detail(e["before"][0][1],old)
        tick, notice, empty, line = e["reuse"][0]
        assert tick=="5" and "原实例已离开" in notice and old["created"] in notice
        assert new["created"] not in notice and new["tree"] not in notice
        assert empty=="True" and matches(line,new)
        assert not detail(e["before"][0][1],new), "stale identity negative control"
    for t, line, text, focus, top, height, viewport in visible:
        assert focus=="True" and 0<=float(top) and float(top)+float(height)<=float(viewport)+1
        pid = line.split()[0]
        rows = csv.DictReader(data.decode().splitlines(),delimiter="\t")
        r = next(r for r in rows if r["tick"]==t and r["pid"]==pid)
        assert matches(line,r) and detail(text,r)
    if measure:
        assert [row[0] for row in e["cost"]] == ["visible"]*3+["hidden"]*3
        assert e["hidden"][0][0]==e["hidden"][0][1]
        assert len(e["frame"])==4*int(live)
        assert e["wake"][0][4]=="True"


def score(folder):
    meta = json.loads((folder/"run.json").read_text(encoding="utf-8-sig"))
    truth = json.loads((folder/"truth.json").read_text(encoding="utf8"))
    cases = ["doctor-500"] if meta["doctor"] else ["hot-500"] + [
        f"{mode}-{n}" for mode in ("fixed","live") for n in (500,1000,3000)]
    expected = [a+"-"+case for a in ("Win32","Wpf") for case in cases]
    if meta["measure"]:
        expected.append("off-base-0")
    scores = {}
    for case in expected:
        try:
            grade(folder/(case+".log"),truth,meta["measure"])
            scores[case] = "pass"
        except Exception as error:
            import traceback
            scores[case] = type(error).__name__+" "+str(traceback.extract_tb(error.__traceback__)[-1].lineno)
    result = dict(interactions=scores, real_foreground="unverified")
    (folder/"score.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    failed = {k:v for k,v in scores.items() if v!="pass"}
    print(folder.name,len(expected)-len(failed),"/",len(expected),failed)
    return not failed


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    if not __debug__:
        raise RuntimeError("assertions disabled")
    if sys.argv[2:] == ["prepare"]:
        prepare(folder)
    else:
        sys.exit(0 if score(folder) else 1)
