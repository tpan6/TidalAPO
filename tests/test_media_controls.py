"""Media keys and the system's media controls (tidalapo/ui/media_controls.py).

The real Windows session is checked by hand (it would show up in Windows' media pop-up); here: the COM
event handler Windows calls, the focused-window fallback, and what the main window tells the controls.
"""

import ctypes
import os
import sys
from ctypes import POINTER, byref, c_int, c_void_p

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from tidalapo.ui import media_controls as mc  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, n=20):
    for _ in range(n):
        app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="COM (Windows)")
def test_button_handler_is_a_working_com_delegate():
    """Windows calls QueryInterface, then Invoke(sender, args) with args.get_Button: our object answers both."""
    from tidalapo.winshell import GUID, make_guid

    got = []
    h = mc._ButtonHandler(got.append)
    vtbl = ctypes.cast(h.pointer, POINTER(POINTER(c_void_p)))[0]
    qi = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(GUID), POINTER(c_void_p))(vtbl[0])
    out = c_void_p()
    assert qi(h.pointer, byref(make_guid(mc.IID_HANDLER)), byref(out)) == 0 and out.value == h.pointer.value
    assert qi(h.pointer, byref(make_guid(mc.IID_IAGILE)), byref(out)) == 0
    assert qi(h.pointer, byref(make_guid(mc.IID_SMTC)), byref(out)) & 0xFFFFFFFF == mc.E_NOINTERFACE

    # a fake ButtonPressedEventArgs whose get_Button (slot 6) reports a button
    current = {"button": 6}
    getter = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(c_int))(
        lambda _this, p: (p.__setitem__(0, current["button"]), 0)[1])
    slots = (c_void_p * 7)(*([None] * 6), ctypes.cast(getter, c_void_p))
    args = ctypes.pointer(ctypes.cast(slots, c_void_p))
    invoke = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, c_void_p, c_void_p)(vtbl[3])
    for button in (6, 7, 0, 1, 2, 5):                   # next, previous, play, pause, stop, rewind (unused)
        current["button"] = button
        assert invoke(h.pointer, None, ctypes.cast(args, c_void_p)) == 0
    assert got == ["next", "previous", "play", "pause", "stop"]


def test_media_keys_while_focused_when_the_system_controls_are_unavailable(app, monkeypatch):
    calls = []
    w = QWidget()
    w.show()
    pump(app)
    controls = mc.MediaControls(w, {k: (lambda k=k: calls.append(k)) for k in
                                    ("play", "pause", "toggle", "stop", "next", "previous")})
    monkeypatch.setattr(controls, "_attach_windows", lambda: (_ for _ in ()).throw(OSError("no SMTC")))
    monkeypatch.setattr(controls, "_attach_mac", lambda: (_ for _ in ()).throw(OSError("no PyObjC")))
    assert controls.attach() is False and controls._shortcuts
    for key in (Qt.Key.Key_MediaTogglePlayPause, Qt.Key.Key_MediaNext, Qt.Key.Key_MediaPrevious):
        for sc in controls._shortcuts:                  # (what the key press triggers in the focused window)
            if sc.key().matches(key) == sc.key().SequenceMatch.ExactMatch:
                sc.activated.emit()
    assert calls == ["toggle", "next", "previous"]
    controls.pressed.emit("pause")                      # (Windows' handler path: queued to the GUI thread)
    pump(app)
    assert calls[-1] == "pause"
    controls.set_state("playing")                       # not attached: remembered, no error
    controls.set_track("Song", "Artist")
    assert controls._state == "playing" and controls._track[0] == "Song"
    controls.close()
    w.close()
