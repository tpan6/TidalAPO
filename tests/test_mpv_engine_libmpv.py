"""REAL libmpv integration tests of MpvEngine on a non-Windows host.

These use mpv's ``null`` audio output (accepts any rate) - they verify the
engine logic, mpv property semantics, rate following, the paused-open guard
and in-situ EQ coefficient recalculation. They do NOT exercise WASAPI or any
DAC: exclusive mode can only be confirmed on Windows hardware (see
docs/HARDWARE_CHECKLIST.md).

A device that rejects the source rate is *simulated* by forcing mpv's
``audio-samplerate`` option: that produces the same audio-params !=
audio-out-params condition that WASAPI's silent rate fallback produces.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from tidalapo.audio.engine import (
    DeviceState,
    ExclusiveState,
    OutputSettings,
    PlaybackItem,
    RateVerdict,
)
from tidalapo.eq import parse_apo_text
from tidalapo.tools.signals import write_tone_wav

try:
    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.audio.mpv_loader import import_mpv

    import_mpv()
    HAVE_MPV = True
except Exception:  # pragma: no cover - environment dependent
    if os.environ.get("TIDALAPO_REQUIRE_LIBMPV"):
        raise  # CI: a missing/unloadable libmpv must fail, not silently skip
    HAVE_MPV = False

pytestmark = pytest.mark.skipif(not HAVE_MPV, reason="libmpv not available")

RATES = (44100, 48000, 96000, 192000)
PK6 = parse_apo_text("Preamp: 0 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1.41\n", "pk6").preset


class Recorder:
    def __init__(self):
        self.statuses = []
        self.ended = []
        self.devices = []
        self._seen = 0
        self.cv = threading.Condition()

    def on_status(self, s):
        with self.cv:
            self.statuses.append(s)
            self.cv.notify_all()

    def on_track_ended(self, reason, error):
        with self.cv:
            self.ended.append((reason, error))
            self.cv.notify_all()

    def on_devices(self, d):
        self.devices = d

    def wait_ended(self, reason, timeout=8.0):
        deadline = time.monotonic() + timeout
        with self.cv:
            while not any(r == reason for r, _ in self.ended):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no end-file {reason!r}; got {self.ended}")
                self.cv.wait(left)
            return next(e for e in self.ended if e[0] == reason)

    def wait(self, pred, timeout=8.0):
        """Return the first status (since the previous match) satisfying pred."""
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for i in range(self._seen, len(self.statuses)):
                    if pred(self.statuses[i]):
                        self._seen = i + 1
                        return self.statuses[i]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"timeout; last status: {self.statuses[-1] if self.statuses else None}")
                self.cv.wait(left)


@pytest.fixture(scope="module")
def tones(tmp_path_factory):
    d = tmp_path_factory.mktemp("tones")
    return {r: write_tone_wav(d / f"t{r}.wav", r, seconds=2.5, freq=1000.0, dbfs=-20.0) for r in RATES}


def make_engine(rec, **settings_kw):
    extra = settings_kw.pop("extra", None)
    s = OutputSettings(ao=settings_kw.pop("ao", "null"), **settings_kw)
    return MpvEngine(s, rec, extra_options=extra)


def test_rate_follows_each_track_with_eq_and_coefficients_recalculated(tones):
    rec = Recorder()
    eng = make_engine(rec)
    try:
        eng.set_eq(PK6, True)
        peaks = {}
        for rate in (44100, 96000, 48000, 192000, 44100):
            eng.load(PlaybackItem(str(tones[rate]), f"tone {rate}"))
            st = rec.wait(lambda s: s.rate is RateVerdict.MATCHED and s.source.samplerate == rate and not s.paused)
            assert st.output.samplerate == rate
            assert st.eq_enabled and st.eq_processing_rate == rate
            assert st.exclusive is ExclusiveState.UNCONFIRMED  # null output: no WASAPI evidence
            # 'not paused' while the position advances: guards against relying on coalesced
            # mpv 'pause' events (a quick True->False round trip can produce no event).
            st = rec.wait(lambda s: s.post_eq_peak_dbfs is not None and s.position and s.position > 0.6
                          and not s.paused and s.loaded)
            assert st.duration and abs(st.duration - 2.5) < 0.05
            peaks[rate] = st.post_eq_peak_dbfs
        # -20 dBFS tone at the PK centre frequency +6 dB -> -14 dBFS at every rate.
        # Stale 44.1 kHz coefficients at 192 kHz would give only ~+1.5 dB.
        for rate, peak in peaks.items():
            assert abs(peak - (-14.0)) < 0.05, (rate, peak)
    finally:
        eng.shutdown()


def test_guard_blocks_mismatched_output_rate_before_playback(tones):
    rec = Recorder()
    eng = make_engine(rec, extra={"audio_samplerate": 48000})  # simulated device: 48 kHz only
    try:
        eng.load(PlaybackItem(str(tones[96000]), "96k on a 48k-only device"))
        st = rec.wait(lambda s: s.rate is RateVerdict.BLOCKED or (s.error and "negotiated" in s.error))
        assert st.source.samplerate == 96000 and st.output.samplerate == 48000
        assert "Resampling is disabled" in st.error
        assert st.paused
        assert not st.loaded
        assert rec.wait_ended("stop") == ("stop", None)
        # Matching rate on the same simulated device plays normally.
        eng.load(PlaybackItem(str(tones[48000]), "48k"))
        rec.wait(lambda s: s.rate is RateVerdict.MATCHED and not s.paused)
    finally:
        eng.shutdown()


def test_explicit_resampling_fallback_is_labelled(tones):
    rec = Recorder()
    eng = make_engine(rec, allow_resampling=True, extra={"audio_samplerate": 48000})
    try:
        eng.load(PlaybackItem(str(tones[44100]), "44.1k resampled"))
        st = rec.wait(lambda s: s.rate is RateVerdict.RESAMPLED and not s.paused)
        assert st.source.samplerate == 44100 and st.output.samplerate == 48000
        assert "RESAMPLED" in st.processing_summary
        assert "bit-perfect" not in st.processing_summary.lower().replace("bit-exactness", "")
    finally:
        eng.shutdown()


def test_seek_pause_volume_and_eq_bypass(tones):
    rec = Recorder()
    eng = make_engine(rec, exclusive=False)
    try:
        eng.load(PlaybackItem(str(tones[96000]), "seek test"), start=1.0)
        st = rec.wait(lambda s: s.rate is RateVerdict.MATCHED and not s.paused)
        assert st.exclusive is ExclusiveState.NOT_REQUESTED
        rec.wait(lambda s: s.position is not None and s.position >= 1.0)
        eng.pause()
        rec.wait(lambda s: s.paused)
        eng.seek(0.2)
        rec.wait(lambda s: s.position is not None and s.position < 0.6)
        eng.set_volume(50)
        rec.wait(lambda s: s.volume == 50)
        assert "software volume" in rec.statuses[-1].processing_summary
        eng.set_eq(PK6, True)
        rec.wait(lambda s: s.eq_enabled)
        eng.set_eq(PK6, False)
        st = rec.wait(lambda s: not s.eq_enabled)
        assert st.eq_processing_rate is None
        eng.play()
        rec.wait(lambda s: not s.paused)
        rec.wait_ended("eof", timeout=10)
    finally:
        eng.shutdown()


def test_output_open_failure_is_reported_not_skipped(tones):
    """A selected device that does not exist: reported as MISSING with an end-file error
    (Linux: ALSA output; Windows CI: the real WASAPI output with a bogus endpoint)."""
    import sys

    rec = Recorder()
    if sys.platform == "win32":
        eng = make_engine(rec, ao="wasapi", device="wasapi/{00000000-0000-0000-0000-00000000dead}")
    else:
        eng = make_engine(rec, ao="alsa", device="alsa/tidalapo-no-such-device")
    try:
        eng.load(PlaybackItem(str(tones[44100]), "no device"))
        reason, error = rec.wait_ended("error")
        assert error
        st = rec.wait(lambda s: not s.loaded)
        assert st.device_state is DeviceState.MISSING
        assert st.rate is RateVerdict.PENDING
    finally:
        eng.shutdown()


def test_streams_are_read_well_ahead_and_exclusive_mode_gets_a_large_buffer():
    """Against dropouts: a minute of read-ahead for every source (a TIDAL .mpd is a local file, so the default
    cache=auto read only ~1 s ahead), and on Windows a 50 ms device buffer in exclusive mode (default 10 ms)."""
    import sys

    from tidalapo.audio.mpv_engine import EXCLUSIVE_BUFFER_US

    rec = Recorder()
    eng = make_engine(rec)
    try:
        p = eng._player
        assert p["cache"] is True and p["cache-secs"] == 60
        assert p["demuxer-max-bytes"] == 64 * 2**20
        assert not eng._big_buffer                       # (not WASAPI)
    finally:
        eng.shutdown()
    if sys.platform == "win32":
        eng = make_engine(rec, ao="wasapi", device="wasapi/{00000000-0000-0000-0000-00000000dead}")
        try:
            assert eng._big_buffer and eng._player["wasapi-exclusive-buffer"] == EXCLUSIVE_BUFFER_US
        finally:
            eng.shutdown()


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="mpv's WASAPI options (Windows builds)")
def test_a_device_refusing_the_large_buffer_reopens_the_track_with_the_default(tones):
    """The device can't be opened with a 50 ms buffer: the track is reopened with Windows' default, silently."""
    rec = Recorder()
    eng = make_engine(rec)
    try:
        eng._player["wasapi-exclusive-buffer"] = "50000"      # (as on a WASAPI output; this one is null)
        eng._big_buffer_ok = eng._big_buffer = True
        eng.load(PlaybackItem(str(tones[48000]), "buffer"))
        rec.wait(lambda s: s.rate is RateVerdict.MATCHED and not s.paused)
        reloads = []
        real_reload = eng.reload
        eng.reload = lambda autoplay=True: (reloads.append(autoplay), real_reload(autoplay))

        # not about the buffer: no retry
        eng._on_log("error", "ao/wasapi", "Error initializing device: AUDCLNT_E_DEVICE_IN_USE (0x8889000a)\n")
        assert eng._big_buffer and not eng._buffer_retry
        # an error mpv's own retry got past: once the device is open, errors are reported normally again
        eng._on_log("error", "ao/wasapi", "Error initializing device: E_FAIL (0x80004005)\n")
        assert eng._buffer_retry
        eng._on_log("v", "ao/wasapi", "Buffer frame count: 480 (10000 us)\n")
        assert not eng._buffer_retry
        eng._player["wasapi-exclusive-buffer"] = "50000"
        eng._big_buffer = True

        eng._on_log("error", "ao/wasapi", "Error initializing device: AUDCLNT_E_BUFFER_SIZE_ERROR (0x88890016)\n")
        eng._on_log("error", "cplayer", "Could not open/initialize audio device -> no sound.\n")
        eng._on_end_file({"event": "end-file", "reason": "error", "playlist_entry_id": eng._entry_id,
                          "file_error": "audio output initialization failed"})
        assert reloads == [True]
        st = rec.wait(lambda s: s.loaded and s.rate is RateVerdict.MATCHED and not s.paused)
        assert st.error is None and st.device_state is DeviceState.OK
        assert not [e for e in rec.ended if e[0] == "error"]    # (the queue never heard of it)
        assert eng._player["wasapi-exclusive-buffer"] == "default" and not eng._big_buffer
        assert not eng._buffer_retry

        # another device may accept it again
        eng.apply_output_settings(OutputSettings(ao="null", device="null/other"))
        deadline = time.monotonic() + 5
        while not eng._big_buffer and time.monotonic() < deadline:
            time.sleep(0.05)
        assert eng._player["wasapi-exclusive-buffer"] == 50000
    finally:
        eng.shutdown()


def test_live_level_follows_the_music_and_stops_when_paused(tones):
    """The EQ page's meter: the live post-EQ level (in step with what is heard) next to the song's peak."""
    rec = Recorder()
    eng = make_engine(rec)
    try:
        eng.set_eq(PK6, True)
        eng.load(PlaybackItem(str(tones[48000]), "level"))
        # -20 dBFS tone at the PK centre, +6 dB -> -14 dBFS, now and as the song's peak
        st = rec.wait(lambda s: s.level_dbfs is not None and s.post_eq_peak_dbfs is not None
                      and s.true_peak_dbfs is not None and not s.paused)
        assert abs(st.level_dbfs - (-14.0)) < 0.1 and abs(st.post_eq_peak_dbfs - (-14.0)) < 0.1
        assert abs(st.true_peak_dbfs - (-14.0)) < 0.2        # (a 1 kHz sine: hardly anything between samples)
        from tidalapo.eq.lavfi import SPECTRUM_BANDS

        spectrum = eng.spectrum()                               # the 1 kHz band stands out
        assert spectrum is not None and len(spectrum) == len(SPECTRUM_BANDS)
        k = SPECTRUM_BANDS.index(1000)
        assert spectrum.index(max(spectrum)) == k and abs(spectrum[k] - (-17.0)) < 1.0   # (RMS: 3 dB under peak)
        assert spectrum[k] - max(spectrum[k - 3], spectrum[k + 3]) > 20
        eng.pause()
        st = rec.wait(lambda s: s.paused and s.level_dbfs is None)
        assert eng.spectrum() is None
        assert st.post_eq_peak_dbfs is not None and st.true_peak_dbfs is not None   # (the song's peaks stay)
        eng.set_eq(PK6, False)                              # no EQ: nothing measured
        st = rec.wait(lambda s: not s.eq_enabled)
        assert st.level_dbfs is None and st.post_eq_peak_dbfs is None and st.true_peak_dbfs is None
    finally:
        eng.shutdown()


def test_missing_file_reports_error(tmp_path):
    rec = Recorder()
    eng = make_engine(rec)
    try:
        eng.load(PlaybackItem(str(tmp_path / "missing.flac"), "missing"))
        rec.wait_ended("error")
        assert rec.wait(lambda s: not s.loaded and s.error)
    finally:
        eng.shutdown()


def test_create_player_disables_builtin_scripts_and_still_rejects_typos():
    from tidalapo.audio.mpv_loader import create_player

    mpv = import_mpv()
    lines = []
    p = create_player(mpv, log_handler=lambda lvl, comp, msg: lines.append((comp, msg)), loglevel="debug",
                      ao="null", load_scripts=False, ytdl=False)
    try:
        time.sleep(0.5)
        assert p["load-stats-overlay"] is False
        assert not [m for c, m in lines if ".lua" in m], "no built-in Lua script may be loaded"
    finally:
        p.terminate()
    with pytest.raises(AttributeError):
        create_player(mpv, ao="null", tidalapo_no_such_option="1")
