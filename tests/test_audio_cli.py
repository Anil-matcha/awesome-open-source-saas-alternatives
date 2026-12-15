import array
import asyncio
import json
import math

import pytest

from openskydive.audio import EnergyVAD, FakeSTT, VoicePipeline, read_wav, write_wav
from openskydive.audio.sources import resample, wav_chunks
from openskydive.cli import build_parser, main
from openskydive.decide.fake import FakeDecider

RATE = 16000


def tone(seconds, amp=8000, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def test_vad_finds_one_utterance():
    vad = EnergyVAD(rate=RATE)
    pcm = silence(0.5) + tone(1.0) + silence(1.0)
    events = []
    step = RATE * 30 // 1000 * 2
    for i in range(0, len(pcm), step):
        events += vad.feed(pcm[i : i + step])
    kinds = [e.kind for e in events if e.kind != "speech"]
    assert kinds == ["start", "end"]
    end = [e for e in events if e.kind == "end"][0]
    assert 0.9 < len(end.pcm) / 2 / RATE < 2.0


def test_vad_wav_hangover_uses_actual_samples(tmp_path):
    rate = 22050
    chunk = rate * 30 // 1000  # 661 samples, slightly less than 30 ms
    path = tmp_path / "speech.wav"
    write_wav(path, b"\x00\x20" * (4 * chunk) + bytes(2 * 17 * chunk), rate)
    vad = EnergyVAD(rate=rate)

    async def boundaries():
        events = []
        async for pcm, _ in wav_chunks(path, realtime=False):
            events.extend((e.kind, e.t) for e in vad.feed(pcm) if e.kind != "speech")
        return events

    # Three chunks fall short of 90 ms, but 17 silent chunks exceed 500 ms.
    assert asyncio.run(boundaries()) == [("start", 4 * chunk / rate), ("end", 21 * chunk / rate)]


def test_vad_counts_partial_milliseconds_at_thresholds():
    rate = 44100
    vad = EnergyVAD(rate=rate)
    voiced = b"\x00\x20"
    assert not vad.feed(voiced * 3968)  # One sample short of 90 ms.
    (start,) = vad.feed(voiced)
    assert (start.kind, start.t) == ("start", 0.09)
    (speech,) = vad.feed(bytes(2 * 22049))  # One sample short of 500 ms.
    assert speech.kind == "speech"
    assert [(e.kind, e.t) for e in vad.feed(bytes(2))] == [("speech", 0.59), ("end", 0.59)]


def test_vad_flush_timestamp_includes_idle_samples():
    vad = EnergyVAD(rate=RATE)
    for _ in range(1000):
        vad.feed(bytes(2 * 17))
    vad.feed(tone(0.09))
    (end,) = vad.flush()
    assert end.t == (17000 + 1440) / RATE


def test_wav_roundtrip_and_resample(tmp_path):
    path = tmp_path / "a.wav"
    write_wav(path, tone(0.2), RATE)
    pcm, rate = read_wav(path)
    assert rate == RATE and len(pcm) == len(tone(0.2))
    assert abs(len(resample(pcm, RATE, 24000)) / 2 - 0.2 * 24000) <= 2


def test_voice_pipeline_acts_before_utterance_ends(tmp_path):
    path = tmp_path / "speech.wav"
    write_wav(path, silence(0.3) + tone(2.5) + silence(0.8), RATE)
    intents, finals = [], []
    pipe = VoicePipeline(
        FakeSTT("search for jev in the browser please"),
        FakeDecider({"addressed_to_agent": 0.95, "intent_complete": 0.9}),
        partial_every_s=0.3,
        on_intent=intents.append,
        on_final=finals.append,
    )
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=True, chunk_ms=30)))
    intent = [e for e in events if e.kind == "intent"]
    final = [e for e in events if e.kind == "final"]
    assert intent and final
    assert intent[0].t < final[0].t  # started acting before the final transcript
    assert intents[0] != finals[0]  # the intent came from a partial
    assert finals == ["search for jev in the browser please"]


def test_voice_pipeline_ignores_background_talk(tmp_path):
    path = tmp_path / "talk.wav"
    write_wav(path, tone(0.8) + silence(0.8), RATE)
    intents = []
    pipe = VoicePipeline(
        FakeSTT("yeah see you tomorrow"), FakeDecider({"addressed_to_agent": 0.1}), on_intent=intents.append
    )
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert intents == [] and [e.kind for e in events][-1] == "ignored"


def test_voice_pipeline_ignores_speech_when_the_decider_fails(tmp_path):
    path = tmp_path / "talk.wav"
    write_wav(path, tone(0.8) + silence(0.8), RATE)

    class Broken(FakeDecider):
        async def decide(self, questions, **kw):
            raise RuntimeError("offline")

    intents, finals = [], []
    pipe = VoicePipeline(FakeSTT("delete the folder"), Broken(), on_intent=intents.append, on_final=finals.append)
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert intents == [] and finals == [] and [e.kind for e in events][-1] == "ignored"
    # No decider configured still means every utterance is for the agent.
    finals = []
    pipe = VoicePipeline(FakeSTT("open mail"), None, on_final=finals.append)
    asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert finals == ["open mail"]


def test_cli_parser_and_replay(tmp_path, capsys):
    args = build_parser().parse_args(["run", "--text", "x", "--provider", "fake:s"])
    assert args.live is False and args.text == "x"
    run = tmp_path / "r.jsonl"
    lines = [
        {"t": 0, "type": "session", "provider": "fake:s", "decider": "local", "live": False},
        {"t": 0.1, "type": "turn", "turn": 1, "frame_seq": 1},
        {"t": 0.5, "type": "turn_done", "turn": 1, "text": "click 1 1\n"},
        {
            "t": 0.6,
            "type": "timing",
            "turn": 1,
            "index": 1,
            "command": "click 1 1",
            "frame_t": 0.0,
            "request_t": 0.1,
            "headers_t": 0.2,
            "line_start_t": 0.3,
            "line_done_t": 0.35,
            "dispatched_t": 0.4,
            "app_response_t": None,
            "feedback_t": None,
            "extra": {},
        },
        {"t": 0.7, "type": "run_done", "status": "done", "summary": "ok"},
    ]
    run.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    assert main(["replay", str(run)]) == 0
    out = capsys.readouterr().out
    assert "click 1 1" in out and "done: ok" in out and "400" in out


def test_voice_source_failure_is_reported_not_hung(monkeypatch):
    """A mic source that fails (e.g. sounddevice missing) must end the wait
    with its error instead of hanging the run silently. No real microphone:
    the source is a stub that raises."""
    import types

    from openskydive import audio, cli
    from openskydive.config import Config

    async def broken_mic(*_a, **_k):
        raise RuntimeError("live mic needs the voice extra")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(audio, "mic_chunks", broken_mic)
    cfg = Config()
    cfg.stt = "fake:hi"
    args = types.SimpleNamespace(voice_file=None)
    brain = types.SimpleNamespace()

    async def go():
        return await asyncio.wait_for(cli._voice_start(args, cfg, FakeDecider(), brain, lambda _line: None), 2)

    with pytest.raises(RuntimeError, match="live mic needs the voice extra"):
        asyncio.run(go())


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("", None),
        ('stt_language = ""', None),
        ('stt_language = "fr"', "fr"),
        ('stt-language = "zh"', "zh"),
    ],
)
def test_openai_transcription_language(monkeypatch, tmp_path, setting, expected):
    from email import policy
    from email.parser import BytesParser

    import httpx

    from openskydive.audio import stt as stt_mod
    from openskydive.config import load_config

    monkeypatch.delenv("OPENSKYDIVE_STT_LANGUAGE", raising=False)
    monkeypatch.delenv("OPENSKYDIVE_OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    config_file = tmp_path / "config.toml"
    config_file.write_text(setting, encoding="utf-8")
    cfg = load_config(config_file)
    pcm = tone(0.1)

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert str(req.url) == "https://api.openai.com/v1/audio/transcriptions"
        assert req.headers["authorization"] == "Bearer test-key"
        header = f"Content-Type: {req.headers['content-type']}\r\n\r\n".encode("ascii")
        parts = BytesParser(policy=policy.default).parsebytes(header + req.content)
        fields = {part.get_param("name", header="content-disposition"): part for part in parts.iter_parts()}
        assert fields["model"].get_payload(decode=True) == b"gpt-4o-mini-transcribe"
        assert fields["response_format"].get_payload(decode=True) == b"json"
        assert fields["file"].get_filename() == "audio.wav"
        assert fields["file"].get_payload(decode=True) == stt_mod.pcm_to_wav(pcm, RATE)
        if expected is None:
            assert "language" not in fields
        else:
            assert fields["language"].get_payload(decode=True) == expected.encode("ascii")
        return httpx.Response(200, json={"text": " test transcript "})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            monkeypatch.setattr(stt_mod, "client", lambda _: mock_client)
            rec = stt_mod.make_stt(cfg.stt, cfg)
            assert await rec.transcribe(pcm, RATE) == "test transcript"

    asyncio.run(run())


def test_gemini_stt_mocked(monkeypatch):
    from unittest.mock import patch

    import httpx

    from openskydive.audio import stt as stt_mod
    from openskydive.config import Config

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("x-goog-api-key")
        body = json.loads(req.content)
        seen["mime"] = body["contents"][0]["parts"][0]["inline_data"]["mime_type"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "open settings"}]}}]})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            rec = stt_mod.make_stt("gemini:gemini-3.5-flash-lite", Config())
            text = asyncio.run(rec.transcribe(tone(0.1), RATE))
    finally:
        asyncio.run(mock_client.aclose())

    assert text == "open settings"
    assert seen["url"].endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert seen["key"] == "test-key"
    assert seen["mime"] == "audio/wav"


def _stt_capture(monkeypatch, spec, env=None):
    """Transcribe through a mocked endpoint and return (text, headers seen)."""
    from unittest.mock import patch

    import httpx

    from openskydive.audio import stt as stt_mod
    from openskydive.config import Config

    for name in ("OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={"text": "open notes"})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            rec = stt_mod.make_stt(spec, Config())
            text = asyncio.run(rec.transcribe(tone(0.1), RATE))
    finally:
        asyncio.run(mock_client.aclose())
    return text, seen


def test_openai_compatible_stt_works_without_a_key(monkeypatch):
    text, seen = _stt_capture(monkeypatch, "openai-compatible:local-stt")
    assert text == "open notes"
    assert seen["url"] == "http://localhost:8000/v1/audio/transcriptions"
    assert seen["auth"] is None  # no "Bearer None" sent to a keyless server


def test_openai_compatible_stt_sends_a_key_when_set(monkeypatch):
    _, seen = _stt_capture(monkeypatch, "openai-compatible:local-stt", {"OPENAI_COMPATIBLE_API_KEY": "test-key"})
    assert seen["auth"] == "Bearer test-key"


def test_hosted_openai_stt_still_needs_a_key(monkeypatch):
    import pytest

    with pytest.raises(RuntimeError, match="no API key for STT openai:gpt-4o-mini-transcribe"):
        _stt_capture(monkeypatch, "openai:gpt-4o-mini-transcribe")


def test_deepseek_stt_mocked(monkeypatch):
    from unittest.mock import patch

    import httpx
    import pytest

    from openskydive.audio import stt as stt_mod
    from openskydive.config import Config

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if len(seen) > 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"request_id": "r", "text": " ouvre les réglages ", "duration_ms": 100})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with patch.object(stt_mod, "client", return_value=c):
                rec = stt_mod.make_stt("deepseek:asr", Config())
                text = await rec.transcribe(tone(0.1), RATE)
                with pytest.raises(RuntimeError, match="429: slow down"):
                    await rec.transcribe(tone(0.1), RATE)
                return text

    assert asyncio.run(run()) == "ouvre les réglages"
    assert str(seen[0].url) == "https://api.deepseek.com/v1/tools/asr"
    assert seen[0].headers["authorization"] == "Bearer test-key"
    assert b'name="file"' in seen[0].content and b"RIFF" in seen[0].content


def test_deepseek_stt_refuses_audio_over_its_cap_before_sending(monkeypatch):
    from unittest.mock import patch

    import httpx
    import pytest

    from openskydive.audio import stt as stt_mod
    from openskydive.config import Config

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"text": "ok"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with patch.object(stt_mod, "client", return_value=c):
                rec = stt_mod.make_stt("deepseek:asr", Config())
                assert await rec.transcribe(silence(120), RATE) == "ok"  # exactly the cap is fine
                with pytest.raises(
                    stt_mod.AudioTooLong, match="at most 120 s at a time; this was 121 s, so nothing was sent"
                ):
                    await rec.transcribe(silence(120.5), RATE)

    asyncio.run(run())
    assert len(seen) == 1, "the long one never left the Mac"
