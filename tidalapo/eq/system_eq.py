"""The EQ for the rest of Windows, through Equalizer APO.

TidalAPO's own playback (WASAPI exclusive) bypasses the Windows audio engine, so it applies its EQ itself.
Everything else (browsers, games, other players, and TidalAPO in shared mode) goes through the audio engine,
where Equalizer APO runs. With "Apply to all of Windows" on, TidalAPO keeps one file in Equalizer APO's
config folder, ``TidalAPO.txt``, in step with the EQ each device plays with, and ``config.txt`` includes it:

    # TidalAPO: the EQ you pick in TidalAPO, for all of Windows (turn it off in TidalAPO's Equalizer page)
    Include: TidalAPO.txt

That is all TidalAPO changes in Equalizer APO: the user's own lines in config.txt stay as they are, and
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

APO_CLSID = "EACD2258-FCAC-4FF4-B36D-419E924A6D79"     # Equalizer APO's audio processing object
INCLUDE_FILE = "TidalAPO.txt"
INCLUDE_LINE = f"Include: {INCLUDE_FILE}"
COMMENT_LINE = "# TidalAPO: the EQ you pick in TidalAPO, for all of Windows (turn it off in TidalAPO's Equalizer page)"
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


def apo_devices() -> dict[str, str]:
    """Playback devices Equalizer APO is installed on: {GUID: name}. Read-only (registry)."""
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
    try:
        with winreg.OpenKey(root, guid + r"\FxProperties") as fx:
            j = 0
            while True:
                try:
                    _name, value, _kind = winreg.EnumValue(fx, j)
                except OSError:
                    return False
                j += 1
                if APO_CLSID.lower() in str(value).lower():
                    return True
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


def _read(path: Path) -> tuple[str, str, bool]:
    """(text with \\n newlines, original newline, had a UTF-8 BOM)."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("mbcs" if sys.platform == "win32" else "latin-1")
    newline = "\r\n" if "\r\n" in text or "\n" not in text else "\n"
    return text.replace("\r\n", "\n"), newline, bom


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


def _is_ours(line: str) -> bool:
    s = line.strip()
    return s.lower() == INCLUDE_LINE.lower() or s == COMMENT_LINE


def include_present(folder: Path) -> bool:
    text, _nl, _bom = _read(folder / "config.txt")
    return any(line.strip().lower() == INCLUDE_LINE.lower() for line in text.split("\n"))


def other_active_lines(folder: Path) -> list[str]:
    """config.txt lines that are not comments and not TidalAPO's: their EQ adds to TidalAPO's."""
    text, _nl, _bom = _read(folder / "config.txt")
    return [line.strip() for line in text.split("\n")
            if line.strip() and not line.strip().startswith("#") and not _is_ours(line)]


def install(folder: Path, text: str) -> bool:
    """Write TidalAPO.txt (only if it changed) and make sure config.txt includes it. True if anything changed."""
    changed = False
    target = folder / INCLUDE_FILE
    data = text.encode("utf-8")
    if not target.is_file() or target.read_bytes() != data:
        _write_atomic(target, data)
        changed = True
    cfg = folder / "config.txt"
    body, nl, bom = _read(cfg)
    if not any(line.strip().lower() == INCLUDE_LINE.lower() for line in body.split("\n")):
        if body and not body.endswith("\n"):
            body += "\n"
        body += f"{COMMENT_LINE}\n{INCLUDE_LINE}\n"
        _write_atomic(cfg, (b"\xef\xbb\xbf" if bom else b"") + body.replace("\n", nl).encode("utf-8"))
        changed = True
    return changed


def uninstall(folder: Path) -> bool:
    """Take TidalAPO's lines out of config.txt and delete TidalAPO.txt. True if anything changed."""
    changed = False
    cfg = folder / "config.txt"
    if cfg.is_file():
        body, nl, bom = _read(cfg)
        lines = body.split("\n")
        kept = [line for line in lines if not _is_ours(line)]
        if kept != lines:
            _write_atomic(cfg, (b"\xef\xbb\xbf" if bom else b"") + "\n".join(kept).replace("\n", nl).encode("utf-8"))
            changed = True
    target = folder / INCLUDE_FILE
    if target.exists():
        target.unlink()
        changed = True
    return changed
