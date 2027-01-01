"""Start a GUI verifier on a fresh non-input desktop. Never switch desktops."""
import ctypes as c
from ctypes import wintypes as w
import subprocess
import sys
import uuid

u, k = c.WinDLL("user32", use_last_error=True), c.WinDLL("kernel32", use_last_error=True)
P = c.c_void_p
D = w.DWORD


class Startup(c.Structure):
    _fields_ = [("cb", D), ("reserved",P), ("desktop",w.LPWSTR), ("title",P),
                ("fields",D*8), ("show",w.WORD), ("count",w.WORD), ("handles",P*4)]


class Process(c.Structure):
    _fields_ = [("process",P), ("thread",P), ("pid",D), ("tid",D)]


def run(args):
    desktop = "DevPulse13_" + uuid.uuid4().hex
    u.CreateDesktopW.restype = P
    handle = u.CreateDesktopW(desktop, None, None, 0, 0x1ff, None)
    if not handle:
        raise c.WinError(c.get_last_error())
    pi, si = Process(), Startup()
    si.cb, si.desktop = c.sizeof(si), desktop
    cmd = c.create_unicode_buffer(subprocess.list2cmdline(args + [desktop]))
    try:
        if not k.CreateProcessW(None,cmd,None,None,False,0x08000000,None,None,c.byref(si),c.byref(pi)):
            raise c.WinError(c.get_last_error())
        k.CloseHandle(P(pi.thread))
        if k.WaitForSingleObject(P(pi.process), -1):
            raise c.WinError(c.get_last_error())
        result = D()
        if not k.GetExitCodeProcess(P(pi.process),c.byref(result)):
            raise c.WinError(c.get_last_error())
        return result.value
    finally:
        if pi.process:
            k.CloseHandle(P(pi.process))
        if not u.CloseDesktop(P(handle)):
            raise c.WinError(c.get_last_error())


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
