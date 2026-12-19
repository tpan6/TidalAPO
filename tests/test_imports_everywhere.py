"""Every TidalAPO module imports on macOS and Linux too.

Windows-only parts of Python (ctypes.WINFUNCTYPE, ctypes.windll, ...) used at import time broke the whole app on
the Mac once: the main window imports the media-keys module. Here a child process removes them first and imports
every module, so CI catches it on Windows as well."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import ctypes, importlib, os, pkgutil, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
for name in ("WINFUNCTYPE", "windll", "oledll", "WinDLL", "OleDLL", "HRESULT", "WinError", "FormatError",
             "GetLastError", "get_last_error", "set_last_error"):
    if hasattr(ctypes, name):
        delattr(ctypes, name)
sys.modules["winreg"] = None          # (import winreg -> ImportError, as on macOS)
import tidalapo
failed = []
for m in pkgutil.walk_packages(tidalapo.__path__, "tidalapo."):
    if m.name.endswith("__main__") or m.name.startswith("tidalapo.probes.") or m.name.endswith("wasapi_probe"):
        continue                      # (entry points start the app; Windows hardware probes)
    try:
        importlib.import_module(m.name)
    except Exception as exc:
        failed.append(f"{m.name}: {type(exc).__name__}: {exc}")
print("\n".join(failed) or "ALL OK")
"""


def test_every_module_imports_without_windows_only_python():
    r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout.strip().endswith("ALL OK"), r.stdout
