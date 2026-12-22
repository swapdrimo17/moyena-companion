"""Dates for memory: the memory day, and wall-clock times for monotonic ones.

The tracker measures in monotonic seconds, which stop while the Mac sleeps,
and it emits a stint that ended before a sleep only after the wake. Dating an
event with the clock at the moment it is emitted would therefore move it by
the whole night. ``WallAnchor`` keeps (monotonic, wall) pairs taken at every
sample, and an interval is dated with the newest pair at or before its end.
"""

from __future__ import annotations

import datetime as dt
from bisect import bisect_right
from dataclasses import dataclass

DAY_STARTS_AT_HOUR = 4  # the memory day runs 04:00 to 04:00, local time
_ANCHORS_KEPT = 4096  # about an hour of 1-second samples; older stints are long over


@dataclass(frozen=True, slots=True)
class Span:
    """When something was observed: UTC seconds, with the local offset and
    the memory day of its start. ``from_at == to_at`` for a moment."""

    from_at: int
    to_at: int
    utc_offset_min: int
    day: str  # 'YYYY-MM-DD', the memory day of ``from_at``

    def __post_init__(self) -> None:
        if self.to_at < self.from_at:
            raise ValueError("a span cannot end before it starts")


def memory_day(at: int, utc_offset_min: int) -> str:
    """The memory day of UTC second ``at`` for a clock ``utc_offset_min``
    ahead of UTC: the local date, with the day starting at 04:00."""
    local = dt.datetime.fromtimestamp(at, dt.UTC) + dt.timedelta(minutes=utc_offset_min)
    return (local - dt.timedelta(hours=DAY_STARTS_AT_HOUR)).date().isoformat()


def local_hour(at: int, utc_offset_min: int) -> int:
    """The local hour of day, 0 to 23, of UTC second ``at``."""
    local = dt.datetime.fromtimestamp(at, dt.UTC) + dt.timedelta(minutes=utc_offset_min)
    return local.hour


def span(from_at: float, to_at: float, utc_offset_min: int) -> Span:
    """A span from wall-clock seconds, rounded to whole seconds."""
    start = round(from_at)
    return Span(start, max(start, round(to_at)), utc_offset_min, memory_day(start, utc_offset_min))


class WallAnchor:
    """Turns monotonic seconds into wall-clock seconds, correctly across a
    sleep. Call ``note`` at every sample; ``wall`` then dates any monotonic
    time with the newest pair at or before it."""

    def __init__(self) -> None:
        self._mono: list[float] = []
        self._wall: list[float] = []

    def note(self, monotonic: float, wall: float) -> None:
        if self._mono and monotonic <= self._mono[-1]:
            return
        self._mono.append(monotonic)
        self._wall.append(wall)
        if len(self._mono) > _ANCHORS_KEPT:
            del self._mono[: _ANCHORS_KEPT // 2]
            del self._wall[: _ANCHORS_KEPT // 2]

    def wall(self, monotonic: float) -> float | None:
        """The wall-clock time of ``monotonic``, or None before any sample."""
        if not self._mono:
            return None
        # Older than the oldest pair kept: the oldest is the best there is.
        at = max(bisect_right(self._mono, monotonic) - 1, 0)
        return self._wall[at] + (monotonic - self._mono[at])

    def clear(self) -> None:
        self._mono.clear()
        self._wall.clear()
