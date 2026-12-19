"""A live spectrum: the level of what reaches the DAC in 61 bands (1/6 octave, 20 Hz - 20 kHz).

The bands are measured inside mpv's filter graph (lavfi.level_monitor_lavfi) - after the EQ and the loudness
matching, in step with what is heard; the engine keeps the latest (engine.spectrum()). The bars move at the
screen's refresh rate: they rise at once and fall back smoothly, with a peak cap that lingers.
"""

from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from tidalapo.eq.lavfi import SPECTRUM_BANDS

from . import frame_rate, theme

TOP_DB, FLOOR_DB = 0.0, -72.0
FALL_DB_S = 90.0           # bars fall back this fast (they rise at once)
CAP_HOLD_S, CAP_FALL_DB_S = 0.45, 36.0
LABELS = {31.25: "31", 62.5: "63", 125: "125", 250: "250", 500: "500", 1000: "1k", 2000: "2k", 4000: "4k",
          8000: "8k", 16000: "16k"}


def _label(f: float) -> str | None:
    return next((name for at, name in LABELS.items() if abs(f / at - 1) < 0.02), None)


class SpectrumView(QWidget):
    def __init__(self, source: Callable[[], tuple[float, ...] | None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source = source
        n = len(SPECTRUM_BANDS)
        self.levels = [FLOOR_DB] * n
        self.caps = [FLOOR_DB] * n
        self._cap_at = [0.0] * n
        self._at = time.monotonic()
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(170)
        self.setToolTip("What reaches your DAC, by frequency (after the EQ and loudness matching): the level of each "
                        "1/6 octave from 20 Hz to 20 kHz, in dB below full scale.")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)   # (paints every pixel: no page repaint)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._frame)

    def event(self, e) -> bool:  # noqa: D102
        from .widgets import keep_opaque

        handled = super().event(e)
        keep_opaque(self, e)
        return handled

    def showEvent(self, e) -> None:  # noqa: N802
        self._at = time.monotonic()
        self._timer.start(frame_rate.frame_ms(frame_rate.hz))
        super().showEvent(e)

    def hideEvent(self, e) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(e)

    def _frame(self) -> None:
        now = time.monotonic()
        dt, self._at = min(0.1, now - self._at), now
        bands = self._source()
        moving = False
        for i in range(len(self.levels)):
            target = max(FLOOR_DB, min(TOP_DB, bands[i])) if bands else FLOOR_DB
            v = self.levels[i]
            v = target if target >= v else max(target, v - FALL_DB_S * dt)
            if v != self.levels[i]:
                moving = True
            self.levels[i] = v
            if v >= self.caps[i]:
                self.caps[i], self._cap_at[i] = v, now
            elif now - self._cap_at[i] > CAP_HOLD_S and self.caps[i] > v:
                self.caps[i] = max(v, self.caps[i] - CAP_FALL_DB_S * dt)
                moving = True
        if moving:
            self.update()                       # (nothing moves - paused, or silent: no repaint)
        if self._timer.interval() != frame_rate.frame_ms(frame_rate.hz):
            self._timer.setInterval(frame_rate.frame_ms(frame_rate.hz))

    def _y(self, db: float, top: float, h: float) -> float:
        return top + h * (TOP_DB - max(FLOOR_DB, min(TOP_DB, db))) / (TOP_DB - FLOOR_DB)

    MARGINS = (34.0, 6.0, 8.0, 22.0)           # left, right, top, bottom: the bars' area inside the box

    def _backdrop(self) -> QPixmap:
        """The box, the dB grid and the frequency labels: drawn once per size, then copied."""
        dpr = self.devicePixelRatioF()
        key = (self.width(), self.height(), dpr, theme.ACCENT)   # (the bars follow the gold / teal accent)
        if getattr(self, "_bg_key", None) == key:
            return self._bg
        w, h = self.width(), self.height()
        left, right, top, bottom = self.MARGINS
        ph = h - top - bottom
        pm = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(theme.BG))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QPainterPath()
        box.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        p.fillPath(box, QColor(theme.PANEL))
        small = QFont(self.font())
        small.setPixelSize(10)
        p.setFont(small)
        for db in (0, -12, -24, -36, -48, -60):
            y = self._y(db, top, ph)
            p.setPen(QColor(255, 255, 255, 18 if db else 40))
            p.drawLine(int(left), int(y), int(w - right), int(y))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(0, y - 7, left - 6, 14), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                       f"{db}")
        slot = (w - left - right) / len(SPECTRUM_BANDS)
        p.setPen(QColor(theme.MUTED))
        for i, f in enumerate(SPECTRUM_BANDS):
            name = _label(f)
            if name:
                x = left + i * slot + slot / 2
                p.drawText(QRectF(x - 20, h - bottom + 4, 40, 14), int(Qt.AlignmentFlag.AlignCenter), name)
        p.end()
        g = QLinearGradient(0, top + ph, 0, top)
        g.setColorAt(0.0, QColor(theme.ACCENT).darker(160))
        g.setColorAt(0.55, QColor(theme.ACCENT))
        g.setColorAt(0.85, QColor(theme.GOLD))
        g.setColorAt(1.0, QColor(theme.BAD))
        self._bar_brush = QBrush(g)
        self._bg, self._bg_key = pm, key
        return pm

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.drawPixmap(0, 0, self._backdrop())
        w, h = self.width(), self.height()
        left, right, top, bottom = self.MARGINS
        ph = h - top - bottom
        slot = (w - left - right) / len(self.levels)
        bar = max(1.5, slot * 0.7)
        cap = QColor(255, 255, 255, 200)
        for i, v in enumerate(self.levels):
            x = left + i * slot + (slot - bar) / 2
            if v > FLOOR_DB:
                y = self._y(v, top, ph)
                p.fillRect(QRectF(x, y, bar, top + ph - y), self._bar_brush)
            c = self.caps[i]
            if c > FLOOR_DB:
                p.fillRect(QRectF(x, self._y(c, top, ph) - 2, bar, 2), cap)
        p.end()
