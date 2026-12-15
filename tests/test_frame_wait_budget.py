import asyncio
from types import SimpleNamespace

from openskydive.capture import ring as ring_module
from openskydive.types import Frame


def test_frame_wait_uses_the_remaining_deadline_instead_of_a_full_poll(monkeypatch):
    ring = ring_module.FrameRing()
    now = 0.0
    calls = []

    async def sleep(seconds):
        nonlocal now
        calls.append(seconds)
        now += seconds
        if now >= 1.0:
            ring.push(Frame(b"", 1, 1, now))

    loop = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(ring_module, "asyncio", SimpleNamespace(get_running_loop=lambda: loop, sleep=sleep))

    assert asyncio.run(ring.wait_for(lambda frame: True, timeout=0.25, poll=1.0)) is None
    assert calls == [0.25]
