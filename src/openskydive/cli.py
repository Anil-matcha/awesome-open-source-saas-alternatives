"""openskydive run | doctor | replay | bench | serve | mcp | update"""

from __future__ import annotations

import argparse
import asyncio
import errno
import json
import os
import sys
import time
from contextlib import aclosing
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, load_config, split_spec

DEFAULT_PING_MODELS = {
    "openai": "openai:gpt-6-luna",
    "anthropic": "anthropic:claude-haiku-5-5",
    "gemini": "gemini:gemini-3.1-flash-lite",
    "openrouter": "openrouter:google/gemini-3.1-flash-lite",
    "deepseek": "deepseek:deepseek-flash",
}


# --------------------------------------------------------------------- helpers
def _apply_key_envs(cfg: Config, pairs: list[str] | None) -> None:
    for pair in pairs or []:
        vendor, sep, env = pair.partition("=")
        if not sep or not env:
            raise SystemExit(f"--key-env expects VENDOR=ENV_NAME, got {pair!r}")
        cfg.set_key_env(vendor.strip().lower(), env.strip())


def _config_from_args(args) -> Config:
    overrides = {
        "provider": getattr(args, "provider", None),
        "decider": getattr(args, "decider", None),
        "max_turns": getattr(args, "max_turns", None),
        "fps": getattr(args, "fps", None),
        "display": getattr(args, "display", None),
        "stt": getattr(args, "stt", None),
        "stt_language": getattr(args, "stt_language", None),
        "runs_dir": getattr(args, "runs_dir", None),
        "pointer": getattr(args, "pointer", None),
    }
    cfg = load_config(getattr(args, "config", None), overrides)
    from .audio.stt import normalize_language

    try:
        cfg.stt_language = normalize_language(cfg.stt_language)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if getattr(args, "exclude_app", None):
        cfg.exclude_bundle_ids = list(cfg.exclude_bundle_ids) + list(args.exclude_app)
    _apply_key_envs(cfg, getattr(args, "key_env", None))
    return cfg


def _key_vendor(spec: str) -> str | None:
    """The vendor whose key a spec needs (None = no key needed)."""
    vendor, rest = split_spec(spec)
    if vendor in {
        "local",
        "heuristic",
        "none",
        "fake",
        "ollama",
        "lmstudio",
        "vllm",
        "openai-compatible",
        "whisper-local",
        "chatgpt",
        "codex",
    }:
        return None
    if vendor == "structured":
        return _key_vendor(rest)
    if vendor in {"jev", "typesafe"} and rest.startswith("openrouter:"):
        return "openrouter"
    return {
        "openai-decisions": "openai",
        "decisions": "openai",
        "jev": "typesafe",
        "claude": "anthropic",
        "google": "gemini",
        "gemini-live": "gemini",
        "gemini-computer-use": "gemini",
        "openai-realtime": "openai",
        "realtime": "openai",
    }.get(vendor, vendor)


def _vendor_has_key(cfg: Config, spec: str) -> bool:
    key_vendor = _key_vendor(spec)
    return key_vendor is None or cfg.api_key(key_vendor) is not None


# ---------------------------------------------------------------------- doctor
def _perm_checks_windows() -> list[tuple[str, str, str]]:
    """Windows has no TCC-style permission prompts; report what applies."""
    rows = []
    try:
        import ctypes

        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        elevated = False
    rows.append(("Screen capture", "ok", "capture (no permission prompt on Windows)"))
    rows.append(
        (
            "Input injection",
            "ok" if elevated else "limited",
            "--live" + ("" if elevated else " (elevated targets need running as administrator)"),
        )
    )
    try:
        import sounddevice  # noqa: F401

        rows.append(("Microphone", "ok", "--voice (optional extra installed)"))
    except Exception:
        rows.append(("Microphone", "not checked", "--voice needs pip install 'openskydive[voice]'"))
    return rows


def _perm_checks_macos() -> list[tuple[str, str, str]]:
    rows = []
    try:
        import Quartz as Q

        rows.append(("Screen Recording", "ok" if Q.CGPreflightScreenCaptureAccess() else "MISSING", "capture"))
        rows.append(
            (
                "Input Monitoring",
                "ok" if Q.CGPreflightListenEventAccess() else "MISSING",
                "user-input interrupt, Esc x2",
            )
        )
        rows.append(("Post events", "ok" if Q.CGPreflightPostEventAccess() else "MISSING", "--live injection"))
    except Exception as exc:
        rows.append(("Quartz", f"ERROR {exc}", ""))
    from .act.ax import is_trusted

    rows.append(("Accessibility", "ok" if is_trusted() else "MISSING", "AX inspect, --live injection"))
    try:
        import AVFoundation as AV

        status = AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio)
        names = {0: "not asked yet", 1: "restricted", 2: "DENIED", 3: "ok"}
        rows.append(("Microphone", names.get(int(status), str(status)), "--voice"))
    except Exception as exc:
        rows.append(("Microphone", f"unknown ({type(exc).__name__})", "--voice"))
    return rows


def _perm_checks() -> list[tuple[str, str, str]]:
    if sys.platform == "win32":
        return _perm_checks_windows()
    return _perm_checks_macos()


async def _ping(spec: str, cfg: Config) -> str:
    from .providers import get_provider
    from .providers.base import Message

    try:
        p = get_provider(spec, cfg)
        t0 = time.perf_counter()
        first = None
        text = ""
        async for chunk in p.stream([Message("user", "Reply with the single word: ok")], max_tokens=20):
            if first is None:
                first = (time.perf_counter() - t0) * 1000
            text += chunk
        total = (time.perf_counter() - t0) * 1000
        return f"ok  first token {first or 0:.0f} ms, total {total:.0f} ms, reply {text.strip()[:20]!r}"
    except Exception as exc:
        return f"FAIL {type(exc).__name__}: {str(exc)[:160]}"


def _is_loopback(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").strip().lower()
    if host in {"localhost", "::1"} or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local_server_status(r, url: str) -> str:
    if r.status_code != 200:
        return f"HTTP {r.status_code} ({url})"
    try:
        payload = r.json()
    except Exception:
        return f"unexpected response ({url})"
    if not isinstance(payload, dict) or "data" not in payload:
        return f"unexpected response ({url})"
    data = payload["data"]
    if data is None:
        return f"reachable at {url} (0 models)"
    if not isinstance(data, list):
        return f"unexpected response ({url})"
    return f"reachable at {url} ({len(data)} models)"


async def _local_servers(cfg: Config, transport=None) -> list[tuple[str, str]]:
    import httpx

    out = []
    # Loopback servers skip HTTP(S)_PROXY: a proxy cannot reach this Mac's localhost.
    async with (
        httpx.AsyncClient(timeout=0.5, trust_env=False, transport=transport) as local_c,
        httpx.AsyncClient(timeout=0.5, transport=transport) as remote_c,
    ):
        for vendor in ("ollama", "lmstudio", "vllm"):
            try:
                url = cfg.base_url(vendor)
            except ValueError as exc:
                out.append((vendor, f"misconfigured: {exc}"))
                continue
            c = local_c if _is_loopback(url) else remote_c
            try:
                r = await c.get(f"{url}/models")
                out.append((vendor, _local_server_status(r, url)))
            except Exception:
                out.append((vendor, f"not running ({url})"))
    return out


LOCAL_SERVERS = {
    "ollama": ("Ollama", "ollama serve"),
    "lmstudio": ("LM Studio", "start the server in LM Studio"),
    "vllm": ("vLLM", "vllm serve <model>"),
}


def _local_up(local: list[tuple[str, str]]) -> set[str]:
    """Local servers that answered with at least one model: a server with none cannot run a turn."""
    return {v for v, s in local if s.startswith("reachable") and not s.endswith("(0 models)")}


KEY_ENV_FOR = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "vercel": "AI_GATEWAY_API_KEY",
}

# OpenSkydive.app: provider names in Settings -> brain vendor. Keys live in the
# login Keychain (service ai.openskydive.app, account = env var name) and reach
# only the brain the app starts, as that process's environment.
APP_ID = "ai.openskydive.app"
APP_PROVIDERS = {
    "openrouter": "openrouter",
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "deepseek": "deepseek",
    "vercel": "vercel",
    "vercel ai gateway": "vercel",
    "local": "ollama",
    "demo": "fake",
}
# Set by OpenSkydive.app on the brain it starts: the key env var names it supplied
# from the Keychain (names only, never values). Present = the app started us.
APP_KEYS_ENV = "OPENSKYDIVE_APP_KEYS"


def app_keychain_service() -> str:
    return os.environ.get("OPENSKYDIVE_KEYCHAIN_SERVICE") or APP_ID


def _run_quiet(argv: list[str]):
    import subprocess

    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None


def app_selection(run=_run_quiet) -> tuple[str | None, bool | None]:
    """(provider picked in OpenSkydive.app, is its key saved in the Keychain).

    Reads the app's settings and asks the Keychain whether an item exists
    (`security find-generic-password` without -g/-w: attributes only, the key
    is never read or printed, and there is no prompt)."""
    r = run(["/usr/bin/defaults", "read", APP_ID, "provider"])
    if r is None or r.returncode != 0 or not r.stdout.strip():
        return None, None
    name = r.stdout.strip()
    account = KEY_ENV_FOR.get(APP_PROVIDERS.get(name.lower(), ""))
    if account is None:
        return name, None
    k = run(["/usr/bin/security", "find-generic-password", "-s", app_keychain_service(), "-a", account])
    return name, (None if k is None else k.returncode == 0)


def selected_key_report(cfg: Config, app_provider: str | None, app_key_saved: bool | None) -> list[str]:
    """Plain words: the selected model, and whether its key is available. Never a key value."""
    lines = []
    key_vendor = _key_vendor(cfg.provider)
    if key_vendor is None:
        lines.append(f"Selected model: {cfg.provider} (needs no key)")
    else:
        env = " or ".join(cfg.key_envs.get(key_vendor, [])) or f"a {key_vendor} key"
        src = cfg.api_key_source(key_vendor)
        lines.append(
            f"Selected model: {cfg.provider}. Its key {env} is "
            + (f"available here (from ${src})." if src else "NOT set in this terminal.")
        )
    if app_provider:
        account = KEY_ENV_FOR.get(APP_PROVIDERS.get(app_provider.lower(), ""))
        if account is None:
            lines.append(f"OpenSkydive.app uses {app_provider}, which needs no key.")
        elif app_key_saved:
            lines.append(
                f"OpenSkydive.app uses {app_provider}. Its key {account} is saved in the Keychain and goes "
                "only to the brain the app starts. A brain you start here reads this terminal instead."
            )
        elif app_key_saved is False:
            lines.append(
                f"OpenSkydive.app uses {app_provider}, but no {account} is saved in the app yet. "
                "Paste it in OpenSkydive > Settings > Models."
            )
        else:
            lines.append(f"OpenSkydive.app uses {app_provider}; could not check the Keychain for {account}.")
    return lines


PERM_PANES = {
    "Screen Recording": (
        "Privacy_ScreenCapture",
        "Screen & System Audio Recording",
        "OpenSkydive cannot see the screen, so the model gets no frames.",
    ),
    "Accessibility": (
        "Privacy_Accessibility",
        "Accessibility",
        "OpenSkydive cannot press buttons or type in live mode.",
    ),
    "Input Monitoring": (
        "Privacy_ListenEvent",
        "Input Monitoring",
        "Esc twice (the stop key) and stop-on-touch do not work.",
    ),
    "Post events": ("Privacy_Accessibility", "Accessibility", "live mode cannot post clicks or keys."),
}


def _host_app() -> str:
    """Plain name of the app that owns this terminal's permissions."""
    term = os.environ.get("TERM_PROGRAM", "")
    return {
        "Apple_Terminal": "Terminal",
        "iTerm.app": "iTerm",
        "vscode": "Visual Studio Code (or Cursor)",
        "WezTerm": "WezTerm",
        "ghostty": "Ghostty",
        "WarpTerminal": "Warp",
    }.get(term, term or "your terminal app")


def doctor_fixes(
    perms: list[tuple[str, str, str]],
    key_vendors: set[str],
    local_up: set[str],
    cfg: Config,
    host_app: str = "your terminal app",
) -> list[str]:
    """Plain-word fixes for what `doctor` found. Empty list = nothing to fix."""
    fixes: list[str] = []
    for name, status, _why in perms:
        if name == "Microphone":
            if status == "DENIED":
                fixes.append(
                    f"Microphone is blocked for {host_app}. Only needed for --voice. Turn it on in "
                    "System Settings > Privacy & Security > Microphone, then restart the app."
                )
            continue
        if status == "ok" or name not in PERM_PANES:
            continue
        pane, label, effect = PERM_PANES[name]
        fixes.append(
            f"{name} is off, so {effect} Open System Settings > Privacy & Security > {label}, turn on "
            f"{host_app}, then quit and reopen it. Shortcut: "
            f"open 'x-apple.systempreferences:com.apple.preference.security?{pane}'"
        )
    vendor, _ = split_spec(cfg.provider)
    usable = bool(key_vendors) or bool(local_up)
    if not usable and sys.platform == "win32":
        fixes.append(
            "No model is reachable. Set $env:OPENROUTER_API_KEY in PowerShell or start Ollama. "
            "For an offline demo run openskydive run --provider fake:demo --text hi"
        )
    elif not usable:
        fixes.append(
            "No model is reachable: no API key in the environment and no local server running. Pick one: "
            "export OPENROUTER_API_KEY=... (one key, many models), start Ollama (ollama serve), or "
            "use your ChatGPT plan: install the Codex CLI, run codex login, then --provider chatgpt:. "
            "Using the app instead? Paste the key in OpenSkydive.app > Settings > Models; the app hands it "
            "only to the brain it starts, not to this terminal. To try it with no model at all: "
            "openskydive run --provider fake:demo --text hi"
        )
    elif not _vendor_has_key(cfg, cfg.provider):
        env = KEY_ENV_FOR.get(vendor, f"the {vendor} key")
        alt = next((DEFAULT_PING_MODELS[v] for v in DEFAULT_PING_MODELS if v in key_vendors), None)
        hint = f", or use a model you have a key for: --provider {alt}" if alt else ""
        fixes.append(
            f"The configured model {cfg.provider} needs {env}, which is not set. Set {env} in your environment{hint}."
        )
    elif vendor in LOCAL_SERVERS and vendor not in local_up:
        name, start = LOCAL_SERVERS[vendor]
        try:
            where = f" at {cfg.base_url(vendor)}"
        except ValueError:
            where = ""
        alt = next((f"--provider {v}:<model>" for v in LOCAL_SERVERS if v in local_up), None)
        alt = alt or next(
            (f"--provider {DEFAULT_PING_MODELS[v]}" for v in DEFAULT_PING_MODELS if v in key_vendors), None
        )
        hint = f", or use a model that is ready: {alt}" if alt else ""
        fixes.append(
            f"The configured model {cfg.provider} runs on {name}, which is not serving any model{where}. "
            f"Start it ({start}) and load a model{hint}."
        )
    return fixes


def doctor_notes(cfg: Config) -> list[str]:
    """Things that work but could be better. Not problems."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(
            f"The safety checker {cfg.decider} has no key, so OpenSkydive uses the offline 'local' checker. "
            "That works; set OPENAI_API_KEY for a smarter one."
        )
    return notes


def pointer_check(cfg: Config, probe=None) -> tuple[str, str | None]:
    """(status line, fix or None) for the pointer lane. Sends no frames."""
    if not cfg.pointer or cfg.pointer.strip().lower() in ("off", "none"):
        return "off (optional: OPENSKYDIVE_POINTER=dexter and OPENSKYDIVE_DEXTER_URL=ws://host:port/ws)", None
    from .point import PointerError, pointer_url
    from .point.dexter import cleartext_remote
    from .point.dexter import probe as dexter_probe

    try:
        url = pointer_url(cfg.pointer, cfg)
    except PointerError as exc:
        return f"MISCONFIGURED: {exc}", f"The pointer lane is on but {exc}."
    try:
        status = asyncio.run((probe or dexter_probe)(url, cfg.api_key("dexter")))
    except PointerError as exc:
        return f"NOT REACHABLE: {exc}", (
            f"The pointer lane is on but no dexter-server answers at {url}. Start one (on a Mac: "
            "dexter-server serve --host 127.0.0.1 --port 8770 --device mlx), fix OPENSKYDIVE_DEXTER_URL, "
            "or unset OPENSKYDIVE_POINTER."
        )
    line = f"{url} ok, {status}"
    if cleartext_remote(url):
        line += " (WARNING: ws:// to another host sends app frames unencrypted; use wss:// or an SSH tunnel)"
    return line + ". Frames flow only from a client with a target app.", None


LOCAL_STT_START = (
    "whisper-server --host 127.0.0.1 --port 8178 --inference-path /v1/audio/transcriptions -l auto -m <model.bin>"
)


def voice_check(cfg: Config, probe=None) -> tuple[str, str | None]:
    """(status line, fix or None) for speech-to-text. Sends no audio."""
    from .audio.stt import LOCAL_VENDOR, language_name, probe_local

    vendor, _ = split_spec(cfg.stt)
    lang = f", language {language_name(cfg.stt_language)}" if cfg.stt_language else ", language auto"
    if vendor == "fake":
        return f"{cfg.stt} (scripted, no audio is sent anywhere){lang}", None
    if vendor != LOCAL_VENDOR:
        where = "sent to " + (cfg.base_url(vendor) or vendor)
        key = _key_vendor(cfg.stt)
        missing = key is not None and cfg.api_key(key) is None
        line = f"{cfg.stt}, audio is {where}{lang}" + (" (key missing)" if missing else "")
        fix = None
        if missing:
            fix = (
                f"Voice uses {cfg.stt}, which needs {KEY_ENV_FOR.get(key, 'a ' + key + ' key')}. Set it, or keep "
                "the voice on this Mac with a local Whisper server: --stt whisper-local (README: Voice that stays on your Mac)."
            )
        return line, fix
    base = cfg.base_url_unchecked(LOCAL_VENDOR)
    status = asyncio.run((probe or probe_local)(base))
    line = f"{cfg.stt}, audio stays on this Mac: {status}{lang}"
    if status.startswith("answers"):
        return line, None
    if status.startswith("REFUSED"):
        return line, (
            f"The local speech-to-text URL is not on this Mac ({base}). Set "
            "OPENSKYDIVE_WHISPER_LOCAL_BASE_URL=http://127.0.0.1:8178/v1."
        )
    return line, (
        f"Voice is set to stay on this Mac, but no local Whisper server answers at {base}. "
        f"Start one (README: Voice that stays on your Mac): {LOCAL_STT_START}"
    )


def chatgpt_plan_check(cfg: Config, find=None, status=None) -> tuple[str, str | None]:
    """(status line, fix or None) for "Use my ChatGPT plan". Runs only
    `codex login status` and reports its category: never a token, never the
    CLI's own output, and Codex's credential files are never opened."""
    from .providers import chatgpt

    codex = (find or chatgpt.find_codex)(cfg)
    selected = split_spec(cfg.provider)[0] in ("chatgpt", "codex")
    if not codex:
        if issue := chatgpt.ownership_issue():
            return "Codex CLI not found (ownership checks unavailable)", issue if selected else None
        return (
            "Codex CLI not found (optional: lets OpenSkydive use your ChatGPT plan, provider chatgpt:)",
            chatgpt.INSTALL_HINT if selected else None,
        )
    state = (status or chatgpt.login_status)(codex)
    words = {
        "chatgpt": "signed in with ChatGPT",
        "api-key": "signed in with an API key (not a ChatGPT plan)",
        "signed-out": "not signed in",
        "unknown": "sign-in state unknown",
    }[state]
    line = f"Codex CLI at {codex}, {words}" + ("; selected" if selected else "; use it with --provider chatgpt:")
    fix = None
    if selected and state in ("signed-out", "unknown"):
        fix = f"The ChatGPT plan is selected but the Codex CLI is {words}. {chatgpt.SIGN_IN_HINT}"
    return line, fix


def _port_open(host: str, port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def cmd_doctor(args) -> int:
    cfg = _config_from_args(args)
    print(f"openskydive {__version__} doctor\n")
    print("Permissions (granted to the app that runs this terminal):")
    perms = _perm_checks()
    for name, status, why in perms:
        print(f"  {name:<17} {status:<14} {why}")
    try:
        from .capture.displays import cursor_position, list_displays

        print("\nDisplays:")
        unit = "px" if sys.platform == "win32" else "pt"
        for d in list_displays():
            main = " main" if d.is_main else ""
            print(
                f"  id {d.display_id}{main}: origin ({d.x:.0f},{d.y:.0f}) {d.width_pt:.0f}x{d.height_pt:.0f} {unit} @{d.scale:g}x"
            )
        cx, cy = cursor_position()
        print(f"  cursor at ({cx:.0f},{cy:.0f})")
    except Exception as exc:
        print(f"\nDisplays: error {exc}")
    print("\nProvider keys (env var names only, values never printed):")
    for vendor in (
        "openai",
        "anthropic",
        "gemini",
        "openrouter",
        "deepseek",
        "vercel",
        "openai-compatible",
        "typesafe",
        "deepgram",
    ):
        src = cfg.api_key_source(vendor)
        status = f"found in ${src}" if src else "missing (" + " | ".join(cfg.key_envs.get(vendor, [])) + ")"
        print(f"  {vendor:<18} {status}")
    print("\nLocal OpenAI-compatible servers:")
    local = asyncio.run(_local_servers(cfg))
    for vendor, status in local:
        print(f"  {vendor:<18} {status}")
    print(f"\nConfigured: provider={cfg.provider} decider={cfg.decider} stt={cfg.stt}")
    selection = (None, None) if sys.platform == "win32" else app_selection()
    for line in selected_key_report(cfg, *selection):
        print(line)
    brain_up = _port_open("127.0.0.1", 8765)
    if sys.platform == "win32":
        how = "start with openskydive serve"
    else:
        how = "OpenSkydive.app starts one by itself; by hand: openskydive serve"
    print("Brain on 127.0.0.1:8765: " + ("running" if brain_up else f"not running ({how})"))
    if args.ping:
        print("\nPing (tiny text request, a fraction of a cent each):")
        specs = args.ping_spec or [s for v, s in DEFAULT_PING_MODELS.items() if cfg.api_key(v)]
        for spec in specs:
            print(f"  {spec:<40} {asyncio.run(_ping(spec, cfg))}")
    point_line, point_fix = pointer_check(cfg)
    print(f"Pointer lane: {point_line}")
    voice_line, voice_fix = voice_check(cfg)
    print(f"Voice (speech-to-text): {voice_line}")
    plan_line, plan_fix = chatgpt_plan_check(cfg)
    print(f"ChatGPT plan: {plan_line}")
    keys = {v for v in KEY_ENV_FOR if cfg.api_key(v)}
    up = _local_up(local)
    if "signed in with ChatGPT" in plan_line:
        up.add("chatgpt")  # the user's ChatGPT plan is a usable model with no key
    fixes = doctor_fixes(perms, keys, up, cfg, _host_app())
    if point_fix:
        fixes.append(point_fix)
    if voice_fix:
        fixes.append(voice_fix)
    if plan_fix:
        fixes.append(plan_fix)
    for note in doctor_notes(cfg):
        print(f"\nNote: {note}")
    if not fixes:
        print('\nAll good. Try a safe dry run: openskydive run --text "open the Downloads folder"')
    else:
        print(f"\nTo fix ({len(fixes)}):")
        for i, fix in enumerate(fixes, 1):
            print(f"  {i}. {fix}")
    return 0


# ------------------------------------------------------------------------- run
async def _run_async(args, cfg: Config) -> int:
    from .act.backend import make_input_backend
    from .act.executor import Executor
    from .brain import Brain, BrainConfig, Printer, timing_table
    from .capture.backends import make_backend
    from .capture.capturer import Capturer
    from .capture.displays import cursor_position, pick_display
    from .capture.gate import ChangeGate
    from .capture.ring import FrameRing
    from .clock import SessionClock
    from .decide import get_decider
    from .providers import get_provider
    from .providers._http import aclose_all
    from .safety import KillSwitch, SafetyGate, terminal_confirm
    from .tasks import TaskStore
    from .telemetry import Telemetry

    live = bool(args.live)
    clock = SessionClock()
    out = Printer(clock)
    tele = Telemetry(cfg.runs_dir, clock)
    mode = "LIVE" if live else "dry-run (nothing is injected)"
    out(f"openskydive {__version__} | mode={mode} | session {tele.session_id}")

    provider = get_provider(cfg.provider, cfg)
    decider_spec = cfg.decider
    if not _vendor_has_key(cfg, decider_spec):
        out(f"decider {decider_spec}: key missing, using offline 'local' decider")
        decider_spec = "local"
    decider = get_decider(decider_spec, cfg)
    out(f"provider={provider.name} decider={getattr(decider, 'name', decider_spec)}")
    tele.event(
        "session",
        version=__version__,
        live=live,
        provider=provider.name,
        decider=decider_spec,
        config={k: v for k, v in cfg.public_dict().items() if k not in {"key_envs", "base_urls"}},
    )

    try:
        display = pick_display(cfg.display)
        backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    except Exception as exc:
        out(f"capture unavailable: {exc}")
        tele.close()
        return 2
    ring = FrameRing(cfg.ring_size)
    capturer = Capturer(
        backend,
        display,
        clock,
        ring,
        fps=cfg.fps,
        max_edge=cfg.max_edge,
        jpeg_quality=cfg.jpeg_quality,
        gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
    )
    unit = "px" if sys.platform == "win32" else "pt"
    out(
        f"capture: {backend.name} display {display.display_id} {display.width_pt:.0f}x{display.height_pt:.0f} {unit} "
        f"@{display.scale:g}x, <= {cfg.max_edge} px, {cfg.fps:g} fps max, change-gated"
    )
    capturer.start()

    killswitch = KillSwitch()
    exec_backend = make_input_backend(live)
    executor = Executor(exec_backend, clock, killswitch, live=live)
    gate = SafetyGate(
        decider,
        threshold=cfg.risk_threshold,
        timeout_s=cfg.risk_timeout_s,
        mode=cfg.risk_check,
        confirm=terminal_confirm,
        live=live,
        confirmations=cfg.confirmations and not getattr(args, "no_confirm", False),
    )
    tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)
    from .act.ax import element_chain

    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=executor,
        gate=gate,
        clock=clock,
        telemetry=tele,
        tasks=tasks,
        killswitch=killswitch,
        printer=out,
        cursor=cursor_position,
        ax_chain=None if sys.platform == "win32" else element_chain,
        config=BrainConfig(
            max_turns=cfg.max_turns,
            max_seconds=cfg.max_seconds,
            max_tokens=cfg.max_tokens,
            frames_per_turn=cfg.frames_per_turn,
            app_response_timeout_s=cfg.app_response_timeout_s,
            coordinate_space=cfg.coordinate_space,
            language=cfg.stt_language,
            dry_run=not live,
            show_events=not args.quiet,
        ),
    )

    monitor = None
    if not args.no_tap:
        from .act.interrupt import UserInputMonitor

        loop = asyncio.get_running_loop()
        monitor = UserInputMonitor(
            killswitch,
            on_user_input=(lambda kind: loop.call_soon_threadsafe(brain.interrupt, f"user {kind}")) if live else None,
            on_kill=lambda: loop.call_soon_threadsafe(out, "KILL SWITCH: Esc x2, stopping"),
        ).start()
        brain.user_idle = monitor.idle_for
        if monitor.error:
            out(f"warning: {monitor.error}; Esc x2 and user-input interruption are OFF")
            if live:
                out("refusing --live without the input monitor")
                monitor.stop()
                tasks.close()
                tele.close()
                await aclose_all()
                capturer.stop()
                return 2
        else:
            out(
                "input tap on: Esc twice within 1 s stops everything"
                + ("; your input pauses the agent" if live else "")
            )

    task_text = args.text
    voice_task = None
    try:
        if args.voice or args.voice_file:
            from .audio.voice import TranscriptionFailed

            try:
                task_text = await _voice_start(args, cfg, decider, brain, out)
            except TranscriptionFailed as exc:
                out(
                    f"speech-to-text failed: {exc}; check the speech-to-text service, its key and the network. Nothing to do"
                )
                return 3
            except Exception as exc:
                out(f"voice input unavailable: {exc}")
                return 2
            if task_text is None:
                out("no utterance addressed to the agent; nothing to do")
                return 1
            voice_task = brain._voice_task  # type: ignore[attr-defined]
        if not task_text:
            out("nothing to do: pass --text or --voice/--voice-file")
            return 2
        out(f"task: {task_text}")
        result = await brain.run(task_text)
    except KeyboardInterrupt:
        killswitch.trigger("Ctrl+C")
        raise
    finally:
        executor.release_all()
        capturer.stop()
        if monitor:
            monitor.stop()
        if voice_task:
            voice_task.cancel()
        await aclose_all()

    if result.status == "unverified":
        out(
            f"result: unverified after {result.turns} turn(s), {result.commands} command(s); "
            f"model claimed: {result.summary}"
        )
        out(f"  why: {result.error}")
    else:
        out(
            f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
            + (f": {result.summary}" if result.summary else "")
            + (f" [{result.error}]" if result.error else "")
        )
    print(
        "\nPer-action clocks (ms): obs=observation net=transport inf=inference line=writing the line "
        "disp=dispatch app=app response fb=feedback"
    )
    print(timing_table(result.timings))
    cs = capturer.stats
    print(
        f"\ncapture: {cs['grabs']} grabs, {cs['kept']} kept by change gate, last grab {cs['grab_ms']} ms, "
        f"encode {cs['encode_ms']} ms" + (f", errors {cs['errors']} ({capturer.last_error})" if cs["errors"] else "")
    )
    print(f"log: {tele.path}")
    tele.close()
    tasks.close()
    ok = {"done", "asked", "max_turns"} | ({"unverified"} if not live else set())  # dry-run cannot verify
    return 0 if result.status in ok else 1


async def _voice_start(args, cfg: Config, decider, brain, out):
    """Start the voice pipeline; return the first utterance addressed to us
    (possibly a partial, before the user finished speaking)."""
    from .audio import VoicePipeline, make_stt, mic_chunks, wav_chunks
    from .audio.voice import TranscriptionFailed

    try:
        stt = make_stt(cfg.stt, cfg)
    except ValueError as exc:  # unknown spec, or a local STT URL that is not loopback
        raise SystemExit(f"speech-to-text: {exc}") from None
    first: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_intent(text: str) -> None:
        out(f"voice intent: {text!r}")
        brain.task_from_partial = True
        if not first.done():
            first.set_result(text)

    def on_final(text: str) -> None:
        out(f"voice final: {text!r}")
        brain.add_utterance(text)

    pipe = VoicePipeline(stt, decider, partial_every_s=cfg.partial_every_s, on_intent=on_intent, on_final=on_final)
    source = wav_chunks(args.voice_file, realtime=True) if args.voice_file else mic_chunks()
    out(f"voice: {'file ' + args.voice_file if args.voice_file else 'microphone'} -> VAD -> {stt.name}")

    async def run_pipe() -> None:
        try:
            async with aclosing(source):
                await pipe.run(source)
        except asyncio.CancelledError:
            first.cancel()
            raise
        except Exception as exc:
            if not first.done():
                first.set_exception(exc)
            elif not first.cancelled():
                out(f"voice input stopped: {exc}")
        else:
            if not first.done():
                if pipe.stt_failures:
                    # Speech was heard and could not be transcribed: not the
                    # same as silence (public issue #166).
                    n, reasons = len(pipe.stt_failures), ", ".join(dict.fromkeys(pipe.stt_failures))
                    first.set_exception(
                        TranscriptionFailed(
                            f"{stt.name} could not transcribe {n} utterance{'s' if n > 1 else ''} ({reasons})"
                        )
                    )
                else:
                    first.set_result(None)

    worker = asyncio.create_task(run_pipe())
    brain._voice_task = worker  # type: ignore[attr-defined]
    try:
        return await first
    except asyncio.CancelledError:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        raise


def cmd_run(args) -> int:
    cfg = _config_from_args(args)
    if args.live:
        if split_spec(cfg.provider)[0] == "fake":
            print(
                f"refusing --live: {cfg.provider} is a scripted model that does not look at the screen, "
                "so it runs in dry-run only. Pick a real model for --live."
            )
            return 2
        if sys.platform == "win32" and args.no_tap:
            print("Windows live input requires the Esc and user-input hooks. Remove --no-tap.")
            return 2
        cfg.dry_run = False
        if not args.yes_live:
            print("LIVE mode moves your mouse and types on this computer. Esc twice stops it.")
            try:
                answer = input("Type 'live' to continue: ")
            except EOFError:
                print("aborted: no terminal to type the confirmation in; use --yes-live to skip it")
                return 2
            if answer.strip() != "live":
                print("aborted")
                return 2
    try:
        return asyncio.run(_run_async(args, cfg))
    except KeyboardInterrupt:
        print("\nstopped (Ctrl+C); held keys released")
        return 130


# ---------------------------------------------------------------------- replay
def cmd_replay(args) -> int:
    from .brain import timing_table
    from .clock import ActionTiming
    from .telemetry import RunRecordError, iter_run

    path = Path(args.run)
    if path.is_dir():
        latest = max(
            (entry for entry in path.glob("*.jsonl") if entry.is_file()),
            key=lambda entry: (entry.stat().st_mtime_ns, entry.name),
            default=None,
        )
        if latest is None:
            print(f"no runs in {path}")
            return 1
        path = latest
    events = []
    incomplete = False
    try:
        for event in iter_run(path):
            events.append(event)
    except RunRecordError as exc:
        if not exc.unterminated or not events:
            print(f"cannot replay {path}: {exc}", file=sys.stderr)
            return 1
        incomplete = True
        print(
            f"warning: {path}: {exc} at the end of the log; showing complete records only",
            file=sys.stderr,
        )
    except OSError as exc:
        print(f"cannot replay {path}: {exc.strerror}", file=sys.stderr)
        return 1
    timings = []
    print(f"replay {path}")
    for ev in events:
        kind = ev["type"]
        if kind == "session":
            print(f"session: provider={ev.get('provider')} decider={ev.get('decider')} live={ev.get('live')}")
        elif kind == "turn":
            print(f"[{ev['t']:7.3f}] turn {ev['turn']} frame #{ev['frame_seq']}")
        elif kind == "turn_done":
            for line in (ev.get("text") or "").splitlines():
                if line.strip():
                    print(f"           | {line}")
        elif kind == "timing":
            fields = {k: ev.get(k) for k in ActionTiming.__dataclass_fields__}
            timings.append(ActionTiming(**fields))
        elif kind == "run_done":
            print(f"[{ev['t']:7.3f}] {ev['status']}: {ev.get('summary', '')}")
    if timings:
        print()
        print(timing_table(timings))
    return 1 if incomplete else 0


# ----------------------------------------------------------------------- bench
def cmd_bench(args) -> int:
    if args.target == "live" and sys.platform == "win32":
        print("bench live requires the macOS app", file=sys.stderr)
        return 2
    if args.target == "live":
        from .bench_live import bench_live

        cfg = _config_from_args(args)
        try:
            return asyncio.run(bench_live(args, cfg))
        except KeyboardInterrupt:
            return 130
    from .capture.backends import make_backend
    from .capture.displays import pick_display
    from .capture.gate import encode_jpeg

    cfg = _config_from_args(args)
    try:
        display = pick_display(cfg.display)
        backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    except Exception as exc:
        print(f"capture unavailable: {exc}", file=sys.stderr)
        return 2
    grabs, encs, sizes = [], [], []
    for _ in range(args.n):
        t0 = time.perf_counter()
        img = backend.grab(display, cfg.max_edge)
        t1 = time.perf_counter()
        jpeg = encode_jpeg(img, cfg.jpeg_quality)
        t2 = time.perf_counter()
        grabs.append((t1 - t0) * 1000)
        encs.append((t2 - t1) * 1000)
        sizes.append(len(jpeg))
    med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
    print(
        f"capture {backend.name}: {img.width}x{img.height}, grab median {med(grabs):.1f} ms, "
        f"jpeg q{cfg.jpeg_quality} median {med(encs):.1f} ms, {med(sizes) // 1024} KB"
    )
    if args.provider:
        for _ in range(args.provider_n):
            print(f"{args.provider}: {asyncio.run(_ping(args.provider, cfg))}")
    return 0


# ---------------------------------------------------------------------- models
def cmd_models(args) -> int:
    """Public model list of OpenRouter or Vercel AI Gateway, no key sent."""
    from . import catalog

    cfg = _config_from_args(args)
    try:
        cat = catalog.load(args.catalog_vendor, cfg, refresh=args.refresh)
    except (catalog.CatalogError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    models = cat.filtered(vision=args.vision, tools=args.tools)
    if args.json:
        print(json.dumps(catalog.to_json(cat, models), indent=1))
        return 0
    wants = " and ".join(w for w, on in (("take images", args.vision), ("call tools", args.tools)) if on)
    print(
        f"{cat.vendor} models{' that ' + wants if wants else ''}: {len(models)} of {len(cat.models)} "
        f"(catalog from {cat.date}, {cat.source})"
    )
    for m in models:
        mark = "  tested with OpenSkydive" if m.tested else ""
        caps = ",".join(c for c, on in (("images", m.vision), ("tools", m.tools)) if on) or "-"
        print(f"  {cat.vendor}:{m.id:<48} {caps:<13}{mark}")
    if not args.vision or not args.tools:
        print(f"OpenSkydive needs both: openskydive models --provider {cat.vendor} --vision --tools")
    return 0


# ------------------------------------------------------------------------ main
STT_LANGUAGE_HELP = (
    "spoken language as an ISO 639-1 code (es, fr, de, pt-BR, ar, hi, zh, ja, ko, ru ...) "
    "or auto (default): sent to speech-to-text and named in the planner prompt"
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="openskydive",
        description="Voice-and-screen computer-use agent for macOS and Windows",
    )
    p.add_argument("--version", action="version", version=f"openskydive {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--config", help="TOML config path")
        sp.add_argument(
            "--key-env",
            action="append",
            metavar="VENDOR=ENV",
            help="read VENDOR's key from env var ENV (e.g. anthropic=MY_CLAUDE_KEY)",
        )
        sp.add_argument("--display", type=int, help="0 = display under cursor (default), N = Nth display")
        sp.add_argument(
            "--exclude-app", action="append", metavar="BUNDLE_ID", help="hide an app from capture (macOS only)"
        )
        sp.add_argument("--capture-backend", default="auto", choices=["auto", "sck", "mss"])

    r = sub.add_parser("run", help="run the agent loop")
    common(r)
    r.add_argument("--provider", help="vendor:model, e.g. openrouter:google/gemini-3.1-flash-lite")
    r.add_argument("--decider", help="local | openai:gpt-6-luna | structured:<provider> | jev")
    r.add_argument("--text", help="task text")
    r.add_argument("--voice", action="store_true", help="listen on the microphone")
    r.add_argument("--voice-file", help="use a 16-bit WAV file as the microphone")
    r.add_argument(
        "--stt",
        help="speech-to-text spec, e.g. openai:gpt-4o-mini-transcribe or deepseek:asr, or "
        "whisper-local to keep the audio on this Mac (setup: the README section Voice that stays on your Mac)",
    )
    r.add_argument("--stt-language", metavar="CODE", help=STT_LANGUAGE_HELP)
    mode = r.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="print commands, inject nothing (default)")
    mode.add_argument("--live", action="store_true", help="inject real input")
    r.add_argument("--yes-live", action="store_true", help="skip the interactive live-mode confirmation")
    r.add_argument("--max-turns", type=int)
    r.add_argument("--fps", type=float)
    r.add_argument("--runs-dir")
    r.add_argument("--no-tap", action="store_true", help="disable the input monitor (dry-run only on Windows)")
    r.add_argument(
        "--no-confirm", action="store_true", help="never ask before sending, deleting, paying or entering credentials"
    )
    r.add_argument("--quiet", action="store_true", help="hide mapped OS events")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("doctor", help="check permissions, keys and providers")
    common(d)
    d.add_argument("--ping", action="store_true", help="send a tiny request to each provider with a key")
    d.add_argument("--ping-spec", action="append", help="provider spec to ping (repeatable)")
    d.add_argument("--stt", help="check this speech-to-text spec instead of the configured one (e.g. whisper-local)")
    d.add_argument("--stt-language", metavar="CODE", help=STT_LANGUAGE_HELP)
    d.set_defaults(func=cmd_doctor)

    m = sub.add_parser("models", help="list a provider's public models (OpenRouter, Vercel AI Gateway); no key is sent")
    m.add_argument("--config", help="TOML config path")
    m.add_argument("--provider", dest="catalog_vendor", required=True, choices=["openrouter", "vercel"])
    m.add_argument("--vision", action="store_true", help="only models that take images")
    m.add_argument("--tools", action="store_true", help="only models that call tools")
    m.add_argument("--json", action="store_true", help="machine-readable output (for the app's model picker)")
    m.add_argument("--refresh", action="store_true", help="fetch now instead of using the cache (24 h)")
    m.set_defaults(func=cmd_models)

    rp = sub.add_parser("replay", help="print a recorded run (JSONL) with its timing table")
    rp.add_argument("run", nargs="?", default="runs", help="run file or runs/ directory (latest)")
    rp.set_defaults(func=cmd_replay)

    b = sub.add_parser("bench", help="measure capture and provider latency, or Live mode vs the planner (bench live)")
    common(b)
    b.add_argument("target", nargs="?", default="capture", choices=["capture", "live"])
    b.add_argument("-n", type=int, default=10)
    b.add_argument("--provider", help="also ping this provider")
    b.add_argument("--provider-n", type=int, default=3)
    lb = b.add_argument_group("bench live (FixtureApp, background mode, scripted WAV request)")
    lb.add_argument("--runs", type=int, default=10)
    lb.add_argument("--modes", default="live,planner", help="comma list: live, planner")
    lb.add_argument("--live-provider", default="gemini-live:gemini-4-live")
    lb.add_argument(
        "--planner", default="gemini-computer-use:gemini-3.5-flash-lite", help="provider for the planner loop"
    )
    lb.add_argument("--decider", help="decider for the safety gate and check (default from config)")
    lb.add_argument("--stt", help="speech-to-text for the planner path")
    lb.add_argument("--openskydive", help="path to the native client (default app/build/openskydive-client)")
    lb.add_argument("--fixture", help="path to FixtureApp.app (default app/build/FixtureApp.app)")
    lb.add_argument("--wav", help="request WAV (16-bit mono); default: generated with `say`")
    lb.add_argument("--timeout", type=float, default=40.0, help="seconds per run")
    lb.add_argument("--pause", type=float, default=2.0, help="seconds between runs")
    lb.add_argument("--out-dir", help="logs and results.json (default: a temp dir)")
    lb.add_argument("--json", help="also copy results.json here")
    b.set_defaults(func=cmd_bench)
    serve = sub.add_parser("serve", help="listen for v1 app sessions")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    for key in ("provider", "decider", "stt", "config"):
        serve.add_argument("--" + key)
    serve.add_argument("--stt-language", metavar="CODE", help=STT_LANGUAGE_HELP)
    serve.add_argument("--runs-dir", help="write a JSONL timing log per app session here (local only)")
    serve.add_argument("--pointer", help="pointer lane for `point` lines: dexter or dexter:ws://host:port/ws")
    serve.set_defaults(func=cmd_serve)
    mcp = sub.add_parser("mcp", help="expose local brain tools over stdio or HTTP")
    mcp.add_argument("--http", metavar="127.0.0.1:8766")
    mcp.set_defaults(func=cmd_mcp)
    from .update import add_parser as add_update_parser

    add_update_parser(sub)  # openskydive update check|download (design: src/openskydive/update.py)
    return p


def serve_notes(cfg: Config) -> list[str]:
    """Adjust cfg for an unattended brain and say what changed, in plain words."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(f"safety checker {cfg.decider} has no key, using the offline 'local' checker")
        cfg.decider = "local"
    if (
        not _vendor_has_key(cfg, cfg.stt)
        and _key_vendor(cfg.provider) == "deepseek"
        and _vendor_has_key(cfg, cfg.provider)
    ):
        # Only when DeepSeek is the planner: it already gets the screen, so
        # voice never goes to a company the app did not name.
        notes.append(f"speech-to-text {cfg.stt} has no key, using deepseek:asr")
        cfg.stt = "deepseek:asr"
    from_app = os.environ.get(APP_KEYS_ENV)
    key_vendor = _key_vendor(cfg.provider)
    if not _vendor_has_key(cfg, cfg.provider):
        env = KEY_ENV_FOR.get(key_vendor or "", f"a {key_vendor} key")
        if from_app is not None:
            notes.append(
                f"model {cfg.provider} needs {env}, which is not saved in OpenSkydive.app: tasks will fail "
                "until you paste it in Settings > Models or pick another model"
            )
        else:
            notes.append(
                f"model {cfg.provider} needs {env}, which is not set: tasks will fail until you export "
                f"{env}=... before starting this brain, or pick another model. Keys saved in "
                "OpenSkydive.app reach only the brain the app starts"
            )
    elif key_vendor is not None:
        src = cfg.api_key_source(key_vendor)
        supplied = set(filter(None, (from_app or "").split(",")))
        where = "from OpenSkydive.app (Keychain)" if src in supplied else "from this environment"
        notes.append(f"model {cfg.provider} uses {src}, {where}")
    from .audio.stt import LOCAL_VENDOR, LocalURLError, language_name, loopback_url

    if split_spec(cfg.stt)[0] == LOCAL_VENDOR:
        try:
            notes.append(
                f"speech-to-text {cfg.stt} at {loopback_url(cfg.base_url_unchecked(LOCAL_VENDOR))}: "
                "audio stays on this Mac"
            )
        except LocalURLError as exc:
            notes.append(f"speech-to-text {cfg.stt} is refused: {exc}")
    if cfg.stt_language:
        notes.append(f"spoken language: {language_name(cfg.stt_language)} ({cfg.stt_language})")
    return notes


def interpreter_line(executable: str | None = None, prefix: str | None = None, base_prefix: str | None = None) -> str:
    """One startup line naming the Python that runs this brain, so a log shows
    whether the app used its bundled runtime, a venv, or another Python."""
    import platform

    exe = executable or sys.executable
    prefix = prefix or sys.prefix
    base_prefix = base_prefix or sys.base_prefix
    p = Path(prefix)
    if p.name == "python" and p.parent.name == "brain" and (p.parent / "manifest.json").exists():
        origin = "bundled in OpenSkydive.app"
    elif prefix != base_prefix:
        origin = f"venv {prefix}"
    else:
        origin = "not bundled"
    return f"brain python: {exe} (Python {platform.python_version()}, {origin})"


def exit_with_app(stdin=None) -> None:
    """OpenSkydive.app keeps our stdin open; when the app goes away (even a crash
    or force quit) stdin closes and the brain it started exits with it, so a
    stale brain with old keys never outlives the app."""
    import signal
    import threading

    stream = stdin or sys.stdin.buffer

    def watch():
        try:
            while stream.read(4096):
                pass
        except (OSError, ValueError):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=watch, name="exit-with-app", daemon=True).start()


def cmd_serve(args):
    from .server import serve

    cfg = _config_from_args(args)
    if getattr(args, "runs_dir", None):
        cfg.log_sessions = True
    print(interpreter_line(), flush=True)
    for note in serve_notes(cfg):
        print(f"note: {note}", flush=True)
    if os.environ.get("OPENSKYDIVE_EXIT_WITH_APP") == "1":
        exit_with_app()
    if cfg.pointer and cfg.pointer.strip().lower() not in ("off", "none"):
        from .point import PointerError, pointer_url

        try:
            print(
                f"pointer lane: {cfg.pointer} at {pointer_url(cfg.pointer, cfg)} "
                "(used only by clients with a target app)",
                flush=True,
            )
        except PointerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(
        f"brain listening on ws://{args.host}:{args.port}/v1/session (provider={cfg.provider} decider={cfg.decider})",
        flush=True,
    )
    try:
        asyncio.run(serve(args.host, args.port, cfg))
    except OSError as exc:
        # 48 on macOS, 98 on Linux; Windows sockets report WSAEADDRINUSE (10048).
        if exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)):
            check = f"netstat -ano | findstr :{args.port}" if sys.platform == "win32" else f"lsof -i :{args.port}"
            print(
                f"error: port {args.port} is already in use. Another brain may be running "
                f"(check with: {check}), or pass --port.",
                file=sys.stderr,
            )
            return 2
        raise
    except KeyboardInterrupt:
        return 0


def cmd_mcp(args):
    from .mcp import run

    run(args.http)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
