"""Guide mode: explain, point and draw, never act.

No TCP, no model calls, no OS input: the server runs on a unix socket, the
planner is the scripted fake provider and the test plays the client.
"""

import asyncio

import pytest

from openskydive.brain import BrainConfig
from openskydive.brain.loop import Brain
from openskydive.brain.prompt import build_context, system_prompt
from openskydive.commands import (
    GUIDE_VERBS,
    MUTATING,
    NORM1000,
    Command,
    LineParser,
    Rejected,
    parse_all,
    parse_line,
)
from openskydive.clock import SessionClock
from openskydive.act.executor import ExecResult
from openskydive.act.events import HeldState
from openskydive.capture.ring import FrameRing
from openskydive.providers.fake import FakeProvider
from openskydive.safety.gate import SafetyGate
from openskydive.safety.killswitch import KillSwitch
from openskydive.server.dispatch import WireSink
from openskydive.types import Frame

from test_elements import FIELD, RESULT, SEARCH, SEND, W, H, client, payload, table
from test_server import frame, send, until


# ----------------------------------------------------------------- grammar
def test_point_lines_parse():
    p = parse_line('point 40 18 "Search box"', width=W, height=H)
    assert isinstance(p, Command) and p.verb == "point_at" and p.args == {"x": 40, "y": 18, "label": "Search box"}
    assert parse_line("point 40 18", width=W, height=H).args["label"] == ""
    assert parse_line("point(40, 18)", width=W, height=H).verb == "point_at"
    assert parse_line("- point 40, 18: 'Here'", width=W, height=H).args["label"] == "Here"
    # The pointer lane keeps its own form: one quoted instruction, no numbers.
    lane = parse_line('point "Click the Apply button"')
    assert lane.verb == "point" and lane.args["text"] == "Click the Apply button"
    for line, why in [
        ('point 500 18 "x"', "outside screenshot"),
        ("point 40 18 Search box", "optional quoted label"),
        ('point 40 18 "' + "x" * 121 + '"', "optional quoted label"),
        ("point 40", "point needs X Y"),
    ]:
        r = parse_line(line, width=W, height=H)
        assert isinstance(r, Rejected) and why in r.reason, (line, r)


def test_point_element_lines_parse_against_the_table():
    t = table(FIELD, SEARCH, dict(SEND, enabled=False))
    p = parse_line('point #1 "Type here"', elements=t)
    assert p.verb == "el_point" and p.args["el"] == 1 and p.args["table"] == "t1" and p.args["label"] == "Type here"
    assert p.raw == 'point #1 "Type here"'
    # Without a label the element's own name is shown.
    assert parse_line("point #2", elements=t).args["label"] == "Search"
    # Pointing at a disabled element is fine: nothing is pressed.
    assert parse_line("point #3", elements=t).verb == "el_point"
    assert isinstance(parse_line("point #9", elements=t), Rejected)
    assert isinstance(parse_line("point #1", elements=None), Rejected)
    assert isinstance(parse_line("point #1 Type here", elements=t), Rejected)


def test_ink_lines_parse():
    assert parse_line("circle 40 18 12", width=W, height=H).args == {"x": 40, "y": 18, "r": 12}
    assert parse_line("arrow 10 80 40 18", width=W, height=H).args == {"x1": 10, "y1": 80, "x2": 40, "y2": 18}
    assert parse_line("highlight 4 10 80 16", width=W, height=H).args == {"x": 4, "y": 10, "w": 80, "h": 16}
    assert parse_line("clear").verb == "clear"
    # The `ink` prefix is accepted for every shape.
    for line in ("ink circle 40 18 12", "ink arrow 10 80 40 18", "ink highlight 4 10 80 16", "ink clear"):
        assert parse_line(line, width=W, height=H).verb == line.split()[1]
    # Prose stays prose.
    for prose in ("Circle the total in red", "clear the field first", "Highlight what matters", "Arrow keys move it"):
        assert parse_line(prose, width=W, height=H) is None, prose
    for line, why in [
        ("circle 400 18 12", "outside screenshot"),
        ("circle 40 18 0", "positive R"),
        ("circle 40 18", "circle needs X Y R"),
        ("arrow 10 10 10 10", "two different points"),
        ("arrow 10 10 900 10", "outside screenshot"),
        ("highlight 4 10 0 16", "positive W H"),
        ("highlight 4 10 80", "highlight needs X Y W H"),
        ("ink wiggle 1 2", "ink needs"),
    ]:
        r = parse_line(line, width=W, height=H)
        assert isinstance(r, Rejected) and why in r.reason, (line, r)


def test_point_and_ink_use_the_same_grid_scaling_as_other_lines():
    # A 1000 x 500 frame on the 0-1000 grid: x scales by 1, y by 0.5.
    p = LineParser(width=1000, height=500, space=NORM1000)
    out = p.feed(
        'point 500 500 "Middle"\ncircle 500 500 100\narrow 0 0 999 999\nhighlight 100 100 200 200\nclick 500 500\n'
    )
    point, circle, arrow, hl, click = out
    assert (point.args["x"], point.args["y"]) == (click.args["x"], click.args["y"]) == (500, 250)
    assert point.raw == 'point 500 250 "Middle"' and point.as_written == 'point 500 500 "Middle"'
    assert circle.args == {"x": 500, "y": 250, "r": 75}  # radius by the mean side (750)
    assert arrow.args == {"x1": 0, "y1": 0, "x2": 999, "y2": 499}
    assert hl.args == {"x": 100, "y": 50, "w": 200, "h": 100}
    assert hl.raw == "highlight 100 50 200 100"


# ----------------------------------------------------------- refused in code
ACTING = [
    "move 5 5",
    "click 5 5",
    "click 5 5 right x2",
    "double 5 5",
    "drag 1 1 9 9",
    "scroll 5 5 0 40",
    'type "hello"',
    "press return",
    "press cmd+a",
    "hold shift",
    "release shift",
    "release all",
    "hold mouse",
    "release mouse",
    "press #1",
    'type #1 "Jev"',
    "focus #1",
    'point "Click Search"',
]
SHOWING = [
    'say "Search is at the top."',
    'point 40 18 "Search"',
    "point #2",
    "circle 40 18 10",
    "arrow 10 80 40 18",
    "highlight 4 10 80 16",
    "clear",
    "wait 10",
    'note "asked about search"',
]


def test_guide_verbs_are_exactly_the_showing_ones():
    t = table(FIELD, SEARCH)
    parsed = [parse_line(line, width=W, height=H, elements=t) for line in ACTING + SHOWING]
    assert all(isinstance(p, Command) for p in parsed)
    acting, showing = parsed[: len(ACTING)], parsed[len(ACTING) :]
    assert not {p.verb for p in acting} & GUIDE_VERBS
    assert {p.verb for p in showing} <= GUIDE_VERBS
    assert not GUIDE_VERBS & MUTATING


class Recorder:
    """A command sink that records what would reach the client."""

    def __init__(self):
        self.held = HeldState()
        self.killswitch = KillSwitch()
        self.seen = []

    async def execute(self, cmd, frame):
        self.seen.append(cmd.raw)
        return ExecResult(cmd, posted_t=0.0)

    def release_all(self):
        return []


def guide_brain(script, elements=None):
    ring = FrameRing(4)
    ring.push(Frame(frame()[13:], W, H, 0.1), seq=17)
    rec = Recorder()

    class Elements:
        async def wait_for(self, seq, w, h):
            return elements

    brain = Brain(
        provider=FakeProvider(script=script),
        decider=None,
        ring=ring,
        executor=rec,
        gate=SafetyGate(None),
        clock=SessionClock(),
        printer=lambda _: None,
        elements=Elements() if elements else None,
        config=BrainConfig(guide=True, dry_run=False, max_turns=3),
    )
    return brain, rec


def test_every_acting_command_is_refused_in_guide_mode():
    script = "\n".join(ACTING + ['say "Use the search box."', 'point 40 18 "Search"']) + "\n"
    brain, rec = guide_brain(script, elements=table(FIELD, SEARCH))
    result = asyncio.run(brain.run("where do I search"))
    # Only the showing lines reached the sink; every acting line was refused before the gate.
    assert rec.seen == ['say "Use the search box."', 'point #1 "Search"']
    refused = [c for c in brain.confirmed if "refused: guide mode never acts" in c]
    assert len(refused) == len(ACTING)
    assert result.status == "done" and result.turns == 1  # answered: the user acts next
    prompt = brain.provider.calls[0]["messages"]
    assert "Guide mode" in prompt[0].content and "click X Y" not in prompt[0].content
    assert 'point #N "label"' in prompt[0].content
    assert "User asks: where do I search" in prompt[1].content and "Mode: guide" in prompt[1].content


def test_inspect_gets_another_turn_then_the_answer_ends_the_run():
    brain, rec = guide_brain(["inspect 0 0 64 48\n", 'say "It is the field on the left."\npoint 40 18\n'])
    result = asyncio.run(brain.run("where do I search"))
    assert result.status == "done" and result.turns == 2
    assert rec.seen[-2:] == ['say "It is the field on the left."', "point 40 18"]  # no table: pixels stay


def test_a_turn_of_only_refused_lines_gets_another_turn():
    brain, rec = guide_brain(["click 40 18\npress return\n", 'say "Click the field at the top."\npoint 40 18\n'])
    result = asyncio.run(brain.run("search for Jev"))
    assert result.status == "done" and result.turns == 2
    assert rec.seen == ['say "Click the field at the top."', "point 40 18"]
    second = brain.provider.calls[1]["messages"][1].content
    assert "refused: Guide mode never acts" in second


def test_point_snaps_to_the_smallest_element_under_it():
    t = table(FIELD, SEARCH, dict(n=5, role="AXGroup", title="Toolbar", x=0, y=0, w=128, h=40))
    brain, rec = guide_brain('point 100 18 "Go"\npoint 60 70\n', elements=t)
    asyncio.run(brain.run("where is the button"))
    assert rec.seen == ['point #2 "Go"', "point 60 70"]


def test_wire_sink_refuses_acting_lines_in_guide_even_without_the_brain():
    class S:
        mode, local = "guide", False

        def scripted_ok(self, mode):
            return True

    sink = WireSink.__new__(WireSink)
    sink.s, sink.scripted = S(), False
    for line in ACTING[:-1]:  # the pointer lane line never reaches a sink
        cmd = parse_line(line, width=W, height=H, elements=table(FIELD))
        res = asyncio.run(sink.execute(cmd, None))
        assert res.error and res.error.startswith("guide_mode"), line


def test_prompt_switches_with_guide():
    assert system_prompt(guide=True) != system_prompt()
    grid = system_prompt(NORM1000, guide=True)
    assert "0-1000 grid" in grid and "pixels in the attached screenshot" not in grid
    # The pointer lane is never offered in Guide.
    assert 'point "Click' not in system_prompt(guide=True, pointer=True)
    ctx = build_context(
        task="where?",
        frame=Frame(b"", W, H, 0),
        turn=1,
        max_turns=3,
        held="none",
        confirmed=[],
        feedback=[],
        guide=True,
    )
    assert "Mode: guide" in ctx and "dry-run" not in ctx


# ------------------------------------------------------------ end to end
def test_where_do_i_search_points_at_the_search_field(monkeypatch):
    """FixtureApp's table, "where do I search", the scripted planner: the
    client gets a spoken answer and a point at the search field's element
    (snapped from the model's pixels), in mode guide, and no acting line.
    A follow-up keeps the context."""
    planner = FakeProvider(
        script=[
            'say "Type your search in the box at the top."\npoint 30 20 "Search here"\nclick 30 20\n',
            'say "Then press the Search button."\npoint #2\n',
        ]
    )
    monkeypatch.setattr("openskydive.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(mode="guide", decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(FIELD, SEARCH, SEND, RESULT))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="where do I search")
            said = await until(ws, "say")
            assert said["text"] == "Type your search in the box at the top."
            cmds = []
            for _ in range(2):
                c = (await until(ws, "computer.commands"))["cmds"][0]
                cmds.append(c)
                await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            await until(ws, "task.updated", state="done")
            assert [c["mode"] for c in cmds] == ["guide", "guide"]
            say, point = cmds
            assert say["line"] == 'say "Type your search in the box at the top."'
            assert point["line"] == 'point #1 "Search here"' and point["element"] == dict(table="t1", n=1)
            # The target is the field's centre in frame pixels.
            assert (point["target"]["x"], point["target"]["y"]) == (
                FIELD["x"] + FIELD["w"] // 2,
                FIELD["y"] + FIELD["h"] // 2,
            )
            assert s.acted == []  # nothing acting was acknowledged

            await send(ws, "input.text.append", text="and then?")
            for _ in range(2):
                c = (await until(ws, "computer.commands"))["cmds"][0]
                await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            assert c["line"] == "point #2" and c["element"]["n"] == 2
            await until(ws, "task.updated", state="done")
            follow = planner.calls[1]["messages"][1].content
            assert "User asked: 'where do I search'" in follow and "Type your search" in follow

    asyncio.run(run())


@pytest.mark.parametrize("target", ["FixtureApp", None])
def test_instant_commands_are_refused_in_guide(target):
    """Instant commands skip the model but not Guide: "scroll down" and "open
    Safari" become scroll/open lines that the brain refuses, so no
    computer.commands reaches the client (`until` asserts that) and the user
    gets a plain error."""

    async def run():
        async with client(mode="guide", target=target) as (ws, s):
            for text, verb in (("scroll down", "scroll"), ("open Safari", "open")):
                await send(ws, "input.text.append", text=text)
                err = await until(ws, "error", code="instant")  # fails on any computer.commands first
                assert "Guide mode never acts" in err["message"], err
                await asyncio.wait_for(s.job, 2)
                note = s.tasks.notes(s.tasks.list()[-1].id)[-1]
                assert verb in note and "refused: guide mode never acts" in note, note
            assert s.acted == [] and s.last_scroll is None

    asyncio.run(run())


def test_guide_refuses_open_lines_from_act():
    async def run():
        async with client(mode="guide") as (ws, s):
            out = await s.call("act", lines=['open "Safari"', "scroll 10 10 0 40"])
            assert out == ['open "Safari" (refused: guide mode never acts)']  # the batch stops at the first refusal
            assert s.acted == []

    asyncio.run(run())


def test_confirmations_off_cannot_let_guide_act():
    """A Background-default session switched to Guide, with confirmations
    off and whole-screen capture: acting lines are still refused before the
    safety gate, and nothing reaches the client."""

    async def run():
        async with client(mode="background", target=None, modes=["dry-run", "background", "drive", "guide"]) as (ws, s):
            assert s.mode == "background" and s.capture_mode == "screen"
            s.confirmations = False
            await s.call("set_mode", mode="guide")
            for line in ("click 10 10", "press cmd+delete", 'type "hi"'):
                out = await s.call("act", lines=[line])
                assert out == [f"{line} (refused: guide mode never acts)"], out
            assert s.acted == []

    asyncio.run(run())


def test_guide_needs_the_client_to_offer_it():
    async def run():
        async with client(mode="dry-run", modes=["dry-run", "background", "drive"]) as (ws, s):
            with pytest.raises(ValueError):
                s.validate_mode("guide")  # the client listed only dry-run, background and drive

    asyncio.run(run())


def test_scripted_planner_may_guide():
    from openskydive.server.session import Session
    from openskydive.config import Config

    s = Session(Config(provider="fake", decider="local"), ws=None)
    assert s.scripted_ok("guide") and s.scripted_ok("dry-run") and not s.scripted_ok("drive")


@pytest.mark.parametrize("lines", [parse_all('say "x"\npoint 1 1\ncircle 1 1 1\nclear\n', width=W, height=H)])
def test_showing_lines_are_not_mutating(lines):
    assert all(c.verb not in MUTATING for c in lines)
