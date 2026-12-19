"""The keyboard's media keys (Fn + play/pause, next, previous) and the system's media controls.

* Windows: System Media Transport Controls - the media keys reach TidalAPO even when it is minimized or
  another window has focus, and the song (title, artist, album, cover) shows in Windows' media pop-up
  (volume flyout / Quick Settings / lock screen) with play/pause/next/previous buttons. Plain ctypes + COM,
  like taskbar.py: ISystemMediaTransportControlsInterop::GetForWindow, then the WinRT interfaces by vtable
  (slots and IDs as in the Windows SDK's windows.media.h / SystemMediaTransportControlsInterop.h).
* macOS: MPRemoteCommandCenter + MPNowPlayingInfoCenter (PyObjC's MediaPlayer framework) - the media keys,
  Control Center's Now Playing and the Touch Bar.
* Otherwise (or if those aren't available): the media keys while TidalAPO's window has focus.

Everything here is optional: failures are logged at debug level and never stop the player.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import POINTER, byref, c_int, c_int64, c_ubyte, c_uint, c_void_p
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

# Windows.Media (windows.media.h, SDK 10.0.19041)
IID_INTEROP = "ddb0472d-c911-4a1f-86d9-dc3d71a95f5a"           # ISystemMediaTransportControlsInterop
IID_SMTC = "99fa3ff4-1742-42a6-902e-087d41f965ec"              # ISystemMediaTransportControls
IID_HANDLER = "0557e996-7b23-5bae-aa81-ea0d671143a4"           # TypedEventHandler<SMTC, ButtonPressedEventArgs>
IID_MUSIC2 = "00368462-97d3-44b9-b00f-008afcefaf18"            # IMusicDisplayProperties2 (album title)
IID_STREAMREF_STATICS = "857309dc-3fbf-4e7d-986f-ef3b1a07a964"  # IRandomAccessStreamReferenceStatics
IID_URI_FACTORY = "44a9796f-723e-4fdf-a218-033e75b0c084"       # IUriRuntimeClassFactory
IID_IUNKNOWN = "00000000-0000-0000-c000-000000000046"
IID_IAGILE = "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90"
# ISystemMediaTransportControls slots
_PUT_STATUS, _GET_UPDATER, _PUT_ENABLED = 7, 8, 11
_PUT_PLAY, _PUT_STOP, _PUT_PAUSE, _PUT_PREV, _PUT_NEXT = 13, 15, 17, 25, 27
_ADD_PRESSED, _REMOVE_PRESSED = 32, 33
# DisplayUpdater / MusicDisplayProperties(2) / ButtonPressedEventArgs / statics slots
_PUT_TYPE, _PUT_THUMB, _GET_MUSIC, _CLEAR, _UPDATE = 7, 11, 12, 16, 17
_PUT_TITLE, _PUT_ARTIST, _PUT_ALBUM_TITLE = 7, 11, 7
_GET_BUTTON = 6
_CREATE_FROM_URI, _CREATE_URI = 7, 6
STATUS = {"closed": 0, "stopped": 2, "playing": 3, "paused": 4}
BUTTONS = {0: "play", 1: "pause", 2: "stop", 6: "next", 7: "previous"}
MUSIC = 1
S_OK, E_NOINTERFACE = 0, 0x80004002


class MediaControls(QObject):
    """Media keys + the system's media controls for *window*."""

    pressed = Signal(str)        # "play" | "pause" | "stop" | "next" | "previous" (from any thread)

    def __init__(self, window: QWidget, actions: dict[str, Callable[[], None]]) -> None:
        super().__init__(window)
        self.window = window
        self._actions = actions          # "play", "pause", "toggle", "stop", "next", "previous"
        self.pressed.connect(self._run, Qt.ConnectionType.QueuedConnection)   # (Windows calls from a pool thread)
        self.active = False              # the system's controls are hooked up (else: keys while focused)
        self._smtc = c_void_p()
        self._token = c_int64(0)
        self._handler = None
        self._mac = None
        self._shortcuts: list[QShortcut] = []
        self._state = ""
        self._track: tuple = ()

    # ------------------------------------------------------------------ setup
    def attach(self) -> bool:
        """Hook up the system's media controls (needs the window's native handle: call once it is shown)."""
        try:
            if sys.platform == "win32":
                self.active = self._attach_windows()
            elif sys.platform == "darwin":
                self.active = self._attach_mac()
        except Exception:
            log.debug("system media controls unavailable", exc_info=True)
            self.active = False
        if not self.active:
            self._attach_shortcuts()
            return False
        state, track = self._state, self._track      # (set before the window existed: show it now)
        self._state, self._track = "", ()
        if state:
            self.set_state(state)
        if track:
            self.set_track(*track)
        return True

    def _run(self, button: str) -> None:
        fn = self._actions.get(button)
        if fn is not None:
            fn()

    def _attach_shortcuts(self) -> None:
        """Fallback: the media keys while the window has focus."""
        for key, button in ((Qt.Key.Key_MediaTogglePlayPause, "toggle"), (Qt.Key.Key_MediaPlay, "play"),
                            (Qt.Key.Key_MediaPause, "pause"), (Qt.Key.Key_MediaStop, "stop"),
                            (Qt.Key.Key_MediaNext, "next"), (Qt.Key.Key_MediaPrevious, "previous")):
            sc = QShortcut(QKeySequence(key), self.window, context=Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(lambda b=button: self._run(b))
            self._shortcuts.append(sc)

    # ------------------------------------------------------------------ state
    def set_state(self, state: str) -> None:
        """"playing", "paused", "stopped" or "closed" (nothing loaded)."""
        if state == self._state:
            return
        self._state = state
        if not self.active:
            return
        try:
            if self._smtc.value:
                self._call(self._smtc, _PUT_STATUS, (c_int,), STATUS.get(state, 0))
            elif self._mac is not None:
                self._mac.set_state(state)
        except Exception:
            log.debug("could not update the media controls", exc_info=True)

    def set_track(self, title: str, artist: str, album: str = "", cover_url: str | None = None,
                  duration: float | None = None) -> None:
        """What the system's media pop-up shows (empty title: nothing)."""
        track = (title, artist, album, cover_url, duration)
        if track == self._track:
            return
        self._track = track
        if not self.active:
            return
        try:
            if self._smtc.value:
                self._show_windows(title, artist, album, cover_url)
            elif self._mac is not None:
                self._mac.set_track(title, artist, album, duration)
        except Exception:
            log.debug("could not update the media controls", exc_info=True)

    def close(self) -> None:
        try:
            if self._smtc.value:
                self._call(self._smtc, _PUT_STATUS, (c_int,), STATUS["closed"])
                if self._token.value:
                    self._call(self._smtc, _REMOVE_PRESSED, (c_int64,), self._token.value)
                self._release(self._smtc)
                self._smtc = c_void_p()
            if self._mac is not None:
                self._mac.close()
                self._mac = None
        except Exception:
            log.debug("could not close the media controls", exc_info=True)
        self.active = False

    # ------------------------------------------------------------------ Windows
    @staticmethod
    def _call(obj: c_void_p, index: int, argtypes: tuple, *args) -> int:
        from tidalapo.winshell import _call

        hr = _call(obj, index, argtypes, *args)
        if hr & 0x80000000:
            raise OSError(f"COM call {index} failed: 0x{hr:08x}")
        return hr

    @staticmethod
    def _release(obj: c_void_p) -> None:
        from tidalapo.winshell import _release

        _release(obj)

    @staticmethod
    def _hstring(text: str) -> c_void_p:
        h = c_void_p()
        combase = ctypes.windll.combase
        combase.WindowsCreateString.argtypes = [ctypes.c_wchar_p, c_uint, POINTER(c_void_p)]
        if combase.WindowsCreateString(text, len(text), byref(h)) & 0xFFFFFFFF:
            raise OSError("WindowsCreateString failed")
        return h

    @staticmethod
    def _free(h: c_void_p) -> None:
        if h.value:
            ctypes.windll.combase.WindowsDeleteString.argtypes = [c_void_p]
            ctypes.windll.combase.WindowsDeleteString(h)

    def _factory(self, class_name: str, iid: str) -> c_void_p:
        from tidalapo.winshell import GUID, make_guid

        combase = ctypes.windll.combase
        combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]
        name = self._hstring(class_name)
        out = c_void_p()
        try:
            hr = combase.RoGetActivationFactory(name, byref(make_guid(iid)), byref(out)) & 0xFFFFFFFF
        finally:
            self._free(name)
        if hr:
            raise OSError(f"RoGetActivationFactory({class_name}) failed: 0x{hr:08x}")
        return out

    def _attach_windows(self) -> bool:
        from tidalapo.winshell import GUID, make_guid

        interop = self._factory("Windows.Media.SystemMediaTransportControls", IID_INTEROP)
        try:
            self._call(interop, 6, (c_void_p, POINTER(GUID), POINTER(c_void_p)),   # GetForWindow
                       c_void_p(int(self.window.winId())), byref(make_guid(IID_SMTC)), byref(self._smtc))
        finally:
            self._release(interop)
        try:
            for slot in (_PUT_ENABLED, _PUT_PLAY, _PUT_PAUSE, _PUT_STOP, _PUT_NEXT, _PUT_PREV):
                self._call(self._smtc, slot, (c_ubyte,), 1)
            self._handler = _ButtonHandler(lambda button: self.pressed.emit(button))
            self._call(self._smtc, _ADD_PRESSED, (c_void_p, POINTER(c_int64)), self._handler.pointer,
                       byref(self._token))
            self._call(self._smtc, _PUT_STATUS, (c_int,), STATUS["closed"])
        except Exception:
            self._release(self._smtc)
            self._smtc = c_void_p()
            raise
        return True

    def _show_windows(self, title: str, artist: str, album: str, cover_url: str | None) -> None:
        from tidalapo.winshell import GUID, make_guid

        updater, music, music2 = c_void_p(), c_void_p(), c_void_p()
        try:
            self._call(self._smtc, _GET_UPDATER, (POINTER(c_void_p),), byref(updater))
            if not title:
                self._call(updater, _CLEAR, ())
                self._call(updater, _UPDATE, ())
                return
            self._call(updater, _PUT_TYPE, (c_int,), MUSIC)
            self._call(updater, _GET_MUSIC, (POINTER(c_void_p),), byref(music))
            for slot, text in ((_PUT_TITLE, title), (_PUT_ARTIST, artist)):
                h = self._hstring(text)
                try:
                    self._call(music, slot, (c_void_p,), h)
                finally:
                    self._free(h)
            from tidalapo.winshell import _call as raw_call

            if not raw_call(music, 0, (POINTER(GUID), POINTER(c_void_p)), byref(make_guid(IID_MUSIC2)),
                            byref(music2)):                                          # QueryInterface
                h = self._hstring(album)
                try:
                    self._call(music2, _PUT_ALBUM_TITLE, (c_void_p,), h)
                finally:
                    self._free(h)
            thumb = self._thumbnail(cover_url)
            try:
                self._call(updater, _PUT_THUMB, (c_void_p,), thumb)
            finally:
                self._release(thumb)                   # (the updater keeps its own reference)
            self._call(updater, _UPDATE, ())
        finally:
            for obj in (music2, music, updater):
                self._release(obj)

    def _thumbnail(self, url: str | None) -> c_void_p:
        """A RandomAccessStreamReference for the cover (Windows downloads it itself), or NULL."""
        if not url or not url.startswith(("http://", "https://")):
            return c_void_p()
        uri_factory = self._factory("Windows.Foundation.Uri", IID_URI_FACTORY)
        statics = self._factory("Windows.Storage.Streams.RandomAccessStreamReference", IID_STREAMREF_STATICS)
        uri, ref = c_void_p(), c_void_p()
        h = self._hstring(url)
        try:
            self._call(uri_factory, _CREATE_URI, (c_void_p, POINTER(c_void_p)), h, byref(uri))
            self._call(statics, _CREATE_FROM_URI, (c_void_p, POINTER(c_void_p)), uri, byref(ref))
        finally:
            self._free(h)
            for obj in (uri, statics, uri_factory):
                self._release(obj)
        return ref

    # ------------------------------------------------------------------ macOS
    def _attach_mac(self) -> bool:  # pragma: no cover - macOS only
        self._mac = _MacNowPlaying(lambda button: self.pressed.emit(button))
        return True


_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class _ButtonHandler:
    """A COM object implementing TypedEventHandler<SystemMediaTransportControls, ...ButtonPressedEventArgs>:
    Windows calls Invoke (on a thread-pool thread) when a media key or a pop-up button is pressed."""

    # (WINFUNCTYPE is Windows-only: elsewhere the module must still import - this class is only used on Windows)
    _QI = _WINFUNCTYPE(ctypes.c_long, c_void_p, c_void_p, POINTER(c_void_p))
    _REF = _WINFUNCTYPE(ctypes.c_ulong, c_void_p)
    _INVOKE = _WINFUNCTYPE(ctypes.c_long, c_void_p, c_void_p, c_void_p)

    def __init__(self, on_button: Callable[[str], None]) -> None:
        from tidalapo.winshell import make_guid

        self._on_button = on_button
        self._iids = {bytes(make_guid(g)) for g in (IID_IUNKNOWN, IID_IAGILE, IID_HANDLER)}

        class Vtbl(ctypes.Structure):
            _fields_ = [("QueryInterface", self._QI), ("AddRef", self._REF), ("Release", self._REF),
                        ("Invoke", self._INVOKE)]

        self._vtbl = Vtbl(self._QI(self._query), self._REF(lambda _this: 1), self._REF(lambda _this: 1),
                          self._INVOKE(self._invoke))
        self._obj = ctypes.pointer(self._vtbl)          # the object: a pointer to its vtable
        self.pointer = ctypes.cast(ctypes.pointer(self._obj), c_void_p)

    def _query(self, this, riid, ppv) -> int:
        if ctypes.string_at(riid, 16) in self._iids:
            ppv[0] = this
            return S_OK
        ppv[0] = None
        return E_NOINTERFACE - (1 << 32)               # (as a signed HRESULT)

    def _invoke(self, _this, _sender, args) -> int:
        try:
            from tidalapo.winshell import _call

            button = c_int(-1)
            if not _call(c_void_p(args), _GET_BUTTON, (POINTER(c_int),), byref(button)):
                name = BUTTONS.get(button.value)
                if name:
                    self._on_button(name)
        except Exception:
            log.debug("media key handler failed", exc_info=True)
        return S_OK


class _MacNowPlaying:  # pragma: no cover - macOS only
    """MPRemoteCommandCenter (media keys, Control Center) + MPNowPlayingInfoCenter (what's playing)."""

    def __init__(self, on_button: Callable[[str], None]) -> None:
        import MediaPlayer as mp  # PyObjC: pyobjc-framework-MediaPlayer

        self.mp = mp
        center = mp.MPRemoteCommandCenter.sharedCommandCenter()
        success = mp.MPRemoteCommandHandlerStatusSuccess

        def handler(button: str):
            def run(_event):
                on_button(button)
                return success
            return run

        self._targets = []
        for command, button in ((center.playCommand(), "play"), (center.pauseCommand(), "pause"),
                                (center.togglePlayPauseCommand(), "toggle"), (center.stopCommand(), "stop"),
                                (center.nextTrackCommand(), "next"), (center.previousTrackCommand(), "previous")):
            command.setEnabled_(True)
            self._targets.append((command, command.addTargetWithHandler_(handler(button))))
        self.info = mp.MPNowPlayingInfoCenter.defaultCenter()
        self._now: dict = {}

    def set_state(self, state: str) -> None:
        mp = self.mp
        self.info.setPlaybackState_({"playing": mp.MPNowPlayingPlaybackStatePlaying,
                                     "paused": mp.MPNowPlayingPlaybackStatePaused,
                                     "stopped": mp.MPNowPlayingPlaybackStateStopped}.get(
                                         state, mp.MPNowPlayingPlaybackStateUnknown))

    def set_track(self, title: str, artist: str, album: str, duration: float | None) -> None:
        mp = self.mp
        if not title:
            self.info.setNowPlayingInfo_(None)
            return
        now = {mp.MPMediaItemPropertyTitle: title, mp.MPMediaItemPropertyArtist: artist,
               mp.MPMediaItemPropertyAlbumTitle: album}
        if duration:
            now[mp.MPMediaItemPropertyPlaybackDuration] = float(duration)
        self.info.setNowPlayingInfo_(now)

    def close(self) -> None:
        for command, target in self._targets:
            command.removeTarget_(target)
        self.info.setNowPlayingInfo_(None)
