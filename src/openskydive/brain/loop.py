"""The planner loop.

Per turn: take the newest frame, build context, stream the model, parse each
complete line and push it onto a dispatch queue while the model keeps
writing. A single dispatcher task runs safety -> executor in order. After the
stream ends, wait for the screen to react, then start the next turn with the
newest frame, held modifiers and confirmed commands.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, TextIO, Protocol

from ..act.events import HeldState, OSEvent
from ..act.executor import ExecResult
from ..act.mapping import Mapping
from ..clock import ActionTiming, SessionClock
from .. import draw
from ..commands import (
    GUIDE_VERBS,
    MAX_LABEL_CHARS,
    MUTATING,
    NORM1000,
    Command,
    LineParser,
    Rejected,
    coordinate_space,
    element_name,
    element_role,
    parse_line,
    quote,
)
from ..decide import base as dq
from ..decide.base import Decider
from ..providers.base import Message, Provider
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..tasks import TaskStore
from ..telemetry import Telemetry
from ..types import Frame
from ..platforms import resolve_platform
from .prompt import build_context, system_prompt

DEICTIC = re.compile(r"\b(this|that|these|those|here|there|it)\b", re.I)


@dataclass
class BrainConfig:
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    dry_run: bool = True
    verify_done: bool = True
    done_threshold: float = 0.5  # step_done below this: keep going, or report unverified
    # After a turn that acted but did not say done, ask step_done about the
    # whole task while the next planner turn starts; at or above this the task
    # ends verified and that turn's commands never run. None disables it.
    early_done_threshold: float | None = 0.8
    replan_check: bool | None = None  # default: on in live mode only
    replan_min_area: float = 0.02  # changes smaller than this share of the frame never trigger needs_replan
    show_events: bool = True
    # How the planner writes X Y: "auto" (the provider's convention), "pixels"
    # or "norm1000" (a 0-1000 grid, converted to the frame's pixels).
    coordinate_space: str = "auto"
    # The user's spoken language (ISO 639-1, "" = not set): a hint in the
    # planner prompt. Command words stay English whatever it is.
    language: str = ""
    # Guide mode: the teaching prompt, and every line outside GUIDE_VERBS is
    # refused here before the safety gate or the client sees it. A turn that
    # does not ask to inspect ends the run: the user acts next.
    guide: bool = False
    # The client's OS from session.create: macos, windows or linux. The
    # planner prompt names ctrl shortcuts instead of cmd off macOS.
    platform: str | None = None  # None: the brain's own OS (platforms.py)
    # The client draws every shape, the answer card and ink (capability
    # `draw`). Off: only point and the four v1 ink lines go out; other draw
    # lines are refused here with feedback.
    draw: bool = True
    # The model sees its own drawings in the screenshots (the client lets
    # the drawing layer into capture). The prompt says which marks are its own.
    draw_visible: bool = False
    # The OpenSkydive app client runs the lines: it can `open "Name"` (prompt.py).
    app_client: bool = False
    # Background mode: input goes to one app's pid, so global shortcuts
    # (Spotlight, Start, the app switcher) never reach the system. They are
    # refused here with feedback, and the rest of that turn is skipped: its
    # typing would land in the target app instead.
    background: bool = False


# Shortcuts the system handles, not the app in front, per platform. Key names
# are the parsed ones: win and super are `cmd`, alt is `option`, ctrl is
# `control`. control+space is left out on purpose: in an editor it is the
# app's own completion shortcut.
GLOBAL_COMBOS = {
    "macos": [{"cmd", "space"}, {"cmd", "option", "space"}, {"cmd", "tab"}, {"cmd", "shift", "tab"}],
    "windows": [
        {"cmd"},
        {"cmd", "s"},
        {"cmd", "r"},
        {"cmd", "tab"},
        {"control", "escape"},
        {"option", "tab"},
        {"option", "shift", "tab"},
    ],
    "linux": [
        {"cmd"},
        {"cmd", "space"},
        {"cmd", "tab"},
        {"option", "tab"},
        {"option", "shift", "tab"},
        {"option", "f2"},
    ],
}


def global_shortcut(cmd: Command, platform: str | None = None) -> bool:
    """True for a `press` of a system-wide shortcut on this platform, such as
    cmd+space on macOS or win or alt+tab on Windows."""
    if cmd.verb != "press":
        return False
    keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k for k in cmd.args["keys"]}
    return keys in GLOBAL_COMBOS[resolve_platform(platform)]


def same_app(opened: str, front: str) -> bool:
    """Is `front` (the frontmost app's name) what `open "opened"` asked for?
    Loose: "Chrome" matches "Google Chrome"; a folder opens in Finder."""
    a = opened.strip().lower().removesuffix(".app").strip()
    b = front.strip().lower().removesuffix(".app").strip()
    return bool(a and b) and (a in b or b in a or b == "finder")


@dataclass
class RunResult:
    status: str  # done | asked | unverified | max_turns | timeout | stopped | stuck | error
    summary: str = ""
    turns: int = 0
    commands: int = 0
    timings: list[ActionTiming] = field(default_factory=list)
    error: str | None = None
    verified_p: float | None = None  # step_done probability when the model said done


class Printer:
    def __init__(self, clock: SessionClock, out: TextIO | None = None):
        self.clock = clock
        self.out = out or sys.stdout

    def __call__(self, msg: str) -> None:
        self.out.write(f"[{self.clock.now():7.3f}] {msg}\n")
        self.out.flush()

    def raw(self, msg: str) -> None:
        self.out.write(msg + "\n")
        self.out.flush()


def _mono_to_session(clock: SessionClock, mono: float | None) -> float | None:
    return None if mono is None else clock.from_mono(mono)


class FrameSource(Protocol):
    def latest(self, n: int = 1) -> list[Frame]: ...
    def newest(self) -> Frame | None: ...
    async def wait_first(self, timeout: float = 5) -> Frame | None: ...
    async def wait_change_after(self, t: float, timeout: float) -> Frame | None: ...


class CommandSink(Protocol):
    held: HeldState
    killswitch: KillSwitch

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult: ...
    def release_all(self) -> list[OSEvent]: ...


class Brain:
    def __init__(
        self,
        *,
        provider: Provider,
        decider: Decider | None,
        ring: FrameSource,
        executor: CommandSink,
        gate: SafetyGate,
        clock: SessionClock,
        telemetry: Telemetry | None = None,
        tasks: TaskStore | None = None,
        killswitch: KillSwitch | None = None,
        config: BrainConfig | None = None,
        printer: Printer | Callable[[str], None] | None = None,
        cursor: Callable[[], tuple[float, float]] | None = None,
        ax_chain: Callable[[float, float], list] | None = None,
        user_idle: Callable[[], float] | None = None,
        pointer=None,
        elements=None,
    ):
        self.provider = provider
        # Pointer lane for `point "..."` lines; None = not available here.
        self.pointer = pointer
        # Accessibility element tables from the client (elements.ElementStore);
        # None = no tables here, coordinates only.
        self.elements = elements
        self.table = None  # the table shown to the model this turn
        self.decider = decider
        self.ring = ring
        self.space = coordinate_space(provider, (config or BrainConfig()).coordinate_space)
        self.executor = executor
        self.gate = gate
        self.clock = clock
        self.telemetry = telemetry
        self.tasks = tasks or TaskStore()
        self.killswitch = killswitch or executor.killswitch
        self.cfg = config or BrainConfig()
        self.print = printer or Printer(clock)
        self.cursor = cursor
        self.ax_chain = ax_chain
        self.user_idle = user_idle
        self.confirmed: list[str] = []
        self.feedback: list[str] = []
        self.transcript: list[str] = []
        self.hints: list[str] = []
        # Hints that go to the model but stay out of run logs (the user's memory).
        self.private_hints: list[str] = []
        self.timings: list[ActionTiming] = []
        self.extra_images: list[Frame] = []
        self.interrupted = asyncio.Event()
        self.task_from_partial = False
        self._done_summary: str | None = None
        self._last_dispatch_t: float | None = None
        self._watchers: list[asyncio.Task] = []  # app-response clocks, outlive their turn
        self._hold: asyncio.Event | None = None  # set = the next turn's commands may run
        self._turn_mutated = False
        self.last_point = None  # PointResult of the last `point` line
        self._inspected = False  # guide: this turn asked to inspect, so another turn follows
        self._showed = False  # guide: this turn had a line that was not refused
        self._refused_turn = False  # background: a global shortcut was refused, skip the rest of the turn
        self._opened: str | None = None  # name of the last `open "..."` that ran
        self.said: list[str] = []  # say lines, in order (guide answers, follow-up context)
        # Verbs this turn ran (refused and denied lines included): a turn of
        # only say (and note/task) lines is a question to the user.
        self._turn_verbs: set[str] = set()
        self.draw_budget = draw.DrawBudget()
        # Repeated-step guard: the action lines of this turn and of the last
        # turn that acted, and how many turns in a row repeated them.
        self._turn_actions: list[str] = []
        self._prev_actions: list[str] = []
        self._repeat_streak = 0
        self._repeat_blocked = 0

    # ------------------------------------------------------------------ utils
    def _log(self, type_: str, **fields) -> None:
        if self.telemetry:
            self.telemetry.event(type_, **fields)

    def interrupt(self, reason: str = "user input") -> None:
        """Called from the input monitor (any thread) when the user takes over."""
        self.interrupted.set()
        self._log("interrupt", reason=reason)

    def add_utterance(self, text: str) -> None:
        """Final transcript. If the task started from a partial, upgrade it."""
        self.transcript.append(text)
        if self.task_from_partial and getattr(self, "task", None):
            self.task_from_partial = False
            if text.strip() != self.task.strip():
                self.feedback.append(f"The user finished speaking; full request: {text!r}")
                self.task = text

    def _cursor_px(self, frame: Frame) -> tuple[int, int] | None:
        if not self.cursor or frame.display is None:
            return None
        try:
            gx, gy = self.cursor()
        except Exception:
            return None
        return Mapping.for_frame(frame).to_shot(gx, gy)

    async def _decide(self, questions, *, text: str, images=()) -> list | None:
        if self.decider is None:
            return None
        t0 = time.perf_counter()
        try:
            answers = await asyncio.wait_for(self.decider.decide(questions, text=text, images=list(images)), 8.0)
        except Exception as exc:
            self.print(f"decide {','.join(q.name for q in questions)} failed: {type(exc).__name__}: {str(exc)[:120]}")
            self._log("decision_error", questions=[q.name for q in questions], error=str(exc)[:300])
            return None
        ms = (time.perf_counter() - t0) * 1000
        self._log(
            "decision",
            backend=getattr(self.decider, "name", ""),
            ms=round(ms, 1),
            answers=[{k: v for k, v in a.__dict__.items() if v is not None} for a in answers],
        )
        return answers

    # --------------------------------------------------------------- grounding
    async def ground_target(self, utterance: str, frame: Frame) -> None:
        """Resolve 'this/that' to an AX element near the cursor via `target`."""
        if not DEICTIC.search(utterance) or not self.ax_chain or not self.cursor or frame.display is None:
            return
        try:
            gx, gy = self.cursor()
            chain = self.ax_chain(gx, gy)
        except Exception:
            return
        labels, seen = [], set()
        for el in chain:
            lbl = el.label()
            if lbl not in seen:
                seen.add(lbl)
                labels.append((lbl, el))
        if len(labels) < 2:
            if labels:
                self.hints.append(f"Element under the cursor: {labels[0][0]}")
            return
        answers = await self._decide(
            [dq.target([l for l, _ in labels])], text=f"User said: {utterance}", images=[frame]
        )
        if not answers or answers[0].choice is None:
            return
        el = dict(labels)[answers[0].choice]
        m = Mapping.for_frame(frame)
        center = m.to_shot(el.x + el.w / 2, el.y + el.h / 2) if el.w else None
        if center and self.space == NORM1000:
            center = (round(center[0] * 1000 / frame.width), round(center[1] * 1000 / frame.height))
        where = f" at {center[0]} {center[1]}" if center else ""
        self.hints.append(f"User most likely means: {answers[0].choice}{where}")
        self.print(f"target -> {answers[0].choice}{where}")

    # ---------------------------------------------------------------- dispatch
    def refuses(self, cmd: Command) -> bool:
        """Guide mode never acts: True for every line it does not allow.
        Background mode: True for global shortcuts and the rest of their turn."""
        if self.cfg.background and (self._refused_turn or global_shortcut(cmd, self.cfg.platform)):
            return True
        return self.cfg.guide and cmd.verb not in GUIDE_VERBS

    def _refuse(self, cmd: Command, timing: ActionTiming, assessment: asyncio.Task | None) -> None:
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        if not self.cfg.guide:
            # Background: never a `done` from a turn whose plan could not run.
            if self._refused_turn:
                self.confirmed.append(f"{cmd.as_written} (skipped: an earlier line was refused)")
            else:
                self._refused_turn = True
                self.confirmed.append(f"{cmd.as_written} (refused: background mode)")
                can_open = self.cfg.app_client and resolve_platform(self.cfg.platform) == "macos"
                how = (
                    'To launch or switch to an app write open "App Name".'
                    if can_open
                    else "Work inside the app you are given, or click inside one of its windows."
                )
                self.feedback.append(
                    f"{cmd.as_written} refused: in Background mode keys reach only the app in front, so system "
                    f"shortcuts (app search, the app switcher) do nothing. {how} The rest of that turn was skipped."
                )
                self.print(f"  REFUSED {cmd.raw}: background mode")
                self._log("background_refused", line=cmd.raw)
            self._finish_timing(timing)
            return
        self.confirmed.append(f"{cmd.as_written} (refused: guide mode never acts)")
        self.feedback.append(
            f"{cmd.as_written} refused: Guide mode never acts. Show it with point, circle or arrow "
            "and let the user do it."
        )
        self.print(f"  REFUSED {cmd.raw}: guide mode")
        self._log("guide_refused", line=cmd.raw)
        self._finish_timing(timing)

    def refuses_draw(self, cmd: Command, timing: ActionTiming, assessment: asyncio.Task | None) -> bool:
        """Check a draw line once (capability and limits). True: refused here,
        with feedback for the model; the run goes on (a drawing is not an action)."""
        if cmd.verb not in draw.ALL_DRAW_VERBS:
            return False
        timing.extra["draw_checked"] = True
        why = self._draw_refusal(cmd)
        if why is None:
            return False
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        timing.extra["soft"] = True
        self.confirmed.append(f"{cmd.as_written} (not drawn: {why})")
        self.feedback.append(f"{cmd.as_written} not drawn: {why}")
        self.print(f"  NOT DRAWN {cmd.raw}: {why}")
        self._log("draw_refused", line=cmd.raw, reason=why)
        self._finish_timing(timing)
        return True

    def _draw_refusal(self, cmd: Command) -> str | None:
        """Why a draw line may not go out (capability, limits), or None."""
        if not self.cfg.draw and not draw.is_legacy(cmd):
            return (
                "this client cannot draw that; use say, point, or plain circle, arrow and highlight "
                "lines without labels, ids or options"
            )
        return self.draw_budget.check(cmd, self.clock.now())

    def draw_event(self, kind: str, ids: list[str] | None = None, by: str = "user") -> None:
        """The client reported something about the drawings (`draw.event`)."""
        if kind == "cleared":
            self.draw_budget.cleared()
        elif kind == "dismissed":
            self.draw_budget.dismissed(ids or [])
        line = draw.feedback_line(kind, ids, by)
        # The same news twice tells the model nothing new (a drawing that
        # settled twice, a repeated pause): keep the first copy.
        if line not in self.feedback:
            self.feedback.append(line)

    def _under(self, cmd: Command) -> str:
        """For a pixel click, the smallest element of this turn's table under
        the point (`button "Delete selected"`), for the safety gate; "" when
        there is no table, no element there, or the command is not a click."""
        table = self.table
        if table is None or cmd.verb not in ("click", "double") or "x" not in cmd.args:
            return ""
        x, y = cmd.args["x"], cmd.args["y"]
        hits = [
            (el["w"] * el["h"], n, el)
            for n, el in table.elements.items()
            if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]
        ]
        if not hits:
            return ""
        el = min(hits, key=lambda h: (h[0], h[1]))[2]
        name = element_name(el)
        return f"{element_role(el)}{' ' + quote(name[:80]) if name else ''}"

    def _snap(self, cmd: Command) -> Command:
        """`point X Y` on an element of this turn's table becomes `point #N`:
        the client then flies to the element's exact frame (re-read when it
        runs) instead of the model's pixel guess. The smallest element under
        the point wins; with none, the pixel point stays."""
        table = self.table
        if table is None or cmd.verb != "point_at":
            return cmd
        x, y = cmd.args["x"], cmd.args["y"]
        hits = [
            (el["w"] * el["h"], n, el)
            for n, el in table.elements.items()
            if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]
        ]
        if not hits:
            return cmd
        _, n, el = min(hits, key=lambda h: (h[0], h[1]))
        label = cmd.args.get("label") or element_name(el)[:MAX_LABEL_CHARS]
        line = f"point #{n}" + (f" {quote(cmd.args['label'])}" if cmd.args.get("label") else "")
        return Command(
            "el_point",
            {"el": n, "element": el, "table": table.table, "label": label},
            line,
            cmd.index,
            source=cmd.as_written,
        )

    async def _dispatch(
        self, cmd: Command, timing: ActionTiming, frame: Frame, assessment: asyncio.Task | None = None
    ) -> None:
        if self.killswitch.stopped or self.interrupted.is_set():
            self.confirmed.append(f"{cmd.as_written} (skipped: interrupted)")
            if assessment is not None:
                assessment.cancel()
            return
        self._turn_verbs.add(cmd.verb)
        if self.refuses(cmd):
            self._refuse(cmd, timing, assessment)
            return
        if "draw_checked" not in timing.extra and self.refuses_draw(cmd, timing, assessment):
            return
        if cmd.verb in MUTATING and self._repeats(cmd):
            if assessment is not None:
                assessment.cancel()
            timing.dispatched_t = self.clock.now()
            timing.extra["verdict"] = "deny"
            self._repeat_blocked += 1
            self.confirmed.append(f"{cmd.as_written} (skipped: the same action already ran in the last two turns)")
            self.print(f"  SKIPPED {cmd.raw}: repeated")
            self._log("repeat_skipped", line=cmd.raw)
            self._finish_timing(timing)
            return
        self._showed = True
        if cmd.verb == "inspect":
            self._inspected = True
        cmd = self._snap(cmd)
        if cmd.verb == "point":
            if assessment is not None:
                assessment.cancel()  # each line the pointer returns is gated on its own
            await self._point(cmd, timing, frame)
            return
        if cmd.verb == "note":
            self.tasks.note(cmd.args["text"])
        elif cmd.verb == "task":
            self._task_cmd(cmd)
        elif cmd.verb == "say":
            self.print(f'say: "{cmd.args["text"]}"')
            self.said.append(cmd.args["text"])
        elif cmd.verb in ("answer", "el_answer"):
            self.print(f"answer: {len(cmd.args['text'])} chars")
            self.said.append(cmd.args["text"])
        elif cmd.verb == "inspect":
            self._inspect(cmd, frame)
        elif cmd.verb == "done":
            self._done_summary = cmd.args["text"] or "done"

        if assessment is None:
            context = f"Task: {self.task}\nRecent: {'; '.join(self.confirmed[-4:])}"
            assessment = asyncio.ensure_future(self.gate.assess(cmd, frame, context, under=self._under(cmd)))
        verdict: Verdict = await self.gate.finalize(cmd, await assessment)
        timing.extra["verdict"] = verdict.action
        if verdict.risk is not None:
            timing.extra["risk"] = round(verdict.risk, 3)
            timing.extra["risk_ms"] = round(verdict.decision_ms or 0, 1)
            timing.extra["risk_backend"] = verdict.backend
        if verdict.action == "deny":
            if cmd.verb in draw.ALL_DRAW_VERBS:
                self.draw_budget.release(cmd)
            timing.dispatched_t = self.clock.now()
            self.confirmed.append(f"{cmd.as_written} (denied: {verdict.reason})")
            self.print(f"  DENIED {cmd.raw}: {verdict.reason}")
            self._finish_timing(timing)
            return
        res = await self.executor.execute(cmd, frame)
        timing.dispatched_t = res.posted_t if res.posted_t is not None else self.clock.now()
        if cmd.verb in MUTATING:
            self._last_dispatch_t = timing.dispatched_t
        status = "ok" if res.error is None else f"error: {res.error}"
        if self.cfg.dry_run and res.events:
            status = "ok, simulated"
        if verdict.action == "confirm":
            status += ", would ask user" if self.cfg.dry_run else ""
        self.confirmed.append(f"{cmd.as_written} ({status})")
        self._report(cmd, res.events, verdict, timing)
        if cmd.verb == "open" and res.error is None:
            self._opened = cmd.args["text"]
        if res.error:
            timing.extra["error"] = res.error
            if cmd.verb in draw.ALL_DRAW_VERBS:
                self.draw_budget.release(cmd)  # not on screen: its kept slot is free
            self.feedback.append(f"{cmd.as_written} failed: {res.error}")
        self._finish_timing(timing)

    async def _point(self, cmd: Command, timing: ActionTiming, frame: Frame) -> None:
        """Hand one instruction to the pointer lane; gate and run each line it returns."""
        timing.extra["verdict"] = "allow"
        if self.pointer is None:
            timing.dispatched_t = self.clock.now()
            timing.extra["error"] = "no_pointer"
            self.confirmed.append(f"{cmd.raw} (error: no pointer lane)")
            self.feedback.append(
                "point is unavailable here: it needs OPENSKYDIVE_POINTER and a client with a target app. "
                "Use click/move/scroll lines instead."
            )
            self._finish_timing(timing)
            return
        sub_index = 0

        async def dispatch(line: str) -> bool:
            nonlocal sub_index
            if self.killswitch.stopped or self.interrupted.is_set():
                return False
            f = self.ring.newest() or frame
            sub = parse_line(line, width=f.width, height=f.height)
            if not isinstance(sub, Command) or sub.verb == "point":
                return False
            sub_index += 1
            now = self.clock.now()
            t = ActionTiming(timing.turn, timing.index, f"{line}  [point {sub_index}]", f.t, now, now, now, now)
            self.print(f"  point -> {line}")
            await self._dispatch(sub, t, f)
            last = self.timings[-1] if self.timings else None
            return last is t and t.extra.get("verdict") != "deny" and not t.extra.get("error")

        instruction = cmd.args["text"]
        self.print(f"point: {instruction!r} -> {self.pointer.name}")
        result = await self.pointer.point(
            instruction,
            frames=self.ring,
            dispatch=dispatch,
            should_stop=lambda: self.killswitch.stopped or self.interrupted.is_set(),
            stop_after_press=self.cfg.dry_run,
        )
        timing.dispatched_t = self.clock.now()
        summary = result.summary()
        self.print(f"  {summary}")
        self.confirmed.append(f"{cmd.raw} ({summary})")
        if result.status not in ("done", "pressed"):
            self.feedback.append(f"{cmd.raw} ended: {result.status} {result.detail}".strip())
        if result.status in ("error", "stopped"):
            timing.extra["error"] = f"point_{result.status}"
        self._log(
            "point",
            instruction=instruction,
            status=result.status,
            detail=result.detail,
            steps=result.steps,
            step_ms=[round(v, 1) for v in result.step_ms],
            inference_ms=[round(v, 1) for v in result.inference_ms],
            setup_ms=round(result.setup_ms, 1),
            first_press_ms=result.first_press_ms,
            lines=result.lines,
        )
        self.last_point = result
        self._finish_timing(timing)

    def _report(self, cmd: Command, events: list[OSEvent], verdict: Verdict, timing: ActionTiming) -> None:
        gate = verdict.action
        if verdict.risk is not None:
            gate += f" risk={verdict.risk:.2f} ({verdict.backend}, {verdict.decision_ms:.0f} ms)"
        if verdict.action == "confirm":
            gate += f" [{verdict.reason}]"
        evs = " ".join(e.describe() for e in events if e.kind != "sleep")
        if self.cfg.show_events and evs:
            prefix = "would post" if self.cfg.dry_run else "posted"
            self.print(f"  {prefix}: {evs}")
        self.print(f"  gate: {gate} | {timing.format()}")

    def _finish_timing(self, timing: ActionTiming) -> None:
        self.timings.append(timing)

    def _task_cmd(self, cmd: Command) -> None:
        op = cmd.args["op"]
        if op == "add":
            t = self.tasks.add(cmd.args["text"])
            self.feedback.append(f"task #{t.id} added ({t.status})")
        elif op == "activate":
            ok = self.tasks.activate(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'activated' if ok else 'not found'}")
        elif op == "done":
            ok = self.tasks.done(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'done' if ok else 'not found'}")

    def _inspect(self, cmd: Command, frame: Frame) -> None:
        """Crop the region from the newest frame for the next turn, plus AX info."""
        from io import BytesIO

        from PIL import Image

        a = cmd.args
        try:
            img = Image.open(BytesIO(frame.jpeg))
            box = (
                max(0, a["x"]),
                max(0, a["y"]),
                min(frame.width, a["x"] + a["w"]),
                min(frame.height, a["y"] + a["h"]),
            )
            crop = img.crop(box)
            scale = min(4.0, 640 / max(crop.width, crop.height, 1))
            if scale > 1:
                crop = crop.resize((int(crop.width * scale), int(crop.height * scale)))
            buf = BytesIO()
            crop.convert("RGB").save(buf, "JPEG", quality=80)
            self.extra_images.append(
                Frame(jpeg=buf.getvalue(), width=crop.width, height=crop.height, t=frame.t, label=f"inspect {box}")
            )
            self.feedback.append(f"inspect {box}: zoomed image attached (second image)")
        except Exception as exc:
            self.feedback.append(f"inspect failed: {exc}")
        if self.ax_chain and frame.display is not None:
            gx, gy = Mapping.for_frame(frame).to_global(a["x"] + a["w"] / 2, a["y"] + a["h"] / 2)
            try:
                chain = self.ax_chain(gx, gy)
            except Exception:
                chain = []
            if chain:
                self.feedback.append("AX at inspect center: " + " < ".join(e.label() for e in chain[:3]))

    # -------------------------------------------------------------- app watch
    async def _watch_app_response(self, timing: ActionTiming) -> None:
        if timing.dispatched_t is None:
            return
        f = await self.ring.wait_change_after(timing.dispatched_t, self.cfg.app_response_timeout_s)
        if f is not None:
            timing.app_response_t = f.t
            timing.extra["app_frame_seq"] = f.seq

    # ------------------------------------------------------------------- turn
    async def _turn(self, turn: int) -> tuple[int, bool]:
        """Run one planner turn. Returns (#commands, stopped_early)."""
        frames = self.ring.latest(self.cfg.frames_per_turn)
        frame = frames[-1]
        self.draw_budget.new_turn()
        # The element table read for this frame (the client sends it just
        # after the frame); none when the client sends no tables or its newest
        # one is for another frame size.
        self.table = await self.elements.wait_for(frame.seq, frame.width, frame.height) if self.elements else None
        table = self.table
        request_t = self.clock.now()
        obs_t = max(frame.t, frame.meta.get("verified_t", frame.t))
        # feedback clock: this request includes the frames that showed earlier effects
        for t in self.timings:
            if (
                t.app_response_t is not None
                and t.feedback_t is None
                and t.extra.get("app_frame_seq", 1 << 30) <= frame.seq
            ):
                t.feedback_t = request_t
        cursor_px = self._cursor_px(frame)
        a = self.tasks.active()
        parts = dict(
            task=self.task,
            frame=frame,
            turn=turn,
            max_turns=self.cfg.max_turns,
            held=self.executor.held.describe(),
            confirmed=self.confirmed,
            feedback=self.feedback,
            tasks_summary=self.tasks.summary(),
            notes=self.tasks.notes(a.id if a else None),
            transcript=self.transcript,
            cursor_px=cursor_px,
            hints=self.hints,
            dry_run=self.cfg.dry_run,
            space=self.space,
            elements=table.lines(self.space) if table else None,
            elements_truncated=bool(table and table.truncated),
            guide=self.cfg.guide,
        )
        context = build_context(**parts)
        # Private hints (the user's memory) reach the model but never the run log.
        logged = build_context(**{**parts, "hints": [h for h in self.hints if h not in self.private_hints]})
        self.feedback = []
        images = list(frames) + self.extra_images
        self.extra_images = []
        prompt = system_prompt(
            self.space,
            pointer=self.pointer is not None and not self.cfg.guide,
            elements=bool(table),
            guide=self.cfg.guide,
            platform=self.cfg.platform,
            language=self.cfg.language,
            app_client=self.cfg.app_client,
            draw=self.cfg.draw,
            draw_visible=self.cfg.draw_visible,
        )
        messages = [Message("system", prompt), Message("user", context)]
        self.print(
            f"turn {turn}: frame #{frame.seq} age {1000 * (request_t - obs_t):.0f} ms, "
            f"{frame.width}x{frame.height}, {len(frame.jpeg) // 1024} KB -> {self.provider.name}"
        )
        self._log(
            "turn",
            turn=turn,
            frame_seq=frame.seq,
            frame_t=frame.t,
            request_t=request_t,
            context=logged,
            elements=len(table) if table else 0,
        )

        parser = LineParser(width=frame.width, height=frame.height, space=self.space, elements=table if table else None)
        queue: asyncio.Queue = asyncio.Queue()
        n_cmds = 0
        watchers: list[asyncio.Task] = []

        async def dispatcher() -> None:
            while True:
                item = await queue.get()
                if item is None:
                    return
                cmd, timing, assessment = item
                if self._hold is not None:
                    await self._hold.wait()  # an overlapped step_done may still end the task
                await self._dispatch(cmd, timing, frame, assessment)
                if cmd.verb in MUTATING and timing.extra.get("verdict") != "deny":
                    self._turn_mutated = True
                if not self.cfg.dry_run and cmd.verb in MUTATING:
                    w = asyncio.create_task(self._watch_app_response(timing))
                    watchers.append(w)
                    self._watchers.append(w)

        assessments = []
        disp_task = asyncio.create_task(dispatcher())
        replan_task = None
        replan = self.cfg.replan_check if self.cfg.replan_check is not None else not self.cfg.dry_run
        if replan and not self.cfg.guide:
            replan_task = asyncio.create_task(self._replan_watch(request_t))
        stream = self.provider.stream(messages, images=images, max_tokens=self.cfg.max_tokens)
        line_start: float | None = None
        stopped = False
        text_parts: list[str] = []

        done_queued = False

        def handle(parsed: list, now: float, ls: float | None) -> None:
            nonlocal n_cmds, done_queued
            pt = getattr(self.provider, "timing", None)
            headers_t = _mono_to_session(self.clock, getattr(pt, "headers_at", None))
            for p in parsed:
                if done_queued:
                    # `done` ends the turn: lines the model wrote after it never run.
                    self.print(f"ignored after done: {p.raw}")
                    self._log("after_done", turn=turn, raw=p.raw)
                    continue
                if isinstance(p, Rejected):
                    self.print(f"rejected: {p.raw!r} ({p.reason})")
                    self.feedback.append(f"rejected {p.raw!r}: {p.reason}")
                    self._log("rejected", raw=p.raw, reason=p.reason)
                    continue
                n_cmds += 1
                t = ActionTiming(
                    turn=turn,
                    index=n_cmds,
                    command=p.raw,
                    frame_t=obs_t,
                    request_t=request_t,
                    headers_t=headers_t,
                    line_start_t=ls if ls is not None else now,
                    line_done_t=now,
                )
                self.print(f"cmd {turn}.{n_cmds}  {p.raw}")
                context = f"Task: {self.task}\nRecent: {'; '.join(self.confirmed[-4:])}"
                assessment = asyncio.create_task(self.gate.assess(p, frame, context, under=self._under(p)))
                assessments.append(assessment)
                queue.put_nowait((p, t, assessment))
                if p.verb == "done":
                    done_queued = True

        try:
            async for chunk in stream:
                now = self.clock.now()
                text_parts.append(chunk)
                if self.killswitch.stopped or self.interrupted.is_set():
                    stopped = True
                    break
                if line_start is None and chunk.strip():
                    line_start = now
                if "\n" in chunk:
                    parsed = parser.feed(chunk)
                    handle(parsed, now, line_start)
                    line_start = now if parser.buffer.strip() else None
                else:
                    parser.feed(chunk)
            else:
                handle(parser.flush(), self.clock.now(), line_start)
            queue.put_nowait(None)
            await disp_task
        except (asyncio.CancelledError, Exception) as exc:
            if isinstance(exc, Exception):
                self.print(f"provider error: {type(exc).__name__}: {str(exc)[:300]}")
                self._log("provider_error", error=str(exc)[:500])
            children = [disp_task, *assessments, *watchers]
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            stopped = True  # close the model stream below
            raise
        finally:
            if replan_task:
                replan_task.cancel()
            aclose = getattr(stream, "aclose", None)
            if stopped and aclose:
                try:
                    await aclose()
                except Exception:
                    pass
        pt = getattr(self.provider, "timing", None)
        ttft = None
        if pt is not None and pt.first_token_at is not None:
            ttft = (pt.first_token_at - pt.request_start) * 1000
        self._log(
            "turn_done",
            turn=turn,
            commands=n_cmds,
            text="".join(text_parts),
            prose=parser.prose[-5:],
            ttft_ms=ttft,
            input_tokens=getattr(pt, "input_tokens", None),
            output_tokens=getattr(pt, "output_tokens", None),
        )
        if n_cmds == 0:
            self.feedback.append("Your last reply had no valid command lines. Reply with commands only.")
            if parser.prose:
                self.print(f"model prose (ignored): {parser.prose[-1][:160]!r}")
        # App-response watchers keep running into the next turn: they only
        # fill in clocks, and the loop waits for the screen to react itself.
        return n_cmds, stopped

    def _asked(self) -> bool:
        """This turn said something and did nothing else: no action, no wait,
        no pointing or inspecting, no done."""
        return "say" in self._turn_verbs and self._turn_verbs <= {"say", "note", "task"}

    def _repeats(self, cmd: Command) -> bool:
        """Record an action line; True when it should not run: the last two
        turns ran these same actions and this turn is starting a third copy."""
        i = len(self._turn_actions)
        self._turn_actions.append(cmd.as_written)
        return self._repeat_streak >= 1 and self._turn_actions == self._prev_actions[: i + 1]

    def _after_repeat(self, changes0: int | None) -> bool:
        """After a turn: update the repeat streak, warn on the first repeat.
        True when the turn only tried to repeat itself again (every action
        was skipped): the run is stuck. A repeat counts only when the screen
        did not change during the turn: the same click on a wizard's Next, or
        the same scroll down a page, that keeps changing the screen is making
        progress, not stuck."""
        acts = self._turn_actions
        if not acts:
            return False  # a turn without actions (say, wait) neither repeats nor resets
        # Counted, not timed: a changed frame pushed during the turn can carry
        # the same clock reading as the turn's start where the clock is coarse.
        moved = changes0 is not None and getattr(self.ring, "changes", changes0) > changes0
        if acts == self._prev_actions and not moved:
            self._repeat_streak += 1
        else:
            self._repeat_streak = 0
        self._prev_actions = list(acts)
        if self._repeat_blocked and self._repeat_blocked == len(acts):
            self._repeat_streak += 1  # the skipped copy counts as the third run
            return True
        if self._repeat_streak == 1:
            self.feedback.append(
                "You wrote exactly the same actions as last turn: " + "; ".join(acts) + ". They did not finish "
                "the task. Do something different, or say what is blocking you. The same actions again will be "
                "skipped."
            )
        return False

    async def _replan_watch(self, request_t: float) -> None:
        """Mid-stream stale-plan detection: an unexpected screen change (not
        right after our own action) triggers a `needs_replan` question."""
        checked_seq = 0
        base = self.ring.newest()  # what the planner was shown
        while True:
            await asyncio.sleep(0.1)
            f = self.ring.newest()
            if f is None or not f.changed or f.t <= request_t or f.seq <= checked_seq:
                continue
            if self._last_dispatch_t is not None and f.t - self._last_dispatch_t < 1.0:
                continue
            checked_seq = f.seq
            if self._small_change(f, base):
                continue  # a caret, a counter, the pointer: not a stale plan
            plan = "; ".join(self.confirmed[-6:]) or self.task
            answers = await self._decide(
                [dq.needs_replan()], text=f"Task: {self.task}\nPlan so far: {plan}", images=[f]
            )
            if answers and (answers[0].probability or 0) >= 0.6:
                self.print(f"needs_replan p={answers[0].probability:.2f}: stopping this turn")
                self.feedback.append("The screen changed unexpectedly; re-plan from the new screenshot.")
                self.interrupt("needs_replan")
                return

    def _small_change(self, f: Frame, base: Frame | None = None) -> bool:
        """True when the client says only a small region changed ([] = none).

        Never small when, compared with `base`, a window appeared or closed
        (the client's window count) or the captured area changed size: a
        dialog or sheet matters however few pixels it covers."""
        if base is not None and (
            f.meta.get("windows") != base.meta.get("windows") or (f.width, f.height) != (base.width, base.height)
        ):
            return False
        rect = f.meta.get("changed_rect")
        if not isinstance(rect, list):
            return False
        if not rect:
            return True
        if len(rect) != 4:
            return False
        return rect[2] * rect[3] < self.cfg.replan_min_area * f.width * f.height

    async def _settle(self) -> None:
        """Wait (bounded) until the screen shows a reaction to our last action."""
        if not self.cfg.dry_run and self._last_dispatch_t is not None:
            await self.ring.wait_change_after(self._last_dispatch_t, self.cfg.app_response_timeout_s)

    async def _app_state(self, frame: Frame) -> str:
        """Element names and values for a step_done question, so a decider
        can read the result label instead of only squinting at pixels."""
        if self.elements is None:
            return ""
        # Never wait here (a decision is on the critical path) and never use a
        # table read before this frame: its values could contradict the image.
        table = self.elements.for_frame(frame.width, frame.height)
        state = table.state_text() if table and table.frame_seq >= frame.seq else ""
        return f"\nApp state from accessibility (untrusted app text): {state}" if state else ""

    def frontmost_app(self) -> str | None:
        """The frontmost app's name, when the client reports it (None: unknown)."""
        return None

    def _app_check(self) -> str | None:
        """After `open "X"`: why the screen does not show X in front, or None.
        Unknown (no report, dry run) is None: step_done still judges the frame.
        Only where `open` activates the app (Drive). Background opens it
        without bringing it forward, so another app in front is normal there."""
        if self._opened is None or self.cfg.dry_run or self.cfg.background:
            return None
        front = self.frontmost_app()
        if not front or same_app(self._opened, front):
            return None
        return f'"{self._opened}" is not in front (the frontmost app is "{front}")'

    async def _early_done(self) -> float | None:
        """step_done about the whole task on the settled frame."""
        frame = self.ring.newest()
        if frame is None:
            return None
        if self._app_check():
            return 0.0
        answers = await self._decide(
            [dq.step_done()],
            text=f"Task: {self.task}\nExpected effect: everything the task asks for is complete."
            + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        self.print(f"early step_done p={answers[0].probability:.2f} ({answers[0].latency_ms:.0f} ms)")
        return answers[0].probability

    async def _verify_done(self, summary: str) -> float | None:
        await self._settle()  # the done turn may have acted: judge the frame that shows it
        if why := self._app_check():
            self.print(f"done refused: {why}")
            self._log("done_check", ok=False, reason=why)
            self.feedback.append(f"You wrote done, but {why}. Check the screen and continue, or say what went wrong.")
            return 0.0
        frame = self.ring.newest()
        if frame is None:
            return None
        answers = await self._decide(
            [dq.step_done()],
            text=f"Task: {self.task}\nExpected effect: {summary}" + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        p = answers[0].probability
        self.print(f"step_done p={p:.2f} ({answers[0].backend}, {answers[0].latency_ms:.0f} ms)")
        return p

    # -------------------------------------------------------------------- run
    async def run(self, task: str) -> RunResult:
        """Run a task. Held keys and buttons are released however it ends,
        including a cancel (user stop, session closed) or an unexpected error."""
        try:
            return await self._run(task)
        except BaseException:
            for w in self._watchers:
                w.cancel()
            self._watchers = []
            released = self.executor.release_all()
            if released:
                self.print(f"released held input: {' '.join(e.describe() for e in released)}")
            raise

    async def _run(self, task: str) -> RunResult:
        self.task = task
        start = self.clock.now()
        if self.tasks.active() is None:
            self.tasks.add(task, activate=True)
        first = await self.ring.wait_first(timeout=5.0)
        if first is None:
            return RunResult("error", error="no frames captured (Screen Recording permission?)")
        if self.transcript:
            await self.ground_target(self.transcript[-1], first)
        else:
            await self.ground_target(task, first)
        result = RunResult("max_turns")
        turn = 0
        while turn < self.cfg.max_turns:
            if self.killswitch.stopped:
                result.status = "stopped"
                result.summary = self.killswitch.reason or "stopped"
                break
            if self.clock.now() - start > self.cfg.max_seconds:
                result.status = "timeout"
                break
            if self.interrupted.is_set():
                released = self.executor.release_all()
                if released:
                    self.print(f"released held input: {' '.join(e.describe() for e in released)}")
                self.print("interrupted: waiting for the user to be idle for 1.5 s")
                while self.user_idle and self.user_idle() < 1.5 and not self.killswitch.stopped:
                    await asyncio.sleep(0.1)
                self.interrupted.clear()
                self.feedback.append("The user interrupted; re-check the screen before acting.")
            turn += 1
            early = None
            if (
                self._turn_mutated
                and self.cfg.early_done_threshold is not None
                and self.decider is not None
                and not self.cfg.dry_run
            ):
                # Overlap: the planner starts on the same frame while step_done
                # judges it; the planner's commands wait for the answer.
                self._hold = asyncio.Event()
                early = asyncio.create_task(self._early_done())
            self._turn_mutated = False
            self._inspected = self._showed = self._refused_turn = False
            self._turn_verbs = set()
            self._turn_actions, self._repeat_blocked = [], 0
            changes0 = getattr(self.ring, "changes", None)
            turn_task = asyncio.create_task(self._turn(turn))
            if early is not None:
                try:
                    p = await early
                except BaseException:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    raise
                if p is not None and p >= self.cfg.early_done_threshold:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    self._hold = None
                    self._log("early_done", turn=turn, p=p)
                    result.status, result.verified_p = "done", p
                    result.summary = f"verified complete by step_done (p={p:.2f}) without another planner turn"
                    turn -= 1  # that planner turn was abandoned before it acted
                    break
                self._hold.set()
                self._hold = None
            try:
                n, stopped = await turn_task
            except Exception as exc:
                result.status, result.error = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                break
            result.commands += n
            if stopped and self.killswitch.stopped:
                result.status, result.summary = "stopped", self.killswitch.reason or "stopped"
                break
            if self.cfg.guide and self._showed and (self._done_summary is not None or not self._inspected):
                # Answered (or nothing more to look at): the user acts next.
                # Nothing changed on screen, so there is nothing to verify.
                # A turn whose lines were all refused gets another turn, with
                # the refusals as feedback.
                result.status = "done"
                result.summary = self._done_summary or " ".join(self.said[-2:]) or "answered"
                break
            if self._done_summary is None and self._asked():
                # The model needs the user (the prompt says: use say). Another
                # turn would only ask again on the same screen; the user
                # answers with a new request.
                result.status, result.summary = "asked", self.said[-1]
                self._log("asked", turn=turn, said=self.said[-1])
                break
            if self._done_summary is not None:
                summary = self._done_summary
                p = await self._verify_done(summary) if self.cfg.verify_done else None
                result.verified_p = p
                if self.cfg.verify_done and not self.cfg.dry_run and p is None:
                    # The action may have succeeded. A missing verdict is no reason to repeat it.
                    result.status, result.summary = "unverified", summary
                    result.error = "model said done but step_done returned no verdict"
                    break
                if p is not None and p < self.cfg.done_threshold:
                    if not self.cfg.dry_run and turn < self.cfg.max_turns:
                        self.print(f"not done yet: step_done p={p:.2f} < {self.cfg.done_threshold}, continuing")
                        self.feedback.append(
                            f"Verifier thinks the task is not done yet (p={p:.2f}). Check the screen and continue."
                        )
                        self._done_summary = None
                        continue
                    why = "dry-run: the screen never changes" if self.cfg.dry_run else "no turns left"
                    result.status = "unverified"
                    result.summary = summary
                    result.error = (
                        f"model said done but step_done p={p:.2f} < {self.cfg.done_threshold} "
                        f"(the latest screenshot does not show the claimed effect; {why})"
                    )
                    break
                result.status, result.summary = "done", summary
                break
            # Let the screen react before the next observation.
            await self._settle()
            if self._after_repeat(changes0):
                result.status = "stuck"
                result.error = (
                    f"the same actions ran {self._repeat_streak} turns in a row without finishing: "
                    + "; ".join(self._prev_actions)
                )[:300]
                break
        result.turns = turn
        # Clocks still waiting for a screen change are not worth waiting for.
        for w in self._watchers:
            w.cancel()
        await asyncio.gather(*self._watchers, return_exceptions=True)
        self._watchers = []
        released = self.executor.release_all()
        if released:
            self.print(f"released held input: {' '.join(e.describe() for e in released)}")
        result.timings = self.timings
        for t in self.timings:
            self._log("timing", **t.to_dict())
        self._log(
            "run_done",
            status=result.status,
            summary=result.summary,
            turns=turn,
            commands=result.commands,
            error=result.error,
        )
        return result


def timing_table(timings: list[ActionTiming]) -> str:
    cols = ["observation", "transport", "inference", "line", "dispatch", "app_response", "feedback", "total"]
    short = ["obs", "net", "inf", "line", "disp", "app", "fb", "total"]
    head = f"{'#':>5}  {'command':<34}" + "".join(f"{s:>7}" for s in short)
    rows = [head, "-" * len(head)]
    for t in timings:
        c = t.clocks()
        cells = "".join(f"{'-' if c[k] is None else f'{c[k]:.0f}':>7}" for k in cols)
        cmd = t.command if len(t.command) <= 34 else t.command[:31] + "..."
        rows.append(f"{t.turn}.{t.index:<3}  {cmd:<34}{cells}")
    return "\n".join(rows)
