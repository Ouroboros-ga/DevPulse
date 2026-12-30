"""G1-02 concurrent system process ETW + verified snapshots. No synthetic joins."""
import argparse
from contextlib import nullcontext
import json
import secrets
import sys
import time

from bridge import Bridge
from run import EVIDENCE, LOCAL, digest, require, save, trial

MIX = ("kernelMix10", "kernelMix25", "kernelMix100")
MODES = ("timer10", "kernelMix10", "baseline", "kernelMix25", "timer5", "kernelMix100")


def schedule(rounds):
    require(1 <= rounds <= 6, "use one to six rounds")
    jobs = []
    for case, count in (("matrix", rounds), ("boundary", min(rounds, 4)), ("gap", 1)):
        for i in range(count):
            modes = list(MODES[i:] + MODES[:i])
            if case == "gap":
                modes.remove("baseline")
            jobs.append(dict(case=case, seed=12300+i, modes=modes))
    return jobs


def measure(rounds, enhanced):
    plan = schedule(rounds)
    name = time.strftime("batch-%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(4)
    root = EVIDENCE / name
    require(EVIDENCE.resolve() == EVIDENCE, "redirected evidence")
    root.mkdir(parents=True)
    path = root / "batch.json"
    data = dict(batch=name, hybrid=True, enhanced=False, plan=plan, rounds=rounds, trials=[], finished=False)
    helper = None

    def execute(mode, case, seed, bridge=None):
        log = trial(mode, case, seed, bridge)
        t = {k:log[k] for k in ("run","mode","case","seed","ready","clean","complete")}
        t.update(blocked=bool(log.get("blocked")), rc=log.get("open", {}).get("rc", 0))
        data["trials"].append(t)
        save(path, data)
        require(log["ready"] and log["clean"] and not log.get("error"), "trial failed")
        return t["rc"]

    try:
        status = [execute(mode, "permission", 0) for mode in MIX]
        require(status in ([0]*3, [5]*3), "unexpected permission state")
        if status[0]:
            require(enhanced, "ordinary token denied, use -Enhanced for the observer")
            exe = LOCAL / "observer.exe"
            require(exe.resolve() == exe, "redirected observer")
            data.update(enhanced=True, requested_sha256=digest(exe))
            save(path, data)
            helper = Bridge(exe, consent=True)
        with helper or nullcontext() as bridge:
            for job in plan:
                for mode in job["modes"]:
                    rc = execute(mode, job["case"], job["seed"], bridge if mode in MIX else None)
                    require(rc == 0, "capture unavailable")
        data["finished"] = True
    except Exception as error:
        data.update(error=str(error) if isinstance(error, ValueError) else type(error).__name__,
                    winerror=getattr(error, "winerror", None))
    finally:
        data["helper_exit"] = helper.exit_code if helper else None
        save(path, data)
        print(json.dumps({k:v for k,v in data.items() if k not in ("plan","trials")}), flush=True)
    return data["finished"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--enhanced", action="store_true")
    parser.add_argument("--rounds", type=int, choices=range(1,7), default=1)
    args = parser.parse_args()
    sys.exit(0 if measure(args.rounds, args.enhanced) else 1)
