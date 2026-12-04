"""MOCKED tests of the unofficial TIDAL provider.

No network access and no TIDAL account: tidalapi's Session is replaced by a
fake that mimics the tidalapi 0.8.11 API surface the provider uses. These
tests prove the provider's own logic (login flows, token persistence, DRM
refusal, manifest handling) - NOT that TIDAL currently accepts the client.
The real check is probes/probe_tidal.py on the user's machine.
"""

from __future__ import annotations

import base64
import json
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest
import tidalapi
from tidalapi.exceptions import AuthenticationError

from tidalapo.auth.token_store import MemoryTokenStore
from tidalapo.providers.base import (
    AuthState,
    DrmProtectedError,
    NotLoggedInError,
    ProviderError,
    TrackRef,
    UnsupportedStreamError,
)
from tidalapo.providers.tidal_unofficial import RotatingTokenSession, TidalUnofficialProvider, has_content_protection

MPD = """<?xml version='1.0' encoding='UTF-8'?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT3M2S" type="static">
<Period id="0"><AdaptationSet id="0" contentType="audio" mimeType="audio/mp4" segmentAlignment="true">
<Representation id="FLAC,96000,24" codecs="flac" bandwidth="3000000" audioSamplingRate="96000">
<SegmentTemplate timescale="96000" initialization="https://cdn.example/init.mp4?token=abc" media="https://cdn.example/$Number$.mp4?token=abc" startNumber="1">
<SegmentTimeline><S d="393216" r="3"/><S d="100000"/></SegmentTimeline></SegmentTemplate></Representation></AdaptationSet></Period></MPD>"""
MPD_DRM = MPD.replace('<Representation', '<ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/><Representation')


class FakeManifest:
    def __init__(self, kind, codecs="FLAC", encryption="NONE", key=None, sample_rate=44100):
        self.codecs, self.encryption_type, self.encryption_key = codecs, encryption, key
        self.sample_rate = sample_rate
        self._kind = kind

    @property
    def is_encrypted(self):
        return bool(self.encryption_key)

    def get_urls(self):
        return ["https://cdn.example/track.flac?token=secret"]


class FakeStream:
    def __init__(self, kind="bts", mpd=MPD, audio_mode="STEREO", manifest=None, bit_depth=16, sample_rate=44100,
                 quality="LOSSLESS"):
        self.is_bts, self.is_mpd = kind == "bts", kind == "mpd"
        self.manifest_mime_type = "application/vnd.tidal.bts" if kind == "bts" else "application/dash+xml"
        self.audio_mode, self.bit_depth, self.sample_rate, self.audio_quality = audio_mode, bit_depth, sample_rate, quality
        self._mpd, self._manifest = mpd, manifest or FakeManifest(kind, sample_rate=sample_rate)

    def get_stream_manifest(self):
        return self._manifest

    def get_manifest_data(self):
        return self._mpd


class FakeTrack:
    def __init__(self, tid=1, stream=None, allow=True):
        self.id, self.name, self.full_name, self.duration = tid, "Song", "Song (Remaster)", 182
        self.artist, self.album = SimpleNamespace(name="Artist"), SimpleNamespace(name="Album")
        self.audio_quality, self.is_hi_res_lossless, self.allow_streaming = "LOSSLESS", False, allow
        self._stream = stream or FakeStream()

    def get_stream(self):
        return self._stream


class FakeSession:
    def __init__(self):
        self.config = SimpleNamespace(pkce_uri_redirect="https://tidal.com/android/login/auth")
        self.token_type = self.access_token = self.refresh_token = self.expiry_time = None
        self.is_pkce = False
        self.country_code = "DE"
        self.logged_in = False
        self.audio_quality = None
        self.tracks = {1: FakeTrack()}
        self.load_raises = None

    def _set_tokens(self, pkce):
        self.token_type, self.access_token, self.refresh_token, self.is_pkce = "Bearer", "AT", "RT", pkce
        self.logged_in = True

    def login_oauth(self):
        inner: Future = Future()
        link = SimpleNamespace(verification_uri_complete="link.tidal.com/ABCDE", user_code="ABCDE", expires_in=300)

        def finish():
            self._set_tokens(False)
            inner.set_result(True)
        self.finish_device = finish
        return link, inner

    def check_login(self):
        return self.logged_in

    def pkce_login_url(self):
        return "https://login.tidal.com/authorize?response_type=code&code_challenge=x"

    def pkce_get_auth_token(self, url):
        assert "code=" in url
        return {"access_token": "AT", "refresh_token": "RT", "token_type": "Bearer", "expires_in": 3600}

    def process_auth_token(self, token, is_pkce_token=True):
        self._set_tokens(is_pkce_token)

    def load_oauth_session(self, token_type, access_token, refresh_token=None, expiry_time=None, is_pkce=False):
        if self.load_raises:
            raise self.load_raises
        self.token_type, self.access_token, self.refresh_token, self.is_pkce = token_type, access_token, refresh_token, is_pkce
        self.logged_in = True
        return True

    def track(self, tid):
        return self.tracks[tid]

    def search(self, query, models=None, limit=50):
        return {"tracks": [self.tracks[1]], "albums": [SimpleNamespace(id=7, name="LP", artist=SimpleNamespace(name="A"),
                                                                       year=2001, num_tracks=10)],
                "playlists": [SimpleNamespace(id="uuid-1", name="Mix", creator=None, num_tracks=3)]}


def make_provider(session=None, store=None):
    session = session or FakeSession()
    store = store or MemoryTokenStore()
    return TidalUnofficialProvider(store, session_factory=lambda: session), session, store


def logged_in_provider(**kw):
    prov, sess, store = make_provider(**kw)
    challenge, fut = prov.start_device_login()
    sess.finish_device()
    assert fut.result(timeout=2) is True
    return prov, sess, store


def test_device_login_persists_tokens_and_never_asks_for_password():
    prov, sess, store = make_provider()
    challenge, fut = prov.start_device_login()
    assert challenge.kind == "device_code" and challenge.url == "https://link.tidal.com/ABCDE"
    assert "never sees your password" in challenge.instructions
    assert prov.auth_state() is AuthState.PENDING
    sess.finish_device()
    assert fut.result(timeout=2)
    assert prov.auth_state() is AuthState.LOGGED_IN
    assert store.load()["refresh_token"] == "RT" and store.load()["is_pkce"] is False


def test_pkce_login_validates_redirect_url():
    prov, sess, store = make_provider()
    ch = prov.start_pkce_login()
    assert ch.kind == "pkce" and ch.url.startswith("https://login.tidal.com/")
    with pytest.raises(ProviderError):
        prov.complete_pkce_login("https://evil.example/?code=1")
    assert prov.complete_pkce_login("https://tidal.com/android/login/auth?code=ONE-TIME&lang=en")
    assert store.load()["is_pkce"] is True
    assert "PKCE" in prov.account_summary()


def test_restore_and_invalid_session_clears_store():
    store = MemoryTokenStore()
    store.save({"token_type": "Bearer", "access_token": "AT", "refresh_token": "RT", "is_pkce": True,
                "expiry_time": "2026-01-01T00:00:00"})
    prov, sess, _ = make_provider(store=store)
    assert prov.restore_session() and sess.is_pkce is True
    sess2 = FakeSession()
    sess2.load_raises = AuthenticationError("invalid_grant")
    prov2, _, _ = make_provider(session=sess2, store=store)
    assert prov2.restore_session() is False
    assert store.load() is None


def test_logout_clears_store():
    prov, sess, store = logged_in_provider()
    prov.logout()
    assert store.load() is None and prov.auth_state() is AuthState.LOGGED_OUT
    with pytest.raises(NotLoggedInError):
        prov.search("x")


def test_search_maps_results():
    prov, *_ = logged_in_provider()
    res = prov.search("song")
    assert res.tracks[0] == TrackRef("tidal", "1", "Song (Remaster)", "Artist", "Album", 182.0, "LOSSLESS")
    assert res.albums[0].title == "LP" and res.playlists[0].id == "uuid-1"


def test_track_lookup_by_id_has_length_and_quality():
    prov, *_ = logged_in_provider()
    assert prov.track("1") == TrackRef("tidal", "1", "Song (Remaster)", "Artist", "Album", 182.0, "LOSSLESS")


def test_device_code_summary_points_to_pkce():
    prov, *_ = logged_in_provider()
    summary = prov.account_summary()
    assert "device-code" in summary and "AAC" in summary and "PKCE" in summary


def test_lossy_aac_stream_is_labelled_lossy():
    sess = FakeSession()
    sess.tracks[1] = FakeTrack(stream=FakeStream(manifest=FakeManifest("bts", codecs="MP4A"), quality="HIGH"))
    prov, *_ = logged_in_provider(session=sess)
    info = prov.resolve(TrackRef("tidal", "1", "Song")).stream_info
    assert info.lossy
    assert info.describe() == "MP4A 44.1 kHz HIGH (lossy)"  # no PCM bit depth for AAC


def test_resolve_bts_direct_flac():
    prov, *_ = logged_in_provider()
    item = prov.resolve(TrackRef("tidal", "1", "Song"))
    assert item.url.startswith("https://cdn.example/track.flac")
    assert item.stream_info.codec == "FLAC" and item.stream_info.sample_rate == 44100
    assert item.stream_info.origin == "tidal" and item.cleanup is None


def test_resolve_dash_writes_private_manifest_and_cleans_up():
    sess = FakeSession()
    sess.tracks[1] = FakeTrack(stream=FakeStream("mpd", sample_rate=96000, bit_depth=24, quality="HI_RES_LOSSLESS",
                                                 manifest=FakeManifest("mpd", sample_rate=96000)))
    prov, *_ = logged_in_provider(session=sess)
    item = prov.resolve(TrackRef("tidal", "1", "Song", duration=182))
    p = Path(item.url)
    assert p.suffix == ".mpd" and p.read_text() == MPD
    assert item.stream_info.sample_rate == 96000 and item.stream_info.bit_depth == 24
    assert item.stream_info.delivery == "MPEG-DASH" and item.stream_info.expected_duration == 182
    item.cleanup()
    assert not p.exists()
    prov.shutdown()


@pytest.mark.parametrize("stream", [
    FakeStream("mpd", mpd=MPD_DRM),
    FakeStream("bts", manifest=FakeManifest("bts", encryption="OLD_AES", key="k")),
    FakeStream("bts", manifest=FakeManifest("bts", encryption="NONE", key="k")),
])
def test_drm_or_encrypted_streams_are_refused(stream):
    sess = FakeSession()
    sess.tracks[1] = FakeTrack(stream=stream)
    prov, *_ = logged_in_provider(session=sess)
    with pytest.raises(DrmProtectedError):
        prov.resolve(TrackRef("tidal", "1", "Song"))


def test_atmos_and_unavailable_tracks_refused():
    sess = FakeSession()
    sess.tracks[1] = FakeTrack(stream=FakeStream(audio_mode="DOLBY_ATMOS"))
    sess.tracks[2] = FakeTrack(tid=2, allow=False)
    prov, *_ = logged_in_provider(session=sess)
    with pytest.raises(UnsupportedStreamError):
        prov.resolve(TrackRef("tidal", "1", "Song"))
    with pytest.raises(ProviderError):
        prov.resolve(TrackRef("tidal", "2", "Song"))


def test_has_content_protection():
    assert not has_content_protection(MPD)
    assert has_content_protection(MPD_DRM)
    assert has_content_protection(MPD.replace("<Period", '<Period xmlns:cenc="urn:mpeg:cenc:2013" cenc:default_KID="x"'))


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload, self.ok = status, payload, status == 200

    def json(self):
        return self._payload


def test_rotating_session_keeps_new_refresh_token():
    s = RotatingTokenSession(tidalapi.Config())
    calls = []
    s.request_session = SimpleNamespace(post=lambda url, params: (calls.append(params) or
                                                                   _Resp(200, {"access_token": "AT2", "expires_in": 60,
                                                                               "token_type": "Bearer", "refresh_token": "RT2"})))
    persisted = []
    s.on_tokens_changed = lambda: persisted.append((s.access_token, s.refresh_token))
    assert s.token_refresh("RT1")
    assert calls[0]["refresh_token"] == "RT1" and calls[0]["grant_type"] == "refresh_token"
    assert (s.access_token, s.refresh_token) == ("AT2", "RT2") and persisted == [("AT2", "RT2")]
    s.request_session = SimpleNamespace(post=lambda url, params: _Resp(400, {"error": "invalid_grant", "error_description": "x"}))
    with pytest.raises(AuthenticationError):
        s.token_refresh("RT2")


class _Json:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _v2_item(kind, ident, name, **data):
    if kind == "FOLDER":
        return {"itemType": "FOLDER", "name": name, "data": {"id": ident, "totalNumberOfItems": data.get("n", 0)}}
    return {"itemType": "PLAYLIST", "name": name, "data": {"uuid": ident, "title": name, "numberOfTracks": data.get("n", 1),
                                                           "duration": 60, "squareImage": "aa-bb", "creator": {"id": 42}}}


def test_library_root_follows_the_cursor_and_needs_no_per_playlist_requests():
    sess = FakeSession()
    sess.config.api_v2_location = "https://api.example/v2/"
    sess.user = SimpleNamespace(id=42)
    pages = {None: {"items": [_v2_item("FOLDER", "f1", "Chill", n=3), _v2_item("PLAYLIST", "p1", "Mine", n=5)],
                    "totalNumberOfItems": 3, "cursor": "C2"},
             "C2": {"items": [_v2_item("PLAYLIST", "p2", "More")], "totalNumberOfItems": 3, "cursor": None}}
    calls = []

    def request(method, path, base_url=None, params=None):
        calls.append((path, dict(params)))
        return _Json(pages[params.get("cursor")])

    sess.request = SimpleNamespace(request=request)
    prov, *_ = logged_in_provider(session=sess)
    folders, playlists = prov.library_root()
    assert [f.title for f in folders] == ["Chill"] and folders[0].num_items == 3
    assert [(p.title, p.owner, p.num_tracks) for p in playlists] == [("Mine", "Me", 5), ("More", "Me", 1)]
    assert playlists[0].cover == "https://resources.tidal.com/images/aa/bb/320x320.jpg"
    assert len(calls) == 2 and calls[1][1]["cursor"] == "C2" and "offset" not in calls[1][1]
    prov.library_root()
    assert len(calls) == 2            # cached
    prov.invalidate_cache()
    prov.library_root()
    assert len(calls) == 4


def test_favorite_tracks_pages_in_parallel_and_feeds_the_heart_ids():
    sess = FakeSession()
    tracks = [FakeTrack(tid=i) for i in range(1, 251)]
    asked = []

    def fav_tracks(limit, offset, order=None, order_direction=None):
        asked.append((limit, offset))
        return tracks[offset:offset + limit]

    sess.user = SimpleNamespace(id=1, favorites=SimpleNamespace(get_tracks_count=lambda: 250, tracks=fav_tracks))
    prov, *_ = logged_in_provider(session=sess)
    refs = prov.favorite_tracks()
    assert [r.id for r in refs] == [str(i) for i in range(1, 251)]
    assert asked == [(1000, 0)]
    assert prov.favorite_track_ids() == {str(i) for i in range(1, 251)}


def test_parse_lrc():
    from tidalapo.providers.base import parse_lrc

    assert parse_lrc("[00:18.42] first\n[01:02.5]second\nnoise\n[00:01.00] ") == [
        (1.0, ""), (18.42, "first"), (62.5, "second")]


def test_parallel_refresh_uses_the_rotated_token_once():
    s = RotatingTokenSession(tidalapi.Config())
    posts = []
    s.request_session = SimpleNamespace(post=lambda url, params: (posts.append(params["refresh_token"]) or
                                                                  _Resp(200, {"access_token": "AT2", "expires_in": 60,
                                                                              "token_type": "Bearer",
                                                                              "refresh_token": "RT2"})))
    s.refresh_token = "RT1"
    assert s.token_refresh("RT1")          # first failing request refreshes
    assert s.token_refresh("RT1")          # a parallel request that also saw RT1: no second refresh
    assert posts == ["RT1"] and s.refresh_token == "RT2"


def _snap(**over):
    base = {"root": ("f1",), "playlists": {"p1": ("Mix", 3, "t1")}, "tracks": (10, "99"), "albums": 5,
            "artists": 7, "mixes": ("m1",)}
    base.update(over)
    return base


def test_sync_reports_what_changed_and_drops_those_caches():
    prov, *_ = logged_in_provider()
    snaps = iter([_snap(), _snap(), _snap(playlists={"p1": ("Mix", 4, "t2")}, tracks=(11, "100"))])
    prov._snapshot = lambda: next(snaps)
    assert prov.sync_changes() == set()                 # first call: baseline only
    assert prov.sync_changes() == set()                 # nothing changed
    prov._cache.update({"fav_tracks": (0, []), "playlist:p1": (0, None), "fav_albums": (0, [])})
    assert prov.sync_changes() == {"playlist:p1", "tracks"}
    assert "fav_tracks" not in prov._cache and "playlist:p1" not in prov._cache and "fav_albums" in prov._cache


def test_remove_from_playlist_checks_the_position_first():
    prov, *_ = logged_in_provider()

    class FakeUserPlaylist:
        num_tracks = 3
        removed: list = []

        def tracks(self, limit=None, offset=0):
            ids = [7, 8, 9]
            return [SimpleNamespace(id=i) for i in ids[offset:offset + (limit or 3)]]

        def remove_by_indices(self, indices):
            self.removed.append(list(indices))
            return True

    pl = FakeUserPlaylist()
    prov._user_playlist = lambda pid: pl
    prov.remove_from_playlist("p", "8", 1)               # position still holds track 8
    prov.remove_from_playlist("p", "9", 0)               # moved meanwhile: found at index 2
    assert pl.removed == [[1], [2]]
    with pytest.raises(ProviderError):
        prov.remove_from_playlist("p", "42", 0)


def test_artist_without_picture_uses_top_track_cover(monkeypatch):
    from tidalapo.providers.base import ArtistRef

    class FakeArtist:
        def __init__(self, session, artist_id):
            self.id = artist_id

        def get_top_tracks(self, limit=None):
            return [SimpleNamespace(album=SimpleNamespace(cover="cc-dd"))]

    monkeypatch.setattr(tidalapi.artist, "Artist", FakeArtist)
    prov, *_ = logged_in_provider()
    out = prov._with_pictures([ArtistRef("tidal", "1", "No pic"), ArtistRef("tidal", "2", "Has", picture="x")])
    assert out[0].picture == "https://resources.tidal.com/images/cc/dd/320x320.jpg" and out[1].picture == "x"


def test_tidalapi_api_surface_used_by_provider_exists():
    """Guards against inventing API methods: everything the provider calls exists in the pinned tidalapi."""
    for name in ("login_oauth", "pkce_login_url", "pkce_get_auth_token", "process_auth_token", "load_oauth_session",
                 "check_login", "search", "album", "playlist", "track", "token_refresh", "home", "mix", "artist"):
        assert callable(getattr(tidalapi.Session, name)), name
    for name in ("tracks", "albums", "artists", "mixes", "get_tracks_count", "get_albums_count", "get_artists_count",
                 "add_track", "remove_track"):
        assert callable(getattr(tidalapi.user.Favorites, name)), name
    for name in ("lyrics", "get_track_radio"):
        assert callable(getattr(tidalapi.media.Track, name)), name
    for name in ("get_top_tracks", "get_albums", "get_ep_singles", "get_other", "get_similar", "get_bio"):
        assert callable(getattr(tidalapi.artist.Artist, name)), name
    for name in ("add_album", "remove_album", "add_artist", "remove_artist", "add_playlist", "remove_playlist"):
        assert callable(getattr(tidalapi.user.Favorites, name)), name
    for name in ("add", "remove_by_indices"):
        assert callable(getattr(tidalapi.playlist.UserPlaylist, name)), name
    assert callable(tidalapi.user.LoggedInUser.create_playlist) and callable(tidalapi.album.Album.similar)
    for name in ("get_stream",):
        assert callable(getattr(tidalapi.media.Track, name))
    for name in ("get_stream_manifest", "get_manifest_data"):
        assert callable(getattr(tidalapi.media.Stream, name))
    assert callable(tidalapi.media.StreamManifest.get_urls)
    assert isinstance(tidalapi.media.Stream.is_mpd, property) and isinstance(tidalapi.media.Stream.is_bts, property)
    assert tidalapi.Config().pkce_uri_redirect == "https://tidal.com/android/login/auth"
    assert {q.value for q in tidalapi.media.Quality} >= {"LOW", "HIGH", "LOSSLESS", "HI_RES_LOSSLESS"}


def test_every_credited_artist_is_kept_main_artist_first():
    prov, *_ = logged_in_provider()
    t = FakeTrack(5)
    main, feat = SimpleNamespace(id=11, name="Main"), SimpleNamespace(id=22, name="Guest")
    t.artist, t.artists = main, [feat, main]
    ref = prov._remember(t)
    assert ref.artist == "Main, Guest" and ref.artist_id == "11"
    assert ref.artist_links() == [("11", "Main"), ("22", "Guest")]
    solo = prov._remember(FakeTrack(6))            # no ids at all: plain text, nothing to link to
    assert solo.artist == "Artist" and solo.artist_links() == [(None, "Artist")]


def test_suggest_is_one_small_request_with_the_top_hit(monkeypatch):
    prov, sess, _ = logged_in_provider()
    top = object.__new__(tidalapi.artist.Artist)
    top.id, top.name, top.picture = 99, "Top Artist", None
    calls = []

    def search(query, models=None, limit=50):
        calls.append(limit)
        return {"tracks": [sess.tracks[1]], "albums": [], "playlists": [], "artists": [top], "top_hit": top}

    sess.search = search
    prov._with_pictures = lambda refs: pytest.fail("suggestions must not look up pictures")
    r = prov.suggest("top", limit=4)
    assert calls == [4]
    assert r.top_hit is not None and r.top_hit.name == "Top Artist" and r.top_hit.id == "99"
    assert [a.name for a in r.artists] == ["Top Artist"] and len(r.tracks) == 1
