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
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import requests
import tidalapi
from tidalapi.exceptions import AuthenticationError, MetadataNotAvailable, ObjectNotFound, TidalAPIError
from tidalapi.media import Quality
from tidalapi.types import AlbumOrder, ArtistOrder, ItemOrder, OrderDirection

from tidalapo.audio.engine import PlaybackItem, StreamInfo
from tidalapo.auth.token_store import TokenStore
from tidalapo.logsafe import redact

from .base import (
    AlbumRef,
    ArtistPage,
    ArtistRef,
    AuthState,
    DrmProtectedError,
    FolderRef,
    LoginChallenge,
    Lyrics,
    MixRef,
    NotLoggedInError,
    PlaylistRef,
    ProviderError,
    SearchResults,
    Shelf,
    StreamingProvider,
    StreamUnavailableError,
    TrackRef,
    UnsupportedStreamError,
    clean_bio,
    parse_lrc,
)
from dataclasses import replace as _replace

log = logging.getLogger(__name__)
PROVIDER = "tidal"
IMAGE_URL = "https://resources.tidal.com/images/%s/%ix%i.jpg"
#: How long library lists (favorites, folders) are reused before asking TIDAL again.
LIBRARY_TTL_S = 300.0
_V2_FOLDERS = "my-collection/playlists/folders"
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

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._refresh_lock = threading.Lock()

    def token_refresh(self, refresh_token: str) -> bool:  # mirrors tidalapi main
        # Library pages are fetched in parallel. When the access token expires, several requests
        # fail at once and each asks for a refresh with the same refresh token; TIDAL rotates
        # refresh tokens, so only the first may use it - the others reuse its result.
        with self._refresh_lock:
            if self.refresh_token and refresh_token != self.refresh_token:
                return True
            return self._token_refresh_locked(refresh_token)

    def _token_refresh_locked(self, refresh_token: str) -> bool:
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


def _float_or_none(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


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
        # Parallel page fetches (catalogue calls are not serialised behind self._lock).
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="tidal")
        self._cache: dict[str, tuple[float, Any]] = {}
        self._fav_ids: set[str] | None = None
        self._snap: dict | None = None                      # last sync snapshot
        self._artist_pics: dict[str, str | None] = {}       # fallback pictures (top track's cover)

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
            self._cache.clear()
            self._fav_ids = None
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

    # ----------------------------------------------------------- conversion
    def _img(self, uuid: str | None, size: int = 320) -> str | None:
        if not uuid or not isinstance(uuid, str):
            return None
        tmpl = getattr(getattr(self._session, "config", None), "image_url", None) or IMAGE_URL
        return tmpl % (uuid.replace("-", "/"), size, size)

    def _my_user_id(self) -> Any:
        return getattr(getattr(self._session, "user", None), "id", None)

    def _remember(self, track: Any) -> TrackRef:
        tid = str(track.id)
        with self._lock:
            self._tracks[tid] = track
            self._tracks.move_to_end(tid)
            while len(self._tracks) > 4000:
                self._tracks.popitem(last=False)
        quality = getattr(track, "audio_quality", None)
        if getattr(track, "is_hi_res_lossless", False):
            quality = "HI_RES_LOSSLESS"
        album = getattr(track, "album", None)
        artist = getattr(track, "artist", None)
        album_id = getattr(album, "id", None)
        artist_id = getattr(artist, "id", None)
        credited = [a for a in (getattr(track, "artists", None) or ([artist] if artist is not None else []))
                    if getattr(a, "name", None)]
        if artist_id not in (None, -1):          # main artist first, no duplicates
            credited.sort(key=lambda a: getattr(a, "id", None) != artist_id)
        pairs = tuple((str(a.id), a.name) for a in credited if getattr(a, "id", None) not in (None, -1))
        names = ", ".join(dict.fromkeys(a.name for a in credited)) or (getattr(artist, "name", "") or "")
        return TrackRef(
            provider=PROVIDER, id=tid,
            title=getattr(track, "full_name", None) or track.name,
            artist=names,
            artists=tuple(dict.fromkeys(pairs)),
            album=getattr(album, "name", "") or "",
            duration=float(track.duration) if getattr(track, "duration", None) else None,
            quality_hint=quality,
            album_id=str(album_id) if album_id not in (None, -1) else None,
            artist_id=str(artist_id) if artist_id not in (None, -1) else None,
            cover=self._img(getattr(album, "cover", None)),
            explicit=bool(getattr(track, "explicit", False)),
            date_added=getattr(track, "user_date_added", None),
            available=bool(getattr(track, "available", True)),
        )

    def _album_ref(self, a: Any) -> AlbumRef:
        artist = getattr(a, "artist", None)
        tags = getattr(a, "media_metadata_tags", None) or []
        quality = "HI_RES_LOSSLESS" if "HIRES_LOSSLESS" in tags else (getattr(a, "audio_quality", None) or None)
        try:
            year = getattr(a, "year", None)
        except Exception:
            year = None
        n = getattr(a, "num_tracks", None)
        dur = getattr(a, "duration", None)
        return AlbumRef(PROVIDER, str(a.id), getattr(a, "name", None) or "", getattr(artist, "name", "") or "",
                        year, n if isinstance(n, int) and n >= 0 else None,
                        cover=self._img(getattr(a, "cover", None)),
                        artist_id=str(artist.id) if getattr(artist, "id", None) not in (None, -1) else None,
                        quality=quality, duration=float(dur) if isinstance(dur, (int, float)) and dur > 0 else None,
                        date_added=getattr(a, "user_date_added", None))

    def _artist_ref(self, a: Any) -> ArtistRef:
        return ArtistRef(PROVIDER, str(a.id), getattr(a, "name", None) or "",
                         picture=self._img(getattr(a, "picture", None)))

    def _owner_name(self, creator_id: Any, creator_name: str | None, kind: str | None) -> str:
        if creator_name:
            return creator_name
        if creator_id is not None and creator_id == self._my_user_id():
            return "Me"
        if (kind or "").upper() in ("EDITORIAL", "ARTIST") or creator_id == 0:
            return "TIDAL"
        return ""

    def _playlist_ref(self, p: Any) -> PlaylistRef:
        """From a tidalapi Playlist object."""
        creator = getattr(p, "creator", None)
        cover = self._img(getattr(p, "square_picture", None))
        if cover is None and getattr(p, "picture", None):
            cover = (getattr(self._session.config, "image_url", None) or IMAGE_URL).replace("%ix%i", "480x320") % (
                p.picture.replace("-", "/"))
        n, dur = getattr(p, "num_tracks", None), getattr(p, "duration", None)
        creator_id = getattr(creator, "id", None)
        return PlaylistRef(PROVIDER, str(p.id), getattr(p, "name", None) or "",
                           self._owner_name(creator_id, getattr(creator, "name", None), getattr(p, "type", None)),
                           n if isinstance(n, int) and n >= 0 else None, cover=cover,
                           duration=float(dur) if isinstance(dur, (int, float)) and dur > 0 else None,
                           description=getattr(p, "description", None) or None,
                           last_updated=getattr(p, "last_updated", None),
                           editable=creator_id is not None and creator_id == self._my_user_id())

    def _playlist_ref_json(self, d: dict) -> PlaylistRef:
        """From the v2 collection endpoint's playlist ``data`` object (no extra request)."""
        creator = d.get("creator") or {}
        cover = self._img(d.get("squareImage"))
        if cover is None and d.get("image"):
            cover = IMAGE_URL.replace("%ix%i", "480x320") % d["image"].replace("-", "/")
        updated = d.get("lastUpdated")
        try:
            updated = _dt.datetime.fromisoformat(updated.replace("Z", "+00:00")) if updated else None
        except (ValueError, AttributeError):
            updated = None
        return PlaylistRef(PROVIDER, str(d.get("uuid")), d.get("title") or "",
                           self._owner_name(creator.get("id"), creator.get("name"), d.get("type")),
                           d.get("numberOfTracks"), cover=cover,
                           duration=float(d["duration"]) if d.get("duration") else None,
                           description=d.get("description") or None, last_updated=updated,
                           editable=creator.get("id") is not None and creator.get("id") == self._my_user_id())

    def _mix_ref(self, m: Any) -> MixRef:
        cover = None
        images = getattr(m, "images", None)
        if images is not None:
            cover = getattr(images, "small", None) or getattr(images, "medium", None)
        return MixRef(PROVIDER, str(m.id), getattr(m, "title", None) or "",
                      getattr(m, "sub_title", None) or "", cover=cover)

    def _to_ref(self, item: Any) -> Any:
        if item is None:
            return None
        if isinstance(item, tidalapi.media.Track):
            return self._remember(item)
        if isinstance(item, tidalapi.album.Album):
            return self._album_ref(item)
        if isinstance(item, tidalapi.playlist.Playlist):
            return self._playlist_ref(item)
        if isinstance(item, tidalapi.artist.Artist):
            return self._artist_ref(item)
        if isinstance(item, (tidalapi.mix.Mix, tidalapi.mix.MixV2)):
            return self._mix_ref(item)
        return None  # videos, deep links, ... are not shown

    # ------------------------------------------------------------ helpers
    def _cached(self, key: str, fn: Callable[[], Any], ttl: float = LIBRARY_TTL_S) -> Any:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        value = fn()
        self._cache[key] = (time.monotonic(), value)
        return value

    def invalidate_cache(self) -> None:
        self._cache.clear()
        self._fav_ids = None

    def _pages(self, fetch: Callable[[int, int], list], total: int, page: int) -> list:
        """All items of a paged list: the pages are requested in parallel, results keep their order."""
        offsets = list(range(0, total, page)) or [0]
        try:
            chunks = list(self._pool.map(lambda off: fetch(page, off), offsets))
        except requests.HTTPError as exc:
            if page > 100 and exc.response is not None and exc.response.status_code == 400:
                return self._pages(fetch, total, 100)  # this endpoint caps the page size
            raise
        items = [x for chunk in chunks for x in (chunk or [])]
        if page > 100 and total > 100 and len(items) < 0.9 * total:
            return self._pages(fetch, total, 100)  # the endpoint silently capped the page size
        return items

    def _v2_folder_items(self, folder_id: str, include: str) -> list[dict]:
        s = self._session

        params = {"folderId": folder_id, "limit": 50, "order": "DATE", "orderDirection": "DESC", "includeOnly": include}
        items: list[dict] = []
        cursor = None
        for _ in range(200):  # this endpoint pages with a cursor (it ignores "offset")
            page = s.request.request("GET", _V2_FOLDERS, base_url=s.config.api_v2_location,
                                     params=dict(params, cursor=cursor) if cursor else params).json()
            items.extend(page.get("items") or [])
            cursor = page.get("cursor")
            if not cursor or not page.get("items") or len(items) >= int(page.get("totalNumberOfItems") or 0):
                break
        return items

    # ------------------------------------------------------------ catalogue
    def search(self, query: str, limit: int = 25) -> SearchResults:
        self._require_login()
        try:
            raw = self._session.search(query, models=[tidalapi.media.Track, tidalapi.album.Album,
                                                      tidalapi.playlist.Playlist, tidalapi.artist.Artist], limit=limit)
            tracks = [self._remember(t) for t in raw.get("tracks") or []]
            albums = [self._album_ref(a) for a in raw.get("albums") or []]
            playlists = [self._playlist_ref(p) for p in raw.get("playlists") or []]
            artists = self._with_pictures([self._artist_ref(a) for a in raw.get("artists") or []])
        except Exception as exc:
            raise _translate(exc, "search TIDAL") from None
        return SearchResults(tracks=tracks, albums=albums, playlists=playlists, artists=artists)

    def suggest(self, query: str, limit: int = 4) -> SearchResults:
        """Search-as-you-type: one small request, TIDAL's top hit included, no extra picture lookups."""
        self._require_login()
        try:
            raw = self._session.search(query, models=[tidalapi.media.Track, tidalapi.album.Album,
                                                      tidalapi.playlist.Playlist, tidalapi.artist.Artist], limit=limit)
            out = SearchResults(tracks=[self._remember(t) for t in raw.get("tracks") or []],
                                albums=[self._album_ref(a) for a in raw.get("albums") or []],
                                playlists=[self._playlist_ref(p) for p in raw.get("playlists") or []],
                                artists=[self._artist_ref(a) for a in raw.get("artists") or []])
            out.top_hit = self._any_ref(raw.get("top_hit"))
        except Exception as exc:
            raise _translate(exc, "search TIDAL") from None
        return out

    def _any_ref(self, obj: Any) -> Any:
        """A tidalapi Track/Album/Playlist/Artist -> our ref (None for anything else, e.g. a video)."""
        try:
            if isinstance(obj, tidalapi.artist.Artist):
                return self._artist_ref(obj)
            if isinstance(obj, tidalapi.album.Album):
                return self._album_ref(obj)
            if isinstance(obj, tidalapi.playlist.Playlist):
                return self._playlist_ref(obj)
            if isinstance(obj, tidalapi.media.Track):
                return self._remember(obj)
        except Exception:
            log.debug("top hit not usable", exc_info=True)
        return None

    def track(self, track_id: str) -> TrackRef:
        """Look up one track by its TIDAL id (title, length and catalogue quality)."""
        self._require_login()
        try:
            return self._remember(self._session.track(int(track_id)))
        except Exception as exc:
            raise _translate(exc, "look up the track") from None

    def album_info(self, album_id: str) -> AlbumRef | None:
        self._require_login()
        try:
            return self._cached(f"album:{album_id}", lambda: self._album_ref(self._session.album(album_id)))
        except Exception as exc:
            raise _translate(exc, "load the album") from None

    def album_tracks(self, album_id: str) -> list[TrackRef]:
        self._require_login()
        try:
            album = self._session.album(album_id)
            self._cache[f"album:{album_id}"] = (time.monotonic(), self._album_ref(album))
            total = getattr(album, "num_tracks", 0)
            total = total if isinstance(total, int) and total > 0 else 100
            tracks = self._pages(lambda lim, off: album.tracks(limit=lim, offset=off), total, 100)
            return [self._remember(t) for t in tracks if isinstance(t, tidalapi.media.Track)]
        except Exception as exc:
            raise _translate(exc, "load the album") from None

    def playlist_info(self, playlist_id: str) -> PlaylistRef | None:
        self._require_login()
        try:
            return self._cached(f"playlist:{playlist_id}",
                                lambda: self._playlist_ref(self._session.playlist(playlist_id)), ttl=60)
        except Exception as exc:
            raise _translate(exc, "load the playlist") from None

    def playlist_tracks(self, playlist_id: str) -> list[TrackRef]:
        """All tracks of a playlist: one metadata request, then the 100-track pages in parallel."""
        self._require_login()
        try:
            pl = self._session.playlist(playlist_id)
            self._cache[f"playlist:{playlist_id}"] = (time.monotonic(), self._playlist_ref(pl))
            total = getattr(pl, "num_tracks", 0)
            total = total if isinstance(total, int) and total > 0 else 100
            tracks = self._pages(lambda lim, off: pl.tracks(limit=lim, offset=off), total, 100)
            return [self._remember(t) for t in tracks if isinstance(t, tidalapi.media.Track)]
        except Exception as exc:
            raise _translate(exc, "load the playlist") from None

    def user_playlists(self) -> list[PlaylistRef]:
        folders, playlists = self.library_root()
        out = list(playlists)
        for f in folders:
            out.extend(self.folder_playlists(f.id))
        return out

    # ------------------------------------------------------------ library
    def library_root(self) -> tuple[list[FolderRef], list[PlaylistRef]]:
        """Your playlist folders and the playlists that are not in a folder (one listing request
        per 50 entries - no per-playlist requests)."""
        self._require_login()

        try:
            return self._cached("library_root", lambda: self._parse_root(self._v2_folder_items("root", "")))
        except Exception as exc:
            raise _translate(exc, "load your playlists") from None

    def _parse_root(self, items: list[dict]) -> tuple[list[FolderRef], list[PlaylistRef]]:
        folders, playlists = [], []
        for it in items:
            data = it.get("data") or {}
            if it.get("itemType") == "FOLDER":
                folders.append(FolderRef(PROVIDER, str(data.get("id")), it.get("name") or data.get("name") or "",
                                         int(data.get("totalNumberOfItems") or 0)))
            elif it.get("itemType") == "PLAYLIST" and data.get("uuid"):
                playlists.append(self._playlist_ref_json(data))
        return folders, playlists

    def all_playlists(self) -> list[tuple[FolderRef | None, list[PlaylistRef]]]:
        """Every playlist in your collection, grouped by folder (folders are listed in parallel)."""
        folders, root = self.library_root()
        inside = list(self._pool.map(lambda f: self.folder_playlists(f.id), folders))
        return [(None, root)] + list(zip(folders, inside))

    def folder_playlists(self, folder_id: str) -> list[PlaylistRef]:
        self._require_login()
        try:
            return self._cached(f"folder:{folder_id}", lambda: [
                self._playlist_ref_json(it["data"]) for it in self._v2_folder_items(folder_id, "PLAYLIST")
                if (it.get("data") or {}).get("uuid")])
        except Exception as exc:
            raise _translate(exc, "load the folder") from None

    def favorite_tracks(self) -> list[TrackRef]:
        """Your saved tracks, newest first."""
        self._require_login()

        def load() -> list[TrackRef]:
            fav = self._session.user.favorites
            total = fav.get_tracks_count()
            tracks = self._pages(lambda lim, off: fav.tracks(limit=lim, offset=off, order=ItemOrder.Date,
                                                             order_direction=OrderDirection.Descending), total, 1000)
            refs = [self._remember(t) for t in tracks]
            self._fav_ids = {r.id for r in refs}
            return refs

        try:
            return self._cached("fav_tracks", load)
        except Exception as exc:
            raise _translate(exc, "load your tracks") from None

    def favorite_albums(self) -> list[AlbumRef]:
        self._require_login()

        def load() -> list[AlbumRef]:
            fav = self._session.user.favorites
            total = fav.get_albums_count()
            albums = self._pages(lambda lim, off: fav.albums(limit=lim, offset=off, order=AlbumOrder.DateAdded,
                                                             order_direction=OrderDirection.Descending), total, 1000)
            return [self._album_ref(a) for a in albums]

        try:
            return self._cached("fav_albums", load)
        except Exception as exc:
            raise _translate(exc, "load your albums") from None

    def favorite_artists(self) -> list[ArtistRef]:
        self._require_login()

        def load() -> list[ArtistRef]:
            fav = self._session.user.favorites
            total = fav.get_artists_count()
            return self._with_pictures([self._artist_ref(a) for a in self._pages(
                lambda lim, off: fav.artists(limit=lim, offset=off, order=ArtistOrder.DateAdded,
                                             order_direction=OrderDirection.Descending), total, 1000)])

        try:
            return self._cached("fav_artists", load)
        except Exception as exc:
            raise _translate(exc, "load your artists") from None

    def favorite_mixes(self) -> list[MixRef]:
        self._require_login()
        try:
            return self._cached("fav_mixes", lambda: [self._mix_ref(m) for m in
                                                      self._session.user.favorites.mixes(limit=50)])
        except Exception as exc:
            raise _translate(exc, "load your mixes") from None

    def favorite_track_ids(self) -> set[str]:
        if self._fav_ids is None:
            self.favorite_tracks()
        return set(self._fav_ids or ())

    def set_track_favorite(self, track_id: str, favorite: bool) -> None:
        self._require_login()
        try:
            fav = self._session.user.favorites
            ok = fav.add_track(track_id) if favorite else fav.remove_track(track_id)
        except Exception as exc:
            raise _translate(exc, "update your favorites") from None
        if ok is False:
            raise ProviderError("TIDAL did not accept the change to your favorites.")
        self._cache.pop("fav_tracks", None)
        if self._fav_ids is not None:
            (self._fav_ids.add if favorite else self._fav_ids.discard)(str(track_id))

    def favorite_album_ids(self) -> set[str]:
        return {a.id for a in self.favorite_albums()}

    def favorite_artist_ids(self) -> set[str]:
        return {a.id for a in self.favorite_artists()}

    def _set_favorite(self, kind: str, item_id: str, favorite: bool, cache_key: str) -> None:
        self._require_login()
        fav = self._session.user.favorites
        fn = getattr(fav, f"add_{kind}" if favorite else f"remove_{kind}")
        try:
            ok = fn(item_id)
        except Exception as exc:
            raise _translate(exc, "update your collection") from None
        if ok is False:
            raise ProviderError("TIDAL did not accept the change to your collection.")
        self._cache.pop(cache_key, None)

    def set_album_favorite(self, album_id: str, favorite: bool) -> None:
        self._set_favorite("album", album_id, favorite, "fav_albums")

    def set_artist_favorite(self, artist_id: str, favorite: bool) -> None:
        self._set_favorite("artist", artist_id, favorite, "fav_artists")

    def set_playlist_favorite(self, playlist_id: str, favorite: bool) -> None:
        self._set_favorite("playlist", playlist_id, favorite, "library_root")

    # ------------------------------------------------------- playlist editing
    def _user_playlist(self, playlist_id: str) -> Any:
        pl = tidalapi.playlist.UserPlaylist(self._session, playlist_id)   # GET: metadata + ETag
        creator = getattr(pl, "creator", None)
        if getattr(creator, "id", None) != self._my_user_id():
            raise ProviderError("You can only change your own playlists.")
        return pl

    def _forget_playlist(self, playlist_id: str) -> None:
        self._cache.pop(f"playlist:{playlist_id}", None)
        for key in [k for k in self._cache if k.startswith("folder:") or k == "library_root"]:
            self._cache.pop(key, None)

    def add_to_playlist(self, playlist_id: str, track_ids: list[str]) -> int:
        """Append tracks (duplicates are skipped by TIDAL). Returns how many were added."""
        self._require_login()
        try:
            added = self._user_playlist(playlist_id).add([str(t) for t in track_ids])
        except ProviderError:
            raise
        except Exception as exc:
            raise _translate(exc, "add to the playlist") from None
        self._forget_playlist(playlist_id)
        return len(added or [])

    def remove_from_playlist(self, playlist_id: str, track_id: str, index: int) -> None:
        """Remove the track at *index* - only if that position still holds *track_id* (the playlist
        may have changed elsewhere meanwhile)."""
        self._require_login()
        try:
            pl = self._user_playlist(playlist_id)
            page = pl.tracks(limit=1, offset=index) if index >= 0 else []
            if not page or str(page[0].id) != str(track_id):
                current = [str(t.id) for t in self._pages(lambda lim, off: pl.tracks(limit=lim, offset=off),
                                                          max(pl.num_tracks, 1), 100)]
                if str(track_id) not in current:
                    raise ProviderError("That track is no longer in the playlist.")
                index = current.index(str(track_id))
            if not pl.remove_by_indices([index]):
                raise ProviderError("TIDAL did not remove the track.")
        except ProviderError:
            raise
        except Exception as exc:
            raise _translate(exc, "remove from the playlist") from None
        self._forget_playlist(playlist_id)

    def create_playlist(self, title: str, folder_id: str = "root") -> PlaylistRef:
        self._require_login()
        try:
            pl = self._session.user.create_playlist(title, "", parent_id=folder_id or "root")
        except Exception as exc:
            raise _translate(exc, "create the playlist") from None
        self._forget_playlist(str(pl.id))
        return self._playlist_ref(pl)

    def share_url(self, ref: Any) -> str | None:
        kind = {TrackRef: "track", AlbumRef: "album", PlaylistRef: "playlist", ArtistRef: "artist",
                MixRef: "mix"}.get(type(ref))
        return f"https://tidal.com/browse/{kind}/{ref.id}" if kind else None

    def profile_picture(self) -> str | None:
        user = getattr(self._session, "user", None)
        pid = getattr(user, "picture_id", None)
        return IMAGE_URL % (pid.replace("-", "/"), 210, 210) if pid else None

    # ------------------------------------------------------------------ sync
    def _snapshot(self) -> dict:
        """A cheap fingerprint of the account: playlists (title, length, last change), saved items."""
        root_items = self._v2_folder_items("root", "")
        folders, root = self._parse_root(root_items)
        fav = self._session.user.favorites

        def newest_track() -> Any:
            first = fav.tracks(limit=1, offset=0, order=ItemOrder.Date, order_direction=OrderDirection.Descending)
            return (fav.get_tracks_count(), str(first[0].id) if first else None)

        jobs = {"tracks": self._pool.submit(newest_track),
                "albums": self._pool.submit(fav.get_albums_count),
                "artists": self._pool.submit(fav.get_artists_count),
                "mixes": self._pool.submit(lambda: tuple(str(m.id) for m in fav.mixes(limit=50)))}
        inside = list(self._pool.map(lambda f: [self._playlist_ref_json(it["data"])
                                                for it in self._v2_folder_items(f.id, "PLAYLIST")
                                                if (it.get("data") or {}).get("uuid")], folders))
        now = time.monotonic()
        self._cache["library_root"] = (now, (folders, root))
        for f, pls in zip(folders, inside):
            self._cache[f"folder:{f.id}"] = (now, pls)

        def sig(p: PlaylistRef) -> tuple:
            return (p.title, p.num_tracks, p.last_updated.isoformat() if p.last_updated else None)

        snap = {"root": tuple((f.id, f.title, f.num_items) for f in folders) + tuple(p.id for p in root),
                "playlists": {p.id: sig(p) for p in root + [p for pls in inside for p in pls]}}
        for key, fut in jobs.items():
            try:
                snap[key] = fut.result()
            except Exception:
                snap[key] = None
        return snap

    def sync_changes(self) -> set[str]:
        self._require_login()
        try:
            snap = self._snapshot()
        except Exception as exc:
            raise _translate(exc, "check TIDAL for changes") from None
        prev, self._snap = self._snap, snap
        if prev is None:
            return set()
        changed: set[str] = set()
        if snap["root"] != prev["root"] or snap["playlists"].keys() != prev["playlists"].keys():
            changed.add("library")
        for pid, s in snap["playlists"].items():
            if pid in prev["playlists"] and prev["playlists"][pid] != s:
                changed.add(f"playlist:{pid}")
                self._cache.pop(f"playlist:{pid}", None)
        for key, cache_key in (("tracks", "fav_tracks"), ("albums", "fav_albums"), ("artists", "fav_artists"),
                               ("mixes", "fav_mixes")):
            if snap.get(key) is not None and snap.get(key) != prev.get(key):
                changed.add(key)
                self._cache.pop(cache_key, None)
                if key == "tracks":
                    self._fav_ids = None
        if changed:
            self._cache.pop("home", None)
        return changed

    # ------------------------------------------------------ artist pictures
    def _with_pictures(self, artists: list[ArtistRef]) -> list[ArtistRef]:
        """Artists without a TIDAL picture get the cover of their most popular track."""
        missing = [a for a in artists if not a.picture and a.id not in self._artist_pics]

        def lookup(a: ArtistRef) -> tuple[str, str | None]:
            try:
                top = tidalapi.artist.Artist(self._session, None)
                top.id = int(a.id)
                tracks = top.get_top_tracks(limit=1)
                album = getattr(tracks[0], "album", None) if tracks else None
                return a.id, self._img(getattr(album, "cover", None))
            except Exception:
                return a.id, None

        if missing:
            for aid, url in self._pool.map(lookup, missing[:60]):
                self._artist_pics[aid] = url
        return [a if a.picture else _replace(a, picture=self._artist_pics.get(a.id)) for a in artists]

    def album_extras(self, album_id: str) -> tuple[list[AlbumRef], list[AlbumRef]]:
        self._require_login()
        try:
            album = self._session.album(album_id)
            artist = getattr(album, "artist", None)

            def more() -> list:
                return artist.get_albums(limit=20) if artist is not None and getattr(artist, "id", None) else []

            def similar() -> list:
                try:
                    return album.similar()
                except (MetadataNotAvailable, ObjectNotFound):
                    return []

            more_f, sim_f = self._pool.submit(more), self._pool.submit(similar)
            more_refs = [self._album_ref(a) for a in more_f.result() if str(a.id) != str(album_id)]
            return more_refs, [self._album_ref(a) for a in sim_f.result()]
        except Exception as exc:
            raise _translate(exc, "load more albums") from None

    def mix_tracks(self, mix_id: str) -> list[TrackRef]:
        self._require_login()
        try:
            items = self._session.mix(mix_id).items()
        except Exception as exc:
            raise _translate(exc, "load the mix") from None
        return [self._remember(t) for t in items if isinstance(t, tidalapi.media.Track)]

    def artist_page(self, artist_id: str) -> ArtistPage | None:
        self._require_login()
        try:
            a = self._session.artist(artist_id)
            top = self._pool.submit(a.get_top_tracks, 50)          # the artist page shows 5, "View all" the rest
            albums = self._pool.submit(a.get_albums, 50)
            singles = self._pool.submit(a.get_ep_singles, 50)
            other = self._pool.submit(a.get_other, 30)
            similar = self._pool.submit(a.get_similar)
            bio = self._pool.submit(a.get_bio)

            def safe(fut: Any, default: Any = None) -> Any:
                try:
                    return fut.result() or (default if default is not None else [])
                except Exception:   # optional sections: a missing one must not break the page
                    return default if default is not None else []

            tops = [self._remember(t) for t in safe(top)]
            ref = self._artist_ref(a)
            if not ref.picture:
                ref = _replace(ref, picture=next((t.cover for t in tops if t.cover), None))
                self._artist_pics[ref.id] = ref.picture
            return ArtistPage(ref, tops, [self._album_ref(x) for x in safe(albums)],
                              [self._album_ref(x) for x in safe(singles)],
                              [self._album_ref(x) for x in safe(other)],
                              self._with_pictures([self._artist_ref(x) for x in safe(similar)][:20]),
                              clean_bio(safe(bio, "")))
        except Exception as exc:
            raise _translate(exc, "load the artist") from None

    def home(self) -> list[Shelf]:
        """TIDAL's personal home page (shortcuts, recently played, mixes, recommendations...)."""
        self._require_login()

        def load() -> list[Shelf]:
            page = self._session.home()
            shelves = []
            for cat in page.categories or []:
                items = [r for r in (self._to_ref(i) for i in (getattr(cat, "items", None) or [])) if r is not None]
                if not items:
                    continue
                kind = {"ShortcutList": "shortcuts", "TrackList": "tracks"}.get(type(cat).__name__, "cards")
                shelves.append(Shelf(getattr(cat, "title", None) or "", items, kind))
            artists = [i for s in shelves for i in s.items if isinstance(i, ArtistRef) and not i.picture]
            if artists:
                filled = {a.id: a for a in self._with_pictures(artists)}
                for s in shelves:
                    s.items = [filled.get(i.id, i) if isinstance(i, ArtistRef) else i for i in s.items]
            return shelves

        try:
            return self._cached("home", load, ttl=600)
        except Exception as exc:
            raise _translate(exc, "load the home page") from None

    def _bare_track(self, track_id: str) -> Any:
        t = tidalapi.media.Track(self._session)  # no request: only the id is needed
        t.id = int(track_id)
        return t

    def lyrics(self, track_id: str) -> Lyrics | None:
        self._require_login()
        try:
            ly = self._bare_track(track_id).lyrics()
        except (MetadataNotAvailable, ObjectNotFound):
            return None
        except Exception as exc:
            raise _translate(exc, "load the lyrics") from None
        return Lyrics(text=ly.text or "", lines=parse_lrc(ly.subtitles or ""))

    def track_radio(self, track_id: str) -> list[TrackRef]:
        self._require_login()
        try:
            return [self._remember(t) for t in self._bare_track(track_id).get_track_radio(limit=50)]
        except (MetadataNotAvailable, ObjectNotFound):
            return []
        except Exception as exc:
            raise _translate(exc, "load similar tracks") from None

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
                t = self._tracks.get(track.id)
            if t is None:
                t = self._session.track(int(track.id))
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
            replay_gain=_float_or_none(getattr(stream, "track_replay_gain", None)),
            peak_amplitude=_float_or_none(getattr(stream, "track_peak_amplitude", None)),
        )
        return PlaybackItem(url=url, title=track.display, stream_info=info, cleanup=cleanup)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        shutil.rmtree(self._tmp, ignore_errors=True)
