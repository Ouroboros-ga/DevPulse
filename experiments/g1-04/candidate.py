"""Isolated, read-only experiment. No imports from the controller, Git or the scorer."""
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import sys
import time

LIMIT = Path.cwd().parent
K32 = c.WinDLL("kernel32", use_last_error=True)
K32.OpenProcess.restype = w.HANDLE
K32.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
K32.CloseHandle.argtypes = (w.HANDLE,)
K32.GetProcessTimes.argtypes = (w.HANDLE,) + (c.POINTER(c.c_uint64),) * 4
K32.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
K32.GetExitCodeProcess.argtypes = (w.HANDLE, c.POINTER(w.DWORD))
QUERY_LIMITED = 0x1000


def verify(handle, stamp):
    times = [c.c_uint64() for _ in range(4)]
    code = w.DWORD()
    if (not handle or not K32.GetProcessTimes(handle, *map(c.byref, times))
            or times[0].value != stamp or not K32.GetExitCodeProcess(handle, c.byref(code))
            or code.value != 259):
        raise OSError("instance unavailable")


def image(handle):
    buf = c.create_unicode_buffer(32768)
    size = w.DWORD(len(buf))
    if not K32.QueryFullProcessImageNameW(handle, 0, buf, c.byref(size)):
        raise OSError("image unavailable")
    name = Path(buf.value).name.lower()
    return {"node.exe": "node", "python.exe": "python"}[name]


def local(path):
    if not path.is_absolute() or path.drive.lower() != LIMIT.drive.lower():
        raise ValueError("not a local fixture")
    path = path.resolve(strict=True)
    if not path.is_relative_to(LIMIT) or path == LIMIT:
        raise ValueError("outside observation boundary")
    return path


def line(path, check=local):
    with check(path).open("rb") as f:
        data = f.read(4097)
    if not data or len(data) > 4096:
        raise ValueError("unsupported metadata")
    return data.decode("utf-8").strip()


def git_at(root, check=local):
    pointer = root / ".git"
    if check(pointer).is_dir():
        common = private = check(pointer)
    else:
        data = line(pointer, check)
        if not data.startswith("gitdir: "):
            raise ValueError("bad gitfile")
        private = check(root / data[8:])
        common = check(private / line(private / "commondir", check))
        if (private.parent != common / "worktrees"
                or check(private / line(private / "gitdir", check)) != pointer):
            raise ValueError("no reciprocal worktree link")
    if not check(common / "objects").is_dir() or not check(common / "refs").is_dir():
        raise ValueError("missing repository storage")
    state = dict(repo=str(common), private=str(private), worktree=str(root))
    if not check(private / "HEAD").is_file():
        raise ValueError("missing HEAD")
    try:
        head = line(private / "HEAD", check)
    except PermissionError:
        return dict(**state, git="head_unreadable", observed_ns=time.time_ns())
    if head.startswith("ref: refs/heads/") and len(head) > 16:
        branch = head.removeprefix("ref: refs/heads/")
    elif len(head) in (40, 64) and all(ch in "0123456789abcdef" for ch in head):
        branch = "detached@" + head
    else:
        raise ValueError("unsupported HEAD")
    return dict(**state, branch=branch, git="verified", observed_ns=time.time_ns())


def describe(directory, runtime):
    manifest = "package.json" if runtime == "node" else "pyproject.toml"
    context = dict(path=str(directory), manifest=manifest, projects=[], git="absent")
    for folder in (directory, *directory.parents):
        if folder == LIMIT:
            break
        if (folder / manifest).is_file():
            context["projects"].append(str(folder))
        if (folder / ".git").exists():
            try:
                context.update(git_at(folder))
            except (OSError, ValueError):
                context["git"] = "unresolved"
            break
    return context


def fact(status, reason, *values):
    return dict(status=status, reason=reason, values=list(values))


def arguments(handle):
    """Local, length-checked result of the Windows command-line query; never export the string."""
    ntquery = c.WinDLL("ntdll").NtQueryInformationProcess
    ntquery.argtypes = (w.HANDLE, w.ULONG, w.LPVOID, w.ULONG, c.POINTER(w.ULONG))
    size = w.ULONG()
    ntquery(handle, 60, None, 0, c.byref(size))
    if not 16 < size.value <= 131072:
        return []
    buf = c.create_string_buffer(size.value)
    if ntquery(handle, 60, buf, len(buf), c.byref(size)) != 0:
        return []
    length = w.USHORT.from_buffer(buf).value
    ptr = c.c_void_p.from_buffer(buf, 8).value  # UNICODE_STRING.Buffer on x64
    if (not ptr or length % 2 or ptr < c.addressof(buf) + 16
            or ptr + length > c.addressof(buf) + len(buf)):
        return []
    split = c.WinDLL("shell32").CommandLineToArgvW
    split.argtypes = (w.LPCWSTR, c.POINTER(c.c_int))
    split.restype = c.POINTER(w.LPWSTR)
    n = c.c_int()
    argv = split(c.wstring_at(ptr, length // 2), c.byref(n))
    if not argv:
        return []
    try:
        return argv[1:n.value]
    finally:
        K32.LocalFree.argtypes = (w.LPVOID,)
        K32.LocalFree(argv)


def associate(mode, contexts, uncertain=None):
    answers = {}
    for key in ("project", "repo", "worktree", "branch"):
        values = []
        for ctx in contexts.values():
            if key == "project":
                values.extend(ctx["projects"] if mode == "joint" else ctx["projects"][:1])
            elif key in ctx:
                values.append(ctx[key])
        distinct = list(dict.fromkeys(values))
        if not values:
            if not contexts:
                reason = uncertain or ("cwd_unavailable" if mode == "cwd" else "entry_unavailable")
            elif key == "project":
                reason = "no_manifest"
            else:
                reason = next((ctx["git"] for ctx in contexts.values()
                               if ctx["git"] in ("head_unreadable", "unresolved")), "no_git_marker")
            answers[key] = fact("unknown", reason)
        elif uncertain:
            answers[key] = fact("candidate", uncertain, *distinct)
        elif (key == "project" and len(distinct) == 1 and mode == "joint"
              and contexts["entry"]["projects"] and contexts["entry"].get("worktree")
              and contexts["entry"]["worktree"] == contexts["cwd"].get("worktree")):
            answers[key] = fact("confirmed", "entry_in_shared_tree", *distinct)
        elif (len(distinct) > 1 or len(values) < len(contexts)
              or key == "branch" and answers["worktree"]["status"] != "confirmed"):
            answers[key] = fact("candidate", "conflict", *distinct)
        else:
            basis = "manifest" if key == "project" else "git"
            answers[key] = fact("confirmed", mode + "_" + basis, *distinct)
    return answers


def entry_point(handle, runtime, contexts, mode):
    try:
        args = arguments(handle)
    except (AttributeError, OSError):
        return fact("unknown", "argv_unavailable")
    if not args:
        return fact("unknown", "argv_unavailable")
    while args and runtime == "python" and args[0] in ("-I", "-B", "-S"):
        args.pop(0)
    if not args or args[0].startswith("-"):
        return fact("unknown", "unsupported_invocation")
    script = Path(args[0])
    relative = not script.is_absolute()
    if relative and "cwd" not in contexts:
        return fact("unknown", "relative_argv")
    try:
        entry = local(Path(contexts["cwd"]["path"]) / script if relative else script)
        if not entry.is_file():
            return fact("unknown", "unsupported_invocation")
        contexts["entry"] = describe(entry.parent, runtime)
    except (OSError, ValueError):
        return fact("unknown", "entry_unavailable")
    if mode == "joint" and not relative and script != entry:
        return fact("candidate", "redirected_argv", str(entry))
    return (fact("candidate", "relative_argv", str(entry)) if relative
            else fact("confirmed", "absolute_argv", str(entry)))


def observe(mode, pid, stamp):
    handle = K32.OpenProcess(QUERY_LIMITED, False, pid)
    try:
        verify(handle, stamp)
        runtime = image(handle)
        fields = dict(entry=fact("unknown", "not_requested"), cwd=fact("unknown", "not_requested"),
                      loaded=fact("unknown", "unobservable"))
        contexts = {}
        if mode != "argv":
            try:
                cwd = local(Path(psutil.Process(pid).cwd()))
                fields["cwd"] = fact("confirmed", "process_cwd", str(cwd))
                contexts["cwd"] = describe(cwd, runtime)
            except psutil.AccessDenied:
                fields["cwd"] = fact("unknown", "access_denied")
            except (OSError, ValueError, psutil.Error):
                fields["cwd"] = fact("unknown", "unavailable")
        if mode != "cwd":
            fields["entry"] = entry_point(handle, runtime, contexts, mode)
        uncertain = None
        if mode == "joint" and "cwd" not in contexts:
            uncertain = "cwd_unavailable"
        elif mode == "joint" and "entry" not in contexts:
            uncertain = "entry_unavailable"
        elif fields["entry"]["status"] == "candidate":
            uncertain = fields["entry"]["reason"]
        fields.update(associate(mode, contexts, uncertain))
        verify(handle, stamp)
        return dict(pid=pid, created_ft=stamp, runtime=runtime, observed_ns=time.time_ns(),
                    fields=fields, contexts=contexts)
    except OSError:
        reason = "access_denied" if not handle and c.get_last_error() == 5 else "unavailable"
        fields = {k: fact("unknown", reason) for k in
                  ("cwd", "entry", "project", "repo", "worktree", "branch", "loaded")}
        return dict(pid=pid, created_ft=stamp, observed_ns=time.time_ns(), runtime="unknown",
                    fields=fields, contexts={})
    finally:
        if handle:
            K32.CloseHandle(handle)


def main(mode, identities):
    rows = [observe(mode, *map(int, key.split("@"))) for key in identities]
    reverse = []
    for row in rows:
        worktree = row["fields"]["worktree"]
        for root in worktree["values"]:
            reverse.append(dict(worktree=root, pid=row["pid"], created_ft=row["created_ft"],
                                status=worktree["status"]))
    print(json.dumps(dict(mode=mode, rows=rows, reverse=reverse), separators=(",", ":")))


if __name__ == "__main__":
    if sys.argv[1] not in ("argv", "cwd", "joint"):
        sys.exit(2)
    if sys.argv[1] != "argv":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "g1-01" / ".local" / "deps"))
        import psutil
        if psutil.__version__ != "7.2.2":
            sys.exit(2)
    main(sys.argv[1], sys.argv[2:])
