"""A planned task that ends without `done` says why, in the overlay, in
History and in brain.log (#96)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openskydive.brain import RunResult
from openskydive.config import Config
from openskydive.server.session import Session, failure_message


def finish(result=None, raises=None, monkeypatch=None):
    async def run():
        session = Session(Config())
        session.emit = AsyncMock()
        task = session.tasks.add("open my mail", activate=True)
        session.current = task.id

        async def fake_run(_):
            if raises:
                raise raises
            return result

        try:
            await session.plan(SimpleNamespace(run=fake_run, cfg=SimpleNamespace(guide=False), said=[]), task)
            errors = [c.kwargs for c in session.emit.await_args_list if c.args == ("error",)]
            return errors, session.tasks.notes(task.id), session.describe(session.tasks.get(task.id))["state"]
        finally:
            await session.close()

    return asyncio.run(run())


def test_model_error_reaches_the_user_history_and_log(monkeypatch, capsys):
    fake_key = "-".join(["sk", "test", "0123456789abcdef"])  # joined at runtime: not a literal for secret scanners
    monkeypatch.setenv("OPENAI_API_KEY", fake_key)
    result = RunResult("error", error=f"HTTPStatusError: 401 Unauthorized for key {fake_key}")
    errors, notes, state = finish(result)
    message = "Task failed: HTTPStatusError: 401 Unauthorized for key [redacted]"
    assert errors == [{"code": "error", "message": message}]
    assert notes == [message]
    assert state == "stopped"
    err = capsys.readouterr().err
    assert "401 Unauthorized" in err and fake_key not in err


@pytest.mark.parametrize(
    "result, message",
    [
        (RunResult("max_turns", turns=6), "Stopped after 6 turns without finishing"),
        (RunResult("timeout"), "Task exceeded its time limit"),
        (
            RunResult("stuck", error="the same actions ran 3 turns in a row without finishing: click 746 519"),
            "Stopped: the same actions ran 3 turns in a row without finishing: click 746 519",
        ),
        (
            RunResult("unverified", summary="opened Mail", error="model said done but step_done p=0.20 < 0.5"),
            "Task ended without verification: model said done but step_done p=0.20 < 0.5",
        ),
    ],
)
def test_each_status_has_its_own_message(result, message):
    errors, notes, _ = finish(result)
    assert errors == [{"code": result.status, "message": message}]
    # An unverified run keeps the model's claim in History.
    assert notes == (["opened Mail"] if result.status == "unverified" else [message])


def test_unexpected_exception_is_named_not_hidden(capsys):
    errors, notes, state = finish(raises=ValueError("frame ring closed"))
    assert errors == [{"code": "task", "message": "Task failed: ValueError: frame ring closed"}]
    assert notes == ["Task failed: ValueError: frame ring closed"]
    assert state == "stopped"
    assert "frame ring closed" in capsys.readouterr().err


def test_done_is_not_an_error():
    errors, notes, _ = finish(RunResult("done", summary="opened Mail"))
    assert errors == [] and notes == ["opened Mail"]


def test_message_is_bounded():
    assert len(failure_message(RunResult("error", error="x" * 2000))) == 300
