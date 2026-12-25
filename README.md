# TidalAPO

A free, open-source hi-fi player for **TIDAL** and your own music files, for **Windows 11** and **macOS
(Apple Silicon)**. It plays bit-perfect to your DAC and switches the DAC to each song's own sample rate. It also
applies your Equalizer APO-style EQ inside the player, so your EQ keeps working in exclusive mode, where Equalizer
APO can't reach.

> [!WARNING]
> **TidalAPO is unofficial, so use it at your own risk.** It isn't made or endorsed by TIDAL, and it signs in
> through TIDAL's private API. That may go against TIDAL's terms, and TIDAL could suspend or close your account.
> You need your own paid TIDAL subscription. Playing local files doesn't need a TIDAL account.

![An album page while a hi-res song plays](docs/screenshots/album.png)

## Features

### Bit-perfect playback

- **Exclusive output.** TidalAPO uses WASAPI exclusive mode on Windows and CoreAudio hog mode on macOS. Nothing
  else mixes into your music or resamples it.
- **The DAC follows every song.** A 44.1 kHz song plays at 44.1 kHz and a 192 kHz song at 192 kHz. Before a song
  starts, TidalAPO checks the rate the DAC actually runs at. If the DAC can't play that rate, the song is stopped
  instead of quietly resampled. A resampling fallback is available but off by default, and it is always labelled.
- **Nothing is lost on the way.** With the EQ off, 16- and 24-bit songs reach the DAC unchanged. With the EQ or
  loudness matching on, processing runs in 64-bit floating point and goes to the DAC as 32-bit, so EQ and volume
  cuts don't cost resolution.
- **Best-quality resampling when it's unavoidable.** Shared mode, or a DAC that refuses a rate, uses the SoX
  resampler at very high quality.
- **Easy to check.** The badge in the player bar shows each song's format. It turns gold when a hi-res song is
  confirmed to play bit-for-bit at its own rate. *Output* and *Now Playing › Signal path* show the whole chain:
  the stream, the decoded format, the DAC's rate, confirmed exclusive mode and any processing.

### Equalizer

- **Equalizer APO-compatible parametric EQ,** run inside the player in 64-bit float. It uses the same filter
  math as Equalizer APO: peaks, shelves (including slopes in dB per octave), high and low passes, notch and
  all-pass.
- **Four ways to edit:**
  - drag points on the parametric curve;
  - a 10-band or 31-band graphic EQ;
  - a preset from your library.

  You can import Equalizer APO or Peace presets and AutoEq `ParametricEQ.txt` files, and save any EQ as an
  Equalizer APO preset.
- **One EQ per output device.** Switching DACs switches the EQ. Devices with a phone out and a line out (like the
  FiiO K11) remember which one is in use. Line out stays bit-perfect.
- **Headroom handled.** An automatic preamp and warnings stop clipping before it happens, and you can see each
  song's peak and true peak after the EQ.
- **Live spectrum and level meter.** The spectrum shows 61 bands (1/6 octave, 20 Hz to 20 kHz) of what you
  actually hear after the EQ. The meter shows the live level, the song's true peak, and a verdict for your DAC
  (OK, Close or Clips).
- **System-wide EQ (Windows, optional).** In shared mode, the same EQ can cover all of Windows through Equalizer
  APO. TidalAPO only adds one `Include` line and its own `TidalAPO.txt` to Equalizer APO's configuration, and
  changes nothing else there.

![The parametric EQ with the live spectrum](docs/screenshots/equalizer.png)

### Loudness matching

- **Every song at the same loudness, as you hear it.** TidalAPO measures each song itself: EBU R128 loudness and
  true peak, through your EQ. Measuring runs in the background, several times faster than real time. It starts
  with the song that's playing, then works through your play queue.
- **One fixed gain per song,** combined with the EQ's preamp. There's no compressor or limiter, so the music's
  dynamics are untouched. A song is never made louder than its peaks allow (−1 dBTP ceiling).
- **Your choice of target,** from −14 to −23 LUFS (−18 recommended). Until a song has been measured, TIDAL's own
  loudness figure stands in, corrected using the songs TidalAPO has already measured.
- **See it work.** *Output › Loudness* shows the song being measured, the songs in line and every song measured
  so far.
- **Off on line out,** which stays bit-perfect.

![The Loudness tab: measuring now, in line, measured](docs/screenshots/loudness.png)

### TIDAL

- **Your own TIDAL subscription,** up to Max quality (24-bit FLAC up to 192 kHz). TidalAPO connects through an
  unofficial integration (tidalapi).
- **Everything to browse:**
  - Home, Mixes & Radio, and your playlists with their folders;
  - your albums, tracks and artists;
  - search with suggestions;
  - album, artist and playlist pages, and track radio.
- **Now Playing:** big artwork, synced lyrics, similar tracks and the signal path.
- **Two-way sync.** Hearts, follows, playlist edits and new playlists go straight to your TIDAL account. Changes
  made in the TIDAL app show up within two minutes, or as soon as you switch back to TidalAPO.
- **Local files and folders** play too.

![Now Playing with similar tracks](docs/screenshots/now_playing.png)

![Search results](docs/screenshots/search.png)

### Pleasant to use

- **Smooth on fast screens.** Animations and scrolling run at your screen's refresh rate (for example 165 Hz
  instead of the usual 60 Hz), under a frosted-glass player bar.
- **Play queue panel** with your history and what you're "playing from", plus shuffle and repeat.
- **Lists you can arrange:** sortable columns, and a filter box on album and playlist pages.
- **Live zoom.** Press Ctrl and + or − (Cmd on a Mac) to resize everything while the app runs.
- **Media keys and system controls.** They work with the Windows media pop-up and taskbar buttons, and with macOS
  Now Playing.
- **Optional start at sign-in,** minimized.
- **Keyboard shortcuts:**
  - Space: play or pause;
  - Ctrl+F: search;
  - Alt+← and Alt+→: back and forward;
  - Ctrl+← and Ctrl+→: previous and next song;
  - F11: full screen.

## Install

### Get the code

On this project's GitHub page, choose *Code › Download ZIP* and unzip it. Or use Git:

```
git clone https://github.com/tpan6/TidalAPO.git
```

Then open PowerShell (Windows) or Terminal (Mac) in the new folder. Run all the commands below from there.

### Windows 11

Run from source in PowerShell. You need Python 3.12 (64-bit).

```powershell
py -3.12 -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```

```powershell
.venv\Scripts\python packaging\fetch_libmpv.py
```

```powershell
.venv\Scripts\python -m tidalapo
```

`fetch_libmpv.py` downloads a pinned build of libmpv (the playback engine) and checks it against known SHA-256
values.

**Portable app:** the first command below builds `dist\TidalAPO-portable-win64.zip`. Unzip it anywhere and run
`TidalAPO\TidalAPO.exe`. The second command adds TidalAPO to the Desktop and the Start menu.

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\create_shortcuts.ps1
```

### macOS (Apple Silicon)

Run from source in Terminal:

```bash
brew install mpv python@3.12
python3.12 -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements.txt
python -m tidalapo
```

**App bundle:** `bash packaging/build_macos.sh` makes `dist/TidalAPO.app`, with libmpv included. The app isn't
notarized, so the first time you open it, right-click it and choose *Open*. The Mac version is built
automatically with every change, but it hasn't yet been tried on a real Mac with a DAC.

## Getting started

1. **Log in to TIDAL** on the *Account* page. Choose *Log in for Hi-Res* for lossless and hi-res FLAC. You only
   ever type your password on TIDAL's own web page. TidalAPO stores its login token in the Windows Credential
   Manager or the macOS Keychain.
2. **Pick your DAC** on the *Output* page and keep exclusive mode on.
3. **Set up your EQ** on the *Equalizer* page: import a preset or draw your own.
4. **Turn on loudness matching** if you want it, under *Output › Loudness*.

## Good to know

- **Unofficial TIDAL access.** tidalapi uses TIDAL's private API. It isn't endorsed by TIDAL, could stop
  working at any time, and may put your account at risk (see the warning at the top). It doesn't bypass your
  subscription, and TidalAPO never bypasses DRM: encrypted streams are refused.
- **Equalizer APO in shared mode.** Exclusive mode bypasses Equalizer APO. In shared mode, sound passes through
  the Windows mixer, so if Equalizer APO has its own EQ on that device, your music is EQ'd twice. TidalAPO's
  system-wide EQ option avoids this by handing its EQ to Equalizer APO instead of applying it a second time.
- **Your settings, presets and measurements** are in `%APPDATA%\TidalAPO` on Windows and
  `~/Library/Application Support/TidalAPO` on macOS. Logs leave out tokens and signed stream addresses.
- **More detail:** [EQ compatibility](docs/EQ_COMPATIBILITY.md) and [TIDAL integration](docs/TIDAL_INTEGRATION.md).

License: GPL-3.0-or-later (see [LICENSE](LICENSE)). Credits and third-party licenses are in [NOTICE](NOTICE).
