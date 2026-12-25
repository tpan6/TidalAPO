"""GUI integration test: real MainWindow + Controller + libmpv (null output),
offscreen Qt platform, with a MOCKED streaming provider (no network).

Verifies wiring (search -> queue -> resolve -> engine), auto-advance across a
sample-rate change, EQ import/bypass/preamp, the visible BLOCKED state and the
login dialog flow. Not a WASAPI test.
"""

from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path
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


def make_window(app, tmp_path, files, extra=None, monkeypatch=None, **settings_fields):
    settings = AppSettings(**settings_fields)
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
        assert pump(app, 3, lambda: c.favorite_ids == {"0"})                 # (its own request: may come later)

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


def _span_center(font, links, rect, i):
    from PySide6.QtGui import QFontMetrics

    from tidalapo.ui.widgets import link_spans

    return link_spans(QFontMetrics(font), links, rect)[i][0].center()


def test_artist_names_are_links_everywhere(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from tidalapo.providers.base import AlbumRef
    from tidalapo.ui.widgets import COL_ALBUM, COL_ARTIST, CardView, TrackTable, scaled_font

    duo = TrackRef("tidal", "1", "Duet", "Ann, Bob", "LP", 60.0, album_id="77", artist_id="10",
                   artists=(("10", "Ann"), ("20", "Bob")))
    plain = TrackRef("local", "x", "File", "Someone", "", 60.0)
    assert duo.artist_links() == [("10", "Ann"), ("20", "Bob")] and plain.artist_links() == [(None, "Someone")]

    # track table: each name opens its own artist, the album cell opens the album
    t = TrackTable(show_added=False)
    t.resize(1000, 300)
    t.show()
    t.set_tracks([duo, plain])
    pump(app, 0.2)
    artists, albums = [], []
    t.artistRequested.connect(artists.append)
    t.albumRequested.connect(albums.append)
    cell = t.link_rect(t.visualRect(t.proxy.index(0, COL_ARTIST)))
    QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=_span_center(t.font(), duo.artist_links(), cell, 1))
    QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=_span_center(t.font(), duo.artist_links(), cell, 0))
    cell = t.link_rect(t.visualRect(t.proxy.index(0, COL_ALBUM)))
    QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=_span_center(t.font(), [("77", "LP")], cell, 0))
    cell = t.link_rect(t.visualRect(t.proxy.index(1, COL_ARTIST)))   # no id: not a link
    QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=_span_center(t.font(), plain.artist_links(), cell, 0))
    assert artists == ["20", "10"] and albums == ["77"]
    t.close()

    # card subtitle (album card): the artist name under the cover
    v = CardView()
    v.resize(900, 400)
    v.show()
    v.set_items([AlbumRef("tidal", "5", "Record", "Cara", artist_id="30")])
    pump(app, 0.2)
    from_cards = []
    v.artistRequested.connect(from_cards.append)
    idx = v.model().index(0, 0)
    QTest.mouseClick(v.viewport(), Qt.MouseButton.LeftButton,
                     pos=_span_center(scaled_font(v.font(), 0.92), [("30", "Cara")], v._subtitle_rect(idx), 0))
    assert from_cards == ["30"]
    v.close()

    # player bar, queue and Now Playing go through the window to the artist / album page
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        opened = []
        w.open_artist_id = lambda aid: opened.append(("artist", aid))
        w.open_album_id = lambda aid: opened.append(("album", aid))
        w.player.artistClicked.disconnect()
        w.player.albumClicked.disconnect()
        w.player.artistClicked.connect(w.open_artist_id)
        w.player.albumClicked.connect(w.open_album_id)
        w.player.set_track(duo, False, "Mix")
        pump(app, 0.2)
        line = w.player.artist
        assert line.text() == "Ann, Bob" and w.player.title.text() == "Duet"
        QTest.mouseClick(line, Qt.MouseButton.LeftButton, pos=_span_center(line.font(), duo.artist_links(), line.rect(), 1))
        QTest.mouseClick(w.player.title, Qt.MouseButton.LeftButton,
                         pos=_span_center(w.player.title.font(), [("77", "Duet")], w.player.title.rect(), 0))
        assert opened == [("artist", "20"), ("album", "77")]

        got = []
        w.queue_panel.artistRequested.connect(got.append)
        c.add_tracks([duo, duo], play_now=False)
        w._set_queue_visible(True)
        pump(app, 0.5)
        qv = w.queue_panel.view
        hit = None
        for row in range(w.queue_panel.model.rowCount()):
            if w.queue_panel.model.rows[row][0] == "track":
                from tidalapo.ui.chrome import _queue_artist_rect

                idx = w.queue_panel.model.index(row, 0)
                state = w.queue_panel.model.rows[row][2][1]
                rect = _queue_artist_rect(qv.visualRect(idx), state)
                hit = _span_center(scaled_font(qv.font(), 0.9), duo.artist_links(), rect, 0)
                break
        assert hit is not None and w.queue_panel._link_under(hit)[2] == "10"
        QTest.mouseClick(qv.viewport(), Qt.MouseButton.LeftButton, pos=hit)
        assert pump(app, 1, lambda: got == ["10"])

        # Now Playing: artist names and the title (-> album)
        opened.clear()
        np = w.now_page
        np.set_track(duo)
        w._now_playing("")
        pump(app, 0.3)
        a = np.t_artist
        QTest.mouseClick(a, Qt.MouseButton.LeftButton, pos=_span_center(a.font(), duo.artist_links(), a.rect(), 1))
        QTest.mouseClick(np.t_title, Qt.MouseButton.LeftButton, pos=np.t_title.rect().center())
        assert opened == [("artist", "20"), ("album", "77")]
    finally:
        w.close()
        pump(app, 0.3)


def test_device_and_eq_changes_keep_play_pause_state(app, tmp_path):
    """Switching device / exclusive mode reopens the track: paused stays paused (same spot), playing keeps playing.
    EQ edits apply live and never reopen it."""
    from tidalapo.eq.device_eq import ParamFilter

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=20.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    loads = []
    real_load = c.engine.load
    c.engine.load = lambda item, start=0.0, autoplay=True: (loads.append(autoplay), real_load(item, start, autoplay))
    try:
        c.add_local_paths([str(files[44100])], play_now=True)
        assert pump(app, 8, lambda: c.is_playing() and (c.engine.status().position or 0) > 0.5)
        c.toggle_play()                                                    # pause
        assert pump(app, 2, lambda: c.engine.status().paused)
        pos = c.engine.status().position
        loads.clear()
        c.set_param_filters([ParamFilter("PK", 1000, 4, 1.0)])
        c.set_graphic_gains("graphic10", [2.0] * 10)
        c.set_eq_enabled(False)
        pump(app, 1)
        assert loads == [] and c.engine.status().paused                    # EQ: live, no reopen, still paused
        c.set_output(device="dac-b")
        assert pump(app, 3, lambda: loads == [False])
        c.set_output(exclusive=not c.settings.exclusive)
        assert pump(app, 3, lambda: loads == [False, False])
        pump(app, 2)
        st = c.engine.status()
        assert st.loaded and st.paused and not c.is_playing() and abs((st.position or 0) - pos) < 0.3
        c.toggle_play()                                                    # play
        assert pump(app, 3, lambda: c.is_playing())
        c.set_output(device="dac-c")
        assert pump(app, 3, lambda: loads[-1:] == [True])
        assert pump(app, 5, lambda: not c.engine.status().paused and (c.engine.status().position or 0) > pos + 0.5)
    finally:
        w.close()
        pump(app, 0.3)


def test_click_on_the_progress_bar_seeks_there(app, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=20.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.add_local_paths([str(files[44100])], play_now=True)
        assert pump(app, 8, lambda: c.is_playing() and (c.last_status.duration or 0) > 19)
        s = w.player.slider
        seeks = []
        w.player.seekTo.connect(seeks.append)
        at = QPoint(int(s.width() * 0.75), s.height() // 2)
        assert abs(s.value_at(at) / s.maximum() - 0.75) < 0.03
        QTest.mouseClick(s, Qt.MouseButton.LeftButton, pos=at)          # one click, not a page step
        assert len(seeks) == 1 and abs(seeks[0] - 15.0) < 0.8
        assert pump(app, 4, lambda: abs((c.engine.status().position or 0) - 15.5) < 1.5)
        vol = w.player.volume
        QTest.mouseClick(vol, Qt.MouseButton.LeftButton, pos=QPoint(int(vol.width() * 0.25), vol.height() // 2))
        assert abs(vol.value() - 25) < 6                                  # the volume slider jumps too
    finally:
        w.close()
        pump(app, 0.3)


def test_search_suggestions_while_typing(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from tidalapo.providers.base import ArtistRef
    from tidalapo.ui.chrome import suggestion_rows

    hit = ArtistRef("tidal", "5", "Gen")
    res = SearchResults(tracks=[TrackRef("tidal", "0", "Tone", "Gen")], artists=[hit], top_hit=hit)
    assert [k for k, _v in suggestion_rows("ge", res)] == ["search", "ref", "ref"]     # top hit not repeated

    files = {r: p for r, p in zip((44100, 48000), write_rate_set(tmp_path, rates=(44100, 48000), seconds=2.0))}
    w, c, prov = make_window(app, tmp_path, files)
    asked = []
    real_suggest = prov.suggest
    prov.suggest = lambda q, limit=4: (asked.append(q), real_suggest(q, limit))[1]
    try:
        prov.state = AuthState.LOGGED_IN
        c.settings.recent_searches = ["older"]
        tb = w.topbar
        w.activateWindow()
        tb.edit.setFocus()
        assert pump(app, 2, lambda: tb.edit.hasFocus())
        assert pump(app, 1, lambda: tb.suggestions_visible())
        assert tb.popup().model.rows == [("header", "Recent searches"), ("recent", "older")]
        QTest.keyClicks(tb.edit, "Ton")
        assert pump(app, 3, lambda: len(tb.popup().model.rows) > 1 and tb.popup().model.rows[1][0] == "ref")
        assert asked == ["Ton"]                                            # one request after typing settles
        rows = tb.popup().model.rows
        assert rows[0] == ("search", "Ton") and rows[1][1].title == "Tone 44100"
        QTest.keyClick(tb.edit, Qt.Key.Key_Down)                           # "Search for ..."
        QTest.keyClick(tb.edit, Qt.Key.Key_Down)                           # first track
        QTest.keyClick(tb.edit, Qt.Key.Key_Return)
        assert not tb.suggestions_visible()
        assert pump(app, 8, lambda: c.queue.current() is not None and c.queue.current().id == "0")
        assert c.settings.recent_searches[:2] == ["Ton", "older"]

        tb.edit.setFocus()
        tb.edit.clear()
        assert pump(app, 1, lambda: tb.popup().model.rows[:2] == [("header", "Recent searches"), ("recent", "Ton")])
        idx = tb.popup().model.index(2, 0)                                 # the x on "older"
        r = tb.popup().view.visualRect(idx)
        QTest.mouseClick(tb.popup().view.viewport(), Qt.MouseButton.LeftButton, pos=r.center().__class__(r.right() - 20, r.center().y()))
        assert c.settings.recent_searches == ["Ton"]
        QTest.keyClick(tb.edit, Qt.Key.Key_Escape)
        assert not tb.suggestions_visible()
    finally:
        w.close()
        pump(app, 0.3)


def test_last_song_queue_and_spot_come_back_after_restart(app, tmp_path):
    files = {r: p for r, p in zip((44100, 48000), write_rate_set(tmp_path, rates=(44100, 48000), seconds=20.0))}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.add_local_paths([str(files[44100]), str(files[48000])])        # the first starts playing
        assert pump(app, 8, lambda: c.is_playing() and (c.last_status.duration or 0) > 19)
        c.queue.context = "Test mix"
        c.seek(12.0)
        assert pump(app, 4, lambda: abs((c.engine.status().position or 0) - 12.5) < 1.5)
        c.toggle_play()                                                    # paused at ~12 s
        assert pump(app, 2, lambda: c.engine.status().paused)
    finally:
        w.close()                                                          # closing remembers the session
        pump(app, 0.3)
    saved = c.settings.last_session
    assert saved["queue"]["context"] == "Test mix" and len(saved["queue"]["tracks"]) == 2
    assert abs(saved["position"] - 12.0) < 1.5

    # next launch: same settings -> same queue and track, shown paused at the same spot
    settings = c.settings
    prov = FakeProvider(files)
    c2 = Controller("null", settings, lambda l: MpvEngine(OutputSettings(ao="null"), l), prov,
                    presets=PresetStore(tmp_path / "presets"))
    w2 = MainWindow(c2)
    w2.show()
    try:
        assert [t.id for t in c2.queue.items] == [str(files[44100]), str(files[48000])] and c2.queue.index == 0
        assert not c2.engine.status().loaded and not c2.is_playing()      # nothing plays by itself
        pump(app, 1)
        assert not c2.engine.status().loaded
        assert w2.player.title.text() == Path(files[44100]).stem and w2.player.source.text().endswith("Test mix")
        assert w2.player.pos.text() == "0:12"
        c2.toggle_play()                                                   # play: continues at ~12 s
        assert pump(app, 8, lambda: c2.is_playing() and (c2.engine.status().position or 0) > 11)
        assert c2.engine.status().position < 15
    finally:
        w2.close()
        pump(app, 0.3)


def test_quality_badge_turns_gold_for_hi_res(app):
    from dataclasses import replace

    from tidalapo.audio.engine import AudioFormat, EngineStatus, ExclusiveState
    from tidalapo.ui.chrome import PlayerBar

    bar = PlayerBar(100)
    ok = replace(EngineStatus(OutputSettings()), loaded=True, rate=RateVerdict.MATCHED, exclusive=ExclusiveState.CONFIRMED)

    def badge(bits, hz, **kw):
        st = replace(ok, stream_info=StreamInfo(codec="FLAC", sample_rate=hz, bit_depth=bits, origin="tidal"),
                     source=AudioFormat(samplerate=hz), **kw)
        bar.update_status(st)
        return bar.badge.text(), bar.badge.property("state")

    assert badge(16, 44100) == ("16-bit 44.1kHz", "")                 # CD quality: teal
    assert badge(24, 96000) == ("24-bit 96kHz", "hires")              # hi-res: gold
    assert badge(24, 44100)[1] == "hires" and badge(16, 96000)[1] == "hires"
    assert badge(24, 96000, exclusive=ExclusiveState.UNCONFIRMED)[1] == "warn"   # a warning still wins
    assert badge(24, 192000, rate=RateVerdict.BLOCKED)[1] == "bad"
    bar.close()


def test_parametric_editor_offers_every_apo_filter_type(app, tmp_path):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QComboBox, QDoubleSpinBox

    from tidalapo.eq.device_eq import PARAM_LABELS, ParamFilter
    from tidalapo.ui.eq_editors import COL_Q, COL_TYPE

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        w.go("eq")
        ed = w.eq_view.parametric
        assert len(ed.more_btn.menu().actions()) == 7                 # LS, HS, LP, HP, BP, NO, AP
        combo = None
        for kind in ("LS", "NO", "LP", "BP", "AP", "HS"):
            ed._add(kind)
        assert [f.type for f in c.eq_state().param_filters()] == ["LS", "NO", "LP", "BP", "AP", "HS"]
        combo = ed.table.cellWidget(0, COL_TYPE)
        assert isinstance(combo, QComboBox) and combo.count() == len(PARAM_LABELS) == 12
        slope = ed.table.cellWidget(0, COL_Q)
        assert isinstance(slope, QDoubleSpinBox) and slope.suffix() == " dB/oct" and slope.value() == 12.0
        assert not ed.table.cellWidget(2, COL_Q).isEnabled()           # LP: Butterworth, fixed Q
        assert ed.table.cellWidget(1, COL_Q).value() == 10.0           # notch starts narrow

        g = ed.graph
        g.resize(900, 320)
        pump(app, 0.2)
        node = g._nodes()[0]
        ev = QWheelEvent(QPointF(node), QPointF(g.mapToGlobal(node.toPoint())), QPoint(0, 0), QPoint(0, -240),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(g, ev)                                  # scroll down on the LS shelf: gentler slope
        assert pump(app, 1.5, lambda: c.eq_state().param_filters()[0].slope < 11.0)

        combo.setCurrentIndex(list(PARAM_LABELS).index("PK"))          # change the type from the table
        assert pump(app, 1, lambda: c.eq_state().param_filters()[0].type == "PK")
        assert ed.table.cellWidget(0, COL_Q).suffix() == ""

        # refilling the table (twice in a row, as set_param_filters + preamp do) leaves no old widgets behind
        from PySide6.QtWidgets import QWidget

        c.set_param_filters([ParamFilter("PK", 100.0 * i + 50, 1.0, 1.0) for i in range(7)])
        c.set_mode_preamp(-3.0)
        pump(app, 0.5)
        t = ed.table
        owned = set()
        for r in range(t.rowCount()):
            for col in range(t.columnCount()):
                cw = t.cellWidget(r, col)
                owned |= {id(cw)} | {id(x) for x in cw.findChildren(QWidget)}
        strays = [x for x in t.viewport().findChildren(QDoubleSpinBox) if x.isVisible() and id(x) not in owned]
        assert strays == []
    finally:
        w.close()
        pump(app, 0.3)


def test_line_out_bypasses_the_eq_per_device(app, tmp_path):
    from tidalapo.eq.device_eq import ParamFilter

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=2.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.set_output(device="dac-a")
        c.set_param_filters([ParamFilter("PK", 1000, 4, 1.0)])
        c.add_local_paths([str(files[44100])], play_now=True)
        assert pump(app, 8, lambda: c.last_status.loaded and c.last_status.eq_enabled)
        menu = w._build_device_menu()                                      # the headphones button's menu
        acts = {a.data(): a for a in menu.actions() if a.data() in ("phone", "line")}
        assert acts["phone"].isChecked() and not acts["line"].isChecked()
        acts["line"].trigger()
        assert c.output_mode() == "line" and c.settings.output_mode == {"dac-a": "line"}
        assert pump(app, 3, lambda: not c.last_status.eq_enabled)          # bypassed right away
        assert c.eq_state().enabled and c.eq_label() == "Parametric" and not c.eq_active()   # EQ kept
        assert "line out" in w.player.eq_btn.toolTip() and w.eq_view.output.currentIndex() == 1
        assert not w.eq_view.line_note.isHidden() and "bypassed" in w.eq_view.state.text()
        assert "Line out" in w._device_eq_text("dac-a")
        c.set_param_filters([ParamFilter("PK", 1000, 6, 1.0)])             # editing in line out: saved, still off
        pump(app, 0.5)
        assert not c.last_status.eq_enabled
        w._switch_device("dac-b")                                          # each device has its own mode
        assert c.output_mode() == "phone"
        w._switch_device("dac-a")
        assert c.output_mode() == "line" and w.eq_view.output.currentIndex() == 1
        w.eq_view.output.setCurrentIndex(0)                                 # phone out from the EQ page
        assert c.output_mode() == "phone" and c.settings.output_mode == {}
        assert pump(app, 8, lambda: c.last_status.loaded and c.last_status.eq_enabled)
        assert c.eq_state().param_filters()[0].gain == 6 and w.eq_view.line_note.isHidden()
    finally:
        w.close()
        pump(app, 0.3)


def test_po_lo_toggle_in_the_player_bar(app, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from tidalapo.eq.device_eq import ParamFilter

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=2.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.set_output(device="dac-a")
        c.set_param_filters([ParamFilter("PK", 1000, 4, 1.0)])
        t = w.player.out_mode
        assert t.mode == "phone" and t.isVisible()
        QTest.mouseClick(t, Qt.MouseButton.LeftButton, pos=QPoint(t.width() * 3 // 4, t.height() // 2))   # "LO"
        assert c.output_mode() == "line" and t.mode == "line" and not c.eq_active()
        assert w.eq_view.output.currentIndex() == 1                      # the EQ page follows
        w.eq_view.output.setCurrentIndex(0)                               # and the pill follows the EQ page
        assert t.mode == "phone" and c.eq_active()
        QTest.mouseClick(t, Qt.MouseButton.LeftButton, pos=QPoint(t.width() * 3 // 4, t.height() // 2))
        w._switch_device("dac-b")                                         # another device: its own mode
        assert t.mode == "phone"
        w._switch_device("dac-a")
        assert t.mode == "line"
    finally:
        w.close()
        pump(app, 0.3)


def test_minimize_song_page_lyrics_icon_and_line_out_speaker(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence
    from PySide6.QtTest import QTest

    from tidalapo.ui import icons

    assert icons._ICONS["lyrics"] != icons._ICONS["queue"] and "rect" in icons._ICONS["lyrics"]   # a microphone
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        w.go("eq")
        w._now_playing("")
        pump(app, 0.2)
        page = w.now_page
        assert w.current_page() is page and page.minimize.isVisible()
        r = page.minimize.geometry()
        assert r.right() > page.width() - 40 and r.top() < 40                  # top right corner
        QTest.mouseClick(page.minimize, Qt.MouseButton.LeftButton)
        assert w.current_page() is w.eq_page                                     # back where we were
        w._now_playing("lyrics")
        esc = [a for a in w.actions() if a.shortcut() == QKeySequence(Qt.Key.Key_Escape)]
        assert len(esc) == 1
        esc[0].trigger()
        assert w.current_page() is w.eq_page
        esc[0].trigger()                                                         # elsewhere Esc changes nothing
        assert w.current_page() is w.eq_page

        headphones = w.player.out_btn.icon().cacheKey()
        c.set_output_mode("line")
        assert "line out" in w.player.out_btn.toolTip() and w.player.out_btn.icon().cacheKey() != headphones
        c.set_output_mode("phone")
        assert w.player.out_btn.toolTip() == "Output device"
    finally:
        w.close()
        pump(app, 0.3)


def test_gold_accent_while_hi_res_plays(app, tmp_path):
    from dataclasses import replace

    from tidalapo.audio.engine import AudioFormat, EngineStatus, ExclusiveState
    from tidalapo.ui import theme

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    bar = w.player
    seen = []
    bar.accentChanged.connect(seen.append)
    ok = replace(EngineStatus(OutputSettings()), loaded=True, rate=RateVerdict.MATCHED,
                 exclusive=ExclusiveState.CONFIRMED)

    def status(bits, hz, **kw):
        return replace(ok, stream_info=StreamInfo(codec="FLAC", sample_rate=hz, bit_depth=bits, origin="tidal"),
                       source=AudioFormat(samplerate=hz), **kw)

    try:
        assert theme.ACCENT == theme.TEAL
        bar.update_status(status(24, 96000))                                   # verified hi-res: gold
        assert seen == [True] and theme.ACCENT == theme.GOLD
        checked = "QCheckBox::indicator:checked {{ background: {}".format
        assert checked(theme.GOLD) in app.styleSheet() and app.palette().highlight().color().name() == theme.GOLD
        bar.update_status(status(16, 44100, rate=RateVerdict.PENDING))         # next track still opening: stays
        assert seen == [True] and theme.is_gold()
        bar.update_status(status(16, 44100))                                   # verified CD quality: teal again
        assert seen == [True, False] and theme.ACCENT == theme.TEAL and checked(theme.TEAL) in app.styleSheet()
        bar.update_status(status(24, 192000, exclusive=ExclusiveState.UNCONFIRMED))   # hi-res but a warning
        assert seen == [True, False] and not theme.is_gold()
    finally:
        w._set_accent(False)
        w.close()
        pump(app, 0.3)


def test_image_loader_order_and_stand_in(app):
    from PySide6.QtGui import QColor, QImage

    from tidalapo.ui import images

    ld = images.ImageLoader()
    sent = []
    ld._send = lambda url: (sent.append(url), setattr(ld, "_inflight", ld._inflight + 1))
    thumbs = [f"https://resources.tidal.com/images/a/b/c{i}/160x160.jpg" for i in range(12)]
    for u in thumbs:
        assert ld.get(u, 42, 4) is None
    assert sent == thumbs[:images.MAX_INFLIGHT]               # at most 8 at once ...
    assert list(ld._waiting) == thumbs[images.MAX_INFLIGHT:][::-1]   # ... the rest newest first

    # the song page wants the 640 px cover of something whose 160 px version is already here
    small = "https://resources.tidal.com/images/x/y/z/160x160.jpg"
    big = small.replace("160x160", "640x640")
    img = QImage(160, 160, QImage.Format.Format_ARGB32)
    img.fill(QColor("#c0392b"))
    ld._images[small] = img
    ld._variants[images.image_base(small)] = small
    pm = ld.get(big, 440, 10)
    assert pm is not None and pm.width() >= 440                # shown at once, scaled up
    assert big in sent                                         # big covers skip the line
    assert ld.get(big, 440, 10) is pm                          # the stand-in is scaled only once

    ld.prefetch([thumbs[0], "https://resources.tidal.com/images/p/q/r/640x640.jpg"])
    assert ld._waiting[-1].endswith("/p/q/r/640x640.jpg")      # prefetch waits behind what's on screen


def test_shuffle_starts_on_a_random_song(app, tmp_path, monkeypatch):
    from tidalapo.ui.pages import _shuffle_play
    from tidalapo.ui.widgets import TrackTable

    tracks = [TrackRef("tidal", str(i), f"T{i}", "A", "B", 60.0) for i in range(20)]
    table = TrackTable(show_added=False)
    table.set_tracks(tracks)
    starts, modes = [], []

    class C:
        def set_shuffle(self, on):
            modes.append(on)

    table.playRequested.connect(lambda ts, i: starts.append(i))
    for _ in range(12):
        _shuffle_play(C(), table)
    assert modes == [True] * 12 and len(set(starts)) > 1 and any(s != 0 for s in starts)

    # cards / menus (play_ref with shuffle): same idea, through the real controller and queue
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        monkeypatch.setattr("random.randrange", lambda n: n - 1)       # "random" = the last track
        played = []
        c.play_tracks = lambda ts, i, ctx="": played.append((len(ts), i))
        c.tracks_for = lambda ref: (tracks, "Mix")
        c.play_ref(object(), shuffle=True)
        assert pump(app, 3, lambda: played == [(20, 19)]) and c.queue.shuffled
    finally:
        c.set_shuffle(False)
        w.close()
        pump(app, 0.3)


def _press(w, keys):                                    # through the real key actions (as the keyboard does)
    from PySide6.QtGui import QKeySequence

    for a in w.actions():
        if any(sc.matches(QKeySequence(keys)) == QKeySequence.SequenceMatch.ExactMatch for sc in a.shortcuts()):
            a.trigger()
            return
    raise AssertionError(f"no action for {keys}")


def test_zoom_keys_resize_everything_in_the_running_window(app, tmp_path, monkeypatch):
    from tidalapo.ui import live_zoom

    if not live_zoom.available():
        pytest.skip("this Qt build has no live scaling: the app reopens instead (next test)")
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    monkeypatch.setattr(live_zoom, "largest_fitting", lambda *a: 3.0)     # (the offscreen screen is tiny)
    try:
        w.resize(1300, 800)
        pump(app, 0.3)
        width = w.width()
        _press(w, "Ctrl+=")
        _press(w, "Ctrl+=")                               # two quick presses: one re-layout, at 120 %
        assert pump(app, 2, lambda: live_zoom.current() == 1.2)
        assert not w._zoom_timer.isActive() and w._relaunch is None     # no restart
        assert c.settings.ui_scale == 1.2 and abs(w.width() - width / 1.2) <= 2   # same on screen, fewer px
        _press(w, "Ctrl+0")
        assert pump(app, 2, lambda: live_zoom.current() == 1.0) and abs(w.width() - width) <= 2
        monkeypatch.setattr(live_zoom, "largest_fitting", lambda *a: 1.27)    # a small screen: capped
        _press(w, "Ctrl+=")
        _press(w, "Ctrl+=")
        _press(w, "Ctrl+=")
        assert pump(app, 2, lambda: live_zoom.current() == 1.25) and "fits this screen" in w.toast.text()
    finally:
        live_zoom.apply(1.0)                               # (the scale is process-wide: leave it as it was)
        w.close()
        pump(app, 0.3)


def test_zoom_keys_reopen_the_app_where_qt_cannot_rescale(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QProcess

    from tidalapo.app import relaunch_argv
    from tidalapo.ui import live_zoom

    argv = relaunch_argv(["--resume"])
    assert argv[-1] == "--resume" and argv[1].endswith("launch_tidalapo.pyw")

    monkeypatch.setattr(live_zoom, "available", lambda: False)
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    started = []
    monkeypatch.setattr(QProcess, "startDetached", staticmethod(lambda prog, args: started.append([prog, *args])))
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: started.append("quit")))

    def press(keys):                                   # through the real key actions (as the keyboard does)
        from PySide6.QtGui import QKeySequence

        for a in w.actions():
            if any(sc.matches(QKeySequence(keys)) == QKeySequence.SequenceMatch.ExactMatch for sc in a.shortcuts()):
                a.trigger()
                return
        raise AssertionError(f"no action for {keys}")

    press("Ctrl+=")
    assert w._zoom_target == 1.1 and w._zoom_timer.isActive()      # (not reset to 100 %)
    press("Ctrl+-")
    assert w._zoom_target == 1.0 and not w._zoom_timer.isActive()
    w.zoom(+1)
    w.zoom(+1)                                         # two presses: one restart, at 120 %
    assert w._zoom_timer.isActive() and w._zoom_target == 1.2
    w.zoom(0)                                          # Ctrl 0: back to 100 % = what is running: nothing to do
    assert not w._zoom_timer.isActive()
    w.zoom(-1)
    w._zoom_timer.stop()
    w._apply_zoom()                                    # (what the timer does)
    pump(app, 0.3)
    assert c.settings.ui_scale == 0.9 and c.settings.window_geometry
    assert started and started[0][1].endswith("launch_tidalapo.pyw") and started[-1] == "quit"


def test_artist_popular_tracks_view_all(app, tmp_path):
    from tidalapo.providers.base import ArtistPage, ArtistRef

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, prov = make_window(app, tmp_path, files)
    tracks = [TrackRef("tidal", str(i), f"Hit {i}", "A", "B", 180.0) for i in range(12)]
    prov.artist_page = lambda aid: ArtistPage(ArtistRef("tidal", aid, "A"), top_tracks=tracks)
    try:
        prov.state = AuthState.LOGGED_IN
        w.open(ArtistRef("tidal", "7", "A"))
        page = w.current_page()
        assert pump(app, 3, lambda: page.top.source.rowCount() == 12)
        five = page.top.height()
        assert page.view_all.isVisibleTo(page) and page.view_all.text() == "View all"
        page.view_all.click()
        assert page.top.height() > five * 2 and page.view_all.text() == "Show less"
        page.view_all.click()
        assert page.top.height() == five
        assert len(page.top.visible_tracks()) == 12             # Play / Shuffle still use all of them
    finally:
        w.close()
        pump(app, 0.3)


def test_narrow_window_layout(app, tmp_path):
    from tidalapo.ui.widgets import COL_ADDED, COL_ALBUM, TrackTable

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        c.settings.queue_visible = True
        w.resize(1600, 900)
        pump(app, 0.3)
        assert not w.sidebar.compact and w.queue_panel.isVisible()
        w.resize(960, 640)                                       # half of a 1080p screen
        pump(app, 0.3)
        assert (w.width(), w.height()) == (960, 640)
        assert w.sidebar.compact and w.sidebar.width() == 72
        assert not w.queue_panel.isVisible() and c.settings.queue_visible   # stepped aside, still wanted
        w.player.queueToggled.emit(True)                         # the queue button still opens it
        pump(app, 0.3)
        assert w.queue_panel.isVisible()
        w.resize(1600, 900)
        pump(app, 0.3)
        assert not w.sidebar.compact and w.queue_panel.isVisible()
        assert not w.player.volume.isHidden()
        w.resize(960, 640)
        pump(app, 0.3)
        assert w.player.volume.isHidden()                        # the volume slider folds away when narrow

        t = TrackTable(show_added=True)
        t.set_tracks([TrackRef("tidal", "1", "Song", "A", "B", 60.0)])
        t.resize(1000, 300)
        t.show()
        pump(app, 0.1)
        assert not t.isColumnHidden(COL_ADDED) and not t.isColumnHidden(COL_ALBUM)
        t.resize(700, 300)
        pump(app, 0.1)
        assert t.isColumnHidden(COL_ADDED) and not t.isColumnHidden(COL_ALBUM)
        t.resize(560, 300)
        pump(app, 0.1)
        assert t.isColumnHidden(COL_ALBUM)
        t.close()
    finally:
        w.close()
        pump(app, 0.3)


def test_player_bar_is_glass_over_the_page(app, tmp_path):
    from PySide6.QtCore import Qt

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        w.resize(1300, 800)
        pump(app, 0.3)
        root, bar = w.centralWidget(), w.player
        assert bar.parent() is root and bar.geometry().bottom() == root.height() - 1
        assert w.body.geometry().bottom() == root.height() - 1 - bar.height()   # pages stop at the bar
        assert bar.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        bar._glass_timer.stop()
        bar._glass_at = 0.0
        bar._grab_glass()                                                 # the page, blurred
        assert bar._glass is not None and not bar._glass_dirty
        assert abs(bar._glass_src.height() * bar.GLASS_SCALE - bar.height()) <= bar.GLASS_SCALE
        page = w.current_page()
        sa = getattr(page, "scroll", None)
        if sa is not None:                                                # scrolling re-takes the glass
            sa.verticalScrollBar().valueChanged.emit(5)
            assert bar._glass_dirty
            # opaque, so Qt scrolls it by moving what's on screen (nothing on top of it: it ends at the bar)
            assert page.body.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        w._now_playing("lyrics")                                          # song page: no glass
        pump(app, 0.2)
        assert not bar.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        assert w.body.geometry().bottom() == root.height() - 1 - bar.height()
        w.close_now_playing()
        pump(app, 0.2)
        assert bar.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        assert w.body.geometry().bottom() == root.height() - 1 - bar.height()
    finally:
        w.close()
        pump(app, 0.3)


def test_glass_shows_the_page_going_on_below_the_bar(app, tmp_path):
    """The page ends at the bar; the glass shows what the page has next (blurred), not black."""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QAbstractScrollArea, QWidget

    w, c, _ = make_window(app, tmp_path, {})
    try:
        w.resize(1300, 800)
        w.go("eq")
        pump(app, 0.4)
        bar = w.player
        area = next(a for a in w.eq_page.findChildren(QAbstractScrollArea) if hasattr(a, "widget")
                    and a.widget() is not None and a.isVisible())
        area.verticalScrollBar().setValue(0)
        pump(app, 0.2)
        content, vp = area.widget(), area.viewport()
        y = content.mapFrom(vp, vp.rect().bottomLeft()).y() + 1          # just below what's visible
        marker = QWidget(content)
        marker.setStyleSheet("background: #ff0000;")
        marker.setGeometry(0, y, content.width(), bar.height())
        marker.show()
        pump(app, 0.1)
        assert bar._going_on(w.body, bar.geometry().top() - w.body.geometry().top()) == [area]
        bar._grab_glass()
        img = bar._glass.toImage()
        mid = img.pixelColor(img.width() // 2 if img.width() < 999 else 400, int(bar._glass_src.center().y()))
        assert mid.red() > 120 and mid.green() < 80 and mid.blue() < 80, mid.name()   # red: the next content
        marker.deleteLater()
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())       # the page's end: blank
        pump(app, 0.2)
        bar._grab_glass()
        img = bar._glass.toImage()
        end = img.pixelColor(400, int(bar._glass_src.center().y()))
        assert end.red() < 60 and QColor(end).lightness() < 60
    finally:
        w.close()
        pump(app, 0.3)


def test_lists_scroll_clear_of_the_bar_and_cards_fill_the_width(app):
    from tidalapo.providers.base import AlbumRef, PlaylistRef
    from tidalapo.ui.widgets import CardView, RoomListView, card_lines

    from PySide6.QtCore import QStringListModel

    v = RoomListView()
    v.setModel(QStringListModel([f"row {i}" for i in range(40)]))
    v.setVerticalScrollMode(v.ScrollMode.ScrollPerPixel)
    v.resize(200, 300)
    v.show()
    pump(app, 0.2)
    natural = v.verticalScrollBar().maximum()
    v.set_bottom_room(88)
    pump(app, 0.2)
    assert v.verticalScrollBar().maximum() == natural + 88
    v.close()

    albums = [AlbumRef("tidal", str(i), f"Album {i}", "A") for i in range(10)]
    shelf = CardView(card=160, shelf=True)
    shelf.set_items(albums)
    for width in (1300, 1640, 1960):                     # e.g. the queue closing: the cards fill the row
        shelf.resize(width, 300)
        shelf.fill_width()
        slot = shelf.gridSize().width()
        n = min(10, max(1, (shelf._room() - 1) // (160 + CardView.GAP)))
        assert shelf.card >= 160 and 0 <= (shelf._room() - 1) - n * slot < n
    shelf.resize(4000, 300)                               # only 10 items: larger cards, but not huge
    shelf.fill_width()
    assert shelf.card == int(160 * CardView.MAX_GROW)

    grid = CardView(card=180, details=True)
    grid.set_items(albums * 3)
    grid.resize(1312, 700)
    grid.show()
    pump(app, 0.2)
    xs = {grid.visualRect(grid.model().index(i, 0)).x() for i in range(12)}
    assert len(xs) == 6                                   # 6 columns: no column's worth of empty space
    grid.close()

    tiles = CardView(card=360, tiles=True)                # home page shortcuts: side by side, never stacked
    tiles.set_items(albums[:4])
    tiles.fit_height()
    for width in (890, 1000, 1500):
        tiles.resize(width, 200)
        tiles.show()
        pump(app, 0.1)
        per_row = len({tiles.visualRect(tiles.model().index(i, 0)).x() for i in range(4)})
        rows = (4 + per_row - 1) // per_row
        assert per_row == min(4, max(1, (width - 1) // 360))
        assert tiles.height() >= rows * tiles.gridSize().height()          # every row fits (none cut off)
    tiles.close()

    # a playlist without an owner shows its track count once, not "50 tracks" over "50 TRACKS"
    assert card_lines(PlaylistRef("tidal", "1", "24/192", num_tracks=50), True) == ("", "50 TRACKS")
    assert card_lines(PlaylistRef("tidal", "1", "24/192", "Maatta", 51), True) == ("Maatta", "51 TRACKS")
    assert card_lines(PlaylistRef("tidal", "1", "24/192", num_tracks=50), False) == ("50 tracks", "")


def test_cover_tilt_follows_the_cursor_at_once(app):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from tidalapo.ui.pages import _Cover

    cov = _Cover(400)
    cov.show()
    pump(app, 0.1)
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(390, 200), QPointF(390, 200), Qt.MouseButton.NoButton,
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    cov.mouseMoveEvent(ev)
    assert cov._ry < -2.0                    # leaning already, before any timer tick
    assert pump(app, 3, lambda: cov._ry == cov._ty and not cov._tick.isActive())   # caught up, then idle
    cov.leaveEvent(QEvent(QEvent.Type.Leave))
    assert pump(app, 3, lambda: cov._rx == cov._ry == 0.0 and not cov._tick.isActive())   # (a slow CI Mac: <1 s)
    cov.close()


def test_logo_turns_gold_while_hi_res_plays(app, tmp_path):
    from tidalapo.ui import icons, theme

    assert theme.GOLD in icons.logo_svg(True) and theme.GOLD not in icons.logo_svg(False)
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        before = w.sidebar._logo.pixmap().toImage()
        w._set_accent(True)
        assert w.sidebar._logo.pixmap().toImage() != before
        assert w.windowIcon().cacheKey() == icons.app_icon(True).cacheKey()
        w._set_accent(False)
        assert w.windowIcon().cacheKey() == icons.app_icon(False).cacheKey()
    finally:
        w._set_accent(False)
        w.close()
        pump(app, 0.3)


def test_window_survives_messages_while_it_is_being_built(app, tmp_path, monkeypatch):
    """Windows may send the new window messages (nativeEvent, changeEvent) before __init__ is done; the
    taskbar buttons must already exist then. ('MainWindow' object has no attribute 'taskbar' stopped the app
    from opening.)"""
    import ctypes

    from shiboken6 import VoidPtr

    from tidalapo.ui.main_window import MainWindow

    msg = (ctypes.c_size_t * 6)()                   # a MSG with message = 0 (WM_NULL)
    ptr = VoidPtr(ctypes.addressof(msg))            # (what Qt passes)
    seen = []
    real_restore = MainWindow.restoreGeometry

    def restore(self, data):                        # the point where the native window gets created
        seen.append(hasattr(self, "taskbar"))
        assert self.nativeEvent(b"windows_generic_MSG", ptr)[0] is False
        return real_restore(self, data)

    monkeypatch.setattr(MainWindow, "restoreGeometry", restore)
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    geometry = "AdnQywADAAAAAAAIAAAAAAAABfcAAAPeAAAACAAAAB8AAAX3AAAD3gAAAAAAAAAACgAAAAAIAAAAHwAABfcAAAPe"
    w, c, _ = make_window(app, tmp_path, files, window_geometry=geometry)
    try:
        assert seen == [True] and w._ready
        bare = MainWindow.__new__(MainWindow)       # no attributes at all yet: still no error
        QMainWindow_init = super(MainWindow, bare).__init__
        QMainWindow_init()
        assert MainWindow.nativeEvent(bare, b"windows_generic_MSG", ptr)[0] is False
        bare.deleteLater()
    finally:
        w.close()
        pump(app, 0.3)


def test_deleted_cards_stop_listening_for_artwork(app):
    import sys

    import shiboken6

    from tidalapo.ui import images
    from tidalapo.ui.widgets import CardView, TrackTable

    errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *a: errors.append(a[1])
    try:
        views = [CardView(card=160, shelf=True), TrackTable(show_added=False)]
        for v in views:
            shiboken6.delete(v)                      # (what a page being closed does to them)
        images.get_loader().loaded.emit("https://resources.tidal.com/images/a/b/c/160x160.jpg")
        pump(app, 0.1)
        assert not errors
    finally:
        sys.excepthook = old_hook


@pytest.mark.skipif(sys.platform == "darwin", reason="Equalizer APO is Windows software (switched off on a Mac)")
def test_eq_for_all_of_windows_through_equalizer_apo(app, tmp_path, monkeypatch):
    from tidalapo.eq import system_eq

    guid = "{1c325b8c-8b1f-4677-b782-407c8f4ce97f}"
    apo = tmp_path / "apo"
    apo.mkdir()
    users = b"# Include: He6.txt\r\n"
    (apo / "config.txt").write_bytes(users)
    monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(apo))
    monkeypatch.setattr(system_eq, "apo_devices", lambda: {guid: "Speakers (FiiO K11)"})
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files, device=f"wasapi/{guid}", exclusive=True)
    try:
        assert not (apo / "TidalAPO.txt").exists() and (apo / "config.txt").read_bytes() == users   # off: untouched
        c.set_graphic_gains("graphic10", [4.0] + [0.0] * 9)
        assert w.system_eq_box.switch.isEnabled()
        w.system_eq_box.switch.click()                                      # on, through the switch
        assert c.settings.system_eq and system_eq.include_present(apo)
        text = (apo / "TidalAPO.txt").read_text()
        assert f"Device: {guid}" in text and "Filter 1: ON PK Fc 31" in text and "Gain 4 dB" in text
        assert (apo / "config.txt").read_bytes().startswith(users)
        # exclusive mode bypasses Equalizer APO: TidalAPO applies the EQ itself
        assert pump(app, 3, lambda: c.engine.status().eq_enabled)
        c.set_output(exclusive=False)                     # shared: Equalizer APO applies it, TidalAPO doesn't
        assert pump(app, 3, lambda: not c.engine.status().eq_enabled)
        c.set_output_mode("line")                         # line out: no EQ anywhere
        assert pump(app, 3, lambda: "Filter" not in (apo / "TidalAPO.txt").read_text())
        assert "line out" in (apo / "TidalAPO.txt").read_text()
        c.set_output_mode("phone")
        assert pump(app, 3, lambda: "Filter 1" in (apo / "TidalAPO.txt").read_text())
        (apo / "config.txt").write_bytes(users)            # Peace rewrote config.txt: the line comes back
        assert pump(app, 4, lambda: system_eq.include_present(apo))
        w.system_eq_box.switch.click()                     # off: TidalAPO's line and file go, the user's stay
        assert (apo / "config.txt").read_bytes() == users and not (apo / "TidalAPO.txt").exists()
        assert pump(app, 3, lambda: c.engine.status().eq_enabled)   # shared mode without it: TidalAPO again
    finally:
        w.close()
        pump(app, 0.3)


class _LockedFile:
    """Holds a file open like a program that is saving it: nobody else can read it."""

    def __init__(self, path):
        import ctypes
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k.CreateFileW.restype = ctypes.c_void_p
        for _ in range(100):                             # (the app may be reading it right now)
            self._h = self._k.CreateFileW(str(path), 0xC0000000, 0, None, 3, 0, None)
            if self._h != ctypes.c_void_p(-1).value:
                break
            time.sleep(0.01)
        with pytest.raises(PermissionError):
            path.read_bytes()

    def release(self):
        import ctypes
        self._k.CloseHandle(ctypes.c_void_p(self._h))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' file locks")
def test_equalizer_apo_config_that_is_being_saved(app, tmp_path, monkeypatch):
    """Another program holds config.txt for a moment: that raised an error, and nothing looked at it again."""
    from tidalapo.eq import system_eq

    guid = "{1c325b8c-8b1f-4677-b782-407c8f4ce97f}"
    apo = tmp_path / "apo"
    apo.mkdir()
    cfg, users = apo / "config.txt", b"Preamp: -3 dB\r\n"
    cfg.write_bytes(users)
    monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(apo))
    monkeypatch.setattr(system_eq, "apo_devices", lambda: {guid: "Speakers (FiiO K11)"})
    errors, told = [], []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[1]))
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files, device=f"wasapi/{guid}", exclusive=True)
    c.message.connect(lambda level, text: told.append(text) if level == "error" else None)
    there = lambda: cfg.is_file() and system_eq.include_present(apo)  # noqa: E731
    box = w.system_eq_box
    try:
        box.switch.click()
        assert there() and "Preamp: -3 dB" in box.note.text()
        cfg.write_bytes(users)                           # rewritten without the line, and still held for a second
        lock = _LockedFile(cfg)
        pump(app, 1)
        c.systemEqChanged.emit()                         # (the settings page looks at it too)
        assert "Preamp: -3 dB" in box.note.text()
        lock.release()
        assert pump(app, 4, there)
        cfg.unlink()                                     # saved by deleting and writing it again ...
        pump(app, 0.5)
        for _ in range(2):                               # ... after which it's still watched
            cfg.write_bytes(users)
            assert pump(app, 4, there)
        lock = _LockedFile(cfg)
        box.switch.click()                               # switched off meanwhile: done once it is free
        pump(app, 0.5)
        lock.release()
        assert pump(app, 3, lambda: cfg.read_bytes() == users and not (apo / "TidalAPO.txt").exists())
        assert not errors and not told
        c.APO_WRITE_TRIES, c.APO_RETRY_MS = 2, (100,)
        lock = _LockedFile(cfg)
        box.switch.click()                               # held for long: say so (once) - and still do it later
        assert pump(app, 3, lambda: told)
        pump(app, 0.5)
        assert len(told) == 1 and "config.txt" in told[0] and c.system_eq_error()
        lock.release()
        assert pump(app, 3, lambda: there() and not c.system_eq_error())
        assert not errors and len(told) == 1
    finally:
        w.close()
        pump(app, 0.3)


def test_start_with_windows_switch(app, tmp_path):
    from tidalapo import autostart

    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        assert not w.autostart_switch.isChecked() and not autostart.is_enabled()
        w.autostart_switch.click()
        assert autostart.is_enabled() and w.autostart_note.text()
        w.autostart_switch.click()
        assert not autostart.is_enabled() and not w.autostart_note.isVisibleTo(w)
    finally:
        autostart.set_enabled(False)
        w.close()
        pump(app, 0.3)


def test_window_tells_the_media_controls_what_plays(app, tmp_path):
    files = {44100: write_rate_set(tmp_path, rates=(44100,), seconds=1.0)[0]}
    w, c, _ = make_window(app, tmp_path, files)
    try:
        assert not w.media.active                          # (offscreen: no real Windows session in the tests)
        t = TrackRef("tidal", "9", "Envy You", "Mimmi Bangoura", "Envy You", 201.0,
                     cover="https://resources.tidal.com/images/a/b/c/320x320.jpg")
        c.queue.replace([t], 0, "Mix")
        c.queueChanged.emit()
        c.currentChanged.emit(0)
        assert w.media._track[:3] == ("Envy You", "Mimmi Bangoura", "Envy You")
        assert w.media._track[3].endswith("/640x640.jpg") and w.media._track[4] == 201.0
        w._on_status(c.engine.status())
        assert w.media._state == "paused"                  # a track, not playing
        c.clear_queue()
        pump(app, 0.3)
        assert w.media._track[0] == "" and w.media._state == "closed"
    finally:
        w.close()
        pump(app, 0.3)


def test_eq_page_level_meter_shows_the_level_now_and_the_songs_peak(app, tmp_path):
    """Next to the headroom line: the live level after the EQ and the song's peak, as they reach the DAC."""
    from dataclasses import replace

    from tidalapo.audio.engine import EngineStatus
    from tidalapo.ui import theme
    from tidalapo.ui.level_meter import LevelMeter

    base = replace(EngineStatus(OutputSettings()), loaded=True, paused=False, eq_enabled=True, volume=100.0)
    m = LevelMeter()
    m.update_status(replace(base, eq_enabled=False))                       # (measured with the EQ off too)
    assert m.now.text() == "Now --" and m.bar.level is None and m.bar.peak is None
    assert not m.verdict.isVisibleTo(m)
    m.update_status(replace(base, loaded=False))
    assert m.now.text() == "Not playing"
    m.update_status(replace(base, level_dbfs=-14.0, post_eq_peak_dbfs=-5.12))
    assert (m.now.text(), m.max.text(), m.verdict.text()) == ("Now -14.0 dB", "Max -5.1 dB", "OK")
    assert m.bar.level == -14.0 and m.bar.peak == pytest.approx(-5.12)
    # the song's true peak (between samples too) is what the DAC has to handle
    m.update_status(replace(base, level_dbfs=-14.0, post_eq_peak_dbfs=-1.2, true_peak_dbfs=-0.6))
    assert (m.max.text(), m.verdict.text()) == ("Max -0.6 dB", "Close") and theme.WARN in m.verdict.styleSheet()
    m.update_status(replace(base, level_dbfs=-14.0, post_eq_peak_dbfs=-0.11, true_peak_dbfs=0.42))
    assert (m.max.text(), m.verdict.text()) == ("Max +0.4 dB", "Clips by 0.5 dB")
    assert theme.BAD in m.verdict.styleSheet() and m.bar.peak == pytest.approx(0.42)
    m.update_status(replace(base, level_dbfs=-40.0, post_eq_peak_dbfs=-5.12))
    assert m.now.text() == "Now -40.0 dB" and m.bar.level > -15          # the bar falls back smoothly...
    m.update_status(replace(base, level_dbfs=-2.0, post_eq_peak_dbfs=-2.0))
    assert m.bar.level == -2.0                                            # ...and rises at once
    assert theme.TEXT in m.max.styleSheet() and m.verdict.text() == "OK"
    m.update_status(replace(base, level_dbfs=-0.3, post_eq_peak_dbfs=-0.3))
    assert theme.WARN in m.max.styleSheet() and m.verdict.text() == "Close"    # within 1 dB of full scale
    m.update_status(replace(base, level_dbfs=0.4, post_eq_peak_dbfs=0.4))
    assert m.max.text() == "Max +0.4 dB" and theme.BAD in m.max.styleSheet()   # clipping
    # what the DAC gets: the volume (cubic in mpv: 50 % = -18.1 dB) comes after the EQ
    m.update_status(replace(base, volume=50.0, level_dbfs=-14.0, post_eq_peak_dbfs=-5.12))
    assert (m.now.text(), m.max.text()) == ("Now -32.1 dB", "Max -23.2 dB")
    m.update_status(replace(base, paused=True, level_dbfs=None, post_eq_peak_dbfs=-5.12))
    assert (m.now.text(), m.max.text()) == ("Now --", "Max -5.1 dB") and m.bar.level is None
    m.update_status(replace(base, level_dbfs=float("-inf"), post_eq_peak_dbfs=-5.12))
    assert m.now.text() == "Now silent"
    m.close()

    # in the window: under the headroom line of every EQ mode, fed by the playback status
    w, c, _ = make_window(app, tmp_path, {})
    try:
        st = replace(base, level_dbfs=-12.0, post_eq_peak_dbfs=-3.0)
        c.statusChanged.emit(st)                 # (direct: checked before the idle engine reports again)
        meters = [w.eq_panel.meter] + [w.eq_view.editors[m].preamp.meter
                                       for m in ("parametric", "graphic10", "graphic31")]
        assert all(x.now.text() == "Now -12.0 dB" and x.max.text() == "Max -3.0 dB" for x in meters)
        lay = w.eq_panel.layout()
        assert lay.indexOf(w.eq_panel.meter) == lay.indexOf(w.eq_panel.peak) + 1
    finally:
        w.close()
        pump(app, 0.3)
