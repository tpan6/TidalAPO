"""Per-user application directories. Never touches Equalizer APO's folders."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "TidalAPO"


def data_dir() -> Path:
    override = os.environ.get("TIDALAPO_DATA_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME.lower()
    base.mkdir(parents=True, exist_ok=True)
    return base


def presets_dir() -> Path:
    d = data_dir() / "presets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def logs_dir() -> Path:
    d = data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def settings_path() -> Path:
    return data_dir() / "settings.json"


def cache_dir() -> Path:
    """Disposable cache (cover art). Local, not roaming, on Windows."""
    override = os.environ.get("TIDALAPO_CACHE_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME / "cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / APP_NAME.lower()
    base.mkdir(parents=True, exist_ok=True)
    return base


def default_apo_config_dir() -> Path | None:
    """Where Equalizer APO usually keeps presets - only used as the import dialog's start folder."""
    if sys.platform != "win32":
        return None
    for env in ("ProgramW6432", "ProgramFiles"):
        root = os.environ.get(env)
        if root:
            candidate = Path(root) / "EqualizerAPO" / "config"
            if candidate.is_dir():
                return candidate
    return None
