"""Headroom / clipping analysis of an EQ preset at a given processing rate."""

from __future__ import annotations

from dataclasses import dataclass

from .biquad import evaluation_frequencies, is_active_at, preset_magnitude_db
from .model import EqPreset


@dataclass(frozen=True)
class InactiveFilter:
    index: int
    description: str
    reason: str


@dataclass(frozen=True)
class HeadroomReport:
    sample_rate: int
    #: Maximum gain of filters + preamp (dB). > 0 means full-scale content can clip.
    max_gain_db: float
    max_gain_freq_hz: float
    #: Maximum boost of the filters alone (dB, without preamp).
    filters_max_boost_db: float
    #: Preamp that would exactly compensate the largest boost (never positive).
    suggested_preamp_db: float
    inactive: tuple[InactiveFilter, ...]

    @property
    def clipping_risk(self) -> bool:
        return self.max_gain_db > 0.01

    @property
    def headroom_db(self) -> float:
        return -self.max_gain_db

    def summary(self) -> str:
        rate = f"{self.sample_rate / 1000:g} kHz"
        if self.clipping_risk:
            text = (f"Clipping risk at {rate}: peak EQ gain {self.max_gain_db:+.2f} dB "
                    f"near {self.max_gain_freq_hz:.0f} Hz. Suggested preamp "
                    f"{self.suggested_preamp_db:+.2f} dB.")
        else:
            text = (f"Headroom OK at {rate}: peak EQ gain {self.max_gain_db:+.2f} dB "
                    f"(near {self.max_gain_freq_hz:.0f} Hz).")
        if self.inactive:
            text += f" {len(self.inactive)} filter(s) inactive at this rate."
        return text


def analyse(preset: EqPreset, sample_rate: int) -> HeadroomReport:
    freqs = evaluation_frequencies(preset, sample_rate)
    filt_only = preset_magnitude_db(preset, freqs, sample_rate, include_preamp=False)
    idx = max(range(len(freqs)), key=lambda i: filt_only[i])
    boost = max(0.0, filt_only[idx])
    inactive = []
    for i, f in enumerate(preset.filters):
        if f.enabled and not is_active_at(f, sample_rate):
            inactive.append(InactiveFilter(
                i, f.describe(),
                f"design frequency {f.design_freq_hz:.0f} Hz is above Nyquist "
                f"({sample_rate / 2:.0f} Hz); libavfilter bypasses it at this rate",
            ))
    return HeadroomReport(
        sample_rate=int(sample_rate),
        max_gain_db=filt_only[idx] + preset.preamp_db,
        max_gain_freq_hz=freqs[idx],
        filters_max_boost_db=filt_only[idx],
        suggested_preamp_db=-boost,
        inactive=tuple(inactive),
    )
