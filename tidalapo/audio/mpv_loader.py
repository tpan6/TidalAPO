"""Locate libmpv before importing python-mpv.

python-mpv (``mpv`` on PyPI) loads ``mpv-2.dll`` / ``libmpv-2.dll`` from
``%PATH%`` at import time on Windows. The portable build ships
``libmpv-2.dll`` next to the executable; for source checkouts
``packaging/fetch_libmpv.py`` places it in ``<repo>/libmpv/``.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

_DLL_NAMES = ("libmpv-2.dll", "mpv-2.dll")
_DYLIB_NAMES = ("libmpv.2.dylib", "libmpv.dylib")


def candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("TIDALAPO_LIBMPV_DIR")
    if env:
        dirs.append(Path(env))
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs.append(exe_dir)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
        if sys.platform == "darwin":       # TidalAPO.app/Contents/MacOS -> ../Frameworks, ../Resources
            dirs += [exe_dir.parent / "Frameworks", exe_dir.parent / "Resources"]
    repo_root = Path(__file__).resolve().parents[2]
    dirs.append(repo_root / "libmpv")
    if sys.platform == "darwin":            # Homebrew (Apple Silicon, then Intel)
        dirs += [Path("/opt/homebrew/lib"), Path("/usr/local/lib")]
    return dirs


def find_macos_libmpv() -> Path | None:
    for d in candidate_dirs():
        for name in _DYLIB_NAMES:
            if (d / name).is_file():
                return d / name
    return None


def prepare_search_path() -> Path | None:
    if os.name != "nt":
        return None
    for d in candidate_dirs():
        if any((d / n).is_file() for n in _DLL_NAMES):
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(str(d))
            except (AttributeError, OSError):
                pass
            return d
    return None


def _vulkan_loader_available(dll_dir: Path) -> bool:
    if (dll_dir / "vulkan-1.dll").is_file():
        return True
    try:
        import ctypes  # noqa: PLC0415

        ctypes.WinDLL("vulkan-1.dll")
        return True
    except OSError:
        return False


def _import_mpv_macos() -> ModuleType:
    """python-mpv looks libmpv up with ctypes.util.find_library("mpv"), which does not search
    Homebrew's lib folder or an app bundle - point it at the dylib we found."""
    import ctypes.util  # noqa: PLC0415

    lib = find_macos_libmpv()
    original = ctypes.util.find_library
    if lib is not None:
        ctypes.util.find_library = lambda name: str(lib) if name == "mpv" else original(name)
    try:
        import mpv  # noqa: PLC0415
    except OSError as exc:
        raise RuntimeError("libmpv could not be loaded. Install it with Homebrew ('brew install mpv') or use the "
                           f"TidalAPO.app build, which bundles it. ({exc})") from exc
    finally:
        ctypes.util.find_library = original
    if lib is not None:
        mpv._tidalapo_dll_dir = str(lib.parent)  # type: ignore[attr-defined]
    return mpv


def import_mpv() -> ModuleType:
    if sys.platform == "darwin":
        return _import_mpv_macos()
    found = prepare_search_path()
    try:
        import mpv  # noqa: PLC0415
    except OSError as exc:
        if os.name == "nt" and found is not None and not _vulkan_loader_available(found):
            raise RuntimeError(
                "libmpv-2.dll was found but Windows could not load it because the Vulkan loader "
                "(vulkan-1.dll) is missing. The portable build ships it next to libmpv-2.dll; for a source "
                "checkout run 'python packaging/fetch_libmpv.py', or install/update your GPU driver."
            ) from exc
        hint = ("libmpv could not be loaded. Run 'python packaging/fetch_libmpv.py' or place libmpv-2.dll "
                "(and vulkan-1.dll) next to the executable / in the folder named by TIDALAPO_LIBMPV_DIR.")
        raise RuntimeError(f"{hint} ({exc})") from exc
    if found:
        mpv._tidalapo_dll_dir = str(found)  # type: ignore[attr-defined]
    return mpv


#: mpv's built-in Lua scripts (on-screen controller, stats, console, menus...). An audio-only
#: player needs none of them; disabling them also avoids running LuaJIT at all. Option names
#: differ between mpv versions, so names unknown to the loaded libmpv are skipped.
BUILTIN_SCRIPTS_OFF = {
    "osc": "no",
    "load-stats-overlay": "no",
    "load-console": "no",
    "load-osd-console": "no",
    "load-auto-profiles": "no",
    "load-select": "no",
    "load-commands": "no",
    "load-context-menu": "no",
    "load-positioning": "no",
    "input-media-keys": "no",
}
_CREATE_LOCK = threading.Lock()


def create_player(mpv_module: Any, **options: Any) -> Any:
    """``mpv.MPV(**options)`` with the built-in scripts disabled, version-tolerantly.

    python-mpv applies keyword options one by one before ``mpv_initialize`` and raises
    ``AttributeError`` for an option the loaded libmpv does not know. For the optional
    names above only, that error is ignored (by wrapping python-mpv 1.0.8's module-level
    ``_mpv_set_option_string`` for the duration of the constructor).
    """
    optional = set(BUILTIN_SCRIPTS_OFF)
    merged = {k.replace("-", "_"): v for k, v in BUILTIN_SCRIPTS_OFF.items()}
    merged.update(options)
    with _CREATE_LOCK:
        original = mpv_module._mpv_set_option_string

        def tolerant(handle, name, value):
            try:
                return original(handle, name, value)
            except AttributeError:
                if name.decode("utf-8", "replace") in optional:
                    return 0
                raise

        mpv_module._mpv_set_option_string = tolerant
        try:
            return mpv_module.MPV(**merged)
        finally:
            mpv_module._mpv_set_option_string = original
