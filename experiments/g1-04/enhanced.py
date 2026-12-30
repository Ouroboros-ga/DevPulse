"""G1-04 paired candidate. No controller, answers, service pipes or Git subprocess."""
import json
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "g1-01" / ".local" / "deps"))
import psutil
import candidate as base

base.psutil = psutil


def module_state(root):
    # Support only the small, conventional absorbed module layout tested here.
    from configparser import RawConfigParser, Error
    try:
        pointer = root / ".git"
        data = base.line(pointer)
        if not data.startswith("gitdir: ") or base.local(pointer) != pointer:
            return
        private = base.local(root / data[8:])
        if private.parent != root.parent / ".git" / "modules" or (private / "commondir").exists():
            return
        cfg, modules = RawConfigParser(), RawConfigParser()
        cfg.read_string(base.line(private / "config"))
        modules.read_string(base.line(root.parent / ".gitmodules"))
        location = modules.get(f'submodule "{private.name}"', "path")
        if (location != root.name or base.local(private / cfg.get("core", "worktree")) != root
                or not all(base.local(private / d).is_dir() for d in ("objects", "refs"))):
            return
        head = base.line(private / "HEAD")
        if not head.startswith("ref: refs/heads/") or len(head) <= 16:
            return
        return dict(repo=str(private), private=str(private), worktree=str(root),
                    git="verified_module", branch=head[16:], observed_ns=time.time_ns())
    except (OSError, ValueError, Error):
        return


def colocated(item, path, runtime):
    if item["projects"] != [str(path.parent)]:
        return False
    try:
        marker = path.parent / item["manifest"]
        if base.local(marker) != marker:
            return False
        if runtime == "node":
            name = json.loads(base.line(marker))["name"]
        else:
            import tomllib
            name = tomllib.loads(base.line(marker))["project"]["name"]
        return isinstance(name, str) and bool(name.strip())
    except (TypeError, KeyError, ValueError, OSError, RecursionError):
        return False


def unchanged(path, stamp):
    open_file = base.K32.CreateFileW
    open_file.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    open_file.restype = w.HANDLE
    query = base.K32.GetFileInformationByHandleEx
    query.argtypes = (w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    for folder in path.parents:
        if folder == base.LIMIT:
            return True
        # FILE_READ_ATTRIBUTES, share R/W/D, OPEN_EXISTING, BACKUP_SEMANTICS (directory).
        h = open_file(str(folder), 0x80, 7, None, 3, 0x02000000, None)
        if h == w.HANDLE(-1).value:
            return False
        try:
            info = (c.c_int64 * 5)()  # FILE_BASIC_INFO, fourth LARGE_INTEGER is ChangeTime
            if not query(h, 0, c.byref(info), c.sizeof(info)) or not 0 < info[3] < stamp:
                return False
        finally:
            base.K32.CloseHandle(h)
    return False


def refine(row, mode):
    ctx, fields = row["contexts"], row["fields"]
    for item in ctx.values():
        if item["git"] == "unresolved":
            folder = Path(item["path"])
            for parent in (folder, *folder.parents):
                if parent == base.LIMIT:
                    break
                if (parent / ".git").exists():
                    item.update(module_state(parent) or {})
                    break
    if fields["entry"]["reason"] == "absolute_argv":
        path = Path(fields["entry"]["values"][0])
        if not unchanged(path, row["created_ft"]):
            fields["entry"] = base.fact("candidate", "path_unstable", str(path))
            fields.update(base.associate("joint", ctx, "path_unstable"))
        elif "cwd" in ctx:
            fields.update(base.associate("joint", ctx))
    if mode != "links":
        return
    keys = ("project", "repo", "worktree", "branch")
    # Always preserve the strict, possibly plural association as a separate fact.
    row["association"] = {k: fields[k] for k in keys}
    if fields["entry"]["reason"] != "absolute_argv":
        return
    item = ctx["entry"]
    path = Path(fields["entry"]["values"][0])
    if path.suffix.lower() not in ((".js", ".mjs", ".cjs") if row["runtime"] == "node" else (".py",)):
        return
    if fields["project"]["status"] != "confirmed" and colocated(item, path, row["runtime"]):
        fields["project"] = base.fact("confirmed", "entry_manifest", str(path.parent))
    for key in ("repo", "worktree", "branch"):
        if key in item and fields[key]["status"] != "confirmed":
            fields[key] = base.fact("confirmed", "entry_git", item[key])


def observe(mode, pid, stamp):
    if mode == "joint":
        return base.observe("joint", pid, stamp)
    h = base.K32.OpenProcess(base.QUERY_LIMITED, False, pid)
    try:
        row = base.observe("joint", pid, stamp)
        if row["runtime"] == "unknown":
            return row
        base.verify(h, stamp)
        refine(row, mode)
        base.verify(h, stamp)
        row["observed_ns"] = time.time_ns()
        return row
    finally:
        if h:
            base.K32.CloseHandle(h)


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode not in ("joint", "strict", "links") or psutil.__version__ != "7.2.2":
        sys.exit(2)
    rows = [observe(mode, *map(int, key.split("@"))) for key in sys.argv[2:]]
    reverse = [dict(worktree=value, pid=r["pid"], created_ft=r["created_ft"],
                    status=r["fields"]["worktree"]["status"])
               for r in rows for value in r["fields"]["worktree"]["values"]]
    print(json.dumps(dict(mode=mode, rows=rows, reverse=reverse), separators=(",", ":")))
