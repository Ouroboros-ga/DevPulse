"""Post-cleanup audit of public evidence only. No candidate or fixture imports."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

import score

MODES = ("cwd", "argv", "joint")
FOLLOW_MODES = ("joint", "strict", "links")
EXTRA = ("plain_swap", "nested_cross", "noisy_cross")
CASES = (
    "parallel", "cross_tree", "cross_repo", "sibling", "nested", "loose", "broken_gitfile",
    "relative", "moved_relative", "moved_absolute", "deny_cwd", "deny_relative", "deny_query",
    "module_eval", "decoy", "from_root", "retarget", "external", "submodule", "switch",
    "detached", "locked_head",
)


def read(path):
    return json.loads(path.read_bytes())


def check_git(run, truth, check):
    observed = []
    for call in run["git"]:
        if call["args"][:2] != ["rev-parse", "--path-format=absolute"]:
            continue
        root, common, private, oid, head = call["stdout"].splitlines()
        observed.append(dict(worktree=str(Path(root)), repo=str(Path(common)),
                             private=str(Path(private)), commit=oid,
                             branch="detached@" + oid if head == "HEAD" else head,
                             observed_ns=call["observed_ns"]))
    check(len(run["trees"]) == 5 and all(tree in observed for tree in run["trees"])
          and len({t["repo"] for t in run["trees"][:3]}) == 1
          and len({t["private"] for t in run["trees"][:3]}) == 3, "git topology")
    for target in truth:
        expected = target["expected"]
        if expected["worktree"] is None:
            check(target["case"] in ("loose", "external", "broken_gitfile"), "missing Git truth")
            continue
        matching = [state for state in observed if all(state[k] == expected[k]
                    for k in ("worktree", "branch", "repo"))]
        check(bool(matching) and Path(expected["entry"]).is_relative_to(expected["worktree"]),
              "Git query disagrees with truth")
        if target["case"] in ("switch", "detached"):
            check(len(matching) == 2 and target["git_after"] == matching[0]
                  and target["git_before"] in run["trees"]
                  and target["git_before"]["branch"] != expected["branch"], "insufficient Git window")


def check_access(run, truth, check):
    denied = {score.identity(t): t["case"] for t in truth if t["case"].startswith("deny_")}
    check(len(run["access"]) == 6 and {score.identity(e) for e in run["access"]} == denied.keys(),
          "missing permission evidence")
    for event in run["access"]:
        limited = denied.get(score.identity(event)) == "deny_query"
        check(event["before"] == 0 and event["after"] == event["read"] == 5
              and event["limited"] == (5 if limited else 0)
              and event["rights"] == (0x1010 if limited else 0x10), "access denial unverified")
    check(run["share_probe"] == [32, 0], "HEAD sharing not verified")


def verify(directory, record=False):
    run = read(directory / "run.json")
    follow = run.get("follow", False)
    modes = FOLLOW_MODES if follow else MODES
    cases = CASES + EXTRA if follow else CASES
    truth = read(directory / "truth.json")
    errors = []

    def check(condition, label):
        if not condition and label not in errors:
            errors.append(label)

    check(run["clean"] and run["ready"] and not run["doctor"] and not run.get("error"),
          "incomplete run")
    env = run["environment"]
    check(not env["elevated"] and not env["token_elevated"] and env["integrity_rid"] < 12288,
          "elevated")
    check(Counter((t["case"], t["runtime"]) for t in truth) ==
          Counter({(case, runtime): 3 if case == "parallel" else 1
                   for case in cases for runtime in ("node", "python")}), "case inventory")
    check(len({t["id"] for t in truth}) == len(truth), "reused fixture ID")
    check_git(run, truth, check)
    check_access(run, truth, check)
    launches = {score.identity(p): p for p in run["launches"]}
    exits = {score.identity(p): p for p in run["exits"]}
    check(len(launches) == len(exits) == len(truth) + 1 and launches.keys() == exits.keys()
          and all(p["code"] == 0 and p["exited_ft"] > p["created_ft"] for p in exits.values()),
          "exit identities")
    check(len({c["challenge"] for c in run["checks"]}) == len(run["checks"])
          and all(c["verified"] and c["reply"]["challenge"] == c["challenge"]
                  and c["reply"]["id"] == launches[score.identity(c)]["id"]
                  and c["pid"] == c["reply"]["pid"] for c in run["checks"]), "fixture challenge")
    for t in truth:
        key = score.identity(t)
        action = launches[key]
        probes = [c for c in run["checks"] if score.identity(c) == key]
        check(t["verified"] and action["id"] == t["id"] and action["runtime"] == t["runtime"]
              and probes[0]["phase"] == "doctor" and probes[-1]["phase"] == "recheck"
              and Path(probes[0]["reply"]["cwd"]) == Path(action["cwd"])
              and all(probes[-1]["reply"][k] == t["expected"][k] for k in ("cwd", "entry", "loaded")),
              "truth and independent reports disagree")
    if follow:
        swap = run["swap"]
        group = [t for t in truth if t["case"] in EXTRA]
        check(len(group) == 6 and all(swap["birth_ns"] < launches[score.identity(t)]["started_ns"]
              < min(swap["changed_ns"], run["noise_ns"]) for t in group)
              and all(swap["at_launch"] == t["expected"]["project"]
                      and swap["at_query"] != swap["at_launch"]
                      for t in group if t["case"] == "plain_swap"), "missing substitution")
    batches = 9 if follow else 8
    check(len(run["costs"]) == batches and len(run["queries"]) == batches * 3, "incomplete measurement")
    for batch in run["costs"]:
        check(set(batch["order"]) == {"baseline", *modes}, "condition order")
        reference = None
        for mode in batch["order"]:
            cost = batch[mode]
            check(cost["elapsed_ms"] > 0 and cost["write_bytes"] >= 0 and cost["cpu_ms"] >= 0
                  and cost["sample_peak_bytes"] == max(cost["samples"])
                  and cost["rss_bytes"] == median(cost["samples"]) > 0, "invalid group counters")
            checks = [run["checks"][i] for i in cost["checks"]]
            keys = {score.identity(c) for c in checks}
            check(len(keys) == 6 and all(c["phase"] == mode for c in checks)
                  and (reference is None or keys == reference), "unpaired cost windows")
            reference = keys
            if mode == "baseline":
                check(cost["query"] is None, "baseline used a candidate")
            else:
                q = run["queries"][cost["query"]]
                child = q["cost"]
                check(cost["write_bytes"] >= child["write_bytes"] >= q["stdout_bytes"] > 0
                      and cost["cpu_ms"] >= child["cpu_ms"] >= 0
                      and cost["elapsed_ms"] >= child["elapsed_ms"] > 0
                      and child["samples"] and child["peak_bytes"] >= max(child["samples"])
                      and child["rss_bytes"] == median(child["samples"]) > 0, "invalid candidate counters")
                check(q["mode"] == mode and q["args"] == [mode, *sorted(f"{p}@{s}" for p, s in keys)]
                      and q["exit"] == 0 and q["created_ft"] < q["exited_ft"]
                      and all(s < q["created_ft"] and q["exited_ft"] < exits[p, s]["exited_ft"]
                              for p, s in keys), "query identity or window")

    for mode in modes:
        export = read(directory / (mode + ".json"))
        merged = dict(mode=mode, rows=[], reverse=[])
        for q in run["queries"]:
            if q["mode"] != mode:
                continue
            raw = (directory / q["raw"]).read_bytes()
            check(len(raw) == q["stdout_bytes"] and hashlib.sha256(raw).hexdigest() == q["stdout_sha256"],
                  mode + " raw output changed")
            public = json.loads(raw)
            check(public["mode"] == mode and all(
                q["started_ns"] <= r["observed_ns"] <= q["ended_ns"] for r in public["rows"]),
                mode + " observation out of window")
            for field in ("rows", "reverse"):
                merged[field].extend(public[field])
        check(merged == export, mode + " aggregate differs from raw")
        result = score.compare(truth, export)
        saved = directory / (mode + "-score.json")
        if record:
            saved.write_text(json.dumps(result, indent=2), encoding="utf-8")
        else:
            check(read(saved) == result, mode + " replay mismatch")
        reverse = result["reverse"]
        check(not result["unexpected"] and not reverse["extra"] and not reverse["missing"],
              mode + " unexpected identity or reverse references")
        for field, values in result["metrics"].items():
            check(not any(values[k] for k in ("missing", "duplicate", "no_truth",
                                              "negative_missing", "negative_duplicate")),
                  mode + " incomplete " + field)
            if mode in ("strict", "links") or mode == "joint" and not follow:
                check(not values["wrong"] and not values["false_positive"], "unsafe " + field)
            if mode == "joint" and follow:
                check(not values["false_positive"] and values["wrong"] == (2 if field == "entry" else 0),
                      "unexpected baseline errors")
        check(result["metrics"]["loaded"]["unknown"] == len(truth), mode + " guessed version")
        if mode == "strict":
            associations = {score.identity(r): r["fields"] for r in export["rows"]}
        if mode == "links":
            for r in export["rows"]:
                expected = associations[score.identity(r)]
                if r["runtime"] != "unknown":
                    check(r.get("association") == {k: expected[k] for k in
                          ("project", "repo", "worktree", "branch")}, "strict evidence lost")
        if follow:
            for detail in result["details"]:
                case, facts = detail["case"], detail["fields"]
                if case == "plain_swap":
                    check(facts["entry"]["status"] == ("wrong" if mode == "joint" else "candidate")
                          and facts["project"]["status"] == "candidate", "swap not detected")
                if case in ("noisy_cross", "nested_cross", "relative", "moved_relative",
                            "retarget", "nested", "module_eval", "deny_relative", "deny_query"):
                    check(facts["project"]["status"] in ("candidate", "unknown"), "unsafe promotion")
                if case == "submodule" and mode != "joint":
                    check(all(facts[k]["status"] == "correct" for k in ("repo", "worktree", "branch")),
                          "module missing")
                if case in ("cross_tree", "cross_repo", "sibling", "moved_absolute", "external",
                            "deny_cwd") and mode == "links":
                    check(facts["project"]["status"] == "correct", "direct link lost")
        if mode in ("joint", "strict"):
            for detail in result["details"]:
                case = detail["case"]
                fields = detail["fields"]
                if case in ("parallel", "decoy", "from_root", "switch", "detached"):
                    check(all(fields[k]["status"] == "correct" for k in score.FIELDS if k != "loaded"),
                          case + " positive chain incomplete")
                if case in ("cross_tree", "cross_repo", "sibling", "nested", "moved_absolute"):
                    check(fields["project"]["status"] == "candidate" and
                          fields["project"]["expected"] in fields["project"]["values"],
                          case + " lost project evidence")
                if case in ("cross_tree", "cross_repo", "moved_absolute", "retarget"):
                    check(fields["worktree"]["status"] == "candidate" and
                          fields["worktree"]["expected"] in fields["worktree"]["values"],
                          case + " lost tree evidence")
                if case in ("deny_query", "deny_relative", "deny_cwd"):
                    check(fields["cwd"]["status"] == "unknown", case + " invented directory")
                if case in ("relative", "moved_relative", "retarget", "module_eval"):
                    check(fields["entry"]["status"] in ("candidate", "unknown"),
                          case + " overstated entry")
    return dict(accepted=not errors, errors=errors, instances=len(truth), queries=len(run["queries"]))


if __name__ == "__main__":
    try:
        result = verify(Path(sys.argv[1]))
    except (OSError, IndexError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps(dict(accepted=False, error=type(exc).__name__)))
        sys.exit(2)
    print(json.dumps(result))
    sys.exit(0 if result["accepted"] else 1)
