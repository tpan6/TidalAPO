# Stage 1 - feasibility report

Environment used to build this: a Linux container (Ubuntu 24.04, Python 3.12,
libmpv 0.37, ffmpeg 6.1) **without** Windows, without a DAC, and with a network
policy that blocks TIDAL's hosts. Everything below says how it was verified.

## 1. Local playback via WASAPI exclusive at different rates, with EQ

### Design facts verified in upstream source (mpv `master`, Nov 2026)

| Question | Finding | Source |
|---|---|---|
| Does mpv's WASAPI output support exclusive mode on a chosen device? | Yes: `--ao=wasapi --audio-device=wasapi/{GUID} --audio-exclusive=yes`. Device names = endpoint ID minus `{0.0.0.00000000}.`. | `ao_wasapi_utils.c` (`get_device_desc`, `find_formats`) |
| What happens if the DAC rejects the track's rate in exclusive mode? | mpv **silently** picks another supported rate (`af_select_best_samplerate`: lowest multiple, else highest) and resamples. | `search_samplerates()` |
| Does it fall back to shared mode? | No - with `audio-exclusive=yes` only exclusive formats are tried; failure means no output. | `find_formats()` |
| Can exclusive mode be confirmed? | Verbose log `Accepted as <chmap> <fmt> @ <rate>hz -> <wf> (exclusive|shared)`. | `set_ao_format()` |
| Gapless | `yes` keeps the first file's device format for the whole playlist (resampling later tracks); `weak` (default) reopens on format change; `no` always reopens. | `player/audio.c`, options docs |
| Source vs output format | `audio-params` = decoder output, `audio-out-params` = what is written to the audio API. | `DOCS/man/input.rst` |
| Device busy / lost | `AUDCLNT_E_DEVICE_IN_USE` / `..._INVALIDATED` → retries ~1 s, then the output fails; hotplug updates `audio-device-list`. | `ao_wasapi_utils.c`, `ao_wasapi.c` |

All of these exact strings are present in the pinned Windows `libmpv-2.dll`
(mpv v0.41.0-1374-g48fca90e8, FFmpeg N-128264) - checked in the binary.

### Resulting design

* `gapless-audio=no`, `audio-samplerate=0`: the device is reopened per track at
  the decoded rate.
* **Paused-open guard**: every track is loaded paused; mpv opens the audio
  output while paused, so `audio-out-params` vs `audio-params` is compared
  **before any sample is played**. Mismatch → stop with an explanation, unless
  the user enabled the labelled resampling fallback (then status = RESAMPLED).
* Exclusive state is "CONFIRMED" only with the WASAPI log evidence.
* EQ = libavfilter graph in mpv's `af` chain (native, f64), coefficients
  recomputed by libavfilter for each track's rate.
* Native read-only WASAPI probe (`IAudioClient::IsFormatSupported`, exclusive)
  predicts per device which rates will match - used to explain and cross-check.

### Verified here (real libmpv, null audio output - not WASAPI)

* Output follows every track: 44.1 → 96 → 48 → 192 → 44.1 kHz with `gapless-audio=no`/`weak`;
  with `yes` in a playlist the 96 kHz track is held at 44.1 kHz (the pitfall).
* The output is opened while paused (format known at position 0, paused).
* A forced device rate (simulating a DAC that rejects the rate) is detected:
  96 kHz source / 48 kHz output → BLOCKED and stopped; with fallback → RESAMPLED.
* EQ coefficients are recalculated per rate *inside mpv*: −20 dBFS tone through
  PK +6 dB → −14.00 dBFS post-EQ at 44.1/48/96/192 kHz in one session.
* The exact lavfi graph matches the APO-transcribed reference to ~1e-10 dB at
  44.1/48/96/192 kHz (ffmpeg binary, impulse response).
* Output failure → `end-file` error, reported (not skipped).

### Found by CI (GitHub Actions, Linux + Windows Server 2022 runners)

* **Event coalescing race** (Linux runner): mpv coalesces property notifications,
  so the paused-open → unpause round trip can produce *no* `pause` event, and two
  consecutive tracks of equal length produce no `duration` event. The engine now
  records pause changes it makes itself and reads `duration` when the guard passes.
* **Hidden dependency** (Windows runner): `libmpv-2.dll` hard-imports `vulkan-1.dll`
  (Vulkan loader; normally installed by GPU drivers). Without it Windows refuses to
  load libmpv. The pinned, signed Khronos/LunarG loader is now fetched with SHA-256
  verification and bundled next to `libmpv-2.dll`; CI fails instead of skipping when
  libmpv cannot be loaded.
* **LuaJIT + faulthandler** (Windows runner): mpv's default built-in Lua scripts raise
  handled SEH exceptions that pytest's faulthandler turned into a crash. The player
  now disables all built-in scripts (it needs none).

Result after these fixes (CI run 3): Linux 131 passed; Windows 111 passed / 20 skipped
(only the ffmpeg-binary DSP tests, which run on Linux); PyInstaller build OK; frozen
`TidalAPO-cli self-test` on Windows: libmpv v0.41.0-1374 loads, EQ measured −14.00 dBFS
at 44.1 and 96 kHz through libmpv, `WinVaultKeyring` credential backend, WASAPI COM
probe runs (the runner has 0 audio endpoints).

### Still to verify on your hardware

Real WASAPI exclusive negotiation per rate with your DAC, device busy,
unplug/replug, and the absence of audible glitches: `docs/HARDWARE_CHECKLIST.md`
part A (`TidalAPO-cli probe-local ...`).

## 2. TIDAL authentication and full-length playback route

| Route | Result |
|---|---|
| Official TIDAL developer platform / SDKs | Player SDKs (web/Android/iOS) use CENC-encrypted fMP4 with Widevine/FairPlay, no desktop/exclusive output. Not usable for a WASAPI-exclusive EQ player without DRM circumvention → **not used**. `developer.tidal.com` itself could not be read (host blocked here). |
| tidalapi 0.8.11 (unofficial) | Device-code login (≤16/44.1 per tidalapi docs; observed to receive lossy AAC only) and PKCE login (FLAC incl. Hi-Res); `playbackinfopostpaywall` → BTS (direct FLAC) or MPEG-DASH (FLAC in fMP4) manifests. **Chosen**, isolated behind `StreamingProvider`, clearly labelled unofficial. |

Verified here: API surface against the pinned tidalapi source; provider logic
with mocks; mpv playback of a FLAC-in-fMP4 DASH MPD with absolute HTTP segment
URLs (the shape of TIDAL's hi-res manifests) to EOF; the full-length/preview
detector on local streams.

**Exact blocker for live verification in this environment:** the environment's
egress policy refuses `auth.tidal.com`, `api.tidal.com`, `developer.tidal.com`
and `tidalapi.netlify.app` (HTTP 403 from the proxy), and a login needs your
browser and account anyway. Live status is therefore **unverified**; run
`TidalAPO-cli probe-tidal` (checklist part B). If TIDAL has blocked tidalapi's
client credentials, the probe reports the HTTP status as the blocker.

## Conclusion

Local exclusive playback with per-track rate switching and an APO-compatible
EQ is feasible with libmpv and is implemented; the remaining risk is
device-specific WASAPI behaviour, covered by the hardware checklist. TIDAL
streaming is feasible only through the unofficial tidalapi route; it is
implemented but must be confirmed live on your machine.
