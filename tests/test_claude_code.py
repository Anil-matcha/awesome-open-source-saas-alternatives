import asyncio
import json
import sys

from openskydive.providers import claude_code as cc
from openskydive.providers import get_provider
from openskydive.types import Frame, Message


def test_child_env_drops_api_keys():
    env = cc.child_env({"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "sk-x", "OPENAI_API_KEY": "k", "FOO": "1"})
    assert env["PATH"] == "/bin" and "ANTHROPIC_API_KEY" not in env and "OPENAI_API_KEY" not in env and "FOO" not in env


def test_argv_is_locked_down():
    argv = cc.build_argv("/x/claude", "sonnet", "sys")
    assert argv[:2] == ["/x/claude", "-p"]
    assert "--tools" in argv and argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--model") + 1] == "sonnet"


def test_user_message_has_image_block():
    f = Frame(jpeg=b"\xff\xd8abc", width=10, height=10, t=0.0)
    msg = json.loads(cc.user_message_line("hi", [f]))
    kinds = [b["type"] for b in msg["message"]["content"]]
    assert kinds == ["text", "image"]


def test_delta_text():
    ev = {
        "type": "stream_event",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "click 1 2\n"}},
    }
    assert cc.delta_text(ev) == "click 1 2\n"
    assert cc.delta_text({"type": "assistant"}) == ""


def test_vendor_resolves():
    p = get_provider("claudecode:sonnet")
    assert p.name == "claudecode:sonnet" and p.supports_images


def test_stream_with_fake_cli(tmp_path, monkeypatch):
    # A portable fake CLI: a Python script, started through a shebang on POSIX
    # and through a .cmd shim on Windows (which cannot execute a script directly).
    body = (
        "import json, sys\n"
        "sys.stdin.read()\n"
        'for ev in ({"type": "stream_event", "event": {"type": "content_block_delta",'
        ' "delta": {"type": "text_delta", "text": "click 5 6\\n"}}},'
        ' {"type": "result", "is_error": False, "result": "click 5 6\\n"}):\n'
        "    print(json.dumps(ev), flush=True)\n"
    )
    impl = tmp_path / "fake_claude.py"
    impl.write_text(body)
    if sys.platform == "win32":
        script = tmp_path / "claude.cmd"
        script.write_text(f'@"{sys.executable}" "{impl}" %*\r\n')
    else:
        script = tmp_path / "claude"
        script.write_text(f"#!{sys.executable}\n{body}")
        script.chmod(0o755)
    monkeypatch.setattr(cc, "find_claude", lambda *a, **k: str(script))

    async def go():
        out = []
        async for c in cc.create("m").stream([Message("system", "s"), Message("user", "u")]):
            out.append(c)
        return "".join(out)

    assert asyncio.run(go()) == "click 5 6\n"
