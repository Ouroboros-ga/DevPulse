"""Add a deny ACE only to a still-held, freshly launched fixture. Never modify a filesystem ACL."""
import ctypes as c
from contextlib import contextmanager
from ctypes import wintypes as w

ADV = c.WinDLL("advapi32", use_last_error=True)
KERNEL = c.WinDLL("kernel32", use_last_error=True)
KERNEL.OpenProcess.restype = w.HANDLE
KERNEL.CloseHandle.argtypes = (w.HANDLE,)
KERNEL.LocalFree.argtypes = (w.LPVOID,)
SE_KERNEL_OBJECT = 6
DACL_SECURITY_INFORMATION = 4
DENY_ACCESS = 3


class Trustee(c.Structure):
    _fields_ = [("multiple", w.LPVOID), ("operation", w.DWORD), ("form", w.DWORD),
                ("kind", w.DWORD), ("sid", w.LPVOID)]


class ExplicitAccess(c.Structure):
    _fields_ = [("permissions", w.DWORD), ("mode", w.DWORD), ("inheritance", w.DWORD),
                ("trustee", Trustee)]


def check(rc):
    if rc:
        raise c.WinError(rc)


def token_facts():
    """Query the controller's own token. Never request adjustment privileges."""
    token = w.HANDLE()
    if not ADV.OpenProcessToken(w.HANDLE(-1), 8, c.byref(token)):
        raise c.WinError(c.get_last_error())
    try:
        elevation, length = w.DWORD(), w.DWORD()
        label = c.create_string_buffer(256)
        for code, data in ((20, elevation), (25, label)):
            if not ADV.GetTokenInformation(token, code, c.byref(data), c.sizeof(data), c.byref(length)):
                raise c.WinError(c.get_last_error())
        sid = w.LPVOID.from_buffer(label)
        ADV.GetSidSubAuthority.restype = c.POINTER(w.DWORD)
        rid = ADV.GetSidSubAuthority(sid, 0).contents.value
        return dict(token_elevated=bool(elevation.value), integrity_rid=rid)
    finally:
        KERNEL.CloseHandle(token)


def try_open(proc, rights):
    handle = KERNEL.OpenProcess(rights, False, proc.pid)
    if not handle:
        return c.get_last_error()
    KERNEL.CloseHandle(handle)
    return 0


def restrict_child(proc, rights):
    if proc.poll() is not None or rights not in (0x10, 0x1010):
        raise ValueError("expected a live owned fixture")
    before = try_open(proc, rights)
    handle = w.HANDLE(int(proc._handle))
    world = c.create_string_buffer(68)
    size = w.DWORD(len(world))
    if not ADV.CreateWellKnownSid(1, None, world, c.byref(size)):
        raise c.WinError(c.get_last_error())
    # Deny the requested read rights without adding any allow ACEs. The DACL
    # disappears with this one kernel object. Original launch handle remains usable.
    entry = ExplicitAccess(rights, DENY_ACCESS, 0, Trustee(None, 0, 0, 5, c.addressof(world)))
    original, descriptor, new = w.LPVOID(), w.LPVOID(), w.LPVOID()
    check(ADV.GetSecurityInfo(handle, SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION,
                              None, None, c.byref(original), None, c.byref(descriptor)))
    try:
        if not original.value:
            raise ValueError("refusing a null DACL")
        check(ADV.SetEntriesInAclW(1, c.byref(entry), original, c.byref(new)))
        check(ADV.SetSecurityInfo(handle, SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION,
                                  None, None, new, None))
    finally:
        KERNEL.LocalFree(new)
        KERNEL.LocalFree(descriptor)
    return dict(pid=proc.pid, rights=rights, before=before, after=try_open(proc, rights),
                limited=try_open(proc, 0x1000), read=try_open(proc, 0x10))


@contextmanager
def exclusive_head(path, root, result):
    if path.resolve() != path or not path.is_relative_to(root) or path.name != "HEAD":
        raise ValueError("unsafe fixture metadata")
    opener = KERNEL.CreateFileW
    opener.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    opener.restype = w.HANDLE
    handle = opener(str(path), 0x80000000, 0, None, 3, 0, None)  # OPEN_EXISTING, read only
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    def read_error():
        second = opener(str(path), 0x80000000, 7, None, 3, 0, None)
        if second == w.HANDLE(-1).value:
            return c.get_last_error()
        KERNEL.CloseHandle(second)
        return 0

    try:
        result.append(read_error())
        if result != [32]:
            raise ValueError("missing sharing violation")
        yield
    finally:
        check(0 if KERNEL.CloseHandle(handle) else c.get_last_error())
        result.append(read_error())
        check(result[-1])
