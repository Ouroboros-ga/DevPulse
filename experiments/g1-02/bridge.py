"""Temporary local byte pipe. Only the fixed native observer can request UAC."""
import ctypes as c
from ctypes import wintypes as w
import os
import secrets
import subprocess
import time

kernel = c.WinDLL("kernel32", use_last_error=True)
shell = c.WinDLL("shell32", use_last_error=True)


class Execute(c.Structure):
    _fields_ = [("size", w.DWORD), ("mask", w.DWORD), ("hwnd", w.HWND), ("verb", w.LPCWSTR),
                ("file", w.LPCWSTR), ("params", w.LPCWSTR), ("directory", w.LPCWSTR),
                ("show", c.c_int), ("instance", w.HANDLE), ("idlist", w.LPVOID),
                ("class_name", w.LPCWSTR), ("class_key", w.HKEY), ("hotkey", w.DWORD),
                ("icon", w.HANDLE), ("process", w.HANDLE)]


def checked(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


class Bridge:
    def __init__(self, exe, consent):
        self.exe = exe.resolve(strict=True)
        self.consent = consent
        self.exit_code = self.pipe = self.handle = self.child = None
        self.buffer = b""

    def __enter__(self):
        token = secrets.token_hex(16)
        name = "\\\\.\\pipe\\DevPulse-G102-" + token
        kernel.CreateNamedPipeW.restype = w.HANDLE
        # Duplex, first pipe instance, reject remote clients; default token DACL.
        pipe = kernel.CreateNamedPipeW(name, 3 | 0x80000, 8, 1, 65536, 1024 * 1024, 0, None)
        checked(pipe != w.HANDLE(-1).value)
        self.pipe = w.HANDLE(pipe)
        try:
            if self.consent:
                info = Execute(size=c.sizeof(Execute), mask=0x40 | 0x100 | 0x400,
                               verb="runas", file=str(self.exe), params="--channel " + token,
                               directory=os.path.join(os.environ["SystemRoot"], "System32"), show=0)
                checked(shell.ShellExecuteExW(c.byref(info)))
                self.handle = w.HANDLE(info.process)
            else:
                self.child = subprocess.Popen([str(self.exe), "--channel", token],
                                              creationflags=subprocess.CREATE_NO_WINDOW)
                self.handle = w.HANDLE(int(self.child._handle))
            self.pid = kernel.GetProcessId(self.handle)
            checked(self.pid)
            peer = w.DWORD()
            deadline = time.monotonic() + 10
            while not kernel.GetNamedPipeClientProcessId(self.pipe, c.byref(peer)) or not peer.value:
                if time.monotonic() >= deadline or kernel.WaitForSingleObject(self.handle, 10) == 0:
                    raise RuntimeError("helper unavailable")
            if self.pid != peer.value:
                raise RuntimeError("unexpected pipe client")
            return self
        except BaseException:
            self.disconnect()
            raise

    def send(self, data):
        size = w.DWORD()
        checked(kernel.WriteFile(self.pipe, data, len(data), c.byref(size), None))
        if size.value != len(data):
            raise RuntimeError("short control write")

    def read(self):
        deadline = time.monotonic() + 12
        while b"\n" not in self.buffer:
            if time.monotonic() > deadline or len(self.buffer) > 65536:
                raise TimeoutError("helper response missing")
            size = w.DWORD()
            checked(kernel.PeekNamedPipe(self.pipe, None, 0, None, c.byref(size), None))
            if not size.value:
                time.sleep(0.005)
                continue
            data = c.create_string_buffer(min(size.value, 65536))
            checked(kernel.ReadFile(self.pipe, data, len(data), c.byref(size), None))
            self.buffer += data.raw[:size.value]
        line, self.buffer = self.buffer.split(b"\n", 1)
        return line + b"\n"

    def disconnect(self):
        if self.pipe:
            kernel.CloseHandle(self.pipe)
            self.pipe = None
        if self.handle:
            try:
                if kernel.WaitForSingleObject(self.handle, 15000) != 0:
                    raise TimeoutError("helper exit unverified")
                code = w.DWORD()
                checked(kernel.GetExitCodeProcess(self.handle, c.byref(code)))
                self.exit_code = code.value
            finally:
                if self.child:
                    self.child.poll()
                else:
                    kernel.CloseHandle(self.handle)
                self.handle = None

    def __exit__(self, exc_type, exc, tb):
        try:
            if not exc_type:
                self.send(b"Q")
                kernel.WaitForSingleObject(self.handle, 3000)
        finally:
            self.disconnect()
        if self.exit_code != 0:
            raise RuntimeError("helper failed")
