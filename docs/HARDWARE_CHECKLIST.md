# Manual Windows / DAC checklist (hardware tests - PENDING)

None of these have been run yet: the project was built and tested on Linux
without a Windows machine or DAC. Please run them on your PC and keep the
JSON reports from `probe-output/`.

Use either the portable build (`TidalAPO\TidalAPO.exe`, console tools in
`TidalAPO\TidalAPO-cli.exe`) or a source checkout (`python -m tidalapo`,
`python -m tidalapo.cli ...`). Commands below use `TidalAPO-cli`.

**Leave your Windows audio settings and Equalizer APO alone.** In WASAPI
exclusive mode Windows bypasses the shared audio engine, including system APOs
such as Equalizer APO, so the EQ is applied once (by TidalAPO). In *shared*
mode Equalizer APO would process the signal again on top of TidalAPO's EQ - the
UI warns about this.

Record for each item: PASS / FAIL + what the status panel showed.

## Part A - local files, exclusive output, rate switching, EQ

| # | Steps | Expected |
|---|---|---|
| A1 | `TidalAPO-cli devices` | Your DAC is listed with its `wasapi/{...}` name and the rates it accepts in exclusive mode (read-only query). |
| A2 | `TidalAPO-cli self-test` | All checks OK, incl. the native WASAPI probe listing your DAC. |
| A3 | `TidalAPO-cli probe-local --device "wasapi/{...}" --eq "C:\path\to\your\preset.txt"` | For each tone 44.1/48/88.2/96/176.4/192 kHz the DAC supports: `exclusive=confirmed`, `verdict=matched`, output rate = source rate, "consistent with native probe", EQ peak ≈ reference. Rates the DAC rejects: `verdict=blocked` with an explanation and **no sound**. DAC display (if any) follows each rate. |
| A4 | Same as A3 plus `--allow-resampling` | Rejected rates now play with `verdict=resampled` (e.g. 176.4 → 192 kHz); supported rates still `matched`. |
| A5 | GUI: select the DAC, keep "WASAPI exclusive mode" on, import your preset (Equalizer → Import APO preset...) | Import succeeds, or fails with line-numbered reasons (nothing skipped silently). Filters/preamp shown; headroom line green, or red with a suggested preamp. |
| A6 | GUI: Local files → "Create test tones", let the queue play through | Each tone has a different pitch. Status panel per tone: Source X kHz, Output X kHz, Exclusive "CONFIRMED by WASAPI" with the "Accepted as ... (exclusive)" line, Sample-rate check "MATCHED", Signal processing "EQ ... coefficients computed for X kHz". DAC display follows. No rate is held from a previous track. |
| A7 | Play real music files with different rates (e.g. 44.1 kHz album → 96 kHz album) | Same as A6; audible EQ effect when toggling "Bypass EQ"; the post-EQ peak readout updates; set volume to 100 % and check "CLIPPING" never appears with a correctly attenuated preamp. |
| A8 | Seek several times inside a 96 kHz track | No dropout to another rate; status stays MATCHED; EQ stays active. |
| A9 | Start another app that uses the DAC exclusively (e.g. a player in WASAPI-exclusive/ASIO mode), then press Play in TidalAPO | Error "in use by another application (exclusive mode)"; no automatic skipping through the queue. Close the other app, press Play → plays. |
| A10 | During playback, unplug the DAC | "disconnected" error, playback paused. Re-plug → "Device reconnected. Press Play to resume" → Play resumes near the same position at the correct rate. |
| A11 | Stop playback, then play something in another app on the same DAC | Works: TidalAPO releases the device when idle. |
| A12 | Close TidalAPO while playing | Process exits cleanly; the DAC is immediately usable by other apps. |
| A13 | Untick "WASAPI exclusive mode" | Exclusive shows "not requested - SHARED mode ..." warning; output rate becomes the Windows mix format rate; with the resampling fallback off, tracks at other rates are BLOCKED. Re-tick exclusive afterwards. |
| A14 | (Optional) In Windows Sound → device Properties → Advanced, untick "Allow applications to take exclusive control", press Play; then restore the tick | Error "Windows does not allow exclusive mode for this device" (no silent fallback to shared mode). |

## Part B - TIDAL (unofficial, needs your subscription)

| # | Steps | Expected |
|---|---|---|
| B1 | `TidalAPO-cli probe-tidal --quality LOSSLESS --search "<an album you know>"` | Browser opens `link.tidal.com/...`; you approve; account summary printed; "FULL LENGTH CONFIRMED". Stream: "FLAC 16-bit / 44.1 kHz ... BTS", **or** (observed 2026-11-28) "MP4A 44.1 kHz HIGH (lossy)" followed by a `NOTE:` that TIDAL downgraded the device-code session - record which. |
| B2 | `TidalAPO-cli probe-tidal --pkce --quality HI_RES_LOSSLESS --search "<a hi-res album>"` | Login page in the browser; paste the "Oops" page address into the terminal; "FLAC 24-bit / 96 kHz (or 192) HI_RES_LOSSLESS via MPEG-DASH"; "FULL LENGTH CONFIRMED". |
| B3 | B2 plus `--play --device "wasapi/{...}" --eq preset.txt` | exclusive=confirmed, verdict=matched at the stream's rate, EQ enabled. |
| B4 | GUI: "Log in for Hi-Res (PKCE)", search, play an album/playlist mixing 44.1 and 96/192 kHz tracks | Stream line shows TIDAL's format; source/output follow each track; MATCHED; no preview warning. |
| B5 | Restart TidalAPO | "TIDAL session restored" without logging in again. Windows Credential Manager → Generic Credentials shows `TidalAPO/tidal` entries. "Log out" removes them. |
| B6 | Open `%APPDATA%\TidalAPO\logs\tidalapo.log` | No access/refresh tokens, no authorization codes, no full signed stream URLs (they appear as `https://host/<redacted>`). |

If B1/B2 fail, the printed `BLOCKED:` message and `probe-output/probe_tidal_report.json`
identify the blocker (e.g. HTTP 403 from TIDAL → the unofficial client was refused;
preview-only → subscription/region/session issue; DRM refusal → TIDAL served an
encrypted stream, which is not played).
