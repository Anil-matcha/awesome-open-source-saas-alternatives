"""Offline unit tests for Gemini Live and Gemini Computer Use providers.

All HTTP and WebSocket traffic is mocked; no network access is used.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from websockets.exceptions import ConnectionClosedOK
from websockets.frames import Close

from openskydive.commands import Command, parse_line
from openskydive.config import Config
from openskydive.providers import _http
from openskydive.providers.base import Frame, Message, Provider, ProviderError, ToolSpec
from openskydive.providers.gemini_computer_use import (
    DEFAULT_ENVIRONMENT,
    DEFAULT_MODEL as CU_DEFAULT_MODEL,
    GeminiComputerUseProvider,
    action_to_lines,
    build_payload,
    create as create_cu,
    denormalize_coord,
    denormalize_magnitude,
    denormalize_point,
    normalize_gemini_key,
)
from openskydive.providers.gemini_live import (
    DEFAULT_MODEL as LIVE_DEFAULT_MODEL,
    RESUMPTION_HANDLE_TTL_S,
    GeminiLiveProvider,
    LiveSessionConfig,
    build_setup_message,
    build_ws_url,
    create as create_live,
)

FRAME_1280 = Frame(jpeg=b"\xff\xd8\xff\xd9", width=1280, height=800, t=1.0, seq=1)
FRAME_1440 = Frame(jpeg=b"\xff\xd8\xff\xd9", width=1440, height=900, t=2.0, seq=2)


@contextmanager
def mock_http(handler):
    """Replace the pooled httpx client in `_http` with a MockTransport client."""
    orig = dict(_http._clients)
    _http._clients.clear()
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch.object(_http, "client", return_value=mock_client):
        try:
            yield mock_client
        finally:
            asyncio.run(mock_client.aclose())
            _http._clients.clear()
            _http._clients.update(orig)


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


# ---------------------------------------------------------------------------
# Protocol conformance & factory tests
# ---------------------------------------------------------------------------


def test_protocol_and_factories(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    cfg = Config()

    cu = create_cu("", cfg)
    assert isinstance(cu, Provider)
    assert cu.model == CU_DEFAULT_MODEL
    assert cu.name == f"gemini-computer-use:{CU_DEFAULT_MODEL}"
    assert cu.supports_images is True
    assert cu.supports_audio_in is False

    cu_custom = create_cu("models/gemini-4-carbon", cfg)
    assert cu_custom.model == "gemini-4-carbon"

    live = create_live("", cfg)
    assert isinstance(live, Provider)
    assert live.model == LIVE_DEFAULT_MODEL
    assert live.name == f"gemini-live:{LIVE_DEFAULT_MODEL}"
    assert live.supports_images is True
    assert live.supports_audio_in is True


def test_missing_api_key_raises_provider_error():
    async def _run():
        cu = GeminiComputerUseProvider(api_key=None)
        with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
            async for _ in cu.stream([Message("user", "click search")], images=[FRAME_1280]):
                pass

        live = GeminiLiveProvider(api_key=None)
        with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
            async for _ in live.stream([Message("user", "hello")]):
                pass

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 0-999 grid mapping tests
# ---------------------------------------------------------------------------


def test_grid_denormalize_points_and_bounds():
    assert denormalize_point(0, 0, 1280, 800) == (0, 0)
    assert denormalize_point(500, 500, 1280, 800) == (640, 400)
    assert denormalize_point(999, 999, 1280, 800) == (1278, 799)

    # Edge / out-of-range coordinates clamp strictly inside [0, size - 1].
    assert denormalize_point(-25, -1, 1280, 800) == (0, 0)
    assert denormalize_point(1000, 1500, 1280, 800) == (1278, 799)
    assert denormalize_coord(999, 1) == 0

    # Non-16:10 display dimensions.
    assert denormalize_point(250, 750, 1440, 900) == (360, 675)
    assert denormalize_point(999, 999, 1440, 900) == (1438, 899)

    # Scroll magnitude scaling.
    assert denormalize_magnitude(300, 800) == 240
    assert denormalize_magnitude(1, 800) >= 1
    assert denormalize_magnitude(1000, 800) == 800

    for bad in (float("nan"), float("inf"), True, "500"):
        with pytest.raises(ValueError):
            denormalize_coord(bad, 1280)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        denormalize_coord(500, 0)


# ---------------------------------------------------------------------------
# Action-to-line conversion tests (and round-trip validation via commands.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "args", "expected"),
    [
        ("click", {"x": 500, "y": 250, "intent": "Click search"}, ["click 640 200"]),
        ("click_at", {"x": 0, "y": 999}, ["click 0 799"]),
        ("double_click", {"x": 100, "y": 200}, ["double 128 160"]),
        ("triple_click", {"x": 100, "y": 200}, ["click 128 160 left x3"]),
        ("right_click", {"x": 250, "y": 500}, ["click 320 400 right"]),
        ("middle_click", {"x": 250, "y": 500}, ["click 320 400 middle"]),
        ("move", {"x": 750, "y": 125}, ["move 960 100"]),
        ("hover_at", {"x": 750, "y": 125}, ["move 960 100"]),
        (
            "drag_and_drop",
            {"start_x": 100, "start_y": 200, "end_x": 500, "end_y": 600},
            ["drag 128 160 640 480"],
        ),
        (
            "drag_and_drop",
            {"x": 100, "y": 200, "destination_x": 500, "destination_y": 600},
            ["drag 128 160 640 480"],
        ),
        (
            "scroll",
            {"x": 500, "y": 500, "direction": "down", "magnitude_in_pixels": 300},
            ["scroll 640 400 0 240"],
        ),
        (
            "scroll",
            {"x": 500, "y": 500, "direction": "up", "magnitude_in_pixels": 250},
            ["scroll 640 400 0 -200"],
        ),
        (
            "scroll",
            {"x": 500, "y": 500, "direction": "right", "magnitude_in_pixels": 250},
            ["scroll 640 400 320 0"],
        ),
        (
            "scroll",
            {"x": 500, "y": 500, "direction": "left", "magnitude_in_pixels": 250},
            ["scroll 640 400 -320 0"],
        ),
        (
            "scroll_document",
            {"direction": "down", "magnitude": 500},
            ["scroll 640 400 0 400"],
        ),
        (
            "type",
            {"text": 'hello "world"', "press_enter": True},
            ['type "hello \\"world\\""', "press return"],
        ),
        (
            "type",
            {"x": 500, "y": 100, "text": "OpenSkydive", "clear_before_typing": True},
            [
                "click 640 80",
                "press ctrl+a" if sys.platform == "win32" else "press cmd+a",
                "press delete",
                'type "OpenSkydive"',
            ],
        ),
        ("press_key", {"key": "Enter"}, ["press return"]),
        ("press_key", {"key": "BackSpace"}, ["press backspace" if sys.platform == "win32" else "press delete"]),
        ("press_key", {"key": "Delete"}, ["press forwarddelete"]),
        ("press_key", {"key": "ArrowUp"}, ["press up"]),
        ("press_key", {"key": " "}, ["press space"]),
        ("hotkey", {"keys": ["Meta", "Shift", "t"]}, ["press cmd+shift+t"]),
        ("key_combination", {"keys": "Control_L+c"}, ["press control+c"]),
        ("key_down", {"key": "Shift_L"}, ["hold shift"]),
        ("key_up", {"key": "Shift_L"}, ["release shift"]),
        ("wait", {"seconds": 1.5}, ["wait 1500"]),
        ("wait", {"seconds": 99}, ["wait 10000"]),
        ("wait_5_seconds", {}, ["wait 5000"]),
    ],
)
def test_action_to_lines_supported_actions(action, args, expected):
    lines = action_to_lines(action, args, width=1280, height=800)
    assert lines == expected
    for line in lines:
        parsed = parse_line(line, width=1280, height=800)
        assert isinstance(parsed, Command), f"failed to parse {line!r}: {parsed!r}"


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("take_screenshot", {"intent": "Refresh view"}),
        ("navigate", {"url": "https://example.com"}),
        ("go_back", {}),
        ("go_forward", {}),
        ("open_app", {"app_name": "Safari"}),
        ("list_apps", {}),
        ("long_press", {"x": 200, "y": 300, "seconds": 2}),
        ("completely_unknown_future_action", {"foo": "bar", "intent": "Try new thing"}),
        ("click", {"intent": "Missing coordinates"}),
        ("press_key", {"key": "HyperKey999"}),
        ("hotkey", {"keys": ["cmd", "NotARealKey"]}),
        ("scroll", {"x": 500, "y": 500, "direction": "diagonal"}),
        ("type", {"text": ""}),
    ],
)
def test_unsupported_and_unknown_actions_become_say_lines(action, args):
    lines = action_to_lines(action, args, width=1280, height=800)
    assert len(lines) == 1
    assert lines[0].startswith('say "')
    parsed = parse_line(lines[0], width=1280, height=800)
    assert isinstance(parsed, Command)
    assert parsed.verb == "say"
    assert action in parsed.args["text"]


def test_safety_decision_handling():
    blocked = action_to_lines(
        "click",
        {
            "x": 500,
            "y": 500,
            "safety_decision": {"decision": "blocked", "explanation": "Disallowed site"},
        },
        width=1280,
        height=800,
    )
    assert len(blocked) == 1 and blocked[0].startswith('say "Blocked action click')

    confirm = action_to_lines(
        "click",
        {
            "x": 500,
            "y": 500,
            "safety_decision": {
                "decision": "require_confirmation",
                "explanation": "Sends payment",
            },
        },
        width=1280,
        height=800,
    )
    assert len(confirm) == 1 and "Confirmation required" in confirm[0]

    allowed = action_to_lines(
        "click",
        {
            "x": 500,
            "y": 500,
            "safety_decision": {"decision": "require_confirmation", "explanation": "Ok"},
        },
        width=1280,
        height=800,
        require_confirmation_blocks=False,
    )
    assert allowed == ["click 640 400"]


def test_normalize_gemini_key_aliases():
    assert normalize_gemini_key("Control_L") == "control"
    assert normalize_gemini_key("Super_L") == "cmd"
    assert normalize_gemini_key("Alt_R") == "rightoption"
    assert normalize_gemini_key("BackSpace") == ("backspace" if sys.platform == "win32" else "delete")
    assert normalize_gemini_key("Delete") == "forwarddelete"
    assert normalize_gemini_key("UnknownKeyXYZ") is None


# ---------------------------------------------------------------------------
# Mocked HTTP SSE tests for GeminiComputerUseProvider
# ---------------------------------------------------------------------------


def test_computer_use_stream_sse_and_request_shape():
    captured_requests: list[httpx.Request] = []

    class SSEStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            events = [
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Internal reasoning", "thought": True},
                                    {
                                        "functionCall": {
                                            "name": "click",
                                            "args": {"x": 500, "y": 250, "intent": "Focus search"},
                                        }
                                    },
                                ]
                            }
                        }
                    ]
                },
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "type",
                                            "args": {"text": "OpenSkydive", "press_enter": True},
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "teleport_cursor",
                                            "args": {"intent": "Unknown tool test"},
                                        }
                                    },
                                ]
                            }
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 45},
                },
            ]
            for ev in events:
                yield f"data: {json.dumps(ev)}\n\n".encode("utf-8")

    def handle(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, stream=SSEStream())

    async def _run():
        provider = GeminiComputerUseProvider(
            model="gemini-4-neon",
            api_key="super-secret-token",
            enable_prompt_injection_detection=True,
        )
        chunks = [
            chunk
            async for chunk in provider.stream(
                [Message("system", "Act safely."), Message("user", "Search for OpenSkydive")],
                images=[FRAME_1440],
                tools=[ToolSpec("yield_to_user", "Ask human")],
                max_tokens=512,
            )
        ]
        return provider, chunks

    with mock_http(handle):
        provider, chunks = asyncio.run(_run())

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.url.path.endswith("/models/gemini-4-neon:streamGenerateContent")
    assert req.url.params.get("alt") == "sse"
    assert "super-secret-token" not in str(req.url)
    assert req.headers.get("x-goog-api-key") == "super-secret-token"

    body = json.loads(req.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "Act safely."
    assert body["tools"][0] == {
        "computerUse": {
            "environment": DEFAULT_ENVIRONMENT,
            "enablePromptInjectionDetection": True,
        }
    }
    assert body["tools"][1]["functionDeclarations"][0]["name"] == "yield_to_user"
    assert body["contents"][-1]["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"

    # Thought text must never appear; 1440x900 mapping: (500, 250) -> (720, 225).
    joined = "".join(chunks)
    assert "Internal reasoning" not in joined
    lines = [ln for ln in joined.splitlines() if ln.strip()]
    assert lines[0] == "click 720 225"
    assert lines[1] == 'type "OpenSkydive"'
    assert lines[2] == "press return"
    assert lines[3].startswith('say "Unsupported Gemini action teleport_cursor')

    for ln in lines:
        assert isinstance(parse_line(ln, width=1440, height=900), Command)

    assert provider.timing.headers_at is not None
    assert provider.timing.first_token_at is not None
    assert provider.timing.done_at is not None
    assert provider.timing.input_tokens == 1200
    assert provider.timing.output_tokens == 45


def test_computer_use_error_does_not_leak_key():
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})

    async def _run():
        provider = GeminiComputerUseProvider(api_key="do-not-leak-me")
        with pytest.raises(ProviderError) as exc_info:
            async for _ in provider.stream([Message("user", "hi")], images=[FRAME_1280]):
                pass
        assert "do-not-leak-me" not in str(exc_info.value)

    with mock_http(handle):
        asyncio.run(_run())


def test_build_payload_minimal():
    payload = build_payload([], [])
    assert payload["contents"][0]["role"] == "user"
    assert payload["tools"][0]["computerUse"]["environment"] == DEFAULT_ENVIRONMENT


# ---------------------------------------------------------------------------
# Mocked WebSocket tests for GeminiLiveProvider & GeminiLiveSession
# ---------------------------------------------------------------------------


def test_live_ws_url_and_setup_payload():
    assert (
        build_ws_url("https://generativelanguage.googleapis.com/v1beta")
        == "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    )
    assert (
        build_ws_url("https://generativelanguage.googleapis.com/v1alpha")
        == "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
    )
    custom_ws = "wss://proxy.example/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    assert build_ws_url(custom_ws) == custom_ws

    cfg = LiveSessionConfig(
        compression_trigger_tokens=7000,
        compression_target_tokens=4000,
        silence_duration_ms=400,
        proactive_video=True,
    )
    msg = build_setup_message(
        "gemini-4-live",
        cfg,
        system_instruction="Be brief.",
        tools=[ToolSpec("act", "Execute an action")],
        max_tokens=400,
        resumption_handle="resume-tok-1",
    )
    setup = msg["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["generationConfig"]["maxOutputTokens"] == 400
    assert setup["outputAudioTranscription"] == {}
    assert setup["contextWindowCompression"] == {
        "slidingWindow": {"targetTokens": "4000"},
        "triggerTokens": "7000",
    }
    assert setup["sessionResumption"] == {"handle": "resume-tok-1"}
    assert setup["realtimeInputConfig"]["activityHandling"] == "START_OF_ACTIVITY_INTERRUPTS"
    assert setup["realtimeInputConfig"]["automaticActivityDetection"]["silenceDurationMs"] == 400
    assert setup["proactivity"] == {"proactiveAudio": True, "proactiveVideo": True}
    assert setup["tools"][0]["functionDeclarations"][0]["name"] == "act"


def test_live_stream_audio_frames_rate_limit_and_transcription():
    clock = FakeClock()
    audio_received: list[bytes] = []

    ws = AsyncMock()
    # Mix str and UTF-8 bytes frames as Gemini Live can send binary frames.
    ws.recv.side_effect = [
        json.dumps({"setupComplete": {}}),
        json.dumps(
            {
                "serverContent": {
                    "modelTurn": {
                        "parts": [
                            {"text": "hidden thought", "thought": True},
                            {
                                "inlineData": {
                                    "mimeType": "audio/pcm;rate=24000",
                                    "data": base64.b64encode(b"\x01\x02").decode("ascii"),
                                }
                            },
                        ]
                    },
                    "outputTranscription": {"text": "Clicking "},
                }
            }
        ).encode("utf-8"),
        json.dumps(
            {
                "serverContent": {
                    "outputTranscription": {"text": "search."},
                    "turnComplete": True,
                    "interactionStatus": "IN_PROGRESS",
                }
            }
        ),
        json.dumps(
            {
                "serverContent": {
                    "outputTranscription": {"text": " Done."},
                    "turnComplete": True,
                    "interactionStatus": "IDLE",
                },
                "usageMetadata": {"promptTokenCount": 512, "responseTokenCount": 24},
            }
        ),
    ]

    async def mic_chunks():
        yield b"\x00\x01" * 160
        yield b"\x02\x03" * 160

    async def _run():
        provider = GeminiLiveProvider(
            model="gemini-4-live",
            api_key="live-secret-key",
            on_audio=audio_received.append,
            clock=clock,
        )
        with patch("openskydive.providers.gemini_live.connect") as mock_connect:
            mock_connect.return_value.__aenter__.return_value = ws
            # Pass 3 frames with pace_images=False at identical clock time -> 1 sent, 2 dropped (<= 1 fps).
            out = [
                delta
                async for delta in provider.stream(
                    [Message("system", "Voice assistant")],
                    images=[FRAME_1280, FRAME_1280, FRAME_1440],
                    audio=mic_chunks(),
                )
            ]
            # Verify auth header and URL hygiene.
            connect_url = mock_connect.call_args.args[0]
            assert "live-secret-key" not in connect_url
            assert mock_connect.call_args.kwargs["additional_headers"] == {"x-goog-api-key": "live-secret-key"}
        return provider, out

    provider, out = asyncio.run(_run())
    assert out == ["Clicking ", "search.", " Done."]
    assert audio_received == [b"\x01\x02"]
    assert provider.state.frames_sent == 1
    assert provider.state.frames_dropped_rate_limit == 2
    assert provider.state.audio_bytes_sent == 640
    assert provider.timing.input_tokens == 512
    assert provider.timing.output_tokens == 24

    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert "setup" in sent[0]
    assert "video" in sent[1]["realtimeInput"]
    assert sent[1]["realtimeInput"]["video"]["mimeType"] == "image/jpeg"
    assert sent[2]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
    assert sent[3]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
    assert sent[4]["realtimeInput"] == {"audioStreamEnd": True}


def test_live_frame_rate_cap_allows_after_one_second():
    clock = FakeClock(50.0)
    ws = AsyncMock()
    ws.recv.side_effect = [json.dumps({"setupComplete": {}})]

    async def _run():
        provider = GeminiLiveProvider(api_key="k", clock=clock)
        with patch("openskydive.providers.gemini_live.connect") as mock_connect:
            mock_connect.return_value.__aenter__.return_value = ws
            async with provider.open_session() as session:
                assert await session.send_frame(FRAME_1280) is True
                clock.advance(0.4)
                assert await session.send_frame(FRAME_1280) is False
                clock.advance(0.6)  # total 1.0s elapsed
                assert await session.send_frame(FRAME_1440) is True
                assert session.state.frames_sent == 2
                assert session.state.frames_dropped_rate_limit == 1

    asyncio.run(_run())


def test_live_server_barge_in_and_tool_cancellation():
    interrupted_flags: list[bool] = []
    ws = AsyncMock()
    ws.recv.side_effect = [
        json.dumps({"setupComplete": {}}),
        json.dumps({"serverContent": {"outputTranscription": {"text": "Starting..."}}}),
        json.dumps({"toolCallCancellation": {"ids": ["call-42"]}}),
        json.dumps({"serverContent": {"interrupted": True}}),
        json.dumps({"serverContent": {"outputTranscription": {"text": "Should not yield"}}}),
    ]

    async def _run():
        provider = GeminiLiveProvider(
            api_key="k",
            on_interrupt=lambda: interrupted_flags.append(True),
        )
        with patch("openskydive.providers.gemini_live.connect") as mock_connect:
            mock_connect.return_value.__aenter__.return_value = ws
            out = [delta async for delta in provider.stream([Message("user", "go")])]
        return provider, out

    provider, out = asyncio.run(_run())
    assert out == ["Starting..."]
    assert interrupted_flags == [True]
    assert provider.state.interrupted_count == 1
    assert provider.state.cancelled_tool_ids == ["call-42"]


def test_live_client_barge_in_cancel():
    ws = AsyncMock()
    release_recv = asyncio.Event()

    async def fake_recv():
        if ws.recv.call_count == 1:
            return json.dumps({"setupComplete": {}})
        if ws.recv.call_count == 2:
            return json.dumps({"serverContent": {"outputTranscription": {"text": "Part 1 "}}})
        await release_recv.wait()
        return json.dumps({"serverContent": {"outputTranscription": {"text": "Part 2"}}})

    ws.recv.side_effect = fake_recv

    async def _run():
        provider = GeminiLiveProvider(api_key="k")
        with patch("openskydive.providers.gemini_live.connect") as mock_connect:
            mock_connect.return_value.__aenter__.return_value = ws
            out: list[str] = []
            async for delta in provider.stream([Message("user", "talk")]):
                out.append(delta)
                await provider.cancel()
        return out

    out = asyncio.run(_run())
    assert out == ["Part 1 "]
    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert any("clientContent" in m and m["clientContent"].get("turnComplete") is False for m in sent)


def test_live_session_resumption_on_goaway_and_socket_drop():
    clock = FakeClock(1000.0)
    ws1 = AsyncMock()
    ws1.recv.side_effect = [
        json.dumps({"setupComplete": {}}),
        json.dumps({"sessionResumptionUpdate": {"newHandle": "handle-v1", "resumable": True}}),
        json.dumps({"serverContent": {"outputTranscription": {"text": "Before drop. "}}}),
        json.dumps({"goAway": {"timeLeft": "45s"}}),
        ConnectionClosedOK(Close(1000, "rotating"), None),
    ]

    ws2 = AsyncMock()
    ws2.recv.side_effect = [
        json.dumps({"setupComplete": {}}),
        json.dumps({"sessionResumptionUpdate": {"newHandle": "handle-v2", "resumable": True}}),
        json.dumps(
            {
                "serverContent": {
                    "outputTranscription": {"text": "After resume."},
                    "turnComplete": True,
                }
            }
        ),
    ]

    cm1 = AsyncMock()
    cm1.__aenter__.return_value = ws1
    cm2 = AsyncMock()
    cm2.__aenter__.return_value = ws2

    async def _run():
        provider = GeminiLiveProvider(api_key="k", clock=clock)
        with patch("openskydive.providers.gemini_live.connect", side_effect=[cm1, cm2]):
            out = [delta async for delta in provider.stream([Message("user", "keep going")])]
        return provider, out

    provider, out = asyncio.run(_run())
    assert out == ["Before drop. ", "After resume."]
    assert provider.state.reconnect_count == 1
    assert provider.state.resumption_handle == "handle-v2"

    # First connection sent empty sessionResumption; second connection passed handle-v1.
    setup1 = json.loads(ws1.send.await_args_list[0].args[0])["setup"]
    setup2 = json.loads(ws2.send.await_args_list[0].args[0])["setup"]
    assert setup1["sessionResumption"] == {}
    assert setup2["sessionResumption"] == {"handle": "handle-v1"}
    assert "slidingWindow" in setup1["contextWindowCompression"]

    # Expired handles (> 2 hours) must not be reused.
    clock.advance(RESUMPTION_HANDLE_TTL_S + 1.0)
    assert provider.state.valid_handle(clock()) is None


def test_computer_use_thinking_defaults_and_400_retry():
    assert GeminiComputerUseProvider(model="gemini-4-neon", api_key="k").thinking_level == "low"
    assert GeminiComputerUseProvider(model="gemini-3.5-flash-lite", api_key="k").thinking_level == "minimal"
    assert GeminiComputerUseProvider(model="gemini-4-neon", api_key="k", thinking_level=None).thinking_level is None

    seen_thinking: list[object] = []

    class SSEStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            ev = {
                "candidates": [
                    {"content": {"parts": [{"functionCall": {"name": "click", "args": {"x": 500, "y": 500}}}]}}
                ]
            }
            yield f"data: {json.dumps(ev)}\n\n".encode("utf-8")

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_thinking.append(body["generationConfig"].get("thinkingConfig"))
        if len(seen_thinking) == 1:
            return httpx.Response(400, json={"error": {"message": "Request contains an invalid argument."}})
        return httpx.Response(200, stream=SSEStream())

    async def _run():
        p = GeminiComputerUseProvider(model="gemini-4-neon", api_key="k")
        return [c async for c in p.stream([Message("user", "click")], images=[FRAME_1280])], p

    with mock_http(handle):
        chunks, p = asyncio.run(_run())

    assert chunks == ["click 640 400\n"]
    assert seen_thinking == [{"thinkingLevel": "low"}, None]
    assert p.thinking_level is None


def test_live_setup_non_blocking_tools_for_deeper_thinking():
    tools = [ToolSpec("act", "Execute an action")]
    msg_low = build_setup_message("gemini-4-live", LiveSessionConfig(thinking_level="LOW"), tools=tools)
    assert msg_low["setup"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert msg_low["setup"]["tools"][0]["functionDeclarations"][0]["behavior"] == "NON_BLOCKING"

    msg_min = build_setup_message("gemini-4-live", LiveSessionConfig(thinking_level="MINIMAL"), tools=tools)
    assert "behavior" not in msg_min["setup"]["tools"][0]["functionDeclarations"][0]


def test_live_ws_closed_includes_redacted_reason():
    ws = AsyncMock()
    ws.recv.side_effect = ConnectionClosedOK(Close(1007, "Invalid key AIzaSySecretValue12345678901234567890"), None)

    async def _run():
        provider = GeminiLiveProvider(api_key="AIzaSySecretValue12345678901234567890")
        with patch("openskydive.providers.gemini_live.connect") as mock_connect:
            mock_connect.return_value.__aenter__.return_value = ws
            with pytest.raises(ProviderError) as exc_info:
                async with provider.open_session():
                    pass
        return str(exc_info.value)

    msg = asyncio.run(_run())
    assert "code=1007" in msg
    assert "Invalid key" in msg
    assert "AIzaSySecretValue" not in msg
