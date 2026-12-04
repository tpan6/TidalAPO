"""Unit tests for the queue and settings (pure logic)."""

from __future__ import annotations

import json

from tidalapo.player.queue import PlayQueue
from tidalapo.providers.base import TrackRef
from tidalapo.settings import AppSettings


def t(i):
    return TrackRef("local", str(i), f"t{i}")


def test_queue_navigation_and_edits():
    q = PlayQueue()
    assert q.next_index() is None and q.current() is None
    q.add([t(0), t(1), t(2)])
    assert q.set_index(1) == t(1)
    assert q.next_index() == 2 and q.prev_index() == 0
    q.set_index(2)
    assert q.next_index() is None
    q.repeat = True
    assert q.next_index() == 0
    q.remove(0)
    assert q.index == 1 and q.current() == t(2)
    q.insert_next([t(9)])
    assert [x.id for x in q.items] == ["1", "2", "9"]
    q.move(2, 0)
    assert [x.id for x in q.items] == ["9", "1", "2"] and q.current() == t(2)
    q.remove(2)
    assert q.current() == t(1)
    q.clear()
    assert q.index == -1


def test_replace_history_and_upcoming():
    q = PlayQueue()
    assert q.replace([t(i) for i in range(5)], 2, "Mix") == t(2)
    assert q.context == "Mix" and [x.id for x in q.history()] == ["0", "1"]
    assert [x.id for x in q.upcoming()] == ["3", "4"]
    q.clear()
    assert q.context == "" and q.replace([], 0) is None and q.index == -1


def test_repeat_modes():
    q = PlayQueue()
    q.replace([t(0), t(1)], 1)
    assert q.next_index() is None
    assert q.cycle_repeat() == "all" and q.next_index() == 0
    assert q.cycle_repeat() == "one"
    assert q.next_index(auto=True) == 1      # track ended by itself: same track again
    assert q.next_index() == 0               # the Next button still moves on
    assert q.cycle_repeat() == "off" and q.next_index() is None


def test_shuffle_keeps_current_and_restores_order():
    q = PlayQueue()
    q.replace([t(i) for i in range(30)], 4)
    q.set_shuffle(True)
    assert q.current() == t(4) and [x.id for x in q.items[:5]] == ["0", "1", "2", "3", "4"]
    assert sorted(x.id for x in q.upcoming()) == sorted(str(i) for i in range(5, 30))
    assert [x.id for x in q.upcoming()] != [str(i) for i in range(5, 30)]   # 25! orders: never the same
    q.set_index(q.index + 1)
    q.set_shuffle(False)
    played = q.current()
    rest = [x.id for x in q.upcoming()]
    assert rest == sorted(rest, key=lambda s: (int(s) <= int(played.id), int(s)))
    # starting a list in shuffle mode: the clicked track first, everything else shuffled
    q2 = PlayQueue(shuffled=True)
    assert q2.replace([t(i) for i in range(20)], 7) == t(7) and q2.index == 0
    assert sorted(x.id for x in q2.items) == sorted(str(i) for i in range(20))


def test_settings_round_trip_and_gapless_yes_rejected(tmp_path):
    p = tmp_path / "s.json"
    s = AppSettings(device="wasapi/{x}", volume=80, eq_preset="HD650")
    s.save(p)
    assert AppSettings.load(p) == s
    p.write_text(json.dumps({"gapless": "yes", "volume": 500, "unknown": 1, "repeat": "sometimes"}))
    s2 = AppSettings.load(p)
    assert s2.gapless == "no" and s2.volume == 100.0 and s2.repeat == "off"
    assert AppSettings.load(tmp_path / "missing.json") == AppSettings()


def test_queue_snapshot_round_trip_keeps_shuffle_order(tmp_path):
    from tidalapo.providers.base import track_from_dict, track_to_dict

    duo = TrackRef("tidal", "9", "Duet", "Ann, Bob", "LP", 200.0, "HI_RES_LOSSLESS", album_id="7", artist_id="1",
                   cover="https://x/320x320.jpg", explicit=True, artists=(("1", "Ann"), ("2", "Bob")))
    back = track_from_dict(track_to_dict(duo))
    assert back == duo and back.artists == duo.artists and back.cover == duo.cover and back.explicit
    assert track_from_dict({"id": "1"}) is None and track_from_dict("junk") is None

    q = PlayQueue()
    tracks = [TrackRef("tidal", str(i), f"T{i}") for i in range(10)]
    q.replace(tracks, 3, "My Mix")
    q.set_shuffle(True)
    snap = json.loads(json.dumps(q.snapshot()))                  # survives the settings file
    r = PlayQueue(shuffled=True)
    assert r.restore(snap)
    assert [t.id for t in r.items] == [t.id for t in q.items] and r.index == q.index and r.context == "My Mix"
    r.set_shuffle(False)                                          # the original order comes back after a restart
    assert [t.id for t in r.items[r.index + 1:]] == ["4", "5", "6", "7", "8", "9"]

    big = PlayQueue()
    big.replace([TrackRef("tidal", str(i), f"T{i}") for i in range(1000)], 700)
    snap = big.snapshot(max_items=500)
    assert len(snap["tracks"]) == 500 and snap["tracks"][snap["index"]]["id"] == "700"
    assert not PlayQueue().restore({"tracks": [{"bad": 1}]})

    p = tmp_path / "s.json"
    s = AppSettings(last_session={"queue": snap, "position": 42.0})
    s.save(p)
    assert AppSettings.load(p).last_session["position"] == 42.0
    p.write_text(json.dumps({"last_session": "junk"}))
    assert AppSettings.load(p).last_session == {}


def test_output_mode_setting_is_validated(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"output_mode": {"wasapi/{k11}": "line", "x": "phone", "y": 3}}))
    assert AppSettings.load(p).output_mode == {"wasapi/{k11}": "line"}
    p.write_text(json.dumps({"output_mode": "junk"}))
    assert AppSettings.load(p).output_mode == {}


def test_zoom_setting_replaces_the_scale_left_by_our_own_restart(tmp_path, monkeypatch):
    """A zoom restart inherits the old process's environment: its QT_SCALE_FACTOR must not stick."""
    from tidalapo import app
    from tidalapo.settings import AppSettings

    monkeypatch.setenv("TIDALAPO_DATA_DIR", str(tmp_path))
    for var in ("QT_SCALE_FACTOR", app.SCALE_MARK):
        monkeypatch.delenv(var, raising=False)

    def run(scale, **env):
        s = AppSettings()
        s.ui_scale = scale
        s.save()
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return app.apply_ui_scale()

    assert run(1.1) == 1.1                                          # first zoom: 110 %
    assert run(1.2) == 1.2                                          # restarted from the 110 % run: 120 %
    assert run(1.0) == 1.0 and "QT_SCALE_FACTOR" not in __import__("os").environ   # Ctrl 0: back to 100 %
    monkeypatch.setenv("QT_SCALE_FACTOR", "1.5")                     # set by the user: theirs wins
    assert run(1.2) == 1.5
