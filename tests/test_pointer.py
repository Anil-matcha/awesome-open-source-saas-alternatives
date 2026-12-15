"""Pointer lane (Dexter): wire format, gesture mapping, a fake dexter-server
over a unix socket, the frame guard and the session wiring. No TCP, no model."""

import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO

import msgpack
import pytest
from PIL import Image

from ws_test_server import socket_dir, ws_connection, ws_endpoint

from openskydive.act.executor import Executor
from openskydive.act.quartz import DryRunBackend
from openskydive.brain import Brain, BrainConfig
from openskydive.capture.ring import FrameRing
from openskydive.cli import pointer_check
from openskydive.clock import SessionClock
from openskydive.commands import Command, Rejected, parse_line
from openskydive.config import Config, load_config
from openskydive.decide.fake import FakeDecider
from openskydive.point import PointerError, get_pointer, guard_for, pointer_url
from openskydive.point.dexter import DexterPointer, PointResult, cleartext_remote, probe
from openskydive.point.gestures import Gesture, Lane, classify
from openskydive.point.wire import Rect, WireError, decode
from openskydive.privacy import box_around
from openskydive.providers.fake import FakeProvider
from openskydive.safety.gate import SafetyGate
from openskydive.safety.killswitch import KillSwitch
from openskydive.server.session import Session
from openskydive.types import Frame

W, H = 400, 300
APP = (100, 80, 300, 220)  # the target app's window in frame px; black elsewhere


def masked_jpeg(outside=False):
    im = Image.new("RGB", (W, H), "black")
    im.paste((200, 200, 200), APP)
    if outside:
        im.paste((255, 255, 255), (0, 0, 60, 60))  # something that is not the app
    buf = BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def ring_with(jpeg):
    ring = FrameRing()
    ring.push(Frame(jpeg, W, H, 0.0), seq=1)
    return ring


def pack(kind, **fields):
    return msgpack.packb({"type": kind, **fields}, use_bin_type=True)


SERVER_CONFIG = dict(
    protocol_version=106,
    control_hz=30,
    image_schedule=dict(request_stride=4, images_per_request=1, image_stride=1, image_on_every_capture=True),
    play=dict(button_threshold=0.5, cursor_deadzone=0.0, scroll_threshold=0.5, scroll_gain=1.0),
    combine=dict(name="play_steps", numbers={}),
    model="dexter-1-0.8b",
    allowed_features=[],
)


def rows(x, y, left=(0, 0, 0, 0), right=0, scroll=0):
    return [[x, y, float(left[i]), float(right if i == 0 else 0), float(scroll if i == 0 else 0)] for i in range(4)]


class FakeDexter:
    """Speaks protocol 106. Answers each requested obs with the next scripted step."""

    def __init__(self, steps, capture=None):
        self.steps = list(steps)
        self.capture = capture if capture is not None else Rect(50, 40, 300, 220)
        self.seen = []  # (type, detail)
        self.obs_sizes = set()

    async def handler(self, ws):
        async for data in ws:
            raw = msgpack.unpackb(data, raw=False)
            kind = raw["type"]
            self.seen.append((kind, {k: v for k, v in raw.items() if k != "frame"}))
            if kind == "config":
                await ws.send(pack("server_config", **SERVER_CONFIG))
            elif kind == "view":
                await ws.send(pack("view_set", capture=self.capture.to_map()))
            elif kind == "warmup":
                self.obs_sizes.add(Image.open(BytesIO(raw["frame"])).size)
                await ws.send(pack("warmup_done"))
            elif kind == "session_begin":
                await ws.send(pack("session_ready", session_id=raw["session_id"]))
            elif kind == "session_end":
                await ws.send(pack("session_ended", session_id=raw["session_id"]))
            elif kind == "obs":
                self.obs_sizes.add(Image.open(BytesIO(raw["frame"])).size)
                await ws.send(pack("obs_ack", session_id=raw["session_id"], frame_id=raw["frame_id"]))
                if raw["request"] and self.steps:
                    step_rows, status = self.steps.pop(0)
                    msg = dict(
                        session_id=raw["session_id"],
                        rows=step_rows,
                        first_frame_id=raw["frame_id"] + 2,
                        read_frame_id=raw["frame_id"],
                        inference_ms=12.5,
                    )
                    if status:
                        msg["step_status"] = status
                    await ws.send(pack("actions", **msg))


@asynccontextmanager
async def dexter(steps, **kw):
    fake = FakeDexter(steps, **kw)
    with socket_dir() as tmp:
        async with ws_endpoint(fake.handler, tmp + "/dx") as connect:
            yield fake, connect


async def run_pointer(steps, *, guard=None, jpeg=None, dispatch_ok=True, **kw):
    lines = []

    async def dispatch(line):
        lines.append(line)
        return dispatch_ok

    async with dexter(steps) as (fake, connect):
        p = DexterPointer("ws://127.0.0.1:8770/ws", guard=guard, max_seconds=3, connect=connect)
        result = await p.point(
            'Click the "Search" button', frames=ring_with(jpeg or masked_jpeg()), dispatch=dispatch, **kw
        )
    return result, lines, fake


# ------------------------------------------------------------------ wire
def test_decode_rejects_malformed_server_messages():
    kind, cfg = decode(pack("server_config", **SERVER_CONFIG))
    assert kind == "server_config" and cfg.control_hz == 30 and cfg.request_stride == 4
    with pytest.raises(WireError):
        decode(pack("server_config", **{**SERVER_CONFIG, "protocol_version": 105}))
    good = dict(session_id="s1", rows=rows(0.5, 0.5), first_frame_id=3, read_frame_id=1, inference_ms=9.0)
    assert decode(pack("actions", **good))[1].rows[0][:2] == (0.5, 0.5)
    for bad in (
        {**good, "rows": [[0.5, 0.5, 0, 0]]},
        {**good, "rows": [[float("nan"), 0.5, 0, 0, 0]]},
        {**good, "first_frame_id": 1},
        {**good, "step_status": "maybe"},
        {**good, "step_status": ["complete"]},
        {**good, "step_status": {"complete": True}},
        {**good, "session_id": "../x"},
        {**good, "rows": [[True, 0.5, 0, 0, 0]]},
    ):
        with pytest.raises(WireError):
            decode(pack("actions", **bad))
    with pytest.raises(WireError):
        decode(b"\xc1not msgpack")
    with pytest.raises(WireError):
        decode(pack("shell", cmd="rm"))


# -------------------------------------------------------------- gestures
def test_classify_reads_each_dexter_gesture():
    assert classify(rows(0.2, 0.3), held=False).kind == "move"
    assert classify(rows(0.2, 0.3, left=(1, 0, 0, 0)), held=False).kind == "click"
    assert classify(rows(0.2, 0.3, left=(1, 0, 1, 0)), held=False).kind == "double"
    assert classify(rows(0.2, 0.3, right=1), held=False).kind == "right"
    up = classify(rows(0.2, 0.3, scroll=1), held=False)
    down = classify(rows(0.2, 0.3, scroll=-1), held=False)
    assert (up.kind, up.ticks, down.ticks) == ("scroll", 1, -1)
    assert classify(rows(0.2, 0.3, left=(1, 1, 1, 1)), held=False).kind == "hold"
    assert classify(rows(0.2, 0.3, left=(1, 1, 1, 1)), held=True).kind == "hold"
    assert classify(rows(0.2, 0.3, left=(1, 0, 0, 0)), held=True).kind == "release"


def test_lane_maps_gestures_to_gated_openskydive_lines():
    cap = Rect(50, 40, 300, 200)
    lane = Lane(cap)

    assert lane.lines(Gesture("move", 0.5, 0.5)) == ["move 200 140"]
    assert lane.lines(Gesture("move", 0.501, 0.5)) == []  # under 3 px
    assert lane.lines(Gesture("click", 0.0, 0.0)) == ["click 50 40"]
    assert lane.lines(Gesture("double", 1.0, 1.0)) == ["double 349 239"]  # clamped inside the capture
    assert lane.lines(Gesture("right", 0.5, 0.5)) == ["click 200 140 right"]
    assert lane.lines(Gesture("scroll", 0.5, 0.5, ticks=2)) == ["scroll 200 140 0 -80"]  # up
    assert lane.lines(Gesture("scroll", 0.5, 0.5, ticks=-1)) == ["scroll 200 140 0 40"]  # down
    # A hold presses nothing; the release sends one drag (or a click if it did not move).
    assert lane.lines(Gesture("hold", 0.1, 0.1)) == []
    assert lane.lines(Gesture("hold", 0.5, 0.1)) == []
    assert lane.lines(Gesture("release", 0.9, 0.1)) == ["drag 80 60 320 60"]
    assert lane.lines(Gesture("hold", 0.1, 0.1)) == []
    assert lane.lines(Gesture("release", 0.1, 0.1)) == ["click 80 60"]
    for line in lane.sent:
        assert isinstance(parse_line(line, width=400, height=300), Command), line


def test_point_line_grammar():
    p = parse_line('point "Click the \\"Apply\\" button"')
    assert isinstance(p, Command) and p.verb == "point" and p.args["text"] == 'Click the "Apply" button'
    assert isinstance(parse_line('point ""'), Rejected)
    assert isinstance(parse_line('point "' + "x" * 201 + '"'), Rejected)
    assert parse_line("Point the mouse at the button") is None  # prose


# ------------------------------------------------------------ end to end
def test_pointer_streams_masked_capture_and_maps_steps_to_lines():
    steps = [
        (rows(0.5, 0.5), None),  # move toward the button
        (rows(0.5, 0.5, left=(1, 0, 0, 0)), None),  # click it
        (rows(0.5, 0.5), "complete"),
    ]
    result, lines, fake = asyncio.run(run_pointer(steps))
    assert result.status == "done", result
    assert lines == ["click 200 150"]  # the move is under 3 px from the start point
    assert result.steps == 3 and len(result.step_ms) == 3 and result.inference_ms == [12.5] * 3
    kinds = [k for k, _ in fake.seen]
    assert kinds[:5] == ["config", "view", "warmup", "session_begin", "instruction"]
    assert kinds[-1] == "session_end"
    view = dict(fake.seen)["view"]
    assert view["display"] == {"x": 0, "y": 0, "w": W, "h": H}
    # The view asks for the lit (unmasked) app region only.
    assert abs(view["wanted"]["x"] - APP[0]) <= 2 and abs(view["wanted"]["w"] - (APP[2] - APP[0])) <= 3
    assert fake.obs_sizes == {(300, 220)}  # every frame cropped to the capture the server set
    instruction = [d for k, d in fake.seen if k == "instruction"][0]
    assert instruction["text"] == 'Click the "Search" button'
    obs = [d for k, d in fake.seen if k == "obs"]
    assert all(len(o["state"]) == 5 for o in obs)
    assert [o["frame_id"] for o in obs] == sorted({o["frame_id"] for o in obs})


def test_dry_run_stops_after_the_first_press():
    steps = [(rows(0.2, 0.2), None), (rows(0.2, 0.2, left=(1, 0, 1, 0)), None)] + [(rows(0.2, 0.2), None)] * 20
    result, lines, _ = asyncio.run(run_pointer(steps, stop_after_press=True))
    assert result.status == "pressed" and lines == ["move 110 84", "double 110 84"]
    assert result.first_press_ms is not None


def test_frame_guard_refuses_before_anything_is_sent():
    box = box_around([(APP[0], APP[1], APP[2] - APP[0], APP[3] - APP[1])], 0, 0)
    guard = guard_for(Config(pointer_guard_box=",".join(map(str, box))))
    result, lines, fake = asyncio.run(
        run_pointer([(rows(0.5, 0.5), "complete")], guard=guard, jpeg=masked_jpeg(outside=True))
    )
    assert result.status == "error" and "frame guard" in result.detail
    assert fake.seen == [] and lines == []  # no connection, no frame
    ok, _, fake = asyncio.run(run_pointer([(rows(0.5, 0.5), "complete")], guard=guard))
    assert ok.status == "done" and fake.obs_sizes


def test_guard_failure_mid_run_has_its_own_error_and_drops_queued_lines():
    box = box_around([(APP[0], APP[1], APP[2] - APP[0], APP[3] - APP[1])], 0, 0)
    guard = guard_for(Config(pointer_guard_box=",".join(map(str, box))))
    ring = ring_with(masked_jpeg())
    lines = []

    async def dispatch(line):
        lines.append(line)
        if len(lines) == 1:
            await asyncio.sleep(0.4)  # the second click gets queued meanwhile
            ring.push(Frame(masked_jpeg(outside=True), W, H, 1.0), seq=2)
            await asyncio.sleep(0.2)
        return True

    steps = [(rows(0.3, 0.3, left=(1, 0, 0, 0)), None), (rows(0.6, 0.6, left=(1, 0, 0, 0)), None)]
    steps += [(rows(0.6, 0.6), None)] * 30

    async def go():
        async with dexter(steps) as (fake, connect):
            p = DexterPointer("ws://127.0.0.1:8770/ws", guard=guard, max_seconds=3, connect=connect)
            return await p.point("Click OK", frames=ring, dispatch=dispatch)

    result = asyncio.run(go())
    assert result.status == "error" and result.detail.startswith("frame guard refused a frame mid-run")
    assert lines == ["click 140 106"]  # the queued second click was dropped


def test_a_denied_line_stops_the_pointer():
    steps = [(rows(0.3, 0.3, left=(1, 0, 0, 0)), None)] + [(rows(0.3, 0.3), None)] * 20
    result, lines, _ = asyncio.run(run_pointer(steps, dispatch_ok=False))
    assert result.status == "stopped" and lines == ["click 140 106"]


def test_repeated_presses_stop_at_the_limit():
    # The app shows no effect (locked screen, slow app): Dexter keeps clicking.
    steps = [(rows(0.3, 0.3, left=(1, 0, 0, 0)), None)] * 20
    result, lines, _ = asyncio.run(run_pointer(steps))
    assert result.status == "stopped" and "press limit" in result.detail
    assert lines == ["click 140 106", "click 140 106"]


def test_unreachable_server_is_an_error_not_a_crash():
    async def refuse(url):
        raise ConnectionRefusedError()

    p = DexterPointer("ws://127.0.0.1:9/ws", connect=refuse)

    async def go():
        return await p.point("Click OK", frames=ring_with(masked_jpeg()), dispatch=None)

    result = asyncio.run(go())
    assert result.status == "error" and "cannot reach" in result.detail


# ---------------------------------------------------------------- brain
class ScriptedPointer:
    name = "scripted"

    def __init__(self, lines, status="done"):
        self.lines, self.status, self.calls = lines, status, []

    async def point(self, instruction, *, frames, dispatch, should_stop, stop_after_press=False):
        self.calls.append((instruction, stop_after_press))
        for line in self.lines:
            if not await dispatch(line):
                return PointResult("stopped", "denied", lines=self.lines)
        return PointResult(self.status, lines=self.lines)


def brain_with(pointer, script):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(masked_jpeg(), W, H, clock.now()))
    ks = KillSwitch()
    backend = DryRunBackend()
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    provider = FakeProvider(script=script)
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=2),
        printer=lambda m: None,
        pointer=pointer,
    )
    return brain, backend, provider


def test_planner_point_line_runs_pointer_lines_through_the_gate():
    pointer = ScriptedPointer(["move 150 100", "click 200 150"])
    brain, backend, provider = brain_with(pointer, 'point "Click the Search button"\ndone "ok"\n')
    result = asyncio.run(brain.run("search"))
    assert result.status == "done"
    assert pointer.calls == [("Click the Search button", True)]  # dry-run: stop after the press
    gated = [t.command for t in result.timings]
    assert gated[:2] == ["move 150 100  [point 1]", "click 200 150  [point 2]"]
    assert all(t.extra["verdict"] in ("allow", "confirm") for t in result.timings)
    assert [e.kind for e in backend.posted][:4] == ["mouse_move", "mouse_move", "mouse_down", "mouse_up"]
    assert "Pointer lane (available" in provider.calls[0]["messages"][0].content


def test_point_without_a_pointer_feeds_back_and_runs_nothing():
    brain, backend, provider = brain_with(None, ['point "Click OK"\n', 'done "ok"\n'])
    asyncio.run(brain.run("t"))
    assert backend.posted == []
    assert "point is unavailable" in provider.calls[1]["messages"][1].content
    assert "Pointer lane" not in provider.calls[0]["messages"][0].content


def test_pointer_lines_cannot_nest_a_point():
    pointer = ScriptedPointer(['point "again"'])
    brain, backend, _ = brain_with(pointer, 'point "Click OK"\ndone "ok"\n')
    asyncio.run(brain.run("t"))
    assert backend.posted == [] and len(pointer.calls) == 1


def test_background_point_goes_through_session_brain_and_wire_sink(monkeypatch):
    """A point line in background mode: each pointer line gets a cmd id, the
    gate and a computer.commands round trip in background mode; nothing else."""
    from openskydive.server import Hub
    from openskydive.server.session import HEADER

    pointer = ScriptedPointer(["move 150 100", "click 200 150"])
    monkeypatch.setattr(Session, "pointer", lambda self: pointer if self.target_app else None)

    async def send(ws, kind, **data):
        await ws.send(json.dumps(dict(type=kind, data=data)))

    async def run():
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await send(
                    ws, "session.create", mode="background", modes=["dry-run", "background"], target_app="FixtureApp"
                )
                async with asyncio.timeout(3):
                    while json.loads(await ws.recv())["type"] != "session.created":
                        pass
                await ws.send(HEADER.pack(1, 0.5, 17) + masked_jpeg())
                s = next(iter(hub.sessions))
                await s.ring.wait_first()
                assert s.target_app == "FixtureApp" and s.mode == "background"
                work = asyncio.create_task(s.call("act", lines=['point "Click the Search button"']))
                sent, safety = [], 0
                async with asyncio.timeout(5):
                    while not work.done():
                        try:
                            event = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                        except TimeoutError:
                            continue
                        data = event["data"]
                        if event["type"] == "computer.safety.started":
                            safety += 1
                        elif event["type"] == "confirm.request":
                            await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                        elif event["type"] == "computer.commands":
                            item = data["cmds"][0]
                            sent.append((item["line"], item["mode"], item.get("target")))
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=item["cmd_id"], at=1, ok=True, error="")],
                            )
                return await work, sent, safety

    confirmed, sent, safety = asyncio.run(run())
    assert [(line, mode) for line, mode, _ in sent] == [("move 150 100", "background"), ("click 200 150", "background")]
    assert sent[1][2]["x"] == 200 and sent[1][2]["y"] == 150  # pixels, never a grid rewrite
    assert safety == 2  # one gate per pointer line; the point line itself is never sent
    assert pointer.calls == [("Click the Search button", False)]  # live mode: no stop after press
    assert confirmed[-1].startswith('point "Click the Search button" (pointer done')


# ------------------------------------------------------ config and session
def test_session_builds_a_pointer_only_for_a_target_app_client(monkeypatch):
    cfg = Config(pointer="dexter:ws://127.0.0.1:8770/ws")
    local = Session(cfg)
    assert local.pointer() is None  # local capture is the whole display
    remote = Session(cfg, ws=object())
    assert remote.pointer() is None  # no target app
    remote.target_app = "FixtureApp"
    assert remote.pointer() is None  # whole-screen capture: never the pointer lane
    remote.capture_mode = "app"  # Private mode: only the app's windows
    assert isinstance(remote.pointer(), DexterPointer)
    remote.cfg = Config()
    assert remote.pointer() is None  # off by default

    async def create(target, **extra):
        s = Session(cfg, ws=None)
        s.ws = None
        s.local = False
        await s.create({"modes": ["dry-run"], "target_app": target, **extra})
        return s

    assert asyncio.run(create("FixtureApp")).target_app == "FixtureApp"
    # A client from before capture modes limited capture to its target app.
    assert asyncio.run(create("FixtureApp")).private_capture
    assert asyncio.run(create("FixtureApp", capture="app")).private_capture
    assert not asyncio.run(create("FixtureApp", capture="screen")).private_capture
    assert asyncio.run(create(None)).capture_mode == "screen"
    with pytest.raises(ValueError):
        asyncio.run(create("FixtureApp", capture="everything"))
    assert asyncio.run(create("")).target_app is None  # no target app: no pointer
    for bad in (5, "x" * 300, "a\nb"):
        with pytest.raises(ValueError):
            asyncio.run(create(bad))


@pytest.fixture
def empty_config(tmp_path):
    path = tmp_path / "empty.toml"
    path.touch()
    return path


def test_pointer_config_and_url_rules(monkeypatch, empty_config):
    monkeypatch.setenv("OPENSKYDIVE_POINTER", "dexter")
    monkeypatch.setenv("OPENSKYDIVE_DEXTER_URL", "ws://127.0.0.1:8770/ws")
    cfg = load_config(empty_config)
    assert pointer_url(cfg.pointer, cfg) == "ws://127.0.0.1:8770/ws"
    assert pointer_url("dexter:wss://gpu.example:443/ws", cfg) == "wss://gpu.example:443/ws"
    for bad in ("dexter:http://x/ws", "dexter:ws://x/other", "dexter:ws://x/ws?a=1", "other"):
        with pytest.raises(PointerError):
            pointer_url(bad, cfg)
    with pytest.raises(PointerError):
        pointer_url("dexter", Config())
    assert get_pointer("", cfg) is None and get_pointer("off", cfg) is None
    assert cleartext_remote("ws://10.0.0.5:8765/ws") and not cleartext_remote("ws://127.0.0.1:8770/ws")
    assert not cleartext_remote("wss://gpu.example/ws")
    for local in ("ws://127.0.0.2:8770/ws", "ws://localhost:8770/ws", "ws://[::1]:8770/ws"):
        assert not cleartext_remote(local) and pointer_url("dexter:" + local, cfg)
    assert cleartext_remote("ws://gpu.local:8765/ws")  # a name may resolve anywhere
    with pytest.raises(PointerError, match="userinfo|user or password"):
        pointer_url("dexter:wss://" + "me:secret" + chr(64) + "gpu.example/ws", cfg)  # user:pass in the URL


def test_url_errors_never_print_a_secret():
    from openskydive.point.dexter import check_url

    at = chr(64)
    bad = [
        "http://user:hunter2" + at + "gpu.example/ws",  # wrong scheme and a password
        "wss://user:hunter2" + at + "gpu.example/ws",
        "user:hunter2" + at + "gpu.example/ws",  # no scheme at all
        "ftp://hunter2" + at + "gpu.example",
        "ws://hunter2" + at + "gpu.example:99999/ws",
        "ws://[hunter2/ws",  # not a URL
        "http://hunter2.example/ws",  # wrong scheme: the host must not be echoed either
    ]
    for url in bad:
        with pytest.raises(PointerError) as caught:
            check_url(url)
        assert "hunter2" not in str(caught.value), (url, str(caught.value))
        with pytest.raises(PointerError) as caught:
            pointer_url("dexter:" + url, Config())
        assert "hunter2" not in str(caught.value)
        line, fix = pointer_check(Config(pointer="dexter:" + url))
        assert "hunter2" not in line and "hunter2" not in (fix or "")


def test_remote_cleartext_needs_an_explicit_opt_in(monkeypatch, empty_config):
    cfg = load_config(empty_config)
    with pytest.raises(PointerError, match="unencrypted"):
        pointer_url("dexter:ws://10.0.0.5:8765/ws", cfg)
    with pytest.raises(PointerError, match="unencrypted"):
        pointer_url("dexter:ws://gpu.example:8765/ws", cfg)
    monkeypatch.setenv("OPENSKYDIVE_DEXTER_ALLOW_CLEARTEXT", "1")
    cfg = load_config(empty_config)
    assert cfg.dexter_allow_cleartext is True
    assert pointer_url("dexter:ws://10.0.0.5:8765/ws", cfg) == "ws://10.0.0.5:8765/ws"


def test_doctor_pointer_check():
    line, fix = pointer_check(Config())
    assert line.startswith("off") and fix is None
    line, fix = pointer_check(Config(pointer="dexter"))
    assert "MISCONFIGURED" in line and "OPENSKYDIVE_DEXTER_URL" in fix

    async def up(url, key):
        return "model dexter-1-0.8b, 30 Hz, handshake 4 ms"

    async def down(url, key):
        raise PointerError("cannot reach it")

    line, fix = pointer_check(Config(pointer="dexter:ws://127.0.0.1:8770/ws"), probe=up)
    assert "ok, model dexter-1-0.8b" in line and fix is None
    line, fix = pointer_check(Config(pointer="dexter:ws://10.1.2.3:8765/ws"), probe=up)
    assert "MISCONFIGURED" in line and "unencrypted" in fix
    line, fix = pointer_check(Config(pointer="dexter:ws://10.1.2.3:8765/ws", dexter_allow_cleartext=True), probe=up)
    assert "WARNING" in line and "unencrypted" in line and fix is None
    line, fix = pointer_check(Config(pointer="dexter:ws://127.0.0.1:8770/ws"), probe=down)
    assert "NOT REACHABLE" in line and "dexter-server" in fix


def test_probe_handshake_sends_no_frames():
    async def go():
        async with dexter([]) as (fake, connect):
            status = await probe("ws://127.0.0.1:8770/ws", connect=connect)
            return status, fake

    status, fake = asyncio.run(go())
    assert "dexter-1-0.8b" in status and "30 Hz" in status
    assert [k for k, _ in fake.seen] == ["config"]


def test_mcp_point_tool_quotes_the_instruction():
    from openskydive.mcp import build

    class Bridge:
        async def call(self, op, **args):
            self.last = (op, args)
            return ["ok"]

        async def close(self):
            pass

    bridge = Bridge()
    server = build(bridge)

    async def go():
        return await server.call_tool("openskydive_point", {"instruction": 'Click "Apply" \\ now'})

    asyncio.run(go())
    op, args = bridge.last
    assert op == "act"
    parsed = parse_line(args["lines"][0])
    assert parsed.verb == "point" and parsed.args["text"] == 'Click "Apply" \\ now'
    assert json.dumps(args)  # plain data over the control channel
