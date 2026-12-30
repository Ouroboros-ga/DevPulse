"""Literal, black-box scoring cases. Launch the CLI exactly as a client would."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Scoring(unittest.TestCase):
    def setUp(self):
        self.truth = [
            dict(pid=41, created_ft=101, case="normal", runtime="node", verified=True,
                 expected=dict(cwd="A/app", entry="A/app/server.js", project="A/app",
                               repo="A/.git", worktree="A", branch="main", loaded="old")),
            dict(pid=42, created_ft=102, case="normal", runtime="python", verified=True,
                 expected=dict(cwd="B/app", entry="B/app/server.py", project="B/app",
                               repo="A/.git", worktree="B", branch="next", loaded="old")),
        ]
        self.first = dict(pid=41, created_ft=101)
        self.second = dict(pid=42, created_ft=102)

        def claim(value):
            return dict(status="confirmed", values=[value], reason="observed")

        self.data = dict(mode="joint", rows=[
            dict(**self.second, observed_ns=10,
                 fields=dict(cwd=claim("B/app"), entry=claim("B/app/server.py"),
                             project=claim("B/app"), repo=claim("A/.git"), worktree=claim("B"),
                             branch=claim("next"), loaded=claim("old"))),
            dict(**self.first, observed_ns=11,
                 fields=dict(cwd=claim("A/app"), entry=claim("A/app/server.js"),
                             project=claim("A/app"), repo=claim("A/.git"), worktree=claim("A"),
                             branch=claim("main"), loaded=claim("old"))),
        ], reverse=[dict(worktree="A", **self.first, status="confirmed"),
                    dict(worktree="B", **self.second, status="confirmed")])

    def compare(self, code=1):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in (("truth", self.truth), ("export", self.data)):
                (Path(tmp) / name).write_text(json.dumps(data), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-IBS", HERE / "score.py", "truth", "export"],
                                  cwd=tmp, capture_output=True)
        self.assertEqual(proc.returncode, code, (proc.stderr or proc.stdout)[:250])
        result = json.loads(proc.stdout)
        self.assertIs(result["passed"], code == 0)
        return result

    def test_same_repository_does_not_excuse_a_wrong_tree_or_project(self):
        fields = self.data["rows"][0]["fields"]
        fields["worktree"]["values"] = ["A"]
        fields["project"]["values"] = ["A/app"]
        result = self.compare()
        metrics = result["metrics"]
        self.assertEqual(metrics["repo"]["correct"], 2)
        for name in ("project", "worktree"):
            self.assertEqual(metrics[name]["rates"], {"accuracy": .5, "coverage": 1, "wrong_link": .5})
        self.assertEqual(result["details"][1]["fields"]["worktree"]["expected"], "B")
        self.assertEqual(result["details"][1]["fields"]["worktree"]["values"], ["A"])


    def test_abstentions_are_neither_confirmations_nor_incorrect_links(self):
        first, second = self.data["rows"]
        first["fields"]["project"] = dict(status="unknown", values=[], reason="unavailable")
        second["fields"]["project"] = dict(status="candidate", values=["B/app", "A/app"],
                                             reason="conflict")
        first["fields"]["cwd"] = dict(status="not_applicable", values=[], reason="absent")
        m = self.compare()["metrics"]
        self.assertEqual(m["project"]["rates"], {"accuracy": None, "coverage": 0, "wrong_link": 0})
        self.assertEqual(m["project"]["undefined"]["accuracy"], "no confirmations")
        self.assertEqual(m["project"]["unknown"], 1)
        self.assertEqual(m["project"]["candidate"], 1)
        self.assertEqual(m["project"]["candidate_hits"], 1)
        self.assertEqual(m["cwd"]["not_applicable"], 1)
        self.assertEqual(m["cwd"]["rates"]["coverage"], .5)

    def test_empty_or_corrupt_truth_cannot_pass_or_make_a_denominator(self):
        for bad in ("unverified", "reused", "empty"):
            with self.subTest(control=bad):
                before = deepcopy(self.truth)
                if bad == "empty":
                    self.truth = []
                elif bad == "reused":
                    self.truth[1].update(self.first)
                else:
                    for row in self.truth:
                        row["verified"] = False
                m = self.compare()["metrics"]["repo"]
                self.assertEqual(m["no_truth"], 2)
                self.assertEqual(m["valid"], 0)
                self.assertEqual(m["rates"], dict(accuracy=None, coverage=None, wrong_link=None))
                self.assertEqual(m["undefined"]["coverage"], "no valid truth")
                self.truth = before

    def test_unmatched_creation_time_and_duplicates_do_not_count(self):
        self.data["rows"][0]["created_ft"] = 103
        self.data["rows"].append(deepcopy(self.data["rows"][1]))
        result = self.compare()
        self.assertEqual(result["unexpected"], [[42, 103]])
        m = result["metrics"]["worktree"]
        self.assertEqual((m["duplicate"], m["missing"], m["valid"]), (1, 1, 2))
        self.assertEqual(m["rates"], dict(accuracy=None, coverage=0, wrong_link=0))

    def test_non_git_targets_are_excluded_but_false_links_are_exposed(self):
        self.truth[0]["expected"].update(repo=None, worktree=None, branch=None)
        self.data["rows"][1]["fields"]["repo"] = dict(status="unknown", values=[], reason="absent")
        m = self.compare()["metrics"]
        self.assertEqual(m["repo"]["inapplicable_truth"], 1)
        self.assertEqual(m["repo"]["false_positive"], 0)
        self.assertEqual(m["worktree"]["false_positive"], 1)
        self.assertEqual(m["worktree"]["valid"], 1)
        self.assertEqual(m["worktree"]["correct"], 1)

    def test_backward_references_must_match_each_forward_claim_once(self):
        complete = self.compare(0)
        self.assertEqual(complete["reverse"]["confirmed_hits"], 2)
        self.data["reverse"].pop()
        self.data["reverse"].append(dict(worktree="A", **self.second, status="candidate"))
        self.data["reverse"].append(dict(worktree="A", **self.first, status="confirmed"))
        result = self.compare()
        self.assertEqual(result["reverse"]["confirmed_hits"], 1)
        self.assertEqual(len(result["reverse"]["missing"]), 1)
        self.assertEqual(len(result["reverse"]["extra"]), 2)

    def test_impossible_verdict_and_single_unknown_cannot_inflate_success(self):
        self.data["rows"][0]["fields"]["cwd"] = dict(status="correct", values=["B/app"])
        self.compare(2)
        self.data["rows"][0]["fields"]["cwd"] = dict(status="unknown", values=["B/app"])
        self.compare(2)

    def test_same_pid_at_distinct_times_is_not_duplicated_truth(self):
        self.truth[1]["pid"] = self.data["rows"][0]["pid"] = self.data["reverse"][1]["pid"] = 41
        self.assertEqual(self.compare(0)["metrics"]["project"]["valid"], 2)

    def test_branch_and_its_tree_cannot_be_split_to_credit_a_wrong_checkout(self):
        self.data["rows"][1]["fields"]["worktree"]["values"] = ["B"]
        result = self.compare()
        self.assertEqual(result["metrics"]["branch"]["wrong"], 1)
        self.assertEqual(result["details"][0]["fields"]["branch"]["reason"], "tree not confirmed correctly")

    def test_only_missing_ground_truth_fields_are_excluded(self):
        del self.truth[0]["expected"]["worktree"]
        self.truth[1]["expected"]["repo"] = ""
        m = self.compare()["metrics"]
        self.assertEqual(m["worktree"]["no_truth"], 1)
        self.assertEqual(m["repo"]["no_truth"], 1)
        self.assertEqual(m["project"]["correct"], 2)

    def test_reverse_search_counts_extra_candidate_references_separately(self):
        self.data["rows"][0]["fields"]["worktree"] = dict(
            status="candidate", reason="conflict", values=["B", "A"])
        self.data["rows"][0]["fields"]["branch"] = dict(
            status="candidate", reason="conflict", values=["main", "next"])
        self.data["reverse"][1]["status"] = "candidate"
        self.data["reverse"].append(dict(worktree="A", **self.second, status="candidate"))
        rev = self.compare()["reverse"]
        self.assertEqual((rev["confirmed_hits"], rev["confirmed_refs"]), (1, 1))
        self.assertEqual((rev["candidate_hits"], rev["candidate_refs"]), (1, 2))
        self.assertEqual((rev["missing"], rev["extra"]), ([], []))

    def test_non_git_false_positive_and_missing_report_are_different(self):
        self.truth[0]["expected"].update(repo=None, worktree=None, branch=None)
        del self.data["rows"][1]["fields"]["repo"]
        result = self.compare()["metrics"]["repo"]
        self.assertEqual(result["inapplicable_truth"], 1)
        self.assertEqual(result["negative_missing"], 1)
        self.assertEqual(result["missing"], 0)
        self.assertEqual(result["false_positive"], 0)

if __name__ == "__main__":
    unittest.main()
