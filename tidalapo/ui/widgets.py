"""Reusable views: the track table, card grids/shelves, smooth scrolling and small helpers."""

from __future__ import annotations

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
    QPropertyAnimation,
    QRect,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QMenu,
    QScrollBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolButton,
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


def images_sized(url: str, size: int) -> str:
    return sized_image(url, size) or url


# ----------------------------------------------------------------- motion

def animate_scroll(bar: QScrollBar, target: int, duration: int = 260) -> None:
    """Glide a scroll bar to *target* (ease-out)."""
    anim: QPropertyAnimation | None = getattr(bar, "_glide", None)
    if anim is None:
        anim = QPropertyAnimation(bar, b"value", bar)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        bar._glide = anim  # type: ignore[attr-defined]
    target = max(bar.minimum(), min(bar.maximum(), int(target)))
    anim.stop()
    anim.setDuration(duration)
    anim.setStartValue(bar.value())
    anim.setEndValue(target)
    anim.start()
    bar._glide_target = target  # type: ignore[attr-defined]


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
            col = index.column()
            if col == COL_NUM:
                return str(self.numbers[index.row()] if self.numbers else index.row() + 1)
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
        t: TrackRef = index.data(TRACK_ROLE)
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
        font = QFont(opt.font)
        fm = QFontMetrics(font)
        if col == COL_TITLE:
            x = r.x() + 6
            if self.view.show_covers:
                pm = images.get_loader().get(images_sized(t.cover, 160), COVER, 2) if t.cover else None
                if pm is None:
                    pm = images.placeholder(COVER, "note", 2)
                p.drawPixmap(x, r.y() + (r.height() - COVER) // 2, pm)
                x += COVER + 12
            bold = QFont(font)
            bold.setWeight(QFont.Weight.Medium)
            p.setFont(bold)
            p.setPen(white)
            bfm = QFontMetrics(bold)
            avail = r.right() - x - (26 if t.explicit else 6)
            text = _elide(bfm, t.title, avail)
            p.drawText(QRect(x, r.y(), avail, r.height()), int(Qt.AlignmentFlag.AlignVCenter), text)
            if t.explicit:
                ex = x + bfm.horizontalAdvance(text) + 8
                box = QRect(ex, r.center().y() - 8, 16, 16)
                p.setPen(QColor(theme.MUTED))
                p.drawRoundedRect(box, 3, 3)
                p.setFont(scaled_font(font, 0.75, QFont.Weight.Bold))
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
        else:
            text = index.data(Qt.ItemDataRole.DisplayRole) or ""
            p.setPen(muted)
            if col == COL_ARTIST and t.available:
                p.setPen(QColor(theme.TEXT))
            elif col == COL_ALBUM and t.available:
                p.setPen(QColor("#d9d9d9"))
            p.setFont(font)
            p.drawText(r.adjusted(10, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                       _elide(fm, text, r.width() - 16))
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
        self.doubleClicked.connect(self._double_clicked)
        self.clicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: self._menu(self.indexAt(pos), pos))
        smooth(self)
        images.get_loader().loaded.connect(lambda _url: self.viewport().update())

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
    def _fit(self) -> None:
        w = self.viewport().width()
        fixed = {COL_NUM: 52, COL_ADDED: 120, COL_TIME: 64, COL_MORE: 36, COL_ADD: 36, COL_FAV: 44}
        for c, width in fixed.items():
            self.setColumnWidth(c, width)
        used = sum(width for c, width in fixed.items() if not self.isColumnHidden(c))
        rest = max(300, w - used)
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

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        row = self.rowAt(pos.y())
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
        col = self.columnAt(pos.x())
        clickable = row >= 0 and col in (COL_NUM, COL_MORE, COL_ADD, COL_FAV, COL_ARTIST, COL_ALBUM)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self.hover_row = -1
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
        elif col == COL_ARTIST and t.artist_id:
            self.artistRequested.emit(t.artist_id)
        elif col == COL_ALBUM and t.album_id:
            self.albumRequested.emit(t.album_id)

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
            if t.artist_id:
                m.addAction("Go to artist", lambda: self.artistRequested.emit(t.artist_id))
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


def card_detail(ref: Any) -> str:
    if isinstance(ref, PlaylistRef) and ref.num_tracks is not None:
        return f"{ref.num_tracks} TRACKS"
    if isinstance(ref, FolderRef):
        return f"{ref.num_items} PLAYLISTS"
    return ""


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
        bold = QFont(opt.font)
        bold.setWeight(QFont.Weight.DemiBold)
        small = scaled_font(opt.font, 0.92)
        if self.view.tiles:
            path = QPainterPath()
            path.addRoundedRect(r.adjusted(0, 0, -6, -6), 6, 6)
            p.fillPath(path, QColor(theme.HOVER if hover else "#141414"))
            size = r.height() - 6
            pm = self._image(ref, kind, size, 6)
            p.drawPixmap(r.x(), r.y(), pm)
            x = r.x() + size + 12
            w = r.right() - x - 12
            p.setFont(bold)
            p.setPen(QColor(theme.TEXT))
            p.drawText(QRect(x, r.y() + 10, w, 20), int(Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(bold), card_title(ref), w))
            p.setFont(small)
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRect(x, r.y() + 30, w, 18), int(Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(small), card_subtitle(ref), w))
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
        p.setFont(bold)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(r.x(), r.y() + size + 8, size, 20), int(align | Qt.AlignmentFlag.AlignVCenter),
                   _elide(QFontMetrics(bold), card_title(ref), size))
        detail = card_detail(ref) if self.view.details else ""
        sub = card_subtitle(ref) if kind != "artist" and not (kind == "folder" and detail) else ""
        p.setFont(small)
        p.setPen(QColor(theme.MUTED))
        if sub:
            p.drawText(QRect(r.x(), r.y() + size + 28, size, 18), int(align | Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(small), sub, size))
        if detail:
            tiny = scaled_font(small, 0.85)
            tiny.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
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


class CardView(QListView):
    """Grid (wrapping) or one-row shelf of album/playlist/folder/artist/mix cards.

    A shelf only scrolls sideways for sideways input (touchpad swipe, Shift+wheel, the arrow
    buttons); a normal vertical wheel turn always scrolls the page it sits on.
    """

    opened = Signal(object)           # the ref
    playRequested = Signal(object)    # ref (albums, playlists, mixes, tracks)
    queueRequested = Signal(object)   # ref
    collectRequested = Signal(object)  # ref: add to / remove from My Collection (follow artists)
    linkRequested = Signal(object)    # ref

    def __init__(self, card: int = 176, shelf: bool = False, tiles: bool = False, details: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.card = card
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
            self.setGridSize(QSize(card, 70))
            self.setSpacing(0)
        else:
            self.setGridSize(QSize(card + 22, card + (80 if details else 66)))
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
        images.get_loader().loaded.connect(lambda _url: self.viewport().update())

    def set_items(self, items: list[Any]) -> None:
        self.source.set_items(items)
        if not self.shelf:
            self.updateGeometries()
        if getattr(self, "_auto_fit", False):
            self.fit_height()

    def set_filter(self, text: str) -> None:
        self.proxy.set_needle(text)

    def fit_height(self) -> None:
        """For grids embedded in a scrolling page: as tall as all rows (kept up to date on resize)."""
        self._auto_fit = True
        per_row = max(1, (self.viewport().width() or self.width()) // self.gridSize().width())
        rows = (self.proxy.rowCount() + per_row - 1) // per_row
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(max(1, rows) * self.gridSize().height() + 8)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if getattr(self, "_auto_fit", False) and e.size().width() != e.oldSize().width():
            self.fit_height()

    def scroll_by_page(self, direction: int) -> None:
        bar = self.horizontalScrollBar()
        start = getattr(bar, "_glide_target", bar.value()) if getattr(bar, "_glide", None) and \
            bar._glide.state() == QPropertyAnimation.State.Running else bar.value()
        animate_scroll(bar, start + direction * max(200, self.viewport().width() - self.card), 420)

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

    def mousePressEvent(self, e) -> None:  # noqa: N802
        idx = self.indexAt(e.position().toPoint())
        if idx.isValid() and not self.tiles and e.button() == Qt.MouseButton.LeftButton:
            ref = idx.data(REF_ROLE)
            r = self.visualRect(idx)
            c = QPoint(r.x() + self.card - 30, r.y() + self.card - 30)
            if card_kind(ref) not in ("folder", "artist") and (e.position().toPoint() - c).manhattanLength() < 26:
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


class Backdrop(QWidget):
    """Page header background: a soft gradient tinted with the cover's average colour (like TIDAL's
    blurred header), fading into the page background."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor("#1b1b1b")
        self._url: str | None = None
        images.get_loader().loaded.connect(self._loaded)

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
        self._color = QColor.fromHsvF(h, min(1.0, s * 1.1), min(0.42, max(0.18, v * 0.6)))
        self.update()

    FADE = 620   # px: the tint fades out under the header, the rest of the page stays black

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG))
        h = min(self.height(), self.FADE)
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, self._color)
        g.setColorAt(0.55, QColor(self._color.red() // 3, self._color.green() // 3, self._color.blue() // 3))
        g.setColorAt(1.0, QColor(theme.BG))
        p.fillRect(0, 0, self.width(), h, g)
        p.end()
