"""Negative controls. Synthetic races do not enter live metrics."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import endpoints
from lab import score

KEY = ("tcp4", "127.0.0.1", 8106)
EXPECT = dict(kind=KEY[0], address=KEY[1], port=KEY[2], ref="31@700")


def pair(first, last):
    with patch.object(endpoints, "read", side_effect=[({KEY: set(v)}, []) for v in (first, last)]), \
         patch.object(endpoints, "identity", side_effect=lambda n, _: (n, 700)), \
         patch.object(endpoints, "live", return_value=True):
        return endpoints.snapshot()


class Controls(unittest.TestCase):
    def test_scorer(self):
        clean = pair([31], [31])
        self.assertTrue(score([EXPECT], clean)["passed"])
        self.assertFalse(score([], clean)["passed"])
        for status in ("wrong", "unknown", "duplicate", "missing"):
            data = copy.deepcopy(clean)
            if status == "wrong":
                data["instances"]["31@700"]["created_ft"] += 1
            if status == "unknown":
                data["rows"][0]["status"] = "unknown"
            if status == "duplicate":
                data["rows"] *= 2
            if status == "missing":
                data["rows"].clear()
            result = score([EXPECT], data)
            self.assertEqual(result["statuses"], [status])
            self.assertFalse(result["passed"])

    def test_changes(self):
        for old, new in [([31], [42]), ([31], []), ([], [42])]:
            data = pair(old, new)
            self.assertEqual(data["rows"][0]["status"], "changed")
            self.assertFalse(data["instances"])

    def test_multiple(self):
        data = pair([31, 42], [31, 42])
        self.assertEqual(data["rows"][0]["status"], "ambiguous")
        self.assertEqual(data["instance_count"], 2)

    def test_blind(self):
        gap = dict(end_ns=4, rows=[], unavailable=["tcp4"])
        rows = list(endpoints.history([pair([31], [31]), gap, pair([42], [42])], *KEY))
        self.assertEqual([r["refs"] for r in rows], [["31@700"], [], ["42@700"]])
        self.assertEqual(rows[1]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
