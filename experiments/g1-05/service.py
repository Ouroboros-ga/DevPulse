"""Controlled loopback fixture."""
import base64
import json
import os
import secrets
import socket
import sys
import threading
import time

token = secrets.token_hex(12)
sockets = {}


def echo(s, udp):
    while True:
        try:
            if udp:
                body, addr = s.recvfrom(64)
                s.sendto(token.encode() + body, addr)
            else:
                with s.accept()[0] as conn:
                    conn.settimeout(1)
                    conn.sendall(token.encode() + conn.recv(64))
        except socket.timeout:
            continue
        except OSError:
            return


def command(op, key="", kind="tcp4", address="127.0.0.1", port=0, share=None, worker=None):
    if op == "hello":
        return dict(pid=os.getpid(), token=token, cwd=os.getcwd(),
                    entry=os.path.abspath(__file__), image=sys.executable)
    if op == "move":
        os.chdir(key)
        return dict(cwd=os.getcwd())
    if op == "release":
        sockets.pop(key).close()
        return dict(released_ns=time.time_ns())
    if op == "share":
        return dict(data=base64.b64encode(sockets[key].share(worker)).decode())
    assert op == "bind" and address in ("127.0.0.1", "127.0.0.2", "::1")
    udp = kind.startswith("udp")
    if share:
        s = socket.fromshare(base64.b64decode(share))
    else:
        s = socket.socket(socket.AF_INET6 if kind.endswith("6") else socket.AF_INET,
                          socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((address, port))
        if not udp:
            s.listen()
    stamp = time.time_ns()
    sockets[key] = s
    s.settimeout(.1)
    if worker != "defer":
        threading.Thread(target=echo, args=(s, udp), daemon=True).start()
    addr, actual = s.getsockname()[:2]
    return dict(address=addr, port=actual, kind=("udp" if s.type == 2 else "tcp")
                + ("6" if s.family == socket.AF_INET6 else "4"), bound_ns=stamp)


for line in sys.stdin:
    try:
        print(json.dumps(command(**json.loads(line))), flush=True)
    except OSError as e:
        print(json.dumps(dict(error=e.winerror or e.errno)), flush=True)
for s in sockets.values():
    s.close()
