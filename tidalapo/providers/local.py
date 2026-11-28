"""Local files 'provider' (for testing the engine and EQ without any service)."""

from __future__ import annotations

from pathlib import Path

from tidalapo.audio.engine import PlaybackItem, StreamInfo

from .base import TrackRef, UnsupportedStreamError

AUDIO_EXTENSIONS = {".flac", ".wav", ".wave", ".aif", ".aiff", ".m4a", ".alac", ".mp3", ".ogg", ".oga",
                    ".opus", ".wv", ".ape", ".mka", ".caf", ".w64"}
DSD_EXTENSIONS = {".dsf", ".dff"}
PROVIDER = "local"


def is_audio_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in AUDIO_EXTENSIONS | DSD_EXTENSIONS


def track_from_path(path: str | Path) -> TrackRef:
    p = Path(path)
    return TrackRef(provider=PROVIDER, id=str(p), title=p.stem, album=p.parent.name)


def tracks_from_paths(paths: list[str | Path]) -> list[TrackRef]:
    out: list[TrackRef] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            out.extend(track_from_path(f) for f in sorted(p.rglob("*")) if f.is_file() and is_audio_file(f))
        elif p.is_file() and is_audio_file(p):
            out.append(track_from_path(p))
    return out


def resolve_local(track: TrackRef) -> PlaybackItem:
    p = Path(track.id)
    ext = p.suffix.lower()
    if ext in DSD_EXTENSIONS:
        raise UnsupportedStreamError("DSD files are not supported in this version (stereo PCM only).")
    if not p.is_file():
        raise UnsupportedStreamError(f"File not found: {p}")
    return PlaybackItem(url=str(p), title=track.title,
                        stream_info=StreamInfo(codec=ext.lstrip(".").upper(), origin="local"))
