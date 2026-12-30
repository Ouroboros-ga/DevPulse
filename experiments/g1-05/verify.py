import json
from pathlib import Path
import subprocess as sp
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lab import Lab, check, save, score, PY, reader

CLI = [*PY, HERE / "endpoints.py"]


def drive(lab):
    a, b = lab.launch(), lab.launch()
    v4 = lab.bind(a, "primary")
    port = v4["port"]
    lab.probe(a, v4)
    lab.log["ready"] = True
    if lab.log["doctor"]:
        return
    results = {}

    def query(label, targets, *filters):
        ports = sorted({t["port"] for t in targets})
        raw = lab.run([*CLI, *map(str, ports), *filters], label)
        data = json.loads(raw)
        result = score(targets, data)
        save(lab.out / (label + ".json"), dict(truth=targets, candidate=data, score=result))
        results[label] = result["statuses"]
        check(result["passed"], f"{label}: {result}")
        return data

    v4b = lab.bind(b, "other", addr="127.0.0.2", port=port)
    v6 = lab.bind(a, "ipv6", "tcp6", "::1", port)
    u4 = lab.bind(b, "datagram", "udp4", port=port)
    u6 = lab.bind(a, "udp6", "udp6", "::1", port)
    second = lab.bind(a, "second")
    targets = [v4, v4b, v6, u4, u6, second]
    for p, ep in zip([a, b, a, b, a, a], targets):
        lab.probe(p, ep)
    query("matrix", targets)
    exact = ["--kind", "tcp4", "--address", "127.0.0.1"]
    query("direct", [v4], *exact)
    for i in range(6):
        for enabled in (i % 2, 1 - i % 2):
            if enabled:
                query(f"pair{i}", targets)
            else:
                lab.run([*PY, "-c", "pass"], "baseline")
    shared = lab.bind(a, "shared", worker="defer")
    dup = lab.ask(a, "share", key="shared", worker=b.pid)["data"]
    lab.bind(b, "received", port=shared["port"], share=dup)
    lab.probe(b, shared)
    query("socket_creator", [shared], *exact)
    # Use another exclusive socket for turnover, independent of the shared handle.
    before = query("before", [second], *exact)
    lab.ask(a, "release", key="second")
    check(a.poll() is None, "release ended process")
    gap = json.loads(lab.run([*CLI, str(second["port"]), *exact], "released"))
    save(lab.out / "released.json", gap)
    check(not gap["rows"] and not gap["unavailable"], "endpoint still seen")
    c = lab.launch()
    old = lab.bind(c, "old", port=second["port"])
    lab.probe(c, old)
    sample = query("reused", [old], *exact)
    d = lab.launch()
    watch = sp.Popen([*CLI, str(old["port"]), *exact, "--samples", "24"],
                     cwd=lab.tmp, stdout=sp.PIPE, stdin=sp.DEVNULL)
    line = reader(watch.stdout)
    try:
        stream = [json.loads(line())]
        check(score([old], stream[0])["passed"], "watch mismatch")
        lab.stop(c)
        new = lab.bind(d, "new", port=old["port"])
        lab.probe(d, new)
        stream.extend(json.loads(line()) for _ in range(23))
    finally:
        check(watch.wait(timeout=8) == 0, "watch exit")
    series = [before, gap, sample, *stream]
    path = lab.out / "timeline.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in series), encoding="utf8")
    replay = json.loads(lab.run([*CLI, str(old["port"]), *exact, "--history", path], "history"))
    save(lab.out / "history.json", replay)
    check([r["refs"] for r in replay[:3]] == [[a.ref], [], [c.ref]]
          and replay[1]["status"] == "not_observed", "past was rewritten")
    after = [s for s in stream if s["start_ns"] >= new["bound_ns"]]
    check(after and all(score([new], s)["passed"] for s in after)
          and replay[-1]["refs"] == [d.ref], "stale owner")
    lab.log["handoff_ms"] = (after[0]["end_ns"] - new["bound_ns"]) / 1e6
    query("after", [new], *exact)
    lab.probe(a, v4)
    lab.log["scores"] = results
    lab.log["passed"] = True


def run(doctor):
    tmp = tempfile.TemporaryDirectory(prefix="dp05-")
    lab = Lab(HERE, Path(tmp.name), doctor)
    try:
        drive(lab)
    finally:
        try:
            lab.clean()
        finally:
            tmp.cleanup()
            lab.log["scratch_removed"] = not lab.tmp.exists()
            save(lab.out / "run.json", lab.log)
    print("ready", lab.log["ready"], "passed", lab.log.get("passed"), "clean", lab.log["clean"],
          "handoff_ms", lab.log.get("handoff_ms"))


if __name__ == "__main__":
    run("--doctor" in sys.argv)
