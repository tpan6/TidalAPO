"""UNOFFICIAL TIDAL provider built on ``tidalapi`` (https://github.com/EbbLabs/python-tidal).

Read this before relying on it
------------------------------
* This is **not** TIDAL's official developer platform. TIDAL's official SDKs
  (web/Android/iOS) deliver DRM-protected (CENC + Widevine/FairPlay) fMP4 to
  their own player modules and offer no desktop/exclusive-output API, so they
  cannot feed a WASAPI-exclusive player without circumventing DRM - which this
  project does not do.
* tidalapi talks to the same private endpoints TIDAL's own apps use
  (``playbackinfopostpaywall``) with client credentials embedded in tidalapi.
  It may stop working at any time and its use may conflict with TIDAL's terms
  of service. It requires your own paid subscription; it does not bypass it.
* Login always happens in the browser (device-code link, or PKCE redirect).
  This application never asks for or sees your TIDAL password.
* Only streams that TIDAL serves **without** encryption are played. Any
  manifest that declares encryption/DRM is refused; nothing is decrypted.
* Everything specific to TIDAL is contained in this module, behind
  :class:`~tidalapo.providers.base.StreamingProvider`.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import shutil
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

import requests
import tidalapi
from tidalapi.exceptions import AuthenticationError, TidalAPIError
from tidalapi.media import Quality

from tidalapo.audio.engine import PlaybackItem, StreamInfo
from tidalapo.auth.token_store import TokenStore
from tidalapo.logsafe import redact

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

log = logging.getLogger(__name__)
PROVIDER = "tidal"
QUALITIES = {
    "HI_RES_LOSSLESS": Quality.hi_res_lossless,   # FLAC up to 24/192 (needs PKCE login per tidalapi)
    "LOSSLESS": Quality.high_lossless,            # FLAC 16/44.1 (PKCE; device-code sessions observed to get AAC)
    "HIGH": Quality.low_320k,                     # AAC 320 (lossy)
    "LOW": Quality.low_96k,                       # AAC 96 (lossy)
}


class RotatingTokenSession(tidalapi.Session):
    """tidalapi.Session that keeps TIDAL's *rotated* refresh token.

    tidalapi 0.8.11 (latest PyPI release) discards the ``refresh_token``
    returned by a refresh; the fix exists on tidalapi's main branch (0.9.0,
    unreleased). This override reproduces that upstream fix and notifies the
    provider so the new tokens are persisted.
    """

    on_tokens_changed: Callable[[], None] | None = None

    def token_refresh(self, refresh_token: str) -> bool:  # mirrors tidalapi main
        url = self.config.api_oauth2_token
        params = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.config.client_id_pkce if self.is_pkce else self.config.client_id,
            "client_secret": self.config.client_secret_pkce if self.is_pkce else self.config.client_secret,
        }
        response = self.request_session.post(url, params)
        payload = response.json()
        if response.status_code != 200:
            raise AuthenticationError(
                f"Authentication failed with error '{payload.get('error')}: {payload.get('error_description')}'"
            )
        self.access_token = payload["access_token"]
        self.expiry_time = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(
            seconds=payload["expires_in"])
        self.token_type = payload["token_type"]
        new_refresh = payload.get("refresh_token")
        if new_refresh:
            self.refresh_token = new_refresh
        if self.on_tokens_changed:
            try:
                self.on_tokens_changed()
            except Exception:
                log.debug("token persistence callback failed", exc_info=True)
        return True


def has_content_protection(mpd_xml: str) -> bool:
    """True if a DASH manifest declares any ContentProtection (DRM/encryption)."""
    lowered = mpd_xml.lower()
    if "contentprotection" in lowered or "mp4protection" in lowered or "default_kid" in lowered:
        return True
    try:
        root = ET.fromstring(mpd_xml.split("?>", 1)[1] if mpd_xml.lstrip().startswith("<?xml") else mpd_xml)
    except ET.ParseError:
        return False
    return any(el.tag.rsplit("}", 1)[-1] == "ContentProtection" for el in root.iter())


def _translate(exc: Exception, action: str) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, AuthenticationError):
        return NotLoggedInError(f"TIDAL session expired or was revoked - please log in again ({redact(exc)}).")
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        code = exc.response.status_code
        if code == 401:
            return NotLoggedInError("TIDAL rejected the session (401). Please log in again.")
        if code == 403:
            return ProviderError(f"TIDAL refused to {action} (403). Your subscription/region may not allow it, "
                                 "or TIDAL may have blocked the unofficial client used by tidalapi.")
        if code == 429:
            return ProviderError("TIDAL rate-limited the request (429). Wait a moment and try again.")
        return ProviderError(f"TIDAL returned HTTP {code} while trying to {action}.")
    if isinstance(exc, requests.ConnectionError):
        return ProviderError(f"Network error while trying to {action}. Check your connection.")
    if isinstance(exc, requests.Timeout):
        return ProviderError(f"TIDAL did not respond in time while trying to {action}.")
    if isinstance(exc, TidalAPIError):
        return StreamUnavailableError(f"Could not {action}: {redact(exc)}")
    return ProviderError(f"Could not {action}: {redact(exc)}")


class TidalUnofficialProvider(StreamingProvider):
    name = "TIDAL (unofficial, via tidalapi)"
    is_official = False

    def __init__(self, token_store: TokenStore, quality: str = "HI_RES_LOSSLESS",
                 session_factory: Callable[[], Any] | None = None) -> None:
        self._store = token_store
        self._quality = quality if quality in QUALITIES else "HI_RES_LOSSLESS"
        self._factory = session_factory or self._default_session
        self._lock = threading.RLock()
        self._state = AuthState.LOGGED_OUT
        self._session = self._new_session()
        self._tracks: OrderedDict[str, Any] = OrderedDict()
        self._tmp = Path(tempfile.mkdtemp(prefix="tidalapo-"))

    # ------------------------------------------------------------ sessions
    def _default_session(self) -> Any:
        return RotatingTokenSession(tidalapi.Config(quality=QUALITIES[self._quality]))

    def _new_session(self) -> Any:
        session = self._factory()
        try:
            session.on_tokens_changed = self._persist
        except AttributeError:
            pass
        return session

    def set_quality(self, quality: str) -> None:
        if quality not in QUALITIES:
            raise ValueError(quality)
        with self._lock:
            self._quality = quality
            self._session.audio_quality = QUALITIES[quality]

    @property
    def quality(self) -> str:
        return self._quality

    def _persist(self) -> None:
        s = self._session
        if not (getattr(s, "access_token", None) and getattr(s, "refresh_token", None)):
            return
        expiry = getattr(s, "expiry_time", None)
        data = {
            "token_type": s.token_type,
            "access_token": s.access_token,
            "refresh_token": s.refresh_token,
            "expiry_time": expiry.isoformat() if isinstance(expiry, _dt.datetime) else None,
            "is_pkce": bool(getattr(s, "is_pkce", False)),
        }
        try:
            self._store.save(data)
        except Exception as exc:
            log.warning("could not store the TIDAL session (%s)", type(exc).__name__)

    # --------------------------------------------------------------- auth
    def auth_state(self) -> AuthState:
        return self._state

    def restore_session(self) -> bool:
        data = self._store.load()
        if not data or not data.get("access_token"):
            return False
        expiry = None
        if data.get("expiry_time"):
            try:
                expiry = _dt.datetime.fromisoformat(data["expiry_time"])
            except ValueError:
                expiry = None
        with self._lock:
            try:
                ok = self._session.load_oauth_session(
                    data.get("token_type") or "Bearer", data["access_token"], data.get("refresh_token"),
                    expiry, bool(data.get("is_pkce")))
                ok = ok and self._session.check_login()
            except AuthenticationError:
                log.info("stored TIDAL session is no longer valid; a new login is required")
                self._store.clear()
                self._session = self._new_session()
                return False
            except Exception as exc:
                raise _translate(exc, "restore the TIDAL session") from None
            if ok:
                self._state = AuthState.LOGGED_IN
                self._persist()
            return bool(ok)

    def start_device_login(self) -> tuple[LoginChallenge, "Future[bool]"]:
        with self._lock:
            session = self._session
            try:
                link, inner = session.login_oauth()
            except Exception as exc:
                raise _translate(exc, "start the TIDAL device login") from None
            self._state = AuthState.PENDING
        url = link.verification_uri_complete
        if not url.startswith("http"):
            url = "https://" + url
        challenge = LoginChallenge(
            kind="device_code", url=url, user_code=link.user_code, expires_in=float(link.expires_in),
            instructions=("Open the link, sign in to TIDAL in your browser and approve this device. "
                          "TidalAPO never sees your password. Note: device-code sessions have been observed "
                          "to receive lossy AAC only (no FLAC, no Hi-Res) - use 'Log in for Hi-Res (PKCE)' "
                          "for lossless streams."),
        )
        outer: Future[bool] = Future()

        def done(fut: Future) -> None:
            try:
                ok = bool(fut.result())
                ok = ok and session.check_login()
            except Exception as exc:
                self._state = AuthState.LOGGED_OUT
                outer.set_exception(_translate(exc, "complete the TIDAL login"))
                return
            self._state = AuthState.LOGGED_IN if ok else AuthState.LOGGED_OUT
            if ok:
                self._persist()
            outer.set_result(ok)

        inner.add_done_callback(done)
        return challenge, outer

    def start_pkce_login(self) -> LoginChallenge:
        with self._lock:
            url = self._session.pkce_login_url()
            self._state = AuthState.PENDING
        return LoginChallenge(
            kind="pkce", url=url, user_code=None, expires_in=None,
            instructions=("1) Open the link and sign in to TIDAL in your browser.\n"
                          "2) TIDAL then shows an 'Oops'/not-found page - that is expected.\n"
                          "3) Copy the complete address of that page from the browser's address bar and "
                          "paste it below. It contains a one-time authorization code, not your password."),
        )

    def complete_pkce_login(self, redirect_url: str) -> bool:
        redirect_url = redirect_url.strip()
        with self._lock:
            expected = self._session.config.pkce_uri_redirect
            if not redirect_url.startswith(expected) or "code=" not in redirect_url:
                raise ProviderError(f"That is not the TIDAL redirect address (it must start with {expected}?code=).")
            try:
                token = self._session.pkce_get_auth_token(redirect_url)
                self._session.process_auth_token(token, is_pkce_token=True)
                ok = self._session.check_login()
            except Exception as exc:
                self._state = AuthState.LOGGED_OUT
                raise _translate(exc, "complete the PKCE login") from None
            self._state = AuthState.LOGGED_IN if ok else AuthState.LOGGED_OUT
            if ok:
                self._persist()
            return ok

    def logout(self) -> None:
        """Forget the session locally (tidalapi exposes no token revocation call)."""
        with self._lock:
            self._store.clear()
            self._session = self._new_session()
            self._tracks.clear()
            self._state = AuthState.LOGGED_OUT

    def account_summary(self) -> str:
        if self._state is not AuthState.LOGGED_IN:
            return "Not logged in"
        s = self._session
        kind = ("PKCE login (Hi-Res capable)" if getattr(s, "is_pkce", False)
                else "device-code login (may be limited to lossy AAC - use PKCE for FLAC)")
        country = getattr(s, "country_code", None) or "?"
        return f"Logged in - {kind}, country {country}, requested quality {self._quality}"

    def _require_login(self) -> None:
        if self._state is not AuthState.LOGGED_IN:
            raise NotLoggedInError("Log in to TIDAL first.")

    # ------------------------------------------------------------ catalogue
    def _remember(self, track: Any) -> TrackRef:
        tid = str(track.id)
        self._tracks[tid] = track
        self._tracks.move_to_end(tid)
        while len(self._tracks) > 2000:
            self._tracks.popitem(last=False)
        quality = getattr(track, "audio_quality", None)
        if getattr(track, "is_hi_res_lossless", False):
            quality = "HI_RES_LOSSLESS"
        return TrackRef(
            provider=PROVIDER, id=tid,
            title=getattr(track, "full_name", None) or track.name,
            artist=getattr(getattr(track, "artist", None), "name", "") or "",
            album=getattr(getattr(track, "album", None), "name", "") or "",
            duration=float(track.duration) if getattr(track, "duration", None) else None,
            quality_hint=quality,
        )

    def search(self, query: str, limit: int = 25) -> SearchResults:
        self._require_login()
        try:
            with self._lock:
                raw = self._session.search(query, models=[tidalapi.media.Track, tidalapi.album.Album,
                                                          tidalapi.playlist.Playlist], limit=limit)
                tracks = [self._remember(t) for t in raw.get("tracks") or []]
        except Exception as exc:
            raise _translate(exc, "search TIDAL") from None
        albums = [AlbumRef(PROVIDER, str(a.id), a.name, getattr(getattr(a, "artist", None), "name", "") or "",
                           getattr(a, "year", None), getattr(a, "num_tracks", None)) for a in raw.get("albums") or []]
        playlists = []
        for p in raw.get("playlists") or []:
            creator = getattr(p, "creator", None)
            playlists.append(PlaylistRef(PROVIDER, str(p.id), p.name, getattr(creator, "name", "") or "",
                                         getattr(p, "num_tracks", None)))
        return SearchResults(tracks=tracks, albums=albums, playlists=playlists)

    def track(self, track_id: str) -> TrackRef:
        """Look up one track by its TIDAL id (title, length and catalogue quality)."""
        self._require_login()
        try:
            with self._lock:
                return self._remember(self._session.track(int(track_id)))
        except Exception as exc:
            raise _translate(exc, "look up the track") from None

    def album_tracks(self, album_id: str) -> list[TrackRef]:
        self._require_login()
        try:
            with self._lock:
                return [self._remember(t) for t in self._session.album(album_id).tracks()]
        except Exception as exc:
            raise _translate(exc, "load the album") from None

    def playlist_tracks(self, playlist_id: str) -> list[TrackRef]:
        self._require_login()
        try:
            with self._lock:
                return [self._remember(t) for t in self._session.playlist(playlist_id).tracks()
                        if isinstance(t, tidalapi.media.Track)]
        except Exception as exc:
            raise _translate(exc, "load the playlist") from None

    def user_playlists(self) -> list[PlaylistRef]:
        self._require_login()
        try:
            with self._lock:
                items = self._session.user.playlists()
        except Exception as exc:
            raise _translate(exc, "load your playlists") from None
        return [PlaylistRef(PROVIDER, str(p.id), p.name, "", getattr(p, "num_tracks", None)) for p in items]

    # ----------------------------------------------------------- streaming
    def _write_private(self, text: str, suffix: str) -> Path:
        fd, name = tempfile.mkstemp(prefix="stream-", suffix=suffix, dir=self._tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        return Path(name)

    def resolve(self, track: TrackRef) -> PlaybackItem:
        self._require_login()
        try:
            with self._lock:
                t = self._tracks.get(track.id) or self._session.track(int(track.id))
                if hasattr(t, "allow_streaming") and not t.allow_streaming:
                    raise StreamUnavailableError("TIDAL reports this track is not available for streaming on your account/region.")
                stream = t.get_stream()
                manifest = stream.get_stream_manifest()
        except ProviderError:
            raise
        except Exception as exc:
            raise _translate(exc, "get the stream") from None

        mode = (getattr(stream, "audio_mode", None) or "STEREO").upper()
        if mode != "STEREO":
            raise UnsupportedStreamError(f"{mode} streams are not supported (stereo PCM only).")
        codec = str(getattr(manifest, "codecs", "") or "").upper() or None
        cleanup = None
        if stream.is_bts:
            enc = str(getattr(manifest, "encryption_type", None) or "NONE").upper()
            if enc != "NONE" or getattr(manifest, "is_encrypted", False):
                raise DrmProtectedError(f"TIDAL delivered this stream encrypted ({enc}); it is not played (no DRM circumvention).")
            urls = manifest.get_urls()
            if not urls:
                raise StreamUnavailableError("TIDAL returned no stream URL.")
            url = urls[0]
            delivery = "BTS (direct file)"
            sample_rate = getattr(stream, "sample_rate", None)
        elif stream.is_mpd:
            mpd = stream.get_manifest_data()
            # tidalapi always reports encryption "NONE" for DASH, so check the manifest itself.
            if has_content_protection(mpd):
                raise DrmProtectedError("TIDAL delivered this stream with DRM (DASH ContentProtection); it is not played.")
            path = self._write_private(mpd, ".mpd")
            url = str(path)
            cleanup = lambda p=path: p.unlink(missing_ok=True)  # noqa: E731
            delivery = "MPEG-DASH"
            sample_rate = getattr(manifest, "sample_rate", None) or getattr(stream, "sample_rate", None)
        else:
            raise UnsupportedStreamError(f"Unknown TIDAL manifest type {stream.manifest_mime_type!r}.")

        info = StreamInfo(
            codec=codec,
            sample_rate=int(sample_rate) if sample_rate else None,
            bit_depth=int(stream.bit_depth) if getattr(stream, "bit_depth", None) else None,
            quality_label=getattr(stream, "audio_quality", None),
            origin=PROVIDER,
            expected_duration=track.duration,
            delivery=delivery,
        )
        return PlaybackItem(url=url, title=track.display, stream_info=info, cleanup=cleanup)

    def shutdown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)
