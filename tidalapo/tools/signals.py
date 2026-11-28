"""Pure-Python test-signal generator (no numpy/ffmpeg needed, works on Windows).

Used by the feasibility probes, the in-app "test tones" helper and the tests.
"""

from __future__ import annotations

import argparse
import math
import struct
import wave
from pathlib import Path

DEFAULT_RATES = (44100, 48000, 88200, 96000, 176400, 192000)
#: Tone pitch per rate (different pitches make rate changes audible).
TONE_PITCHES = {44100: 440.0, 48000: 494.0, 88200: 554.0, 96000: 587.0, 176400: 659.0, 192000: 698.0}
TONE_DBFS = -12.0


def write_tone_wav(path: str | Path, rate: int, seconds: float = 5.0, freq: float = 1000.0,
                   dbfs: float = -12.0, bits: int = 24, channels: int = 2, fade_s: float = 0.02) -> Path:
    """Write a stereo sine tone as integer PCM WAV."""
    if bits not in (16, 24, 32):
        raise ValueError("bits must be 16, 24 or 32")
    path = Path(path)
    n = int(round(rate * seconds))
    amp = 10.0 ** (dbfs / 20.0)
    full = float((1 << (bits - 1)) - 1)
    width = bits // 8
    fade_n = max(1, int(rate * fade_s))
    w = 2.0 * math.pi * freq / rate
    frames = bytearray()
    for i in range(n):
        g = amp
        if i < fade_n:
            g *= i / fade_n
        elif i >= n - fade_n:
            g *= (n - 1 - i) / fade_n
        v = int(round(math.sin(w * i) * g * full))
        if bits == 24:
            sample = (v & 0xFFFFFF).to_bytes(3, "little")
        else:
            sample = struct.pack("<h" if bits == 16 else "<i", v)
        frames += sample * channels
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(bytes(frames))
    return path


def write_rate_set(directory: str | Path, rates=DEFAULT_RATES, seconds: float = 6.0) -> list[Path]:
    """One tone per rate; the pitch differs per rate so rate changes are audible."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for r in rates:
        out.append(write_tone_wav(directory / f"tone_{r}Hz_24bit.wav", r, seconds,
                                  TONE_PITCHES.get(r, 1000.0), dbfs=TONE_DBFS))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Write 24-bit stereo test tones at several sample rates")
    ap.add_argument("directory")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--rates", type=int, nargs="*", default=list(DEFAULT_RATES))
    a = ap.parse_args()
    for p in write_rate_set(a.directory, a.rates, a.seconds):
        print(p)


if __name__ == "__main__":
    main()
