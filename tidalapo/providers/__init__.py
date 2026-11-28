"""Streaming providers (local files, unofficial TIDAL)."""

from .base import (
    AlbumRef,
    AuthState,
    DrmProtectedError,
    LoginChallenge,
    NotLoggedInError,
    PlaylistRef,
    ProviderError,
    SearchResults,
    StreamingProvider,
    StreamUnavailableError,
    TrackRef,
    UnsupportedStreamError,
)

__all__ = [
    "AlbumRef",
    "AuthState",
    "DrmProtectedError",
    "LoginChallenge",
    "NotLoggedInError",
    "PlaylistRef",
    "ProviderError",
    "SearchResults",
    "StreamingProvider",
    "StreamUnavailableError",
    "TrackRef",
    "UnsupportedStreamError",
]
