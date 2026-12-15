"""The real brain with the scripted fake model, for client tests.

Listens on a free loopback port, prints `PORT <n>`, and serves until stdin
closes. No model, no key, no network beyond 127.0.0.1; the task store is in
memory and nothing is written outside --data-dir.

    python clients/scripts/fake_brain.py --data-dir .scratch/fake-brain
"""

import argparse
import asyncio
import sys

from websockets.asyncio.server import serve

from openskydive.config import Config
from openskydive.server import Hub


async def main(args) -> None:
    cfg = Config(provider=args.provider, decider="fake", stt="fake:search", data_dir=args.data_dir)
    hub = Hub(cfg)
    async with serve(hub.websocket, "127.0.0.1", 0, max_size=8 << 20, origins=[None]) as server:
        port = server.sockets[0].getsockname()[1]
        print(f"PORT {port}", flush=True)
        await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", default="fake:demo")
    ap.add_argument("--data-dir", required=True)
    asyncio.run(main(ap.parse_args()))
