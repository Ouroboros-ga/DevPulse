"""Slow, bounded real PID reuse trial. Never choose a PID or open a process by PID."""
import argparse
import ctypes as c
import json
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from live import (H, K, ROOT, accounting, benchmark_lock, check, client, clock, now,
                  read_numbers, save, verify, win)
from batch import digest

K.CreateEventW.restype = H
POOL = 48
PERIOD = 1.0


def build(out):
    out.mkdir(parents=True)
    env = dict(os.environ, TMP=str(out), TEMP=str(out))
    for cc, src, name, libs in (("gcc", HERE/"pair.c", "pair.exe", ["-mwindows", "-lws2_32"]),
                                ("g++", ROOT/"observe.cpp", "observe.exe", ["-lntdll"])):
        sp.run([cc, "-O2", "-Wall", "-Wextra", "-Werror", "-static", src, "-o", name, *libs],
               cwd=out, env=env, check=True)


def sources(out):
    files = [HERE/"pair.c", HERE/"run.py", ROOT/"observe.cpp", ROOT/"query.py",
             ROOT/"live.py", ROOT/"batch.py", ROOT.parent/"g1-01/win.py",
             out/"pair.exe", out/"observe.exe"]
    return {p.name: digest(p) for p in files}


def send(p, command):
    p.stdin.write(command)
    p.stdin.flush()


class Pair:
    def __init__(self, work, record):
        self.work, self.t = work, record
        self.id = record["id"] = secrets.token_hex(16)
        self.event = H(K.CreateEventW(None, True, False, self.id))
        check(self.event and c.get_last_error() != 183)
        self.handle = H()
        self.p = None

    def launch(self, job, image):
        request = now()
        self.p = sp.Popen([image, "launch", self.id], cwd=self.work,
                          stdin=sp.PIPE, stdout=sp.PIPE, creationflags=sp.CREATE_NO_WINDOW)
        p = self.p
        check(K.AssignProcessToJobObject(job, win.handle(p)))
        self.t["launcher"] = dict(request=request, pid=p.pid, created=win.times(p)["created_ft"])
        send(p, b"G")
        parent, req, pid, born, source = map(int, p.stdout.readline().split())
        check(parent == p.pid)
        check(K.DuplicateHandle(win.handle(p), H(source), H(-1), c.byref(self.handle),
                                0x101000, False, 0), "copy original child handle")
        self.t["service"] = dict(parent=parent, request=req, pid=pid, created=born)
        self.t["port"], = read_numbers(self.work/self.id, 1)
        self.t["initial"] = self.probe()

    def probe(self):
        return client(self.handle, self.t["service"], self.t["port"], self.id)

    def release(self):
        p = self.p
        if p is not None:
            if p.poll() is None:
                send(p, b"X")
            p.wait(18)
            verify(win.handle(p), self.t["launcher"], True)
            p.stdin.close()
            p.stdout.close()
            p._handle.Close()
            self.p = None
            self.t["released"] = now()
            self.t["survived"] = self.probe()

    def close(self):
        try:
            self.release()
        finally:
            check(K.SetEvent(self.event))
            K.CloseHandle(self.event)
            if self.handle:
                verify(self.handle, self.t["service"], True)
                K.CloseHandle(self.handle)
                self.handle = H()
            (self.work/self.id).unlink(missing_ok=True)


def capture(base, label, observers, old, other=None):
    record = dict(before=old.probe())
    if other:
        record["other_before"] = other.probe()
    for mode, p in observers.items():
        start = clock()
        send(p, b"Q")
        raw = p.stdout.readline()
        check(raw and p.poll() is None, "observation")
        (base/f"{label}-{mode}.stream.json").write_bytes(raw)
        svc = old.t["service"]
        reply = sp.check_output([sys.executable, "-IBS", ROOT/"query.py",
                                 str(svc["pid"]), str(svc["created"])],
                                input=raw, cwd=ROOT, timeout=6)
        record[mode+"_ms"] = (clock()-start)/1e6
        (base/f"{label}-{mode}.query.json").write_bytes(reply)
    record["after"] = old.probe()
    if other:
        record["other_after"] = other.probe()
    return record


def run(base, out, limit, extended):
    lock = benchmark_lock()
    work = base/"scratch"
    work.mkdir()
    name = "Local\\DPR"+secrets.token_hex(16)
    job = H(K.CreateJobObjectW(None, name))
    check(job and c.get_last_error() != 183)
    observers, active, pairs = {}, [], []
    truth = dict(limit=limit, pool=POOL, period=PERIOD, pairs=pairs, match=None,
                 extended=extended,
                 sources=sources(out), windows=list(sys.getwindowsversion()),
                 python=sys.version, elevated=False, start=now())
    try:
        for mode in ("history", "current"):
            p = observers[mode] = sp.Popen([out/"observe.exe", name, mode], cwd=out,
                                          stdin=sp.PIPE, stdout=sp.PIPE,
                                          creationflags=sp.CREATE_NO_WINDOW)
            check(p.stdout.readline().strip() == b"ready")
        previous = 0
        for i in range(limit):
            time.sleep(max(0, previous+PERIOD-time.monotonic()))
            # Long window keeps the first 47 waiting services. The last slot
            # tests new allocations at the same low rate. Retire before self-timeout.
            if extended:
                while active and clock()-active[0].t["begin_ns"] >= 210_000_000_000:
                    active.pop(0).close()
            elif len(active) >= POOL:
                active.pop(0).close()
            check(len(active) < POOL)
            previous = time.monotonic()
            t = dict(index=i, begin_ns=clock())
            pairs.append(t)
            new = Pair(work, t)
            active.append(new)
            new.launch(job, out/"pair.exe")
            time.sleep(.1)
            # Truth selects the service to query, never an input edge.
            hit = next(((old, role) for old in active[:-1] for role in ("launcher", "service")
                        if old.t["launcher"]["pid"] == t[role]["pid"]), None)
            if hit:
                old, role = hit
                print("natural collision", i+1, role, flush=True)
                match = truth["match"] = dict(old=old.t["index"], new=i, role=role)
                match["during"] = capture(base, "during", observers, old, new)
                active.remove(new)
                new.close()
                time.sleep(.1)
                match["after"] = capture(base, "after", observers, old)
                break
            new.release()
            if extended and len(active) == POOL and i+1 != limit:
                active.pop().close()
            if i == 0 or (i+1) % 30 == 0:
                print("checked", i+1, flush=True)
                save(base/"progress.json", truth)
        else:
            truth["no_match"] = capture(base, "control", observers, active[-1])
    finally:
        for p in observers.values():
            if p.poll() is None:
                send(p, b"X")
            check(p.wait(10) == 0, "observer exit")
        for b in active:
            if b.p is None:
                check(K.SetEvent(b.event))
        for b in active:
            b.close()
        for _ in range(100):
            try:
                truth["job"] = accounting(job)
                break
            except RuntimeError:
                time.sleep(.02)
        K.CloseHandle(job)
        K.CloseHandle(lock)
        truth["remaining"] = win.listeners([b["port"] for b in pairs if "port" in b])
        work.rmdir()
        truth["end"] = now()
        truth["clean"] = not truth["remaining"] and "job" in truth and not work.exists()
        save(base/"truth.json", truth)
    check(truth["clean"])
    save(base/"manifest.json", {p.name: digest(p) for p in base.glob("*.json")})
    print(base.name, "match" if truth["match"] else "no collision", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=360)
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    check(1 <= args.limit <= 600 and not c.windll.shell32.IsUserAnAdmin(), "bounds or token")
    stamp = "reuse-"+time.strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(4)
    base = ROOT/"evidence"/stamp
    out = ROOT/".local"/stamp
    base.mkdir(parents=True)
    print(stamp, flush=True)
    build(out)
    run(base, out, args.limit, args.extended)
