"""Windows SendInput backend: pure translations tested with a fake dispatcher.

Nothing here calls SendInput: tests stay offline and inject no real input.
"""

from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def signed32(value: int) -> int:
    return value - (1 << 32) if value >= (1 << 31) else value


@pytest.fixture
def backend(monkeypatch):
    from openskydive.act.windows import WindowsBackend

    monkeypatch.setattr("openskydive.act.windows.time", SimpleNamespace(sleep=lambda _s: None))
    instance = WindowsBackend.__new__(WindowsBackend)
    instance._user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, mode: 30)
    instance._virtual_screen = lambda: (0, 0, 1920, 1080)
    sent: list = []
    instance._dispatch = sent.append
    return instance, sent


@windows_only
def test_input_struct_layout_matches_win32():
    from openskydive.act import windows as W

    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(W.INPUT) == expected


def test_key_map_covers_shared_key_names():
    from openskydive.act import windows as W
    from openskydive.act.keys import KEY_CODES

    assert set(KEY_CODES) - set(W.VK_NAMES) == {"fn"}
    assert W.VK_NAMES["a"] == 0x41 and W.VK_NAMES["7"] == 0x37
    assert W.VK_NAMES["cmd"] == 0x5B  # Windows key
    assert W.VK_NAMES["option"] == 0xA4  # Alt
    assert W.VK_NAMES["escape"] == 0x1B and W.VK_NAMES["return"] == 0x0D


def test_normalize_absolute_handles_multi_monitor_and_clamps():
    from openskydive.act.windows import normalize_absolute

    assert normalize_absolute(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert normalize_absolute(1919, 1079, 0, 0, 1920, 1080) == (65535, 65535)
    assert normalize_absolute(0, 0, -1920, -200, 3200, 1280) == (
        round(1920 * 65535 / 3199),
        round(200 * 65535 / 1279),
    )
    assert normalize_absolute(-9999, 9999, 0, 0, 1920, 1080) == (0, 65535)


def test_mouse_move_is_absolute_virtual_desk_and_tagged(backend):
    from openskydive.act import windows as W
    from openskydive._win32 import OUR_TAG
    from openskydive.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("mouse_move", 959.5, 539.5))
    assert len(sent) == 1 and len(sent[0]) == 1
    inp = sent[0][0]
    assert inp.type == W.INPUT_MOUSE
    assert inp.mi.dwFlags == (W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK)
    assert inp.mi.dx == round(959.5 * 65535 / 1919)
    assert inp.mi.dy == round(539.5 * 65535 / 1079)
    assert inp.mi.dwExtraInfo == OUR_TAG


def test_mouse_buttons_and_double_click(backend):
    from openskydive.act import windows as W
    from openskydive.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("mouse_down", 10, 20, button="right"))
    flags = [i.mi.dwFlags for i in sent[-1]]
    assert flags[0] == (W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK)
    assert flags[-1] == W.MOUSEEVENTF_RIGHTDOWN
    b.post(OSEvent("mouse_up", button="right"))  # hold/release has no coordinates
    assert [i.mi.dwFlags for i in sent[-1]] == [W.MOUSEEVENTF_RIGHTUP]
    b.post(OSEvent("mouse_move", 30, 40))  # move with a held button is a drag on Windows too
    assert [i.mi.dwFlags for i in sent[-1]] == [W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK]


def test_scroll_directions_and_wheel_units(backend):
    from openskydive.act import windows as W
    from openskydive.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("scroll", 10, 20, dx=-2, dy=-3))  # CG: dy -3 = down, dx -2 = right
    inputs = sent[-1]
    assert inputs[0].mi.dwFlags & W.MOUSEEVENTF_MOVE
    wheels = [i for i in inputs if i.mi.dwFlags in {W.MOUSEEVENTF_WHEEL, W.MOUSEEVENTF_HWHEEL}]
    assert [i.mi.dwFlags for i in wheels] == [W.MOUSEEVENTF_WHEEL, W.MOUSEEVENTF_HWHEEL]
    assert signed32(wheels[0].mi.mouseData) == -360  # 3 lines down
    assert signed32(wheels[1].mi.mouseData) == 240  # 2 lines right


def test_key_events_use_virtual_keys_scan_codes_and_tags(backend):
    from openskydive.act import windows as W
    from openskydive._win32 import OUR_TAG
    from openskydive.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("key_down", keycode=55, key="cmd"))
    inp = sent[-1][0]
    assert inp.type == W.INPUT_KEYBOARD
    assert inp.ki.wVk == 0x5B
    assert inp.ki.dwFlags & W.KEYEVENTF_EXTENDEDKEY and not inp.ki.dwFlags & W.KEYEVENTF_KEYUP
    assert inp.ki.dwExtraInfo == OUR_TAG
    b.post(OSEvent("key_up", keycode=0, key="a"))
    inp = sent[-1][0]
    assert inp.ki.wVk == 0x41 and inp.ki.wScan > 0
    assert inp.ki.dwFlags & W.KEYEVENTF_KEYUP and not inp.ki.dwFlags & W.KEYEVENTF_EXTENDEDKEY
    with pytest.raises(ValueError, match="unavailable key"):
        b.post(OSEvent("key_down", keycode=63, key="fn"))


def test_unicode_types_utf16_code_units_without_layout(backend):
    from openskydive.act import windows as W
    from openskydive._win32 import OUR_TAG
    from openskydive.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("unicode", text="a\U0001f600"))
    inputs = sent[-1]
    assert len(inputs) == 6
    assert [i.ki.wScan for i in inputs] == [0x61, 0x61, 0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [i.ki.dwFlags for i in inputs] == [
        W.KEYEVENTF_UNICODE,
        W.KEYEVENTF_UNICODE | W.KEYEVENTF_KEYUP,
    ] * 3
    assert all(i.ki.wVk == 0 and i.ki.dwExtraInfo == OUR_TAG for i in inputs)


def test_send_input_failure_surfaces_uipi(monkeypatch):
    from openskydive.act.windows import WindowsBackend
    from openskydive.act.events import OSEvent

    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)
    b = WindowsBackend.__new__(WindowsBackend)
    b._virtual_screen = lambda: (0, 0, 1920, 1080)
    b._user32 = SimpleNamespace(SendInput=lambda *a: 0)
    with pytest.raises(OSError, match="elevated"):
        b.post(OSEvent("mouse_move", 1, 2))
    with pytest.raises(ValueError, match="unknown event kind"):
        b._dispatch = lambda inputs: None
        b.post(OSEvent("bogus"))


@windows_only
def test_backend_factory_selects_by_platform():
    from openskydive.act.backend import make_input_backend
    from openskydive.act.quartz import DryRunBackend
    from openskydive.act.windows import WindowsBackend

    assert isinstance(make_input_backend(False), DryRunBackend)
    assert isinstance(make_input_backend(True), WindowsBackend)
