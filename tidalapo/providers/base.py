"""Streaming provider interface.

The UI, queue and playback engine only talk to this interface. The (unofficial)
TIDAL integration lives entirely in :mod:`tidalapo.providers.tidal_unofficial`
and can be replaced without touching anything else.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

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


_SIZE_RE = re.compile(r"/(\d+)x(\d+)\.jpg$")


def sized_image(url: str | None, size: int) -> str | None:
    """Same TIDAL image at another square size (resources.tidal.com/.../320x320.jpg -> .../640x640.jpg).

    Valid sizes differ per kind: albums 80/160/320/640/1280, playlists 160/320/480/640/750/1080,
    artists 160/320/480/750 - 160, 320 and 640 (not artists) are safe for album and playlist covers.
    """
    if not url:
        return url
    return _SIZE_RE.sub(f"/{size}x{size}.jpg", url)


@dataclass(frozen=True)
class TrackRef:
    provider: str
    id: str
    title: str
    artist: str = ""
    album: str = ""
    duration: float | None = None
    quality_hint: str | None = None
    # Display metadata - not part of the track's identity (equality/hash).
    album_id: str | None = field(default=None, compare=False)
    artist_id: str | None = field(default=None, compare=False)
    cover: str | None = field(default=None, compare=False)          # cover image URL (320 px)
    explicit: bool = field(default=False, compare=False)
    date_added: datetime | None = field(default=None, compare=False)
    available: bool = field(default=True, compare=False)
    #: Every credited artist as (id, name), main artist first (``artist`` is their names joined).
    artists: tuple[tuple[str, str], ...] = field(default=(), compare=False)

    @property
    def display(self) -> str:
        return f"{self.artist} - {self.title}" if self.artist else self.title

    def artist_links(self) -> list[tuple[str | None, str]]:
        """(artist id or None, name) for each credited artist - what artist links are made of."""
        if self.artists:
            return [(aid or None, name) for aid, name in self.artists]
        return [(self.artist_id, self.artist)] if self.artist else []


_TRACK_TEXT = ("provider", "id", "title", "artist", "album", "quality_hint", "album_id", "artist_id", "cover")


def track_to_dict(t: TrackRef) -> dict[str, Any]:
    """A TrackRef as plain JSON data (to remember the queue between runs). Empty fields are left out."""
    d: dict[str, Any] = {k: getattr(t, k) for k in _TRACK_TEXT if getattr(t, k)}
    if t.duration:
        d["duration"] = float(t.duration)
    if t.explicit:
        d["explicit"] = True
    if not t.available:
        d["available"] = False
    if t.artists:
        d["artists"] = [[aid, name] for aid, name in t.artists]
    return d


def track_from_dict(d: Any) -> TrackRef | None:
    """track_to_dict() back to a TrackRef; None for anything malformed."""
    if not isinstance(d, dict) or not all(isinstance(d.get(k), str) and d.get(k) for k in ("provider", "id")):
        return None
    text = {k: d[k] for k in _TRACK_TEXT if isinstance(d.get(k), str)}
    text.setdefault("title", text["id"])
    duration = d.get("duration")
    artists = tuple((str(a[0]), str(a[1])) for a in d.get("artists") or []
                    if isinstance(a, (list, tuple)) and len(a) == 2)
    return TrackRef(**text, duration=float(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
                    explicit=d.get("explicit") is True, available=d.get("available") is not False, artists=artists)


@dataclass(frozen=True)
class AlbumRef:
    provider: str
    id: str
    title: str
    artist: str = ""
    year: int | None = None
    num_tracks: int | None = None
    cover: str | None = field(default=None, compare=False)
    artist_id: str | None = field(default=None, compare=False)
    quality: str | None = field(default=None, compare=False)
    duration: float | None = field(default=None, compare=False)
    date_added: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class PlaylistRef:
    provider: str
    id: str
    title: str
    owner: str = ""
    num_tracks: int | None = None
    cover: str | None = field(default=None, compare=False)
    duration: float | None = field(default=None, compare=False)
    description: str | None = field(default=None, compare=False)
    last_updated: datetime | None = field(default=None, compare=False)
    #: True for your own playlists (tracks can be added/removed).
    editable: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class FolderRef:
    provider: str
    id: str
    title: str
    num_items: int = 0


@dataclass(frozen=True)
class ArtistRef:
    provider: str
    id: str
    name: str
    picture: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class MixRef:
    provider: str
    id: str
    title: str
    subtitle: str = ""
    cover: str | None = field(default=None, compare=False)


@dataclass
class Shelf:
    """One row of a home/landing page: a title and its items (TrackRef/AlbumRef/PlaylistRef/ArtistRef/MixRef)."""

    title: str
    items: list[Any] = field(default_factory=list)
    kind: str = "cards"          # "cards" | "shortcuts" | "tracks"


@dataclass
class ArtistPage:
    artist: ArtistRef
    top_tracks: list[TrackRef] = field(default_factory=list)
    albums: list[AlbumRef] = field(default_factory=list)
    singles: list[AlbumRef] = field(default_factory=list)
    compilations: list[AlbumRef] = field(default_factory=list)
    similar: list[ArtistRef] = field(default_factory=list)
    bio: str = ""


def clean_bio(text: str) -> str:
    """TIDAL bios contain link markup like ``[wimpLink artistId="1"]Name[/wimpLink]`` - keep the names."""
    text = re.sub(r"\[wimpLink[^\]]*\](.*?)\[/wimpLink\]", r"\1", text or "", flags=re.S)
    return re.sub(r"<br\s*/?>", "\n", text).strip()


@dataclass
class Lyrics:
    text: str = ""
    #: (seconds, line) pairs when the service has time-synced lyrics.
    lines: list[tuple[float, str]] = field(default_factory=list)

    @property
    def synced(self) -> bool:
        return bool(self.lines)


_LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s?(.*)")


def parse_lrc(subtitles: str) -> list[tuple[float, str]]:
    """``[mm:ss.xx] line`` (LRC) -> [(seconds, line)], sorted."""
    out = []
    for raw in (subtitles or "").splitlines():
        m = _LRC.match(raw.strip())
        if m:
            out.append((int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    return sorted(out, key=lambda x: x[0])


@dataclass
class SearchResults:
    tracks: list[TrackRef] = field(default_factory=list)
    albums: list[AlbumRef] = field(default_factory=list)
    playlists: list[PlaylistRef] = field(default_factory=list)
    artists: list[ArtistRef] = field(default_factory=list)
    #: The service's single best match (any of the kinds above), when it names one.
    top_hit: Any = None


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

    def suggest(self, query: str, limit: int = 4) -> SearchResults:
        """Quick, small results while the user is still typing."""
        return self.search(query, limit)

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

    # ---- library browsing (optional; defaults mean "not available") --------------
    def library_root(self) -> tuple[list[FolderRef], list[PlaylistRef]]:
        """Playlist folders and the playlists that are not in a folder."""
        return [], self.user_playlists()

    def folder_playlists(self, folder_id: str) -> list[PlaylistRef]:
        return []

    def playlist_info(self, playlist_id: str) -> PlaylistRef | None:
        return None

    def album_info(self, album_id: str) -> AlbumRef | None:
        return None

    def artist_page(self, artist_id: str) -> ArtistPage | None:
        return None

    def mix_tracks(self, mix_id: str) -> list[TrackRef]:
        return []

    def favorite_tracks(self) -> list[TrackRef]:
        return []

    def favorite_albums(self) -> list[AlbumRef]:
        return []

    def favorite_artists(self) -> list[ArtistRef]:
        return []

    def favorite_mixes(self) -> list[MixRef]:
        return []

    def favorite_track_ids(self) -> set[str]:
        return {t.id for t in self.favorite_tracks()}

    def set_track_favorite(self, track_id: str, favorite: bool) -> None:
        raise ProviderError("Favorites are not supported by this provider.")

    def home(self) -> list[Shelf]:
        return []

    def lyrics(self, track_id: str) -> Lyrics | None:
        return None

    def track_radio(self, track_id: str) -> list[TrackRef]:
        return []

    def invalidate_cache(self) -> None:
        pass

    # ---- two-way sync with the service (optional) -----------------------------------
    def sync_changes(self) -> set[str]:
        """What changed in the account since the last call ("library", "tracks", "albums", "artists",
        "mixes", "playlist:<id>"). The first call only takes a snapshot and returns an empty set."""
        return set()

    def all_playlists(self) -> list[tuple[FolderRef | None, list[PlaylistRef]]]:
        folders, root = self.library_root()
        return [(None, root)] + [(f, self.folder_playlists(f.id)) for f in folders]

    def album_extras(self, album_id: str) -> tuple[list[AlbumRef], list[AlbumRef]]:
        """(more albums by the same artist, related albums)."""
        return [], []

    def favorite_album_ids(self) -> set[str]:
        return {a.id for a in self.favorite_albums()}

    def favorite_artist_ids(self) -> set[str]:
        return {a.id for a in self.favorite_artists()}

    def set_album_favorite(self, album_id: str, favorite: bool) -> None:
        raise ProviderError("Not supported by this provider.")

    def set_artist_favorite(self, artist_id: str, favorite: bool) -> None:
        raise ProviderError("Not supported by this provider.")

    def set_playlist_favorite(self, playlist_id: str, favorite: bool) -> None:
        raise ProviderError("Not supported by this provider.")

    def add_to_playlist(self, playlist_id: str, track_ids: list[str]) -> int:
        raise ProviderError("Not supported by this provider.")

    def remove_from_playlist(self, playlist_id: str, track_id: str, index: int) -> None:
        raise ProviderError("Not supported by this provider.")

    def create_playlist(self, title: str, folder_id: str = "root") -> PlaylistRef:
        raise ProviderError("Not supported by this provider.")

    def share_url(self, ref: Any) -> str | None:
        return None

    def profile_picture(self) -> str | None:
        return None
