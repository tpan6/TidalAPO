"""FEASIBILITY PROBE 2 - TIDAL authentication and full-length playback route.

UNOFFICIAL: uses tidalapi (private TIDAL endpoints). Run it on your own
machine with your own subscription. Your password is never requested: login
happens in your browser. Nothing secret is printed (stream URLs and tokens
are redacted / never shown).

Steps:
 1. Browser login (device-code link by default, --pkce for the Hi-Res capable flow).
    Device-code sessions have been observed to receive lossy AAC only; use --pkce for FLAC.
 2. Pick a track (--track-id, or the first result of --search).
 3. Request a stream at --quality and report what TIDAL actually delivered
    (manifest type, codec, sample rate, bit depth, encryption/DRM checks).
 4. --verify-full-length (default): decode the entire stream with mpv's null
    output as fast as possible and compare the decoded length with the track
    length (a 30 s result means a preview, not full-length access).
 5. --play: play it through WASAPI exclusive on --device with --eq.

Examples:
    python probes/probe_tidal.py --search "Daft Punk Giorgio by Moroder"
    python probes/probe_tidal.py --pkce --quality HI_RES_LOSSLESS --track-id 77640617 --play --device "wasapi/{...}"
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from pathlib import Path

from tidalapo.audio.engine import OutputSettings, PlaybackItem, RateVerdict
from tidalapo.logsafe import redact, setup_logging


class _Waiter:
    def __init__(self):
        self.cv = threading.Condition()
        self.status = None
        self.ended = []

    def on_status(self, s):
        with self.cv:
            self.status = s
            self.cv.notify_all()

    def on_track_ended(self, reason, error):
        with self.cv:
            self.ended.append((reason, error))
            self.cv.notify_all()

    def on_devices(self, d):
        pass

    def wait(self, pred, timeout):
        end = time.monotonic() + timeout
        with self.cv:
            while not pred(self):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self.cv.wait(left)
            return True


def lossy_downgrade_note(info, requested_quality: str, pkce: bool) -> str | None:
    """Explain a lossless request answered with a lossy stream (None if there is nothing to say)."""
    if info is None or not info.lossy or requested_quality not in ("LOSSLESS", "HI_RES_LOSSLESS"):
        return None
    note = f"TIDAL delivered a lossy stream ({info.describe()}) although {requested_quality} was requested."
    if not pkce:
        note += (" Device-code logins have been observed to receive AAC only;"
                 " use the PKCE login (--pkce / 'Log in for Hi-Res (PKCE)') for FLAC.")
    return note


def verify_full_length(item: PlaybackItem, expected: float | None, timeout: float = 600.0) -> dict:
    """Decode the whole item with mpv's null output (untimed, faster than real time).

    ``keep-open=yes`` makes mpv stop *at* the end instead of unloading the file, so
    the final position and the decoded format can be read reliably afterwards.
    """
    from tidalapo.audio.mpv_loader import create_player, import_mpv

    mpv = import_mpv()
    ended: list[dict] = []
    p = create_player(mpv, ao="null", ao_null_untimed=True, video=False, ytdl=False, keep_open="yes", idle=True,
                      load_scripts=False, input_default_bindings=False, cache="yes")
    p.register_event_callback(lambda ev: ended.append(ev.as_dict(decoder=mpv.lazy_decoder))
                              if ev.as_dict(decoder=mpv.lazy_decoder).get("event") == "end-file" else None)
    started = time.monotonic()
    pos = rate = duration = None
    reason, error = "timeout", None
    try:
        p.loadfile(item.url)
        while time.monotonic() - started < timeout:
            time.sleep(0.2)
            if ended:
                reason, error = str(ended[-1].get("reason")), ended[-1].get("file_error")
                break
            if p.eof_reached:
                reason = "eof"
                break
        pos, duration = p.time_pos, p.duration
        params = p.audio_params or {}
        rate = params.get("samplerate")
    finally:
        p.terminate()
    decoded = float(pos or 0.0)
    result = {
        "end_reason": reason,
        "error": error,
        "decoded_seconds": round(decoded, 2),
        "container_duration": duration,
        "decoded_sample_rate": rate,
        "expected_seconds": expected,
        "decode_wall_time": round(time.monotonic() - started, 1),
    }
    if expected:
        result["full_length"] = reason == "eof" and decoded / expected > 0.97
        result["looks_like_preview"] = reason == "eof" and decoded <= 35 and expected > 45
    return result


def play_exclusive(item: PlaybackItem, device: str, eq_path: str | None, seconds: float, allow_resampling: bool) -> dict:
    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.eq import parse_apo_file

    w = _Waiter()
    eng = MpvEngine(OutputSettings(ao="wasapi", device=device, exclusive=True, allow_resampling=allow_resampling), w)
    try:
        if eq_path:
            eng.set_eq(parse_apo_file(eq_path).preset, True)
        eng.load(item)
        w.wait(lambda x: x.status is not None and (x.status.rate is not RateVerdict.PENDING or bool(x.ended)), 30)
        st = eng.status()
        if st.rate in (RateVerdict.MATCHED, RateVerdict.RESAMPLED):
            w.wait(lambda x: (x.status.position or 0) >= seconds or bool(x.ended), seconds + 30)
            st = eng.status()
        return {
            "source": asdict(st.source), "output": asdict(st.output), "exclusive": st.exclusive.value,
            "negotiation": st.negotiation, "verdict": st.rate.value, "eq_enabled": st.eq_enabled,
            "eq_processing_rate": st.eq_processing_rate, "post_eq_peak_dbfs": st.post_eq_peak_dbfs,
            "error": st.error, "diagnostics": eng.diagnostics(),
        }
    finally:
        eng.shutdown()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pkce", action="store_true", help="use the PKCE browser login (required for Hi-Res per tidalapi)")
    ap.add_argument("--use-saved", action="store_true", help="reuse a session saved by TidalAPO in the OS credential store")
    ap.add_argument("--remember", action="store_true", help="save the session in the OS credential store")
    ap.add_argument("--quality", default="HI_RES_LOSSLESS", choices=["HI_RES_LOSSLESS", "LOSSLESS", "HIGH", "LOW"])
    ap.add_argument("--track-id")
    ap.add_argument("--search", default="Miles Davis So What")
    ap.add_argument("--no-verify-full-length", action="store_true")
    ap.add_argument("--play", action="store_true")
    ap.add_argument("--device", default="auto")
    ap.add_argument("--eq")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--allow-resampling", action="store_true")
    ap.add_argument("--out", default="probe-output")
    a = ap.parse_args()
    setup_logging()

    from tidalapo.auth.token_store import MemoryTokenStore, default_token_store
    from tidalapo.providers.base import ProviderError
    from tidalapo.providers.tidal_unofficial import TidalUnofficialProvider

    store = (default_token_store() if (a.remember or a.use_saved)
             else MemoryTokenStore(reason="not saved - pass --remember to keep the login"))
    provider = TidalUnofficialProvider(store, quality=a.quality)
    report: dict = {"kind": "REAL TIDAL INTEGRATION TEST (unofficial tidalapi)", "platform": platform.platform(),
                    "requested_quality": a.quality, "token_store": store.describe()}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        if a.use_saved and provider.restore_session():
            print("Restored saved session.")
        elif a.pkce:
            ch = provider.start_pkce_login()
            print(ch.instructions)
            print(f"\nLogin URL:\n{ch.url}\n")
            webbrowser.open(ch.url)
            redirect = input("Paste the full address of the 'Oops' page here: ")
            if not provider.complete_pkce_login(redirect):
                print("PKCE login failed.")
                return 1
        else:
            ch, fut = provider.start_device_login()
            print(ch.instructions)
            print(f"\nOpen: {ch.url}   (code {ch.user_code}, expires in {ch.expires_in:.0f} s)\n")
            webbrowser.open(ch.url)
            print("Waiting for you to approve the login in the browser...")
            if not fut.result(timeout=(ch.expires_in or 300) + 30):
                print("Login was not completed.")
                return 1
        report["account"] = provider.account_summary()
        print(report["account"])

        if a.track_id:
            # Look the track up so its length is known (needed for the full-length verdict).
            track = provider.track(str(a.track_id))
        else:
            res = provider.search(a.search, limit=5)
            if not res.tracks:
                print("Search returned no tracks.")
                return 1
            track = res.tracks[0]
        length = f"{track.duration:.0f} s" if track.duration else "unknown"
        print(f"Track: {track.display}  (TIDAL id {track.id}, length {length}, catalogue quality {track.quality_hint})")
        report["track"] = {"id": track.id, "title": track.display, "duration": track.duration, "catalogue_quality": track.quality_hint}

        item = provider.resolve(track)
        info = item.stream_info
        report["stream"] = (asdict(info) | {"lossy": info.lossy}) if info else None
        print(f"Stream delivered: {info.describe() if info else '-'}  via {info.delivery if info else '?'}"
              f"  (requested {a.quality})  - encryption/DRM checks passed")
        note = lossy_downgrade_note(info, a.quality, pkce=bool(a.pkce or "PKCE" in report["account"]))
        if note:
            report["downgraded_to_lossy"] = True
            print(f"  NOTE: {note}")

        if not a.no_verify_full_length:
            print("Decoding the complete stream (null output, faster than real time)...")
            fl = verify_full_length(item, track.duration or (info.expected_duration if info else None))
            report["full_length_check"] = fl
            print(f"  decoded {fl['decoded_seconds']} s of {fl['expected_seconds']} s at "
                  f"{fl['decoded_sample_rate']} Hz -> end={fl['end_reason']}"
                  + ("  FULL LENGTH CONFIRMED" if fl.get("full_length") else "")
                  + ("  ** ONLY A PREVIEW **" if fl.get("looks_like_preview") else "")
                  + (f"  error: {fl['error']}" if fl.get("error") else ""))

        if a.play:
            item = provider.resolve(track)  # fresh signed URL
            print(f"Playing {a.seconds:.0f} s through WASAPI exclusive on {a.device} ...")
            pl = play_exclusive(item, a.device, a.eq, a.seconds, a.allow_resampling)
            report["playback"] = pl
            print(f"  source {pl['source'].get('samplerate')} Hz -> output {pl['output'].get('samplerate')} Hz, "
                  f"exclusive={pl['exclusive']}, verdict={pl['verdict']}, EQ={pl['eq_enabled']}"
                  + (f"  error: {pl['error']}" if pl.get("error") else ""))
            if item.cleanup:
                item.cleanup()
    except ProviderError as exc:
        report["error"] = str(exc)
        print(f"BLOCKED: {exc}")
        return 2
    except Exception as exc:
        report["error"] = redact(f"{type(exc).__name__}: {exc}")
        print(f"FAILED: {report['error']}")
        return 3
    finally:
        provider.shutdown()
        path = out / "probe_tidal_report.json"
        path.write_text(redact(json.dumps(report, indent=2, default=str)), encoding="utf-8")
        print(f"Report written to {path} (redacted)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
