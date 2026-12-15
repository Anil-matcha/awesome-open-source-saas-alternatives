import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.exceptions import ConnectionClosedOK

from openskydive.config import Config
from openskydive.server.session import Session


def test_closing_a_disconnected_session_releases_resources_without_sending():
    async def run():
        socket = SimpleNamespace(send=AsyncMock(side_effect=ConnectionClosedOK(None, None)))
        session = Session(Config(), socket)
        live = SimpleNamespace(close=AsyncMock(), cancel_tools=Mock(), backend=SimpleNamespace(name="fake"))
        session.live = live
        session.capture = SimpleNamespace(stop=Mock())
        session.telemetry = SimpleNamespace(close=Mock())

        await session.close()

        live.close.assert_awaited_once()
        session.capture.stop.assert_called_once()
        session.telemetry.close.assert_called_once()
        socket.send.assert_not_awaited()

    asyncio.run(run())


def test_cleanup_finishes_even_when_the_backend_close_fails():
    async def run():
        session = Session(Config())
        session.live = SimpleNamespace(
            close=AsyncMock(side_effect=RuntimeError("close failed")),
            cancel_tools=Mock(),
        )
        session.capture = SimpleNamespace(stop=Mock())
        session.telemetry = SimpleNamespace(close=Mock())

        with pytest.raises(RuntimeError, match="close failed"):
            await session.close()

        session.capture.stop.assert_called_once()
        session.telemetry.close.assert_called_once()

    asyncio.run(run())
