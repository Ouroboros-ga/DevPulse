"""G2-01 Windows x64. Public input only. One self-contained JSON frame per line."""
import argparse
import ctypes as C
import json
import struct
import sys
from time import perf_counter_ns as clock, sleep

K = C.WinDLL("kernel32", use_last_error=True)
H = C.c_void_p
U = C.c_ulonglong
K.OpenProcess.restype = H
NT = C.windll.ntdll.NtQuerySystemInformation
COLUMNS = ("pid created_ft first_ns age_ms exit_watch cpu_100ns ws_B private_B "
           "read_B write_B state from_ns cpu_pct read_delta_B write_delta_B "
           "read_Bps write_Bps").split()
EMPTY = (None,) * 6


def query(kind, size):
    while size <= 128 << 20:
        buf = C.create_string_buffer(size)
        used = C.c_ulong()
        code = NT(kind, buf, size, C.byref(used))
        if code == 0 and 0 < used.value <= size:
            return buf, used.value
        if code != -1073741820:  # STATUS_INFO_LENGTH_MISMATCH
            raise OSError(code)
        size = max(2 * size, used.value + 65536)
    raise MemoryError()


def table(discovery):
    buf, end = query(5, 2 << 20)
    offset, rows = 0, {}
    while True:
        if offset + 256 > end:
            raise ValueError("short process record")
        step, = struct.unpack_from("<I", buf, offset)
        birth, user, kernel = struct.unpack_from("<QQQ", buf, offset + 32)
        pid, = struct.unpack_from("<Q", buf, offset + 80)
        key = pid, birth
        if key in rows or pid > 0xffffffff:
            raise ValueError("ambiguous process table")
        if discovery:
            rows[key] = None
        else:
            ws, private, read, write = struct.unpack_from("<Q48xQ24xQQ", buf, offset + 144)
            rows[key] = user + kernel, ws, private, read, write
        if not step:
            return rows
        if step < 256:
            raise ValueError("bad process stride")
        offset += step


def machine():
    idle, kernel, user = U(), U(), U()
    info = (U * 14)()
    if not (K.GetSystemTimes(C.byref(idle), C.byref(kernel), C.byref(user))
            and K.K32GetPerformanceInfo(info, C.sizeof(info))):
        raise C.WinError()
    buf, size = query(2, 4096)
    if size < 24:
        raise ValueError("short performance record")
    read, write = struct.unpack_from("<QQ", buf, 8)
    total = kernel.value + user.value
    return dict(total_100ns=total, busy_100ns=total - idle.value,
                available_B=info[5]*info[10], physical_B=info[4]*info[10],
                commit_B=info[1]*info[10], commit_limit_B=info[2]*info[10],
                read_B=read, write_B=write, uptime_ms=K.GetTickCount64())


def watch(key):
    pid, birth = key
    h = K.OpenProcess(0x101000, False, pid)  # limited query + synchronize
    if not h:
        return None, "denied" if C.get_last_error() == 5 else "unavailable"
    handle = H(h)
    if times(handle)[0] == birth:
        return handle, "verified"
    K.CloseHandle(handle)
    return None, "conflict"


def times(h):
    a, b, c, d = U(), U(), U(), U()
    if K.GetProcessTimes(h, C.byref(a), C.byref(b), C.byref(c), C.byref(d)):
        return a.value, b.value
    return None, None


def departed(key, handle):
    if handle and K.WaitForSingleObject(handle, 0) == 0:
        birth, end = times(handle)
        if birth == key[1] and end and end >= birth:
            return str(end)
    return None


def delta(prev, cur, gap, cores):
    if gap or not prev or not cur:
        return (gap or ("first" if cur else "unavailable"), *EMPTY)
    # monotonic ns, CPU, read, write, optional system capacity
    dt, cpu, read, write, capacity = (x-y for x, y in zip(cur, prev))
    denom = capacity if cores is None else dt * cores / 100
    if dt <= 0 or denom <= 0 or min(cpu, read, write) < 0:
        return ("rollback", *EMPTY)
    return ("ok", prev[0], round(100*cpu/denom, 6), read, write,
            round(read*1e9/dt, 3), round(write*1e9/dt, 3))


def discontinuity(now, last, ms, paused):
    if paused:
        return "paused"
    if last is not None and (now <= last or now-last > ms*1_500_000):
        return "gap"
    return None


class Stream:
    def __init__(self, ms, discovery):
        self.ms, self.discovery = ms, discovery
        self.cores = K.GetActiveProcessorCount(0xffff)
        if C.sizeof(H) != 8 or not 0 < self.cores <= 64 or K.GetActiveProcessorGroupCount() != 1:
            raise RuntimeError("requires Windows x64 single processor group")
        K.GetTickCount64.restype = U
        self.active = {}
        self.last = self.system = None

    def close(self):
        for _, h, _, _ in self.active.values():
            if h:
                K.CloseHandle(h)
        self.active.clear()

    def frame(self, seq, paused=False):
        start = clock()
        data = table(self.discovery)
        host = None if self.discovery else machine()
        ft = U()
        K.GetSystemTimePreciseAsFileTime(C.byref(ft))
        end = clock()
        now = (start+end)//2
        gap = discontinuity(now, self.last, self.ms, paused)
        gone, rows = [], []
        for key in self.active.keys() - data.keys():
            first, handle, _, _ = self.active.pop(key)
            exit_ft = departed(key, handle)
            if handle:
                K.CloseHandle(handle)
            gone.append([key[0], str(key[1]), first, self.last, exit_ft,
                         "exited" if exit_ft else "lost"])
        for key, counters in data.items():
            pid, created = key
            if not pid or not created:
                rows.append([pid, None, None, None, "no_key", *([None]*5), "no_key", *EMPTY])
                continue
            if key not in self.active:
                h, status = watch(key)
                self.active[key] = now, h, status, None
            first, handle, status, prev = self.active[key]
            age = (ft.value-created)/10000 if ft.value >= created else None
            row = [pid, str(created), first, age, status]
            if counters is None:
                row.extend([None]*5 + ["discovery", *EMPTY])
            else:
                cpu, ws, private, read, write = counters
                cur = now, cpu, read, write, 0
                row.extend((*counters, *delta(prev, cur, gap, self.cores)))
                self.active[key] = first, handle, status, cur
            rows.append(row)
        if host:
            cur = (now, host["busy_100ns"], host["read_B"], host["write_B"], host["total_100ns"])
            result = delta(self.system, cur, gap, None)
            if result[0] == "ok" and result[2] > 100:
                result = ("inconsistent", *EMPTY)
            host.update(zip(COLUMNS[10:], result))
            self.system = cur
        self.last = now
        return dict(version="g2.1", units="FILETIME decimal 100ns UTC; QPC ns; B; B/s; % machine",
                    seq=seq, interval_ms=self.ms, cores=self.cores, start_ns=start,
                    at_ns=now, end_ns=end, wall_ft=str(ft.value), gap=gap, system=host,
                    columns=COLUMNS, rows=rows, gone=gone,
                    gone_columns="pid created_ft first_ns last_ns exit_ft state".split(),
                    ready_ns=clock())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ms", type=int, choices=[500, 1000, 2000], default=1000)
    p.add_argument("--count", type=int, default=3)
    p.add_argument("--discover", action="store_true")
    p.add_argument("--pause-after", type=int)
    args = p.parse_args()
    if args.count < 1:
        p.error("count must be positive")
    stream = Stream(args.ms, args.discover)
    try:
        due = clock()
        for i in range(args.count):
            paused = i > 0 and args.pause_after == i
            if paused:
                due += 2_000_000_000
            sleep(max(0, (due-clock())/1e9))
            try:
                frame = stream.frame(i, paused)
            except (OSError, ValueError, MemoryError):
                stream.close()
                stream.last = stream.system = None
                frame = dict(version="g2.1", seq=i, gap="query_failed", at_ns=clock())
            print(json.dumps(frame, separators=(",", ":"), allow_nan=False), flush=True)
            due += args.ms * 1_000_000
            if due < clock():
                due = clock() + args.ms * 1_000_000
    finally:
        stream.close()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        sys.exit(1)
