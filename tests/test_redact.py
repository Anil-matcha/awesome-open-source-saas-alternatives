"""Provider failures that echo a credential never show it.

Every key here is synthetic. Bodies mimic gateways that echo the request back:
JSON messages, plain-text bodies, query strings and auth headers.
"""

import asyncio
import json

import httpx
import pytest

from openskydive.config import Config
from openskydive.providers import _http, get_provider
from openskydive.providers.base import Message, ProviderError
from openskydive.redact import MARK, redact
from openskydive.types import Frame

OR_KEY = "sk-or-v1-" + "0a" * 16  # synthetic keys, built at runtime
ODD_KEY = "zz9plural-z-alpha-synthetic-777"  # no known shape: only caught as a configured value
GOOGLE_KEY = "AIza" + "S" * 35


@pytest.fixture
def keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", ODD_KEY)


@pytest.fixture
def mock(monkeypatch):
    def install(handler):
        c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(_http, "client", lambda base_url="": c)

    return install


def fail_with(provider):
    async def go():
        return [c async for c in provider.stream([Message("user", "hi")], images=(Frame(b"j", 4, 2, 0.0),))]

    with pytest.raises(ProviderError) as e:
        asyncio.run(go())
    return str(e.value)


def test_json_message_echoing_the_key_is_scrubbed(keys, mock):
    body = {"error": {"message": f"Invalid API key: {OR_KEY}", "code": 401}, "user_id": "u_123"}
    mock(lambda r: httpx.Response(401, json=body))
    msg = fail_with(get_provider("openrouter:x/y", Config()))
    assert OR_KEY not in msg and "sk-or" not in msg and "u_123" not in msg
    assert "HTTP 401" in msg and "Invalid API key" in msg and MARK in msg


def test_plain_text_body_echoing_headers_and_query_is_scrubbed(keys, mock):
    body = (
        f"502 Bad Gateway\nGET /v1/chat?key={GOOGLE_KEY}&alt=sse\n"
        f"Authorization: Bearer {OR_KEY}\nx-api-key: {ODD_KEY}\n"
    )
    mock(lambda r: httpx.Response(502, content=body.encode(), headers={"content-type": "text/plain"}))
    msg = fail_with(get_provider("openrouter:x/y", Config()))
    for secret in (OR_KEY, ODD_KEY, GOOGLE_KEY):
        assert secret not in msg
    assert "HTTP 502" in msg and "502 Bad Gateway" in msg and "alt=sse" in msg
    assert "Bearer [redacted]" in msg and "key=[redacted]" in msg


def test_configured_value_without_a_known_shape_is_scrubbed(keys, mock):
    mock(lambda r: httpx.Response(400, json={"error": {"message": f"bad token {ODD_KEY}", "type": "auth_error"}}))
    msg = fail_with(get_provider("openrouter:x/y", Config()))
    assert ODD_KEY not in msg and "bad token" in msg


def test_key_at_the_cut_off_is_not_left_half_visible(keys):
    body = json.dumps({"error": {"message": "x" * 380 + OR_KEY}}).encode()
    text = _http._safe_error_text(body)
    assert len(text) <= 400 and "sk-or" not in text and OR_KEY[:12] not in text


def test_stream_error_event_is_scrubbed(keys, mock):
    events = f"data: {json.dumps({'error': {'message': 'upstream said ' + OR_KEY}})}\n\n"
    mock(lambda r: httpx.Response(200, content=events.encode(), headers={"content-type": "text/event-stream"}))
    msg = fail_with(get_provider("openrouter:x/y", Config()))
    assert OR_KEY not in msg and "upstream said" in msg


def test_error_codes_survive(keys):
    assert (
        _http._safe_error_text(json.dumps({"error": {"message": "quota", "code": "rate_limited"}}).encode())
        == "rate_limited: quota"
    )
    assert (
        _http._safe_error_text(b'[{"error": {"message": "model not found", "status": "NOT_FOUND"}}]')
        == "NOT_FOUND: model not found"
    )


def test_redact_shapes_and_custom_key_env(monkeypatch):
    monkeypatch.setenv("MY_CLAUDE", "plain-value-without-shape-42")
    cfg = Config()
    cfg.set_key_env("anthropic", "MY_CLAUDE")  # --key-env anthropic=MY_CLAUDE
    body = {"api_key": "ab" * 6, "note": "plain-value-without-shape-42 " + "sk-ant-api03-" + "a" * 8}
    out = redact(json.dumps(body))
    assert "ab" * 6 not in out and "plain-value-without-shape-42" not in out and "sk-ant" not in out
    assert '"note"' in out
    # ordinary words and short values stay
    assert redact("model not found (404), retry later") == "model not found (404), retry later"
    assert redact("Bearer") == "Bearer"


def test_provider_error_scrubs_its_own_message(keys):
    assert OR_KEY not in str(ProviderError(f"boom {OR_KEY}"))


@pytest.mark.parametrize("scheme", ["ApiKey", "Token", "OAuth", "Digest"])
def test_authorization_other_schemes_scrub_the_token_not_the_scheme(scheme):
    # Compat gateways echo headers back with schemes other than Bearer/Basic.
    # The scrubber must not eat the scheme word and leave the token plain.
    token = "abcdef" + "1234567890" + "secret"  # synthetic, built at runtime
    out = redact(f"upstream said Authorization: {scheme} {token} (401)")
    assert token not in out
    assert f"{scheme} {MARK}" in out


def test_jwt_is_scrubbed():
    # Synthetic three-segment shape, assembled at runtime (like the keys above)
    # so no literal token-shaped string sits in the source for secret scanners.
    jwt = ".".join(
        [
            "eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            "eyJ" + "zdWIiOiJ0ZXN0LXN1YmplY3QifQ",
            "dGVzdHNpZ25hdHVyZWR1bW15",
        ]
    )
    out = redact(f"token rejected: {jwt} retry later")
    assert jwt not in out
    assert "token rejected:" in out and "retry later" in out


def test_longest_extra_secret_wins_over_its_prefix():
    long = "secret" + "1234567890"  # synthetic, built at runtime
    out = redact(f"a {long} b", extra=[long[:9], long])
    assert long not in out
    assert "4567890" not in out
    assert out == f"a {MARK} b"


@pytest.mark.parametrize("scheme", ["CustomScheme", "Foo", "x"])
def test_unknown_authorization_scheme_never_leaves_its_token(scheme):
    # A scheme the scrubber does not know cannot be told apart from the token,
    # so nothing of the value may survive (a long scheme used to be eaten
    # itself, leaving the token plain).
    token = "abcdef" + "1234567890" + "secret"  # synthetic, built at runtime
    out = redact(f"upstream said Authorization: {scheme} {token} (401)")
    assert token not in out
    assert MARK in out
