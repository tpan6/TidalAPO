"""Unit tests (no audio, no network) for the strict Equalizer APO importer."""

from __future__ import annotations

import math

import pytest

from tidalapo.eq import ApoImportError, parse_apo_text, preset_to_apo_text
from tidalapo.eq.apo_parser import apo_parse_frequency, decode_preset_bytes, parse_apo_file
from tidalapo.eq.model import BiquadFilter, EqModelError, FilterKind, WidthType
from tidalapo.eq.presets import PresetStore

AUTOEQ = """Preamp: -6.4 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70
Filter 2: ON PK Fc 201 Hz Gain -2.3 dB Q 0.81
Filter 3: ON PK Fc 1440 Hz Gain 2.4 dB Q 1.95
Filter 4: ON HSC Fc 10000 Hz Gain -3.1 dB Q 0.70
"""


def errors_of(text: str) -> list[str]:
    with pytest.raises(ApoImportError) as exc:
        parse_apo_text(text)
    return [e.message for e in exc.value.errors]


def test_autoeq_preset():
    p = parse_apo_text(AUTOEQ, "x").preset
    assert p.preamp_db == pytest.approx(-6.4)
    assert [f.kind for f in p.filters] == [FilterKind.LOW_SHELF, FilterKind.PEAKING, FilterKind.PEAKING, FilterKind.HIGH_SHELF]
    ls = p.filters[0]
    assert (ls.freq_hz, ls.gain_db, ls.width, ls.width_type, ls.corner_freq) == (105.0, 5.5, 0.70, WidthType.Q, False)
    assert ls.design_freq_hz == 105.0
    assert [f.source_line for f in p.filters] == [2, 3, 4, 5]


def test_peace_style_keys_comments_and_disabled_filters():
    text = """# Peace preset
Device: all
Channel: all
Preamp: -4 dB
Filter1: ON PK Fc 31 Hz Gain 0 dB Q 1.41
Filter2: OFF PK Fc 62 Hz Gain 3 dB Q 1.41   # disabled band
   Filter 3: ON PK Fc 125 Hz Gain -1.5 dB Q 1.41
"""
    r = parse_apo_text(text)
    p = r.preset
    assert len(p.filters) == 3
    assert [f.enabled for f in p.filters] == [True, False, True]
    assert len(p.enabled_filters) == 2
    assert sum(1 for i in r.issues if "accepted (no-op" in i.message) == 2


def test_multiple_preamps_are_summed_like_apo():
    p = parse_apo_text("Preamp: -3 dB\nPreamp: -2.5 dB\nFilter: ON PK Fc 1000 Hz Gain 1 dB Q 1\n").preset
    assert p.preamp_db == pytest.approx(-5.5)


def test_decimal_comma_and_thousands_heuristic():
    r = parse_apo_text("Preamp: -6,5 dB\nFilter: ON PK Fc 1.000 Hz Gain 2,5 dB Q 1,41\n")
    f = r.preset.filters[0]
    assert r.preset.preamp_db == -6.5
    assert f.freq_hz == 1000.0 and f.gain_db == 2.5 and f.width == 1.41
    assert any("thousands separator" in i.message for i in r.warnings)
    assert apo_parse_frequency("20.000") == (20000.0, True)
    assert apo_parse_frequency("100.5") == (100.5, False)
    assert apo_parse_frequency("1e3") == (1000.0, False)


@pytest.mark.parametrize("line,kind,width,wtype,corner", [
    ("ON LS Fc 300 Hz Gain 5.0 dB", FilterKind.LOW_SHELF, 0.9, WidthType.SLOPE, False),
    ("ON LSC 10.8 dB Fc 300 Hz Gain 5.0 dB", FilterKind.LOW_SHELF, 0.9, WidthType.SLOPE, False),
    ("ON LSC Fc 300 Hz Gain 5.0 dB Q 0.6473", FilterKind.LOW_SHELF, 0.6473, WidthType.Q, False),
    ("ON LS 6dB Fc 50.0 Hz Gain 7.2 dB", FilterKind.LOW_SHELF, 0.5, WidthType.SLOPE, True),
    ("ON LS6dB Fc 50.0 Hz Gain 7.2 dB", FilterKind.LOW_SHELF, 0.5, WidthType.SLOPE, True),
    ("ON LS 12dB Fc 2000 Hz Gain -5.0 dB", FilterKind.LOW_SHELF, 1.0, WidthType.SLOPE, True),
    ("ON LS Fc 80 Hz Gain 4.0 dB Q 0.9", FilterKind.LOW_SHELF, 0.9, WidthType.Q, True),
    ("ON HS Fc 1000 Hz Gain -3.0 dB", FilterKind.HIGH_SHELF, 0.9, WidthType.SLOPE, False),
    ("ON HSC 6 dB Fc 100 Hz Gain -6.0 dB", FilterKind.HIGH_SHELF, 0.5, WidthType.SLOPE, False),
    ("ON HS 12dB Fc 500 Hz Gain 5.0 dB", FilterKind.HIGH_SHELF, 1.0, WidthType.SLOPE, True),
    ("ON HSC Fc 100 Hz Gain -6.0 dB Q 0.4272", FilterKind.HIGH_SHELF, 0.4272, WidthType.Q, False),
    ("ON LP Fc 8000 Hz", FilterKind.LOW_PASS, 1 / math.sqrt(2), WidthType.Q, False),
    ("ON LPQ Fc 10000 Hz Q 0.400", FilterKind.LOW_PASS, 0.4, WidthType.Q, False),
    ("ON HP Fc 30.0 Hz", FilterKind.HIGH_PASS, 1 / math.sqrt(2), WidthType.Q, False),
    ("ON HPQ Fc 20.0 Hz Q 0.500", FilterKind.HIGH_PASS, 0.5, WidthType.Q, False),
    ("ON BP Fc 1000 Hz Q 0.100", FilterKind.BAND_PASS, 0.1, WidthType.Q, False),
    ("ON BP Fc 1000 Hz", FilterKind.BAND_PASS, 1 / math.sqrt(2), WidthType.Q, False),
    ("ON NO Fc 800 Hz", FilterKind.NOTCH, 30.0, WidthType.Q, False),
    ("ON AP Fc 900 Hz Q 0.707", FilterKind.ALL_PASS, 0.707, WidthType.Q, False),
    ("ON PEQ Fc 100 Hz Gain 1.0 dB BW Oct 0.167", FilterKind.PEAKING, 0.167, WidthType.BW_OCT, False),
    ("ON Modal Fc 100 Hz Gain 3.0 dB Q 5.41 T60 target 100 ms", FilterKind.PEAKING, 5.41, WidthType.Q, False),
])
def test_filter_types_follow_apo_factory(line, kind, width, wtype, corner):
    f = parse_apo_text(f"Filter: {line}\n").preset.filters[0]
    assert f.kind is kind
    assert f.width == pytest.approx(width)
    assert f.width_type is wtype
    assert f.corner_freq is corner


def test_corner_frequency_with_q_uses_apo_conversion():
    f = parse_apo_text("Filter: ON LS Fc 80 Hz Gain 4.0 dB Q 0.9\n").preset.filters[0]
    a = 10 ** (4.0 / 40)
    s = 1.0 / ((1.0 / 0.81 - 2.0) / (a + 1 / a) + 1.0)
    assert f.design_freq_hz == pytest.approx(80.0 * 10 ** (4.0 / 80 / s))
    hs = parse_apo_text("Filter: ON HS 6dB Fc 12000 Hz Gain 10.0 dB\n").preset.filters[0]
    assert hs.design_freq_hz == pytest.approx(12000.0 / 10 ** (10.0 / 80 / 0.5))


def test_gain_ignored_for_non_gain_types_with_warning():
    r = parse_apo_text("Filter: ON HP Fc 30 Hz Gain 6 dB\n")
    assert r.preset.filters[0].effective_gain_db == 0.0
    assert any("ignored" in w.message for w in r.warnings)


def test_none_type_is_noop():
    r = parse_apo_text("Preamp: -1 dB\nFilter: ON None\n")
    assert r.preset.filters == ()


@pytest.mark.parametrize("text,needle", [
    ("GraphicEQ: 25 0; 40 1\n", "GraphicEQ is not supported"),
    ("Convolution: ir.wav\n", "Convolution is not supported"),
    ("Include: other.txt\n", "Include is not supported"),
    ("Channel: L R\n", "per-channel"),
    ("Device: Speakers\n", "device-specific"),
    ("Copy: L=R\n", "Copy"),
    ("Delay: 2 ms\n", "Delay"),
    ("Stage: pre-mix\n", "Stage"),
    ("If: sampleRate == 44100\n", "conditional"),
    ("Eval: x = 1\n", "Eval"),
    ("VSTPlugin: Library foo.dll\n", "VST"),
    ("Foo: bar\n", "unknown or unsupported command 'Foo'"),
    ("preamp: -3 dB\n", "capitalisation"),
    ("filter 1: ON PK Fc 100 Hz Gain 1 dB Q 1\n", "capitalisation"),
    ("Preamp -3 dB\n", "not a 'Command: parameters' line"),
    ("Preamp: minus three\n", "expected 'Preamp"),
    ("Filter: ON IIR Order 2 Coefficients 1 0 0 1 0 0\n", "raw IIR"),
    ("Filter: ON pk Fc 100 Hz Gain 1 dB Q 1\n", "did you mean 'PK'"),
    ("Filter: ON XX Fc 100 Hz Gain 1 dB Q 1\n", "unsupported filter type 'XX'"),
    ("Filter: on PK Fc 100 Hz Gain 1 dB Q 1\n", "must be 'ON' or 'OFF'"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB\n", "requires 'Q"),
    ("Filter: ON PK Gain 1 dB Q 1\n", "missing 'Fc"),
    ("Filter: ON PK Fc 100 Hz Q 1\n", "missing 'Gain"),
    ("Filter: ON LS Fc 100 Hz\n", "missing 'Gain"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB Q 1 BW Oct 1\n", "both Q and BW"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB Q 1 Q 2\n", "given twice"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB Q 1 Bogus 3\n", "unexpected text"),
    ("Filter: ON PK 6dB Fc 100 Hz Gain 1 dB Q 1\n", "only valid for shelf"),
    ("Filter: ON LS 6dB Fc 100 Hz Gain 1 dB Q 1\n", "both a slope"),
    ("Filter: ON LS Fc 100 Hz Gain 1 dB BW Oct 1\n", "BW Oct' is not supported for shelf"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB Q 0\n", "must be > 0"),
    ("Filter: ON PK Fc 0 Hz Gain 1 dB Q 1\n", "frequency"),
    ("Filter: ON PK Fc 100 Hz Gain `x` dB Q 1\n", "inline expressions"),
    ("Filter: ON LS 72dB Fc 100 Hz Gain 12 dB\n", "too steep"),
    ("Filter: ON PK Fc 100 Hz Gain 1 dB Q 1 T60 target 5 ms\n", "only valid for Modal"),
    ("# only a comment\n", "no Preamp or Filter lines"),
])
def test_rejections(text, needle):
    msgs = errors_of(text)
    assert any(needle in m for m in msgs), msgs


def test_all_errors_reported_with_line_numbers():
    with pytest.raises(ApoImportError) as exc:
        parse_apo_text("Preamp: -3 dB\nGraphicEQ: 1 2\nFilter: ON PK Fc 1 Hz Gain 1 dB Q 1\nInclude: x\n")
    assert [e.line for e in exc.value.errors] == [2, 4]
    assert "line 2" in str(exc.value)


def test_round_trip_through_writer():
    text = AUTOEQ + """Filter 5: OFF PK Fc 20.1250 Hz Gain 1 dB Q 2
Filter: ON LS 6dB Fc 50.0 Hz Gain 7.2 dB
Filter: ON LS Fc 80 Hz Gain 4.0 dB Q 0.9
Filter: ON HS Fc 1000 Hz Gain -3.0 dB
Filter: ON PEQ Fc 100 Hz Gain 1.0 dB BW Oct 0.167
Filter: ON HP Fc 30 Hz
Filter: ON NO Fc 800 Hz
Filter: ON AP Fc 900 Hz Q 0.707
"""
    p1 = parse_apo_text(text, "rt").preset
    assert p1.filters[4].freq_hz == 20.125
    out = preset_to_apo_text(p1)
    assert "Fc 20.1250 Hz" in out  # protected from APO's thousands heuristic
    p2 = parse_apo_text(out, "rt").preset
    assert p2.preamp_db == p1.preamp_db
    for a, b in zip(p1.filters, p2.filters, strict=True):
        assert (a.kind, a.enabled, a.width_type, a.corner_freq) == (b.kind, b.enabled, b.width_type, b.corner_freq)
        assert a.freq_hz == pytest.approx(b.freq_hz, rel=1e-15)
        assert a.effective_gain_db == pytest.approx(b.effective_gain_db, rel=1e-15)
        assert a.width == pytest.approx(b.width, rel=1e-12)
        assert a.design_freq_hz == pytest.approx(b.design_freq_hz, rel=1e-12)


def test_decoding():
    assert decode_preset_bytes(b"\xef\xbb\xbfPreamp: -1 dB")[0] == "Preamp: -1 dB"
    text, notes = decode_preset_bytes("Preamp: -1 dB # caf\xe9".encode("cp1252"))
    assert text.startswith("Preamp") and notes
    text, notes = decode_preset_bytes("Preamp: -1 dB".encode("utf-16"))
    assert text == "Preamp: -1 dB" and "UTF-16" in notes[0].message


def test_parse_file_and_store(tmp_path):
    src = tmp_path / "My HD650.txt"
    src.write_text(AUTOEQ, encoding="utf-8")
    before = src.read_bytes()
    r = parse_apo_file(src)
    assert r.preset.name == "My HD650"
    assert src.read_bytes() == before  # importing never modifies the source file
    store = PresetStore(tmp_path / "store")
    path = store.save(r.preset.with_preamp(-7.0), "Edited: HD650?")
    assert path.name == "Edited_ HD650_.txt"
    assert store.names() == ["Edited_ HD650_"]
    loaded = store.load("Edited_ HD650_").preset
    assert loaded.preamp_db == -7.0 and len(loaded.filters) == 4
    store.delete("Edited_ HD650_")
    assert store.names() == []


def test_model_validation():
    with pytest.raises(EqModelError):
        BiquadFilter(FilterKind.PEAKING, 100.0, 1.0, 1.0, WidthType.SLOPE)
    with pytest.raises(EqModelError):
        BiquadFilter(FilterKind.LOW_SHELF, 100.0, 1.0, 1.0, WidthType.BW_OCT)
    with pytest.raises(EqModelError):
        BiquadFilter(FilterKind.PEAKING, float("nan"), 1.0, 1.0, WidthType.Q)
