"""Start TidalAPO when you sign in (minimized, so no window pops up).

* Windows: a value in HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run - the per-user list Windows starts
  at sign-in (also shown, and switchable, in Task Manager > Startup apps).
* macOS: a launch agent, ~/Library/LaunchAgents/com.tidalapo.player.plist (RunAtLoad).
* Linux: ~/.config/autostart/tidalapo.desktop.

Only the current user's own start-up list is changed; nothing needs administrator rights.
"""

from __future__ import annotations

import logging
import os
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

NAME = "TidalAPO"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
MAC_LABEL = "com.tidalapo.player"
MINIMIZED = "--minimized"


def command() -> list[str]:
    """The command that starts this TidalAPO minimized (frozen app or source checkout)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, MINIMIZED]
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = pythonw if sys.platform == "win32" and pythonw.exists() else python
    launcher = Path(__file__).resolve().parent.parent / "packaging" / "launch_tidalapo.pyw"
    return [str(exe), str(launcher), MINIMIZED]


def _mac_plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_LABEL}.plist"


def _linux_desktop() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "autostart" / "tidalapo.desktop"


def is_enabled() -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, NAME)
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return _mac_plist().is_file()
    return _linux_desktop().is_file()


def disabled_by_windows() -> bool:
    """Turned off in Task Manager > Startup apps (Windows keeps our entry but skips it)."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            data = winreg.QueryValueEx(k, NAME)[0]
        return bool(data) and data[0] % 2 == 1          # 2 = on, 3 = off
    except OSError:
        return False


def set_enabled(on: bool) -> None:
    """Add or remove TidalAPO from the start-up list. Raises OSError if that isn't possible."""
    cmd = command()
    if sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
            else:
                try:
                    winreg.DeleteValue(k, NAME)
                except FileNotFoundError:
                    pass
        return
    if sys.platform == "darwin":
        p = _mac_plist()
        if on:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(plistlib.dumps({"Label": MAC_LABEL, "ProgramArguments": cmd, "RunAtLoad": True,
                                          "ProcessType": "Interactive"}))
        elif p.exists():
            p.unlink()
        return
    p = _linux_desktop()
    if on:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nType=Application\nName=TidalAPO\n"
                     f"Exec={shlex.join(cmd)}\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")
    elif p.exists():
        p.unlink()


def refresh() -> None:
    """If it is on, point it at this copy of TidalAPO (the folder or Python may have moved since)."""
    try:
        if is_enabled():
            set_enabled(True)
    except OSError:
        log.debug("could not refresh the start-up entry", exc_info=True)
