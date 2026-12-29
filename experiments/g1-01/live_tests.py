"""Windows-only acceptance journeys. Runs real, short-lived loopback services."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Live(unittest.TestCase):
    def drive(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-EBS", HERE / "run.py", *args],
                                cwd=HERE, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
        print(result.stdout.decode().strip())
        self.run_dir = HERE / "evidence" / json.loads(result.stdout)["run"]
        return self.read("run.json")

    def read(self, name):
        return json.loads((self.run_dir / name).read_bytes())

    def verify_controls(self, truth, rows):
        # Derive separate negative samples *after* teardown. Never overwrite the raw capture.
        a, b = rows
        cases = {
            "wrong": (truth, [dict(a, worktree=b["worktree"]), b], "wrong"),
            "missing": (truth, [b], "missing"),
            "duplicate": (truth, [a, b, a], "duplicate"),
            "reused": (truth, [a, dict(a, port=b["port"])], "wrong"),
            "empty": ([], rows, "no_truth"),
        }
        for name, (targets, observations, expected) in cases.items():
            with self.subTest(control=name):
                folder = self.run_dir / "controls" / name
                folder.mkdir(parents=True)
                (folder / "truth.json").write_text(json.dumps(targets), encoding="utf-8")
                (folder / "candidate.json").write_text(json.dumps(observations), encoding="utf-8")
                p = subprocess.run([sys.executable, "-I", "-B", "-S", HERE / "score.py",
                                    "truth.json", "candidate.json"], cwd=folder, capture_output=True)
                (folder / "score.json").write_bytes(p.stdout)
                self.assertEqual(p.returncode, 1, p.stderr)
                report = json.loads(p.stdout)
                self.assertFalse(report["passed"])
                self.assertEqual(report["counts"][expected], 2 if name == "empty" else 1)
                if name == "reused":
                    self.assertEqual(len(report["repeated_instances"]), 1)
        self.assertEqual(rows, self.read("candidate.json"))
        self.assertEqual(truth, self.read("truth.json"))

    def check_release(self, run):
        self.assertTrue(run["clean"])
        self.assertFalse(Path(run["scratch"]).exists())
        self.assertFalse(Path(run["witness_dir"]).exists())
        self.assertEqual(run["listeners_after"], [])
        self.assertEqual(len(run["exits"]), 3)
        self.assertEqual({(a["pid"], a["created_ft"]) for a in run["launches"]},
                         {(e["pid"], e["created_ft"]) for e in run["exits"]})
        for exit_event in run["exits"]:
            self.assertEqual(exit_event["code"], 0)
            self.assertGreater(exit_event["exited_ft"], exit_event["created_ft"])
        before, after = [a for a in run["requests"] if a["phase"].startswith("witness-")]
        self.assertEqual(before["body"]["id"], after["body"]["id"])
        self.assertNotEqual(before["challenge"], after["challenge"])
        self.assertEqual((before["pid"], before["created_ft"]), (after["pid"], after["created_ft"]))
        self.assertTrue(before["verified"] and after["verified"])

    def test_out_of_contract_output_is_rejected_before_persistence(self):
        # This intentionally bad adapter is a privacy control, never a positive result.
        marker = "synthetic-private-do-not-store"
        with tempfile.TemporaryDirectory(dir=HERE / ".local") as tmp:
            bad = Path(tmp) / "invalid.py"
            bad.write_text(
                "import json, os, sys\n"
                "assert len(sys.argv)==3 and all(p.isdecimal() for p in sys.argv[1:])\n"
                "assert not os.listdir('.') and not sys.stdin.read()\n"
                f"print(json.dumps([dict(port=int(sys.argv[1]), verdict='unknown', password='{marker}')]))\n"
                f"print('{marker}', file=sys.stderr)\n", encoding="utf-8")
            run = self.drive("--candidate", str(bad), expected=1)
        self.check_release(run)
        self.assertEqual(run["query"]["exit"], 0)
        self.assertEqual(run["error"], "unsafe candidate export")
        self.assertFalse((self.run_dir / "candidate.json").exists())
        self.assertFalse(any(marker.encode() in f.read_bytes() for f in self.run_dir.iterdir() if f.is_file()))

    def test_doctor_can_verify_fresh_services_without_starting_or_scoring_a_candidate(self):
        run = self.drive("--doctor-only")
        self.check_release(run)
        self.assertTrue(run["ready"])
        self.assertIsNone(run["passed"])
        self.assertNotIn("query", run)
        self.assertEqual(len(self.read("truth.json")), 2)
        self.assertEqual(len([r for r in run["requests"] if r["phase"] == "doctor" and r["verified"]]), 2)
        self.assertFalse((self.run_dir / "score.json").exists())

    def test_reverse_pair_still_measures_the_same_two_endpoints(self):
        run = self.drive("--candidate-first")
        self.check_release(run)
        self.assertEqual(list(run["cost"]), ["enabled", "baseline"])
        self.assertEqual(run["query"]["exit"], 0)
        self.assertEqual(run["query"]["stdout_bytes"], (self.run_dir / "candidate.json").stat().st_size)
        self.assertIsNone(run["cost"]["baseline"]["candidate"])
        cli = run["cost"]["enabled"]["candidate"]
        self.assertGreaterEqual(cli["peak_bytes"], max(cli["samples"]))
        self.assertGreaterEqual(run["query"]["exited_ft"], run["query"]["created_ft"])
        self.assertTrue(all(r["verified"] for r in run["requests"]))

    def test_port_only_cli_finds_both_real_worktrees_and_can_be_rescored_after_cleanup(self):
        run = self.drive()
        self.assertTrue(run["passed"])
        self.check_release(run)
        truth = self.read("truth.json")
        rows = self.read("candidate.json")
        self.assertEqual(len(truth), 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["worktree"] for r in rows}, {t["root"] for t in run["worktrees"]})
        self.assertEqual({r["pid"] for r in rows}, {a["pid"] for a in run["launches"][1:]})
        self.assertEqual(sorted(run["query"]["ports"]), sorted(t["port"] for t in truth))
        self.assertEqual(len({t["service_id"] for t in truth}), 2)
        for t in truth:
            self.assertEqual(t["service_id"], t["received_id"])
            self.assertGreater(t["exited_ft"], t["created_ft"])
        replay = subprocess.run([sys.executable, "-I", "-B", "-S", HERE / "score.py",
                                 "truth.json", "candidate.json"],
                                cwd=self.run_dir, capture_output=True)
        self.assertEqual(replay.returncode, 0, replay.stdout)
        self.assertEqual(json.loads(replay.stdout), self.read("score.json"))
        self.assertEqual(self.read("score.json")["counts"]["correct"], 2)
        self.verify_controls(truth, rows)
        self.assertFalse(run["environment"]["elevated"])
        self.assertIn("python", run["environment"])
        self.assertIn("windows", run["environment"])
        self.assertEqual(len(run["query"]["sha256"]), 64)
        self.assertEqual(set(run["source_sha256"]),
                         {"run.py", "service.py", "win.py", "score.py", "requirements.txt"})
        self.assertEqual(run["environment"]["packages"], ["psutil-7.2.2"])
        self.assertTrue(run["query"]["pid"] > 0)
        self.assertFalse(Path(run["query_dir"]).exists())
        for phase in ("baseline", "enabled"):
            actions = [a for a in run["requests"] if a["phase"] == phase]
            self.assertEqual({a["port"] for a in actions if a["verified"]},
                             {t["port"] for t in truth})
            cost = run["cost"][phase]
            self.assertGreater(cost["elapsed_ms"], 0)
            self.assertGreater(cost["rss_bytes"], 0)
            self.assertGreaterEqual(cost["sample_peak_bytes"], cost["rss_bytes"])
            self.assertGreaterEqual(cost["cpu_ms"], 0)
            self.assertGreaterEqual(cost["write_bytes"], 0)
        self.assertIsNone(run["cost"]["baseline"]["candidate"])
        cli = run["cost"]["enabled"]["candidate"]
        self.assertGreater(cli["elapsed_ms"], 0)
        self.assertGreater(cli["rss_bytes"], 0)
        self.assertGreaterEqual(cli["peak_bytes"], cli["rss_bytes"])
        self.assertGreaterEqual(cli["write_bytes"], (self.run_dir / "candidate.json").stat().st_size)

    def test_doctor_rejects_wrong_live_identity_and_still_releases_only_its_instances(self):
        run = self.drive("--wrong-id", expected=1)
        self.assertEqual(run["error"], "doctor: service identity mismatch")
        self.assertFalse(run["passed"])
        self.assertFalse((self.run_dir / "candidate.json").exists())
        doctor = next(a for a in run["requests"] if a["phase"] == "doctor")
        self.assertEqual(doctor["status"], 200)
        self.assertNotEqual(doctor["expected_id"], doctor["body"]["id"])
        self.assertFalse(doctor["verified"])
        self.check_release(run)
        self.assertEqual(len(run["worktrees"]), 2)
        one, two = run["worktrees"]
        self.assertEqual(one["common"], two["common"])
        self.assertNotEqual(one["branch"], two["branch"])
        self.assertNotEqual(one["git_dir"], two["git_dir"])
        self.assertEqual({one["root"], two["root"]},
                         {str(Path(a["ready"]["cwd"]).parent) for a in run["launches"][1:]})


if __name__ == "__main__":
    unittest.main()
