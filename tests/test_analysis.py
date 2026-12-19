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
    assert af.startswith(f"@{EQ_LABEL}:lavfi=[")
    assert "lowshelf=frequency=105:width_type=q:width=0.7:gain=5:poles=2" in af
    assert "precision=f64" in af and "astats=metadata=1" in af
    assert "frequency=1:" not in af  # disabled filter not rendered
    assert "bass=" not in af and "treble=" not in af
    assert build_mpv_af(None) == ""
    assert "_" not in EQ_LABEL
    # the meter tap (live level, spectrum, true peak): a second filter with its own label after the EQ; its graph
    # has pads ([m], [b0]...), so it is passed with mpv's %length% quoting
    from tidalapo.eq.lavfi import LEVEL_LABEL, SPECTRUM_BANDS, build_chain, level_monitor_lavfi

    tap = level_monitor_lavfi()
    assert af.endswith(f",@{LEVEL_LABEL}:lavfi=graph=%{len(tap)}%{tap}")
    assert tap.startswith("asetnsamples=n=1024:p=0,asplit=2[m][x]") and tap.endswith("ebur128=peak=true:metadata=1")
    assert f"asplit={len(SPECTRUM_BANDS)}[b0]" in tap and len(SPECTRUM_BANDS) == 61 and 1000.0 in SPECTRUM_BANDS
    assert tap.count("bandpass=") == 2 * len(SPECTRUM_BANDS) and "channelmap=map=0|1:channel_layout=stereo" in tap and "c0" not in tap
    assert "_" not in LEVEL_LABEL and LEVEL_LABEL != EQ_LABEL
    assert LEVEL_LABEL not in build_mpv_af(p, peak_monitor=False) and "astats" not in build_mpv_af(p, peak_monitor=False)
    # no EQ: just the tap; a matching gain alone; a gain joining the EQ's preamp (one gain stage)
    assert build_chain(None) == f"@{LEVEL_LABEL}:lavfi=graph=%{len(tap)}%{tap}"
    assert build_chain(None, 0.0, monitor=False) == ""
    assert build_chain(None, -6.0).startswith(f"@{EQ_LABEL}:lavfi=[volume=volume=0.501187")
    assert build_chain(p, 3.0).count("volume=volume=") == 1 and "volume=volume=0.707945" in build_chain(p, 3.0)  # -6+3
