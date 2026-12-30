"""Independent controller shared by the two verification tracks. No candidate imports."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
from queue import Queue
import secrets
import socket
import subprocess as sp
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "g1-01"))
import win

PY = [sys.executable, "-IBS"]
SECRET = "sk-fake-devpulse-00000000000000000000000"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    text = json.dumps(data, ensure_ascii=True, indent=1)
    check(SECRET not in text, "credential exposure")
    path.write_text(text, encoding="utf8")


def reader(pipe):
    queue = Queue()

    def read():
        try:
            for line in pipe:
                queue.put(line)
        finally:
            queue.put(b"")

    threading.Thread(target=read, daemon=True).start()
    return lambda: queue.get(timeout=8)


class Lab:
    def __init__(self, folder, tmp, doctor=False):
        check(not ctypes.windll.shell32.IsUserAnAdmin() and sys.maxsize > 2**32,
              "use ordinary Windows x64")
        self.out = folder / "evidence" / secrets.token_hex(8)
        self.out.mkdir(parents=True)
        self.tmp = tmp
        self.log = dict(windows=platform.platform(), python=sys.version, elevated=False,
                        doctor=doctor, actions=[], costs=[], exits=[], clean=False,
                        sources={f.name: digest(f) for f in folder.glob("*.py")})
        self.services = []
        self.bound = []
        print("run", self.out.name, flush=True)

    def launch(self, directory=None, entry=None, relative=False):
        cwd = directory or self.tmp
        script = entry or HERE / "service.py"
        p = sp.Popen([*PY, script.name if relative else script, "--token=" + SECRET],
                     cwd=cwd, stdin=sp.PIPE, stdout=sp.PIPE)
        self.services.append(p)
        p.line = reader(p.stdout)
        p.stamp = win.times(p)["created_ft"]
        p.ref = f"{p.pid}@{p.stamp}"
        p.info = self.ask(p, "hello")
        check(p.info["pid"] == p.pid and Path(p.info["cwd"]) == cwd
              and Path(p.info["entry"]) == script, "wrong fixture instance")
        return p

    def ask(self, p, op, **args):
        p.stdin.write(json.dumps(dict(op=op, **args)).encode() + b"\n")
        p.stdin.flush()
        answer = json.loads(p.line())
        if op != "share":
            self.log["actions"].append(dict(ref=p.ref, action=op, key=args.get("key"), answer=answer))
        check("error" not in answer, f"{op} failed: {answer.get('error')}")
        return answer

    def bind(self, p, key, kind="tcp4", addr="127.0.0.1", port=0, **kwargs):
        row = self.ask(p, "bind", key=key, kind=kind, address=addr, port=port, **kwargs)
        check(row["kind"] == kind and row["address"] == addr and
              (not port or port == row["port"]), "wrong binding")
        self.bound.append(row)
        return dict(**row, ref=p.ref)

    def probe(self, p, endpoint):
        k = endpoint["kind"]
        dest = (endpoint["address"], endpoint["port"])
        check(dest[0] in ("::1", "127.0.0.1", "127.0.0.2"), "not loopback")
        nonce = secrets.token_hex(12).encode()
        with socket.socket(socket.AF_INET6 if k.endswith("6") else socket.AF_INET,
                           socket.SOCK_STREAM if k.startswith("tcp") else socket.SOCK_DGRAM) as cli:
            cli.settimeout(2)
            cli.connect(dest)
            cli.sendall(nonce)
            response = cli.recv(128)
            if k.startswith("tcp"):
                while chunk := cli.recv(128):
                    response += chunk
        self.log["actions"].append(dict(action="probe", ref=p.ref, endpoint=endpoint,
                                        nonce=nonce.decode(), response=response.hex()))
        check(response == p.info["token"].encode() + nonce and p.poll() is None, "wrong responder")

    def stop(self, p):
        if not p.stdin.closed:
            p.stdin.close()
            p.wait(timeout=8)
            times = win.times(p)
            self.log["exits"].append(dict(ref=p.ref, code=p.returncode, **times))
            check(p.returncode == 0 and times["created_ft"] == p.stamp
                  and times["exited_ft"] >= p.stamp, "bad exit")

    def run(self, cmd, label, input_data=b""):
        start = time.perf_counter_ns()
        proc = sp.Popen(cmd, cwd=self.tmp, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        samples = []
        for i in range(2000):
            try:
                stdout, err = proc.communicate(input_data if not i else None, timeout=.005)
                break
            except sp.TimeoutExpired:
                samples.append(win.memory(proc).rss)
        else:
            raise TimeoutError("CLI did not exit")
        elapsed = (time.perf_counter_ns() - start) / 1e6
        cpu, writes = win.counters([proc])
        self.log["costs"].append(dict(label=label, elapsed_ms=elapsed, cpu_ms=cpu,
                                     rss=samples, peak=win.memory(proc).peak, writes=writes,
                                     stdout_bytes=len(stdout), exit=proc.returncode, **{
                                         k:v for k,v in win.times(proc).items() if k.endswith("_ft")}))
        check(SECRET.encode() not in stdout + err, "credential exposure")
        check(proc.returncode == 0 and not err, f"CLI failure {label}, code {proc.returncode}")
        return stdout

    def clean(self):
        errors = []
        for p in self.services[::-1]:
            try:
                self.stop(p)
            except Exception as exc:
                errors.append(type(exc).__name__)
        for row in self.bound:
            # Confirm exclusive reuse only on this round's exact loopback bindings.
            try:
                with socket.socket(socket.AF_INET6 if row["kind"].endswith("6") else socket.AF_INET,
                                   socket.SOCK_STREAM if row["kind"].startswith("tcp")
                                   else socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    s.bind((row["address"], row["port"]))
            except OSError as exc:
                errors.append(exc.winerror)
        self.log["release_errors"] = errors
        self.log["clean"] = not errors and len(self.log["exits"]) == len(self.services)
        check(self.log["clean"], "resource release failed")


def score(targets, data):
    def key(r):
        return (r["kind"], r["address"], r["port"])
    rows = data["rows"]
    verdicts = []
    for t in targets:
        matches = [r for r in rows if key(r) == key(t)]
        if len(matches) != 1:
            verdicts.append("duplicate" if matches else "missing")
            continue
        r = matches[0]
        ref = t["ref"]
        instance = data["instances"].get(ref, {})
        if r["status"] != "confirmed":
            verdicts.append(r["status"])
        elif (r["refs"] == [ref] and f"{instance.get('pid')}@{instance.get('created_ft')}" == ref
              and r["role"] == ("listen" if t["kind"].startswith("tcp") else "bound")):
            verdicts.append("correct")
        else:
            verdicts.append("wrong")
    wanted = {key(t) for t in targets}
    refs = {t["ref"] for t in targets}
    exact = (len(rows) == len(wanted) and set(data["instances"]) == refs and
             data["instance_count"] == len(refs) and not data["unavailable"])
    return dict(passed=bool(targets) and exact and all(v == "correct" for v in verdicts),
                statuses=verdicts, extra=sum(key(r) not in wanted for r in rows))
