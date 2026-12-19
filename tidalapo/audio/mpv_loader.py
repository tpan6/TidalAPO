"""Locate libmpv before importing python-mpv.

python-mpv (``mpv`` on PyPI) loads ``mpv-2.dll`` / ``libmpv-2.dll`` from
``%PATH%`` at import time on Windows. The portable build ships
``libmpv-2.dll`` next to the executable; for source checkouts
``packaging/fetch_libmpv.py`` places it in ``<repo>/libmpv/``.
"""

from __future__ import annotations

import locale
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
        # libmpv only starts with the "C" number format (else mpv_create returns nothing and python-mpv crashes on
        # it). python-mpv sets that when imported, but Qt's QApplication switches to the system's locale on macOS
        # and Linux (Qt formats numbers with QLocale, so "C" here changes nothing on screen).
        locale.setlocale(locale.LC_NUMERIC, "C")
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


#: FFmpeg's DASH reader - TIDAL's hi-res (and many lossless) streams reach mpv as .mpd manifests - calls libxml2's
#: xmlCleanupParser() after every manifest it reads, which frees libxml2's global locks. A second player in this
#: process reading a manifest at that moment then crashes the whole app (an access violation in mpv's "opener"
#: thread: the playing song and the background loudness measuring opening songs together; two players opening
#: manifests side by side crash within seconds). So players here open manifests one at a time: _DASH_OPEN is held
#: from loadfile until that player has finished opening the file (file-loaded, or end-file if it failed) - at most
#: OPEN_HOLD_S (the manifest is a local file, read in milliseconds). Other streams don't touch libxml2: no wait.
OPEN_HOLD_S = 5.0
_DASH_OPEN = threading.Lock()


def is_dash(url: str) -> bool:
    return str(url).split("?", 1)[0].lower().endswith(".mpd")


class StreamOpener:
    """``loadfile`` for one player: a DASH manifest only while no other player in this process is opening one."""

    def __init__(self, mpv_module: Any, player: Any) -> None:
        ids = mpv_module.MpvEventID
        self._start, self._loaded, self._end = ids.START_FILE, ids.FILE_LOADED, ids.END_FILE
        self._player = player
        self._loading = threading.Lock()   # (one load at a time for this player)
        self._state = threading.Lock()
        self._held = False                 # this player holds _DASH_OPEN
        self._waiting = 0                  # loadfiles whose start-file hasn't come yet
        self._dash = False                 # the latest one is a manifest
        self._gen = 0                      # (a newer hold or a release makes older timers void)
        # Registered once for the player's life: python-mpv walks its callback list without copying it, so adding or
        # removing callbacks while events are delivered could make it skip the engine's own callback.
        player.register_event_callback(self._on_event)

    @property
    def holding(self) -> bool:
        return self._held

    def load(self, url: str, *args: Any) -> None:
        dash = is_dash(url)
        with self._loading:
            with self._state:
                take = dash and not self._held
            if take and not _DASH_OPEN.acquire(timeout=OPEN_HOLD_S + 1):   # (holders let go within OPEN_HOLD_S)
                raise RuntimeError("another player is still opening a stream")
            with self._state:
                self._held = self._held or take
                self._waiting += 1              # (counted before loadfile: the previous file finishing opening
                self._dash = dash               #  now doesn't let go of a hold this load still needs)
                if self._held:
                    self._arm()
            try:
                self._player.command("loadfile", url, *args)
            except Exception:
                with self._state:
                    self._waiting = max(0, self._waiting - 1)
                    done = self._waiting == 0 and self._let_go()
                if done:
                    _DASH_OPEN.release()
                raise

    def release(self) -> None:
        """Let other players open manifests (the player was terminated: nothing of it is opening any more)."""
        with self._state:
            done = self._let_go()
        if done:
            _DASH_OPEN.release()

    def _let_go(self) -> bool:                  # (with _state held)
        if not self._held:
            return False
        self._held = False
        self._gen += 1
        return True

    def _arm(self) -> None:                     # (with _state held)
        self._gen += 1
        timer = threading.Timer(OPEN_HOLD_S, self._expire, (self._gen,))
        timer.daemon = True
        timer.start()

    def _expire(self, gen: int) -> None:
        with self._state:
            done = gen == self._gen and self._let_go()
        if done:
            _DASH_OPEN.release()

    def _on_event(self, event: Any) -> None:
        try:
            eid = event.event_id.value
        except Exception:
            return
        if eid not in (self._start, self._loaded, self._end):
            return
        with self._state:
            if eid == self._start:              # (the file before it - if any - has finished opening by now)
                self._waiting = max(0, self._waiting - 1)
                finished = self._waiting == 0 and not self._dash
            else:                               # (the end of a file replaced by a newer load doesn't count)
                finished = self._waiting == 0
            done = finished and self._let_go()
        if done:
            _DASH_OPEN.release()
