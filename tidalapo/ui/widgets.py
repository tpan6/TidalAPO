"""Reusable views: the track table, card grids/shelves, smooth scrolling and small helpers."""

from __future__ import annotations

import sys

from datetime import datetime, timezone
from typing import Any, Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QAbstractTableModel,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QStaticText,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QGraphicsBlurEffect,
    QGraphicsScene,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QListView,
    QMenu,
    QScrollBar,
    QSlider,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionSlider,
    QStyleOptionViewItem,
    QTableView,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from tidalapo.providers.base import AlbumRef, ArtistRef, FolderRef, MixRef, PlaylistRef, TrackRef, sized_image

from . import icons, images, theme

# ----------------------------------------------------------------- formatting


def fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def fmt_total(seconds: float | None) -> str:
    if not seconds:
        return ""
    s = int(seconds)
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def added_label(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return ""
    now = now or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    local, today = when.astimezone(), now.astimezone()
    days = (today.date() - local.date()).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if (local.year, local.month) == (today.year, today.month):
        return "This month"
    prev = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    if (local.year, local.month) == prev:
        return "Last month"
    return f"{local:%b} {local.day}, {local.year}"


def quality_label(q: str | None) -> str:
    return {"HI_RES_LOSSLESS": "MAX", "HI_RES": "MAX", "LOSSLESS": "HIGH", "HIGH": "AAC", "LOW": "AAC"}.get(q or "", "")


def label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    if name:
        lbl.setObjectName(name)
    lbl.setWordWrap(wrap)
    return lbl


def tool_button(icon_name: str, tip: str = "", size: int = 20, checkable: bool = False, color: str = "#ffffff",
                active: str | None = None, object_name: str | None = None) -> QToolButton:
    b = QToolButton()
    b.setIcon(icons.icon(icon_name, color, size, active))
    b.setIconSize(QSize(size, size))
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if object_name:
        b.setObjectName(object_name)
    return b


def _elide(fm: QFontMetrics, text: str, width: int) -> str:
    return fm.elidedText(text or "", Qt.TextElideMode.ElideRight, max(0, width))


class TextCache:
    """Text laid out once and drawn from then on.

    Scrolling redraws every visible row and card on every frame, and shaping + eliding the same strings again
    (with new fonts and font metrics each time) was most of a scroll frame's time. A QStaticText per
    (font, text, width) is ~3x faster to draw, and it is drawn straight onto the window like drawText - the
    same pixels, ClearType included (tests/test_drawing.py compares them).
    """

    LIMIT = 10000              # entries; then it starts over (a few MB at most)
    NO_ELIDE = -1
    #: Draw the laid-out text (QStaticText). On macOS and Linux (CoreText / FreeType) it puts glyphs a little apart
    #: from where drawText does (tests/test_drawing.py, in CI), so there only the shaping and eliding are cached.
    STATIC = sys.platform == "win32"

    def __init__(self) -> None:
        self._metrics: dict[str, QFontMetrics] = {}
        self._texts: dict[tuple, tuple[QStaticText | None, str, int, float]] = {}
        self._fonts: dict[tuple, QFont] = {}

    def metrics(self, font: QFont) -> QFontMetrics:
        key = font.key()
        fm = self._metrics.get(key)
        if fm is None:
            fm = self._metrics[key] = QFontMetrics(font)
        return fm

    def font(self, key: tuple, make: Callable[[], QFont]) -> QFont:
        """A derived font (bold, smaller...), built once per *key*."""
        f = self._fonts.get(key)
        if f is None:
            f = self._fonts[key] = make()
        return f

    def get(self, font: QFont, text: str, width: int) -> tuple[QStaticText | None, str, int, float]:
        """(laid out, the text as shown - elided to *width* px unless NO_ELIDE, its advance, its line height -
        taller than the font's when a fallback font draws part of it, e.g. Japanese in a Latin font)."""
        key = (font.key(), text, width)
        hit = self._texts.get(key)
        if hit is None:
            fm = self.metrics(font)
            shown = text or "" if width == self.NO_ELIDE else fm.elidedText(text or "", Qt.TextElideMode.ElideRight,
                                                                             max(0, width))
            st = None
            if self.STATIC:
                st = QStaticText(shown)
                st.setTextFormat(Qt.TextFormat.PlainText)
                st.prepare(QTransform(), font)
            hit = (st, shown, fm.horizontalAdvance(shown), st.size().height() if st is not None and shown
                   else fm.height())
            if len(self._texts) >= self.LIMIT:
                self._texts.clear()
            self._texts[key] = hit
        return hit

    def draw(self, p: QPainter, font: QFont, rect: QRect, text: str, width: int | None = None,
             align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft) -> tuple[str, int]:
        """What ``p.drawText(rect, align | AlignVCenter, elided(text, width))`` draws (*width*: rect's by
        default). Returns (the text as shown, its advance)."""
        st, shown, adv, height = self.get(font, text, rect.width() if width is None else width)
        p.setFont(font)
        if st is None or height > rect.height() or align & Qt.AlignmentFlag.AlignHCenter or font.underline():
            # (drawText clips a line taller than its box, centres by the exact text width and places an
            # underline a little differently: let it - the hovered link is the only underlined text)
            p.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter), shown)
        elif shown:
            p.drawStaticText(QPointF(rect.x(), rect.y() + (rect.height() - height) / 2), st)
        return shown, adv


TEXT = TextCache()


def scaled_font(font: QFont, factor: float, weight: QFont.Weight | None = None) -> QFont:
    """*font* scaled by *factor* (the style sheet sets pixel sizes, so pointSizeF() may be -1)."""
    f = QFont(font)
    if f.pixelSize() > 0:
        f.setPixelSize(max(6, round(f.pixelSize() * factor)))
    elif f.pointSizeF() > 0:
        f.setPointSizeF(f.pointSizeF() * factor)
    if weight is not None:
        f.setWeight(weight)
    return f


def _weighted(font: QFont, weight: QFont.Weight) -> QFont:
    f = QFont(font)
    f.setWeight(weight)
    return f


def _tiny(small: QFont) -> QFont:
    """The card's detail line ("11 TRACKS")."""
    tiny = scaled_font(small, 0.85)
    tiny.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
    return tiny


def images_sized(url: str, size: int) -> str:
    return sized_image(url, size) or url


def link_spans(fm: QFontMetrics, links: list[tuple[str | None, str]], rect: QRect) -> list[tuple[QRect, str | None, str]]:
    """Lay out "Name, Name, Name" left to right inside *rect*; each name is its own clickable span.
    The last name that does not fit is elided; names after it are dropped."""
    spans: list[tuple[QRect, str | None, str]] = []
    x, right = rect.x(), rect.right()
    sep = fm.horizontalAdvance(", ")
    for i, (link_id, name) in enumerate(links):
        if x >= right:
            break
        w = fm.horizontalAdvance(name)
        if x + w > right:
            name = fm.elidedText(name, Qt.TextElideMode.ElideRight, right - x)
            w = fm.horizontalAdvance(name)
            spans.append((QRect(x, rect.y(), w, rect.height()), link_id, name))
            break
        spans.append((QRect(x, rect.y(), w, rect.height()), link_id, name))
        x += w + (sep if i < len(links) - 1 else 0)
    return spans


_SPANS: dict[tuple, list[tuple[int, int, str | None, str]]] = {}


def paint_links(p: QPainter, font: QFont, links: list[tuple[str | None, str]], rect: QRect, color: QColor,
                hovered: int = -1) -> None:
    """Draw link_spans() text; the hovered name (index) is underlined, like a web link."""
    key = (font.key(), tuple(links), rect.width(), rect.height())
    spans = _SPANS.get(key)
    if spans is None:                       # (laid out once: x offset, width, id, the name as shown)
        if len(_SPANS) >= TextCache.LIMIT:
            _SPANS.clear()
        spans = _SPANS[key] = [(r.x(), r.width(), link_id, name)          # (laid out from x = 0)
                               for r, link_id, name in link_spans(TEXT.metrics(font), links, QRect(0, 0, *key[2:]))]
    under = TEXT.font(("underline", key[0]), lambda: _underlined(font))
    p.setPen(color)
    for i, (dx, w, link_id, name) in enumerate(spans):
        x = rect.x() + dx
        TEXT.draw(p, under if i == hovered and link_id is not None else font, QRect(x, rect.y(), w, rect.height()),
                  name, TextCache.NO_ELIDE)
        if i < len(spans) - 1:
            TEXT.draw(p, font, QRect(x + w, rect.y(), TEXT.metrics(font).horizontalAdvance(", ") + 2,
                                     rect.height()), ",", TextCache.NO_ELIDE)
    p.setFont(font)


def _underlined(font: QFont) -> QFont:
    f = QFont(font)
    f.setUnderline(True)
    return f


def link_at(fm: QFontMetrics, links: list[tuple[str | None, str]], rect: QRect, pos: QPoint) -> int:
    """Index of the name under *pos* (only names with an id are links), or -1."""
    for i, (r, link_id, _name) in enumerate(link_spans(fm, links, rect)):
        if link_id is None:
            continue
        band = fm.height() // 2 + 4        # only the text line itself, not the whole tall row
        hit = QRect(r.x() - 2, r.center().y() - band, r.width() + 4, 2 * band)
        if hit.contains(pos):
            return i
    return -1


class LinkLine(QWidget):
    """One line of "Name, Name" links (artists, or an album title): underlined under the pointer,
    clicking a name emits its id. Used in the player bar and on the Now Playing page."""

    clicked = Signal(str)

    def __init__(self, px: int = 13, color: str = theme.MUTED, weight: QFont.Weight = QFont.Weight.Normal,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        f = QFont(self.font())
        f.setPixelSize(px)
        f.setWeight(weight)
        self.setFont(f)
        self._color = QColor(color)
        self._links: list[tuple[str | None, str]] = []
        self._hover = -1
        self.setMouseTracking(True)
        self.setFixedHeight(QFontMetrics(f).height() + 4)

    def set_links(self, links: list[tuple[str | None, str]]) -> None:
        self._links = list(links)
        self._hover = -1
        names = ", ".join(n for _i, n in self._links)
        self.setToolTip(names if len(names) > 28 else "")
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return ", ".join(n for _i, n in self._links)

    def sizeHint(self) -> QSize:  # noqa: N802 - as wide as the text (elided when the layout gives less)
        return QSize(QFontMetrics(self.font()).horizontalAdvance(self.text()) + 4, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, self.height())

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        paint_links(p, self.font(), self._links, self.rect(), self._color, self._hover)
        p.end()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        i = link_at(QFontMetrics(self.font()), self._links, self.rect(), e.position().toPoint())
        if i != self._hover:
            self._hover = i
            self.setCursor(Qt.CursorShape.PointingHandCursor if i >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        i = link_at(QFontMetrics(self.font()), self._links, self.rect(), e.position().toPoint())
        if i >= 0 and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._links[i][0])


class JumpSlider(QSlider):
    """A slider that jumps to where you click (instead of stepping a page) and keeps dragging
    from there. ``hover_text(value)`` -> a tooltip for the point under the pointer (e.g. a time)."""

    def __init__(self, orientation: Qt.Orientation = Qt.Orientation.Horizontal, parent: QWidget | None = None) -> None:
        super().__init__(orientation, parent)
        self.hover_text: Callable[[int], str] | None = None
        self.setMouseTracking(True)

    def value_at(self, pos: QPoint) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        groove = style.subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self)
        handle = style.subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self)
        if self.orientation() == Qt.Orientation.Horizontal:
            span, offset = groove.width() - handle.width(), pos.x() - groove.x() - handle.width() // 2
        else:
            span, offset = groove.height() - handle.height(), pos.y() - groove.y() - handle.height() // 2
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), max(0, min(span, offset)),
                                              max(1, span), opt.upsideDown)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                                 QStyle.SubControl.SC_SliderHandle, self)
            if not handle.contains(e.position().toPoint()):
                self.setValue(self.value_at(e.position().toPoint()))   # the handle is now under the pointer...
        super().mousePressEvent(e)                                         # ...so this starts a normal drag

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        super().mouseMoveEvent(e)
        if self.hover_text is not None:
            text = self.hover_text(self.value() if self.isSliderDown() else self.value_at(e.position().toPoint()))
            if text:
                QToolTip.showText(e.globalPosition().toPoint() + QPoint(0, -36), text, self)


class FlowLayout(QLayout):
    """Lays widgets out left to right and wraps onto the next line when the row is full
    (rows of buttons that must fit narrow windows)."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list = []
        self._gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._place(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._place(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        w = sum(i.sizeHint().width() for i in self._items if not i.isEmpty()) + self._gap * max(0, self.count() - 1)
        h = max((i.sizeHint().height() for i in self._items if not i.isEmpty()), default=0)
        return QSize(w, h)

    def minimumSize(self) -> QSize:  # noqa: N802 - the widest single item
        size = QSize()
        for i in self._items:
            if not i.isEmpty():
                size = size.expandedTo(i.minimumSize())
        return size

    def _place(self, rect: QRect, apply: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x > rect.x() and x + hint.width() > rect.right() + 1:      # full: next line
                x, y, line = rect.x(), y + line + self._gap, 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._gap
            line = max(line, hint.height())
        return y + line - rect.y()


# ----------------------------------------------------------------- motion

def scroll_quantum() -> int:
    """The smallest scroll step that is a whole number of screen pixels: 1 at 100 % or 200 % zoom, 10 at 110 %
    (10 px = 11 on screen), 4 at 125 %, 2 at 150 %. Qt scrolls a page by moving what's on screen only for
    such steps; any other step redraws the whole page."""
    from .icons import screen_dpr

    dpr = screen_dpr()
    for n in range(1, 21):
        if abs(n * dpr - round(n * dpr)) < 1e-3:
            return n
    return 1


def animate_scroll(bar: QScrollBar, target: int, duration: int = 260) -> None:
    """Glide a scroll bar to *target* (ease-out)."""
    anim: QVariantAnimation | None = getattr(bar, "_glide", None)
    if anim is None:
        anim = QVariantAnimation(bar)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v, b=bar: _glide_step(b, v))
        bar._glide = anim  # type: ignore[attr-defined]
    target = max(bar.minimum(), min(bar.maximum(), int(target)))
    anim.stop()
    anim.setDuration(duration)
    anim.setStartValue(float(bar.value()))
    anim.setEndValue(float(target))
    bar._glide_target = target  # type: ignore[attr-defined]
    anim.start()


def _glide_step(bar: QScrollBar, value: float) -> None:
    """One frame of a glide. Moving fast, it moves in whole screen pixels (scroll_quantum), which Qt draws by
    moving what's on screen; the slow end goes to the exact positions (never notchy)."""
    cur = bar.value()
    q = scroll_quantum()
    if q > 1 and abs(value - cur) >= q:
        bar.setValue(cur + q * int((value - cur) / q))
    else:
        bar.setValue(round(value))


class SmoothScroll(QObject):
    """Mouse-wheel scrolling that glides instead of jumping. At the top/bottom edge the wheel
    event is passed on, so nested areas hand over to the page smoothly. Touchpads (pixel deltas)
    keep their native behaviour."""

    STEP = 110   # pixels per wheel notch

    def __init__(self, area: QAbstractScrollArea) -> None:
        super().__init__(area)
        self.area = area
        area._smooth = self   # type: ignore[attr-defined]
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:  # noqa: N802
        if ev.type() != QEvent.Type.Wheel or ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        if not ev.pixelDelta().isNull():
            return False
        d = ev.angleDelta()
        if d.y() == 0 or abs(d.x()) > abs(d.y()):
            return False
        return self.scroll_wheel(d.y())

    def scroll_wheel(self, delta_y: int) -> bool:
        """Glide by a wheel delta (120 = one notch). False if there is nothing to scroll that way."""
        bar = self.area.verticalScrollBar()
        if bar.maximum() <= bar.minimum():
            return False
        anim = getattr(bar, "_glide", None)
        running = anim is not None and anim.state() == QPropertyAnimation.State.Running
        start = getattr(bar, "_glide_target", bar.value()) if running else bar.value()
        target = max(bar.minimum(), min(bar.maximum(), int(start - delta_y / 120 * self.STEP)))
        if target == bar.value() and not running:
            return False   # at the edge: let an outer area scroll
        animate_scroll(bar, target)
        return True


def smooth(area: QAbstractScrollArea) -> QAbstractScrollArea:
    SmoothScroll(area)
    return area


def forward_wheel(widget: QWidget, e: Any) -> bool:
    """Scroll the nearest enclosing scrollable area with this (vertical) wheel event - used by
    shelves and fixed-height tables so the page keeps scrolling when the pointer is over them."""
    w = widget.parentWidget()
    while w is not None:
        if isinstance(w, QAbstractScrollArea) and w.verticalScrollBar().maximum() > 0:
            bar = w.verticalScrollBar()
            ss = getattr(w, "_smooth", None)
            if not e.pixelDelta().isNull():
                bar.setValue(bar.value() - e.pixelDelta().y())
                return True
            if ss is not None:
                return ss.scroll_wheel(e.angleDelta().y())
            bar.setValue(bar.value() - int(e.angleDelta().y() / 120 * bar.singleStep() * 3))
            return True
        w = w.parentWidget()
    return False


# ----------------------------------------------------------------- track table

(COL_NUM, COL_TITLE, COL_ARTIST, COL_ALBUM, COL_ADDED, COL_TIME, COL_MORE, COL_ADD, COL_FAV) = range(9)
HEADERS = ["#", "TITLE", "ARTIST", "ALBUM", "DATE ADDED", "TIME", "", "", ""]
SORTABLE = {COL_NUM, COL_TITLE, COL_ARTIST, COL_ALBUM, COL_ADDED, COL_TIME}
TRACK_ROLE = Qt.ItemDataRole.UserRole + 1
ROW_H = 48       # TIDAL's track row height
COVER = 42       # and cover size
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class TrackModel(QAbstractTableModel):
    def __init__(self, favorites: Callable[[], set[str]] | None = None) -> None:
        super().__init__()
        self.tracks: list[TrackRef] = []
        self.playing_id: str | None = None
        self.numbers: list[int] | None = None   # album pages: the track numbers
        self._favorites = favorites or (lambda: set())

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.tracks)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return len(HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:  # noqa: N802
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        t = self.tracks[index.row()]
        if role == TRACK_ROLE:
            return t
        if role == Qt.ItemDataRole.DisplayRole:
            return self.text(index.row(), index.column())
        if role == Qt.ItemDataRole.ToolTipRole:
            col = index.column()
            if col == COL_NUM:
                return "Play from here"
            if col in (COL_TITLE, COL_ARTIST, COL_ALBUM):
                return {COL_TITLE: t.title, COL_ARTIST: t.artist, COL_ALBUM: t.album}[col]
            return {COL_MORE: "More", COL_ADD: "Add to queue",
                    COL_FAV: "Remove from My Collection" if self.is_favorite(t) else "Add to My Collection"}.get(col)
        return None

    def sort_key(self, row: int, col: int) -> Any:
        t = self.tracks[row]
        if col == COL_TITLE:
            return t.title.casefold()
        if col == COL_ARTIST:
            return (t.artist.casefold(), t.album.casefold(), row)
        if col == COL_ALBUM:
            return (t.album.casefold(), row)
        if col == COL_ADDED:
            d = t.date_added or _EPOCH
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        if col == COL_TIME:
            return t.duration or 0
        return row

    def set_tracks(self, tracks: list[TrackRef], numbers: list[int] | None = None) -> None:
        self.beginResetModel()
        self.tracks = list(tracks)
        self.numbers = numbers
        self.endResetModel()

    def is_favorite(self, t: TrackRef) -> bool:
        return t.id in self._favorites()

    def text(self, row: int, col: int) -> str | None:
        """A cell's text (what DisplayRole returns)."""
        t = self.tracks[row]
        if col == COL_NUM:
            return str(self.numbers[row] if self.numbers else row + 1)
        if col == COL_TITLE:
            return t.title
        if col == COL_ARTIST:
            return t.artist
        if col == COL_ALBUM:
            return t.album
        if col == COL_ADDED:
            return added_label(t.date_added)
        if col == COL_TIME:
            return fmt_time(t.duration)
        return None

    def set_playing(self, track_id: str | None) -> None:
        if track_id != self.playing_id:
            self.playing_id = track_id
            if self.tracks:
                self.dataChanged.emit(self.index(0, COL_NUM), self.index(len(self.tracks) - 1, COL_TITLE))

    def favorites_changed(self) -> None:
        if self.tracks:
            self.dataChanged.emit(self.index(0, COL_FAV), self.index(len(self.tracks) - 1, COL_FAV))


class _FilterProxy(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self._needle = ""

    def set_needle(self, text: str) -> None:
        self._needle = text.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:  # noqa: N802
        if not self._needle:
            return True
        t = self.sourceModel().tracks[row]
        return self._needle in f"{t.title}\n{t.artist}\n{t.album}".lower()

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:  # noqa: N802
        src: TrackModel = self.sourceModel()
        col = left.column()
        return src.sort_key(left.row(), col) < src.sort_key(right.row(), col)


class TrackDelegate(QStyledItemDelegate):
    def __init__(self, view: "TrackTable") -> None:
        super().__init__(view)
        self.view = view

    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index: QModelIndex) -> None:
        model: TrackModel = self.view.source
        row = self.view.proxy.mapToSource(index).row()        # (not index.data(): a round trip through Qt)
        t: TrackRef = model.tracks[row]
        col = index.column()
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        hovered = index.row() == self.view.hover_row
        if selected:
            p.fillRect(r, QColor(theme.SELECTED))
        elif hovered:
            p.fillRect(r, QColor("#161616"))
        playing = t.id == model.playing_id
        muted = QColor(theme.MUTED if t.available else theme.DIM)
        white = QColor(theme.ACCENT if playing else (theme.TEXT if t.available else theme.DIM))
        font = opt.font
        fkey = font.key()
        if col == COL_TITLE:
            x = r.x() + 6
            if self.view.show_covers:
                pm = images.get_loader().get(images_sized(t.cover, 160), COVER, 2) if t.cover else None
                if pm is None:
                    pm = images.placeholder(COVER, "note", 2)
                p.drawPixmap(x, r.y() + (r.height() - COVER) // 2, pm)
                x += COVER + 12
            bold = TEXT.font(("medium", fkey), lambda: _weighted(font, QFont.Weight.Medium))
            p.setPen(white)
            avail = r.right() - x - (26 if t.explicit else 6)
            _text, advance = TEXT.draw(p, bold, QRect(x, r.y(), avail, r.height()), t.title)
            if t.explicit:
                ex = x + advance + 8
                box = QRect(ex, r.center().y() - 8, 16, 16)
                p.setPen(QColor(theme.MUTED))
                p.drawRoundedRect(box, 3, 3)
                p.setFont(TEXT.font(("explicit", fkey), lambda: scaled_font(font, 0.75, QFont.Weight.Bold)))
                p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), "E")
        elif col in (COL_MORE, COL_ADD, COL_FAV):
            pm = None
            if col == COL_FAV:
                fav = model.is_favorite(t)
                pm = icons.pixmap("heart_filled" if fav else "heart", theme.TEXT if fav else theme.MUTED, 18)
            elif col == COL_ADD:
                pm = icons.pixmap("plus", theme.TEXT if hovered else theme.MUTED, 18)
            elif hovered or selected:
                pm = icons.pixmap("more", theme.TEXT, 18)
            if pm is not None:
                w = pm.width() / pm.devicePixelRatio()
                p.drawPixmap(int(r.center().x() - w / 2), int(r.center().y() - w / 2), pm)
        elif col == COL_NUM and (hovered or playing):
            icon = "play" if hovered else "volume"
            pm = icons.pixmap(icon, theme.TEXT if hovered else theme.ACCENT, 16)
            p.drawPixmap(r.x() + 10, r.center().y() - 8, pm)
        elif col in (COL_ARTIST, COL_ALBUM):
            # Each artist name (and the album) is a link: underlined under the pointer, click to open.
            hl = self.view.hover_link
            hovered_idx = hl[2] if hl and hl[0] == index.row() and hl[1] == col else -1
            color = QColor(theme.TEXT if col == COL_ARTIST else "#d9d9d9") if t.available else muted
            paint_links(p, font, self.view.links_for(t, col), self.view.link_rect(r), color, hovered_idx)
        else:
            p.setPen(muted)
            TEXT.draw(p, font, r.adjusted(10, 0, -6, 0), model.text(row, col) or "", r.width() - 16)
        p.restore()

    def sizeHint(self, opt: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(40, ROW_H)


class TrackTable(QTableView):
    """Track list. The row number turns into a play button on hover: click it to play from that
    track on (double-click / Enter work too). Header clicks sort; right-click or "..." for more."""

    playRequested = Signal(object, int)       # list[TrackRef] (visible order), start index
    queueRequested = Signal(object, bool)     # list[TrackRef], play next?
    favoriteToggled = Signal(object)          # TrackRef
    albumRequested = Signal(str)
    artistRequested = Signal(str)
    addToPlaylist = Signal(object, object)    # list[TrackRef], PlaylistRef | None (= new playlist)
    removeRequested = Signal(object, int)     # TrackRef, its position in the playlist
    radioRequested = Signal(object)           # TrackRef
    linkRequested = Signal(object)            # TrackRef

    def __init__(self, favorites: Callable[[], set[str]] | None = None, show_added: bool = True,
                 show_covers: bool = True, show_album: bool = True,
                 playlists: Callable[[], list[tuple[Any, list[PlaylistRef]]]] | None = None,
                 removable: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source = TrackModel(favorites)
        self.proxy = _FilterProxy()
        self.proxy.setSourceModel(self.source)
        self.setModel(self.proxy)
        self.show_covers = show_covers
        self.removable = removable
        self._playlists = playlists or (lambda: [])
        self.hover_row = -1
        self.hover_link: tuple[int, int, int] | None = None   # (row, column, name index) under the pointer
        self._fit_rows: int | None | bool = False   # False: scrolls itself; None/int: sized to its rows
        self._sort_col, self._sort_order = -1, Qt.SortOrder.AscendingOrder
        self.setItemDelegate(TrackDelegate(self))
        self.setMouseTracking(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(ROW_H)
        hh = self.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionsClickable(True)
        hh.setSortIndicatorShown(False)
        hh.sectionClicked.connect(self._header_clicked)
        self.setColumnHidden(COL_ADDED, not show_added)
        self.setColumnHidden(COL_ALBUM, not show_album)
        self._wanted = {COL_ADDED: show_added, COL_ALBUM: show_album}   # narrow tables drop these (see _fit)
        self.doubleClicked.connect(self._double_clicked)
        self.clicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: self._menu(self.indexAt(pos), pos))
        smooth(self)
        images.get_loader().loaded.connect(self._image_loaded)

    def _image_loaded(self, _url: str) -> None:
        # (a method, not a lambda: Qt drops the connection when the table is deleted with its page)
        self.viewport().update()

    # ---------------------------------------------------------------- data
    def set_tracks(self, tracks: list[TrackRef], numbers: list[int] | None = None) -> None:
        self.source.set_tracks(tracks, numbers)
        self._fit()
        self._refit()

    def set_filter(self, text: str) -> None:
        self.proxy.set_needle(text)
        self._refit()

    def visible_tracks(self) -> list[TrackRef]:
        return [self.proxy.index(r, 0).data(TRACK_ROLE) for r in range(self.proxy.rowCount())]

    def play_row(self, row: int) -> None:
        self.playRequested.emit(self.visible_tracks(), row)

    def set_playing(self, track_id: str | None) -> None:
        self.source.set_playing(track_id)

    def selected_tracks(self) -> list[TrackRef]:
        rows = sorted({i.row() for i in self.selectionModel().selectedRows()})
        return [self.proxy.index(r, 0).data(TRACK_ROLE) for r in rows]

    # ------------------------------------------------------------- sorting
    def _header_clicked(self, col: int) -> None:
        if col not in SORTABLE:
            return
        hh = self.horizontalHeader()
        if col == COL_NUM or (col == self._sort_col and self._sort_order == Qt.SortOrder.DescendingOrder):
            self._sort_col = -1                                  # third click: original order
            self.proxy.sort(-1)
            hh.setSortIndicatorShown(False)
            return
        if col == self._sort_col:
            self._sort_order = Qt.SortOrder.DescendingOrder
        else:
            self._sort_col = col
            # newest / longest first feels natural for these two
            self._sort_order = (Qt.SortOrder.DescendingOrder if col in (COL_ADDED, COL_TIME)
                                else Qt.SortOrder.AscendingOrder)
        self.proxy.sort(col, self._sort_order)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(col, self._sort_order)

    # -------------------------------------------------------------- layout
    NARROW_ADDED, NARROW_ALBUM = 820, 640   # below these widths (px) the column steps aside, like TIDAL

    def _fit(self) -> None:
        w = self.viewport().width()
        self.setColumnHidden(COL_ADDED, not self._wanted[COL_ADDED] or w < self.NARROW_ADDED)
        self.setColumnHidden(COL_ALBUM, not self._wanted[COL_ALBUM] or w < self.NARROW_ALBUM)
        fixed = {COL_NUM: 52, COL_ADDED: 120, COL_TIME: 64, COL_MORE: 36, COL_ADD: 36, COL_FAV: 44}
        for c, width in fixed.items():
            self.setColumnWidth(c, width)
        used = sum(width for c, width in fixed.items() if not self.isColumnHidden(c))
        rest = max(220, w - used)
        shares = {COL_TITLE: 0.42, COL_ARTIST: 0.29, COL_ALBUM: 0.29}
        if self.isColumnHidden(COL_ALBUM):
            shares = {COL_TITLE: 0.6, COL_ARTIST: 0.4}
        for c, share in shares.items():
            self.setColumnWidth(c, int(rest * share))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def fit_height(self, max_rows: int | None = None) -> None:
        """Size the table to its rows, so the surrounding page scrolls (not the table)."""
        self._fit_rows = max_rows
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._refit()

    def _refit(self) -> None:
        if self._fit_rows is False:
            return
        n = self.proxy.rowCount() if self._fit_rows is None else min(self._fit_rows, self.proxy.rowCount())
        header = self.horizontalHeader().height() if not self.horizontalHeader().isHidden() else 0
        self.setFixedHeight(max(n * ROW_H + header + 4, 60))

    # --------------------------------------------------------------- input
    def wheelEvent(self, e) -> None:  # noqa: N802
        if self._fit_rows is not False:   # sized to its rows: the page scrolls
            if forward_wheel(self, e):
                e.accept()
            else:
                e.ignore()
            return
        super().wheelEvent(e)

    # ---------------------------------------------------------------- links
    @staticmethod
    def links_for(t: TrackRef, col: int) -> list[tuple[str | None, str]]:
        if col == COL_ARTIST:
            return t.artist_links()
        return [(t.album_id, t.album)] if t.album else []

    @staticmethod
    def link_rect(cell: QRect) -> QRect:
        return cell.adjusted(10, 0, -6, 0)

    def _link_under(self, pos: QPoint) -> tuple[int, int, int, str] | None:
        """(row, column, name index, id) of the artist/album link under *pos*."""
        index = self.indexAt(pos)
        if not index.isValid() or index.column() not in (COL_ARTIST, COL_ALBUM):
            return None
        t: TrackRef = index.data(TRACK_ROLE)
        links = self.links_for(t, index.column())
        i = link_at(QFontMetrics(self.font()), links, self.link_rect(self.visualRect(index)), pos)
        if i < 0:
            return None
        return index.row(), index.column(), i, links[i][0]

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self._press_pos = e.position().toPoint()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        row = self.rowAt(pos.y())
        link = self._link_under(pos)
        hover_link = link[:3] if link else None
        if row != self.hover_row or hover_link != self.hover_link:
            self.hover_row = row
            self.hover_link = hover_link
            self.viewport().update()
        col = self.columnAt(pos.x())
        clickable = (row >= 0 and col in (COL_NUM, COL_MORE, COL_ADD, COL_FAV)) or link is not None
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self.hover_row = -1
        self.hover_link = None
        self.viewport().update()
        super().leaveEvent(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.play_row(self.currentIndex().row())
            return
        super().keyPressEvent(e)

    def _clicked(self, index: QModelIndex) -> None:
        t: TrackRef = index.data(TRACK_ROLE)
        col = index.column()
        if col == COL_NUM:
            self.play_row(index.row())
        elif col == COL_FAV:
            self.favoriteToggled.emit(t)
        elif col == COL_ADD:
            self.queueRequested.emit([t], False)
        elif col == COL_MORE:
            self._menu(index, self.visualRect(index).bottomLeft())
        elif col in (COL_ARTIST, COL_ALBUM):
            link = self._link_under(getattr(self, "_press_pos", QPoint(-1, -1)))
            if link is not None and link[0] == index.row():
                (self.artistRequested if col == COL_ARTIST else self.albumRequested).emit(link[3])

    def _double_clicked(self, index: QModelIndex) -> None:
        if index.column() in (COL_TITLE, COL_ADDED, COL_TIME):
            self.play_row(index.row())

    def _menu(self, index: QModelIndex, pos: QPoint) -> None:
        if not index.isValid():
            return
        selected = self.selected_tracks()
        t: TrackRef = index.data(TRACK_ROLE)
        sel = selected if t in selected else [t]
        m = QMenu(self)
        m.addAction("Play from here", lambda: self.play_row(index.row()))
        m.addAction("Play next", lambda: self.queueRequested.emit(sel, True))
        m.addAction("Add to queue", lambda: self.queueRequested.emit(sel, False))
        if t.provider == "tidal":
            sub = m.addMenu("Add to playlist")
            sub.addAction("New playlist...", lambda: self.addToPlaylist.emit(sel, None))
            groups = self._playlists()
            if groups:
                sub.addSeparator()
            for folder, pls in groups:
                target = sub.addMenu(folder.title) if folder is not None else sub
                for pl in pls:
                    target.addAction(pl.title, lambda pl=pl: self.addToPlaylist.emit(sel, pl))
            if self.removable:
                src_row = self.proxy.mapToSource(index).row()
                m.addAction("Remove from this playlist", lambda: self.removeRequested.emit(t, src_row))
            m.addSeparator()
            fav = self.source.is_favorite(t)
            m.addAction("Remove from My Collection" if fav else "Add to My Collection",
                        lambda: self.favoriteToggled.emit(t))
            m.addAction("Track radio", lambda: self.radioRequested.emit(t))
            if t.album_id:
                m.addAction("Go to album", lambda: self.albumRequested.emit(t.album_id))
            artists = [(aid, name) for aid, name in t.artist_links() if aid]
            if len(artists) == 1:
                m.addAction(f"Go to artist ({artists[0][1]})", lambda: self.artistRequested.emit(artists[0][0]))
            elif artists:
                go = m.addMenu("Go to artist")
                for aid, name in artists:
                    go.addAction(name, lambda aid=aid: self.artistRequested.emit(aid))
            m.addAction("Copy track link", lambda: self.linkRequested.emit(t))
        m.exec(self.viewport().mapToGlobal(pos))


# ----------------------------------------------------------------- cards

REF_ROLE = Qt.ItemDataRole.UserRole + 2


def card_title(ref: Any) -> str:
    return getattr(ref, "title", None) or getattr(ref, "name", "") or ""


def card_subtitle(ref: Any) -> str:
    if isinstance(ref, AlbumRef):
        return ref.artist
    if isinstance(ref, PlaylistRef):
        return ref.owner or (f"{ref.num_tracks} tracks" if ref.num_tracks is not None else "")
    if isinstance(ref, FolderRef):
        return f"{ref.num_items} playlist{'s' if ref.num_items != 1 else ''}"
    if isinstance(ref, MixRef):
        return ref.subtitle
    if isinstance(ref, TrackRef):
        return ref.artist
    if isinstance(ref, ArtistRef):
        return "Artist"
    return ""


def card_links(ref: Any) -> list[tuple[str | None, str]]:
    """Artist links shown as a card's subtitle (albums and tracks); [] for everything else."""
    if isinstance(ref, AlbumRef) and ref.artist and ref.artist_id:
        return [(ref.artist_id, ref.artist)]
    if isinstance(ref, TrackRef) and any(aid for aid, _n in ref.artist_links()):
        return ref.artist_links()
    return []


def card_detail(ref: Any) -> str:
    if isinstance(ref, PlaylistRef) and ref.num_tracks is not None:
        return f"{ref.num_tracks} TRACKS"
    if isinstance(ref, FolderRef):
        return f"{ref.num_items} PLAYLISTS"
    return ""


def card_lines(ref: Any, details: bool) -> tuple[str, str]:
    """(subtitle, detail) under a card. A playlist without an owner has its track count as the subtitle;
    with details on, the count is shown once (as the detail line), not twice."""
    detail = card_detail(ref) if details else ""
    sub = card_subtitle(ref) if card_kind(ref) != "artist" else ""
    if detail and sub.lower() == detail.lower():
        sub = ""
    return sub, detail


def card_image(ref: Any) -> str | None:
    return getattr(ref, "cover", None) or getattr(ref, "picture", None)


def card_kind(ref: Any) -> str:
    return {FolderRef: "folder", ArtistRef: "artist", AlbumRef: "album", PlaylistRef: "playlist",
            MixRef: "mix", TrackRef: "note"}.get(type(ref), "note")


class CardModel(QAbstractListModel):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[Any] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.items)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        ref = self.items[index.row()]
        if role == REF_ROLE:
            return ref
        if role == Qt.ItemDataRole.DisplayRole:
            return card_title(ref)
        if role == Qt.ItemDataRole.ToolTipRole:
            sub = card_subtitle(ref)
            return f"{card_title(ref)}\n{sub}" if sub else card_title(ref)
        return None

    def set_items(self, items: list[Any]) -> None:
        self.beginResetModel()
        self.items = list(items)
        self.endResetModel()


class _CardFilter(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self._needle = ""

    def set_needle(self, text: str) -> None:
        self._needle = text.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:  # noqa: N802
        if not self._needle:
            return True
        ref = self.sourceModel().items[row]
        return self._needle in f"{card_title(ref)}\n{card_subtitle(ref)}".lower()


class CardDelegate(QStyledItemDelegate):
    def __init__(self, view: "CardView") -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, opt: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        if self.view.tiles:
            return QSize(self.view.card - 12, 64)
        return QSize(self.view.card, self.view.card + 58)

    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index: QModelIndex) -> None:
        ref = index.data(REF_ROLE)
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        kind = card_kind(ref)
        fkey = opt.font.key()
        bold = TEXT.font(("demibold", fkey), lambda: _weighted(opt.font, QFont.Weight.DemiBold))
        small = TEXT.font(("small", fkey), lambda: scaled_font(opt.font, 0.92))
        if self.view.tiles:
            path = QPainterPath()
            path.addRoundedRect(r.adjusted(0, 0, -6, -6), 6, 6)
            p.fillPath(path, QColor(theme.HOVER if hover else "#141414"))
            size = r.height() - 6
            pm = self._image(ref, kind, size, 6)
            p.drawPixmap(r.x(), r.y(), pm)
            x = r.x() + size + 12
            w = r.right() - x - 12
            p.setPen(QColor(theme.TEXT))
            TEXT.draw(p, bold, QRect(x, r.y() + 10, w, 20), card_title(ref))
            links = card_links(ref)
            if links:
                paint_links(p, small, links, QRect(x, r.y() + 30, w, 18), QColor(theme.MUTED),
                            self.view.hovered_link(index))
            else:
                p.setPen(QColor(theme.MUTED))
                TEXT.draw(p, small, QRect(x, r.y() + 30, w, 18), card_subtitle(ref))
            p.restore()
            return
        size = self.view.card
        radius = size / 2 if kind == "artist" else 6
        pm = self._image(ref, kind, size, radius)
        p.drawPixmap(r.x(), r.y(), pm)
        if hover:
            path = QPainterPath()
            path.addRoundedRect(r.x(), r.y(), size, size, radius, radius)
            p.fillPath(path, QColor(0, 0, 0, 70))
            if kind not in ("folder", "artist"):
                c = QPoint(r.x() + size - 30, r.y() + size - 30)
                p.setBrush(QColor(theme.TEXT))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(c, 20, 20)
                play = icons.pixmap("play", "#000000", 18)
                p.drawPixmap(c.x() - 8, c.y() - 9, play)
        align = Qt.AlignmentFlag.AlignHCenter if kind == "artist" else Qt.AlignmentFlag.AlignLeft
        p.setPen(QColor(theme.TEXT))
        TEXT.draw(p, bold, QRect(r.x(), r.y() + size + 8, size, 20), card_title(ref), align=align)
        sub, detail = card_lines(ref, self.view.details)
        p.setFont(small)
        p.setPen(QColor(theme.MUTED))
        links = card_links(ref) if sub else []
        if links:          # artist name(s) under album/track cards are links to the artist page
            paint_links(p, small, links, QRect(r.x(), r.y() + size + 28, size, 18), QColor(theme.MUTED),
                        self.view.hovered_link(index))
        elif sub:
            TEXT.draw(p, small, QRect(r.x(), r.y() + size + 28, size, 18), sub, align=align)
        if detail:
            tiny = TEXT.font(("tiny", fkey), lambda: _tiny(small))
            p.setFont(tiny)
            p.setPen(QColor(theme.DIM))
            p.drawText(QRect(r.x(), r.y() + size + (46 if sub else 28), size, 14), int(align), detail)
        p.restore()

    def _image(self, ref: Any, kind: str, size: int, radius: float):
        url = card_image(ref)
        if url and kind != "folder":
            target = 160 if size <= 80 else (320 if size <= 240 else 640)
            if kind == "artist":
                target = 160 if size <= 80 else (320 if size <= 300 else 750)
            pm = images.get_loader().get(images_sized(url, target), size, radius)
            if pm is not None:
                return pm
        return images.placeholder(size, kind if kind in ("folder", "artist", "playlist", "album", "mix") else "note",
                                  radius)


def keep_opaque(widget: QWidget, e: QEvent) -> None:
    """For a widget that paints every pixel itself (call from its event()): the style sheet clears
    WA_OpaquePaintEvent when it styles the widget, so set it again."""
    if e.type() in (QEvent.Type.Polish, QEvent.Type.StyleChange):
        widget.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)


class SolidPage(QWidget):
    """A page's scrolling content, on a solid background.

    A see-through page is redrawn whole on every scroll step (~10-25 ms at 2560 px); an opaque one Qt scrolls
    by moving what is already on screen and drawing only the strip that comes into view (~2 ms) - which is why
    pages also stop at the player bar instead of running on under it (a widget on top stops that too).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def event(self, e: QEvent) -> bool:  # noqa: D102
        handled = super().event(e)
        keep_opaque(self, e)
        return handled

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(e.rect(), QColor(theme.BG))
        p.end()


class RoomListView(QListView):
    """A list that can scroll *bottom_room* px past its last item (a margin at its end)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bottom_room = 0

    def set_bottom_room(self, px: int) -> None:
        self.bottom_room = px
        self.updateGeometries()

    def set_solid(self, on: bool = True) -> None:
        """Draw on a solid background, so scrolling moves what's on screen instead of redrawing the whole list
        (see SolidPage)."""
        self._solid = on
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, on)
        self.viewport().installEventFilter(self)

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:  # noqa: N802
        if getattr(self, "_solid", False) and obj is self.viewport():
            keep_opaque(obj, e)
        return super().eventFilter(obj, e)

    def paintEvent(self, e) -> None:  # noqa: N802
        if getattr(self, "_solid", False):
            p = QPainter(self.viewport())
            p.fillRect(e.rect(), QColor(theme.BG))
            p.end()
        super().paintEvent(e)

    def updateGeometries(self) -> None:  # noqa: N802 - Qt sets the scroll range here; add the room
        super().updateGeometries()
        m = self.model()
        if not self.bottom_room or m is None or not m.rowCount() or \
                self.verticalScrollMode() != QAbstractItemView.ScrollMode.ScrollPerPixel:
            return
        last = self.visualRect(m.index(m.rowCount() - 1, 0))
        if not last.isValid():
            return
        need = last.bottom() + 1 + self.verticalOffset() + self.bottom_room - self.viewport().height()
        bar = self.verticalScrollBar()
        if need > bar.maximum():
            bar.setRange(0, need)


def blur_image(img: QImage, radius: float) -> QImage:
    """A soft (Gaussian-like) blur of *img*. The edges stay solid: the picture is extended past its border
    before blurring, so nothing fades to transparent there."""
    m = int(radius * 2) + 1
    w, h = img.width(), img.height()
    padded = QImage(w + 2 * m, h + 2 * m, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(padded)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(QRectF(0, 0, padded.width(), padded.height()), img)    # stretched: the edge colours around
    p.drawImage(m, m, img)
    p.end()
    scene = QGraphicsScene()
    item = scene.addPixmap(QPixmap.fromImage(padded))
    fx = QGraphicsBlurEffect()
    fx.setBlurRadius(radius)
    fx.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(fx)
    out = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    scene.render(p, QRectF(0, 0, w, h), QRectF(m, m, w, h))
    p.end()
    return out


class CardView(RoomListView):
    """Grid (wrapping) or one-row shelf of album/playlist/folder/artist/mix cards.

    A shelf only scrolls sideways for sideways input (touchpad swipe, Shift+wheel, the arrow
    buttons); a normal vertical wheel turn always scrolls the page it sits on.

    Cards stretch a little so a whole number of them fills the width: no empty strip at the right when the
    window grows or the queue closes (a shelf with only a few items shows them larger instead).
    """

    GAP = 22            # space between cards
    MAX_GROW = 1.6      # cards grow at most this much over their base size

    opened = Signal(object)           # the ref
    playRequested = Signal(object)    # ref (albums, playlists, mixes, tracks)
    queueRequested = Signal(object)   # ref
    collectRequested = Signal(object)  # ref: add to / remove from My Collection (follow artists)
    linkRequested = Signal(object)    # ref
    artistRequested = Signal(str)     # artist id (clicked the artist name under a card)

    def __init__(self, card: int = 176, shelf: bool = False, tiles: bool = False, details: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.card = card
        self.base_card = card
        self.tiles = tiles
        self.details = details
        self.shelf = shelf
        #: ref -> True/False (in My Collection) or None (no such action); set by the window.
        self.collected: Callable[[Any], bool | None] = lambda ref: None
        self.source = CardModel()
        self.proxy = _CardFilter()
        self.proxy.setSourceModel(self.source)
        self.setModel(self.proxy)
        self.setItemDelegate(CardDelegate(self))
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        if tiles:
            self.setSpacing(0)
        self._set_card(card)
        if shelf:
            self.setFlow(QListView.Flow.LeftToRight)
            self.setWrapping(False)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setFixedHeight(self.gridSize().height() + 6)
        else:
            self.setFlow(QListView.Flow.LeftToRight)
            self.setWrapping(True)
            smooth(self)
        self.clicked.connect(lambda idx: self.opened.emit(idx.data(REF_ROLE)))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        images.get_loader().loaded.connect(self._image_loaded)

    def _image_loaded(self, _url: str) -> None:
        # (a method, not a lambda: Qt drops the connection when the cards are deleted with their page)
        self.viewport().update()

    def _set_card(self, card: int) -> None:
        self.card = card
        if self.tiles:
            self.setGridSize(QSize(card, 70))
        else:
            self.setGridSize(QSize(card + self.GAP, card + (80 if self.details else 66)))
        if self.shelf:
            self.setFixedHeight(self.gridSize().height() + 6)

    def _room(self) -> int:
        """The width the cards share. A grid that scrolls itself always leaves the scroll bar's strip, so
        the bar coming and going never re-sizes the cards (and can't flip back and forth)."""
        w = self.maximumViewportSize().width()          # (what QListView lays the cards out in)
        if self.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded and self.isWrapping():
            w -= self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self.verticalScrollBar())
        return w

    def fill_width(self) -> None:
        """Stretch the cards so a whole number of them fills the width exactly."""
        room = self._room() - 1                         # (QListView keeps a row 1 px short of its width)
        if room <= 0:
            return
        gap = 0 if self.tiles else self.GAP
        slot = self.base_card + gap
        n = max(1, room // slot)
        count = self.proxy.rowCount()
        if (self.shelf or self.tiles) and count:
            n = min(n, count)                 # one row of a few items: fewer, larger cards fill it
        card = room // n - gap
        if not self.tiles:
            card = min(card, int(self.base_card * self.MAX_GROW))
        if card != self.card:
            self._set_card(card)

    def set_items(self, items: list[Any]) -> None:
        self.source.set_items(items)
        self.fill_width()
        if not self.shelf:
            self.updateGeometries()
        if getattr(self, "_auto_fit", False):
            self.fit_height()

    def set_filter(self, text: str) -> None:
        self.proxy.set_needle(text)

    def fit_height(self) -> None:
        """For grids embedded in a scrolling page: as tall as all rows (kept up to date on resize)."""
        self._auto_fit = True
        self.fill_width()
        per_row = max(1, (self._room() - 1) // self.gridSize().width())
        rows = (self.proxy.rowCount() + per_row - 1) // per_row
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(max(1, rows) * self.gridSize().height() + 8)

    def resizeEvent(self, e) -> None:  # noqa: N802
        if e.size().width() != e.oldSize().width():
            self.fill_width()
        super().resizeEvent(e)
        if getattr(self, "_auto_fit", False) and e.size().width() != e.oldSize().width():
            self.fit_height()

    def scroll_by_page(self, direction: int) -> None:
        bar = self.horizontalScrollBar()
        start = getattr(bar, "_glide_target", bar.value()) if getattr(bar, "_glide", None) and \
            bar._glide.state() == QPropertyAnimation.State.Running else bar.value()
        slot = self.gridSize().width()
        per_page = max(1, self.viewport().width() // slot)       # a page of whole cards
        target = round((start + direction * per_page * slot) / slot) * slot
        animate_scroll(bar, target, 420)

    def wheelEvent(self, e) -> None:  # noqa: N802
        if self.shelf or getattr(self, "_auto_fit", False):
            d = e.angleDelta()
            sideways = d.x() if abs(d.x()) > abs(d.y()) else (d.y() if e.modifiers() & Qt.KeyboardModifier.ShiftModifier
                                                               else 0)
            if self.shelf and sideways:
                bar = self.horizontalScrollBar()
                if not e.pixelDelta().isNull():
                    bar.setValue(bar.value() - e.pixelDelta().x())
                else:
                    animate_scroll(bar, bar.value() - sideways / 120 * 140, 220)
                e.accept()
                return
            if forward_wheel(self, e):   # vertical: the page scrolls, never the shelf
                e.accept()
            else:
                e.ignore()
            return
        super().wheelEvent(e)

    # ------------------------------------------------- subtitle artist links
    def _subtitle_rect(self, idx: QModelIndex) -> QRect:
        r = self.visualRect(idx)
        if self.tiles:
            size = r.height() - 6
            x = r.x() + size + 12
            return QRect(x, r.y() + 30, r.right() - x - 12, 18)
        return QRect(r.x(), r.y() + self.card + 28, self.card, 18)

    def _link_under(self, pos: QPoint) -> tuple[QModelIndex, int, str] | None:
        idx = self.indexAt(pos)
        if not idx.isValid():
            return None
        links = card_links(idx.data(REF_ROLE))
        if not links:
            return None
        small = scaled_font(self.font(), 0.92)
        i = link_at(QFontMetrics(small), links, self._subtitle_rect(idx), pos)
        return (idx, i, links[i][0]) if i >= 0 else None

    def hovered_link(self, idx: QModelIndex) -> int:
        h = getattr(self, "_hover_link", None)
        return h[1] if h is not None and h[0] == idx.row() else -1

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        link = self._link_under(e.position().toPoint())
        hover = (link[0].row(), link[1]) if link else None
        if hover != getattr(self, "_hover_link", None):
            self._hover_link = hover
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover_link = None
        self.viewport().update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        if e.button() == Qt.MouseButton.LeftButton:
            link = self._link_under(pos)
            if link is not None:                 # the artist name under the card -> artist page
                self.artistRequested.emit(link[2])
                return
        idx = self.indexAt(pos)
        if idx.isValid() and not self.tiles and e.button() == Qt.MouseButton.LeftButton:
            ref = idx.data(REF_ROLE)
            r = self.visualRect(idx)
            c = QPoint(r.x() + self.card - 30, r.y() + self.card - 30)
            if card_kind(ref) not in ("folder", "artist") and (pos - c).manhattanLength() < 26:
                self.playRequested.emit(ref)
                return
        super().mousePressEvent(e)

    def _menu(self, pos: QPoint) -> None:
        idx = self.indexAt(pos)
        if not idx.isValid():
            return
        ref = idx.data(REF_ROLE)
        kind = card_kind(ref)
        m = QMenu(self)
        m.addAction("Open", lambda: self.opened.emit(ref))
        if kind != "folder":
            m.addAction("Play", lambda: self.playRequested.emit(ref))
            m.addAction("Add to queue", lambda: self.queueRequested.emit(ref))
        state = self.collected(ref)
        if state is not None:
            m.addSeparator()
            if kind == "artist":
                m.addAction("Unfollow" if state else "Follow", lambda: self.collectRequested.emit(ref))
            else:
                m.addAction("Remove from My Collection" if state else "Add to My Collection",
                            lambda: self.collectRequested.emit(ref))
        if kind not in ("folder", "note"):
            m.addAction("Copy link", lambda: self.linkRequested.emit(ref))
        m.exec(self.viewport().mapToGlobal(pos))


class Shelf(QWidget):
    """A titled one-row shelf with scroll arrows (home page, artist page)."""

    def __init__(self, title: str, card: int = 160, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view = CardView(card=card, shelf=True)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        self.title = label(title, "h2")
        head.addWidget(self.title)
        head.addStretch(1)
        left = tool_button("chevron_left", "Scroll left", 18, object_name="round")
        right = tool_button("chevron_right", "Scroll right", 18, object_name="round")
        left.clicked.connect(lambda: self.view.scroll_by_page(-1))
        right.clicked.connect(lambda: self.view.scroll_by_page(1))
        head.addWidget(left)
        head.addWidget(right)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 12, 0, 12)
        lay.setSpacing(10)
        lay.addLayout(head)
        lay.addWidget(self.view)


def _tone(c: QColor, v_lo: float, v_hi: float, s_max: float = 0.6) -> QColor:
    """*c* with its brightness pulled into [v_lo, v_hi] (white text must stay readable on it)."""
    h, s, v, _a = c.getHsvF()
    if h < 0:                                   # grey: no hue
        h, s = 0.0, 0.0
    return QColor.fromHsvF(h, min(s_max, s * 1.05), min(v_hi, max(v_lo, v * 0.85)))


def artwork_colors(img: QImage) -> tuple[QColor, QColor, QColor]:
    """(top, middle, bottom) accents of a cover, for a background in its colours (like TIDAL's player)."""
    small = img.scaled(3, 3, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def row(y: int) -> QColor:
        cs = [QColor(small.pixel(x, y)) for x in range(3)]
        return QColor(sum(c.red() for c in cs) // 3, sum(c.green() for c in cs) // 3, sum(c.blue() for c in cs) // 3)

    return _tone(row(0), 0.30, 0.50), _tone(QColor(small.pixel(1, 1)), 0.24, 0.42, 0.7), _tone(row(2), 0.10, 0.22)


class Backdrop(QWidget):
    """Page background in the cover's colours. Header mode (album/playlist pages): a soft tint fading into
    black under the header. Full mode (the song page): the whole page in the artwork's accents - lighter at
    the top, darker below, a glow behind the cover - cross-fading when the track changes."""

    def __init__(self, parent: QWidget | None = None, full: bool = False) -> None:
        super().__init__(parent)
        self.full = full
        self._color = QColor("#1b1b1b")
        dark = QColor(theme.BG)
        self._colors = (QColor("#1b1b1b"), QColor("#161616"), dark)
        self._from = self._colors
        self._mix = 1.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(700)
        self._fade.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.valueChanged.connect(self._step)
        self._url: str | None = None
        images.get_loader().loaded.connect(self._loaded)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)   # (paints every pixel: see SolidPage)

    def event(self, e: QEvent) -> bool:  # noqa: D102
        handled = super().event(e)
        keep_opaque(self, e)
        return handled

    def _step(self, v) -> None:
        self._mix = float(v)
        self.update()

    def colors(self) -> tuple[QColor, QColor, QColor]:
        """The colours on screen right now (mid-fade too)."""
        t = self._mix

        def mix(a: QColor, b: QColor) -> QColor:
            return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                          round(a.blue() + (b.blue() - a.blue()) * t))

        return tuple(mix(a, b) for a, b in zip(self._from, self._colors))  # type: ignore[return-value]

    def set_image(self, url: str | None) -> None:
        self._url = sized_image(url, 160) if url else None
        self._loaded(self._url)

    def _loaded(self, url: str | None) -> None:
        if not url or url != self._url:
            return
        pm = images.get_loader().get(url, 8, 0)
        if pm is None:
            return
        img: QImage = pm.toImage().scaled(1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation)
        c = QColor(img.pixel(0, 0))
        h, s, v, _a = c.getHsvF()
        self._color = QColor.fromHsvF(max(h, 0.0), min(1.0, s * 1.1), min(0.42, max(0.18, v * 0.6)))
        if self.full:
            self._from = self.colors()
            self._colors = artwork_colors(pm.toImage())
            self._mix = 0.0
            self._fade.stop()
            self._fade.start()
        self.update()

    FADE = 620   # px: the tint fades out under the header, the rest of the page stays black

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        if self.full:
            self._paint_full(p)
            p.end()
            return
        p.fillRect(self.rect(), QColor(theme.BG))
        h = min(self.height(), self.FADE)
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, self._color)
        g.setColorAt(0.55, QColor(self._color.red() // 3, self._color.green() // 3, self._color.blue() // 3))
        g.setColorAt(1.0, QColor(theme.BG))
        p.fillRect(0, 0, self.width(), h, g)
        p.end()

    def _paint_full(self, p: QPainter) -> None:
        """Gradients are slow to fill; once the colours settle, the page is drawn once and then copied (the
        cover's tilt and the player bar repaint small parts of it many times a second)."""
        if self._fade.state() == QVariantAnimation.State.Running:
            self._draw_full(p)
            return
        dpr = self.devicePixelRatioF()
        key = (self.width(), self.height(), dpr, tuple(c.rgb() for c in self._colors))
        if key != getattr(self, "_cache_key", None):
            pm = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
            pm.setDevicePixelRatio(dpr)
            q = QPainter(pm)
            self._draw_full(q)
            q.end()
            self._cache, self._cache_key = pm, key
        p.drawPixmap(0, 0, self._cache)

    def _draw_full(self, p: QPainter) -> None:
        from PySide6.QtGui import QRadialGradient

        top, mid, bottom = self.colors()
        w, h = self.width(), self.height()
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, top)
        g.setColorAt(0.5, QColor((top.red() + bottom.red() * 2) // 3, (top.green() + bottom.green() * 2) // 3,
                                 (top.blue() + bottom.blue() * 2) // 3))
        g.setColorAt(1.0, bottom)
        p.fillRect(self.rect(), g)
        glow = QRadialGradient(w * 0.3, h * 0.5, max(w, h) * 0.55)       # behind the cover
        c = QColor(mid)
        c.setAlpha(120)
        glow.setColorAt(0.0, c)
        c.setAlpha(0)
        glow.setColorAt(1.0, c)
        p.fillRect(self.rect(), glow)
        shade = QLinearGradient(0, h * 0.8, 0, h)                         # settle into the player bar
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(0, 0, 0, 90))
        p.fillRect(self.rect(), shade)
