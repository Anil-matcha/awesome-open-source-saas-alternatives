"""Talk to a running brain's owner-only control socket (stdlib only).

    python3 app/scripts/brain_ctl.py act 'click 1036 653' 'type "Jev"'
    python3 app/scripts/brain_ctl.py tasks
    python3 app/scripts/brain_ctl.py run_task "type Jev in the search field and press Search"

This is the same channel the MCP server uses (~/.openskydive/control-<port>.sock).
"""

import json
import os
import socket
import sys
from pathlib import Path


def call(op, **args):
    port = int(os.getenv("OPENSKYDIVE_PORT", "8765"))
    path = Path.home() / ".openskydive" / f"control-{port}.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(float(os.getenv("OPENSKYDIVE_CTL_TIMEOUT", "120")))
        s.connect(str(path))
        s.sendall(json.dumps({"op": op, **args}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf or b"{}")


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    op, rest = argv[0], argv[1:]
    if op == "act":
        out = call("act", lines=rest)
    elif op == "run_task":
        out = call("run_task", text=" ".join(rest))
    elif op == "task_status":
        out = call("task_status", id=int(rest[0]))
    else:
        out = call(op)
    if isinstance(out.get("value"), dict):
        out["value"].pop("jpeg", None)
    print(json.dumps(out, indent=1, default=str)[:4000])
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
