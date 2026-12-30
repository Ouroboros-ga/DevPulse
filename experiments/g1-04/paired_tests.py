"""Fresh paired acceptance, including the adverse batch, via public commands."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent


class Paired(unittest.TestCase):
    def test_series(self):
        def run(*args):
            p = subprocess.run([sys.executable, "-EBS", "series.py", *args],
                               cwd=HERE, capture_output=True)
            print(p.stdout.decode(), flush=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout.splitlines()[-1])

        result = run("--follow", "--rounds", str(ROUNDS))
        self.assertEqual(result["instances"], ROUNDS * 54)
        self.assertEqual(result, run("--verify", result["series"]))
        root = HERE / "evidence" / result["series"]
        summary = json.loads((root / "summary.json").read_bytes())
        self.assertEqual(summary["original"]["joint"]["project"]["valid"], ROUNDS * 48)
        self.assertEqual(summary["original"]["links"]["project"]["correct"], ROUNDS * 34)
        self.assertEqual(summary["original"]["strict"]["worktree"]["correct"], ROUNDS * 22)
        self.assertEqual(summary["original"]["links"]["worktree"]["correct"], ROUNDS * 30)
        self.assertEqual(summary["challenge"]["joint"]["entry"]["wrong"], ROUNDS * 2)
        for mode in ("strict", "links"):
            self.assertTrue(all(not metric["wrong"] and not metric["false_positive"]
                                for metric in summary["all"][mode].values()))
        public = (root / "METRICS.md").read_text(encoding="utf-8")
        self.assertIn("原场景", public)
        self.assertNotIn(str(HERE), public)
        self.assertNotIn("fixture-secret-", public)

    def test_live(self):
        proc = subprocess.run([sys.executable, "-EBS", HERE / "experiment.py", "--follow"],
                              cwd=HERE, capture_output=True)
        print(proc.stdout.decode(), flush=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        status = json.loads(proc.stdout)
        self.assertTrue(status["accepted"] and status["clean"])
        root = HERE / "evidence" / status["run"]

        def read(name):
            return json.loads((root / (name + ".json")).read_bytes())

        self.assertEqual(len(read("truth")), 54)
        for mode in ("joint", "strict", "links"):
            result = read(mode + "-score")
            if mode == "joint":
                self.assertEqual(result["metrics"]["entry"]["wrong"], 2)
                continue
            for field in result["metrics"].values():
                self.assertFalse(field["wrong"] or field["false_positive"])
            self.assertGreater(result["metrics"]["worktree"]["correct"],
                               read("joint-score")["metrics"]["worktree"]["correct"])
        self.assertGreater(read("links-score")["metrics"]["project"]["correct"],
                           read("joint-score")["metrics"]["project"]["correct"])
        for row in read("links-score")["details"]:
            if row["case"] in ("relative", "moved_relative", "nested", "retarget",
                               "module_eval", "nested_cross", "plain_swap"):
                self.assertNotEqual(row["fields"]["project"]["status"], "correct")


if __name__ == "__main__":
    ROUNDS = int(sys.argv.pop(1)) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 4
    unittest.main()
