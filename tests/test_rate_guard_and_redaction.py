"""Unit tests (pure logic, no audio, no network)."""

from __future__ import annotations

import logging

from tidalapo.audio.engine import AudioFormat, DeviceState, EngineStatus, OutputSettings, RateVerdict
from tidalapo.audio.rate_guard import blocked_message, classify_log, evaluate_rate, parse_wasapi_accepted
from tidalapo.logsafe import RedactingFilter, redact


def test_blocked_message_names_the_right_fix():
    excl = blocked_message(176400, 192000)
    assert "negotiated 192 kHz for a 176.4 kHz track" in excl and "in exclusive mode" in excl
    shared = blocked_message(44100, 48000, exclusive=False)
    assert "Shared mode" in shared and "mixes this device at 48 kHz" in shared
    assert "Turn on 'WASAPI exclusive mode'" in shared and "supports 44.1 kHz" not in shared
    for msg in (excl, shared):  # the GUI/engine tests rely on this phrase
        assert "Resampling is disabled" in msg


def test_evaluate_rate():
    assert evaluate_rate(None, 44100, False) is RateVerdict.PENDING
    assert evaluate_rate(44100, None, False) is RateVerdict.PENDING
    assert evaluate_rate(96000, 96000, False) is RateVerdict.MATCHED
    assert evaluate_rate(176400, 192000, False) is RateVerdict.BLOCKED
    assert evaluate_rate(176400, 192000, True) is RateVerdict.RESAMPLED


def test_parse_wasapi_accepted_line_from_mpv_source_format():
    # Format string from mpv ao_wasapi_utils.c set_ao_format():
    # "Accepted as %s %s @ %dhz -> %s (%s)\n"
    line = "Accepted as stereo s32 @ 96000hz -> s32 (24 bit) @ 96000hz (exclusive)"
    neg = parse_wasapi_accepted(line)
    assert neg and neg.exclusive and neg.rate == 96000 and neg.sample_format == "s32"
    shared = parse_wasapi_accepted("Accepted as stereo float @ 48000hz -> float @ 48000hz (shared)")
    assert shared and not shared.exclusive
    assert parse_wasapi_accepted("Trying s32 @ 176400hz (exclusive) -> unsupported") is None


def test_classify_log():
    assert classify_log("ao/wasapi", "Error initializing device: AUDCLNT_E_DEVICE_IN_USE")[0] is DeviceState.BUSY
    assert classify_log("ao/wasapi", "x AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED")[0] is DeviceState.EXCLUSIVE_DENIED
    assert classify_log("ao/wasapi", "Error feeding audio: AUDCLNT_E_DEVICE_INVALIDATED")[0] is DeviceState.LOST
    assert classify_log("ao/wasapi", "No suitable audio format found")[0] is DeviceState.NO_FORMAT
    assert classify_log("cplayer", "Could not open/initialize audio device -> no sound.")[0] is DeviceState.FAILED
    assert classify_log("cplayer", "Playing: something") is None


def test_status_never_claims_bit_perfect():
    s = EngineStatus(requested=OutputSettings(), eq_enabled=True, rate=RateVerdict.MATCHED,
                     source=AudioFormat(96000), output=AudioFormat(96000))
    assert "EQ" in s.processing_summary
    plain = EngineStatus(requested=OutputSettings())
    assert "bit-perfect" not in plain.processing_summary.lower()


def test_redact_urls_tokens_and_codes():
    signed = "https://sp-ad-cf.audio.tidal.com/mediatracks/AbCdEf/0.flac?token=1700000000~ZXhhbXBsZQ&x=1"
    out = redact(f"Playing: {signed}")
    assert "token" not in out and "AbCdEf" not in out
    assert "https://sp-ad-cf.audio.tidal.com/<redacted>" in out
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJ1aWQiOjEyMzQ1Njc4fQ.c2lnbmF0dXJlc2lnbmF0dXJl"
    assert "eyJ" not in redact(f"Authorization: {jwt}")
    assert "<redacted-jwt>" in redact(f"token was {jwt}")
    assert "secret123456" not in redact("Authorization: Bearer secret123456")
    assert "abcdef" not in redact('{"access_token": "abcdef", "refresh_token":"ghijkl"}')
    assert "ghijkl" not in redact('{"access_token": "abcdef", "refresh_token":"ghijkl"}')
    assert "XYZ987" not in redact("https://tidal.com/android/login/auth?code=XYZ987&state=1")
    assert redact("C:\\Music\\track.flac") == "C:\\Music\\track.flac"
    assert redact("https://link.tidal.com/") == "https://link.tidal.com/"


def test_logging_filter_redacts_args_and_tracebacks(caplog):
    logger = logging.getLogger("tidalapo.test.redact")
    handler = caplog.handler
    handler.addFilter(RedactingFilter())
    try:
        logger.warning("open %s", "https://cdn.example/seg-1.mp4?token=SECRETSECRET")
        try:
            raise ValueError("refresh_token=SUPERSECRETVALUE")
        except ValueError:
            logger.exception("failed")
    finally:
        handler.removeFilter(handler.filters[-1])
    text = caplog.text
    assert "SECRETSECRET" not in text and "SUPERSECRETVALUE" not in text
