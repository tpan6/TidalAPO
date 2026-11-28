"""REAL integration test of the DSP: the exact libavfilter graph that is handed
to mpv is executed by the ffmpeg binary (same libavfilter code mpv links) on a
unit impulse, and the measured complex frequency response is compared with an
independent transcription of Equalizer APO's BiQuad.cpp at 44.1/48/96/192 kHz.

Runs on any OS with ffmpeg on PATH; skipped otherwise. This verifies the
*filter maths*, not Windows audio output.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tidalapo.eq import build_ffmpeg_af, parse_apo_text
from tidalapo.eq.biquad import design
from tidalapo.eq.model import BiquadFilter, EqPreset, FilterKind, WidthType

from .dsp_util import FFMPEG, RATES, db, impulse_response_ffmpeg, measured_response, reference_response

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg binary not available")

PRESETS = {
    # Typical AutoEq-style headphone preset (LSC/HSC with Q + peaking).
    "autoeq": """Preamp: -6.4 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70
Filter 2: ON PK Fc 201 Hz Gain -2.3 dB Q 0.81
Filter 3: ON PK Fc 1440 Hz Gain 2.4 dB Q 1.95
Filter 4: ON PK Fc 3550 Hz Gain -4.2 dB Q 3.10
Filter 5: ON PK Fc 6200 Hz Gain 5.0 dB Q 4.40
Filter 6: ON HSC Fc 10000 Hz Gain -3.1 dB Q 0.70
Filter 7: OFF PK Fc 8000 Hz Gain 12 dB Q 1.0
""",
    # Every shelf convention APO supports.
    "shelves": """Preamp: -9 dB
Filter: ON LS Fc 300 Hz Gain 5.0 dB
Filter: ON LSC 10.8 dB Fc 120 Hz Gain -4.0 dB
Filter: ON LS 6dB Fc 50 Hz Gain 7.2 dB
Filter: ON LS 12dB Fc 2000 Hz Gain -5.0 dB
Filter: ON LS Fc 80 Hz Gain 4.0 dB Q 0.9
Filter: ON HS Fc 1000 Hz Gain -3.0 dB
Filter: ON HSC 6 dB Fc 100 Hz Gain -6.0 dB
Filter: ON HS 6dB Fc 12000 Hz Gain 10.0 dB
Filter: ON HS 12dB Fc 500 Hz Gain 5.0 dB
Filter: ON HSC Fc 8000 Hz Gain 2.0 dB Q 0.4272
""",
    # Remaining types and the bandwidth-in-octaves form.
    "misc": """Preamp: -3 dB
Filter: ON PEQ Fc 100 Hz Gain 1.0 dB BW Oct 0.167
Filter: ON PK Fc 20 Hz Gain 6.0 dB Q 5.0
Filter: ON HP Fc 15 Hz
Filter: ON HPQ Fc 20.0 Hz Q 0.500
Filter: ON LPQ Fc 18000 Hz Q 0.400
Filter: ON BP Fc 1000 Hz Q 0.100
Filter: ON NO Fc 800 Hz
Filter: ON AP Fc 900 Hz Q 0.707
Filter: ON Modal Fc 100 Hz Gain 3.0 dB Q 5.41 T60 target 100 ms
""",
}


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("name", sorted(PRESETS))
def test_libavfilter_matches_apo_reference(name: str, rate: int) -> None:
    preset = parse_apo_text(PRESETS[name], name).preset
    y = impulse_response_ffmpeg(build_ffmpeg_af(preset), rate)
    # Both channels must be processed identically.
    assert np.array_equal(y[:, 0], y[:, 1])
    freqs, measured = measured_response(y[:, 0], rate)
    ref = reference_response(preset, freqs, rate)
    band = (freqs >= 20.0) & (freqs <= 0.45 * rate)
    # Exclude deep notch bins where the dB error is ill-conditioned.
    usable = band & (np.abs(ref) > 1e-3)
    err_db = np.abs(db(measured[usable]) - db(ref[usable]))
    assert err_db.max() < 0.002, f"{name}@{rate}: max magnitude error {err_db.max():.5f} dB"
    # Phase must match too (all-pass filters only alter phase).
    rel = np.abs(measured[usable] - ref[usable]) / np.abs(ref[usable])
    assert rel.max() < 2e-4, f"{name}@{rate}: max complex error {rel.max():.2e}"


@pytest.mark.parametrize("rate", RATES)
def test_closed_form_values_at_every_rate(rate: int) -> None:
    """Textbook values that do not depend on either implementation."""
    preset = parse_apo_text(
        "Preamp: 0 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1.41\n", "pk").preset
    y = impulse_response_ffmpeg(build_ffmpeg_af(preset), rate, channels=1)
    freqs, h = measured_response(y[:, 0], rate)
    # Peaking: gain at f0 equals the set gain (A^2 = 10^(G/20)).
    k = np.argmin(np.abs(freqs - 1000.0))
    f0_bin = freqs[k]
    exact = design(preset.filters[0], rate).magnitude_db(f0_bin, rate)
    assert abs(db(h[k]) - exact) < 1e-3
    assert abs(design(preset.filters[0], rate).magnitude_db(1000.0, rate) - 6.0) < 1e-9

    # Shelves: +G at DC / 0 dB at Nyquist (low shelf), G/2 at the design frequency.
    ls = BiquadFilter(FilterKind.LOW_SHELF, 300.0, 6.0, 0.7, WidthType.Q)
    c = design(ls, rate)
    assert abs(c.magnitude_db(1e-6, rate) - 6.0) < 1e-6
    assert abs(c.magnitude_db(rate / 2 * 0.999999, rate)) < 1e-3
    assert abs(c.magnitude_db(300.0, rate) - 3.0) < 1e-9

    # Butterworth low-pass (default Q 1/sqrt 2) is -3.0103 dB at fc.
    lp = parse_apo_text("Filter: ON LP Fc 5000 Hz\n").preset.filters[0]
    assert abs(design(lp, rate).magnitude_db(5000.0, rate) + 10 * math.log10(2)) < 1e-9

    # All-pass is flat.
    ap = parse_apo_text("Filter: ON AP Fc 900 Hz Q 0.707\n").preset.filters[0]
    for f in (50, 900, 5000, 15000):
        assert abs(design(ap, rate).magnitude_db(f, rate)) < 1e-9


def test_corner_frequency_shelves_match_apo_shift() -> None:
    """'LS 12dB Fc 2000 Hz Gain -5 dB': APO designs at 2000 * 10^(5/80/1) Hz and the
    response there is G/2."""
    flt = parse_apo_text("Filter: ON LS 12dB Fc 2000 Hz Gain -5.0 dB\n").preset.filters[0]
    assert flt.width_type is WidthType.SLOPE and flt.width == 1.0 and flt.corner_freq
    assert abs(flt.design_freq_hz - 2000.0 * 10 ** (5 / 80)) < 1e-9
    for rate in RATES:
        assert abs(design(flt, rate).magnitude_db(flt.design_freq_hz, rate) + 2.5) < 1e-9


def test_ffmpeg_bass_filter_is_not_apo_compatible() -> None:
    """Documented shelf-width pitfall: ffmpeg 'bass' (beta = sqrt(2A)) with the same
    Q differs from APO's LSC, which is why the renderer uses 'lowshelf'."""
    rate = 48000
    preset = parse_apo_text("Filter: ON LSC Fc 105 Hz Gain 6 dB Q 0.7\n").preset
    y_ok = impulse_response_ffmpeg(build_ffmpeg_af(preset), rate, channels=1)[:, 0]
    y_bass = impulse_response_ffmpeg(
        "bass=frequency=105:width_type=q:width=0.7:gain=6:precision=f64", rate, channels=1)[:, 0]
    freqs, h_ok = measured_response(y_ok, rate)
    _, h_bass = measured_response(y_bass, rate)
    ref = reference_response(preset, freqs, rate)
    band = (freqs > 20) & (freqs < 20000)
    assert np.max(np.abs(db(h_ok[band]) - db(ref[band]))) < 0.002
    assert np.max(np.abs(db(h_bass[band]) - db(ref[band]))) > 0.3


def test_filter_above_nyquist_is_bypassed_like_reference() -> None:
    """A 30 kHz filter is active at 96 kHz but bypassed by libavfilter at 44.1 kHz;
    the analysis reports it."""
    from tidalapo.eq import analyse

    preset = parse_apo_text("Filter: ON PK Fc 30000 Hz Gain 6 dB Q 1\n").preset
    report44 = analyse(preset, 44100)
    report96 = analyse(preset, 96000)
    assert len(report44.inactive) == 1 and not report96.inactive
    y = impulse_response_ffmpeg(build_ffmpeg_af(preset), 44100, channels=1)[:, 0]
    freqs, h = measured_response(y, 44100)
    assert np.max(np.abs(db(h))) < 1e-6  # bypassed: flat
