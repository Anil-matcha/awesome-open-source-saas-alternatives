"""Voice that stays on the Mac (whisper-local) and the spoken-language setting.

Every test that talks to a speech-to-text server runs with networking to
anything but loopback blocked (the `offline` fixture), against a fake
OpenAI-compatible Whisper server on 127.0.0.1. No model, no microphone.
"""

import asyncio
import io
import json
import shutil
import socket
import subprocess
import threading
import wave
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from openskydive.audio import write_wav
from openskydive.audio.stt import (
    LocalURLError,
    LocalWhisper,
    OpenAITranscription,
    language_name,
    loopback_url,
    make_stt,
    normalize_language,
    probe_local,
    voice_stays_local,
)
from openskydive.brain.prompt import system_prompt
from openskydive.cli import build_parser, main, serve_notes, voice_check
from openskydive.config import Config
from openskydive.decide.local import LocalDecider, risk_level
from openskydive.decide import base as dq

SPANISH = "Abre una pestaña nueva."


# ------------------------------------------------------------------ fixtures
def _loopback(address) -> bool:
    if isinstance(address, (str, bytes)):  # AF_UNIX path
        return True
    host = address[0]
    return host in {"127.0.0.1", "::1", "localhost"} or str(host).startswith("127.")


@pytest.fixture
def offline(monkeypatch):
    """Block every connection and name lookup that is not loopback."""
    real_connect, real_connect_ex, real_gai = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
    blocked: list = []

    def connect(self, address):
        if not _loopback(address):
            blocked.append(address)
            raise OSError(f"network blocked in test: {address}")
        return real_connect(self, address)

    def connect_ex(self, address):
        if not _loopback(address):
            blocked.append(address)
            return 65  # EHOSTUNREACH
        return real_connect_ex(self, address)

    def getaddrinfo(host, *a, **kw):
        h = host.decode() if isinstance(host, bytes) else host
        if h is not None and not _loopback((h,)):
            blocked.append(h)
            raise socket.gaierror(f"name lookup blocked in test: {h}")
        return real_gai(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(OSError):  # the block itself works
        socket.create_connection(("93.184.216.34", 80), timeout=1)
    blocked.clear()
    return blocked


class FakeWhisper:
    """OpenAI-compatible /v1/audio/transcriptions on 127.0.0.1, like
    whisper-server --inference-path /v1/audio/transcriptions."""

    def __init__(self, text=SPANISH, status=200, location=None):
        self.text, self.status, self.location = text, status, location
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append({"method": "GET", "path": self.path})
                body = b'{"data": []}' if self.path.endswith("/models") else b"ok"
                self.send_response(200)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["content-length"]))
                msg = BytesParser(policy=HTTP).parsebytes(
                    b"content-type: " + self.headers["content-type"].encode() + b"\r\n\r\n" + raw
                )
                fields, wav = {}, b""
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if part.get_filename():
                        wav = part.get_payload(decode=True)
                    else:
                        fields[name] = part.get_content().strip()
                with wave.open(io.BytesIO(wav)) as w:
                    audio = {"rate": w.getframerate(), "seconds": w.getnframes() / w.getframerate()}
                outer.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "fields": fields,
                        "audio": audio,
                        "auth": self.headers.get("authorization"),
                    }
                )
                if outer.location:
                    self.send_response(outer.status)
                    self.send_header("location", outer.location)
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                body = json.dumps({"text": outer.text}).encode()
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def whisper(monkeypatch):
    fake = FakeWhisper()
    monkeypatch.setenv("OPENSKYDIVE_WHISPER_LOCAL_BASE_URL", fake.url)
    yield fake
    fake.close()


def say_wav(text: str, out: Path, voice: str | None = None, rate: int = 16000) -> Path:
    """A spoken request synthesized with macOS `say` (never the microphone)."""
    if not shutil.which("say") or not shutil.which("afconvert"):
        pytest.skip("needs macOS say and afconvert")
    aiff = out.with_suffix(".aiff")
    subprocess.run(["say", *(["-v", voice] if voice else []), "-o", str(aiff), text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{rate}", "-c", "1", str(aiff), str(out)], check=True)
    aiff.unlink()
    return out


def spanish_voice() -> str | None:
    """Full `say` name of a Spanish voice, plain ones (Mónica, Paulina) first."""
    import re

    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout if shutil.which("say") else ""
    names = [m.group(1) for m in (re.match(r"^(.*?)\s+es_(?:ES|MX)\s+#", ln) for ln in out.splitlines()) if m]
    return next((n for n in names if "(" not in n), names[0] if names else None)


# --------------------------------------------------------------- language
def test_language_codes_normalize_and_reject_junk():
    assert normalize_language("") == "" and normalize_language("auto") == ""
    assert normalize_language("ES") == "es" and normalize_language("pt-BR") == "pt"
    assert normalize_language("pt_BR") == "pt" and normalize_language("zh-Hans") == "zh"
    assert language_name("es") == "Spanish" and language_name("hi") == "Hindi"
    for bad in ("--provider", "español", "e", "es es", "12"):
        with pytest.raises(ValueError):
            normalize_language(bad)
    with pytest.raises(SystemExit):
        main(["doctor", "--stt-language", "--bad--"])


def test_planner_prompt_names_the_language_and_keeps_commands_english():
    plain = system_prompt()
    assert "any language" in plain and "Language: the user speaks" not in plain
    es = system_prompt(language="es")
    assert "the user speaks Spanish" in es and "Command words stay in English" in es
    assert system_prompt(language="ja").count("Japanese") >= 2


# ------------------------------------------------------- loopback guarantee
def test_local_stt_url_must_be_loopback():
    assert loopback_url("http://127.0.0.1:8178/v1/") == "http://127.0.0.1:8178/v1"
    assert loopback_url("http://[::1]:8178/v1").startswith("http://[::1]:8178")
    assert loopback_url("http://127.0.0.2:9/v1")
    for bad in (
        "http://localhost:8178/v1",
        "http://10.0.0.5:8178/v1",
        "https://api.openai.com/v1",
        "http://whisper.example.com/v1",
        "ftp://127.0.0.1/v1",
        "http://user:pw" + "@127.0.0.1:8178/v1",
        "http://0.0.0.0:8178/v1",
        "not a url",
    ):
        with pytest.raises(LocalURLError):
            loopback_url(bad)
    cfg = Config(stt="whisper-local")
    cfg.base_urls["whisper-local"] = "http://192.168.1.20:8178/v1"
    with pytest.raises(LocalURLError):
        make_stt(cfg.stt, cfg)  # refused before any audio exists
    assert any("refused" in n for n in serve_notes(cfg))


def test_cleartext_override_never_lets_local_stt_leave_the_mac(monkeypatch):
    """OPENSKYDIVE_ALLOW_CLEARTEXT_BASE_URL relaxes the general provider URL
    check; voice that stays on this Mac keeps its own loopback-only rule."""
    monkeypatch.setenv("OPENSKYDIVE_ALLOW_CLEARTEXT_BASE_URL", "1")
    monkeypatch.setenv("OPENSKYDIVE_WHISPER_LOCAL_BASE_URL", "http://192.168.1.20:8178/v1")
    cfg = Config(stt="whisper-local")
    with pytest.raises(LocalURLError, match="must listen on 127.0.0.1"):
        make_stt(cfg.stt, cfg)
    line, fix = voice_check(cfg)
    assert line.endswith("language auto") and "REFUSED" in line and "not on this Mac" in fix


def test_run_with_a_remote_local_stt_url_exits_with_a_plain_message(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSKYDIVE_WHISPER_LOCAL_BASE_URL", "http://203.0.113.7:8178/v1")
    _fake_capture(monkeypatch)
    conf = tmp_path / "c.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\nruns_dir = "{(tmp_path / "runs").as_posix()}"\n')
    wav = tmp_path / "x.wav"
    write_wav(wav, b"\0\0" * 1600, 16000)
    with pytest.raises(SystemExit, match="must listen on 127.0.0.1"):
        main(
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
                "whisper-local",
            ]
        )


def test_whisper_local_is_the_default_loopback_spec():
    cfg = Config(stt="whisper-local", stt_language="es")
    stt = make_stt(cfg.stt, cfg)
    assert isinstance(stt, LocalWhisper) and stt.name == "whisper-local:whisper-1"
    assert stt.base_url == "http://127.0.0.1:8178/v1" and stt.language == "es"
    assert make_stt("whisper-local:Systran/faster-whisper-small", cfg).model == "Systran/faster-whisper-small"
    assert voice_stays_local(cfg) and not voice_stays_local(Config())


def test_local_transcription_sends_language_and_16k_audio_and_no_key(offline, whisper, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-sent-anywhere-000000")
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:3128")  # a proxy would carry audio off the Mac
    monkeypatch.setenv("HTTP_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.9.9.9:3128")
    cfg = Config(stt="whisper-local", stt_language="es")
    pcm = b"\x10\x00" * 24000  # 1 s at 24 kHz, as the app sends it
    text = asyncio.run(make_stt(cfg.stt, cfg).transcribe(pcm, 24000))
    assert text == SPANISH
    (req,) = whisper.posts()
    assert req["path"] == "/v1/audio/transcriptions"
    assert req["fields"] == {"model": "whisper-1", "response_format": "json", "language": "es"}
    assert req["audio"]["rate"] == 16000 and abs(req["audio"]["seconds"] - 1.0) < 0.01
    assert req["auth"] is None
    assert offline == []  # nothing tried to leave the machine


def test_local_transcription_refuses_redirects(offline, monkeypatch):
    target = FakeWhisper()
    bounce = FakeWhisper(status=307, location=target.url + "/audio/transcriptions")
    monkeypatch.setenv("OPENSKYDIVE_WHISPER_LOCAL_BASE_URL", bounce.url)
    try:
        cfg = Config(stt="whisper-local")
        with pytest.raises(RuntimeError, match="redirect"):
            asyncio.run(make_stt(cfg.stt, cfg).transcribe(b"\0\0" * 1600, 16000))
        assert len(bounce.posts()) == 1 and target.posts() == []  # never followed
    finally:
        bounce.close()
        target.close()


def test_local_transcription_says_what_to_do_when_no_server_runs(offline, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: nothing listens there
    monkeypatch.setenv("OPENSKYDIVE_WHISPER_LOCAL_BASE_URL", f"http://127.0.0.1:{port}/v1")
    cfg = Config(stt="whisper-local")
    with pytest.raises(RuntimeError, match="no local speech-to-text server answers"):
        asyncio.run(make_stt(cfg.stt, cfg).transcribe(b"\0\0" * 1600, 16000))


def test_cloud_transcription_gets_the_language_too(monkeypatch):
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = request.read()
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"text": "hola"})

    urls = []

    def fake_client(base_url=""):
        urls.append(base_url)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("openskydive.audio.stt.client", fake_client)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0000000000000000")
    cfg = Config(stt="openai:gpt-4o-mini-transcribe", stt_language="pt-BR")
    cfg.stt_language = normalize_language(cfg.stt_language)
    stt = make_stt(cfg.stt, cfg)
    assert isinstance(stt, OpenAITranscription) and not isinstance(stt, LocalWhisper)
    assert asyncio.run(stt.transcribe(b"\0\0" * 1600, 16000)) == "hola"
    assert stt.last_request["language"] == "pt"
    assert b'name="language"\r\n\r\npt\r\n' in seen["body"]
    assert seen["url"].endswith("/audio/transcriptions") and urls == ["https://api.openai.com/v1"]


def test_gemini_transcription_names_the_language_in_its_prompt():
    from openskydive.audio.stt import GeminiTranscription

    es = make_stt("gemini:gemini-3.5-flash-lite", Config(stt_language="es"))
    assert isinstance(es, GeminiTranscription) and es.prompt.startswith("The speaker uses Spanish.")
    assert make_stt("gemini:x", Config()).prompt == GeminiTranscription._PROMPT


# ------------------------------------------------------------------ doctor
def test_doctor_says_whether_the_local_server_answers(offline, whisper):
    cfg = Config(stt="whisper-local", stt_language="es")
    line, fix = voice_check(cfg)
    assert "audio stays on this Mac" in line and f"answers at {whisper.url}" in line and "Spanish" in line
    assert fix is None
    assert [r["path"] for r in whisper.requests] == ["/v1/models"]  # a GET, no audio sent

    async def down(_url):
        return "not running (http://127.0.0.1:8178/v1)"

    line, fix = voice_check(cfg, probe=down)
    assert "not running" in line and "whisper-server --host 127.0.0.1" in fix
    line, fix = voice_check(Config(stt="openai:gpt-4o-mini-transcribe"))
    assert "sent to https://api.openai.com/v1" in line
    assert asyncio.run(probe_local("http://10.0.0.1:8178/v1")).startswith("REFUSED")


def test_doctor_prints_the_voice_line(offline, whisper, capsys, monkeypatch):
    import openskydive.cli as cli

    monkeypatch.setattr(cli, "_perm_checks", lambda: [])
    monkeypatch.setattr(cli, "app_selection", lambda: (None, None))
    monkeypatch.setattr(cli, "_port_open", lambda *a: False)
    assert main(["doctor", "--stt", "whisper-local", "--stt-language", "es"]) == 0
    out = capsys.readouterr().out
    assert "Voice (speech-to-text): whisper-local, audio stays on this Mac: answers at" in out


# ------------------------------------------------- multilingual local checks
def test_offline_decider_hears_requests_and_risk_in_other_languages():
    d = LocalDecider()

    def addressed(text):
        return asyncio.run(d.decide([dq.addressed_to_agent()], text=text))[0].probability

    for text in (
        "abre una pestaña nueva",
        "ouvre un nouvel onglet",
        "öffne einen neuen Tab",
        "abra uma nova aba",
        "открой новую вкладку",
        "افتح علامة تبويب جديدة",
        "नया टैब खोलो",
        "打开一个新标签页",
        "新しいタブを開いて",
        "새 탭 열어줘",
    ):
        assert addressed(text) > 0.5, text
    assert addressed("yeah see you tomorrow") < 0.5
    assert addressed("we had such a nice day") < 0.5
    for text in ("I'll procure the parts", "they formed a clique", "I've a feeling it will rain"):
        assert addressed(text) < 0.5, text
    for text in (
        "envía el correo",
        "supprime le fichier",
        "lösche alles",
        "pague a conta",
        "удали файл",
        "احذف الملف",
        "फ़ाइल हटाओ",
        "删除文件",
        "ファイルを削除",
        "파일 삭제",
    ):
        assert risk_level(text) == 4.0, text


# ------------------------------------------------- the done checks, offline
def _fake_capture(monkeypatch):
    from PIL import Image

    from openskydive.types import DisplayGeometry

    class Backend:
        name = "test"

        def grab(self, display, max_edge):
            return Image.new("RGB", (320, 200), "white")

    display = DisplayGeometry(1, 0, 0, 320, 200, 1.0)
    monkeypatch.setattr("openskydive.capture.backends.make_backend", lambda *a, **k: Backend())
    monkeypatch.setattr("openskydive.capture.displays.pick_display", lambda *a, **k: display)
    monkeypatch.setattr("openskydive.capture.displays.cursor_position", lambda: (10.0, 10.0))


def test_voice_file_with_whisper_local_runs_offline(offline, whisper, tmp_path, monkeypatch, capsys):
    """Done check 1: networking to anything but loopback blocked, `openskydive run
    --voice-file` with the local speech-to-text spec transcribes a `say` WAV."""
    wav = say_wav("Open a new tab", tmp_path / "request.wav")
    whisper.text = "Open a new tab."
    script = tmp_path / "script.txt"
    script.write_text('press cmd+t\ndone "opened a new tab"\n')
    monkeypatch.setenv("OPENSKYDIVE_FAKE_SCRIPT_FILE", str(script))
    conf = tmp_path / "c.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\nruns_dir = "{(tmp_path / "runs").as_posix()}"\n')
    _fake_capture(monkeypatch)
    code = main(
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
            "whisper-local",
            "--stt-language",
            "en",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "-> whisper-local:whisper-1" in out and "task: Open a new tab." in out and "press cmd+t" in out
    posts = whisper.posts()
    assert posts and all(p["fields"]["language"] == "en" and p["audio"]["rate"] == 16000 for p in posts)
    assert offline == []


def test_spanish_request_drives_a_dry_run_session_through_the_scripted_model(offline, whisper, tmp_path, monkeypatch):
    """Done check 2 (offline half): a Spanish `say` WAV goes through the
    app's audio path into a dry-run session; the language reaches the
    transcription request and the planner prompt, and the scripted model's
    command comes back as a planned (not posted) command."""
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from openskydive.audio import read_wav
    from openskydive.providers.fake import FakeProvider
    from openskydive.server import Hub
    from PIL import Image

    from openskydive.server.session import HEADER

    async def send(ws, kind, **data):
        await ws.send(json.dumps(dict(type=kind, data=data)))

    def frame(seq=17):
        buf = io.BytesIO()
        Image.new("RGB", (128, 96), "white").save(buf, "JPEG")
        return HEADER.pack(1, 0.5, seq) + buf.getvalue()

    wav = say_wav("abre una pestaña nueva", tmp_path / "es.wav", spanish_voice(), rate=24000)
    pcm, rate = read_wav(wav)
    assert rate == 24000 and len(pcm) / 2 / rate > 0.8
    planner = FakeProvider("scripted", 'press cmd+t\ndone "abrí una pestaña nueva"\n')
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)
    hub = Hub(Config(provider="fake:scripted", decider="local", stt="whisper-local", stt_language="es"))

    async def run():
        seen = []
        async with serve(hub.websocket, "127.0.0.1", 0, origins=[None]) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/v1/session") as ws:
                await send(ws, "session.create", mode="dry-run", modes=["dry-run"])
                await ws.send(frame())
                step = int(rate * 0.04) * 2
                for i in range(0, len(pcm), step):
                    await ws.send(HEADER.pack(2, 0.1, i // step + 1) + pcm[i : i + step])
                await send(ws, "input.audio.end")
                async with asyncio.timeout(10):
                    while True:
                        ev = json.loads(await ws.recv())
                        seen.append(ev)
                        if ev["type"] == "computer.commands":
                            for c in ev["data"]["cmds"]:
                                await send(
                                    ws,
                                    "computer.command.results",
                                    results=[dict(cmd_id=c["cmd_id"], at=1, ok=True, error="")],
                                )
                        if ev["type"] == "task.updated" and ev["data"].get("state") == "done":
                            return seen

    events = asyncio.run(run())
    (req,) = whisper.posts()
    assert req["fields"]["language"] == "es" and req["audio"]["rate"] == 16000
    titles = [e["data"]["title"] for e in events if e["type"] == "task.updated"]
    assert titles[0] == SPANISH
    cmds = [c for e in events if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert [c["line"] for c in cmds][:1] == ["press cmd+t"] and all(c["mode"] == "dry-run" for c in cmds)
    prompt = planner.calls[0]["messages"][0].content
    assert "the user speaks Spanish" in prompt
    assert planner.calls[0]["messages"][1].content.startswith(f"Task: {SPANISH}")
    assert offline == []


def test_live_mode_is_refused_while_voice_stays_on_the_mac():
    from openskydive.server.session import Session

    class WS:
        sent = []

        async def send(self, msg):
            self.sent.append(json.loads(msg))

    async def run():
        s = Session(Config(stt="whisper-local", live_provider="gemini-live:gemini-4-live"), ws=WS())
        with pytest.raises(ValueError, match="voice stays on this Mac"):
            await s.live_start()
        assert s.live is None
        return WS.sent

    sent = asyncio.run(run())
    assert sent[-1]["type"] == "live.state" and sent[-1]["data"]["on"] is False


def test_instant_commands_never_open_live_while_voice_stays_local():
    """Instant commands (no model) run next to the Live refusal: they take
    their own path, never create a live agent, and a live.start on the wire
    after one is still refused."""
    from openskydive.server.session import Session

    class WS:
        sent = []

        async def send(self, msg):
            self.sent.append(json.loads(msg))

    async def run():
        cfg = Config(stt="whisper-local", live_provider="gemini-live:gemini-4-live", decider="local", max_seconds=0.5)
        s = Session(cfg, ws=WS())
        task = await s.start("scroll down")
        assert task and s.job is not None
        await s.job  # no frame here, so it stops with a plain error; it never reaches a model
        assert s.live is None
        with pytest.raises(ValueError, match="voice stays on this Mac"):
            await s.receive(json.dumps({"type": "live.start", "data": {}}))
        assert s.live is None
        return WS.sent

    sent = asyncio.run(run())
    assert not any(e["type"] == "live.state" and e["data"].get("on") for e in sent)
    assert [e for e in sent if e["type"] == "live.state"][-1]["data"]["on"] is False


I18N = Path(__file__).resolve().parents[1] / "docs" / "i18n"  # dev repo only, not exported


@pytest.mark.skipif(not I18N.is_dir(), reason="translated quick starts live in the dev repo docs/")
@pytest.mark.parametrize("code", ["es", "fr", "de", "pt-BR", "ar", "hi", "zh", "ja", "ko", "ru"])
def test_translated_quick_starts_match_the_product(code):
    import re

    text = (I18N / f"{code}.md").read_text()
    assert f"--stt-language {code}" in text and "Voice stays on this Mac" in text
    assert "Settings > Voice > Language >" in text and "(../voice.md)" in text and "Esc" in text
    assert "make app" in text and "dry run" in text
    request = re.search(r'--text "([^"]+)"', text).group(1)
    assert asyncio.run(LocalDecider().decide([dq.addressed_to_agent()], text=request))[0].probability > 0.5
    name = re.search(r"Language > ([A-Za-z ()]+?)[.。]", text).group(1)
    assert name in {
        "Spanish",
        "French",
        "German",
        "Portuguese (Brazil)",
        "Arabic",
        "Hindi",
        "Chinese",
        "Japanese",
        "Korean",
        "Russian",
    }
    assert f"[{code}.md]({code}.md)" in (I18N / "README.md").read_text()


def test_session_created_reports_whether_voice_stays_local():
    """The app says "your voice stays on this Mac" only when its brain says so."""
    from jsonschema import Draft202012Validator

    from openskydive.server.session import Session

    spec = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "openskydive-protocol.v1.json").read_text())
    validator = Draft202012Validator(spec)

    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, msg):
            self.sent.append(json.loads(msg))

    async def created(stt):
        ws = WS()
        await Session(Config(stt=stt, provider="fake:demo", decider="local"), ws=ws).create(
            {"mode": "dry-run", "modes": ["dry-run"]}
        )
        return next(e for e in ws.sent if e["type"] == "session.created")

    for stt, want in (("whisper-local", True), ("openai:gpt-4o-mini-transcribe", False), ("fake:x", False)):
        ev = asyncio.run(created(stt))
        assert ev["data"]["voice_local"] is want, stt
        assert not list(validator.iter_errors(ev)), ev


def test_cli_flags_exist():
    for argv in (
        ["run", "--stt-language", "es"],
        ["serve", "--stt-language", "fr"],
        ["doctor", "--stt", "whisper-local"],
    ):
        assert build_parser().parse_args(argv).stt_language in {"es", "fr", None}
