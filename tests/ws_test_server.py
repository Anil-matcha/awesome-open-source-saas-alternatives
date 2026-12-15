"""Cross-platform WebSocket test transport.

POSIX tests use real unix sockets under /tmp (short paths, as before).
Windows has no asyncio unix-server support, so there the tests bind an
ephemeral 127.0.0.1 TCP port instead, keeping the requested ws:// path.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit

from websockets.asyncio.client import connect, unix_connect
from websockets.asyncio.server import serve, unix_serve


def socket_dir() -> TemporaryDirectory:
    """A temporary directory for test sockets: /tmp on POSIX keeps paths short."""
    return TemporaryDirectory(dir=None if sys.platform == "win32" else "/tmp")


@asynccontextmanager
async def ws_endpoint(handler, path):
    """Serve `handler` and yield a connect(uri) factory."""
    if sys.platform != "win32":
        async with unix_serve(handler, str(path)):
            yield lambda uri: unix_connect(str(path), uri=uri)
        return

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]

        def connect_to(uri: str):
            parts = urlsplit(uri)
            return connect(
                urlunsplit((parts.scheme, f"127.0.0.1:{port}", parts.path, parts.query, parts.fragment)), proxy=None
            )

        yield connect_to


@asynccontextmanager
async def ws_connection(handler, path, uri="ws://localhost/v1/session"):
    """Serve `handler` and yield one connected client websocket."""
    async with ws_endpoint(handler, path) as connect_to:
        async with connect_to(uri) as ws:
            yield ws
