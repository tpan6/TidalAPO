"""Locate libmpv before importing python-mpv.

python-mpv (``mpv`` on PyPI) loads ``mpv-2.dll`` / ``libmpv-2.dll`` from
``%PATH%`` at import time on Windows. The portable build ships
``libmpv-2.dll`` next to the executable; for source checkouts
``packaging/fetch_libmpv.py`` places it in ``<repo>/libmpv/``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import ModuleType

_DLL_NAMES = ("libmpv-2.dll", "mpv-2.dll")


def candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("TIDALAPO_LIBMPV_DIR")
    if env:
        dirs.append(Path(env))
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
    repo_root = Path(__file__).resolve().parents[2]
    dirs.append(repo_root / "libmpv")
    return dirs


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


def import_mpv() -> ModuleType:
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
