"""Main window."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tidalapo import __version__
from tidalapo.audio.engine import EngineStatus
from tidalapo.eq import ApoImportError
from tidalapo.paths import default_apo_config_dir
from tidalapo.providers.base import AuthState, LoginChallenge, SearchResults
from tidalapo.tools.signals import write_rate_set

from .controller import Controller
from .eq_panel import EqPanel
from .output_panel import OutputPanel, TextDialog, format_device_caps

ROLE = Qt.ItemDataRole.UserRole


def fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


class DeviceLoginDialog(QDialog):
    def __init__(self, challenge: LoginChallenge, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TIDAL login (browser)")
        url = QLabel(f'<a href="{challenge.url}">{challenge.url}</a>')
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


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller) -> None:
        super().__init__()
        self.c = controller
        self.setWindowTitle(f"TidalAPO {__version__}")
        self.resize(1360, 900)
        self._seeking = False
        self._login_dialog: DeviceLoginDialog | None = None

        # --- TIDAL bar
        self.account = QLabel("TIDAL: not logged in")
        self.login_btn = QPushButton("Log in (browser)")
        self.login_btn.setToolTip("Device-code login in your browser. Such sessions have been observed to receive "
                                  "lossy AAC only - use 'Log in for Hi-Res (PKCE)' for FLAC and Hi-Res.")
        self.pkce_btn = QPushButton("Log in for Hi-Res (PKCE)")
        self.pkce_btn.setToolTip("Browser login; you paste the redirect address back. Needed for 24-bit streams.")
        self.logout_btn = QPushButton("Log out")
        self.quality = QComboBox()
        self.quality.addItems(["HI_RES_LOSSLESS", "LOSSLESS", "HIGH", "LOW"])
        self.quality.setCurrentText(controller.settings.tidal_quality)
        unofficial = QLabel("Unofficial TIDAL integration (tidalapi)")
        unofficial.setStyleSheet("color: #9a6700;")
        unofficial.setToolTip("Uses TIDAL's private API through tidalapi. Not endorsed by TIDAL; may break at any time.")
        bar = QHBoxLayout()
        for w in (self.account, unofficial):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(QLabel("Quality:"))
        for w in (self.quality, self.login_btn, self.pkce_btn, self.logout_btn):
            bar.addWidget(w)

        # --- left: search + local
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search TIDAL (artist, album, track)")
        self.search_btn = QPushButton("Search")
        self.myplaylists_btn = QPushButton("My playlists")
        self.res_tracks = self._tree(["Title", "Artist", "Album", "Length", "Quality"])
        self.res_albums = self._tree(["Album", "Artist", "Year", "Tracks"])
        self.res_playlists = self._tree(["Playlist", "Owner", "Tracks"])
        results = QTabWidget()
        results.addTab(self.res_tracks, "Tracks")
        results.addTab(self.res_albums, "Albums")
        results.addTab(self.res_playlists, "Playlists")
        self.add_sel_btn = QPushButton("Add selected to queue")
        self.play_sel_btn = QPushButton("Play selected")
        tidal_tab = QWidget()
        tl = QVBoxLayout(tidal_tab)
        srow = QHBoxLayout()
        srow.addWidget(self.search_edit, 1)
        srow.addWidget(self.search_btn)
        srow.addWidget(self.myplaylists_btn)
        tl.addLayout(srow)
        tl.addWidget(results, 1)
        brow = QHBoxLayout()
        brow.addWidget(self.add_sel_btn)
        brow.addWidget(self.play_sel_btn)
        brow.addStretch(1)
        tl.addLayout(brow)
        self.results = results

        local_tab = QWidget()
        ll = QVBoxLayout(local_tab)
        self.add_files_btn = QPushButton("Add files...")
        self.add_folder_btn = QPushButton("Add folder...")
        self.tones_btn = QPushButton("Create test tones (44.1-192 kHz)...")
        for w in (self.add_files_btn, self.add_folder_btn, self.tones_btn):
            ll.addWidget(w)
        hint = QLabel("Local files are for testing the exclusive output, rate switching and EQ without TIDAL. "
                      "The test tones use a different pitch per sample rate so every rate change is audible.")
        hint.setWordWrap(True)
        ll.addWidget(hint)
        ll.addStretch(1)
        left = QTabWidget()
        left.addTab(tidal_tab, "TIDAL")
        left.addTab(local_tab, "Local files")

        # --- right: queue
        self.queue_list = QListWidget()
        self.queue_list.setAlternatingRowColors(True)
        self.q_remove = QPushButton("Remove")
        self.q_up = QPushButton("Up")
        self.q_down = QPushButton("Down")
        self.q_clear = QPushButton("Clear")
        qw = QWidget()
        ql = QVBoxLayout(qw)
        ql.addWidget(QLabel("Queue"))
        ql.addWidget(self.queue_list, 1)
        qb = QHBoxLayout()
        for w in (self.q_remove, self.q_up, self.q_down, self.q_clear):
            qb.addWidget(w)
        ql.addLayout(qb)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(qw)
        split.setSizes([800, 500])

        # --- transport
        self.prev_btn = QPushButton("Prev")
        self.play_btn = QPushButton("Play")
        self.next_btn = QPushButton("Next")
        self.stop_btn = QPushButton("Stop")
        self.now_playing = QLabel("-")
        self.pos_label = QLabel("--:--")
        self.dur_label = QLabel("--:--")
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(int(controller.settings.volume))
        self.volume.setMaximumWidth(140)
        self.volume.setToolTip("Software volume (mpv). Below 100 % it is an additional processing step.")
        tr = QHBoxLayout()
        for w in (self.prev_btn, self.play_btn, self.next_btn, self.stop_btn):
            tr.addWidget(w)
        tr.addWidget(self.pos_label)
        tr.addWidget(self.seek_slider, 1)
        tr.addWidget(self.dur_label)
        tr.addWidget(QLabel("Volume"))
        tr.addWidget(self.volume)

        # --- banner, output + eq
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        self._banner_source: str | None = None   # "status" | "message" | None
        self._banner_title: str | None = None    # track playing when a message banner appeared
        self.banner.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.output_panel = OutputPanel(controller.ao)
        self.eq_panel = EqPanel()
        lower = QSplitter()
        lower.addWidget(self.output_panel)
        lower.addWidget(self.eq_panel)
        lower.setSizes([560, 800])

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.addLayout(bar)
        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(split)
        vsplit.addWidget(lower)
        vsplit.setSizes([420, 420])
        cl.addWidget(vsplit, 1)
        cl.addWidget(self.now_playing)
        cl.addLayout(tr)
        cl.addWidget(self.banner)
        self.setCentralWidget(central)
        self.busy_label = QLabel("")
        self.statusBar().addPermanentWidget(self.busy_label)
        diag = QPushButton("Diagnostics...")
        diag.clicked.connect(self._show_diagnostics)
        self.statusBar().addPermanentWidget(diag)

        play_action = QAction(self)
        play_action.setShortcut(QKeySequence(Qt.Key.Key_Space))
        play_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        play_action.triggered.connect(self._space)
        self.addAction(play_action)

        self._connect()
        self.output_panel.set_requested(controller.settings.exclusive, controller.settings.allow_resampling)
        self.output_panel.set_devices(controller.devices or controller.engine.devices(), controller.settings.device)
        self.eq_panel.set_presets(controller.presets.names(), controller.preset.name if controller.preset else None)
        self.eq_panel.set_preset(controller.preset, controller.settings.eq_enabled and controller.preset is not None)
        self._on_status(controller.last_status)
        self._on_auth(controller.tidal.auth_state().value, controller.tidal.account_summary())
        QTimer.singleShot(0, controller.restore_tidal)

    @staticmethod
    def _tree(headers: list[str]) -> QTreeWidget:
        t = QTreeWidget()
        t.setHeaderLabels(headers)
        t.setRootIsDecorated(False)
        t.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        t.setAlternatingRowColors(True)
        return t

    # ---------------------------------------------------------------- wiring
    def _connect(self) -> None:
        c = self.c
        c.statusChanged.connect(self._on_status)
        c.devicesChanged.connect(lambda d: self.output_panel.set_devices(d, c.settings.device))
        c.queueChanged.connect(self._refresh_queue)
        c.currentChanged.connect(lambda _: self._refresh_queue())
        c.message.connect(self._on_message)
        c.authChanged.connect(self._on_auth)
        c.loginChallenge.connect(self._on_challenge)
        c.searchFinished.connect(self._on_search)
        c.playlistsLoaded.connect(lambda pls: self._on_search(SearchResults(playlists=pls)))
        c.eqChanged.connect(self.eq_panel.set_preset)
        c.presetsChanged.connect(lambda names: self.eq_panel.set_presets(names, c.preset.name if c.preset else None))
        c.deviceCapsReady.connect(lambda devs: TextDialog("Device capabilities", format_device_caps(devs), self).exec())
        c.busy.connect(lambda on, text: self.busy_label.setText(text if on else ""))

        self.login_btn.clicked.connect(c.login_device)
        self.pkce_btn.clicked.connect(self._pkce_login)
        self.logout_btn.clicked.connect(c.logout)
        self.quality.currentTextChanged.connect(c.set_tidal_quality)
        self.search_btn.clicked.connect(lambda: c.search(self.search_edit.text()))
        self.search_edit.returnPressed.connect(lambda: c.search(self.search_edit.text()))
        self.myplaylists_btn.clicked.connect(c.my_playlists)
        self.res_tracks.itemDoubleClicked.connect(lambda it, _col: c.add_tracks([it.data(0, ROLE)], play_now=True))
        self.res_albums.itemDoubleClicked.connect(lambda it, _col: c.open_album(it.data(0, ROLE).id, play_now=True))
        self.res_playlists.itemDoubleClicked.connect(lambda it, _col: c.open_playlist(it.data(0, ROLE).id, play_now=True))
        self.add_sel_btn.clicked.connect(lambda: self._add_selected(False))
        self.play_sel_btn.clicked.connect(lambda: self._add_selected(True))

        self.add_files_btn.clicked.connect(self._add_files)
        self.add_folder_btn.clicked.connect(self._add_folder)
        self.tones_btn.clicked.connect(self._make_tones)

        self.queue_list.itemDoubleClicked.connect(lambda it: c.play_index(self.queue_list.row(it)))
        self.q_remove.clicked.connect(lambda: self._queue_op(c.remove_index))
        self.q_up.clicked.connect(lambda: self._queue_move(-1))
        self.q_down.clicked.connect(lambda: self._queue_move(1))
        self.q_clear.clicked.connect(c.clear_queue)

        self.prev_btn.clicked.connect(c.previous)
        self.play_btn.clicked.connect(c.toggle_play)
        self.next_btn.clicked.connect(lambda: c.next())
        self.stop_btn.clicked.connect(c.stop)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._seek_released)
        self.volume.valueChanged.connect(lambda v: c.set_volume(float(v)))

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

    # ------------------------------------------------------------- handlers
    def _space(self) -> None:
        if not isinstance(self.focusWidget(), QLineEdit):
            self.c.toggle_play()

    def _on_status(self, st: EngineStatus | None) -> None:
        if st is None:
            return
        self.output_panel.update_status(st)
        self.eq_panel.update_status(st)
        self.play_btn.setText("Pause" if (st.loaded and not st.paused) else "Play")
        self.now_playing.setText(f"Now playing: {st.title}" if st.loaded and st.title else "-")
        self.pos_label.setText(fmt_time(st.position))
        self.dur_label.setText(fmt_time(st.duration))
        if not self._seeking:
            self.seek_slider.blockSignals(True)
            frac = (st.position or 0) / st.duration if st.duration else 0.0
            self.seek_slider.setValue(int(max(0.0, min(1.0, frac)) * 1000))
            self.seek_slider.blockSignals(False)
        if st.error:
            if self._banner_source != "status" or self.banner.text() != st.error:
                self._show_banner(st.error, error=True, source="status")
        elif self._banner_source == "status":
            self._hide_banner()  # the engine cleared its error (retry, reconnect, next track...)
        elif (self._banner_source == "message" and st.loaded and not st.paused
              and st.title and st.title != self._banner_title):
            self._hide_banner()  # a message about an earlier track is stale once another one plays

    def _seek_released(self) -> None:
        self._seeking = False
        st = self.c.last_status
        if st and st.duration:
            self.c.seek(self.seek_slider.value() / 1000.0 * st.duration)

    def _show_banner(self, text: str, error: bool, source: str = "message") -> None:
        """*source* "status": mirrors the engine's error and disappears when that error clears.
        "message": a one-off message; it stays until replaced or until a different track plays."""
        st = self.c.last_status
        self._banner_source = source
        self._banner_title = st.title if st else None
        self.banner.setText(text)
        self.banner.setStyleSheet("background:#ffebe9;color:#82071e;padding:6px;" if error
                                  else "background:#fff8c5;color:#4d2d00;padding:6px;")
        self.banner.setVisible(True)

    def _hide_banner(self) -> None:
        self._banner_source = None
        self._banner_title = None
        self.banner.clear()
        self.banner.setVisible(False)

    def _on_message(self, level: str, text: str) -> None:
        self.statusBar().showMessage(text, 15000)
        if level in ("error", "warning"):
            self._show_banner(text, error=level == "error")

    def _on_auth(self, state: str, summary: str) -> None:
        self.account.setText(f"TIDAL: {summary}")
        logged = state == AuthState.LOGGED_IN.value
        self.logout_btn.setEnabled(logged)
        for w in (self.search_btn, self.myplaylists_btn, self.add_sel_btn, self.play_sel_btn):
            w.setEnabled(logged)
        if logged and self._login_dialog is not None:
            self._login_dialog.accept()
            self._login_dialog = None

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

    def _on_search(self, res: SearchResults) -> None:
        self.res_tracks.clear()
        for t in res.tracks:
            it = QTreeWidgetItem([t.title, t.artist, t.album, fmt_time(t.duration), t.quality_hint or ""])
            it.setData(0, ROLE, t)
            self.res_tracks.addTopLevelItem(it)
        self.res_albums.clear()
        for a in res.albums:
            it = QTreeWidgetItem([a.title, a.artist, str(a.year or ""), str(a.num_tracks or "")])
            it.setData(0, ROLE, a)
            self.res_albums.addTopLevelItem(it)
        self.res_playlists.clear()
        for p in res.playlists:
            it = QTreeWidgetItem([p.title, p.owner, str(p.num_tracks or "")])
            it.setData(0, ROLE, p)
            self.res_playlists.addTopLevelItem(it)
        if not res.tracks and res.playlists:
            self.results.setCurrentWidget(self.res_playlists)

    def _add_selected(self, play_now: bool) -> None:
        tab = self.results.currentWidget()
        items = tab.selectedItems() if isinstance(tab, QTreeWidget) else []
        if tab is self.res_tracks:
            self.c.add_tracks([i.data(0, ROLE) for i in items], play_now=play_now)
        elif tab is self.res_albums:
            for n, i in enumerate(items):
                self.c.open_album(i.data(0, ROLE).id, play_now=play_now and n == 0)
        elif tab is self.res_playlists:
            for n, i in enumerate(items):
                self.c.open_playlist(i.data(0, ROLE).id, play_now=play_now and n == 0)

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

    def _refresh_queue(self) -> None:
        self.queue_list.clear()
        for i, t in enumerate(self.c.queue.items):
            prefix = "> " if i == self.c.queue.index else "   "
            item = QListWidgetItem(prefix + t.display + (f"  [{t.quality_hint}]" if t.quality_hint else ""))
            if i == self.c.queue.index:
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self.queue_list.addItem(item)

    def _queue_op(self, fn) -> None:
        row = self.queue_list.currentRow()
        if row >= 0:
            fn(row)

    def _queue_move(self, delta: int) -> None:
        row = self.queue_list.currentRow()
        if row >= 0:
            self.c.move(row, row + delta)
            self.queue_list.setCurrentRow(max(0, min(row + delta, self.queue_list.count() - 1)))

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
            self.statusBar().showMessage(msg, 10000)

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
