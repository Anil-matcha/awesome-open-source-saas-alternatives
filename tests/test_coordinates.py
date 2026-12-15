"""Per-provider coordinate conventions: Gemini points on a 0-1000 grid.

The numbers below are the lines Gemini 3.1 Flash Lite actually wrote in the
live FixtureApp benchmark, for the search field (center 361 220 in the
872x576 app crop, 1036 653 in the 1280x831 full-display frame) and the
Search button (749 220 in the crop).
"""

import asyncio

import pytest

from openskydive.brain import Brain, BrainConfig, system_prompt
from openskydive.capture.ring import FrameRing
from openskydive.clock import SessionClock
from openskydive.act.executor import Executor
from openskydive.act.quartz import DryRunBackend
from openskydive.commands import (
    NORM1000,
    PIXELS,
    Command,
    LineParser,
    Rejected,
    coordinate_space,
    parse_all,
    parse_line,
)
from openskydive.config import Config
from openskydive.decide.fake import FakeDecider
from openskydive.providers import get_provider
from openskydive.providers.fake import FakeProvider
from openskydive.safety.gate import SafetyGate
from openskydive.safety.killswitch import KillSwitch
from openskydive.types import Frame


def one(text, w, h, space=NORM1000):
    (p,) = parse_all(text, width=w, height=h, space=space)
    assert isinstance(p, Command), p
    return p


# ------------------------------------------------------------------ parsing
def test_grid_points_land_on_the_fixture_in_the_app_crop():
    field = one("click 414 384 left\n", 872, 576)
    assert (field.args["x"], field.args["y"]) == (361, 221)
    assert field.raw == "click 361 221 left"  # what the gate, logs and client see
    assert field.source == "click 414 384 left"  # what the model wrote
    button = one("click 858 384 left\n", 872, 576)
    assert (button.args["x"], button.args["y"]) == (748, 221)


def test_grid_points_land_on_the_fixture_in_the_full_frame():
    field = one("click 809 786 left\n", 1280, 831)
    assert (field.args["x"], field.args["y"]) == (1035, 653)
    assert field.raw == "click 1035 653 left"


def test_pixels_space_is_unchanged():
    p = one("click 414 384 left\n", 872, 576, space=PIXELS)
    assert (p.args["x"], p.args["y"]) == (414, 384) and p.source is None and p.as_written == p.raw


def test_grid_bounds_and_edges():
    # The grid is 0..1000 whatever the frame size; 1000 maps to the last pixel.
    edge = one("click 1000 1000\n", 872, 576)
    assert (edge.args["x"], edge.args["y"]) == (871, 575)
    origin = one("move 0 0\n", 872, 576)
    assert (origin.args["x"], origin.args["y"]) == (0, 0)
    # Off the grid is rejected even though 1200 would fit in 1280 pixels.
    (bad,) = parse_all("click 1200 5\n", width=1280, height=831, space=NORM1000)
    assert isinstance(bad, Rejected)


def test_drag_inspect_and_scroll_conversion():
    d = one("drag 0 500 1000 500\n", 872, 576)
    assert d.args == {"x1": 0, "y1": 288, "x2": 871, "y2": 288} and d.raw == "drag 0 288 871 288"
    i = one("inspect 500 500 100 50\n", 872, 576)
    assert i.args == {"x": 436, "y": 288, "w": 87, "h": 29}
    s = one("scroll 500 500 0 300\n", 872, 576)
    # Scroll amounts are an amount, not a place: unchanged.
    assert (s.args["x"], s.args["y"], s.args["dx"], s.args["dy"]) == (436, 288, 0, 300)
    c = one("click 500 500 right x2\n", 872, 576)
    assert c.raw == "click 436 288 right x2"


def test_non_pointer_lines_pass_through():
    t = one('type "Jev"\n', 872, 576)
    assert t.raw == 'type "Jev"' and t.source is None


def test_unknown_space_is_refused():
    with pytest.raises(ValueError):
        LineParser(width=10, height=10, space="percent")


@pytest.mark.parametrize("w,h", [(None, 576), (872, None), (None, None), (0, 576), (872, 0)])
def test_grid_without_frame_size_is_refused(w, h):
    # Grid points that cannot be converted must never pass through as pixels.
    with pytest.raises(ValueError, match="width and height"):
        LineParser(width=w, height=h, space=NORM1000)
    with pytest.raises(ValueError, match="width and height"):
        parse_all("click 414 384\n", width=w, height=h, space=NORM1000)


def test_pixels_without_frame_size_still_parse():
    (p,) = parse_all("click 414 384\n", space=PIXELS)
    assert isinstance(p, Command) and p.args["x"] == 414


# ---------------------------------------------------------- conventions
def test_provider_conventions():
    cfg = Config()
    assert coordinate_space(get_provider("gemini:gemini-3.1-flash-lite", cfg)) == NORM1000
    assert coordinate_space(get_provider("openrouter:google/gemini-3.1-flash-lite", cfg)) == NORM1000
    assert coordinate_space(get_provider("openrouter:anthropic/claude-haiku-5-5", cfg)) == PIXELS
    assert coordinate_space(get_provider("ollama:qwen2.5vl", cfg)) == PIXELS
    assert coordinate_space(get_provider("deepseek:deepseek-flash", cfg)) == NORM1000
    assert coordinate_space(get_provider("gemini-computer-use:gemini-3-computer-use", cfg)) == PIXELS
    assert coordinate_space(FakeProvider()) == PIXELS
    # Config override wins; "auto" defers to the provider.
    gem = get_provider("openrouter:google/gemini-3.1-flash-lite", cfg)
    assert coordinate_space(gem, "pixels") == PIXELS
    assert coordinate_space(gem, "auto") == NORM1000
    with pytest.raises(ValueError):
        coordinate_space(gem, "percent")


def test_prompt_names_the_grid_only_for_grid_models():
    assert "0-1000 grid" in system_prompt(NORM1000)
    assert "pixels in the attached screenshot" in system_prompt(PIXELS)
    assert "0-1000 grid" not in system_prompt(PIXELS)


def test_prompt_uses_menus_by_keyboard_and_its_keys_parse(monkeypatch):
    from types import SimpleNamespace
    from openskydive import platforms

    monkeypatch.setattr(platforms, "sys", SimpleNamespace(platform="darwin"))
    for space in (PIXELS, NORM1000):
        assert "never by clicking the menu bar" in system_prompt(space)
    for line in ("press cmd+shift+/", "press cmd+,", "press down", "press return"):
        assert isinstance(parse_line(line), Command), line


# -------------------------------------------------------------- end to end
def run_brain(w, h, scripts):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", w, h, clock.now()))
    provider = FakeProvider(script=scripts, chunk=5)
    provider.coordinate_space = NORM1000  # a grid model
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    ks = KillSwitch()
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=2),
        printer=lambda m: None,
    )
    return brain, provider, asyncio.run(brain.run("search for Jev"))


@pytest.mark.parametrize(
    "w,h,line,expected",
    [
        (872, 576, "click 414 384 left", "click 361 221 left"),  # app crop
        (1280, 831, "click 809 786 left", "click 1035 653 left"),  # full display
    ],
)
def test_brain_executes_grid_lines_in_frame_pixels(w, h, line, expected):
    brain, provider, result = run_brain(w, h, [f"{line}\n", 'done "ok"\n'])
    assert result.timings[0].command == expected
    # The model gets the grid back, in its own words, never the pixels.
    ctx2 = provider.calls[1]["messages"][1].content
    assert f"{line} (ok, simulated)" in ctx2 and expected not in ctx2
    assert "0-1000 grid" in provider.calls[0]["messages"][0].content
