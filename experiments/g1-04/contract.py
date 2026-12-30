"""Local capture policy. Use a closed vocabulary, never raw command lines or stderr."""
import json
from pathlib import Path

from run import Rejected, require

KEYS = frozenset("""
mode rows reverse pid created_ft runtime observed_ns fields contexts cwd entry project repo
worktree branch loaded status reason values projects git private path manifest
""".split())
CODES = frozenset("""
cwd argv joint node python confirmed candidate unknown not_applicable
absent verified unresolved head_unreadable not_requested unobservable
process_cwd absolute_argv relative_argv redirected_argv no_manifest no_git_marker access_denied
package.json pyproject.toml
entry_in_shared_tree cwd_manifest argv_manifest joint_manifest cwd_git argv_git joint_git
conflict unavailable entry_unavailable argv_unavailable cwd_unavailable unsupported_invocation
""".split())


def checked_export(raw, mode, layout, log, targets):
    # The controller performs this check after the process has exited. It never
    # sends the permitted values, root list, observation times or actions to it.
    allowed = set(CODES)
    keys = KEYS
    if log.get("follow"):
        allowed.update(("strict", "links", "verified_module", "entry_manifest", "entry_git",
                        "path_unstable"))
        if mode == "links":
            keys = keys | {"association"}
        if "swap" in log and "at_query" in log["swap"]:
            swap = Path(log["swap"]["at_query"])
            allowed.update(str(p) for p in (swap, swap / "server.py", swap / "server.js"))
    for tree in log["trees"] + [t["git_after"] for t in targets if "git_after" in t]:
        allowed.update(tree[k] for k in ("worktree", "repo", "private", "branch"))
    for action in log["launches"]:
        for field in ("cwd", "entry", "moved_to"):
            if field in action:
                path = Path(action[field])
                allowed.add(str(path))
                allowed.update(str(p) for p in path.parents if p.is_relative_to(layout.root))

    def unique(pairs):
        obj = dict(pairs)
        require(len(pairs) == len(obj) and obj.keys() <= keys, "unsafe candidate export")
        return obj

    def safe(value):
        if isinstance(value, dict):
            return all(map(safe, value.values()))
        if isinstance(value, list):
            return all(map(safe, value))
        return ((type(value) is int and 0 < value < 2**64)
                or isinstance(value, str) and value in allowed)

    try:
        data = json.loads(raw, object_pairs_hook=unique)
        require(isinstance(data, dict) and data.keys() == {"mode", "rows", "reverse"}
                and data["mode"] == mode and isinstance(data["rows"], list)
                and isinstance(data["reverse"], list) and safe(data), "unsafe candidate export")
    except (ValueError, RecursionError):
        raise Rejected("unsafe candidate export") from None
