"""Scrub credentials from text before it is shown or logged.

Provider gateways sometimes echo the request back in an error: the key in a
`?key=` query, an `Authorization: Bearer ...` header, or the raw key in a
message. `redact` replaces every configured key value (the env vars the brain
reads keys from) and common token shapes with `[redacted]`, and keeps the rest
(status codes, error types, plain messages) so errors stay useful.
"""

from __future__ import annotations

import os
import re

MARK = "[redacted]"

# Env var names that hold keys, beyond the defaults in config.DEFAULT_KEY_ENVS.
# Config.set_key_env adds names chosen with --key-env or a config file.
_extra_envs: set[str] = set()
_SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET")
_MIN_SECRET_LEN = 8  # shorter values are not keys and would scrub ordinary words

# Auth schemes beyond Bearer/Basic (compat gateways echo these back): after
# `Authorization:` the token is the word AFTER the scheme, not the scheme itself.
_AUTH_SCHEMES = (
    r"(?:Token|ApiKey|API-Key|OAuth|Digest|Negotiate|Hawk|Mutual|HOBA"
    r"|MAC|HMAC|AWS4-HMAC-SHA256|SCRAM-SHA-[0-9]+)"
)
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization: Bearer <token>, Basic <token>
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{6,}", re.I), r"\1 " + MARK),
    # Authorization: <scheme> <token> — scrub the token, keep the scheme word, so
    # the value pattern below cannot eat the scheme and leave the token plain.
    (re.compile(r"(authorization\"?\s*[:=]\s*\"?" + _AUTH_SCHEMES + r"\s+)[^\s\"',;&}]{6,}", re.I), r"\1" + MARK),
    # Authorization: a scheme not listed above. An unknown scheme cannot be
    # told apart from the token, so nothing of the value survives (checking
    # only the first word let a long scheme be eaten and its token stay).
    (
        re.compile(
            r"(authorization\"?\s*[:=]\s*\"?)"
            r"(?!\s*(?:(?:Bearer|Basic)|" + _AUTH_SCHEMES + r")\b)[^\r\n\"']+",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # ?key=... &api_key=... &access_token=...
    (re.compile(r"([?&;](?:key|api[_-]?key|apikey|access[_-]?token|token|secret)=)[^&\s\"'<>]+", re.I), r"\1" + MARK),
    # api-key: ..., x-api-key=..., "api_key": "...", Authorization: <raw token>
    (
        re.compile(
            r"((?:x-goog-api-key|x-api-key|api[_-]?key|access[_-]?token|authorization)\"?\s*[:=]\s*\"?)"
            r"(?!Bearer\b|Basic\b|" + _AUTH_SCHEMES + r"\b)[^\s\"',;&}]{6,}",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # OpenAI, OpenRouter, Anthropic, DashScope style: sk-..., sk-or-v1-..., sk-ant-...
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), MARK),
    # Vercel AI Gateway keys
    (re.compile(r"\bvck_[A-Za-z0-9_\-]{16,}"), MARK),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), MARK),
    # JWTs: three base64url segments, the first carrying the {"alg"... header (eyJ...)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), MARK),
]


def remember_env(name: str) -> None:
    """Treat env var `name` as holding a secret from now on."""
    if name:
        _extra_envs.add(name)


def _secret_env_names() -> set[str]:
    from .config import DEFAULT_KEY_ENVS

    names = {n for envs in DEFAULT_KEY_ENVS.values() for n in envs} | _extra_envs
    names |= {k for k in os.environ if k.upper().endswith(_SECRET_SUFFIXES)}
    return names


def configured_secrets() -> list[str]:
    """Values of every key env var that is set, longest first."""
    values = {os.environ.get(n, "") for n in _secret_env_names()}
    return sorted((v for v in values if len(v) >= _MIN_SECRET_LEN), key=len, reverse=True)


def redact(text: str, extra: tuple[str, ...] | list[str] = ()) -> str:
    """`text` with configured key values, `extra` values and token shapes scrubbed."""
    if not text:
        return text
    # Longest first across BOTH sources: replacing a short prefix value first
    # would leave the tail of a longer secret it prefixes visible.
    values = sorted(
        {*configured_secrets(), *(v for v in extra if v and len(v) >= _MIN_SECRET_LEN)}, key=len, reverse=True
    )
    for value in values:
        if value in text:
            text = text.replace(value, MARK)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text
