"""Windows controller. No candidate imports. Its only evidence is the query CLI's stdout."""
import ctypes as c
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess as sp
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "g1-01"))
import win

K = win.kernel
H = c.c_void_p
K.CreateJobObjectW.restype = H
K.GetProcessId.restype = c.c_ulong
K.CreateFileW.restype = H
clock = time.perf_counter_ns
MODES = ("off", "current", "history")
PLANS = dict(live="hold", parallel="hold", retained="hold", fast="quick",
             middle="middle", late="quick", pause="quick")
CANARY = "dp-private-" + secrets.token_hex(16)


def check(ok, message="Win32 call failed"):
    if not ok:
        raise RuntimeError(message, c.get_last_error())


def save(path, value):
    data = json.dumps(value, indent=2)
    check(CANARY not in data, "unsafe output")
    path.write_text(data + "\n", encoding="utf8")


def now():
    t = c.c_uint64()
    K.GetSystemTimePreciseAsFileTime(c.byref(t))
    return t.value


def benchmark_lock():
    path = Path(os.environ["TEMP"]) / "DevPulse-benchmark-344f274.lock"
    for _ in range(601):
        h = K.CreateFileW(str(path), 0xc0000000, 0, None, 4, 128, None)
        if h != H(-1).value:
            return H(h)
        check(c.get_last_error() == 32, "benchmark lock unavailable")
        time.sleep(1)
    raise TimeoutError("benchmark lock busy")


def read_numbers(path, count):
    for _ in range(500):
        if path.exists():
            data = path.read_text()
            if data.endswith("\n") and len(data.split()) == count:
                return list(map(int, data.split()))
        time.sleep(.01)
    raise TimeoutError(path.name)


def times(h):
    t = (c.c_uint64 * 4)()
    check(K.GetProcessTimes(h, *(c.byref(t, i*8) for i in range(4))))
    return t[0], t[1]


def verify(h, record, final=False):
    check(K.GetProcessId(h) == record["pid"], "handle pid")
    if final:
        check(K.WaitForSingleObject(h, 20000) == 0, "wait")
    else:
        check(K.WaitForSingleObject(h, 0) == 258, "service died")
    created, end = times(h)
    check(created == record["created"], "handle identity changed")
    if final:
        code = c.c_ulong()
        check(K.GetExitCodeProcess(h, c.byref(code)) and code.value == 0 and end > created,
              "bad exit")
        record.update(ended=end, code=code.value, final_created=created)


def client(h, service, port, expected):
    verify(h, service)
    nonce = secrets.token_hex(16)
    with socket.create_connection(("127.0.0.1", port), 2) as conn:
        conn.sendall(nonce.encode())
        answer = conn.makefile("rb").readline(128).decode("ascii").split()
    check(answer == [expected, str(service["pid"]), nonce], "independent response")
    verify(h, service)
    return dict(at=now(), nonce=nonce, response=answer)


def cycles(process):
    result = c.c_uint64()
    check(K.QueryProcessCycleTime(win.handle(process), c.byref(result)))
    return result.value


def accounting(job):
    # JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION
    data = (c.c_uint64 * 12)()
    check(K.QueryInformationJobObject(job, 8, data, c.sizeof(data), None))
    fields = c.cast(data, c.POINTER(c.c_uint32))
    check(fields[10] == 0, "job still active")
    return dict(cpu_ms=(data[0]+data[1])/10000, write=data[10], processes=fields[9])


def trial(path, case, mode, build):
    path.mkdir()
    work = path / "scratch"
    work.mkdir()
    image = build / "target.exe"
    job_name = "Local\\DPL" + secrets.token_hex(16)
    job = H(K.CreateJobObjectW(None, job_name))
    check(job and c.get_last_error() != 183, "job collision")
    count = 2 if case == "parallel" else 1
    shell = observer = None
    handles, paths, readings = [], [], []
    truth = dict(case=case, mode=mode, branches=paths, checks=[], clean=False)
    start = clock()

    def command(op, expected=None):
        observer.stdin.write(op)
        observer.stdin.flush()
        answer = observer.stdout.readline()
        check(answer and CANARY.encode() not in answer and
              (expected is None or answer.strip() == expected), "observer protocol")
        readings.append(win.memory(observer).rss)
        return answer

    def observe():
        nonlocal observer
        observer = sp.Popen([build/"observe.exe", job_name, mode], stdin=sp.PIPE,
                            stdout=sp.PIPE, cwd=build, creationflags=sp.CREATE_NO_WINDOW)
        check(observer.stdout.readline().strip() == b"ready", "observer failed")

    def shell_exit():
        lines = shell.stdout.read().decode("ascii").splitlines()
        check(shell.wait() == 0 and len(lines) == count, "shell truth")
        verify(win.handle(shell), root, True)
        for line, branch in zip(lines, paths):
            parent, request, pid, birth, end, code, cpu = map(int, line.split())
            check(parent == shell.pid and pid == branch["launcher"]["parent"]
                  and code == 0, "shell operation")
            branch["relay"] = dict(pid=pid, request=request, created=birth, ended=end,
                                   parent=parent, code=code, cpu_ticks=cpu)

    def checkpoint(stage):
        time.sleep(.085)
        for b in paths:
            h = b["handle"]
            svc = b["service"]
            row = dict(stage=stage, id=b["id"])
            row["before"] = client(h, svc, b["port"], b["id"])
            if observer:
                begin = clock()
                raw = command(b"Q")
                captured = clock()
                # The CLI receives only this observation and the selected live instance.
                cli = sp.Popen([sys.executable, "-IBS", ROOT/"query.py",
                                str(svc["pid"]), str(svc["created"])],
                               stdin=sp.PIPE, stdout=sp.PIPE, cwd=build)
                out, _ = cli.communicate(raw)
                finish = clock()
                check(not cli.returncode and CANARY.encode() not in out, "query failed")
                row.update(capture_ms=(captured-begin)/1e6, cli_ms=(finish-captured)/1e6,
                           query_cpu_ms=win.times(cli)["cpu_ms"], query_write=win.counters([cli])[1])
                prefix = f"{stage}-{len(truth['checks'])}"
                (path/(prefix+".stream.json")).write_bytes(raw)
                (path/(prefix+".query.json")).write_bytes(out)
                row["file"] = prefix
            row["after"] = client(h, svc, b["port"], b["id"])
            truth["checks"].append(row)

    try:
        if mode != "off" and case != "late":
            observe()
            if case == "pause":
                command(b"P", b"paused")
        for i in range(1, count+1):
            tag = secrets.token_hex(16)
            (work/f"id{i}").write_text(tag)
            paths.append(dict(id=tag))
        ps = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        request = now()
        shell = sp.Popen([ps, "-NoProfile", "-NonInteractive", "-File", ROOT/"shell.ps1",
                          image, str(os.getpid()), str(win.times(None)["created_ft"]),
                          str(count), PLANS[case]], cwd=work, env=dict(os.environ, DP_MOCK=CANARY),
                         stdin=sp.PIPE, stdout=sp.PIPE, creationflags=sp.CREATE_NO_WINDOW)
        root = truth["shell"] = dict(pid=shell.pid, request=request, created=win.times(shell)["created_ft"])
        check(K.AssignProcessToJobObject(job, win.handle(shell)), "private job")
        shell.stdin.write(b"go\n")
        shell.stdin.close()
        for i, b in enumerate(paths, 1):
            for parent, child in (("relay", "launcher"), ("launcher", "service")):
                p, req, pid, born, handle = read_numbers(work/f"{parent}{i}", 5)
                h = H(handle)
                handles.append(h)
                check(K.GetProcessId(h) == pid and times(h)[0] == born, "original handle")
                b[child] = dict(parent=p, request=req, pid=pid, created=born)
                b[child+"_handle"] = h
            b["port"], = read_numbers(work/f"port{i}", 1)
            b["handle"] = b["service_handle"]
        if PLANS[case] == "hold":
            checkpoint("live")
        if case == "middle":
            shell_exit()
            checkpoint("middle")
            (work/"release").touch()
        else:
            (work/"release").touch()
            shell_exit()
        for b in paths:
            verify(b["launcher_handle"], b["launcher"], True)
        if mode != "off":
            if case == "late":
                observe()
            if case == "pause":
                command(b"R", b"resumed")
        if case not in ("live", "parallel", "middle"):
            checkpoint("after")
        else:
            for b in paths:
                b["survived"] = client(b["handle"], b["service"], b["port"], b["id"])
    finally:
        (work/"release").touch()
        (work/"stop").touch()
        if observer:
            peak = win.memory(observer).peak if observer.poll() is None else 0
            if observer.poll() is None:
                observer.stdin.write(b"X")
                observer.stdin.close()
            rc = observer.wait(5)
            cpu, written = win.counters([observer])
            truth["observer"] = dict(cpu_ms=cpu, cycles=cycles(observer), write=written, rss=readings,
                                     peak=peak, code=rc)
        if shell:
            shell.wait(22)
        for h in handles:
            check(K.WaitForSingleObject(h, 20000) == 0)
        for b in paths:
            if "service_handle" in b:
                verify(b["service_handle"], b["service"], True)
            for key in ("handle", "service_handle", "launcher_handle"):
                b.pop(key, None)
        for h in handles:
            K.CloseHandle(h)
        for _ in range(100):
            try:
                truth["job"] = accounting(job)
                break
            except RuntimeError:
                time.sleep(.02)
        K.CloseHandle(job)
        truth["elapsed_ms"] = (clock()-start)/1e6
        ports = [b["port"] for b in paths if "port" in b]
        truth["remaining"] = win.listeners(ports)
        if work.resolve().parent != path.resolve():
            raise ValueError("unexpected work directory")
        for file in work.iterdir():
            if file.name in ("release", "stop") or file.name in {
                    f"{name}{i}" for name in ("id", "port", "relay", "launcher") for i in (1,2)}:
                file.unlink()
        work.rmdir()
        truth["clean"] = ("job" in truth and not truth["remaining"] and
                          not work.exists() and (not observer or observer.returncode == 0))
        save(path/"truth.json", truth)
    check(truth["clean"], "cleanup")
    return truth
