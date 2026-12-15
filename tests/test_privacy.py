from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from openskydive.privacy import FrameGuard, box_around, check, lit_outside


def jpeg(draw):
    im = Image.new("RGB", (400, 300), "black")
    draw(ImageDraw.Draw(im))
    b = BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue()


def app_only(d):
    d.rectangle((250, 150, 380, 280), fill="white")  # the target app's window


def whole_screen(d):
    app_only(d)
    d.rectangle((0, 0, 200, 120), fill="#3366cc")  # another app


def test_target_app_only_passes():
    box = box_around([(260, 160, 100, 20), (260, 240, 40, 20)], 20, 20)
    assert lit_outside(jpeg(app_only), box) < 0.01
    check(jpeg(app_only), box)


def test_frame_guard_checks_window_rects_and_fails_closed():
    win = [[250, 150, 130, 130]]
    g = FrameGuard(win)
    assert g(jpeg(app_only)) and not g(jpeg(whole_screen))
    assert (g.passed, g.blocked) == (1, 1) and g.tripped
    assert not g(jpeg(app_only))  # tripped: every later frame is refused too
    assert not FrameGuard([])(jpeg(app_only))  # no window rects: nothing passes


def test_tripped_guard_ends_live_and_refuses_a_new_one():
    import asyncio

    from openskydive.config import Config
    from openskydive.server.session import HEADER, Session

    async def run():
        s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"))
        s.frame_guard = FrameGuard([[250, 150, 130, 130]], size=(400, 300))
        await s.live_start()
        assert s.live is not None
        s.media(HEADER.pack(1, 0.0, 1) + jpeg(whole_screen))
        await s.guard_refresh
        ended = s.live is None
        await s.live_start()
        return ended, s.live, s.ring.newest(), s.last_error

    ended, live, newest, err = asyncio.run(run())
    assert ended and live is None and newest is None and "guard tripped" in err


def test_frame_guard_drops_new_sizes_until_it_learns_their_rects():
    g = FrameGuard([[250, 150, 130, 130]], size=(800, 600))
    assert not g(jpeg(app_only)) and g.unknown == (400, 300) and g.held == 1 and not g.tripped
    g.learn([400, 300], [[250, 150, 130, 130]])
    assert g.unknown is None and g(jpeg(app_only)) and not g(jpeg(whole_screen))


def test_frames_held_over_two_seconds_trip_the_guard(monkeypatch):
    import openskydive.privacy as privacy

    now = [100.0]
    monkeypatch.setattr(privacy.time, "monotonic", lambda: now[0])
    g = FrameGuard([[250, 150, 130, 130]], size=(800, 600))
    assert not g(jpeg(app_only)) and not g.tripped  # held, streak starts
    now[0] += 1.5
    assert not g(jpeg(app_only)) and not g.tripped and not g.held_too_long()
    now[0] += 1.0  # 2.5 s held in a row, no new frame needed to notice
    assert g.held_too_long() and "held" in g.tripped and g.held == 2


def test_a_passing_frame_resets_the_held_streak(monkeypatch):
    import openskydive.privacy as privacy

    now = [100.0]
    monkeypatch.setattr(privacy.time, "monotonic", lambda: now[0])
    g = FrameGuard([[250, 150, 130, 130]], size=(800, 600))
    g(jpeg(app_only))
    now[0] += 1.5
    g.learn([400, 300], [[250, 150, 130, 130]])
    assert g(jpeg(app_only))  # learned: passes, streak over
    now[0] += 1.5
    assert not g.held_too_long()


def test_session_drops_guarded_frames_before_the_ring():
    from openskydive.config import Config
    from openskydive.server.session import HEADER, Session

    s = Session(Config(provider="fake:scripted", decider="local"))
    s.frame_guard = FrameGuard([[250, 150, 130, 130]])
    s.media(HEADER.pack(1, 0.0, 1) + jpeg(app_only))
    assert s.ring.newest().seq == 1
    s.media(HEADER.pack(1, 0.0, 2) + jpeg(whole_screen))
    s.media(HEADER.pack(1, 0.0, 3) + jpeg(app_only))
    assert s.ring.newest().seq == 1  # the leaking frame and everything after it never stored
    assert s.frame_guard.blocked == 2 and s.frame_guard.tripped


def test_other_apps_in_frame_fail():
    box = box_around([(260, 160, 100, 20), (260, 240, 40, 20)], 20, 20)
    assert lit_outside(jpeg(whole_screen), box) > 0.1
    with pytest.raises(RuntimeError):
        check(jpeg(whole_screen), box)


def test_lit_outside_share_uses_only_pixels_outside_the_box():
    b = BytesIO()
    Image.new("RGB", (2, 2), "white").save(b, "JPEG", quality=100)
    # One pixel is inside the (inclusive) box; the other three are all lit.
    assert lit_outside(b.getvalue(), (0, 0, 0, 0)) == pytest.approx(1.0, abs=0.05)
