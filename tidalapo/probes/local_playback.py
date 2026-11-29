"""FEASIBILITY PROBE 1 - local playback through WASAPI exclusive at several sample
rates with the EQ enabled.

For each test file it records, separately:
  * requested settings (device, exclusive, resampling fallback)
  * decoded source format          (mpv audio-params)
  * negotiated output format       (mpv audio-out-params)
  * exclusive-mode evidence        (mpv ao/wasapi "Accepted as ... (exclusive)")
  * the guard verdict              (matched / resampled / blocked)
  * post-EQ peak measured inside mpv (proves the EQ ran at that rate)
and compares the outcome with what the device itself reports via the native
WASAPI IsFormatSupported probe.

Windows (real test):
    python probes/probe_local_playback.py --list-devices
    python probes/probe_local_playback.py --device "wasapi/{...}" --eq "C:\\path\\to\\preset.txt"

Any OS (logic dry run, NOT a WASAPI test):
    python probes/probe_local_playback.py --ao null --exclusive no
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

from tidalapo.audio.engine import OutputSettings, PlaybackItem, RateVerdict
from tidalapo.eq import analyse, parse_apo_file, parse_apo_text
from tidalapo.eq.biquad import preset_magnitude_db
from tidalapo.tools.signals import DEFAULT_RATES, TONE_DBFS, TONE_PITCHES, write_rate_set

DEMO_EQ = """Preamp: -4 dB
Filter 1: ON LSC Fc 105 Hz Gain 3.0 dB Q 0.70
Filter 2: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41
Filter 3: ON HSC Fc 10000 Hz Gain -2.0 dB Q 0.70
"""


def load_settled(status, title: str) -> bool:
    """True once the engine has decided about the file *title*: a rate verdict, or a failure.

    The title check matters: after a blocked track the engine's last status still
    carries that track's error with ``loaded=False``, which would otherwise look
    like an immediate failure of the next file.
    """
    if status.title != title:
        return False
    return status.rate is not RateVerdict.PENDING or bool(status.error and not status.loaded)


class Waiter:
    def __init__(self):
        self.cv = threading.Condition()
        self.status = None
        self.ended = []
        self.devices = []

    def on_status(self, s):
        with self.cv:
            self.status = s
            self.cv.notify_all()

    def on_track_ended(self, reason, error):
        with self.cv:
            self.ended.append((reason, error))
            self.cv.notify_all()

    def on_devices(self, d):
        self.devices = d

    def wait(self, pred, timeout):
        end = time.monotonic() + timeout
        with self.cv:
            while not (self.status is not None and pred(self.status)):
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)
            return self.status


def list_devices(ao: str) -> None:
    from tidalapo.audio.mpv_engine import MpvEngine

    w = Waiter()
    eng = MpvEngine(OutputSettings(ao=ao), w)
    try:
        print("mpv devices:")
        for d in eng.devices():
            print(f"  {d.name:60s} {d.description}")
    finally:
        eng.shutdown()
    if sys.platform == "win32":
        from tidalapo.audio.wasapi_probe import main as probe_main

        print("\nNative WASAPI exclusive capabilities:")
        probe_main()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--ao", default="wasapi", help="mpv audio output (wasapi on Windows; null for a dry run)")
    ap.add_argument("--device", default="auto", help="mpv device name, e.g. wasapi/{GUID}")
    ap.add_argument("--exclusive", default="yes", choices=["yes", "no"])
    ap.add_argument("--allow-resampling", action="store_true")
    ap.add_argument("--eq", help="Equalizer APO preset file (default: built-in demo preset)")
    ap.add_argument("--no-eq", action="store_true")
    ap.add_argument("--files", nargs="*", help="audio files to play instead of generated tones")
    ap.add_argument("--rates", type=int, nargs="*", default=list(DEFAULT_RATES))
    ap.add_argument("--seconds", type=float, default=4.0, help="seconds to play each file")
    ap.add_argument("--out", default="probe-output", help="output folder for tones and the JSON report")
    a = ap.parse_args()

    if a.list_devices:
        list_devices(a.ao)
        return 0

    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.audio.mpv_loader import import_mpv

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    files = [Path(f) for f in a.files] if a.files else write_rate_set(out / "tones", a.rates, seconds=a.seconds + 2)

    preset = None
    if not a.no_eq:
        preset = parse_apo_file(a.eq).preset if a.eq else parse_apo_text(DEMO_EQ, "demo").preset

    native = None
    if sys.platform == "win32" and a.ao == "wasapi":
        try:
            from tidalapo.audio.wasapi_probe import probe_devices

            for caps in probe_devices():
                if a.device == "auto" or caps.mpv_name == a.device:
                    native = caps
                    break
        except Exception as exc:
            print(f"(native WASAPI probe failed: {exc})")

    settings = OutputSettings(ao=a.ao, device=a.device, exclusive=a.exclusive == "yes",
                              allow_resampling=a.allow_resampling)
    mpv = import_mpv()
    w = Waiter()
    eng = MpvEngine(settings, w)
    report = {
        "kind": "REAL WASAPI TEST" if (sys.platform == "win32" and a.ao == "wasapi") else "DRY RUN (not WASAPI)",
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "requested": asdict(settings),
        "eq": preset.name if preset else None,
        "native_device": asdict(native) if native else None,
        "tracks": [],
    }
    try:
        player = eng._player  # read-only version info for the report
        report["mpv_version"] = getattr(player, "mpv_version", None)
        report["ffmpeg_version"] = getattr(player, "ffmpeg_version", None)
    except Exception:
        pass

    print(f"== {report['kind']} ==  requested: {settings}")
    if native:
        print(f"Device: {native.friendly_name}; exclusive rates reported by WASAPI: {native.exclusive_rates}")
    try:
        if preset:
            eng.set_eq(preset, True)
        for f in files:
            w.ended.clear()
            with w.cv:
                w.status = None  # never judge this file by the previous file's (e.g. blocked) status
            eng.load(PlaybackItem(str(f), f.name))
            st = w.wait(lambda s, title=f.name: load_settled(s, title), timeout=15)
            if st is None:
                st = eng.status()
            if st.rate in (RateVerdict.MATCHED, RateVerdict.RESAMPLED):
                w.wait(lambda s: (s.position or 0) >= a.seconds or not s.loaded, timeout=a.seconds + 10)
                st = eng.status()
            src = st.source.samplerate
            expected = None
            if native and src:
                ok = native.supports_rate(src)
                expected = None if ok is None else ("matched" if ok else ("resampled" if a.allow_resampling else "blocked"))
            head = analyse(preset, src).summary() if (preset and src) else None
            expected_peak = None
            if preset and src and not a.files and src in TONE_PITCHES:
                expected_peak = TONE_DBFS + preset_magnitude_db(preset, [TONE_PITCHES[src]], src)[0]
            row = {
                "file": f.name,
                "source": asdict(st.source),
                "output": asdict(st.output),
                "current_ao": st.current_ao,
                "exclusive_state": st.exclusive.value,
                "wasapi_negotiation": st.negotiation,
                "verdict": st.rate.value,
                "expected_from_native_probe": expected,
                "consistent_with_native_probe": None if expected is None else expected == st.rate.value,
                "eq_enabled": st.eq_enabled,
                "eq_processing_rate": st.eq_processing_rate,
                "post_eq_peak_dbfs": st.post_eq_peak_dbfs,
                "expected_post_eq_peak_dbfs": expected_peak,
                "headroom": head,
                "error": st.error,
            }
            report["tracks"].append(row)
            print(f"- {f.name}: source {st.source.describe()} | output {st.output.describe()} | "
                  f"exclusive={st.exclusive.value} | verdict={st.rate.value}"
                  + (f" (native probe expected {expected})" if expected else "")
                  + (f" | EQ@{st.eq_processing_rate} peak {st.post_eq_peak_dbfs:.2f} dBFS" if st.post_eq_peak_dbfs is not None else "")
                  + (f" (reference {expected_peak:.2f})" if expected_peak is not None else "")
                  + (f"\n    ERROR: {st.error}" if st.error else ""))
            eng.stop()
            time.sleep(0.3)
        report["diagnostics"] = eng.diagnostics()
    finally:
        eng.shutdown()
    path = out / "probe_local_playback_report.json"
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"\nReport written to {path}")
    del mpv
    return 0


if __name__ == "__main__":
    sys.exit(main())
