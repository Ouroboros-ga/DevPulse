"""Artificial failures only. Feed literal observations to the same public CLI."""
import json
from pathlib import Path
import subprocess
import sys
import time
import secrets

BASE = 133000000000000000


def row(pid, born, parent, end=0, **changes):
    t = BASE + born
    record = dict(pid=pid, seq=born, parent=parent, created=t, first=t+1, last=t+2,
                  ended=BASE+end if end else 0, seen=BASE+900 if end else 0,
                  pending=t+3 if end else BASE+850, current=not end)
    record.update(changes)
    return record


def cases():
    s = row(3, 300, 2)
    p = row(2, 200, 1, 400)
    a = row(1, 100, 0, 250)
    new = row(2, 500, 0)
    yield "old-exit-arrives-last", [new, s, a, p], [200, 100], "no_parent", {}
    yield "exit-before-signal", [s, dict(p, pending=BASE+420), a], [200, 100], "no_parent", {}
    yield "other-order", [p, a, s, new], [200, 100], "no_parent", {}
    yield "new-only", [s, new], [], "time_or_sequence", {}
    yield "missing-middle", [s, p], [200], "missing", {}
    yield "denied", [s, p], [200], "unavailable", dict(unavailable=[1])
    yield "before-sample", [s], [], "before_window", dict(start=BASE+301)
    yield "paused", [dict(s, first=BASE+500, last=BASE+700)], [], "gap", dict(
        pause=BASE+150, resume=BASE+490)
    yield "lost-not-exit", [s, row(2, 200, 1, current=False, pending=BASE+250,
                                     last=BASE+700)], [], "lifetime_unknown", {}
    yield "self", [dict(s, parent=3)], [], "cycle", {}
    yield "cycle", [s, dict(p, parent=3)], [200], "cycle", {}
    yield "two-possible", [s, p, row(2, 150, 0)], [], "ambiguous", {}
    yield "duplicate-key", [s, p, dict(p, parent=5)], [], "conflict", {}
    yield "future-exit", [s, dict(p, ended=BASE+990)], [], "conflict", {}
    yield "exit-before-child", [s, row(2, 200, 1, 299)], [], "time_or_sequence", {}
    yield "exit-tie", [s, row(2, 200, 1, 300)], [], "time_or_sequence", {}
    yield "birth-tie", [s, row(2, 300, 1, seq=250)], [], "time_or_sequence", {}
    yield "one-tick", [s, row(2, 299, 0)], [299], "no_parent", {}
    yield "bad-sequence", [s, dict(p, seq=390)], [], "time_or_sequence", {}
    yield "wrong-generation", [row(3, 301, 2), p], [], "target_missing", {}
    yield "deep", [dict(s, parent=4)]+[row(i, 303-i, i+1) for i in range(4, 45)], list(
        range(299, 267, -1)), "limit", {}


def run():
    root = Path(__file__).resolve().parent
    output = root/"evidence"/("replay-"+time.strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(4))
    output.mkdir(parents=True)
    results = {}
    for name, rows, expected, reason, extra in cases():
        data = dict(start=BASE, pause=0, resume=0, at=BASE+950, unavailable=[], rows=rows)
        data.update(extra)
        raw = json.dumps(data)
        reply = json.loads(subprocess.check_output(
            [sys.executable, "-IBS", root/"query.py", "3", str(BASE+300)],
            input=raw, text=True, timeout=8))
        (output/(name+".json")).write_text(json.dumps(dict(stream=data, reply=reply,
              expected=expected, reason=reason), indent=2))
        parents = [edge["parent"][1]-BASE for edge in reply["edges"]]
        assert parents == expected and reply["stop"] == dict(depth=len(expected)+1, reason=reason), name
        assert reply["action"] is None
        if name == "other-order":
            assert reply == results["old-exit-arrives-last"]
        results[name] = reply
    print(output.name, len(results), "passed")


if __name__ == "__main__":
    run()
