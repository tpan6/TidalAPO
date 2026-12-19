"""Window chrome: sidebar, top bar, play-queue panel and the player bar."""

from __future__ import annotations

import functools
import time
from typing import Any, Callable

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QIcon, QImage, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from tidalapo.audio.engine import EngineStatus, ExclusiveState, RateVerdict
from tidalapo.player.queue import PlayQueue
from tidalapo.providers.base import AlbumRef, ArtistRef, FolderRef, PlaylistRef, SearchResults, TrackRef

from . import icons, images, theme
from .widgets import (
    REF_ROLE,
    CardModel,
    JumpSlider,
    LinkLine,
    RoomListView,
    _elide,
    blur_image,
    card_image,
    card_kind,
    card_subtitle,
    card_title,
    fmt_time,
    images_sized,
    label,
    link_at,
    paint_links,
    scaled_font,
    smooth,
    tool_button,
)

# ==================================================================== Sidebar
NAV = [
    ("Home", [("home", "Home", "home")]),
    ("Collection", [("mixes", "Mixes & Radio", "mix"), ("playlists", "Playlists", "playlist"),
                    ("albums", "Albums", "album"), ("tracks", "Tracks", "note"), ("artists", "Artists", "artist")]),
    ("Player", [("local", "Local files", "file"), ("eq", "Equalizer", "eq"), ("output", "Output", "output"),
                ("account", "Account", "account")]),
]


def _folder_tile(size: int) -> QPixmap:
    """TIDAL-style dark folder tile (sidebar), at the window's own pixel ratio (drawn without resampling)."""
    return _make_folder_tile(size, icons.screen_dpr())


@functools.lru_cache(maxsize=16)
def _make_folder_tile(size: int, dpr: float) -> QPixmap:
    from PySide6.QtCore import QRectF

    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#242429"))
    p.drawRoundedRect(QRectF(0, 0, size * dpr, size * dpr), 3 * dpr, 3 * dpr)
    glyph = icons.pixmap("folder", "#b8b8b8", size // 2, stroke=1.6, dpr=dpr)
    g = glyph.width()
    p.drawPixmap(QRectF((size * dpr - g) / 2, (size * dpr - g) / 2, g, g), glyph, QRectF(0, 0, g, g))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


class _SideDelegate(QStyledItemDelegate):
    def sizeHint(self, opt: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(200, 52)

    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index: QModelIndex) -> None:
        ref = index.data(REF_ROLE)
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if opt.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            p.setBrush(QColor("#1a1a1a"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r.adjusted(2, 1, -4, -1), 12, 12)
        kind = card_kind(ref)
        url = card_image(ref)
        pm = images.get_loader().get(images_sized(url, 160), 36, 3) if url and kind != "folder" else None
        if pm is None:
            pm = _folder_tile(36) if kind == "folder" else images.placeholder(36, "playlist", 3)
        p.drawPixmap(r.x() + 10, r.y() + 8, pm)
        x = r.x() + 56
        w = r.right() - x - 8
        bold = QFont(opt.font)
        bold.setWeight(QFont.Weight.Medium)
        p.setFont(bold)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(x, r.y() + 7, w, 20), int(Qt.AlignmentFlag.AlignVCenter),
                   _elide(QFontMetrics(bold), card_title(ref), w))
        small = scaled_font(opt.font, 0.86)
        p.setFont(small)
        p.setPen(QColor(theme.NAV_IDLE))
        p.drawText(QRect(x, r.y() + 26, w, 18), int(Qt.AlignmentFlag.AlignVCenter),
                   _elide(QFontMetrics(small), card_subtitle(ref), w))
        p.restore()


class Sidebar(QWidget):
    navigate = Signal(str)
    openRef = Signal(object)      # FolderRef | PlaylistRef
    refreshRequested = Signal()
    newPlaylist = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(224)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 14, 6, 8)
        lay.setSpacing(2)
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(10, 0, 0, 12)
        logo = QLabel()
        self._logo = logo
        self.set_gold(False)
        brand_row.addWidget(logo)
        brand_row.addSpacing(6)
        self._brand = label("TidalAPO", "h3")
        brand_row.addWidget(self._brand)
        brand_row.addStretch(1)
        self._brand_row = brand_row
        lay.addLayout(brand_row)
        self._sections: list[QWidget] = []
        self._texts: dict[str, str] = {}
        self.compact = False
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for section, items in NAV:
            if section != "Home":
                title = label(section, "sectionTitle")
                self._sections.append(title)
                lay.addWidget(title)
            for key, text, icon in items:
                self._texts[key] = text
                b = QPushButton(f"  {text.replace('&', '&&')}")
                b.setObjectName("nav")
                b.setIcon(icons.icon(icon, theme.NAV_IDLE, 18, theme.TEXT))
                b.setIconSize(QSize(18, 18))
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda _c=False, k=key: self.navigate.emit(k))
                self.group.addButton(b)
                self.buttons[key] = b
                lay.addWidget(b)
        head_w = QWidget()
        head = QHBoxLayout(head_w)
        head.setContentsMargins(0, 0, 4, 0)
        head.addWidget(label("All playlists", "sectionTitle"))
        head.addStretch(1)
        new = tool_button("plus", "New playlist", 16, color=theme.NAV_IDLE)
        new.clicked.connect(self.newPlaylist.emit)
        head.addWidget(new)
        refresh = tool_button("refresh", "Sync with TIDAL now", 16, color=theme.NAV_IDLE)
        refresh.clicked.connect(self.refreshRequested.emit)
        head.addWidget(refresh)
        lay.addSpacing(6)
        lay.addWidget(head_w)
        self._head = head_w
        self.model = CardModel()
        self.list = RoomListView()
        self.list.setModel(self.model)
        self.list.setItemDelegate(_SideDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        self.list.clicked.connect(lambda idx: self.openRef.emit(idx.data(REF_ROLE)))
        self.list.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        smooth(self.list)
        self.empty = label("Log in to TIDAL to see your playlists.", "dim", wrap=True)
        self.empty.setContentsMargins(14, 6, 8, 6)
        lay.addWidget(self.empty)
        lay.addWidget(self.list, 1)
        images.get_loader().loaded.connect(lambda _u: self.list.viewport().update())

    def set_gold(self, gold: bool) -> None:
        """The logo's EQ line in gold while a hi-res track plays."""
        lp = icons.logo_pixmap(56, gold)
        lp.setDevicePixelRatio(2.0)
        self._logo.setPixmap(lp)

    def set_library(self, folders: list[FolderRef], playlists: list[PlaylistRef]) -> None:
        self.model.set_items(list(folders) + list(playlists))
        self.empty.setVisible(not (folders or playlists) and not self.compact)

    def set_compact(self, on: bool) -> None:
        """Narrow windows: icons only (names as tooltips); the playlists list is on the Playlists page."""
        if on == self.compact:
            return
        self.compact = on
        self.setFixedWidth(72 if on else 224)
        self._brand.setVisible(not on)
        self._brand_row.setContentsMargins(14 if on else 10, 0, 0, 12)
        for w in self._sections:
            w.setVisible(not on)
        for key, b in self.buttons.items():
            text = self._texts[key]
            b.setText("" if on else f"  {text.replace('&', '&&')}")
            b.setToolTip(text if on else "")
        self._head.setVisible(not on)
        self.list.setVisible(not on)
        self.empty.setVisible(not on and self.model.rowCount() == 0)

    def set_active(self, key: str | None) -> None:
        b = self.buttons.get(key or "")
        if b is not None:
            b.setChecked(True)
        else:
            self.group.setExclusive(False)
            for btn in self.buttons.values():
                btn.setChecked(False)
            self.group.setExclusive(True)


# ======================================================== Search suggestions
SUGGEST_DELAY_MS = 180      # wait this long after the last keystroke before asking TIDAL


def suggestion_rows(query: str, r: SearchResults) -> list[tuple[str, Any]]:
    """("search", query) first, then TIDAL's top hit and a few artists / tracks / albums / playlists."""
    rows: list[tuple[str, Any]] = [("search", query)]
    seen: set[tuple[str, str]] = set()
    picks = (([r.top_hit] if r.top_hit is not None else []) + r.artists[:2] + r.tracks[:4] + r.albums[:2]
             + r.playlists[:2])
    for ref in picks:
        key = (type(ref).__name__, str(getattr(ref, "id", "")))
        if key not in seen:
            seen.add(key)
            rows.append(("ref", ref))
    return rows[:10]


def suggestion_subtitle(ref: Any) -> str:
    kind = {ArtistRef: "Artist", AlbumRef: "Album", PlaylistRef: "Playlist", TrackRef: "Track"}.get(type(ref), "")
    sub = "" if isinstance(ref, ArtistRef) else card_subtitle(ref)
    return f"{kind} · {sub}" if sub and kind else (kind or sub)


class _SuggestModel(QAbstractListModel):
    """Rows: ("header", text) | ("search", query) | ("recent", query) | ("ref", ref)."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[str, Any]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == REF_ROLE:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return card_title(row[1]) if row[0] == "ref" else str(row[1])
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if index.isValid() and self.rows[index.row()][0] == "header":
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def set_rows(self, rows: list[tuple[str, Any]]) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()


class _SuggestDelegate(QStyledItemDelegate):
    HEIGHT = {"header": 32, "search": 44, "recent": 44, "ref": 56}

    def sizeHint(self, opt: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(300, self.HEIGHT[index.data(REF_ROLE)[0]])

    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index: QModelIndex) -> None:
        kind, value = index.data(REF_ROLE)
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if kind != "header" and opt.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.HOVER))
            p.drawRoundedRect(r.adjusted(2, 1, -2, -1), 6, 6)
        semi = QFont(opt.font)
        semi.setWeight(QFont.Weight.DemiBold)
        small = scaled_font(opt.font, 0.9)
        if kind == "header":
            p.setFont(scaled_font(opt.font, 0.82, QFont.Weight.Bold))
            p.setPen(QColor(theme.MUTED))
            p.drawText(r.adjusted(12, 8, -12, 0), int(Qt.AlignmentFlag.AlignVCenter), value.upper())
        elif kind in ("search", "recent"):
            icon = "search" if kind == "search" else "clock"
            p.drawPixmap(r.x() + 14, r.center().y() - 9, icons.pixmap(icon, theme.MUTED, 18))
            x, w = r.x() + 46, r.width() - 46 - (40 if kind == "recent" else 12)
            text = f"Search for “{value}”" if kind == "search" else value
            p.setFont(semi if kind == "search" else opt.font)
            p.setPen(QColor(theme.TEXT))
            p.drawText(QRect(x, r.y(), w, r.height()), int(Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(p.font()), text, w))
            if kind == "recent":
                p.drawPixmap(r.right() - 30, r.center().y() - 8, icons.pixmap("close", theme.MUTED, 16))
        else:
            ref = value
            radius = 20 if isinstance(ref, ArtistRef) else 4
            url = card_image(ref)
            pm = images.get_loader().get(images_sized(url, 160), 40, radius) if url else None
            p.drawPixmap(r.x() + 10, r.y() + 8, pm or images.placeholder(40, card_kind(ref), radius))
            x, w = r.x() + 62, r.width() - 62 - 12
            p.setFont(semi)
            p.setPen(QColor(theme.TEXT))
            p.drawText(QRect(x, r.y() + 9, w, 20), int(Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(semi), card_title(ref), w))
            p.setFont(small)
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRect(x, r.y() + 29, w, 18), int(Qt.AlignmentFlag.AlignVCenter),
                       _elide(QFontMetrics(small), suggestion_subtitle(ref), w))
        p.restore()


class SearchSuggestions(QWidget):
    """The dropdown under the search field: recent searches before you type, then live results.
    It never takes the keyboard focus - the search field keeps it and steers this with Up/Down/Enter/Esc."""

    activated = Signal(object)      # the chosen row: ("search", q) | ("recent", q) | ("ref", ref)
    removeRecent = Signal(str)

    WIDTH = 420
    MAX_HEIGHT = 600

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("searchSuggestions")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._press_x: int | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.model = _SuggestModel()
        self.view = QListView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(_SuggestDelegate(self.view))
        self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.view.setMouseTracking(True)
        self.view.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setStyleSheet("QListView { background: transparent; border: none; }")
        self.view.clicked.connect(self._clicked)
        lay.addWidget(self.view)
        images.get_loader().loaded.connect(lambda _u: self.isVisible() and self.view.viewport().update())
        self.hide()

    def paintEvent(self, e) -> None:  # noqa: N802 - a floating rounded card
        from PySide6.QtCore import QRectF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor("#2c2c2c"))
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.end()

    def set_rows(self, rows: list[tuple[str, Any]]) -> None:
        keep = self.current_row()
        self.model.set_rows(rows)
        if keep is not None and keep[0] != "search" and keep in rows:     # keep the keyboard pick across updates
            self.view.setCurrentIndex(self.model.index(rows.index(keep), 0))
        else:
            self.view.clearSelection()
            self.view.setCurrentIndex(QModelIndex())
        h = sum(_SuggestDelegate.HEIGHT[k] for k, _v in rows) + 16 + 4
        self.setFixedHeight(min(self.MAX_HEIGHT, h))

    def current_row(self) -> tuple[str, Any] | None:
        idx = self.view.currentIndex()
        return idx.data(REF_ROLE) if idx.isValid() and self.view.selectionModel().isSelected(idx) else None

    def move_selection(self, step: int) -> None:
        rows = self.model.rows
        pickable = [i for i, (k, _v) in enumerate(rows) if k != "header"]
        if not pickable:
            return
        cur = self.view.currentIndex().row() if self.current_row() is not None else -1
        pos = pickable.index(cur) + step if cur in pickable else (0 if step > 0 else len(pickable) - 1)
        if 0 <= pos < len(pickable):
            idx = self.model.index(pickable[pos], 0)
            self.view.setCurrentIndex(idx)
            self.view.scrollTo(idx)
        else:                                   # past either end: back to "just the typed text"
            self.view.clearSelection()
            self.view.setCurrentIndex(QModelIndex())

    def _clicked(self, idx: QModelIndex) -> None:
        row = idx.data(REF_ROLE)
        if row[0] == "header":
            return
        if row[0] == "recent" and self._press_x is not None and self._press_x > self.view.visualRect(idx).right() - 40:
            self.removeRecent.emit(row[1])
            return
        self.activated.emit(row)


# ==================================================================== Top bar
class TopBar(QWidget):
    back = Signal()
    forward = Signal()
    search = Signal(str)
    account = Signal()
    suggest = Signal(str)            # the typed text settled: fetch suggestions for it
    chosen = Signal(object)          # an artist / album / playlist / track picked from the suggestions
    forgetSearch = Signal(str)       # remove one recent search

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(24, 12, 20, 6)
        lay.setSpacing(6)
        pill = QWidget()
        pill.setObjectName("navPill")
        pill.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(4, 2, 4, 2)
        pl.setSpacing(0)
        self.back_btn = tool_button("back", "Back (Alt+Left)", 18)
        self.fwd_btn = tool_button("forward", "Forward (Alt+Right)", 18)
        self.back_btn.clicked.connect(self.back.emit)
        self.fwd_btn.clicked.connect(self.forward.emit)
        pl.addWidget(self.back_btn)
        pl.addWidget(self.fwd_btn)
        lay.addWidget(pill)
        lay.addSpacing(16)
        self.busy = label("", "dim")
        lay.addWidget(self.busy)
        lay.addStretch(1)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Search")
        self.edit.setClearButtonEnabled(True)
        self.edit.setFixedWidth(280)
        self.edit.addAction(icons.icon("search", theme.MUTED, 16), QLineEdit.ActionPosition.LeadingPosition)
        self.edit.returnPressed.connect(self._submit)
        self.edit.textChanged.connect(self._edited)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)
        #: recent searches, newest first (set by the window)
        self.recent: Callable[[], list[str]] = lambda: []
        self._popup: SearchSuggestions | None = None
        self._suggest_timer = QTimer(self)
        self._suggest_timer.setSingleShot(True)
        self._suggest_timer.setInterval(SUGGEST_DELAY_MS)
        self._suggest_timer.timeout.connect(self._request_suggestions)
        lay.addSpacing(6)
        self.avatar = QToolButton()
        self.avatar.setFixedSize(36, 36)
        self.avatar.setIconSize(QSize(32, 32))
        self.avatar.setToolTip("Account")
        self.avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.avatar.setIcon(icons.icon("account", "#ffffff", 26))
        self.avatar.clicked.connect(self.account.emit)
        lay.addWidget(self.avatar)

    def set_avatar(self, pm: QPixmap | None) -> None:
        self.avatar.setIcon(QIcon(pm) if pm is not None else icons.icon("account", "#ffffff", 26))

    # ---------------------------------------------------------- suggestions
    def popup(self) -> SearchSuggestions:
        if self._popup is None:
            self._popup = SearchSuggestions(self.window())
            self._popup.activated.connect(self._activate)
            self._popup.removeRecent.connect(self._remove_recent)
            self._popup.view.viewport().installEventFilter(self)
        return self._popup

    def suggestions_visible(self) -> bool:
        return self._popup is not None and self._popup.isVisible()

    def _show_rows(self, rows: list[tuple[str, Any]]) -> None:
        if not rows:
            self.hide_suggestions()
            return
        pop = self.popup()
        pop.set_rows(rows)
        win = self.window()
        right = self.edit.mapTo(win, QPoint(self.edit.width(), 0)).x()
        top = self.edit.mapTo(win, QPoint(0, self.edit.height() + 6)).y()
        width = min(pop.WIDTH, win.width() - 16)
        pop.setFixedHeight(max(60, min(pop.height(), win.height() - top - 12)))   # stay inside the window
        pop.setGeometry(max(8, right - width), top, width, pop.height())
        if not pop.isVisible():
            pop.show()
            QApplication.instance().installEventFilter(self)    # a click anywhere else closes it
        pop.raise_()

    def hide_suggestions(self) -> None:
        self._suggest_timer.stop()
        if self._popup is not None and self._popup.isVisible():
            self._popup.hide()
            QApplication.instance().removeEventFilter(self)

    def _show_recent(self) -> None:
        recent = self.recent()
        self._show_rows([("header", "Recent searches")] + [("recent", q) for q in recent] if recent else [])

    def _request_suggestions(self) -> None:
        q = self.edit.text().strip()
        if q:
            self.suggest.emit(q)

    def _edited(self, text: str) -> None:
        if not self.edit.hasFocus():
            return
        q = text.strip()
        if not q:
            self._suggest_timer.stop()
            self._show_recent()
            return
        old = self._popup.model.rows if self.suggestions_visible() else []
        self._show_rows([("search", q)] + [r for r in old if r[0] == "ref"])   # old results until new ones arrive
        self._suggest_timer.start()

    def show_suggestions(self, query: str, results: SearchResults) -> None:
        """Results for *query* (ignored if the text has changed since or the field lost focus)."""
        if query != self.edit.text().strip() or not self.edit.hasFocus():
            return
        self._show_rows(suggestion_rows(query, results))

    def _activate(self, row: tuple[str, Any]) -> None:
        kind, value = row
        if kind in ("search", "recent"):
            if kind == "recent":
                self.edit.blockSignals(True)
                self.edit.setText(value)
                self.edit.blockSignals(False)
            self._submit(value)
        else:
            self.hide_suggestions()
            self.edit.clearFocus()
            self.chosen.emit(value)

    def _remove_recent(self, query: str) -> None:
        self.forgetSearch.emit(query)
        self._show_recent()

    def _submit(self, query: str | None = None) -> None:
        q = (query if query is not None else self.edit.text()).strip()
        self.hide_suggestions()
        if q:
            self.edit.clearFocus()
            self.search.emit(q)

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        t = e.type()
        if obj is self.edit:
            if t == QEvent.Type.FocusIn:
                if self.edit.text().strip():
                    self._edited(self.edit.text())
                else:
                    self._show_recent()
            elif t == QEvent.Type.FocusOut:
                self.hide_suggestions()
            elif t == QEvent.Type.KeyPress and self.suggestions_visible():
                key = e.key()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    self._popup.move_selection(1 if key == Qt.Key.Key_Down else -1)
                    return True
                if key == Qt.Key.Key_Escape:
                    self.hide_suggestions()
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    row = self._popup.current_row()
                    if row is not None:
                        self._activate(row)
                        return True
            return False
        if self._popup is not None and obj is self._popup.view.viewport():
            if t == QEvent.Type.MouseButtonPress:
                self._popup._press_x = e.position().toPoint().x()
            return False
        if t == QEvent.Type.MouseButtonPress and self.suggestions_visible():
            gp = e.globalPosition().toPoint()
            if not any(w.rect().contains(w.mapFromGlobal(gp)) for w in (self._popup, self.edit)):
                self.hide_suggestions()
        return False

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if self.suggestions_visible():
            self._show_rows(self._popup.model.rows)

    def set_history(self, can_back: bool, can_forward: bool) -> None:
        self.back_btn.setEnabled(can_back)
        self.fwd_btn.setEnabled(can_forward)


# =============================================================== Queue panel
class _QueueModel(QAbstractListModel):
    """Rows: ("header", text, None) | ("track", queue_index, (TrackRef, state))."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[str, Any, Any]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        if role == REF_ROLE:
            return self.rows[index.row()]
        if role == Qt.ItemDataRole.ToolTipRole:
            kind, _i, payload = self.rows[index.row()]
            return payload[0].display if kind == "track" else None
        return None

    def set_rows(self, rows: list[tuple[str, Any, Any]]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


def _queue_artist_rect(r: QRect, state: str) -> QRect:
    """Where a queue row draws its artist line (title above it)."""
    return QRect(r.x() + 64, r.y() + 27, r.width() - 64 - (38 if state == "next" else 12), 18)


class _QueueDelegate(QStyledItemDelegate):
    def sizeHint(self, opt: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        kind = index.data(REF_ROLE)[0]
        return QSize(280, 40 if kind == "header" else 54)

    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index: QModelIndex) -> None:
        kind, qi, payload = index.data(REF_ROLE)
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bold = QFont(opt.font)
        bold.setWeight(QFont.Weight.Bold)
        if kind == "header":
            p.setFont(bold)
            p.setPen(QColor(theme.TEXT))
            p.drawText(r.adjusted(14, 10, -10, 0), int(Qt.AlignmentFlag.AlignVCenter), payload)
            p.restore()
            return
        t, state = payload
        if opt.state & QStyle.StateFlag.State_MouseOver:
            p.setBrush(QColor(theme.HOVER))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r.adjusted(6, 1, -6, -1), 6, 6)
        dim = state == "history"
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        pm = images.get_loader().get(images_sized(t.cover, 160), 40, 4) if t.cover else None
        pm = pm or images.placeholder(40, "note", 4)
        if dim and not hover:
            p.setOpacity(0.45)
        p.drawPixmap(r.x() + 14, r.y() + 7, pm)
        if hover and state != "current":   # play button over the cover: click to play from here
            p.setOpacity(1.0)
            p.setBrush(QColor(0, 0, 0, 140))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRect(r.x() + 14, r.y() + 7, 40, 40), 4, 4)
            p.drawPixmap(r.x() + 25, r.y() + 18, icons.pixmap("play", theme.TEXT, 18))
        x, w = r.x() + 64, r.width() - 64 - (38 if state == "next" else 12)
        semi = QFont(opt.font)
        semi.setWeight(QFont.Weight.DemiBold)
        p.setFont(semi)
        p.setPen(QColor(theme.ACCENT if state == "current" else theme.TEXT))
        p.drawText(QRect(x, r.y() + 8, w, 20), int(Qt.AlignmentFlag.AlignVCenter), _elide(QFontMetrics(semi), t.title, w))
        small = scaled_font(opt.font, 0.9)
        hl = getattr(self.parent(), "hover_link", None)
        paint_links(p, small, t.artist_links(), _queue_artist_rect(r, state), QColor(theme.MUTED),
                    hl[1] if hl and hl[0] == index.row() else -1)
        p.setOpacity(1.0)
        if state == "next":
            x_pm = icons.pixmap("close", theme.MUTED, 16)
            p.drawPixmap(r.right() - 32, r.center().y() - 8, x_pm)
        p.restore()


class QueuePanel(QWidget):
    playIndex = Signal(int)
    removeIndex = Signal(int)
    clearRequested = Signal()
    closeRequested = Signal()
    artistRequested = Signal(str)

    HISTORY_ROWS = 25
    NEXT_ROWS = 400

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queuePanel")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
        self._lay = lay
        self.bottom_room = 0
        lay.setContentsMargins(6, 22, 14, 14)
        head = QHBoxLayout()
        head.setContentsMargins(10, 0, 4, 0)
        head.addWidget(label("Play queue", "h3"))
        head.addStretch(1)
        clear = QPushButton("Clear")
        clear.setStyleSheet(f"background: transparent; color: {theme.MUTED}; padding: 4px 8px;")
        clear.setCursor(Qt.CursorShape.PointingHandCursor)
        clear.clicked.connect(self.clearRequested.emit)
        close = tool_button("close", "Hide the queue", 16, color=theme.MUTED)
        close.clicked.connect(self.closeRequested.emit)
        head.addWidget(clear)
        head.addWidget(close)
        lay.addLayout(head)
        self.model = _QueueModel()
        self.view = QListView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(_QueueDelegate(self.view))
        self.view.setMouseTracking(True)
        self.view.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.view.doubleClicked.connect(self._double)
        self.view.clicked.connect(self._clicked)
        self.view.hover_link = None   # (row, name index) of the artist link under the pointer
        self.view.viewport().installEventFilter(self)
        smooth(self.view)
        self.empty = label("The queue is empty. Double-click a track to play it.", "dim", wrap=True)
        self.empty.setContentsMargins(14, 10, 10, 10)
        lay.addWidget(self.empty)
        lay.addWidget(self.view, 1)
        images.get_loader().loaded.connect(lambda _u: self.view.viewport().update())

    def paintEvent(self, e) -> None:  # noqa: N802 - a floating rounded card, inset from the edges
        from PySide6.QtCore import QRectF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0, 8, -8, -8 - self.bottom_room), 14, 14)
        p.end()

    def set_bottom_room(self, px: int) -> None:
        """The card ends this far above the window's bottom (clear of the floating player bar)."""
        self.bottom_room = px
        self._lay.setContentsMargins(6, 22, 14, 14 + px)
        self.update()

    def refresh(self, q: PlayQueue) -> None:
        rows: list[tuple[str, Any, Any]] = []
        ctx = q.context or "queue"
        if q.index > 0:
            rows.append(("header", None, "History"))
            start = max(0, q.index - self.HISTORY_ROWS)
            rows += [("track", i, (q.items[i], "history")) for i in range(start, q.index)]
        if q.current() is not None:
            rows.append(("header", None, f"Playing from: {ctx}"))
            rows.append(("track", q.index, (q.items[q.index], "current")))
        upcoming = range(q.index + 1, len(q.items))
        if len(upcoming):
            more = len(upcoming) - self.NEXT_ROWS
            rows.append(("header", None, f"Next up from: {ctx}" + (f"  (+{more} more)" if more > 0 else "")))
            rows += [("track", i, (q.items[i], "next")) for i in list(upcoming)[:self.NEXT_ROWS]]
        self.model.set_rows(rows)
        self.empty.setVisible(not rows)

    def _double(self, idx: QModelIndex) -> None:
        kind, qi, _p = idx.data(REF_ROLE)
        if kind == "track":
            self.playIndex.emit(qi)

    def _link_under(self, pos: QPoint) -> tuple[int, int, str] | None:
        """(row, name index, artist id) of the artist link under *pos* (viewport coordinates)."""
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return None
        kind, _qi, payload = idx.data(REF_ROLE)
        if kind != "track":
            return None
        t, state = payload
        links = t.artist_links()
        small = scaled_font(self.view.font(), 0.9)
        i = link_at(QFontMetrics(small), links, _queue_artist_rect(self.view.visualRect(idx), state), pos)
        return (idx.row(), i, links[i][0]) if i >= 0 else None

    def eventFilter(self, obj, e) -> bool:  # noqa: N802 - underline artist names under the pointer
        if obj is self.view.viewport():
            if e.type() == QEvent.Type.MouseButtonPress:
                self._press_pos = e.position().toPoint()
            elif e.type() == QEvent.Type.MouseMove:
                hit = self._link_under(e.position().toPoint())
                hover = hit[:2] if hit else None
                if hover != self.view.hover_link:
                    self.view.hover_link = hover
                    obj.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
                    obj.update()
            elif e.type() == QEvent.Type.Leave and self.view.hover_link is not None:
                self.view.hover_link = None
                obj.update()
        return super().eventFilter(obj, e)

    def _clicked(self, idx: QModelIndex) -> None:
        kind, qi, payload = idx.data(REF_ROLE)
        if kind != "track":
            return
        pos = getattr(self, "_press_pos", None) or self.view.viewport().mapFromGlobal(QCursor.pos())
        rect = self.view.visualRect(idx)
        hit = self._link_under(pos)
        if hit:
            self.artistRequested.emit(hit[2])
        elif payload[1] == "next" and pos.x() > rect.right() - 44:
            self.removeIndex.emit(qi)
        elif payload[1] != "current" and pos.x() < rect.x() + 58:
            self.playIndex.emit(qi)


# ================================================================ Player bar
def is_hires(bit_depth: int | None, sample_rate: int | None) -> bool:
    """Better than CD quality (more than 16 bits or above 48 kHz) - what TIDAL calls MAX."""
    return bool((bit_depth and bit_depth > 16) or (sample_rate and sample_rate > 48000))


class OutputModeToggle(QWidget):
    """Two-part pill in the player bar: PO (phone out, EQ on) | LO (line out, EQ off). One click picks a side."""

    changed = Signal(str)            # "phone" | "line"
    OPTIONS = (("phone", "PO", "Phone out - this device's EQ is on"),
               ("line", "LO", "Line out - EQ off (bit-perfect)"))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = "phone"
        self._hover = -1
        self.setFixedSize(74, 28)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Output mode")
        self._tip()

    def set_mode(self, mode: str) -> None:
        mode = "line" if mode == "line" else "phone"
        if mode != self.mode:
            self.mode = mode
            self._tip()
            self.update()

    def _tip(self) -> None:
        now = next(t for k, _s, t in self.OPTIONS if k == self.mode)
        self.setToolTip(f"{now}.\nClick PO or LO to match your DAC's output (it can't tell the computer).")

    def _index_at(self, x: float) -> int:
        return 0 if x < self.width() / 2 else 1

    def paintEvent(self, e) -> None:  # noqa: N802
        from PySide6.QtCore import QRectF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = r.height() / 2
        p.setPen(QColor("#333333"))
        p.setBrush(QColor("#111111"))
        p.drawRoundedRect(r, radius, radius)
        half = r.width() / 2
        active = 0 if self.mode == "phone" else 1
        seg = QRectF(r.x() + 2 + active * half, r.y() + 2, half - 4, r.height() - 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.ACCENT_BG if active == 0 else "#2a2a2a"))
        p.drawRoundedRect(seg, seg.height() / 2, seg.height() / 2)
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        for i, (_k, short, _t) in enumerate(self.OPTIONS):
            if i == active:
                color = theme.ACCENT if i == 0 else theme.TEXT
            else:
                color = theme.TEXT if i == self._hover else theme.MUTED
            p.setPen(QColor(color))
            p.drawText(QRectF(r.x() + i * half, r.y(), half, r.height()), int(Qt.AlignmentFlag.AlignCenter), short)
        p.end()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        i = self._index_at(e.position().x())
        if i != self._hover:
            self._hover = i
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() != Qt.MouseButton.LeftButton:
            return
        mode = self.OPTIONS[self._index_at(e.position().x())][0]
        if mode != self.mode:
            self.set_mode(mode)
            self.changed.emit(mode)


class PlayerBar(QWidget):
    playPause = Signal()
    nextTrack = Signal()
    prevTrack = Signal()
    shuffleToggled = Signal(bool)
    repeatClicked = Signal()
    seekTo = Signal(float)
    volumeChanged = Signal(int)
    favoriteClicked = Signal()
    queueToggled = Signal(bool)
    nowPlaying = Signal(str)     # tab: "lyrics" | "similar" | "signal"
    outputClicked = Signal()     # quality badge: the Output page
    deviceMenu = Signal()        # headphones button: quick device picker
    eqClicked = Signal()
    artistClicked = Signal(str)  # artist id
    albumClicked = Signal(str)   # album id
    outputModeClicked = Signal(str)   # "phone" | "line" (the PO / LO toggle)
    accentChanged = Signal(bool)      # True: a verified hi-res track plays (gold badge) -> gold accent

    def __init__(self, volume: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Frosted glass over the page: the bar paints every pixel itself (the page under it is drawn into
        # the glass, blurred), so Qt never repaints the page under it for the bar's own updates.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFixedHeight(theme.PLAYER_H)
        self._seeking = False
        self.immersive = False        # on the full-screen song page: transparent, over the page's colours
        self._behind: QWidget | None = None      # what the bar floats over (the window's body)
        self._glass: QPixmap | None = None       # that, blurred (small; scaled up when painted)
        self._glass_src = QRectF()               # the bar's part of it
        self._glass_dirty = True
        self._glass_at = 0.0                     # when it was last taken (time.monotonic)
        self._glass_cost = 0.002                 # s it takes to take it (running average)
        self._glass_timer = QTimer(self)
        self._glass_timer.setSingleShot(True)
        self._glass_timer.setTimerType(Qt.TimerType.PreciseTimer)   # (a coarse one waits ~16 ms on Windows)
        self._glass_timer.timeout.connect(self._grab_glass)
        self._gold: bool = False      # last accent decision (see _badge)
        self._seek_target: tuple[float, float] | None = None   # (seconds, when) of the last seek
        self._duration: float | None = None
        self._track: TrackRef | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 20, 8)
        # left: cover + title / artist / playing from
        left = QHBoxLayout()
        left.setSpacing(12)
        self.cover = QLabel()
        self.cover.setFixedSize(52, 52)
        self.cover.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover.setToolTip("Now playing")
        self.cover.mousePressEvent = lambda _e: self.nowPlaying.emit("")
        self.cover.setPixmap(images.placeholder(52, "note", 3))
        left.addWidget(self.cover)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addStretch(1)
        self.title = LinkLine(14, theme.TEXT, QFont.Weight.DemiBold)     # -> album page
        self.title.clicked.connect(self.albumClicked.emit)
        self.artist = LinkLine(13, theme.MUTED)                          # each name -> artist page
        self.artist.clicked.connect(self.artistClicked.emit)
        for w in (self.title, self.artist):
            w.setMaximumWidth(200)
        self.source = QLabel("")
        self.source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.source.setStyleSheet(f"font-size: 12px; color: {theme.DIM};")
        for w in (self.title, self.artist, self.source):
            texts.addWidget(w)
        texts.addStretch(1)
        left.addLayout(texts)
        self.fav = tool_button("heart", "Add to My Collection", 18)
        self.fav.clicked.connect(self.favoriteClicked.emit)
        left.addWidget(self.fav, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addStretch(1)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(170)                # shrinks in narrow windows (text elides)
        lw.setMaximumWidth(330)
        lw.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay.addWidget(lw)
        # centre: transport + seek (TIDAL keeps the bar short and centred)
        lay.addStretch(1)
        midw = QWidget()
        midw.setMaximumWidth(600)
        midw.setMinimumWidth(260)
        mid = QVBoxLayout(midw)
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(2)
        tr = QHBoxLayout()
        tr.setSpacing(18)
        tr.addStretch(1)
        self.shuffle = tool_button("shuffle", "Shuffle", 18, checkable=True, color=theme.MUTED, active=theme.ACCENT)
        self.prev = tool_button("prev", "Previous", 20)
        self.play = tool_button("play", "Play (Space)", 30)
        self.play.setFixedSize(42, 42)
        self.next = tool_button("next", "Next", 20)
        self.repeat = tool_button("repeat", "Repeat: off", 18, color=theme.MUTED)
        for b in (self.shuffle, self.prev, self.play, self.next, self.repeat):
            tr.addWidget(b)
        tr.addStretch(1)
        mid.addLayout(tr)
        seek = QHBoxLayout()
        seek.setSpacing(10)
        self.pos = label("0:00", "dim")
        self.dur = label("0:00", "dim")
        for t in (self.pos, self.dur):
            t.setMinimumWidth(36)
        self.pos.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider = JumpSlider(Qt.Orientation.Horizontal)       # click anywhere to play from there
        self.slider.setRange(0, 4000)
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider.hover_text = lambda v: fmt_time(self._slider_time(v)) if self._duration else ""
        seek.addWidget(self.pos)
        seek.addWidget(self.slider, 1)
        seek.addWidget(self.dur)
        mid.addLayout(seek)
        lay.addWidget(midw, 3)
        lay.addStretch(1)
        # right: tools
        right = QHBoxLayout()
        right.setSpacing(4)
        self.out_mode = OutputModeToggle()            # PO / LO: phone out (EQ on) or line out (EQ off)
        self.out_mode.changed.connect(self.outputModeClicked.emit)
        right.addWidget(self.out_mode)
        right.addSpacing(8)
        self.lyrics_btn = tool_button("lyrics", "Lyrics", 18, color=theme.MUTED)
        self.queue_btn = tool_button("queue", "Play queue", 18, checkable=True, color=theme.MUTED, active=theme.TEXT)
        self.eq_btn = tool_button("eq", "Equalizer", 18, color=theme.MUTED)
        self.out_btn = tool_button("output", "Output device", 18, color=theme.MUTED)
        self.vol_btn = tool_button("volume", "Volume", 18, color=theme.MUTED)
        self.volume = JumpSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(volume)
        self.volume.setFixedWidth(96)
        self.volume.setToolTip("Software volume. Below 100 % it is an extra processing step; use your DAC's volume "
                               "for bit-exact output.")
        self.badge = label("—", "badge")
        self.badge.setProperty("state", "idle")
        self.badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.badge.mousePressEvent = lambda _e: self.outputClicked.emit()
        for w in (self.lyrics_btn, self.queue_btn, self.eq_btn, self.out_btn, self.vol_btn, self.volume):
            right.addWidget(w)
        right.addSpacing(10)
        right.addWidget(self.badge)
        rw = QWidget()
        rw.setLayout(right)
        lay.addWidget(rw)

        self.play.clicked.connect(self.playPause.emit)
        self.next.clicked.connect(self.nextTrack.emit)
        self.prev.clicked.connect(self.prevTrack.emit)
        self.shuffle.toggled.connect(self.shuffleToggled.emit)
        self.repeat.clicked.connect(self.repeatClicked.emit)
        self.queue_btn.toggled.connect(self.queueToggled.emit)
        self.lyrics_btn.clicked.connect(lambda: self.nowPlaying.emit("lyrics"))
        self.eq_btn.clicked.connect(self.eqClicked.emit)
        self.out_btn.clicked.connect(self.deviceMenu.emit)
        self.vol_btn.clicked.connect(lambda: self.volume.setValue(0 if self.volume.value() else 100))
        self.volume.valueChanged.connect(self._volume)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._seek_released)
        self.slider.sliderMoved.connect(lambda v: self._duration and self.pos.setText(fmt_time(self._slider_time(v))))
        images.get_loader().loaded.connect(lambda _u: (self._cover(), self.refresh_glass(60)))
        self._volume(volume, emit=False)
        # The engine reports the position a few times per second; in between, the bar glides.
        self._pos_base: tuple[float, float] | None = None   # (position, monotonic time) while playing
        self._tick = QTimer(self)
        self._tick.setInterval(33)
        self._tick.timeout.connect(self._glide)

    def _volume(self, v: int, emit: bool = True) -> None:
        self.vol_btn.setIcon(icons.icon("mute" if v == 0 else "volume", theme.MUTED, 18))
        if emit:
            self.volumeChanged.emit(v)

    def _slider_time(self, value: int) -> float:
        return value / self.slider.maximum() * (self._duration or 0.0)

    def _seek_released(self) -> None:
        self._seeking = False
        if self._duration:
            pos = self._slider_time(self.slider.value())
            self._pos_base = (pos, time.monotonic()) if self._pos_base is not None else None
            self._seek_target = (pos, time.monotonic())
            self._show_position(pos)
            self.seekTo.emit(pos)

    def set_track(self, t: TrackRef | None, favorite: bool, context: str = "") -> None:
        self._track = t
        width = 200
        self.title.set_links([(t.album_id, t.title)] if t else [])
        self.artist.set_links(t.artist_links() if t else [])
        self.source.setText(_elide(QFontMetrics(self.source.font()), f"♫ {context}", width)
                            if t and context else "")
        self.source.setVisible(bool(t and context))
        self.title.setToolTip(t.display if t else "")
        self.set_favorite(favorite)
        self._cover()

    def _cover(self) -> None:
        t = self._track
        pm = images.get_loader().get(images_sized(t.cover, 160), 52, 3) if t and t.cover else None
        self.cover.setPixmap(pm or images.placeholder(52, "note", 3))

    # ---------------------------------------------------------------- look
    def event(self, e) -> bool:  # noqa: D102
        handled = super().event(e)
        if e.type() in (QEvent.Type.Polish, QEvent.Type.StyleChange):
            # (the style sheet clears "opaque" whenever it styles the bar; the glass covers every pixel)
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, not getattr(self, "immersive", False))
        return handled

    def set_immersive(self, on: bool) -> None:
        """Full-screen song page: no background of its own (the page's artwork colours run underneath)
        and no small cover (the big one is on the page)."""
        self.immersive = bool(on)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, not on)
        self.cover.setVisible(not on)
        if not on:
            self.refresh_glass()
        self.update()

    # ---------------------------------------------------------------- frosted glass over the page
    GLASS_SCALE = 4     # the page is blurred at a quarter size: cheap, and the blur hides the detail anyway
    GLASS_BLUR = 6.0    # blur radius at that size (~24 px on screen)
    GLASS_REACH = 28    # px of page above the bar that bleed into the glass, like real frosted glass
    GLASS_SHARE = 0.4   # while the page scrolls, the glass follows it every frame of the screen - unless
    #                     taking it (drawing the page strip, ~2 ms) would use more than this share of the time

    def set_behind(self, body: QWidget) -> None:
        """*body*: what the bar floats over. The glass shows it, blurred, and follows it as it scrolls and
        changes."""
        self._behind = body
        for w in (body, *body.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)):
            w.installEventFilter(self)                 # resized / shown / hidden (queue, sidebar, window)
        self.watch(body)

    def watch(self, root: QWidget) -> None:
        """Refresh the glass when anything in *root* scrolls or changes its rows (call for new pages)."""
        areas = root.findChildren(QAbstractScrollArea)
        if isinstance(root, QAbstractScrollArea):
            areas.append(root)
        for a in areas:
            if a.property("glassWatched"):
                continue
            a.setProperty("glassWatched", True)
            for sb in (a.verticalScrollBar(), a.horizontalScrollBar()):
                sb.valueChanged.connect(self._behind_scrolled)
            if isinstance(a, QAbstractItemView) and a.model() is not None:
                m = a.model()
                for sig in (m.modelReset, m.rowsInserted, m.rowsRemoved, m.layoutChanged):
                    sig.connect(self._behind_changed)
            if isinstance(a, QScrollArea) and a.widget() is not None:
                a.widget().installEventFilter(self)    # the page grew or shrank

    def _behind_scrolled(self, *_a) -> None:
        self.refresh_glass(0)

    def _behind_changed(self, *_a) -> None:
        self.refresh_glass(30)

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if e.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move):
            self.refresh_glass(0)
        return super().eventFilter(obj, e)

    def refresh_glass(self, delay: int = 0) -> None:
        """Re-take the glass within *delay* ms (several requests in a row make one)."""
        if getattr(self, "_behind", None) is None or self.immersive:     # (not built / not over a page yet)
            return
        self._glass_dirty = True
        since = time.monotonic() - self._glass_at
        gap = self.glass_gap()
        delay = max(delay, int((gap - since) * 1000) + 1) if since < gap else delay
        t = self._glass_timer
        if t.isActive() and t.remainingTime() <= delay:
            return
        t.start(delay)

    def glass_gap(self) -> float:
        """The shortest time between two glass updates: a frame of the screen, or longer on a slow machine."""
        from .frame_rate import frame_s

        return max(frame_s(), self._glass_cost / self.GLASS_SHARE)

    def _grab_glass(self) -> None:
        """The glass: what the page would show behind the bar, blurred.

        The pages stop at the bar's top edge (so Qt can scroll them cheaply), so under the bar goes what a page
        would show there - a scrolling page's content going on below what's visible - and above it, the strip
        of page that bleeds into the glass's top edge. Where nothing goes on below (side bar, lists), the
        strip just above the bar stands in for it."""
        started = time.perf_counter()
        src = self._behind
        if src is None or self.immersive or not self.isVisible() or self.window().isMinimized():
            return                                     # (taken again when the bar is next painted)
        w, h, reach = self.width(), self.height(), self.GLASS_REACH
        origin = self.geometry().topLeft() - src.geometry().topLeft()   # the bar in *src* (both sit in the root
        top = origin.y()                                                 # widget; self.pos is the time label)
        img = QImage(w, reach + h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(theme.BG))
        for band, y in ((QRect(origin.x(), top - reach, w, reach), 0),           # above the bar
                        (QRect(origin.x(), top - h, w, h), reach)):              # stand-in for under it
            part = band & src.rect()
            if not part.isEmpty():
                src.render(img, QPoint(part.x() - origin.x(), y + part.y() - band.y()), QRegion(part))
        for area in self._going_on(src, top):                                    # pages: what comes next
            vp, content = area.viewport(), area.widget()
            left = vp.mapTo(src, QPoint(0, 0)).x()
            x0, x1 = max(left, origin.x()), min(left + vp.width(), origin.x() + w)
            if x1 <= x0:
                continue
            below = content.mapFrom(vp, QPoint(x0 - left, vp.height()))          # the content just below the view
            band = QRect(below.x(), below.y() - reach, x1 - x0, reach + h)
            col = QRect(x0 - origin.x(), 0, x1 - x0, reach + h)
            p = QPainter(img)
            p.fillRect(col, QColor(theme.BG))                                    # (past the page's end: nothing)
            p.end()
            part = band & content.rect()
            if not part.isEmpty():
                content.render(img, QPoint(col.x() + part.x() - band.x(), part.y() - band.y()), QRegion(part))
        s = self.GLASS_SCALE
        small = img.scaled(max(1, w // s), max(1, (reach + h) // s),
                           Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._glass = QPixmap.fromImage(blur_image(small, self.GLASS_BLUR))
        fx, fy = small.width() / w, small.height() / (reach + h)
        self._glass_src = QRectF(0, reach * fy, w * fx, h * fy)
        self._glass_dirty = False
        self._glass_at = time.monotonic()
        self._glass_cost = 0.8 * self._glass_cost + 0.2 * (time.perf_counter() - started)
        self.update()

    def _going_on(self, src: QWidget, top: int) -> list[QScrollArea]:
        """The scrolling pages that end at the bar (outermost only: not a scroll area inside a page)."""
        found = [a for a in src.findChildren(QScrollArea)
                 if a.isVisible() and a.widget() is not None
                 and abs(a.viewport().mapTo(src, QPoint(0, a.viewport().height())).y() - top) <= 2]
        return [a for a in found if not any(o is not a and o.isAncestorOf(a) for o in found)]

    def paintEvent(self, e) -> None:  # noqa: N802 - frosted glass (or nothing on the full-screen song page)
        if self.immersive:
            return
        from PySide6.QtGui import QLinearGradient

        if self._glass_dirty and not self._glass_timer.isActive():
            self.refresh_glass(0)
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor(theme.BG))
        if self._glass is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(QRectF(r), self._glass, self._glass_src)
        p.fillRect(r, QColor(18, 18, 20, 150))           # frost: keeps the text readable over any page
        sheen = QLinearGradient(0, 0, 0, r.height())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 16))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, sheen)
        p.setPen(QColor(255, 255, 255, 34))              # the glass edge
        p.drawLine(0, 0, r.width(), 0)
        p.end()

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self.refresh_glass(0)
        w = self.width()
        self.volume.setVisible(w >= 1180)          # narrow: the volume button (mute) stays
        self.lyrics_btn.setVisible(w >= 1040)      # (lyrics stay one click away on the song page)

    def set_favorite(self, fav: bool) -> None:
        self.fav.setIcon(icons.icon("heart_filled" if fav else "heart", theme.TEXT if fav else theme.MUTED, 18))
        self.fav.setToolTip("Remove from My Collection" if fav else "Add to My Collection")
        self.fav.setEnabled(bool(self._track and self._track.provider == "tidal"))

    def set_modes(self, shuffle: bool, repeat: str) -> None:
        self.shuffle.blockSignals(True)
        self.shuffle.setChecked(shuffle)
        self.shuffle.blockSignals(False)
        on = repeat != "off"
        self.repeat.setIcon(icons.icon("repeat_one" if repeat == "one" else "repeat",
                                       theme.ACCENT if on else theme.MUTED, 18))
        self.repeat.setToolTip({"off": "Repeat: off", "all": "Repeat: all", "one": "Repeat: this track"}[repeat])

    def show_output_mode(self, mode: str) -> None:
        """PO/LO pill + the device button: headphones in phone out, a speaker in line out."""
        line = mode == "line"
        self.out_mode.set_mode(mode)
        self.out_btn.setIcon(icons.icon("speaker" if line else "output", theme.MUTED, 18))
        self.out_btn.setToolTip("Output device (line out - EQ off)" if line else "Output device")

    def refresh_accent(self) -> None:
        """Re-colour what baked the accent in (after theme.set_accent)."""
        self.shuffle.setIcon(icons.icon("shuffle", theme.MUTED, 18, theme.ACCENT))
        self.out_mode.update()

    def set_queue_visible(self, on: bool) -> None:
        self.queue_btn.blockSignals(True)
        self.queue_btn.setChecked(on)
        self.queue_btn.blockSignals(False)

    def set_eq(self, enabled: bool, name: str | None, reason: str = "") -> None:
        self.eq_btn.setIcon(icons.icon("eq", theme.ACCENT if enabled else theme.MUTED, 18))
        self.eq_btn.setToolTip(f"Equalizer: {name} (on)" if enabled and name
                               else f"Equalizer: off{f' ({reason})' if reason else ''}")

    def update_status(self, st: EngineStatus, resume: tuple[float, float | None] | None = None) -> None:
        """*resume*: (position, duration) of the track remembered from the last run, until it is played."""
        playing = st.loaded and not st.paused
        self.play.setIcon(icons.icon("pause" if playing else "play", "#ffffff", 30))
        self.play.setToolTip("Pause (Space)" if playing else "Play (Space)")
        duration, position = st.duration, st.position
        if resume is not None and not st.loaded:
            position, duration = resume
        self._duration = duration
        self.dur.setText(fmt_time(duration or 0))
        if self._seek_target is not None:      # until the engine reports the seek, keep the handle where it was put
            target, t0 = self._seek_target
            if time.monotonic() - t0 < 1.5 and position is not None and abs(position - target) > 1.0:
                position = target + (time.monotonic() - t0 if playing else 0.0)
            else:
                self._seek_target = None
        if playing and position is not None and st.duration:
            self._pos_base = (position, time.monotonic())
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._pos_base = None
            self._tick.stop()
        self._show_position(position or 0)
        self._badge(st)

    def _show_position(self, pos: float) -> None:
        text = fmt_time(pos)
        if self.pos.text() != text:
            self.pos.setText(text)
        if not self._seeking:
            self.slider.blockSignals(True)
            frac = pos / self._duration if self._duration else 0.0
            self.slider.setValue(int(max(0.0, min(1.0, frac)) * self.slider.maximum()))
            self.slider.blockSignals(False)

    def _glide(self) -> None:
        if self._pos_base is None or not self._duration:
            return
        pos, t0 = self._pos_base
        self._show_position(min(self._duration, pos + (time.monotonic() - t0)))

    def _badge(self, st: EngineStatus) -> None:
        info = st.stream_info
        src = st.source.samplerate or (info.sample_rate if info else None)
        if not st.loaded and st.rate is not RateVerdict.BLOCKED:
            text, state = "Idle", "idle"
        else:
            bits = info.bit_depth if info and info.bit_depth and not info.lossy else None
            rate = f"{src / 1000:g} kHz" if src else "—"
            rate = rate.replace(" kHz", "kHz")
            text = (f"{bits}-bit {rate}" if bits else (f"AAC {rate}" if info and info.lossy else rate))
            if st.rate is RateVerdict.BLOCKED or st.exclusive in (ExclusiveState.FAILED, ExclusiveState.SHARED):
                state = "bad"
                text = "Blocked " + text if st.rate is RateVerdict.BLOCKED else text
            elif (st.rate is RateVerdict.RESAMPLED or st.exclusive is ExclusiveState.NOT_REQUESTED
                  or st.exclusive is ExclusiveState.UNCONFIRMED):
                state = "warn"
            else:                                  # verified bit-perfect path
                state = "hires" if is_hires(bits, src) and not (info and info.lossy) else ""
        if self.badge.text() != text or self.badge.property("state") != state:
            self.badge.setText(text)
            self.badge.setProperty("state", state)
            self.badge.style().unpolish(self.badge)
            self.badge.style().polish(self.badge)
        # Gold accent while the badge is gold. A track that is still opening (rate not verified yet)
        # keeps the current accent, so going from one hi-res track to the next doesn't flash teal.
        if st.loaded and st.rate is RateVerdict.PENDING:
            gold = self._gold
        else:
            gold = state == "hires"
        if gold != self._gold:
            self._gold = gold
            self.accentChanged.emit(gold)
        out = st.output.samplerate
        self.badge.setToolTip(
            f"Source {st.source.describe()}\nOutput {st.output.describe()}\n"
            f"Exclusive: {st.exclusive.value}\nSample-rate check: {st.rate.value}"
            + (f"\nDAC runs at {out / 1000:g} kHz" if out else "") + "\nClick for output details")
