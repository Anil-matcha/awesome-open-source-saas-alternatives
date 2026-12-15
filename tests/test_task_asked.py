"""#94: a run that ends by asking the user is not reported as a failure."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from openskydive.brain import RunResult
from openskydive.config import Config
from openskydive.server.session import Session


def test_asked_is_noted_not_an_error():
    async def run():
        session = Session(Config())
        session.emit = AsyncMock()
        task = session.tasks.add("continue", activate=True)
        session.current = task.id

        async def asks(_):
            return RunResult("asked", summary="What would you like me to continue?", turns=1)

        try:
            await session.plan(SimpleNamespace(run=asks, cfg=SimpleNamespace(guide=False), said=[]), task)
            assert not [c for c in session.emit.await_args_list if c.args == ("error",)]
            assert session.tasks.notes(task.id) == ["What would you like me to continue?"]
            assert session.describe(session.tasks.get(task.id))["state"] != "stopped"
        finally:
            await session.close()

    asyncio.run(run())
