"""Two owner-table reads around pinned process identities. No network requests."""
import argparse
import ctypes as c
import ipaddress
import json
import socket
import struct
import time
from collections import defaultdict
from contextlib import ExitStack

ip = c.WinDLL("iphlpapi")
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.restype = c.c_void_p
kernel.OpenProcess.argtypes = (c.c_uint, c.c_int, c.c_uint)
kernel.CloseHandle.argtypes = (c.c_void_p,)
kernel.WaitForSingleObject.argtypes = (c.c_void_p, c.c_uint)
kernel.GetProcessTimes.argtypes = (c.c_void_p,) + (c.POINTER(c.c_uint64),) * 4
LAYOUTS = {"tcp4": "<I4sIIII", "udp4": "<4sII",
           "tcp6": "<16sII16sIIII", "udp6": "<16sIII"}


def owners(kind):
    tcp, v6 = kind.startswith("tcp"), kind.endswith("6")
    fetch = ip.GetExtendedTcpTable if tcp else ip.GetExtendedUdpTable
    size = c.c_uint()
    for _ in range(5):
        if size.value > 64 * 1024 * 1024:
            raise OSError("unexpected table length")
        raw = c.create_string_buffer(size.value)
        code = fetch(raw, c.byref(size), False, 23 if v6 else 2, 3 if tcp else 1, 0)
        if code == 122:
            continue
        if code:
            raise OSError(code, "table unavailable")
        fmt = struct.Struct(LAYOUTS[kind])
        count, = struct.unpack_from("<I", raw)
        if 4 + count * fmt.size > len(raw):
            raise OSError("short table")
        for i in range(count):
            fields = fmt.unpack_from(raw, 4 + i * fmt.size)
            if tcp and fields[-2 if v6 else 0] != 2:
                continue
            if v6:
                addr, scope, port = fields[:3]
                scope = socket.ntohl(scope)
            else:
                addr, port = fields[int(tcp):int(tcp) + 2]
                scope = 0
            yield (kind, str(ipaddress.ip_address(addr)) + (f"%{scope}" if scope else ""),
                   socket.ntohs(port & 65535)), fields[-1]
        return
    raise OSError("unstable table")


def read(kinds, ports, address):
    table, missing = defaultdict(set), []
    for kind in kinds:
        try:
            for key, pid in owners(kind):
                if (not ports or key[2] in ports) and (not address or key[1] == address):
                    table[key].add(pid)
        except OSError:
            missing.append(kind)
    return table, missing


def live(handle):
    return bool(handle) and kernel.WaitForSingleObject(handle, 0) == 258


def identity(pid, stack):
    h = kernel.OpenProcess(0x101000, False, pid) if pid else None
    if not h:
        return None, None
    stack.callback(kernel.CloseHandle, h)
    times = [c.c_uint64() for _ in range(4)]
    if live(h) and kernel.GetProcessTimes(h, *map(c.byref, times)):
        return h, times[0].value
    return h, None


def snapshot(ports=(), kinds=tuple(LAYOUTS), address=None, enrich=None):
    begin = time.time_ns()
    first, errors = read(kinds, ports, address)
    with ExitStack() as pins:
        handles = {pid: identity(pid, pins) for group in first.values() for pid in group}
        details = {}
        if enrich:
            for pid, (h, stamp) in handles.items():
                if stamp and live(h):
                    details[pid] = enrich(pid, stamp)
        last, more = read(kinds, ports, address)
        errors = sorted(set(errors + more))
        rows, instances = [], {}
        for key in sorted(first.keys() | last.keys()):
            kind, addr, port = key
            ids = first[key] | last[key]
            status = "confirmed"
            if first[key] != last[key]:
                status = "changed"
            elif len(ids) != 1:
                status = "ambiguous"
            refs = []
            for pid in sorted(ids):
                h, stamp = handles.get(pid, (None, None))
                if kind in errors or status == "changed" or not stamp or not live(h):
                    continue
                ref = f"{pid}@{stamp}"
                refs.append(ref)
                instances[ref] = dict(pid=pid, created_ft=stamp, **details.get(pid, {}))
            if kind in errors or (not refs and status == "confirmed"):
                status = "unknown"
            rows.append(dict(kind=kind, address=addr, port=port, refs=refs, status=status,
                             role="listen" if kind.startswith("tcp") else "bound"))
    return dict(start_ns=begin, end_ns=time.time_ns(), unavailable=errors,
                rows=rows, instances=instances, instance_count=len(instances))


def history(samples, kind, address, port):
    """Points of observation only. Never fill an interval from a later sample."""
    for sample in samples:
        row = next((r for r in sample["rows"] if (r["kind"], r["address"], r["port"])
                    == (kind, address, port)), None)
        yield dict(at_ns=sample["end_ns"], status=row["status"] if row else
                   "unknown" if kind in sample["unavailable"] else "not_observed",
                   refs=row["refs"] if row else [])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ports", nargs="+", type=int)
    p.add_argument("--kind", choices=LAYOUTS)
    p.add_argument("--address", type=lambda s: str(ipaddress.ip_address(s)))
    p.add_argument("--history", type=argparse.FileType("r", encoding="utf-8"))
    p.add_argument("--samples", type=int, default=1)
    args = p.parse_args()
    if not all(1 <= n <= 65535 for n in args.ports) or not 1 <= args.samples <= 200:
        p.error("invalid port or sample count")
    if args.history:
        if not args.kind or not args.address or len(args.ports) != 1:
            p.error("history requires one exact endpoint")
        print(json.dumps(list(history(map(json.loads, args.history), args.kind,
                                      args.address, args.ports[0]))))
    else:
        for i in range(args.samples):
            if i:
                time.sleep(.02)
            print(json.dumps(snapshot(args.ports, [args.kind] if args.kind else tuple(LAYOUTS),
                                      args.address)), flush=True)
