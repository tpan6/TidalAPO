"""Application controller: glues queue, providers, playback engine and EQ.

Engine callbacks arrive on engine threads and are marshalled to the UI thread
through :class:`Dispatcher`; provider calls (network) run on the thread pool.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from tidalapo.audio.engine import AudioDevice, EngineStatus, OutputSettings, PlaybackEngine, PlaybackItem
from tidalapo.eq import ApoImportResult, EqPreset, parse_apo_file
from tidalapo.eq.presets import PresetStore
from tidalapo.logsafe import redact
from tidalapo.player.queue import PlayQueue
from tidalapo.providers.base import AuthState, LoginChallenge, ProviderError, StreamingProvider, TrackRef
from tidalapo.providers.local import resolve_local, tracks_from_paths
from tidalapo.settings import AppSettings

from .workers import Dispatcher, Worker

log = logging.getLogger(__name__)


def user_message(exc: BaseException) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    return redact(f"{type(exc).__name__}: {exc}")


class Controller(QObject):
    statusChanged = Signal(object)        # EngineStatus
    devicesChanged = Signal(object)       # list[AudioDevice]
    queueChanged = Signal()
    currentChanged = Signal(int)
    message = Signal(str, str)            # level ("info"|"warning"|"error"), text
    authChanged = Signal(str, str)        # AuthState value, account summary
    loginChallenge = Signal(object)       # LoginChallenge
    searchFinished = Signal(object)       # SearchResults
    playlistsLoaded = Signal(object)      # list[PlaylistRef]
    eqChanged = Signal(object, bool)      # EqPreset | None, enabled
    presetsChanged = Signal(object)       # list[str]
    deviceCapsReady = Signal(object)      # list[DeviceCapabilities]
    busy = Signal(bool, str)

    def __init__(self, ao: str, settings: AppSettings, engine_factory: Callable[[Any], PlaybackEngine],
                 tidal: StreamingProvider, presets: PresetStore | None = None) -> None:
        super().__init__()
        self.ao = ao
        self.settings = settings
        self.queue = PlayQueue()
        self.presets = presets or PresetStore()
        self.preset: EqPreset | None = None
        self.tidal = tidal
        self._dispatch = Dispatcher()
        self._worker = Worker(self._dispatch)
        self._load_gen = 0
        self._preview_warned: set[str] = set()
        self._lossy_warned: set[str] = set()
        self.last_status: EngineStatus | None = None
        self.devices: list[AudioDevice] = []
        self.engine = engine_factory(self)
        self.last_status = self.engine.status()
        if settings.eq_preset and settings.eq_preset in self.presets.names():
            self._load_preset_quiet(settings.eq_preset)
        self._apply_eq()

    # ----------------------------------------------- engine listener (any thread)
    def on_status(self, status: EngineStatus) -> None:
        self._dispatch.call.emit(self._handle_status, status)

    def on_track_ended(self, reason: str, error: str | None) -> None:
        self._dispatch.call.emit(self._handle_end, (reason, error))

    def on_devices(self, devices: list[AudioDevice]) -> None:
        self._dispatch.call.emit(self._handle_devices, devices)

    # ------------------------------------------------------- UI-thread handlers
    def _handle_status(self, st: EngineStatus) -> None:
        self.last_status = st
        info = st.stream_info
        if (info and info.expected_duration and st.duration and st.loaded and st.title
                and st.title not in self._preview_warned
                and st.duration <= 35 and info.expected_duration > 45 and st.duration < 0.8 * info.expected_duration):
            self._preview_warned.add(st.title)
            self.message.emit("warning", f"TIDAL served only a {st.duration:.0f} s preview of a "
                                         f"{info.expected_duration:.0f} s track (subscription/region/session?).")
        requested = getattr(self.tidal, "quality", None)
        if not isinstance(requested, str):
            requested = self.settings.tidal_quality
        if (info and info.origin == "tidal" and info.lossy and st.loaded and st.title
                and requested in ("LOSSLESS", "HI_RES_LOSSLESS") and st.title not in self._lossy_warned):
            self._lossy_warned.add(st.title)
            self.message.emit("warning", f"TIDAL delivered a lossy stream ({info.describe()}) although {requested} "
                                         "was requested. Device-code logins have been observed to get AAC only - "
                                         "use 'Log in for Hi-Res (PKCE)' for FLAC.")
        self.statusChanged.emit(st)

    def _handle_end(self, args: tuple[str, str | None]) -> None:
        reason, error = args
        if reason == "eof":
            self.next(auto=True)
        elif reason == "error":
            self.message.emit("error", error or "Playback failed.")

    def _handle_devices(self, devices: list[AudioDevice]) -> None:
        self.devices = devices
        self.devicesChanged.emit(devices)

    # ---------------------------------------------------------------- playback
    def _resolve(self, track: TrackRef) -> PlaybackItem:
        if track.provider == "local":
            return resolve_local(track)
        return self.tidal.resolve(track)

    def play_index(self, index: int, start: float = 0.0) -> None:
        track = self.queue.set_index(index)
        if track is None:
            return
        self.currentChanged.emit(index)
        self._load_gen += 1
        gen = self._load_gen
        self.busy.emit(True, f"Opening {track.display} ...")

        def done(item: PlaybackItem) -> None:
            self.busy.emit(False, "")
            if gen != self._load_gen:  # superseded by a newer request
                if item.cleanup:
                    item.cleanup()
                return
            self.engine.load(item, start=start, autoplay=True)

        def failed(exc: BaseException) -> None:
            self.busy.emit(False, "")
            if gen == self._load_gen:
                self.message.emit("error", f"Cannot play '{track.display}': {user_message(exc)}")

        self._worker.run(lambda: self._resolve(track), done, failed)

    def reload_current(self) -> None:
        st = self.last_status
        if self.queue.current() is not None:
            self.play_index(self.queue.index, start=(st.position or 0.0) if st else 0.0)

    def toggle_play(self) -> None:
        st = self.last_status or self.engine.status()
        if st.needs_reload:
            self.reload_current()
        elif not st.loaded:
            if self.queue.current() is not None:
                self.play_index(self.queue.index)
            elif self.queue.items:
                self.play_index(0)
        elif st.paused:
            self.engine.play()
        else:
            self.engine.pause()

    def next(self, auto: bool = False) -> None:
        nxt = self.queue.next_index()
        if nxt is None:
            if auto:
                self.message.emit("info", "End of queue.")
            return
        self.play_index(nxt)

    def previous(self) -> None:
        st = self.last_status
        if st and st.loaded and (st.position or 0) > 3:
            self.engine.seek(0)
            return
        prev = self.queue.prev_index()
        if prev is not None:
            self.play_index(prev)

    def stop(self) -> None:
        self._load_gen += 1
        self.engine.stop()

    def seek(self, seconds: float) -> None:
        self.engine.seek(seconds)

    def set_volume(self, volume: float) -> None:
        self.settings.volume = float(volume)
        self.engine.set_volume(volume)

    # ------------------------------------------------------------------ queue
    def add_tracks(self, tracks: list[TrackRef], play_now: bool = False) -> None:
        if not tracks:
            return
        first = self.queue.add(tracks)
        self.queueChanged.emit()
        st = self.last_status
        if play_now or (self.queue.index < 0 and not (st and st.loaded)):
            self.play_index(first)

    def add_local_paths(self, paths: list[str], play_now: bool = False) -> None:
        tracks = tracks_from_paths(paths)
        if not tracks:
            self.message.emit("warning", "No supported audio files found.")
            return
        self.add_tracks(tracks, play_now)

    def remove_index(self, index: int) -> None:
        playing = index == self.queue.index
        self.queue.remove(index)
        self.queueChanged.emit()
        if playing:
            self.stop()

    def move(self, i: int, j: int) -> None:
        self.queue.move(i, j)
        self.queueChanged.emit()

    def clear_queue(self) -> None:
        self.stop()
        self.queue.clear()
        self.queueChanged.emit()

    # --------------------------------------------------------------------- EQ
    def _load_preset_quiet(self, name: str) -> None:
        try:
            self.preset = self.presets.load(name).preset
        except Exception as exc:
            self.preset = None
            self.message.emit("error", f"Could not load preset '{name}': {exc}")

    def _apply_eq(self) -> None:
        enabled = self.settings.eq_enabled and self.preset is not None
        self.engine.set_eq(self.preset, enabled)
        self.eqChanged.emit(self.preset, enabled)

    def import_preset(self, path: str) -> ApoImportResult:
        """Parse an Equalizer APO file (read-only) and copy it into the preset library.
        Raises ApoImportError with line-numbered problems."""
        result = parse_apo_file(path)
        name = result.preset.name
        self.presets.save(result.preset, name)
        self.presetsChanged.emit(self.presets.names())
        self.select_preset(name)
        return result

    def select_preset(self, name: str | None) -> None:
        if name:
            self._load_preset_quiet(name)
        else:
            self.preset = None
        self.settings.eq_preset = self.preset.name if self.preset else None
        self._apply_eq()

    def set_eq_enabled(self, enabled: bool) -> None:
        self.settings.eq_enabled = bool(enabled)
        self._apply_eq()

    def set_preamp(self, preamp_db: float) -> None:
        if self.preset is not None and abs(self.preset.preamp_db - preamp_db) > 1e-9:
            self.preset = self.preset.with_preamp(preamp_db)
            self._apply_eq()

    def set_filter_enabled(self, index: int, enabled: bool) -> None:
        if self.preset is not None:
            self.preset = self.preset.with_filter_enabled(index, enabled)
            self._apply_eq()

    def save_preset(self, name: str) -> None:
        if self.preset is None:
            return
        path = self.presets.save(self.preset, name)
        self.preset = self.preset.with_name(path.stem)
        self.settings.eq_preset = path.stem
        self.presetsChanged.emit(self.presets.names())
        self.eqChanged.emit(self.preset, self.settings.eq_enabled)

    def delete_preset(self, name: str) -> None:
        self.presets.delete(name)
        if self.preset and self.preset.name == name:
            self.select_preset(None)
        self.presetsChanged.emit(self.presets.names())

    # ----------------------------------------------------------------- output
    def output_settings(self) -> OutputSettings:
        s = self.settings
        return OutputSettings(ao=self.ao, device=s.device, exclusive=s.exclusive,
                              allow_resampling=s.allow_resampling, gapless=s.gapless)

    def set_output(self, device: str | None = None, exclusive: bool | None = None,
                   allow_resampling: bool | None = None) -> None:
        s = self.settings
        if device is not None:
            s.device = device
        if exclusive is not None:
            s.exclusive = bool(exclusive)
        if allow_resampling is not None:
            s.allow_resampling = bool(allow_resampling)
        self.engine.apply_output_settings(self.output_settings())
        st = self.last_status
        if st and (st.loaded or st.needs_reload) and self.queue.current() is not None:
            self.reload_current()

    def probe_devices(self) -> None:
        def run():
            from tidalapo.audio.wasapi_probe import probe_devices
            return probe_devices()
        self._worker.run(run, self.deviceCapsReady.emit,
                         lambda e: self.message.emit("error", f"Device probe failed: {user_message(e)}"))

    # ------------------------------------------------------------------ TIDAL
    def _emit_auth(self) -> None:
        self.authChanged.emit(self.tidal.auth_state().value, self.tidal.account_summary())

    def restore_tidal(self) -> None:
        def done(ok: bool) -> None:
            self._emit_auth()
            if ok:
                self.message.emit("info", "TIDAL session restored.")
        self._worker.run(self.tidal.restore_session, done,
                         lambda e: (self._emit_auth(), self.message.emit("warning", f"TIDAL: {user_message(e)}")))

    def login_device(self) -> None:
        def started(result: tuple[LoginChallenge, Any]) -> None:
            challenge, fut = result
            self.loginChallenge.emit(challenge)
            self._emit_auth()
            timeout = (challenge.expires_in or 300) + 30
            self._worker.run(lambda: fut.result(timeout=timeout), lambda ok: self._login_finished(ok),
                             lambda e: self._login_failed(e))
        self.busy.emit(True, "Contacting TIDAL ...")
        self._worker.run(self.tidal.start_device_login, lambda r: (self.busy.emit(False, ""), started(r)),
                         lambda e: (self.busy.emit(False, ""), self._login_failed(e)))

    def login_pkce_start(self) -> LoginChallenge:
        challenge = self.tidal.start_pkce_login()  # local only: builds the authorize URL
        self._emit_auth()
        return challenge

    def login_pkce_complete(self, redirect_url: str) -> None:
        self._worker.run(lambda: self.tidal.complete_pkce_login(redirect_url), self._login_finished, self._login_failed)

    def _login_finished(self, ok: bool) -> None:
        self._emit_auth()
        self.message.emit("info" if ok else "error", "Logged in to TIDAL." if ok else "TIDAL login was not completed.")

    def _login_failed(self, exc: BaseException) -> None:
        self._emit_auth()
        self.message.emit("error", f"TIDAL login failed: {user_message(exc)}")

    def logout(self) -> None:
        self.tidal.logout()
        self._emit_auth()
        self.message.emit("info", "Logged out of TIDAL (session removed from the credential store).")

    def search(self, query: str) -> None:
        if not query.strip():
            return
        self.busy.emit(True, f"Searching '{query}' ...")
        self._worker.run(lambda: self.tidal.search(query), lambda r: (self.busy.emit(False, ""), self.searchFinished.emit(r)),
                         lambda e: (self.busy.emit(False, ""), self.message.emit("error", f"Search failed: {user_message(e)}")))

    def open_album(self, album_id: str, play_now: bool = False) -> None:
        self._worker.run(lambda: self.tidal.album_tracks(album_id), lambda t: self.add_tracks(t, play_now),
                         lambda e: self.message.emit("error", f"Album: {user_message(e)}"))

    def open_playlist(self, playlist_id: str, play_now: bool = False) -> None:
        self._worker.run(lambda: self.tidal.playlist_tracks(playlist_id), lambda t: self.add_tracks(t, play_now),
                         lambda e: self.message.emit("error", f"Playlist: {user_message(e)}"))

    def my_playlists(self) -> None:
        self._worker.run(self.tidal.user_playlists, self.playlistsLoaded.emit,
                         lambda e: self.message.emit("error", f"Playlists: {user_message(e)}"))

    def set_tidal_quality(self, quality: str) -> None:
        self.settings.tidal_quality = quality
        if hasattr(self.tidal, "set_quality"):
            self.tidal.set_quality(quality)

    # --------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        try:
            self.settings.save()
        except Exception as exc:
            log.warning("could not save settings: %s", exc)
        self.engine.shutdown()
        self._worker.wait_all(2000)
        self.tidal.shutdown()

    @property
    def is_logged_in(self) -> bool:
        return self.tidal.auth_state() is AuthState.LOGGED_IN
