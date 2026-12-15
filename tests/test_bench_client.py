"""A failed bench client start must not leak the log file or the child."""

import asyncio
from pathlib import Path

import pytest

from openskydive.bench_live import Bench
from openskydive.config import Config


class _Hub:
    sessions: set = set()


def test_client_up_closes_the_log_and_reaps_the_child_when_it_never_connects(tmp_path, monkeypatch):
    fake = tmp_path / "openskydive"
    fake.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    fake.chmod(0o755)
    bench = Bench(Config(), openskydive=fake, fixture=tmp_path, out_dir=tmp_path)
    bench.hub = _Hub()

    opened = []
    real_open = Path.open

    def tracking_open(self, *args, **kwargs):
        fh = real_open(self, *args, **kwargs)
        opened.append(fh)
        return fh

    monkeypatch.setattr(Path, "open", tracking_open)

    procs = []
    real_exec = asyncio.create_subprocess_exec

    async def tracking_exec(*args, **kwargs):
        proc = await real_exec(*args, **kwargs)
        procs.append(proc)
        return proc

    async def fast_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracking_exec)
    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    async def scenario():
        with pytest.raises(RuntimeError):
            await bench.client_up(tmp_path / "client.log")

    asyncio.run(scenario())
    assert opened and all(fh.closed for fh in opened)
    assert procs and procs[0].returncode is not None
