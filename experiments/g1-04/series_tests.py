"""Run and independently reopen one sequence through the public CLI."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROUNDS = 4


class Series(unittest.TestCase):
    def test_balanced_fresh_runs_and_redacted_matrix_reproduce_after_cleanup(self):
        def invoke(*args):
            proc = subprocess.run([sys.executable, "-EBS", HERE / "series.py", *args],
                                  cwd=HERE, capture_output=True)
            print(proc.stdout.decode().strip(), flush=True)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout[-400:])
            return json.loads(proc.stdout.splitlines()[-1])

        trial = invoke("--rounds", str(ROUNDS))
        self.assertTrue(trial["verified"])
        self.assertEqual(trial["instances"], 48 * ROUNDS)
        self.assertEqual(trial, invoke("--verify", trial["series"]))
        root = HERE / "evidence" / trial["series"]
        index = json.loads((root / "index.json").read_bytes())
        self.assertEqual(len(set(index["runs"])), ROUNDS)
        summary = json.loads((root / "summary.json").read_bytes())
        self.assertEqual(len(summary["orders"]), 4)
        self.assertEqual(set(summary["orders"].values()), {2 * ROUNDS})
        self.assertEqual(summary["all"]["joint"]["worktree"]["wrong"], 0)
        self.assertEqual(summary["cases"]["retarget"]["argv"]["entry"]["wrong"], 2 * ROUNDS)
        text = (root / "METRICS.md").read_text(encoding="utf-8")
        self.assertIn(summary["candidate_sha256"], text)
        self.assertIn("错误关联率", text)
        self.assertIn("P95", text)
        self.assertNotIn(str(HERE), text)
        self.assertNotIn("fixture-secret-", text)
        self.assertTrue(all(run not in text for run in index["runs"]))
        self.assertTrue((root / "source/g1-04/candidate.py").is_file())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].isdecimal():
        ROUNDS = int(sys.argv.pop(1))
    unittest.main()
