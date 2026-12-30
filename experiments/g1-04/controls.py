"""Make independent corrupt copies after cleanup. Never edit original observations."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from audit import read, verify

HERE = Path(__file__).resolve().parent


def controls(directory):
    if not verify(directory)["accepted"]:
        raise ValueError("run must pass the audit before making controls")
    folder = directory / "controls"
    folder.mkdir()
    truth = read(directory / "truth.json")
    original = read(directory / "joint.json")
    cases = ("wrong", "missing", "duplicate", "identity", "empty", "version", "non_git", "reverse")
    for name in cases:
        export = deepcopy(original)
        target = next(t for t in truth if t["case"] == ("loose" if name == "non_git" else "parallel"))
        row = next(r for r in export["rows"] if (r["pid"], r["created_ft"]) ==
                   (target["pid"], target["created_ft"]))
        if name in ("wrong", "non_git"):
            another = next(t["expected"]["worktree"] for t in truth if t["case"] == "parallel"
                           and t["expected"]["worktree"] != target["expected"]["worktree"])
            row["fields"]["worktree"] = dict(status="confirmed", values=[another], reason="cwd_git")
        elif name == "missing":
            export["rows"].remove(row)
        elif name == "duplicate":
            export["rows"].append(row)
        elif name == "identity":
            row["created_ft"] += 1
        elif name == "version":
            row["fields"]["loaded"] = deepcopy(row["fields"]["branch"])
        elif name == "reverse":
            export["reverse"].pop()
        out = folder / name
        out.mkdir()
        for path, value in (("truth.json", [] if name == "empty" else truth), ("joint.json", export)):
            (out / path).write_text(json.dumps(value, indent=2), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-IBS", HERE / "score.py", "truth.json", "joint.json"],
                              cwd=out, capture_output=True)
        if proc.returncode != 1:
            raise ValueError("unexpected control exit")
        (out / "score.json").write_bytes(proc.stdout)
    return dict(controls=list(cases))


if __name__ == "__main__":
    print(json.dumps(controls(Path(sys.argv[1]))))
