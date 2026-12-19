"""Playback engine interface and status types (implementation-neutral).

Requested settings (:class:`OutputSettings`) are kept strictly separate from
the confirmed output state reported back by the engine (:class:`EngineStatus`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Protocol

from tidalapo.eq.model import EqPreset


@dataclass(frozen=True)
class AudioFormat:
    samplerate: int | None = None
    sample_format: str | None = None
    channels: str | None = None
    channel_count: int | None = None

    @classmethod
    def from_mpv(cls, params: dict | None) -> "AudioFormat":
        if not params:
            return cls()
        rate = params.get("samplerate")
        count = params.get("channel-count")
        return cls(
            samplerate=int(rate) if rate else None,
            sample_format=params.get("format"),
            channels=params.get("hr-channels") or params.get("channels"),
            channel_count=int(count) if count else None,
        )

    @property
    def known(self) -> bool:
        return self.samplerate is not None

    def describe(self) -> str:
        if not self.known:
            return "-"
        parts = [f"{self.samplerate / 1000:g} kHz"]
        if self.sample_format:
            parts.append(self.sample_format)
        if self.channels:
            parts.append(self.channels)
        return " / ".join(parts)


class RateVerdict(str, Enum):
    PENDING = "pending"        # output not negotiated yet
    MATCHED = "matched"        # negotiated output rate == decoded source rate
    RESAMPLED = "resampled"    # rates differ and the user explicitly allowed resampling
    BLOCKED = "blocked"        # rates differ, resampling not allowed -> playback stopped


class ExclusiveState(str, Enum):
    NOT_REQUESTED = "not_requested"
    REQUESTED = "requested"        # requested, output not open yet
    CONFIRMED = "confirmed"        # mpv's WASAPI output logged "Accepted as ... (exclusive)"
    UNCONFIRMED = "unconfirmed"    # output open but no positive evidence (e.g. non-WASAPI test output)
    SHARED = "shared"              # WASAPI reported shared mode although exclusive was requested
    FAILED = "failed"              # output could not be opened


class DeviceState(str, Enum):
    OK = "ok"
    BUSY = "busy"                  # AUDCLNT_E_DEVICE_IN_USE
    LOST = "lost"                  # unplugged / invalidated
    MISSING = "missing"            # selected device not present
    NO_FORMAT = "no_format"        # no exclusive format could be negotiated
    EXCLUSIVE_DENIED = "exclusive_denied"
    FAILED = "failed"


@dataclass(frozen=True)
class OutputSettings:
    """What the user *requested*. Never shown as confirmed state."""

    ao: str = "wasapi"
    device: str = "auto"
    exclusive: bool = True
    allow_resampling: bool = False
    #: mpv gapless-audio. "no" (default) reopens the device for every track.
    gapless: str = "no"


@dataclass(frozen=True)
class AudioDevice:
    name: str          # mpv --audio-device value, e.g. "wasapi/{GUID}"
    description: str


@dataclass(frozen=True)
class StreamInfo:
    """What the provider says about the stream (before decoding)."""

    codec: str | None = None
    sample_rate: int | None = None
    bit_depth: int | None = None
    quality_label: str | None = None
    origin: str = "local"   # "local" | "tidal"
    #: Track length according to the service (used to detect 30 s previews).
    expected_duration: float | None = None
    #: e.g. "BTS (direct FLAC)" or "MPEG-DASH (FLAC in fMP4)".
    delivery: str | None = None
    #: TIDAL's ReplayGain for the track (dB) and its peak (linear), when known: loudness matching's estimate
    #: for a song TidalAPO hasn't measured yet.
    replay_gain: float | None = None
    peak_amplitude: float | None = None

    @property
    def lossy(self) -> bool:
        """True for a lossy codec (e.g. TIDAL's AAC "HIGH"/"LOW" streams)."""
        codec = (self.codec or "").upper()
        return codec.startswith(_LOSSY_CODECS) or (self.quality_label or "").upper() in _LOSSY_LABELS

    def describe(self) -> str:
        parts = []
        if self.codec:
            parts.append(self.codec)
        if self.bit_depth and self.sample_rate and not self.lossy:  # a lossy codec has no PCM bit depth
            parts.append(f"{self.bit_depth}-bit / {self.sample_rate / 1000:g} kHz")
        elif self.sample_rate:
            parts.append(f"{self.sample_rate / 1000:g} kHz")
        if self.quality_label:
            parts.append(self.quality_label)
        if self.lossy:
            parts.append("(lossy)")
        return " ".join(parts) or "-"


_LOSSY_CODECS = ("MP4A", "AAC", "MP3", "OPUS", "VORBIS", "AC-3", "EC-3", "AC3", "EAC3")
#: TIDAL quality labels that are lossy AAC.
_LOSSY_LABELS = ("HIGH", "LOW")


@dataclass(frozen=True)
class EngineStatus:
    requested: OutputSettings
    source: AudioFormat = AudioFormat()          # mpv audio-params (decoder output)
    output: AudioFormat = AudioFormat()          # mpv audio-out-params (sent to the audio API)
    stream_info: StreamInfo | None = None
    current_ao: str | None = None
    exclusive: ExclusiveState = ExclusiveState.REQUESTED
    negotiation: str | None = None               # mpv WASAPI "Accepted as ..." line
    rate: RateVerdict = RateVerdict.PENDING
    device_state: DeviceState = DeviceState.OK
    eq_enabled: bool = False
    eq_name: str | None = None
    #: The EQ runs before any output conversion, i.e. at the decoded rate.
    eq_processing_rate: int | None = None
    post_eq_peak_dbfs: float | None = None
    #: The live post-EQ peak (dBFS, before volume), in step with what is heard; None when not playing.
    level_dbfs: float | None = None
    #: The song's highest post-EQ true peak (dBTP, before volume): incl. the peaks between samples.
    true_peak_dbfs: float | None = None
    #: Loudness matching: the gain this song plays with (dB; 0 = as mastered).
    match_gain_db: float = 0.0
    loaded: bool = False
    paused: bool = True
    position: float | None = None
    duration: float | None = None
    volume: float = 100.0
    title: str | None = None
    error: str | None = None
    needs_reload: bool = False

    @property
    def processing_summary(self) -> str:
        """Never claims bit-perfect output."""
        steps = []
        if self.eq_enabled:
            steps.append("EQ (64-bit float)")
        if self.match_gain_db:
            steps.append(f"loudness matching {self.match_gain_db:+.1f} dB")
        if self.volume < 100:
            steps.append("software volume")
        if self.rate is RateVerdict.RESAMPLED:
            steps.append("RESAMPLED")
        return "Processed: " + ", ".join(steps) if steps else "No EQ/volume/resampling stages active (bit-exactness not verified)"


class EngineListener(Protocol):
    def on_status(self, status: EngineStatus) -> None: ...
    def on_track_ended(self, reason: str, error: str | None) -> None: ...
    def on_devices(self, devices: list[AudioDevice]) -> None: ...


@dataclass
class PlaybackItem:
    """A resolved, playable item handed to the engine."""

    url: str                       # local path or (signed) URL - never logged
    title: str
    stream_info: StreamInfo | None = None
    cleanup: Callable[[], None] | None = field(default=None, repr=False)


class PlaybackEngine(ABC):
    @abstractmethod
    def load(self, item: PlaybackItem, start: float = 0.0, autoplay: bool = True) -> None: ...
    @abstractmethod
    def play(self) -> None: ...
    @abstractmethod
    def pause(self) -> None: ...
    @abstractmethod
    def stop(self) -> None: ...
    @abstractmethod
    def seek(self, seconds: float) -> None: ...
    @abstractmethod
    def set_volume(self, volume: float) -> None: ...
    @abstractmethod
    def set_eq(self, preset: EqPreset | None, enabled: bool) -> None: ...
    @abstractmethod
    def apply_output_settings(self, settings: OutputSettings) -> None: ...
    @abstractmethod
    def devices(self) -> list[AudioDevice]: ...
    @abstractmethod
    def status(self) -> EngineStatus: ...
    @abstractmethod
    def shutdown(self) -> None: ...

    def is_playing(self) -> bool:
        """Playing, or about to start by itself (paused and stopped -> False)."""
        st = self.status()
        return st.loaded and not st.paused
