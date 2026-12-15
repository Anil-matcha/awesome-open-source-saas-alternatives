"""Vercel AI Gateway provider, live model catalogs and Ollama thinking off.

Every network peer here is a fake HTTP server on 127.0.0.1; any other
connection fails the test (`offline`)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openskydive import catalog
from openskydive.cli import main
from openskydive.config import Config, load_config
from openskydive.providers import get_provider
from openskydive.providers.base import Frame, Message, ProviderError, ToolSpec
from openskydive.providers.openai_compatible import is_ollama
from openskydive.providers.vercel import tool_call_line

KEY = "vck_test0000secret0000value0000"
OR_KEY = "sk-or-v1-test0000secret0000value"
FRAME = Frame(b"\xff\xd8jpeg", 320, 200, 0.0)
CLICK = ToolSpec(
    "click",
    "Click at a point",
    {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["x", "y"]},
)


def _loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) else address
    return host in ("127.0.0.1", "::1", "localhost")


@pytest.fixture
def offline(monkeypatch):
    """Block every connection and name lookup that is not loopback."""
    real_connect, real_gai = socket.socket.connect, socket.getaddrinfo
    blocked: list = []

    def connect(self, address):
        if not _loopback(address):
            blocked.append(address)
            raise OSError(f"network blocked in test: {address}")
        return real_connect(self, address)

    def getaddrinfo(host, *a, **kw):
        h = host.decode() if isinstance(host, bytes) else host
        if h is not None and not _loopback((h,)):
            blocked.append(h)
            raise socket.gaierror(f"name lookup blocked in test: {h}")
        return real_gai(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return blocked


class FakeServer:
    """Loopback HTTP server. `routes[(method, path)]` -> callable(body) ->
    (status, content_type, bytes). Records every request."""

    def __init__(self):
        self.requests: list[dict] = []
        self.routes: dict = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self, method):
                n = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(n) if n else b""
                body = json.loads(raw) if raw else None
                outer.requests.append(
                    {"method": method, "path": self.path, "headers": dict(self.headers), "body": body}
                )
                route = outer.routes.get((method, self.path))
                status, ctype, data = route(body) if route else (404, "application/json", b'{"error":"nope"}')
                self.send_response(status)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.close()


def sse(*events) -> tuple[int, str, bytes]:
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return 200, "text/event-stream", text.encode()


def collect(provider, **kw) -> str:
    async def go():
        return "".join([t async for t in provider.stream([Message("user", "click Apply")], **kw)])

    return asyncio.run(go())


# ------------------------------------------------------------------ Vercel
def tool_call_events(name="click", args='{"x": 120, "y": 340}'):
    half = len(args) // 2
    return (
        {"choices": [{"delta": {"role": "assistant", "content": "Clicking Apply."}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": name, "arguments": args[:half]},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[half:]}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        },
        {"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 12}},
    )


def vercel_cfg(monkeypatch, server) -> Config:
    monkeypatch.setenv("AI_GATEWAY_API_KEY", KEY)
    monkeypatch.setenv("OPENSKYDIVE_VERCEL_BASE_URL", server.url + "/v1")
    return Config()


def test_vercel_chat_with_image_and_tool_call_round_trip(offline, server, monkeypatch):
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse(*tool_call_events())
    p = get_provider("vercel:google/gemini-3.1-flash-lite", vercel_cfg(monkeypatch, server))
    out = collect(p, images=[FRAME], tools=[CLICK])
    assert out.splitlines()[-1] == "click 120 340"
    assert out.startswith("Clicking Apply.")
    (req,) = server.requests
    assert req["headers"]["authorization"] == f"Bearer {KEY}"
    body = req["body"]
    assert body["model"] == "google/gemini-3.1-flash-lite" and body["stream"] is True
    parts = body["messages"][-1]["content"]
    assert parts[0]["type"] == "image_url" and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert parts[1] == {"type": "text", "text": "click Apply"}
    assert body["tools"][0]["function"]["name"] == "click" and body["tool_choice"] == "auto"
    assert p.timing.input_tokens == 900 and p.timing.output_tokens == 12
    assert offline == []


def test_vercel_needs_a_named_model_and_a_key(monkeypatch):
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    with pytest.raises(ValueError, match="needs a model"):
        get_provider("vercel:", Config())
    p = get_provider("vercel:openai/gpt-6-luna", Config())
    assert p.base_url == "https://ai-gateway.vercel.sh/v1"
    with pytest.raises(ProviderError, match="AI_GATEWAY_API_KEY"):
        collect(p)


def test_vercel_errors_never_carry_the_key(offline, server, monkeypatch, caplog):
    echo = {"error": {"message": f"invalid key {KEY} (Authorization: Bearer {KEY})", "type": "auth"}}
    server.routes[("POST", "/v1/chat/completions")] = lambda body: (401, "application/json", json.dumps(echo).encode())
    p = get_provider("vercel:a/b", vercel_cfg(monkeypatch, server))
    with pytest.raises(ProviderError) as exc:
        collect(p)
    assert KEY not in str(exc.value) and "401" in str(exc.value)
    # In-stream errors are scrubbed too.
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse({"error": echo["error"]})
    with pytest.raises(ProviderError) as exc:
        collect(p)
    assert KEY not in str(exc.value)
    assert KEY not in caplog.text


def test_tool_call_lines_follow_the_declared_argument_order():
    assert tool_call_line("click", '{"y": 2, "x": 1}', [CLICK]) == "click 1 2"
    assert tool_call_line("type", '{"text": "hi \\"you\\""}') == 'type "hi \\"you\\""'
    assert tool_call_line("scroll", '{"x": 1.0, "y": 2, "dx": 0, "dy": -3}') == "scroll 1 2 0 -3"
    assert tool_call_line("act", '{"line": "press cmd+t"}') == "press cmd+t"
    assert tool_call_line("done", "not json") == "done"


def test_run_dry_run_with_vercel_against_the_fake_gateway(offline, server, monkeypatch, tmp_path, capsys):
    """Done check: `openskydive run --provider vercel:<model>` plans in dry run
    through the fake gateway (tool call turn, then a text turn)."""
    from test_voice_local import _fake_capture

    turns = iter(
        [
            tool_call_events(args='{"x": 40, "y": 50}'),
            ({"choices": [{"delta": {"content": 'done "clicked Apply"\n'}}]},),
        ]
    )
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse(*next(turns))
    vercel_cfg(monkeypatch, server)
    monkeypatch.setattr("openskydive.act.backend.live_backend", lambda: pytest.fail("unexpected live input"))
    conf = tmp_path / "c.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\nruns_dir = "{(tmp_path / "runs").as_posix()}"\n')
    _fake_capture(monkeypatch)
    code = main(
        [
            "run",
            "--config",
            str(conf),
            "--provider",
            "vercel:openai/gpt-6-luna",
            "--decider",
            "local",
            "--no-tap",
            "--text",
            "click Apply",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "dry-run" in out and "cmd 1.1  click 40 50" in out and "would post: mouse_move(40.5,50.5)" in out
    assert "result: done after 2 turn(s)" in out and "clicked Apply" in out
    assert len(server.requests) == 2 and KEY not in out
    assert offline == []


# ---------------------------------------------------------------- catalogs
OR_BODY = {
    "data": [
        {
            "id": "google/gemini-3.1-flash-lite",
            "name": "Gemini 3.1 Flash Lite",
            "context_length": 1000000,
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
            "supported_parameters": ["tools", "max_tokens"],
        },
        {
            "id": "text/only",
            "name": "Text only",
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "supported_parameters": ["tools"],
        },
        {
            "id": "vision/no-tools",
            "architecture": {"input_modalities": ["image", "text"], "output_modalities": ["text"]},
            "supported_parameters": ["max_tokens"],
        },
        {
            "id": "image/maker",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
            "supported_parameters": ["tools"],
        },
    ]
}
VERCEL_BODY = {
    "object": "list",
    "data": [
        {
            "id": "openai/gpt-6-luna",
            "name": "GPT-6 Luna",
            "type": "language",
            "context_window": 400000,
            "tags": ["vision", "tool-use", "reasoning"],
            "modalities": {"input": ["text", "image"], "output": ["text"]},
        },
        {
            "id": "alibaba/qwen-3-14b",
            "type": "language",
            "tags": ["tool-use"],
            "modalities": {"input": ["text"], "output": ["text"]},
        },
        {
            "id": "alibaba/happywan",
            "type": "video",
            "tags": ["vision"],
            "modalities": {"input": ["text", "image"], "output": ["video"]},
        },
        {"id": "xai/grok-vision", "type": "language", "tags": ["vision"], "supported_parameters": ["tools"]},
    ],
}


def catalog_cfg(monkeypatch, server, tmp_path) -> Config:
    monkeypatch.setenv("OPENSKYDIVE_OPENROUTER_BASE_URL", server.url + "/api/v1")
    monkeypatch.setenv("OPENSKYDIVE_VERCEL_BASE_URL", server.url + "/v1")
    server.routes[("GET", "/api/v1/models")] = lambda _: (200, "application/json", json.dumps(OR_BODY).encode())
    server.routes[("GET", "/v1/models")] = lambda _: (200, "application/json", json.dumps(VERCEL_BODY).encode())
    return Config(data_dir=str(tmp_path))


def test_catalogs_filter_to_models_that_take_images_and_call_tools(offline, server, monkeypatch, tmp_path):
    cfg = catalog_cfg(monkeypatch, server, tmp_path)
    tested = tmp_path / "tested.json"
    tested.write_text(json.dumps({"models": {"openrouter": ["google/gemini-3.1-flash-lite"], "vercel": []}}))
    cat = catalog.load("openrouter", cfg, tested_path=tested)
    assert [m.id for m in cat.models] == ["google/gemini-3.1-flash-lite", "text/only", "vision/no-tools"]
    (m,) = cat.filtered(vision=True, tools=True)
    assert m.id == "google/gemini-3.1-flash-lite" and m.tested and m.context == 1000000
    v = catalog.load("vercel", cfg, tested_path=tested)
    assert [m.id for m in v.filtered(vision=True, tools=True)] == ["openai/gpt-6-luna", "xai/grok-vision"]
    assert not any(m.tested for m in v.models)
    assert offline == []


def test_catalog_request_carries_no_key_even_when_keys_are_set(offline, server, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    monkeypatch.setenv("AI_GATEWAY_API_KEY", KEY)
    cfg = catalog_cfg(monkeypatch, server, tmp_path)
    catalog.load("openrouter", cfg)
    catalog.load("vercel", cfg)
    assert len(server.requests) == 2
    for req in server.requests:
        assert req["method"] == "GET" and req["body"] is None
        names = {k.lower() for k in req["headers"]}
        assert "authorization" not in names and "cookie" not in names and "x-api-key" not in names
        assert KEY not in json.dumps(req) and OR_KEY not in json.dumps(req)


def test_catalog_cache_fresh_stale_and_offline_fallback(offline, server, monkeypatch, tmp_path):
    cfg = catalog_cfg(monkeypatch, server, tmp_path)
    t0 = 1_797_000_000.0
    first = catalog.load("openrouter", cfg, now=lambda: t0)
    assert first.source == "network" and catalog.cache_path(cfg, "openrouter").is_file()
    # Under 24 h: served from the cache, no request.
    again = catalog.load("openrouter", cfg, now=lambda: t0 + 3600)
    assert again.source == "cache" and len(server.requests) == 1
    # Over 24 h: fetched again.
    later = catalog.load("openrouter", cfg, now=lambda: t0 + catalog.TTL_S + 1)
    assert later.source == "network" and len(server.requests) == 2
    # Network fails: the stale cache, with its date.
    server.routes[("GET", "/api/v1/models")] = lambda _: (503, "application/json", b"{}")
    stale = catalog.load("openrouter", cfg, now=lambda: t0 + 3 * catalog.TTL_S)
    assert stale.source.startswith("stale cache") and "503" in stale.source
    assert stale.fetched_at == t0 + catalog.TTL_S + 1 and stale.date.endswith("UTC")
    assert [m.id for m in stale.models] == [m.id for m in first.models]


def test_catalog_with_no_network_and_no_cache_is_a_plain_error(offline, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENSKYDIVE_OPENROUTER_BASE_URL", "http://127.0.0.1:9/api/v1")  # discard port: refused
    with pytest.raises(catalog.CatalogError, match="no cached copy"):
        catalog.load("openrouter", Config(data_dir=str(tmp_path)))


def test_models_command_lists_only_qualifying_models(offline, server, monkeypatch, tmp_path, capsys):
    """Done check: `openskydive models --provider openrouter --vision --tools`."""
    catalog_cfg(monkeypatch, server, tmp_path)
    conf = tmp_path / "c.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\n')
    assert main(["models", "--config", str(conf), "--provider", "openrouter", "--vision", "--tools"]) == 0
    out = capsys.readouterr().out
    assert "openrouter:google/gemini-3.1-flash-lite" in out
    assert "text/only" not in out and "vision/no-tools" not in out and "image/maker" not in out
    assert "1 of 3" in out
    assert main(["models", "--config", str(conf), "--provider", "vercel", "--vision", "--tools", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["vendor"] == "vercel" and [m["id"] for m in data["models"]] == ["openai/gpt-6-luna", "xai/grok-vision"]
    assert all(m["vision"] and m["tools"] for m in data["models"]) and data["source"] == "network"


def test_committed_tested_list_is_valid():
    data = json.loads(catalog.TESTED_FILE.read_text())
    assert set(data["models"]) == set(catalog.CATALOG_VENDORS)
    assert all(isinstance(ids, list) for ids in data["models"].values())


# ------------------------------------------------------------------ Ollama
def ollama_cfg(server, tmp_path, think_toml: str = "") -> Config:
    conf = tmp_path / "c.toml"
    conf.write_text(f'[base_urls]\nollama = "{server.url}/v1"\n' + think_toml)
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse(
        {"choices": [{"delta": {"content": "click 1 2\n"}}]}
    )
    return load_config(conf)


def test_ollama_turns_thinking_off_by_default(offline, server, tmp_path):
    p = get_provider("ollama:qwen3-vl:8b", ollama_cfg(server, tmp_path))
    assert collect(p, images=[FRAME]) == "click 1 2\n"
    body = server.requests[0]["body"]
    # /v1 shape (reasoning_effort) and native shape (think) both say off.
    assert body["reasoning_effort"] == "none" and body["think"] is False
    assert "authorization" not in {k.lower() for k in server.requests[0]["headers"]}


def test_ollama_think_override_all_models_and_per_model(offline, server, tmp_path):
    p = get_provider("ollama:qwen3-vl:8b", ollama_cfg(server, tmp_path, "[ollama]\nthink = true\n"))
    collect(p)
    assert "think" not in server.requests[-1]["body"] and "reasoning_effort" not in server.requests[-1]["body"]
    cfg = ollama_cfg(server, tmp_path, '[ollama]\nthink = ["qwen3-vl:8b"]\n')
    collect(get_provider("ollama:qwen3-vl:8b", cfg))
    assert "think" not in server.requests[-1]["body"]
    collect(get_provider("ollama:gemma4:4b", cfg))
    assert server.requests[-1]["body"]["think"] is False


def test_ollama_think_config_is_validated(tmp_path):
    conf = tmp_path / "c.toml"
    conf.write_text('[ollama]\nthink = "yes"\n')
    with pytest.raises(ValueError, match="ollama.think"):
        load_config(conf)
    conf.write_text("[ollama]\nthinking = true\n")
    with pytest.raises(ValueError, match="unknown keys"):
        load_config(conf)


def test_ollama_is_detected_by_spec_or_its_loopback_port():
    assert is_ollama("ollama", "http://192.168.1.4:11434/v1")
    assert is_ollama("openai-compatible", "http://127.0.0.1:11434/v1")
    assert is_ollama("openai-compatible", "http://localhost:11434/v1")
    assert not is_ollama("openai-compatible", "http://127.0.0.1:8000/v1")
    assert not is_ollama("lmstudio", "http://localhost:1234/v1")
    assert not is_ollama("openai-compatible", "https://example.com:11434/v1")
    # Other compatible servers get no Ollama fields.
    p = get_provider("lmstudio:qwen", Config())
    body = p.payload([Message("user", "hi")], [], 10)
    assert "think" not in body and "reasoning_effort" not in body


def test_doctor_lists_the_vercel_key_by_name_only(monkeypatch, capsys):
    from openskydive import cli

    monkeypatch.setenv("AI_GATEWAY_API_KEY", KEY)
    monkeypatch.setattr(cli, "_perm_checks", lambda: [])
    monkeypatch.setattr(cli, "app_selection", lambda *a, **k: (None, None))

    async def no_local(cfg):
        return []

    monkeypatch.setattr(cli, "_local_servers", no_local)
    monkeypatch.setattr(cli, "_port_open", lambda *a: False)
    monkeypatch.setattr(cli, "pointer_check", lambda cfg: ("off", None))
    monkeypatch.setattr(cli, "voice_check", lambda cfg: ("fake", None))
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda cfg: ("none", None))
    monkeypatch.setattr(cli, "load_config", lambda *a, **k: Config(provider="vercel:openai/gpt-6-luna"))
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "vercel" in out and "found in $AI_GATEWAY_API_KEY" in out and KEY not in out
    assert "Its key AI_GATEWAY_API_KEY is available here" in out


def test_vercel_key_shape_is_redacted():
    from openskydive.redact import redact

    assert redact("bad key vck_AbCdEf0123456789xyz here") == "bad key [redacted] here"


def test_cache_dates_are_utc():
    cat = catalog.Catalog("openrouter", [], 0.0, "cache")
    assert cat.date == "1970-01-01 00:00 UTC"
