"""Content pages shown in the main area (one per sidebar entry, plus detail pages)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from tidalapo.audio.engine import EngineStatus, ExclusiveState
from tidalapo.providers.base import (
    AlbumRef,
    ArtistPage as ArtistData,
    ArtistRef,
    Lyrics,
    MixRef,
    PlaylistRef,
    Shelf as ShelfData,
    TrackRef,
    sized_image,
)

from . import icons, images, theme
from .widgets import (
    Backdrop,
    CardView,
    FlowLayout,
    LinkLine,
    Shelf,
    TrackTable,
    animate_scroll,
    fmt_total,
    label,
    SolidPage,
    quality_label,
    smooth,
    tool_button,
)

if TYPE_CHECKING:  # pragma: no cover
    from .main_window import MainWindow

MARGINS = (32, 20, 32, 16)
#: Bottom margin of a scrolling page: the player bar floats over the page's end, so the last row can be
#: scrolled clear of it.
END_ROOM = MARGINS[3]          # (pages stop at the player bar: just the margin)
LYRIC_DIM = "#73ffffff"     # translucent white (ARGB): reads well on any artwork colour


class Page(QWidget):
    """Base class. *key* identifies the page in the navigation history."""

    key = ""
    context = ""

    def __init__(self, win: "MainWindow") -> None:
        super().__init__()
        self.win = win
        self.c = win.c
        self._loaded = False

    def on_show(self) -> None:
        if not self._loaded:
            self._loaded = True
            self.load()

    def load(self) -> None:  # fetch data
        pass

    def reload(self) -> None:
        self._loaded = False
        self.on_show()

    def stale_on(self, changes: set[str]) -> bool:
        """Does a change in the TIDAL account (see Controller.collectionChanged) affect this page?"""
        return False

    def tables(self) -> list[TrackTable]:
        return []

    # helpers
    def table(self, **kw: Any) -> TrackTable:
        t = TrackTable(favorites=lambda: self.c.favorite_ids, playlists=self.c.editable_playlists, **kw)
        self.win.wire_table(t, lambda: self.context)
        return t

    def cards(self, **kw: Any) -> CardView:
        v = CardView(**kw)
        self.win.wire_cards(v)
        return v

    def shelf(self, title: str) -> Shelf:
        s = Shelf(title)
        self.win.wire_cards(s.view)
        return s

    def fetch(self, fn: Callable[[], Any], done: Callable[[Any], None], what: str) -> None:
        def safe(result: Any) -> None:
            try:
                done(result)
            except RuntimeError:  # the page was closed meanwhile
                pass
        self.c.fetch(fn, safe, what)


def _scroll(content: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setWidget(content)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    smooth(sa)
    return sa


def _filter_edit(placeholder: str) -> QLineEdit:
    e = QLineEdit()
    e.setObjectName("filter")
    e.setPlaceholderText(placeholder)
    e.setClearButtonEnabled(True)
    e.addAction(icons.icon("search", theme.MUTED, 16), QLineEdit.ActionPosition.LeadingPosition)
    return e


def _shuffle_play(c, table: TrackTable) -> None:
    """Shuffle button: shuffle on, starting from a random song (not always the first one)."""
    import random

    n = len(table.visible_tracks())
    if n:
        c.set_shuffle(True)
        table.play_row(random.randrange(n))


def _play_buttons() -> tuple[QPushButton, QPushButton]:
    play = QPushButton("  Play")
    play.setObjectName("bigPrimary")
    play.setIcon(icons.icon("play", "#101010", 18))
    shuffle = QPushButton("  Shuffle")
    shuffle.setObjectName("bigSecondary")
    shuffle.setIcon(icons.icon("shuffle", "#ffffff", 18))
    for b in (play, shuffle):
        b.setMinimumWidth(156)
        b.setIconSize(QSize(18, 18))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
    return play, shuffle


def _action(icon_name: str, text: str) -> QWidget:
    """TIDAL-style icon-over-label header action (Add / Share / Follow)."""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(6, 0, 6, 0)
    lay.setSpacing(2)
    b = tool_button(icon_name, text, 20)
    t = label(text, "muted")
    t.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    lay.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addWidget(t)
    w.button, w.text = b, t   # type: ignore[attr-defined]
    return w


class _Cover(QLabel):
    """Cover art. With *tilt*, it leans toward the cursor around its centre - the part under the cursor is
    pushed in, with a soft light there - and eases back flat when the cursor leaves."""

    TILT_DEG = 9.0

    def __init__(self, size: int, radius: float = 8.0, kind: str = "album", tilt: bool = True) -> None:
        super().__init__()
        self.size_, self.radius, self.kind, self.url = size, radius, kind, None
        self.setFixedSize(size, size)
        self.setPixmap(images.placeholder(size, kind, radius))
        images.get_loader().loaded.connect(self._maybe)
        self.tilt = tilt
        self._base_radius = radius
        self._rx = self._ry = 0.0          # current angles (degrees)
        self._tx = self._ty = 0.0          # target angles
        self._light: QPointF | None = None
        self._light_a = 0.0                # light strength 0..1 (fades in / out)
        self._hover = False
        self._tick = QTimer(self)
        self._tick.setTimerType(Qt.TimerType.PreciseTimer)   # (a coarse timer on Windows steps at 15.6 ms)
        self._tick.setInterval(7)
        self._tick.timeout.connect(self._step)
        self._clock = QElapsedTimer()
        if tilt:
            self.setMouseTracking(True)

    # How quickly the cover follows (seconds to cover ~63 % of the way): almost at once under the cursor,
    # a softer settle when the cursor leaves.
    FOLLOW, SETTLE, LIGHT = 0.028, 0.11, 0.05

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        super().mouseMoveEvent(e)
        if not self.tilt:
            return
        pos = e.position()
        dx = max(-1.0, min(1.0, (pos.x() - self.width() / 2) / (self.width() / 2)))
        dy = max(-1.0, min(1.0, (pos.y() - self.height() / 2) / (self.height() / 2)))
        self._ty, self._tx = -dx * self.TILT_DEG, -dy * self.TILT_DEG    # (Y +: left edge recedes; X +: top)
        self._light = QPointF(pos)                                       # the light sits under the cursor
        self._hover = True
        self._run()

    def enterEvent(self, e) -> None:  # noqa: N802
        super().enterEvent(e)
        self._hover = self.tilt
        self._run()

    def leaveEvent(self, e) -> None:  # noqa: N802
        super().leaveEvent(e)
        self._hover = False
        self._tx = self._ty = 0.0
        self._run()

    def _run(self) -> None:
        if not self._tick.isActive():
            self._clock.start()
            self._tick.start()
            self._step(first=True)            # react in this very frame, not one tick later
        else:
            self._step()                      # (time-based: stepping between ticks keeps the same speed)

    def _step(self, first: bool = False) -> None:
        import math

        dt = 1 / 60 if first else min(0.05, max(0.001, self._clock.restart() / 1000))
        tau = self.FOLLOW if self._hover else self.SETTLE
        k = 1.0 - math.exp(-dt / tau)
        self._rx += (self._tx - self._rx) * k
        self._ry += (self._ty - self._ry) * k
        self._light_a += ((1.0 if self._hover else 0.0) - self._light_a) * (1.0 - math.exp(-dt / self.LIGHT))
        if not self._hover and abs(self._rx) < 0.02 and abs(self._ry) < 0.02 and self._light_a < 0.01:
            self._rx = self._ry = self._light_a = 0.0
            self._light = None
            self._tick.stop()
        elif self._hover and abs(self._tx - self._rx) < 0.01 and abs(self._ty - self._ry) < 0.01 \
                and self._light_a > 0.995:
            self._rx, self._ry, self._light_a = self._tx, self._ty, 1.0
            self._tick.stop()                 # caught up with a still cursor: no frames until it moves
        self.update()

    def paintEvent(self, e) -> None:  # noqa: N802
        if not (self._rx or self._ry or self._light_a):
            super().paintEvent(e)
            return
        from PySide6.QtGui import QPainterPath, QRadialGradient, QTransform

        pm = self.pixmap()
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        t = QTransform()
        t.translate(w / 2, h / 2)
        t.rotate(self._ry, Qt.Axis.YAxis, 1400)
        t.rotate(self._rx, Qt.Axis.XAxis, 1400)
        press = 1.0 - 0.025 * self._light_a              # pushed in a little
        t.scale(press, press)
        t.translate(-w / 2, -h / 2)
        p.setTransform(t)
        if pm is not None and not pm.isNull():
            p.drawPixmap(QRectF(0, 0, w, h), pm, QRectF(pm.rect()))
        if self._light is not None and self._light_a > 0.01:
            shape = QPainterPath()                            # (filling the shape: cheaper than a clip)
            shape.addRoundedRect(QRectF(0, 0, w, h), self.radius, self.radius)
            glow = QRadialGradient(self._light, max(w, h) * 0.55)
            glow.setColorAt(0.0, QColor(255, 255, 255, int(70 * self._light_a)))
            glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillPath(shape, glow)
        p.end()

    def set_url(self, url: str | None, kind: str | None = None) -> None:
        self.kind = kind or self.kind
        target = 640 if self.size_ > 160 else 320
        if self.kind == "artist":
            target = 750 if self.size_ > 160 else 320
        self.url = sized_image(url, target) if url else None
        self._maybe(self.url)

    def set_size(self, size: int) -> None:
        """Resize (the song page's cover follows the window)."""
        if size == self.size_:
            return
        self.size_ = size
        self.setFixedSize(size, size)
        if self.url:
            self._maybe(self.url)
        else:
            self.setPixmap(images.placeholder(size, self.kind, self.radius))

    def _maybe(self, url: str | None) -> None:
        if url != self.url:
            return
        pm = images.get_loader().get(self.url, self.size_, self.radius) if self.url else None
        self.setPixmap(pm or images.placeholder(self.size_, self.kind, self.radius))


class _ScrollPage(Page):
    """A page whose whole content scrolls (header included), like TIDAL's."""

    def __init__(self, win: "MainWindow", backdrop: bool = False) -> None:
        super().__init__(win)
        self.body = Backdrop() if backdrop else SolidPage()     # (both opaque: see SolidPage)
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(MARGINS[0], MARGINS[1], MARGINS[2], END_ROOM)
        self.lay.setSpacing(14)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = _scroll(self.body)
        outer.addWidget(self.scroll)


# ======================================================================= Home
class HomePage(_ScrollPage):
    key = "home"
    context = "Home"

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.lay.setSpacing(6)
        self.lay.addWidget(label("Home", "h1"))
        self.status = label("Log in to TIDAL (Account) to see your home page.", "muted")
        self.lay.addWidget(self.status)
        self.lay.addStretch(1)
        self._tables: list[TrackTable] = []
        self._shelves: list[QWidget] = []

    def tables(self) -> list[TrackTable]:
        return self._tables

    def stale_on(self, changes: set[str]) -> bool:
        return bool(changes)

    def load(self) -> None:
        if not self.c.is_logged_in:
            self._loaded = False
            return
        if not self._shelves:
            self.status.setText("Loading ...")
        self.fetch(self.c.tidal.home, self._show, "the home page")

    def _show(self, shelves: list[ShelfData]) -> None:
        self.status.setVisible(not shelves)
        self.status.setText("Nothing to show." if not shelves else "")
        for old in self._shelves:          # a reload replaces the previous shelves
            self.lay.removeWidget(old)
            old.deleteLater()
        self._shelves, self._tables = [], []
        for s in shelves:
            if s.kind == "shortcuts":
                v = self.cards(card=360, tiles=True)
                v.set_items(s.items)
                v.fit_height()
                self._add(v)
            elif s.kind == "tracks" and all(isinstance(i, TrackRef) for i in s.items):
                self._add(label(s.title, "h2"))
                t = self.table(show_added=False)
                t.set_tracks(s.items)
                t.fit_height()
                self._tables.append(t)
                self._add(t)
            else:
                shelf = self.shelf(s.title)
                shelf.view.set_items(s.items)
                self._add(shelf)
        self.win.refresh_playing()

    def _add(self, w: QWidget) -> None:
        self._shelves.append(w)
        self.lay.insertWidget(self.lay.count() - 1, w)


# =================================================================== Tracks
class CollectionTracksPage(_ScrollPage):
    key = "tracks"
    context = "My Tracks"

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        head = QHBoxLayout()
        head.addWidget(label("Tracks", "h1"))
        self.count = label("", "muted")
        head.addWidget(self.count, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        refresh = tool_button("refresh", "Reload from TIDAL", 18, object_name="round")
        refresh.clicked.connect(lambda: (self.c.tidal.invalidate_cache(), self.reload()))
        head.addWidget(refresh)
        self.lay.addLayout(head)
        row = QHBoxLayout()
        self.play, self.shuffle = _play_buttons()
        row.addWidget(self.play)
        row.addWidget(self.shuffle)
        row.addStretch(1)
        self.filter = _filter_edit("Filter tracks")
        self.filter.setMaximumWidth(360)
        row.addWidget(self.filter)
        self.lay.addLayout(row)
        self.list = self.table()
        self.list.fit_height()
        self.lay.addWidget(self.list)
        self.lay.addStretch(1)
        self.filter.textChanged.connect(self.list.set_filter)
        self.play.clicked.connect(lambda: self.list.play_row(0))
        self.shuffle.clicked.connect(self._shuffle)

    def _shuffle(self) -> None:
        _shuffle_play(self.c, self.list)

    def tables(self) -> list[TrackTable]:
        return [self.list]

    def stale_on(self, changes: set[str]) -> bool:
        return "tracks" in changes

    def load(self) -> None:
        if not self.c.is_logged_in:
            self._loaded = False
            self.count.setText("Log in to TIDAL to see your tracks.")
            return
        if not self.list.source.rowCount():
            self.count.setText("Loading ...")
        self.fetch(self.c.tidal.favorite_tracks, self._show, "your tracks")

    def _show(self, tracks: list[TrackRef]) -> None:
        self.list.set_tracks(tracks)
        self.count.setText(f"{len(tracks)} tracks")
        self.c._set_favorites({t.id for t in tracks})
        self.win.refresh_playing()


# ============================================================ card grid pages
class CardsPage(Page):
    """Albums / Artists / Mixes / Playlists / a playlist folder."""

    def __init__(self, win: "MainWindow", key: str, title: str, loader: Callable[[], list], what: str,
                 card: int = 180, details: bool = False, empty: str = "Nothing here yet.",
                 stale: Callable[[set[str]], bool] | None = None) -> None:
        super().__init__(win)
        self.key, self.context = key, title
        self._loader, self._what, self._empty = loader, what, empty
        self._stale = stale or (lambda changes: False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(MARGINS[0], MARGINS[1], MARGINS[2], 0)   # the grid runs on under the player bar
        lay.setSpacing(14)
        head = QHBoxLayout()
        head.addWidget(label(title, "h1"))
        self.count = label("", "muted")
        head.addWidget(self.count, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        refresh = tool_button("refresh", "Reload from TIDAL", 18, object_name="round")
        refresh.clicked.connect(lambda: (self.c.tidal.invalidate_cache(), self.reload()))
        head.addWidget(refresh)
        lay.addLayout(head)
        self.filter = _filter_edit(f"Filter {title.lower()}")
        lay.addWidget(self.filter)
        self.grid = self.cards(card=card, details=details)
        self.grid.set_bottom_room(END_ROOM)
        self.grid.set_solid()
        lay.addWidget(self.grid, 1)
        self.filter.textChanged.connect(self.grid.set_filter)

    def stale_on(self, changes: set[str]) -> bool:
        return self._stale(changes)

    def load(self) -> None:
        if not self.c.is_logged_in:
            self._loaded = False
            self.count.setText("Log in to TIDAL first.")
            return
        if not self.grid.source.rowCount():
            self.count.setText("Loading ...")
        self.fetch(self._loader, self._show, self._what)

    def _show(self, items: list) -> None:
        self.grid.set_items(items)
        self.count.setText(f"{len(items)}" if items else self._empty)


# ======================================================= playlist/album/mix
class TrackListPage(_ScrollPage):
    """Header (cover, title, owner, length, actions) + Play/Shuffle + the tracks (+ album extras)."""

    def __init__(self, win: "MainWindow", ref: Any) -> None:
        super().__init__(win, backdrop=True)
        self.ref = ref
        self.key = f"{type(ref).__name__}:{ref.id}"
        self.context = getattr(ref, "title", "")
        kind = {PlaylistRef: "PLAYLIST", AlbumRef: "ALBUM", MixRef: "MIX"}.get(type(ref), "")
        head = QHBoxLayout()
        head.setSpacing(24)
        self.cover = _Cover(196, 8, kind.lower() or "album")
        self.cover.set_url(getattr(ref, "cover", None))
        self.body.set_image(getattr(ref, "cover", None))
        head.addWidget(self.cover)
        info = QVBoxLayout()
        info.addStretch(1)
        info.addWidget(label(kind, "kicker"))
        self.title = label(getattr(ref, "title", ""), "h1", wrap=True)
        info.addWidget(self.title)
        self.owner = QLabel()
        self.owner.setObjectName("muted")
        self.owner.linkActivated.connect(lambda _l: self._open_artist())
        info.addWidget(self.owner)
        self.meta = label("", "muted")
        info.addWidget(self.meta)
        self.desc = label("", "muted", wrap=True)
        self.desc.setMaximumHeight(40)
        info.addWidget(self.desc)
        info.addStretch(1)
        head.addLayout(info, 1)
        self.lay.addLayout(head)
        row = QHBoxLayout()
        self.play, self.shuffle = _play_buttons()
        row.addWidget(self.play)
        row.addWidget(self.shuffle)
        row.addStretch(1)
        self.add_action = _action("heart", "Add")
        self.add_action.button.clicked.connect(self._toggle_collection)
        self.share_action = _action("share", "Share")
        self.share_action.button.clicked.connect(lambda: self.win.copy_link(self.ref))
        row.addWidget(self.add_action)
        row.addWidget(self.share_action)
        row.addSpacing(12)
        self.filter = _filter_edit("Filter on title, artist or album")
        self.filter.setMaximumWidth(320)
        row.addWidget(self.filter)
        self.lay.addLayout(row)
        is_album = isinstance(ref, AlbumRef)
        self.list = self.table(show_added=isinstance(ref, PlaylistRef), show_covers=not is_album,
                               show_album=not is_album, removable=bool(getattr(ref, "editable", False)))
        self.list.removeRequested.connect(lambda t, i: self.c.remove_from_playlist(self.ref, t, i))
        self.list.fit_height()
        self.lay.addWidget(self.list)
        self.more = self.shelf("More albums")
        self.related = self.shelf("Related albums")
        for s in (self.more, self.related):
            s.setVisible(False)
            self.lay.addWidget(s)
        self.lay.addStretch(1)
        self.filter.textChanged.connect(self.list.set_filter)
        self.play.clicked.connect(lambda: self.list.play_row(0))
        self.shuffle.clicked.connect(lambda: _shuffle_play(self.c, self.list))
        self.c.favoritesChanged.connect(self._collection_state)
        self.c.playlistsChanged.connect(self._collection_state)
        self._describe(ref)

    def tables(self) -> list[TrackTable]:
        return [self.list]

    def stale_on(self, changes: set[str]) -> bool:
        return isinstance(self.ref, PlaylistRef) and f"playlist:{self.ref.id}" in changes

    def _collection_state(self) -> None:
        ref = self.ref
        if isinstance(ref, AlbumRef):
            on, show = ref.id in self.c.favorite_album_ids, True
        elif isinstance(ref, PlaylistRef):
            on, show = self.c.in_library(ref), not ref.editable
        else:
            on, show = False, False
        try:
            self.add_action.setVisible(show and ref.provider == "tidal")
            self.add_action.button.setIcon(icons.icon("heart_filled" if on else "heart",
                                                      theme.TEXT if on else "#ffffff", 20))
            self.add_action.text.setText("Added" if on else "Add")
            self.add_action.button.setToolTip("Remove from My Collection" if on else "Add to My Collection")
        except RuntimeError:
            pass

    def _toggle_collection(self) -> None:
        if isinstance(self.ref, AlbumRef):
            self.c.toggle_album_favorite(self.ref)
        elif isinstance(self.ref, PlaylistRef):
            self.c.toggle_playlist_favorite(self.ref)

    def _describe(self, ref: Any, tracks: list[TrackRef] | None = None) -> None:
        self.context = getattr(ref, "title", "") or self.context
        self.title.setText(self.context)
        n = getattr(ref, "num_tracks", None)
        if tracks is not None:
            n = len(tracks)
        duration = getattr(ref, "duration", None) or (sum(t.duration or 0 for t in tracks) if tracks else None)
        parts = []
        if n is not None:
            parts.append(f"{n} TRACK{'S' if n != 1 else ''}")
        if duration:
            parts.append(f"({fmt_total(duration)})")
        if isinstance(ref, AlbumRef):
            if ref.year:
                parts.insert(0, str(ref.year))
            q = quality_label(ref.quality)
            if q:
                parts.append(q)
        self.meta.setText("  ".join(parts))
        if isinstance(ref, AlbumRef):
            self.owner.setText(f'<a href="artist" style="color:{theme.TEXT};text-decoration:none">{ref.artist}</a>'
                               if ref.artist_id else ref.artist)
            self.more.title.setText(f"More albums by {ref.artist}" if ref.artist else "More albums")
        else:
            self.owner.setText(getattr(ref, "owner", "") or getattr(ref, "subtitle", "") or "")
        self.desc.setText((getattr(ref, "description", None) or "").strip())
        self.desc.setVisible(bool(self.desc.text()))
        if getattr(ref, "cover", None):
            self.cover.set_url(ref.cover)
            self.body.set_image(ref.cover)
        self._collection_state()

    def _open_artist(self) -> None:
        if isinstance(self.ref, AlbumRef) and self.ref.artist_id:
            self.win.open_artist_id(self.ref.artist_id)

    def load(self) -> None:
        ref, prov = self.ref, self.c.tidal
        if not self.list.source.rowCount():
            self.meta.setText("Loading ...")
        if isinstance(ref, PlaylistRef):
            fn = lambda: (prov.playlist_tracks(ref.id), prov.playlist_info(ref.id))  # noqa: E731
        elif isinstance(ref, AlbumRef):
            fn = lambda: (prov.album_tracks(ref.id), prov.album_info(ref.id))  # noqa: E731
            self.fetch(lambda: prov.album_extras(ref.id), self._extras, "more albums")
        else:
            fn = lambda: (prov.mix_tracks(ref.id), None)  # noqa: E731
        self.fetch(fn, self._show, "the tracks")

    def _show(self, result: tuple[list[TrackRef], Any]) -> None:
        tracks, info = result
        if info is not None:
            if isinstance(self.ref, PlaylistRef) and isinstance(info, PlaylistRef) and self.ref.editable:
                from dataclasses import replace
                info = replace(info, editable=True)
            self.ref = info
        numbers = list(range(1, len(tracks) + 1)) if isinstance(self.ref, AlbumRef) else None
        self.list.set_tracks(tracks, numbers)
        self._describe(self.ref, tracks)
        self.win.refresh_playing()

    def _extras(self, result: tuple[list[AlbumRef], list[AlbumRef]]) -> None:
        more, related = result
        for shelf, items in ((self.more, more), (self.related, related)):
            shelf.view.set_items(items)
            shelf.setVisible(bool(items))


class AlbumByIdPage(TrackListPage):
    """Album page opened from a track (only the id is known): loads the album first."""

    def __init__(self, win: "MainWindow", album_id: str) -> None:
        super().__init__(win, AlbumRef("tidal", album_id, "Album"))


# ==================================================================== Artist
class ArtistPage(_ScrollPage):
    TOP_ROWS = 5          # popular tracks shown before "View all"

    def _toggle_all(self) -> None:
        """View all / Show less for the popular tracks (Play and Shuffle always use all of them)."""
        self._all_top = not self._all_top
        self.top.fit_height(None if self._all_top else self.TOP_ROWS)
        self.view_all.setText("Show less" if self._all_top else "View all")

    def __init__(self, win: "MainWindow", ref: ArtistRef) -> None:
        super().__init__(win, backdrop=True)
        self.ref = ref
        self.key = f"ArtistRef:{ref.id}"
        self.context = ref.name
        self.lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(28)
        self.cover = _Cover(196, 98, "artist")
        self.cover.set_url(ref.picture, "artist")
        self.body.set_image(ref.picture)
        head.addWidget(self.cover)
        info = QVBoxLayout()
        info.addStretch(1)
        info.addWidget(label("ARTIST", "kicker"))
        self.name = label(ref.name or "Artist", "h1")
        info.addWidget(self.name)
        row = FlowLayout(spacing=10)            # wraps beside the queue in narrow windows
        self.play, self.shuffle = _play_buttons()
        row.addWidget(self.play)
        row.addWidget(self.shuffle)
        self.follow = _action("plus", "Follow")
        self.follow.button.clicked.connect(lambda: self.c.toggle_artist_favorite(self.ref))
        self.share = _action("share", "Share")
        self.share.button.clicked.connect(lambda: self.win.copy_link(self.ref))
        row.addWidget(self.follow)
        row.addWidget(self.share)
        info.addLayout(row)
        info.addStretch(1)
        head.addLayout(info, 1)
        self.lay.addLayout(head)
        top_head = QHBoxLayout()
        top_head.addWidget(label("Popular tracks", "h2"))
        top_head.addStretch(1)
        self.view_all = QPushButton("View all")              # only when there are more than TOP_ROWS
        self.view_all.setObjectName("textLink")
        self.view_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_all.clicked.connect(self._toggle_all)
        self.view_all.hide()
        top_head.addWidget(self.view_all)
        self.lay.addLayout(top_head)
        self.top = self.table(show_added=False)
        self.top.fit_height(self.TOP_ROWS)
        self.lay.addWidget(self.top)
        self._all_top = False
        self.albums = self.shelf("Albums")
        self.singles = self.shelf("EP & Singles")
        self.comps = self.shelf("Compilations")
        self.similar = self.shelf("Fans also like")
        for s in (self.albums, self.singles, self.comps, self.similar):
            self.lay.addWidget(s)
        self.about_title = label("About", "h2")
        self.bio = label("", "muted", wrap=True)
        self.bio.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.bio.setMaximumWidth(900)
        self.lay.addWidget(self.about_title)
        self.lay.addWidget(self.bio)
        self.lay.addStretch(1)
        self.play.clicked.connect(lambda: self.top.play_row(0))
        self.shuffle.clicked.connect(lambda: _shuffle_play(self.c, self.top))
        self.c.favoritesChanged.connect(self._follow_state)
        self._follow_state()

    def tables(self) -> list[TrackTable]:
        return [self.top]

    def _follow_state(self) -> None:
        on = self.ref.id in self.c.favorite_artist_ids
        try:
            self.follow.button.setIcon(icons.icon("check" if on else "plus", "#ffffff", 20))
            self.follow.text.setText("Following" if on else "Follow")
            self.follow.button.setToolTip("Unfollow" if on else "Follow (add to your artists)")
        except RuntimeError:
            pass

    def load(self) -> None:
        self.fetch(lambda: self.c.tidal.artist_page(self.ref.id), self._show, "the artist")

    def _show(self, data: ArtistData | None) -> None:
        if data is None:
            return
        self.ref = data.artist
        self.context = data.artist.name
        self.name.setText(data.artist.name)
        self.cover.set_url(data.artist.picture, "artist")
        self.body.set_image(data.artist.picture)
        self.top.set_tracks(data.top_tracks)
        self.view_all.setVisible(len(data.top_tracks) > self.TOP_ROWS)
        for shelf, items in ((self.albums, data.albums), (self.singles, data.singles),
                             (self.comps, data.compilations), (self.similar, data.similar)):
            shelf.view.set_items(items)
            shelf.setVisible(bool(items))
        self.bio.setText(data.bio)
        self.about_title.setVisible(bool(data.bio))
        self.bio.setVisible(bool(data.bio))
        self._follow_state()
        self.win.refresh_playing()


class ArtistByIdPage(ArtistPage):
    def __init__(self, win: "MainWindow", artist_id: str) -> None:
        super().__init__(win, ArtistRef("tidal", artist_id, ""))


# ==================================================================== Search
class SearchPage(_ScrollPage):
    def __init__(self, win: "MainWindow", query: str) -> None:
        super().__init__(win)
        self.query = query
        self.key = f"search:{query}"
        self.context = f'Search "{query}"'
        self.lay.setSpacing(10)
        self.lay.addWidget(label(f"Results for “{query}”", "h1"))
        self.status = label("Searching ...", "muted")
        self.lay.addWidget(self.status)
        self.tracks_title = label("Tracks", "h2")
        self.lay.addWidget(self.tracks_title)
        self.tracks = self.table(show_added=False)
        self.tracks.fit_height()
        self.lay.addWidget(self.tracks)
        self.artists = self.shelf("Artists")
        self.albums = self.shelf("Albums")
        self.playlists = self.shelf("Playlists")
        for s in (self.artists, self.albums, self.playlists):
            self.lay.addWidget(s)
        self.lay.addStretch(1)

    def tables(self) -> list[TrackTable]:
        return [self.tracks]

    def load(self) -> None:
        self.fetch(lambda: self.c.tidal.search(self.query, limit=25), self._show, "search results")

    def _show(self, res) -> None:
        self.status.setVisible(False)
        self.tracks.set_tracks(res.tracks)
        self.tracks_title.setVisible(bool(res.tracks))
        self.tracks.setVisible(bool(res.tracks))
        for shelf, items in ((self.artists, res.artists), (self.albums, res.albums), (self.playlists, res.playlists)):
            shelf.view.set_items(items)
            shelf.setVisible(bool(items))
        if not (res.tracks or res.artists or res.albums or res.playlists):
            self.status.setText("No results.")
            self.status.setVisible(True)
        self.win.refresh_playing()


# =============================================================== Now playing
class NowPlayingPage(Page):
    key = "now"
    context = "Similar tracks"

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.track: TrackRef | None = None
        self._lyrics_for = self._similar_for = None
        self._lyrics: Lyrics | None = None
        self._line = -1
        self.backdrop = Backdrop(self, full=True)      # the whole page in the artwork's colours
        lay = QHBoxLayout(self)
        lay.setContentsMargins(40, 24, 32, 24)
        lay.setSpacing(40)
        self._lay = lay
        self._lyric_px = 26
        left = QVBoxLayout()
        left.addStretch(1)
        # cover + title + artist as one block: the text lines up with the cover's left edge
        self.card = QWidget()
        card = QVBoxLayout(self.card)
        card.setContentsMargins(0, 0, 0, 0)
        card.setSpacing(4)
        self.cover = _Cover(440, 10, "album")
        card.addWidget(self.cover)
        self.t_title = label("Nothing playing", "h2", wrap=True)   # click: the album
        self.t_title.mousePressEvent = self._title_clicked
        self.t_artist = LinkLine(16, theme.MUTED)                    # click a name: that artist
        self.t_artist.clicked.connect(lambda aid: self.win.open_artist_id(aid))
        card.addSpacing(18)
        card.addWidget(self.t_title)
        card.addWidget(self.t_artist)
        left.addWidget(self.card, 0, Qt.AlignmentFlag.AlignHCenter)
        left.addStretch(1)
        lay.addLayout(left, 5)
        right = QVBoxLayout()
        self.tabs = QTabBar()
        for name in ("Lyrics", "Similar tracks", "Signal path"):
            self.tabs.addTab(name)
        self.tabs.setDrawBase(False)
        self.tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        right.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack = QStackedWidget()
        self.lyrics = QListWidget()
        self.lyrics.setWordWrap(True)
        self.lyrics.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.lyrics.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.lyrics.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lyrics.setSpacing(6)
        smooth(self.lyrics)
        self.similar = self.table(show_added=False)
        self.signal = QWidget()
        form = QFormLayout(self.signal)
        form.setVerticalSpacing(12)
        self.sig: dict[str, QLabel] = {}
        for k in ("Stream", "Decoded", "Output", "Exclusive mode", "Sample-rate check", "Processing", "Device"):
            v = label("-", wrap=True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.sig[k] = v
            form.addRow(label(k, "muted"), v)
        for w in (self.lyrics, self.similar, self.signal):
            self.stack.addWidget(w)
        right.addWidget(self.stack, 1)
        lay.addLayout(right, 6)
        self.tabs.currentChanged.connect(self._tab)
        # minimize (top right): back to the page you were on; Esc does the same
        self.minimize = tool_button("chevron_down", "Minimize (Esc)", 24)
        self.minimize.setParent(self)
        self.minimize.setObjectName("minimizeButton")
        self.minimize.setFixedSize(40, 40)
        self.minimize.setStyleSheet("QToolButton#minimizeButton { background: rgba(255,255,255,0.08); border: none;"
                                    " border-radius: 20px; } QToolButton#minimizeButton:hover {"
                                    " background: rgba(255,255,255,0.18); }")
        self.minimize.clicked.connect(lambda: self.win.close_now_playing())
        # full screen (F11), like TIDAL's expand button next to the chevron
        self.expand = tool_button("expand", "Full screen (F11)", 20)
        self.expand.setParent(self)
        self.expand.setObjectName("minimizeButton")
        self.expand.setFixedSize(40, 40)
        self.expand.setStyleSheet(self.minimize.styleSheet())
        self.expand.clicked.connect(lambda: self.win.toggle_full_screen())

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        # the cover takes what the window allows: big on large screens, smaller on a laptop or half screen
        side = int(max(180, min(760, self.width() * 0.36, self.height() - 230)))
        self.cover.set_size(side)
        self.card.setFixedWidth(side)
        self.t_artist.setMaximumWidth(side)
        # lyrics: bigger on big screens, smaller (and wrapping less) in narrow windows
        px = int(max(18, min(34, self.lyrics.width() / 22))) if self.lyrics.width() > 50 else 26
        if px != self._lyric_px:
            self._lyric_px = px
            if self._lyrics is not None:
                for i in range(self.lyrics.count()):
                    f = self.lyrics.item(i).font()
                    f.setPixelSize(px)
                    self.lyrics.item(i).setFont(f)
        short = self.lyrics.width() < 380                     # tight column: shorter tab names
        for i, (full, brief) in enumerate((("Lyrics", "Lyrics"), ("Similar tracks", "Similar"),
                                           ("Signal path", "Signal"))):
            want = brief if short else full
            if self.tabs.tabText(i) != want:
                self.tabs.setTabText(i, want)
        # too narrow for the tabs and the expand / minimize buttons on one row: tabs go below them
        crowded = self.tabs.mapTo(self, self.tabs.rect().topRight()).x() > self.width() - 120
        top = 64 if crowded else 24
        if self._lay.contentsMargins().top() != top:
            self._lay.setContentsMargins(40, top, 32, 24)
        if self.backdrop.parent() is self:          # (the window may host it to colour the whole window)
            self.backdrop.setGeometry(0, 0, self.width(), self.height())
            self.backdrop.lower()
        self.minimize.move(self.width() - self.minimize.width() - 20, 16)
        self.minimize.raise_()
        self.expand.move(self.minimize.x() - self.expand.width() - 8, 16)
        self.expand.raise_()

    def set_full_screen(self, on: bool) -> None:
        self.expand.setIcon(icons.icon("collapse" if on else "expand", "#ffffff", 20))
        self.expand.setToolTip("Exit full screen (F11)" if on else "Full screen (F11)")

    def tables(self) -> list[TrackTable]:
        return [self.similar]

    def set_track(self, t: TrackRef | None) -> None:
        if t == self.track:
            return
        self.track = t
        self.t_title.setText(t.title if t else "Nothing playing")
        has_album = bool(t and t.album_id and t.provider == "tidal")
        self.t_title.setCursor(Qt.CursorShape.PointingHandCursor if has_album else Qt.CursorShape.ArrowCursor)
        self.t_title.setToolTip(f"Go to album: {t.album}" if has_album and t.album else "")
        self.t_artist.set_links(t.artist_links() if t else [])
        self.cover.set_url(t.cover if t else None, "album")
        self.backdrop.set_image(t.cover if t else None)
        self.context = f"Similar to {t.title}" if t else "Similar tracks"
        if self.isVisible():
            self._tab(self.tabs.currentIndex())

    def _title_clicked(self, e) -> None:
        t = self.track
        if t and t.album_id and t.provider == "tidal" and e.button() == Qt.MouseButton.LeftButton:
            self.win.open_album_id(t.album_id)

    def on_show(self) -> None:
        self._tab(self.tabs.currentIndex())

    def show_tab(self, name: str) -> None:
        idx = {"lyrics": 0, "similar": 1, "signal": 2}.get(name, 0)
        self.tabs.setCurrentIndex(idx)
        self._tab(idx)

    def _tab(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        t = self.track
        if idx == 0 and t is not None and self._lyrics_for != t.id:
            self._lyrics_for = t.id
            self._set_lyrics(None, "Loading lyrics ...")
            if t.provider == "tidal" and self.c.is_logged_in:
                self.fetch(lambda tid=t.id: (tid, self.c.tidal.lyrics(tid)), self._got_lyrics, "the lyrics")
            else:
                self._set_lyrics(None, "No lyrics for local files.")
        if idx == 1 and t is not None and self._similar_for != t.id:
            self._similar_for = t.id
            self.similar.set_tracks([])
            if t.provider == "tidal" and self.c.is_logged_in:
                self.fetch(lambda tid=t.id: self.c.tidal.track_radio(tid), self._got_similar, "similar tracks")

    def _got_lyrics(self, result: tuple[str, Lyrics | None]) -> None:
        tid, ly = result
        if self.track is None or tid != self.track.id:
            return
        self._set_lyrics(ly, "No lyrics available for this track." if ly is None or not (ly.text or ly.lines) else "")

    def _set_lyrics(self, ly: Lyrics | None, note: str) -> None:
        self._lyrics, self._line = ly, -1
        self.lyrics.clear()
        big = QFont(self.font())
        big.setPixelSize(self._lyric_px if ly else 16)
        big.setWeight(QFont.Weight.Bold if ly else QFont.Weight.Normal)
        lines = [text for _t, text in ly.lines] if ly and ly.lines else (ly.text.splitlines() if ly and ly.text else [note])
        for text in lines:
            it = QListWidgetItem(text or " ")
            it.setFont(big)
            it.setForeground(QColor(theme.TEXT if not (ly and ly.lines) else LYRIC_DIM))
            self.lyrics.addItem(it)

    def _got_similar(self, tracks: list[TrackRef]) -> None:
        self.similar.set_tracks(tracks)
        self.win.refresh_playing()

    def update_status(self, st: EngineStatus) -> None:
        ly = self._lyrics
        if ly and ly.lines and st.position is not None and self.isVisible() and self.stack.currentIndex() == 0:
            pos = st.position + 0.25
            idx = -1
            for k, (t, _text) in enumerate(ly.lines):
                if t <= pos:
                    idx = k
                else:
                    break
            if idx != self._line:
                if 0 <= self._line < self.lyrics.count():
                    self.lyrics.item(self._line).setForeground(QColor(LYRIC_DIM))
                self._line = idx
                if idx >= 0:
                    it = self.lyrics.item(idx)
                    it.setForeground(QColor(theme.TEXT))
                    rect = self.lyrics.visualItemRect(it)
                    bar = self.lyrics.verticalScrollBar()
                    animate_scroll(bar, bar.value() + rect.center().y() - self.lyrics.viewport().height() // 3,
                                   450)
        self._signal(st)

    def _signal(self, st: EngineStatus) -> None:
        info = st.stream_info
        self.sig["Stream"].setText(f"{info.describe()} [{info.origin}{', ' + info.delivery if info.delivery else ''}]"
                                   if info else "-")
        self.sig["Decoded"].setText(st.source.describe())
        self.sig["Output"].setText(st.output.describe() + (f"  via {st.current_ao}" if st.current_ao else ""))
        ex = {ExclusiveState.CONFIRMED: "CONFIRMED by WASAPI", ExclusiveState.NOT_REQUESTED: "not requested (shared mode)",
              ExclusiveState.REQUESTED: "requested", ExclusiveState.UNCONFIRMED: "requested, not confirmed",
              ExclusiveState.SHARED: "FAILED - shared mode", ExclusiveState.FAILED: "FAILED"}[st.exclusive]
        self.sig["Exclusive mode"].setText(ex + (f"\n{st.negotiation}" if st.negotiation else ""))
        self.sig["Sample-rate check"].setText(st.rate.value.upper())
        self.sig["Processing"].setText(st.processing_summary)
        self.sig["Device"].setText(st.device_state.value.upper() + (f" - {st.error}" if st.error else ""))


# ============================================================ player settings
class _SettingsPage(Page):
    def __init__(self, win: "MainWindow", title: str, subtitle: str, content: QWidget) -> None:
        super().__init__(win)
        body = SolidPage()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(MARGINS[0], MARGINS[1], MARGINS[2], END_ROOM)
        lay.setSpacing(12)
        lay.addWidget(label(title, "h1"))
        if subtitle:
            lay.addWidget(label(subtitle, "muted", wrap=True))
        lay.addWidget(content)
        lay.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sa = _scroll(body)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)   # narrow window: scroll, never clip
        outer.addWidget(sa)
        self._loaded = True


class EqualizerPage(_SettingsPage):
    key = "eq"

    def __init__(self, win: "MainWindow") -> None:
        from .eq_editors import EqualizerView, SystemEqBox

        win.eq_view = EqualizerView(win.c, win.eq_panel, win.device_label)
        win.system_eq_box = SystemEqBox(win.c)       # the same EQ for every other app (Equalizer APO)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(win.eq_view)
        lay.addWidget(win.system_eq_box)
        super().__init__(win, "Equalizer", "Applied inside TidalAPO in 64-bit float, after decoding and before the "
                         "DAC - in exclusive mode Windows bypasses Equalizer APO, so the EQ is applied exactly once. "
                         "Every output device keeps its own EQ.", box)


class OutputPage(_SettingsPage):
    key = "output"

    def __init__(self, win: "MainWindow") -> None:
        from .loudness_box import LoudnessBox

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.tabs = QTabBar()                       # Device | Loudness (like the Equalizer page's modes)
        for text in ("Device", "Loudness"):
            self.tabs.addTab(text)
        self.tabs.setDrawBase(False)
        self.tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack = QStackedWidget()
        self.stack.addWidget(win.output_panel)
        win.loudness_box = LoudnessBox(win.c)
        self.stack.addWidget(win.loudness_box)
        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)
        lay.addWidget(self.stack)
        super().__init__(win, "Output", "Choose your DAC. In WASAPI exclusive mode the DAC switches to each "
                         "track's sample rate; the status below shows what was requested and what WASAPI confirmed.",
                         box)


class LocalFilesPage(_SettingsPage):
    key = "local"
    context = "Local files"

    def __init__(self, win: "MainWindow") -> None:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        win.add_files_btn = QPushButton("Add files...")
        win.add_folder_btn = QPushButton("Add folder...")
        win.tones_btn = QPushButton("Create test tones (44.1-192 kHz)...")
        for b in (win.add_files_btn, win.add_folder_btn, win.tones_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        super().__init__(win, "Local files", "Play files from your PC to test exclusive output, rate switching "
                         "and the EQ without TIDAL. The test tones use a different pitch per sample rate so every "
                         "rate change is audible. Files are added to the play queue.", box)


class AccountPage(_SettingsPage):
    key = "account"

    def __init__(self, win: "MainWindow") -> None:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(18)
        win.avatar_preview = QLabel()
        win.avatar_preview.setFixedSize(88, 88)
        top.addWidget(win.avatar_preview)
        who = QVBoxLayout()
        win.account = label("TIDAL: not logged in", "h3", wrap=True)
        who.addWidget(win.account)
        pic = QHBoxLayout()
        win.avatar_btn = QPushButton("Choose profile picture...")
        win.avatar_reset_btn = QPushButton("Use default")
        pic.addWidget(win.avatar_btn)
        pic.addWidget(win.avatar_reset_btn)
        pic.addStretch(1)
        who.addLayout(pic)
        top.addLayout(who, 1)
        lay.addLayout(top)
        warn = label("Unofficial TIDAL integration (tidalapi): uses TIDAL's private API, not endorsed by TIDAL, "
                     "may break at any time. Your password is only ever typed into TIDAL's own web page; tokens "
                     "are kept in the Windows Credential Manager. TidalAPO checks TIDAL for changes to your "
                     "playlists and collection every 2 minutes and whenever you return to the window; edits made "
                     "here (hearts, follows, Add to playlist, Remove from this playlist) go straight to your TIDAL "
                     "account.", "muted", wrap=True)
        lay.addWidget(warn)
        row = QHBoxLayout()
        win.pkce_btn = QPushButton("Log in for Hi-Res (PKCE)")
        win.pkce_btn.setObjectName("primary")
        win.pkce_btn.setToolTip("Browser login; you paste the redirect address back. Needed for FLAC and 24-bit streams.")
        win.login_btn = QPushButton("Log in (browser)")
        win.login_btn.setToolTip("Device-code login in your browser. Such sessions have been observed to receive "
                                 "lossy AAC only - use 'Log in for Hi-Res (PKCE)' for FLAC and Hi-Res.")
        win.logout_btn = QPushButton("Log out")
        for b in (win.pkce_btn, win.login_btn, win.logout_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        q = QHBoxLayout()
        q.addWidget(label("Streaming quality:", "muted"))
        win.quality = QComboBox()
        win.quality.addItems(["HI_RES_LOSSLESS", "LOSSLESS", "HIGH", "LOW"])
        win.quality.setCurrentText(win.c.settings.tidal_quality)
        q.addWidget(win.quality)
        q.addStretch(1)
        lay.addLayout(q)
        row2 = QHBoxLayout()
        win.refresh_btn = QPushButton("Sync with TIDAL now")
        win.refresh_btn.setToolTip("Ask TIDAL again for your playlists, favorites and home page.")
        win.diag_btn = QPushButton("Diagnostics...")
        row2.addWidget(win.refresh_btn)
        row2.addWidget(win.diag_btn)
        row2.addStretch(1)
        lay.addLayout(row2)
        from .eq_editors import Switch

        start = QHBoxLayout()                       # start with Windows (macOS: at login)
        start.setSpacing(10)
        win.autostart_switch = Switch()
        start.addWidget(win.autostart_switch)
        start.addWidget(label("Start TidalAPO when I sign in (minimized)"))
        start.addStretch(1)
        lay.addSpacing(6)
        lay.addLayout(start)
        win.autostart_note = label("", "muted", wrap=True)
        lay.addWidget(win.autostart_note)
        super().__init__(win, "Account", "", box)
