"""Native WASAPI exclusive-mode capability probe (Windows only).

Pure ctypes + COM (no third-party packages). For every active render
endpoint it calls ``IAudioClient::IsFormatSupported(AUDCLNT_SHAREMODE_EXCLUSIVE, ...)``
with the same WAVEFORMATEXTENSIBLE layouts mpv's WASAPI output tries, and
reports which sample rates / sample formats the device accepts.

It is strictly read-only: no stream is initialised, the device is not
locked, and no Windows or Equalizer APO setting is touched.

Run:  python -m tidalapo.audio.wasapi_probe
"""

from __future__ import annotations

import ctypes
import json
import sys
import threading
import uuid
from ctypes import POINTER, Structure, byref, c_int, c_long, c_ubyte, c_uint, c_uint16, c_uint32, c_ushort, c_void_p
from dataclasses import asdict, dataclass, field
from typing import Callable

PROBE_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000)

# (label, container bits, valid bits, subformat)
_PCM = "00000001-0000-0010-8000-00aa00389b71"   # KSDATAFORMAT_SUBTYPE_PCM
_FLOAT = "00000003-0000-0010-8000-00aa00389b71"  # KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
PROBE_FORMATS = (
    ("s32", 32, 32, _PCM),
    ("s24-in-32", 32, 24, _PCM),
    ("s24", 24, 24, _PCM),
    ("s16", 16, 16, _PCM),
    ("float32", 32, 32, _FLOAT),
)

S_OK = 0
S_FALSE = 1
RPC_E_CHANGED_MODE = 0x80010106
HRESULT_NAMES = {
    0x88890008: "AUDCLNT_E_UNSUPPORTED_FORMAT",
    0x8889000A: "AUDCLNT_E_DEVICE_IN_USE",
    0x8889000E: "AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED",
    0x88890004: "AUDCLNT_E_DEVICE_INVALIDATED",
    0x80070490: "E_NOTFOUND",
    0x80004002: "E_NOINTERFACE",
    0x80070005: "E_ACCESSDENIED",
}

CLSCTX_ALL = 0x17
E_RENDER = 0
E_MULTIMEDIA = 1          # (the role mpv asks for)
DEVICE_STATE_ACTIVE = 0x1
STGM_READ = 0
AUDCLNT_SHAREMODE_EXCLUSIVE = 1
WAVE_FORMAT_PCM = 1
WAVE_FORMAT_IEEE_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
SPEAKER_STEREO = 0x3
VT_LPWSTR = 31

# vtable indices (IUnknown occupies 0..2) - from mmdeviceapi.h / audioclient.h / propsys.h
_RELEASE = 2
_ENUM_ENUMAUDIOENDPOINTS = 3
_ENUM_GETDEFAULTAUDIOENDPOINT = 4
_COLL_GETCOUNT = 3
_COLL_ITEM = 4
_DEV_ACTIVATE = 3
_DEV_OPENPROPERTYSTORE = 4
_DEV_GETID = 5
_PROPSTORE_GETVALUE = 5
_CLIENT_ISFORMATSUPPORTED = 7
_CLIENT_GETMIXFORMAT = 8


class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16), ("Data4", c_ubyte * 8)]


def make_guid(text: str) -> GUID:
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


class PROPERTYKEY(Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_uint32)]


class PROPVARIANT(Structure):
    # vt + 3 reserved WORDs + 2 pointer-sized union slots (16 bytes on x86, 24 on x64)
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("p1", c_void_p), ("p2", c_void_p)]


class WAVEFORMATEX(Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", c_ushort),
        ("nChannels", c_ushort),
        ("nSamplesPerSec", c_uint32),
        ("nAvgBytesPerSec", c_uint32),
        ("nBlockAlign", c_ushort),
        ("wBitsPerSample", c_ushort),
        ("cbSize", c_ushort),
    ]


class WAVEFORMATEXTENSIBLE(Structure):
    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", c_ushort),
        ("dwChannelMask", c_uint32),
        ("SubFormat", GUID),
    ]


CLSID_MMDeviceEnumerator = "bcde0395-e52f-467c-8e3d-c4579291692e"
IID_IMMDeviceEnumerator = "a95664d2-9614-4f35-a746-de8db63617e6"
IID_IAudioClient = "1cb9ad4c-dbfa-4c32-b178-c2f568a703b2"
PKEY_DEVICE_FRIENDLYNAME = ("a45c254e-df1c-4efd-8020-67d146a850e0", 14)


def mpv_device_name(endpoint_id: str) -> str:
    """mpv strips ``{0.0.0.00000000}.`` from the endpoint ID and prefixes ``wasapi/``."""
    prefix = "{0.0.0.00000000}."
    rest = endpoint_id[len(prefix):] if endpoint_id.startswith(prefix) else endpoint_id
    return f"wasapi/{rest}"


def hresult_name(hr: int) -> str:
    hr &= 0xFFFFFFFF
    return HRESULT_NAMES.get(hr, f"0x{hr:08X}")


def make_waveformat(rate: int, container_bits: int, valid_bits: int, subformat: str, channels: int = 2) -> WAVEFORMATEXTENSIBLE:
    wf = WAVEFORMATEXTENSIBLE()
    block = channels * container_bits // 8
    wf.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE
    wf.Format.nChannels = channels
    wf.Format.nSamplesPerSec = rate
    wf.Format.nAvgBytesPerSec = rate * block
    wf.Format.nBlockAlign = block
    wf.Format.wBitsPerSample = container_bits
    wf.Format.cbSize = ctypes.sizeof(WAVEFORMATEXTENSIBLE) - ctypes.sizeof(WAVEFORMATEX)
    wf.wValidBitsPerSample = valid_bits
    wf.dwChannelMask = SPEAKER_STEREO
    wf.SubFormat = make_guid(subformat)
    return wf


def describe_waveformat(address: int) -> str:
    base = WAVEFORMATEX.from_address(address)
    tag, bits = base.wFormatTag, base.wBitsPerSample
    kind = {WAVE_FORMAT_PCM: "PCM", WAVE_FORMAT_IEEE_FLOAT: "float"}.get(tag, f"tag 0x{tag:04X}")
    valid = bits
    if tag == WAVE_FORMAT_EXTENSIBLE and base.cbSize >= 22:
        ext = WAVEFORMATEXTENSIBLE.from_address(address)
        sub = str(uuid.UUID(bytes_le=bytes(ext.SubFormat)))
        kind = "PCM" if sub == _PCM else "float" if sub == _FLOAT else f"sub {sub}"
        valid = ext.wValidBitsPerSample or bits
    return f"{base.nSamplesPerSec} Hz, {base.nChannels} ch, {kind} {valid}/{bits} bit"


@dataclass
class DeviceCapabilities:
    endpoint_id: str
    friendly_name: str
    mpv_name: str
    mix_format: str | None = None
    #: rate -> list of sample-format labels accepted in exclusive mode
    exclusive_formats: dict[int, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def exclusive_rates(self) -> list[int]:
        return sorted(r for r, fmts in self.exclusive_formats.items() if fmts)

    def supports_rate(self, rate: int) -> bool | None:
        if rate not in self.exclusive_formats:
            return None
        return bool(self.exclusive_formats[rate])


class _Com:
    """Minimal COM helpers built on ctypes (Windows only)."""

    def __init__(self) -> None:
        self.ole32 = ctypes.WinDLL("ole32")
        self.ole32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
        self.ole32.CoInitializeEx.restype = c_long
        self.ole32.CoUninitialize.argtypes = []
        self.ole32.CoUninitialize.restype = None
        self.ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        self.ole32.CoCreateInstance.restype = c_long
        self.ole32.CoTaskMemFree.argtypes = [c_void_p]
        self.ole32.CoTaskMemFree.restype = None
        self.ole32.PropVariantClear.argtypes = [POINTER(PROPVARIANT)]
        self.ole32.PropVariantClear.restype = c_long

    @staticmethod
    def call(obj: c_void_p, index: int, argtypes: tuple, *args) -> int:
        vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(c_long, c_void_p, *argtypes)
        return proto(vtbl[index])(obj, *args) & 0xFFFFFFFF

    def release(self, obj: c_void_p) -> None:
        if obj and obj.value:
            self.call(obj, _RELEASE, ())


def _check(hr: int, what: str) -> None:
    if hr not in (S_OK, S_FALSE):
        raise OSError(f"{what} failed: {hresult_name(hr)}")


def _probe_in_thread(rates: tuple[int, ...]) -> list[DeviceCapabilities]:
    com = _Com()
    hr = com.ole32.CoInitializeEx(None, 0) & 0xFFFFFFFF  # COINIT_MULTITHREADED
    must_uninit = hr in (S_OK, S_FALSE)
    if not must_uninit and hr != RPC_E_CHANGED_MODE:
        raise OSError(f"CoInitializeEx failed: {hresult_name(hr)}")
    results: list[DeviceCapabilities] = []
    enumerator, collection = c_void_p(), c_void_p()
    try:
        _check(com.ole32.CoCreateInstance(byref(make_guid(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                          byref(make_guid(IID_IMMDeviceEnumerator)), byref(enumerator)) & 0xFFFFFFFF,
               "CoCreateInstance(MMDeviceEnumerator)")
        _check(com.call(enumerator, _ENUM_ENUMAUDIOENDPOINTS, (c_int, c_uint32, POINTER(c_void_p)),
                        E_RENDER, DEVICE_STATE_ACTIVE, byref(collection)), "EnumAudioEndpoints")
        count = c_uint()
        _check(com.call(collection, _COLL_GETCOUNT, (POINTER(c_uint),), byref(count)), "GetCount")
        for i in range(count.value):
            device = c_void_p()
            if com.call(collection, _COLL_ITEM, (c_uint, POINTER(c_void_p)), i, byref(device)) != S_OK:
                continue
            try:
                results.append(_probe_device(com, device, rates))
            finally:
                com.release(device)
    finally:
        com.release(collection)
        com.release(enumerator)
        if must_uninit:
            com.ole32.CoUninitialize()
    return results


def _probe_device(com: _Com, device: c_void_p, rates: tuple[int, ...]) -> DeviceCapabilities:
    id_ptr = c_void_p()
    endpoint_id = "?"
    if com.call(device, _DEV_GETID, (POINTER(c_void_p),), byref(id_ptr)) == S_OK and id_ptr.value:
        endpoint_id = ctypes.wstring_at(id_ptr.value)
        com.ole32.CoTaskMemFree(id_ptr)
    caps = DeviceCapabilities(endpoint_id=endpoint_id, friendly_name=endpoint_id, mpv_name=mpv_device_name(endpoint_id))

    store = c_void_p()
    if com.call(device, _DEV_OPENPROPERTYSTORE, (c_uint32, POINTER(c_void_p)), STGM_READ, byref(store)) == S_OK:
        try:
            key = PROPERTYKEY(make_guid(PKEY_DEVICE_FRIENDLYNAME[0]), PKEY_DEVICE_FRIENDLYNAME[1])
            pv = PROPVARIANT()
            if com.call(store, _PROPSTORE_GETVALUE, (POINTER(PROPERTYKEY), POINTER(PROPVARIANT)), byref(key), byref(pv)) == S_OK:
                if pv.vt == VT_LPWSTR and pv.p1:
                    caps.friendly_name = ctypes.wstring_at(pv.p1)
                com.ole32.PropVariantClear(byref(pv))
        finally:
            com.release(store)

    client = c_void_p()
    hr = com.call(device, _DEV_ACTIVATE, (POINTER(GUID), c_uint32, c_void_p, POINTER(c_void_p)),
                  byref(make_guid(IID_IAudioClient)), CLSCTX_ALL, None, byref(client))
    if hr != S_OK:
        caps.errors.append(f"Activate(IAudioClient): {hresult_name(hr)}")
        return caps
    try:
        mix = c_void_p()
        if com.call(client, _CLIENT_GETMIXFORMAT, (POINTER(c_void_p),), byref(mix)) == S_OK and mix.value:
            caps.mix_format = describe_waveformat(mix.value)
            com.ole32.CoTaskMemFree(mix)
        for rate in rates:
            accepted: list[str] = []
            for label, container, valid, sub in PROBE_FORMATS:
                wf = make_waveformat(rate, container, valid, sub)
                hr = com.call(client, _CLIENT_ISFORMATSUPPORTED, (c_int, c_void_p, c_void_p),
                              AUDCLNT_SHAREMODE_EXCLUSIVE, ctypes.addressof(wf), None)
                if hr == S_OK:
                    accepted.append(label)
                elif hr not in (0x88890008,):  # anything other than "unsupported format" is notable
                    msg = f"{rate} Hz {label}: {hresult_name(hr)}"
                    if msg not in caps.errors:
                        caps.errors.append(msg)
            caps.exclusive_formats[rate] = accepted
    finally:
        com.release(client)
    return caps


def _default_in_thread() -> str | None:
    com = _Com()
    hr = com.ole32.CoInitializeEx(None, 0) & 0xFFFFFFFF  # COINIT_MULTITHREADED
    enumerator, device, id_ptr = c_void_p(), c_void_p(), c_void_p()
    try:
        _check(com.ole32.CoCreateInstance(byref(make_guid(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                          byref(make_guid(IID_IMMDeviceEnumerator)), byref(enumerator)) & 0xFFFFFFFF,
               "CoCreateInstance(MMDeviceEnumerator)")
        if com.call(enumerator, _ENUM_GETDEFAULTAUDIOENDPOINT, (c_int, c_int, POINTER(c_void_p)),
                    E_RENDER, E_MULTIMEDIA, byref(device)) != S_OK:
            return None                                  # (no playback device at all)
        if com.call(device, _DEV_GETID, (POINTER(c_void_p),), byref(id_ptr)) != S_OK or not id_ptr.value:
            return None
        endpoint_id = ctypes.wstring_at(id_ptr.value)
        com.ole32.CoTaskMemFree(id_ptr)
        return mpv_device_name(endpoint_id)
    finally:
        com.release(device)
        com.release(enumerator)
        if hr in (S_OK, S_FALSE):
            com.ole32.CoUninitialize()


def default_render_device() -> str | None:
    """Windows' default playback device ("wasapi/{GUID}"), or None without one. Opens nothing."""
    return _in_mta_thread(_default_in_thread, 5)  # type: ignore[return-value]


def probe_devices(rates: tuple[int, ...] = PROBE_RATES) -> list[DeviceCapabilities]:
    """Probe all active render endpoints. Runs in a private MTA thread."""
    return _in_mta_thread(lambda: _probe_in_thread(rates), 30)  # type: ignore[return-value]


def _in_mta_thread(fn: Callable[[], object], timeout: float) -> object:
    if sys.platform != "win32":
        raise RuntimeError("The WASAPI probe only runs on Windows.")
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # pragma: no cover - Windows only
            box["error"] = exc

    t = threading.Thread(target=run, name="wasapi-probe", daemon=True)
    t.start()
    t.join(timeout=timeout)
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    if "result" not in box:
        raise TimeoutError("WASAPI probe timed out")
    return box["result"]


def main() -> int:
    as_json = "--json" in sys.argv
    try:
        devices = probe_devices()
    except Exception as exc:
        print(f"WASAPI probe failed: {exc}", file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps([asdict(d) | {"exclusive_rates": d.exclusive_rates} for d in devices], indent=2))
        return 0
    if not devices:
        print("No active playback endpoints found.")
    for d in devices:
        print(f"\n{d.friendly_name}\n  mpv device : {d.mpv_name}\n  mix format : {d.mix_format}")
        for rate in PROBE_RATES:
            fmts = d.exclusive_formats.get(rate, [])
            print(f"  {rate / 1000:>6g} kHz exclusive: {', '.join(fmts) if fmts else '- not supported -'}")
        for e in d.errors:
            print(f"  note: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
