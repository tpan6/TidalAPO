"""EQ settings per output device, and the graphic / parametric EQ models.

Every output device (DAC) has its own :class:`DeviceEq`: switching devices switches the EQ,
and a device that was never configured plays without EQ. All four modes produce an ordinary
:class:`~tidalapo.eq.model.EqPreset` (a biquad cascade + preamp), so they share the same
verified DSP path (libavfilter biquads inside libmpv) and can be saved as Equalizer APO text.

* ``parametric`` - free filters of every Equalizer APO biquad type, edited on a graph
* ``graphic10``  - 10-band octave graphic EQ (constant-Q peaking bands, Q = sqrt(2))
* ``graphic31``  - 31-band 1/3-octave graphic EQ (ISO centres, Q = 4.32)
* ``preset``     - a preset from the library (imported Equalizer APO / Peace / AutoEq file)
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import SHELF_KINDS, BiquadFilter, EqModelError, EqPreset, FilterKind, WidthType, shelf_alpha_radicand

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

#: Every Equalizer APO biquad filter type, keyed by its APO token (as written in a config file).
PARAM_TYPES: dict[str, FilterKind] = {
    "PK": FilterKind.PEAKING,      # Fc, Gain, Q
    "LSC": FilterKind.LOW_SHELF,   # Fc (centre), Gain, Q
    "HSC": FilterKind.HIGH_SHELF,
    "LS": FilterKind.LOW_SHELF,    # "LS 12dB": Fc (corner), Gain, slope in dB per octave
    "HS": FilterKind.HIGH_SHELF,
    "LPQ": FilterKind.LOW_PASS,    # Fc, Q
    "HPQ": FilterKind.HIGH_PASS,
    "LP": FilterKind.LOW_PASS,     # Fc (Butterworth: Q 0.7071)
    "HP": FilterKind.HIGH_PASS,
    "BP": FilterKind.BAND_PASS,    # Fc, Q
    "NO": FilterKind.NOTCH,        # Fc, Q
    "AP": FilterKind.ALL_PASS,     # Fc, Q (changes phase only)
}
PARAM_LABELS = {
    "PK": "Peak (PK)",
    "LSC": "Low shelf (LSC)",
    "HSC": "High shelf (HSC)",
    "LS": "Low shelf, slope (LS)",
    "HS": "High shelf, slope (HS)",
    "LPQ": "Low pass (LPQ)",
    "HPQ": "High pass (HPQ)",
    "LP": "Low pass, Butterworth (LP)",
    "HP": "High pass, Butterworth (HP)",
    "BP": "Band pass (BP)",
    "NO": "Notch (NO)",
    "AP": "All pass (AP)",
}
PARAM_HELP = {
    "PK": "Boosts or cuts a band around the frequency",
    "LSC": "Boosts or cuts everything below the frequency (centre of the slope); Q sets the steepness",
    "HSC": "Boosts or cuts everything above the frequency (centre of the slope); Q sets the steepness",
    "LS": "Low shelf with a fixed slope in dB per octave (6 or 12 like Equalizer APO); the frequency is the corner",
    "HS": "High shelf with a fixed slope in dB per octave (6 or 12 like Equalizer APO); the frequency is the corner",
    "LPQ": "Removes highs above the frequency; Q shapes the knee",
    "HPQ": "Removes lows below the frequency; Q shapes the knee",
    "LP": "Removes highs above the frequency (12 dB/oct Butterworth)",
    "HP": "Removes lows below the frequency (12 dB/oct Butterworth)",
    "BP": "Keeps only a band around the frequency",
    "NO": "Removes a narrow band around the frequency",
    "AP": "Leaves every level unchanged and shifts the phase around the frequency",
}
GAIN_TYPES = {"PK", "LSC", "HSC", "LS", "HS"}
SLOPE_TYPES = {"LS", "HS"}               # width is a slope in dB per octave
FIXED_Q_TYPES = {"LP", "HP"}             # width is fixed (Butterworth)
BUTTERWORTH_Q = 1.0 / math.sqrt(2.0)
Q_MIN, Q_MAX = 0.1, 100.0
SLOPE_MIN, SLOPE_MAX = 0.5, 12.0         # dB/oct; 12 dB (S = 1) is the steepest that is valid for any gain


def band_label(freq: float) -> str:
    return f"{freq / 1000:g}k" if freq >= 1000 else f"{freq:g}"


@dataclass
class ParamFilter:
    type: str = "PK"          # key of PARAM_TYPES (the Equalizer APO token)
    fc: float = 1000.0
    gain: float = 0.0
    q: float = 1.0
    on: bool = True
    slope: float = 12.0       # dB per octave, for the LS / HS (slope) shelves

    @property
    def width(self) -> float:
        """What the graph's scroll / pinch changes: the slope for LS/HS, else Q."""
        return self.slope if self.type in SLOPE_TYPES else self.q

    def set_width(self, value: float) -> None:
        if self.type in SLOPE_TYPES:
            self.slope = min(max(float(value), SLOPE_MIN), SLOPE_MAX)
        elif self.type not in FIXED_Q_TYPES:
            self.q = min(max(float(value), Q_MIN), Q_MAX)

    def to_biquad(self) -> BiquadFilter:
        kind = PARAM_TYPES.get(self.type, FilterKind.PEAKING)
        gain = float(self.gain) if self.type in GAIN_TYPES else 0.0
        if self.type in SLOPE_TYPES:       # APO "LS 12dB Fc .. Gain ..": corner frequency, S = slope / 12
            return BiquadFilter(kind=kind, freq_hz=float(self.fc), gain_db=gain, width=float(self.slope) / 12.0,
                                width_type=WidthType.SLOPE, corner_freq=True, enabled=bool(self.on),
                                apo_type=self.type, apo_slope_db=float(self.slope))
        q = BUTTERWORTH_Q if self.type in FIXED_Q_TYPES else float(self.q)
        return BiquadFilter(kind=kind, freq_hz=float(self.fc), gain_db=gain, width=q, width_type=WidthType.Q,
                            enabled=bool(self.on), apo_type=self.type)

    @classmethod
    def from_dict(cls, d: dict) -> "ParamFilter":
        f = cls(type=str(d.get("type", "PK")), fc=float(d.get("fc", 1000.0)), gain=float(d.get("gain", 0.0)),
                q=float(d.get("q", 1.0)), on=bool(d.get("on", True)), slope=float(d.get("slope", 12.0)))
        if f.type not in PARAM_TYPES:
            f.type = "PK"
        f.fc = min(max(f.fc, 10.0), 24000.0)
        f.q = min(max(f.q, Q_MIN), Q_MAX)
        f.slope = min(max(f.slope, SLOPE_MIN), SLOPE_MAX)
        f.gain = min(max(f.gain, -30.0), 30.0)
        return f


def _bw_to_q(octaves: float) -> float:
    return math.sqrt(2.0 ** octaves) / (2.0 ** octaves - 1.0)


def filters_from_preset(preset: EqPreset) -> tuple[list[ParamFilter], list[str]]:
    """Convert a library preset into editable parametric filters. Returns (filters, notes about skipped ones).

    Every Equalizer APO biquad converts with the same response: ``LS x dB`` / ``HS x dB`` stay slope shelves;
    the other shelf forms (``LS``/``HS`` with Q = corner frequency, ``LSC x dB``, plain ``LS`` = APO's default
    slope 0.9) become LSC/HSC with the equivalent centre frequency and Q."""
    out, skipped = [], []
    simple = {FilterKind.PEAKING: "PK", FilterKind.BAND_PASS: "BP", FilterKind.NOTCH: "NO", FilterKind.ALL_PASS: "AP"}
    for f in preset.filters:
        gain = round(f.gain_db, 2)
        try:
            if f.kind in SHELF_KINDS:
                low = f.kind is FilterKind.LOW_SHELF
                slope_db = f.width * 12.0
                if f.width_type is WidthType.SLOPE and f.corner_freq and SLOPE_MIN <= slope_db <= SLOPE_MAX:
                    out.append(ParamFilter("LS" if low else "HS", round(f.freq_hz, 2), gain, 0.71, f.enabled,
                                           round(slope_db, 3)))
                    continue
                if f.width_type is WidthType.Q:
                    q = f.width                  # (a corner-frequency Q shelf is the same shape at design_freq)
                else:                            # slope at the centre frequency -> its exact Q for this gain
                    q = 1.0 / math.sqrt(shelf_alpha_radicand(f.gain_db, f.width))
                out.append(ParamFilter("LSC" if low else "HSC", round(f.design_freq_hz, 2), gain, round(q, 4),
                                       f.enabled))
                continue
            q = f.width if f.width_type is WidthType.Q else _bw_to_q(f.width)
            if f.kind in (FilterKind.LOW_PASS, FilterKind.HIGH_PASS):
                low = f.kind is FilterKind.LOW_PASS
                butterworth = f.apo_type in ("LP", "HP") and abs(q - BUTTERWORTH_Q) < 1e-6
                token = ("LP" if low else "HP") if butterworth else ("LPQ" if low else "HPQ")
            else:
                token = simple[f.kind]
            if not Q_MIN <= q <= Q_MAX:
                skipped.append(f"{f.describe()} (Q outside {Q_MIN:g}-{Q_MAX:g})")
                continue
            out.append(ParamFilter(token, round(f.freq_hz, 2), gain, round(q, 4), f.enabled))
        except (KeyError, ValueError, ZeroDivisionError):
            skipped.append(f"{f.describe()} (not editable here)")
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
