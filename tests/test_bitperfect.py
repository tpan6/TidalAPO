"""TidalAPO's playback engine is bit-perfect with the EQ off and volume at 100 %.

Random noise (16- and 24-bit, full scale included) is played by the real MpvEngine - with its own mpv options -
to mpv's pcm output (a file) instead of a DAC, and every sample that comes out must equal the one that went in.
The meter tap (level, spectrum) is in the chain: it works in 64-bit float, and like a DAC in exclusive mode the
output is taken as 32-bit integers (16- and 24-bit samples arrive left-justified: zero padding, lossless).
WASAPI exclusive mode hands those samples to the DAC driver unchanged.
"""

from __future__ import annotations

import random
import struct
import threading
import wave
from pathlib import Path

import pytest

from tidalapo.audio.engine import OutputSettings, PlaybackItem

try:
    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.audio.mpv_loader import import_mpv

    import_mpv()
    HAVE_MPV = True
except Exception:  # pragma: no cover - environment dependent
    HAVE_MPV = False

pytestmark = pytest.mark.skipif(not HAVE_MPV, reason="libmpv not available")


def noise(path: Path, rate: int, bits: int, seconds: float = 0.6) -> list[int]:
    rnd = random.Random(rate * bits)
    n = int(rate * seconds) * 2
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    samples = [lo, hi, 0, -1] + [rnd.randint(lo, hi) for _ in range(n - 4)]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(bits // 8)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{n}h", *samples) if bits == 16
                      else b"".join(struct.pack("<i", s)[:3] for s in samples))
    return samples


class _Ended:
    def __init__(self) -> None:
        self.done = threading.Event()

    def on_status(self, _s) -> None:
        pass

    def on_track_ended(self, reason, _error) -> None:
        if reason == "eof":
            self.done.set()

    def on_devices(self, _d) -> None:
        pass


@pytest.mark.parametrize("bits,rate", [(16, 44100), (24, 96000), (24, 192000)])
def test_eq_off_volume_100_is_bit_perfect(tmp_path, bits, rate):
    src, raw = tmp_path / "noise.wav", tmp_path / "out.raw"
    samples = noise(src, rate, bits)
    listener = _Ended()
    eng = MpvEngine(OutputSettings(ao="pcm"), listener, volume=100.0,
                    extra_options={"ao_pcm_file": str(raw), "ao_pcm_waveheader": False,
                                   "audio_format": "s32"})                # (what the K11 takes)
    try:
        from tidalapo.audio.mpv_engine import soxr_available

        soxr_available(import_mpv())                          # (with SoX switched on: it must not touch this)
        eng.load(PlaybackItem(str(src), "noise"))
        assert listener.done.wait(30), "playback did not finish"
        st = eng.status()
        assert not st.eq_enabled and st.volume == 100.0
    finally:
        eng.shutdown()
    data = raw.read_bytes()
    got = struct.unpack(f"<{len(data) // 4}i", data)
    assert len(got) == len(samples)
    assert list(got) == [s << (32 - bits) for s in samples]


def test_resampling_when_unavoidable_is_sox_clean(tmp_path):
    """Exclusive mode never resamples (the DAC follows each track's rate). When resampling can't be avoided
    (shared mode; a DAC refusing a rate) TidalAPO uses SoX at very high quality where libmpv has it: a 15 kHz tone
    taken from 44.1 to 48 kHz keeps its error ~140 dB below it (FFmpeg's default resampler: ~100 dB)."""
    import math

    from tidalapo.audio.mpv_engine import RESAMPLER, soxr_available

    if not soxr_available(import_mpv()):
        pytest.skip("this libmpv has no SoX resampler (the default one is used)")
    src, raw = tmp_path / "tone.wav", tmp_path / "out.raw"
    rate, f0, n = 44100, 15000.0, 44100
    with wave.open(str(src), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(3)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<i", round(0.5 * (2 ** 23 - 1) * math.sin(2 * math.pi * f0 * i / rate)))[:3]
                               * 2 for i in range(n)))
    listener = _Ended()
    eng = MpvEngine(OutputSettings(ao="pcm", allow_resampling=True), listener, volume=100.0,
                    extra_options={"ao_pcm_file": str(raw), "ao_pcm_waveheader": False, "audio_format": "float",
                                   "audio_samplerate": 48000})
    try:
        eng.load(PlaybackItem(str(src), "tone"))                # (SoX goes on as a song opens, never mid-song)
        assert listener.done.wait(30), "playback did not finish"
        assert eng._player["audio-swresample-o"] == {"resampler": "soxr", "precision": "28"}
        assert RESAMPLER == "resampler=soxr,precision=28"
    finally:
        eng.shutdown()
    data = raw.read_bytes()
    x = struct.unpack(f"<{len(data) // 4}f", data)[0::2][4800:-4800]          # (left channel, edges skipped)
    sr = 48000.0
    s = [math.sin(2 * math.pi * f0 * i / sr) for i in range(len(x))]
    c = [math.cos(2 * math.pi * f0 * i / sr) for i in range(len(x))]
    ss, cc, sc = sum(a * a for a in s), sum(a * a for a in c), sum(a * b for a, b in zip(s, c))
    xs, xc = sum(a * b for a, b in zip(x, s)), sum(a * b for a, b in zip(x, c))
    det = ss * cc - sc * sc
    a, b = (xs * cc - xc * sc) / det, (xc * ss - xs * sc) / det
    err = math.sqrt(sum((xi - a * si - b * ci) ** 2 for xi, si, ci in zip(x, s, c)) / len(x))
    assert 20 * math.log10(err / math.sqrt((a * a + b * b) / 2)) < -130


def test_a_resampler_that_fails_is_never_used(monkeypatch):
    """The SoX check must see the tone play through: on macOS the output rate looked right while Homebrew's FFmpeg
    had no SoX - and with it switched on, even 16 -> 32-bit conversion failed (nothing played)."""
    from tidalapo.audio import mpv_engine

    monkeypatch.setattr(mpv_engine, "_SOXR", None)
    monkeypatch.setattr(mpv_engine, "RESAMPLER", "resampler=nosuchengine")
    assert mpv_engine.soxr_available(import_mpv()) is False
