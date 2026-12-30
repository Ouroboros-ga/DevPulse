"""Independent Windows launch controller. Nothing from this module runs in the candidate."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

import score

HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
EVIDENCE = HERE / "evidence"
ENV = {"SystemRoot": os.environ["SystemRoot"]}
PY = sys.executable
FLAGS = subprocess.CREATE_NO_WINDOW
# Reuse only the independent G1-01 Windows measurement helper.
sys.path.insert(0, str(HERE.parent / "g1-01"))
import win
sys.path.pop(0)


def require(condition, why):
    if not condition:
        raise ValueError(why)


def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clock():
    return time.time_ns() // 100 + win.EPOCH


def exchange(proc, challenge):
    proc.stdin.write(f"{challenge}\n".encode())
    proc.stdin.flush()
    pid, response = map(int, proc.stdout.readline().split())
    require(pid == proc.pid and proc.poll() is None, "service lost")
    return response


class Workload:
    def __init__(self, root, token, fixture):
        self.exe = root / f"dp{token}.exe"
        shutil.copyfile(LOCAL / fixture, self.exe)
        self.live = {}
        self.truth = []

    def launch(self, scenario, ms, code=0):
        require(len(self.live) < 10, "fixture concurrency cap")
        challenge = secrets.randbelow(2**30)
        item = dict(scenario=scenario, sleep_ms=ms, requested_code=code, exe=str(self.exe),
                    challenge=challenge, request_ft=clock(), launched=False)
        self.truth.append(item)
        proc = subprocess.Popen([str(self.exe), str(ms), str(code), str(challenge)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=self.exe.parent, env=ENV, creationflags=FLAGS)
        self.live[proc] = item
        item.update(launched=True, pid=proc.pid, returned_ft=clock(), created_ft=win.times(proc)["created_ft"])
        pid, response = map(int, proc.stdout.readline().split())
        item.update(ready_ft=clock(), response=response)
        require(pid == proc.pid and response == challenge, "wrong target")
        return proc

    def reap(self, proc):
        item = self.live[proc]
        proc.stdin.close()  # private EOF for the service, timed fixtures finish themselves
        code = proc.wait(timeout=24)
        proc.stdout.close()
        result = win.times(proc)
        item.update(code=code, waited_ft=clock(), exited_ft=result["exited_ft"],
                    final_created_ft=result["created_ft"], cpu_ms=result["cpu_ms"],
                    written=win.counters([proc])[1])
        del self.live[proc]
        require(code == item["requested_code"] and result["created_ft"] == item["created_ft"]
                and result["exited_ft"] > result["created_ft"], "unverified target exit")

    def close(self):
        for proc in list(self.live):
            if not proc.stdin.closed:
                proc.stdin.close()
        for proc in list(self.live):
            self.reap(proc)


class Observer:
    """One temporary process. Public commands P, R and X carry no target data."""
    def __init__(self, mode, token, cwd, state, bridge=None):
        self.state = state
        self.lines = []
        self.bridge = bridge
        if bridge:
            self.proc = None
            state["observer"] = dict(pid=bridge.pid, channel=True)
            routes = {"etw": b"E", "etw100": b"F", "mix": b"M",
                      "kernelMix10": b"1", "kernelMix25": b"2", "kernelMix100": b"3",
                      "etwCommon": b"C", "etwCommon64": b"L", "etwProbe": b"P",
                      "etwWide": b"W", "etwWide100": b"B", "mixWide": b"A", "kernel100": b"K"}
            bridge.send(routes[mode] + token.encode())
            return
        self.proc = subprocess.Popen([str(LOCAL / "observer.exe"), mode, token],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=cwd, env=ENV, creationflags=FLAGS)
        state["observer"] = dict(pid=self.proc.pid, created_ft=win.times(self.proc)["created_ft"])

    def send(self, value):
        if self.bridge:
            return self.bridge.send(value)
        self.proc.stdin.write(value)
        self.proc.stdin.flush()

    def read(self):
        if self.bridge:
            return self.bridge.read()
        return self.proc.stdout.readline()

    def receive(self, expected):
        def checked(pairs):
            fields = dict(pairs)
            allowed = {"op", "at", "pid", "born", "end", "code", "samples", "elevated",
                       "inaccessible", "lost", "buffers_lost", "decode_errors", "process_rc",
                       "check_rc", "stop_rc", "rc", "stage", "cpu_ft", "write_bytes",
                       "resident", "peak", "rss_samples", "allocated", "buffer_kb", "buffers_written",
                       "delivered", "callbacks", "provider_records", "markers", "marker_rc", "stamp"}
            require(fields.keys() <= allowed and len(pairs) == len(fields), "unsafe fields")
            for key, value in fields.items():
                if key == "op":
                    require(value in ("open", "close", "pause", "resume", "blocked", "sample",
                                      "wait", "start", "stop", "kstart", "kstop"), "unsafe operation")
                elif key == "stage":
                    require(value in ("start", "open", "enable"), "unsafe stage")
                else:
                    require(type(value) is int and 0 <= value < 2**64, "unsafe value")
            return fields

        while len(self.lines) < 18000:
            raw = self.read()
            require(raw and len(raw) < 1024, "missing or oversized public message")
            event = json.loads(raw, object_pairs_hook=checked)
            require(isinstance(event, dict), "invalid public message")
            self.lines.append(raw)
            if event["op"] == expected or event["op"] == "blocked":
                return event
            require(expected == "close" and event["op"] in ("sample", "wait", "start", "stop", "kstart", "kstop"),
                    "unexpected event order")
        raise ValueError("oversized stream")

    def close(self):
        if self.bridge:
            event = self.state.get("close", self.state.get("open", {}))
            self.state["observer"]["released"] = (event.get("op") in ("blocked", "close")
                                                   and event.get("stop_rc") == 0)
            return
        self.proc.stdin.close()
        self.proc.stdout.close()
        code = self.proc.wait(timeout=50)
        final = win.times(self.proc)
        record = self.state["observer"]
        record.update(code=code, exited_ft=final["exited_ft"])
        require(record["created_ft"] == final["created_ft"] and code in (0, 3), "observer failed")


def gap_case(work, service, observer, state):
    gone = work.launch("lost_in_pause", 0)
    time.sleep(1.27)
    observer.send(b"P")
    state["pause"] = observer.receive("pause")
    work.reap(gone)
    work.reap(work.launch("inside_pause", 70))
    late = work.launch("born_in_pause", 0)
    time.sleep(0.04)
    observer.send(b"R")
    state["resume"] = observer.receive("resume")
    survivor = work.launch("outlives", 0)
    work.reap(work.launch("after_resume", 1170, 7))
    work.reap(late)
    work.reap(service)
    time.sleep(1.18)
    require(exchange(survivor, 1928) == 1928, "survivor unavailable")


class Meter:
    """Account for the whole controlled group; retain individual observer cost too."""
    def __init__(self):
        self.before = win.counters([None])
        self.start = time.monotonic()
        self.samples = []

    def sample(self, work, observer):
        group = win.memory(None).rss
        for proc in list(work.live):
            if proc.poll() is not None:
                work.reap(proc)
            else:
                group += win.memory(proc).rss
        child = win.memory(observer.proc) if observer and observer.proc else None
        self.samples.append([clock(), group, child.rss if child else 0, child.peak if child else 0])

    def cost(self, work, observer):
        from statistics import median
        duration = (time.monotonic() - self.start) * 1000
        cpu, written = win.counters([None])
        cpu += sum(t["cpu_ms"] for t in work.truth) - self.before[0]
        written += sum(t["written"] for t in work.truth) - self.before[1]
        memory = [g for _, g, c, p in self.samples]
        workload = dict(workload_cpu_ms=cpu, workload_write_bytes=written)
        candidate = None
        if observer:
            footer = observer.state["close"]
            # Counters are read just before the final fixed-schema footer.
            candidate = dict(cpu_ms=footer["cpu_ft"] / 10000, rss_bytes=footer["resident"],
                             write_bytes=footer["write_bytes"] + len(observer.lines[-1]),
                             peak_bytes=footer["peak"], samples=footer["rss_samples"])
            cpu += candidate["cpu_ms"]
            written += candidate["write_bytes"]
            if observer.proc:
                full_cpu, full_io = win.counters([observer.proc])
                candidate.update(process_cpu_ms=full_cpu, process_write_bytes=full_io,
                                 process_peak_bytes=max(s[3] for s in self.samples))
        # Group memory is controller plus targets. Report observer memory separately.
        return dict(cpu_ms=cpu, write_bytes=written, elapsed_ms=duration, rss_bytes=median(memory),
                    peak_bytes=max(memory), samples=self.samples, candidate=candidate, **workload)


def settle(work, observer, meter, state):
    """A requested sleep is not an upper bound on the measured target lifetime."""
    start = time.monotonic()
    state["extension_ms"] = 0
    if not work.live:
        return
    while work.live:
        require(time.monotonic() - start < 12, "fixture still active")
        time.sleep(0.025)
        meter.sample(work, observer)
    # Include a complete automatic ETW delivery interval after the delayed exit.
    time.sleep(1.15)
    state["extension_ms"] = (time.monotonic() - start) * 1000


def matrix(work, service, observer, state, meter):
    # Four back-to-back light starts, six strictly sequential restarts, no stress loop.
    import random
    rand = random.Random(state["seed"])
    plan = [(40, "long", 10400), (405, "long", 10400), (850, "restart", 0),
            (1900, "release", 0), (2100, "cluster", 0), (4475, "concurrent", 0)]
    sleeps = [1, 6, 14, 26, 45, 65, 130, 420] * 4
    rand.shuffle(sleeps)
    for i, ms in enumerate(sleeps):
        plan.append((125 + i * 295 + rand.randrange(125), "mixed", ms))
    start = time.monotonic()

    def until(ms):
        while True:
            meter.sample(work, observer)
            remaining = start + ms / 1000 - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.025, remaining))

    state["planned"] = sorted(plan)
    for at, scenario, ms in state["planned"]:
        until(at)
        if scenario == "release":
            work.reap(service)
        elif scenario == "restart":
            for length in (2, 10, 31, 45, 62, 74):
                work.reap(work.launch(scenario, length, 7 if length == 31 else 0))
        elif scenario in ("cluster", "concurrent"):
            durations = (22, 50, 145, 335) if scenario == "cluster" else (1130, 1295, 1860)
            for length in durations:
                work.launch(scenario, length)
        else:
            work.launch(scenario, ms)
    until(12100)
    settle(work, observer, meter, state)
    require(not work.live and len(work.truth) == 48, "workload incomplete")


def continuity(work, service, state):
    # One sleeping target at a time. Do not attempt to influence Windows PID allocation.
    time.sleep(0.18)
    work.reap(service)
    seen = {service.pid}
    state["natural_reuse"] = False
    for i in range(state["limit"]):
        before = time.monotonic()
        work.reap(work.launch("continuity", 145, 7 if i % 2 else 0))
        pid = work.truth[-1]["pid"]
        if pid in seen:
            state["natural_reuse"] = True
            break
        seen.add(pid)
        time.sleep(max(0, 1 - (time.monotonic() - before)))
    time.sleep(0.18)


def short_workload(work, service, observer, state, meter):
    import random
    rng = random.Random(state["seed"])
    time.sleep(0.18)
    work.reap(service)
    jobs = ["transient"] * 24
    if state["case"] == "boundary":
        jobs = ["immediate", "brief"] * 24
        rng.shuffle(jobs)
    for job in jobs:
        time.sleep(rng.uniform(0.10, 0.26))
        proc = work.launch(job, 0)
        if job == "brief":
            time.sleep(0.006)
        work.reap(proc)
        meter.sample(work, observer)
    time.sleep(1.15 if state["case"] == "boundary" else 0.25)


def drive(work, service, mode, token, root, state, out, bridge):
    cwd = root / "observer"
    cwd.mkdir()
    meter = Meter()
    if mode == "baseline":
        if state["case"] == "boundary":
            short_workload(work, service, None, state, meter)
        else:
            matrix(work, service, None, state, meter)
        state["cost"] = meter.cost(work, None)
        return
    observer = Observer(mode, token, cwd, state, bridge)
    try:
        opening = state["open"] = observer.receive("open")
        require(opening["elevated"] == int(bool(bridge and bridge.consent)), "wrong token")
        if opening["op"] == "blocked":
            state["blocked"] = True
            require(opening["stop_rc"] == 0, "trace cleanup failed")
            return
        state["ready_ms"] = (time.monotonic() - meter.start) * 1000
        try:
            if state["case"] == "matrix":
                matrix(work, service, observer, state, meter)
            elif state["case"] == "gap":
                gap_case(work, service, observer, state)
            elif state["case"] == "continuity":
                continuity(work, service, state)
            elif state["case"] in ("transient", "boundary"):
                short_workload(work, service, observer, state, meter)
            elif state["case"] == "check":
                for ms in (180, 250, 410):
                    work.launch("check", ms)
                time.sleep(0.07)
                work.reap(service)
                settle(work, observer, meter, state)
        finally:
            observer.send(b"X")
            closing = state["close"] = observer.receive("close")
            require(closing["stop_rc"] == closing["process_rc"] == 0, "trace did not close")
            if mode.startswith(("etw", "mix", "kernel")):
                require(closing["check_rc"] == 4201, "session absence unverified")
    finally:
        observer.close()
        (out / "stream.jsonl").write_bytes(b"".join(observer.lines))
        if meter.samples and not work.live and "close" in state:
            state["cost"] = meter.cost(work, observer)
    start = time.perf_counter_ns()
    query = subprocess.run([PY, "-IBS", str(HERE / "query.py"), str(out / "stream.jsonl")],
                           stdin=subprocess.DEVNULL, capture_output=True, cwd=cwd, env=ENV,
                           creationflags=FLAGS)
    state["query_ms"] = (time.perf_counter_ns() - start) / 1e6
    require(query.returncode == 0, "history query failed")
    candidate = json.loads(query.stdout)
    (out / "candidate.json").write_bytes(query.stdout)
    return candidate


def trial(mode, case="gap", seed=1, bridge=None, limit=540):
    require(not ctypes.windll.shell32.IsUserAnAdmin(), "ordinary controller required")
    for directory in (EVIDENCE, LOCAL):
        directory.mkdir(exist_ok=True)
        require(directory.resolve() == directory, "redirected experiment directory")
    run = time.strftime("%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(5)
    out = EVIDENCE / run
    out.mkdir()
    state = dict(run=run, mode=mode, case=case, seed=seed, limit=limit, ready=False, clean=False, complete=None,
                 windows=list(sys.getwindowsversion()[:3]), processors=os.cpu_count(),
                 python=sys.version, elevated=False)
    work = None
    try:
        state["fixture"] = "target-windowless.exe" if case == "boundary" else "target.exe"
        state["sha256"] = {str(p.relative_to(HERE.parent)): digest(p) for p in [
            *HERE.glob("*.py"), HERE / "observer.cpp", HERE / "target.c", HERE / "build.ps1",
            Path(win.__file__), LOCAL / state["fixture"], LOCAL / "observer.exe"]}
        tmp = tempfile.TemporaryDirectory(dir=LOCAL, prefix="trial-", delete=False)
        root = Path(tmp.name)
        original = root.stat()
        require(root.resolve() == root and root.parent == LOCAL, "unsafe working directory")
        try:
            token = secrets.token_hex(5)[:9]
            work = Workload(root, token, state["fixture"])
            require(digest(work.exe) == state["sha256"][str((LOCAL / state["fixture"]).relative_to(HERE.parent))],
                    "fixture copy differs")
            service = work.launch("preexisting", 0)
            challenge = secrets.randbelow(2**30)
            state["doctor"] = dict(challenge=challenge, response=exchange(service, challenge))
            require(state["doctor"]["response"] == challenge, "doctor mismatch")
            state["ready"] = True
            if mode != "doctor":
                observed = drive(work, service, mode, token, root, state, out, bridge)
        finally:
            if work:
                work.close()
            require(root.resolve() == root and os.path.samestat(original, root.stat()),
                    "replaced working directory")
            tmp.cleanup()
            state["clean"] = bool(work and not work.live and not root.exists()
                                  and ("observer" not in state or state["observer"].get("exited_ft")
                                       or state["observer"].get("released"))
                                  and all(t.get("exited_ft") and t.get("created_ft") ==
                                          t.get("final_created_ft") for t in work.truth))
        if mode not in ("doctor", "baseline") and case != "permission" and not state.get("blocked"):
            report = score.compare(work.truth, observed)
            save(out / "score.json", report)
            state["complete"] = report["complete"]
    except Exception as exc:
        state["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    finally:
        save(out / "truth.json", work.truth if work else [])
        save(out / "run.json", state)
    public = {k: state.get(k) for k in ("run", "mode", "ready", "clean", "complete", "error")}
    print(json.dumps(public), flush=True)
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--doctor", action="store_true")
    choice.add_argument("--mode", choices=("baseline", "poll25", "poll100", "poll1000", "watch25",
                                           "watch100", "etw", "etw100", "mix",
                                           "etwCommon", "etwCommon64", "lite10", "lite25", "lite100",
                                           "timer10", "timer5", "etwProbe", "etwWide", "etwWide100",
                                           "mixWide", "kernel100", "kernelMix10", "kernelMix25", "kernelMix100"))
    parser.add_argument("--case", choices=("gap", "matrix", "check", "continuity", "transient", "boundary"),
                        default="matrix")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.mode == "baseline" and args.case not in ("matrix", "boundary"):
        parser.error("baseline requires the matrix or boundary case")
    # Keep the observation in one bounded export, including repeated snapshots.
    ceiling = {"lite25": 600, "timer10": 240}.get(args.mode, 0)
    if args.limit is None:
        args.limit = 240 if args.mode == "timer10" else 540
    if args.case == "continuity" and not 1 <= args.limit <= ceiling:
        parser.error("continuity requires lite25 (1..600) or timer10 (1..240)")
    result = trial("doctor" if args.doctor else args.mode, args.case, args.seed, limit=args.limit)
    if result.get("blocked") and result["clean"] and not result.get("error"):
        sys.exit(3)
    sys.exit(0 if result["ready"] and result["clean"] and not result.get("error") else 1)
