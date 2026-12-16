"""Privacy-safe counters of proactive engagement (Milestone 1.1). No Qt.

What the behaviour policy noticed and did in this session, in numbers:

* opportunities detected: a moment (or a check-in, greeting or break offer)
  became available;
* conversations started: an unsolicited bubble was actually shown;
* opportunities suppressed, and why;
* the time between proactive conversations.

Session-only, RAM only and bounded. Every key is an enum value or a fixed
reason text with its numbers taken out: never an app identity, never a line
or a reply. The diagnostics panel shows them and the log gets one line at
quit.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, deque
from dataclasses import dataclass

KINDS_KEPT = 64  # distinct kinds and reasons counted
GAPS_KEPT = 512  # gaps between proactive conversations kept for the summary
_NUMBER = re.compile(r"#?\d+(?:\.\d+)?")


def reason_kind(reason: str) -> str:
    """A reason without its numbers ("cooldown 41 s" and "cooldown 40 s" are
    one kind), so a session has a handful of kinds."""
    return _NUMBER.sub("N", reason)


@dataclass(frozen=True, slots=True)
class EngagementSummary:
    opportunities: tuple[tuple[str, int], ...]  # kind, count: most common first
    started: tuple[tuple[str, int], ...]
    missed: tuple[tuple[str, int], ...]  # reason kind, opportunities lost to it
    held: tuple[tuple[str, int], ...]  # reason kind, decisions it held a bubble back
    gaps: int  # gaps between proactive conversations measured
    gap_min: float | None  # seconds
    gap_median: float | None
    gap_max: float | None
    last_gap: float | None


class EngagementStats:
    """The counters. The policy reports; the app reads ``summary``.

    ``kind`` is a moment's or a topic's enum value ("curiosity",
    "check_in_active"); ``episode`` only tells two opportunities of one kind
    apart and is never shown.
    """

    def __init__(self) -> None:
        self._seen: deque[tuple[str, object]] = deque(maxlen=GAPS_KEPT)
        self._opportunities: Counter[str] = Counter()
        self._started: Counter[str] = Counter()
        self._missed: Counter[str] = Counter()
        self._held: Counter[str] = Counter()
        self._gaps: deque[float] = deque(maxlen=GAPS_KEPT)
        self._last_started: float | None = None

    @staticmethod
    def _count(counter: Counter[str], key: str) -> None:
        if key in counter or len(counter) < KINDS_KEPT:
            counter[key] += 1

    def opportunity(self, kind: str, episode: object, at: float) -> None:
        """An opportunity of ``kind`` is available; counted once per episode."""
        key = (kind, episode)
        if key in self._seen:
            return
        self._seen.append(key)
        self._count(self._opportunities, kind)

    def started(self, kind: str, at: float) -> None:
        """An unsolicited bubble of ``kind`` was shown at ``at`` (monotonic)."""
        self._count(self._started, kind)
        if self._last_started is not None and at >= self._last_started:
            self._gaps.append(at - self._last_started)
        self._last_started = at

    def held(self, reason: str) -> None:
        """On one decision an available opportunity was held back for ``reason``."""
        self._count(self._held, reason_kind(reason))

    def missed(self, kind: str, reason: str) -> None:
        """An opportunity of ``kind`` went away without a bubble, for ``reason``."""
        self._count(self._missed, reason_kind(reason))

    def reset_gap(self) -> None:
        """Time passed unseen (sleep, a restart of the count): the next
        conversation starts a new gap."""
        self._last_started = None

    def summary(self) -> EngagementSummary:
        gaps = list(self._gaps)
        return EngagementSummary(
            opportunities=tuple(self._opportunities.most_common()),
            started=tuple(self._started.most_common()),
            missed=tuple(self._missed.most_common()),
            held=tuple(self._held.most_common()),
            gaps=len(gaps),
            gap_min=min(gaps) if gaps else None,
            gap_median=statistics.median(gaps) if gaps else None,
            gap_max=max(gaps) if gaps else None,
            last_gap=gaps[-1] if gaps else None,
        )
