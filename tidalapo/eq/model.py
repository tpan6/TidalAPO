"""Data model for an Equalizer APO compatible parametric EQ.

The semantics intentionally mirror Equalizer APO's own implementation
(``filters/BiQuad.cpp``, ``filters/BiQuadFilter.cpp`` and
``filters/BiQuadFilterFactory.cpp`` in the Equalizer APO source tree), see
``docs/EQ_COMPATIBILITY.md`` for the line-by-line mapping.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import Enum


class FilterKind(str, Enum):
    PEAKING = "peaking"
    LOW_SHELF = "low_shelf"
    HIGH_SHELF = "high_shelf"
    LOW_PASS = "low_pass"
    HIGH_PASS = "high_pass"
    BAND_PASS = "band_pass"
    NOTCH = "notch"
    ALL_PASS = "all_pass"


class WidthType(str, Enum):
    """How :attr:`BiquadFilter.width` is interpreted.

    * ``Q``      - quality factor (RBJ cookbook ``alpha = sin(w0) / (2 Q)``)
    * ``BW_OCT`` - bandwidth in octaves (RBJ cookbook BW form). Not valid for shelves.
    * ``SLOPE``  - RBJ shelf slope ``S`` (APO stores "x dB" slopes as ``x / 12``).
                   Only valid for shelves.
    """

    Q = "q"
    BW_OCT = "bw_oct"
    SLOPE = "slope"


SHELF_KINDS = frozenset({FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF})
GAIN_KINDS = frozenset({FilterKind.PEAKING, FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF})

# libavfilter option limits (af_biquads.c) - values outside are rejected by ffmpeg.
MAX_FREQ_HZ = 999_999.0
MAX_WIDTH = 99_999.0
MAX_ABS_GAIN_DB = 900.0


class EqModelError(ValueError):
    """Raised when filter parameters are not representable."""


def _finite(name: str, value: float) -> float:
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EqModelError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def shelf_alpha_radicand(gain_db: float, slope: float) -> float:
    """Value under the square root of the RBJ shelf-slope alpha formula.

    ``alpha = sin(w0)/2 * sqrt((A + 1/A) * (1/S - 1) + 2)`` - negative values
    produce NaN coefficients (in APO *and* in ffmpeg), i.e. the slope is too
    steep for the requested gain.
    """
    a = 10.0 ** (gain_db / 40.0)
    return (a + 1.0 / a) * (1.0 / slope - 1.0) + 2.0


@dataclass(frozen=True)
class BiquadFilter:
    """One second-order (biquad) filter stage, as Equalizer APO defines it."""

    kind: FilterKind
    freq_hz: float
    gain_db: float
    width: float
    width_type: WidthType
    #: APO ``isCornerFreq``: shelf frequency given as corner frequency (``LS``/``HS``
    #: types *without* the trailing ``C``, when a slope or Q is supplied).
    corner_freq: bool = False
    enabled: bool = True
    #: Original Equalizer APO type token (``PK``, ``LSC`` ...), informational.
    apo_type: str = ""
    #: For "LS 6dB" / "LSC 10.8 dB" style filters: the slope in dB as written.
    apo_slope_db: float | None = None
    source_line: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, FilterKind):
            raise EqModelError(f"invalid filter kind {self.kind!r}")
        if not isinstance(self.width_type, WidthType):
            raise EqModelError(f"invalid width type {self.width_type!r}")
        freq = _finite("frequency", self.freq_hz)
        gain = _finite("gain", self.gain_db)
        width = _finite("width", self.width)
        if not 0.0 < freq <= MAX_FREQ_HZ:
            raise EqModelError(f"frequency {freq:g} Hz is outside (0, {MAX_FREQ_HZ:g}]")
        if not 0.0 < width <= MAX_WIDTH:
            raise EqModelError(f"width/Q/slope {width:g} must be in (0, {MAX_WIDTH:g}]")
        if abs(gain) > MAX_ABS_GAIN_DB:
            raise EqModelError(f"gain {gain:g} dB is outside +/-{MAX_ABS_GAIN_DB:g} dB")
        if self.width_type is WidthType.SLOPE and self.kind not in SHELF_KINDS:
            raise EqModelError("a shelf slope can only be used with shelf filters")
        if self.width_type is WidthType.BW_OCT and self.kind in SHELF_KINDS:
            raise EqModelError("bandwidth in octaves is not defined for shelf filters")
        if self.corner_freq and self.kind not in SHELF_KINDS:
            raise EqModelError("corner frequency mode only exists for shelf filters")
        if self.kind in SHELF_KINDS and self.width_type is WidthType.SLOPE:
            if shelf_alpha_radicand(gain, width) < 0.0:
                raise EqModelError(
                    f"shelf slope S={width:g} is too steep for {gain:g} dB gain "
                    "(the RBJ formula has no real solution; APO would output NaN)"
                )
        if self.corner_freq:
            s = self._corner_slope()
            if not (math.isfinite(s) and s > 0.0):
                raise EqModelError("corner-frequency shelf has no valid equivalent slope")

    # -- Equalizer APO BiQuadFilter::initialize() -------------------------------------
    def _corner_slope(self) -> float:
        if self.width_type is WidthType.Q:
            q = self.width
            a = 10.0 ** (self.gain_db / 40.0)
            denom = (1.0 / (q * q) - 2.0) / (a + 1.0 / a) + 1.0
            return math.inf if denom == 0.0 else 1.0 / denom
        return self.width

    @property
    def design_freq_hz(self) -> float:
        """Frequency handed to the biquad designer.

        Equal to :attr:`freq_hz` except for corner-frequency shelves, where APO
        shifts the frequency by ``10 ** (|gain| / 80 / S)`` ("frequency adjustment
        for DCX2496").
        """
        if not (self.corner_freq and self.kind in SHELF_KINDS):
            return self.freq_hz
        factor = 10.0 ** (abs(self.gain_db) / 80.0 / self._corner_slope())
        if self.kind is FilterKind.LOW_SHELF:
            return self.freq_hz * factor
        return self.freq_hz / factor

    @property
    def effective_gain_db(self) -> float:
        """Gain that is actually used (APO ignores gain for LP/HP/BP/NO/AP)."""
        return self.gain_db if self.kind in GAIN_KINDS else 0.0

    def describe(self) -> str:
        width = {
            WidthType.Q: f"Q {self.width:.4g}",
            WidthType.BW_OCT: f"BW {self.width:.4g} oct",
            WidthType.SLOPE: f"S {self.width:.4g}",
        }[self.width_type]
        parts = [self.apo_type or self.kind.value, f"{self.freq_hz:.6g} Hz"]
        if self.kind in GAIN_KINDS:
            parts.append(f"{self.gain_db:+.2f} dB")
        parts.append(width)
        if self.corner_freq:
            parts.append(f"(corner; centre {self.design_freq_hz:.6g} Hz)")
        return " ".join(parts)


@dataclass(frozen=True)
class EqPreset:
    """An ordered biquad cascade plus a preamp.

    Equalizer APO sums multiple ``Preamp`` lines that apply to the same channel
    (documented in the APO configuration reference); because the whole chain is
    processed in floating point and is linear, the position of the gain stage
    does not change the result, so a single ``preamp_db`` is stored.
    """

    name: str
    preamp_db: float = 0.0
    filters: tuple[BiquadFilter, ...] = ()
    source_path: str | None = None
    import_notes: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        pre = _finite("preamp", self.preamp_db)
        if abs(pre) > MAX_ABS_GAIN_DB:
            raise EqModelError(f"preamp {pre:g} dB is out of range")
        object.__setattr__(self, "filters", tuple(self.filters))

    @property
    def enabled_filters(self) -> tuple[BiquadFilter, ...]:
        return tuple(f for f in self.filters if f.enabled)

    def with_preamp(self, preamp_db: float) -> "EqPreset":
        return replace(self, preamp_db=float(preamp_db))

    def with_name(self, name: str) -> "EqPreset":
        return replace(self, name=name)

    def with_filter_enabled(self, index: int, enabled: bool) -> "EqPreset":
        filters = list(self.filters)
        filters[index] = replace(filters[index], enabled=bool(enabled))
        return replace(self, filters=tuple(filters))

    @property
    def is_flat(self) -> bool:
        return self.preamp_db == 0.0 and not self.enabled_filters
