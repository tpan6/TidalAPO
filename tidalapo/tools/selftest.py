"""Non-interactive self-test (CI and the portable build: ``TidalAPO-cli self-test``).

Checks that the bundle is complete and the software path works end-to-end
WITHOUT audio hardware: libmpv loads, the EQ graph is accepted by mpv's
libavfilter, a generated tone plays through mpv's null output with the
expected post-EQ level at two sample rates, and (on Windows) the native WASAPI
probe and the credential store backend can be queried. It does not prove
exclusive output on a DAC - see docs/HARDWARE_CHECKLIST.md for that.
"""

from __future__ import annotations

import platform
import sys
import tempfile
import threading
import time
from pathlib import Path


def _check(name: str, fn) -> bool:
    try:
        detail = fn()
        print(f"[ OK ] {name}" + (f": {detail}" if detail else ""))
        return True
    except Exception as exc:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
        return False


def run() -> int:
    print(f"TidalAPO self-test on {platform.platform()} / Python {sys.version.split()[0]}")
    results: list[bool] = []

    def qt():
        import PySide6
        from PySide6 import QtCore

        return f"PySide6 {PySide6.__version__}, Qt {QtCore.qVersion()}"

    results.append(_check("PySide6 import", qt))

    def libmpv():
        from tidalapo.audio.mpv_loader import create_player, import_mpv

        mpv = import_mpv()
        p = create_player(mpv, ao="null", video=False, load_scripts=False)
        try:
            return f"{p.mpv_version}, FFmpeg {p.ffmpeg_version}"
        finally:
            p.terminate()

    results.append(_check("libmpv load", libmpv))

    def tidalapi_import():
        import tidalapi

        return f"tidalapi {tidalapi.__version__}"

    results.append(_check("tidalapi import", tidalapi_import))

    def eq_playback():
        from tidalapo.audio.engine import OutputSettings, PlaybackItem, RateVerdict
        from tidalapo.audio.mpv_engine import MpvEngine
        from tidalapo.eq import parse_apo_text
        from tidalapo.tools.signals import write_tone_wav

        preset = parse_apo_text("Preamp: 0 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1.41\n", "selftest").preset
        cv = threading.Condition()
        box: dict = {}

        class L:
            def on_status(self, s):
                with cv:
                    box["s"] = s
                    cv.notify_all()

            def on_track_ended(self, r, e):
                pass

            def on_devices(self, d):
                pass

        out = []
        with tempfile.TemporaryDirectory() as td:
            eng = MpvEngine(OutputSettings(ao="null", exclusive=False), L())
            try:
                eng.set_eq(preset, True)
                for rate in (44100, 96000):
                    f = write_tone_wav(Path(td) / f"t{rate}.wav", rate, 1.5, 1000.0, -20.0)
                    eng.load(PlaybackItem(str(f), f.name))
                    end = time.monotonic() + 10
                    with cv:
                        while time.monotonic() < end:
                            s = box.get("s")
                            if (s and s.rate is RateVerdict.MATCHED and s.source.samplerate == rate
                                    and s.post_eq_peak_dbfs is not None and (s.position or 0) > 0.5):
                                break
                            cv.wait(0.2)
                    s = box["s"]
                    if s.source.samplerate != rate or s.rate is not RateVerdict.MATCHED:
                        raise RuntimeError(f"rate check failed at {rate}: {s.rate} {s.source} {s.output}")
                    if s.post_eq_peak_dbfs is None or abs(s.post_eq_peak_dbfs + 14.0) > 0.1:
                        raise RuntimeError(f"unexpected post-EQ level at {rate}: {s.post_eq_peak_dbfs}")
                    out.append(f"{rate} Hz -> {s.post_eq_peak_dbfs:.2f} dBFS")
            finally:
                eng.shutdown()
        return "; ".join(out) + " (expected -14.00)"

    results.append(_check("EQ + rate following through libmpv (null output)", eq_playback))

    def loudness_measuring():
        """What the background loudness measuring runs: EBU R128 through mpv's filters (a -20 dBFS tone: -20 LUFS)."""
        from tidalapo.audio.loudness import _r128
        from tidalapo.audio.mpv_loader import StreamOpener, create_player, import_mpv
        from tidalapo.tools.signals import write_tone_wav

        mpv = import_mpv()
        with tempfile.TemporaryDirectory() as td:
            f = write_tone_wav(Path(td) / "r128.wav", 48000, 4.0, 1000.0, -20.0)
            p = create_player(mpv, ao="null", ao_null_untimed=True, video=False, idle=True, load_scripts=False,
                              keep_open=True, af="@raw:lavfi=[ebur128=peak=true:metadata=1]")
            opener = StreamOpener(mpv, p)
            try:
                opener.load(str(f))
                end, started, got = time.monotonic() + 15, False, None
                while time.monotonic() < end:
                    time.sleep(0.05)
                    started = started or not p.idle_active
                    if started and p.eof_reached:
                        got = _r128(getattr(p, "af-metadata/raw", None))
                        break
            finally:
                p.terminate()
                opener.release()
        if got is None or abs(got[0] + 20.0) > 0.3:
            raise RuntimeError(f"unexpected loudness: {got}")
        return f"{got[0]:.1f} LUFS, true peak {got[1]:.1f} dBTP (expected -20.0 LUFS)"

    results.append(_check("loudness measuring (EBU R128 through libmpv)", loudness_measuring))

    def resampler():
        from tidalapo.audio.mpv_engine import soxr_available
        from tidalapo.audio.mpv_loader import import_mpv

        return ("SoX, very high quality" if soxr_available(import_mpv())
                else "FFmpeg's default (this libmpv has no SoX)") + " - used only when resampling can't be avoided"

    results.append(_check("resampler", resampler))

    def keyring_backend():
        import keyring

        b = keyring.get_keyring()
        return f"{type(b).__module__}.{type(b).__qualname__}"

    results.append(_check("credential store backend", keyring_backend))

    if sys.platform == "win32":
        def wasapi():
            from tidalapo.audio.wasapi_probe import probe_devices

            devs = probe_devices()
            return f"{len(devs)} active render endpoint(s): " + ", ".join(
                f"{d.friendly_name} [{', '.join(str(r) for r in d.exclusive_rates)}]" for d in devs)

        results.append(_check("native WASAPI probe (read-only)", wasapi))

    ok = all(results)
    print("SELF-TEST " + ("PASSED" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
