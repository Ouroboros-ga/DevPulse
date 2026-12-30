"""Windows acceptance checks through the controller CLI and its evidence only."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Live(unittest.TestCase):
    def read(self, file):
        return json.loads((self.root / file).read_bytes())

    def drive(self, *args, code=0):
        # Read-only assertions inspect one immutable run. Failure and Doctor
        # journeys each get their own run, regardless of suite order.
        if not args and hasattr(type(self), "positive"):
            self.root = type(self).positive
            return self.read("run.json")
        result = subprocess.run([sys.executable, "-EBS", HERE / "experiment.py", *args],
                                cwd=HERE, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout or result.stderr)
        print(result.stdout.decode().strip(), flush=True)
        self.root = HERE / "evidence" / json.loads(result.stdout)["run"]
        run = self.read("run.json")
        self.assertFalse(run["environment"]["elevated"])
        self.assertTrue(run["clean"])
        self.assertFalse(Path(run["scratch"]).exists())
        self.assertEqual(len(run["exits"]), len(run["launches"]))
        self.assertEqual({(p["pid"], p["created_ft"]) for p in run["launches"]},
                         {(p["pid"], p["created_ft"]) for p in run["exits"]
                          if p["code"] == 0 and p["exited_ft"] > p["created_ft"]})
        before, after = [r for r in run["checks"] if r["phase"].startswith("witness")]
        self.assertEqual(before["reply"]["id"], after["reply"]["id"])
        self.assertNotEqual(before["challenge"], after["challenge"])
        self.assertTrue(before["verified"] and after["verified"])
        if not args:
            type(self).positive = self.root
        return run

    def test_doctor_six_live_siblings_on_three_verified_trees(self):
        log = self.drive("--doctor-only")
        self.assertTrue(log["ready"])
        self.assertIsNone(log["accepted"])
        self.assertFalse(log["queries"])
        self.assertFalse((self.root / "joint.json").exists())
        trees = log["trees"][:3]
        self.assertEqual(len({tree["repo"] for tree in trees}), 1)
        self.assertEqual(len({tree["private"] for tree in trees}), 3)
        self.assertEqual(len({tree["worktree"] for tree in trees}), 3)
        self.assertEqual(trees[0]["repo"], trees[0]["private"])
        truth = self.read("truth.json")
        primary = [t for t in truth if t["case"] == "parallel"]
        self.assertEqual(len(primary), 6)
        self.assertEqual({(t["runtime"], t["expected"]["worktree"]) for t in primary},
                         {(runtime, tree["worktree"]) for runtime in ("node", "python") for tree in trees})
        self.assertEqual(len({p["id"] for p in primary}), 6)
        self.assertTrue(all(t["verified"] for t in truth))
        starts = [a["created_ft"] for a in log["launches"][:7]]
        self.assertLess(max(starts), min(e["exited_ft"] for e in log["exits"][:7]))


    def test_cwd_only_can_find_real_git_roots_in_both_directions(self):
        log = self.drive()
        rows = self.read("cwd.json")["rows"]
        targets = [t for t in self.read("truth.json") if t["case"] == "parallel"]
        self.assertEqual(len(targets), 6)
        for t in targets:
            r, = [r for r in rows if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
            for field in ("cwd", "project", "repo", "worktree", "branch"):
                fact = r["fields"][field]
                self.assertEqual((fact["status"], fact["values"]), ("confirmed", [t["expected"][field]]))
                self.assertTrue(fact["reason"])
            for field in ("entry", "loaded"):
                self.assertEqual(r["fields"][field]["status"], "unknown")
            refs = [e for e in self.read("cwd.json")["reverse"]
                    if (e["pid"], e["created_ft"]) == (t["pid"], t["created_ft"])]
            self.assertEqual(refs, [dict(pid=t["pid"], created_ft=t["created_ft"],
                                         worktree=t["expected"]["worktree"], status="confirmed")])
        query = next(q for q in log["queries"] if q["mode"] == "cwd")
        # Start with each of the three Git roots, never the target PID, and
        # compare the complete answer within this simultaneous six-instance batch.
        for mode in ("cwd", "argv", "joint"):
            first = next(q for q in log["queries"] if q["mode"] == mode)
            reverse = self.read(first["raw"])["reverse"]
            for tree in log["trees"][:3]:
                root = tree["worktree"]
                refs = [e for e in reverse if e["worktree"] == root]
                self.assertEqual(len(refs), 2)
                self.assertEqual({(e["pid"], e["created_ft"]) for e in refs if e["status"] == "confirmed"},
                                 {(t["pid"], t["created_ft"]) for t in targets
                                  if t["expected"]["worktree"] == root})
        self.assertGreater(query["exited_ft"], query["created_ft"])
        self.assertEqual(query["exit"], 0)
        self.assertEqual((self.root / query["raw"]).stat().st_size, query["stdout_bytes"])

    def test_absolute_entry_is_independent_of_current_directory(self):
        self.drive()
        truth = self.read("truth.json")
        for mode in ("argv", "joint"):
            export = self.read(f"{mode}.json")
            for t in (t for t in truth if t["case"] == "parallel"):
                r, = [r for r in export["rows"]
                      if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                self.assertEqual(r["runtime"], t["runtime"])
                self.assertEqual(r["fields"]["cwd"]["status"], "unknown" if mode == "argv" else "confirmed")
                for name in ("entry", "project", "repo", "worktree", "branch"):
                    claim = r["fields"][name]
                    self.assertEqual((claim["status"], claim["values"]), ("confirmed", [t["expected"][name]]))
                self.assertEqual(r["fields"]["loaded"]["status"], "unknown")
                self.assertEqual(r["contexts"]["entry"]["worktree"], t["expected"]["worktree"])

    def test_conflicts_preserve_each_context_without_destroying_shared_facts(self):
        self.drive()
        truth = [t for t in self.read("truth.json") if t["case"] in ("cross_tree", "cross_repo", "sibling")]
        self.assertEqual(len(truth), 6)
        for t in truth:
            answers = {m: next(r for r in self.read(f"{m}.json")["rows"]
                               if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"]))
                       for m in ("cwd", "argv", "joint")}
            expected = t["expected"]
            self.assertNotEqual(answers["cwd"]["fields"]["project"]["values"], [expected["project"]])
            self.assertEqual(answers["argv"]["fields"]["project"]["values"], [expected["project"]])
            joint = answers["joint"]
            self.assertEqual(joint["fields"]["entry"]["values"], [expected["entry"]])
            self.assertEqual(joint["fields"]["cwd"]["values"], [expected["cwd"]])
            self.assertEqual(joint["contexts"]["entry"]["worktree"], expected["worktree"])
            self.assertEqual(joint["contexts"]["cwd"]["worktree"], t["cwd_tree"])
            for field in ("project", "worktree", "repo", "branch"):
                shared = field == "repo" and t["case"] != "cross_repo"
                shared |= t["case"] == "sibling" and field in ("worktree", "branch")
                fact = joint["fields"][field]
                self.assertEqual(fact["status"], "confirmed" if shared else "candidate")
                self.assertIn(expected[field], fact["values"])
            refs = [e for e in self.read("joint.json")["reverse"]
                    if (e["pid"], e["created_ft"]) == (t["pid"], t["created_ft"])]
            self.assertEqual({e["worktree"] for e in refs}, {expected["worktree"], t["cwd_tree"]})
            self.assertEqual(len(refs), 1 if t["case"] == "sibling" else 2)

    def test_nested_units_loose_projects_and_an_invalid_gitfile(self):
        self.drive()
        rows = self.read("joint.json")["rows"]
        cases = {"nested", "loose", "broken_gitfile"}
        truth = [t for t in self.read("truth.json") if t["case"] in cases]
        self.assertEqual(len(truth), 6)
        for t in truth:
            row, = [r for r in rows if r["pid"] == t["pid"] and r["created_ft"] == t["created_ft"]]
            fields = row["fields"]
            if t["case"] == "nested":
                self.assertEqual(fields["project"]["status"], "candidate")
                self.assertEqual(set(fields["project"]["values"]), {
                    t["expected"]["project"], str(Path(t["expected"]["project"]).parent)})
                self.assertEqual(fields["worktree"]["status"], "confirmed")
            else:
                self.assertEqual(fields["project"]["status"], "confirmed")
                for key in ("repo", "worktree", "branch"):
                    self.assertIsNone(t["expected"][key])
                    self.assertEqual(fields[key]["status"], "unknown")
                self.assertEqual(row["contexts"]["entry"]["git"],
                                 "absent" if t["case"] == "loose" else "unresolved")

    def test_relative_script_can_have_an_indistinguishable_twin_after_chdir(self):
        self.drive()
        truth = self.read("truth.json")
        cases = {"relative", "moved_relative", "moved_absolute"}
        targets = [t for t in truth if t["case"] in cases]
        self.assertEqual(len(targets), 6)
        rows = self.read("joint.json")["rows"]
        for target in targets:
            row, = [r for r in rows if (r["pid"], r["created_ft"]) ==
                    (target["pid"], target["created_ft"])]
            fields = row["fields"]
            self.assertEqual(fields["cwd"]["values"], [target["expected"]["cwd"]])
            self.assertEqual(fields["worktree"]["status"], "candidate")
            if target["case"] == "moved_absolute":
                self.assertEqual(fields["entry"]["status"], "confirmed")
                self.assertIn(target["expected"]["worktree"], fields["worktree"]["values"])
            else:
                self.assertEqual(fields["entry"]["status"], "candidate")
                self.assertEqual(target["expected"]["entry"] in fields["entry"]["values"],
                                 target["case"] == "relative")
                self.assertNotEqual(fields["project"]["status"], "confirmed")
        for runtime in ("node", "python"):
            a, b = [t for t in targets if t["case"] != "moved_absolute" and t["runtime"] == runtime]
            self.assertEqual(a["expected"]["cwd"], b["expected"]["cwd"])
            self.assertNotEqual(a["expected"]["entry"], b["expected"]["entry"])

    def test_real_access_denial_is_per_field_and_never_upgraded(self):
        run = self.drive()
        cases = {"deny_cwd", "deny_relative", "deny_query"}
        targets = [t for t in self.read("truth.json") if t["case"] in cases]
        self.assertEqual(len(targets), 6)
        self.assertEqual(len(run["access"]), 6)
        for event in run["access"]:
            self.assertEqual((event["before"], event["after"]), (0, 5))
        for t in targets:
            for mode in ("cwd", "argv", "joint"):
                row, = [r for r in self.read(mode + ".json")["rows"]
                        if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                fields = row["fields"]
                self.assertEqual(fields["cwd"]["status"], "unknown")
                if mode == "cwd" or t["case"] != "deny_cwd":
                    self.assertTrue(all(f["status"] == "unknown" for f in fields.values()))
                elif mode == "joint":
                    self.assertEqual(fields["cwd"]["reason"], "access_denied")
                    self.assertEqual(fields["entry"]["values"], [t["expected"]["entry"]])
                    self.assertEqual(fields["worktree"]["status"], "candidate")
                    self.assertIn(t["expected"]["worktree"], fields["worktree"]["values"])

    def test_git_observation_tracks_switch_and_detachment_while_code_keeps_running(self):
        run = self.drive()
        targets = [t for t in self.read("truth.json") if t["case"] in ("switch", "detached")]
        self.assertEqual(len(targets), 4)
        for t in targets:
            before, after = t["git_before"], t["git_after"]
            self.assertNotEqual(before["branch"], after["branch"])
            if t["case"] == "switch":
                self.assertNotEqual(before["commit"], after["commit"])
                self.assertNotEqual(t["disk_tag"], t["expected"]["loaded"])
                self.assertEqual(after["branch"], "topic/after")
            else:
                self.assertEqual(after["branch"], "detached@" + after["commit"])
            for mode in ("cwd", "argv", "joint"):
                row, = [r for r in self.read(mode + ".json")["rows"]
                        if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                self.assertEqual(row["fields"]["branch"]["values"], [after["branch"]])
                self.assertEqual(row["fields"]["loaded"]["status"], "unknown")
                self.assertLess(after["observed_ns"], row["observed_ns"])
                self.assertLess(row["observed_ns"], t["rechecked_ns"])
            echoes = [c["reply"]["loaded"] for c in run["checks"] if c["pid"] == t["pid"]
                      and c["created_ft"] == t["created_ft"]]
            self.assertGreaterEqual(len(echoes), 3)
            self.assertEqual(set(echoes), {t["expected"]["loaded"]})

    def test_unreadable_head_does_not_erase_an_independently_verified_tree(self):
        run = self.drive()
        targets = [t for t in self.read("truth.json") if t["case"] == "locked_head"]
        self.assertEqual(len(targets), 2)
        self.assertEqual(run["share_probe"], [32, 0])
        for t in targets:
            for mode in ("cwd", "argv", "joint"):
                r, = [r for r in self.read(mode + ".json")["rows"]
                      if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                self.assertEqual(r["fields"]["branch"]["status"], "unknown")
                for key in ("cwd", "entry", "project", "repo", "worktree"):
                    if (mode, key) not in (("argv", "cwd"), ("cwd", "entry")):
                        self.assertEqual(r["fields"][key]["values"], [t["expected"][key]])
                self.assertTrue(all(ctx["git"] == "head_unreadable" for ctx in r["contexts"].values()))

    def test_interpreter_modes_and_decoy_paths_are_not_script_arguments(self):
        log = self.drive()
        cases = {"module_eval", "decoy", "from_root"}
        truth = [t for t in self.read("truth.json") if t["case"] in cases]
        self.assertEqual(len(truth), 6)
        for t in truth:
            for mode in ("argv", "joint"):
                r, = [r for r in self.read(mode + ".json")["rows"]
                      if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                fields = r["fields"]
                if t["case"] == "module_eval":
                    self.assertEqual(fields["entry"]["status"], "unknown")
                    self.assertEqual(fields["project"]["status"], "candidate" if mode == "joint" else "unknown")
                else:
                    for field in ("entry", "project", "worktree"):
                        self.assertEqual(fields[field]["values"], [t["expected"][field]])
                        self.assertEqual(fields[field]["status"], "confirmed")
        self.assertTrue(all("fixture-secret-" not in f.read_text(encoding="utf-8")
                            for f in self.root.rglob("*.json")))

    def test_invalid_extra_exports_are_rejected_before_persistence(self):
        canary = "fixture-do-not-persist"
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.py"
            bad.write_text(
                "import json, os, sys\n"
                "assert not os.listdir('.') and not sys.stdin.read()\n"
                "assert set(os.environ) <= {'SYSTEMROOT','LC_CTYPE'}\n"
                "assert len(sys.argv) == 8 and all(x.replace('@','').isdecimal() for x in sys.argv[2:])\n"
                f"print(json.dumps(dict(mode=sys.argv[1], rows=[], reverse=[], password='{canary}')))\n"
                f"print('{canary}', file=sys.stderr)\n", encoding="utf-8")
            run = self.drive("--candidate", bad, code=1)
        self.assertEqual(run["queries"][0]["exit"], 0)
        self.assertEqual(run["error"], "unsafe candidate export")
        self.assertFalse(run["accepted"])
        self.assertFalse((self.root / "raw").exists())
        self.assertFalse(any(canary.encode() in f.read_bytes() for f in self.root.rglob("*.json")))

    def test_failed_challenge_blocks_the_candidate_and_cleans_the_witness(self):
        log = self.drive("--wrong-id", code=1)
        self.assertFalse(log["accepted"])
        self.assertEqual(log["queries"], [])
        self.assertEqual(log["error"], "fixture identity or path mismatch")
        self.assertFalse(log["checks"][1]["verified"])

    def test_live_directory_junction_retargeting_can_invalidate_absolute_argv(self):
        run = self.drive()
        targets = [t for t in self.read("truth.json") if t["case"] == "retarget"]
        self.assertEqual(len(targets), 2)
        self.assertNotEqual(run["junction"]["at_launch"], run["junction"]["at_query"])
        for t in targets:
            def lookup(mode):
                return next(row["fields"] for row in self.read(mode + ".json")["rows"]
                            if (row["pid"], row["created_ft"]) == (t["pid"], t["created_ft"]))
            self.assertNotEqual(lookup("argv")["entry"]["values"], [t["expected"]["entry"]])
            joint = lookup("joint")
            self.assertEqual(joint["entry"]["status"], "candidate")
            self.assertEqual(joint["entry"]["reason"], "redirected_argv")
            for field in ("project", "worktree"):
                self.assertEqual(joint[field]["status"], "candidate")
                self.assertIn(t["expected"][field], joint[field]["values"])

    def test_git_cwd_must_not_assign_an_external_entry_to_that_repository(self):
        self.drive()
        targets = [t for t in self.read("truth.json") if t["case"] == "external"]
        self.assertEqual(len(targets), 2)
        for t in targets:
            self.assertIsNone(t["expected"]["worktree"])
            for mode in ("cwd", "argv", "joint"):
                row, = [r for r in self.read(mode + ".json")["rows"]
                        if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
                expected = {"cwd": "confirmed", "argv": "unknown", "joint": "candidate"}[mode]
                self.assertEqual(row["fields"]["worktree"]["status"], expected)

    def test_actual_submodule_is_not_a_linked_checkout_of_its_parent(self):
        run = self.drive()
        targets = [t for t in self.read("truth.json") if t["case"] == "submodule"]
        self.assertEqual(len(targets), 2)
        for t in targets:
            self.assertNotEqual(t["expected"]["repo"], run["trees"][0]["repo"])
            self.assertNotEqual(t["expected"]["repo"], run["trees"][3]["repo"])
            row, = [r for r in self.read("joint.json")["rows"]
                    if (r["pid"], r["created_ft"]) == (t["pid"], t["created_ft"])]
            self.assertEqual(row["fields"]["project"]["values"], [t["expected"]["project"]])
            self.assertEqual(row["contexts"]["entry"]["git"], "unresolved")
            for name in ("repo", "worktree", "branch"):
                self.assertEqual(row["fields"][name]["status"], "unknown")

    def test_paired_costs_use_same_real_targets_and_rotate_all_conditions(self):
        log = self.drive()
        costs = log["costs"]
        self.assertEqual(len(costs), 8)
        self.assertEqual(len({tuple(c["order"]) for c in costs}), 4)
        for batch in costs:
            self.assertEqual(set(batch["order"]), {"baseline", "cwd", "argv", "joint"})
            for mode in batch["order"]:
                cost = batch[mode]
                self.assertEqual(len(cost["checks"]), 6)
                self.assertEqual({log["checks"][i]["pid"] for i in cost["checks"]}, set(batch["pids"]))
                self.assertGreater(cost["elapsed_ms"], 0)
                self.assertGreaterEqual(cost["cpu_ms"], 0)
                self.assertGreater(cost["rss_bytes"], 0)
                self.assertGreaterEqual(cost["sample_peak_bytes"], cost["rss_bytes"])
                self.assertGreaterEqual(cost["write_bytes"], 0)
                if mode == "baseline":
                    self.assertIsNone(cost["query"])
                else:
                    q = log["queries"][cost["query"]]
                    self.assertEqual(q["mode"], mode)
                    child = q["cost"]
                    self.assertGreater(child["elapsed_ms"], 0)
                    self.assertGreaterEqual(child["peak_bytes"], max(child["samples"]))
                    self.assertGreaterEqual(child["write_bytes"], q["stdout_bytes"])
                    self.assertGreaterEqual(cost["write_bytes"], child["write_bytes"])

    def test_independent_replay_separates_observed_failures_from_acceptance(self):
        run = self.drive()
        self.assertTrue(run["accepted"])
        report = self.read("audit.json")
        self.assertEqual(report["errors"], [])
        self.assertTrue(report["accepted"])
        for mode in ("cwd", "argv", "joint"):
            saved = self.read(mode + "-score.json")
            result = subprocess.run([sys.executable, "-IBS", HERE / "score.py",
                                     self.root / "truth.json", self.root / (mode + ".json")],
                                    capture_output=True)
            self.assertEqual(result.returncode, 1)  # None can prove the loaded revision.
            self.assertEqual(saved, json.loads(result.stdout))
            self.assertEqual(saved["metrics"]["loaded"]["unknown"], 48)
            self.assertFalse(saved["passed"])
        self.assertGreater(self.read("cwd-score.json")["metrics"]["worktree"]["wrong"], 0)
        self.assertGreater(self.read("argv-score.json")["metrics"]["entry"]["wrong"], 0)
        self.assertEqual(self.read("joint-score.json")["metrics"]["project"]["wrong"], 0)
        result = subprocess.run([sys.executable, "-EBS", HERE / "audit.py", self.root],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
        self.assertEqual(json.loads(result.stdout), report)

    def test_saved_failures_expose_the_actual_difference_not_just_an_exit_code(self):
        self.drive()
        proc = subprocess.run([sys.executable, "-EBS", HERE / "controls.py", self.root],
                              capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stdout or proc.stderr)
        expected = {"wrong": "wrong", "missing": "missing", "duplicate": "duplicate",
                    "identity": "missing", "empty": "no_truth", "version": "wrong",
                    "non_git": "false_positive"}
        for name, status in expected.items():
            report = self.read(f"controls/{name}/score.json")
            field = "loaded" if name == "version" else "worktree"
            self.assertEqual(report["metrics"][field][status], 48 if name == "empty" else 1)
        self.assertEqual(len(self.read("controls/reverse/score.json")["reverse"]["missing"]), 1)
        self.assertEqual(len(self.read("controls/identity/score.json")["unexpected"]), 1)
        repeat = subprocess.run([sys.executable, "-EBS", HERE / "audit.py", self.root], capture_output=True)
        self.assertEqual(repeat.returncode, 0)

    def test_replay_rejects_unproven_permissions_and_corrupted_measurements(self):
        self.drive()
        with tempfile.TemporaryDirectory() as tmp:
            copied = Path(tmp) / "trial"
            shutil.copytree(self.root, copied)
            for defect in ("access", "costs", "branch", "evidence"):
                with self.subTest(defect=defect):
                    run = self.read("run.json")
                    if defect == "access":
                        run["access"][0]["after"] = 0
                    elif defect == "costs":
                        run["costs"][0]["cwd"]["write_bytes"] = 0
                    elif defect == "branch":
                        run["trees"][1]["branch"] = "fabricated"
                    else:
                        raw = copied / run["queries"][0]["raw"]
                        raw.write_bytes(raw.read_bytes() + b" ")
                    (copied / "run.json").write_text(json.dumps(run), encoding="utf-8")
                    p = subprocess.run([sys.executable, "-EBS", HERE / "audit.py", copied], capture_output=True)
                    self.assertEqual(p.returncode, 1, p.stdout)
                    self.assertFalse(json.loads(p.stdout)["accepted"])

    def test_ordinary_token_and_runtime_fingerprints_are_recorded(self):
        run = self.drive()
        env = run["environment"]
        self.assertFalse(env["token_elevated"])
        self.assertLess(env["integrity_rid"], 12288)
        self.assertEqual(env["psutil"], "7.2.2")
        self.assertEqual(len(env["psutil_binary_sha256"]), 64)
        self.assertEqual(env["node_arch"], "x64")
        self.assertEqual(env["bits"], 64)
        self.assertTrue(all(q["sha256"] == run["sha256"][str(Path("g1-04") / "candidate.py")]
                            for q in run["queries"]))

    def test_aggregate_separates_denominators_groups_and_costs_without_leaking_answers(self):
        self.drive()
        command = [sys.executable, "-EBS", HERE / "report.py", self.root]
        proc = subprocess.run(command, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout[:200])
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["instances"], 48)
        self.assertEqual(summary["queries"], 24)
        self.assertEqual(summary["cases"]["parallel"]["joint"]["worktree"]["correct"], 6)
        self.assertEqual(summary["runtimes"]["python"]["joint"]["cwd"]["correct"], 21)
        self.assertEqual(summary["all"]["cwd"]["worktree"]["false_positive"], 2)
        self.assertEqual(summary["all"]["joint"]["worktree"]["valid"], 42)
        self.assertEqual(summary["all"]["joint"]["worktree"]["candidate_hits"], 14)
        self.assertEqual(summary["reverse"]["joint"]["candidate_hits"], 14)
        self.assertGreater(summary["reverse"]["joint"]["candidate_refs"], 14)
        self.assertEqual(summary["reverse"]["cwd"]["confirmed_refs"], 36)
        self.assertIsNone(summary["cases"]["loose"]["argv"]["repo"]["rates"]["coverage"])
        self.assertEqual(summary["cost"]["baseline"]["count"], 8)
        self.assertGreater(summary["cost"]["joint"]["child"]["elapsed_ms"]["median"], 0)
        self.assertNotIn(self.read("truth.json")[0]["id"].encode(), proc.stdout)
        self.assertNotIn(b":\\\\", proc.stdout)
        repeated = subprocess.run([*command, self.root], capture_output=True)
        self.assertNotEqual(repeated.returncode, 0)

    def test_later_invalid_output_preserves_earlier_safe_raw_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "later_bad.py"
            bad.write_text(
                "import json, sys\n"
                "export = dict(mode=sys.argv[1], rows=[], reverse=[])\n"
                "if sys.argv[1] == 'joint': export['secret'] = 'blocked-content'\n"
                "print(json.dumps(export))\n", encoding="utf-8")
            run = self.drive("--candidate", bad, code=1)
        self.assertEqual(run["error"], "unsafe candidate export")
        self.assertEqual(len(run["queries"]), 2)
        ok, unsafe = run["queries"]
        self.assertEqual(self.read(ok["raw"]), {"mode": "cwd", "rows": [], "reverse": []})
        self.assertFalse((self.root / unsafe["raw"]).exists())
        self.assertFalse((self.root / "audit.json").exists())

    def test_unknown_git_and_project_answers_explain_the_missing_evidence(self):
        self.drive()
        truth = self.read("truth.json")
        rows = self.read("joint.json")["rows"]
        reasons = {"loose": "no_git_marker", "broken_gitfile": "unresolved",
                   "submodule": "unresolved", "locked_head": "head_unreadable"}
        for target in truth:
            row, = [r for r in rows if (r["pid"], r["created_ft"]) ==
                    (target["pid"], target["created_ft"])]
            for context in row["contexts"].values():
                self.assertEqual(context["manifest"],
                                 "package.json" if target["runtime"] == "node" else "pyproject.toml")
            if target["case"] in reasons:
                self.assertEqual(row["fields"]["branch"]["reason"], reasons[target["case"]])
            if target["case"] == "deny_relative":
                for field in ("project", "repo", "worktree", "branch"):
                    self.assertEqual(row["fields"][field]["reason"], "cwd_unavailable")

if __name__ == "__main__":
    unittest.main()
