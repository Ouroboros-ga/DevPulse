"""Offline fault injection plus a real pause / resume / graceful stop drive."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import observe as o


def replay():
    t = (1_000_000_000, 10, 20, 30, 0)
    u = (1_500_000_000, 2_500_010, 532, 1054, 0)
    assert o.delta(t, u, None, 4) == ("ok", t[0], 12.5, 512, 1024, 1024., 2048.)
    assert o.delta(t, (*u[:4], 20_000_000), None, None)[2] == 12.5
    assert o.delta(t, (u[0], *t[1:]), None, 4)[2:] == (0,)*5
    for index in range(4):
        back = list(u)
        back[index] = t[index]-1
        assert o.delta(t, back, None, 4) == ("rollback", *o.EMPTY)
    assert o.delta(t, None, None, 4) == ("unavailable", *o.EMPTY)
    assert o.discontinuity(5, 6, 500, False) == "gap"
    assert o.discontinuity(750000002, 1, 500, False) == "gap"

    a, b = (100, 130000000000000000), (100, 130000000000000001)
    counts = (20, 1024, 2048, 40, 60)
    tables = [{a: counts}, {a: counts}, {b: counts}, {}, {b: counts},
              {b: counts}, {b: counts}, {b: counts}, {b: counts}]
    ticks = [x*1_000_000 for x in (0, 500, 1000, 1500, 2000, 3000, 3500, 4000, 4500)
             for _ in range(3)]
    stream = o.Stream(500, False)
    with (patch.object(o, "table", side_effect=tables),
          patch.object(o, "machine", return_value=None),
          patch.object(o, "clock", side_effect=ticks),
          patch.object(o, "watch", return_value=(None, "denied"))):
        frames = [stream.frame(i, paused=i == 7) for i in range(9)]
    for i, expected in enumerate(["first", "ok", "first", None, "first", "gap",
                                  "ok", "paused", "ok"]):
        frame = frames[i]
        if i in (2, 3):
            assert frame["gone"][0][4:] == [None, "lost"]
        if expected is None:
            assert not frame["rows"]
        else:
            row = frame["rows"][0]
            assert row[4] == "denied" and row[10] == expected
            assert row[1] == str((a if i < 2 else b)[1])
            if expected != "ok":
                assert row[11:] == list(o.EMPTY)
    stream.close()
    print("Replay OK: normalization, units, zero, rollback, unknown, PID reuse, lost, gap, pause")


def drive(doctor):
    secret = secrets.token_hex(16)
    count = 2 if doctor else 5
    args = [sys.executable, "-ISB", str(Path(__file__).with_name("observe.py")),
            "--ms", "500", "--count", str(count)]
    if not doctor:
        args += ["--pause-after", "2"]
    env = dict(os.environ, DEVPULSE_MOCK_TOKEN=secret)
    raw = subprocess.check_output(args, env=env)
    assert secret.encode() not in raw
    frames = [json.loads(line) for line in raw.splitlines()]
    assert len(frames) == count
    for i, f in enumerate(frames):
        assert f["version"] == "g2.1" and f["seq"] == i
        assert f["rows"] and f["end_ns"] >= f["start_ns"]
        row, = [r for r in f["rows"] if r[0] == os.getpid()]
        reason = ["first", "ok", "paused", "ok", "ok"][i]
        assert row[10] == f["system"]["state"] == reason
        if reason != "ok":
            assert row[11:] == list(o.EMPTY) and f["system"]["cpu_pct"] is None
        if i == 2:
            assert f["at_ns"]-frames[1]["at_ns"] >= 2_000_000_000
    if not doctor:
        folder = Path(__file__).parent/"evidence"/("pause-"+secrets.token_hex(6))
        folder.mkdir(parents=True)
        (folder/"public.jsonl").write_bytes(raw)
        print(folder.name)
    print("ready=true frames=", count, "clean=true")


if __name__ == "__main__":
    if not __debug__ or o.C.windll.shell32.IsUserAnAdmin():
        raise SystemExit("requires unelevated Python with assertions")
    replay()
    if "--live" in sys.argv or "--doctor" in sys.argv:
        drive("--doctor" in sys.argv)
