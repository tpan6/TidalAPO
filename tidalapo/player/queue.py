"""Play queue (pure logic, no Qt).

``items[:index]`` is the history, ``items[index]`` the current track and
``items[index + 1:]`` what plays next. Shuffle only reorders what plays next and
can be undone; ``repeat`` repeats the whole queue, ``repeat_one`` the current track.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from typing import Any

from tidalapo.providers.base import TrackRef, track_from_dict, track_to_dict


@dataclass
class PlayQueue:
    items: list[TrackRef] = field(default_factory=list)
    index: int = -1
    repeat: bool = False
    repeat_one: bool = False
    #: Where the queue came from ("Faye Wong", "My Tracks", ...), shown as "Playing from".
    context: str = ""
    shuffled: bool = False
    _unshuffled: list[TrackRef] | None = field(default=None, repr=False)
    _rng: random.Random = field(default_factory=random.Random, repr=False)

    # ------------------------------------------------------------ remembering
    def snapshot(self, max_items: int = 500) -> dict[str, Any]:
        """The queue as JSON data: tracks (at most *max_items*, around the current one), position in it,
        "playing from" and, when shuffled, the original order (so turning shuffle off still works)."""
        items, index = self.items, self.index
        start = 0
        if len(items) > max_items:
            start = max(0, min(index - 100, len(items) - max_items))
            items = items[start:start + max_items]
            index -= start
        out: dict[str, Any] = {"tracks": [track_to_dict(t) for t in items], "index": index, "context": self.context}
        if self._unshuffled is not None:
            pos = {id(t): k for k, t in enumerate(items)}
            out["unshuffled"] = [pos[id(t)] for t in self._unshuffled if id(t) in pos]
        return out

    def restore(self, data: Any) -> bool:
        """Load a snapshot() back (shuffle/repeat modes are kept as they are). False if there was nothing usable."""
        if not isinstance(data, dict):
            return False
        raw = data.get("tracks")
        tracks = [t for t in (track_from_dict(d) for d in (raw if isinstance(raw, list) else [])) if t is not None]
        if not tracks:
            return False
        index = data.get("index")
        self.items = tracks
        self.index = index if isinstance(index, int) and 0 <= index < len(tracks) else 0
        self.context = data.get("context") if isinstance(data.get("context"), str) else ""
        order = data.get("unshuffled")
        self._unshuffled = None
        if self.shuffled and isinstance(order, list):
            picked = [tracks[i] for i in order if isinstance(i, int) and 0 <= i < len(tracks)]
            self._unshuffled = picked or None
        return True

    def current(self) -> TrackRef | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def history(self) -> list[TrackRef]:
        return self.items[:max(self.index, 0)]

    def upcoming(self) -> list[TrackRef]:
        return self.items[self.index + 1:] if self.index >= 0 else list(self.items)

    def add(self, tracks: list[TrackRef]) -> int:
        """Append; returns index of the first added track."""
        first = len(self.items)
        self.items.extend(tracks)
        if self._unshuffled is not None:
            self._unshuffled.extend(tracks)
        return first

    def insert_next(self, tracks: list[TrackRef]) -> int:
        pos = self.index + 1 if self.index >= 0 else len(self.items)
        self.items[pos:pos] = tracks
        if self._unshuffled is not None:
            self._unshuffled.extend(tracks)
        return pos

    def replace(self, tracks: list[TrackRef], start: int = 0, context: str = "") -> TrackRef | None:
        """Start a new queue from *tracks* at *start* (what clicking a track in a list does)."""
        tracks = list(tracks)
        self.context = context
        self._unshuffled = None
        if not tracks:
            self.items, self.index = [], -1
            return None
        start = max(0, min(start, len(tracks) - 1))
        self.items, self.index = tracks, start
        if self.shuffled:
            self._shuffle_upcoming(include_history=True)
        return self.current()

    def remove(self, i: int) -> None:
        if not 0 <= i < len(self.items):
            return
        removed = self.items[i]
        del self.items[i]
        if self._unshuffled is not None:
            for k, t in enumerate(self._unshuffled):
                if t is removed:
                    del self._unshuffled[k]
                    break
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
        self.context = ""
        self._unshuffled = None

    def set_index(self, i: int) -> TrackRef | None:
        if 0 <= i < len(self.items):
            self.index = i
            return self.items[i]
        return None

    def next_index(self, auto: bool = False) -> int | None:
        """Index to play next. *auto* (track ended by itself) honours repeat-one."""
        if not self.items:
            return None
        if auto and self.repeat_one and self.current() is not None:
            return self.index
        if self.index + 1 < len(self.items):
            return self.index + 1
        return 0 if (self.repeat or self.repeat_one) else None

    def prev_index(self) -> int | None:
        if not self.items:
            return None
        if self.index - 1 >= 0:
            return self.index - 1
        return len(self.items) - 1 if (self.repeat or self.repeat_one) else None

    # ---------------------------------------------------------------- modes
    @property
    def repeat_mode(self) -> str:
        return "one" if self.repeat_one else ("all" if self.repeat else "off")

    def cycle_repeat(self) -> str:
        """off -> all -> one -> off."""
        if self.repeat_one:
            self.repeat = self.repeat_one = False
        elif self.repeat:
            self.repeat, self.repeat_one = False, True
        else:
            self.repeat = True
        return self.repeat_mode

    def set_shuffle(self, on: bool) -> None:
        if on == self.shuffled:
            return
        self.shuffled = on
        if on:
            self._shuffle_upcoming()
        else:
            self._unshuffle_upcoming()

    def _shuffle_upcoming(self, include_history: bool = False) -> None:
        self._unshuffled = list(self.items)
        cur = self.current()
        if include_history and cur is not None:
            rest = self.items[:self.index] + self.items[self.index + 1:]
            self._rng.shuffle(rest)
            self.items, self.index = [cur, *rest], 0
        else:
            head, rest = self.items[:self.index + 1], self.items[self.index + 1:]
            self._rng.shuffle(rest)
            self.items = head + rest

    def _unshuffle_upcoming(self) -> None:
        original, self._unshuffled = self._unshuffled, None
        if not original:
            return
        head, rest = self.items[:self.index + 1], self.items[self.index + 1:]
        cur = self.current()
        # Original order of what is still to come: after the current track's original position.
        pos = {id(t): k for k, t in enumerate(original)}
        start = pos.get(id(cur), -1) if cur is not None else -1
        rest.sort(key=lambda t: (pos.get(id(t), len(original)) <= start, pos.get(id(t), len(original))))
        self.items = head + rest
