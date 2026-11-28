"""User preset library stored as Equalizer APO text files in the app data dir."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from tidalapo.paths import presets_dir

from .apo_parser import ApoImportResult, parse_apo_file
from .apo_writer import preset_to_apo_text
from .model import EqPreset

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    cleaned = _BAD.sub("_", name).strip().strip(".")
    if not cleaned:
        raise ValueError("preset name is empty")
    if cleaned.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)\d", cleaned):
        cleaned = "_" + cleaned
    return cleaned[:120]


class PresetStore:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory else presets_dir()
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, name: str) -> Path:
        return self.directory / f"{safe_name(name)}.txt"

    def names(self) -> list[str]:
        return sorted((p.stem for p in self.directory.glob("*.txt")), key=str.lower)

    def load(self, name: str) -> ApoImportResult:
        return parse_apo_file(self.path_for(name), name=name)

    def save(self, preset: EqPreset, name: str | None = None) -> Path:
        name = name or preset.name
        target = self.path_for(name)
        text = preset_to_apo_text(preset.with_name(name))
        fd, tmp = tempfile.mkstemp(prefix=".preset-", suffix=".txt", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\r\n") as fh:
                fh.write(text)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return target

    def delete(self, name: str) -> None:
        self.path_for(name).unlink(missing_ok=True)
