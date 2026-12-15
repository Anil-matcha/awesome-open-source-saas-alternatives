"""Windows low-level input hooks: parsing logic + hook install/stop smoke test.

No user input is synthesized; the hook is installed and immediately removed.
"""

from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def test_keyboard_event_filtering():
    from openskydive._win32 import OUR_TAG
    from openskydive.act.interrupt_win import WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, KBDLLHOOKSTRUCT, key_event

    info = KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, 0)
    assert key_event(WM_KEYDOWN, info) == ("key_down", 0x1B, False)
    assert key_event(WM_SYSKEYDOWN, info) == ("key_down", 0x1B, False)
    assert key_event(WM_KEYUP, info) is None
    info.dwExtraInfo = OUR_TAG
    assert key_event(WM_KEYDOWN, info) == ("key_down", 0x1B, True)


def test_mouse_event_filtering():
    from ctypes import wintypes

    from openskydive._win32 import OUR_TAG
    from openskydive.act import interrupt_win as I

    info = I.MSLLHOOKSTRUCT(wintypes.POINT(10, 20), 0, 0, 0, 0)
    assert I.mouse_event(I.WM_MOUSEMOVE, info) == ("mouse_move", False)
    assert I.mouse_event(I.WM_LBUTTONDOWN, info) == ("mouse_down", False)
    assert I.mouse_event(I.WM_RBUTTONDOWN, info) == ("mouse_down", False)
    assert I.mouse_event(I.WM_MBUTTONDOWN, info) == ("mouse_down", False)
    assert I.mouse_event(I.WM_XBUTTONDOWN, info) == ("mouse_down", False)
    assert I.mouse_event(I.WM_MOUSEWHEEL, info) == ("scroll", False)
    assert I.mouse_event(I.WM_MOUSEHWHEEL, info) == ("scroll", False)
    assert I.mouse_event(0x0202, info) is None  # button up: not part of the tap
    info.dwExtraInfo = OUR_TAG
    assert I.mouse_event(I.WM_MOUSEMOVE, info) == ("mouse_move", True)


def test_esc_keycode_is_windows_vk_escape():
    from openskydive.act.interrupt import ESC_KEYCODE, UserInputMonitor
    from openskydive.safety.killswitch import KillSwitch

    assert ESC_KEYCODE == 0x1B
    ks = KillSwitch()
    mon = UserInputMonitor(ks)
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.0)
    assert not ks.stopped
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=0.5)
    assert ks.stopped


def test_hooks_install_and_stop_cleanly():
    from openskydive.act.interrupt import UserInputMonitor
    from openskydive.safety.killswitch import KillSwitch

    mon = UserInputMonitor(KillSwitch()).start()
    try:
        assert mon.error is None
    finally:
        mon.stop()
    assert not mon._thread.is_alive()
