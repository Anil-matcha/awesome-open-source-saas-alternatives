"""`openskydive bench live`: Live mode vs the planner loop on FixtureApp.

Each run: fresh FixtureApp (opened in the background, never activated), the
headless `openskydive` client in background mode limited to FixtureApp, an
in-process brain, and a scripted spoken request from a WAV generated with
macOS `say` (no microphone). The WAV goes through the same binary audio path a
client mic uses. Completion is verified independently by reading FixtureApp's
labels over AX with `openskydive read`.

Clocks (all on the brain's session clock):
  speech start / end   first and last voiced 20 ms frame of the WAV as sent
  first action         first acknowledged mutating command (click/type/press)
  verified             opened-label reads "Opened Jev result 2"
"""

from __future__ import annotations

import array
import asyncio
import json
import math
import shutil
import statistics
import struct
import subprocess
import tempfile
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import Config

# A person pauses between the two instructions; `say` needs the pause spelled out.
REQUEST = "Search for Jev, J E V. [[slnc 800]] Then open the second result."
REQUEST_TEXT = "Search for Jev, J E V. Then open the second result."
EXPECT_SEARCH = "Results for Jev"
EXPECT_OPEN = "Opened Jev result 2"
HEADER = struct.Struct(">BdI")
CHUNK_S = 0.04


@dataclass
class RunResult:
    mode: str
    run: int
    ok: bool = False
    speech_start: float | None = None
    speech_end: float | None = None
    first_action: float | None = None
    search_done: float | None = None
    verified: float | None = None
    end_to_first_ms: float | None = None  # speech end -> first action (negative: before you finish)
    start_to_first_ms: float | None = None
    action_to_verified_ms: float | None = None
    end_to_verified_ms: float | None = None
    frames_to_model: int = 0
    active_s: float = 0.0
    frames_per_min: float = 0.0
    cost_usd: float = 0.0
    cost_per_min: float = 0.0
    model_calls: int = 0
    decisions: int = 0
    grounder_calls: int = 0
    guard_passed: int = 0
    guard_blocked: int = 0
    guard_held: int = 0
    guard_tripped: str | None = None
    actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ audio
def make_wav(text: str, out: Path) -> Path:
    aiff = out.with_suffix(".aiff")
    subprocess.run(["say", "-o", str(aiff), text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(aiff), str(out)], check=True)
    aiff.unlink(missing_ok=True)
    return out


def read_wav(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError("need 16-bit mono WAV")
        return w.readframes(w.getnframes()), w.getframerate()


def voiced_span(pcm: bytes, rate: int, threshold_db: float = -40.0) -> tuple[float, float]:
    """(first, last) voiced second, from 20 ms RMS frames."""
    a = array.array("h")
    a.frombytes(pcm)
    step = rate // 50
    voiced = []
    for i in range(0, len(a), step):
        seg = a[i : i + step]
        if not seg:
            continue
        rms = math.sqrt(sum(x * x for x in seg) / len(seg)) / 32768
        if rms > 0 and 20 * math.log10(rms) > threshold_db:
            voiced.append(i / rate)
    if not voiced:
        return 0.0, len(a) / rate
    return voiced[0], voiced[-1] + 0.02


# ------------------------------------------------------------- accounting
class GuardTripped(RuntimeError):
    """A frame showed content outside FixtureApp: stop the whole bench."""


class CountingDecider:
    """Wraps a decider to count calls and images (for the cost estimate)."""

    def __init__(self, inner, counter: dict):
        self.inner = inner
        self.name = getattr(inner, "name", "decider")
        self.counter = counter

    async def decide(self, questions, **kw):
        self.counter["calls"] += 1
        self.counter["images"] += len(kw.get("images") or ())
        return await self.inner.decide(questions, **kw)


def decision_cost(counter: dict) -> float:
    # Decisions API: $0.10 per 1M input tokens, output free. ~300 text tokens
    # per call plus ~1,600 per 1280 px screenshot (OpenAI image tiling).
    return (counter["calls"] * 300 + counter["images"] * 1600) * 0.10 / 1e6


# ------------------------------------------------------------------ bench
class Bench:
    def __init__(self, cfg: Config, *, openskydive: Path, fixture: Path, out_dir: Path, log=print):
        self.cfg = cfg
        self.openskydive = openskydive
        self.fixture = fixture
        self.out_dir = out_dir
        self.log = log
        self.hub = None
        self.port = 0
        self.server = None

    async def read_label(self, ident: str) -> str:
        p = await asyncio.create_subprocess_exec(
            str(self.openskydive),
            "read",
            "--app",
            "FixtureApp",
            "--id",
            ident,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await p.communicate()
        return out.decode().strip()

    async def calibrate(self) -> list[str]:
        """Scripts for the offline planner (`fake:fixture`): the fake model
        cannot see, so its two turns use FixtureApp's real AX positions,
        measured once by searching locally (openskydive act, background mode)."""

        async def locate(ident: str, *, in_app_frame: bool = False) -> str:
            args = [str(self.openskydive), "locate", "--app", "FixtureApp", "--id", ident]
            if in_app_frame:
                args.append("--in-app-frame")
            p = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await p.communicate()
            xy = out.decode(errors="replace").split()
            if p.returncode != 0 or len(xy) != 2 or not all(v.isascii() and v.isdecimal() for v in xy):
                raise RuntimeError(f"calibration failed: no FixtureApp coordinates for {ident}")
            return " ".join(xy)

        await self.fixture_up()
        # Local act uses display pixels. The brain receives a crop of FixtureApp.
        display_field = await locate("search-field")
        p = await asyncio.create_subprocess_exec(
            str(self.openskydive),
            "act",
            "--mode",
            "background",
            "--app",
            "FixtureApp",
            f"click {display_field}",
            'type "Jev"',
            "press enter",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if await p.wait() != 0:
            raise RuntimeError("calibration failed: the native client could not prepare FixtureApp")
        await asyncio.sleep(0.5)
        # Probe.act can print command failures without exiting nonzero.
        if await self.read_label("result-label") != EXPECT_SEARCH:
            raise RuntimeError("calibration failed: FixtureApp did not show the expected search result")
        field = await locate("search-field", in_app_frame=True)
        second = await locate("result-2", in_app_frame=True)
        return [f'click {field}\ntype "Jev"\npress enter\n', f'click {second}\ndone "opened the second result"\n']

    async def start_brain(self) -> None:
        from websockets.asyncio.server import serve

        from .server import Hub

        self.hub = Hub(self.cfg)
        self.server = await serve(self.hub.websocket, "127.0.0.1", 0, max_size=8 << 20, origins=[None])
        self.port = self.server.sockets[0].getsockname()[1]

    async def fixture_up(self) -> None:
        subprocess.run(["pkill", "-x", "FixtureApp"], check=False)
        await asyncio.sleep(0.5)
        subprocess.run(["open", "-g", "-n", str(self.fixture)], check=True)
        for _ in range(40):
            await asyncio.sleep(0.25)
            if (await self.read_label("opened-label")) == "Nothing opened":
                return
        raise RuntimeError("FixtureApp did not come up (Accessibility permission for this terminal?)")

    async def client_up(self, log_path: Path):
        before = set(self.hub.sessions)
        fh = log_path.open("w", encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            str(self.openskydive),
            "connect",
            "--brain",
            f"ws://127.0.0.1:{self.port}",
            "--mode",
            "background",
            "--target-app",
            "FixtureApp",
            "--capture",
            "app",
            "--confirm",
            "yes",
            "--fps",
            "4",
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
        for _ in range(100):
            await asyncio.sleep(0.1)
            new = set(self.hub.sessions) - before
            if new:
                s = new.pop()
                if await s.ring.wait_first(8):
                    return proc, s, fh
                break
        try:
            proc.kill()
        except ProcessLookupError:
            pass  # the client already exited
        await proc.wait()
        fh.close()
        if "no capturable window" in log_path.read_text(encoding="utf-8", errors="replace"):
            raise RuntimeError(
                "FixtureApp is not on screen (another Space?): the client captures nothing, so the bench cannot run"
            )
        raise RuntimeError(f"openskydive did not connect or send frames (see {log_path})")

    async def stream_audio(self, s, pcm: bytes, rate: int, *, tail_s: float, stop: asyncio.Event) -> None:
        """Send the WAV in 40 ms chunks at real-time pace, then silence."""
        step = int(rate * CHUNK_S) * 2
        seq = 0
        t0 = time.monotonic()
        silence = b"\0" * step
        n_tail = int(tail_s / CHUNK_S)
        chunks = [pcm[i : i + step] for i in range(0, len(pcm), step)] + [silence] * n_tail
        for i, c in enumerate(chunks):
            if stop.is_set() and i * step >= len(pcm):
                return
            seq += 1
            s.media(HEADER.pack(2, s.clock.now(), seq) + c)
            delay = t0 + (i + 1) * CHUNK_S - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

    async def run_one(
        self,
        mode: str,
        i: int,
        pcm: bytes,
        rate: int,
        span: tuple[float, float],
        *,
        live_provider: str,
        planner: str,
        timeout_s: float,
    ) -> RunResult:
        import openskydive.server.session as session_mod

        from .telemetry import Telemetry, read_run

        r = RunResult(mode, i)
        counter = {"calls": 0, "images": 0}
        orig = session_mod.get_decider
        session_mod.get_decider = lambda spec, cfg: CountingDecider(orig(spec, cfg), counter)
        orig_provider = session_mod.get_provider
        if planner.startswith("fake:fixture"):
            from .providers.fake import FakeProvider

            session_mod.get_provider = lambda spec, cfg: FakeProvider("fixture", script=self.planner_scripts)
        self.cfg.provider = planner
        await self.fixture_up()
        proc, s, fh = await self.client_up(self.out_dir / f"openskydive-{mode}-{i}.log")
        tele = None
        guard = None
        watchdog = None
        try:
            guard = await assert_private(s)
            watchdog = asyncio.create_task(guard_watchdog(s, guard))
            (self.out_dir / f"frame-{mode}-{i}.jpg").write_bytes(s.ring.newest().jpeg)  # what the model will see
            if mode == "planner":
                tele = s.telemetry = Telemetry(self.out_dir / "runs", s.clock)
            else:
                await s.live_start(live_provider)
                agent = s.live  # Keep this run's metrics even if the provider disconnects.
                await asyncio.sleep(1.5)  # let the first frames reach the model
            stop = asyncio.Event()
            t0 = s.clock.now()
            r.speech_start, r.speech_end = t0 + span[0], t0 + span[1]
            tail = timeout_s if mode == "live" else 0.0
            audio = asyncio.create_task(self.stream_audio(s, pcm, rate, tail_s=tail, stop=stop))
            if mode == "planner":
                await audio
                await s.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if guard.tripped:
                    raise GuardTripped(guard.tripped)
                if r.search_done is None and (await self.read_label("result-label")) == EXPECT_SEARCH:
                    r.search_done = s.clock.now()
                if (await self.read_label("opened-label")) == EXPECT_OPEN:
                    r.verified = s.clock.now()
                    r.ok = True
                    break
                await asyncio.sleep(0.05)
            stop.set()
            if guard.tripped:
                raise GuardTripped(guard.tripped)
            acted = [a for a in s.acted if a[0] >= t0]
            r.actions = [a[2] for a in acted]
            if acted:
                r.first_action = acted[0][0]
            end = r.verified or s.clock.now()
            r.active_s = round(end - r.speech_start, 2)
            mins = max(r.active_s, 1e-3) / 60
            if mode == "live":
                summ = agent.summary()
                r.frames_to_model = agent.metrics.frames_sent
                r.model_calls = len(agent.metrics.tool_calls)
                g = agent.resolver.grounder
                r.grounder_calls = g.calls if g else 0
                r.cost_usd = summ["cost_usd"]
                if g and g.calls:
                    from .live.base import PRICES

                    gm = PRICES.get(g.spec.split(":", 1)[-1], PRICES["gemini-3.5-flash-lite"])
                    r.cost_usd += (g.input_tokens * gm["in_image"] + g.output_tokens * gm["out_text"]) / 1e6
                r.notes += [f"usage {summ['usage']}", f"resolver {summ['resolver']}"] + [
                    f"error {e}" for e in summ["errors"]
                ]
                (self.out_dir / f"trace-live-{i}.json").write_text(
                    json.dumps(agent.trace, indent=1, default=str), encoding="utf-8"
                )
                audio.cancel()
                await asyncio.gather(audio, return_exceptions=True)
            else:
                if s.job:
                    await asyncio.wait({s.job}, timeout=1)
                tele.close()
                from .live.base import PRICES, STT_PER_MIN

                pm = PRICES.get(planner.split(":", 1)[-1], PRICES["gemini-3.5-flash-lite"])
                ev = read_run(tele.path)
                turns = [e for e in ev if e["type"] == "turn_done"]
                tin = sum(e.get("input_tokens") or 0 for e in turns)
                tout = sum(e.get("output_tokens") or 0 for e in turns)
                r.model_calls = len(turns)
                r.frames_to_model = len(turns) * self.cfg.frames_per_turn
                stt_model = self.cfg.stt.split(":", 1)[-1]
                r.cost_usd = (tin * pm["in_image"] + tout * pm["out_text"]) / 1e6 + len(pcm) / 2 / rate / 60 * (
                    0.0 if self.cfg.stt.startswith("fake") else STT_PER_MIN.get(stt_model, 0.003)
                )
                r.notes.append(f"planner tokens in={tin} out={tout} turns={len(turns)}")
                if s.last_error:
                    r.notes.append(f"error {s.last_error}")
            r.decisions = counter["calls"]
            paid_decider = self.cfg.decider.split(":", 1)[0] in {"openai", "openai-decisions", "decisions"}
            r.cost_usd = round(r.cost_usd + (decision_cost(counter) if paid_decider else 0.0), 5)
            r.frames_per_min = round(r.frames_to_model / mins, 1)
            r.cost_per_min = round(r.cost_usd / mins, 4)
            if r.first_action is not None:
                r.end_to_first_ms = round((r.first_action - r.speech_end) * 1000)
                r.start_to_first_ms = round((r.first_action - r.speech_start) * 1000)
                if r.verified is not None:
                    r.action_to_verified_ms = round((r.verified - r.first_action) * 1000)
            if r.verified is not None:
                r.end_to_verified_ms = round((r.verified - r.speech_end) * 1000)
        except GuardTripped as exc:
            r.guard_tripped = str(exc)
            r.notes.append(f"GuardTripped: {exc}")
        finally:
            if watchdog is not None:
                watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
            session_mod.get_decider = orig
            session_mod.get_provider = orig_provider
            if s.live is not None:
                await s.live_stop()
            if guard is not None:
                r.guard_passed, r.guard_blocked, r.guard_held = guard.passed, guard.blocked, guard.held
                r.notes.append(
                    f"guard passed={guard.passed} held={guard.held} blocked={guard.blocked} "
                    f"worst={guard.worst:.3%} sizes={sorted(guard.by_size)}"
                )
                (self.out_dir / f"guard-{mode}-{i}.json").write_text(json.dumps(guard.log), encoding="utf-8")
            await s.stop(False)
            if proc.returncode is not None:
                r.notes.append(f"openskydive exited early with code {proc.returncode}")
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 5)
            except ProcessLookupError:
                pass  # already gone; reported above
            except TimeoutError:
                proc.kill()
            fh.close()
        return r


async def assert_private(s):
    """Install the per-frame guard before any model sees a frame: from now on
    every frame showing anything outside FixtureApp's window rects is dropped
    at ingest, and the frames already in the ring must pass too. Returns the
    guard (its counts go in the run result). See openskydive/privacy.py."""
    from .privacy import FrameGuard

    els = await s.ax_query() or []
    if not els or not s.ax_windows or not s.ax_frame:
        raise RuntimeError("no FixtureApp elements or windows over AX; refusing to send frames")
    guard = FrameGuard(s.ax_windows, size=tuple(s.ax_frame))
    s.frame_guard = guard  # installed first, so no frame slips in between
    held = s.ring.latest(64)
    if not held or not all(guard(f.jpeg) for f in held):
        raise GuardTripped(guard.tripped or "a held frame does not match FixtureApp's window rects")
    return guard


async def guard_watchdog(s, guard, poll: float = 0.05) -> None:
    """Trip the guard when held frames last too long even if no new frame
    arrives, and end Live and tasks at once when it trips."""
    while not guard.held_too_long():
        await asyncio.sleep(poll)
    if not s.guard_stopped:
        s.guard_stopped = True
        await s.stop_for_guard()


def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def table(results: list[RunResult]) -> str:
    rows = [
        ("Runs verified", lambda rs: f"{sum(r.ok for r in rs)}/{len(rs)}"),
        ("Speech end -> first action (ms)", lambda rs: _fmt(median(r.end_to_first_ms for r in rs))),
        ("Speech start -> first action (ms)", lambda rs: _fmt(median(r.start_to_first_ms for r in rs))),
        ("First action -> verified (ms)", lambda rs: _fmt(median(r.action_to_verified_ms for r in rs))),
        ("Speech end -> verified (ms)", lambda rs: _fmt(median(r.end_to_verified_ms for r in rs))),
        ("Frames to the model per minute", lambda rs: _fmt(median(r.frames_per_min for r in rs), 1)),
        ("Model calls (tool calls / planner turns)", lambda rs: _fmt(median(r.model_calls for r in rs), 1)),
        ("Decisions calls", lambda rs: _fmt(median(r.decisions for r in rs), 1)),
        ("Cost per run (USD, paid-tier prices)", lambda rs: _fmt(median(r.cost_usd for r in rs), 4)),
        ("Cost per active minute (USD)", lambda rs: _fmt(median(r.cost_per_min for r in rs), 4)),
        ("Frames checked by the guard (total)", lambda rs: str(sum(r.guard_passed + r.guard_blocked for r in rs))),
        ("Frames held by the guard, new size (total)", lambda rs: str(sum(r.guard_held for r in rs))),
        ("Frames blocked by the guard (total)", lambda rs: str(sum(r.guard_blocked for r in rs))),
    ]
    modes = sorted({r.mode for r in results}, key=lambda m: m != "live")
    head = "| Median over runs | " + " | ".join(f"{m}" for m in modes) + " |"
    sep = "|---|" + "---:|" * len(modes)
    lines = [head, sep]
    for name, fn in rows:
        lines.append(f"| {name} | " + " | ".join(fn([r for r in results if r.mode == m]) for m in modes) + " |")
    return "\n".join(lines)


def _fmt(v, nd=0):
    if v is None:
        return "-"
    return f"{v:.{nd}f}" if nd else f"{v:.0f}"


async def bench_live(args, cfg: Config) -> int:
    root = Path(__file__).resolve().parents[2]
    openskydive = Path(args.openskydive or root / "app/build/openskydive-client")
    fixture = Path(args.fixture or root / "app/build/FixtureApp.app")
    for p in (openskydive, fixture):
        if not p.exists():
            print(f"missing {p}: build with `OPENSKYDIVE_CONFIG=debug app/scripts/bundle.sh`")
            return 2
    out_dir = Path(args.out_dir or tempfile.mkdtemp(prefix="openskydive-bench-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = Path(args.wav) if args.wav else make_wav(REQUEST, out_dir / "request.wav")
    pcm, rate = read_wav(wav)
    span = voiced_span(pcm, rate)
    print(f"request: {wav} ({len(pcm) / 2 / rate:.2f} s, voiced {span[0]:.2f}-{span[1]:.2f} s)")
    # Offline: fake models, fake STT, local decider, no grounder. Nothing
    # leaves the machine; this measures OpenSkydive's own pipeline.
    if args.live_provider.startswith("fake"):
        cfg.grounder = ""
    if args.planner.startswith("fake"):
        cfg.stt = "fake:" + REQUEST_TEXT
    if args.live_provider.startswith("fake") and args.planner.startswith("fake") and not args.decider:
        cfg.decider = "local"
    bench = Bench(cfg, openskydive=openskydive, fixture=fixture, out_dir=out_dir)
    bench.planner_scripts = await bench.calibrate() if args.planner.startswith("fake:fixture") else []
    await bench.start_brain()
    results: list[RunResult] = []
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    tripped = None
    try:
        for i in range(1, args.runs + 1):
            if tripped:
                break
            for mode in modes:
                try:
                    r = await bench.run_one(
                        mode,
                        i,
                        pcm,
                        rate,
                        span,
                        live_provider=args.live_provider,
                        planner=args.planner,
                        timeout_s=args.timeout,
                    )
                except Exception as exc:
                    r = RunResult(mode, i, notes=[f"{type(exc).__name__}: {exc}"[:300]])
                results.append(r)
                print(
                    f"{mode:<8} run {i:>2}: {'OK ' if r.ok else 'FAIL'} end->act {_fmt(r.end_to_first_ms)} ms, "
                    f"act->verified {_fmt(r.action_to_verified_ms)} ms, end->verified {_fmt(r.end_to_verified_ms)} ms, "
                    f"frames/min {r.frames_per_min}, ${r.cost_usd:.4f}, guard held {r.guard_held} "
                    f"blocked {r.guard_blocked} | {'; '.join(r.actions)[:120]}"
                )
                for n in r.notes:
                    if "error" in n.lower() or not r.ok:
                        print(f"           {n[:200]}")
                if r.guard_tripped:
                    tripped = f"{mode} run {i}: {r.guard_tripped}"
                    print(f"FRAME GUARD TRIPPED ({tripped}); stopping the whole bench")
                    break
                await asyncio.sleep(args.pause)
    finally:
        subprocess.run(["pkill", "-x", "FixtureApp"], check=False)
        bench.server.close()
    print()
    print(table(results))
    out = out_dir / "results.json"
    out.write_text(json.dumps([asdict(r) for r in results], indent=1), encoding="utf-8")
    print(f"\nraw results: {out}")
    if args.json:
        shutil.copy(out, args.json)
    if tripped:
        print(f"\nFRAME GUARD TRIPPED: {tripped}. The bench stopped; nothing after that frame reached a model.")
        return 3
    return 0 if all(r.ok for r in results) else 1
