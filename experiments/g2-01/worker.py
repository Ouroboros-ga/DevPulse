"""Finite single-threaded stimulus. No command lines, paths or environment in evidence."""
import ctypes as c
import json
import sys
import tempfile
import time

k = c.windll.kernel32
k.VirtualAlloc.restype = c.c_void_p
size = 16 << 20
marks = {}
start = time.perf_counter_ns()


def mark(name):
    marks[name] = time.perf_counter_ns()


def until(seconds):
    time.sleep(max(0, seconds-(time.perf_counter_ns()-start)/1e9))


def allocate():
    p = k.VirtualAlloc(None, size, 0x3000, 4)
    if not p:
        raise c.WinError()
    return c.c_void_p(p)


def release(p):
    if not k.VirtualFree(p, 0, 0x8000):
        raise c.WinError()


mark("idle")
until(2.2)
ptr = allocate()
mark("commit")
until(4.6)
c.memset(ptr, 1, size)
mark("touch")
until(5)
block = b"w" * 65536
with tempfile.TemporaryFile(dir=".", buffering=0) as f:
    for _ in range(32):
        assert f.write(block) == len(block)
    f.seek(0)
    for _ in range(32):
        assert f.read(len(block)) == block
mark("io")
while time.perf_counter_ns() < start + 7_000_000_000:
    stop = time.perf_counter_ns()+5_000_000
    while time.perf_counter_ns() < stop:
        pass
    time.sleep(.015)
mark("worked")
until(7.15)
release(ptr)
mark("release")
until(8.3)
ptr = allocate()
c.memset(ptr, 2, size)
mark("pulse")
time.sleep(.18)
release(ptr)
mark("recover")
until(11.45)
mark("done")
print(json.dumps(marks))
