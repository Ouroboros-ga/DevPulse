"""Independent controller. Never imports observer. Store evidence only in a fresh round."""
import argparse
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import secrets
import statistics
import subprocess as sp
import sys
import tempfile
import threading
from time import perf_counter_ns as clock, sleep

ROOT = Path(__file__).resolve().parent
PY = [sys.executable, "-ISB"]
K = c.WinDLL("kernel32", use_last_error=True)
U = c.c_ulonglong
H = c.c_void_p
SELF = H(-1)


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def dump(path, data):
    with Path(path).open("x", encoding="ascii") as f:
        json.dump(data, f, separators=(",", ":"))


def times(h):
    a, b, k, u = U(), U(), U(), U()
    check(K.GetProcessTimes(h, c.byref(a), c.byref(b), c.byref(k), c.byref(u)))
    return a.value, b.value, k.value+u.value


def sample(h):
    mem, io = (U*10)(), (U*6)()
    check(K.K32GetProcessMemoryInfo(h, mem, c.sizeof(mem)))
    check(K.GetProcessIoCounters(h, io))
    return [times(h)[2], mem[2], mem[9], io[3], io[4], mem[1]]


def system():
    a, b, d, utc = U(), U(), U(), U()
    mem = (U*8)()
    mem[0] = 64
    check(K.GlobalMemoryStatusEx(mem))
    check(K.GetSystemTimes(c.byref(a), c.byref(b), c.byref(d)))
    info = (U*14)()
    check(K.K32GetPerformanceInfo(info, c.sizeof(info)))
    K.GetSystemTimePreciseAsFileTime(c.byref(utc))
    return [a.value, b.value+d.value, mem[2], info[1]*info[10], utc.value]


def protected_lock():
    path = Path(os.environ["TEMP"])/"DevPulse-benchmark-344f274.lock"
    K.CreateFileW.restype = H
    handle = K.CreateFileW(str(path), 0xc0000000, 0, None, 4, 128, None)
    if handle == H(-1).value:
        raise SystemExit("benchmark unavailable, Win32 "+str(c.get_last_error()))
    return H(handle)


def collect(mode, phase):
    procs, raw, lives, arrivals = {}, [], {}, []
    tmp = Path("scratch")
    tmp.mkdir()
    first_self = sample(SELF)
    start = clock()
    interval = 1000 if mode in ("off", "discover", "soak") else int(mode)
    span = 90 if mode == "soak" else 14
    count = 0 if mode == "off" else span*1000//interval+1

    def launch(label, args, pipe=False):
        p = sp.Popen(args, stdin=sp.PIPE if pipe else sp.DEVNULL, stdout=sp.PIPE,
                     stderr=sp.DEVNULL, cwd=tmp, creationflags=sp.CREATE_NO_WINDOW)
        procs[label] = p
        h = H(int(p._handle))
        birth = times(h)[0]
        assert K.GetProcessId(h) == p.pid
        lives[label] = dict(pid=p.pid, birth=birth, launch=clock())
        return p

    def receive(p):
        with open("public.jsonl", "xb") as output:
            for line in p.stdout:
                arrivals.append([clock(), len(line)])
                output.write(line)

    def sleeper(label, seconds):
        launch(label, PY+["-c", f"import time; time.sleep({seconds})"])

    reader = None
    base = None
    error = None
    try:
        launch("work", PY+[ROOT/"worker.py"])
        sleeper("twin", 3.55)
        launch("ordinary", [Path(os.environ["SystemRoot"])/"System32"/"sort.exe"], True)
        base = clock()
        while True:
            t = clock()
            age = (t-base)/1e9
            if count and "observer" not in procs and age >= phase:
                args = PY+[ROOT/"observe.py", "--ms", str(interval), "--count", str(count)]
                if mode == "discover":
                    args.append("--discover")
                reader = threading.Thread(target=receive, args=(launch("observer", args),))
                reader.start()
            if age >= 3.9 and "restart" not in procs and procs["twin"].poll() is not None:
                sleeper("restart", 5.4)
            if age >= 6.55 and "short" not in procs:
                sleeper("short", .21)
            if age >= 10.8 and not procs["ordinary"].stdin.closed:
                procs["ordinary"].stdin.close()
            t = clock()
            values = {"self": sample(SELF)}
            for label, p in procs.items():
                if p.poll() is None:
                    try:
                        values[label] = sample(H(int(p._handle)))
                    except OSError:
                        if p.poll() is None:
                            raise
            sysdata = system()
            raw.append([t, clock(), sysdata, values])
            if age > span+phase+.35 and all(p.poll() is not None for p in procs.values()):
                break
            if age > span+phase+8:
                raise TimeoutError("no progress")
            sleep(.02)
    except BaseException as exc:
        error = type(exc).__name__
        raise
    finally:
        if "ordinary" in procs:
            procs["ordinary"].stdin.close()
        if reader:
            reader.join(span+10)
        for label, p in procs.items():
            code = p.wait(timeout=span+10)
            h = H(int(p._handle))
            birth, end, cpu = times(h)
            io = (U*6)()
            check(K.GetProcessIoCounters(h, io))
            lives[label].update(exit=end, code=code, cpu=cpu, write=io[4],
                                verified=birth == lives[label]["birth"] and end >= birth
                                and K.WaitForSingleObject(h, 0) == 0)
            p.stdout.close() if label != "work" else None
            p._handle.Close()
        marks = {}
        if "work" in procs:
            with procs["work"].stdout as pipe:
                if lives["work"]["code"] == 0:
                    marks = json.loads(pipe.read())
        clean = not any(tmp.iterdir())
        if clean:
            tmp.rmdir()
        dump("truth.json", dict(mode=mode, phase=phase, count=count, interval=interval,
             start=start, stop=clock(), marks=marks, lives=lives, arrivals=arrivals,
             clean=clean, error=error, samples=raw))
        final = sample(SELF)
        dump("controller.json", dict(cpu=final[0]-first_self[0], write=final[4]-first_self[4],
                                     peak=final[5], finish=clock()))
    assert clean and all(v["verified"] and not v["code"] for v in lives.values())
    assert len(arrivals) == count and marks and "short" in lives and "restart" in lives


def fingerprint(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and p.name != "manifest.json"}


def batch(rounds, soak):
    lock = protected_lock()
    try:
        path = ROOT/"evidence"/secrets.token_hex(6)
        path.mkdir(parents=True)
        print(path.name, flush=True)
        sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in ROOT.glob("*.py")}
        dump(path/"env.json", dict(win=sys.getwindowsversion().build, python=sys.version.split()[0],
             admin=False, cores=K.GetActiveProcessorCount(65535), sources=sources,
             rounds=rounds, soak=soak, temp_lock=True))
        modes = ["off", "discover", "500", "1000", "2000"]
        for i in range(rounds):
            order = modes[i%5:]+modes[:i%5]
            for mode in (["soak"] if soak else order[::(-1 if i%2 else 1)]):
                out = path/f"{i:02}-{mode}"
                out.mkdir()
                print(out.name, flush=True)
                sp.run(PY+[__file__, "--child", mode, "--phase", str([.12, .41, .73][i%3])],
                       cwd=out, check=True)
        dump(path/"manifest.json", fingerprint(path))
    finally:
        check(K.CloseHandle(lock))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--child")
    parser.add_argument("--phase", type=float)
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--soak", action="store_true")
    a = parser.parse_args()
    if c.windll.shell32.IsUserAnAdmin() or c.sizeof(H) != 8 or not __debug__:
        raise SystemExit("use standard x64 Python, no elevation or -O")
    if a.child:
        if Path.cwd().resolve().parent.parent != ROOT/"evidence":
            raise SystemExit("not in round directory")
        collect(a.child, a.phase)
    else:
        batch(a.rounds, a.soak)
