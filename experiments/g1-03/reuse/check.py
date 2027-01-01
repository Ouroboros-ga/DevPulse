"""Validate handle truth, obtain independent collision indices, and re-query frozen exports."""
import copy
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from run import sources
from audit import key, operation, read, response, score
from batch import digest, ROOT


def query(data, target):
    cmd = [sys.executable, "-IBS", ROOT/"query.py", *map(str, key(target))]
    return json.loads(subprocess.check_output(cmd, input=data, timeout=10))


def find_match(pairs):
    collisions = []
    for i, old in enumerate(pairs):
        a, s = old["launcher"], old["service"]
        for j, other in enumerate(pairs[i+1:], i+1):
            for role in ("launcher", "service"):
                nxt = other[role]
                if a["pid"] == nxt["pid"] and nxt["created"] < s["ended"]:
                    assert a["ended"] < nxt["created"] and old["released"] < nxt["created"]
                    collisions.append((i, j, role))
    return sorted(collisions, key=lambda m: (m[1], m[0]))


def instance(raw, r):
    matches = [v for v in raw["rows"] if key(v) == key(r)]
    assert len(matches) == 1, "missing or duplicate observation"
    return matches[0]


def validate_answer(raw, reply, old, mode, during):
    chain = [old["service"], old["launcher"]]
    stats = score(chain, raw, reply)
    svc = instance(raw, chain[0])
    assert svc["current"] and svc["parent"] == chain[1]["pid"]
    if mode == "history":
        assert stats["edges"] == stats["exited"] == 1
        original = instance(raw, chain[1])
        assert original["ended"] == chain[1]["ended"] and not original["current"]
        assert original["seq"] < svc["seq"]
        assert reply["edges"][0]["parent"] == key(chain[1])
        assert reply["source"]["candidate"] == key(chain[1])
    else:
        assert stats["edges"] == 0 and reply["source"] is None
        assert reply["stop"] == dict(depth=1, reason="time_or_sequence" if during else "before_window")


def wrong_generation_control(raw, reply, old, new):
    """The scorer must reject even an internally consistent PID-only substitution."""
    changed = copy.deepcopy(reply)
    changed["edges"][0]["parent"] = key(new)
    changed["nodes"][1]["key"] = key(new)
    changed["source"]["candidate"] = key(new)
    try:
        validate_answer(raw, changed, old, "history", True)
    except AssertionError:
        return
    raise AssertionError("scorer accepted a different generation")


def audit(base):
    t = read(base/"truth.json")
    out = ROOT/".local"/base.name
    actual = sources(out)
    if "extended" not in t:
        # Original short-window runs predate the new option. Only their driver changed.
        actual["run.py"] = digest(out/"run.py")
    assert t["sources"] == actual
    assert read(base/"manifest.json") == {p.name: digest(p) for p in base.glob("*.json")
                                          if p.name != "manifest.json"}
    assert not t["elevated"] and t["clean"] and not t["remaining"] and not (base/"scratch").exists()
    pairs = t["pairs"]
    assert 0 < len(pairs) <= t["limit"] and t["job"]["processes"] >= len(pairs)*2
    assert len({b["id"] for b in pairs}) == len(pairs)
    assert len({tuple(key(b[k])) for b in pairs for k in ("launcher", "service")}) == 2*len(pairs)
    for i, b in enumerate(pairs):
        assert b["index"] == i
        if i:
            assert b["begin_ns"] - pairs[i-1]["begin_ns"] >= (t["period"]-.005)*1e9
        alive_before = sum(prev["service"]["ended"] > b["launcher"]["created"]
                           for prev in pairs[:i])
        assert alive_before < t["pool"]
        a, s = b["launcher"], b["service"]
        operation([s, a])
        response(b["initial"], b)
        response(b["survived"], b)
        assert b["initial"]["at"] < a["ended"] <= b["released"] <= b["survived"]["at"] < s["ended"]
    hits = find_match(pairs)
    # Count reuse after the old service is gone separately, never as an eligible hit.
    retired = [(nxt["created"] - b["launcher"]["ended"])/1e7
               for i, b in enumerate(pairs) for other in pairs[i+1:]
               for nxt in (other["launcher"], other["service"])
               if b["launcher"]["pid"] == nxt["pid"]
               and b["service"]["ended"] <= nxt["created"]]
    if retired:
        print("excluded pairs (old service ended)", len(retired), "range_s",
              round(min(retired), 4), round(max(retired), 4))
    match = t["match"]
    print(base.name, "pairs", len(pairs), "elapsed_s", round((t["end"]-t["start"])/1e7, 3),
          "matches", len(hits))
    if match:
        i, j, role = hits[0]
        assert (i, j, role) == (match["old"], match["new"], match["role"])
        assert j == len(pairs)-1
        old, other = pairs[i], pairs[j]
        new = other[role]
        assert old["service"]["created"] < old["launcher"]["ended"] < new["created"]
        assert new["ended"] < old["service"]["ended"]
        assert old["id"] != other["id"] and old["port"] != other["port"]
        print("pair numbers", i+1, j+1, role, "exit_to_reuse_s",
              (new["created"]-old["launcher"]["ended"])/1e7)
        stages = {"during": match["during"], "after": match["after"]}
        for field in ("other_before", "other_after"):
            response(match["during"][field], other)
        assert max(other[k]["ended"] for k in ("service", "launcher")) < match["after"]["before"]["at"]
    else:
        assert not hits and len(pairs) == t["limit"]
        old = pairs[-1]
        stages = {"control": t["no_match"]}
    nonces = set()
    for stage, probes in stages.items():
        during = stage == "during"
        for field in ("before", "after"):
            response(probes[field], old)
            assert probes[field]["nonce"] not in nonces
            nonces.add(probes[field]["nonce"])
        assert old["survived"]["at"] <= probes["before"]["at"] <= probes["after"]["at"]
        for mode in ("history", "current"):
            raw_bytes = (base/f"{stage}-{mode}.stream.json").read_bytes()
            raw = json.loads(raw_bytes)
            reply = read(base/f"{stage}-{mode}.query.json")
            assert probes["before"]["at"] <= raw["at"] <= probes["after"]["at"]
            assert query(raw_bytes, old["service"]) == reply
            validate_answer(raw, reply, old, mode, during)
            if match:
                same_pid = [r for r in raw["rows"] if r["pid"] == new["pid"]]
                if during:
                    assert new["created"] < probes["before"]["at"] < raw["at"] < probes["after"]["at"] < new["ended"]
                    assert probes["other_before"]["at"] <= raw["at"] <= probes["other_after"]["at"]
                    replacement = instance(raw, new)
                    assert replacement["current"] and replacement["seq"] > instance(raw, old["service"])["seq"]
                    assert query(raw_bytes, new)["nodes"][0]["state"] == "observed"
                    # A PID-only lookup would point at precisely the wrong process.
                    assert [key(x) for x in same_pid if x["current"]] == [key(new)]
                    if mode == "history":
                        # Offline negative control, never folded into live tallies.
                        wrong_generation_control(raw, reply, old, new)
                        altered = copy.deepcopy(raw)
                        altered["rows"].remove(instance(altered, old["launcher"]))
                        missing = query(json.dumps(altered).encode(), old["service"])
                        assert not missing["edges"] and missing["source"] is None
                        assert missing["stop"]["reason"] == "time_or_sequence"
                elif mode == "history":
                    assert instance(raw, new)["ended"] == new["ended"]
                else:
                    assert not same_pid
                assert all(node["key"] != key(new) for node in reply["nodes"])
            print(stage, mode, "edges", len(reply["edges"]), "stop", reply["stop"]["reason"],
                  "ms", round(probes[mode+"_ms"], 3))
    if match:
        print("offline controls: old record deletion stopped traversal, wrong generation rejected")
    print("verified" if match else "clean control only, PID reuse unverified")
    return bool(match)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2 or not re.fullmatch(r"reuse-\d{8}-\d{6}-[0-9a-f]{8}", sys.argv[1]):
        raise SystemExit("Use unoptimized Python and one reuse batch ID")
    sys.exit(0 if audit(ROOT/"evidence"/sys.argv[1]) else 3)
