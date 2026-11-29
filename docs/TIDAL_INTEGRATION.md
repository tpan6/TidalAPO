# TIDAL integration (unofficial)

## Why not TIDAL's official developer platform?

What could be verified (late 2026):

* TIDAL's official SDKs (`tidal-music/tidal-sdk` design docs, `tidal-sdk-web`,
  plus Android/iOS implementations) define a Player module that plays
  **fMP4/CMAF encrypted with CENC-CBCS** via DASH/HLS and "should support either
  Widevine or FairPlay DRM". The documented platforms are web, Android and iOS
  (ExoPlayer / AVPlayer). There is no Windows/desktop or Python SDK and no
  output-device / exclusive-mode API.
* A WASAPI-exclusive player that applies its own EQ needs decoded PCM. Getting
  that from the official DRM path would require circumventing DRM, which this
  project does not do.
* `developer.tidal.com` (API reference, terms, scopes) could **not** be read from
  the build environment (host blocked by the environment's network policy), so
  this project makes no claims about those pages.

## What is used instead: tidalapi 0.8.11

[`tidalapi`](https://github.com/EbbLabs/python-tidal) (LGPLv3, pinned to the
latest PyPI release 0.8.11) talks to the private endpoints TIDAL's own apps use
(`/v1/tracks/<id>/playbackinfopostpaywall`) with client credentials embedded in
the library.

* **Unofficial.** Not endorsed by TIDAL; may stop working at any time; use may
  conflict with TIDAL's terms of service. It needs your own paid subscription.
* **Isolated.** Everything TIDAL-specific is in
  `tidalapo/providers/tidal_unofficial.py` behind the `StreamingProvider`
  interface (`tidalapo/providers/base.py`). The engine, EQ and UI do not import
  tidalapi.
* **Only real API.** `tests/test_tidal_provider_mocked.py::test_tidalapi_api_surface_used_by_provider_exists`
  asserts that every tidalapi method the provider calls exists in the pinned
  version.

## Login (browser only, never your password)

| Flow | How | Max quality |
|---|---|---|
| Device code (`Session.login_oauth`) | App shows a `link.tidal.com/XXXXX` URL + code; you approve in the browser | tidalapi's docstring says lossless 16-bit/44.1 kHz ("PKCE ... is the only way how to get access to HiRes"), but **in a real test (2026-11-28, US account) TIDAL answered a LOSSLESS request with AAC "HIGH" (lossy)**. TidalAPO flags such a downgrade; use PKCE for FLAC. |
| PKCE (`pkce_login_url` / `pkce_get_auth_token` / `process_auth_token`) | You log in at `login.tidal.com`, land on an "Oops" page, paste that page's address (contains a one-time code) into the app | HI_RES_LOSSLESS, FLAC up to 24-bit/192 kHz (verified: FLAC 16/44.1 and 24/96 via MPEG-DASH) |

Tokens are stored in the **Windows Credential Manager** via `keyring`
(generic credentials named `TidalAPO/tidal`, split into chunks because a
credential blob is limited to 2560 bytes). Without a secure OS store (e.g. a
headless Linux box) the session is kept in memory only. "Log out" deletes the
stored credentials (tidalapi exposes no token-revocation call).

tidalapi 0.8.11 discards the **rotated refresh token** that TIDAL returns on
refresh (fixed on tidalapi `main`, v0.9.0, unreleased at the time of writing),
which logs users out after a few days. TidalAPO subclasses `tidalapi.Session`
and overrides `token_refresh` with the upstream fix, then re-persists the tokens.

## Streams and DRM policy

| Manifest | Handling |
|---|---|
| `application/vnd.tidal.bts` (direct file, e.g. FLAC 16/44.1) | URL handed to mpv. Refused if `encryptionType` ≠ `NONE` or a key id is present. |
| `application/dash+xml` (HI_RES_LOSSLESS: FLAC in fMP4) | tidalapi **always reports `NONE` encryption for DASH**, so TidalAPO checks the MPD itself and refuses any `ContentProtection` / `mp4protection` / `default_KID`. The MPD is written to a private temp file (it contains signed URLs) and deleted after use; mpv's DASH demuxer plays it. This also avoids tidalapi's segment-count bug (EbbLabs/python-tidal#420) in `get_urls()`/`get_hls()`. |
| Dolby Atmos / non-stereo | Refused (stereo PCM only). |

Nothing is ever decrypted. Signed URLs, tokens and authorization codes are
redacted from logs (`tidalapo/logsafe.py`).

Verified locally: mpv 0.37 (and the pinned Windows libmpv 0.41 build contains
the same DASH demuxer) plays a local MPD with absolute HTTP segment URLs
(FLAC-in-fMP4, 96 kHz) to EOF; `memory://` MPDs are **not** recognised, hence the
temp file.

## Full-length check

`TidalAPO-cli probe-tidal` (or `python probes/probe_tidal.py`) decodes the whole
stream with mpv's null output (`keep-open`, untimed) and compares the decoded
length with the catalogue length: a ~30 s result is reported as a **preview**.
The GUI also warns when TIDAL serves a ≤35 s stream for a longer track.

## Status

* Implemented and tested with **mocks** (no network): login flows, token
  persistence/rotation, DRM refusal, manifest handling, search/album/playlist
  mapping.
* **Not yet verified against the live service.** The build environment's
  network policy blocks `auth.tidal.com`, `api.tidal.com` and
  `developer.tidal.com`, and a real check needs your account in your browser.
  Run `probe-tidal` on your PC (see `docs/HARDWARE_CHECKLIST.md`, part B).
