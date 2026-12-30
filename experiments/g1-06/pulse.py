"""DevPulse G1-06. Console-only, no installation, telemetry, network probes or persistent history."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))
import endpoints
import candidate as gitmeta
import psutil

CREDENTIAL = re.compile(
    r"(?i)(?:sk-[a-z0-9_-]{10,}|gh[pousr]_[a-z0-9_]{10,}|github_pat_\w+|"
    r"AKIA[A-Z0-9]{16}|(?:api[_-]?key|token|password|passwd|secret)[=:][^/\\\s]+|"
    r"eyJ[\w-]+\.[\w-]+\.[\w-]+|-----BEGIN [^-]*PRIVATE KEY-----)")


def safe(value):
    if isinstance(value, dict):
        return {k: safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [safe(v) for v in value]
    if isinstance(value, str):
        return CREDENTIAL.sub("[已隐藏]", re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "?", value))
    return value


def local(path):
    # Reject network drives, device paths, alternate streams and links before following metadata.
    path = Path(os.path.normpath(path))
    if (not path.is_absolute() or not re.fullmatch("[A-Za-z]:", path.drive)
            or ":" in str(path)[2:] or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):
        raise ValueError("not a fixed local drive")
    for p in [*reversed(path.parents), path]:
        if p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("redirected")
    return path


def context(path, source):
    folder = local(path)
    out = dict(source=source, path=str(folder), projects=[], tree=None, branch=None, git="absent")
    for parent in (folder, *folder.parents):
        for marker in ("package.json", "pyproject.toml", "Cargo.toml", "go.mod", "manage.py"):
            try:
                if stat.S_ISREG((parent / marker).lstat().st_mode):
                    out["projects"].append(str(parent))
                    break
            except FileNotFoundError:
                pass
        try:
            (parent / ".git").lstat()
        except FileNotFoundError:
            continue
        try:
            repo = gitmeta.git_at(parent, local)
            out.update(tree=repo["worktree"], branch=repo.get("branch"),
                       git=repo["git"], observed_ns=repo["observed_ns"])
        except (ValueError, OSError):
            out["git"] = "unresolved"
        break
    return out


def script_parent(pid, stamp):
    # Only first script operand in direct Python/Node invocations. Never export argv.
    h = gitmeta.K32.OpenProcess(gitmeta.QUERY_LIMITED, False, pid)
    try:
        gitmeta.verify(h, stamp)
        runtime = gitmeta.image(h)
        args = gitmeta.arguments(h)
        gitmeta.verify(h, stamp)
    finally:
        if h:
            gitmeta.K32.CloseHandle(h)
    while args and runtime == "python" and args[0] in ("-I", "-B", "-S", "-u", "-E", "-IBS"):
        args.pop(0)
    if not args or args[0].startswith("-"):
        return None
    path = Path(args[0])
    if not path.is_absolute() or path.suffix.lower() not in (".py", ".mjs", ".js", ".cjs"):
        return None
    if not local(path).is_file():
        return None
    return path.parent


def enrich(pid, stamp):
    out = dict(name="未知", links=[], basis="unknown")
    try:
        p = psutil.Process(pid)
        out["name"] = p.name()
        cwd = p.cwd()
        if cwd:
            out["links"].append(context(cwd, "cwd"))
    except (OSError, psutil.Error, ValueError):
        pass
    try:
        if out["name"].lower() in ("node.exe", "python.exe"):
            folder = script_parent(pid, stamp)
            if folder:
                out["links"].append(context(folder, "argv"))
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    links = out["links"]
    if links:
        trees = {os.path.normcase(x["tree"]) if x["tree"] else None for x in links}
        if len(trees) > 1:
            out["basis"] = "conflict"
        elif len(links) == 2 and None not in trees:
            out["basis"] = "aligned"
        else:
            out["basis"] = "partial"
    return out


def parse(text):
    text = text.strip().strip('"')
    if text.lower().startswith(("http://", "https://")):
        u = urlsplit(text)
        if u.hostname not in ("127.0.0.1", "::1", "localhost") or u.username is not None:
            raise ValueError("local URLs only")
        port = u.port if u.port is not None else (443 if u.scheme == "https" else 80)
    elif text.isascii() and text.isdecimal():
        port = int(text)
    else:
        tree = context(text, "cwd")["tree"]
        if not tree:
            raise ValueError("unknown tree")
        return Path(tree)
    if not 1 <= port <= 65535:
        raise ValueError("port out of range")
    return port


def query(target, scope):
    reverse = isinstance(target, Path)
    ports = scope if reverse else [target]
    if scope and not reverse and target not in scope:
        raise ValueError("outside scope")
    data = endpoints.snapshot(ports, ("tcp4", "tcp6"), enrich=enrich)
    for row in data["instances"].values():
        row["seconds"] = max(0, (data["end_ns"] // 100 - 116444736000000000 -
                                 row["created_ft"]) // 10000000)
    data["reverse"] = reverse
    data["limited"] = bool(scope)
    data["blind"] = sum(r["status"] != "confirmed" for r in data["rows"])
    if reverse:
        hits = {}
        for ref, instance in data["instances"].items():
            if any(x["tree"] and Path(x["tree"]) == target for x in instance["links"]):
                hits[ref] = instance
            elif not any(x["tree"] for x in instance["links"]):
                data["blind"] += 1
        # An ambiguous row stays ambiguous even if just one candidate matches the filter.
        data["rows"] = [dict(r, refs=[ref for ref in r["refs"] if ref in hits])
                        for r in data["rows"] if any(ref in hits for ref in r["refs"])]
        data.update(instances=hits, instance_count=len(hits))
    return data


def duration(seconds):
    h, remain = divmod(seconds, 3600)
    m, s = divmod(remain, 60)
    return (f"{h} 小时 " if h else "") + (f"{m} 分 " if m or h else "") + f"{s} 秒"


def render(data, target):
    trees = []
    clock = time.strftime("%H:%M:%S", time.localtime(data["end_ns"] / 1e9))
    n = data["instance_count"]
    print(f"\n  {clock}   ·   {safe(str(target))}   ·   {len(data['rows'])} 个 TCP 端点 / {n} 个实例")
    if data["limited"]:
        print("  已限制查询端口范围")
    if data["unavailable"]:
        print("  部分系统端点表不可读，结果不完整。")
    if not data["rows"]:
        print("  未观察到匹配的监听。请检查端口或服务状态，无法据此判定端口空闲。")
    if not data["reverse"] and len(data["rows"]) > 1:
        print("  同端口有多个绑定，请对照访问地址。无法仅凭端口确定浏览器命中哪一个。")
    for r in data["rows"]:
        if r["status"] != "confirmed":
            print(f"  {r['address']} 端口 {r['port']} · 实例不确定或采样中变化，请刷新")
    for ref, obj in data["instances"].items():
        bindings = []
        for row in data["rows"]:
            if ref in row["refs"]:
                addr = row["address"]
                bindings.append((f"[{addr}]" if ":" in addr else addr) + ":" + str(row["port"]))
        print("\n  " + "   ".join(bindings))
        print(f"  {obj['name']}   ·   PID {obj['pid']}   ·   已运行 {duration(obj['seconds'])}")
        print("  " + {"conflict": "目录和入口线索冲突，保留两处关联",
                      "aligned": "当前目录与命令行入口指向同一工作树",
                      "partial": "线索有限，无法确认服务归属",
                      "unknown": "目录不可读或缺少证据"}[obj["basis"]])
        links = obj["links"]
        same = (len(links) == 2 and
                all(links[0][k] == links[1][k] for k in ("path", "tree", "branch", "projects")))
        for link in (links[:1] if same else links):
            label = "当前目录" if link["source"] == "cwd" else "入口目录线索"
            if link["tree"]:
                if link["tree"] not in trees:
                    trees.append(link["tree"])
                idx = trees.index(link["tree"]) + 1
                print(f"    工作树 {idx}    {link['tree']}    [W {idx} 反查]")
                print("    当前分支    " + (link["branch"] or "不可读"))
            else:
                print("    工作树      未核实")
            print(f"    {label if not same else '当前目录与入口目录'}    {link['path']}")
            if link["projects"]:
                print("    项目候选    " + "  /  ".join(
                    Path(p).name if p == link["path"] else p for p in link["projects"]))
    if data["reverse"] and data["blind"]:
        print("  另有无法核实的端点或实例，反查可能遗漏服务。")
    if data["rows"]:
        print("\n  系统登记的监听实例可能与实际工作进程不同。当前分支无法证明已加载代码。")
    return trees


def main():
    parser = argparse.ArgumentParser(description="DevPulse · 本机 TCP 端口与工作树核对")
    parser.add_argument("target", nargs="?")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ports", type=int, nargs="+", default=[])
    opts = parser.parse_args()
    if ctypes.windll.shell32.IsUserAnAdmin():
        print("请以普通用户身份启动 DevPulse。", file=sys.stderr)
        return 2
    if opts.json and not opts.target:
        parser.error("JSON 查询需要端口或工作树路径")
    last, trees, prior = None, [], None
    if not opts.target:
        print("\n  DevPulse    /    工作树核对     G1-06")
        print("  本地只读   ·   不访问网页   ·   不保存记录\n")
        print("  输入端口或本机 URL，例如 8106、http://localhost:3000")
        print("  输入工作树完整路径反查服务。查询后输入 w 1 反查第一棵树。")
        print("  只取本地 URL 的端口，请勿粘贴含登录凭证的网址。")
    while True:
        try:
            text = opts.target or input("\n  查询   [R 刷新 · W 编号反查 · Q 退出]  > ").strip()
            if not opts.target and text.lower() in ("q", "quit", "exit"):
                return 0
            if text.lower() == "r" and last is not None:
                target = last
            elif re.fullmatch(r"w\s+[1-9]\d*", text, re.I):
                target = parse(trees[int(text.split()[1]) - 1])
            else:
                target = parse(text)
            data = safe(query(target, opts.ports))
            if opts.json:
                print(json.dumps(data))
                return 0
            now = set(data["instances"])
            if last == target and prior != now:
                print("  监听实例列表已变化，以下为本次重新查询的结果。")
            trees = render(data, target)
            last, prior = target, now
            if opts.target:
                return 0
        except (ValueError, OSError, IndexError, OverflowError):
            print("  无法查询。请输入有效端口、本机 URL、已验证的本地工作树路径或结果中的编号。",
                  file=sys.stderr)
            if opts.target:
                return 2
        except (EOFError, KeyboardInterrupt):
            return 0


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
