"""Change the size of everything (Ctrl + / Ctrl - / Ctrl 0) while the app is running.

Qt reads its scale factor (QT_SCALE_FACTOR) once, at startup, and its public API can't change it later.
Qt's own ``QHighDpiScaling::setGlobalFactor`` can: it is exported from QtGui (but not part of the public
API). Open windows then need what Qt does when the system reports a DPI change -
``QWindowSystemInterface::handleWindowDevicePixelRatioChanged`` (draw at the new pixel ratio) and
``handleGeometryChange`` (re-read the window's size, which stays the same on screen, in the new logical
pixels, so the layout re-flows). Windows shown later (menus, dialogs) pick the new ratio up by themselves.

If any of these functions can't be found (another Qt build or platform), ``available()`` is False and the
app reopens at the new size instead (tidalapo/app.py ``relaunch_argv``).
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from pathlib import Path

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication, QWindow

log = logging.getLogger(__name__)

_MSVC = {
    "set": "?setGlobalFactor@QHighDpiScaling@@SAXN@Z",
    "factor": "?m_factor@QHighDpiScaling@@0NA",
    "dpr": "??$handleWindowDevicePixelRatioChanged@USynchronousDelivery@QWindowSystemInterface@@@"
           "QWindowSystemInterface@@SAXPEAVQWindow@@@Z",
    "geo": "??$handleGeometryChange@USynchronousDelivery@QWindowSystemInterface@@@"
           "QWindowSystemInterface@@SAXPEAVQWindow@@AEBVQRect@@@Z",
}
_ITANIUM = {                                    # macOS / Linux (clang, gcc)
    "set": "_ZN15QHighDpiScaling15setGlobalFactorEd",
    "factor": "_ZN15QHighDpiScaling8m_factorE",
    "dpr": "_ZN22QWindowSystemInterface35handleWindowDevicePixelRatioChangedINS_19SynchronousDeliveryEEEvP7QWindow",
    "geo": "_ZN22QWindowSystemInterface20handleGeometryChangeINS_19SynchronousDeliveryEEEvP7QWindowRK5QRect",
}


class _QRect(ctypes.Structure):                 # QRect's layout: x1, y1, x2, y2 (x2 = x + width - 1)
    _fields_ = [("x1", ctypes.c_int), ("y1", ctypes.c_int), ("x2", ctypes.c_int), ("y2", ctypes.c_int)]


_api: dict | None = None
_tried = False


def _qtgui_library() -> ctypes.CDLL | None:
    import PySide6

    base = Path(PySide6.__file__).resolve().parent
    if sys.platform == "win32":
        candidates = ["Qt6Gui.dll", str(base / "Qt6Gui.dll")]              # (already loaded: found by name)
    elif sys.platform == "darwin":
        candidates = [str(base / "Qt" / "lib" / "QtGui.framework" / "QtGui"),
                      str(base.parent / "QtGui.framework" / "QtGui"),
                      str(Path(sys.executable).resolve().parent.parent / "Frameworks" / "QtGui.framework" / "QtGui")]
    else:
        candidates = [str(base / "Qt" / "lib" / "libQt6Gui.so.6"), "libQt6Gui.so.6"]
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
        lib = _qtgui_library()
        if lib is None:
            return None
        names = _MSVC if sys.platform == "win32" else _ITANIUM
        set_factor = lib[names["set"]]
        set_factor.argtypes, set_factor.restype = [ctypes.c_double], None
        dpr = lib[names["dpr"]]
        dpr.argtypes, dpr.restype = [ctypes.c_void_p], None
        geo = lib[names["geo"]]
        geo.argtypes, geo.restype = [ctypes.c_void_p, ctypes.c_void_p], None
        factor = ctypes.c_double.in_dll(lib, names["factor"])
        _api = {"set": set_factor, "dpr": dpr, "geo": geo, "factor": factor}
    except (AttributeError, OSError, ValueError):
        log.debug("live zoom unavailable (the app reopens instead)", exc_info=True)
        _api = None
    return _api


def available() -> bool:
    return _load() is not None


def current() -> float:
    """The scale factor in use (QT_SCALE_FACTOR at startup, or the last apply())."""
    api = _load()
    if api is not None:
        return round(api["factor"].value, 2)
    try:
        return round(float(os.environ.get("QT_SCALE_FACTOR", "1")), 2)
    except ValueError:
        return 1.0


def _native_rect(window: QWindow, factor: float) -> _QRect:
    """The window's client area in native pixels (what the system reports to Qt)."""
    if sys.platform == "win32":
        import ctypes.wintypes as wt

        u = ctypes.windll.user32
        hwnd = int(window.winId())
        r, pt = wt.RECT(), wt.POINT(0, 0)
        if u.GetClientRect(hwnd, ctypes.byref(r)) and u.ClientToScreen(hwnd, ctypes.byref(pt)):
            return _QRect(pt.x, pt.y, pt.x + r.right - 1, pt.y + r.bottom - 1)
    g: QRect = window.geometry()                    # elsewhere native = logical x factor (points on macOS)
    x, y = round(g.x() * factor), round(g.y() * factor)
    return _QRect(x, y, x + round(g.width() * factor) - 1, y + round(g.height() * factor) - 1)


def apply(factor: float) -> bool:
    """Scale everything by *factor* now. Open windows keep their size on screen; their content re-flows."""
    api = _load()
    if api is None:
        return False
    import shiboken6

    old = api["factor"].value
    if abs(old - factor) < 1e-6:
        return True
    from PySide6.QtCore import Qt

    windows = [w for w in QGuiApplication.topLevelWindows()          # (a minimized window reports 0 x 0:
               if w.isVisible() and not w.windowStates() & Qt.WindowState.WindowMinimized]   # Qt updates it later)
    natives = [(w, _native_rect(w, old)) for w in windows]
    api["set"](float(factor))
    for w, rect in natives:
        ptr = shiboken6.getCppPointer(w)[0]
        api["dpr"](ptr)                             # draw at the new pixel ratio
        api["geo"](ptr, ctypes.addressof(rect))     # same size on screen = a new size in logical pixels
    os.environ["QT_SCALE_FACTOR"] = f"{factor:.2f}"  # (what a restart of this process would use)
    return True


def largest_fitting(min_size: tuple[int, int], screen_logical: tuple[int, int], now: float) -> float:
    """The largest factor at which a window of *min_size* (logical) still fits the screen."""
    w, h = screen_logical
    return now * min(w / max(1, min_size[0]), h / max(1, min_size[1]))
