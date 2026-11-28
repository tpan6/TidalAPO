"""Streaming provider interface.

The UI, queue and playback engine only talk to this interface. The (unofficial)
TIDAL integration lives entirely in :mod:`tidalapo.providers.tidal_unofficial`
and can be replaced without touching anything else.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum

from tidalapo.audio.engine import PlaybackItem


class ProviderError(Exception):
    """User-presentable provider failure (message must not contain secrets)."""


class NotLoggedInError(ProviderError):
    pass


class StreamUnavailableError(ProviderError):
    pass


class DrmProtectedError(StreamUnavailableError):
    """The service only offers this stream with DRM. It is refused, never decrypted."""


class UnsupportedStreamError(StreamUnavailableError):
    pass


class AuthState(str, Enum):
    LOGGED_OUT = "logged_out"
    PENDING = "pending"
    LOGGED_IN = "logged_in"


@dataclass(frozen=True)
class TrackRef:
    provider: str
    id: str
    title: str
    artist: str = ""
    album: str = ""
    duration: float | None = None
    quality_hint: str | None = None

    @property
    def display(self) -> str:
        return f"{self.artist} - {self.title}" if self.artist else self.title


@dataclass(frozen=True)
class AlbumRef:
    provider: str
    id: str
    title: str
    artist: str = ""
    year: int | None = None
    num_tracks: int | None = None


@dataclass(frozen=True)
class PlaylistRef:
    provider: str
    id: str
    title: str
    owner: str = ""
    num_tracks: int | None = None


@dataclass
class SearchResults:
    tracks: list[TrackRef] = field(default_factory=list)
    albums: list[AlbumRef] = field(default_factory=list)
    playlists: list[PlaylistRef] = field(default_factory=list)


@dataclass(frozen=True)
class LoginChallenge:
    kind: str                  # "device_code" | "pkce"
    url: str                   # page the user opens in their browser
    user_code: str | None
    expires_in: float | None
    instructions: str


class StreamingProvider(ABC):
    name: str = "provider"
    #: False for integrations that use non-public APIs.
    is_official: bool = False

    @abstractmethod
    def auth_state(self) -> AuthState: ...

    @abstractmethod
    def restore_session(self) -> bool: ...

    @abstractmethod
    def start_device_login(self) -> tuple[LoginChallenge, "Future[bool]"]: ...

    @abstractmethod
    def start_pkce_login(self) -> LoginChallenge: ...

    @abstractmethod
    def complete_pkce_login(self, redirect_url: str) -> bool: ...

    @abstractmethod
    def logout(self) -> None: ...

    @abstractmethod
    def account_summary(self) -> str: ...

    @abstractmethod
    def search(self, query: str, limit: int = 25) -> SearchResults: ...

    @abstractmethod
    def album_tracks(self, album_id: str) -> list[TrackRef]: ...

    @abstractmethod
    def playlist_tracks(self, playlist_id: str) -> list[TrackRef]: ...

    @abstractmethod
    def user_playlists(self) -> list[PlaylistRef]: ...

    @abstractmethod
    def resolve(self, track: TrackRef) -> PlaybackItem: ...

    def shutdown(self) -> None:  # pragma: no cover - optional
        pass
