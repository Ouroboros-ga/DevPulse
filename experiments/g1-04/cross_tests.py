"""Directory-only G1-04 black box. Git is the oracle, never an input to the probe."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from access import token_facts
from fixtures import ENV, HERE

LOCAL = HERE / ".local"
EVIDENCE = HERE / "evidence"
PROBE = HERE / "directories.py"


@contextmanager
def private_root(parent):
    tmp = tempfile.TemporaryDirectory(dir=parent, prefix="g104-", delete=False)
    path = Path(tmp.name)
    original = path.stat()
    if path.parent != parent or path.resolve() != path:
        raise ValueError("unexpected fixture root")
    try:
        yield path
    finally:
        if path.resolve() != path or not os.path.samestat(path.stat(), original):
            raise ValueError("fixture root changed")
        tmp.cleanup()


class Volumes(unittest.TestCase):
    def setUp(self):
        token = token_facts()
        self.assertFalse(token["token_elevated"])
        self.assertLess(token["integrity_rid"], 12288)
        for folder in (LOCAL, EVIDENCE):
            folder.mkdir(exist_ok=True)
            self.assertEqual(folder.resolve(), folder)
        self.out = EVIDENCE / ("volumes-" + time.strftime("%Y%m%d-%H%M%S-", time.gmtime())
                               + secrets.token_hex(4))
        self.out.mkdir()
        self.log = dict(token=token, windows=list(sys.getwindowsversion()[:3]), git=[], calls=[],
                        python=sys.version, test=self._testMethodName, accepted=False)
        self.addCleanup(self.save)
        self.d = self.enterContext(private_root(LOCAL))
        temp = Path(tempfile.gettempdir()).resolve()
        if temp.drive.upper() != "C:":
            # The host's Temp itself can be a junction onto a third volume.
            temp = Path(os.environ["LOCALAPPDATA"]).resolve(strict=True)
        self.assertEqual(temp.drive.upper(), "C:")
        self.c = self.enterContext(private_root(temp))
        self.assertEqual((self.c.drive.upper(), self.d.drive.upper()), ("C:", "D:"))
        self.allowed = self.d / "scope"
        self.allowed.mkdir()
        self.main = self.allowed / "主 仓库"
        self.main.mkdir()
        self.git_exe = shutil.which("git")
        self.log["version"] = self.git(self.main, "version")
        self.git(self.main, "init", "--template=", "-q", "-b", "main")
        for name in ("frontend", "backend"):
            directory = self.main / name
            directory.mkdir()
            (directory / "fixture").write_text("isolated", encoding="ascii")
        self.git(self.main, "add", "--", "frontend", "backend")
        self.git(self.main, "-c", "user.name=Fixture", "-c", "user.email=g1@example.invalid",
                 "commit", "-qm", "temporary fixture")

    def save(self):
        clean = all(not getattr(self, key).exists() for key in ("c", "d") if hasattr(self, key))
        self.log["clean"] = clean
        self.log["accepted"] &= clean
        for source in (Path(__file__), PROBE, HERE / "candidate.py", HERE / "access.py", HERE / "fixtures.py"):
            if source.is_file():
                shutil.copyfile(source, self.out / source.name)
        (self.out / "run.json").write_text(json.dumps(self.log, indent=2), encoding="utf-8")
        index = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.out.iterdir()}
        (self.out / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
        print(json.dumps(dict(run=self.out.name, clean=clean, accepted=self.log["accepted"],
                              counts=self.log.get("counts"))), flush=True)
        self.assertTrue(clean)

    def git(self, cwd, *args):
        self.assertTrue(any(cwd.resolve().is_relative_to(root) for root in (self.c, self.d)))
        env = dict(ENV, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", HOME=str(self.d),
                   GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        proc = subprocess.run([self.git_exe, *args], cwd=cwd, capture_output=True, env=env,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = proc.stdout.decode("utf-8").strip()
        self.log["git"].append(dict(cwd=str(cwd), args=args, stdout=data, time_ns=time.time_ns()))
        return data

    def probe(self, mode, boundary, directories, metadata=None):
        empty = boundary / ("query-" + secrets.token_hex(4))
        empty.mkdir()
        metadata = metadata or self.allowed
        cmd = [sys.executable, "-IBS", str(PROBE), mode, str(metadata), *map(str, directories)]
        proc = subprocess.run(cmd, env=ENV, cwd=empty, capture_output=True,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        name = f"query-{len(self.log['calls'])}.json"
        (self.out / name).write_bytes(proc.stdout)
        self.log["calls"].append(dict(mode=mode, root=str(boundary), metadata=str(metadata),
                                      directories=list(map(str, directories)),
                                      raw=name, exit=proc.returncode))
        rows = json.loads(proc.stdout)
        self.assertEqual(len(rows), len(directories))
        return rows

    def test_reject_untrusted_links_and_broad_scope(self):
        valid, outside = self.c / "valid", self.c / "outside"
        self.git(self.main, "worktree", "add", "-q", "-b", "valid", str(valid))
        sibling = self.d / "scope-other"
        sibling.mkdir()
        self.git(sibling, "init", "--template=", "-q", "-b", "main")
        self.git(sibling, "-c", "user.name=Fixture", "-c", "user.email=g1@example.invalid",
                 "commit", "--allow-empty", "-qm", "outside fixture")
        self.git(sibling, "worktree", "add", "-q", "-b", "outside", str(outside))
        self.assertEqual(Path(self.git(outside, "rev-parse", "--show-toplevel")).resolve(), outside)
        copied = self.c / "copied"
        copied.mkdir()
        shutil.copyfile(valid / ".git", copied / ".git")
        traversal = self.c / "traversal"
        traversal.mkdir()
        (traversal / ".git").write_text("gitdir: " + str(self.allowed / ".." / sibling.name /
                                          ".git" / "worktrees" / "outside"), encoding="utf-8")
        rejected = [outside, copied, traversal, self.main / "frontend"]
        self.assertEqual(self.probe("scoped", self.c, rejected), [None] * len(rejected))
        self.assertEqual(self.probe("scoped", self.c, [valid], Path(self.d.anchor)), [None])
        private = Path(self.git(valid, "rev-parse", "--absolute-git-dir"))
        self.assertTrue(private.resolve().is_relative_to(self.main / ".git" / "worktrees"))
        (private / "commondir").write_text(str(sibling / ".git"), encoding="utf-8")
        self.assertEqual(self.probe("scoped", self.c, [valid]), [None])
        self.log.update(accepted=True, counts=dict(rejected=6))

    def test_junction_cannot_extend_scope(self):
        import _winapi
        target = self.c / "linked"
        self.git(self.main, "worktree", "add", "-q", "-b", "linked", str(target))
        pointer = target / ".git"
        before = pointer.read_text(encoding="utf-8")
        private = Path(self.git(target, "rev-parse", "--absolute-git-dir"))
        self.assertEqual(self.probe("scoped", self.c, [target])[0]["private"], str(private))
        alias = self.allowed / "alias"
        _winapi.CreateJunction(str(self.main), str(alias))
        try:
            self.assertTrue(alias.is_junction() and alias.resolve() == self.main)
            redirected = alias / private.relative_to(self.main)
            # Git for Windows may mark the gitfile hidden. Open the existing
            # fixture without CREATE_ALWAYS, preserving its attributes.
            with pointer.open("r+b") as stream:
                stream.write(("gitdir: " + str(redirected)).encode("utf-8"))
                stream.truncate()
            self.log["redirect"] = dict(original=before, via=str(redirected),
                                        resolved=str(redirected.resolve()))
            self.assertEqual(redirected.resolve(), private)
            self.assertEqual(self.probe("scoped", self.c, [target]), [None])
        finally:
            self.assertTrue(alias.is_junction() and alias.resolve() == self.main)
            alias.rmdir()
        self.log.update(accepted=True, counts=dict(rejected=1))

    def test_registered_directories(self):
        trees = [self.main]
        for i in range(1, 18):
            root = self.allowed if i < 11 else self.c
            tree = root / f"开发 {i}"
            self.git(self.main, "worktree", "add", "-q", "-b", f"topic/{i}", str(tree))
            trees.append(tree)
        listing = self.git(self.main, "worktree", "list", "--porcelain", "-z")
        self.assertEqual({Path(v[9:]).resolve() for v in listing.split("\0")
                          if v.startswith("worktree ")}, set(trees))
        counts = self.log["counts"] = {}
        truth = self.log["truth"] = {}
        for root, group in ((self.allowed, trees[:11]), (self.c, trees[11:])):
            paths = [tree / name for tree in group for name in ("frontend", "backend")]
            for path in paths:
                top, common, private, branch = self.git(path, "rev-parse", "--path-format=absolute",
                        "--show-toplevel", "--git-common-dir", "--git-dir", "--abbrev-ref", "HEAD").splitlines()
                self.assertEqual(Path(top).resolve(), path.parent)
                self.assertEqual(Path(common).resolve(), self.main / ".git")
                truth[str(path)] = dict(worktree=str(Path(top).resolve()), repo=str(Path(common).resolve()),
                                        private=str(Path(private).resolve()), branch=branch)
            for mode in ("legacy", "scoped"):
                rows = self.probe(mode, root, paths)
                expected = [truth[str(p)] for p in paths]
                counts[mode + root.drive] = sum(v == t for v, t in zip(rows, expected))
                if mode == "legacy" and root == self.c:
                    self.assertEqual(rows, [None] * 14)
                else:
                    self.assertEqual(rows, expected)
        self.assertEqual(len({t["private"] for t in truth.values()}), 18)
        self.log["accepted"] = True


if __name__ == "__main__":
    unittest.main()
