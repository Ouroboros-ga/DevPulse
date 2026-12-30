"""Only process handles and public JSON, never candidate internals."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fixtures import Layout, HERE, Case, ENV
from experiment import launch, probe


class Paths(unittest.TestCase):
    def setUp(self):
        self.log = dict(environment={}, git=[], trees=[], launches=[], checks=[], exits=[])
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=HERE / ".local")))
        self.layout = Layout(self.root, self.log)
        self.empty = self.root / "empty"
        self.empty.mkdir()

    def observe(self, mode, app, runtime="node", case=None, change=None):
        with launch(self.log, runtime, app, self.layout.tag, case) as instance:
            probe(instance, "before", self.log)
            p, action = instance
            if change:
                change()
            result = subprocess.run([sys.executable, "-IBS", HERE / "enhanced.py", mode,
                                     f"{p.pid}@{action['created_ft']}"], cwd=self.empty,
                                    env=ENV, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            probe(instance, "after", self.log)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["mode"], mode)
            row, = data["rows"]
            self.assertEqual((row["pid"], row["created_ft"]), (p.pid, action["created_ft"]))
            return row

    def test_direct_entry_does_not_erase_the_conflicting_claim(self):
        a, b = [self.layout.app(self.root / name) for name in ("alpha", "beta")]
        case = Case("cross", b, None, a, None)
        strict = self.observe("strict", b, case=case)
        self.assertEqual(strict["fields"]["project"]["status"], "candidate")
        row = self.observe("links", b, case=case)
        self.assertEqual(row["fields"]["project"]["status"], "confirmed")
        self.assertEqual(row["fields"]["project"]["values"], [str(b)])
        self.assertEqual(row["association"]["project"], strict["fields"]["project"])
        self.assertEqual(row["contexts"]["cwd"]["projects"], [str(a)])
        inner = self.layout.app(b / "inner")
        row = self.observe("links", inner, "python", Case("nested", inner, None, a, None))
        self.assertEqual(row["fields"]["project"]["status"], "candidate")

    def test_junction_replaced_by_preexisting_real_folder(self):
        import _winapi
        original = self.layout.app(self.root / "original")
        decoy = self.layout.app(self.root / "decoy")
        via = self.root / "current"
        _winapi.CreateJunction(str(original), str(via))

        def change():
            self.assertTrue(via.is_junction() and via.resolve() == original)
            via.rmdir()
            decoy.rename(via)

        case = Case("swap", original, None, original, None, via=via)
        row = self.observe("links", original, "python", case, change)
        for field in ("project", "entry"):
            self.assertEqual(row["fields"][field]["status"], "candidate", field)

    def test_submodule_must_point_back(self):
        groups = self.layout.groups()
        for group in groups:
            if group[-1].name == "submodule":
                break
        child = group[-1]
        for mode in ("strict", "links"):
            fields = self.observe(mode, child.project)["fields"]
            for key in ("worktree", "repo", "branch"):
                self.assertEqual(fields[key]["values"], [child.tree[key]])
                self.assertEqual(fields[key]["status"], "confirmed")
        fake = self.layout.app(self.root / "fake")
        (fake / ".git").write_text("gitdir: " + child.tree["private"], encoding="utf-8")
        self.assertEqual(self.observe("strict", fake)["fields"]["repo"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
