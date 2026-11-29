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
| GUI (PySide6) | **Done** (queue, transport, seek, volume, DAC selection, requested vs confirmed output, source vs output rate, EQ panel with bypass/preamp/headroom/clip readout, TIDAL login/search). Tested offscreen with libmpv. |
| Portable Windows build | **Done.** PyInstaller + pinned, hash-verified libmpv and Vulkan loader. Built on a GitHub Windows Server 2022 runner where the frozen `TidalAPO-cli self-test` passes (libmpv loads, EQ + rate following through libmpv, Credential Manager backend, WASAPI COM probe); downloadable as the `TidalAPO-portable-win64` CI artifact. |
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

## Portable build

```bash
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

Result: `dist\TidalAPO-portable-win64.zip` → unzip anywhere, run `TidalAPO\TidalAPO.exe`.
Console tools are in the same folder: `TidalAPO-cli.exe self-test | devices | probe-local | probe-tidal | tones | import-check`.

## Using it

1. **Output**: pick your DAC, keep *WASAPI exclusive mode* on. *Device capabilities...* shows which
   rates Windows reports for exclusive mode. The panel separates **Requested** settings from
   **confirmed** state: decoded source rate, negotiated output rate, "Exclusive mode: CONFIRMED by
   WASAPI" (from mpv's WASAPI negotiation log), and the sample-rate check (MATCHED / RESAMPLED / BLOCKED).
2. **EQ**: *Import APO preset...* (e.g. an AutoEq `ParametricEQ.txt` or a Peace preset). The original
   file is only read; a copy goes to `%APPDATA%\TidalAPO\presets`. Edit the preamp, toggle filters,
   bypass, *Save as...*. The headroom line warns if preamp + filters can exceed 0 dBFS; the post-EQ
   peak readout flags real clipping. EQ-processed audio is never labelled bit-perfect.
3. **TIDAL**: *Log in for Hi-Res (PKCE)* (paste the redirect address; needed for FLAC, including 24-bit).
   *Log in (browser)* (device code) is simpler, but such sessions have been observed to receive lossy AAC
   only; TidalAPO warns when TIDAL answers a lossless request with a lossy stream. Your password is only ever typed into TIDAL's
   own web page. Tokens go to the Windows Credential Manager.
4. **Local files** tab: add files/folders, or create test tones (different pitch per rate).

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
