"""Read-only directory probe. Input is a scoped batch of paths, never Git truth."""
import json
import os
import stat
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import candidate


def confined(path, root):
    # The harness supplies canonical local roots. Check lexical containment before I/O.
    if (not root.is_absolute() or root == root.parent or len(root.drive) != 2
            or not path.is_absolute() or path.drive.lower() != root.drive.lower()
            or path == root or not path.is_relative_to(root)):
        raise ValueError("outside scope")
    current = root
    for part in path.relative_to(root).parts:
        reserved = os.path.isreserved(part) if hasattr(os.path, "isreserved") else Path(part).is_reserved()
        if part == ".." or ":" in part or part.endswith((" ", ".")) or reserved:
            raise ValueError("unsafe segment")
        current /= part
        if current.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("redirected path")
    actual = current.resolve(strict=True)
    if actual != current or not actual.is_relative_to(root):
        raise ValueError("redirected path")
    return actual


def scoped(directory, metadata):
    directory = confined(directory, candidate.LIMIT)
    if not directory.is_dir():
        return
    for folder in (directory, *directory.parents):
        if folder == candidate.LIMIT:
            return
        pointer = folder / ".git"
        try:
            pointer.lstat()
        except FileNotFoundError:
            continue

        def checked(path):
            if path == pointer:
                return confined(path, candidate.LIMIT)
            # The only parent traversal supported is Git's standard commondir.
            if (path.parts[-2:] == ("..", "..") and len(path.parents) >= 4
                    and path.parents[2].name == "worktrees" and path.parents[3].name == ".git"):
                path = path.parents[3]
            if ".git" not in path.parts:
                raise ValueError("not Git metadata")
            return confined(path, metadata)

        return candidate.git_at(folder, checked)


def lookup(directory, mode, metadata):
    try:
        if mode == "legacy":
            state = candidate.describe(candidate.local(directory), "node")
        elif mode == "scoped":
            state = scoped(directory, metadata)
        else:
            raise ValueError("unknown mode")
    except (OSError, ValueError):
        return
    if state and state["git"] == "verified":
        return {k: state[k] for k in ("worktree", "repo", "private", "branch")}


if __name__ == "__main__":
    mode, metadata, *paths = sys.argv[1:]
    print(json.dumps([lookup(Path(path), mode, Path(metadata)) for path in paths]))
