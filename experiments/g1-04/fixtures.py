"""Independent Git oracle and ground truth. No imports from the candidate."""
from dataclasses import dataclass
import _winapi
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent / "g1-01"))
import win
from run import ENV, PYTHON, require

NODE = Path(shutil.which("node") or "node.exe").resolve()
BIN = {"node": NODE, "python": PYTHON}
SCRIPT = {"node": "server.js", "python": "server.py"}


@dataclass(frozen=True)
class Case:
    name: str
    project: Path
    tree: dict | None
    start: Path
    cwd_tree: dict | None
    relative: bool = False
    move: Path | None = None
    deny: int = 0
    decoy: Path | None = None
    via: Path | None = None


class Layout:
    def __init__(self, root, log):
        self.root = root
        self.log = log
        self.git_exe = shutil.which("git")
        require(self.git_exe and NODE.is_file(), "Git and Node are required")
        self.env = dict(ENV, HOME=str(root), TEMP=str(root), TMP=str(root),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CEILING_DIRECTORIES=str(root), GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        self.tag = secrets.token_hex(8)
        self.log["environment"]["git"] = self.git(root, "version")
        node, arch = subprocess.check_output(
            [NODE, "-p", "process.version + ' ' + process.arch"], cwd=root, env=ENV,
            creationflags=subprocess.CREATE_NO_WINDOW, stderr=subprocess.DEVNULL).decode().split()
        self.log["environment"].update(node=node, node_arch=arch)
        require(arch == "x64", "use Windows x64 Node")

    def git(self, cwd, *argv, negative=None):
        require(cwd.resolve().is_relative_to(self.root), "unsafe Git directory")
        call = subprocess.run([self.git_exe, *argv], env=self.env, cwd=cwd, capture_output=True,
                              stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        result = call.stdout.decode("utf-8").strip()
        self.log["git"].append(dict(cwd=str(cwd), args=list(argv), code=call.returncode,
                                    stdout=result, observed_ns=time.time_ns()))
        if negative:
            require(call.returncode == 128 and negative.encode() in call.stderr.lower(),
                    "unexpected Git negative control")
            self.log["git"][-1]["negative"] = negative
        else:
            require(call.returncode == 0, "git failed: " + argv[0])
        return result

    def app(self, directory):
        directory.mkdir(parents=True)
        (directory / "package.json").write_text('{"name":"demo","private":true}', encoding="utf-8")
        (directory / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0"\n',
                                                  encoding="utf-8")
        for name in SCRIPT.values():
            source = (HERE / name).read_text(encoding="utf-8")
            (directory / name).write_text(source.replace("FIXTURE_REVISION", self.tag), encoding="utf-8")
        return directory

    def inspect(self, tree):
        top, repo, private, commit, branch = self.git(
            tree, "rev-parse", "--path-format=absolute", "--show-toplevel",
            "--git-common-dir", "--git-dir", "HEAD", "--abbrev-ref", "HEAD").splitlines()
        require(Path(top).resolve() == tree, "Git root mismatch")
        if branch == "HEAD":
            branch = "detached@" + commit
        return dict(worktree=str(tree), repo=str(Path(repo).resolve()),
                    private=str(Path(private).resolve()), branch=branch,
                    commit=commit, observed_ns=self.log["git"][-1]["observed_ns"])

    def three_trees(self):
        main = self.root / ("主 目录 " + secrets.token_hex(3))
        main.mkdir()
        self.git(main, "init", "--template=", "-q", "-b", "main")
        self.app(main / "应用 app")
        self.git(main, "add", "--", "应用 app")
        self.git(main, "-c", "user.name=Fixture", "-c", "user.email=g1@example.invalid",
                 "commit", "-qm", "isolated seed")
        trees = [main]
        for branch in ("topic/one", "topic/two"):
            tree = self.root / ("分支 " + secrets.token_hex(4))
            self.git(main, "worktree", "add", "-q", "-b", branch, str(tree))
            trees.append(tree)
        listing = self.git(main, "worktree", "list", "--porcelain", "-z")
        listed = {Path(s[9:]).resolve() for s in listing.split("\0") if s.startswith("worktree ")}
        state = [self.inspect(t) for t in trees]
        require(listed == set(trees) and len({s["private"] for s in state}) == 3
                and {s["repo"] for s in state} == {str(main / ".git")}
                and [s["branch"] for s in state] == ["main", "topic/one", "topic/two"],
                "unexpected Git topology")
        self.log["trees"].extend(state)
        return state

    def groups(self):
        main, one, two = self.three_trees()
        def app(tree):
            return Path(tree["worktree"]) / "应用 app"

        yield [Case("parallel", app(t), t, app(t), t) for t in (main, one, two)]
        other_root = Path(main["worktree"]) / "独立 仓库"
        other_root.mkdir()
        self.git(other_root, "init", "--template=", "-q", "-b", "main")
        other_app = self.app(other_root / "应用 app")
        self.git(other_root, "add", "--", "应用 app")
        self.git(other_root, "-c", "user.name=Fixture", "-c", "user.email=g1@example.invalid",
                 "commit", "-qm", "second isolated seed")
        other = self.inspect(other_root)
        require(other["repo"] != main["repo"] and other["branch"] == main["branch"],
                "expected independent same-name branches")
        self.log["trees"].append(other)
        sibling = self.app(Path(two["worktree"]) / "sibling")
        yield [Case("cross_tree", app(two), two, app(one), one),
               Case("cross_repo", other_app, other, app(main), main),
               Case("sibling", sibling, two, app(two), two)]
        nested = self.app(app(one) / "子应用")
        loose = self.app(self.root / "独立 应用")
        broken = self.app(app(main) / "broken")
        (broken / ".git").write_text("not a gitfile\n", encoding="ascii")
        self.git(loose, "rev-parse", "--show-toplevel", negative="not a git repository")
        self.git(broken, "rev-parse", "--show-toplevel", negative="invalid gitfile")
        yield [Case("nested", nested, one, nested, one),
               Case("loose", loose, None, loose, None),
               Case("broken_gitfile", broken, None, broken, None)]
        yield [Case("relative", app(two), two, app(two), two, relative=True),
               Case("moved_relative", app(main), main, app(main), two, relative=True, move=app(two)),
               Case("moved_absolute", app(one), one, app(one), main, move=app(main))]
        yield [Case("deny_cwd", app(main), main, app(main), main, deny=0x10),
               Case("deny_relative", app(one), one, app(one), one, relative=True, deny=0x10),
               Case("deny_query", app(two), two, app(two), two, deny=0x1010)]
        yield [Case("module_eval", app(one), one, app(one), one, decoy=app(two)),
               Case("decoy", app(two), two, app(two), two, decoy=app(one)),
               Case("from_root", app(main), main, Path(main["worktree"]), main)]
        alias = self.root / "active"
        _winapi.CreateJunction(str(app(main)), str(alias))
        require(alias.is_junction() and alias.resolve() == app(main), "invalid fixture junction")
        self.log["junction"] = dict(at_launch=str(alias.resolve()))
        parent = Path(main["worktree"])
        module = parent / "module"
        self.git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                 "--name", "child", str(other_root), module.name)
        child = self.inspect(module)
        require((module / ".git").is_file() and child["repo"] == child["private"]
                and Path(child["repo"]) == parent / ".git" / "modules" / "child"
                and child["commit"] == other["commit"], "unexpected module checkout")
        self.log["trees"].append(child)
        yield [Case("retarget", app(main), main, app(main), main, via=alias),
               Case("external", loose, None, app(main), main),
               Case("submodule", app(child), child, app(child), child)]
        if self.log.get("follow"):
            via = Path(two["worktree"]) / "current"
            self.decoy_root = self.app(self.root / "ready")
            _winapi.CreateJunction(str(app(main)), str(via))
            self.log["swap"] = dict(at_launch=str(via.resolve()), decoy=str(self.decoy_root),
                                    birth_ns=self.decoy_root.stat().st_birthtime_ns)
            yield [Case("plain_swap", app(main), main, app(main), main, via=via),
                   Case("nested_cross", nested, one, app(main), main),
                   Case("noisy_cross", app(two), two, app(main), main)]
        yield [Case("switch", app(one), one, app(one), one),
               Case("detached", app(two), two, app(two), two),
               Case("locked_head", app(main), main, app(main), main)]

    def redirect(self, case):
        alias = case.via
        if case.name == "plain_swap":
            require(alias.is_junction() and alias.resolve() == case.project
                    and alias.parent.resolve().is_relative_to(self.root)
                    and self.decoy_root.resolve().parent == self.root, "unsafe swap")
            alias.rmdir()
            self.decoy_root.rename(alias)
            require(not alias.is_junction() and alias.resolve() == alias, "swap not effective")
            self.log["swap"].update(at_query=str(alias), changed_ns=time.time_ns())
            return
        other = Path(self.log["trees"][1]["worktree"]) / "应用 app"
        require(alias.parent == self.root and alias.is_junction()
                and alias.resolve() == case.project and case.project.is_relative_to(self.root)
                and other.resolve().is_relative_to(self.root), "unsafe junction")
        alias.rmdir()  # Remove this private junction, never its target.
        _winapi.CreateJunction(str(other), str(alias))
        require(alias.is_junction() and alias.resolve() == other, "junction did not change")
        self.log["junction"].update(at_query=str(alias.resolve()), changed_ns=time.time_ns())

    def change_head(self, case):
        root = Path(case.tree["worktree"])
        tag = self.tag
        if case.name == "switch":
            tag = secrets.token_hex(8)
            self.git(root, "switch", "-q", "-c", "topic/after")
            for file in SCRIPT.values():
                path = case.project / file
                path.write_text(path.read_text(encoding="utf-8").replace(self.tag, tag), encoding="utf-8")
                require(tag in path.read_text(encoding="utf-8"), "disk revision unchanged")
            self.git(root, "add", "--", "应用 app/server.py", "应用 app/server.js")
            self.git(root, "-c", "user.name=Fixture", "-c", "user.email=g1@example.invalid",
                     "commit", "-qm", "second revision")
        else:
            self.git(root, "switch", "-q", "--detach")
        return self.inspect(root), tag
