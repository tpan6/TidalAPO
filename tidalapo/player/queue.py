"""Play queue (pure logic, no Qt)."""

from __future__ import annotations

from dataclasses import dataclass, field

from tidalapo.providers.base import TrackRef


@dataclass
class PlayQueue:
    items: list[TrackRef] = field(default_factory=list)
    index: int = -1
    repeat: bool = False

    def current(self) -> TrackRef | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def add(self, tracks: list[TrackRef]) -> int:
        """Append; returns index of the first added track."""
        first = len(self.items)
        self.items.extend(tracks)
        return first

    def insert_next(self, tracks: list[TrackRef]) -> int:
        pos = self.index + 1 if self.index >= 0 else len(self.items)
        self.items[pos:pos] = tracks
        return pos

    def remove(self, i: int) -> None:
        if not 0 <= i < len(self.items):
            return
        del self.items[i]
        if i < self.index:
            self.index -= 1
        elif i == self.index:
            self.index = min(self.index, len(self.items) - 1) if self.items else -1

    def move(self, i: int, j: int) -> None:
        if not (0 <= i < len(self.items) and 0 <= j < len(self.items)) or i == j:
            return
        item = self.items.pop(i)
        self.items.insert(j, item)
        if self.index == i:
            self.index = j
        elif i < self.index <= j:
            self.index -= 1
        elif j <= self.index < i:
            self.index += 1

    def clear(self) -> None:
        self.items.clear()
        self.index = -1

    def set_index(self, i: int) -> TrackRef | None:
        if 0 <= i < len(self.items):
            self.index = i
            return self.items[i]
        return None

    def next_index(self) -> int | None:
        if not self.items:
            return None
        if self.index + 1 < len(self.items):
            return self.index + 1
        return 0 if self.repeat else None

    def prev_index(self) -> int | None:
        if not self.items:
            return None
        if self.index - 1 >= 0:
            return self.index - 1
        return len(self.items) - 1 if self.repeat else None
