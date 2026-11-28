# Test matrix

Run: `python -m pytest -q` (set `QT_QPA_PLATFORM=offscreen` on headless
machines; the DSP tests need `ffmpeg` on PATH, the engine/GUI tests need libmpv).

| Category | File | What it proves | What it does NOT prove |
|---|---|---|---|
| Unit (pure logic) | `test_apo_parser.py` | Every APO filter type/variant, defaults, corner shelves, decimal comma, thousands heuristic, case sensitivity, all rejection paths, round-trip writer, preset store, read-only import | - |
| Unit | `test_analysis.py` | Headroom/suggested preamp, lavfi string shape (no bass/treble, f64) | - |
| Unit | `test_rate_guard_and_redaction.py` | Rate verdicts, parsing of mpv's WASAPI "Accepted as" line (format string from mpv source), device-error classification, no bit-perfect claims, redaction of URLs/tokens/codes incl. tracebacks | - |
| Unit | `test_wasapi_probe_layout.py` | WAVEFORMATEX(TENSIBLE)/GUID/PROPVARIANT layouts = Windows SDK sizes, mpv device-name mapping. On Windows also runs the real COM probe. | Behaviour of your DAC |
| Unit | `test_queue_settings.py` | Queue navigation/editing; settings never allow `gapless=yes` | - |
| **Mocked** | `test_tidal_provider_mocked.py` | Device/PKCE login flows, token persistence, rotated refresh token, logout, DRM/encryption refusal (BTS + DASH ContentProtection), DASH temp-file lifecycle, Atmos refusal, tidalapi API surface exists in the pinned version | That TIDAL currently accepts tidalapi's client / your account |
| **Mocked** | `test_token_store.py` | Chunking under the Credential Manager blob limit, insecure backend refusal | The real Windows Credential Manager |
| **Real integration** (ffmpeg) | `test_lavfi_response.py` | The exact lavfi graph = APO reference within ~1e-10 dB at 44.1/48/96/192 kHz (magnitude and phase); closed-form values; `bass` ≠ APO shelf; Nyquist bypass | mpv's audio output |
| **Real integration** (libmpv, null output) | `test_mpv_engine_libmpv.py` | Rate follows each track with EQ; coefficients recalculated in-situ (−14.00 dBFS at every rate); guard blocks mismatch before playback; labelled resampling fallback; seek/pause/volume/EQ bypass; missing device reported | WASAPI, exclusive mode, a DAC |
| **Real integration** (Qt offscreen + libmpv + mocked provider) | `test_gui_offscreen.py` | UI wiring: login dialog, search → queue → play, auto-advance 44.1→96 kHz, EQ import/suggested preamp/bypass, BLOCKED shown in panel and banner | Real TIDAL, WASAPI |
| CI (Windows Server 2022 runner) | `.github/workflows/ci.yml` | The whole suite on Windows with the pinned `libmpv-2.dll` + bundled Vulkan loader (`TIDALAPO_REQUIRE_LIBMPV=1`: libmpv tests fail instead of skipping), incl. engine/GUI tests (null output) and a real WASAPI device lookup for a missing endpoint; real COM probe; PyInstaller build; frozen `TidalAPO-cli self-test`. The ffmpeg DSP tests are skipped there (no ffmpeg on the runner) - they run in the Linux job. | DAC behaviour (runners have no audio endpoints) |
| **Hardware - PENDING** | `docs/HARDWARE_CHECKLIST.md` | Real exclusive output-rate transitions with EQ on your DAC, busy/unplug/seek/shutdown, live TIDAL | - |

Probes (manual, produce JSON reports in `probe-output/`):

* `TidalAPO-cli devices` / `python probes/probe_wasapi_formats.py`
* `TidalAPO-cli probe-local` / `python probes/probe_local_playback.py`
* `TidalAPO-cli probe-tidal` / `python probes/probe_tidal.py`
