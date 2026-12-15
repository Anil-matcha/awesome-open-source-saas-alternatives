"""First-run helpers: doctor fixes in plain words, serve fallbacks, the no-key demo."""

import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO

from PIL import Image

import pytest

from ws_test_server import socket_dir, ws_connection

from openskydive.cli import (
    app_selection,
    build_parser,
    doctor_fixes,
    doctor_notes,
    exit_with_app,
    main,
    selected_key_report,
    serve_notes,
)
from openskydive.commands import Command, parse_all, parse_line
from openskydive.config import Config
from openskydive.providers import get_provider
from openskydive.providers.fake import DEMO_SCRIPT
from openskydive.server import Hub
from openskydive.server.dispatch import DryRunOnly, WireSink
from openskydive.server.session import HEADER, Session

FAKE_OR_KEY = "sk-or-v1-" + "x" * 24  # synthetic, built at runtime
ALL_OK = [
    ("Screen Recording", "ok", ""),
    ("Input Monitoring", "ok", ""),
    ("Post events", "ok", ""),
    ("Accessibility", "ok", ""),
    ("Microphone", "ok", ""),
]


def _clear_keys(monkeypatch):
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "CLAUDE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "TYPESAFE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_doctor_all_good(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert doctor_fixes(ALL_OK, {"openrouter", "openai"}, set(), Config()) == []
    assert doctor_notes(Config()) == []


def test_doctor_explains_missing_permissions_and_keys(monkeypatch):
    _clear_keys(monkeypatch)
    perms = [("Screen Recording", "MISSING", ""), ("Accessibility", "ok", ""), ("Microphone", "DENIED", "")]
    fixes = doctor_fixes(perms, set(), set(), Config(), host_app="Terminal")
    text = "\n".join(fixes)
    assert len(fixes) == 3
    assert "Screen Recording is off" in text and "turn on Terminal" in text
    assert "Privacy_ScreenCapture" in text
    assert "Microphone is blocked for Terminal" in text
    assert "No model is reachable" in text and "fake:demo" in text
    assert not any("MISSING" in f for f in fixes)
    assert "offline 'local' checker" in doctor_notes(Config())[0]


def test_doctor_points_to_a_model_you_have_a_key_for(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    fixes = doctor_fixes(ALL_OK, {"gemini"}, set(), Config(provider="anthropic:claude-haiku-5-5"))
    assert any("needs ANTHROPIC_API_KEY" in f and "--provider gemini:" in f for f in fixes)


def test_doctor_local_server_counts_as_a_model(monkeypatch):
    _clear_keys(monkeypatch)
    fixes = doctor_fixes(ALL_OK, set(), {"ollama"}, Config(provider="ollama:llama3", decider="local"))
    assert fixes == []


def test_serve_falls_back_to_local_decider(monkeypatch):
    _clear_keys(monkeypatch)
    cfg = Config(provider="fake:demo", decider="openai:gpt-6-luna")
    notes = serve_notes(cfg)
    assert cfg.decider == "local" and len(notes) == 1 and "offline" in notes[0]
    cfg = Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="local")
    assert "OPENROUTER_API_KEY" in serve_notes(cfg)[0]


def test_serve_dictates_with_deepseek_only_when_it_is_the_planner(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    cfg = Config(provider="deepseek:deepseek-flash", decider="local")
    assert any("deepseek:asr" in n for n in serve_notes(cfg)) and cfg.stt == "deepseek:asr"
    other = Config(provider="fake:demo", decider="local")  # voice never goes to a vendor the app did not name
    serve_notes(other)
    assert other.stt == Config().stt
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    cfg = Config(provider="deepseek:deepseek-flash", decider="local")
    serve_notes(cfg)
    assert cfg.stt == Config().stt


def test_serve_says_where_the_key_came_from(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_OR_KEY)
    monkeypatch.setenv("OPENSKYDIVE_APP_KEYS", "OPENROUTER_API_KEY")
    notes = serve_notes(Config(provider="openrouter:x/y", decider="local"))
    assert notes == ["model openrouter:x/y uses OPENROUTER_API_KEY, from OpenSkydive.app (Keychain)"]
    assert not any("sk-or" in n for n in notes)
    monkeypatch.delenv("OPENSKYDIVE_APP_KEYS")
    assert serve_notes(Config(provider="openrouter:x/y", decider="local"))[0].endswith("from this environment")


def test_serve_without_key_says_who_should_supply_it(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENSKYDIVE_APP_KEYS", "")  # started by the app, nothing saved
    assert "not saved in OpenSkydive.app" in serve_notes(Config(provider="openrouter:x/y", decider="local"))[0]
    monkeypatch.delenv("OPENSKYDIVE_APP_KEYS")  # started by hand
    note = serve_notes(Config(provider="openrouter:x/y", decider="local"))[0]
    assert "export OPENROUTER_API_KEY=" in note and "reach only the brain the app starts" in note


class _Run:
    def __init__(self, provider, has_key):
        self.provider, self.has_key, self.calls = provider, has_key, []

    def __call__(self, argv):
        from types import SimpleNamespace

        self.calls.append(argv)
        if argv[0].endswith("defaults"):
            return SimpleNamespace(returncode=0 if self.provider else 1, stdout=(self.provider or "") + "\n")
        return SimpleNamespace(returncode=0 if self.has_key else 44, stdout="")


def test_doctor_names_the_selected_model_and_its_key(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("OPENSKYDIVE_KEYCHAIN_SERVICE", "ai.openskydive.test")
    run = _Run("OpenRouter", True)
    app = app_selection(run)
    assert app == ("OpenRouter", True)
    keychain_call = run.calls[1]
    assert keychain_call[:2] == ["/usr/bin/security", "find-generic-password"]
    assert "-w" not in keychain_call and "-g" not in keychain_call  # never reads the secret
    assert keychain_call[keychain_call.index("-s") + 1] == "ai.openskydive.test"
    lines = selected_key_report(Config(provider="openrouter:x/y"), *app)
    assert lines[0] == "Selected model: openrouter:x/y. Its key OPENROUTER_API_KEY is NOT set in this terminal."
    assert "saved in the Keychain" in lines[1] and "only to the brain the app starts" in lines[1]

    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_OR_KEY)
    lines = selected_key_report(Config(provider="openrouter:x/y"), *app_selection(_Run("OpenRouter", False)))
    assert "available here (from $OPENROUTER_API_KEY)" in lines[0]
    assert "no OPENROUTER_API_KEY is saved in the app" in lines[1]
    assert not any("sk-or" in line for line in lines)

    assert selected_key_report(Config(provider="fake:demo"), *app_selection(_Run("Demo", True))) == [
        "Selected model: fake:demo (needs no key)",
        "OpenSkydive.app uses Demo, which needs no key.",
    ]
    assert app_selection(_Run(None, True)) == (None, None)  # app never opened


def test_brain_exits_when_the_app_closes_its_stdin(monkeypatch):
    import os
    import signal
    import threading

    fired = threading.Event()
    monkeypatch.setattr(os, "kill", lambda pid, sig: fired.set() if sig == signal.SIGTERM else None)
    r, w = os.pipe()
    exit_with_app(os.fdopen(r, "rb"))
    assert not fired.wait(0.2)  # the app is still there
    os.close(w)  # the app went away
    assert fired.wait(2)


def test_serve_parser_accepts_provider_flags():
    args = build_parser().parse_args(["serve", "--port", "9999", "--provider", "fake:demo", "--decider", "local"])
    assert args.port == 9999 and args.provider == "fake:demo"


def test_serve_treats_off_and_none_pointer_as_disabled(monkeypatch, capsys):
    async def fake_serve(*args, **kwargs):
        return None

    monkeypatch.setattr("openskydive.server.serve", fake_serve)
    for value in ("off", "none"):
        args = build_parser().parse_args(["serve", "--provider", "fake:demo", "--decider", "local", "--pointer", value])
        assert args.func(args) in (None, 0)
    captured = capsys.readouterr()
    assert "unknown pointer" not in captured.err and captured.out.count("brain listening on") == 2


def test_demo_script_is_valid_and_harmless():
    parsed = parse_all(DEMO_SCRIPT, width=1280, height=800)
    assert all(isinstance(p, Command) for p in parsed), parsed
    assert [p.verb for p in parsed] == ["say", "move", "click", "type", "done"]
    assert get_provider("fake:demo", Config()).scripts == [DEMO_SCRIPT]


def _frame(seq=1):
    buf = BytesIO()
    Image.new("RGB", (1280, 800), "white").save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def _send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


def test_demo_runs_end_to_end_in_dry_run():
    """What the app's "Try a dry run" button does, with no key and no network."""

    async def run():
        hub = Hub(Config(provider="fake:demo", decider="local"))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await _send(ws, "session.create", mode="dry-run", modes=["dry-run"])
                await ws.send(_frame())
                await _send(ws, "input.text.append", text="show me a dry run")
                lines, said = [], []
                async with asyncio.timeout(10):
                    while True:
                        ev = json.loads(await ws.recv())
                        d = ev["data"]
                        if ev["type"] == "computer.commands":
                            for c in d["cmds"]:
                                lines.append(c["line"])
                                await _send(
                                    ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)]
                                )
                        elif ev["type"] == "say":
                            said.append(d["text"])
                        elif ev["type"] == "error":
                            raise AssertionError(d)
                        elif ev["type"] == "task.updated" and d["state"] in ("done", "stopped"):
                            assert d["state"] == "done", d
                            break
                return lines, said

    lines, said = asyncio.run(run())
    assert any(line.startswith("click") for line in lines)
    assert any(line.startswith("type") for line in lines)


@asynccontextmanager
async def _session(cfg, mode):
    hub = Hub(cfg)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await _send(ws, "session.create", mode=mode, modes=["dry-run", "background", "drive"], drive_consent=True)
            await ws.send(_frame())
            async with asyncio.timeout(5):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            yield ws, next(iter(hub.sessions))


@pytest.mark.parametrize("mode", ["background", "drive"])
def test_scripted_model_never_acts_outside_dry_run(mode):
    """Demo picked, Drive allowed: the scripted click and typing must not reach a real app."""

    async def run():
        async with _session(Config(provider="fake:demo", decider="local"), mode) as (ws, s):
            await _send(ws, "input.text.append", text="hi")
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    assert ev["type"] != "computer.commands", ev
                    if ev["type"] == "error":
                        assert ev["data"]["code"] == "dry_run_only", ev
                        assert "dry-run only" in ev["data"]["message"]
                        break
            # The MCP/control path and a per-task provider override are refused too.
            with pytest.raises(DryRunOnly):
                await s.call("run_task", text="hi", mode=mode)
            assert s.job is None and s.mode == mode

    asyncio.run(run())


def test_per_task_scripted_provider_refused_outside_dry_run():
    async def run():
        async with _session(Config(provider="openrouter:some/model", decider="local"), "background") as (_, s):
            with pytest.raises(DryRunOnly):
                await s.call("run_task", text="hi", provider="fake:demo")
            assert s.job is None

    asyncio.run(run())


def test_scripted_sink_refuses_each_line_outside_dry_run():
    """Defence in depth: even if the mode changed mid-task, scripted lines stay unsent."""
    s = Session(Config())
    s.mode = "background"
    res = asyncio.run(WireSink(s, scripted=True).execute(parse_line("click 640 360"), None))
    assert res.error == "dry_run_only"
    s.tasks.close()


def test_serve_explains_a_busy_port_on_any_platform(monkeypatch, capsys):
    import errno

    import openskydive.server as server

    async def busy(*args, **kwargs):
        raise OSError(errno.EADDRINUSE, "address already in use")

    monkeypatch.setattr(server, "serve", busy)
    assert main(["serve", "--port", "8799", "--provider", "fake:demo"]) == 2
    assert "port 8799 is already in use" in capsys.readouterr().err


def test_cli_refuses_live_with_scripted_model(capsys):
    assert main(["run", "--live", "--yes-live", "--provider", "fake:demo", "--text", "hi", "--no-tap"]) == 2
    assert "dry-run only" in capsys.readouterr().out


def test_cli_live_without_a_terminal_aborts_cleanly(monkeypatch, capsys):
    """--live with no terminal for the confirmation aborts instead of raising EOFError."""

    def no_tty(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_tty)
    assert main(["run", "--live", "--provider", "openai:gpt-test", "--text", "hi", "--no-tap"]) == 2
    assert "no terminal" in capsys.readouterr().out


def test_voice_that_stays_on_this_mac_is_never_moved_to_deepseek(monkeypatch):
    """whisper-local needs no key, so the DeepSeek dictation fallback never
    replaces it: the audio stays on this Mac even with DeepSeek as the planner."""
    _clear_keys(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    cfg = Config(provider="deepseek:deepseek-flash", decider="local", stt="whisper-local")
    notes = serve_notes(cfg)
    assert cfg.stt == "whisper-local" and not any("deepseek:asr" in n for n in notes)
    # No DeepSeek key: DeepSeek is not used for anything, voice included.
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    cfg = Config(provider="deepseek:deepseek-flash", decider="local")
    serve_notes(cfg)
    assert cfg.stt == Config().stt
