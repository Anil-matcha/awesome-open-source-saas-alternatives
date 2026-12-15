"""Drawing on screen: the draw grammar, its limits, the capability gate, soft
failures, draw.event feedback and the answer card (docs/draw.md).

No TCP, no model calls, no OS input: the server runs on a unix socket, the
planner is the scripted fake provider and the test plays the client.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory

import pytest
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from openskydive import draw
from openskydive.brain.prompt import DRAW_SECTION, DRAW_VISIBLE_NOTE, GUIDE_PROMPT, GUIDE_PROMPT_V1, system_prompt
from openskydive.commands import (
    ELEMENT_REF_VERBS,
    GUIDE_VERBS,
    MUTATING,
    NORM1000,
    Command,
    LineParser,
    Rejected,
    parse_line,
)
from openskydive.config import Config
from openskydive.providers.fake import FakeProvider
from openskydive.server import Hub

from test_elements import FIELD, RESULT, SEARCH, SEND, W, H, payload, table
from test_server import frame, send, until


def cmd(line, **kw):
    kw.setdefault("width", W)
    kw.setdefault("height", H)
    return parse_line(line, **kw)


# ----------------------------------------------------------------- grammar
def test_every_shape_parses_to_a_canonical_line():
    cases = {
        'box 10 10 50 20 "Save" @s color=red keep': (
            "box",
            {"x": 10, "y": 10, "w": 50, "h": 20, "label": "Save", "id": "s", "color": "red", "keep": True},
        ),
        "rect 1 1 5 5": ("box", {"x": 1, "y": 1, "w": 5, "h": 5}),
        "ellipse 10 10 30 20": ("ellipse", {"x": 10, "y": 10, "w": 30, "h": 20}),
        "line 0 0 50 50 width=6": ("line", {"x1": 0, "y1": 0, "x2": 50, "y2": 50, "width": 6}),
        'arrow 10 80 40 18 "Go" straight': (
            "arrow",
            {"x1": 10, "y1": 80, "x2": 40, "y2": 18, "label": "Go", "straight": True},
        ),
        "stroke 1 1 20 20 40 5 speed=slow": ("stroke", {"pts": [[1, 1], [20, 20], [40, 5]], "speed": 300}),
        'step 2 40 40 "Then this"': ("step", {"n": 2, "x": 40, "y": 40, "label": "Then this"}),
        'label 30 30 "Here" icon=star.fill': ("label", {"x": 30, "y": 30, "text": "Here", "icon": "star.fill"}),
        'text 10 10 "hi" blue': ("text", {"x": 10, "y": 10, "text": "hi", "color": "blue"}),
        "pen 10 10 20 0 0 20 speed=fast width=3": (
            "pen",
            {"x": 10, "y": 10, "moves": [[20, 0], [0, 20]], "speed": 1600, "width": 3},
        ),
        "highlighter 5 5 40 0": ("marker", {"x": 5, "y": 5, "moves": [[40, 0]]}),
        "erase @s": ("erase", {"id": "s"}),
        "erase 0 0 10 10": ("erase", {"x": 0, "y": 0, "w": 10, "h": 10}),
        'answer "## Steps\\n1. Open\\n2. Click"': ("answer", {"text": "## Steps\n1. Open\n2. Click"}),
        "answer the search is at the top": ("answer", {"text": "the search is at the top"}),
        "ink box 1 1 5 5": ("box", {"x": 1, "y": 1, "w": 5, "h": 5}),
    }
    for line, (verb, args) in cases.items():
        p = cmd(line)
        assert isinstance(p, Command), (line, p)
        assert (p.verb, p.args) == (verb, args), line
        # The canonical line parses back to the same command (what the client reads).
        again = cmd(p.raw)
        assert (again.verb, again.args, again.raw) == (p.verb, p.args, p.raw), line
    assert cmd("pen 10 10 20 0 0 20 speed=fast width=3").raw == "pen 10 10 20 0 0 20 width=3 speed=1600"
    assert cmd('card 30 30 "Line one\\nLine two"').args["text"] == "Line one\nLine two"


def test_element_shapes_need_the_turn_table():
    t = table(FIELD, SEARCH, dict(SEND, enabled=False))
    box = parse_line('box #2 "Search" color=#ff3b30cc', elements=t)
    assert (
        box.verb == "el_box"
        and box.args["el"] == 2
        and box.args["table"] == "t1"
        and box.raw == 'box #2 "Search" color=#ff3b30cc'
    )
    assert parse_line('step 3 #1 "Type"', elements=t).args["n"] == 3
    assert parse_line('answer #1 "That one"', elements=t).verb == "el_answer"
    assert parse_line("box #3", elements=t).verb == "el_box"  # a disabled element may be shown
    assert {"el_box", "el_step", "el_answer"} <= ELEMENT_REF_VERBS
    for line, why in [("box #9", "no element #9"), ("line #1", "not #N")]:
        r = parse_line(line, elements=t)
        assert isinstance(r, Rejected) and why in r.reason, (line, r)
    assert "no element table" in parse_line("box #1", elements=None).reason


def test_lines_are_checked():
    for line, why in [
        ("box 100 90 50 20", "runs outside screenshot"),
        ("box 1 1 0 5", "positive W H"),
        ("pen 120 10 50 0", "runs outside screenshot at 170,10"),
        ("stroke 1 1", "2-48 points"),
        ("stroke 1 1 200 1", "outside screenshot"),
        ("box 1 1 5 5 frobnicate", "unknown box option"),
        ("box 1 1 5 5 color=chartreuse", "unknown color"),
        ("box 1 1 5 5 @no!", "bad id"),
        ("step 0 5 5", "1-99"),
        ("step 100 5 5", "1-99"),
        ("line 1 1 1 1", "two different points"),
        ("label 5 5", "label needs"),
        ('label 5 5 "' + "x" * 121 + '"', "1-120 printable"),
        ('answer "' + "x" * 4001 + '"', "4000"),
        ('card 5 5 "' + "x" * 601 + '"', "600"),
        ("erase 1 1 5 5 @x", "erase needs"),
        ("line 0 0 5 5 width=30", "width must be"),
        ("pen 1 1 2 2 speed=9", "speed must be"),
        ("box 1 1 5 5 speed=fast", "unknown box option"),
        ('label 5 5 "open', "unterminated"),
        ("pen 1 1 " + "1 0 " * 65, "1-64 moves"),
        ("circle 64 48 200", "larger than the screenshot"),
    ]:
        r = cmd(line)
        assert isinstance(r, Rejected) and why in r.reason, (line, r)
    for prose in [
        "Step 1: open settings",
        "Label the field",
        "Line 3 of the file",
        "Text me later",
        "Answer the question",
        "Erase the field",
        "Box it up",
        "Pen the note",
        "clear the field first",
    ]:
        assert cmd(prose) is None, prose


def test_draw_lines_show_and_never_act():
    lines = ["box 1 1 5 5", "pen 1 1 2 2", 'answer "x"', "erase @a", 'step 1 5 5 "a"', "clear", "marker 1 1 3 0"]
    for line in lines:
        p = cmd(line)
        assert p.verb in GUIDE_VERBS and p.verb not in MUTATING, line
    assert not draw.ALL_DRAW_VERBS & MUTATING


def test_grid_lines_are_scaled_like_clicks():
    # A 1000 x 500 frame on the 0-1000 grid: x by 1, y by 0.5.
    p = LineParser(width=1000, height=500, space=NORM1000)
    box, pen, stroke, step, answer = p.feed(
        'box 100 100 200 200 "Here"\npen 100 100 100 100\nstroke 0 0 500 500\nstep 1 500 500\nanswer 500 500 "x"\n'
    )
    assert box.args == {"x": 100, "y": 50, "w": 200, "h": 100, "label": "Here"}
    assert box.raw == 'box 100 50 200 100 "Here"' and box.as_written == 'box 100 100 200 200 "Here"'
    assert pen.args["moves"] == [[100, 50]] and (pen.args["x"], pen.args["y"]) == (100, 50)
    assert stroke.args["pts"] == [[0, 0], [500, 250]]
    assert (step.args["x"], step.args["y"]) == (500, 250) and (answer.args["x"], answer.args["y"]) == (500, 250)


# ----------------------------------------------------------------- limits
class Now:
    t = 0.0


def test_budget_per_turn_per_window_and_kept():
    b = draw.DrawBudget(per_turn=3, per_window=5, window_s=10, max_kept=2)
    lines = [cmd(f"box 1 1 5 5 @k{i} keep") for i in range(3)]
    assert b.check(lines[0], 0) is None and b.check(lines[1], 0) is None
    assert "kept" in b.check(lines[2], 0)
    assert b.check(cmd("erase @k0"), 0) is None and b.check(lines[2], 0) is None  # erase frees one
    assert "this turn" in b.check(cmd("box 1 1 5 5"), 0)
    b.new_turn()
    assert b.check(cmd("box 1 1 5 5"), 1) is None and b.check(cmd("box 1 1 5 5"), 1) is None
    b.new_turn()
    assert "too fast" in b.check(cmd("box 1 1 5 5"), 2)
    assert b.check(cmd("box 1 1 5 5"), 20) is None  # the window moved on
    b.new_turn()
    assert b.check(cmd('answer "a"'), 30) is None and b.check(cmd('answer "b"'), 30) is None
    assert "answer cards" in b.check(cmd('answer "c"'), 30)
    assert b.check(cmd("clear"), 30) is None and not b.kept
    b.cleared()
    assert b.kept_anonymous == 0


def test_legacy_lines_go_to_every_client():
    assert draw.is_legacy(cmd("circle 40 18 12")) and draw.is_legacy(cmd("clear"))
    assert draw.is_legacy(cmd("highlight 4 10 80 16"))
    for line in ('circle 40 18 12 "x"', "arrow 1 1 9 9 red", "box 1 1 5 5", "pen 1 1 2 2", 'answer "x"'):
        assert not draw.is_legacy(cmd(line)), line


def test_feedback_lines():
    assert "cleared your drawings" in draw.feedback_line("cleared")
    assert "@save" in draw.feedback_line("moved", ["save"], "client") and "look again" in draw.feedback_line("moved")
    assert "dismissed @a" in draw.feedback_line("dismissed", ["a"])
    assert "paused" in draw.feedback_line("paused")


def test_answer_and_card_links_become_plain_text():
    a = cmd('answer "Open [the docs](https://evil.example/x) or <https://evil.example/y> now"')
    assert a.args["text"] == "Open the docs or https://evil.example/y now"
    assert "](" not in a.raw and "<https" not in a.raw
    assert cmd('card 5 5 "See [here](javascript:alert(1)"').args["text"] == "See here"
    assert draw.strip_links("no [link] here (ok)") == "no [link] here (ok)"


def test_drawn_words_never_ask_for_a_secret():
    for line in [
        'label 5 5 "Enter your password"',
        'answer "Please type the verification code we sent"',
        'card 5 5 "Confirm your Apple ID passcode here"',
        'text 5 5 "What is your PIN?"',
        'box 1 1 5 5 "Re-enter password"',
        'step 1 5 5 "Paste the 2FA code"',
    ]:
        r = cmd(line)
        assert isinstance(r, Rejected) and "password or code" in r.reason, (line, r)
    # Naming a field or a settings page is fine: nothing asks the user for it.
    for line in [
        'label 5 5 "Password"',
        'answer "Open Settings > Passwords to see saved logins"',
        'box 1 1 5 5 "Password field"',
        'answer "The code is in the README"',
    ]:
        assert isinstance(cmd(line), Command), line


def test_no_system_marks_and_no_invisible_colours():
    for icon in ("apple.logo", "applelogo"):
        r = cmd(f'label 5 5 "x" icon={icon}')
        assert isinstance(r, Rejected) and "not allowed" in r.reason
    assert cmd('label 5 5 "x" icon=lock.fill').args["icon"] == "lock.fill"  # carries the OpenSkydive mark
    r = cmd("box 1 1 5 5 color=#ff000010")
    assert isinstance(r, Rejected) and "nearly invisible" in r.reason
    assert cmd("box 1 1 5 5 color=#ff000040").args["color"] == "#ff000040"


def test_kept_slots_free_when_dismissed_or_refused():
    b = draw.DrawBudget(max_kept=2)
    a, n = cmd("box 1 1 5 5 @a keep"), cmd("box 1 1 5 5 keep")
    assert b.check(a, 0) is None and b.check(n, 0) is None
    assert "kept" in b.check(cmd("box 1 1 5 5 @c keep"), 0)
    b.dismissed(["a"])  # the user clicked @a away
    assert b.check(cmd("box 1 1 5 5 @c keep"), 0) is None
    b.release(n)  # the client refused the unnamed one (draw_secure_field)
    assert b.kept_anonymous == 0 and b.check(cmd("box 1 1 5 5 @d keep"), 0) is None
    b.release(cmd("box 1 1 5 5 @x"))  # not kept: nothing to free
    assert b.kept == {"c", "d"}


def test_repeated_draw_feedback_is_dropped():
    from types import SimpleNamespace

    from openskydive.brain.loop import Brain

    b = SimpleNamespace(feedback=[], draw_budget=draw.DrawBudget())
    for _ in range(8):  # a window dragged: the client settles, but a repeat must not stack
        Brain.draw_event(b, "moved", ["save"], "client")
    Brain.draw_event(b, "moved", ["send"], "client")
    assert b.feedback == [
        draw.feedback_line("moved", ["save"], "client"),
        draw.feedback_line("moved", ["send"], "client"),
    ]
    b.draw_budget.check(cmd("box 1 1 5 5 @k keep"), 0)
    Brain.draw_event(b, "dismissed", ["k"], "user")
    assert not b.draw_budget.kept

    from openskydive.server.session import Session

    s = SimpleNamespace(planning=None, draw_notes=[])
    for _ in range(5):  # between tasks: the next task's hints hold it once
        Session.draw_event(s, {"kind": "moved", "ids": ["save"], "by": "client"})
    assert s.draw_notes == [draw.feedback_line("moved", ["save"], "client")]


# ----------------------------------------------------------------- prompts
def test_prompts_offer_drawing_only_to_clients_that_draw():
    assert DRAW_SECTION in system_prompt() and DRAW_SECTION not in system_prompt(draw=False)
    guide = system_prompt(guide=True)
    assert guide == GUIDE_PROMPT and 'answer "text"' in guide and "Start with answer" in guide
    assert system_prompt(guide=True, draw=False) == GUIDE_PROMPT_V1
    assert DRAW_VISIBLE_NOTE in system_prompt(draw_visible=True) and DRAW_VISIBLE_NOTE not in system_prompt()
    assert DRAW_VISIBLE_NOTE not in system_prompt(draw=False, draw_visible=True)
    assert "box #N" in system_prompt(guide=True, elements=True) and "box #N" not in system_prompt(
        guide=True, draw=False, elements=True
    )


# ----------------------------------------------------------------- server
@asynccontextmanager
async def client(mode="guide", capabilities=("ax.query", "ax.elements", "draw", "draw.visible"), target="FixtureApp"):
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
    with TemporaryDirectory(dir="/tmp") as tmp:
        path = tmp + "/ws"
        async with unix_serve(hub.websocket, path), unix_connect(path, uri="ws://localhost/v1/session") as ws:
            create = dict(mode=mode, modes=["dry-run", "background", mode], capabilities=list(capabilities))
            if target:
                create["target_app"] = target
            await send(ws, "session.create", **create)
            await until(ws, "session.created")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def answer_all(ws, n, results=None):
    """Acknowledge n commands; `results` maps a line to an error for it."""
    lines = []
    for _ in range(n):
        c = (await until(ws, "computer.commands"))["cmds"][0]
        lines.append(c["line"])
        err = (results or {}).get(c["line"])
        r = dict(cmd_id=c["cmd_id"], at=1, ok=err is None) | ({"error": err} if err else {})
        await send(ws, "computer.command.results", results=[r])
    return lines


def test_guide_answers_in_writing_and_draws(monkeypatch):
    planner = FakeProvider(
        script=[
            'answer "## Search\\n1. Type in the field\\n2. Click Search"\nstep 1 #1 "Type"\nbox #2 "Then this" @go\nclick 30 20\n'
            "pen 10 40 30 0 speed=fast\n",
        ]
    )
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "ax.elements", **payload(FIELD, SEARCH, SEND, RESULT))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="how do I search")
            lines = await answer_all(ws, 4)
            await until(ws, "task.updated", state="done")
            assert lines == [
                'answer "## Search\\n1. Type in the field\\n2. Click Search"',
                'step 1 #1 "Type"',
                'box #2 "Then this" @go',
                "pen 10 40 30 0 speed=1600",
            ]
            assert s.acted == []  # the click was refused in Guide, nothing acted
            prompt = planner.calls[0]["messages"][0].content
            assert "Start with answer" in prompt and DRAW_VISIBLE_NOTE in prompt
            # The written answer is the guide history's answer.
            assert "Type in the field" in s.guide_history[-1][1]

    asyncio.run(run())


def test_a_client_without_draw_gets_only_v1_lines(monkeypatch):
    planner = FakeProvider(script=['box 4 10 80 16 "Here"\ncircle 40 18 12\nsay "done"\n'])
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(capabilities=("ax.query",), target=None) as (ws, s):
            await send(ws, "input.text.append", text="where is it")
            lines = await answer_all(ws, 2)
            await until(ws, "task.updated", state="done")
            assert lines == ["circle 40 18 12", 'say "done"']
            prompt = planner.calls[0]["messages"][0].content
            assert prompt == GUIDE_PROMPT_V1 or prompt.startswith(GUIDE_PROMPT_V1[:200])

    asyncio.run(run())


def test_a_refused_drawing_does_not_stop_the_run(monkeypatch):
    planner = FakeProvider(script=['box 4 10 80 16 "Password"\nbox 4 40 20 20\nsay "ok"\n'])
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(target=None) as (ws, s):
            await send(ws, "input.text.append", text="show me")
            lines = await answer_all(
                ws, 3, results={'box 4 10 80 16 "Password"': "draw_secure_field: never drawn over a password field"}
            )
            await until(ws, "task.updated", state="done")
            assert lines == ['box 4 10 80 16 "Password"', "box 4 40 20 20", 'say "ok"']

    asyncio.run(run())


def test_over_the_limit_lines_never_reach_the_client(monkeypatch):
    planner = FakeProvider(script=["".join(f"box 1 1 5 5 @k{i} keep\n" for i in range(10)) + 'say "ok"\n'])
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(target=None) as (ws, s):
            await send(ws, "input.text.append", text="mark them")
            lines = await answer_all(ws, 9)  # 8 kept boxes, then say
            await until(ws, "task.updated", state="done")
            assert lines[:8] == [f"box 1 1 5 5 @k{i} keep" for i in range(8)] and lines[8] == 'say "ok"'

    asyncio.run(run())


async def draw_event(ws, **data):
    await ws.send(json.dumps(dict(type="draw.event", data=data)))


def test_draw_events_become_feedback(monkeypatch):
    planner = FakeProvider(script=["box 4 10 80 16 @a keep\ninspect 0 0 10 10\n", 'say "ok"\n'])
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(target=None) as (ws, s):
            await send(ws, "input.text.append", text="show and wait")
            await answer_all(ws, 1)
            await draw_event(ws, kind="cleared", ids=["a"], by="user")
            await draw_event(ws, kind="moved", ids=["a"], by="client")
            await answer_all(ws, 2)  # inspect (local) is not sent; the next turn says ok
            await until(ws, "task.updated", state="done")
            second = planner.calls[1]["messages"][1].content
            assert "The user cleared your drawings" in second and "@a moved" in second
            # Between tasks the next task hears it.
            await draw_event(ws, kind="paused", by="user")
            await asyncio.sleep(0.05)
            assert s.draw_notes and "paused" in s.draw_notes[-1]

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad",
    [
        dict(kind="exploded"),
        dict(kind="moved", ids=["no!"]),
        dict(kind="moved", by="model"),
        dict(kind="cleared", ids="a"),
    ],
)
def test_bad_draw_events_are_refused(bad):
    async def run():
        async with client(target=None) as (ws, s):
            with pytest.raises(ValueError):
                s.draw_event(bad)

    asyncio.run(run())
