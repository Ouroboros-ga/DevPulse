"""Index every attempted trial, including failures and permission denials."""
import argparse
from contextlib import nullcontext
import json
import secrets
import sys
import time

from bridge import Bridge
from run import EVIDENCE, LOCAL, digest, require, save, trial

TRACES = ["etw", "etw100", "mix"]
ORDINARY = ["baseline", "poll25", "poll100", "poll1000", "watch25", "watch100"]
LIGHT = ["baseline", "lite10", "lite25", "lite100"]
TIMER = ["baseline", "timer10", "timer5"]
DIAGNOSTICS = ["etwWide", "etwWide100", "mixWide", "kernel100"]


def plan(rounds, modes):
    return [dict(seed=10200 + i, modes=modes[i % len(modes):] + modes[:i % len(modes)])
            for i in range(rounds)]


def batch(args):
    EVIDENCE.mkdir(exist_ok=True)
    require(EVIDENCE.resolve() == EVIDENCE, "redirected evidence root")
    name = time.strftime("batch-%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(4)
    directory = EVIDENCE / name
    directory.mkdir()
    index = dict(batch=name, trials=[], enhanced=args.enhanced, light=args.light, diagnostics=args.diagnostics,
                 timer=args.timer, finished=False)
    path = directory / "batch.json"

    def execute(mode, case, seed=0, bridge=None):
        result = trial(mode, case, seed, bridge)
        item = {k: result[k] for k in ("mode", "run", "case", "seed", "ready", "clean", "complete")}
        item.update(blocked=bool(result.get("blocked")), rc=result.get("open", {}).get("rc", 0))
        index["trials"].append(item)
        save(path, index)
        require(result["ready"] and result["clean"] and not result.get("error"), "trial failed")
        return not item["blocked"]

    try:
        probes = ["etwProbe", *DIAGNOSTICS] if args.diagnostics else TRACES
        available = [] if args.light or args.timer else [m for m in probes if execute(m, "permission")]
        if args.permissions:
            index["finished"] = True
            return True
        if args.enhanced or (args.diagnostics and not available):
            require(not available, "use ordinary trace permissions")
            index["enhanced"] = True
            exe = LOCAL / "observer.exe"
            require(exe.resolve() == exe, "redirected binary")
            index["requested_sha256"] = digest(exe)
            context = Bridge(exe, consent=True)
            modes = DIAGNOSTICS if args.diagnostics else TRACES
        elif args.diagnostics:
            context = nullcontext()
            modes = [m for m in DIAGNOSTICS if m in available]
            require(modes, "no ordinary diagnostics")
        else:
            context = nullcontext()
            modes = TIMER if args.timer else LIGHT if args.light else ORDINARY + available
        index["plan"] = plan(args.rounds, modes)
        save(path, index)
        with context as bridge:
            if args.diagnostics:
                allowed = []
                for profile in ["etwProbe", *modes]:
                    if execute(profile, "check", bridge=bridge) and profile in modes:
                        allowed.append(profile)
                require(allowed, "no secondary trace available")
                modes = allowed
                index["plan"] = plan(args.rounds, modes)
                save(path, index)
            elif args.enhanced:
                # Same test jobs, first vary the pool, then per-CPU vs shared.
                for mode in ("etwCommon", "etwCommon64", "etw", "etw", "etwCommon64", "etwCommon"):
                    require(execute(mode, "check", bridge=bridge), "diagnostic trace unavailable")
            for job in index["plan"]:
                for mode in job["modes"]:
                    require(execute(mode, "matrix", job["seed"], bridge), "permission unavailable")
            for mode in modes:
                if mode != "baseline":
                    require(execute(mode, "gap", bridge=bridge), "permission unavailable")
        index["finished"] = True
    except Exception as error:
        index["error"] = type(error).__name__
        index["winerror"] = getattr(error, "winerror", None)
    finally:
        if index["enhanced"] and "context" in locals():
            index["helper_exit"] = context.exit_code
        save(path, index)
        print(json.dumps({k: v for k, v in index.items() if k not in ("trials", "plan")}), flush=True)
    return index["finished"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--permissions", action="store_true")
    parser.add_argument("--rounds", type=int, choices=range(1, 9), default=1)
    choice.add_argument("--enhanced", action="store_true")
    choice.add_argument("--light", action="store_true")
    choice.add_argument("--timer", action="store_true")
    choice.add_argument("--diagnostics", action="store_true")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    if args.diagnostics and args.rounds > 6:
        parser.error("delivery diagnostics allow up to six rounds")
    if args.plan:
        modes = TRACES if args.enhanced else TIMER if args.timer else LIGHT if args.light else ORDINARY
        if args.diagnostics:
            modes = DIAGNOSTICS
        print(json.dumps(plan(args.rounds, modes)))
    else:
        sys.exit(0 if batch(args) else 1)
