"""Black-box acceptance for the standalone directory, without importing the app."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import time
import threading
from queue import Queue

HERE = Path(__file__).resolve().parent
FIX = HERE.parent / "g1-05"
sys.path.insert(0, str(FIX))
from lab import Lab, save, score, check, digest, SECRET, reader, win


def manifest(root):
    return {str(f.relative_to(root)): digest(f) for f in root.rglob("*") if f.is_file()}


def git(folder, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return sp.check_output(["git", "-c", "core.hooksPath=NUL", "-c", "user.name=Fixture",
                            "-c", "user.email=test@example.invalid", *args],
                           cwd=folder, env=env).decode().strip()


def setup(lab):
    base = lab.tmp / "仓库 main"
    base.mkdir()
    git(base, "init", "-q", "-b", "main")
    app = base / "backend"
    app.mkdir()
    shutil.copyfile(FIX / "service.py", app / "server.py")
    (app / "pyproject.toml").write_text('[project]\nname = "fixture"\n', encoding="ascii")
    shutil.copyfile(HERE / "node-service.js", app / "server.js")
    (app / "package.json").write_text('{"name":"demo"}', encoding="ascii")
    git(base, "add", "backend")
    git(base, "commit", "-qm", "fixture")
    trees = []
    for branch in ("campus-a", "campus-b"):
        tree = lab.tmp / ("验收 " + branch)
        git(base, "worktree", "add", "-q", "-b", branch, str(tree))
        check(Path(git(tree, "rev-parse", "--show-toplevel")) == tree and
              git(tree, "branch", "--show-current") == branch, "Git topology")
        trees.append(tree)
    lab.log["topology"] = git(base, "worktree", "list", "--porcelain")
    return trees


def refresh(lab, cli, port, a, b, left, right):
    """Drive a single kept-open console while the addressed service changes."""
    proc = sp.Popen([*cli, "--ports", str(port)], cwd=lab.tmp,
                    stdin=sp.PIPE, stdout=sp.PIPE)
    frames = Queue()

    def capture():
        frame = bytearray()
        while char := proc.stdout.read(1):
            frame.extend(char)
            if frame.endswith(b"  > "):
                frames.put(frame.decode("utf8"))
                frame.clear()

    threading.Thread(target=capture, daemon=True).start()
    frames_log = []
    try:
        frames_log.append(frames.get(timeout=6))
        cpu, written = win.counters([proc])
        time.sleep(1)
        idle, after = win.counters([proc])
        timing = dict(idle_cpu_ms=idle - cpu, idle_writes=after - written,
                      rss=win.memory(proc).rss, times_ms=[])
        for i in range(4):
            if i == 2:
                lab.ask(a, "release", key="warm")
                warm = lab.bind(b, "warm", port=port)
                lab.probe(b, warm)
            started = time.perf_counter_ns()
            proc.stdin.write((str(port) if not i else "r").encode() + b"\n")
            proc.stdin.flush()
            frame = frames.get(timeout=6)
            timing["times_ms"].append((time.perf_counter_ns() - started) / 1e6)
            check(str(left if i < 2 else right) in frame and
                  str(right if i < 2 else left) not in frame, "stale tree after refresh")
            check(("实例列表已变化" in frame) == (i == 2), "refresh identity")
            frames_log.append(frame)
        save(lab.out / "refresh.json", dict(frames=frames_log, timing=timing))
    finally:
        if proc.poll() is None:
            proc.stdin.write(b"q\n")
            proc.stdin.close()
        check(proc.wait(timeout=5) == 0, "interactive exit")
        lab.log["console"] = win.times(proc)


def exercise(lab, bundle):
    lab.log["build"] = manifest(bundle)
    lab.log["sources"]["node-service.js"] = digest(HERE / "node-service.js")
    lab.log["fixture_sources"] = {f.name: digest(f) for f in FIX.glob("*.py")}
    runtime = bundle / "runtime"
    python = [runtime / "python.exe", "-IBS"]
    cli = [*python, runtime / "pulse.py"]
    check(digest(HERE / "pulse.py") == digest(cli[-1]) and
          digest(FIX / "endpoints.py") == digest(runtime / "endpoints.py") and
          digest(HERE.parent / "g1-04/candidate.py") == digest(runtime / "candidate.py"),
          "source mismatch")
    left, right = setup(lab)
    workspace = manifest(lab.tmp)

    def service(cwd, script, relative=False):
        return lab.launch(cwd / "backend", script / "backend/server.py", relative)

    a, b = service(left, left), service(right, right)
    one, two = lab.bind(a, "one"), lab.bind(b, "two")
    lab.probe(a, one)
    lab.probe(b, two)
    lab.log["ready"] = True
    if lab.log["doctor"]:
        return
    results = {}

    def evidence(label, target, truth, scope=()):
        args = [*cli, "--json", str(target)]
        if scope:
            args.extend(["--ports", *map(str, scope)])
        data = json.loads(lab.run(args, label))
        targets = [row[0] for row in truth]
        measure = score(targets, data)
        expected = {}
        for ep, cwd, argv, basis in truth:
            expected[ep["ref"]] = dict(cwd=str(cwd) if cwd else None,
                                        argv=str(argv) if argv else None, basis=basis)
        save(lab.out / (label + ".json"), dict(candidate=data, truth=targets,
                                               expected=expected, score=measure))
        check(measure["passed"], f"{label}: endpoint mismatch")
        for ref, item in expected.items():
            proc = data["instances"][ref]
            check(proc["basis"] == item["basis"] and proc["seconds"] >= 0, f"{label}: basis")
            seen = {r["source"]: r for r in proc["links"]}
            for key in ("cwd", "argv"):
                tree = item[key]
                link = seen.get(key, {})
                check(link.get("tree") == tree, f"{label}: wrong {key}")
                if tree:
                    check(link["branch"] == git(tree, "branch", "--show-current")
                          and Path(link["path"]) == Path(tree) / "backend"
                          and link["projects"] == [str(Path(tree) / "backend")], f"{label}: fields")
        results[label] = measure["statuses"]
        return data

    p1, p2 = one["port"], two["port"]
    a1, b2 = (one, left, left, "aligned"), (two, right, right, "aligned")
    evidence("direct", p1, [a1])
    evidence("url", f"http://localhost:{p2}/?token={SECRET}", [b2])
    for i in range(6):
        for enabled in (i % 2, 1 - i % 2):
            if enabled:
                evidence(f"pair{i}", p1, [a1])
            else:
                lab.run([*python, "-c", "pass"], "baseline")
    more = lab.bind(a, "extra")
    lab.probe(a, more)
    clash = lab.bind(b, "clash", addr="127.0.0.2", port=p1)
    lab.probe(b, clash)
    evidence("multibind", p1, [a1, (clash, right, right, "aligned")])
    ports = [p1, p2, more["port"]]
    evidence("reverse", left, [a1, (more, left, left, "aligned")], ports)
    text = lab.run([*cli, "--ports", *map(str, ports)], "terminal",
                   f"{p1}\nr\nw 1\nq\n".encode()).decode("utf8")
    save(lab.out / "terminal.json", text)
    check("同端口" in text and str(left) in text and str(right) in text
          and str(more["port"]) in text and "2 个 TCP 端点 / 1 个实例" in text, "interactive")
    warm = lab.bind(a, "warm")
    lab.probe(a, warm)
    refresh(lab, cli, warm["port"], a, b, left, right)
    lab.ask(b, "release", key="clash")
    lab.ask(a, "release", key="one")
    lab.ask(b, "release", key="two")
    switched = [lab.bind(b, "one", port=p1), lab.bind(a, "two", port=p2)]
    for ep, proc, tree in zip(switched, (b, a), (right, left)):
        lab.probe(proc, ep)
        evidence("swap" + str(tree == right), ep["port"], [(ep, tree, tree, "aligned")])
    lab.stop(b)
    plain = lab.run([*cli, "--json", str(p1)], "absent")
    absent = json.loads(plain)
    check(not absent["rows"] and not absent["unavailable"], "phantom listener")
    save(lab.out / "absent.json", absent)
    c = service(left, right)
    new = lab.bind(c, "reuse", port=p1)
    lab.probe(c, new)
    crossed = (new, left, right, "conflict")
    evidence("reuse", p1, [crossed])
    evidence("fromcwd", left, [crossed, (switched[1], left, left, "aligned")], [p1, p2])
    evidence("fromentry", right, [crossed], [p1, p2])
    d = service(left, left, relative=True)
    lab.ask(d, "move", key=str(right / "backend"))
    relative = lab.bind(d, "relative")
    lab.probe(d, relative)
    evidence("relative", relative["port"], [(relative, right, None, "partial")])
    # A different runtime and a path containing spaces, with a simulated secret in argv.
    entry = right / "backend/server.js"
    node = sp.Popen([shutil.which("node.exe"), entry, "--token=" + SECRET],
                    cwd=entry.parent, stdin=sp.PIPE, stdout=sp.PIPE)
    lab.services.append(node)
    node.stamp = win.times(node)["created_ft"]
    node.ref = f"{node.pid}@{node.stamp}"
    node.line = reader(node.stdout)
    node.info = lab.ask(node, "hello")
    check(node.info["pid"] == node.pid and Path(node.info["entry"]) == entry and
          Path(node.info["cwd"]) == entry.parent, "wrong Node instance")
    node_ep = lab.bind(node, "node")
    lab.probe(node, node_ep)
    evidence("node", node_ep["port"], [(node_ep, right, right, "aligned")])
    evidence("mixed", right, [crossed, (node_ep, right, right, "aligned")],
             [p1, p2, node_ep["port"]])
    outside = lab.tmp / ("token=" + SECRET)
    outside.mkdir()
    shutil.copyfile(FIX / "service.py", outside / "server.py")
    e = lab.launch(outside, outside / "server.py")
    hidden = lab.bind(e, "nongit")
    lab.probe(e, hidden)
    response = evidence("nongit", hidden["port"], [(hidden, None, None, "partial")])
    check("[已隐藏]" in str(response), "mask missing")
    for f in (left, right, lab.tmp / "仓库 main"):
        rel = str(f.relative_to(lab.tmp)) + os.sep
        check({k:v for k,v in workspace.items() if k.startswith(rel)} ==
              {k:v for k,v in manifest(lab.tmp).items() if k.startswith(rel)}, "repository modified")
    screen = lab.run([os.environ["COMSPEC"], "/d", "/c", bundle / "DevPulse.cmd"],
                     "launcher", b"q\n")
    check(b"DevPulse" in screen and b"G1-06" in screen, "launcher failed")
    save(lab.out / "launcher.json", screen.decode("utf8"))
    check(lab.log["build"] == manifest(bundle), "bundle changed")
    lab.log.update(passed=True, scores=results)


def run():
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--doctor", action="store_true")
    args = ap.parse_args()
    tmp = tempfile.TemporaryDirectory(prefix="dp06-")
    lab = Lab(HERE, Path(tmp.name), args.doctor)
    try:
        exercise(lab, args.bundle.resolve(strict=True))
    finally:
        try:
            lab.clean()
        finally:
            tmp.cleanup()
            lab.log["scratch_removed"] = not lab.tmp.exists()
            # Replace fixture secrets even inside controller paths before persistence.
            doc = json.loads(json.dumps(lab.log).replace(SECRET, "[masked]"))
            save(lab.out / "run.json", doc)
    print("ready", lab.log["ready"], "passed", lab.log.get("passed"), "clean", lab.log["clean"])


if __name__ == "__main__":
    run()
