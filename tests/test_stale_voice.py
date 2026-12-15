import asyncio

import pytest

from openskydive.audio import VoicePipeline

RATE = 16_000
SPEECH = b"\x40\x1f" * (RATE * 90 // 1000)
SILENCE = b"\x00\x00" * (RATE // 2)


class DelayedPartial:
    name = "fixture"

    def __init__(self):
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.calls = 0

    async def transcribe(self, pcm, rate):
        self.calls += 1
        if self.calls != 1:
            return "the final verified transcript"
        self.started.set()
        try:
            await self.resume.wait()
            return "an outdated partial transcript"
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def test_late_partial_cannot_emit_an_intent_after_final():
    async def scenario():
        stt = DelayedPartial()
        intents, finals = [], []

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await stt.started.wait()
            yield SILENCE, RATE
            stt.resume.set()

        pipeline = VoicePipeline(stt, None, partial_every_s=0, on_intent=intents.append, on_final=finals.append)
        events = await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert finals == intents == ["the final verified transcript"]
        assert [event.kind for event in events] == ["final"]

    asyncio.run(scenario())


def test_input_failure_cancels_pending_partial():
    async def scenario():
        stt = DelayedPartial()

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await stt.started.wait()
            raise OSError("synthetic input failure")

        pipeline = VoicePipeline(stt, None, partial_every_s=0)
        with pytest.raises(OSError, match="synthetic input failure"):
            await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert stt.cancelled.is_set()

    asyncio.run(scenario())


def test_running_intent_callback_can_receive_final_before_finishing():
    async def scenario():
        stt = DelayedPartial()
        stt.resume.set()
        intent_started = asyncio.Event()
        final_seen = asyncio.Event()
        intent_done = asyncio.Event()

        async def on_intent(_text):
            intent_started.set()
            await final_seen.wait()
            intent_done.set()

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await intent_started.wait()
            yield SILENCE, RATE

        pipeline = VoicePipeline(
            stt,
            None,
            partial_every_s=0,
            on_intent=on_intent,
            on_final=lambda _text: final_seen.set(),
        )
        await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert intent_done.is_set()

    asyncio.run(scenario())
