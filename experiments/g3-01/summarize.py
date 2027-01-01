"""Summarize only complete, independently scored measurements."""
from collections import defaultdict
from pathlib import Path
from statistics import median
import json
import sys
from math import ceil

import runpy
helpers = runpy.run_path(str(Path(__file__).with_name("score.py")))
read_log, score = helpers["read_log"], helpers["score"]

stats = defaultdict(list)


def collect(folder):
    assert score(folder)
    meta = json.loads((folder/"run.json").read_text(encoding="utf-8-sig"))
    assert meta["measure"]
    for path in folder.glob("*.log"):
        app, mode, size = path.stem.split("-")
        e = read_log(path)
        for _, pct in e["baseline"]:
            stats["off system"].append(float(pct))
        if app == "off":
            continue
        def add(name, value):
            stats[app+" "+name].append(float(value))
        for pid, birth, code in e["exit"]:
            add("exit", code)
        if mode == "hot":
            for action, ms, editor, foreground, focus, row in e["wake"]:
                add("restore "+action, ms)
                add("real foreground", int(editor==foreground=="True"))
            continue
        for row in e["launch"]:
            add("start", row[1])
            if len(row)>6:
                add("startWrite", row[6])
            add(size+" start", row[1])
        for term, ms, *_ in e["search"]:
            label = "url" if term.startswith("http") else "port"
            add(label, ms)
            add(size+" "+label, ms)
        for trials, ms in e["pixelDelay"]:
            add("capture", ms)
            add("retry", int(trials)-1)
        for tick, elapsed, jitter in e["frame"]:
            add("jitter", jitter)
            add(size+" jitter", jitter)
        for state, elapsed, system, cpu, ws, peak, written in e["cost"]:
            for prefix in ("", size+" "):
                name = prefix+mode+" "+state+" "
                add(name+"cpu", 100*float(cpu)/float(elapsed))
                add(name+"ws", int(ws)/1048576)
                add(name+"peak", int(peak)/1048576)
                add(name+"write", written)
                add(name+"system", system)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions disabled")
    for folder in sys.argv[1:]:
        collect(Path(folder))
    print("case\tn\tmedian\tp95\tmax")
    for k, values in sorted(stats.items()):
        v=sorted(values)
        print(k,len(v),round(median(v),3),round(v[ceil(.95*len(v))-1],3),round(max(v),3),sep="\t")
