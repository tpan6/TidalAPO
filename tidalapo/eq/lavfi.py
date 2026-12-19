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


#: The spectrum display's bands: 1/6 octave apart, 20 Hz - 20 kHz (1 kHz is one of them).
SPECTRUM_BANDS: tuple[float, ...] = tuple(round(1000 * 2 ** (k / 6), 1) for k in range(-34, 27))
SPECTRUM_WIDTH_OCT = 1 / 6
#: Samples per measurement: the spectrum and the live level follow the music in steps this short (23 ms at
#: 44.1 kHz, 11 ms at 96 kHz) instead of the decoder's blocks (up to ~90 ms).
METER_BLOCK = 1024


def level_monitor_lavfi() -> str:
    """What reaches the DAC, measured as frame metadata - without changing a sample of it.

    The music is cut into METER_BLOCK-sample blocks and split: the music itself, and a mono copy that goes
    through one band-pass pair (1/6 octave, 4th order) per spectrum band. They are merged as extra channels so
    that one astats, starting over on every block, measures every band: channel 3 + i is the RMS level of
    SPECTRUM_BANDS[i]. The extra channels are then dropped again (channelmap copies channels 1-2), a second
    astats takes the music's peaks (the live level), and ebur128 adds the song's true peak
    (``lavfi.r128.true_peak``, linear) - what decides whether the DAC clips.
    tests/test_bitperfect.py proves the music comes out bit-identical.

    mpv exposes it all as ``af-metadata/<LEVEL_LABEL>``. Channels are named (FL, FR, FC) and picked by number in
    channelmap - pan's "c0" numbering is refused by some FFmpeg builds (Homebrew's, on macOS: nothing played).
    """
    n = len(SPECTRUM_BANDS)
    width = _fmt(SPECTRUM_WIDTH_OCT)
    bands = "".join(f"[b{i}]bandpass=f={_fmt(f)}:width_type=o:width={width},"
                    f"bandpass=f={_fmt(f)}:width_type=o:width={width}[s{i}];" for i, f in enumerate(SPECTRUM_BANDS))
    return (f"asetnsamples=n={METER_BLOCK}:p=0,asplit=2[m][x];[x]pan=mono|FC=0.5*FL+0.5*FR,asplit={n}"
            + "".join(f"[b{i}]" for i in range(n)) + ";" + bands
            + "[m]" + "".join(f"[s{i}]" for i in range(n)) + f"amerge=inputs={n + 1},"
            + "astats=metadata=1:reset=1:measure_perchannel=RMS_level:measure_overall=none,"
            + "channelmap=map=0|1:channel_layout=stereo,"
            + "astats=metadata=1:reset=1:measure_perchannel=Peak_level:measure_overall=none,"
            + "ebur128=peak=true:metadata=1")


def build_graph(preset: EqPreset, *, peak_monitor: bool = True, gain_db: float = 0.0) -> str:
    """The libavfilter graph string (comma separated chain). *gain_db* (loudness matching) joins the preamp:
    still one gain stage."""
    stages: list[str] = []
    if preset.preamp_db + gain_db != 0.0:
        stages.append(preamp_to_lavfi(preset.preamp_db + gain_db))
    stages.extend(filter_to_lavfi(f) for f in preset.enabled_filters)
    if peak_monitor:
        stages.append(peak_monitor_lavfi())
    if not stages:
        stages.append("anull")
    return ",".join(stages)


def build_chain(preset: EqPreset | None, gain_db: float = 0.0, monitor: bool = True, label: str = EQ_LABEL) -> str:
    """Value for mpv's ``af`` property: the EQ (*preset*, or None) with the loudness-matching *gain_db* in its
    preamp - or that gain alone - then, with *monitor*, the meter tap (level_monitor_lavfi). Nothing at all:
    "" (the music goes to the DAC untouched)."""
    parts = []
    if preset is not None or gain_db != 0.0:
        graph = build_graph(preset or EqPreset("gain"), peak_monitor=monitor, gain_db=gain_db)
        if any(ch in graph for ch in "[]"):
            raise ValueError("graph contains characters that cannot be quoted for mpv")
        parts.append(f"@{label}:lavfi=[{graph}]")
    if monitor:
        tap = level_monitor_lavfi()
        parts.append(f"@{LEVEL_LABEL}:lavfi=graph=%{len(tap.encode())}%{tap}")   # (%n%: mpv's quoting)
    return ",".join(parts)


def build_mpv_af(preset: EqPreset | None, *, peak_monitor: bool = True, label: str = EQ_LABEL) -> str:
    """Value for mpv's ``af`` property for *preset*. ``None`` (bypass) -> empty chain."""
    if preset is None:
        return ""
    return build_chain(preset, 0.0, peak_monitor, label)


def build_ffmpeg_af(preset: EqPreset) -> str:
    """Same chain for the ``ffmpeg -af`` command line (used by tests/probes)."""
    return build_graph(preset, peak_monitor=False)
