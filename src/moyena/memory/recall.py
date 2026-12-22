"""Recall across restarts: what Moyena takes into a new run, and when she
may speak before it has arrived.

Three small pieces, all on the caller's thread and none with a timer:

* ``request_recall`` asks the port once for the recall snapshot: yesterday's
  summary, the end of the last sitting, and the stated preferences.
* ``RecallGate`` is what the policy asks at launch. Until the stated
  preferences are in RAM it holds her own bubbles: at most two seconds for a
  topic no preference governs, and without limit for one a stated "never"
  could forbid. It never falls back to "there are no preferences".
* ``RecallLog`` remembers which records were already brought up, so that the
  same one is not brought up twice. Only a bounded log in RAM exists; a
  table for it is reserved and not built.

Stated preferences are always read from the port's copy in RAM. What the
gate and the log hold is dropped when the generation changes or anything is
forgotten.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Protocol

from moyena.memory.contract import (
    ForgetApp,
    ForgetRecord,
    ForgetScope,
    MemoryPort,
    PreferenceKey,
    QueryResult,
    RecallQuery,
)
from moyena.memory.retrieval import DayFigures, MemoryFact, day_figures
from moyena.memory.vocab import storable_topic
from moyena.state.schema import COMPANION_TOPICS, Topic

RECALL_HOLD_S = 2.0  # her own bubbles wait this long for the recall, at most
MAX_RECALLS_PER_DAY = 2  # bubbles that bring up a record, a day
RECALL_LOG_CAPACITY = 256

# The topics a stated preference can forbid. A "never" stated for everything
# forbids every topic, so until the preferences are loaded every bubble of her
# own waits, however long loading takes: not knowing is not "no preference".
PREFERENCE_GOVERNED: frozenset[str] = frozenset(storable_topic(t) for t in Topic)
# Her companionship: what a preference about one topic is usually about.
COMPANION_GOVERNED: frozenset[str] = frozenset(storable_topic(t) for t in COMPANION_TOPICS)


def _no_preferences() -> Mapping[PreferenceKey, str]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True, repr=False)
class RecallSnapshot:
    """What a new run starts with. ``yesterday`` is None when there is no
    summary of yesterday (or it could not be read); ``last_sitting_ended_at``
    is UTC seconds. ``preferences`` is a copy of the port's stated
    preferences at the moment the snapshot was made."""

    generation: int
    yesterday: DayFigures | None = None
    last_sitting_ended_at: int | None = None
    preferences: Mapping[PreferenceKey, str] = field(default_factory=_no_preferences)

    def __repr__(self) -> str:
        # A preference can be about one app: a repr never shows which.
        return (
            f"RecallSnapshot(generation={self.generation}, yesterday={self.yesterday!r}, "
            f"last_sitting_ended_at={self.last_sitting_ended_at!r}, "
            f"preferences=<{len(self.preferences)}>)"
        )


def _read(
    rows: Sequence[Mapping[str, object]], yesterday: str | None
) -> tuple[DayFigures | None, int | None]:
    """A summary row is one with a day's figures, a sitting row one with an
    end; a row may also say which it is in ``table``. Anything else in the
    answer (the preferences: they are read from RAM) is passed over."""
    figures: DayFigures | None = None
    ended: int | None = None
    for row in rows:
        table = row.get("table")
        if table == "day_summary" or (table is None and "active_s" in row and "sittings" in row):
            found = day_figures(row)
            if found is None or (yesterday is not None and found.day != yesterday):
                continue
            if figures is None or found.day > figures.day:
                figures = found
        elif table == "sitting" or (table is None and "ended_at" in row):
            at = row.get("ended_at")
            if type(at) is int and at >= 0 and (ended is None or at > ended):
                ended = at
    return figures, ended


def request_recall(
    port: MemoryPort,
    on_snapshot: Callable[[RecallSnapshot], None],
    *,
    deadline_s: float = RECALL_HOLD_S,
    yesterday: str | None = None,
) -> None:
    """Ask for the recall snapshot. ``on_snapshot`` is called once, when the
    port answers. With memory off, late or failing, or after a forget, the
    snapshot has no figures; it still has the stated preferences, which do
    not come from the query. ``yesterday`` (a memory day), when given, is
    the only day whose summary is taken as yesterday's."""
    asked = port.generation
    answers: list[QueryResult | None] = []
    asking = True

    def deliver(result: QueryResult | None) -> None:
        generation = port.generation
        figures: DayFigures | None = None
        ended: int | None = None
        if result is not None and result.ok and asked == generation == result.generation:
            try:
                figures, ended = _read(result.rows, yesterday)
            except Exception:
                figures, ended = None, None
        on_snapshot(
            RecallSnapshot(
                generation=generation,
                yesterday=figures,
                last_sitting_ended_at=ended,
                preferences=MappingProxyType(dict(port.stated_preferences)),
            )
        )

    def take(result: QueryResult | None) -> None:
        if answers:
            return  # the port answered twice
        answers.append(result)
        if not asking:
            deliver(result)

    try:
        port.query(RecallQuery(), take, deadline_s=deadline_s)
    except Exception:
        take(None)
    # An answer given at once is passed on here, outside the call to the
    # port: an error in ``on_snapshot`` is then not taken for a broken port.
    asking = False
    if answers:
        deliver(answers[0])


class GateState(Enum):
    HOLDING = "holding"  # preferences not loaded, just launched: nothing of her own
    WAITING = "waiting"  # still not loaded: only what no preference governs
    OPEN = "open"  # preferences loaded


class RecallGate:
    """What the policy asks before Moyena says something of her own.

    ``launched_at`` and every ``now`` are the policy's clock, in seconds.
    ``governed`` is the set of topics (as they are stored) that a stated
    preference could forbid; it defaults to every topic, since a "never"
    for everything forbids them all.

    The gate caches no preference: ``forbids`` reads the port's copy each
    time. What it holds is the recall snapshot, and it lets go of it when
    the generation changes or a forget is announced.
    """

    def __init__(
        self,
        port: MemoryPort,
        *,
        launched_at: float,
        cap_s: float = RECALL_HOLD_S,
        governed: Collection[str] = PREFERENCE_GOVERNED,
    ) -> None:
        self._port = port
        self._cap_s = cap_s
        self._governed = frozenset(governed)
        self._since: float | None = launched_at  # when the wait for preferences began
        self._generation = port.generation
        self._snapshot: RecallSnapshot | None = None
        port.add_forget_listener(self._on_forget)

    def __repr__(self) -> str:
        loaded = self._port.preferences_loaded
        return f"RecallGate(loaded={loaded}, snapshot={self._snapshot is not None})"

    def _waited(self, now: float) -> float | None:
        """Seconds spent waiting for the preferences; None once they are in."""
        if self._port.preferences_loaded:
            self._since = None
            return None
        if self._since is None:
            self._since = now  # loading began again, later in the run
        return now - self._since

    def _governs(self, topic: Topic | str) -> bool:
        return _stored(topic) in self._governed

    def state(self, now: float) -> GateState:
        waited = self._waited(now)
        if waited is None:
            return GateState.OPEN
        return GateState.HOLDING if waited < self._cap_s else GateState.WAITING

    def hold_proactive(self, now: float, topic: Topic | str | None = None) -> bool:
        """True while a bubble of her own must wait for the stated
        preferences. Without a topic, or for one no preference governs, the
        wait ends after ``cap_s`` at the latest. For a governed topic it ends
        only when the preferences are loaded, however long that takes."""
        waited = self._waited(now)
        if waited is None:
            return False
        if topic is not None and self._governs(topic):
            return True
        return waited < self._cap_s

    def forbids(self, topic: Topic | str) -> bool:
        """True when the user stated "never": for this topic, or for
        everything. While the preferences are not loaded the answer for a
        governed topic is also True: not knowing is not "no preference"."""
        if not self._port.preferences_loaded:
            return self._governs(topic)
        stored = _stored(topic)
        for key, value in self._port.stated_preferences.items():
            if key.attribute != "frequency" or value != "never":
                continue
            if key.subject_kind == "global":
                return True
            if key.subject_kind == "topic" and key.topic == stored:
                return True
        return False

    def blocks(self, topic: Topic | str, now: float) -> bool:
        """The one question for a bubble on ``topic``: held or forbidden."""
        return self.hold_proactive(now, topic) or self.forbids(topic)

    def accept(self, snapshot: RecallSnapshot) -> bool:
        """Keep ``snapshot`` for the working memory. A snapshot of a
        generation that has been forgotten is refused."""
        self._follow()
        if snapshot.generation != self._port.generation:
            return False
        self._snapshot = snapshot
        return True

    @property
    def snapshot(self) -> RecallSnapshot | None:
        """The recall snapshot, or None: not arrived, or forgotten since."""
        self._follow()
        return self._snapshot

    def drop(self) -> None:
        self._snapshot = None

    def _follow(self) -> None:
        generation = self._port.generation
        if generation != self._generation:
            self._generation = generation
            self._snapshot = None

    def _on_forget(self, scope: ForgetScope) -> None:
        self._snapshot = None  # whatever was forgotten, the figures may hold it


_STORED_NAME: Mapping[str, str] = MappingProxyType({t.value: storable_topic(t) for t in Topic})


def _stored(topic: Topic | str) -> str:
    """The name a topic is stored under, also for a topic given by its own
    name: asked either way, the answer is the same."""
    if isinstance(topic, Topic):
        return storable_topic(topic)
    return _STORED_NAME.get(topic, topic)


class RecallLog(Protocol):
    """Which facts were already brought up, so none is brought up twice.
    ``day`` is the memory day it was said on."""

    def seen(self, fact_id: str) -> bool: ...

    def note(self, fact_id: str, day: str) -> None: ...


class RamRecallLog:
    """The recall log in RAM: the last ``capacity`` facts brought up. It is
    gone at quit; the table that would keep it is reserved and not built.

    Register ``forget`` with ``MemoryPort.add_forget_listener``: an entry
    names a row, and for an app fact an app, so what is forgotten is dropped
    here too.
    """

    def __init__(self, capacity: int = RECALL_LOG_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("a recall log holds at least one entry")
        self._capacity = capacity
        self._noted: OrderedDict[str, str] = OrderedDict()

    def __repr__(self) -> str:
        return f"RamRecallLog({len(self._noted)} of {self._capacity})"

    def __len__(self) -> int:
        return len(self._noted)

    def seen(self, fact_id: str) -> bool:
        return fact_id in self._noted

    def note(self, fact_id: str, day: str) -> None:
        self._noted[fact_id] = day
        self._noted.move_to_end(fact_id)
        while len(self._noted) > self._capacity:
            self._noted.popitem(last=False)

    def recalls_on(self, day: str) -> int:
        """How many facts were brought up on ``day``."""
        return sum(1 for noted in self._noted.values() if noted == day)

    def clear(self) -> None:
        self._noted.clear()

    def forget(self, scope: ForgetScope) -> None:
        """Drop what ``scope`` covers: one record, everything that names one
        app, or, for any wider scope, the whole log."""
        if isinstance(scope, ForgetRecord):
            self._noted.pop(f"{scope.table}:{scope.row_id}", None)
        elif isinstance(scope, ForgetApp):
            bundle = scope.bundle_id.lower()
            for fact_id in [f for f in self._noted if bundle in f.split(":")]:
                del self._noted[fact_id]
        else:
            self._noted.clear()


def unseen(facts: Sequence[MemoryFact], log: RecallLog) -> tuple[MemoryFact, ...]:
    """The facts not yet brought up, in their order."""
    return tuple(fact for fact in facts if not log.seen(fact.fact_id))
