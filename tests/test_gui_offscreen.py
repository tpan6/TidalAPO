"""GUI integration test: real MainWindow + Controller + libmpv (null output),
offscreen Qt platform, with a MOCKED streaming provider (no network).

Verifies wiring (search -> queue -> resolve -> engine), auto-advance across a
sample-rate change, EQ import/bypass/preamp, the visible BLOCKED state and the
login dialog flow. Not a WASAPI test.
"""

from __future__ import annotations

import math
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
    FolderRef,
    LoginChallenge,
    PlaylistRef,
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
        self.fav_calls: list[tuple[str, bool]] = []

    def _tracks(self):
        return [TrackRef("tidal", str(i), f"Tone {r}", "Gen", "Tones", 3.0, "LOSSLESS") for i, r in enumerate(self.files)]

    def library_root(self):
        return [FolderRef("tidal", "f1", "Folder A", 1)], [PlaylistRef("tidal", "p1", "Mix 1", "Me", len(self.files))]

    def folder_playlists(self, folder_id):
        return [PlaylistRef("tidal", "p2", "Inside", "Me", 1)]

    def favorite_tracks(self):
        return self._tracks()[:1]

    def set_track_favorite(self, track_id, favorite):
        self.fav_calls.append((track_id, favorite))

    changes: set = set()
    added: list = []

    def sync_changes(self):
        out, self.changes = self.changes, set()
        return out

    def add_to_playlist(self, playlist_id, track_ids):
        self.added.append((playlist_id, list(track_ids)))
        return len(track_ids)

    def all_playlists(self):
        return [(None, [PlaylistRef("tidal", "p1", "Mix 1", "Me", len(self.files), editable=True)])]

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
        return SearchResults(tracks=self._tracks())

    def album_tracks(self, album_id):
        return []

    def playlist_tracks(self, playlist_id):
        return self._tracks()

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
        w.search_edit.returnPressed.emit()
        page = w.current_page()
        assert pump(app, 3, lambda: page.tracks.source.rowCount() == 2)
        page.tracks.play_row(0)   # what a double-click on the first row does
        assert pump(app, 8, lambda: c.last_status.rate is RateVerdict.MATCHED and c.last_status.source.samplerate == 44100)
        assert "MATCHED" in w.output_panel.lbl_rate.text()
        assert "24-bit / 44.1 kHz" in w.output_panel.lbl_stream.text()
        assert w.player.title.text() == "Tone 44100" and w.player.badge.text() == "24-bit 44.1kHz"
        assert w.player.source.text().endswith('Search "tone"')
        assert c.queue.context == 'Search "tone"'
        assert page.tracks.source.playing_id == "0"
        assert pump(app, 10, lambda: c.last_status.source.samplerate == 96000 and c.last_status.rate is RateVerdict.MATCHED)
        assert c.queue.index == 1
        headers = [r[2] for r in w.queue_panel.model.rows if r[0] == "header"]
        assert headers == ["History", 'Playing from: Search "tone"']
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
        assert pump(app, 3, lambda: w.player.badge.text().startswith("AAC"))
    finally:
        w.close()
        pump(app, 0.3)


def test_library_navigation_queue_and_favorites(app, tmp_path):
    files = {r: p for r, p in zip((44100, 48000, 96000), write_rate_set(tmp_path, rates=(44100, 48000, 96000), seconds=3.0))}
    w, c, prov = make_window(app, tmp_path, files)
    try:
        prov.state = AuthState.LOGGED_IN
        c.load_library()
        assert pump(app, 3, lambda: w.sidebar.model.rowCount() == 2)          # folder + playlist
        assert c.favorite_ids == {"0"}

        w.open(w.sidebar.model.items[0])                                      # the folder
        folder = w.current_page()
        assert pump(app, 3, lambda: folder.grid.source.rowCount() == 1)
        w.open(w.sidebar.model.items[1])                                      # the playlist
        pl = w.current_page()
        assert pump(app, 3, lambda: pl.list.source.rowCount() == 3)
        assert "3 TRACKS" in pl.meta.text()
        pl.list.play_row(1)
        assert pump(app, 8, lambda: c.last_status.loaded and c.last_status.source.samplerate == 48000)
        assert c.queue.context == "Mix 1" and c.queue.index == 1
        rows = w.queue_panel.model.rows
        assert [r[2] for r in rows if r[0] == "header"] == ["History", "Playing from: Mix 1", "Next up from: Mix 1"]

        # heart in the table -> provider, optimistic update
        pl.list.favoriteToggled.emit(c.queue.items[2])
        assert pump(app, 3, lambda: prov.fav_calls == [("2", True)])
        assert c.favorite_ids == {"0", "2"}

        # play next / shuffle / repeat
        c.queue_tracks([c.queue.items[0]], play_next=True)
        assert c.queue.items[2].id == "0"
        c.set_shuffle(True)
        assert w.player.shuffle.isChecked() and c.queue.current().id == "1"
        c.set_shuffle(False)
        assert [t.id for t in c.queue.items] == ["0", "1", "0", "2"]
        c.cycle_repeat()
        assert c.queue.repeat_mode == "all" and "all" in w.player.repeat.toolTip()

        w.back()
        assert w.current_page() is folder
        w.go("tracks")
        tracks = w.current_page()
        assert pump(app, 3, lambda: tracks.list.source.rowCount() == 1)

        # a change made in the TIDAL app (seen by the background sync) refreshes the open page
        loads = []
        tracks.load = lambda orig=tracks.load: (loads.append(1), orig())
        prov.changes = {"tracks"}
        c.sync(force=True)
        assert pump(app, 3, lambda: loads == [1])

        # "Add to playlist" goes to TIDAL and refreshes that playlist
        assert pump(app, 3, lambda: c.editable_playlists() != [])
        c.add_to_playlist([c.queue.items[0]], c.editable_playlists()[0][1][0])
        assert pump(app, 3, lambda: prov.added == [("p1", ["0"])])
        w.go("eq")
        assert w.current_page() is w.eq_page and w.sidebar.buttons["eq"].isChecked()
    finally:
        w.close()
        pump(app, 0.3)


def test_each_device_keeps_its_own_eq(app, tmp_path):
    from tidalapo.eq.device_eq import ParamFilter

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=2.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.set_output(device="dac-a")
        c.set_param_filters([ParamFilter("PK", 1000, 4, 1.0)])          # editing turns the EQ on for dac-a
        assert c.eq_state().enabled and c.eq_label() == "Parametric"
        c.add_local_paths([str(files[44100])], play_now=True)
        assert pump(app, 8, lambda: c.last_status.loaded and c.last_status.eq_enabled)
        w._switch_device("dac-b")                                        # the quick picker's action
        assert not c.eq_state().enabled and c.eq_label() == "off"
        assert pump(app, 8, lambda: c.last_status.loaded and not c.last_status.eq_enabled)
        assert not w.eq_view.switch.isChecked() and "off" in w.player.eq_btn.toolTip()
        c.set_graphic_gains("graphic10", [2.0] * 10)
        assert c.eq_label() == "10-band"
        w._switch_device("dac-a")
        assert c.eq_label() == "Parametric" and w.eq_view.switch.isChecked()
        assert c.settings.device_eq["dac-b"]["mode"] == "graphic10"
        assert w.eq_view.stack.currentWidget() is w.eq_view.parametric
    finally:
        w.close()
        pump(app, 0.3)


def test_parametric_graph_drag_and_wheel(app, tmp_path):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest

    from tidalapo.eq.device_eq import ParamFilter

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.set_param_filters([ParamFilter("PK", 1000, 0.0, 1.0)])
        w.go("eq")
        g = w.eq_view.parametric.graph
        g.resize(900, 320)
        pump(app, 0.3)
        node = g._nodes()[0].toPoint()
        target = QPoint(int(g._x(4000)), int(g._y(6.0)))
        QTest.mousePress(g, Qt.MouseButton.LeftButton, pos=node)
        QTest.mouseMove(g, target)
        QTest.mouseRelease(g, Qt.MouseButton.LeftButton, pos=target)
        f = c.eq_state().param_filters()[0]
        assert abs(math.log2(f.fc / 4000)) < 0.05 and abs(f.gain - 6.0) < 0.3
        ev = QWheelEvent(QPointF(target), QPointF(g.mapToGlobal(target)), QPoint(0, 0), QPoint(0, 240),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(g, ev)
        assert pump(app, 1.5, lambda: c.eq_state().param_filters()[0].q > 1.2)   # wheel up: narrower
    finally:
        w.close()
        pump(app, 0.3)


def test_row_play_button_and_sorting(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from tidalapo.ui.widgets import COL_NUM, COL_TITLE, TrackTable

    t = TrackTable(show_added=False)
    t.resize(900, 400)
    t.show()
    tracks = [TrackRef("tidal", str(i), name, "A", "B", 60.0 + i) for i, name in enumerate(["b", "c", "a"])]
    t.set_tracks(tracks)
    pump(app, 0.2)
    played = []
    t.playRequested.connect(lambda ts, i: played.append(([x.title for x in ts], i)))
    QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=t.visualRect(t.proxy.index(1, COL_NUM)).center())
    assert played == [(["b", "c", "a"], 1)]      # single click on the row's play button
    t.horizontalHeader().sectionClicked.emit(COL_TITLE)
    assert [x.title for x in t.visible_tracks()] == ["a", "b", "c"]
    t.horizontalHeader().sectionClicked.emit(COL_TITLE)
    assert [x.title for x in t.visible_tracks()] == ["c", "b", "a"]
    t.horizontalHeader().sectionClicked.emit(COL_TITLE)
    assert [x.title for x in t.visible_tracks()] == ["b", "c", "a"]   # third click: original order
    t.close()


def test_vertical_wheel_over_a_shelf_scrolls_the_page(app):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget

    from tidalapo.providers.base import AlbumRef
    from tidalapo.ui.widgets import Shelf, smooth

    body = QWidget()
    lay = QVBoxLayout(body)
    shelf = Shelf("Albums")
    shelf.view.set_items([AlbumRef("tidal", str(i), f"Album {i}", "A") for i in range(40)])
    lay.addWidget(shelf)
    filler = QLabel("x")
    filler.setFixedHeight(3000)
    lay.addWidget(filler)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(body)
    smooth(area)
    area.resize(800, 600)
    area.show()
    pump(app, 0.3)

    def wheel(dx, dy):
        vp = shelf.view.viewport()
        pos = QPointF(vp.rect().center())
        ev = QWheelEvent(pos, QPointF(vp.mapToGlobal(vp.rect().center())), QPoint(0, 0), QPoint(dx, dy),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(vp, ev)

    wheel(0, -120)                                      # wheel down over the shelf
    assert pump(app, 1, lambda: area.verticalScrollBar().value() > 50)
    assert shelf.view.horizontalScrollBar().value() == 0
    wheel(-120, 0)                                      # sideways (touchpad swipe / tilt wheel)
    assert pump(app, 1, lambda: shelf.view.horizontalScrollBar().value() > 50)
    area.close()
