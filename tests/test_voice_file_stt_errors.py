"""Public issue #166: `run --voice-file` told a transcription outage apart from
silence. A failed final transcription (503, no server) used to print "no
utterance addressed to the agent", the same as a silent WAV. Now it says
speech-to-text failed, with the status or the kind of failure (never the
provider's response text), and exits 3; silence still exits 1.

openai-compatible speech-to-text on loopback; the 503 and 200
answers come from an httpx mock transport, "no server" from a closed port.
"""

import array
import math
import socket
from unittest.mock import patch

import httpx
import pytest

from openskydive.audio import stt as stt_mod
from openskydive.audio import write_wav
from openskydive.audio.voice import TranscriptionFailed, stt_failure_reason
from openskydive.cli import main

from test_voice_local import _fake_capture

RATE = 16000
STT = "openai-compatible:whisper-1"


def tone(seconds, amp=8000, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def run(tmp_path, monkeypatch, pcm, base_url="http://127.0.0.1:8000/v1"):
    wav = tmp_path / "request.wav"
    write_wav(wav, pcm, RATE)
    script = tmp_path / "script.txt"
    script.write_text('press cmd+t\ndone "opened a new tab"\n')
    monkeypatch.setenv("OPENSKYDIVE_FAKE_SCRIPT_FILE", str(script))
    monkeypatch.setenv("OPENSKYDIVE_OPENAI_COMPATIBLE_BASE_URL", base_url)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "test-key")  # keyless works too once #101 lands
    conf = tmp_path / "c.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\nruns_dir = "{(tmp_path / "runs").as_posix()}"\n')
    _fake_capture(monkeypatch)
    return main(
        [
            "run",
            "--config",
            str(conf),
            "--provider",
            "fake:scripted",
            "--decider",
            "local",
            "--no-tap",
            "--voice-file",
            str(wav),
            "--stt",
            STT,
        ]
    )


def mocked(handler):
    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return patch.object(stt_mod, "client", return_value=mock)


def test_a_503_is_a_transcription_failure_not_silence(tmp_path, monkeypatch, capsys):
    secret_body = "upstream exploded at /internal/path with token sk-not-for-users"
    with mocked(lambda req: httpx.Response(503, text=secret_body)):
        code = run(tmp_path, monkeypatch, silence(0.3) + tone(1.0) + silence(0.8))
    out = capsys.readouterr().out
    assert code == 3, out
    assert "speech-to-text failed: openai-compatible:whisper-1 could not transcribe 1 utterance (HTTP 503)" in out
    assert "no utterance addressed" not in out and "task:" not in out
    assert "exploded" not in out and "sk-not" not in out, "never the provider's response text"


def test_no_server_is_a_transcription_failure(tmp_path, monkeypatch, capsys):
    with socket.socket() as s:  # a loopback port with nothing listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    code = run(tmp_path, monkeypatch, silence(0.3) + tone(1.0) + silence(0.8), f"http://127.0.0.1:{port}/v1")
    out = capsys.readouterr().out
    assert code == 3, out
    assert "speech-to-text failed:" in out and "(no server answered)" in out


def test_a_silent_wav_is_still_no_utterance(tmp_path, monkeypatch, capsys):
    calls = []
    with mocked(lambda req: calls.append(req) or httpx.Response(503)):
        code = run(tmp_path, monkeypatch, silence(2.0))
    out = capsys.readouterr().out
    assert code == 1, out
    assert "no utterance addressed to the agent; nothing to do" in out
    assert "speech-to-text failed" not in out and calls == [], "no speech, no transcription request"


def test_a_200_transcript_runs_the_task(tmp_path, monkeypatch, capsys):
    with mocked(lambda req: httpx.Response(200, json={"text": "Open a new tab."})):
        code = run(tmp_path, monkeypatch, silence(0.3) + tone(1.0) + silence(0.8))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "task: Open a new tab." in out and "speech-to-text failed" not in out


@pytest.mark.parametrize(
    "exc, reason",
    [
        (RuntimeError("STT HTTP 503: upstream exploded"), "HTTP 503"),
        (RuntimeError("local STT HTTP 401: denied"), "HTTP 401"),
        (httpx.ConnectError("refused"), "no server answered"),
        (httpx.ReadTimeout("slow"), "timed out"),
        (httpx.RemoteProtocolError("bad"), "network error"),
        (RuntimeError("no API key for STT openai:gpt-4o-mini-transcribe"), "no API key"),
        (ValueError("anything else, with details"), "ValueError"),
    ],
)
def test_failure_reasons_are_short_and_never_the_response_text(exc, reason):
    assert stt_failure_reason(exc) == reason
    assert issubclass(TranscriptionFailed, RuntimeError)
