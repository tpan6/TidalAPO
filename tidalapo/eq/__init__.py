"""Equalizer APO compatible parametric EQ: parsing, reference maths, lavfi rendering."""

from .analysis import HeadroomReport, analyse
from .apo_parser import ApoImportError, ApoImportResult, ImportIssue, parse_apo_file, parse_apo_text
from .apo_writer import preset_to_apo_text
from .lavfi import EQ_LABEL, build_ffmpeg_af, build_graph, build_mpv_af
from .model import BiquadFilter, EqModelError, EqPreset, FilterKind, WidthType

__all__ = [
    "ApoImportError",
    "ApoImportResult",
    "BiquadFilter",
    "EQ_LABEL",
    "EqModelError",
    "EqPreset",
    "FilterKind",
    "HeadroomReport",
    "ImportIssue",
    "WidthType",
    "analyse",
    "build_ffmpeg_af",
    "build_graph",
    "build_mpv_af",
    "parse_apo_file",
    "parse_apo_text",
    "preset_to_apo_text",
]
