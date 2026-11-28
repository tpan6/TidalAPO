"""Reference biquad designer - a direct transcription of Equalizer APO's
``BiQuad::BiQuad`` (``filters/BiQuad.cpp``), in pure Python.

This module is *not* used to process audio (that happens natively inside
libavfilter, see :mod:`tidalapo.eq.lavfi`). It is used for:

* headroom / clipping analysis shown in the UI, and
* independent verification in the test-suite that the libavfilter graph
  rendered for mpv produces exactly Equalizer APO's frequency response at
  44.1, 48, 96 and 192 kHz.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Iterable, Sequence

from .model import BiquadFilter, EqPreset, FilterKind, SHELF_KINDS, WidthType


@dataclass(frozen=True)
class Coefficients:
    """Normalised biquad coefficients (a0 == 1)."""

    b0: float
    b1: float
    b2: float
    a1: float
    a2: float

    def response(self, freq_hz: float, sample_rate: float) -> complex:
        z1 = cmath.exp(-2j * math.pi * freq_hz / sample_rate)
        z2 = z1 * z1
        return (self.b0 + self.b1 * z1 + self.b2 * z2) / (1.0 + self.a1 * z1 + self.a2 * z2)

    def magnitude_db(self, freq_hz: float, sample_rate: float) -> float:
        mag = abs(self.response(freq_hz, sample_rate))
        return 20.0 * math.log10(mag) if mag > 0 else -math.inf


def is_active_at(flt: BiquadFilter, sample_rate: float) -> bool:
    """Whether libavfilter applies this filter at ``sample_rate``.

    af_biquads.c bypasses a filter whose normalised frequency ``w0`` is
    ``> pi`` (design frequency above Nyquist). Equalizer APO would instead
    compute meaningless coefficients; the UI reports such filters.
    """
    w0 = 2.0 * math.pi * flt.design_freq_hz / sample_rate
    return flt.enabled and 0.0 < w0 <= math.pi


def design(flt: BiquadFilter, sample_rate: float) -> Coefficients:
    """Equalizer APO ``BiQuad::BiQuad(type, dbGain, freq, srate, bandwidthOrQOrS, isBandwidthOrS)``."""
    kind = flt.kind
    gain = flt.effective_gain_db
    freq = flt.design_freq_hz
    width = flt.width
    if kind in (FilterKind.PEAKING, FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF):
        A = 10.0 ** (gain / 40.0)
    else:
        A = 10.0 ** (gain / 20.0)
    omega = 2.0 * math.pi * freq / sample_rate
    sn = math.sin(omega)
    cs = math.cos(omega)

    if flt.width_type is WidthType.Q:
        alpha = sn / (2.0 * width)
    elif kind in SHELF_KINDS:  # S
        alpha = sn / 2.0 * math.sqrt((A + 1.0 / A) * (1.0 / width - 1.0) + 2.0)
    else:  # BW in octaves
        alpha = sn * math.sinh(math.log(2.0) / 2.0 * width * omega / sn)
    beta = 2.0 * math.sqrt(A) * alpha

    if kind is FilterKind.LOW_PASS:
        b0, b1, b2 = (1 - cs) / 2, 1 - cs, (1 - cs) / 2
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    elif kind is FilterKind.HIGH_PASS:
        b0, b1, b2 = (1 + cs) / 2, -(1 + cs), (1 + cs) / 2
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    elif kind is FilterKind.BAND_PASS:
        b0, b1, b2 = alpha, 0.0, -alpha
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    elif kind is FilterKind.NOTCH:
        b0, b1, b2 = 1.0, -2 * cs, 1.0
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    elif kind is FilterKind.ALL_PASS:
        b0, b1, b2 = 1 - alpha, -2 * cs, 1 + alpha
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    elif kind is FilterKind.PEAKING:
        b0, b1, b2 = 1 + alpha * A, -2 * cs, 1 - alpha * A
        a0, a1, a2 = 1 + alpha / A, -2 * cs, 1 - alpha / A
    elif kind is FilterKind.LOW_SHELF:
        b0 = A * ((A + 1) - (A - 1) * cs + beta)
        b1 = 2 * A * ((A - 1) - (A + 1) * cs)
        b2 = A * ((A + 1) - (A - 1) * cs - beta)
        a0 = (A + 1) + (A - 1) * cs + beta
        a1 = -2 * ((A - 1) + (A + 1) * cs)
        a2 = (A + 1) + (A - 1) * cs - beta
    elif kind is FilterKind.HIGH_SHELF:
        b0 = A * ((A + 1) + (A - 1) * cs + beta)
        b1 = -2 * A * ((A - 1) + (A + 1) * cs)
        b2 = A * ((A + 1) + (A - 1) * cs - beta)
        a0 = (A + 1) - (A - 1) * cs + beta
        a1 = 2 * ((A - 1) - (A + 1) * cs)
        a2 = (A + 1) - (A - 1) * cs - beta
    else:  # pragma: no cover - exhaustive enum
        raise ValueError(kind)
    return Coefficients(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def preset_magnitude_db(
    preset: EqPreset,
    freqs_hz: Iterable[float],
    sample_rate: float,
    *,
    include_preamp: bool = True,
    skip_inactive: bool = True,
) -> list[float]:
    """Total magnitude response (dB) of the enabled cascade at ``freqs_hz``."""
    stages = [
        design(f, sample_rate)
        for f in preset.enabled_filters
        if (not skip_inactive) or is_active_at(f, sample_rate)
    ]
    pre = preset.preamp_db if include_preamp else 0.0
    out = []
    for fr in freqs_hz:
        total = pre
        for c in stages:
            total += c.magnitude_db(fr, sample_rate)
        out.append(total)
    return out


def log_grid(f_lo: float, f_hi: float, n: int) -> list[float]:
    if n < 2:
        return [f_lo]
    ratio = (f_hi / f_lo) ** (1.0 / (n - 1))
    return [f_lo * ratio**i for i in range(n)]


def evaluation_frequencies(preset: EqPreset, sample_rate: float, n: int = 1024) -> Sequence[float]:
    """Log grid from 10 Hz to just below Nyquist plus each filter's design frequency."""
    hi = 0.4999 * sample_rate
    grid = log_grid(10.0, hi, n)
    extra = [f.design_freq_hz for f in preset.enabled_filters if 10.0 <= f.design_freq_hz <= hi]
    return sorted(set(grid + extra))
