"""Synthetic source. One host, complete snapshots, no live data."""
import csv
from pathlib import Path
import sys
import re

def redact(value):
    return re.sub(r"(?i)(token|password|api_key)=[^\\ ]+", "[已过滤]", value)


FIELDS = "tick pid created name cpu10 mib port tree evidence".split()
EPOCH = 134110080000000000


def rows(n, t):
    for i in range(n):
        # A replacement, a gap, a new listener and subsequent turnover.
        pid = 4000 + i + (5000 if i == 3 and t >= 3 else 0)
        birth = 0
        if i == 1 and t >= 5:
            birth = 5
        if i == 3 and t >= 3:
            birth = 3
        if i > 10 and t >= 8:
            turn = t - ((t - i) % 23)
            birth = turn if turn >= 8 else 0
        created = EPOCH + (birth * 10000000 if birth else -600000000) + i
        name = ("node.exe", "node.exe", "python.exe", "开发工具.exe")[i % 4]
        evidence = ("确定", "共享", "未知", "候选", "冲突")[i % 5]
        tree = "D:\\开发\\" + ("蓝鲸" if i % 2 == 0 else "星河")
        if i == 0:
            tree += "\\工作目录" * 55 + "\\终点"
        if i == 1 and birth:
            tree = "D:\\新实例"
        if evidence == "未知":
            tree = "-"
        if evidence in ("共享", "冲突"):
            tree += " | D:\\公共"
        cpu = (i * 19 + t * (i % 11 + 7)) % 997
        mib = (i * 37 + t * (i % 13 + 11)) % 4093 + 1
        if i == 7:
            tree = redact(tree + "\\token=" + "G3" + "Sensitive13")
            if not tree.endswith("[已过滤]"):
                raise ValueError("redaction failed")
        yield [t, pid, created, name, cpu, mib, 8106+i, tree, evidence]


def write(path, n, ticks):
    with Path(path).open("x", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(FIELDS)
        for t in range(ticks):
            w.writerows(rows(n, t))


if __name__ == "__main__":
    write(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
