"""EQ settings per output device, and the graphic / parametric EQ models.

Every output device (DAC) has its own :class:`DeviceEq`: switching devices switches the EQ,
and a device that was never configured plays without EQ. All four modes produce an ordinary
:class:`~tidalapo.eq.model.EqPreset` (a biquad cascade + preamp), so they share the same
verified DSP path (libavfilter biquads inside libmpv) and can be saved as Equalizer APO text.

* ``parametric`` - free filters (peak, low/high shelf, low/high pass) edited on a graph
* ``graphic10``  - 10-band octave graphic EQ (constant-Q peaking bands, Q = sqrt(2))
* ``graphic31``  - 31-band 1/3-octave graphic EQ (ISO centres, Q = 4.32)
* ``preset``     - a preset from the library (imported Equalizer APO / Peace / AutoEq file)
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import BiquadFilter, EqModelError, EqPreset, FilterKind, WidthType

MODES = ("parametric", "graphic10", "graphic31", "preset")
MODE_LABELS = {"parametric": "Parametric", "graphic10": "10-band", "graphic31": "31-band", "preset": "Preset library"}

BANDS_10 = (31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
BANDS_31 = (20.0, 25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0, 200.0, 250.0, 315.0, 400.0, 500.0,
            630.0, 800.0, 1000.0, 1250.0, 1600.0, 2000.0, 2500.0, 3150.0, 4000.0, 5000.0, 6300.0, 8000.0,
            10000.0, 12500.0, 16000.0, 20000.0)
#: Constant-Q peaking filters one octave / one third of an octave wide.
Q_10 = math.sqrt(2.0)
Q_31 = 2.0 ** (1.0 / 6.0) / (2.0 ** (1.0 / 3.0) - 1.0)    # 4.318
GRAPHIC_RANGE_DB = 12.0

#: Parametric filter types offered in the editor -> (FilterKind, APO token).
PARAM_TYPES = {
    "PK": (FilterKind.PEAKING, "PK"),
    "LSC": (FilterKind.LOW_SHELF, "LSC"),
    "HSC": (FilterKind.HIGH_SHELF, "HSC"),
    "LPQ": (FilterKind.LOW_PASS, "LPQ"),
    "HPQ": (FilterKind.HIGH_PASS, "HPQ"),
}
PARAM_LABELS = {"PK": "Peak", "LSC": "Low shelf", "HSC": "High shelf", "LPQ": "Low pass", "HPQ": "High pass"}
GAIN_TYPES = {"PK", "LSC", "HSC"}


def band_label(freq: float) -> str:
    return f"{freq / 1000:g}k" if freq >= 1000 else f"{freq:g}"


@dataclass
class ParamFilter:
    type: str = "PK"          # key of PARAM_TYPES
    fc: float = 1000.0
    gain: float = 0.0
    q: float = 1.0
    on: bool = True

    def to_biquad(self) -> BiquadFilter:
        kind, token = PARAM_TYPES.get(self.type, PARAM_TYPES["PK"])
        return BiquadFilter(kind=kind, freq_hz=float(self.fc), gain_db=float(self.gain) if self.type in GAIN_TYPES
                            else 0.0, width=float(self.q), width_type=WidthType.Q, enabled=bool(self.on),
                            apo_type=token)

    @classmethod
    def from_dict(cls, d: dict) -> "ParamFilter":
        f = cls(type=str(d.get("type", "PK")), fc=float(d.get("fc", 1000.0)), gain=float(d.get("gain", 0.0)),
                q=float(d.get("q", 1.0)), on=bool(d.get("on", True)))
        if f.type not in PARAM_TYPES:
            f.type = "PK"
        f.fc = min(max(f.fc, 10.0), 24000.0)
        f.q = min(max(f.q, 0.1), 30.0)
        f.gain = min(max(f.gain, -30.0), 30.0)
        return f


def filters_from_preset(preset: EqPreset) -> tuple[list[ParamFilter], list[str]]:
    """Convert a library preset into editable parametric filters (Q form). Returns (filters, skipped notes)."""
    out, skipped = [], []
    token_for = {FilterKind.PEAKING: "PK", FilterKind.LOW_SHELF: "LSC", FilterKind.HIGH_SHELF: "HSC",
                 FilterKind.LOW_PASS: "LPQ", FilterKind.HIGH_PASS: "HPQ"}
    for f in preset.filters:
        token = token_for.get(f.kind)
        if token is None:
            skipped.append(f"{f.describe()} (type not editable here)")
            continue
        if f.width_type is WidthType.Q:
            q = f.width
        elif f.width_type is WidthType.BW_OCT:
            q = math.sqrt(2.0 ** f.width) / (2.0 ** f.width - 1.0)
        else:
            skipped.append(f"{f.describe()} (shelf slope - kept only in the preset library)")
            continue
        freq = f.design_freq_hz
        out.append(ParamFilter(token, round(freq, 2), round(f.gain_db, 2), round(q, 3), f.enabled))
    return out, skipped


@dataclass
class DeviceEq:
    enabled: bool = False
    mode: str = "parametric"
    preset: str | None = None                       # library preset name (mode "preset")
    parametric: list[dict] = field(default_factory=list)
    graphic10: list[float] = field(default_factory=lambda: [0.0] * len(BANDS_10))
    graphic31: list[float] = field(default_factory=lambda: [0.0] * len(BANDS_31))
    preamp: dict[str, float] = field(default_factory=dict)   # per mode (not used for "preset")

    @classmethod
    def from_dict(cls, d: dict | None) -> "DeviceEq":
        d = dict(d or {})
        eq = cls()
        eq.enabled = bool(d.get("enabled", False))
        eq.mode = d.get("mode") if d.get("mode") in MODES else "parametric"
        eq.preset = d.get("preset") or None
        eq.parametric = [asdict(ParamFilter.from_dict(x)) for x in d.get("parametric") or [] if isinstance(x, dict)]
        for name, n in (("graphic10", len(BANDS_10)), ("graphic31", len(BANDS_31))):
            vals = [float(v) for v in (d.get(name) or [])][:n]
            setattr(eq, name, [max(-GRAPHIC_RANGE_DB, min(GRAPHIC_RANGE_DB, v)) for v in vals] + [0.0] * (n - len(vals)))
        eq.preamp = {k: float(v) for k, v in (d.get("preamp") or {}).items() if k in MODES}
        return eq

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def param_filters(self) -> list[ParamFilter]:
        return [ParamFilter.from_dict(x) for x in self.parametric]

    def set_param_filters(self, filters: list[ParamFilter]) -> None:
        self.parametric = [asdict(f) for f in filters]

    def build(self, name: str, library_preset: EqPreset | None = None) -> EqPreset | None:
        """The EqPreset this device plays with in its current mode (None: nothing configured)."""
        pre = self.preamp.get(self.mode, 0.0)
        if self.mode == "preset":
            return library_preset
        if self.mode == "parametric":
            filters = []
            for f in self.param_filters():
                try:
                    filters.append(f.to_biquad())
                except EqModelError:
                    continue
            return EqPreset(name, pre, tuple(filters))
        bands, q, gains = ((BANDS_10, Q_10, self.graphic10) if self.mode == "graphic10"
                           else (BANDS_31, Q_31, self.graphic31))
        filters = [BiquadFilter(FilterKind.PEAKING, fc, g, q, WidthType.Q, apo_type="PK")
                   for fc, g in zip(bands, gains) if abs(g) >= 0.05]
        return EqPreset(name, pre, tuple(filters))
