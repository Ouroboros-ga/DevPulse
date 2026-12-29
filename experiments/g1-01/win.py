"""Read-only controller measurements, independent of the candidate."""
import ctypes as c
import socket
import struct

kernel = c.WinDLL("kernel32", use_last_error=True)
tcp_table = c.WinDLL("iphlpapi").GetTcpTable
EPOCH = 116444736000000000   # FILETIME ticks at 1970-01-01 UTC


def handle(process):
    # -1 is the current process pseudo-handle. All others come from Popen.
    return c.c_void_p(-1 if process is None else int(process._handle))


def times(process):
    created, exited, system, user = (c.c_uint64() for _ in range(4))
    # CPython keeps the original process handle even after wait(). Never reopen by PID.
    if not kernel.GetProcessTimes(handle(process), c.byref(created),
                                  c.byref(exited), c.byref(system), c.byref(user)):
        raise c.WinError(c.get_last_error())
    ended = process is not None and process.returncode is not None
    return dict(created_ft=created.value, exited_ft=exited.value if ended else None,
                cpu_ms=(system.value + user.value) / 10000)


def counters(processes):
    cpu, written = 0, 0
    for p in processes:
        cpu += times(p)["cpu_ms"]
        io = (c.c_uint64 * 6)()  # IO_COUNTERS, WriteTransferCount is the fifth field
        if not kernel.GetProcessIoCounters(handle(p), io):
            raise c.WinError(c.get_last_error())
        written += io[4]
    return cpu, written


class Memory(c.Structure):
    _fields_ = [("size", c.c_ulong), ("page_faults", c.c_ulong),
                ("peak", c.c_size_t), ("rss", c.c_size_t), ("unused", c.c_size_t * 6)]


def memory(p):
    info = Memory()
    info.size = c.sizeof(info)
    if not kernel.K32GetProcessMemoryInfo(handle(p), c.byref(info), info.size):
        raise c.WinError(c.get_last_error())
    return info


def listeners(ports):
    """Keep only the requested IPv4 loopback/wildcard listeners, including any new owner."""
    size = c.c_ulong()
    for _ in range(4):
        buf = c.create_string_buffer(size.value)
        rc = tcp_table(buf, c.byref(size), False)
        if rc == 122:  # ERROR_INSUFFICIENT_BUFFER, table may grow during query
            continue
        if rc:
            raise c.WinError(rc)
        count, = struct.unpack_from("<I", buf)
        result = set()
        for i in range(count):
            # MIB_TCPROW has five DWORDs, local port in network order.
            state, address, port = struct.unpack_from("<I4sH", buf, 4 + 20 * i)
            port = socket.ntohs(port)
            if (state == 2 and port in ports and
                    socket.inet_ntoa(address) in ("127.0.0.1", "0.0.0.0")):
                result.add(port)
        return sorted(result)
    raise RuntimeError("unstable TCP table")
