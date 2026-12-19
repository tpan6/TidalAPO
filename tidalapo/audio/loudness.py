"""Loudness matching: every song at the same loudness - as you hear it, through your EQ.

Loudness here is EBU R128 / ITU-R BS.1770 integrated loudness (LUFS): the whole song, weighted by frequency like
the ear (the lowest bass counts less, 2-4 kHz more), silence and quiet passages left out. TidalAPO measures it
itself, in the background, one song ahead (``Analyzer``: a silent second mpv, 8x real time) - twice per song: the
music as it comes (``raw``) and through the EQ's filters (``eq``; preamp left out, it is a plain offset). That
matters: TIDAL's own values were up to 3.6 dB off on the user's music, and the EQ changed songs by 4.6 - 6.4 dB.

A song not measured yet plays with an estimate: TIDAL's ReplayGain, corrected by how far off TIDAL has been on
the songs measured so far, plus the EQ's average effect. It is measured meanwhile, for next time.

The gain is a single multiplication (it joins the EQ's preamp - one gain stage), never a compressor or limiter,
and never pushes the song's true peak past CEILING_DBTP.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import statistics
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from tidalapo.eq.lavfi import build_graph
from tidalapo.eq.model import EqPreset

log = logging.getLogger(__name__)

TARGETS = (-14.0, -16.0, -18.0, -20.0, -23.0)
TARGET_DEFAULT = -18.0        # ReplayGain 2.0's reference: low enough that most songs are turned down, not up
CEILING_DBTP = -1.0           # a matched song's true peak stays at least this far below full scale
TIDAL_OFFSET_DEFAULT = -18.0  # until enough songs are measured: TIDAL's gain + a song's LUFS (measured: -16..-20)
ANALYZE_SPEED = 8.0           # x real time (gentle on the network; a 4-minute song: ~30 s)


def eq_signature(preset: EqPreset | None) -> str:
    """Which EQ a measurement was made through: its filters (the preamp is a plain offset, left out)."""
    if preset is None or not preset.enabled_filters:
        return "flat"
    text = repr([tuple(v for k, v in vars(f).items() if k != "apo_type") for f in preset.enabled_filters])
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def filters_only(preset: EqPreset | None) -> EqPreset | None:
    if preset is None or not preset.enabled_filters:
        return None
    return replace(preset, preamp_db=0.0)


@dataclass
class Plan:
    gain_db: float
    source: str                 # "measured" | "estimated" | "TIDAL estimate" | "not measured yet"
    heard_lufs: float | None    # the song as it would sound without matching (through the EQ, preamp included)


class LoudnessStore:
    """Measurements, kept on disk: {track key: {"raw": [LUFS, true peak dBTP], "eq": {signature: [LUFS, dBTP]},
    "tidal": ReplayGain dB}} - the "eq" values without the preamp."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.tracks: dict[str, dict[str, Any]] = {}
        if path is not None and path.is_file():
            try:
                self.tracks = dict(json.loads(path.read_text(encoding="utf-8")).get("tracks", {}))
            except (OSError, ValueError):
                log.warning("could not read %s; starting over", path)

    def get(self, key: str) -> dict[str, Any] | None:
        return self.tracks.get(key)

    def has(self, key: str, sig: str) -> bool:
        e = self.tracks.get(key)
        return bool(e and e.get("raw") and (sig == "flat" or sig in e.get("eq", {})))

    def put(self, key: str, raw: tuple[float, float], sig: str, eq: tuple[float, float] | None,
            tidal_gain: float | None, title: str = "", artist: str = "") -> None:
        with self._lock:
            e = self.tracks.pop(key, {})
            self.tracks[key] = e                  # (latest measured last: the list shows them newest first)
            e["at"] = round(time.time())
            if title:
                e["title"], e["artist"] = title, artist
            e["raw"] = [round(raw[0], 2), round(raw[1], 2)]
            if eq is not None and sig != "flat":
                e.setdefault("eq", {})[sig] = [round(eq[0], 2), round(eq[1], 2)]
            if tidal_gain is not None:
                e["tidal"] = round(tidal_gain, 2)
        self.save()

    def unnamed(self) -> list[str]:
        """Songs measured before titles were kept."""
        return [k for k, e in self.tracks.items() if not e.get("title")]

    def set_name(self, key: str, title: str, artist: str) -> None:
        with self._lock:
            e = self.tracks.get(key)
            if e is not None and title:
                e["title"], e["artist"] = title, artist

    def save(self) -> None:
        if self.path is None:
            return
        with self._lock:
            data = json.dumps({"version": 1, "tracks": self.tracks}, separators=(",", ":"))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.warning("could not save loudness measurements to %s", self.path, exc_info=True)

    def tidal_offset(self) -> float:
        """TIDAL's gain + the measured LUFS, over the songs measured so far (the median: robust)."""
        sums = [e["raw"][0] + e["tidal"] for e in self.tracks.values() if e.get("raw") and "tidal" in e
                and math.isfinite(e["raw"][0])]
        return statistics.median(sums) if len(sums) >= 3 else TIDAL_OFFSET_DEFAULT

    def eq_shift(self, sig: str) -> tuple[float, float]:
        """(how much the EQ's filters change songs' loudness, at most how much they raise a true peak), over the
        songs measured through it; (0, 0) for no EQ, (0, 6) when none are measured yet (a cautious peak)."""
        if sig == "flat":
            return 0.0, 0.0
        pairs = [(e["eq"][sig][0] - e["raw"][0], e["eq"][sig][1] - e["raw"][1]) for e in self.tracks.values()
                 if e.get("raw") and sig in e.get("eq", {})]
        if not pairs:
            return 0.0, 6.0
        return statistics.median(p[0] for p in pairs), max(p[1] for p in pairs)

    def plan(self, key: str, sig: str, preamp_db: float, target: float, tidal_gain: float | None = None,
             tidal_peak: float | None = None) -> Plan:
        """The gain that brings song *key* to *target* LUFS as heard (through EQ *sig* with *preamp_db*)."""
        e = self.tracks.get(key) or {}
        if e.get("raw") and (sig == "flat" or sig in e.get("eq", {})):
            lufs, peak = e["raw"] if sig == "flat" else e["eq"][sig]
            source = "measured"
        elif e.get("raw"):
            shift, rise = self.eq_shift(sig)
            lufs, peak = e["raw"][0] + shift, e["raw"][1] + rise
            source = "estimated"
        elif tidal_gain is not None:
            shift, rise = self.eq_shift(sig)
            lufs = self.tidal_offset() - tidal_gain + shift
            peak = (20 * math.log10(tidal_peak) if tidal_peak and tidal_peak > 0 else 0.0) + rise
            source = "TIDAL estimate"
        else:
            return Plan(0.0, "not measured yet", None)
        if not math.isfinite(lufs):
            return Plan(0.0, "silent", None)
        heard, peak = lufs + preamp_db, peak + preamp_db
        gain = min(target - heard, CEILING_DBTP - peak)      # never louder than the true peak allows
        return Plan(round(gain, 2), source, heard)


@dataclass
class Job:
    key: str
    resolve: Callable[[], Any]            # -> PlaybackItem (in the analyser's thread: may use the network)
    preset: EqPreset | None               # the EQ's filters (no preamp), or None
    sig: str
    tidal_gain: float | None = None
    title: str = ""
    artist: str = ""


class Analyzer:
    """Measures songs' loudness in the background, one at a time, with a silent mpv (8x real time)."""

    def __init__(self, mpv_module: Any, store: LoudnessStore, on_done: Callable[[str], None],
                 on_start: Callable[[str], None] | None = None) -> None:
        self._mpv = mpv_module
        self.store = store
        self._on_done = on_done                # called (in the analyser's thread) with the key when measured
        self._on_start = on_start              # ... and when it starts on a song
        self.progress = 0.0                    # how far into the song being measured (0..1)
        self._cv = threading.Condition()
        self._line: list[Job] = []             # waiting, in order (what the Loudness tab lists as "in line")
        self.current: Job | None = None        # the song being measured
        self._stop = threading.Event()
        self.busy_with: str | None = None
        self._thread = threading.Thread(target=self._run, name="tidalapo-loudness", daemon=True)
        self._thread.start()

    MAX_LINE = 20

    def _wanted(self, job: Job) -> bool:          # (with _cv held)
        cur = self.current
        return not (self.store.has(job.key, job.sig) or (cur is not None and (cur.key, cur.sig) == (job.key, job.sig)))

    def measure(self, job: Job) -> bool:
        """Add *job* to the end of the line unless it's measured, being measured or waiting already. True if added."""
        with self._cv:
            if (not self._wanted(job) or any((j.key, j.sig) == (job.key, job.sig) for j in self._line)
                    or len(self._line) >= self.MAX_LINE):
                return False
            self._line.append(job)
            self._cv.notify()
            return True

    def follow(self, jobs: list[Job]) -> None:
        """The line becomes *jobs*, in that order (less songs measured already or being measured now): songs that
        stopped coming up - another album started, the queue was reordered - leave it, the rest move up."""
        with self._cv:
            line: list[Job] = []
            for job in jobs:
                if self._wanted(job) and all((j.key, j.sig) != (job.key, job.sig) for j in line):
                    line.append(job)
            self._line = line[:self.MAX_LINE]
            self._cv.notify()

    def in_line(self) -> list[Job]:
        """Songs waiting to be measured, in order."""
        with self._cv:
            return list(self._line)

    def queued_keys(self) -> set[str]:
        """Songs waiting to be measured (not the one being measured now)."""
        with self._cv:
            return {j.key for j in self._line}

    def shutdown(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._line and not self._stop.is_set():
                    self._cv.wait()
                if self._stop.is_set():
                    return
                job = self._line.pop(0)
                self.current, self.busy_with, self.progress = job, job.key, 0.0
            try:
                if self._on_start is not None:
                    self._on_start(job.key)
                result = self._analyze(job)
                if result is not None:
                    raw, eq = result
                    self.store.put(job.key, raw, job.sig, eq, job.tidal_gain, job.title, job.artist)
                    self._on_done(job.key)
            except Exception:
                log.info("could not measure the loudness of %s", job.key, exc_info=True)
            finally:
                with self._cv:
                    self.current, self.busy_with = None, None

    def _analyze(self, job: Job) -> tuple[tuple[float, float], tuple[float, float] | None] | None:
        from .mpv_loader import StreamOpener, create_player

        item = job.resolve()
        if job.tidal_gain is None and getattr(item, "stream_info", None) is not None:
            job.tidal_gain = item.stream_info.replay_gain      # (calibrates the estimate for unmeasured songs)
        r128 = "ebur128=peak=true:metadata=1"
        af = f"@raw:lavfi=[{r128}]"
        if job.preset is not None:
            af += f",@eq:lavfi=[{build_graph(job.preset, peak_monitor=False)},{r128}]"
        player = create_player(self._mpv, ao="null", ao_null_speed=ANALYZE_SPEED, video=False, idle=True,
                               load_scripts=False, ytdl=False, input_default_bindings=False, keep_open=True,
                               audio_channels="stereo", cache="yes", cache_secs=60, network_timeout=30, af=af)
        opener = StreamOpener(self._mpv, player)       # (one manifest opening at a time: see mpv_loader)
        try:
            opener.load(item.url)
            t0, started = time.monotonic(), False
            while not self._stop.is_set() and time.monotonic() - t0 < 900:
                time.sleep(0.2)
                started = started or not player.idle_active
                try:
                    pos, dur = player.time_pos, player.duration
                    if pos and dur:
                        self.progress = min(1.0, pos / dur)
                except Exception:
                    pass
                if started and player.eof_reached:
                    raw = _r128(getattr(player, "af-metadata/raw", None))
                    eq = _r128(getattr(player, "af-metadata/eq", None)) if job.preset is not None else None
                    return (raw, eq) if raw is not None else None
                if started and player.idle_active:
                    return None                    # (failed to play)
            return None
        finally:
            player.terminate()
            opener.release()
            if getattr(item, "cleanup", None):
                item.cleanup()


def _r128(md: Any) -> tuple[float, float] | None:
    """(integrated loudness LUFS, true peak dBTP) from ebur128's metadata."""
    if not isinstance(md, dict):
        return None
    try:
        lufs = float(md["lavfi.r128.I"])
        tp = float(md.get("lavfi.r128.true_peak", 0) or 0)
    except (KeyError, TypeError, ValueError):
        return None
    return lufs, (20 * math.log10(tp) if tp > 0 else -math.inf)
