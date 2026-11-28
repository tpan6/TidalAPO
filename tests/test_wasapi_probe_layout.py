"""Unit tests for the WASAPI probe that run on any OS (struct layout, naming).

The COM calls themselves can only run on Windows (CI job / manual checklist).
"""

from __future__ import annotations

import ctypes
import sys

import pytest

from tidalapo.audio import wasapi_probe as wp


def test_struct_sizes_match_windows_sdk():
    assert ctypes.sizeof(wp.WAVEFORMATEX) == 18          # mmreg.h, pack(1)
    assert ctypes.sizeof(wp.WAVEFORMATEXTENSIBLE) == 40
    assert ctypes.sizeof(wp.GUID) == 16
    assert ctypes.sizeof(wp.PROPERTYKEY) == 20
    assert ctypes.sizeof(wp.PROPVARIANT) == 8 + 2 * ctypes.sizeof(ctypes.c_void_p)


def test_waveformat_fields():
    wf = wp.make_waveformat(96000, 32, 24, wp._PCM)
    assert wf.Format.wFormatTag == 0xFFFE
    assert wf.Format.nBlockAlign == 8
    assert wf.Format.nAvgBytesPerSec == 96000 * 8
    assert wf.Format.cbSize == 22
    assert wf.wValidBitsPerSample == 24 and wf.dwChannelMask == 3
    raw = bytes(wf)
    assert raw[24:40] == bytes.fromhex("0100000000001000800000aa00389b71")  # KSDATAFORMAT_SUBTYPE_PCM (bytes_le)
    assert "96000 Hz, 2 ch, PCM 24/32 bit" == wp.describe_waveformat(ctypes.addressof(wf))


def test_mpv_device_name_mapping():
    eid = "{0.0.0.00000000}.{a1b2c3d4-0000-1111-2222-333344445555}"
    assert wp.mpv_device_name(eid) == "wasapi/{a1b2c3d4-0000-1111-2222-333344445555}"


def test_hresult_names():
    assert wp.hresult_name(0x8889000A) == "AUDCLNT_E_DEVICE_IN_USE"
    assert wp.hresult_name(-2004287478) == "AUDCLNT_E_DEVICE_IN_USE"  # signed form


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows behaviour")
def test_probe_refuses_on_non_windows():
    with pytest.raises(RuntimeError):
        wp.probe_devices()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only: real COM calls")
def test_probe_runs_on_windows():
    """REAL (Windows) - exercises the ctypes COM vtable calls. CI runners usually have no
    audio endpoints, so an empty list is acceptable; a DAC shows up on a real machine."""
    try:
        devices = wp.probe_devices()
    except OSError as exc:
        pytest.skip(f"no Windows audio stack available here: {exc}")
    assert isinstance(devices, list)
    for d in devices:
        assert d.mpv_name.startswith("wasapi/")
        assert set(d.exclusive_formats) == set(wp.PROBE_RATES)
