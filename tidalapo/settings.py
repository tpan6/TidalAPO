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
        if s.repeat not in ("off", "all", "one"):
            s.repeat = "off"
        if not isinstance(s.device_eq, dict):
            s.device_eq = {}
        return s

    def save(self, path: Path | None = None) -> None:
        p = path or settings_path()
        fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=p.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(self), fh, indent=2)
        os.replace(tmp, p)
