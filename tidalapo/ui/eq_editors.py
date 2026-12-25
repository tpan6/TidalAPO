"""Equalizer page: per-device EQ with a draggable parametric graph, 10/31-band graphic EQs and the
Equalizer APO preset library.

Parametric graph: drag a point to change frequency (left/right) and gain (up/down); scroll the
wheel, Ctrl+wheel or pinch on a touchpad to change its width (Q); double-click to add a peak;
right-click a point to change its type or remove it. The table below shows the same filters.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Property,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTabBar,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from tidalapo.eq import EqPreset, analyse
from tidalapo.eq.biquad import design, log_grid
from tidalapo.eq.device_eq import (
    BANDS_10,
    BANDS_31,
    FIXED_Q_TYPES,
    GAIN_TYPES,
    GRAPHIC_RANGE_DB,
    MODE_LABELS,
    MODES,
    PARAM_HELP,
    PARAM_LABELS,
    Q_10,
    Q_31,
    Q_MAX,
    Q_MIN,
    SLOPE_MAX,
    SLOPE_MIN,
    SLOPE_TYPES,
    ParamFilter,
    band_label,
)
from tidalapo.eq.model import EqModelError

from . import theme
from .level_meter import LevelMeter
from .widgets import FlowLayout, label

if TYPE_CHECKING:  # pragma: no cover
    from .controller import Controller

F_LO, F_HI = 20.0, 20000.0
NODE_COLORS = ["#3be0d1", "#ffb454", "#ff6f91", "#9d8cff", "#6fd06f", "#ffd84d", "#54b3ff", "#ff8a5c",
               "#c77dff", "#4dd6a5"]
GRID_FREQS = (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000)


def _fmt_freq(f: float) -> str:
    return f"{f / 1000:.3g} kHz" if f >= 1000 else f"{f:.4g} Hz"


#: The add buttons under the graph; every other type is in the "More filters" menu.
MAIN_TYPES = ("PK", "LSC", "HSC", "LPQ", "HPQ")
MORE_TYPES = tuple(k for k in PARAM_LABELS if k not in MAIN_TYPES)
#: New filter defaults: (frequency, gain, Q); the LS/HS slope starts at 12 dB/oct.
TYPE_DEFAULTS = {"PK": (1000.0, 3.0, 1.0), "LSC": (105.0, 3.0, 0.71), "HSC": (8000.0, -2.0, 0.71),
                 "LS": (105.0, 3.0, 0.71), "HS": (8000.0, -2.0, 0.71), "LPQ": (18000.0, 0.0, 0.71),
                 "HPQ": (25.0, 0.0, 0.71), "LP": (18000.0, 0.0, 0.71), "HP": (25.0, 0.0, 0.71),
                 "BP": (1000.0, 0.0, 0.71), "NO": (1000.0, 0.0, 10.0), "AP": (1000.0, 0.0, 0.71)}


def width_text(f: ParamFilter) -> str:
    if f.type in SLOPE_TYPES:
        return f"{f.slope:g} dB/oct"
    if f.type in FIXED_Q_TYPES:
        return "Q 0.71 (Butterworth)"
    return f"Q {f.q:.2f}"


# =================================================================== switch
class Switch(QAbstractButton):
    """An animated on/off switch."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(44, 24)
        self._pos = 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_knob(self) -> float:
        return self._pos

    def _set_knob(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def _animate(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setChecked(self, on: bool) -> None:  # noqa: N802 - also jump the knob without animation
        super().setChecked(on)
        self._anim.stop()
        self._pos = 1.0 if on else 0.0
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(44, 24)

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        off, on = QColor("#3a3a3a"), QColor(theme.ACCENT)
        t = self._pos
        track = QColor(int(off.red() + (on.red() - off.red()) * t), int(off.green() + (on.green() - off.green()) * t),
                       int(off.blue() + (on.blue() - off.blue()) * t))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 2, 44, 20), 10, 10)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(3 + t * 20, 4, 16, 16))
        p.end()


# ==================================================================== graph
class EqGraph(QWidget):
    """Frequency-response plot with draggable points (parametric filters or graphic bands)."""

    filterMoved = Signal(int, float, float, float, bool)   # index, fc, gain, width (Q or dB/oct slope), live
    bandMoved = Signal(int, float, bool)                   # index, gain, live
    selected = Signal(int)
    addRequested = Signal(str, float, float)               # type, fc, gain
    removeRequested = Signal(int)
    typeRequested = Signal(int, str)

    def __init__(self, graphic: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.graphic = graphic
        self.db_range = GRAPHIC_RANGE_DB if graphic else 15.0
        self.filters: list[ParamFilter] = []
        self.bands: tuple[float, ...] = ()
        self.gains: list[float] = []
        self.band_q = Q_10
        self.preamp = 0.0
        self.sel = -1
        self._drag = -1
        self._hover = -1
        self._curve: list[tuple[float, float]] = []
        self._wheel_done = QTimer(self)
        self._wheel_done.setSingleShot(True)
        self._wheel_done.setInterval(350)
        self._wheel_done.timeout.connect(self._commit_selected)
        self.setMinimumHeight(240)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.grabGesture(Qt.GestureType.PinchGesture)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    # ------------------------------------------------------------- data
    def set_filters(self, filters: list[ParamFilter], preamp: float = 0.0) -> None:
        self.filters = [ParamFilter(**vars(f)) for f in filters]
        self.preamp = preamp
        if self.sel >= len(self.filters):
            self.sel = len(self.filters) - 1
        self._recompute()

    def set_bands(self, bands: tuple[float, ...], gains: list[float], q: float, preamp: float = 0.0) -> None:
        self.bands, self.gains, self.band_q, self.preamp = bands, list(gains), q, preamp
        self._recompute()

    def _stages(self):
        from tidalapo.eq.model import BiquadFilter, FilterKind, WidthType

        out = []
        if self.graphic:
            for fc, g in zip(self.bands, self.gains):
                if abs(g) >= 0.05:
                    out.append(BiquadFilter(FilterKind.PEAKING, fc, g, self.band_q, WidthType.Q))
        else:
            for f in self.filters:
                if f.on:
                    try:
                        out.append(f.to_biquad())
                    except EqModelError:
                        pass
        return [design(b, 48000.0) for b in out]

    def _recompute(self) -> None:
        stages = self._stages()
        pts = []
        for fr in log_grid(F_LO, F_HI, 260):
            pts.append((fr, sum(c.magnitude_db(fr, 48000.0) for c in stages)))
        self._curve = pts
        self.update()

    # ---------------------------------------------------------- mapping
    def _plot(self) -> QRectF:
        return QRectF(46, 14, max(10, self.width() - 60), max(10, self.height() - 42))

    def _x(self, f: float) -> float:
        r = self._plot()
        t = (math.log10(max(F_LO, min(F_HI, f))) - math.log10(F_LO)) / (math.log10(F_HI) - math.log10(F_LO))
        return r.left() + t * r.width()

    def _y(self, db: float) -> float:
        r = self._plot()
        return r.top() + (self.db_range - max(-self.db_range, min(self.db_range, db))) / (2 * self.db_range) * r.height()

    def _f_at(self, x: float) -> float:
        r = self._plot()
        t = max(0.0, min(1.0, (x - r.left()) / r.width()))
        return 10 ** (math.log10(F_LO) + t * (math.log10(F_HI) - math.log10(F_LO)))

    def _db_at(self, y: float) -> float:
        r = self._plot()
        t = max(0.0, min(1.0, (y - r.top()) / r.height()))
        return self.db_range - t * 2 * self.db_range

    def _nodes(self) -> list[QPointF]:
        if self.graphic:
            return [QPointF(self._x(f), self._y(g)) for f, g in zip(self.bands, self.gains)]
        return [QPointF(self._x(f.fc), self._y(f.gain if f.type in GAIN_TYPES else 0.0)) for f in self.filters]

    def _hit(self, pos: QPointF) -> int:
        best, best_d = -1, 14.0
        for i, n in enumerate(self._nodes()):
            d = math.hypot(n.x() - pos.x(), n.y() - pos.y())
            if d < best_d:
                best, best_d = i, d
        return best

    # ---------------------------------------------------------- painting
    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._plot()
        bg = QPainterPath()
        bg.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.fillPath(bg, QColor("#0e0e0e"))
        small = QFont(self.font())
        small.setPixelSize(11)
        p.setFont(small)
        grid = QPen(QColor("#222222"), 1)
        for f in GRID_FREQS:
            x = self._x(f)
            p.setPen(grid)
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(x - 24, r.bottom() + 6, 48, 16), int(Qt.AlignmentFlag.AlignHCenter), band_label(f))
        step = 6 if self.db_range <= 12 else 5
        db = -int(self.db_range // step) * step
        while db <= self.db_range:
            y = self._y(db)
            p.setPen(QPen(QColor("#3a3a3a") if db == 0 else QColor("#1d1d1d"), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(4, y - 8, 36, 16), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                       f"{db:+d}" if db else "0")
            db += step
        if self._curve:
            path = QPainterPath()
            for i, (f, g) in enumerate(self._curve):
                pt = QPointF(self._x(f), self._y(g))
                path.moveTo(pt) if i == 0 else path.lineTo(pt)
            fill = QPainterPath(path)
            fill.lineTo(QPointF(r.right(), self._y(0)))
            fill.lineTo(QPointF(r.left(), self._y(0)))
            fill.closeSubpath()
            grad = QLinearGradient(0, r.top(), 0, r.bottom())
            accent = QColor(theme.ACCENT)
            grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 70))
            grad.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(), 18))
            grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 70))
            p.fillPath(fill, QBrush(grad))
            p.setPen(QPen(accent, 2.2))
            p.drawPath(path)
        nodes = self._nodes()
        for i, n in enumerate(nodes):
            on = self.graphic or self.filters[i].on
            color = QColor(theme.ACCENT if self.graphic else NODE_COLORS[i % len(NODE_COLORS)])
            if not on:
                color = QColor("#555555")
            radius = 8.5 if i in (self.sel, self._drag, self._hover) else 6.5
            if self.graphic:
                radius -= 1.5
            if i == self.sel and not self.graphic:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(color.red(), color.green(), color.blue(), 60))
                p.drawEllipse(n, radius + 6, radius + 6)
            p.setPen(QPen(QColor("#0e0e0e"), 2))
            p.setBrush(color)
            p.drawEllipse(n, radius, radius)
            if not self.graphic:
                p.setPen(QColor("#0e0e0e"))
                f9 = QFont(small)
                f9.setPixelSize(9)
                f9.setBold(True)
                p.setFont(f9)
                p.drawText(QRectF(n.x() - 8, n.y() - 8, 16, 16), int(Qt.AlignmentFlag.AlignCenter), str(i + 1))
                p.setFont(small)
        info = self._info_index()
        if info >= 0:
            n = nodes[info]
            text = self._describe(info)
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(text) + 16
            box = QRectF(min(max(r.left(), n.x() - w / 2), r.right() - w), max(r.top(), n.y() - 38), w, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 200))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(theme.TEXT))
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)
        if self.preamp:
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(r.right() - 160, r.top() + 2, 156, 16), int(Qt.AlignmentFlag.AlignRight),
                       f"Preamp {self.preamp:+.1f} dB")
        p.end()

    def _info_index(self) -> int:
        for i in (self._drag, self._hover):
            if i >= 0:
                return i
        return -1

    def _describe(self, i: int) -> str:
        if self.graphic:
            return f"{band_label(self.bands[i])} Hz  {self.gains[i]:+.1f} dB"
        f = self.filters[i]
        text = f"{PARAM_LABELS[f.type]}  {_fmt_freq(f.fc)}"
        if f.type in GAIN_TYPES:
            text += f"  {f.gain:+.1f} dB"
        return text + f"  {width_text(f)}"

    # ------------------------------------------------------- interaction
    def mousePressEvent(self, e) -> None:  # noqa: N802
        i = self._hit(e.position())
        if e.button() == Qt.MouseButton.RightButton:
            self._menu(i, e.position(), e.globalPosition().toPoint())
            return
        if e.button() == Qt.MouseButton.LeftButton and i >= 0:
            self._drag = i
            if not self.graphic:
                self.sel = i
                self.selected.emit(i)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        pos = e.position()
        if self._drag >= 0:
            i = self._drag
            if self.graphic:
                g = round(self._db_at(pos.y()) * 2) / 2 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier \
                    else round(self._db_at(pos.y()), 1)
                self.gains[i] = g
                self.bandMoved.emit(i, g, True)
            else:
                f = self.filters[i]
                f.fc = round(self._f_at(pos.x()), 1)
                if f.type in GAIN_TYPES:
                    f.gain = round(self._db_at(pos.y()), 1)
                self.filterMoved.emit(i, f.fc, f.gain, f.width, True)
            self._recompute()
            return
        hover = self._hit(pos)
        if hover != self._hover:
            self._hover = hover
            self.setCursor(Qt.CursorShape.OpenHandCursor if hover >= 0 else Qt.CursorShape.CrossCursor)
            self.update()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self._drag >= 0:
            i, self._drag = self._drag, -1
            if self.graphic:
                self.bandMoved.emit(i, self.gains[i], False)
            else:
                f = self.filters[i]
                self.filterMoved.emit(i, f.fc, f.gain, f.width, False)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        if self.graphic:
            i = self._hit(e.position())
            if i >= 0:                       # double-click a band: back to 0 dB
                self.gains[i] = 0.0
                self.bandMoved.emit(i, 0.0, False)
                self._recompute()
            return
        if self._hit(e.position()) < 0:
            self.addRequested.emit("PK", round(self._f_at(e.position().x()), 1), round(self._db_at(e.position().y()), 1))

    def _change_q(self, factor: float) -> None:
        if self.graphic or not (0 <= self.sel < len(self.filters)):
            return
        f = self.filters[self.sel]
        if f.type in FIXED_Q_TYPES:            # Butterworth: nothing to change
            return
        f.set_width(round(f.width * factor, 3))
        self.filterMoved.emit(self.sel, f.fc, f.gain, f.width, True)
        self._recompute()
        self._wheel_done.start()

    def _commit_selected(self) -> None:
        if not self.graphic and 0 <= self.sel < len(self.filters):
            f = self.filters[self.sel]
            self.filterMoved.emit(self.sel, f.fc, f.gain, f.width, False)

    def wheelEvent(self, e) -> None:  # noqa: N802
        if self.graphic:
            e.ignore()
            return
        i = self._hit(e.position())
        if i >= 0 and i != self.sel:
            self.sel = i
            self.selected.emit(i)
        if 0 <= self.sel < len(self.filters):
            steps = e.angleDelta().y() / 120.0
            self._change_q(1.12 ** steps)      # wheel up / pinch out: narrower (higher Q)
            e.accept()
        else:
            e.ignore()

    def event(self, e) -> bool:  # touchpad pinch (macOS native gesture / Qt pinch gesture)
        if e.type() == QEvent.Type.NativeGesture and e.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            self._change_q(1.0 + float(e.value()) * 1.5)
            return True
        if e.type() == QEvent.Type.Gesture:
            pinch = e.gesture(Qt.GestureType.PinchGesture)
            if pinch is not None:
                self._change_q(float(pinch.scaleFactor()) or 1.0)
                return True
        return super().event(e)

    def _menu(self, i: int, pos: QPointF, global_pos) -> None:
        if self.graphic:
            return
        m = QMenu(self)
        if i >= 0:
            self.sel = i
            self.selected.emit(i)
            for key, text in PARAM_LABELS.items():
                act = m.addAction(text, lambda k=key: self.typeRequested.emit(i, k))
                act.setCheckable(True)
                act.setChecked(self.filters[i].type == key)
            m.addSeparator()
            m.addAction("Remove", lambda: self.removeRequested.emit(i))
        else:
            fc, g = round(self._f_at(pos.x()), 1), round(self._db_at(pos.y()), 1)
            m.addAction("Add peak here", lambda: self.addRequested.emit("PK", fc, g))
            m.addAction("Add low shelf here", lambda: self.addRequested.emit("LSC", fc, g))
            m.addAction("Add high shelf here", lambda: self.addRequested.emit("HSC", fc, g))
            more = m.addMenu("Add another filter here")
            for key in PARAM_LABELS:
                if key not in ("PK", "LSC", "HSC"):
                    more.addAction(PARAM_LABELS[key], lambda k=key: self.addRequested.emit(k, fc, g))
        m.exec(global_pos)
        self.update()


# ======================================================== shared bottom bar
class _PreampRow(QWidget):
    changed = Signal(float)
    auto = Signal()

    def __init__(self) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        lay = QHBoxLayout()
        outer.addLayout(lay)
        self.meter = LevelMeter()                       # the level now and the song's peak, under the headroom
        outer.addWidget(self.meter)
        lay.addWidget(label("Preamp", "muted"))
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-30.0, 12.0)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(0.5)
        self.spin.setSuffix(" dB")
        self.spin.setKeyboardTracking(False)
        self.spin.valueChanged.connect(self.changed.emit)
        lay.addWidget(self.spin)
        self.auto_btn = QPushButton("Auto preamp")
        self.auto_btn.setToolTip("Lower the preamp so the EQ never boosts above 0 dBFS (no clipping).")
        self.auto_btn.clicked.connect(self.auto.emit)
        lay.addWidget(self.auto_btn)
        self.headroom = label("", "muted", wrap=True)
        lay.addWidget(self.headroom, 1)

    def set_value(self, v: float) -> None:
        self.spin.blockSignals(True)
        self.spin.setValue(v)
        self.spin.blockSignals(False)

    def set_headroom(self, preset: EqPreset | None, rate: int) -> None:
        if preset is None or not preset.enabled_filters:
            self.headroom.setText("Flat - no filters.")
            self.headroom.setStyleSheet("")
            return
        rep = analyse(preset, rate)
        self.headroom.setText(rep.summary())
        self.headroom.setStyleSheet(f"color: {theme.BAD if rep.clipping_risk else theme.OK};")


# ======================================================== parametric editor
COL_ON, COL_TYPE, COL_FC, COL_GAIN, COL_Q = range(5)


class ParametricEditor(QWidget):
    def __init__(self, c: "Controller") -> None:
        super().__init__()
        self.c = c
        self.filters: list[ParamFilter] = []
        self._updating = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.graph = EqGraph()
        self.graph.setMinimumHeight(300)
        lay.addWidget(self.graph)
        hint = label("Drag a point to set frequency and gain · scroll or pinch to change its width (Q, or the "
                     "slope of LS/HS shelves) · double-click to add a peak · right-click for every Equalizer APO "
                     "filter type / remove", "dim")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        tools = FlowLayout()                    # wraps onto a second line in narrow windows
        for kind in MAIN_TYPES:
            b = QPushButton("+ " + PARAM_LABELS[kind].split(" (")[0])
            b.setToolTip(f"{PARAM_HELP[kind]}  ({kind})")
            b.clicked.connect(lambda _c=False, k=kind: self._add(k))
            tools.addWidget(b)
        self.more_btn = QPushButton("+ More filters \u25be")
        self.more_btn.setToolTip("Every other Equalizer APO filter type: slope shelves (LS/HS), Butterworth "
                                 "low/high pass (LP/HP), band pass (BP), notch (NO) and all pass (AP)")
        more = QMenu(self.more_btn)
        for kind in MORE_TYPES:
            act = more.addAction(PARAM_LABELS[kind], lambda k=kind: self._add(k))
            act.setToolTip(PARAM_HELP[kind])
        more.setToolTipsVisible(True)
        self.more_btn.setMenu(more)
        tools.addWidget(self.more_btn)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.clicked.connect(self._remove_selected)
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.clicked.connect(self._reset)
        self.load_btn = QPushButton("Load preset...")
        self.load_btn.setToolTip("Copy a preset from your library (e.g. your imported Equalizer APO file) into this "
                                 "editor so you can adjust it.")
        self.load_btn.clicked.connect(self._load_preset)
        for b in (self.remove_btn, self.reset_btn, self.load_btn):
            tools.addWidget(b)
        lay.addLayout(tools)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["ON", "TYPE", "FREQUENCY (HZ)", "GAIN (DB)", "Q / SLOPE"])
        self.table.verticalHeader().setVisible(True)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(COL_ON, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(COL_ON, 56)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setMinimumHeight(180)
        self.table.itemSelectionChanged.connect(self._table_selected)
        lay.addWidget(self.table, 1)
        self.preamp = _PreampRow()
        self.preamp.changed.connect(self.c.set_mode_preamp)
        self.preamp.auto.connect(self.c.auto_preamp)
        lay.addWidget(self.preamp)

        self.graph.filterMoved.connect(self._moved)
        self.graph.selected.connect(self._graph_selected)
        self.graph.addRequested.connect(lambda k, fc, g: self._add(k, fc, g))
        self.graph.removeRequested.connect(self._remove)
        self.graph.typeRequested.connect(self._set_type)

    # ------------------------------------------------------------- state
    def refresh(self) -> None:
        st = self.c.eq_state()
        self.filters = st.param_filters()
        pre = st.preamp.get("parametric", 0.0)
        self.graph.set_filters(self.filters, pre)
        self.preamp.set_value(pre)
        self._fill_table()

    def update_headroom(self, rate: int) -> None:
        st = self.c.eq_state()
        st.mode = "parametric"
        self.preamp.set_headroom(st.build("Parametric"), rate)

    def _push(self, live: bool = False) -> None:
        self.c.set_param_filters(self.filters, live=live)
        if not live:
            self.graph.set_filters(self.filters, self.c.eq_state().preamp.get("parametric", 0.0))

    # ------------------------------------------------------------- table
    def _spin(self, lo: float, hi: float, decimals: int, step: float, value: float, suffix: str = "") -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setValue(value)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        return s

    def _clear_cell_widgets(self) -> None:
        """Delete the previous row widgets: Qt only detaches a replaced cell widget, and when the table is
        refilled twice before it lays out, the detached ones were left stacked in its top-left corner."""
        for row in range(self.table.rowCount()):
            for col in range(self.table.columnCount()):
                w = self.table.cellWidget(row, col)
                if w is not None:
                    self.table.removeCellWidget(row, col)
                    w.hide()
                    w.deleteLater()

    def _fill_table(self) -> None:
        self._updating = True
        try:
            sel = self.graph.sel
            self._clear_cell_widgets()
            self.table.setRowCount(len(self.filters))
            for row, f in enumerate(self.filters):
                on = QCheckBox()
                on.setChecked(f.on)
                on.toggled.connect(lambda v, r=row: self._cell(r, "on", v))
                holder = QWidget()
                hl = QHBoxLayout(holder)
                hl.setContentsMargins(14, 0, 0, 0)
                hl.addWidget(on)
                self.table.setCellWidget(row, COL_ON, holder)
                combo = QComboBox()
                for key, text in PARAM_LABELS.items():
                    combo.addItem(text, key)
                    combo.setItemData(combo.count() - 1, PARAM_HELP[key], Qt.ItemDataRole.ToolTipRole)
                combo.setCurrentIndex(list(PARAM_LABELS).index(f.type))
                combo.setToolTip(PARAM_HELP[f.type])
                combo.currentIndexChanged.connect(lambda i, r=row, cb=combo: self._set_type(r, cb.itemData(i)))
                self.table.setCellWidget(row, COL_TYPE, combo)
                fc = self._spin(10.0, 24000.0, 1, 10.0, f.fc)
                fc.valueChanged.connect(lambda v, r=row: self._cell(r, "fc", v))
                self.table.setCellWidget(row, COL_FC, fc)
                gain = self._spin(-30.0, 30.0, 1, 0.5, f.gain)
                gain.setEnabled(f.type in GAIN_TYPES)
                gain.valueChanged.connect(lambda v, r=row: self._cell(r, "gain", v))
                self.table.setCellWidget(row, COL_GAIN, gain)
                if f.type in SLOPE_TYPES:        # LS / HS: slope in dB per octave
                    q = self._spin(SLOPE_MIN, SLOPE_MAX, 1, 0.5, f.slope, " dB/oct")
                    q.setToolTip("Shelf slope (Equalizer APO uses 6 or 12 dB per octave)")
                else:
                    q = self._spin(Q_MIN, Q_MAX, 3, 0.05, f.q)
                    if f.type in FIXED_Q_TYPES:
                        q.setValue(0.707)
                        q.setEnabled(False)
                        q.setToolTip("Butterworth (fixed Q 0.7071); use LPQ/HPQ to set Q")
                q.valueChanged.connect(lambda v, r=row: self._cell(r, "width", v))
                self.table.setCellWidget(row, COL_Q, q)
            if 0 <= sel < len(self.filters):
                self.table.selectRow(sel)
        finally:
            self._updating = False
        self.remove_btn.setEnabled(bool(self.filters))

    def _update_row(self, row: int) -> None:
        """Reflect a dragged filter in its row without rebuilding the table."""
        f = self.filters[row]
        self._updating = True
        try:
            for col, value in ((COL_FC, f.fc), (COL_GAIN, f.gain), (COL_Q, f.width)):
                w = self.table.cellWidget(row, col)
                if isinstance(w, QDoubleSpinBox):
                    w.blockSignals(True)
                    w.setValue(value)
                    w.blockSignals(False)
        finally:
            self._updating = False

    def _cell(self, row: int, attr: str, value) -> None:
        if self._updating or row >= len(self.filters):
            return
        if attr == "width":
            self.filters[row].set_width(value)
        else:
            setattr(self.filters[row], attr, value)
        self.graph.set_filters(self.filters, self.graph.preamp)
        self._push()

    def _table_selected(self) -> None:
        if self._updating:
            return
        rows = {i.row() for i in self.table.selectedIndexes()}
        if rows:
            self.graph.sel = min(rows)
            self.graph.update()

    def _graph_selected(self, i: int) -> None:
        self._updating = True
        self.table.selectRow(i)
        self._updating = False

    # ----------------------------------------------------------- editing
    def _moved(self, i: int, fc: float, gain: float, width: float, live: bool) -> None:
        if i >= len(self.filters):
            return
        f = self.filters[i]
        f.fc, f.gain = fc, gain
        f.set_width(width)
        self._update_row(i)
        self._push(live=live)

    def _add(self, kind: str, fc: float | None = None, gain: float | None = None) -> None:
        d_fc, d_gain, d_q = TYPE_DEFAULTS[kind]
        f = ParamFilter(kind, fc if fc is not None else d_fc, (gain if gain is not None else d_gain)
                        if kind in GAIN_TYPES else 0.0, d_q, True)
        self.filters.append(f)
        self.graph.sel = len(self.filters) - 1
        self._push()
        self._fill_table()

    def _remove(self, i: int) -> None:
        if 0 <= i < len(self.filters):
            del self.filters[i]
            self.graph.sel = min(i, len(self.filters) - 1)
            self._push()
            self._fill_table()

    def _remove_selected(self) -> None:
        self._remove(self.graph.sel)

    def _set_type(self, i: int, kind: str) -> None:
        if self._updating or not (0 <= i < len(self.filters)) or self.filters[i].type == kind:
            return
        f = self.filters[i]
        f.type = kind
        if kind not in GAIN_TYPES:
            f.gain = 0.0
        if kind == "NO" and f.q < 2.0:          # a notch is narrow
            f.q = TYPE_DEFAULTS["NO"][2]
        self._push()
        self._fill_table()

    def _reset(self) -> None:
        if self.filters and QMessageBox.question(self, "Reset parametric EQ",
                                                 "Remove all filters from this device's parametric EQ?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.filters = []
        self.graph.sel = -1
        self._push()
        self.c.set_mode_preamp(0.0)
        self._fill_table()

    def _load_preset(self) -> None:
        names = self.c.presets.names()
        if not names:
            QMessageBox.information(self, "No presets", "Import an Equalizer APO preset first (Preset library tab).")
            return
        name, ok = QInputDialog.getItem(self, "Load preset into the parametric EQ", "Preset:", names, 0, False)
        if ok and name:
            skipped = self.c.load_preset_into_parametric(name)
            if skipped:
                QMessageBox.information(self, "Some filters were not copied",
                                        "These filters can't be edited here (they stay in the preset library):\n\n"
                                        + "\n".join(skipped))


# ========================================================== graphic editor
class GraphicEditor(QWidget):
    def __init__(self, c: "Controller", mode: str) -> None:
        super().__init__()
        self.c = c
        self.mode = mode
        self.bands = BANDS_10 if mode == "graphic10" else BANDS_31
        self.q = Q_10 if mode == "graphic10" else Q_31
        self.gains = [0.0] * len(self.bands)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.graph = EqGraph(graphic=True)
        self.graph.setMinimumHeight(220)
        self.graph.bandMoved.connect(self._band_moved)
        lay.addWidget(self.graph)
        lay.addWidget(label(f"{len(self.bands)} constant-Q peaking bands (Q {self.q:.2f}), ±{GRAPHIC_RANGE_DB:g} dB. "
                            "Drag a slider or a point on the curve; double-click a point for 0 dB; "
                            "hold Shift for 0.5 dB steps.", "dim", wrap=True))
        strip = QWidget()                      # the sliders scroll sideways in a narrow window
        row = QHBoxLayout(strip)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2 if len(self.bands) > 12 else 10)
        self.sliders: list[QSlider] = []
        self.values: list[QLabel] = []
        for i, f in enumerate(self.bands):
            col = QVBoxLayout()
            col.setSpacing(4)
            val = QLabel("0.0")
            val.setObjectName("dim")
            val.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            s = QSlider(Qt.Orientation.Vertical)
            s.setRange(int(-GRAPHIC_RANGE_DB * 10), int(GRAPHIC_RANGE_DB * 10))
            s.setPageStep(10)
            s.setMinimumHeight(170)
            s.setObjectName("band")
            s.setCursor(Qt.CursorShape.PointingHandCursor)
            s.valueChanged.connect(lambda v, k=i: self._slid(k, v / 10.0, live=True))
            s.sliderReleased.connect(lambda k=i: self._slid(k, self.sliders[k].value() / 10.0, live=False))
            name = QLabel(band_label(f))
            name.setObjectName("dim")
            name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(val)
            col.addWidget(s, 1, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(name)
            row.addLayout(col)
            self.sliders.append(s)
            self.values.append(val)
        sa = QScrollArea()
        sa.setWidget(strip)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        sa.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        sa.setMinimumHeight(strip.sizeHint().height() + 14)
        lay.addWidget(sa)
        tools = QHBoxLayout()
        flat = QPushButton("Flat")
        flat.clicked.connect(lambda: self.c.set_graphic_gains(self.mode, [0.0] * len(self.bands)))
        tools.addWidget(flat)
        tools.addStretch(1)
        lay.addLayout(tools)
        self.preamp = _PreampRow()
        self.preamp.changed.connect(self.c.set_mode_preamp)
        self.preamp.auto.connect(self.c.auto_preamp)
        lay.addWidget(self.preamp)

    def refresh(self) -> None:
        st = self.c.eq_state()
        self.gains = list(getattr(st, self.mode))
        pre = st.preamp.get(self.mode, 0.0)
        for s, v, g in zip(self.sliders, self.values, self.gains):
            s.blockSignals(True)
            s.setValue(int(round(g * 10)))
            s.blockSignals(False)
            v.setText(f"{g:+.1f}" if g else "0")
        self.graph.set_bands(self.bands, self.gains, self.q, pre)
        self.preamp.set_value(pre)

    def update_headroom(self, rate: int) -> None:
        st = self.c.eq_state()      # a fresh copy: changing its mode here changes nothing stored
        st.mode = self.mode
        self.preamp.set_headroom(st.build(MODE_LABELS[self.mode]), rate)

    def _slid(self, i: int, gain: float, live: bool) -> None:
        if self.sliders[i].isSliderDown() and not live:
            return
        self.gains[i] = gain
        self.values[i].setText(f"{gain:+.1f}" if gain else "0")
        self.graph.set_bands(self.bands, self.gains, self.q, self.graph.preamp)
        self.c.set_graphic_gain(self.mode, i, gain, live=live and self.sliders[i].isSliderDown())

    def _band_moved(self, i: int, gain: float, live: bool) -> None:
        self.gains[i] = gain
        s = self.sliders[i]
        s.blockSignals(True)
        s.setValue(int(round(gain * 10)))
        s.blockSignals(False)
        self.values[i].setText(f"{gain:+.1f}" if gain else "0")
        self.c.set_graphic_gain(self.mode, i, gain, live=live)


# ============================================================ the whole view
class EqualizerView(QWidget):
    """Mode tabs + on/off switch + the editor of the current device's EQ."""

    def __init__(self, c: "Controller", preset_panel: QWidget, device_name: Callable[[], str]) -> None:
        super().__init__()
        self.c = c
        self._device_name = device_name
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        head = FlowLayout(spacing=10)           # wraps in narrow windows
        self.switch = Switch()
        self.switch.toggled.connect(self.c.set_eq_enabled)
        head.addWidget(self.switch)
        self.state = label("EQ off", "h3")
        head.addWidget(self.state)
        self.device = label("", "muted")
        head.addWidget(self.device)
        # Phone out / line out for this device (set by hand: the DAC doesn't report it)
        self.output = QTabBar()
        for text in ("Phone out", "Line out"):
            self.output.addTab(text)
        self.output.setDrawBase(False)
        self.output.setCursor(Qt.CursorShape.PointingHandCursor)
        self.output.setToolTip("Which output the DAC is set to. Line out bypasses the EQ (bit-perfect); "
                               "phone out uses it. Set it to match the DAC - it can't tell the computer.")
        self.output.currentChanged.connect(lambda i: self.c.set_output_mode("line" if i == 1 else "phone"))
        head.addWidget(self.output)
        self.save_btn = QPushButton("Save as preset...")
        self.save_btn.setToolTip("Save this EQ to the preset library as an Equalizer APO compatible text file.")
        self.save_btn.clicked.connect(self._save)
        head.addWidget(self.save_btn)
        lay.addLayout(head)
        self.line_note = label("Line out: this device plays without EQ (bit-perfect). Your EQ is kept and comes "
                               "back in phone out - you can still edit it here.", "infoNote", wrap=True)
        lay.addWidget(self.line_note)
        from .spectrum import SpectrumView

        self.spectrum = SpectrumView(lambda: getattr(c.engine, "spectrum", lambda: None)())
        lay.addWidget(self.spectrum)
        self.tabs = QTabBar()
        for mode in MODES:
            self.tabs.addTab(MODE_LABELS[mode])
        self.tabs.setDrawBase(False)
        self.tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tabs.currentChanged.connect(self._tab)
        lay.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack = QStackedWidget()
        self.parametric = ParametricEditor(c)
        self.graphic10 = GraphicEditor(c, "graphic10")
        self.graphic31 = GraphicEditor(c, "graphic31")
        self.editors = {"parametric": self.parametric, "graphic10": self.graphic10, "graphic31": self.graphic31,
                        "preset": preset_panel}
        for mode in MODES:
            self.stack.addWidget(self.editors[mode])
        lay.addWidget(self.stack, 1)
        self._rate = 48000
        c.deviceEqChanged.connect(self.refresh)
        c.eqChanged.connect(lambda _p, _e: self._header())
        c.statusChanged.connect(self._status)
        self.refresh()

    def refresh(self) -> None:
        st = self.c.eq_state()
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(MODES.index(st.mode))
        self.tabs.blockSignals(False)
        self.stack.setCurrentIndex(MODES.index(st.mode))
        self._size_to_current()
        for mode in ("parametric", "graphic10", "graphic31"):
            self.editors[mode].refresh()
        self._header()
        self._headroom()

    def _header(self) -> None:
        st = self.c.eq_state()
        self.switch.blockSignals(True)
        self.switch.setChecked(st.enabled)
        self.switch.blockSignals(False)
        label_ = self.c.eq_label()
        line = self.c.is_line_out()
        if line:
            self.state.setText("EQ bypassed · line out")
        else:
            self.state.setText("EQ off" if label_ == "off" else f"EQ on · {label_}")
        self.device.setText(f"Saved for {self._device_name()}")
        self.device.setToolTip("Each output device keeps its own EQ")
        self.output.blockSignals(True)
        self.output.setCurrentIndex(1 if line else 0)
        self.output.blockSignals(False)
        self.line_note.setVisible(line)

    def _headroom(self) -> None:
        for mode in ("parametric", "graphic10", "graphic31"):
            self.editors[mode].update_headroom(self._rate)

    def _status(self, st) -> None:
        for mode in ("parametric", "graphic10", "graphic31"):
            self.editors[mode].preamp.meter.update_status(st)
        rate = st.eq_processing_rate or st.source.samplerate
        if rate and rate != self._rate:
            self._rate = rate
            self._headroom()

    def _tab(self, idx: int) -> None:
        self.c.set_eq_mode(MODES[idx])

    def _size_to_current(self) -> None:
        """Only the shown editor counts for the page width (the 31-band one is widest)."""
        current = self.stack.currentWidget()
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            pol = QSizePolicy.Policy.Preferred if w is current else QSizePolicy.Policy.Ignored
            w.setSizePolicy(pol, pol)
        self.stack.updateGeometry()

    def _save(self) -> None:
        preset = self.c.effective_preset()
        if preset is None or not preset.filters:
            QMessageBox.information(self, "Nothing to save", "This EQ has no filters yet.")
            return
        default = f"{MODE_LABELS[self.c.eq_state().mode]} - {self._device_name()}"
        name, ok = QInputDialog.getText(self, "Save EQ as preset", "Preset name:", text=default)
        if ok and name.strip():
            self.c.save_preset(name.strip())


class SystemEqBox(QFrame):
    """"All of Windows": the same EQ for every other app, through Equalizer APO (Windows only)."""

    def __init__(self, c: "Controller") -> None:
        import sys

        super().__init__()
        self.c = c
        self.setObjectName("systemEq")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.switch = Switch()
        self.switch.setChecked(c.settings.system_eq)
        self.switch.toggled.connect(c.set_system_eq)
        head.addWidget(self.switch)
        head.addWidget(label("Apply to all of Windows", "h3"))
        head.addStretch(1)
        lay.addLayout(head)
        self.info = label("", "muted", wrap=True)
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.info)
        self.note = label("", "infoNote", wrap=True)
        lay.addWidget(self.note)
        self._mac = sys.platform == "darwin"
        self._others: list[str] = []         # config.txt's other active lines
        for sig in (c.systemEqChanged, c.deviceEqChanged, c.outputModeChanged, c.exclusiveChanged):
            sig.connect(lambda *_a: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        from tidalapo.eq import system_eq

        c = self.c
        self.switch.blockSignals(True)
        self.switch.setChecked(c.settings.system_eq)
        self.switch.blockSignals(False)
        notes: list[str] = []
        folder = system_eq.config_dir()
        devices = c.apo_devices() if folder is not None else {}
        if self._mac:
            text = ("Not available on macOS: other apps' sound can only be EQ'd with a system audio driver. "
                    "The EQ applies to TidalAPO's own playback.")
        elif folder is None:
            text = ("Uses Equalizer APO (free) to EQ every app, not just TidalAPO. Install it and pick your DAC "
                    "in its Configurator, then switch this on.")
        elif not devices:
            text = ("Equalizer APO is installed but doesn't run on any playback device: pick your DAC in its "
                    "Configurator (Equalizer APO's own setup), and check that \"Audio enhancements\" isn't off for it "
                    "in Windows' sound settings. Then switch this on.")
        else:
            names = ", ".join(devices.values())
            text = (f"Other apps get each device's EQ too, through Equalizer APO (installed on: {names}) - also "
                    "while TidalAPO is closed and from the moment Windows starts. TidalAPO's own playback gets it "
                    "once: in exclusive mode from TidalAPO, in shared mode from Equalizer APO. Line out: no EQ "
                    "anywhere. TidalAPO only adds one Include line to Equalizer APO's config.txt and keeps its "
                    f"own {system_eq.INCLUDE_FILE} there.")
            try:
                self._others = system_eq.other_active_lines(folder)
            except OSError:                  # (being saved by another program: refreshed again right after)
                pass
            others = self._others
            if (others and not c.settings.system_eq and not c.settings.exclusive and c.eq_active()
                    and c.play_guid() in devices):
                notes.append("Equalizer APO has an EQ of its own (" + "; ".join(others[:3])
                             + (" ..." if len(others) > 3 else "") + "). In shared mode it may be added to this one, so "
                             "your music is EQ'd twice: turn on exclusive mode, or switch one of the two off.")
            if c.settings.system_eq:
                if c.play_guid() not in devices:
                    notes.append("Equalizer APO isn't installed on the device TidalAPO plays to now, so other apps "
                                 "on it play without this EQ.")
                if others:
                    notes.append("Equalizer APO's config.txt has other active lines too - their EQ adds to this one: "
                                 + "; ".join(others[:3]) + (" ..." if len(others) > 3 else ""))
                if c.system_eq_error():
                    notes.append(c.system_eq_error())
        self.switch.setEnabled(not self._mac and folder is not None and bool(devices))
        self.info.setText(text)
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))
