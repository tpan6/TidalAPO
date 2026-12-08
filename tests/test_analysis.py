"""Unit tests for headroom analysis and lavfi rendering (no audio, no network)."""

from __future__ import annotations

import pytest

from tidalapo.eq import analyse, build_mpv_af, parse_apo_text
from tidalapo.eq.lavfi import EQ_LABEL, build_graph


def test_headroom_flags_clipping_and_suggests_preamp():
    p = parse_apo_text("Preamp: 0 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1\n").preset
    r = analyse(p, 48000)
    assert r.clipping_risk
    assert r.max_gain_db == pytest.approx(6.0, abs=1e-6)
    assert r.max_gain_freq_hz == pytest.approx(1000.0)
    assert r.suggested_preamp_db == pytest.approx(-6.0, abs=1e-6)
    ok = analyse(p.with_preamp(-6.5), 48000)
    assert not ok.clipping_risk and ok.headroom_db == pytest.approx(0.5, abs=1e-6)


def test_cut_only_preset_keeps_negative_preamp():
    p = parse_apo_text("Preamp: -3 dB\nFilter: ON PK Fc 3000 Hz Gain -4 dB Q 2\n").preset
    r = analyse(p, 44100)
    assert r.suggested_preamp_db == 0.0
    assert r.max_gain_db == pytest.approx(-3.0, abs=0.01)  # preamp is never removed
    assert "volume=volume=0.70794" in build_graph(p)


def test_mpv_af_string_shape():
    p = parse_apo_text("Preamp: -6 dB\nFilter: ON LSC Fc 105 Hz Gain 5 dB Q 0.7\nFilter: OFF PK Fc 1 Hz Gain 9 dB Q 1\n").preset
    af = build_mpv_af(p)
    assert af.startswith(f"@{EQ_LABEL}:lavfi=[") and af.endswith("]")
    assert "lowshelf=frequency=105:width_type=q:width=0.7:gain=5:poles=2" in af
    assert "precision=f64" in af and "astats=metadata=1" in af
    assert "frequency=1:" not in af  # disabled filter not rendered
    assert "bass=" not in af and "treble=" not in af
    assert build_mpv_af(None) == ""
    assert "_" not in EQ_LABEL
    # the live level and the song's true peak: a second filter with its own label after the EQ
    from tidalapo.eq.lavfi import LEVEL_LABEL

    assert af.endswith(f",@{LEVEL_LABEL}:lavfi=[astats=metadata=1:reset=1:measure_perchannel=none"
                       ":measure_overall=Peak_level,ebur128=peak=true:metadata=1]")
    assert "_" not in LEVEL_LABEL and LEVEL_LABEL != EQ_LABEL
    assert LEVEL_LABEL not in build_mpv_af(p, peak_monitor=False) and "astats" not in build_mpv_af(p, peak_monitor=False)
