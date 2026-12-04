"""Windows taskbar identity: shortcuts and the window share TidalAPO's AppUserModelID."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tidalapo import winshell

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows taskbar only")


def test_shortcut_gets_tidalapos_app_id(tmp_path):
    lnk = tmp_path / "TidalAPO.lnk"
    ps = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); "
          f"$s.TargetPath = '{sys.executable}'; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, timeout=60)
    assert winshell.read_shortcut_app_id(lnk) is None            # a plain shortcut: Windows guesses its group
    assert winshell.stamp_shortcut(lnk)
    assert winshell.read_shortcut_app_id(lnk) == winshell.APP_ID


def test_relaunch_command_starts_tidalapo_from_anywhere():
    cmd, icon = winshell.relaunch_command()
    assert "launch_tidalapo.pyw" in cmd and "pythonw" in cmd.lower()
    assert icon.endswith(",0") and os.path.exists(icon.rsplit(",", 1)[0])


def test_window_identity(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication([])
    if app.platformName() == "offscreen":
        pytest.skip("needs a real window handle")
    w = QWidget()
    w.show()
    try:
        assert winshell.set_window_identity(int(w.winId()))
    finally:
        w.close()


def test_taskbar_buttons_dispatch_clicks():
    import ctypes
    from ctypes import wintypes as wt

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QWidget

    from tidalapo.ui.taskbar import NEXT, PLAY, PREV, THBN_CLICKED, THUMBBUTTON, WM_COMMAND, TaskbarControls

    QApplication.instance() or QApplication([])
    assert ctypes.sizeof(THUMBBUTTON) == (552 if ctypes.sizeof(ctypes.c_void_p) == 8 else 540)
    got = []
    tb = TaskbarControls(QWidget(), lambda: got.append("prev"), lambda: got.append("play"), lambda: got.append("next"))
    for bid in (PREV, PLAY, NEXT):
        msg = wt.MSG()
        msg.message, msg.wParam = WM_COMMAND, (THBN_CLICKED << 16) | bid
        assert tb.native_event(ctypes.addressof(msg))
    other = wt.MSG()
    other.message = 0x0200                                   # a mouse move: not ours
    assert not tb.native_event(ctypes.addressof(other))
    assert got == ["prev", "play", "next"]
    tb.close()


def test_errors_without_a_console_go_to_the_log(tmp_path, monkeypatch, caplog):
    """pythonw / the .exe have no console: errors in Qt callbacks and hard crashes must still be recorded."""
    import faulthandler
    import logging
    import sys

    from tidalapo import app

    enabled = []
    monkeypatch.setattr(faulthandler, "enable", lambda f: enabled.append(f.name))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    app.record_crashes(tmp_path)
    try:
        assert enabled and enabled[0].endswith("crash.log")
        with caplog.at_level(logging.ERROR):
            try:
                raise ValueError("boom in a paint event")
            except ValueError:
                sys.excepthook(*sys.exc_info())
        assert "unhandled error" in caplog.text and "boom in a paint event" in caplog.text
    finally:
        if app._crash_file is not None:
            app._crash_file.close()
            app._crash_file = None
