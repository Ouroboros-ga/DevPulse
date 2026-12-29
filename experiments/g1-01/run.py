"""Launch, probe and release only this experiment's isolated Windows fixtures."""
import argparse
from contextlib import contextmanager, ExitStack
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

import score
import win

HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
EVIDENCE = HERE / "evidence"
PYTHON = Path(sys.executable).resolve()
ENV = {"SystemRoot": os.environ["SystemRoot"]}


class Rejected(Exception):
    pass


def require(ok, why):
    if not ok:
        raise Rejected(why)


@contextmanager
def scratch(label, log):
    # No automatic recursive removal if the path was swapped during a failed run.
    tmp = tempfile.TemporaryDirectory(dir=LOCAL, prefix=label + "-", delete=False)
    path = Path(tmp.name)
    identity = path.stat()
    require(path.resolve() == path and path.parent == LOCAL, "unsafe scratch directory")
    log[label] = str(path)
    try:
        yield path
    finally:
        require(path.resolve() == path and os.path.samestat(identity, path.stat()),
                "scratch directory changed")
        tmp.cleanup()


@contextmanager
def launch(cwd, log, script="service.py"):
    cmd = [str(PYTHON), "-I", "-B", "-S", str(script)]
    action = dict(argv=cmd, cwd=str(cwd), started_ns=time.time_ns())
    log["launches"].append(action)
    proc = subprocess.Popen(cmd, cwd=cwd, env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        action["pid"] = proc.pid
        created = win.times(proc)["created_ft"]
        action["created_ft"] = created
        hello = action["ready"] = json.loads(proc.stdout.readline())
        require(hello["pid"] == proc.pid and Path(hello["exe"]).resolve() == PYTHON
                and Path(hello["cwd"]).resolve() == cwd and hello["address"] == "127.0.0.1"
                and hello["protocol"] == "tcp4" and 0 < hello["port"] < 65536,
                "startup: unexpected instance")
        yield proc, dict(hello, created_ft=created, created_ms=round((created - win.EPOCH) / 10000))
    finally:
        # Only the launching parent holds the writer. No signals, name/PID or port lookups.
        proc.stdin.close()
        proc.stdout.close()
        code = proc.wait(timeout=8)
        final = win.times(proc)
        log["exits"].append(dict(pid=proc.pid, code=code, **final))
        require(code == 0 and final["created_ft"] == action.get("created_ft")
                and final["exited_ft"] >= final["created_ft"], "instance exit not verified")


def probe(instance, phase, log, expected=None):
    proc, target = instance
    require(proc.poll() is None and win.times(proc)["created_ft"] == target["created_ft"],
            "original service exited")
    marker = expected or target["service_id"]
    challenge = secrets.token_hex(12)
    url = "/id/" + challenge
    event = dict(phase=phase, pid=proc.pid, created_ft=target["created_ft"],
                 method="GET", address=target["address"], port=target["port"], path=url,
                 challenge=challenge, expected_id=marker, started_ns=time.time_ns(), verified=False)
    log["requests"].append(event)
    conn = http.client.HTTPConnection(target["address"], target["port"], timeout=2)
    try:
        start = time.perf_counter_ns()
        conn.request("GET", url)
        response = conn.getresponse()
        event["status"] = response.status
        body = event["body"] = json.loads(response.read(512))
        event["elapsed_ms"] = (time.perf_counter_ns() - start) / 1e6
        event["verified"] = (response.status == 200 and proc.poll() is None
                             and body == dict(id=marker, challenge=challenge))
        require(event["verified"], phase + ": service identity mismatch")
        return body["id"]
    finally:
        conn.close()


def worktrees(root, log):
    git_exe = shutil.which("git")
    require(git_exe, "git unavailable")
    env = dict(ENV, HOME=str(root), TEMP=str(root), TMP=str(root), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_CEILING_DIRECTORIES=str(root))

    def git(cwd, *args):
        call = subprocess.run([git_exe, *args], env=env, cwd=cwd, capture_output=True,
                              stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        require(call.returncode == 0, "git failed: " + args[0])
        return call.stdout.decode("utf-8").strip()

    seed = root / "seed"
    seed.mkdir()
    log["git_version"] = git(seed, "version")
    git(seed, "init", "-q", "--template=", "-b", "seed")
    (seed / "app").mkdir()
    shutil.copyfile(HERE / "service.py", seed / "app" / "service.py")
    git(seed, "add", "app/service.py")
    git(seed, "-c", "user.name=G1", "-c", "user.email=g1@example.invalid",
        "commit", "-qm", "fixture")
    log["worktrees"] = []
    for branch in ("first", "second"):
        tree = root / ("tree " + secrets.token_hex(5))
        git(seed, "worktree", "add", "-q", "-b", branch, str(tree))
        top, common, private, head = git(tree / "app", "rev-parse", "--path-format=absolute",
                                         "--show-toplevel", "--git-common-dir",
                                         "--git-dir", "--abbrev-ref", "HEAD").splitlines()
        require(Path(top).resolve() == tree and Path(common).resolve() == seed / ".git"
                and Path(private).resolve().parent == seed / ".git" / "worktrees"
                and head == branch, "unexpected Git worktree")
        log["worktrees"].append(dict(root=str(tree), common=common, git_dir=private, branch=head))
    log["worktree_list"] = git(seed, "worktree", "list", "--porcelain")
    return [Path(w["root"]) for w in log["worktrees"]]


def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def elapsed(start):
    return (time.perf_counter_ns() - start) / 1e6


def query(command, cwd, log, sample):
    # No service metadata, answer file, inherited environment or working tree on this side.
    start = time.perf_counter_ns()
    proc = subprocess.Popen(command, env=ENV, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    log["query"].update(pid=proc.pid, created_ft=win.times(proc)["created_ft"])
    samples, peak = [], 0
    while True:
        try:
            stdout, _ = proc.communicate(timeout=0.005)
            break
        except subprocess.TimeoutExpired:
            require(elapsed(start) < 10000, "candidate did not exit within 10 s")
            mem = win.memory(proc)
            if mem.rss:
                samples.append(mem.rss)
                peak = max(peak, mem.peak)
                sample(mem.rss)
    duration = elapsed(start)
    log["query"].update(exit=proc.returncode, stdout_bytes=len(stdout), **win.times(proc))
    require(not proc.returncode, "candidate exited unsuccessfully")
    cpu, writes = win.counters([proc])
    cost = dict(elapsed_ms=duration, cpu_ms=cpu, write_bytes=writes, samples=samples,
                rss_bytes=median(samples) if samples else None,
                peak_bytes=max(peak, win.memory(proc).peak) or None)
    return stdout, cost


def measure(services, log, phase, command=None, cwd=None):
    processes = [None, *(s[0] for s in services)]  # controller plus the two servers
    samples = []

    def sample(extra=0):
        samples.append(sum(win.memory(p).rss for p in processes) + extra)

    before_cpu, before_io = win.counters(processes)
    start = time.perf_counter_ns()
    sample()
    stdout, child = None, None
    if command:
        stdout, child = query(command, cwd, log, sample)
    for service in services:
        probe(service, phase, log)
        sample()
    duration = elapsed(start)
    cpu, writes = win.counters(processes)
    log["cost"][phase] = dict(
        elapsed_ms=duration, cpu_ms=cpu - before_cpu + (child["cpu_ms"] if child else 0),
        write_bytes=writes - before_io + (child["write_bytes"] if child else 0),
        rss_bytes=median(samples), sample_peak_bytes=max(samples), samples=samples, candidate=child)
    return stdout


def check_export(stdout, root, trees):
    # The ticket only needs controlled paths and closed vocabularies. Do not log arbitrary
    # stderr, command lines, environment fields or other workstation data from an adapter.
    allowed = {"port", "pid", "created_ms", "protocol", "address", "exe", "cwd",
               "worktree", "verdict", "reason"}
    safe = {"127.0.0.1", "tcp4", "confirmed", *score.ABSTAIN, "ambiguous",
            "unavailable", "unresolved", str(PYTHON), str(root)}
    for tree in trees:
        safe.update((str(tree), str(tree / "app")))

    def checked(pairs):
        row = dict(pairs)
        require(len(row) == len(pairs) and row.keys() <= allowed, "unsafe candidate export")
        for value in row.values():
            require(type(value) is int or value is None or isinstance(value, str) and value in safe,
                    "unsafe candidate export")
        return row

    rows = json.loads(stdout, object_pairs_hook=checked)
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
            "unsafe candidate export")


def drive(args, services, ports, log):
    script = args.candidate.resolve(strict=True)
    require(script.suffix.lower() in (".py", ".exe"), "expected a Python script or executable")
    command = ([str(PYTHON), "-I", "-B", "-S", str(script)]
               if script.suffix.lower() == ".py" else [str(script)])
    log["query"] = dict(program=script.name, ports=ports, sha256=digest(script))
    with scratch("query_dir", log) as cwd:
        if not args.candidate_first:
            measure(services, log, "baseline")
        log["query"]["started_ns"] = time.time_ns()
        stdout = measure(services, log, "enabled", [*command, *map(str, ports)], cwd)
        if args.candidate_first:
            measure(services, log, "baseline")
    return stdout


def scenario(log, args, out):
    truth = []
    with scratch("witness_dir", log) as outer, launch(outer, log, HERE / "service.py") as witness:
        probe(witness, "witness-before", log)
        try:
            with scratch("scratch", log) as root, ExitStack() as stack:
                services = []
                trees = worktrees(root, log)
                for tree in trees:
                    services.append(stack.enter_context(launch(tree / "app", log)))
                ports = sorted(s[1]["port"] for s in services)
                require(len(set(ports)) == 2 and win.listeners(ports) == ports,
                        "unverified listeners")
                require(len({s[1]["service_id"] for s in [witness, *services]}) == 3,
                        "service identity collision")
                for index, service in enumerate(services):
                    wrong = services[1][1]["service_id"] if args.wrong_id and not index else None
                    received = probe(service, "doctor", log, wrong)
                    truth.append(dict(service[1], worktree=log["worktrees"][index]["root"],
                                      received_id=received))
                log["ready"] = True
                if args.doctor_only:
                    return
                stdout = drive(args, services, ports, log)
                check_export(stdout, root, trees)
                (out / "candidate.json").write_bytes(stdout)
        finally:
            for target in truth:
                target["exited_ft"] = next((e["exited_ft"] for e in log["exits"]
                                            if e["pid"] == target["pid"]
                                            and e["created_ft"] == target["created_ft"]), None)
            save(out / "truth.json", truth)
            probe(witness, "witness-after", log)
    report = score.compare(json.loads((out / "truth.json").read_bytes()),
                           json.loads((out / "candidate.json").read_bytes()))
    save(out / "score.json", report)
    log["passed"] = report["passed"]


def check_cleanup(log):
    ports = [a["ready"]["port"] for a in log["launches"] if "ready" in a]
    log["listeners_after"] = win.listeners(ports)
    created = {(a.get("pid"), a.get("created_ft")) for a in log["launches"]}
    exited = {(e["pid"], e["created_ft"]) for e in log["exits"] if e["code"] == 0}
    query_info = log.get("query", {})
    directories = ("scratch", "witness_dir", "query_dir")
    return (not log["listeners_after"] and created == exited
            and ("pid" not in query_info or query_info.get("exited_ft") is not None)
            and all(not Path(log[k]).exists() for k in directories if k in log)
            and any(a["phase"] == "witness-after" and a["verified"] for a in log["requests"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doctor-only", action="store_true")
    parser.add_argument("--wrong-id", action="store_true")
    parser.add_argument("--candidate-first", action="store_true")
    parser.add_argument("--candidate", type=Path, default=HERE / "candidate.py")
    args = parser.parse_args()
    require(not ctypes.windll.shell32.IsUserAnAdmin(), "use an ordinary Windows account")
    for directory in (LOCAL, EVIDENCE):
        directory.mkdir(exist_ok=True)
        require(directory.resolve() == directory, "unsafe experiment directory")
    out = EVIDENCE / (time.strftime("%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(4))
    out.mkdir()
    sources = ("run.py", "service.py", "win.py", "score.py", "requirements.txt")
    env = dict(windows=list(sys.getwindowsversion()[:3]), python=sys.version,
               elevated=bool(ctypes.windll.shell32.IsUserAnAdmin()),
               packages=sorted(p.stem for p in (LOCAL / "deps").glob("*.dist-info")),
               bits=ctypes.sizeof(ctypes.c_void_p) * 8)
    log = dict(run=out.name, launches=[], exits=[], requests=[], ready=False, clean=False,
               passed=None if args.doctor_only else False,
               environment=env, cost={}, source_sha256={name: digest(HERE / name) for name in sources})
    try:
        scenario(log, args, out)
    except Rejected as exc:
        log["error"] = str(exc)
    except Exception as exc:
        log["error"] = type(exc).__name__
    finally:
        try:
            log["clean"] = check_cleanup(log)
        except Exception as exc:
            log["error"] = "cleanup: " + type(exc).__name__
        finally:
            log["passed"] = log["passed"] and log["clean"]
            save(out / "run.json", log)
    print(json.dumps({k: log.get(k) for k in ("run", "ready", "passed", "clean", "error")}))
    success = log["ready"] if args.doctor_only else log["passed"]
    return 0 if success and log["clean"] and "error" not in log else 1


if __name__ == "__main__":
    sys.exit(main())
