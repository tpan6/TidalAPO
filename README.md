# TidalAPO

Free, open-source Windows 11 music player that

* plays through **WASAPI exclusive** mode on the DAC you choose,
* **switches the output sample rate to each track** (44.1 kHz track → 44.1 kHz output,
  96 kHz → 96 kHz) - and refuses, rather than silently resamples, a rate your DAC rejects,
* applies your **Equalizer APO / Peace parametric EQ inside the player**
  (Equalizer APO itself cannot process WASAPI-exclusive streams),
* streams from your existing **TIDAL** subscription through an **unofficial**
  integration (tidalapi), and plays local files.

Your Equalizer APO installation and Windows settings are never modified.

## Status (exactly what works and what does not)

| Area | Status |
|---|---|
| EQ import (Preamp, PK/PEQ/Modal, LS/LSC/HS/HSC incl. 6/12/x dB slopes, LP/HP/BP/NO/AP) | **Done.** Semantics transcribed from Equalizer APO's source; anything else (GraphicEQ, Convolution, Include, Copy/Channel routing, Delay, If/Eval, IIR...) is rejected with line numbers. Not full APO compatibility. |
| EQ DSP | **Done.** Native libavfilter biquads in 64-bit float inside libmpv; verified to match APO's formulas within ~1e-10 dB at 44.1/48/96/192 kHz; coefficients recomputed per track rate (verified inside libmpv). |
| Per-track rate switching + guard | **Done; verified with real libmpv (null output) on Linux and in Windows CI** (mpv 0.41 build). Device reopened per track (`gapless-audio=no`); negotiated output rate checked against the decoded rate *before* playback starts; mismatch → stop, or explicit "RESAMPLED" fallback if you enable it. |
| WASAPI exclusive on a real DAC | **Implemented, NOT hardware-tested** (built on Linux). Run `docs/HARDWARE_CHECKLIST.md` part A. |
| TIDAL login / search / album / playlist / streaming | **Implemented and tested with mocks only.** Live access could not be verified: this build environment's network policy blocks TIDAL hosts, and login needs your browser. Run checklist part B. |
| GUI (PySide6) | **Done.** Dark, TIDAL-style layout: sidebar (Home, Mixes & Radio, Playlists with your folders, Albums, Tracks, Artists, Local files, Equalizer, Output, Account), back/forward + search, playlist/album/artist pages, play queue panel (history, "playing from", next up), player bar (shuffle/repeat, heart, volume, quality badge), Now Playing with synced lyrics, similar tracks and the signal path. Tested offscreen with libmpv and checked against a real library. |
| Portable Windows build | **Done.** PyInstaller + pinned, hash-verified libmpv and Vulkan loader. Built on a GitHub Windows Server 2022 runner where the frozen `TidalAPO-cli self-test` passes (libmpv loads, EQ + rate following through libmpv, Credential Manager backend, WASAPI COM probe); downloadable as the `TidalAPO-portable-win64` CI artifact. |
| EQ editors | **Done.** Per output device: draggable parametric EQ (peak / shelves / passes on a response graph, wheel or pinch for Q), 10-band and 31-band graphic EQs, or a preset from the library. Each DAC keeps its own EQ; switching devices switches it (an unconfigured device plays without EQ). |
| macOS (Apple Silicon) | **Implemented, NOT tested on a Mac** (built on Windows). CoreAudio exclusive output (hog mode, the DAC follows each track's rate), Keychain token storage, `TidalAPO.app` build (`packaging/build_macos.sh`, CI job on GitHub's `macos-14` runners). |
| DSD | Not supported (stereo PCM only). |

Details: [docs/FEASIBILITY.md](docs/FEASIBILITY.md) · [docs/TESTING.md](docs/TESTING.md) ·
[docs/EQ_COMPATIBILITY.md](docs/EQ_COMPATIBILITY.md) · [docs/TIDAL_INTEGRATION.md](docs/TIDAL_INTEGRATION.md) ·
[docs/HARDWARE_CHECKLIST.md](docs/HARDWARE_CHECKLIST.md)

## Run from source (Windows, PowerShell)

Requires Python 3.12 x64.

```bash
py -3.12 -m venv .venv
```

```bash
.venv\Scripts\python -m pip install -r requirements.txt
```

```bash
.venv\Scripts\python packaging\fetch_libmpv.py
```

```bash
.venv\Scripts\python -m tidalapo
```

`fetch_libmpv.py` downloads the pinned free libmpv build
(`mpv-dev-x86_64-20261101-git-48fca90e8c.7z`, shinchiro builds on SourceForge: mpv v0.41.0-1374,
FFmpeg N-128264) plus the Khronos/LunarG Vulkan loader 1.4.357.0 that `libmpv-2.dll` links against
(present on PCs with a GPU driver, missing on VMs/CI), verifies every archive and DLL against pinned
SHA-256 values and places them in `libmpv\`. It needs `tar.exe` (built into Windows 10/11) or 7-Zip.

## macOS (Apple Silicon)

Not yet tested on a Mac. From source (Terminal):

```bash
brew install mpv python@3.12
python3.12 -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements.txt
python -m tidalapo
```

App bundle: `bash packaging/build_macos.sh` produces `dist/TidalAPO.app` (libmpv bundled) and
`dist/TidalAPO-macos-arm64.zip`; CI builds the same zip on every push (artifact `TidalAPO-macos-arm64`). The app is
not notarized: the first time, right-click it and choose *Open*. Output uses CoreAudio; with *Exclusive mode* on,
mpv takes the DAC in hog mode and switches it to each track's sample rate.

## Portable build

```bash
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

Result: `dist\TidalAPO-portable-win64.zip` → unzip anywhere, run `TidalAPO\TidalAPO.exe`.
Console tools are in the same folder: `TidalAPO-cli.exe self-test | devices | probe-local | probe-tidal | tones | import-check`.

## Using it

1. **Output** (sidebar): pick your DAC, keep *WASAPI exclusive mode* on. *Device capabilities...* shows which
   rates Windows reports for exclusive mode. The panel separates **Requested** settings from
   **confirmed** state: decoded source rate, negotiated output rate, "Exclusive mode: CONFIRMED by
   WASAPI" (from mpv's WASAPI negotiation log), and the sample-rate check (MATCHED / RESAMPLED / BLOCKED).
   The badge at the bottom right of the player bar shows the same at a glance (amber = resampled or
   shared mode, red = blocked) and opens this page.
   The **headphones button** in the player bar switches the output device in one click (with each device's EQ
   shown); the full Output page is still there for details.
2. **Equalizer** (sidebar) - one EQ per output device, four modes:
   *Parametric* (drag points on the curve: left/right = frequency, up/down = gain; scroll, Ctrl+scroll or pinch =
   width/Q; double-click to add a peak; right-click for shelf / pass / remove; the table edits the same filters),
   *10-band* and *31-band* graphic EQs (sliders or drag the curve), and *Preset library*. *Auto preamp* removes
   clipping headroom problems; *Save as preset...* writes any of them as Equalizer APO text.
   *Preset library*: *Import APO preset...* (e.g. an AutoEq `ParametricEQ.txt` or a Peace preset). The original
   file is only read; a copy goes to `%APPDATA%\TidalAPO\presets`. Edit the preamp, toggle filters,
   bypass, *Save as...*. The headroom line warns if preamp + filters can exceed 0 dBFS; the post-EQ
   peak readout flags real clipping. EQ-processed audio is never labelled bit-perfect.
3. **TIDAL**: *Log in for Hi-Res (PKCE)* (paste the redirect address; needed for FLAC, including 24-bit).
   *Log in (browser)* (device code) is simpler, but such sessions have been observed to receive lossy AAC
   only; TidalAPO warns when TIDAL answers a lossless request with a lossy stream. Your password is only ever typed into TIDAL's
   own web page. Tokens go to the Windows Credential Manager.
4. **Local files** (sidebar): add files/folders, or create test tones (different pitch per rate).
5. **Browsing**: hover a track and click the ▶ that replaces its number to play the list from there
   ("Playing from" in the queue; double-click works too). Click a column header to sort. Right-click
   or "…" for *Play next*, *Add to queue*, *Add to playlist*, *Remove from this playlist* (your own),
   *Track radio*, *Go to album/artist*, *Copy track link*. Space plays/pauses, Ctrl+F searches,
   Alt+Left/Right go back/forward, Ctrl+Left/Right skip tracks. Cover art is cached in
   `%LOCALAPPDATA%\TidalAPO\cache`.
6. **Sync with TIDAL**: TidalAPO checks your account every 2 minutes and whenever you switch back to its
   window, and refreshes playlists, folders, saved tracks/albums/artists that changed in the TIDAL app.
   Edits made in TidalAPO (hearts, Follow, Add to playlist, Remove from this playlist, new playlists)
   are written to your TIDAL account straight away.
7. **Desktop shortcut**: `powershell -ExecutionPolicy Bypass -File packaging\create_shortcuts.ps1` adds
   "TidalAPO" (with its icon) to the Desktop and Start menu; it starts the app without a console window.
   A custom profile picture can be chosen on the Account page.

## Command-line probes (stage 1)

```bash
python -m tidalapo.cli devices
```

```bash
python -m tidalapo.cli probe-local --device "wasapi/{YOUR-GUID}" --eq "C:\path\to\preset.txt"
```

```bash
python -m tidalapo.cli probe-tidal --pkce --quality HI_RES_LOSSLESS --search "artist album"
```

Reports are written to `probe-output\*.json` (redacted). Linux/macOS: `--ao null --exclusive no` gives a
logic dry run of `probe-local` (explicitly labelled as not WASAPI).

## Tests

```bash
python -m pip install -r requirements-dev.txt
```

```bash
python -m pytest -q
```

131 tests pass on Linux (plus 1 Windows-only COM test); the same suite runs on Windows in CI: unit, mocked TIDAL, real ffmpeg DSP verification, real libmpv engine tests, offscreen GUI.
See [docs/TESTING.md](docs/TESTING.md) for which are mocked, which are real integration tests, and which
hardware tests are still pending.

## Important notes

* **Unofficial TIDAL access.** tidalapi uses TIDAL's private API with credentials embedded in the
  library. It is not endorsed by TIDAL, may break at any time and may conflict with TIDAL's terms. It
  does not bypass your subscription, and TidalAPO does not bypass DRM: encrypted/DRM manifests are refused.
* **Shared mode** (exclusive unticked) routes audio through the Windows mixer, where Equalizer APO (if
  installed on that device) would EQ the signal a second time.
* Logs (`%APPDATA%\TidalAPO\logs`) redact tokens, authorization codes and signed stream URLs.

## Layout

```
tidalapo/eq/         APO parser (strict), reference biquads, lavfi renderer, headroom, presets
tidalapo/audio/      engine interface, libmpv engine + rate guard, native WASAPI probe
tidalapo/providers/  provider interface, local files, unofficial TIDAL (tidalapi)
tidalapo/auth/       Windows Credential Manager token store (keyring)
tidalapo/ui/         PySide6 GUI (controller, panels, workers)
tidalapo/probes/     stage-1 feasibility probes (also in TidalAPO-cli)
packaging/           libmpv fetcher (pinned + SHA-256), PyInstaller spec, build script
tests/               see docs/TESTING.md
```

License: GPL-3.0-or-later (see [LICENSE](LICENSE)).
