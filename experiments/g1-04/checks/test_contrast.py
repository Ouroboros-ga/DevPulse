"""Fresh, independent recomputation on a completed series."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
SERIES = sys.argv.pop(1)


class Contrast(unittest.TestCase):
    def test_recompute_and_ablate(self):
        run = subprocess.run([sys.executable, "-IBS", HERE / "contrast.py", SERIES],
                             capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        n = result["rounds"] * 2
        self.assertEqual(result["original"]["single"]["project"]["wrong"], n)
        self.assertEqual(result["challenge"]["unguarded"]["project"]["wrong"], n)
        self.assertEqual(result["challenge"]["links"]["project"]["wrong"], 0)
        self.assertEqual(result["original"]["links"]["project"]["added_correct"], n * 6)
        self.assertEqual(result["original"]["strict"]["worktree"]["added_correct"], n)
        self.assertEqual(result["original"]["links"]["worktree"]["added_correct"], n * 5)


if __name__ == "__main__":
    unittest.main()
