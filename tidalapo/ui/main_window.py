"""Main window: sidebar + pages + play queue + player bar."""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QImage, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from tidalapo import __version__
from tidalapo.audio.engine import EngineStatus
from tidalapo.eq import ApoImportError
from tidalapo.paths import data_dir, default_apo_config_dir
from tidalapo.providers.base import (
    AlbumRef,
    ArtistRef,
    AuthState,
    FolderRef,
    LoginChallenge,
    MixRef,
    PlaylistRef,
    TrackRef,
)
from tidalapo.tools.signals import write_rate_set

from . import icons, images, theme
from .chrome import PlayerBar, QueuePanel, Sidebar, TopBar
from .controller import Controller
from .eq_panel import EqPanel
from .output_panel import OutputPanel, TextDialog, format_device_caps
from .pages import (
    AccountPage,
    AlbumByIdPage,
    ArtistByIdPage,
    ArtistPage,
    CardsPage,
    CollectionTracksPage,
    EqualizerPage,
    HomePage,
    LocalFilesPage,
    NowPlayingPage,
    OutputPage,
    Page,
    SearchPage,
    TrackListPage,
)
from .widgets import CardView, TrackTable, fmt_time

__all__ = ["MainWindow", "fmt_time"]


class DeviceLoginDialog(QDialog):
    def __init__(self, challenge: LoginChallenge, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TIDAL login (browser)")
        url = QLabel(f'<a href="{challenge.url}" style="color:{theme.ACCENT}">{challenge.url}</a>')
        url.setOpenExternalLinks(True)
        url.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        info = QLabel(challenge.instructions)
        info.setWordWrap(True)
        code = QLabel(f"Code: <b>{challenge.user_code or '-'}</b>   (expires in {challenge.expires_in or 0:.0f} s)")
        open_btn = QPushButton("Open in browser")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(challenge.url)))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        for w in (info, url, code, QLabel("Waiting for approval... this dialog closes automatically."), open_btn, buttons):
            lay.addWidget(w)


class PkceDialog(QDialog):
    def __init__(self, challenge: LoginChallenge, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TIDAL login for Hi-Res (PKCE)")
        self.resize(640, 260)
        info = QLabel(challenge.instructions)
        info.setWordWrap(True)
        open_btn = QPushButton("Open TIDAL login in browser")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(challenge.url)))
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("https://tidal.com/android/login/auth?code=...")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(info)
        lay.addWidget(open_btn)
        lay.addWidget(QLabel("Address of the page you were redirected to:"))
        lay.addWidget(self.edit)
        lay.addWidget(buttons)


SIDEBAR_KEYS = {"home", "mixes", "playlists", "albums", "tracks", "artists", "local", "eq", "output", "account"}


def _flatten(library: tuple[list, list]) -> list:
    folders, playlists = library
    return [*folders, *playlists]


def _playlists_changed(changes: set[str]) -> bool:
    return "library" in changes or any(c.startswith("playlist:") for c in changes)


class MainWindow(QMainWindow):
    MAX_CACHED_PAGES = 16

    def __init__(self, controller: Controller) -> None:
        super().__init__()
        self.c = controller
        app = QApplication.instance()
        if app is not None and not app.styleSheet():
            app.setStyleSheet(theme.STYLE)
        self.setWindowTitle(f"TidalAPO {__version__}")
        self.setWindowIcon(icons.app_icon())
        self.resize(1520, 960)
        self._login_dialog: DeviceLoginDialog | None = None
        self._avatar_url: str | None = None
        self.output_panel = OutputPanel(controller.ao)
        self.eq_panel = EqPanel()

        # chrome
        self.sidebar = Sidebar()
        self.topbar = TopBar()
        self.search_edit = self.topbar.edit
        self.queue_panel = QueuePanel()
        self.player = PlayerBar(int(controller.settings.volume))
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        self.banner.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._banner_source: str | None = None   # "status" | "message" | None
        self._banner_title: str | None = None    # track playing when a message banner appeared
        self.toast = QLabel(self)
        self.toast.setStyleSheet(f"background:{theme.ELEVATED}; color:{theme.TEXT}; border-radius:8px; "
                                 f"padding:9px 16px; border: 1px solid {theme.BORDER};")
        self.toast.setVisible(False)
        self._toast_fx = QGraphicsOpacityEffect(self.toast)
        self.toast.setGraphicsEffect(self._toast_fx)
        self._toast_anim = QPropertyAnimation(self._toast_fx, b"opacity", self)
        self._toast_anim.setDuration(220)
        self._toast_anim.finished.connect(self._toast_faded)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(lambda: self._fade_toast(False))

        # pages
        self.stack = QStackedWidget()
        self.pages: dict[str, Page] = {}
        self._lru: list[str] = []
        self._history: list[tuple[str, Callable[[], Page]]] = []
        self._hpos = -1
        self.now_page = NowPlayingPage(self)
        self.account_page = AccountPage(self)      # creates login_btn, pkce_btn, logout_btn, account, quality...
        self.local_page = LocalFilesPage(self)     # creates add_files_btn, add_folder_btn, tones_btn
        self.eq_page = EqualizerPage(self)
        self.output_page = OutputPage(self)
        self._persistent = {"now": self.now_page, "account": self.account_page, "local": self.local_page,
                            "eq": self.eq_page, "output": self.output_page}
        for key, page in self._persistent.items():
            page.key = key
            self.pages[key] = page
            self.stack.addWidget(page)

        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.topbar)
        cl.addWidget(self.banner)
        cl.addWidget(self.stack, 1)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.sidebar)
        body.addWidget(center, 1)
        body.addWidget(self.queue_panel)
        root = QWidget()
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addLayout(body, 1)
        rl.addWidget(self.player)
        self.setCentralWidget(root)

        self._shortcut(QKeySequence(Qt.Key.Key_Space), self._space)
        self._shortcut(QKeySequence("Ctrl+F"), lambda: (self.search_edit.setFocus(), self.search_edit.selectAll()))
        self._shortcut(QKeySequence("Alt+Left"), self.back)
        self._shortcut(QKeySequence("Alt+Right"), self.forward)
        self._shortcut(QKeySequence("Ctrl+Right"), self._unless_typing(lambda: self.c.next(),
                                                                       lambda e: e.cursorWordForward(False)))
        self._shortcut(QKeySequence("Ctrl+Left"), self._unless_typing(self.c.previous,
                                                                      lambda e: e.cursorWordBackward(False)))

        self._connect()
        self.output_panel.set_requested(controller.settings.exclusive, controller.settings.allow_resampling)
        self.output_panel.set_devices(controller.devices or controller.engine.devices(), controller.settings.device)
        self.eq_panel.set_presets(controller.presets.names(), controller.preset.name if controller.preset else None)
        enabled = controller.settings.eq_enabled and controller.preset is not None
        self.eq_panel.set_preset(controller.preset, enabled)
        self.player.set_eq(enabled, controller.preset.name if controller.preset else None)
        self.player.set_modes(controller.queue.shuffled, controller.queue.repeat_mode)
        self._set_queue_visible(controller.settings.queue_visible, animate=False)
        self.sidebar.set_library(*controller.library)
        self._refresh_avatar()
        self._on_status(controller.last_status)
        self._on_auth(controller.tidal.auth_state().value, controller.tidal.account_summary())
        self._on_queue()
        self.go("home")
        QTimer.singleShot(0, controller.restore_tidal)

    def _unless_typing(self, fn: Callable[[], Any], in_text: Callable[[QLineEdit], Any]) -> Callable[[], None]:
        """Run *fn*, except while a text box has focus: there the key keeps its usual meaning (*in_text*)."""
        def run() -> None:
            w = self.focusWidget()
            if isinstance(w, QLineEdit):
                in_text(w)
            else:
                fn()
        return run

    def _shortcut(self, seq: QKeySequence, fn: Callable[[], Any]) -> None:
        a = QAction(self)
        a.setShortcut(seq)
        a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        a.triggered.connect(fn)
        self.addAction(a)

    # ---------------------------------------------------------------- wiring
    def _connect(self) -> None:
        c = self.c
        c.statusChanged.connect(self._on_status)
        c.devicesChanged.connect(lambda d: self.output_panel.set_devices(d, c.settings.device))
        c.queueChanged.connect(self._on_queue)
        c.currentChanged.connect(lambda _i: self._on_queue())
        c.message.connect(self._on_message)
        c.authChanged.connect(self._on_auth)
        c.loginChallenge.connect(self._on_challenge)
        c.eqChanged.connect(self._on_eq)
        c.presetsChanged.connect(lambda names: self.eq_panel.set_presets(names, c.preset.name if c.preset else None))
        c.deviceCapsReady.connect(lambda devs: TextDialog("Device capabilities", format_device_caps(devs), self).exec())
        c.busy.connect(lambda on, text: self.topbar.busy.setText(text if on else ""))
        c.favoritesChanged.connect(self._on_favorites)
        c.libraryChanged.connect(lambda lib: self.sidebar.set_library(*lib))
        c.modesChanged.connect(self.player.set_modes)
        c.collectionChanged.connect(self._on_collection_changed)
        images.get_loader().loaded.connect(lambda url: url == self._avatar_url and self._refresh_avatar())

        self.sidebar.navigate.connect(self.go)
        self.sidebar.openRef.connect(self.open)
        self.sidebar.refreshRequested.connect(lambda: c.sync(force=True))
        self.sidebar.newPlaylist.connect(self._new_playlist)
        self.topbar.back.connect(self.back)
        self.topbar.forward.connect(self.forward)
        self.topbar.search.connect(self.show_search)
        self.topbar.account.connect(lambda: self.go("account"))

        p = self.player
        p.playPause.connect(c.toggle_play)
        p.nextTrack.connect(lambda: c.next())
        p.prevTrack.connect(c.previous)
        p.shuffleToggled.connect(c.set_shuffle)
        p.repeatClicked.connect(c.cycle_repeat)
        p.seekTo.connect(c.seek)
        p.volumeChanged.connect(lambda v: c.set_volume(float(v)))
        p.favoriteClicked.connect(lambda: c.toggle_favorite(c.queue.current()))
        p.queueToggled.connect(self._set_queue_visible)
        p.nowPlaying.connect(self._now_playing)
        p.outputClicked.connect(lambda: self.go("output"))
        p.deviceMenu.connect(self._device_menu)
        p.eqClicked.connect(lambda: self.go("eq"))
        c.deviceEqChanged.connect(lambda: self.player.set_eq(self.c.eq_state().enabled and self.c.eq_label() != "off",
                                                             self.c.eq_label()))

        q = self.queue_panel
        q.playIndex.connect(c.play_index)
        q.removeIndex.connect(c.remove_index)
        q.clearRequested.connect(c.clear_queue)
        q.closeRequested.connect(lambda: self._set_queue_visible(False))

        self.login_btn.clicked.connect(c.login_device)
        self.pkce_btn.clicked.connect(self._pkce_login)
        self.logout_btn.clicked.connect(c.logout)
        self.quality.currentTextChanged.connect(c.set_tidal_quality)
        self.refresh_btn.clicked.connect(self._reload_library)
        self.diag_btn.clicked.connect(self._show_diagnostics)
        self.avatar_btn.clicked.connect(self._choose_avatar)
        self.avatar_reset_btn.clicked.connect(self._reset_avatar)
        self.add_files_btn.clicked.connect(self._add_files)
        self.add_folder_btn.clicked.connect(self._add_folder)
        self.tones_btn.clicked.connect(self._make_tones)

        self.output_panel.deviceSelected.connect(lambda name: c.set_output(device=name))
        self.output_panel.exclusiveToggled.connect(lambda v: c.set_output(exclusive=v))
        self.output_panel.resamplingToggled.connect(lambda v: c.set_output(allow_resampling=v))
        self.output_panel.probeRequested.connect(c.probe_devices)

        self.eq_panel.presetSelected.connect(c.select_preset)
        self.eq_panel.importRequested.connect(self._import_preset)
        self.eq_panel.saveRequested.connect(self._save_preset)
        self.eq_panel.deleteRequested.connect(self._delete_preset)
        self.eq_panel.bypassToggled.connect(lambda bypass: c.set_eq_enabled(not bypass))
        self.eq_panel.preampChanged.connect(c.set_preamp)
        self.eq_panel.filterToggled.connect(c.set_filter_enabled)

    def wire_table(self, table: TrackTable, context: Callable[[], str]) -> None:
        table.playRequested.connect(lambda tracks, i: self.c.play_tracks(tracks, i, context()))
        table.queueRequested.connect(self.c.queue_tracks)
        table.favoriteToggled.connect(self.c.toggle_favorite)
        table.albumRequested.connect(self.open_album_id)
        table.artistRequested.connect(self.open_artist_id)
        table.addToPlaylist.connect(self._add_to_playlist)
        table.radioRequested.connect(self.c.play_track_radio)
        table.linkRequested.connect(self.copy_link)

    def wire_cards(self, view: CardView) -> None:
        view.opened.connect(self.open)
        view.playRequested.connect(self.c.play_ref)
        view.queueRequested.connect(self.c.queue_ref)
        view.collected = self._collected
        view.collectRequested.connect(self._toggle_collected)
        view.linkRequested.connect(self.copy_link)

    def _collected(self, ref: Any) -> bool | None:
        if getattr(ref, "provider", "") != "tidal" or not self.c.is_logged_in:
            return None
        if isinstance(ref, AlbumRef):
            return ref.id in self.c.favorite_album_ids
        if isinstance(ref, ArtistRef):
            return ref.id in self.c.favorite_artist_ids
        if isinstance(ref, PlaylistRef) and not ref.editable:
            return self.c.in_library(ref)
        return None

    def _toggle_collected(self, ref: Any) -> None:
        if isinstance(ref, AlbumRef):
            self.c.toggle_album_favorite(ref)
        elif isinstance(ref, ArtistRef):
            self.c.toggle_artist_favorite(ref)
        elif isinstance(ref, PlaylistRef):
            self.c.toggle_playlist_favorite(ref)

    def _add_to_playlist(self, tracks: list[TrackRef], playlist: PlaylistRef | None) -> None:
        if playlist is None:
            title, ok = QInputDialog.getText(self, "New playlist", "Name of the new TIDAL playlist:")
            if not ok or not title.strip():
                return
            self.c.add_to_playlist(tracks, None, title.strip())
        else:
            self.c.add_to_playlist(tracks, playlist)

    def _new_playlist(self) -> None:
        if not self.c.is_logged_in:
            self._on_message("warning", "Log in to TIDAL (Account) first.")
            return
        title, ok = QInputDialog.getText(self, "New playlist", "Name of the new TIDAL playlist:")
        if ok and title.strip():
            self.c.create_playlist(title.strip())

    def copy_link(self, ref: Any) -> None:
        url = self.c.share_url(ref)
        if url:
            QApplication.clipboard().setText(url)
            self._show_toast("Link copied to the clipboard")

    def _on_collection_changed(self, changes: set[str]) -> None:
        """Something changed in the TIDAL account (here or in another app): refresh what shows it."""
        current = self.current_page()
        for page in list(self.pages.values()):
            if page.stale_on(changes):
                if page is current:
                    page.reload()
                else:
                    page._loaded = False

    def changeEvent(self, e) -> None:  # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.c.sync()          # back in the window: pick up edits made in the TIDAL app (throttled)

    # ------------------------------------------------------------ navigation
    def current_page(self) -> Page | None:
        w = self.stack.currentWidget()
        return w if isinstance(w, Page) else None

    def navigate(self, key: str, factory: Callable[[], Page], record: bool = True) -> Page:
        page = self.pages.get(key)
        if page is None:
            page = factory()
            page.key = key
            self.pages[key] = page
            self.stack.addWidget(page)
        if key in self._lru:
            self._lru.remove(key)
        if key not in self._persistent:
            self._lru.append(key)
        if record:
            self._history = self._history[:self._hpos + 1]
            if not self._history or self._history[-1][0] != key:
                self._history.append((key, factory))
            self._hpos = len(self._history) - 1
        changed = self.stack.currentWidget() is not page
        self.stack.setCurrentWidget(page)
        if changed:
            self._fade_in(page)
        self.sidebar.set_active(key if key in SIDEBAR_KEYS else None)
        page.on_show()
        self.topbar.set_history(self._hpos > 0, self._hpos < len(self._history) - 1)
        self._evict()
        self.refresh_playing()
        return page

    def _fade_in(self, page: QWidget) -> None:
        """Short fade when switching pages (the effect is removed afterwards - it costs while active)."""
        fx = QGraphicsOpacityEffect(page)
        fx.setOpacity(0.0)
        page.setGraphicsEffect(fx)
        anim = QPropertyAnimation(fx, b"opacity", page)
        anim.setDuration(170)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def done() -> None:
            try:
                if page.graphicsEffect() is fx:
                    page.setGraphicsEffect(None)
            except RuntimeError:
                pass
        anim.finished.connect(done)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _evict(self) -> None:
        while len(self._lru) > self.MAX_CACHED_PAGES:
            key = self._lru.pop(0)
            page = self.pages.pop(key, None)
            if page is not None and page is not self.stack.currentWidget():
                self.stack.removeWidget(page)
                page.deleteLater()

    def back(self) -> None:
        if self._hpos > 0:
            self._hpos -= 1
            key, factory = self._history[self._hpos]
            self.navigate(key, factory, record=False)

    def forward(self) -> None:
        if self._hpos < len(self._history) - 1:
            self._hpos += 1
            key, factory = self._history[self._hpos]
            self.navigate(key, factory, record=False)

    def go(self, key: str) -> Page:
        tidal = self.c.tidal
        factories: dict[str, Callable[[], Page]] = {
            "home": lambda: HomePage(self),
            "tracks": lambda: CollectionTracksPage(self),
            "albums": lambda: CardsPage(self, "albums", "Albums", tidal.favorite_albums, "your albums",
                                        stale=lambda ch: "albums" in ch),
            "artists": lambda: CardsPage(self, "artists", "Artists", tidal.favorite_artists, "your artists",
                                         stale=lambda ch: "artists" in ch),
            "mixes": lambda: CardsPage(self, "mixes", "Mixes & Radio", tidal.favorite_mixes, "your mixes",
                                       empty="No saved mixes yet.", stale=lambda ch: "mixes" in ch),
            "playlists": lambda: CardsPage(self, "playlists", "Playlists", lambda: _flatten(tidal.library_root()),
                                           "your playlists", details=True, stale=_playlists_changed),
        }
        if key in self._persistent:
            return self.navigate(key, lambda k=key: self._persistent[k])
        return self.navigate(key, factories.get(key, factories["home"]))

    def open(self, ref: Any) -> None:
        if isinstance(ref, FolderRef):
            self.navigate(f"FolderRef:{ref.id}", lambda: CardsPage(
                self, f"FolderRef:{ref.id}", ref.title, lambda: self.c.tidal.folder_playlists(ref.id),
                "the folder", details=True, stale=_playlists_changed))
        elif isinstance(ref, (PlaylistRef, AlbumRef, MixRef)):
            self.navigate(f"{type(ref).__name__}:{ref.id}", lambda: TrackListPage(self, ref))
        elif isinstance(ref, ArtistRef):
            self.navigate(f"ArtistRef:{ref.id}", lambda: ArtistPage(self, ref))
        elif isinstance(ref, TrackRef):
            if ref.album_id:
                self.open_album_id(ref.album_id)
            else:
                self.c.play_tracks([ref], 0, ref.title)

    def open_album_id(self, album_id: str) -> None:
        self.navigate(f"AlbumRef:{album_id}", lambda: AlbumByIdPage(self, album_id))

    def open_artist_id(self, artist_id: str) -> None:
        self.navigate(f"ArtistRef:{artist_id}", lambda: ArtistByIdPage(self, artist_id))

    def show_search(self, query: str) -> None:
        if not self.c.is_logged_in:
            self._on_message("warning", "Log in to TIDAL (Account) to search.")
            return
        key = f"search:{query}"
        old = self.pages.pop(key, None)   # a new search always asks TIDAL again
        if old is not None:
            if key in self._lru:
                self._lru.remove(key)
            self.stack.removeWidget(old)
            old.deleteLater()
        self.navigate(key, lambda: SearchPage(self, query))

    def _now_playing(self, tab: str) -> None:
        if self.current_page() is self.now_page and not tab:
            self.back()
            return
        self.go("now")
        if tab:
            self.now_page.show_tab(tab)

    def _set_queue_visible(self, on: bool, animate: bool = True) -> None:
        """Show/hide the play queue; it slides in and out."""
        on = bool(on)
        self.c.settings.queue_visible = on
        self.player.set_queue_visible(on)
        panel, width = self.queue_panel, 340
        old = getattr(self, "_queue_anim", None)
        if old is not None:
            old.stop()
        if not animate or not self.isVisible():
            panel.setFixedWidth(width)
            panel.setVisible(on)
            return
        if on == (panel.isVisible() and panel.maximumWidth() == width):
            return
        start = panel.width() if panel.isVisible() else 0
        panel.setMinimumWidth(0)
        panel.setMaximumWidth(start)
        panel.setVisible(True)
        anim = QPropertyAnimation(panel, b"maximumWidth", self)
        anim.setDuration(240)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(start)
        anim.setEndValue(width if on else 0)

        def done() -> None:
            if on:
                panel.setFixedWidth(width)
            else:
                panel.setVisible(False)
                panel.setFixedWidth(width)
        anim.finished.connect(done)
        self._queue_anim = anim
        anim.start()

    # ------------------------------------------------------------- handlers
    def refresh_playing(self) -> None:
        cur = self.c.queue.current()
        cur_id = cur.id if cur else None
        page = self.current_page()
        for t in (page.tables() if page else []):
            t.set_playing(cur_id)

    def _on_queue(self) -> None:
        q = self.c.queue
        self.queue_panel.refresh(q)
        cur = q.current()
        self.player.set_track(cur, self.c.is_favorite(cur), q.context)
        self.now_page.set_track(cur)
        self.refresh_playing()

    def _on_favorites(self) -> None:
        page = self.current_page()
        for t in (page.tables() if page else []):
            t.source.favorites_changed()
        self.player.set_favorite(self.c.is_favorite(self.c.queue.current()))

    def _on_eq(self, preset, enabled: bool) -> None:
        st = self.c.eq_state()
        self.eq_panel.set_preset(self.c.preset, st.enabled and st.mode == "preset" and self.c.preset is not None)
        self.player.set_eq(enabled, self.c.eq_label())

    # --------------------------------------------------------- output devices
    def device_label(self, name: str | None = None) -> str:
        name = name or self.c.settings.device
        if name == "auto":
            return "System default device"
        for d in self.c.devices or self.c.engine.devices():
            if d.name == name:
                return d.description
        return name

    def _device_eq_text(self, name: str) -> str:
        from tidalapo.eq.device_eq import MODE_LABELS, DeviceEq

        st = DeviceEq.from_dict(self.c.settings.device_eq.get(name))
        if not st.enabled:
            return "EQ off"
        return f"EQ: {st.preset}" if st.mode == "preset" and st.preset else f"EQ: {MODE_LABELS[st.mode]}"

    def _device_menu(self) -> None:
        """Quick output switcher (the headphones button) - the full Output page stays one click away."""
        from PySide6.QtCore import QPoint

        m = QMenu(self)
        m.setToolTipsVisible(True)
        head = m.addAction("Output device")
        head.setEnabled(False)
        devices = self.c.devices or self.c.engine.devices()
        current = self.c.settings.device
        names = [d.name for d in devices]
        if current not in names:
            names.insert(0, current)
        for name in names:
            act = m.addAction(f"{self.device_label(name)}    ·  {self._device_eq_text(name)}")
            act.setCheckable(True)
            act.setChecked(name == current)
            act.triggered.connect(lambda _c=False, n=name: self._switch_device(n))
        m.addSeparator()
        excl = m.addAction("Exclusive mode (bit-perfect, sample rate follows each track)")
        excl.setCheckable(True)
        excl.setChecked(self.c.settings.exclusive)
        excl.toggled.connect(lambda v: (self.c.set_output(exclusive=v), self.output_panel.set_requested(
            v, self.c.settings.allow_resampling)))
        m.addAction("Equalizer for this device...", lambda: self.go("eq"))
        m.addAction("Output settings...", lambda: self.go("output"))
        btn = self.player.out_btn
        size = m.sizeHint()
        m.exec(btn.mapToGlobal(QPoint(btn.width() - size.width(), -size.height() - 8)))

    def _switch_device(self, name: str) -> None:
        if name == self.c.settings.device:
            return
        self.c.set_output(device=name)
        self.output_panel.set_devices(self.c.devices or self.c.engine.devices(), name)
        self._show_toast(f"Output: {self.device_label(name)}  ·  {self._device_eq_text(name)}")

    def _space(self) -> None:
        if not isinstance(self.focusWidget(), QLineEdit):
            self.c.toggle_play()

    def _on_status(self, st: EngineStatus | None) -> None:
        if st is None:
            return
        self.output_panel.update_status(st)
        self.eq_panel.update_status(st)
        self.player.update_status(st)
        self.now_page.update_status(st)
        if st.error:
            if self._banner_source != "status" or self.banner.text() != st.error:
                self._show_banner(st.error, error=True, source="status")
        elif self._banner_source == "status":
            self._hide_banner()  # the engine cleared its error (retry, reconnect, next track...)
        elif (self._banner_source == "message" and st.loaded and not st.paused
              and st.title and st.title != self._banner_title):
            self._hide_banner()  # a message about an earlier track is stale once another one plays

    def _show_banner(self, text: str, error: bool, source: str = "message") -> None:
        """*source* "status": mirrors the engine's error and disappears when that error clears.
        "message": a one-off message; it stays until replaced or until a different track plays."""
        st = self.c.last_status
        self._banner_source = source
        self._banner_title = st.title if st else None
        self.banner.setText(text)
        self.banner.setStyleSheet("background:#3d1210;color:#ffb3ad;padding:8px 24px;" if error
                                  else "background:#3a2c0a;color:#f2d28b;padding:8px 24px;")
        self.banner.setVisible(True)

    def _hide_banner(self) -> None:
        self._banner_source = None
        self._banner_title = None
        self.banner.clear()
        self.banner.setVisible(False)

    def _on_message(self, level: str, text: str) -> None:
        if level in ("error", "warning"):
            self._show_banner(text, error=level == "error")
        else:
            self._show_toast(text)

    def _show_toast(self, text: str) -> None:
        self.toast.setText(text)
        self.toast.adjustSize()
        self._place_toast()
        self.toast.raise_()
        self._fade_toast(True)
        self._toast_timer.start(3500)

    def _fade_toast(self, show: bool) -> None:
        a = self._toast_anim
        a.stop()
        a.setStartValue(self._toast_fx.opacity() if self.toast.isVisible() else 0.0)
        a.setEndValue(1.0 if show else 0.0)
        if show:
            self.toast.show()
        a.start()

    def _toast_faded(self) -> None:
        if self._toast_anim.endValue() == 0.0:
            self.toast.hide()

    # --------------------------------------------------------- profile picture
    def _avatar_file(self):
        return data_dir() / "profile.png"

    def _refresh_avatar(self) -> None:
        """Custom picture (Account page) > your TIDAL profile picture > a plain icon."""
        from .images import rounded

        self._avatar_url = None
        img = QImage(str(self._avatar_file())) if self._avatar_file().exists() else QImage()
        pm_small = pm_big = None
        if not img.isNull():
            pm_small, pm_big = rounded(img, 32, 16), rounded(img, 88, 44)
        else:
            try:
                self._avatar_url = self.c.tidal.profile_picture() if self.c.is_logged_in else None
            except Exception:
                self._avatar_url = None
            if self._avatar_url:
                pm_small = images.get_loader().get(self._avatar_url, 32, 16)
                pm_big = images.get_loader().get(self._avatar_url, 88, 44)
        self.topbar.set_avatar(pm_small)
        self.avatar_preview.setPixmap(pm_big or images.placeholder(88, "artist", 44))
        self.avatar_reset_btn.setEnabled(self._avatar_file().exists())

    def _choose_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a profile picture", "",
                                              "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            self._on_message("error", "That file is not an image TidalAPO can read.")
            return
        side = min(img.width(), img.height())
        square = img.copy((img.width() - side) // 2, (img.height() - side) // 2, side, side)
        square.scaled(512, 512, Qt.AspectRatioMode.IgnoreAspectRatio,
                      Qt.TransformationMode.SmoothTransformation).save(str(self._avatar_file()), "PNG")
        self._refresh_avatar()
        self._show_toast("Profile picture updated")

    def _reset_avatar(self) -> None:
        try:
            self._avatar_file().unlink()
        except FileNotFoundError:
            pass
        self._refresh_avatar()

    def _place_toast(self) -> None:
        x = (self.width() - self.toast.width()) // 2
        y = self.height() - self.player.height() - self.toast.height() - 14
        self.toast.move(max(8, x), max(8, y))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if self.toast.isVisible():
            self._place_toast()

    def _on_auth(self, state: str, summary: str) -> None:
        self.account.setText(f"TIDAL: {summary}")
        logged = state == AuthState.LOGGED_IN.value
        self.logout_btn.setEnabled(logged)
        self.refresh_btn.setEnabled(logged)
        if logged and self._login_dialog is not None:
            self._login_dialog.accept()
            self._login_dialog = None
        page = self.current_page()
        if logged and page is not None and not page._loaded:
            page.on_show()
        self._refresh_avatar()

    def _on_challenge(self, challenge: LoginChallenge) -> None:
        QDesktopServices.openUrl(QUrl(challenge.url))
        self._login_dialog = DeviceLoginDialog(challenge, self)
        self._login_dialog.show()

    def _pkce_login(self) -> None:
        try:
            challenge = self.c.login_pkce_start()
        except Exception as exc:
            self._on_message("error", f"Could not start PKCE login: {exc}")
            return
        dlg = PkceDialog(challenge, self)
        QDesktopServices.openUrl(QUrl(challenge.url))
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.edit.text().strip():
            self.c.login_pkce_complete(dlg.edit.text().strip())

    def _reload_library(self) -> None:
        self.c.load_library(refresh=True)
        for key in [k for k in self.pages if k not in self._persistent]:
            page = self.pages[key]
            if page is self.current_page():
                page.reload()
            else:
                page._loaded = False

    def _add_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Add audio files", "",
                                                "Audio (*.flac *.wav *.aif *.aiff *.m4a *.mp3 *.ogg *.opus *.wv *.ape);;All files (*)")
        if files:
            self.c.add_local_paths(files)

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add folder")
        if folder:
            self.c.add_local_paths([folder])

    def _make_tones(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Folder for the test tones")
        if folder:
            paths = write_rate_set(folder, seconds=8.0)
            self.c.add_local_paths([str(p) for p in paths])

    def _import_preset(self) -> None:
        start = str(default_apo_config_dir() or "")
        path, _ = QFileDialog.getOpenFileName(self, "Import Equalizer APO / Peace preset (read-only)", start,
                                              "Text presets (*.txt);;All files (*)")
        if not path:
            return
        try:
            result = self.c.import_preset(path)
        except ApoImportError as exc:
            box = QMessageBox(QMessageBox.Icon.Warning, "Preset not imported",
                              "This preset uses features this player cannot reproduce exactly, so it was not imported. "
                              "Nothing was skipped silently.", parent=self)
            box.setDetailedText("\n".join(str(e) for e in exc.errors + exc.warnings))
            box.exec()
            return
        except OSError as exc:
            self._on_message("error", f"Cannot read preset: {exc}")
            return
        notes = [str(i) for i in result.issues]
        msg = f"Imported '{result.preset.name}' ({len(result.preset.filters)} filters, preamp {result.preset.preamp_db:+.2f} dB)."
        if notes:
            QMessageBox.information(self, "Preset imported", msg + "\n\nNotes:\n" + "\n".join(notes))
        else:
            self._show_toast(msg)

    def _save_preset(self) -> None:
        if self.c.preset is None:
            return
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:", text=self.c.preset.name)
        if ok and name.strip():
            self.c.save_preset(name.strip())

    def _delete_preset(self, name: str) -> None:
        if QMessageBox.question(self, "Delete preset", f"Delete preset '{name}' from TidalAPO's library?\n"
                                "(Files in your Equalizer APO folder are never touched.)") == QMessageBox.StandardButton.Yes:
            self.c.delete_preset(name)

    def _show_diagnostics(self) -> None:
        text = self.c.engine.diagnostics() if hasattr(self.c.engine, "diagnostics") else "(no diagnostics)"
        TextDialog("Diagnostics (redacted)", text, self).exec()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.c.shutdown()
        super().closeEvent(event)
