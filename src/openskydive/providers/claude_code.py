"""Claude plan provider: plans through the user's own Claude Code CLI.

`claudecode:` runs the Claude Code CLI the user already installed and signed in
with (`claude auth login`), so people with a Claude subscription can run
OpenSkydive without an API key. The approach follows how a local Claude engine
is driven elsewhere: one non-interactive `claude -p` turn, stream-json in and
out, the screenshot sent as a base64 image block on stdin.

What OpenSkydive does and does not do here:

- It finds `claude` in the usual install folders, then absolute PATH folders,
  and only runs a binary that nobody but root, admins or the user can replace
  (the same trust check as the Codex provider). It never installs it.
- It never reads, copies or forwards Claude credentials. The CLI signs in by
  itself. The child gets a trimmed environment with no API keys: an
  ANTHROPIC_API_KEY in it would make the CLI bill the API instead of the plan.
- Locked down: no tools, no MCP servers, no slash commands, no saved session,
  an empty working folder. The model only writes command lines as text, which
  go through the same LineParser, safety gate and mode as every other provider.
- One process per `stream()` call; the brain sends the full context each turn.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
from pathlib import Path
from typing import AsyncIterator, Sequence

from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .chatgpt import _candidate_dirs, _path_dirs, trusted_executable

SIGN_IN_HINT = "Run `claude auth login` in Terminal and sign in with your Claude account."
INSTALL_HINT = (
    "OpenSkydive could not find a trusted Claude Code CLI. Install it yourself (see docs.claude.com/claude-code), "
    "run `claude auth login`, or set OPENSKYDIVE_CLAUDE_BIN to its absolute path."
)
# Nothing the model could use to act on the machine.
LOCKDOWN_ARGS = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"]
_ENV_NAMES = {
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "LANG",
    "LANGUAGE",
    "TZ",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "CLAUDE_CONFIG_DIR",
    "__CF_USER_TEXT_ENCODING",
    # Windows (os.environ upper-cases names there): without these a Windows
    # child cannot start or find its sign-in under the user profile.
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "USERNAME",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "TEMP",
    "TMP",
}
_API_KEY_PREFIXES = ("ANTHROPIC_", "OPENAI_", "GEMINI_")


def find_claude(env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    env = dict(os.environ if env is None else env)
    home = home or Path.home()
    override = env.get("OPENSKYDIVE_CLAUDE_BIN")
    if override:
        return trusted_executable(override)
    dirs = _candidate_dirs(home) + _path_dirs(env)
    for d in dirs:
        hit = trusted_executable(Path(d) / "claude")
        if hit:
            return hit
    return None


def child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    out = {k: v for k, v in src.items() if k in _ENV_NAMES and not k.startswith(_API_KEY_PREFIXES)}
    out["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    return out


def user_message_line(text: str, images: Sequence[Frame]) -> str:
    """One stream-json user message: a text block plus one base64 image block per frame."""
    content: list[dict] = [{"type": "text", "text": text}]
    for f in images:
        content.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": f.mime, "data": base64.b64encode(f.jpeg).decode("ascii")},
            }
        )
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False)


def build_argv(claude: str, model: str, system: str) -> list[str]:
    argv = [
        claude,
        "-p",
        "--verbose",
        "--include-partial-messages",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        *LOCKDOWN_ARGS,
    ]
    if model and model != "default":
        argv += ["--model", model]
    if system:
        argv += ["--system-prompt", system]
    return argv


def delta_text(event: dict) -> str:
    """The text of a streamed delta event, else ''."""
    if event.get("type") != "stream_event":
        return ""
    ev = event.get("event") or {}
    if ev.get("type") == "content_block_delta":
        d = ev.get("delta") or {}
        if d.get("type") == "text_delta":
            return d.get("text") or ""
    return ""


class ClaudeCodeProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str = "", config=None) -> None:
        self.model = "" if model == "default" else model
        self.name = f"claudecode:{self.model}" if self.model else "claudecode"
        self.timing = StreamTiming()
        self._config = config

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        claude = find_claude()
        if not claude:
            raise ProviderError(INSTALL_HINT)
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        text = "\n\n".join(m.content for m in messages if m.role != "system")
        with tempfile.TemporaryDirectory(prefix="openskydive-claude-") as cwd:
            proc = await asyncio.create_subprocess_exec(
                *build_argv(claude, self.model, system),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=child_env(),
                limit=16 * 1024 * 1024,
            )
            assert proc.stdin and proc.stdout and proc.stderr
            proc.stdin.write((user_message_line(text, images) + "\n").encode())
            await proc.stdin.drain()
            proc.stdin.close()
            self.timing.mark_headers()
            streamed = False
            final = ""
            try:
                async for raw in proc.stdout:
                    try:
                        ev = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    chunk = delta_text(ev)
                    if chunk:
                        streamed = True
                        self.timing.mark_token()
                        yield chunk
                    elif ev.get("type") == "result":
                        if ev.get("is_error"):
                            msg = str(ev.get("result") or "the Claude CLI reported an error")
                            if "login" in msg.lower() or "auth" in msg.lower():
                                msg += " " + SIGN_IN_HINT
                            raise ProviderError(msg)
                        final = ev.get("result") or ""
                        usage = ev.get("usage") or {}
                        self.timing.input_tokens = usage.get("input_tokens")
                        self.timing.output_tokens = usage.get("output_tokens")
                if not streamed and final:
                    self.timing.mark_token()
                    yield final
                code = await proc.wait()
                if code != 0 and not streamed and not final:
                    err = (await proc.stderr.read()).decode(errors="replace").strip()[:300]
                    raise ProviderError(f"Claude CLI exited with {code}. {err} {SIGN_IN_HINT}".strip())
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                self.timing.mark_done()


def create(model: str, config=None) -> ClaudeCodeProvider:
    return ClaudeCodeProvider(model, config)
