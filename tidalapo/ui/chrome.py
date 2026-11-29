"""Window chrome: sidebar, top bar, play-queue panel and the player bar."""

from __future__ import annotations

from typing import Any

import time

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QSlider,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from tidalapo.audio.engine import EngineStatus, ExclusiveState, RateVerdict
from tidalapo.player.queue import PlayQueue
from tidalapo.providers.base import FolderRef, PlaylistRef, TrackRef

from . import icons, images, theme
from .widgets import (
    REF_ROLE,
    CardModel,
    _elide,
    card_image,
    card_kind,
    card_subtitle,
    card_title,
    fmt_time,
    images_sized,
    label,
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
    """TIDAL-style dark folder tile (sidebar)."""
    from PySide6.QtCore import QRectF

    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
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
        lp = icons.logo_pixmap(56)
        lp.setDevicePixelRatio(2.0)
        logo.setPixmap(lp)
        brand_row.addWidget(logo)
        brand_row.addSpacing(6)
        brand_row.addWidget(label("TidalAPO", "h3"))
        brand_row.addStretch(1)
        lay.addLayout(brand_row)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for section, items in NAV:
            if section != "Home":
                lay.addWidget(label(section, "sectionTitle"))
            for key, text, icon in items:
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
        head = QHBoxLayout()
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
        lay.addLayout(head)
        self.model = CardModel()
        self.list = QListView()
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

    def set_library(self, folders: list[FolderRef], playlists: list[PlaylistRef]) -> None:
        self.model.set_items(list(folders) + list(playlists))
        self.empty.setVisible(not (folders or playlists))

    def set_active(self, key: str | None) -> None:
        b = self.buttons.get(key or "")
        if b is not None:
            b.setChecked(True)
        else:
            self.group.setExclusive(False)
            for btn in self.buttons.values():
                btn.setChecked(False)
            self.group.setExclusive(True)


# ==================================================================== Top bar
class TopBar(QWidget):
    back = Signal()
    forward = Signal()
    search = Signal(str)
    account = Signal()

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
        self.edit.returnPressed.connect(lambda: self.edit.text().strip() and self.search.emit(self.edit.text().strip()))
        lay.addWidget(self.edit)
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
        p.setFont(small)
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRect(x, r.y() + 27, w, 18), int(Qt.AlignmentFlag.AlignVCenter), _elide(QFontMetrics(small), t.artist, w))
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

    HISTORY_ROWS = 25
    NEXT_ROWS = 400

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queuePanel")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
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
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0, 8, -8, -8), 14, 14)
        p.end()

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

    def _clicked(self, idx: QModelIndex) -> None:
        kind, qi, payload = idx.data(REF_ROLE)
        if kind != "track":
            return
        pos = self.view.viewport().mapFromGlobal(QCursor.pos())
        rect = self.view.visualRect(idx)
        if payload[1] == "next" and pos.x() > rect.right() - 44:
            self.removeIndex.emit(qi)
        elif payload[1] != "current" and pos.x() < rect.x() + 58:
            self.playIndex.emit(qi)


# ================================================================ Player bar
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

    def __init__(self, volume: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(88)
        self._seeking = False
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
        self.title = QLabel("")
        self.title.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.artist = QLabel("")
        self.artist.setStyleSheet(f"font-size: 13px; color: {theme.MUTED};")
        self.source = QLabel("")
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
        lw.setFixedWidth(330)
        lay.addWidget(lw)
        # centre: transport + seek (TIDAL keeps the bar short and centred)
        lay.addStretch(1)
        midw = QWidget()
        midw.setMaximumWidth(600)
        midw.setMinimumWidth(360)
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
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 4000)
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        seek.addWidget(self.pos)
        seek.addWidget(self.slider, 1)
        seek.addWidget(self.dur)
        mid.addLayout(seek)
        lay.addWidget(midw, 3)
        lay.addStretch(1)
        # right: tools
        right = QHBoxLayout()
        right.setSpacing(4)
        self.lyrics_btn = tool_button("lyrics", "Lyrics", 18, color=theme.MUTED)
        self.queue_btn = tool_button("queue", "Play queue", 18, checkable=True, color=theme.MUTED, active=theme.TEXT)
        self.eq_btn = tool_button("eq", "Equalizer", 18, color=theme.MUTED)
        self.out_btn = tool_button("output", "Output device", 18, color=theme.MUTED)
        self.vol_btn = tool_button("volume", "Volume", 18, color=theme.MUTED)
        self.volume = QSlider(Qt.Orientation.Horizontal)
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
        images.get_loader().loaded.connect(lambda _u: self._cover())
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

    def _seek_released(self) -> None:
        self._seeking = False
        if self._duration:
            pos = self.slider.value() / self.slider.maximum() * self._duration
            self._pos_base = (pos, time.monotonic()) if self._pos_base is not None else None
            self.seekTo.emit(pos)

    def set_track(self, t: TrackRef | None, favorite: bool, context: str = "") -> None:
        self._track = t
        width = 200
        self.title.setText(_elide(QFontMetrics(self.title.font()), t.title, width) if t else "")
        self.artist.setText(_elide(QFontMetrics(self.artist.font()), t.artist, width) if t else "")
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

    def set_queue_visible(self, on: bool) -> None:
        self.queue_btn.blockSignals(True)
        self.queue_btn.setChecked(on)
        self.queue_btn.blockSignals(False)

    def set_eq(self, enabled: bool, name: str | None) -> None:
        self.eq_btn.setIcon(icons.icon("eq", theme.ACCENT if enabled else theme.MUTED, 18))
        self.eq_btn.setToolTip(f"Equalizer: {name} (on)" if enabled and name else "Equalizer: off")

    def update_status(self, st: EngineStatus) -> None:
        playing = st.loaded and not st.paused
        self.play.setIcon(icons.icon("pause" if playing else "play", "#ffffff", 30))
        self.play.setToolTip("Pause (Space)" if playing else "Play (Space)")
        self._duration = st.duration
        self.dur.setText(fmt_time(st.duration or 0))
        if playing and st.position is not None and st.duration:
            self._pos_base = (st.position, time.monotonic())
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._pos_base = None
            self._tick.stop()
        self._show_position(st.position or 0)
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
            else:
                state = ""
        if self.badge.text() != text or self.badge.property("state") != state:
            self.badge.setText(text)
            self.badge.setProperty("state", state)
            self.badge.style().unpolish(self.badge)
            self.badge.style().polish(self.badge)
        out = st.output.samplerate
        self.badge.setToolTip(
            f"Source {st.source.describe()}\nOutput {st.output.describe()}\n"
            f"Exclusive: {st.exclusive.value}\nSample-rate check: {st.rate.value}"
            + (f"\nDAC runs at {out / 1000:g} kHz" if out else "") + "\nClick for output details")
