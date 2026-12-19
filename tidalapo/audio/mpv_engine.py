"""libmpv implementation of :class:`PlaybackEngine`.

Key behaviours (all verified against mpv's source and with libmpv tests):

* WASAPI exclusive output on a user-selected device (``ao=wasapi``,
  ``audio-device=wasapi/{GUID}``, ``audio-exclusive=yes``).
* ``audio-samplerate`` stays 0 (follow the decoded rate) and
  ``gapless-audio=no`` so the device is closed/reopened for every track; with
  ``gapless-audio=yes`` mpv keeps the *first* track's rate for the playlist.
* Every track is opened **paused**. mpv initialises the audio output while
  paused, so the negotiated format (``audio-out-params``) can be compared with
  the decoded format (``audio-params``) before a single sample is played.
  mpv's WASAPI exclusive code silently picks another supported rate and
  resamples when the device rejects the source rate; the guard turns that into
  a hard stop unless the user enabled the labelled resampling fallback.
* Exclusive mode is reported as *confirmed* only when mpv's WASAPI output logs
  ``Accepted as ... (exclusive)``.
* The EQ is an ``af`` lavfi graph (native, 64-bit float). libavfilter recomputes
  the coefficients whenever mpv reconfigures the graph for a new rate.
* No dropouts: mpv reads up to a minute ahead (``STREAM_CACHE``) and, in exclusive
  mode, gives the device a 50 ms buffer instead of Windows' 10 ms default
  (``EXCLUSIVE_BUFFER_US``; a device that refuses it is reopened with the default).
* All mpv commands run on one worker thread; the UI thread never blocks.
"""

from __future__ import annotations

import collections
import logging
import math
import queue
import threading
import time
from dataclasses import replace
from typing import Any, Callable

from tidalapo.eq.lavfi import EQ_LABEL, LEVEL_LABEL, SPECTRUM_BANDS, build_chain
from tidalapo.eq.model import EqPreset
from tidalapo.logsafe import redact

from .engine import (
    AudioDevice,
    AudioFormat,
    DeviceState,
    EngineListener,
    EngineStatus,
    ExclusiveState,
    OutputSettings,
    PlaybackEngine,
    PlaybackItem,
    RateVerdict,
)
from .mpv_loader import StreamOpener, create_player, import_mpv
from .rate_guard import WasapiNegotiation, blocked_message, classify_log, evaluate_rate, parse_wasapi_accepted

log = logging.getLogger(__name__)
mpv_log = logging.getLogger("tidalapo.mpv")

GUARD_TIMEOUT_S = 30.0
EXCLUSIVE_EVIDENCE_GRACE_S = 1.0
TICK_S = 1 / 60                 # (the spectrum display reads the meter tap about this often)
PEAK_POLL_S = 0.25
#: The filters run this far ahead of what is heard (mpv's ~0.2 s output buffer + the device's): the live level
#: is reported this much later, so the meter moves with the music.
LEVEL_LEAD_S = 0.25
#: Read up to a minute ahead of playback. TIDAL's hi-res streams reach mpv as a local .mpd playlist whose chunks
#: are downloaded as they play: for a local file ``cache=auto`` leaves the cache off and mpv read only ~1 s ahead,
#: so any chunk that took longer than that to arrive was a dropout (a click).
STREAM_CACHE = {"cache": "yes", "cache_secs": 60, "demuxer_max_bytes": "64MiB", "demuxer_max_back_bytes": "16MiB"}
#: The device buffer in WASAPI exclusive mode, in microseconds. Windows' default (10 ms for a USB DAC) gives mpv's
#: audio thread ~10 ms to refill it, and any driver that holds the CPU longer is a click; 50 ms rides that out
#: (pause and seek react 40 ms later). A device that refuses it gets Windows' default instead.
EXCLUSIVE_BUFFER_US = 50_000
#: Resampling - only when it can't be avoided (shared mode; a DAC that refuses a track's rate): SoX at very high
#: quality. Its error sits ~140 dB below the music (measured, 44.1 -> 48 kHz) instead of the default's ~100 dB.
#: Used only where this libmpv's FFmpeg has SoX (soxr_available: a missing engine would stop playback).
RESAMPLER = "resampler=soxr,precision=28"
_SOXR: bool | None = None
_SOXR_LOCK = threading.Lock()


def soxr_available(mpv_module: Any) -> bool:
    """Does this libmpv resample with SoX? Checked once: a short tone resampled 44.1 -> 48 kHz must play to its
    end with no resampler error. (The output rate alone isn't enough: macOS reported 48 kHz even though Homebrew's
    FFmpeg has no SoX and every conversion then failed.)"""
    global _SOXR
    with _SOXR_LOCK:
        if _SOXR is None:
            ended, errors, reasons = threading.Event(), [], []

            def on_log(level: str, prefix: str, text: str) -> None:
                if level in ("fatal", "error"):
                    errors.append(f"{prefix}: {text.strip()}")

            def on_event(event: Any) -> None:
                try:
                    data = event.as_dict(decoder=mpv_module.lazy_decoder)
                except Exception:
                    return
                if data.get("event") == "end-file":
                    reasons.append(str(data.get("reason") or ""))
                    ended.set()

            try:
                p = create_player(mpv_module, ao="null", ao_null_untimed=True, audio_samplerate=48000,
                                  audio_swresample_o=RESAMPLER, video=False, idle=True, load_scripts=False,
                                  log_handler=on_log, loglevel="error")
                p.register_event_callback(on_event)
                p.play("av://lavfi:sine=frequency=1000:sample_rate=44100:duration=0.3")
                ended.wait(10)
                p.terminate()
            except Exception:
                log.debug("SoX resampler check failed", exc_info=True)
            _SOXR = reasons == ["eof"] and not errors
            log.debug("SoX resampler %s", "available" if _SOXR else
                      f"unavailable (FFmpeg's default resampler): {reasons} {errors[:2]}")
        return _SOXR


#: Device-open errors that have nothing to do with the buffer size (no point retrying with the default buffer).
_NOT_BUFFER_ERRORS = ("AUDCLNT_E_DEVICE_IN_USE", "AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED", "AUDCLNT_E_DEVICE_INVALIDATED",
                      "0x8889000a", "0x8889000e", "0x88890004")
STATUS_MIN_INTERVAL_S = 0.2
_STOP = object()

_END_ERRORS = {
    "audio output initialization failed": "The audio output could not be opened.",
    "unrecognized file format": "The file/stream format was not recognised.",
    "loading failed": "The file or stream could not be opened.",
    "no audio or video data played": "No audio could be decoded from this file/stream.",
}


def _true_peak_from_metadata(md: Any) -> float | None:
    """ebur128's ``lavfi.r128.true_peak`` (linear, the song's highest) in dBTP."""
    if not isinstance(md, dict) or md.get("lavfi.r128.true_peak") is None:
        return None
    try:
        v = float(md["lavfi.r128.true_peak"])
    except (TypeError, ValueError):
        return None
    return 20.0 * math.log10(v) if v > 0 else -math.inf


def _db(raw: Any) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _tap_levels(md: Any) -> tuple[float | None, tuple[float, ...] | None]:
    """(the live level: the louder channel's peak, the spectrum: RMS per band) from the meter tap's metadata
    (see lavfi.level_monitor_lavfi: channels 1-2 the music, 3 + i band i)."""
    if not isinstance(md, dict):
        return None, None
    peaks = [p for p in (_db(md.get("lavfi.astats.1.Peak_level")), _db(md.get("lavfi.astats.2.Peak_level")))
             if p is not None]
    bands = tuple(_db(md.get(f"lavfi.astats.{i + 3}.RMS_level")) for i in range(len(SPECTRUM_BANDS)))
    return (max(peaks) if peaks else None), (None if None in bands else bands)   # type: ignore[return-value]


def _peak_from_metadata(md: Any) -> float | None:
    if not isinstance(md, dict):
        return None
    raw = md.get("lavfi.astats.Overall.Peak_level")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


class MpvEngine(PlaybackEngine):
    def __init__(
        self,
        settings: OutputSettings,
        listener: EngineListener,
        *,
        volume: float = 100.0,
        extra_options: dict[str, Any] | None = None,
        mpv_module: Any = None,
    ) -> None:
        self._mpv = mpv_module or import_mpv()
        self._listener = listener
        self._lock = threading.RLock()
        self._settings = settings
        self._extra = dict(extra_options or {})
        self._status = EngineStatus(
            requested=settings,
            volume=float(volume),
            exclusive=ExclusiveState.REQUESTED if settings.exclusive else ExclusiveState.NOT_REQUESTED,
        )
        self._eq_preset: EqPreset | None = None
        self._eq_enabled = False
        self._item: PlaybackItem | None = None
        self._retired: list[Callable[[], None]] = []
        self._entry_id: int | None = None
        self._awaiting_start = False
        self._guard_pending = False
        self._guard_started = 0.0
        self._output_seen_at: float | None = None
        self._autoplay = True
        self._pending_seek: float | None = None
        self._negotiation: WasapiNegotiation | None = None
        self._negotiation_trace: collections.deque[str] = collections.deque(maxlen=60)
        self._log_tail: collections.deque[str] = collections.deque(maxlen=300)
        self._devices: list[AudioDevice] = []
        self._devices_known = False
        self._seen_selected = False
        self._last_emit = 0.0
        self._last_peak_poll = 0.0
        self._levels: collections.deque[tuple[float, float]] = collections.deque(maxlen=120)  # (when, dBFS)
        self._bands: collections.deque[tuple[float, tuple[float, ...]]] = collections.deque(maxlen=120)
        self._spectrum: tuple[float, ...] | None = None    # what's heard now, per SPECTRUM_BANDS (dBFS RMS)
        self._has_eq_graph = False
        self._dirty = False
        self._closed = False
        self._cmds: queue.Queue[Any] = queue.Queue()
        self._big_buffer_ok = False      # this libmpv has wasapi-exclusive-buffer
        self._big_buffer = False         # EXCLUSIVE_BUFFER_US in use (False: Windows' default device buffer)
        self._buffer_retry = False       # the device refused it: reopen this track with the default buffer
        self._player = self._create_player(settings, volume)
        self._opener = StreamOpener(self._mpv, self._player)
        self._soxr = "audio_swresample_o" in self._extra   # (True: settled - set by the caller, or applied)
        if not self._soxr:                       # (checked in the background; used from the next song opened)
            threading.Thread(target=soxr_available, args=(self._mpv,), name="tidalapo-soxr", daemon=True).start()
        # Read once synchronously: makes device presence known before the first load
        # (mpv also enables hotplug notification on the first read of this property).
        try:
            self._on_device_list("audio-device-list", self._player.audio_device_list)
        except Exception:
            log.debug("initial device list read failed", exc_info=True)
        self._worker = threading.Thread(target=self._run, name="tidalapo-engine", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ setup
    def _create_player(self, s: OutputSettings, volume: float) -> Any:
        opts: dict[str, Any] = dict(
            ao=s.ao,
            audio_device=s.device,
            audio_exclusive=s.exclusive,
            gapless_audio=s.gapless,
            audio_samplerate=0,          # follow the decoded rate - never force a rate
            audio_channels="stereo",
            audio_pitch_correction=False,
            replaygain="no",
            volume_max=100,              # never boost above unity (would clip)
            volume=float(volume),
            video=False,
            ytdl=False,
            idle=True,
            load_scripts=False,
            input_default_bindings=False,
            audio_fallback_to_null=False,  # never silently switch to a null/other output
            network_timeout=30,
            pause=True,
            af=build_chain(None),        # the meter tap (level, spectrum): measures, changes no sample
            **STREAM_CACHE,
        )
        opts.update(self._extra)
        player = create_player(self._mpv, log_handler=self._on_log, loglevel="v", **opts)
        if s.ao == "wasapi" and "wasapi_exclusive_buffer" not in self._extra:
            try:
                player["wasapi-exclusive-buffer"] = str(EXCLUSIVE_BUFFER_US)
                self._big_buffer_ok = self._big_buffer = True
            except Exception:                # (an older libmpv without the option: Windows' default)
                log.debug("wasapi-exclusive-buffer not supported by this libmpv", exc_info=True)
        for name in ("audio-params", "audio-out-params", "current-ao", "pause", "duration", "volume"):
            player.observe_property(name, self._on_property)
        player.observe_property("time-pos", self._on_time_pos)
        player.observe_property("audio-device-list", self._on_device_list)
        player.register_event_callback(self._on_event)
        return player

    # ------------------------------------------------------------- public API
    def load(self, item: PlaybackItem, start: float = 0.0, autoplay: bool = True) -> None:
        self._submit(lambda: self._do_load(item, start, autoplay))

    def reload(self, autoplay: bool = True) -> None:
        """Reopen the current item at the current position (device retry/reconnect)."""
        def run() -> None:
            with self._lock:
                item, pos = self._item, self._status.position or 0.0
            if item is not None:
                self._do_load(item, pos, autoplay)
        self._submit(run)

    def play(self) -> None:
        def run() -> None:
            with self._lock:
                needs_reload = self._status.needs_reload
                item, pos = self._item, self._status.position or 0.0
                guarded = self._guard_pending
            if needs_reload and item is not None:
                self._do_load(item, pos, True)
            elif guarded:
                with self._lock:
                    self._autoplay = True  # unpause once verified
            else:
                self._set_paused(False)
        self._submit(run)

    def pause(self) -> None:
        def run() -> None:
            with self._lock:
                self._autoplay = False
            self._set_paused(True)
        self._submit(run)

    def stop(self) -> None:
        def run() -> None:
            with self._lock:
                self._guard_pending = False
                item, self._item = self._item, None
                self._status = replace(self._status, loaded=False, paused=True, position=None, duration=None,
                                       source=AudioFormat(), output=AudioFormat(), rate=RateVerdict.PENDING,
                                       needs_reload=False, post_eq_peak_dbfs=None, level_dbfs=None,
                                       true_peak_dbfs=None)
            self._player.command("stop")
            if item and item.cleanup:
                self._retired.append(item.cleanup)
            self._run_retired()
            self._mark_dirty(force=True)
        self._submit(run)

    def seek(self, seconds: float) -> None:
        def run() -> None:
            if self._status.loaded:
                self._player.command("seek", f"{max(0.0, seconds):.3f}", "absolute+exact")
        self._submit(run)

    def set_volume(self, volume: float) -> None:
        v = min(100.0, max(0.0, float(volume)))
        self._submit(lambda: setattr(self._player, "volume", v))

    def set_eq(self, preset: EqPreset | None, enabled: bool, gain_db: float = 0.0) -> None:
        """The EQ (*preset* when *enabled*) and the loudness-matching *gain_db* (joins the EQ's preamp: one
        gain stage). The meter tap is always there; it changes no sample."""
        def run() -> None:
            eq = preset if (enabled and preset is not None) else None
            gain = round(float(gain_db), 2)
            af = build_chain(eq, gain)
            try:
                self._player.af = af
            except Exception as exc:  # invalid graph etc.
                self._set_error(f"Could not apply the EQ: {redact(exc)}")
                return
            self._levels.clear()
            self._bands.clear()
            self._spectrum = None
            with self._lock:
                self._eq_preset, self._eq_enabled = preset, eq is not None
                self._has_eq_graph = eq is not None or gain != 0.0
                self._status = replace(
                    self._status,
                    eq_enabled=eq is not None,
                    eq_name=preset.name if preset else None,
                    eq_processing_rate=self._status.source.samplerate if eq is not None else None,
                    post_eq_peak_dbfs=None, level_dbfs=None, true_peak_dbfs=None, match_gain_db=gain,
                )
            self._mark_dirty(force=True)
        self._submit(run)

    def spectrum(self) -> tuple[float, ...] | None:
        """What's heard right now per SPECTRUM_BANDS (dBFS RMS), or None (not playing). Cheap: read it every
        frame."""
        return self._spectrum

    def apply_output_settings(self, settings: OutputSettings) -> None:
        """Store new *requested* settings. They apply when the output is next opened;
        a loaded track is flagged ``needs_reload`` so the controller can reopen it."""
        def run() -> None:
            p = self._player
            p["audio-exclusive"] = settings.exclusive
            p["gapless-audio"] = settings.gapless
            if settings.device != self._settings.device:
                p["audio-device"] = settings.device
                if self._big_buffer_ok and not self._big_buffer:      # (another device may well accept it)
                    p["wasapi-exclusive-buffer"] = str(EXCLUSIVE_BUFFER_US)
                    self._big_buffer = True
            with self._lock:
                self._settings = settings
                self._status = replace(self._status, requested=settings,
                                       needs_reload=self._status.loaded or self._status.needs_reload)
            self._mark_dirty(force=True)
        self._submit(run)

    def devices(self) -> list[AudioDevice]:
        with self._lock:
            return list(self._devices)

    def status(self) -> EngineStatus:
        with self._lock:
            return self._status

    def is_playing(self) -> bool:
        with self._lock:
            if self._guard_pending and self._status.loaded:
                return self._autoplay      # held paused while the output is verified; unpauses after if True
            return self._status.loaded and not self._status.paused

    def diagnostics(self) -> str:
        with self._lock:
            lines = ["== WASAPI format negotiation (mpv ao/wasapi) =="]
            lines += list(self._negotiation_trace) or ["(none yet)"]
            lines += ["", "== recent mpv log (redacted) =="]
            lines += list(self._log_tail)
        return "\n".join(lines)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cmds.put(_STOP)
        self._worker.join(timeout=3)
        try:
            self._player.command("stop")
        except Exception:
            pass
        try:
            self._player.terminate()
        except Exception:
            log.debug("mpv terminate failed", exc_info=True)
        self._opener.release()
        if self._item and self._item.cleanup:
            self._retired.append(self._item.cleanup)
        self._run_retired()

    # --------------------------------------------------------------- worker
    def _submit(self, fn: Callable[[], None]) -> None:
        if not self._closed:
            self._cmds.put(fn)

    def _run(self) -> None:
        while True:
            try:
                fn = self._cmds.get(timeout=TICK_S)
            except queue.Empty:
                fn = None
            if fn is _STOP:
                return
            try:
                if fn is not None:
                    fn()
                self._tick()
            except Exception as exc:
                if self._closed:
                    return
                log.error("engine action failed: %s", redact(exc), exc_info=True)
                self._set_error(f"Playback engine error: {redact(exc)}")

    def _tick(self) -> None:
        if self._guard_pending:
            self._check_guard()
        now = time.monotonic()
        if self._has_eq_graph and self._status.loaded and now - self._last_peak_poll >= PEAK_POLL_S:
            self._last_peak_poll = now
            try:
                peak = _peak_from_metadata(getattr(self._player, f"af-metadata/{EQ_LABEL}"))
            except Exception:
                peak = None
            if peak is not None:
                with self._lock:
                    self._status = replace(self._status, post_eq_peak_dbfs=peak)
                self._dirty = True
        if self._status.loaded:
            self._poll_level(now)
        elif self._levels or self._status.level_dbfs is not None or self._status.true_peak_dbfs is not None:
            self._clear_level()
            if self._status.true_peak_dbfs is not None:
                with self._lock:
                    self._status = replace(self._status, true_peak_dbfs=None)
                self._dirty = True
        if self._dirty:
            self._mark_dirty()

    def _poll_level(self, now: float) -> None:
        """The song's true peak, and the live level: the loudest frame measured one status period before
        LEVEL_LEAD_S ago."""
        try:
            md = getattr(self._player, f"af-metadata/{LEVEL_LABEL}")
        except Exception:
            md = None
        true_peak = _true_peak_from_metadata(md)
        if true_peak is not None and true_peak != self._status.true_peak_dbfs:
            with self._lock:
                self._status = replace(self._status, true_peak_dbfs=true_peak)
            self._dirty = True
        if self._status.paused:
            self._clear_level()
            return
        level, bands = _tap_levels(md)
        if level is not None:
            self._levels.append((now, level))
        if bands is not None:
            self._bands.append((now, bands))
        heard = now - LEVEL_LEAD_S
        window = [v for t, v in self._levels if heard - STATUS_MIN_INTERVAL_S < t <= heard]
        value = max(window) if window else None
        frames = [b for t, b in self._bands if t <= heard]
        self._spectrum = frames[-1] if frames else None             # (the block heard right now)
        if value != self._status.level_dbfs:
            with self._lock:
                self._status = replace(self._status, level_dbfs=value)
            self._dirty = True

    def _clear_level(self) -> None:
        self._levels.clear()
        self._bands.clear()
        self._spectrum = None
        if self._status.level_dbfs is not None:
            with self._lock:
                self._status = replace(self._status, level_dbfs=None)
            self._dirty = True

    def _do_load(self, item: PlaybackItem, start: float, autoplay: bool) -> None:
        with self._lock:
            old = self._item
            self._item = item
            self._autoplay = autoplay
            self._pending_seek = start if start and start > 0.25 else None
            self._guard_pending = True
            self._guard_started = time.monotonic()
            self._output_seen_at = None
            self._negotiation = None
            self._awaiting_start = True
            self._buffer_retry = False
            excl = ExclusiveState.REQUESTED if self._settings.exclusive else ExclusiveState.NOT_REQUESTED
            dev_state, dev_error = DeviceState.OK, None
            if self._device_presence() is False:
                dev_state, dev_error = self._absent_state()
            self._status = replace(
                self._status,
                source=AudioFormat(), output=AudioFormat(), stream_info=item.stream_info,
                current_ao=None, exclusive=excl, negotiation=None, rate=RateVerdict.PENDING,
                device_state=dev_state, post_eq_peak_dbfs=None, level_dbfs=None, true_peak_dbfs=None,
                eq_processing_rate=None,
                loaded=True, paused=True, position=start or 0.0, duration=None,
                title=item.title, error=dev_error, needs_reload=False,
            )
            if old is not None and old is not item and old.cleanup:
                self._retired.append(old.cleanup)
        self._player.pause = True  # status.paused already set above
        if not self._soxr and _SOXR is not None:    # (between songs: setting it mid-song would reset the audio)
            self._soxr = True
            if _SOXR:
                self._player["audio-swresample-o"] = RESAMPLER
        self._opener.load(item.url, "replace")
        self._mark_dirty(force=True)

    def _device_presence(self) -> bool | None:
        """True/False if the device list is known, None otherwise."""
        selected = self._settings.device
        if selected == "auto":
            return True
        if not self._devices_known:
            return None
        return any(d.name == selected for d in self._devices)

    def _absent_state(self) -> tuple[DeviceState, str]:
        if self._seen_selected:
            return DeviceState.LOST, "The selected audio device was disconnected. Playback paused."
        return DeviceState.MISSING, ("The selected audio device is not connected. Connect it or choose "
                                     "another device.")

    def _exclusive_state(self, current_ao: str | None) -> ExclusiveState:
        if not self._settings.exclusive:
            return ExclusiveState.NOT_REQUESTED
        if not current_ao:
            return ExclusiveState.REQUESTED
        if current_ao == "wasapi":
            neg = self._negotiation
            if neg is None:
                return ExclusiveState.REQUESTED
            return ExclusiveState.CONFIRMED if neg.exclusive else ExclusiveState.SHARED
        if current_ao == "coreaudio_exclusive":
            # macOS: mpv's coreaudio AO redirects to coreaudio_exclusive when exclusive output is
            # requested; that AO only opens once it holds the device in hog mode (and it switches
            # the device's physical format to the stream's rate when the DAC supports it).
            return ExclusiveState.CONFIRMED
        if current_ao == "coreaudio":
            return ExclusiveState.SHARED
        return ExclusiveState.UNCONFIRMED

    def _check_guard(self) -> None:
        p = self._player
        try:
            src = AudioFormat.from_mpv(p.audio_params)
            out = AudioFormat.from_mpv(p.audio_out_params)
            ao = p.current_ao
        except Exception:
            return
        now = time.monotonic()
        with self._lock:
            self._status = replace(self._status, source=src, output=out, current_ao=ao,
                                   eq_processing_rate=src.samplerate if self._eq_enabled else None)
        if not out.known:
            if now - self._guard_started > GUARD_TIMEOUT_S:
                self._guard_pending = False
                self._block("The audio output did not open within 30 seconds.", stop=True)
            return
        verdict = evaluate_rate(src.samplerate, out.samplerate, self._settings.allow_resampling)
        if verdict is RateVerdict.PENDING:
            return
        excl = self._exclusive_state(ao)
        if excl is ExclusiveState.REQUESTED:
            if self._output_seen_at is None:
                self._output_seen_at = now
            if now - self._output_seen_at < EXCLUSIVE_EVIDENCE_GRACE_S:
                return
            excl = ExclusiveState.UNCONFIRMED
        with self._lock:
            self._guard_pending = False
            neg = self._negotiation
            self._status = replace(self._status, rate=verdict, exclusive=excl,
                                   negotiation=neg.text if neg else None)
            autoplay = self._autoplay
        if excl is ExclusiveState.SHARED:
            self._block("Exclusive mode was requested but the audio output opened the device in shared mode; "
                        "playback was stopped.", stop=True)
            return
        if verdict is RateVerdict.BLOCKED:
            self._block(blocked_message(src.samplerate or 0, out.samplerate or 0, self._settings.exclusive), stop=True)
            return
        try:  # equal durations on consecutive tracks produce no 'duration' change event
            duration = p.duration
        except Exception:
            duration = None
        if duration:
            with self._lock:
                self._status = replace(self._status, duration=float(duration))
        if self._pending_seek is not None:
            try:
                p.command("seek", f"{self._pending_seek:.3f}", "absolute+exact")
            except Exception:                # (mpv refused it just then: play from the start, never stay stuck)
                log.debug("could not go back to %.1f s after reopening", self._pending_seek, exc_info=True)
            self._pending_seek = None
        if autoplay:
            self._set_paused(False)
        else:
            self._mark_dirty(force=True)

    def _set_paused(self, paused: bool) -> None:
        """Change pause state AND record it: mpv coalesces property notifications, so a
        quick True->False round trip may produce no 'pause' event at all."""
        self._player.pause = paused
        with self._lock:
            self._status = replace(self._status, paused=paused)
        self._mark_dirty(force=True)

    def _block(self, message: str, stop: bool) -> None:
        log.warning("%s", message)
        with self._lock:
            self._status = replace(self._status, error=message, paused=True, loaded=not stop and self._status.loaded)
        if stop:
            self._player.command("stop")
        self._mark_dirty(force=True)

    def _set_error(self, message: str) -> None:
        with self._lock:
            self._status = replace(self._status, error=message)
        self._mark_dirty(force=True)

    def _run_retired(self) -> None:
        jobs, self._retired = self._retired, []
        for job in jobs:
            try:
                job()
            except Exception:
                log.debug("cleanup failed", exc_info=True)

    def _mark_dirty(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit < STATUS_MIN_INTERVAL_S:
            self._dirty = True
            return
        self._dirty = False
        self._last_emit = now
        with self._lock:
            snapshot = self._status
        try:
            self._listener.on_status(snapshot)
        except Exception:
            log.debug("status listener failed", exc_info=True)

    # ------------------------------------------------------- mpv callbacks
    def _on_property(self, name: str, value: Any) -> None:
        if self._closed:
            return
        with self._lock:
            st = self._status
            if name == "pause":
                st = replace(st, paused=bool(value))
            elif name == "duration":
                st = replace(st, duration=float(value) if value else None)
            elif name == "volume":
                st = replace(st, volume=float(value) if value is not None else st.volume)
            elif name == "current-ao":
                st = replace(st, current_ao=value or None)
            elif name in ("audio-params", "audio-out-params"):
                fmt = AudioFormat.from_mpv(value)
                st = replace(st, source=fmt) if name == "audio-params" else replace(st, output=fmt)
                if (name == "audio-out-params" and fmt.known and not self._guard_pending
                        and st.loaded and st.rate is not RateVerdict.PENDING
                        and fmt.samplerate != self._status.output.samplerate):
                    # Output was reopened mid-track (device reconnect, EQ/format change):
                    # verify again before trusting it.
                    self._guard_pending = True
                    self._guard_started = time.monotonic()
                    self._output_seen_at = None
                    self._autoplay = not st.paused
            self._status = st
        self._dirty = True

    def _on_time_pos(self, _name: str, value: Any) -> None:
        if self._closed or value is None:
            return
        with self._lock:
            self._status = replace(self._status, position=float(value))
        self._dirty = True

    def _on_device_list(self, _name: str, value: Any) -> None:
        if self._closed:
            return
        devices = []
        for entry in value or []:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not name:
                continue
            ao = self._settings.ao
            if ao in ("wasapi", "coreaudio") and not (name == "auto" or name.startswith(f"{ao}/")):
                continue
            devices.append(AudioDevice(name=name, description=entry.get("description") or name))
        with self._lock:
            self._devices = devices
            self._devices_known = True
            present = bool(self._device_presence())
            if present and self._settings.device != "auto":
                self._seen_selected = True
            st = self._status
            if not present and st.device_state not in (DeviceState.LOST, DeviceState.MISSING):
                state, message = self._absent_state()
                st = replace(st, device_state=state, needs_reload=st.loaded and state is DeviceState.LOST,
                             error=message)
                lost = st.loaded
            else:
                lost = False
                if present and st.device_state in (DeviceState.LOST, DeviceState.MISSING):
                    st = replace(st, device_state=DeviceState.OK, needs_reload=st.loaded,
                                 error="Device reconnected. Press Play to resume." if st.loaded else None)
            self._status = st
        if lost:
            self._submit(lambda: self._set_paused(True))
        try:
            self._listener.on_devices(devices)
        except Exception:
            log.debug("device listener failed", exc_info=True)
        self._mark_dirty(force=True)

    def _on_event(self, event: Any) -> None:
        if self._closed:
            return
        try:
            data = event.as_dict(decoder=self._mpv.lazy_decoder)
        except Exception:
            return
        kind = data.get("event")
        if kind == "start-file":
            with self._lock:
                self._entry_id = data.get("playlist_entry_id")
                self._awaiting_start = False
            self._submit(self._run_retired)
        elif kind == "end-file":
            self._on_end_file(data)

    def _on_end_file(self, data: dict) -> None:
        entry = data.get("playlist_entry_id")
        with self._lock:
            if self._awaiting_start or (self._entry_id is not None and entry != self._entry_id):
                return  # the previous file being replaced
            if self._buffer_retry and str(data.get("reason") or "") == "error":
                self._buffer_retry = False
                self.reload(self._autoplay)      # (queued after the buffer change: opens with the default one)
                return
            reason = str(data.get("reason") or "")
            raw_err = data.get("file_error")
            error = None
            st = self._status
            if reason == "error":
                base = _END_ERRORS.get(str(raw_err), f"Playback failed: {raw_err}")
                error = st.error if st.error else base
                if st.device_state is not DeviceState.OK and st.error:
                    error = st.error
            self._guard_pending = False
            self._status = replace(st, loaded=False, paused=True, error=error or st.error,
                                   rate=st.rate if st.rate is RateVerdict.BLOCKED else RateVerdict.PENDING,
                                   eq_processing_rate=None, post_eq_peak_dbfs=None, level_dbfs=None,
                                   true_peak_dbfs=None,
                                   needs_reload=False if reason == "eof" else st.needs_reload,
                                   exclusive=ExclusiveState.FAILED if reason == "error" and st.current_ao is None
                                   and self._settings.exclusive else st.exclusive)
        self._mark_dirty(force=True)
        try:
            self._listener.on_track_ended(reason, error)
        except Exception:
            log.debug("end listener failed", exc_info=True)

    def _device_refused_buffer(self, text: str) -> None:
        """The device didn't open with EXCLUSIVE_BUFFER_US: use Windows' default buffer and reopen the track."""
        log.warning("The audio device refused a %d ms buffer (%s); using its default buffer instead",
                    EXCLUSIVE_BUFFER_US // 1000, text.split(":", 1)[-1].strip())
        with self._lock:
            self._big_buffer = False
            self._buffer_retry = True

        def use_default() -> None:
            try:
                self._player["wasapi-exclusive-buffer"] = "default"
            except Exception:
                log.debug("could not reset wasapi-exclusive-buffer", exc_info=True)
        self._submit(use_default)

    def _on_log(self, level: str, prefix: str, text: str) -> None:
        if self._closed:
            return
        text = text.rstrip("\n")
        if "Parsed_amerge" in text:               # (the meter tap's band channels have no layout: expected)
            return
        if (prefix == "ao/wasapi" and self._big_buffer and text.startswith("Error initializing device")
                and not any(code in text for code in _NOT_BUFFER_ERRORS)):
            self._device_refused_buffer(text)
        elif prefix == "ao/wasapi" and text.startswith("Buffer frame count"):
            self._buffer_retry = False           # (the device opened after all)
        if prefix == "ao/wasapi":
            neg = parse_wasapi_accepted(text)
            if neg is not None:
                with self._lock:
                    self._negotiation = neg
                    self._negotiation_trace.append(text)
            elif "(exclusive) ->" in text or "Trying" in text or text.startswith("Buffer frame count"):
                with self._lock:
                    self._negotiation_trace.append(text)
        if level in ("fatal", "error", "warn"):
            cls = None if self._buffer_retry else classify_log(prefix, text)   # (retrying: not an error yet)
            if cls is not None:
                state, message = cls
                with self._lock:
                    cur = self._status
                    keep = bool(cur.error) and (
                        cur.rate is RateVerdict.BLOCKED
                        # a specific diagnosis beats the generic "could not be opened"
                        or (state is DeviceState.FAILED and cur.device_state not in (DeviceState.OK, DeviceState.FAILED))
                    )
                    if not keep:
                        self._status = replace(cur, device_state=state, error=message)
                self._dirty = True
            mpv_log.log(logging.ERROR if level in ("fatal", "error") else logging.WARNING, "%s: %s", prefix, text)
        elif level == "info":
            mpv_log.debug("%s: %s", prefix, text)
        if level != "debug" and level != "trace":
            self._log_tail.append(redact(f"[{level}] {prefix}: {text}"))
