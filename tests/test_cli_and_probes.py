"""Unit tests for the console tools and probe helpers (no audio, no network)."""

from __future__ import annotations

from tidalapo import cli
from tidalapo.audio.engine import EngineStatus, OutputSettings, RateVerdict, StreamInfo
from tidalapo.probes.local_playback import load_settled
from tidalapo.probes.tidal_route import lossy_downgrade_note


def test_import_check_help_and_missing_file(capsys, tmp_path):
    assert cli.main(["import-check", "--help"]) == 0
    assert "usage: import-check" in capsys.readouterr().out
    assert cli.main(["import-check"]) == 2
    missing = tmp_path / "missing.txt"
    assert cli.main(["import-check", str(missing)]) == 1
    assert "Cannot read" in capsys.readouterr().out


def test_import_check_valid_preset(capsys, tmp_path):
    preset = tmp_path / "p.txt"
    preset.write_text("Preamp: -3 dB\nFilter 1: ON PK Fc 1000 Hz Gain 2 dB Q 1\n")
    assert cli.main(["import-check", str(preset)]) == 0
    assert "OK: p: preamp -3.00 dB, 1 filters" in capsys.readouterr().out


def _st(**kw) -> EngineStatus:
    return EngineStatus(requested=OutputSettings(), **kw)


def test_probe_local_does_not_reuse_previous_tracks_status():
    # Exactly what the engine reports right after a blocked track was stopped:
    stale = _st(title="tone_32000Hz.wav", loaded=False, rate=RateVerdict.PENDING, error="Resampling is disabled ...")
    assert not load_settled(stale, "tone_22050Hz.wav")
    assert load_settled(stale, "tone_32000Hz.wav")  # it did settle for the track it belongs to
    assert not load_settled(_st(title="b.wav", loaded=True), "b.wav")  # still negotiating
    assert load_settled(_st(title="b.wav", loaded=True, rate=RateVerdict.MATCHED), "b.wav")
    assert load_settled(_st(title="b.wav", loaded=False, error="could not open"), "b.wav")


def test_lossy_downgrade_note():
    aac = StreamInfo(codec="MP4A", sample_rate=44100, bit_depth=16, quality_label="HIGH", origin="tidal")
    flac = StreamInfo(codec="FLAC", sample_rate=96000, bit_depth=24, quality_label="HI_RES_LOSSLESS", origin="tidal")
    note = lossy_downgrade_note(aac, "LOSSLESS", pkce=False)
    assert note and "lossy" in note and "--pkce" in note
    assert "--pkce" not in lossy_downgrade_note(aac, "HI_RES_LOSSLESS", pkce=True)
    assert lossy_downgrade_note(aac, "HIGH", pkce=False) is None  # lossy was what was asked for
    assert lossy_downgrade_note(flac, "HI_RES_LOSSLESS", pkce=True) is None
    assert lossy_downgrade_note(None, "LOSSLESS", pkce=False) is None


def test_stream_info_lossy_detection():
    assert StreamInfo(codec="MP4A.40.2").lossy
    assert StreamInfo(quality_label="LOW").lossy
    assert not StreamInfo(codec="FLAC", quality_label="LOSSLESS").lossy
    assert StreamInfo(codec="FLAC", sample_rate=96000, bit_depth=24, quality_label="HI_RES_LOSSLESS").describe() \
        == "FLAC 24-bit / 96 kHz HI_RES_LOSSLESS"
