"""Windows taskbar identity: one taskbar button for TidalAPO, with its own name and icon.

Started from a source checkout the process is ``pythonw.exe``, so without help Windows shows "Python" in
the taskbar menu, pins *Python* (losing the logo and the ``-m tidalapo`` arguments) and keeps a pinned
TidalAPO shortcut and the running window as two separate buttons. Fix, as Microsoft documents it:

* the process and its window get the AppUserModelID ``TidalAPO.Player``;
* the window also gets the relaunch command / name / icon, so "Pin to taskbar" pins TidalAPO itself;
* our shortcuts (``packaging/create_shortcuts.ps1``) carry the same AppUserModelID, so a pinned shortcut
  and the running window share one button.

Pure ctypes + COM (no extra packages). Every function is a no-op elsewhere than Windows and never raises:
this is cosmetic, it must not stop the player from starting.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import POINTER, byref, c_uint32, c_ushort, c_void_p, c_wchar_p
from pathlib import Path

log = logging.getLogger(__name__)

APP_ID = "TidalAPO.Player"
DISPLAY_NAME = "TidalAPO"
_APPUSERMODEL_FMTID = "9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"
PID_RELAUNCH_COMMAND, PID_RELAUNCH_ICON, PID_RELAUNCH_NAME, PID_ID = 2, 3, 4, 5
VT_LPWSTR = 31
IID_IPROPERTYSTORE = "886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"
CLSID_SHELLLINK = "00021401-0000-0000-c000-000000000046"
IID_ISHELLLINKW = "000214f9-0000-0000-c000-000000000046"
IID_IPERSISTFILE = "0000010b-0000-0000-c000-000000000046"
_PS_SETVALUE, _PS_COMMIT = 6, 7
_PF_LOAD, _PF_SAVE = 5, 6
_QI, _RELEASE = 0, 2


class GUID(ctypes.Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_ushort), ("Data3", c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def make_guid(text: str) -> GUID:
    import uuid

    b = uuid.UUID(text).bytes_le
    g = GUID()
    ctypes.memmove(byref(g), b, 16)
    return g


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_uint32)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("p1", c_void_p), ("p2", c_void_p)]


def _call(obj: c_void_p, index: int, argtypes: tuple, *args) -> int:
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *argtypes)(vtbl[index])(obj, *args) & 0xFFFFFFFF


def _release(obj: c_void_p) -> None:
    if obj and obj.value:
        _call(obj, _RELEASE, ())


def relaunch_command() -> tuple[str, str]:
    """(command line, icon resource) that start this TidalAPO again from anywhere."""
    if getattr(sys, "frozen", False):                       # the PyInstaller build
        exe = sys.executable
        return f'"{exe}"', f"{exe},0"
    repo = Path(__file__).resolve().parent.parent
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    launcher = repo / "packaging" / "launch_tidalapo.pyw"
    icon = repo / "packaging" / "tidalapo.ico"
    cmd = f'"{pythonw if pythonw.exists() else python}" "{launcher}"'
    return cmd, f"{icon},0" if icon.exists() else f"{pythonw},0"


def set_process_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # pragma: no cover - cosmetic only
        log.debug("SetCurrentProcessExplicitAppUserModelID failed", exc_info=True)


def _set_strings(store: c_void_p, values: dict[int, str]) -> bool:
    ok = True
    keep = []
    for pid, text in values.items():
        key = PROPERTYKEY(make_guid(_APPUSERMODEL_FMTID), pid)
        buf = c_wchar_p(text)
        keep.append(buf)
        pv = PROPVARIANT()
        pv.vt = VT_LPWSTR
        pv.p1 = ctypes.cast(buf, c_void_p)
        hr = _call(store, _PS_SETVALUE, (POINTER(PROPERTYKEY), POINTER(PROPVARIANT)), byref(key), byref(pv))
        ok = ok and hr == 0
    return ok and _call(store, _PS_COMMIT, ()) == 0


def set_window_identity(hwnd: int) -> bool:
    """Give a top-level window TidalAPO's taskbar identity (app id + what to pin). True on success."""
    if sys.platform != "win32" or not hwnd:
        return False
    store = c_void_p()
    try:
        shell32 = ctypes.windll.shell32
        shell32.SHGetPropertyStoreForWindow.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]
        if shell32.SHGetPropertyStoreForWindow(c_void_p(hwnd), byref(make_guid(IID_IPROPERTYSTORE)),
                                               byref(store)) & 0xFFFFFFFF:
            return False
        cmd, icon = relaunch_command()
        # the id last: Windows reads the relaunch properties when the id is set
        return _set_strings(store, {PID_RELAUNCH_COMMAND: cmd, PID_RELAUNCH_NAME: DISPLAY_NAME,
                                    PID_RELAUNCH_ICON: icon, PID_ID: APP_ID})
    except Exception:  # pragma: no cover - cosmetic only
        log.debug("could not set the window's taskbar identity", exc_info=True)
        return False
    finally:
        _release(store)


def stamp_shortcut(path: str | Path) -> bool:
    """Write TidalAPO's AppUserModelID into one of *our* .lnk shortcuts (so it groups with the window)."""
    if sys.platform != "win32":
        return False
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    link, pfile, store = c_void_p(), c_void_p(), c_void_p()
    try:
        ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        if ole32.CoCreateInstance(byref(make_guid(CLSID_SHELLLINK)), None, 1, byref(make_guid(IID_ISHELLLINKW)),
                                  byref(link)) & 0xFFFFFFFF:
            return False
        if _call(link, _QI, (POINTER(GUID), POINTER(c_void_p)), byref(make_guid(IID_IPERSISTFILE)), byref(pfile)):
            return False
        if _call(pfile, _PF_LOAD, (c_wchar_p, c_uint32), str(Path(path).resolve()), 2):   # STGM_READWRITE
            return False
        if _call(link, _QI, (POINTER(GUID), POINTER(c_void_p)), byref(make_guid(IID_IPROPERTYSTORE)), byref(store)):
            return False
        if not _set_strings(store, {PID_ID: APP_ID}):
            return False
        return _call(pfile, _PF_SAVE, (c_wchar_p, ctypes.c_int), None, 1) == 0
    except Exception:  # pragma: no cover
        log.debug("could not stamp %s", path, exc_info=True)
        return False
    finally:
        for o in (store, pfile, link):
            _release(o)


def read_shortcut_app_id(path: str | Path) -> str | None:
    """The AppUserModelID stored in a .lnk (for checks/tests), or None."""
    if sys.platform != "win32":
        return None
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    link, pfile, store = c_void_p(), c_void_p(), c_void_p()
    try:
        ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        ole32.CoCreateInstance(byref(make_guid(CLSID_SHELLLINK)), None, 1, byref(make_guid(IID_ISHELLLINKW)),
                               byref(link))
        _call(link, _QI, (POINTER(GUID), POINTER(c_void_p)), byref(make_guid(IID_IPERSISTFILE)), byref(pfile))
        if _call(pfile, _PF_LOAD, (c_wchar_p, c_uint32), str(Path(path).resolve()), 0):
            return None
        _call(link, _QI, (POINTER(GUID), POINTER(c_void_p)), byref(make_guid(IID_IPROPERTYSTORE)), byref(store))
        key = PROPERTYKEY(make_guid(_APPUSERMODEL_FMTID), PID_ID)
        pv = PROPVARIANT()
        if _call(store, 5, (POINTER(PROPERTYKEY), POINTER(PROPVARIANT)), byref(key), byref(pv)) == 0 \
                and pv.vt == VT_LPWSTR and pv.p1:
            value = ctypes.wstring_at(pv.p1)
            ctypes.windll.ole32.PropVariantClear(byref(pv))
            return value
        return None
    finally:
        for o in (store, pfile, link):
            _release(o)


if __name__ == "__main__":  # used by packaging/create_shortcuts.ps1: python -m tidalapo.winshell stamp <lnk>...
    if len(sys.argv) > 2 and sys.argv[1] == "stamp":
        bad = [p for p in sys.argv[2:] if not stamp_shortcut(p)]
        for p in sys.argv[2:]:
            print(("FAILED " if p in bad else "stamped ") + p)
        sys.exit(1 if bad else 0)
    print("usage: python -m tidalapo.winshell stamp <shortcut.lnk> ...")
    sys.exit(2)
