"""Application controller: glues queue, providers, playback engine and EQ.

Engine callbacks arrive on engine threads and are marshalled to the UI thread
through :class:`Dispatcher`; provider calls (network) run on the thread pool.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from tidalapo.audio.engine import AudioDevice, EngineStatus, OutputSettings, PlaybackEngine, PlaybackItem
from tidalapo.audio.loudness import Job, LoudnessStore, Plan, eq_signature, filters_only
from tidalapo.eq import ApoImportResult, EqPreset, analyse, parse_apo_file
from tidalapo.eq.device_eq import MODE_LABELS, DeviceEq, ParamFilter, filters_from_preset
from tidalapo.eq import system_eq
from tidalapo.eq.presets import PresetStore
from tidalapo.logsafe import redact
from tidalapo.player.queue import PlayQueue
from tidalapo.providers.base import (
    AlbumRef,
    ArtistRef,
    AuthState,
    LoginChallenge,
    MixRef,
    PlaylistRef,
    ProviderError,
    SearchResults,
    StreamingProvider,
    TrackRef,
)
from tidalapo.providers.local import resolve_local, tracks_from_paths
from tidalapo.settings import RECENT_SEARCHES, AppSettings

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
    loudnessChanged = Signal()            # loudness matching: setting, this song's gain, a song measured
    currentChanged = Signal(int)
    message = Signal(str, str)            # level ("info"|"warning"|"error"), text
    authChanged = Signal(str, str)        # AuthState value, account summary
    loginChallenge = Signal(object)       # LoginChallenge
    searchFinished = Signal(object)       # SearchResults
    suggestionsReady = Signal(str, object)  # query, SearchResults (search-as-you-type)
    playlistsLoaded = Signal(object)      # list[PlaylistRef]
    eqChanged = Signal(object, bool)      # EqPreset | None, enabled
    presetsChanged = Signal(object)       # list[str]
    deviceCapsReady = Signal(object)      # list[DeviceCapabilities]
    busy = Signal(bool, str)
    favoritesChanged = Signal()
    deviceEqChanged = Signal()            # the current device's EQ settings (mode, bands, filters) changed
    outputModeChanged = Signal(str)       # "phone" | "line" for the current device
    exclusiveChanged = Signal(bool)       # exclusive mode switched on / off
    libraryChanged = Signal(object)       # (list[FolderRef], list[PlaylistRef])
    modesChanged = Signal(bool, str)      # shuffle, repeat mode ("off" | "all" | "one")
    collectionChanged = Signal(object)    # set[str]: "library", "tracks", "albums", "artists", "playlist:<id>"
    playlistsChanged = Signal()           # playlist_groups (for "Add to playlist") reloaded
    systemEqChanged = Signal()            # "Apply to all of Windows" switched, or Equalizer APO's files changed

    SYNC_INTERVAL_MS = 120_000
    APO_RETRY_MS = (300, 300, 500, 1_000, 2_000, 5_000)   # Equalizer APO's config.txt can't be read: look again
    APO_WRITE_TRIES = 20              # ... when it is to be updated: so often (every 300 ms) before saying so
    SESSION_SAVE_MS = 30_000          # while playing, remember the spot this often (survives a crash)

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
        self._pending_autoplay: bool | None = None   # a track being opened: will it start by itself?
        #: Where the remembered track (from the last run) continues when you press play; None once it has.
        self.resume_at: float | None = None
        self._resume_track: TrackRef | None = None
        self._suggest_cache: OrderedDict[str, SearchResults] = OrderedDict()
        self._preview_warned: set[str] = set()
        self._lossy_warned: set[str] = set()
        self.last_status: EngineStatus | None = None
        self.devices: list[AudioDevice] = []
        self.favorite_ids: set[str] = set()
        self.favorite_album_ids: set[str] = set()
        self.favorite_artist_ids: set[str] = set()
        self.library: tuple[list, list] = ([], [])
        self.playlist_groups: list[tuple[Any, list[PlaylistRef]]] = []
        self._busy_count = 0
        self._sync_running = False
        self._last_sync = 0.0
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(self.SYNC_INTERVAL_MS)
        self._sync_timer.timeout.connect(lambda: self.sync())
        self.queue.shuffled = bool(settings.shuffle)
        self.queue.repeat = settings.repeat == "all"
        self.queue.repeat_one = settings.repeat == "one"
        self.engine = engine_factory(self)
        self.last_status = self.engine.status()
        # loudness matching: measurements live next to the presets (data dir; a test's own folder in tests)
        self.loudness = LoudnessStore(self.presets.directory.parent / "loudness.json")
        self._analyzer = None
        self._match: tuple[str, float | None, float | None] | None = None   # this song: key, TIDAL gain, peak
        self._naming = False                   # looking up names of songs measured before titles were kept
        self.queueChanged.connect(self._measure_soon)   # (a queue changed or reordered: what's in line follows)
        self.authChanged.connect(lambda *_: self._measure_soon())   # (TIDAL songs wait for the login)
        self._unnameable: set[str] = set()
        self.match_plan: Plan | None = None
        self._eq_timer = QTimer(self)
        self._eq_timer.setSingleShot(True)
        self._eq_timer.setInterval(90)          # live EQ edits (dragging) are applied at most ~11x/s
        self._eq_timer.timeout.connect(self._apply_eq)
        # The EQ for the rest of Windows (Equalizer APO): written a moment after the EQ stops changing
        self._apo_devices: dict[str, str] | None = None
        self._sys_timer = QTimer(self)
        self._sys_timer.setSingleShot(True)
        self._sys_timer.setInterval(300)
        self._sys_timer.timeout.connect(self.write_system_eq)
        self._sys_error = ""
        self._sys_tries = 0
        self._covered = False                     # was Equalizer APO applying the EQ when it was last set?
        self._default_guid: str | None = None     # Windows' default device (when "System default device" is used)
        self.currentChanged.connect(lambda *_: self._follow_default_device())
        self._apo_watch = None
        self._apo_folder: Path | None = None
        self._apo_tries = 0
        self._apo_timer = QTimer(self)
        self._apo_timer.setSingleShot(True)
        self._apo_timer.timeout.connect(self._check_apo_config)
        if not settings.device_eq and settings.eq_preset:   # one-time migration of the old global EQ
            settings.device_eq[settings.device] = DeviceEq(enabled=settings.eq_enabled, mode="preset",
                                                           preset=settings.eq_preset).to_dict()
        self._sync_library_preset()
        self._apply_eq()
        self._session_timer = QTimer(self)
        self._session_timer.setInterval(self.SESSION_SAVE_MS)
        self._session_timer.timeout.connect(self._autosave_session)
        self._session_timer.start()
        self.restore_last_session()
        self.write_system_eq()                    # (puts TidalAPO's line back if something rewrote config.txt)
        self._watch_apo_config()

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

    def play_index(self, index: int, start: float = 0.0, autoplay: bool = True) -> None:
        track = self.queue.set_index(index)
        if track is None:
            return
        self.currentChanged.emit(index)
        self._load_gen += 1
        gen = self._load_gen
        self._pending_autoplay = autoplay
        self.busy.emit(True, f"Opening {track.display} ...")

        def done(item: PlaybackItem) -> None:
            self.busy.emit(False, "")
            if gen != self._load_gen:  # superseded by a newer request
                if item.cleanup:
                    item.cleanup()
                return
            self._pending_autoplay = None
            self.resume_at = None          # a track is open now: the remembered spot has been used (or replaced)
            info = item.stream_info
            self._match = (self.track_key(track), info.replay_gain if info else None,
                           info.peak_amplitude if info else None)
            if self.loudness_active():
                self._apply_eq()           # (this song's matching gain, set before it opens)
                self.loudnessChanged.emit()
            self.engine.load(item, start=start, autoplay=autoplay)
            self._measure_soon()

        def failed(exc: BaseException) -> None:
            self.busy.emit(False, "")
            if gen == self._load_gen:
                self._pending_autoplay = None
                self.message.emit("error", f"Cannot play '{track.display}': {user_message(exc)}")

        self._worker.run(lambda: self._resolve(track), done, failed)

    def is_playing(self) -> bool:
        """Playing, or about to start by itself. Paused or stopped -> False."""
        if self._pending_autoplay is not None:
            return self._pending_autoplay
        return self.engine.is_playing()

    def reload_current(self, autoplay: bool | None = None) -> None:
        """Reopen the current track where it is (new device/output settings). It only keeps
        playing if it was playing; a paused track stays paused."""
        st = self.last_status
        if self.queue.current() is not None:
            if autoplay is None:
                autoplay = self.is_playing()
            self.play_index(self.queue.index, start=(st.position or 0.0) if st else 0.0, autoplay=autoplay)

    def toggle_play(self) -> None:
        st = self.last_status or self.engine.status()
        if st.needs_reload:
            self.reload_current(autoplay=True)     # the play button: play
        elif not st.loaded:
            if self.queue.current() is not None:
                self.play_index(self.queue.index, start=self._resume_for_current() or 0.0)  # last run's spot
            elif self.queue.items:
                self.play_index(0)
        elif st.paused:
            self.engine.play()
        else:
            self.engine.pause()

    def next(self, auto: bool = False) -> None:
        nxt = self.queue.next_index(auto=auto)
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
        st = self.last_status
        if self._resume_for_current() is not None and not (st and st.loaded):
            self.resume_at = max(0.0, seconds)        # not opened yet: play will start from here
            return
        self.engine.seek(seconds)

    # -------------------------------------------------------- last session
    def _resume_for_current(self) -> float | None:
        cur = self.queue.current()
        return self.resume_at if self.resume_at is not None and cur is not None and cur == self._resume_track else None

    def resume_point(self) -> tuple[float, float | None] | None:
        """(position, duration) of the remembered track while it waits for play, else None."""
        st = self.last_status
        pos = self._resume_for_current()
        if pos is None or (st and st.loaded):
            return None
        return pos, self.queue.current().duration

    def session_snapshot(self) -> dict[str, Any]:
        st = self.engine.status()              # live: last_status can lag a moment behind a seek or pause
        if self.queue.current() is None:
            return {}
        if st and st.loaded and st.position is not None:
            position = float(st.position)
        else:
            position = self._resume_for_current() or 0.0
        return {"queue": self.queue.snapshot(), "position": round(position, 1), "playing": self.is_playing()}

    def save_session(self) -> None:
        self.settings.last_session = self.session_snapshot()

    def _autosave_session(self) -> None:
        if not self.is_playing():
            return
        self.save_session()
        try:
            self.settings.save()
        except Exception as exc:
            log.debug("could not save the session: %s", exc)

    def restore_last_session(self) -> bool:
        """Bring back the queue and track from the last run - shown, not playing; play continues where it was."""
        data = self.settings.last_session or {}
        if not self.queue.restore(data.get("queue")):
            return False
        cur = self.queue.current()
        pos = data.get("position")
        pos = float(pos) if isinstance(pos, (int, float)) and pos > 0 else 0.0
        if cur is not None and cur.duration and pos > cur.duration - 5:
            pos = 0.0                                  # closed at the very end: start the track over
        self.resume_at, self._resume_track = pos, cur
        self.queueChanged.emit()
        self.currentChanged.emit(self.queue.index)
        return True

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
        if playing:
            self.resume_at = None
        self.queueChanged.emit()
        if playing:
            self.stop()

    def move(self, i: int, j: int) -> None:
        self.queue.move(i, j)
        self.queueChanged.emit()

    def clear_queue(self) -> None:
        self.stop()
        self.resume_at = None
        self.queue.clear()
        self.queueChanged.emit()

    def play_tracks(self, tracks: list[TrackRef], index: int = 0, context: str = "") -> None:
        """Replace the queue with *tracks* and play from *index* (clicking a track in a list)."""
        playable = [t for t in tracks if t is not None]
        if not playable:
            return
        self.queue.replace(playable, index, context)
        self.queueChanged.emit()
        self.play_index(self.queue.index)

    def queue_tracks(self, tracks: list[TrackRef], play_next: bool = False) -> None:
        if not tracks:
            return
        if play_next and self.queue.current() is not None:
            self.queue.insert_next(list(tracks))
            self.queueChanged.emit()
        else:
            self.add_tracks(list(tracks))
        n = len(tracks)
        self.message.emit("info", f"{'Playing next' if play_next else 'Added to queue'}: "
                                  f"{tracks[0].title if n == 1 else f'{n} tracks'}")

    def tracks_for(self, ref) -> tuple[list[TrackRef], str]:
        """(tracks, context title) of an album/playlist/mix/artist/track - runs on a worker thread."""
        if isinstance(ref, TrackRef):
            return [ref], ref.title
        if isinstance(ref, AlbumRef):
            return self.tidal.album_tracks(ref.id), ref.title
        if isinstance(ref, PlaylistRef):
            return self.tidal.playlist_tracks(ref.id), ref.title
        if isinstance(ref, MixRef):
            return self.tidal.mix_tracks(ref.id), ref.title
        if isinstance(ref, ArtistRef):
            page = self.tidal.artist_page(ref.id)
            return (page.top_tracks if page else []), ref.name
        return [], ""

    def play_ref(self, ref, shuffle: bool = False) -> None:
        def done(result: tuple[list[TrackRef], str]) -> None:
            tracks, context = result
            start = 0
            if shuffle and tracks:
                import random

                self.set_shuffle(True)
                start = random.randrange(len(tracks))     # a random first song, then the rest shuffled
            self.play_tracks(tracks, start, context)
        self.fetch(lambda: self.tracks_for(ref), done, "the tracks")

    def queue_ref(self, ref) -> None:
        self.fetch(lambda: self.tracks_for(ref), lambda r: self.queue_tracks(r[0]), "the tracks")

    def set_shuffle(self, on: bool) -> None:
        self.queue.set_shuffle(bool(on))
        self.settings.shuffle = self.queue.shuffled
        self.queueChanged.emit()
        self.modesChanged.emit(self.queue.shuffled, self.queue.repeat_mode)

    def cycle_repeat(self) -> None:
        self.settings.repeat = self.queue.cycle_repeat()
        self.modesChanged.emit(self.queue.shuffled, self.queue.repeat_mode)

    # ------------------------------------------------------------ background
    def fetch(self, fn: Callable[[], Any], on_done: Callable[[Any], None], what: str = "data",
              on_error: Callable[[BaseException], None] | None = None) -> None:
        """Run a provider call on the thread pool; *on_done* gets the result on the UI thread."""
        self._busy_count += 1
        self.busy.emit(True, "Loading ...")

        def finish() -> None:
            self._busy_count = max(0, self._busy_count - 1)
            if not self._busy_count:
                self.busy.emit(False, "")

        def done(result: Any) -> None:
            finish()
            on_done(result)

        def failed(exc: BaseException) -> None:
            finish()
            if on_error is not None:
                on_error(exc)
            else:
                self.message.emit("error", f"Could not load {what}: {user_message(exc)}")

        self._worker.run(fn, done, failed)

    # --------------------------------------------------------------- library
    def load_library(self, refresh: bool = False) -> None:
        if not self.is_logged_in:
            return
        if refresh:
            self.tidal.invalidate_cache()

        def done(lib) -> None:
            self.library = lib
            self.libraryChanged.emit(lib)
        quiet = lambda what: lambda e: log.warning("%s not loaded: %s", what, user_message(e))  # noqa: E731
        self.fetch(self.tidal.library_root, done, "your playlists")
        self.fetch(self.tidal.favorite_track_ids, self._set_favorites, "your favorites", on_error=quiet("favorites"))
        self.fetch(self.tidal.favorite_album_ids, lambda ids: self._set_ids("favorite_album_ids", ids), "albums",
                   on_error=quiet("saved albums"))
        self.fetch(self.tidal.favorite_artist_ids, lambda ids: self._set_ids("favorite_artist_ids", ids), "artists",
                   on_error=quiet("followed artists"))
        self.load_playlist_groups()
        if not self._sync_timer.isActive():
            self._sync_timer.start()
        self.sync(force=True)   # first call: snapshot only

    def load_playlist_groups(self) -> None:
        def done(groups) -> None:
            self.playlist_groups = groups
            self.playlistsChanged.emit()
        self.fetch(self.tidal.all_playlists, done, "your playlists",
                   on_error=lambda e: log.warning("playlist list not loaded: %s", user_message(e)))

    def _set_ids(self, attr: str, ids: set[str]) -> None:
        setattr(self, attr, set(ids))
        self.favoritesChanged.emit()

    def editable_playlists(self) -> list[tuple[Any, list[PlaylistRef]]]:
        return [(folder, [p for p in pls if p.editable]) for folder, pls in self.playlist_groups
                if any(p.editable for p in pls)]

    def in_library(self, playlist: PlaylistRef) -> bool:
        return any(p.id == playlist.id for _f, pls in self.playlist_groups for p in pls)

    # ------------------------------------------------------------------ sync
    def sync(self, force: bool = False, min_gap: float = 30.0) -> None:
        """Ask TIDAL what changed (playlists, saved tracks/albums/artists) and refresh what is affected."""
        if not self.is_logged_in or self._sync_running:
            return
        if not force and time.monotonic() - self._last_sync < min_gap:
            return
        self._sync_running = True
        self._last_sync = time.monotonic()

        def done(changed: set[str]) -> None:
            self._sync_running = False
            if changed:
                self._apply_changes(changed)

        def failed(exc: BaseException) -> None:
            self._sync_running = False
            log.info("sync skipped: %s", user_message(exc))
        self._worker.run(self.tidal.sync_changes, done, failed)

    def _apply_changes(self, changed: set[str]) -> None:
        log.info("TIDAL changes: %s", ", ".join(sorted(changed)))
        if "library" in changed or any(c.startswith("playlist:") for c in changed):
            self.fetch(self.tidal.library_root, lambda lib: (setattr(self, "library", lib),
                                                             self.libraryChanged.emit(lib)), "your playlists")
            self.load_playlist_groups()
        if "tracks" in changed:
            self.fetch(self.tidal.favorite_track_ids, self._set_favorites, "your favorites")
        if "albums" in changed:
            self.fetch(self.tidal.favorite_album_ids, lambda ids: self._set_ids("favorite_album_ids", ids), "albums")
        if "artists" in changed:
            self.fetch(self.tidal.favorite_artist_ids, lambda ids: self._set_ids("favorite_artist_ids", ids),
                       "artists")
        self.collectionChanged.emit(set(changed))

    # ------------------------------------------------- changes made here -> TIDAL
    def add_to_playlist(self, tracks: list[TrackRef], playlist: PlaylistRef | None, new_title: str = "") -> None:
        tracks = [t for t in tracks if t.provider == "tidal"]
        if not tracks:
            self.message.emit("info", "Only TIDAL tracks can be added to TIDAL playlists.")
            return
        ids = [t.id for t in tracks]

        def run() -> tuple[PlaylistRef, int]:
            target = playlist or self.tidal.create_playlist(new_title or "New playlist")
            return target, self.tidal.add_to_playlist(target.id, ids)

        def done(result: tuple[PlaylistRef, int]) -> None:
            target, added = result
            skipped = len(ids) - added
            self.message.emit("info", f"Added {added} track{'s' if added != 1 else ''} to {target.title}"
                                      + (f" ({skipped} already in it)" if skipped > 0 else ""))
            self._apply_changes({"library", f"playlist:{target.id}"})
        self.fetch(run, done, on_error=lambda e: self.message.emit("error", f"Could not add to the playlist: "
                                                                            f"{user_message(e)}"))

    def create_playlist(self, title: str) -> None:
        def done(pl: PlaylistRef) -> None:
            self.message.emit("info", f"Created playlist {pl.title}")
            self._apply_changes({"library"})
        self.fetch(lambda: self.tidal.create_playlist(title), done,
                   on_error=lambda e: self.message.emit("error", f"Could not create the playlist: {user_message(e)}"))

    def remove_from_playlist(self, playlist: PlaylistRef, track: TrackRef, index: int) -> None:
        def done(_r: Any) -> None:
            self.message.emit("info", f"Removed {track.title} from {playlist.title}")
            self._apply_changes({f"playlist:{playlist.id}"})
        self.fetch(lambda: self.tidal.remove_from_playlist(playlist.id, track.id, index), done,
                   on_error=lambda e: self.message.emit("error", f"Could not remove the track: {user_message(e)}"))

    def _toggle(self, attr: str, item_id: str, setter: Callable[[str, bool], None], label: str,
                change: str) -> None:
        ids: set[str] = getattr(self, attr)
        add = item_id not in ids
        (ids.add if add else ids.discard)(item_id)          # optimistic
        self.favoritesChanged.emit()

        def failed(exc: BaseException) -> None:
            (ids.discard if add else ids.add)(item_id)
            self.favoritesChanged.emit()
            self.message.emit("error", f"Could not update My Collection: {user_message(exc)}")
        self.fetch(lambda: setter(item_id, add),
                   lambda _r: (self.message.emit("info", f"{'Added' if add else 'Removed'} {label}"),
                               self._apply_changes({change})), on_error=failed)

    def toggle_album_favorite(self, album: AlbumRef) -> None:
        self._toggle("favorite_album_ids", album.id, self.tidal.set_album_favorite, album.title, "albums")

    def toggle_artist_favorite(self, artist: ArtistRef) -> None:
        self._toggle("favorite_artist_ids", artist.id, self.tidal.set_artist_favorite,
                     f"{artist.name} ({'following' if artist.id not in self.favorite_artist_ids else 'unfollowed'})",
                     "artists")

    def toggle_playlist_favorite(self, playlist: PlaylistRef) -> None:
        add = not self.in_library(playlist)

        def done(_r: Any) -> None:
            self.message.emit("info", f"{'Added' if add else 'Removed'} {playlist.title}")
            self._apply_changes({"library"})
        self.fetch(lambda: self.tidal.set_playlist_favorite(playlist.id, add), done,
                   on_error=lambda e: self.message.emit("error", f"Could not update My Collection: {user_message(e)}"))

    def play_track_radio(self, track: TrackRef) -> None:
        self.fetch(lambda: [track] + self.tidal.track_radio(track.id),
                   lambda tracks: self.play_tracks(tracks, 0, f"{track.title} radio"), "the track radio")

    def share_url(self, ref: Any) -> str | None:
        return self.tidal.share_url(ref)

    def _set_favorites(self, ids: set[str]) -> None:
        self.favorite_ids = set(ids)
        self.favoritesChanged.emit()

    def is_favorite(self, track: TrackRef | None) -> bool:
        return track is not None and track.id in self.favorite_ids

    def toggle_favorite(self, track: TrackRef | None) -> None:
        if track is None or track.provider != "tidal":
            if track is not None:
                self.message.emit("info", "Only TIDAL tracks can be added to My Collection.")
            return
        add = track.id not in self.favorite_ids
        (self.favorite_ids.add if add else self.favorite_ids.discard)(track.id)   # optimistic
        self.favoritesChanged.emit()

        def failed(exc: BaseException) -> None:
            (self.favorite_ids.discard if add else self.favorite_ids.add)(track.id)
            self.favoritesChanged.emit()
            self.message.emit("error", f"Could not update My Collection: {user_message(exc)}")
        self.fetch(lambda: self.tidal.set_track_favorite(track.id, add),
                   lambda _r: self.message.emit("info", f"{'Added to' if add else 'Removed from'} My Collection: "
                                                        f"{track.title}"),
                   on_error=failed)

    # --------------------------------------------------------------------- EQ
    def _load_preset_quiet(self, name: str) -> None:
        try:
            self.preset = self.presets.load(name).preset
        except Exception as exc:
            self.preset = None
            self.message.emit("error", f"Could not load preset '{name}': {exc}")

    # Every output device has its own EQ (DeviceEq in settings.device_eq). self.preset is the
    # library preset shown in "Preset library" mode (it may carry unsaved preamp/filter edits).

    def eq_state(self) -> DeviceEq:
        return DeviceEq.from_dict(self.settings.device_eq.get(self.settings.device))

    def _store_eq(self, st: DeviceEq) -> None:
        self.settings.device_eq[self.settings.device] = st.to_dict()

    def _sync_library_preset(self) -> None:
        st = self.eq_state()
        if st.mode == "preset" and st.preset:
            if self.preset is None or self.preset.name != st.preset:
                if st.preset in self.presets.names():
                    self._load_preset_quiet(st.preset)
                else:
                    self.preset = None
        elif st.mode == "preset":
            self.preset = None

    def effective_preset(self) -> EqPreset | None:
        st = self.eq_state()
        return st.build(f"{MODE_LABELS[st.mode]} EQ", self.preset if st.mode == "preset" else None)

    # ------------------------------------------------ phone out / line out
    def output_mode(self, device: str | None = None) -> str:
        """"line" or "phone" (the default) for *device* (the current one by default)."""
        return "line" if self.settings.output_mode.get(device or self.settings.device) == "line" else "phone"

    def is_line_out(self) -> bool:
        return self.output_mode() == "line"

    def set_output_mode(self, mode: str) -> None:
        """Line out bypasses this device's EQ (and its preamp) - bit-perfect; phone out plays with it.
        The EQ itself is kept either way."""
        mode = "line" if mode == "line" else "phone"
        if mode == self.output_mode():
            return
        if mode == "line":
            self.settings.output_mode[self.settings.device] = "line"
        else:
            self.settings.output_mode.pop(self.settings.device, None)
        self._apply_eq()
        self.deviceEqChanged.emit()
        self.outputModeChanged.emit(mode)

    def eq_active(self) -> bool:
        """Is an EQ actually being applied right now (on, not flat, not in line out)?"""
        st = self.eq_state()
        preset = self.effective_preset()
        return st.enabled and not self.is_line_out() and preset is not None and not preset.is_flat

    def eq_label(self) -> str:
        st = self.eq_state()
        if not st.enabled:
            return "off"
        if st.mode == "preset":
            return self.preset.name if self.preset else "off"
        return MODE_LABELS[st.mode]

    def _apply_eq(self) -> None:
        self._eq_timer.stop()
        st = self.eq_state()
        preset = self.effective_preset()
        enabled = st.enabled and not self.is_line_out() and preset is not None and not preset.is_flat
        # In shared mode the audio passes through Windows' audio engine, where Equalizer APO applies this
        # same EQ when "all of Windows" is on: then TidalAPO leaves it out (applied once, never twice).
        # Exclusive mode bypasses Equalizer APO, so there TidalAPO always applies it itself.
        self._covered = not self.settings.exclusive and self.system_eq_covers()
        own = enabled and not self._covered
        # (matching follows the EQ you hear - TidalAPO's own, or the same one applied by Equalizer APO)
        self.engine.set_eq(preset, own, self._match_gain(preset if enabled else None))
        self.eqChanged.emit(preset, enabled)
        if hasattr(self, "_sys_timer"):
            self._sys_timer.start()

    # ------------------------------------------------ all of Windows (Equalizer APO)
    def apo_devices(self, refresh: bool = False) -> dict[str, str]:
        """Playback devices Equalizer APO is installed on: {endpoint GUID: name}."""
        if self._apo_devices is None or refresh:
            self._apo_devices = system_eq.apo_devices()
        return self._apo_devices

    def play_guid(self, device: str | None = None) -> str | None:
        """The endpoint GUID *device* (the current one by default) plays on: "System default device" plays on
        Windows' default one."""
        device = device or self.settings.device
        if device != "auto":
            return system_eq.device_guid(device)
        if self._default_guid is None:
            self._default_guid = system_eq.default_device_guid()
        return self._default_guid

    def _follow_default_device(self) -> None:
        """With "System default device", Windows' default may have changed since the last song: the EQ follows."""
        if self.settings.device != "auto" or not self.settings.system_eq:
            return
        before, self._default_guid = self._default_guid, None
        if self.play_guid() != before:
            self._apply_eq()

    def system_eq_covers(self, device: str | None = None) -> bool:
        """Does Equalizer APO apply this device's EQ to Windows' audio (shared mode, other apps)? Only if it is
        really there: when its files couldn't be written, TidalAPO keeps applying the EQ itself."""
        folder = system_eq.config_dir() if self.settings.system_eq else None
        guid = self.play_guid(device) if folder is not None else None
        if guid is None or guid not in self.apo_devices():
            return False
        try:
            return system_eq.in_place(folder, guid)
        except OSError:                           # (being saved by another program: as it was)
            return self._covered

    def set_system_eq(self, on: bool) -> None:
        self.settings.system_eq = bool(on)
        self._default_guid = None
        self.apo_devices(refresh=True)
        if on:                                    # (never without an EQ in between: its preamp would be missing)
            self.write_system_eq()
            self._apply_eq()
        else:
            self._apply_eq()
            self.write_system_eq()
        self.systemEqChanged.emit()

    def system_eq_error(self) -> str:
        return self._sys_error

    def _device_key(self, guid: str) -> str:
        """The device id TidalAPO uses for an Equalizer APO device (its settings may spell it differently)."""
        if self.settings.device == "auto" and guid == self.play_guid():
            return "auto"
        for key in [self.settings.device, *self.settings.device_eq, *self.settings.output_mode]:
            if system_eq.device_guid(key) == guid:
                return key
        return f"wasapi/{guid}"

    def _system_preset(self, device: str) -> tuple[EqPreset | None, str]:
        """(the EQ *device* plays with, or None, and a label for it): what Equalizer APO should apply."""
        st = DeviceEq.from_dict(self.settings.device_eq.get(device))
        if self.output_mode(device) == "line":
            return None, "line out"
        if not st.enabled:
            return None, "EQ off"
        if device == self.settings.device:
            preset = self.effective_preset()
        else:
            library = None
            if st.mode == "preset" and st.preset in self.presets.names():
                try:
                    library = self.presets.load(st.preset).preset
                except Exception:
                    library = None
            preset = st.build(f"{MODE_LABELS[st.mode]} EQ", library)
        if preset is None or preset.is_flat:
            return None, "flat"
        return preset, (st.preset or preset.name) if st.mode == "preset" else MODE_LABELS[st.mode]

    def write_system_eq(self) -> None:
        """Bring Equalizer APO's TidalAPO.txt (and the Include line) in step with the EQ - or take them out
        when "all of Windows" is off. Only TidalAPO's own line and file are ever touched."""
        self._sys_timer.stop()
        folder = system_eq.config_dir()
        if folder is None:
            return
        try:
            if not self.settings.system_eq:
                system_eq.uninstall(folder)
                self._sys_error, self._sys_tries = "", 0
                return
            sections = []
            for guid, name in sorted(self.apo_devices().items()):
                preset, what = self._system_preset(self._device_key(guid))
                sections.append(system_eq.Section(guid, f"{name} - {what}", preset))
            if system_eq.install(folder, system_eq.render(sections)):
                log.info("Equalizer APO: TidalAPO.txt updated (%d device(s))", len(sections))
            self._sys_error, self._sys_tries = "", 0
            self._apo_tries = 0                   # (it can be read again: the next hiccup is looked at soon)
        except OSError as exc:
            if isinstance(exc, system_eq.ConfigBusy):      # another program is saving it: over in a moment
                self._sys_tries += 1
                if self._sys_tries < self.APO_WRITE_TRIES:
                    self._sys_timer.start()
                    return
                self._sys_tries = 0
                self._apo_timer.start(self.APO_RETRY_MS[-1])       # (done as soon as it can be read again)
            msg = f"Could not update Equalizer APO's config ({folder}): {exc}"
            if msg != self._sys_error:
                self.message.emit("error", msg)
            self._sys_error = msg
        if not self.settings.exclusive and self.system_eq_covers() != self._covered:
            self._apply_eq()                      # Equalizer APO has the EQ now (or no longer): applied once
        self.systemEqChanged.emit()

    def _watch_apo_config(self) -> None:
        """Peace or Equalizer APO's editor may rewrite config.txt: put TidalAPO's line back when it goes."""
        self._apo_folder = system_eq.config_dir()
        if self._apo_folder is None:
            return
        from PySide6.QtCore import QFileSystemWatcher

        self._apo_watch = QFileSystemWatcher([str(self._apo_folder / "config.txt")], self)
        self._apo_watch.fileChanged.connect(lambda _path: self._check_apo_config())

    def _check_apo_config(self) -> None:
        """config.txt changed. While the other program is still saving it, it can be locked or missing for a
        moment: look again soon, or the line would stay gone."""
        self._apo_timer.stop()
        if self._apo_watch is None or not self._apo_folder.is_dir():         # (Equalizer APO was uninstalled)
            return
        path = self._apo_folder / "config.txt"
        try:
            present = system_eq.include_present(self._apo_folder)
        except OSError as exc:
            log.debug("Equalizer APO's config.txt can't be read just now: %s", redact(exc))
            self._apo_timer.start(self.APO_RETRY_MS[min(self._apo_tries, len(self.APO_RETRY_MS) - 1)])
            self._apo_tries += 1
            return
        self._apo_tries = 0
        if str(path) not in self._apo_watch.files():          # (replaced, not edited: watch the new file)
            self._apo_watch.addPath(str(path))
        if (self.settings.system_eq and not present) or self._sys_error:
            self._sys_timer.start()               # (writes it, and checks who applies the EQ)
        self.systemEqChanged.emit()

    # ------------------------------------------------ loudness matching
    @staticmethod
    def track_key(track: TrackRef) -> str:
        return f"{track.provider}:{track.id}"

    def loudness_active(self) -> bool:
        """Matching is on - and this device isn't in line out (bit-perfect: nothing changes the music)."""
        return bool(self.settings.loudness_match) and not self.is_line_out()

    def _match_gain(self, eq: EqPreset | None) -> float:
        """The current song's matching gain, for EQ *eq*: the one you hear (whoever applies it), or None."""
        self.match_plan = None
        if not self.loudness_active() or self._match is None:
            return 0.0
        key, tidal_gain, tidal_peak = self._match
        self.match_plan = self.loudness.plan(key, eq_signature(eq), eq.preamp_db if eq else 0.0,
                                             self.settings.loudness_target, tidal_gain, tidal_peak)
        return self.match_plan.gain_db

    def _heard_eq(self) -> EqPreset | None:
        """The EQ you hear now (None: none). In shared mode with "all of Windows" on, Equalizer APO applies it
        instead of TidalAPO - the same EQ, so loudness matching must count it all the same (it didn't: shared
        mode then played ~5 dB quieter than exclusive)."""
        st = self.eq_state()
        preset = self.effective_preset()
        if not (st.enabled and not self.is_line_out() and preset is not None and not preset.is_flat):
            return None
        return preset

    #: Songs kept waiting to be measured (the playing one first); and how far down the play queue to look.
    MEASURE_AHEAD, MEASURE_LOOK = 3, 200

    def _measure_soon(self) -> None:
        """Keep the background measuring busy: the playing song first, then the next play-queue songs not
        measured yet (through the EQ you hear) - up to MEASURE_AHEAD in line at a time. Called when a song
        starts, when one finishes measuring and when the queue changes, so it works its way down the queue."""
        if not self.loudness_active():
            return
        eq = self._heard_eq()
        sig, filters = eq_signature(eq), filters_only(eq)
        if self._analyzer is None:
            from tidalapo.audio.loudness import Analyzer
            from tidalapo.audio.mpv_loader import import_mpv

            try:
                self._analyzer = Analyzer(import_mpv(), self.loudness,
                                          lambda key: self._dispatch.call.emit(self._measured, key),
                                          lambda key: self._dispatch.call.emit(self._measuring, key))
            except Exception:
                log.info("loudness analysis unavailable", exc_info=True)
                return
        an = self._analyzer
        cur = self.queue.current()
        tidal_ok = self.is_logged_in            # (at startup the queue is back before the login: those wait for it)
        busy = an.current
        jobs: list[Job] = []
        for t in [cur, *self.queue.upcoming()[:self.MEASURE_LOOK]] if cur else self.queue.upcoming()[:self.MEASURE_LOOK]:
            if len(jobs) >= self.MEASURE_AHEAD:
                break
            key = self.track_key(t)
            if (t.provider == "tidal" and not tidal_ok) or self.loudness.has(key, sig) \
                    or (busy is not None and (busy.key, busy.sig) == (key, sig)):
                continue
            jobs.append(Job(key, lambda t=t: self._resolve(t), filters, sig, title=t.title, artist=t.artist))
        an.follow(jobs)                         # (the playing song first; songs no longer coming up leave the line)

    def _name_unknown_songs(self) -> None:
        """Songs measured before titles were kept show as "TIDAL track <id>": look their names up on TIDAL
        (in the background, 25 at a time) and keep them."""
        from tidalapo.providers.base import AuthState

        if self._naming or self.tidal.auth_state() is not AuthState.LOGGED_IN:
            return
        missing = [k for k in self.loudness.unnamed() if k.startswith("tidal:") and k not in self._unnameable][:25]
        if not missing:
            return
        self._naming = True

        def fetch() -> dict[str, tuple[str, str] | None]:
            names: dict[str, tuple[str, str] | None] = {}
            for key in missing:
                try:
                    t = self.tidal.track(key.split(":", 1)[1])
                    names[key] = (t.title, t.artist)
                except Exception:
                    names[key] = None
            return names

        def done(names: dict[str, tuple[str, str] | None]) -> None:
            self._naming = False
            for key, name in names.items():
                if name and name[0]:
                    self.loudness.set_name(key, *name)
                else:
                    self._unnameable.add(key)          # (gone from TIDAL: keep its id; tried again next start)
            self.loudness.save()
            self.loudnessChanged.emit()

        def failed(_exc: BaseException) -> None:
            self._naming = False

        self._worker.run(fetch, done, failed)

    def _measuring(self, key: str) -> None:
        self._measure_soon()                         # (a song left the line for measuring: the next one joins)
        self.loudnessChanged.emit()

    def _measured(self, key: str) -> None:
        if self._match is not None and key == self._match[0]:
            self._match_gain(self._heard_eq())       # (status only: the gain changes with the next song)
        self._measure_soon()                         # (the next one in line)
        self.loudnessChanged.emit()

    def set_loudness_match(self, on: bool) -> None:
        self.settings.loudness_match = bool(on)
        self._apply_eq()
        self._measure_soon()
        self.loudnessChanged.emit()

    def set_loudness_target(self, lufs: float) -> None:
        self.settings.loudness_target = float(lufs)
        self._apply_eq()
        self.loudnessChanged.emit()

    def loudness_measured_count(self) -> int:
        return len(self.loudness.tracks)

    def loudness_overview(self, limit: int = 500) -> dict[str, Any]:
        """For the Loudness tab, three separate lists: "now" (the song being measured, with its progress, or
        None), "in_line" (waiting to be measured, in order) and "measured" (every song measured so far, newest
        first: its loudness as heard and gain for the current EQ; "exact" False when it wasn't measured through
        this EQ, so those are estimates) - plus "unscheduled": play-queue songs not measured or in line yet."""
        eq = self._heard_eq()
        sig, preamp, target = eq_signature(eq), (eq.preamp_db if eq else 0.0), self.settings.loudness_target
        an = self._analyzer
        names = {self.track_key(t): (t.title, t.artist) for t in [self.queue.current(), *self.queue.upcoming()]
                 if t is not None}
        playing = self._match[0] if self._match else None

        def name(key: str, title: str = "", artist: str = "") -> tuple[str, str]:
            e = self.loudness.get(key) or {}
            t, a = names.get(key, ("", ""))
            return (title or e.get("title") or t or f"TIDAL track {key.split(':', 1)[-1]}",
                    artist or e.get("artist") or a)

        now = None
        job = getattr(an, "current", None) if an else None
        if job is not None:
            t, a = name(job.key, job.title, job.artist)
            now = {"key": job.key, "title": t, "artist": a, "progress": an.progress}
        in_line = [dict(zip(("key", "title", "artist"), (j.key, *name(j.key, j.title, j.artist))))
                   for j in (an.in_line() if an else [])]
        measured = []
        for key in reversed(list(self.loudness.tracks)):
            if len(measured) >= limit:
                break
            plan = self.loudness.plan(key, sig, preamp, target)
            t, a = name(key)
            measured.append({"key": key, "title": t, "artist": a, "heard": plan.heard_lufs, "gain": plan.gain_db,
                             "exact": self.loudness.has(key, sig), "playing": key == playing})
        self._name_unknown_songs()
        busy = {now["key"]} if now else set()
        waiting = {r["key"] for r in in_line}
        unscheduled = sum(1 for key in names if key not in busy and key not in waiting
                          and not self.loudness.has(key, sig))
        return {"now": now, "in_line": in_line, "measured": measured, "unscheduled": unscheduled}

    def loudness_busy(self) -> bool:
        return bool(self._analyzer and self._analyzer.busy_with)

    def _apply_eq_soon(self, live: bool) -> None:
        if live:
            if not self._eq_timer.isActive():
                self._eq_timer.start()
        else:
            self._apply_eq()

    def _edit_eq(self, change: Callable[[DeviceEq], None], live: bool = False, enable: bool = True) -> None:
        st = self.eq_state()
        change(st)
        if enable:
            st.enabled = True        # editing an EQ means you want to hear it
        self._store_eq(st)
        self._apply_eq_soon(live)
        if not live:
            self.deviceEqChanged.emit()

    def set_eq_mode(self, mode: str) -> None:
        def change(st: DeviceEq) -> None:
            st.mode = mode
        self._edit_eq(change, enable=False)
        self._sync_library_preset()
        self._apply_eq()
        self.deviceEqChanged.emit()

    def set_graphic_gain(self, mode: str, index: int, gain_db: float, live: bool = False) -> None:
        def change(st: DeviceEq) -> None:
            bands = getattr(st, mode)
            bands[index] = round(float(gain_db), 2)
            st.mode = mode
        self._edit_eq(change, live)

    def set_graphic_gains(self, mode: str, gains: list[float]) -> None:
        def change(st: DeviceEq) -> None:
            setattr(st, mode, [round(float(g), 2) for g in gains])
            st.mode = mode
        self._edit_eq(change)

    def set_param_filters(self, filters: list[ParamFilter], live: bool = False) -> None:
        def change(st: DeviceEq) -> None:
            st.set_param_filters(filters)
            st.mode = "parametric"
        self._edit_eq(change, live)

    def set_mode_preamp(self, preamp_db: float) -> None:
        st = self.eq_state()
        if st.mode == "preset":
            self.set_preamp(preamp_db)
            return

        def change(s: DeviceEq) -> None:
            s.preamp[s.mode] = round(float(preamp_db), 2)
        self._edit_eq(change, enable=False)

    def auto_preamp(self) -> float:
        """Set the preamp so the EQ cannot boost above 0 dBFS (at the current or 48 kHz rate)."""
        preset = self.effective_preset()
        if preset is None:
            return 0.0
        rate = (self.last_status.source.samplerate if self.last_status else None) or 48000
        suggested = round(min(0.0, analyse(preset.with_preamp(0.0), rate).suggested_preamp_db), 1)
        self.set_mode_preamp(suggested)
        return suggested

    def load_preset_into_parametric(self, name: str) -> list[str]:
        """Copy a library preset into the editable parametric EQ. Returns notes about skipped filters."""
        preset = self.presets.load(name).preset
        filters, skipped = filters_from_preset(preset)

        def change(st: DeviceEq) -> None:
            st.set_param_filters(filters)
            st.preamp["parametric"] = preset.preamp_db
            st.mode = "parametric"
        self._edit_eq(change)
        return skipped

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
        """Use a library preset on the current device (or none)."""
        st = self.eq_state()
        st.mode = "preset"
        st.preset = name or None
        if name:
            st.enabled = True
        self._store_eq(st)
        self.preset = None
        if name:
            self._load_preset_quiet(name)
        self.settings.eq_preset = self.preset.name if self.preset else None
        self._apply_eq()
        self.deviceEqChanged.emit()

    def set_eq_enabled(self, enabled: bool) -> None:
        st = self.eq_state()
        st.enabled = bool(enabled)
        self._store_eq(st)
        self.settings.eq_enabled = bool(enabled)
        self._apply_eq()
        self.deviceEqChanged.emit()

    def set_preamp(self, preamp_db: float) -> None:
        if self.preset is not None and abs(self.preset.preamp_db - preamp_db) > 1e-9:
            self.preset = self.preset.with_preamp(preamp_db)
            self._apply_eq()

    def set_filter_enabled(self, index: int, enabled: bool) -> None:
        if self.preset is not None:
            self.preset = self.preset.with_filter_enabled(index, enabled)
            self._apply_eq()

    def save_preset(self, name: str) -> None:
        """Save what the current device plays (any mode) to the preset library (Equalizer APO text)."""
        preset = self.effective_preset()
        if preset is None:
            return
        path = self.presets.save(preset, name)
        if self.eq_state().mode == "preset":
            self.preset = preset.with_name(path.stem)
            st = self.eq_state()
            st.preset = path.stem
            self._store_eq(st)
            self.settings.eq_preset = path.stem
        self.presetsChanged.emit(self.presets.names())
        self._apply_eq()
        self.deviceEqChanged.emit()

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
        device_changed = device is not None and device != s.device
        playing = self.is_playing()      # reopening keeps this: paused stays paused, playing keeps playing
        if device is not None:
            s.device = device
        exclusive_changed = exclusive is not None and bool(exclusive) != s.exclusive
        if exclusive is not None:
            s.exclusive = bool(exclusive)
        if device_changed or exclusive_changed:
            self._apo_devices = self._default_guid = None        # (look again: Windows' sound settings may differ now)
        if allow_resampling is not None:
            s.allow_resampling = bool(allow_resampling)
        self.engine.apply_output_settings(self.output_settings())
        if device_changed:               # each DAC has its own EQ (or none) and its own phone/line out mode
            self._sync_library_preset()
            self._apply_eq()
            self.deviceEqChanged.emit()
            self.outputModeChanged.emit(self.output_mode())
        elif exclusive_changed:          # shared mode: Equalizer APO may take over the EQ (or hand it back)
            self._apply_eq()
        if exclusive_changed:
            self.exclusiveChanged.emit(s.exclusive)
        st = self.last_status
        if st and (st.loaded or st.needs_reload) and self.queue.current() is not None:
            self.reload_current(autoplay=playing)

    def probe_devices(self) -> None:
        def run():
            from tidalapo.audio.wasapi_probe import probe_devices
            return probe_devices()
        self._worker.run(run, self.deviceCapsReady.emit,
                         lambda e: self.message.emit("error", f"Device probe failed: {user_message(e)}"))

    # ------------------------------------------------------------------ TIDAL
    def _emit_auth(self) -> None:
        self.authChanged.emit(self.tidal.auth_state().value, self.tidal.account_summary())

    def resume_playback_when_ready(self) -> None:
        """After a zoom restart: play the remembered track on from where it was, once it can be opened
        (a TIDAL track needs the login, which is restored in the background)."""
        cur = self.queue.current()
        if cur is None:
            return
        if cur.provider == "tidal" and not self.is_logged_in:
            self._resume_on_login = True
        else:
            self.toggle_play()

    def restore_tidal(self) -> None:
        def done(ok: bool) -> None:
            self._emit_auth()
            if ok:
                self.message.emit("info", "TIDAL session restored.")
                self.load_library()
                if getattr(self, "_resume_on_login", False):
                    self._resume_on_login = False
                    self.toggle_play()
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
        if ok:
            self.load_library()

    def _login_failed(self, exc: BaseException) -> None:
        self._emit_auth()
        self.message.emit("error", f"TIDAL login failed: {user_message(exc)}")

    def logout(self) -> None:
        self.tidal.logout()
        self._sync_timer.stop()
        self.favorite_ids = set()
        self.favorite_album_ids, self.favorite_artist_ids = set(), set()
        self.playlist_groups = []
        self.library = ([], [])
        self.favoritesChanged.emit()
        self.libraryChanged.emit(self.library)
        self._emit_auth()
        self.message.emit("info", "Logged out of TIDAL (session removed from the credential store).")

    def search(self, query: str) -> None:
        if not query.strip():
            return
        self.remember_search(query)
        self.busy.emit(True, f"Searching '{query}' ...")
        self._worker.run(lambda: self.tidal.search(query), lambda r: (self.busy.emit(False, ""), self.searchFinished.emit(r)),
                         lambda e: (self.busy.emit(False, ""), self.message.emit("error", f"Search failed: {user_message(e)}")))

    def remember_search(self, query: str) -> None:
        q = query.strip()
        recent = [r for r in self.settings.recent_searches if r.casefold() != q.casefold()]
        self.settings.recent_searches = [q] + recent[:RECENT_SEARCHES - 1]

    def forget_search(self, query: str) -> None:
        self.settings.recent_searches = [r for r in self.settings.recent_searches if r != query]

    def suggest(self, query: str) -> None:
        """Search-as-you-type: results arrive via suggestionsReady (cached, so backspacing is instant)."""
        q = query.strip()
        if len(q) < 2 or not self.is_logged_in:
            return
        key = q.casefold()
        if key in self._suggest_cache:
            self._suggest_cache.move_to_end(key)
            self.suggestionsReady.emit(q, self._suggest_cache[key])
            return

        def done(r: SearchResults) -> None:
            self._suggest_cache[key] = r
            while len(self._suggest_cache) > 60:
                self._suggest_cache.popitem(last=False)
            self.suggestionsReady.emit(q, r)

        self._worker.run(lambda: self.tidal.suggest(q), done, lambda e: log.debug("suggestions failed: %s", e))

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
        self._sync_timer.stop()
        if self._sys_timer.isActive():            # an EQ change of the last moment: Equalizer APO gets it too
            self.write_system_eq()
        self._sys_timer.stop()
        self._apo_timer.stop()
        self._apo_watch = None                    # (nothing is written any more from here on)
        self._session_timer.stop()
        self.save_session()                    # what was playing, the queue and the spot -> next launch
        try:
            self.settings.save()
        except Exception as exc:
            log.warning("could not save settings: %s", exc)
        self.engine.shutdown()
        if self._analyzer is not None:
            self._analyzer.shutdown()
        self._worker.wait_all(2000)
        self.tidal.shutdown()

    @property
    def is_logged_in(self) -> bool:
        return self.tidal.auth_state() is AuthState.LOGGED_IN
