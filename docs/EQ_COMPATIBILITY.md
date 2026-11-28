# EQ compatibility with Equalizer APO

TidalAPO reproduces the **parametric biquad subset** of Equalizer APO inside
the player's own DSP chain (libavfilter, inside libmpv). It is *not* a full
Equalizer APO implementation. Your Equalizer APO installation and its files are
only ever read (import), never modified.

## Source of truth

The semantics were transcribed from Equalizer APO's own source code (git
`main`, SourceForge project `equalizerapo`), not from memory:

| APO file | What it defines | Where it lives in TidalAPO |
|---|---|---|
| `FilterEngine.cpp` (`loadConfigFile`) | Line format: split at first `:`, key trimmed, case-sensitive commands, unknown lines silently ignored | `tidalapo/eq/apo_parser.py` (but unknown lines are **rejected**) |
| `filters/BiQuadFilterFactory.cpp` | Type names, parameter regexes, defaults, slope/Q handling, decimal comma, thousands-separator heuristic | `tidalapo/eq/apo_parser.py` |
| `filters/BiQuadFilter.cpp` (`initialize`) | Corner-frequency shift for `LS`/`HS` without `C` | `BiquadFilter.design_freq_hz` in `tidalapo/eq/model.py` |
| `filters/BiQuad.cpp` | RBJ coefficient formulas | `tidalapo/eq/biquad.py` (reference) |
| `filters/PreampFilterFactory.cpp` | `Preamp: <x> dB` | parser; multiple preamps are summed (as documented by APO) |

## Supported commands

| Command | Notes |
|---|---|
| `Preamp: -6.4 dB` | Several lines are summed. Negative preamp is preserved; editable in the UI. |
| `Filter: ON|OFF <type> ...` | Key may be `Filter`, `Filter 1`, `Filter1` (APO accepts any key starting with `Filter`). `OFF` filters are kept (shown, toggleable) but not processed. |
| `Device: all`, `Channel: all` | Accepted as explicit no-ops (stereo player). Any other value is rejected. |

### Filter types

| APO type | Parameters | APO defaults (from source) | libavfilter filter |
|---|---|---|---|
| `PK`, `PEQ`, `Modal` | Fc, Gain, Q **or** BW Oct | Q/BW required. `Modal`'s `T60 target` is ignored (APO ignores it too; a warning is shown) | `equalizer` (width_type q / o) |
| `LP`, `LPQ` | Fc, [Q or BW] | Q = 1/√2 | `lowpass` poles=2 |
| `HP`, `HPQ` | Fc, [Q or BW] | Q = 1/√2 | `highpass` poles=2 |
| `BP` | Fc, [Q or BW] | Q = 1/√2; constant 0 dB peak | `bandpass` csg=0 |
| `NO` | Fc, [Q or BW] | Q = 30 | `bandreject` |
| `AP` | Fc, Q or BW | Q/BW required | `allpass` order=2 |
| `LSC`, `HSC` | Fc, Gain, [Q] or `LSC x dB` | no Q/slope → **S = 0.9** | `lowshelf` / `highshelf` (width_type q / s) |
| `LS`, `HS` | Fc, Gain | **S = 0.9, centre frequency** | `lowshelf` / `highshelf` width_type s |
| `LS 6dB`, `LS 12dB`, `HS 6dB`, `HS 12dB` (any `x dB`) | Fc, Gain | S = x/12, **corner frequency** | design frequency shifted (below), width_type s |
| `LS`/`HS` with `Q` | Fc, Gain, Q | **corner frequency**; S derived from Q | design frequency shifted, width_type q |

Corner-frequency shelves (APO "frequency adjustment for DCX2496"):
`f_design = Fc · 10^(|gain| / 80 / S)` for low shelves, `Fc / 10^(...)` for
high shelves, with `S = 1 / ((1/Q² − 2) / (A + 1/A) + 1)` when a Q is given
(`A = 10^(gain/40)`). TidalAPO computes `f_design` itself and passes it to
libavfilter.

### Other APO parsing details that are reproduced

* `,` is accepted as decimal mark (APO converts it to `.`).
* **Thousands heuristic**: APO reads `Fc 1.000 Hz` as 1000 Hz (a `.` followed by
  exactly three trailing digits, no exponent). TidalAPO does the same and shows
  a warning; the preset writer formats frequencies so they cannot be misread.
* Commands and type names are **case-sensitive** in APO (`filter:` or `pk`
  would be ignored by APO). TidalAPO rejects them with a hint instead of
  guessing.

## Rejected (explicitly, with line numbers)

`GraphicEQ`, `Convolution`, `Include`, `Copy`, `Channel` (other than `all`),
`Device` (other than `all`), `Delay`, `Stage`, `If`/`ElseIf`/`Else`/`EndIf`,
`Eval`, inline `` `expressions` ``, `VSTPlugin`, `LoudnessCorrection`, raw
`IIR` coefficient filters, unknown commands, unknown filter types, malformed
parameters, a non-shelf type with a slope, Q *and* BW on one line, `BW Oct` on
shelves, and lines without `Command:` syntax (APO silently ignores those; a
dropped `Preamp` line could cause clipping, so TidalAPO refuses the file).
Import is all-or-nothing.

## Shelf-width conventions (checked, not assumed)

* APO's shelves use the RBJ form with `beta = 2·sqrt(A)·alpha`.
* ffmpeg's `lowshelf`/`highshelf` use the same `beta = 2·sqrt(A)` and the same
  `alpha` formulas for `width_type=q` and `width_type=s` (af_biquads.c), so
  identical Q/S produce identical coefficients.
* ffmpeg's `bass`/`treble` filters use `beta = sqrt((A²+1) − (A−1)²) = sqrt(2A)`:
  **the same Q gives a different curve**. TidalAPO never uses them;
  `tests/test_lavfi_response.py::test_ffmpeg_bass_filter_is_not_apo_compatible`
  demonstrates a > 0.3 dB deviation for `LSC 105 Hz +6 dB Q 0.7`.

## Sample-rate handling

* libavfilter computes coefficients from the **actual input sample rate** when
  the graph is configured; mpv rebuilds the graph when a new track has another
  format, so coefficients are recalculated for 44.1, 48, 88.2, 96, 176.4, 192 kHz…
  This was verified inside libmpv: a −20 dBFS 1 kHz tone through `PK 1 kHz +6 dB`
  measures −14.00 dBFS post-EQ at 44.1, 48, 96 and 192 kHz in one session
  (stale 44.1 kHz coefficients at 192 kHz would give only about +1.5 dB).
* The EQ runs **before** any output conversion, i.e. at the decoded rate.
* A filter whose design frequency is above Nyquist is **bypassed by libavfilter**
  at that rate (APO would compute meaningless coefficients). The UI lists such
  filters per rate.
* All stages run in 64-bit float (`precision=f64` / `precision=double`).

### Verification

`tests/test_lavfi_response.py` runs the *exact* graph handed to mpv through the
ffmpeg binary on a unit impulse and compares the complex response with the
APO-transcribed reference: max error ≈ 1e-10 dB at 44.1/48/96/192 kHz for an
AutoEq preset, every shelf variant, and LP/HP/BP/NO/AP/PEQ-BW/Modal.

The same preset is not *identical* across rates near the top of the band —
that is a property of RBJ/APO biquads (bilinear transform), not of TidalAPO.
Measured libavfilter response of the AutoEq-style test preset (incl. −6.4 dB preamp):

| Freq (Hz) | 44.1 kHz | 48 kHz | 96 kHz | 192 kHz | max spread |
|---:|---:|---:|---:|---:|---:|
| 20 | -0.95 | -0.95 | -0.95 | -0.95 | 0.00 dB |
| 105 | -4.66 | -4.66 | -4.66 | -4.66 | 0.00 dB |
| 201 | -8.26 | -8.26 | -8.26 | -8.26 | 0.00 dB |
| 1000 | -5.81 | -5.81 | -5.81 | -5.81 | 0.00 dB |
| 1440 | -4.15 | -4.16 | -4.16 | -4.16 | 0.00 dB |
| 3550 | -10.35 | -10.34 | -10.34 | -10.34 | 0.01 dB |
| 6200 | -1.90 | -1.93 | -2.05 | -2.08 | 0.18 dB |
| 10000 | -7.83 | -7.82 | -7.77 | -7.76 | 0.07 dB |
| 16000 | -9.41 | -9.36 | -9.12 | -9.05 | 0.35 dB |
| 20000 | -9.50 | -9.49 | -9.36 | -9.30 | 0.20 dB |

## Headroom and clipping

* **Static**: the UI computes the maximum gain of preamp + filters at the
  current processing rate and suggests a preamp that cancels the largest
  boost ("Use suggested preamp" never makes an existing negative preamp less
  negative).
* **Runtime**: an `astats` stage at the end of the EQ graph publishes the
  cumulative post-EQ peak per track (`af-metadata`). The UI also shows the
  level after mpv's software volume (`(volume/100)³`, mpv's softvol curve) and
  flags values above 0 dBFS as clipping.
* EQ-processed output is never labelled bit-perfect.
