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
    assert [f.type for f in filters] == ["LSC", "PK", "PK"]
    assert filters[0].fc == pytest.approx(89.16, abs=0.01)    # corner shelf -> its centre frequency
    assert filters[1].q == pytest.approx(math.sqrt(2) / 1, rel=1e-3) and filters[2].on is False
    assert len(skipped) == 1 and "slope" in skipped[0]
    st = DeviceEq(enabled=True, mode="parametric")
    st.set_param_filters(filters)
    built = st.build("P")
    # same response as the original for the filters that were converted
    orig = parse_apo_text("Filter: ON LS Fc 80 Hz Gain 7.0 dB Q 1.0\nFilter: ON PK Fc 2000 Hz Gain 4.0 dB BW Oct 1\n",
                          "o").preset
    for fr in (40.0, 90.0, 300.0, 2000.0, 6000.0):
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
