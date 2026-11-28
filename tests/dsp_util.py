"""Helpers for measuring the real libavfilter / libmpv EQ response in tests."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from tidalapo.eq.biquad import design, is_active_at
from tidalapo.eq.model import EqPreset

RATES = (44100, 48000, 96000, 192000)
FFMPEG = shutil.which("ffmpeg")


def impulse_response_ffmpeg(af: str, rate: int, n: int = 1 << 18, channels: int = 2) -> np.ndarray:
    """Run a unit impulse through ``ffmpeg -af <af>`` and return (n, channels) float64."""
    assert FFMPEG, "ffmpeg not available"
    x = np.zeros((n, channels), dtype="<f8")
    x[0, :] = 1.0
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / "in.raw", Path(td) / "out.raw"
        x.tofile(src)
        cmd = [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "f64le", "-ar", str(rate), "-ac", str(channels), "-i", str(src),
            "-af", af, "-f", "f64le", "-c:a", "pcm_f64le", "-ar", str(rate), str(dst),
        ]
        subprocess.run(cmd, check=True)
        y = np.fromfile(dst, dtype="<f8").reshape(-1, channels)
    assert y.shape[0] == n, f"length changed: {y.shape[0]} != {n}"
    return y


def measured_response(y: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Complex response per FFT bin of an impulse response column."""
    spec = np.fft.rfft(y)
    freqs = np.fft.rfftfreq(len(y), 1.0 / rate)
    return freqs, spec


def reference_response(preset: EqPreset, freqs: np.ndarray, rate: int) -> np.ndarray:
    """Complex response of the APO-transcribed reference (numpy vectorised)."""
    z1 = np.exp(-2j * np.pi * freqs / rate)
    z2 = z1 * z1
    h = np.full(freqs.shape, 10.0 ** (preset.preamp_db / 20.0), dtype=complex)
    for flt in preset.enabled_filters:
        if not is_active_at(flt, rate):
            continue
        c = design(flt, rate)
        h *= (c.b0 + c.b1 * z1 + c.b2 * z2) / (1.0 + c.a1 * z1 + c.a2 * z2)
    return h


def db(x: np.ndarray) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(np.abs(x), 1e-300))
