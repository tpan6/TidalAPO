"""Strict importer for Equalizer APO / Peace text presets.

Supported (semantics copied from Equalizer APO's ``BiQuadFilterFactory.cpp``):

* ``Preamp: <gain> dB`` (multiple lines are summed, as in APO)
* ``Filter[ n]: ON|OFF <type> ...`` with types
  ``PK``, ``PEQ``, ``Modal`` (peaking), ``LP``, ``LPQ``, ``HP``, ``HPQ``,
  ``BP``, ``NO``, ``AP``, ``LS``, ``LSC``, ``HS``, ``HSC`` incl. the
  ``LS 6dB`` / ``LS 12dB`` / ``LSC 10.8 dB`` slope forms, and the no-op type ``None``.
* ``Device: all`` and ``Channel: all`` (accepted as explicit no-ops).

Everything else (GraphicEQ, Convolution, Include, Copy, Channel/Device
selection, Delay, Stage, If/Else, Eval, VST plugins, raw IIR coefficients,
inline expressions, unknown commands, malformed lines) is **rejected with a
line-numbered error** instead of being skipped. Equalizer APO itself silently
ignores lines it does not understand - this importer deliberately does not, so
that a typo cannot silently drop e.g. a negative preamp.
"""

from __future__ import annotations

import codecs
import math
import re
from dataclasses import dataclass
from pathlib import Path

from .model import (
    GAIN_KINDS,
    SHELF_KINDS,
    BiquadFilter,
    EqModelError,
    EqPreset,
    FilterKind,
    WidthType,
)

MAX_PRESET_BYTES = 1_000_000

#: Type token -> filter kind (exact, case-sensitive - like APO's filterNameToTypeMap).
TYPE_MAP: dict[str, FilterKind] = {
    "PK": FilterKind.PEAKING,
    "PEQ": FilterKind.PEAKING,
    "Modal": FilterKind.PEAKING,
    "LP": FilterKind.LOW_PASS,
    "LPQ": FilterKind.LOW_PASS,
    "HP": FilterKind.HIGH_PASS,
    "HPQ": FilterKind.HIGH_PASS,
    "BP": FilterKind.BAND_PASS,
    "LS": FilterKind.LOW_SHELF,
    "LSC": FilterKind.LOW_SHELF,
    "HS": FilterKind.HIGH_SHELF,
    "HSC": FilterKind.HIGH_SHELF,
    "NO": FilterKind.NOTCH,
    "AP": FilterKind.ALL_PASS,
}

UNSUPPORTED_COMMANDS: dict[str, str] = {
    "Include": "Include is not supported; import the included preset file directly",
    "GraphicEQ": "GraphicEQ is not supported (only parametric biquad filters are implemented)",
    "Convolution": "Convolution is not supported",
    "Channel": "per-channel filtering is not supported (only 'Channel: all' is accepted)",
    "Device": "device-specific sections are not supported (only 'Device: all' is accepted)",
    "Copy": "channel mixing/routing (Copy) is not supported",
    "Delay": "Delay is not supported",
    "Stage": "Stage selection is not supported",
    "If": "conditional configuration (If/ElseIf/Else/EndIf) is not supported",
    "ElseIf": "conditional configuration (If/ElseIf/Else/EndIf) is not supported",
    "Else": "conditional configuration (If/ElseIf/Else/EndIf) is not supported",
    "EndIf": "conditional configuration (If/ElseIf/Else/EndIf) is not supported",
    "Eval": "Eval expressions are not supported",
    "LoudnessCorrection": "LoudnessCorrection is not supported",
    "VSTPlugin": "VST plugins are not supported",
}

_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_END = r"(?=\s|$)"
_PARAM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # APO: \s+Fc\s*([-+0-9.eE ]+)\s*H\s*z
    ("fc", re.compile(r"Fc\s*([-+0-9.eE ]+?)\s*H\s*z" + _END)),
    # APO: \s+Gain\s*([-+0-9.eE]+)\s*dB
    ("gain", re.compile(r"Gain\s*(" + _NUM + r")\s*dB" + _END)),
    # APO: \s+Q\s*([-+0-9.eE]+)
    ("q", re.compile(r"Q\s*(" + _NUM + ")" + _END)),
    # APO: \s+BW\s+Oct\s*([-+0-9.eE]+)
    ("bw", re.compile(r"BW\s+Oct\s*(" + _NUM + ")" + _END)),
    # Modal filters carry a T60 that APO's biquad factory ignores.
    ("t60", re.compile(r"T60\s+target\s*(" + _NUM + r")\s*ms" + _END)),
)
# APO: ^\s*([-+0-9.eE]+)\s*dB  (searched directly after the type token)
_SLOPE_RE = re.compile(r"\s*(" + _NUM + r")\s*dB" + _END)
_PREAMP_RE = re.compile(r"\s*(" + _NUM + r")\s*(?:dB)?\s*")


@dataclass(frozen=True)
class ImportIssue:
    line: int
    text: str
    message: str
    severity: str = "error"  # "error" | "warning" | "info"

    def __str__(self) -> str:
        where = f"line {self.line}" if self.line else "file"
        snippet = f"  [{self.text}]" if self.text else ""
        return f"{where}: {self.message}{snippet}"


class ApoImportError(ValueError):
    """Raised when a preset contains anything this player cannot reproduce exactly."""

    def __init__(self, errors: list[ImportIssue], warnings: list[ImportIssue] | None = None):
        self.errors = list(errors)
        self.warnings = list(warnings or [])
        super().__init__(self._summary())

    def _summary(self) -> str:
        head = f"{len(self.errors)} problem(s) prevent importing this preset:"
        lines = [head] + [f"  - {e}" for e in self.errors[:20]]
        if len(self.errors) > 20:
            lines.append(f"  ... and {len(self.errors) - 20} more")
        return "\n".join(lines)


@dataclass(frozen=True)
class ApoImportResult:
    preset: EqPreset
    issues: tuple[ImportIssue, ...]

    @property
    def warnings(self) -> tuple[ImportIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "warning")


class _LineError(Exception):
    pass


def apo_parse_frequency(text: str) -> tuple[float, bool]:
    """Equalizer APO ``BiQuadFilterFactory::getFreq``.

    Returns ``(frequency, thousands_heuristic_applied)``. APO removes
    non-breaking spaces and - for Room EQ Wizard compatibility - interprets a
    ``.`` followed by exactly three trailing digits as a thousands separator
    (``"1.000"`` -> 1000 Hz).
    """
    s = text.replace(" ", "")
    if not re.fullmatch(_NUM, s):
        raise _LineError(f"invalid frequency {text!r}")
    value = float(s)
    heuristic = len(s) >= 5 and "e" not in s.lower() and s[-4] == "."
    if heuristic:
        value *= 1000.0
    return value, heuristic


def _num(text: str, what: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _LineError(f"{what} is not a finite number")
    return value


def _parse_filter(value: str, lineno: int, raw: str, issues: list[ImportIssue]) -> BiquadFilter | None:
    v = value.replace(",", ".")  # APO: "Conversion to period as decimal mark"
    if "`" in v:
        raise _LineError("inline expressions (`...`) are not supported")
    m = re.match(r"\s*(\S+)(.*)$", v)
    if not m:
        raise _LineError("empty filter definition")
    state, rest = m.group(1), m.group(2)
    if state not in ("ON", "OFF"):
        raise _LineError(f"filter state must be 'ON' or 'OFF' (case-sensitive), got {state!r}")
    enabled = state == "ON"

    m = re.match(r"\s+([A-Za-z0-9]+)(.*)$", rest)
    if not m:
        raise _LineError("missing filter type")
    word = m.group(1)
    tm = re.match(r"([A-Za-z]+)(.*)$", word)  # APO captures letters only: "LS6dB" -> "LS"
    if not tm:
        raise _LineError(f"invalid filter type {word!r}")
    type_token = tm.group(1)
    rest = tm.group(2) + m.group(2)

    if type_token == "None":
        issues.append(ImportIssue(lineno, raw, "filter type 'None' is a no-op (ignored, as in Equalizer APO)", "info"))
        return None
    if type_token == "IIR":
        raise _LineError("raw IIR coefficient filters are not supported (they are sample-rate specific)")
    if type_token not in TYPE_MAP:
        hint = next((t for t in TYPE_MAP if t.lower() == type_token.lower()), None)
        extra = f" (type names are case-sensitive; did you mean {hint!r}?)" if hint else ""
        raise _LineError(f"unsupported filter type {type_token!r}{extra}")
    kind = TYPE_MAP[type_token]

    slope_db: float | None = None
    sm = _SLOPE_RE.match(rest)
    if sm:
        slope_db = _num(sm.group(1), "slope")
        rest = rest[sm.end():]

    params: dict[str, str] = {}
    pos = 0
    while True:
        ws = re.match(r"\s*", rest[pos:])
        pos += ws.end() if ws else 0
        if pos >= len(rest):
            break
        for name, pattern in _PARAM_PATTERNS:
            pm = pattern.match(rest, pos)
            if pm:
                if name in params:
                    raise _LineError(f"parameter {name.upper()} given twice")
                params[name] = pm.group(1)
                pos = pm.end()
                break
        else:
            raise _LineError(f"unexpected text {rest[pos:pos + 24]!r}")

    if "fc" not in params:
        raise _LineError("missing 'Fc <frequency> Hz'")
    freq, heuristic = apo_parse_frequency(params["fc"])
    if heuristic:
        issues.append(ImportIssue(
            lineno, raw,
            f"Fc {params['fc']!r} interpreted as {freq:g} Hz: Equalizer APO treats '.' followed by "
            "exactly three digits as a thousands separator (Room EQ Wizard compatibility)",
            "warning",
        ))

    gain = 0.0
    if "gain" in params:
        if kind in GAIN_KINDS:
            gain = _num(params["gain"], "gain")
        else:
            issues.append(ImportIssue(lineno, raw, f"Gain is ignored for {type_token} filters (as in Equalizer APO)", "warning"))
    elif kind in GAIN_KINDS:
        raise _LineError("missing 'Gain <value> dB'")

    if "t60" in params:
        if type_token != "Modal":
            raise _LineError("'T60 target' is only valid for Modal filters")
        issues.append(ImportIssue(lineno, raw, "Modal 'T60 target' is ignored (Equalizer APO's biquad also ignores it)", "warning"))

    has_q, has_bw = "q" in params, "bw" in params
    if has_q and has_bw:
        raise _LineError("both Q and BW Oct given; specify only one")
    if slope_db is not None and kind not in SHELF_KINDS:
        raise _LineError(f"a slope in dB is only valid for shelf filters, not {type_token}")
    if slope_db is not None and has_q:
        raise _LineError("both a slope in dB and Q given; specify only one")
    if has_bw and kind in SHELF_KINDS:
        raise _LineError("'BW Oct' is not supported for shelf filters (Equalizer APO ignores it)")

    corner = False
    if kind in SHELF_KINDS:
        if slope_db is not None:
            if slope_db <= 0:
                raise _LineError("shelf slope must be > 0 dB")
            width, width_type = slope_db / 12.0, WidthType.SLOPE  # APO: "Maximum S is 1 for 12 dB"
            corner = not type_token.endswith("C")
        elif has_q:
            width, width_type = _num(params["q"], "Q"), WidthType.Q
            corner = not type_token.endswith("C")
        else:
            width, width_type = 0.9, WidthType.SLOPE  # APO default "found out by experimentation with RoomEQWizard"
            issues.append(ImportIssue(lineno, raw, f"no slope/Q given: using Equalizer APO's default shelf slope S=0.9 (centre frequency)", "info"))
    else:
        if has_q:
            width, width_type = _num(params["q"], "Q"), WidthType.Q
        elif has_bw:
            width, width_type = _num(params["bw"], "BW Oct"), WidthType.BW_OCT
        elif kind in (FilterKind.PEAKING, FilterKind.ALL_PASS):
            raise _LineError(f"{type_token} requires 'Q <value>' or 'BW Oct <value>'")
        elif kind is FilterKind.NOTCH:
            width, width_type = 30.0, WidthType.Q
            issues.append(ImportIssue(lineno, raw, "no Q given: using Equalizer APO's default notch Q=30", "info"))
        else:
            width, width_type = 1.0 / math.sqrt(2.0), WidthType.Q
            issues.append(ImportIssue(lineno, raw, "no Q given: using Equalizer APO's default Q=0.7071", "info"))
    if width <= 0:
        raise _LineError("Q / BW must be > 0")

    try:
        return BiquadFilter(
            kind=kind,
            freq_hz=freq,
            gain_db=gain,
            width=width,
            width_type=width_type,
            corner_freq=corner,
            enabled=enabled,
            apo_type=type_token,
            apo_slope_db=slope_db,
            source_line=lineno,
        )
    except EqModelError as exc:
        raise _LineError(str(exc)) from exc


def parse_apo_text(text: str, name: str = "Imported preset", source_path: str | None = None) -> ApoImportResult:
    """Parse an Equalizer APO text preset. Raises :class:`ApoImportError` on any problem."""
    errors: list[ImportIssue] = []
    issues: list[ImportIssue] = []
    filters: list[BiquadFilter] = []
    preamp_total = 0.0
    preamp_count = 0

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        pos = line.find(":")
        if pos < 0:
            errors.append(ImportIssue(
                lineno, stripped,
                "not a 'Command: parameters' line (Equalizer APO would silently ignore it); "
                "prefix it with '#' if it is a comment",
            ))
            continue
        key = line[:pos].strip()
        value = line[pos + 1:]
        hash_pos = value.find("#")  # trailing comment - APO's regexes ignore trailing text too
        if hash_pos >= 0:
            value = value[:hash_pos]

        try:
            if key == "Preamp":
                pm = _PREAMP_RE.fullmatch(value.replace(",", "."))
                if not pm:
                    raise _LineError("expected 'Preamp: <number> dB'")
                preamp_total += _num(pm.group(1), "preamp")
                preamp_count += 1
            elif key.startswith("Filter"):
                flt = _parse_filter(value, lineno, stripped, issues)
                if flt is not None:
                    filters.append(flt)
            elif key in UNSUPPORTED_COMMANDS:
                if key in ("Device", "Channel") and value.strip().lower() == "all":
                    issues.append(ImportIssue(lineno, stripped, f"'{key}: all' accepted (no-op for a stereo player)", "info"))
                else:
                    raise _LineError(UNSUPPORTED_COMMANDS[key])
            elif key.lower() == "preamp" or key.lower().startswith("filter"):
                raise _LineError(
                    f"command {key!r} has the wrong capitalisation: Equalizer APO commands are "
                    "case-sensitive and APO would ignore this line"
                )
            else:
                raise _LineError(f"unknown or unsupported command {key!r}")
        except _LineError as exc:
            errors.append(ImportIssue(lineno, stripped, str(exc)))

    if not filters and preamp_count == 0 and not errors:
        errors.append(ImportIssue(0, "", "no Preamp or Filter lines found - is this an Equalizer APO preset?"))
    if errors:
        raise ApoImportError(errors, issues)
    if preamp_count > 1:
        issues.append(ImportIssue(0, "", f"{preamp_count} Preamp lines were summed to {preamp_total:+.2f} dB (as in Equalizer APO)", "info"))

    preset = EqPreset(
        name=name,
        preamp_db=preamp_total,
        filters=tuple(filters),
        source_path=source_path,
        import_notes=tuple(str(i) for i in issues),
    )
    return ApoImportResult(preset=preset, issues=tuple(issues))


def decode_preset_bytes(data: bytes) -> tuple[str, list[ImportIssue]]:
    """Decode like APO: UTF-8 first, then the Windows ANSI code page (cp1252 here)."""
    notes: list[ImportIssue] = []
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", errors="strict"), notes
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        notes.append(ImportIssue(0, "", "file is UTF-16 encoded; Equalizer APO itself cannot read UTF-16 presets", "warning"))
        return data.decode("utf-16"), notes
    try:
        return data.decode("utf-8"), notes
    except UnicodeDecodeError:
        notes.append(ImportIssue(0, "", "file is not valid UTF-8; decoded as Windows-1252", "warning"))
        return data.decode("cp1252", errors="replace"), notes


def parse_apo_file(path: str | Path, name: str | None = None) -> ApoImportResult:
    """Read and parse a preset file. The file is only read, never modified."""
    p = Path(path)
    size = p.stat().st_size
    if size > MAX_PRESET_BYTES:
        raise ApoImportError([ImportIssue(0, "", f"file is too large for a preset ({size} bytes)")])
    text, notes = decode_preset_bytes(p.read_bytes())
    try:
        result = parse_apo_text(text, name=name or p.stem, source_path=str(p))
    except ApoImportError as exc:
        raise ApoImportError(exc.errors, notes + exc.warnings) from None
    return ApoImportResult(result.preset, tuple(notes) + result.issues)
