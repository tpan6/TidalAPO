"""Pure decision logic for output-rate verification and mpv log interpretation.

Kept free of libmpv so it is unit-testable everywhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .engine import DeviceState, RateVerdict


def evaluate_rate(source_rate: int | None, output_rate: int | None, allow_resampling: bool) -> RateVerdict:
    """Compare decoded rate (mpv ``audio-params``) with the negotiated output rate
    (mpv ``audio-out-params``).

    mpv's WASAPI exclusive negotiation silently picks another supported rate
    (``af_select_best_samplerate``) and then resamples when the device rejects the
    source rate. This function is what turns that silent resampling into either an
    explicit, user-approved RESAMPLED state or a BLOCKED stop.
    """
    if not source_rate or not output_rate:
        return RateVerdict.PENDING
    if int(source_rate) == int(output_rate):
        return RateVerdict.MATCHED
    return RateVerdict.RESAMPLED if allow_resampling else RateVerdict.BLOCKED


def blocked_message(source_rate: int, output_rate: int, exclusive: bool = True) -> str:
    src, out = f"{source_rate / 1000:g} kHz", f"{output_rate / 1000:g} kHz"
    if not exclusive:
        # Shared mode: the rate is the Windows mix format, not a device limitation.
        return (
            f"Shared mode: Windows mixes this device at {out}, so the {src} track would be resampled. "
            "Resampling is disabled, so playback was stopped before any audio was sent. "
            f"Turn on 'WASAPI exclusive mode' to play it at {src}, or enable 'Allow resampling fallback'."
        )
    return (
        f"The device negotiated {out} for a {src} track. "
        "Resampling is disabled, so playback was stopped before any audio was sent. "
        "Enable 'Allow resampling fallback' to play it resampled, or use a device that "
        f"supports {src} in exclusive mode."
    )


_ACCEPTED = re.compile(
    r"Accepted as (?P<chmap>\S+) (?P<fmt>\S+) @ (?P<rate>\d+)hz -> (?P<wf>.*) \((?P<mode>exclusive|shared)\)"
)


@dataclass(frozen=True)
class WasapiNegotiation:
    rate: int
    sample_format: str
    waveformat: str
    exclusive: bool
    text: str


def parse_wasapi_accepted(message: str) -> WasapiNegotiation | None:
    """Parse mpv ``ao/wasapi`` verbose line ``Accepted as <chmap> <fmt> @ <rate>hz -> <wf> (exclusive|shared)``
    (``set_ao_format`` in mpv's ao_wasapi_utils.c)."""
    m = _ACCEPTED.search(message)
    if not m:
        return None
    return WasapiNegotiation(
        rate=int(m.group("rate")),
        sample_format=m.group("fmt"),
        waveformat=m.group("wf"),
        exclusive=m.group("mode") == "exclusive",
        text=message.strip(),
    )


_DEVICE_PATTERNS: tuple[tuple[str, DeviceState, str], ...] = (
    ("AUDCLNT_E_DEVICE_IN_USE", DeviceState.BUSY,
     "The selected device is in use by another application (exclusive mode). Close the other "
     "player/application or disable its exclusive mode, then press Retry."),
    ("AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED", DeviceState.EXCLUSIVE_DENIED,
     "Windows does not allow exclusive mode for this device. Enable 'Allow applications to take "
     "exclusive control of this device' in the device's Advanced sound properties."),
    ("AUDCLNT_E_DEVICE_INVALIDATED", DeviceState.LOST,
     "The audio device was disconnected or reconfigured."),
    ("Failed to find device", DeviceState.MISSING,
     "The selected audio device is not connected."),
    ("No suitable audio format found", DeviceState.NO_FORMAT,
     "The device rejected every exclusive-mode format mpv tried for this track."),
    ("There are no playback devices available", DeviceState.MISSING,
     "Windows reports no playback devices."),
)


def classify_log(prefix: str, text: str) -> tuple[DeviceState, str] | None:
    """Map an mpv log line to a device problem (or ``None``)."""
    for needle, state, message in _DEVICE_PATTERNS:
        if needle in text:
            return state, message
    if "Could not open/initialize audio device" in text:
        return DeviceState.FAILED, "The audio output could not be opened."
    return None
