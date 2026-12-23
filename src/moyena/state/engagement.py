"""Privacy-safe counters of proactive engagement (Milestone 1.1). No Qt.

What the behaviour policy noticed and did in this session, in numbers:

* opportunities detected: a moment (or a check-in, greeting or break offer)
  became available;
* conversations started: an unsolicited bubble was actually shown;
* opportunities suppressed (an opportunity went away without a bubble), by
  kind and by reason; and, apart from those, how many decisions each reason
  held a bubble back for, since one opportunity is usually held for many
  decisions before it is either started or lost;
* the time between proactive conversations.

The counts add up, per kind: every opportunity detected was either started,
missed, or is still open (the policy says which are: ``open_opportunities``).
So a miss can be taken back (``unmiss``: the opportunity came back after
all), and so can an opportunity (``forget``: it must not be counted, its app
was made private; ``again``: its bubble was taken down by a camera hold and
may be shown a second time).

Session-only, RAM only and bounded: at most ``KINDS_KEPT`` keys of at most
``KEY_CHARS`` characters per counter (anything past that is counted under
``OTHER``, so the totals stay right), ``EPISODES_KEPT`` episode marks and
``GAPS_KEPT`` gaps. Every key is an enum value or a fixed reason text with
its numbers taken out: never an app identity, never a line or a reply. An
episode is kept only as a hash, so whatever told two opportunities apart is
not held here either. The diagnostics panel shows the counters and the log
gets one line at quit (``log_line``).
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass

from moyena.awareness.model import Moment
from moyena.state.schema import COMPANION_TOPICS, MOMENT_TOPICS, Topic

KINDS_KEPT = 64  # distinct kinds and reasons counted, per counter
KEY_CHARS = 80  # of a kind or a reason kind
EPISODES_KEPT = 512  # opportunities remembered, so each is counted once
GAPS_KEPT = 512  # latest gaps between proactive conversations, for the median
OTHER = "other"  # kinds past KINDS_KEPT
_NUMBER = re.compile(r"#?\d+(?:\.\d+)?")


def reason_kind(reason: str) -> str:
    """A reason without its numbers ("cooldown 41 s" and "cooldown 40 s" are
    one kind), so a session has a handful of kinds."""
    return _NUMBER.sub("N", reason[:KEY_CHARS])


COMPANION = "companion"  # the curiosity moment and what it becomes
APP_MOMENT = "app moment"  # every other moment the working memory proposes
_LOG_CLASS: dict[str, str] = {
    "greet": "greet",
    "check_in": "check_in",
    "break": "break",
    Topic.GREET_RETURN.value: "greet",
    Topic.GREET_RESUMED.value: "greet",
    Topic.CHECK_IN_ACTIVE.value: "check_in",
    Topic.CHECK_IN_RESUMED.value: "check_in",
    Topic.BREAK_SESSION.value: "break",
    Topic.BREAK_FATIGUE.value: "break",
    Topic.BREAK_REMINDER.value: "break",
    **{moment.value: APP_MOMENT for moment in Moment},
    **{topic.value: APP_MOMENT for topic in MOMENT_TOPICS},
    **{topic.value: COMPANION for topic in COMPANION_TOPICS},
    Moment.CURIOSITY.value: COMPANION,
    # Company while the screen is kept awake: the opportunity, and its topic.
    "watching": COMPANION,
    Topic.COMPANION_WATCHING.value: COMPANION,
}


def log_class(kind: str) -> str:
    """The class ``kind`` is written to the log under. The log keeps what it
    kept before Milestone 1.1: the kind of interaction, never the topic of a
    bubble (one topic stands for camera evidence) nor which moment the
    working memory noticed in an app. The diagnostics panel, which is not
    saved, shows the kinds themselves."""
    return _LOG_CLASS.get(kind, OTHER)


def _classed(counts: tuple[tuple[str, int], ...]) -> tuple[tuple[str, int], ...]:
    classes: Counter[str] = Counter()
    for kind, n in counts:
        classes[log_class(kind)] += n
    return tuple(classes.most_common())


def minutes(seconds: float) -> str:
    return f"{seconds / 60.0:.1f} min"


def _listed(counts: tuple[tuple[str, int], ...]) -> str:
    return "; ".join(f"{kind} {n}" for kind, n in counts)


def _total(counts: tuple[tuple[str, int], ...]) -> int:
    return sum(n for _kind, n in counts)


def _counted(counts: tuple[tuple[str, int], ...]) -> str:
    """ "3 (curiosity 2; greet 1)", or "0"."""
    return f"{_total(counts)} ({_listed(counts)})" if counts else "0"


@dataclass(frozen=True, slots=True)
class EngagementSummary:
    opportunities: tuple[tuple[str, int], ...]  # kind, count: most common first
    started: tuple[tuple[str, int], ...]
    missed: tuple[tuple[str, int], ...]  # reason kind, opportunities lost to it
    held: tuple[tuple[str, int], ...]  # reason kind, decisions it held a bubble back
    gaps: int  # gaps between proactive conversations measured
    gap_min: float | None  # seconds
    gap_median: float | None  # of the latest GAPS_KEPT
    gap_max: float | None
    last_gap: float | None
    missed_kinds: tuple[tuple[str, int], ...] = ()  # kind, opportunities of it lost

    @property
    def detected(self) -> int:
        """Opportunities detected."""
        return _total(self.opportunities)

    @property
    def initiated(self) -> int:
        """Proactive conversations started."""
        return _total(self.started)

    @property
    def suppressed(self) -> int:
        """Opportunities that went away without a bubble. Not the ``held``
        counts: those are decisions, many per opportunity."""
        return _total(self.missed)

    @property
    def empty(self) -> bool:
        return not (self.opportunities or self.started or self.missed or self.held)


class EngagementStats:
    """The counters. The policy reports; the app reads ``summary``.

    ``kind`` is a moment's or a topic's enum value ("curiosity",
    "check_in_active"); ``episode`` only tells two opportunities of one kind
    apart and is never shown or kept. Every report is a few dictionary
    operations, cheap enough for every decision.
    """

    def __init__(self) -> None:
        # hash of (kind, episode), least recently reported first
        self._seen: OrderedDict[int, None] = OrderedDict()
        self._opportunities: Counter[str] = Counter()
        self._started: Counter[str] = Counter()
        self._missed: Counter[str] = Counter()
        self._missed_kinds: Counter[str] = Counter()
        self._held: Counter[str] = Counter()
        self._gaps: deque[float] = deque(maxlen=GAPS_KEPT)
        self._gap_count = 0
        self._gap_min: float | None = None
        self._gap_max: float | None = None
        self._last_started: float | None = None

    @staticmethod
    def _count(counter: Counter[str], key: str) -> None:
        if key not in counter and len(counter) >= KINDS_KEPT:
            key = OTHER
        counter[key] += 1

    @staticmethod
    def _uncount(counter: Counter[str], key: str) -> None:
        """Take one count back: under ``key``, or under ``OTHER`` when that
        is where it went. Never below nothing, and no key is left at zero."""
        if key not in counter:
            key = OTHER
        if counter.get(key, 0) > 0:
            counter[key] -= 1
        if key in counter and counter[key] <= 0:
            del counter[key]

    @staticmethod
    def _episode_key(kind: str, episode: object) -> int:
        try:
            return hash((kind, episode))
        except TypeError:  # an unhashable episode still tells them apart
            return hash((kind, repr(episode)))

    def opportunity(self, kind: str, episode: object, at: float) -> None:
        """An opportunity of ``kind`` is available; counted once per episode,
        however often it is reported (every decision is fine). ``at`` is when
        (monotonic); nothing is kept of it."""
        kind = kind[:KEY_CHARS]
        key = self._episode_key(kind, episode)
        seen = self._seen
        if key in seen:
            seen.move_to_end(key)  # one still on offer is never the one dropped
            return
        if len(seen) >= EPISODES_KEPT:
            seen.popitem(last=False)
        seen[key] = None
        self._count(self._opportunities, kind)

    def started(self, kind: str, at: float) -> None:
        """An unsolicited bubble of ``kind`` was shown at ``at`` (monotonic)."""
        self._count(self._started, kind[:KEY_CHARS])
        last = self._last_started
        if last is not None and at >= last:
            gap = at - last
            self._gaps.append(gap)
            self._gap_count += 1
            self._gap_min = gap if self._gap_min is None else min(self._gap_min, gap)
            self._gap_max = gap if self._gap_max is None else max(self._gap_max, gap)
        self._last_started = at

    def held(self, reason: str) -> None:
        """On one decision an available opportunity was held back for ``reason``."""
        self._count(self._held, reason_kind(reason))

    def missed(self, kind: str, reason: str) -> None:
        """An opportunity of ``kind`` went away without a bubble, for ``reason``."""
        self._count(self._missed, reason_kind(reason))
        self._count(self._missed_kinds, kind[:KEY_CHARS])

    def unmiss(self, kind: str, reason: str) -> None:
        """An opportunity of ``kind`` counted as missed for ``reason`` is back
        on offer, or was started after all: it is not a miss."""
        self._uncount(self._missed, reason_kind(reason))
        self._uncount(self._missed_kinds, kind[:KEY_CHARS])

    def forget(self, kind: str, episode: object) -> None:
        """An opportunity that must not be counted after all (its app was
        made private): as if it had never been detected."""
        kind = kind[:KEY_CHARS]
        key = self._episode_key(kind, episode)
        if key in self._seen:
            del self._seen[key]
            self._uncount(self._opportunities, kind)

    def again(self, kind: str, episode: object) -> None:
        """The bubble started for this opportunity was taken down and may be
        shown again: when it is next reported it is a new opportunity."""
        self._seen.pop(self._episode_key(kind[:KEY_CHARS], episode), None)

    def reset_gap(self) -> None:
        """Time passed unseen (sleep, a restart of the count): the next
        conversation starts a new gap instead of ending one that spans it."""
        self._last_started = None

    def summary(self) -> EngagementSummary:
        gaps = self._gaps
        return EngagementSummary(
            opportunities=tuple(self._opportunities.most_common()),
            started=tuple(self._started.most_common()),
            missed=tuple(self._missed.most_common()),
            held=tuple(self._held.most_common()),
            gaps=self._gap_count,
            gap_min=self._gap_min,
            gap_median=statistics.median(gaps) if gaps else None,
            gap_max=self._gap_max,
            last_gap=gaps[-1] if gaps else None,
            missed_kinds=tuple(self._missed_kinds.most_common()),
        )

    def log_line(self) -> str | None:
        """The counters as one line for the log at quit: classes of kind
        (``log_class``), reason kinds and numbers only. None when nothing was
        counted."""
        s = self.summary()
        if s.empty:
            return None
        line = (
            f"Engagement: opportunities {_counted(_classed(s.opportunities))}. "
            f"Started {_counted(_classed(s.started))}. Missed {_counted(s.missed)}. "
            f"Held back: {_listed(s.held) or 'nothing'}. "
            f"Gaps between her conversations: {s.gaps}"
        )
        if s.gap_min is not None and s.gap_median is not None and s.gap_max is not None:
            line += (
                f", min {minutes(s.gap_min)}, median {minutes(s.gap_median)}, "
                f"max {minutes(s.gap_max)}"
            )
        return line
