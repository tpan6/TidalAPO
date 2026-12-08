"""Render an :class:`EqPreset` to a libavfilter graph for mpv's ``--af``.

The DSP runs natively inside libavfilter (``af_biquads.c``) - never in
Python. Each Equalizer APO biquad maps 1:1 onto an ffmpeg filter whose
coefficient formulas are identical to APO's ``BiQuad.cpp`` (verified line by
line, see docs/EQ_COMPATIBILITY.md, and numerically in
``tests/test_lavfi_response.py``):

=========================  ===================================================
Equalizer APO              libavfilter
=========================  ===================================================
PK / PEQ / Modal           ``equalizer``   (width_type q|o)
LS / LSC (all variants)    ``lowshelf``    (width_type q|s, poles=2)
HS / HSC (all variants)    ``highshelf``   (width_type q|s, poles=2)
LP / LPQ                   ``lowpass``     (width_type q|o, poles=2)
HP / HPQ                   ``highpass``    (width_type q|o, poles=2)
BP                         ``bandpass``    (csg=0 -> 0 dB peak, like APO)
NO                         ``bandreject``
AP                         ``allpass``     (order=2)
Preamp                     ``volume``
=========================  ===================================================

``bass`` / ``treble`` are deliberately **not** used: they compute
``beta = sqrt(2A)`` instead of the RBJ ``2*sqrt(A)``, so the same Q gives a
different curve than Equalizer APO.

Coefficients are computed by libavfilter from the *actual* input sample rate
whenever the graph is configured. mpv rebuilds the graph when the decoded
format changes, so a 44.1 kHz -> 96 kHz track change recalculates every
coefficient for 96 kHz.

All stages run in 64-bit float (``precision=f64`` / ``precision=double``) to
avoid float32 coefficient quantisation for low-frequency filters at high
sample rates.
"""

from __future__ import annotations

import math

from .model import BiquadFilter, EqPreset, FilterKind, WidthType

#: mpv filter label used for the EQ (no underscores: python-mpv maps '_' to '-').
EQ_LABEL = "tidalapoeq"
#: A second, separately labelled filter after the EQ: the live level (see level_monitor_lavfi).
LEVEL_LABEL = "tidalapolevel"

_FILTER_NAME = {
    FilterKind.PEAKING: "equalizer",
    FilterKind.LOW_SHELF: "lowshelf",
    FilterKind.HIGH_SHELF: "highshelf",
    FilterKind.LOW_PASS: "lowpass",
    FilterKind.HIGH_PASS: "highpass",
    FilterKind.BAND_PASS: "bandpass",
    FilterKind.NOTCH: "bandreject",
    FilterKind.ALL_PASS: "allpass",
}
_WIDTH_TYPE = {WidthType.Q: "q", WidthType.BW_OCT: "o", WidthType.SLOPE: "s"}


def _fmt(x: float) -> str:
    """Locale-independent number formatting with full double precision."""
    if not math.isfinite(x):
        raise ValueError(f"non-finite value {x!r} cannot be rendered")
    text = repr(float(x))
    if text.endswith(".0"):
        text = text[:-2]
    return text


def filter_to_lavfi(flt: BiquadFilter) -> str:
    name = _FILTER_NAME[flt.kind]
    opts = [
        f"frequency={_fmt(flt.design_freq_hz)}",
        f"width_type={_WIDTH_TYPE[flt.width_type]}",
        f"width={_fmt(flt.width)}",
    ]
    if flt.kind in (FilterKind.PEAKING, FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF):
        opts.append(f"gain={_fmt(flt.gain_db)}")
    if flt.kind in (FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF, FilterKind.LOW_PASS, FilterKind.HIGH_PASS):
        opts.append("poles=2")
    if flt.kind is FilterKind.BAND_PASS:
        opts.append("csg=0")
    if flt.kind is FilterKind.ALL_PASS:
        opts.append("order=2")
    opts.append("transform=di")
    opts.append("precision=f64")
    return f"{name}=" + ":".join(opts)


def preamp_to_lavfi(preamp_db: float) -> str:
    linear = 10.0 ** (preamp_db / 20.0)
    return f"volume=volume={_fmt(linear)}:precision=double"


def peak_monitor_lavfi() -> str:
    """astats stage publishing the cumulative post-EQ peak as frame metadata.

    mpv exposes it as ``af-metadata/<label>`` -> ``lavfi.astats.Overall.Peak_level``.
    The graph is rebuilt per track, so the value is the peak since the track
    (or the last seek/EQ change) started.
    """
    return "astats=metadata=1:reset=0:measure_perchannel=none:measure_overall=Peak_level"


def level_monitor_lavfi() -> str:
    """The live level and the song's true peak, as frame metadata.

    * astats starting over on every frame: each frame carries its own peak (``lavfi.astats.Overall.Peak_level``,
      dBFS), i.e. the live level;
    * ebur128 with true-peak detection: the highest peak since the song started, including the peaks between
      samples that a DAC's reconstruction filter produces (``lavfi.r128.true_peak``, linear) - what decides
      whether the DAC clips.

    mpv exposes them as ``af-metadata/<LEVEL_LABEL>`` (its own label, so the per-frame peak doesn't overwrite
    the song's sample peak of the EQ graph's astats, which uses the same key). Neither changes the audio.
    """
    return ("astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level,"
            "ebur128=peak=true:metadata=1")


def build_graph(preset: EqPreset, *, peak_monitor: bool = True) -> str:
    """The libavfilter graph string (comma separated chain)."""
    stages: list[str] = []
    if preset.preamp_db != 0.0:
        stages.append(preamp_to_lavfi(preset.preamp_db))
    stages.extend(filter_to_lavfi(f) for f in preset.enabled_filters)
    if peak_monitor:
        stages.append(peak_monitor_lavfi())
    if not stages:
        stages.append("anull")
    return ",".join(stages)


def build_mpv_af(preset: EqPreset | None, *, peak_monitor: bool = True, label: str = EQ_LABEL) -> str:
    """Value for mpv's ``af`` property. ``None`` (bypass) -> empty chain."""
    if preset is None:
        return ""
    graph = build_graph(preset, peak_monitor=peak_monitor)
    if any(ch in graph for ch in "[]"):
        raise ValueError("graph contains characters that cannot be quoted for mpv")
    af = f"@{label}:lavfi=[{graph}]"
    if peak_monitor:
        af += f",@{LEVEL_LABEL}:lavfi=[{level_monitor_lavfi()}]"
    return af


def build_ffmpeg_af(preset: EqPreset) -> str:
    """Same chain for the ``ffmpeg -af`` command line (used by tests/probes)."""
    return build_graph(preset, peak_monitor=False)
