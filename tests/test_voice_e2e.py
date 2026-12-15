"""Voice end to end through the brain session, the app's own wire.

The requests are the `say` WAVs in tests/fixtures/voice (scripts/make_voice_fixtures.py),
streamed as the app streams the microphone: PCM16 at 24 kHz, then
input.audio.end. The fake Whisper server on 127.0.0.1 answers with what the
real whisper.cpp base model wrote for each file (RECORDED, measured with
scripts/voice_e2e.py), so no model is needed. The client stands in for the
app bound to FixtureApp in background mode: it acknowledges commands and
records them. Networking to anything but loopback is blocked throughout.
"""

import asyncio
import io
import json
from pathlib import Path

import httpx
import pytest

from openskydive.audio import read_wav
from openskydive.audio.sources import resample
from openskydive.audio.utterance import clean_transcript, heard_speech, is_stop
from openskydive.config import Config
from openskydive.providers.fake import FakeProvider

from test_voice_local import offline, whisper  # noqa: F401  (fixtures)

FIX = Path(__file__).parent / "fixtures" / "voice"
SCRIPT = 'click 100 50\ntype "hello"\nsay "I typed hello"\ndone "typed hello"\n'
FIRST = "click 100 50"

# What whisper.cpp v1.9.5 with ggml-base.bin wrote for each fixture, language set.
RECORDED = {
    "en_open_type": "Open the notes fixture and type hello.",
    "fr_open_type": "Ouvre les notes et tape bonjour.",
    "ar_open_type": "افتح الملاحظات وكتب مرحباً",
    "en_stop": "Stop.",
    "fr_stop": "Arrête.",
    "ar_stop": "وقف.",
    "silence": "[BLANK_AUDIO]",
    "cough": "[gunshot]",
    "en_fast": "Open the Note picture and tie it Hello.",
}


def pcm24(name):
    pcm, rate = read_wav(FIX / f"{name}.wav")
    return resample(pcm, rate, 24000)


# ------------------------------------------------------------ unit checks
def test_fixtures_are_small_mono_16k():
    files = sorted(FIX.glob("*.wav"))
    assert {p.stem for p in files} == set(RECORDED)
    assert sum(p.stat().st_size for p in files) < 600_000
    for p in files:
        pcm, rate = read_wav(p)
        assert rate == 16000 and 0.4 < len(pcm) / 2 / rate < 4, p.name


def test_silence_is_not_speech_but_a_cough_and_a_word_are():
    assert not heard_speech(pcm24("silence"), 24000)
    assert not heard_speech(b"", 24000)
    assert heard_speech(pcm24("cough"), 24000)  # loud: left to the transcript check
    assert heard_speech(pcm24("en_stop"), 24000)


def test_noise_tags_are_not_a_request():
    for text in ("[BLANK_AUDIO]", " [ Silence ] ", "(coughing)", "[gunshot]", "*cough*", "♪ ♪", "...", "", None):
        assert clean_transcript(text) == "", text
    assert clean_transcript(" Open the notes. [BLANK_AUDIO]") == "Open the notes."
    assert clean_transcript("افتح الملاحظات") == "افتح الملاحظات"


@pytest.mark.parametrize(
    "text",
    [
        "Stop.",
        "stop",
        "STOP!",
        "Stop, stop.",
        "please stop",
        "OpenSkydive, stop.",
        "stop it",
        "Cancel.",
        "never mind",
        "Arrête.",
        "arrête !",
        "Arrêtez.",
        "arrête-toi",
        "annule",
        "para",
        "Stopp!",
        "pare",
        "وقف.",
        "توقف",
        "توقّف",
        "قف!",
        "كفى",
        "停止。",
        "やめて",
        "멈춰",
        "Стоп!",
        "रुको",
    ],
)
def test_stop_words(text):
    assert is_stop(text)


@pytest.mark.parametrize(
    "text",
    [
        "stop the timer",
        "open the stopwatch",
        "type stop",
        "cancel my subscription",
        "para el correo",
        "arrête la musique",
        "توقف عن التشغيل الآن واغلق النافذة",
        "[BLANK_AUDIO]",
        "",
        "Open the notes fixture",
    ],
)
def test_not_stop_words(text):
    assert not is_stop(text)


# -------------------------------------------------------- through the wire
class Client:
    def __init__(self, ws):
        self.ws, self.events, self.lines = ws, [], []
        self.hold = asyncio.Event()
        self.hold.set()
        self.reader = asyncio.create_task(self.read())

    async def send(self, kind, **data):
        await self.ws.send(json.dumps(dict(type=kind, data=data)))

    async def read(self):
        async for raw in self.ws:
            if isinstance(raw, str):
                ev = json.loads(raw)
                self.events.append(ev)
                if ev["type"] == "computer.commands":
                    asyncio.create_task(self.ack(ev["data"]["cmds"]))

    async def ack(self, cmds):
        from websockets.exceptions import ConnectionClosed

        self.lines += [c["line"] for c in cmds]
        await self.hold.wait()
        try:
            await self.send(
                "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True, error="") for c in cmds]
            )
        except ConnectionClosed:
            pass

    async def speak(self, name):
        from openskydive.server.session import HEADER

        pcm = pcm24(name)
        step = int(24000 * 0.04) * 2
        for i in range(0, len(pcm), step):
            await self.ws.send(HEADER.pack(2, 0.1, i // step + 1) + pcm[i : i + step])
        await self.send("input.audio.end")

    async def wait(self, pred, timeout=8.0, start=0):
        async with asyncio.timeout(timeout):
            while True:
                for ev in self.events[start:]:
                    if pred(ev):
                        return ev
                await asyncio.sleep(0.01)

    async def settle(self, seconds=0.3):
        n = -1
        while n != len(self.events):
            n = len(self.events)
            await asyncio.sleep(seconds)

    def of(self, kind, start=0):
        return [e["data"] for e in self.events[start:] if e["type"] == kind]


def finished(ev):
    return ev["type"] == "task.updated" and ev["data"]["state"] in ("done", "stopped")


def paused(ev):
    return ev["type"] == "computer.label.updated" and ev["data"]["label"] == "Paused"


def wire(cfg, body, monkeypatch):
    """Run `body(client, created, planner)` against a Hub on loopback."""
    from PIL import Image
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from openskydive.server import Hub
    from openskydive.server.session import HEADER

    planner = FakeProvider("scripted", SCRIPT)
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_a, **_k: planner)
    buf = io.BytesIO()
    Image.new("RGB", (320, 200), "white").save(buf, "JPEG")

    async def run():
        async with serve(Hub(cfg).websocket, "127.0.0.1", 0, origins=[None], max_size=8 << 20) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/v1/session", max_size=8 << 20) as ws:
                c = Client(ws)
                await c.send(
                    "session.create",
                    mode="background",
                    modes=["dry-run", "background"],
                    target_app="FixtureApp",
                    capture="app",
                    platform="macos",
                )
                await ws.send(HEADER.pack(1, 0.5, 1) + buf.getvalue())
                created = await c.wait(lambda e: e["type"] == "session.created")
                try:
                    return await body(c, created["data"], planner)
                finally:
                    c.reader.cancel()

    return asyncio.run(run())


def local(lang):
    return Config(provider="fake:scripted", decider="local", stt="whisper-local", stt_language=lang, max_seconds=20)


@pytest.mark.parametrize("lang", ["en", "fr", "ar"])
def test_spoken_request_reaches_the_planner_and_the_fixture(lang, offline, whisper, monkeypatch):  # noqa: F811
    """Check 1 and 3: the transcript becomes the task, the planner gets it,
    the fixture gets the planned actions, the reply comes back as `say`, and
    nothing leaves the Mac."""
    whisper.text = RECORDED[f"{lang}_open_type"]

    async def body(c, created, planner):
        await c.speak(f"{lang}_open_type")
        await c.wait(finished, 10)
        await c.settle()
        assert created["voice_local"] is True
        assert c.of("task.updated")[0]["title"] == RECORDED[f"{lang}_open_type"]
        assert c.of("task.updated")[0]["origin"] == "user"
        assert planner.calls[0]["messages"][1].content.startswith(f"Task: {RECORDED[f'{lang}_open_type']}")
        assert c.lines == [FIRST, 'type "hello"', 'say "I typed hello"', 'done "typed hello"']
        assert [s["text"] for s in c.of("say")] == ["I typed hello"]
        assert c.of("error") == []

    wire(local(lang), body, monkeypatch)
    (req,) = whisper.posts()
    assert req["fields"]["language"] == lang and req["auth"] is None and req["audio"]["rate"] == 16000
    assert offline == []


@pytest.mark.parametrize("lang", ["en", "fr", "ar"])
def test_spoken_stop_when_idle_plans_nothing(lang, offline, whisper, monkeypatch):  # noqa: F811
    whisper.text = RECORDED[f"{lang}_stop"]

    async def body(c, created, planner):
        await c.speak(f"{lang}_stop")
        await c.wait(paused)
        await c.settle()
        assert planner.calls == [] and c.lines == [] and c.of("task.updated") == []

    wire(local(lang), body, monkeypatch)
    assert offline == []


@pytest.mark.parametrize("how", ["voice-en", "voice-fr", "voice-ar", "esc"])
def test_stop_mid_task_stops_before_the_next_command(how, offline, whisper, monkeypatch):  # noqa: F811
    """Check 4: the first command waits for its ack; a spoken "stop" (or Esc
    twice) then ends the task and no later command comes down."""
    lang = how.removeprefix("voice-") if how != "esc" else "en"
    whisper.text = RECORDED[f"{lang}_open_type"]

    async def body(c, created, planner):
        c.hold.clear()
        await c.speak(f"{lang}_open_type")
        await c.wait(lambda e: e["type"] == "computer.commands")
        mark = len(c.events)
        if how == "esc":
            await c.send("computer.input.nack", scope="escape", cmd_ids=[], released=[])
        else:
            whisper.text = RECORDED[f"{lang}_stop"]
            await c.speak(f"{lang}_stop")
        await c.wait(paused, start=mark)
        c.hold.set()
        await c.settle()
        assert c.lines == [FIRST]
        assert c.of("task.updated")[-1]["state"] == "stopped"
        assert c.of("say") == [] and c.of("error") == []

    wire(local(lang), body, monkeypatch)
    assert offline == []


@pytest.mark.parametrize("name", ["silence", "cough"])
def test_noise_starts_nothing_and_the_session_still_answers(name, offline, whisper, monkeypatch):  # noqa: F811
    """Check 5: silence is not even transcribed; a cough's "[gunshot]" plans
    nothing. Both say "No speech heard", and the next request still runs."""
    whisper.text = RECORDED[name]

    async def body(c, created, planner):
        await c.speak(name)
        await c.wait(lambda e: e["type"] == "error")
        await c.settle()
        assert c.of("error") == [{"code": "audio", "message": "No speech heard"}]
        assert planner.calls == [] and c.lines == [] and c.of("task.updated") == []
        mark = len(c.events)
        whisper.text = RECORDED["en_open_type"]
        await c.speak("en_open_type")
        assert (await c.wait(finished, 10, mark))["data"]["state"] == "done"

    wire(local("en"), body, monkeypatch)
    assert len(whisper.posts()) == (1 if name == "silence" else 2)
    assert offline == []


def test_a_very_fast_speaker_does_not_crash_the_session(offline, whisper, monkeypatch):  # noqa: F811
    """Check 5: whisper mishears a 480 wpm request; it is planned like any
    other request (push to talk is addressed to OpenSkydive) and nothing breaks."""
    whisper.text = RECORDED["en_fast"]

    async def body(c, created, planner):
        await c.speak("en_fast")
        assert (await c.wait(finished, 10))["data"]["state"] == "done"
        assert c.of("task.updated")[0]["title"] == RECORDED["en_fast"]
        assert c.of("error") == []

    wire(local("en"), body, monkeypatch)
    assert offline == []


def test_cloud_speech_names_openai_and_sends_the_audio_once(offline, monkeypatch):  # noqa: F811
    """Check 2 offline: with the default cloud speech-to-text the brain says
    the audio goes to OpenAI (doctor, before anything is sent), reports
    voice_local false, and transcribes each request with one call."""
    from openskydive.cli import voice_check

    posts = []

    def handler(request: httpx.Request):
        posts.append(str(request.url))
        return httpx.Response(200, json={"text": RECORDED["en_open_type"]})

    monkeypatch.setattr(
        "openskydive.audio.stt.client", lambda base_url="": httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0000000000000000")
    cfg = Config(provider="fake:scripted", decider="local", stt="openai:gpt-4o-mini-transcribe", stt_language="en")
    line, _ = voice_check(cfg)
    assert "sent to https://api.openai.com/v1" in line and posts == []

    async def body(c, created, planner):
        assert created["voice_local"] is False
        await c.speak("silence")  # never sent
        await c.wait(lambda e: e["type"] == "error")
        assert posts == []
        await c.speak("en_open_type")
        await c.wait(finished, 10)
        assert c.of("task.updated")[0]["title"] == RECORDED["en_open_type"]

    wire(cfg, body, monkeypatch)
    assert posts == ["https://api.openai.com/v1/audio/transcriptions"]
    assert offline == []
