"""Animations at the screen's refresh rate (tidalapo/ui/frame_rate.py) and the glass bar's pace."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QVariantAnimation  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from tidalapo.ui import frame_rate  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def updates_in(app, seconds: float = 0.5) -> int:
    a = QVariantAnimation()
    a.setStartValue(0.0)
    a.setEndValue(1.0)
    a.setDuration(int(seconds * 1000))
    n = [0]
    a.valueChanged.connect(lambda _v: n.__setitem__(0, n[0] + 1))
    a.start()
    end = time.monotonic() + seconds + 0.05
    while time.monotonic() < end:
        app.processEvents()
    return n[0]


def test_frame_times_follow_the_screen():
    assert [frame_rate.frame_ms(r) for r in (165, 144, 120, 60)] == [6, 6, 8, 16]
    assert frame_rate.refresh_hz(None) == 60.0

    class Screen:
        def __init__(self, rate):
            self.rate = rate

        def refreshRate(self):  # noqa: N802
            return self.rate

    assert frame_rate.refresh_hz(Screen(164.83)) == pytest.approx(164.83)
    assert frame_rate.refresh_hz(Screen(0.0)) == 60.0 and frame_rate.refresh_hz(Screen(500)) == 240.0


def test_the_animation_timer_is_found_on_windows_macos_and_linux():
    """Without it animations quietly stay at 60 Hz - so CI checks every desktop build finds it (the Mac app too)."""
    import sys

    if sys.platform not in ("win32", "darwin") and not sys.platform.startswith("linux"):
        pytest.skip("not a desktop platform TidalAPO ships for")
    assert frame_rate.available()


@pytest.mark.skipif(not frame_rate.available(), reason="Qt's animation timer functions not exported here")
def test_animations_run_at_the_screen_rate_not_qts_60_hz(app):
    """Qt ticks every animation at 60 Hz; on a 165 Hz screen they now get ~165 updates a second."""
    try:
        assert frame_rate.apply(60)
        at_60 = updates_in(app)
        assert frame_rate.apply(165) and frame_rate.hz == pytest.approx(1000 / 6)
        at_165 = updates_in(app)
        assert at_165 > at_60 * 1.8, (at_60, at_165)        # (~31 vs ~82 in half a second)
        w = QWidget()
        w.show()
        assert frame_rate.follow(w) and frame_rate.hz == pytest.approx(1000 / frame_rate.frame_ms(
            frame_rate.refresh_hz(w.screen())))
        w.close()
    finally:
        frame_rate.apply(60)


def test_glass_follows_every_frame_unless_it_is_slow_to_take(app, monkeypatch):
    from tidalapo.ui.chrome import PlayerBar

    monkeypatch.setattr(frame_rate, "hz", 165.0)
    bar = PlayerBar.__new__(PlayerBar)                      # (only the pacing maths)
    bar._glass_cost = 0.002                                 # ~2 ms: every frame of a 165 Hz screen
    assert bar.glass_gap() == pytest.approx(1 / 165)
    bar._glass_cost = 0.010                                 # a slow machine: at most 40 % of the time
    assert bar.glass_gap() == pytest.approx(0.025)


def test_glides_step_in_whole_screen_pixels_while_moving_fast(app, monkeypatch):
    """At a zoom like 110 % only steps of whole screen pixels (10 px = 11 on screen) let Qt scroll by moving what's
    on screen; any other step redraws the whole page. Fast frames use them; the slow end is exact."""
    from PySide6.QtWidgets import QScrollBar

    from tidalapo.ui import icons
    from tidalapo.ui import widgets as w

    for dpr, unit in ((1.0, 1), (1.1, 10), (1.25, 4), (1.5, 2), (2.0, 1), (1.15, 20)):
        monkeypatch.setattr(icons, "screen_dpr", lambda dpr=dpr: dpr)
        assert w.scroll_quantum() == unit, dpr
    monkeypatch.setattr(icons, "screen_dpr", lambda: 1.1)
    bar = QScrollBar()
    bar.setRange(0, 10000)
    bar.setValue(1003)
    w._glide_step(bar, 1026.4)                 # 23 px to go: two whole units (20 px = 22 on screen)
    assert bar.value() == 1023
    w._glide_step(bar, 1029.6)                 # less than a unit: the exact position
    assert bar.value() == 1030
    w._glide_step(bar, 1001.0)                 # backwards too
    assert bar.value() == 1010
    monkeypatch.setattr(icons, "screen_dpr", lambda: 1.0)
    w._glide_step(bar, 1017.4)                 # 100 %: every position is fast
    assert bar.value() == 1017
