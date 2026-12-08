"""A small level meter for the EQ page: the live level after the EQ (bar), the song's highest peak (tick) and
whether the DAC can take it.

Both are what reaches the DAC: measured after the EQ, then mpv's software volume (cubic: 60 x log10 of the
volume fraction) added. The song's peak is the true peak where known: a DAC's reconstruction filter also
has to make the peaks between the samples, which can go above full scale when no sample does. The bar falls
back smoothly; it rises at once.
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget

from tidalapo.audio.engine import EngineStatus

from . import theme

FLOOR_DB = -60.0        # left end of the bar
TOP_DB = 3.0            # right end: a little room above full scale, so clipping shows
RELEASE_DB_S = 24.0     # how fast the bar falls back
CLOSE_DB = -1.0         # true peak above this: close to what the DAC can take (the usual 1 dB safety margin)


def volume_db(volume: float) -> float:
    """mpv's software volume in dB (it is cubic)."""
    return 60.0 * math.log10(volume / 100.0) if volume > 0 else -math.inf


def fmt_db(v: float | None) -> str:
    if v is None:
        return "--"
    if not math.isfinite(v) or v < -99.9:
        return "silent"
    return f"{v:+.1f} dB"


class _Bar(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.level: float | None = None
        self.peak: float | None = None
        self.setFixedHeight(10)
        self.setMinimumWidth(120)
        self.setMaximumWidth(320)                       # (the numbers stay right next to it)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def x_of(self, db: float, width: float) -> float:
        return width * (min(TOP_DB, max(FLOOR_DB, db)) - FLOOR_DB) / (TOP_DB - FLOOR_DB)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.fillPath(clip, QColor(theme.HOVER))
        p.setClipPath(clip)
        w = r.width()
        if self.level is not None and math.isfinite(self.level) and self.level > FLOOR_DB:
            g = QLinearGradient(r.left(), 0, r.left() + w, 0)
            g.setColorAt(0.0, QColor(theme.OK))
            g.setColorAt(self.x_of(-12.0, w) / w, QColor(theme.OK))
            g.setColorAt(self.x_of(-3.0, w) / w, QColor(theme.WARN))
            g.setColorAt(self.x_of(0.0, w) / w, QColor(theme.BAD))
            g.setColorAt(1.0, QColor(theme.BAD))
            p.fillRect(QRectF(r.left(), r.top(), self.x_of(self.level, w), r.height()), g)
        zero = r.left() + self.x_of(0.0, w)                      # full scale
        p.fillRect(QRectF(zero, r.top(), 1, r.height()), QColor(255, 255, 255, 70))
        if self.peak is not None and math.isfinite(self.peak) and self.peak > FLOOR_DB:
            x = r.left() + self.x_of(self.peak, w)
            p.fillRect(QRectF(x - 1, r.top(), 2, r.height()), QColor(theme.BAD if self.peak > 0 else theme.TEXT))
        p.end()


class LevelMeter(QWidget):
    """'Level [bar] Now -14.2 dB  Max -5.1 dB  OK' - what the DAC gets, after the EQ and the volume."""

    def __init__(self) -> None:
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.caption = QLabel("Level")
        self.caption.setStyleSheet(f"color: {theme.MUTED};")
        self.bar = _Bar()
        self.now = QLabel()
        self.max = QLabel()
        self.verdict = QLabel()
        for lbl in (self.now, self.max):
            lbl.setMinimumWidth(lbl.fontMetrics().horizontalAdvance("Max +00.0 dB  "))
        lay.addWidget(self.caption)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.now)
        lay.addWidget(self.max)
        lay.addWidget(self.verdict)
        lay.addStretch(1)
        self.setToolTip("What reaches the DAC, after the EQ and the volume. The bar is the level now. The tick "
                        "and 'Max' are the song's highest true peak (since it started, or you seeked or changed "
                        "the EQ), including the peaks between samples that the DAC's filter has to make. "
                        "0 dB is the most the DAC can take: above it, it clips (crackle on loud hits). "
                        "OK: at least 1 dB below. Close: within 1 dB. Clips: lower the preamp by that much.")
        self._shown: float | None = None
        self._at = 0.0
        self._set(None, None, "Not playing")

    def update_status(self, st: EngineStatus) -> None:
        if not st.eq_enabled:
            self._set(None, None, "EQ off - nothing to measure")
            return
        if not st.loaded:
            self._set(None, None, "Not playing")
            return
        vol = volume_db(st.volume)
        now = st.level_dbfs + vol if st.level_dbfs is not None else None
        song = st.true_peak_dbfs if st.true_peak_dbfs is not None else st.post_eq_peak_dbfs
        if st.true_peak_dbfs is not None and st.post_eq_peak_dbfs is not None:
            song = max(st.true_peak_dbfs, st.post_eq_peak_dbfs)
        peak = song + vol if song is not None else None
        self._set(now, peak, None)

    def _set(self, now: float | None, peak: float | None, idle: str | None) -> None:
        """*idle*: why there's nothing to show (None: playing with the EQ on)."""
        active = idle is None
        t = time.monotonic()
        if now is None or not math.isfinite(now):
            shown = None if now is None else -math.inf
        elif self._shown is None or not math.isfinite(self._shown):
            shown = now
        else:                                                    # rises at once, falls back smoothly
            shown = max(now, self._shown - RELEASE_DB_S * (t - self._at))
        self._shown, self._at = shown, t
        self.bar.level, self.bar.peak = shown, peak
        self.bar.update()
        self.caption.setEnabled(active)
        self.now.setText(f"Now {fmt_db(now)}" if active else idle)
        self.max.setText(f"Max {fmt_db(peak)}" if active else "")
        self.max.setVisible(active)
        known = active and peak is not None and math.isfinite(peak)
        plain = theme.TEXT if active else theme.DIM
        if known and peak > 0.0:
            colour, verdict = theme.BAD, f"Clips by {math.ceil(peak * 10) / 10:.1f} dB"
        elif known and peak > CLOSE_DB:
            colour, verdict = theme.WARN, "Close"
        elif known:
            colour, verdict = theme.OK, "OK"
        else:
            colour, verdict = plain, ""
        self.max.setStyleSheet(f"color: {colour if known and peak > CLOSE_DB else plain};")
        self.verdict.setText(verdict)
        self.verdict.setVisible(bool(verdict))
        self.verdict.setStyleSheet(f"color: {colour}; font-weight: 600;")
        self.now.setStyleSheet(f"color: {theme.TEXT if active else theme.DIM};")
