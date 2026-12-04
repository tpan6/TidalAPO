"""Media controls on the app's taskbar / Dock icon.

* Windows: previous / play-pause / next buttons under the taskbar thumbnail (what you see hovering the
  TidalAPO button), through ITaskbarList3::ThumbBarAddButtons. Qt 6 dropped QtWinExtras, so this is plain
  ctypes + COM, like tidalapo/winshell.py.
* macOS: the same three commands in the Dock icon's menu (right-click / long-press the icon).

Everything here is cosmetic: failures are logged at debug level and never stop the player.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Callable

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMenu, QWidget

from . import icons

log = logging.getLogger(__name__)

WM_COMMAND = 0x0111
THBN_CLICKED = 0x1800
THB_ICON, THB_TOOLTIP, THB_FLAGS = 0x2, 0x4, 0x8
CLSID_TASKBARLIST = "56fdf344-fd6d-11d0-958a-006097c9a090"
IID_ITASKBARLIST3 = "ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf"
_HRINIT, _ADD_BUTTONS, _UPDATE_BUTTONS = 3, 15, 16
PREV, PLAY, NEXT = 1, 2, 3


class THUMBBUTTON(ctypes.Structure):
    _fields_ = [("dwMask", ctypes.c_uint32), ("iId", ctypes.c_uint), ("iBitmap", ctypes.c_uint),
                ("hIcon", ctypes.c_void_p), ("szTip", ctypes.c_wchar * 260), ("dwFlags", ctypes.c_uint32)]


class TaskbarControls(QObject):
    """Previous / play-pause / next on the taskbar thumbnail (Windows) or the Dock menu (macOS)."""

    def __init__(self, window: QWidget, previous: Callable[[], None], play_pause: Callable[[], None],
                 next_: Callable[[], None]) -> None:
        super().__init__(window)
        self.window = window
        self._actions = {PREV: previous, PLAY: play_pause, NEXT: next_}
        self.playing = False
        self.added = False
        self._tb = ctypes.c_void_p()
        self._icons: dict[str, int] = {}
        self._created_msg = 0
        self._dock: QMenu | None = None
        if sys.platform == "win32":
            try:
                self._created_msg = ctypes.windll.user32.RegisterWindowMessageW("TaskbarButtonCreated")
            except Exception:  # pragma: no cover
                log.debug("RegisterWindowMessage failed", exc_info=True)
        elif sys.platform == "darwin":  # pragma: no cover - macOS only
            self._dock = QMenu()
            self._dock_play = self._dock.addAction("Play", play_pause)
            self._dock.addAction("Next", next_)
            self._dock.addAction("Previous", previous)
            setter = getattr(self._dock, "setAsDockMenu", None)
            if setter is not None:
                setter()

    # ------------------------------------------------------------------ Windows
    def _icon(self, name: str) -> int:
        if name not in self._icons:
            img = icons.pixmap(name, "#ffffff", 32, dpr=1.0).toImage()
            self._icons[name] = int(img.toHICON())
        return self._icons[name]

    def _buttons(self) -> "ctypes.Array[THUMBBUTTON]":
        arr = (THUMBBUTTON * 3)()
        for b, (bid, icon, tip) in zip(arr, ((PREV, "prev", "Previous"),
                                             (PLAY, "pause" if self.playing else "play",
                                              "Pause" if self.playing else "Play"),
                                             (NEXT, "next", "Next"))):
            b.dwMask = THB_ICON | THB_TOOLTIP | THB_FLAGS
            b.iId = bid
            b.hIcon = self._icon(icon)
            b.szTip = tip
            b.dwFlags = 0                    # THBF_ENABLED
        return arr

    def _taskbar(self) -> ctypes.c_void_p | None:
        if self._tb.value:
            return self._tb
        from tidalapo.winshell import GUID, _call, make_guid

        ole32 = ctypes.windll.ole32
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint32,
                                           ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        hr = ole32.CoCreateInstance(ctypes.byref(make_guid(CLSID_TASKBARLIST)), None, 1,
                                    ctypes.byref(make_guid(IID_ITASKBARLIST3)), ctypes.byref(self._tb)) & 0xFFFFFFFF
        if hr or _call(self._tb, _HRINIT, ()):
            log.debug("ITaskbarList3 unavailable (0x%08x)", hr)
            self._tb = ctypes.c_void_p()
            return None
        return self._tb

    def add_buttons(self) -> bool:
        """Put the three buttons on the taskbar thumbnail (after Windows created the taskbar button)."""
        if sys.platform != "win32":
            return False
        try:
            from tidalapo.winshell import _call

            tb = self._taskbar()
            if tb is None:
                return False
            hr = _call(tb, _ADD_BUTTONS, (ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(THUMBBUTTON)),
                       ctypes.c_void_p(int(self.window.winId())), 3, self._buttons())
            self.added = hr == 0
            if not self.added:
                log.debug("ThumbBarAddButtons failed: 0x%08x", hr)
            return self.added
        except Exception:  # pragma: no cover
            log.debug("could not add taskbar buttons", exc_info=True)
            return False

    def set_playing(self, playing: bool) -> None:
        """Show pause while playing, play otherwise."""
        playing = bool(playing)
        if playing == self.playing:
            return
        self.playing = playing
        if self._dock is not None:  # pragma: no cover - macOS
            self._dock_play.setText("Pause" if playing else "Play")
        if sys.platform == "win32" and self.added:
            try:
                from tidalapo.winshell import _call

                _call(self._tb, _UPDATE_BUTTONS, (ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(THUMBBUTTON)),
                      ctypes.c_void_p(int(self.window.winId())), 3, self._buttons())
            except Exception:  # pragma: no cover
                log.debug("could not update taskbar buttons", exc_info=True)

    def native_event(self, message: int) -> bool:
        """Feed every Windows message of the main window here (cheap). True: handled (a button click)."""
        msg = ctypes.c_uint.from_address(message + ctypes.sizeof(ctypes.c_void_p)).value   # MSG.message
        if msg == self._created_msg and self._created_msg:
            self.add_buttons()             # (again after Explorer restarts or the button is recreated)
            return False
        if msg == WM_COMMAND:
            wparam = ctypes.c_size_t.from_address(message + 2 * ctypes.sizeof(ctypes.c_void_p)).value
            if (wparam >> 16) & 0xFFFF == THBN_CLICKED:
                fn = self._actions.get(wparam & 0xFFFF)
                if fn is not None:
                    fn()
                    return True
        return False

    def close(self) -> None:
        for h in self._icons.values():
            try:
                ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(h))
            except Exception:  # pragma: no cover
                pass
        self._icons.clear()
        if self._tb.value:
            from tidalapo.winshell import _release

            _release(self._tb)
            self._tb = ctypes.c_void_p()
