"""Disposable HTTP fixture. Losing the controller's private pipe ends the service."""
from http.server import BaseHTTPRequestHandler
import json
import os
import secrets
import socket
from socketserver import TCPServer
import sys
import threading


class Loopback(TCPServer):
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(1)
        return conn, peer


class Identity(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if not self.path.startswith("/id/"):
            self.send_error(404)
            return
        body = json.dumps(dict(id=marker, challenge=self.path[4:])).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    marker = secrets.token_hex(16)
    with Loopback(("127.0.0.1", 0), Identity) as server:
        address, port = server.socket.getsockname()
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        print(json.dumps(dict(pid=os.getpid(), exe=sys.executable, cwd=os.getcwd(),
                              address=address, port=port, protocol="tcp4",
                              service_id=marker)), flush=True)
        sys.stdin.buffer.read(1)
        server.shutdown()
