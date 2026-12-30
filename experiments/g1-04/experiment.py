"""One run of the G1-04 Windows experiment, launched without elevation."""
import argparse
from contextlib import contextmanager, ExitStack
import ctypes
import hashlib
import json
import os
from pathlib import Path
from queue import Queue, Empty
import secrets
from statistics import median
import subprocess
import sys
import tempfile
from threading import Thread
import time

import audit
from fixtures import BIN, ENV, HERE, Layout, SCRIPT, win
from access import exclusive_head, restrict_child, token_facts
from contract import checked_export
from run import Rejected, digest, elapsed, query, require, save

LOCAL = HERE / ".local"
EVIDENCE = HERE / "evidence"


def receive(proc):
    channel = Queue()
    reader = Thread(target=lambda: channel.put(proc.stdout.readline(16384)), daemon=True)
    reader.start()
    try:
        return json.loads(channel.get(timeout=5))
    except Empty:
        raise Rejected("fixture response timeout") from None


def probe(instance, phase, log, move=None):
    p, action = instance
    nonce = secrets.token_hex(12)
    event = dict(phase=phase, pid=p.pid, created_ft=action["created_ft"], challenge=nonce,
                 started_ns=time.time_ns(), verified=False)
    log["checks"].append(event)
    request = dict(challenge=nonce)
    if move:
        request["move"] = event["move"] = action["moved_to"] = str(move)
    p.stdin.write(json.dumps(request).encode() + b"\n")
    p.stdin.flush()
    reply = event["reply"] = receive(p)
    event["received_ns"] = time.time_ns()
    valid = (p.poll() is None and win.times(p)["created_ft"] == action["created_ft"]
             and reply["pid"] == p.pid and reply["challenge"] == nonce
             and reply["id"] and reply["id"] == action.get("id", reply["id"])
             and Path(reply["exe"]).resolve() == BIN[action["runtime"]]
             and Path(reply["cwd"]).resolve() == Path(action.get("moved_to", action["cwd"]))
             and Path(reply["entry"]).resolve() == Path(action["entry"])
             and reply["loaded"] == action["tag"])
    require(valid, "fixture identity or path mismatch")
    action["id"] = reply["id"]
    event["verified"] = True
    return reply


@contextmanager
def launch(log, runtime, app, tag, case=None):
    script = app / SCRIPT[runtime]
    start = case.start if case else app
    entry = case.via / script.name if case and case.via else script
    argv = [str(BIN[runtime]), *(["-I", "-B", "-S"] if runtime == "python" else []),
            script.name if case and case.relative else str(entry)]
    if case and case.name == "module_eval":
        argv = [str(BIN[runtime]), *(["-B", "-S", "-m", "server"] if runtime == "python"
                                      else ["-e", "require('./server.js')"])]
    if case and case.decoy:
        argv.extend([str(case.decoy / SCRIPT[runtime]), "--token=fixture-secret-" + secrets.token_hex(16)])
    redacted = ["--token=<redacted>" if token.startswith("--token=") else token for token in argv]
    action = dict(runtime=runtime, argv=redacted, cwd=str(start), entry=str(script), tag=tag,
                  started_ns=time.time_ns())
    proc = subprocess.Popen(argv, cwd=start, env=ENV, creationflags=subprocess.CREATE_NO_WINDOW,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    log["launches"].append(action)
    try:
        action.update(pid=proc.pid, created_ft=win.times(proc)["created_ft"])
        yield proc, action
    finally:
        proc.stdin.close()
        code = proc.wait(timeout=8)
        proc.stdout.close()
        final = win.times(proc)
        log["exits"].append(dict(pid=proc.pid, code=code, **final))
        require(code == 0 and final["created_ft"] == action.get("created_ft")
                and final["exited_ft"] > final["created_ft"], "unverified fixture exit")


def prepare(layout, log, live, mode):
    keys = [f"{p.pid}@{a['created_ft']}" for (p, a), _ in live]
    script = layout.adapter
    program = [sys.executable, "-IBS", str(script)] if script.suffix.lower() == ".py" else [str(script)]
    args = [mode, *sorted(keys)]
    cmd = program + args
    record = dict(mode=mode, args=args, sha256=digest(script),
                  raw=f"raw/{len(log['queries'])}-{mode}.json")
    log["queries"].append(record)
    return cmd, record


def measure(layout, log, live, targets, outputs):
    # Balanced order over four offsets, including first-order carryover.
    modes = ("baseline", *(audit.FOLLOW_MODES if log.get("follow") else audit.MODES))
    shift = (log["offset"] + len(log["costs"])) % 4
    order = [modes[(i + shift) % 4] for i in (0, 1, 3, 2)]
    group = dict(pids=[p.pid for (p, _), _case in live], order=order)
    log["costs"].append(group)
    processes = [None, *(p for (p, _), _case in live)]
    for mode in order:
        child = None
        query_index = None
        if mode != "baseline":
            cwd = layout.root / ("query-" + secrets.token_hex(5))
            cwd.mkdir()
            query_index = len(log["queries"])
            cmd, record = prepare(layout, log, live, mode)
        samples = []

        def sample(extra=0):
            samples.append(sum(win.memory(p).rss for p in processes) + extra)

        before_cpu, before_write = win.counters(processes)
        start = time.perf_counter_ns()
        sample()
        if mode != "baseline":
            record["started_ns"] = time.time_ns()
            raw, child = query(cmd, cwd, {"query": record}, sample)
            record.update(cost=child, ended_ns=time.time_ns())
        first = len(log["checks"])
        for instance, _case in live:
            probe(instance, mode, log)
            sample()
        duration = elapsed(start)
        cpu, written = win.counters(processes)
        group[mode] = dict(query=query_index, elapsed_ms=duration, samples=samples,
                           rss_bytes=median(samples), sample_peak_bytes=max(samples),
                           cpu_ms=cpu - before_cpu + (child["cpu_ms"] if child else 0),
                           write_bytes=written - before_write + (child["write_bytes"] if child else 0),
                           checks=list(range(first, len(log["checks"]))))
        if mode != "baseline":
            checked_export(raw, mode, layout, log, targets)
            record["stdout_sha256"] = hashlib.sha256(raw).hexdigest()
            outputs[record["raw"]] = raw


def batch(layout, log, truth, outputs, cases):
    with ExitStack() as group:
        live = []
        for case in cases:
            for runtime in BIN:
                instance = group.enter_context(launch(log, runtime, case.project, layout.tag, case))
                live.append((instance, case))
        targets = []
        for instance, case in live:
            if log["wrong_id"] and not targets:
                instance[1]["id"] = log["launches"][0]["id"]
            reply = probe(instance, "doctor", log)
            if case.move:
                reply = probe(instance, "chdir", log, case.move)
            action = instance[1]
            if case.deny:
                event = restrict_child(instance[0], case.deny)
                log["access"].append(dict(**event, created_ft=action["created_ft"]))
                require(not event["before"] and event["after"] == event["read"] == 5
                        and event["limited"] == (5 if case.deny & 0x1000 else 0),
                        "could not isolate fixture rights")
                probe(instance, "restricted", log)
            expected = {key: reply[key] for key in ("cwd", "entry", "loaded")}
            expected.update(project=str(case.project),
                            **{k: (case.tree or {}).get(k) for k in ("repo", "worktree", "branch")})
            targets.append(dict(pid=reply["pid"], created_ft=action["created_ft"], case=case.name,
                                cwd_tree=(case.cwd_tree or {}).get("worktree"),
                                runtime=action["runtime"], id=reply["id"], verified=True, expected=expected))
        require(len({a["id"] for a in log["launches"]}) == len(log["launches"]), "id collision")
        truth.extend(targets)
        for case in cases:
            if case.via:
                layout.redirect(case)
            if case.name == "noisy_cross":
                (case.project / "build.tmp").touch(exist_ok=False)
                log["noise_ns"] = time.time_ns()
        changes = {case.name: layout.change_head(case) for case in cases
                   if case.name in ("switch", "detached")}
        for (instance, case), target in zip(live, targets):
            if case.name in changes:
                state, tag = changes[case.name]
                target.update(git_before=case.tree, git_after=state, disk_tag=tag)
                target["expected"]["branch"] = state["branch"]
                probe(instance, "after-switch", log)
        with ExitStack() as locks:
            for case in cases:
                if case.name == "locked_head":
                    log["share_probe"] = []
                    head = Path(case.tree["private"]) / "HEAD"
                    locks.enter_context(exclusive_head(head, layout.root, log["share_probe"]))
            if not log["doctor"]:
                measure(layout, log, live, targets, outputs)
        for state, _ in changes.values():
            after = layout.inspect(Path(state["worktree"]))
            require(all(state[k] == after[k] for k in ("worktree", "branch", "commit", "repo", "private")),
                    "Git changed during attribution")
        for (instance, case), target in zip(live, targets):
            probe(instance, "recheck", log)
            target["rechecked_ns"] = time.time_ns()


def drive(log, truth, outputs, adapter):
    tmp = tempfile.TemporaryDirectory(dir=LOCAL, prefix="lab-", delete=False)
    root = Path(tmp.name)
    original = root.stat()
    require(root.resolve() == root and root.parent == LOCAL, "unsafe experiment root")
    log["scratch"] = str(root)
    try:
        layout = Layout(root, log)
        layout.adapter = adapter.resolve(strict=True)
        require(layout.adapter.suffix.lower() in (".py", ".exe"), "invalid adapter")
        with launch(log, "python", layout.app(root / "witness"), layout.tag) as witness:
            probe(witness, "witness-before", log)
            try:
                for cases in layout.groups():
                    batch(layout, log, truth, outputs, cases)
                log["ready"] = True
            finally:
                probe(witness, "witness-after", log)
    finally:
        require(root.resolve() == root and root.parent == LOCAL
                and os.path.samestat(original, root.stat()), "scratch identity changed")
        tmp.cleanup()


def clean(log):
    start = [(a["pid"], a["created_ft"]) for a in log["launches"]]
    end = [(e["pid"], e["created_ft"]) for e in log["exits"] if e["code"] == 0]
    return (not Path(log["scratch"]).exists() and sorted(start) == sorted(end)
            and all(q.get("exited_ft") for q in log["queries"])
            and any(c["phase"] == "witness-after" and c["verified"] for c in log["checks"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doctor-only", action="store_true")
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--candidate", type=Path, default=HERE / "candidate.py")
    parser.add_argument("--wrong-id", action="store_true")
    parser.add_argument("--offset", choices=range(4), type=int, default=0)
    args = parser.parse_args()
    if args.follow:
        args.candidate = HERE / "enhanced.py"
    elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    token = token_facts()
    require(not (elevated or token["token_elevated"]) and token["integrity_rid"] < 12288
            and sys.maxsize > 2**32, "use ordinary x64 Python")
    for folder in (LOCAL, EVIDENCE):
        folder.mkdir(exist_ok=True)
        require(folder.resolve() == folder, "unsafe experiment directory")
    out = EVIDENCE / (time.strftime("%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(4))
    out.mkdir()
    env = dict(windows=list(sys.getwindowsversion()[:3]), python=sys.version, elevated=elevated,
               bits=ctypes.sizeof(ctypes.c_void_p) * 8, **token)
    deps = HERE.parent / "g1-01" / ".local" / "deps"
    if (deps / "psutil-7.2.2.dist-info").is_dir():
        library, = (deps / "psutil").glob("_psutil_windows*.pyd")
        env.update(psutil="7.2.2", psutil_binary_sha256=digest(library))
    sources = [*HERE.glob("*.py"), HERE / "server.js", HERE.parent / "g1-01" / "win.py",
               HERE.parent / "g1-01" / "run.py"]
    log = dict(run=out.name, environment=env, git=[], trees=[], launches=[], exits=[], checks=[],
               queries=[], access=[], ready=False, accepted=None if args.doctor_only else False,
               clean=False, doctor=args.doctor_only,
               wrong_id=args.wrong_id, costs=[], offset=args.offset,
               sha256={str(s.relative_to(HERE.parent)): digest(s) for s in sources})
    if args.follow:
        log["follow"] = True
    truth = []
    outputs = {}
    try:
        drive(log, truth, outputs, args.candidate)
    except Rejected as exc:
        log["error"] = str(exc)
    except Exception as exc:
        log["error"] = type(exc).__name__
        log["winerror"] = getattr(exc, "winerror", None)
    finally:
        if "scratch" in log:
            log["clean"] = clean(log)
        save(out / "truth.json", truth)
        save(out / "run.json", log)
        if outputs:
            (out / "raw").mkdir()
            combined = {}
            for name, raw in outputs.items():
                (out / name).write_bytes(raw)
                response = json.loads(raw)
                mode = response["mode"]
                result = combined.setdefault(mode, dict(mode=mode, rows=[], reverse=[]))
                for key in ("rows", "reverse"):
                    result[key].extend(response[key])
            for mode, result in combined.items():
                save(out / (mode + ".json"), result)
    if not args.doctor_only and log["ready"] and "error" not in log:
        report = audit.verify(out, record=True)
        save(out / "audit.json", report)
        log["accepted"] = report["accepted"]
        save(out / "run.json", log)
    print(json.dumps({key: log.get(key) for key in ("run", "ready", "accepted", "clean", "error")}))
    success = log["ready"] if args.doctor_only else log["accepted"]
    return 0 if success and log["clean"] and "error" not in log else 1


if __name__ == "__main__":
    sys.exit(main())
