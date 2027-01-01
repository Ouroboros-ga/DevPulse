import argparse
import hashlib
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys
import time

from live import ROOT, PLANS, MODES, K, benchmark_lock, check, save, trial
import ctypes as c


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sources():
    return {p.name: digest(p) for p in [*ROOT.iterdir(), ROOT.parent/"g1-01/win.py"]
            if p.suffix in {".py", ".cpp", ".ps1", ".c"}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, choices=range(1, 13), default=1)
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args()
    check(not c.windll.shell32.IsUserAnAdmin(), "use unelevated PowerShell")
    check(sys.maxsize > 2**32 and sys.flags.optimize == 0, "need x64 Python with assertions")
    stamp = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
    base = ROOT/"evidence"/stamp
    build = ROOT/".local"/stamp
    base.mkdir(parents=True)
    build.mkdir(parents=True)
    print(stamp, flush=True)
    env = dict(os.environ, TMP=str(build), TEMP=str(build))
    meta = dict(sources=sources(), rounds=args.rounds, doctor=args.doctor, elevated=False,
                windows=list(sys.getwindowsversion()), python=sys.version, cpus=os.cpu_count(),
                cases=list(PLANS), binaries={}, trials=[])
    for compiler, source, name, libs in (("gcc", "target.c", "target.exe", ["-mwindows", "-lws2_32"]),
                                        ("g++", "observe.cpp", "observe.exe", ["-lntdll"])):
        meta[compiler] = sp.check_output([compiler, "-dumpfullversion"], text=True).strip()
        sp.run([compiler, "-O2", "-Wall", "-Wextra", "-Werror", "-static",
                ROOT/source, "-o", name, *libs], cwd=build, env=env, check=True)
        meta["binaries"][name] = digest(build/name)
    save(base/"batch.json", meta)
    lock = benchmark_lock()
    try:
        for n in range(args.rounds):
            for index, case in enumerate(PLANS):
                if args.doctor and case != "retained":
                    continue
                k = (index+n) % len(MODES)
                for mode in (("history",) if args.doctor else MODES[k:]+MODES[:k]):
                    label = f"{n+1}-{case}-{mode}"
                    print(label, flush=True)
                    trial(base/label, case, mode, build)
                    meta["trials"].append(label)
                    save(base/"batch.json", meta)
    finally:
        K.CloseHandle(lock)
    save(base/"manifest.json", {str(f.relative_to(base)): digest(f) for f in base.rglob("*.json")})
    print(stamp)


if __name__ == "__main__":
    main()
