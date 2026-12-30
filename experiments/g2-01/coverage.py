"""Cross-check public PID presence with independent, bracketing PSAPI lists."""
import ctypes as c
import json
from pathlib import Path
import secrets
import subprocess
import sys
from time import perf_counter_ns as clock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench


def enum():
    size = 1024
    while size <= 1 << 20:
        pids = (c.c_ulong * size)()
        used = c.c_ulong()
        bench.check(bench.K.K32EnumProcesses(pids, c.sizeof(pids), c.byref(used)))
        if used.value < c.sizeof(pids):
            return [clock(), sorted(set(pids[:used.value//4])-{0})]
        size *= 2
    raise ValueError("truncated process list")


def verify(path):
    counts = dict(stable=0, found=0, keyed=0, complete=0, extra=0, denied=0, absent=0)
    pairs = json.loads((path/"lists.json").read_bytes())
    frames = (path/"public.jsonl").read_bytes().splitlines()
    assert len(pairs) == len(frames) == 8
    for line, ((before, a), (after, b)) in zip(frames, pairs):
        f = json.loads(line)
        assert before < f["start_ns"] <= f["end_ns"] < after
        stable = set(a) & set(b)
        actual = {r[0]: r for r in f["rows"] if r[0]}
        counts["stable"] += len(stable)
        counts["extra"] += len(actual.keys()-stable)
        counts["absent"] += len(stable-actual.keys())
        for pid in actual.keys() & stable:
            row = actual[pid]
            counts["found"] += 1
            counts["keyed"] += bool(row[1])
            counts["complete"] += None not in row[5:10]
            counts["denied"] += row[4] == "denied"
    print(path.name, counts)


def run():
    lock = bench.protected_lock()
    try:
        path = bench.ROOT/"evidence"/("lists-"+secrets.token_hex(6))
        path.mkdir(parents=True)
        args = bench.PY+[bench.ROOT/"observe.py", "--count", "8"]
        pairs = []
        first = enum()
        with subprocess.Popen(args, stdout=subprocess.PIPE) as p:
            with (path/"public.jsonl").open("xb") as out:
                for line in p.stdout:
                    pairs.append([first, enum()])
                    out.write(line)
                    first = enum()
        bench.dump(path/"lists.json", pairs)
        assert p.returncode == 0
        verify(path)
    finally:
        bench.check(bench.K.CloseHandle(lock))


if __name__ == "__main__":
    if not __debug__ or c.windll.shell32.IsUserAnAdmin():
        raise SystemExit("requires standard token, assertions enabled")
    if len(sys.argv) == 1:
        run()
    else:
        verify(bench.ROOT/"evidence"/sys.argv[1])
