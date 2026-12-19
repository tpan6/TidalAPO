"""Loudness matching (tidalapo/audio/loudness.py): the measurement, the gain, and the app applying it."""

from __future__ import annotations

import math
import os
import struct
import threading
import time
import wave
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tidalapo.audio.loudness import (  # noqa: E402
    CEILING_DBTP,
    TIDAL_OFFSET_DEFAULT,
    Analyzer,
    Job,
    LoudnessStore,
    eq_signature,
    filters_only,
)
from tidalapo.eq import parse_apo_text  # noqa: E402

PK6 = parse_apo_text("Preamp: -6 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1.41\n", "pk6").preset


def sine(path: Path, dbfs: float, freq: float = 1000.0, rate: int = 48000, seconds: float = 4.0) -> Path:
    amp = 10 ** (dbfs / 20) * 32767
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(rate * seconds)):
            v = int(round(amp * math.sin(2 * math.pi * freq * i / rate)))
            frames += struct.pack("<hh", v, v)
        w.writeframes(bytes(frames))
    return path


def test_the_gain_brings_every_song_to_the_target_without_clipping(tmp_path):
    store = LoudnessStore(tmp_path / "loudness.json")
    sig = eq_signature(PK6)
    assert sig != "flat" and eq_signature(None) == eq_signature(parse_apo_text("Preamp: -3 dB\n").preset) == "flat"
    assert eq_signature(PK6) == eq_signature(PK6.with_name("other"))          # (the preamp/name don't matter)
    # a loud song, measured through this EQ (its filters, without the preamp): -6 LUFS, true peak +0.4 dBTP
    store.put("tidal:1", (-8.0, -0.5), sig, (-6.0, 0.4), tidal_gain=-10.0)
    plan = store.plan("tidal:1", sig, PK6.preamp_db, -18.0)
    assert plan.source == "measured" and plan.heard_lufs == -12.0 and plan.gain_db == -6.0
    # a quiet one: raised - but its true peak stays under the ceiling
    store.put("tidal:2", (-26.0, -2.0), sig, (-24.0, -1.5), tidal_gain=+8.0)
    plan = store.plan("tidal:2", sig, PK6.preamp_db, -18.0)
    assert plan.gain_db == pytest.approx(CEILING_DBTP - (-1.5 - 6.0))          # +6.5, not the +12 it would need
    # no EQ: the raw measurement
    assert store.plan("tidal:1", "flat", 0.0, -18.0).gain_db == -10.0
    # measured without this EQ: the EQ's typical effect is added (here +2 dB, from the songs measured through it)
    store.put("tidal:3", (-14.0, -1.0), "flat", None, tidal_gain=-4.0)
    plan = store.plan("tidal:3", sig, PK6.preamp_db, -18.0)
    assert plan.source == "estimated" and plan.heard_lufs == pytest.approx(-14.0 + 2.0 - 6.0)
    # never measured: TIDAL's gain, corrected by how far off TIDAL has been (here: gain + LUFS = -18 each time)
    assert store.tidal_offset() == pytest.approx(-18.0)
    plan = store.plan("tidal:9", sig, PK6.preamp_db, -18.0, tidal_gain=-7.0, tidal_peak=0.5)
    assert plan.source == "TIDAL estimate" and plan.heard_lufs == pytest.approx(-18.0 + 7.0 + 2.0 - 6.0)
    assert store.plan("local:x", sig, PK6.preamp_db, -18.0).gain_db == 0.0      # nothing known: as mastered
    # kept on disk
    again = LoudnessStore(tmp_path / "loudness.json")
    assert again.has("tidal:1", sig) and not again.has("tidal:3", sig) and again.has("tidal:3", "flat")
    assert LoudnessStore(tmp_path / "none.json").tidal_offset() == TIDAL_OFFSET_DEFAULT


def test_analyzer_measures_ebu_r128_loudness_raw_and_through_the_eq(tmp_path):
    try:
        from tidalapo.audio.mpv_loader import import_mpv

        mpv = import_mpv()
    except Exception:
        pytest.skip("libmpv not available")
    from tidalapo.audio.engine import PlaybackItem

    store = LoudnessStore(tmp_path / "loudness.json")
    done = threading.Event()
    a = Analyzer(mpv, store, lambda key: done.set())
    try:
        src = sine(tmp_path / "s.wav", -20.0)
        sig = eq_signature(PK6)
        assert a.measure(Job("local:s", lambda: PlaybackItem(str(src), "s"), filters_only(PK6), sig))
        assert not a.measure(Job("local:s", lambda: PlaybackItem(str(src), "s"), filters_only(PK6), sig))  # (queued)
        assert done.wait(60)
    finally:
        a.shutdown()
    e = store.get("local:s")
    # a 1 kHz sine at -20 dBFS on both channels: -20.0 LUFS (EBU Tech 3341's calibration: -23 dBFS -> -23 LUFS)
    assert e["raw"][0] == pytest.approx(-20.0, abs=0.2) and e["raw"][1] == pytest.approx(-20.0, abs=0.2)
    # through the filters (+6 dB at 1 kHz, preamp left out): 6 dB louder
    assert e["eq"][sig][0] - e["raw"][0] == pytest.approx(6.0, abs=0.3)


def test_the_app_plays_each_song_at_the_target(tmp_path):
    from PySide6.QtWidgets import QApplication

    from tests.test_gui_offscreen import make_window, pump

    app = QApplication.instance() or QApplication([])
    w, c, _ = make_window(app, tmp_path, {})
    try:
        assert c.loudness.path.parent == tmp_path                  # (a test's own folder, never the user's)
        c._match = ("tidal:1", None, None)
        c.loudness.put("tidal:1", (-8.0, -0.5), "flat", None, None)
        c.set_loudness_match(True)
        pump(app, 0.3)
        assert c.match_plan.gain_db == -10.0 and c.engine.status().match_gain_db == -10.0
        assert "loudness matching -10.0 dB" in c.engine.status().processing_summary
        assert "-10.0 dB (measured" in w.loudness_box.song.text()
        c.set_loudness_target(-14.0)
        pump(app, 0.3)
        assert c.engine.status().match_gain_db == -6.0
        c.set_output_mode("line")                                  # line out: bit-perfect, no matching
        pump(app, 0.3)
        assert c.engine.status().match_gain_db == 0.0 and "line out" in w.loudness_box.song.text()
        c.set_output_mode("phone")
        c.set_loudness_match(False)
        pump(app, 0.3)
        assert c.engine.status().match_gain_db == 0.0 and w.loudness_box.song.text().startswith("Off")
        assert w.eq_view.spectrum.isVisibleTo(w.eq_view)
    finally:
        w.close()
        pump(app, 0.3)


def test_matching_counts_the_eq_even_when_equalizer_apo_applies_it(tmp_path, monkeypatch):
    """Shared mode with "all of Windows" on: Equalizer APO applies the EQ, TidalAPO doesn't - but you still hear it,
    so the gain must count it (it didn't: shared mode played ~5 dB quieter than exclusive)."""
    from PySide6.QtWidgets import QApplication

    from tests.test_gui_offscreen import make_window, pump

    app = QApplication.instance() or QApplication([])
    w, c, _ = make_window(app, tmp_path, {})
    try:
        c.import_preset(str(_preset_file(tmp_path)))
        c.select_preset("pk6")
        c.set_eq_mode("preset")
        c.set_eq_enabled(True)
        sig = eq_signature(c.effective_preset())
        c.loudness.put("tidal:1", (-8.0, -0.5), sig, (-6.0, 0.4), None)
        c._match = ("tidal:1", None, None)
        c.set_loudness_match(True)
        pump(app, 0.3)
        exclusive = c.engine.status().match_gain_db
        assert exclusive == pytest.approx(-18.0 - (-6.0 - 6.0))              # through the EQ: -12 LUFS heard
        monkeypatch.setattr(c, "system_eq_covers", lambda device=None: True)
        c.settings.exclusive = False                                          # Equalizer APO applies the EQ now
        c._apply_eq()
        pump(app, 0.3)
        st = c.engine.status()
        assert not st.eq_enabled and st.match_gain_db == exclusive           # same EQ heard: same gain
    finally:
        w.close()
        pump(app, 0.3)


def _preset_file(tmp_path: Path) -> Path:
    f = tmp_path / "pk6.txt"
    f.write_text("Preamp: -6 dB\nFilter: ON PK Fc 1000 Hz Gain 6 dB Q 1.41\n", encoding="utf-8")
    return f


def test_loudness_tab_shows_measuring_now_in_line_and_measured_separately(tmp_path):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication

    from tests.test_gui_offscreen import make_window, pump
    from tidalapo.providers.base import TrackRef

    app = QApplication.instance() or QApplication([])
    w, c, _ = make_window(app, tmp_path, {})
    try:
        c.import_preset(str(_preset_file(tmp_path)))
        c.select_preset("pk6")
        c.set_eq_mode("preset")
        c.set_eq_enabled(True)
        sig = eq_signature(c.effective_preset())
        tracks = [TrackRef("tidal", str(i), f"Song {i}", f"Artist {i}") for i in range(1, 8)]
        c.queue.replace(tracks, 0)
        c._match = ("tidal:1", None, None)
        c.loudness.put("tidal:9", (-12.0, -1.0), sig, (-10.0, 0.0), None, "Old song", "Someone")
        c.loudness.put("tidal:2", (-10.0, -1.0), "flat", None, -8.0, "Song 2", "Artist 2")   # (not through this EQ)
        c.loudness.put("tidal:1", (-8.0, -0.5), sig, (-6.0, 0.4), None, "Song 1", "Artist 1")
        c.loudness.put("tidal:8", (-9.0, -1.0), sig, (-7.0, 0.0), None)                     # (no title kept)
        job = lambda k, title: Job(f"tidal:{k}", lambda: None, None, sig, title=title, artist=f"Artist {k}")  # noqa: E731
        c._analyzer = SimpleNamespace(current=job(3, "Song 3"), progress=0.42, busy_with="tidal:3",
                                      in_line=lambda: [job(4, "Song 4"), job(5, "Song 5")])
        c.settings.loudness_match = True
        o = c.loudness_overview()
        assert o["now"] == {"key": "tidal:3", "title": "Song 3", "artist": "Artist 3", "progress": 0.42}
        assert [r["title"] for r in o["in_line"]] == ["Song 4", "Song 5"]
        assert [(r["title"], r["exact"], r["playing"]) for r in o["measured"]] == [
            ("TIDAL track 8", True, False), ("Song 1", True, True), ("Song 2", False, False), ("Old song", True, False)]
        assert o["measured"][1]["heard"] == pytest.approx(-12.0) and o["measured"][1]["gain"] == pytest.approx(-6.0)
        assert o["unscheduled"] == 3                  # (song 2: not through this EQ yet; 6, 7: measured as they come up)

        w.go("output")
        w.output_page.tabs.setCurrentIndex(1)                          # the Loudness tab
        pump(app, 0.3)
        box = w.loudness_box
        assert box.now.text() == "Song 3  -  Artist 3" and box.bar.value() == 42 and box.bar.isVisibleTo(box)
        assert box.line_title.text() == "In line (2)" and box.line.rowCount() == 2
        assert box.line.item(0, 0).text() == "Song 4"
        assert box.line_note.text().startswith("3 more songs in your play queue")
        assert box.done_title.text() == "Measured (4)  -  1 through another EQ"
        assert box.done.item(1, 0).text() == "Song 1" and box.done.item(1, 4).text() == "Playing"
        assert box.done.item(1, 3).text() == "-6.0 dB" and box.done.item(2, 4).text() == "estimated for this EQ"
        c._analyzer = None
        c.loudnessChanged.emit()
        pump(app, 0.2)
        assert box.now.text() == "Nothing right now." and not box.bar.isVisibleTo(box)
        assert box.line_title.text() == "In line (0)" and not box.line.isVisibleTo(box)
    finally:
        c._analyzer = None
        w.close()
        pump(app, 0.3)


def test_songs_measured_before_titles_were_kept_get_their_names(tmp_path):
    from PySide6.QtWidgets import QApplication

    from tests.test_gui_offscreen import make_window, pump
    from tidalapo.providers.base import AuthState, TrackRef

    app = QApplication.instance() or QApplication([])
    w, c, prov = make_window(app, tmp_path, {})
    try:
        c.loudness.put("tidal:111", (-9.0, -1.0), "flat", None, None)          # (old: no title kept)
        c.loudness.put("tidal:222", (-9.0, -1.0), "flat", None, None)
        c.loudness.put("tidal:333", (-9.0, -1.0), "flat", None, None, "Known", "Someone")
        asked = []

        def track(track_id):
            asked.append(track_id)
            if track_id == "222":
                raise LookupError("gone from TIDAL")
            return TrackRef("tidal", track_id, f"Song {track_id}", "Artist")

        prov.track = track
        prov.state = AuthState.LOGGED_IN
        assert c.loudness_overview()["measured"][1]["title"] == "TIDAL track 222"
        assert pump(app, 3, lambda: not c._naming)
        titles = [r["title"] for r in c.loudness_overview()["measured"]]
        assert titles == ["Known", "TIDAL track 222", "Song 111"]               # (named, kept)
        assert sorted(asked) == ["111", "222"]
        assert LoudnessStore(c.loudness.path).get("tidal:111")["title"] == "Song 111"
        c.loudness_overview()                                                  # (222 isn't asked again)
        pump(app, 0.3)
        assert sorted(asked) == ["111", "222"]
    finally:
        w.close()
        pump(app, 0.3)


def test_the_line_follows_the_play_queue(tmp_path):
    """Up to 3 songs wait to be measured - the playing one first, then the next unmeasured ones in the queue. As one
    finishes the next joins; when another album starts, the old queue's songs leave the line at once."""
    from PySide6.QtWidgets import QApplication

    from tests.test_gui_offscreen import make_window, pump
    from tidalapo.providers.base import AuthState, TrackRef

    class FakeAnalyzer:
        def __init__(self, store):
            self.store, self.line, self.current = store, [], None

        def follow(self, jobs):
            self.line = [j for j in jobs if not self.store.has(j.key, j.sig)]

        def in_line(self):
            return list(self.line)

        def shutdown(self):
            pass

    app = QApplication.instance() or QApplication([])
    w, c, prov = make_window(app, tmp_path, {})
    try:
        c._analyzer = an = FakeAnalyzer(c.loudness)
        c.settings.loudness_match = True
        tracks = [TrackRef("tidal", str(i), f"Song {i}") for i in range(1, 10)]
        c.loudness.put("tidal:3", (-9.0, -1.0), "flat", None, None, "Song 3")      # (already measured: skipped)
        c.queue.replace(tracks, 0)
        c.queueChanged.emit()                         # (startup: the queue is back before the TIDAL login...)
        assert an.line == []
        prov.state = AuthState.LOGGED_IN
        c.authChanged.emit(AuthState.LOGGED_IN.value, "")                       # (...and measuring starts with it)
        assert [j.key for j in an.line] == ["tidal:1", "tidal:2", "tidal:4"]     # playing + 2 more = 3 waiting
        an.current = an.line.pop(0)                                             # measuring song 1...
        c._measuring("tidal:1")
        assert [j.key for j in an.line] == ["tidal:2", "tidal:4", "tidal:5"]     # (...and 3 still waiting)
        c.loudness.put("tidal:1", (-9.0, -1.0), "flat", None, None, "Song 1")
        c._measured("tidal:1")
        an.current = an.line.pop(0)                                             # 1 done; on to 2: 6 joins
        c._measuring("tidal:2")
        assert [j.key for j in an.line] == ["tidal:4", "tidal:5", "tidal:6"]
        c.queue.replace(tracks[6:], 0)                                          # another album: song 7 plays
        c.queueChanged.emit()
        assert [j.key for j in an.line] == ["tidal:7", "tidal:8", "tidal:9"]     # (the old queue's songs left)
    finally:
        c._analyzer = None
        w.close()
        pump(app, 0.3)


def test_the_analyser_measures_in_the_order_it_is_given(tmp_path, monkeypatch):
    store = LoudnessStore(tmp_path / "loudness.json")
    started, release, order = threading.Event(), threading.Event(), []

    def analyze(self, job):
        order.append(job.key)
        started.set()
        release.wait(5)
        return (-20.0, -3.0), None

    monkeypatch.setattr(Analyzer, "_analyze", analyze)
    a = Analyzer(None, store, lambda key: None)
    try:
        job = lambda k: Job(k, lambda: None, None, "flat")  # noqa: E731
        assert a.measure(job("a")) and started.wait(5) and a.current.key == "a"
        assert not a.measure(job("a"))                                         # (being measured)
        a.follow([job("b"), job("a"), job("c"), job("b")])
        assert [j.key for j in a.in_line()] == ["b", "c"]                       # (no repeats; not the current one)
        store.put("d", (-20.0, -3.0), "flat", None, None)
        a.follow([job("d"), job("e"), job("c")])                                # (d is measured already)
        assert [j.key for j in a.in_line()] == ["e", "c"]
        release.set()
        deadline = time.monotonic() + 5
        while a.in_line() or a.current is not None:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert order == ["a", "e", "c"]
    finally:
        release.set()
        a.shutdown()
