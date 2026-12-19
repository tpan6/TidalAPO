"""Animations at the screen's refresh rate.

Qt Widgets runs every animation (QPropertyAnimation / QVariantAnimation: the wheel-scroll glide, the queue
panel sliding, page fades) off one timer that ticks every 16 ms - 60 updates a second, which looks steppy on a
120-165 Hz screen. Its interval, ``QUnifiedTimer::setTimingInterval`` (exported from QtCore, not part of the
public API; PySide doesn't wrap QAnimationDriver either), is set to the frame time of the screen the window is
on instead. Where the functions can't be found, animations stay at 60 Hz.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from pathlib import Path

from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

_MSVC = {"instance": "?instance@QUnifiedTimer@@SAPEAV1@XZ", "set": "?setTimingInterval@QUnifiedTimer@@QEAAXH@Z"}
_ITANIUM = {"instance": "_ZN13QUnifiedTimer8instanceEv", "set": "_ZN13QUnifiedTimer17setTimingIntervalEi"}
MIN_HZ, MAX_HZ = 60.0, 240.0

_api: dict | None = None
_tried = False
hz = 60.0                    # the rate animations run at now (others pace themselves by it: frame_s())


def _loaded_libraries(fragment: str) -> list[str]:
    """Paths of the libraries this process has loaded whose path contains *fragment* - the QtCore PySide6 really
    uses, wherever it lives (a wheel, a Homebrew Python, the app bundle). macOS: dyld's image list; Linux: maps."""
    try:
        if sys.platform == "darwin":
            dyld = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            dyld._dyld_image_count.restype = ctypes.c_uint32
            dyld._dyld_get_image_name.argtypes, dyld._dyld_get_image_name.restype = [ctypes.c_uint32], ctypes.c_char_p
            names = (dyld._dyld_get_image_name(i) for i in range(dyld._dyld_image_count()))
            return [n.decode("utf-8", "replace") for n in names if n and fragment.encode() in n]
        if sys.platform.startswith("linux"):
            maps = Path("/proc/self/maps").read_text(errors="replace").splitlines()
            return sorted({ln.split(None, 5)[5] for ln in maps if fragment in ln and len(ln.split(None, 5)) == 6})
    except (OSError, AttributeError, ValueError):
        log.debug("loaded-library list unavailable", exc_info=True)
    return []


def _qtcore_library() -> ctypes.CDLL | None:
    import PySide6
    from PySide6 import QtCore  # noqa: F401  (loaded, so it's in the list)

    base = Path(PySide6.__file__).resolve().parent
    if sys.platform == "win32":
        candidates = ["Qt6Core.dll", str(base / "Qt6Core.dll")]               # (already loaded: found by name)
    elif sys.platform == "darwin":
        candidates = [*_loaded_libraries("QtCore.framework/"),
                      str(base / "Qt" / "lib" / "QtCore.framework" / "QtCore"),
                      str(Path(sys.executable).resolve().parent.parent / "Frameworks" / "QtCore.framework" / "QtCore")]
    else:
        candidates = [*_loaded_libraries("libQt6Core.so"), str(base / "Qt" / "lib" / "libQt6Core.so.6"),
                      "libQt6Core.so.6"]
    for c in candidates:
        try:
            if os.path.isabs(c) and not os.path.exists(c):
                continue
            return ctypes.CDLL(c)
        except OSError:
            continue
    return None


def _load() -> dict | None:
    global _api, _tried
    if _tried:
        return _api
    _tried = True
    try:
        lib = _qtcore_library()
        if lib is None:
            return None
        names = _MSVC if sys.platform == "win32" else _ITANIUM
        instance = lib[names["instance"]]
        instance.argtypes, instance.restype = [], ctypes.c_void_p
        set_interval = lib[names["set"]]
        set_interval.argtypes, set_interval.restype = [ctypes.c_void_p, ctypes.c_int], None
        _api = {"instance": instance, "set": set_interval}
    except (AttributeError, OSError, ValueError):
        log.debug("animation timing unavailable (animations stay at 60 Hz)", exc_info=True)
        _api = None
    return _api


def available() -> bool:
    return _load() is not None


def refresh_hz(screen: QScreen | None) -> float:
    rate = screen.refreshRate() if screen is not None else 0.0
    return min(MAX_HZ, max(MIN_HZ, rate or MIN_HZ))


def frame_ms(rate: float) -> int:
    """The timer interval for *rate* Hz: 165 -> 6 ms, 120 -> 8, 60 -> 16 (Qt's default)."""
    return max(4, int(1000.0 / rate))


def frame_s() -> float:
    """One frame at the current rate, in seconds."""
    return 1.0 / hz


def apply(rate: float) -> bool:
    """Run animations at *rate* Hz (call on the UI thread: Qt's animation timer is per thread)."""
    global hz
    api = _load()
    if api is None:
        return False
    timer = api["instance"]()
    if not timer:
        return False
    api["set"](timer, frame_ms(rate))
    hz = 1000.0 / frame_ms(rate)
    return True


def follow(window: QWidget) -> bool:
    """Run animations at the refresh rate of the screen *window* is on, now and whenever it moves screens."""
    handle = window.windowHandle()
    ok = apply(refresh_hz(window.screen()))
    if handle is not None and not getattr(window, "_follows_refresh", False):
        handle.screenChanged.connect(lambda screen: apply(refresh_hz(screen)))
        window._follows_refresh = True   # type: ignore[attr-defined]
    log.debug("animations at %.0f Hz", hz)
    return ok
