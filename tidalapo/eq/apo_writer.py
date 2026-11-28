"""Serialise an :class:`EqPreset` back to Equalizer APO text.

The output only uses constructs that :mod:`apo_parser` accepts and that
Equalizer APO interprets identically, so a saved preset round-trips exactly
and can also be loaded by Equalizer APO/Peace.
"""

from __future__ import annotations

from tidalapo import __version__

from .lavfi import _fmt
from .model import BiquadFilter, EqPreset, FilterKind, WidthType


def format_frequency(freq: float) -> str:
    """Format Fc so APO's thousands-separator heuristic cannot misread it."""
    s = _fmt(freq)
    if len(s) >= 5 and "e" not in s.lower() and s[-4] == ".":
        s += "0"  # "20.125" would be read as 20125 Hz by APO; "20.1250" is safe
    return s


def _width_part(flt: BiquadFilter) -> str:
    if flt.width_type is WidthType.Q:
        return f" Q {_fmt(flt.width)}"
    if flt.width_type is WidthType.BW_OCT:
        return f" BW Oct {_fmt(flt.width)}"
    return ""  # shelf slope is written after the type token


def filter_to_apo(flt: BiquadFilter, index: int) -> str:
    state = "ON" if flt.enabled else "OFF"
    kind = flt.kind
    if kind in (FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF):
        base = "LS" if kind is FilterKind.LOW_SHELF else "HS"
        if flt.width_type is WidthType.SLOPE:
            slope = _fmt(flt.width * 12.0)
            type_part = f"{base} {slope}dB" if flt.corner_freq else f"{base}C {slope} dB"
        else:
            type_part = base if flt.corner_freq else f"{base}C"
    else:
        type_part = {
            FilterKind.PEAKING: "PK",
            FilterKind.LOW_PASS: "LPQ",
            FilterKind.HIGH_PASS: "HPQ",
            FilterKind.BAND_PASS: "BP",
            FilterKind.NOTCH: "NO",
            FilterKind.ALL_PASS: "AP",
        }[kind]
    text = f"Filter {index}: {state} {type_part} Fc {format_frequency(flt.freq_hz)} Hz"
    if kind in (FilterKind.PEAKING, FilterKind.LOW_SHELF, FilterKind.HIGH_SHELF):
        text += f" Gain {_fmt(flt.gain_db)} dB"
    return text + _width_part(flt)


def preset_to_apo_text(preset: EqPreset) -> str:
    lines = [
        f"# {preset.name}",
        f"# Saved by TidalAPO {__version__} (Equalizer APO compatible parametric preset)",
        f"Preamp: {_fmt(preset.preamp_db)} dB",
    ]
    lines += [filter_to_apo(f, i) for i, f in enumerate(preset.filters, start=1)]
    return "\n".join(lines) + "\n"
