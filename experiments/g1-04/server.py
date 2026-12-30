"""A quiet Python fixture. Control uses its parent-owned stdin, never a port."""
import json
import os
import secrets
import sys

instance = secrets.token_hex(16)
entry = os.path.realpath(__file__)
loaded = "FIXTURE_REVISION"
for line in sys.stdin.buffer:
    request = json.loads(line)
    if "move" in request:
        os.chdir(request["move"])
    print(json.dumps(dict(pid=os.getpid(), id=instance, exe=sys.executable,
                          cwd=os.getcwd(), entry=entry, loaded=loaded,
                          challenge=request["challenge"])), flush=True)
