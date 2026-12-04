"""Per-device EQ model, graphic/parametric presets and the macOS output helpers (pure logic)."""

from __future__ import annotations

import math

import pytest

from tidalapo.eq import parse_apo_text
from tidalapo.eq.biquad import preset_magnitude_db
from tidalapo.eq.device_eq import BANDS_10, BANDS_31, Q_31, DeviceEq, ParamFilter, filters_from_preset
from tidalapo.eq.model import FilterKind


def test_defaults_and_round_trip():
    st = DeviceEq()
    assert not st.enabled and st.mode == "parametric" and len(st.graphic10) == 10 and len(st.graphic31) == 31
    st.enabled, st.mode = True, "graphic31"
    st.graphic31[5] = 4.0
    st.preamp["graphic31"] = -4.0
    st.set_param_filters([ParamFilter("LSC", 105, 6, 0.7)])
    again = DeviceEq.from_dict(st.to_dict())
    assert again == st


def test_from_dict_sanitises_bad_input():
    st = DeviceEq.from_dict({"mode": "nonsense", "graphic10": [99, -99, "3"], "preamp": {"x": 1, "graphic10": "-2"},
                             "parametric": [{"type": "??", "fc": 1e9, "q": 0, "gain": 100}]})
    assert st.mode == "parametric"
    assert st.graphic10[:3] == [12.0, -12.0, 3.0] and len(st.graphic10) == 10
    assert st.preamp == {"graphic10": -2.0}
    f = st.param_filters()[0]
    assert (f.type, f.fc, f.q, f.gain) == ("PK", 24000.0, 0.1, 30.0)


def test_graphic_bands_build_peaking_filters():
    st = DeviceEq(enabled=True, mode="graphic31")
    st.graphic31[BANDS_31.index(1000.0)] = 6.0
    preset = st.build("31")
    assert len(preset.filters) == 1                         # 0 dB bands are left out
    f = preset.filters[0]
    assert f.kind is FilterKind.PEAKING and f.freq_hz == 1000.0 and math.isclose(f.width, Q_31)
    assert abs(preset_magnitude_db(preset, [1000.0], 48000)[0] - 6.0) < 1e-6
    st10 = DeviceEq(mode="graphic10", graphic10=[3.0] * len(BANDS_10))
    assert len(st10.build("10").filters) == 10


def test_parametric_build_and_preset_conversion():
    p = parse_apo_text("Preamp: -7.7 dB\nFilter 1: ON LS Fc 80 Hz Gain 7.0 dB Q 1.0\n"
                       "Filter 2: ON PK Fc 2000 Hz Gain 4.0 dB BW Oct 1\nFilter 3: ON HSC 12 dB Fc 9000 Hz Gain -2 dB\n"
                       "Filter 4: OFF PK Fc 4303 Hz Gain -3.0 dB Q 3.0\n", "He6").preset
    filters, skipped = filters_from_preset(p)
    assert [f.type for f in filters] == ["LSC", "PK", "HSC", "PK"]
    assert filters[0].fc == pytest.approx(89.16, abs=0.01)    # corner shelf -> its centre frequency
    assert filters[1].q == pytest.approx(math.sqrt(2) / 1, rel=1e-3) and filters[3].on is False
    assert skipped == []                                       # the centre-slope HSC converts too now
    st = DeviceEq(enabled=True, mode="parametric")
    st.set_param_filters(filters)
    built = st.build("P")
    # same response as the original
    orig = parse_apo_text("Filter: ON LS Fc 80 Hz Gain 7.0 dB Q 1.0\nFilter: ON PK Fc 2000 Hz Gain 4.0 dB BW Oct 1\n"
                          "Filter: ON HSC 12 dB Fc 9000 Hz Gain -2 dB\n", "o").preset
    for fr in (40.0, 90.0, 300.0, 2000.0, 6000.0, 9000.0, 15000.0):
        assert preset_magnitude_db(built, [fr], 48000)[0] == pytest.approx(preset_magnitude_db(orig, [fr], 48000)[0],
                                                                           abs=0.02)


def test_preset_mode_uses_the_library_preset():
    lib = parse_apo_text("Filter: ON PK Fc 1000 Hz Gain 3 dB Q 1\n", "Lib").preset
    st = DeviceEq(enabled=True, mode="preset", preset="Lib")
    assert st.build("x", lib) is lib and st.build("x", None) is None


def test_macos_libmpv_lookup(tmp_path, monkeypatch):
    from tidalapo.audio import mpv_loader

    (tmp_path / "libmpv.2.dylib").write_bytes(b"")
    monkeypatch.setenv("TIDALAPO_LIBMPV_DIR", str(tmp_path))
    assert mpv_loader.find_macos_libmpv() == tmp_path / "libmpv.2.dylib"


def test_coreaudio_exclusive_state():
    from tidalapo.audio.engine import ExclusiveState, OutputSettings
    from tidalapo.audio.mpv_engine import MpvEngine

    eng = MpvEngine.__new__(MpvEngine)          # only the pure decision logic, no libmpv
    eng._settings = OutputSettings(ao="coreaudio", exclusive=True)
    eng._negotiation = None
    assert eng._exclusive_state("coreaudio_exclusive") is ExclusiveState.CONFIRMED
    assert eng._exclusive_state("coreaudio") is ExclusiveState.SHARED
    assert eng._exclusive_state(None) is ExclusiveState.REQUESTED
    eng._settings = OutputSettings(ao="coreaudio", exclusive=False)
    assert eng._exclusive_state("coreaudio") is ExclusiveState.NOT_REQUESTED


def test_default_output_per_platform(monkeypatch):
    from tidalapo import app

    for plat, ao in (("win32", "wasapi"), ("darwin", "coreaudio"), ("linux", "null")):
        monkeypatch.setattr(app.sys, "platform", plat)
        assert app.default_ao() == ao


ALL_APO_TYPES = """Preamp: -6 dB
Filter 1: ON PK Fc 1000 Hz Gain 3 dB Q 1.4
Filter 2: ON LSC Fc 100 Hz Gain 4 dB Q 0.7
Filter 3: ON HSC Fc 8000 Hz Gain -3 dB Q 0.9
Filter 4: ON LS Fc 120 Hz Gain 5 dB
Filter 5: ON HS 6dB Fc 6000 Hz Gain -4 dB
Filter 6: ON LS 12dB Fc 60 Hz Gain 3 dB
Filter 7: ON LSC 10.8 dB Fc 200 Hz Gain 2 dB
Filter 8: ON HS Fc 9000 Hz Gain 2 dB Q 0.8
Filter 9: ON LP Fc 18000 Hz
Filter 10: ON HPQ Fc 30 Hz Q 0.5
Filter 11: ON LPQ Fc 15000 Hz Q 1.2
Filter 12: ON HP Fc 20 Hz
Filter 13: ON BP Fc 1000 Hz Q 0.3
Filter 14: ON NO Fc 3000 Hz Q 20
Filter 15: ON AP Fc 500 Hz Q 0.7
Filter 16: OFF PK Fc 4000 Hz Gain -9 dB Q 2
"""


def test_every_equalizer_apo_filter_type_is_editable_with_the_same_response():
    from tidalapo.eq.apo_writer import preset_to_apo_text
    from tidalapo.eq.biquad import log_grid

    orig = parse_apo_text(ALL_APO_TYPES, "All").preset
    filters, skipped = filters_from_preset(orig)
    assert skipped == []
    assert [f.type for f in filters] == ["PK", "LSC", "HSC", "LSC", "HS", "LS", "LSC", "HSC",
                                         "LP", "HPQ", "LPQ", "HP", "BP", "NO", "AP", "PK"]
    assert filters[4].slope == 6.0 and filters[5].slope == 12.0 and filters[15].on is False
    st = DeviceEq(enabled=True, mode="parametric", preamp={"parametric": orig.preamp_db})
    st.set_param_filters(filters)
    built = st.build("Edited")
    grid = [f for f in log_grid(20.0, 20000.0, 120) if abs(f - 3000.0) > 30.0]     # (not inside the notch)
    want = preset_magnitude_db(orig, grid, 48000)
    assert preset_magnitude_db(built, grid, 48000) == pytest.approx(want, abs=1e-3)
    # ... and saved as Equalizer APO text it reads back the same (LS 12dB / HS 6dB / LP / NO / BP / AP kept)
    text = preset_to_apo_text(built)
    for token in ("LS 12dB", "HS 6dB", "ON LP Fc", "ON HP Fc", " BP ", " NO ", " AP ", "LSC", "HSC", "LPQ", "HPQ"):
        assert token in text
    again = parse_apo_text(text, "again").preset
    assert preset_magnitude_db(again, grid, 48000) == pytest.approx(want, abs=1e-3)


def test_param_filter_width_is_q_or_slope():
    pk = ParamFilter("PK", 1000, 3, 1.0)
    pk.set_width(250)
    assert pk.q == 100.0 and pk.width == 100.0                 # clamped to Q_MAX
    ls = ParamFilter("LS", 100, 4, slope=12.0)
    ls.set_width(6)
    assert ls.slope == 6.0 and ls.width == 6.0 and ls.q == 1.0
    ls.set_width(40)
    assert ls.slope == 12.0                                    # steeper than 12 dB/oct is not valid for every gain
    b = ls.to_biquad()
    assert b.kind is FilterKind.LOW_SHELF and b.corner_freq and b.width == 1.0 and b.apo_slope_db == 12.0
    lp = ParamFilter("LP", 18000, q=3.0)
    lp.set_width(9)
    assert lp.to_biquad().width == pytest.approx(1 / math.sqrt(2))   # Butterworth stays fixed
    assert ParamFilter.from_dict({"type": "NO", "fc": 3000, "q": 30}).q == 30
    assert ParamFilter.from_dict({"type": "HS", "slope": 0.1}).slope == 0.5
    assert ParamFilter.from_dict({"type": "XYZ"}).type == "PK"
