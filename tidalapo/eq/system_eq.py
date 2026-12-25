"""The EQ for the rest of Windows, through Equalizer APO.

TidalAPO's own playback (WASAPI exclusive) bypasses the Windows audio engine, so it applies its EQ itself.
Everything else (browsers, games, other players, and TidalAPO in shared mode) goes through the audio engine,
where Equalizer APO runs. With "Apply to all of Windows" on, TidalAPO keeps one file in Equalizer APO's
config folder, ``TidalAPO.txt``, in step with the EQ each device plays with, and ``config.txt`` includes it:

    # TidalAPO: the EQ you pick in TidalAPO, for all of Windows (turn it off in TidalAPO's Equalizer page)
    Include: TidalAPO.txt

The line goes to the end of config.txt - or to the top when the user's lines select a device or channels
(``Device:``, ``Channel:`` ...): Equalizer APO would skip it below those, or use it for one channel only.

That is all TidalAPO changes in Equalizer APO: the user's own lines in config.txt stay byte for byte, and
nothing else is touched (devices are added to Equalizer APO in its own Configurator). Because Equalizer APO
reads the file itself, the EQ works from the moment Windows starts, with TidalAPO closed.

Each device gets its own section (``Device: {endpoint GUID}``), with that device's EQ: nothing when its EQ
is off or flat, or when it is set to line out.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .apo_writer import filter_to_apo
from .lavfi import _fmt
from .model import EqPreset

log = logging.getLogger(__name__)

#: Equalizer APO's audio processing objects: pre-mix and post-mix (a device can have just one of them).
APO_CLSIDS = ("eacd2258-fcac-4ff4-b36d-419e924a6d79", "ec1cc9ce-faed-4822-828a-82a81a6f018f")
_NO_ENHANCEMENTS = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5"      # 1: "Audio enhancements: Off" in Windows
INCLUDE_FILE = "TidalAPO.txt"
INCLUDE_LINE = f"Include: {INCLUDE_FILE}"
COMMENT_LINE = "# TidalAPO: the EQ you pick in TidalAPO, for all of Windows (turn it off in TidalAPO's Equalizer page)"
#: Commands that hold for the lines below them (until the next one).
_SELECTS = (b"device", b"channel", b"stage", b"if", b"elseif", b"else")
_BOM = b"\xef\xbb\xbf"
_RENDER_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
_NAME_PROP = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"            # PKEY_Device_DeviceDesc ("Speakers")
_IFACE_PROP = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"           # PKEY_DeviceInterface_FriendlyName


@dataclass(frozen=True)
class Section:
    """One device's EQ in TidalAPO.txt (*preset* None: no EQ for it)."""

    guid: str                     # "{1c325b8c-...}"
    label: str                    # for the comment: "FiiO K11 - He6"
    preset: EqPreset | None


def config_dir() -> Path | None:
    """Equalizer APO's config folder, or None when it isn't installed (or not on Windows).
    TIDALAPO_APO_CONFIG_DIR overrides it (the tests use a scratch folder: never the real one)."""
    override = os.environ.get("TIDALAPO_APO_CONFIG_DIR")
    if override:
        return Path(override) if (Path(override) / "config.txt").is_file() else None
    if sys.platform != "win32":
        return None
    path = None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EqualizerAPO") as k:
            path = winreg.QueryValueEx(k, "ConfigPath")[0]
    except OSError:
        pass
    if not path:
        path = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "EqualizerAPO" / "config"
    p = Path(path)
    return p if (p / "config.txt").is_file() else None


def device_guid(device: str | None) -> str | None:
    """'wasapi/{1C325B8C-...}' -> '{1c325b8c-...}' (the endpoint GUID Equalizer APO matches)."""
    if not device or "{" not in device or "}" not in device:
        return None
    g = device[device.index("{"):device.index("}") + 1].lower()
    return g if len(g) == 38 else None


def default_device_guid() -> str | None:
    """The endpoint GUID of Windows' default playback device ("System default device" plays there), or None."""
    if sys.platform != "win32":
        return None
    try:
        from tidalapo.audio.wasapi_probe import default_render_device

        return device_guid(default_render_device())
    except Exception:
        log.debug("could not ask for the default audio device", exc_info=True)
        return None


def apo_devices() -> dict[str, str]:
    """Playback devices Equalizer APO runs on: {GUID: name}. Read-only (registry)."""
    if sys.platform != "win32":
        return {}
    found: dict[str, str] = {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _RENDER_KEY) as root:
            i = 0
            while True:
                try:
                    guid = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if _has_apo(winreg, root, guid):
                    found[guid.lower()] = _device_name(winreg, root, guid)
    except OSError:
        log.debug("could not read the audio devices", exc_info=True)
    return found


def _has_apo(winreg, root, guid: str) -> bool:
    """Is Equalizer APO on this device - and not switched off with its "Audio enhancements" in Windows?"""
    found = False
    try:
        with winreg.OpenKey(root, guid + r"\FxProperties") as fx:
            j = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(fx, j)
                except OSError:
                    return found
                j += 1
                if name.lower() == _NO_ENHANCEMENTS and value == 1:
                    return False
                found = found or any(clsid in str(value).lower() for clsid in APO_CLSIDS)
    except OSError:
        return False


def _device_name(winreg, root, guid: str) -> str:
    try:
        with winreg.OpenKey(root, guid + r"\Properties") as props:
            desc = winreg.QueryValueEx(props, _NAME_PROP)[0]
            try:
                iface = winreg.QueryValueEx(props, _IFACE_PROP)[0]
            except OSError:
                iface = ""
            return f"{desc} ({iface})" if iface else str(desc)
    except OSError:
        return guid


def render(sections: list[Section]) -> str:
    """The text of TidalAPO.txt."""
    lines = ["# Written by TidalAPO - it replaces this file whenever the EQ changes, so edit the EQ in TidalAPO.",
             "# To stop it: turn off 'Apply to all of Windows' in TidalAPO's Equalizer page.", ""]
    for s in sections:
        lines.append(f"Device: {s.guid}")
        if s.preset is None:
            lines += [f"# {s.label}: no EQ", ""]
            continue
        lines.append(f"# {s.label}")
        lines.append(f"Preamp: {_fmt(s.preset.preamp_db)} dB")
        lines += [filter_to_apo(f, i) for i, f in enumerate(s.preset.filters, start=1)]
        lines.append("")
    lines.append("Device: all")          # (anything after the Include line in config.txt: every device again)
    return "\r\n".join(lines) + "\r\n"


class ConfigBusy(PermissionError):
    """Another program has the file open just now (Peace or Equalizer APO's editor saving it): try again shortly."""


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except PermissionError as exc:
        raise ConfigBusy(exc.errno, exc.strerror, str(path)) from exc


def _decode(line: bytes) -> str:
    """One config.txt line, read like Equalizer APO does: UTF-8, else Windows' own encoding."""
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode("mbcs" if sys.platform == "win32" else "latin-1", "replace")


def _write_atomic(path: Path, data: bytes) -> None:
    """Write via a temporary file + rename, so Equalizer APO never reads half a file. On Windows the rename
    is refused while another program has the file open for a moment (Equalizer APO reloading it, an
    antivirus scan): try again briefly, then write in place."""
    import time

    fd, tmp = tempfile.mkstemp(prefix=".tidalapo-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        for attempt in range(12):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.025 * (attempt + 1))
        path.write_bytes(data)                      # (last resort: same content, just not atomic)
        os.unlink(tmp)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# config.txt is edited as bytes: the user's lines may mix encodings and line endings, and stay exactly as they are.
# (Equalizer APO doesn't know byte order marks: a first line that has one is no command to it, so it stays first.)
def _lines(raw: bytes) -> list[bytes]:
    return raw.splitlines(keepends=True)


def _is_include(line: bytes) -> bool:
    return line.strip().lower() == INCLUDE_LINE.lower().encode()


def _is_ours(line: bytes) -> bool:
    return _is_include(line) or line.strip() == COMMENT_LINE.encode()


def _selects(line: bytes) -> bool:
    key, colon, _value = line.partition(b":")
    return bool(colon) and key.strip().lower() in _SELECTS


def _with_include(raw: bytes) -> bytes:
    """config.txt with TidalAPO's line where Equalizer APO reads it for every device and channel."""
    lines = _lines(raw)
    at = next((i for i, line in enumerate(lines) if _is_include(line)), len(lines))
    selected = any(_selects(line) for line in lines[:at])
    if at < len(lines) and not selected:
        return raw
    newline = b"\r\n" if b"\r\n" in raw or b"\n" not in raw else b"\n"
    ours = COMMENT_LINE.encode() + newline + INCLUDE_LINE.encode() + newline
    if selected:
        users = [line for line in lines if not _is_ours(line)]
        top = 1 if raw.startswith(_BOM) else 0
        return b"".join(users[:top]) + ours + b"".join(users[top:])
    return raw + (newline if raw and not raw.endswith((b"\n", b"\r")) else b"") + ours


def include_present(folder: Path) -> bool:
    """Is TidalAPO's line in config.txt - and where Equalizer APO uses it for every device and channel?"""
    raw = _read_bytes(folder / "config.txt")
    return _with_include(raw) == raw


def in_place(folder: Path, guid: str | None) -> bool:
    """Does Equalizer APO have TidalAPO's EQ for this device now? (What it reads, not what was meant to be written.)"""
    target = folder / INCLUDE_FILE
    return bool(guid) and target.is_file() and f"Device: {guid}".encode() in _read_bytes(target).splitlines() \
        and include_present(folder)


def other_active_lines(folder: Path) -> list[str]:
    """config.txt lines that are not comments and not TidalAPO's: their EQ adds to TidalAPO's."""
    return [_decode(line).strip() for line in _lines(_read_bytes(folder / "config.txt"))
            if line.strip() and not line.strip().startswith((b"#", _BOM)) and not _is_ours(line)]


def install(folder: Path, text: str) -> bool:
    """Write TidalAPO.txt (only if it changed) and make sure config.txt includes it. True if anything changed."""
    changed = False
    target = folder / INCLUDE_FILE
    data = text.encode("utf-8")
    if not target.is_file() or _read_bytes(target) != data:
        _write_atomic(target, data)
        changed = True
    cfg = folder / "config.txt"
    raw = _read_bytes(cfg)
    new = _with_include(raw)
    if new != raw:
        _write_atomic(cfg, new)
        changed = True
    return changed


def uninstall(folder: Path) -> bool:
    """Take TidalAPO's lines out of config.txt and delete TidalAPO.txt. True if anything changed."""
    changed = False
    cfg = folder / "config.txt"
    if cfg.is_file():
        raw = _read_bytes(cfg)
        kept = b"".join(line for line in _lines(raw) if not _is_ours(line))
        if kept != raw:
            _write_atomic(cfg, kept)
            changed = True
    target = folder / INCLUDE_FILE
    if target.exists():
        target.unlink()
        changed = True
    return changed
