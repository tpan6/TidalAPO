"""Loudness matching's switch, target and status (Output page)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from tidalapo.audio.loudness import TARGETS

from . import theme
from .eq_editors import Switch
from .widgets import label

if TYPE_CHECKING:
    from .controller import Controller

TARGET_NAMES = {-14.0: "-14 LUFS (streaming loud)", -16.0: "-16 LUFS", -18.0: "-18 LUFS (recommended)",
                -20.0: "-20 LUFS", -23.0: "-23 LUFS (broadcast)"}


class LoudnessBox(QFrame):
    def __init__(self, c: "Controller") -> None:
        super().__init__()
        self.c = c
        self.setObjectName("systemEq")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.switch = Switch()
        self.switch.toggled.connect(c.set_loudness_match)
        head.addWidget(self.switch)
        head.addWidget(label("Loudness matching", "h3"))
        head.addSpacing(16)
        head.addWidget(label("Target", "muted"))
        self.target = QComboBox()
        for t in TARGETS:
            self.target.addItem(TARGET_NAMES.get(t, f"{t:g} LUFS"), t)
        self.target.currentIndexChanged.connect(
            lambda i: None if self._updating else c.set_loudness_target(self.target.itemData(i)))
        head.addWidget(self.target)
        head.addStretch(1)
        lay.addLayout(head)
        self.info = label("", "muted", wrap=True)
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.info)
        self.song = label("", "infoNote", wrap=True)
        self.song.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.song)
        # three separate lists: what's being measured now, what's in line, what's measured
        lay.addSpacing(6)
        lay.addWidget(label("Measuring now", "h3"))
        self.now = label("", "muted")
        self.now.setTextFormat(Qt.TextFormat.PlainText)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        lay.addWidget(self.now)
        lay.addWidget(self.bar)
        self.line_title = label("In line", "h3")
        lay.addSpacing(6)
        lay.addWidget(self.line_title)
        self.line = _table(["Song", "Artist"])
        lay.addWidget(self.line)
        self.line_note = label("", "muted", wrap=True)
        lay.addWidget(self.line_note)
        self.done_title = label("Measured", "h3")
        lay.addSpacing(6)
        lay.addWidget(self.done_title)
        self.done = _table(["Song", "Artist", "As heard", "Gain", ""])
        self.done.setMinimumHeight(320)
        for col, width in ((2, 110), (3, 90), (4, 150)):
            self.done.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.done.setColumnWidth(col, width)
        self.done.setToolTip("Every song measured so far, newest first: its loudness as you hear it and the gain it "
                             "plays at, for the EQ you use now.")
        lay.addWidget(self.done, 1)
        self._tick = QTimer(self)                   # (while a song is being measured: its progress)
        self._tick.setInterval(500)
        self._tick.timeout.connect(self._progress)
        self._updating = False
        for sig in (c.loudnessChanged, c.deviceEqChanged, c.outputModeChanged, c.queueChanged):
            sig.connect(lambda *_a: self.refresh())
        self.refresh()

    def showEvent(self, e) -> None:  # noqa: N802
        self.refresh()
        super().showEvent(e)

    def hideEvent(self, e) -> None:  # noqa: N802
        self._tick.stop()
        super().hideEvent(e)

    def _progress(self) -> None:
        an = self.c._analyzer
        if an is None or an.current is None:
            self._tick.stop()
            self.refresh()
            return
        self.bar.setValue(round(an.progress * 100))

    def _fill(self) -> None:
        o = self.c.loudness_overview()
        now = o["now"]
        if now is None:
            self.now.setText("Nothing right now.")
            self.bar.setVisible(False)
        else:
            self.now.setText(f"{now['title']}  -  {now['artist']}" if now["artist"] else now["title"])
            self.bar.setValue(round(now["progress"] * 100))
            self.bar.setVisible(True)
            if self.isVisible() and not self._tick.isActive():
                self._tick.start()
        line = o["in_line"]
        self.line_title.setText(f"In line ({len(line)})")
        _fill_table(self.line, [(r["title"], r["artist"]) for r in line])
        self.line.setVisible(bool(line))
        rows = min(6, max(1, len(line)))                     # (up to 6 rows tall; more scroll)
        self.line.setFixedHeight(rows * self.line.verticalHeader().defaultSectionSize()
                                 + self.line.horizontalHeader().sizeHint().height() + 2 * self.line.frameWidth() + 2)
        n = o["unscheduled"]
        self.line_note.setText(("Nothing in line. " if not line else "")
                               + (f"{n} more song{'s' if n != 1 else ''} in your play queue not measured yet: they "
                                  "join the line by themselves, in queue order, 3 at a time." if n else ""))
        done = o["measured"]
        exact = sum(1 for r in done if r["exact"])
        self.done_title.setText(f"Measured ({len(done)})" + (f"  -  {len(done) - exact} through another EQ"
                                                             if exact < len(done) else ""))
        rows = []
        for r in done:
            note = "Playing" if r["playing"] else ("" if r["exact"] else "estimated for this EQ")
            rows.append((r["title"], r["artist"], "" if r["heard"] is None else f"{r['heard']:.1f} LUFS",
                         "" if r["heard"] is None else f"{r['gain']:+.1f} dB", note))
        _fill_table(self.done, rows, right=(2, 3),
              colours={4: lambda t: theme.ACCENT if t == "Playing" else theme.WARN})


    def refresh(self) -> None:
        c = self.c
        self._updating = True
        self.switch.blockSignals(True)
        self.switch.setChecked(c.settings.loudness_match)
        self.switch.blockSignals(False)
        i = self.target.findData(c.settings.loudness_target)
        if i >= 0:
            self.target.setCurrentIndex(i)
        self._updating = False
        self.target.setEnabled(c.settings.loudness_match)
        n = c.loudness_measured_count()
        self.info.setText(
            "Every song at the same loudness, as you hear it: TidalAPO measures each song itself (EBU R128 "
            "loudness, through your EQ), one song ahead, in the background. One gain per song, joined with the "
            "EQ's preamp: no compressor or limiter, and never louder than the song's peaks allow. Line out stays "
            f"bit-perfect (no matching there). {n} song{'s' if n != 1 else ''} measured so far.")
        plan = c.match_plan
        if not c.settings.loudness_match:
            text = "Off: songs play as mastered."
        elif c.is_line_out():
            text = "This device is in line out: bit-perfect, no matching."
        elif plan is None:
            text = "On: applies from the next song you play."
        elif plan.source == "measured":
            text = f"This song: {plan.gain_db:+.1f} dB (measured through your EQ)."
        elif plan.source in ("estimated", "TIDAL estimate"):
            what = "its measurement without this EQ" if plan.source == "estimated" else "TIDAL's estimate"
            text = f"This song: {plan.gain_db:+.1f} dB ({what}; measuring it now for next time)."
        else:
            text = "This song: not measured yet (measuring it now for next time)."
        if c.loudness_busy():
            text += "  Measuring in the background..."
        self.song.setText(text)
        if self.isVisible():
            self._fill()


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    t.setShowGrid(False)
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    return t


def _fill_table(t: QTableWidget, rows: list[tuple], right: tuple[int, ...] = (), colours: dict | None = None) -> None:
    t.setRowCount(len(rows))
    for i, cells in enumerate(rows):
        for col, text in enumerate(cells):
            item = QTableWidgetItem(text)
            if col in right:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if colours and col in colours and text:
                item.setForeground(QColor(colours[col](text)))
            t.setItem(i, col, item)
