"""Persisted, non-secret user settings (JSON in the app data dir)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from tidalapo.paths import settings_path

log = logging.getLogger(__name__)


RECENT_SEARCHES = 8
UI_SCALE_MIN, UI_SCALE_MAX, UI_SCALE_STEP = 0.7, 2.0, 0.1


@dataclass
class AppSettings:
    device: str = "auto"
    exclusive: bool = True
    allow_resampling: bool = False
    gapless: str = "no"
    volume: float = 100.0
    eq_enabled: bool = True
    eq_preset: str | None = None
    tidal_quality: str = "HI_RES_LOSSLESS"
    shuffle: bool = False
    repeat: str = "off"            # "off" | "all" | "one"
    queue_visible: bool = True
    #: EQ per output device: device name -> DeviceEq.to_dict() (see tidalapo.eq.device_eq).
    device_eq: dict = field(default_factory=dict)
    #: Latest searches, newest first (shown under the search field before you type).
    recent_searches: list = field(default_factory=list)
    #: Output mode per device, set by hand to match the DAC: "line" bypasses the EQ (absent = "phone").
    #: DACs like the FiiO K11 don't tell the computer whether phone out or line out is selected.
    output_mode: dict = field(default_factory=dict)
    #: The EQ also for the rest of Windows, through Equalizer APO (see tidalapo/eq/system_eq.py).
    system_eq: bool = False
    #: Loudness matching: every song at the same loudness (LUFS, as heard through the EQ). Off: as mastered.
    loudness_match: bool = False
    loudness_target: float = -18.0
    #: Size of everything (Ctrl + / Ctrl - / Ctrl 0): Qt's scale factor, applied when the app starts.
    ui_scale: float = 1.0
    #: Window size and position (QWidget.saveGeometry, base64).
    window_geometry: str = ""
    #: What was playing when the app closed: {"queue": PlayQueue.snapshot(), "position": seconds}.
    last_session: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> "AppSettings":
        p = path or settings_path()
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except Exception as exc:
            log.warning("ignoring unreadable settings file (%s)", type(exc).__name__)
            return cls()
        known = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in raw.items() if k in known})
        if s.gapless not in ("no", "weak"):
            s.gapless = "no"  # never allow gapless=yes (it would hold the first track's rate)
        s.volume = min(100.0, max(0.0, float(s.volume)))
        try:
            s.loudness_target = min(-10.0, max(-30.0, float(s.loudness_target)))
        except (TypeError, ValueError):
            s.loudness_target = -18.0
        s.loudness_match = bool(s.loudness_match)
        if s.repeat not in ("off", "all", "one"):
            s.repeat = "off"
        if not isinstance(s.device_eq, dict):
            s.device_eq = {}
        try:
            s.ui_scale = min(UI_SCALE_MAX, max(UI_SCALE_MIN, round(float(s.ui_scale), 2)))
        except (TypeError, ValueError):
            s.ui_scale = 1.0
        if not isinstance(s.window_geometry, str):
            s.window_geometry = ""
        if not isinstance(s.output_mode, dict):
            s.output_mode = {}
        s.output_mode = {k: "line" for k, v in s.output_mode.items() if isinstance(k, str) and v == "line"}
        if not isinstance(s.last_session, dict):
            s.last_session = {}
        if not isinstance(s.recent_searches, list):
            s.recent_searches = []
        s.recent_searches = [q for q in s.recent_searches if isinstance(q, str) and q.strip()][:RECENT_SEARCHES]
        return s

    def save(self, path: Path | None = None) -> None:
        p = path or settings_path()
        fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=p.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(self), fh, indent=2)
        os.replace(tmp, p)
