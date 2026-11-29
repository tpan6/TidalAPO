"""GUI integration test: real MainWindow + Controller + libmpv (null output),
offscreen Qt platform, with a MOCKED streaming provider (no network).

Verifies wiring (search -> queue -> resolve -> engine), auto-advance across a
sample-rate change, EQ import/bypass/preamp, the visible BLOCKED state and the
login dialog flow. Not a WASAPI test.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import Future

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from tidalapo.audio.engine import OutputSettings, PlaybackItem, RateVerdict, StreamInfo  # noqa: E402
from tidalapo.eq import ApoImportError  # noqa: E402
from tidalapo.eq.presets import PresetStore  # noqa: E402
from tidalapo.providers.base import (  # noqa: E402
    AuthState,
    LoginChallenge,
    SearchResults,
    StreamingProvider,
    TrackRef,
)
from tidalapo.settings import AppSettings  # noqa: E402
from tidalapo.tools.signals import write_rate_set  # noqa: E402

try:
    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.audio.mpv_loader import import_mpv

    import_mpv()
except Exception:  # pragma: no cover
    if os.environ.get("TIDALAPO_REQUIRE_LIBMPV"):
        raise  # CI: a missing/unloadable libmpv must fail, not silently skip
    pytest.skip("libmpv not available", allow_module_level=True)

from tidalapo.ui.controller import Controller  # noqa: E402
from tidalapo.ui.main_window import MainWindow  # noqa: E402


class FakeProvider(StreamingProvider):
    name = "fake"

    def __init__(self, files):
        self.files = files
        self.state = AuthState.LOGGED_OUT
        self.login_future: Future | None = None

    def auth_state(self):
        return self.state

    def restore_session(self):
        return False

    def start_device_login(self):
        self.state = AuthState.PENDING
        self.login_future = Future()
        return LoginChallenge("device_code", "https://link.example/ABC", "ABC", 300.0, "approve"), self.login_future

    def start_pkce_login(self):
        return LoginChallenge("pkce", "https://login.example/", None, None, "paste")

    def complete_pkce_login(self, redirect_url):
        self.state = AuthState.LOGGED_IN
        return True

    def logout(self):
        self.state = AuthState.LOGGED_OUT

    def account_summary(self):
        return "fake account" if self.state is AuthState.LOGGED_IN else "Not logged in"

    def search(self, query, limit=25):
        return SearchResults(tracks=[TrackRef("tidal", str(i), f"Tone {r}", "Gen", "Tones", 3.0, "LOSSLESS")
                                     for i, r in enumerate(self.files)])

    def album_tracks(self, album_id):
        return []

    def playlist_tracks(self, playlist_id):
        return []

    def user_playlists(self):
        return []

    def resolve(self, track):
        rate = list(self.files)[int(track.id)]
        return PlaybackItem(str(self.files[rate]), track.display,
                            StreamInfo(codec="WAV", sample_rate=rate, bit_depth=24, origin="tidal", expected_duration=3.0))


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.02)
    return until() if until else True


def make_window(app, tmp_path, files, extra=None, monkeypatch=None):
    settings = AppSettings()
    prov = FakeProvider(files)

    def factory(listener):
        return MpvEngine(OutputSettings(ao="null"), listener, extra_options=extra)

    c = Controller("null", settings, factory, prov, presets=PresetStore(tmp_path / "presets"))
    settings.save = lambda *a, **k: None  # keep the test hermetic
    w = MainWindow(c)
    w.show()
    return w, c, prov


def test_search_queue_play_and_auto_advance(app, tmp_path, monkeypatch):
    files = {r: p for r, p in zip((44100, 96000), write_rate_set(tmp_path, rates=(44100, 96000), seconds=2.0))}
    monkeypatch.setattr("tidalapo.ui.main_window.QDesktopServices.openUrl", lambda url: True)
    w, c, prov = make_window(app, tmp_path, files)
    try:
        # login flow (device code) through the dialog
        w.login_btn.click()
        assert pump(app, 3, lambda: w._login_dialog is not None)
        prov.state = AuthState.LOGGED_IN
        prov.login_future.set_result(True)
        assert pump(app, 3, lambda: w.logout_btn.isEnabled())
        assert "fake account" in w.account.text()

        w.search_edit.setText("tone")
        w.search_btn.click()
        assert pump(app, 3, lambda: w.res_tracks.topLevelItemCount() == 2)
        w.res_tracks.selectAll()
        w.play_sel_btn.click()
        assert pump(app, 8, lambda: c.last_status.rate is RateVerdict.MATCHED and c.last_status.source.samplerate == 44100)
        assert "MATCHED" in w.output_panel.lbl_rate.text()
        assert "24-bit / 44.1 kHz" in w.output_panel.lbl_stream.text()
        assert pump(app, 10, lambda: c.last_status.source.samplerate == 96000 and c.last_status.rate is RateVerdict.MATCHED)
        assert c.queue.index == 1
    finally:
        w.close()
        pump(app, 0.3)


def test_eq_controls_and_import_rejection(app, tmp_path):
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        good = tmp_path / "Good.txt"
        good.write_text("Preamp: -3 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1\n")
        c.import_preset(str(good))
        assert pump(app, 2, lambda: w.eq_panel.combo.currentText() == "Good")
        assert "Clipping risk" in w.eq_panel.headroom.text()
        w.eq_panel.suggest_btn.click()
        assert pump(app, 2, lambda: abs(c.preset.preamp_db - (-6.0)) < 0.01)
        assert "Headroom OK" in w.eq_panel.headroom.text()
        w.eq_panel.bypass.setChecked(True)
        assert pump(app, 2, lambda: not c.last_status.eq_enabled)
        bad = tmp_path / "Bad.txt"
        bad.write_text("Preamp: -3 dB\nGraphicEQ: 20 0; 1000 3\n")
        with pytest.raises(ApoImportError):
            c.import_preset(str(bad))
        assert c.presets.names() == ["Good"]
    finally:
        w.close()
        pump(app, 0.3)


def test_blocked_rate_is_visible(app, tmp_path):
    files = {96000: write_rate_set(tmp_path, rates=(96000,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files, extra={"audio_samplerate": 48000})
    try:
        c.add_local_paths([str(files[96000])], play_now=True)
        assert pump(app, 8, lambda: c.last_status.rate is RateVerdict.BLOCKED)
        assert "BLOCKED" in w.output_panel.lbl_rate.text()
        assert pump(app, 2, lambda: w.banner.isVisible())
        assert "Resampling is disabled" in w.banner.text()
    finally:
        w.close()
        pump(app, 0.3)


def test_banner_follows_the_engine_error(app, tmp_path):
    """A banner that mirrors an engine error disappears once that error clears (it used to stay forever)."""
    tones = write_rate_set(tmp_path, rates=(96000, 48000), seconds=2.0)
    w, c, _ = make_window(app, tmp_path, {}, extra={"audio_samplerate": 48000})
    try:
        c.add_local_paths([str(tones[0])], play_now=True)
        assert pump(app, 8, lambda: c.last_status.rate is RateVerdict.BLOCKED and w.banner.isVisible())
        c.add_local_paths([str(tones[1])], play_now=True)  # 48 kHz: plays MATCHED
        assert pump(app, 8, lambda: c.last_status.rate is RateVerdict.MATCHED)
        assert pump(app, 2, lambda: not w.banner.isVisible())

        c.message.emit("warning", "about this track")  # one-off messages stay while the same track plays
        assert pump(app, 1, lambda: w.banner.isVisible())
        pump(app, 0.5)
        assert w.banner.isVisible() and "about this track" in w.banner.text()
    finally:
        w.close()
        pump(app, 0.3)


def test_lossy_tidal_stream_is_flagged(app, tmp_path):
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=2.0)[0]}
    w, c, prov = make_window(app, tmp_path, files)
    prov.resolve = lambda track: PlaybackItem(str(files[44100]), track.display, StreamInfo(
        codec="MP4A", sample_rate=44100, bit_depth=16, quality_label="HIGH", origin="tidal", expected_duration=2.0))
    try:
        c.settings.tidal_quality = "LOSSLESS"
        c.add_tracks([TrackRef("tidal", "0", "Song", "A", "B", 2.0, "LOSSLESS")], play_now=True)
        assert pump(app, 8, lambda: w.banner.isVisible() and "lossy" in w.banner.text())
        assert "PKCE" in w.banner.text()
        assert "(lossy)" in w.output_panel.lbl_stream.text()
    finally:
        w.close()
        pump(app, 0.3)
