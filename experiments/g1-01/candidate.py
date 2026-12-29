"""On-demand Windows experiment. Only inputs are two loopback TCP port numbers."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / ".local" / "deps"))
import psutil


def lookup(port, listeners):
    owners = {c.pid for c in listeners if c.laddr.port == port}
    if len(owners) != 1 or not all(owners):
        return dict(port=port, verdict="unknown", reason="ambiguous")
    try:
        proc = psutil.Process(owners.pop())
        created = round(proc.create_time() * 1000)
        exe, cwd = proc.exe(), Path(proc.cwd())
        # Within this scenario both services run below a linked worktree.
        root = next((p for p in (cwd, *cwd.parents) if (p / ".git").is_file()), None)
        if not root or not proc.is_running():
            return dict(port=port, verdict="unknown", reason="unresolved")
        return dict(port=port, address="127.0.0.1", protocol="tcp4", verdict="confirmed",
                    pid=proc.pid, created_ms=created, exe=exe, cwd=str(cwd), worktree=str(root))
    except (OSError, psutil.Error):
        return dict(port=port, verdict="unknown", reason="unavailable")


if __name__ == "__main__":
    ports = [int(arg) for arg in sys.argv[1:]]
    listeners = [c for c in psutil.net_connections(kind="tcp4")
                 if c.status == psutil.CONN_LISTEN and c.laddr.ip == "127.0.0.1"
                 and c.laddr.port in ports]
    print(json.dumps([lookup(port, listeners) for port in ports]))
