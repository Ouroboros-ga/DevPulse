"""Black-box examples. No imports from the candidate, controller or scorer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Score(unittest.TestCase):
    def setUp(self):
        self.truth = [
            dict(port=31001, address="127.0.0.1", protocol="tcp4", pid=401,
                 created_ms=1800000000001, exe=r"C:\bin\python.exe",
                 cwd=r"C:\lab\one", worktree=r"C:\lab\one",
                 service_id="red", received_id="red"),
            dict(port=31002, address="127.0.0.1", protocol="tcp4", pid=402,
                 created_ms=1800000000002, exe=r"C:\bin\python.exe",
                 cwd=r"C:\lab\two", worktree=r"C:\lab\two",
                 service_id="blue", received_id="blue"),
        ]
        # Public rows are deliberately in the opposite order and carry no IDs.
        self.rows = [
            dict(port=31002, address="127.0.0.1", protocol="tcp4", pid=402,
                 created_ms=1800000000002, exe=r"C:\bin\python.exe",
                 cwd=r"C:\lab\two", worktree=r"C:\lab\two", verdict="confirmed"),
            dict(port=31001, address="127.0.0.1", protocol="tcp4", pid=401,
                 created_ms=1800000000001, exe=r"C:\bin\python.exe",
                 cwd=r"C:\lab\one", worktree=r"C:\lab\one", verdict="confirmed"),
        ]

    def score(self, expected_exit=1):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in [("truth", self.truth), ("rows", self.rows)]:
                (Path(tmp) / name).write_text(json.dumps(data), encoding="utf-8")
            p = subprocess.run([sys.executable, "-I", "-B", "-S", HERE / "score.py",
                                "truth", "rows"], cwd=tmp, capture_output=True)
        self.assertEqual(p.returncode, expected_exit, p.stderr or p.stdout)
        result = json.loads(p.stdout)
        self.assertIs(result["passed"], expected_exit == 0)
        return result

    def test_two_confirmations_match_by_endpoint_in_any_order(self):
        result = self.score(0)
        self.assertEqual(result["counts"]["valid_truth"], 2)
        self.assertEqual(result["counts"]["correct"], 2)
        self.assertEqual(result["rates"], {"accuracy": 1, "coverage": 1, "wrong_link": 0})
        self.assertEqual([d["status"] for d in result["details"]], ["correct", "correct"])

    def test_wrong_worktree_shows_both_values_and_counts_one_wrong_link(self):
        self.rows[1]["worktree"] = r"C:\lab\two"
        result = self.score()
        self.assertEqual(result["details"][0], dict(
            port=31001, status="wrong",
            diff={"worktree": {"expected": r"C:\lab\one", "actual": r"C:\lab\two"}}))
        self.assertEqual(result["counts"]["wrong"], 1)
        self.assertEqual(result["rates"], {"accuracy": .5, "coverage": 1, "wrong_link": .5})

    def test_omission_is_a_coverage_gap_not_an_incorrect_confirmation(self):
        self.rows.pop(0)
        result = self.score()
        self.assertEqual(result["details"][1]["status"], "missing")
        self.assertEqual(result["counts"]["missing"], 1)
        self.assertEqual(result["rates"], {"accuracy": 1, "coverage": .5, "wrong_link": 0})

    def test_duplicate_quarantines_the_entire_port_without_double_counting(self):
        self.rows.append(self.rows[0])
        result = self.score()
        self.assertEqual(result["details"][1]["status"], "duplicate")
        self.assertEqual(result["details"][1]["observations"], 2)
        self.assertEqual(result["counts"]["confirmed"], 1)
        self.assertEqual(result["counts"]["duplicate"], 1)
        self.assertEqual(result["rates"], {"accuracy": 1, "coverage": .5, "wrong_link": 0})

    def test_empty_truth_cannot_pass_or_produce_fictitious_rates(self):
        self.truth = []
        result = self.score()
        self.assertEqual(result["counts"]["no_truth"], 2)
        self.assertEqual(result["counts"]["valid_truth"], 0)
        self.assertEqual(result["rates"], dict(accuracy=None, coverage=None, wrong_link=None))
        self.assertIn("no valid truth", result["undefined"]["coverage"])
        self.assertIn("no confirmations", result["undefined"]["accuracy"])

    def test_unverified_or_incomplete_targets_are_excluded_even_if_rows_agree(self):
        self.truth[0]["received_id"] = "stale"
        self.truth[1]["created_ms"] = self.rows[0]["created_ms"] = None
        result = self.score()
        self.assertEqual(result["counts"]["no_truth"], 2)
        self.assertIn("service", result["details"][0]["reason"])
        self.assertIn("created_ms", result["details"][1]["reason"])
        self.assertIsNone(result["rates"]["wrong_link"])

    def test_tentative_unknown_and_not_applicable_never_count_as_confirmed(self):
        self.rows = [dict(port=31001, verdict="candidate"), dict(port=31002, verdict="unknown")]
        result = self.score()
        self.assertEqual(result["counts"]["candidate"], 1)
        self.assertEqual(result["counts"]["unknown"], 1)
        self.assertEqual(result["counts"]["missing"], 0)
        self.assertEqual(result["rates"], dict(accuracy=None, coverage=0, wrong_link=0))
        self.rows[0]["verdict"] = "not_applicable"
        result = self.score()
        self.assertEqual(result["counts"]["not_applicable"], 1)
        self.assertEqual(result["counts"]["valid_truth"], 2)

    def test_extra_port_cannot_be_silently_dropped(self):
        self.rows.append(dict(self.rows[0], port=31003))
        result = self.score()
        self.assertEqual(result["unexpected_ports"], [31003])
        self.assertEqual(result["counts"]["valid_truth"], 2)

    def test_same_instance_cannot_supply_both_truth_slots(self):
        self.truth[1] = dict(self.truth[0])
        self.rows.pop(0)
        result = self.score()
        self.assertEqual(result["counts"]["no_truth"], 2)
        self.assertIn("distinct", result["details"][0]["reason"])

    def test_missing_verdict_or_malformed_export_is_an_input_error(self):
        del self.rows[0]["verdict"]
        self.assertIn("verdict", self.score(2)["error"])
        self.rows = {"not": "an array"}
        self.assertIn("array", self.score(2)["error"])
        self.rows = [dict(port=31001.0, verdict="candidate")]
        self.assertIn("port", self.score(2)["error"])
        self.truth *= 2
        self.rows = []
        self.assertIn("two", self.score(2)["error"])

    def test_charging_one_instance_to_both_ports_identifies_which_confirmation_is_wrong(self):
        self.rows[0] = dict(self.rows[1], port=31002)
        result = self.score()
        self.assertEqual(result["repeated_instances"], [[31001, 31002]])
        self.assertEqual(result["details"][0]["status"], "correct")
        self.assertEqual(set(result["details"][1]["diff"]), {"pid", "created_ms", "cwd", "worktree"})
        self.assertEqual(result["rates"], {"accuracy": .5, "coverage": 1, "wrong_link": .5})


if __name__ == "__main__":
    unittest.main()
