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


def test_settings_round_trip_and_gapless_yes_rejected(tmp_path):
    p = tmp_path / "s.json"
    s = AppSettings(device="wasapi/{x}", volume=80, eq_preset="HD650")
    s.save(p)
    assert AppSettings.load(p) == s
    p.write_text(json.dumps({"gapless": "yes", "volume": 500, "unknown": 1}))
    s2 = AppSettings.load(p)
    assert s2.gapless == "no" and s2.volume == 100.0
    assert AppSettings.load(tmp_path / "missing.json") == AppSettings()
