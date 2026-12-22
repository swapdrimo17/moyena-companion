"""The contract between memory and everything else.

Recorders, the policy, the Memory window and the retriever talk to a
``MemoryPort`` and to nothing else in this package. ``NullMemory`` is the
port while memory is off: it accepts every call and does nothing, so no
caller has to ask whether memory is on.

Everything here is a small frozen value. Nothing holds an app's name, a
bubble's words or any other free text: values are short identifiers from
closed vocabularies, numbers and times. The store checks that again.

No value here prints an app, a stated value or a stored row: those fields
are left out of every ``repr``, so that a log line, a traceback or an
assertion message that shows one of these values cannot carry them.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Protocol

from moyena.memory.clock import Span


class MemoryState(Enum):
    OFF = "off"  # no file, no thread, no queue, no connection
    ON = "on"  # recording
    PAUSED = "paused"  # the file is kept; nothing is recorded


class Category(Enum):
    """What the user can turn on separately. ``APPS`` is off by default."""

    ANSWERS = "answers"  # stated preferences, their history, answers clicked
    ACTIVITY = "activity"  # sittings, hourly activity, daily summaries (needs App Awareness)
    APPS = "apps"  # which non-private app, stints, app totals (needs App Awareness)


RETENTION_MIN_DAYS = 30
RETENTION_MAX_DAYS = 365


@dataclass(frozen=True, slots=True)
class MemorySettings:
    """The ``[memory]`` table of config.toml. Consent is not here: it is
    stored in the memory file, so editing the config by hand cannot give it."""

    enabled: bool = False
    answers: bool = True
    activity: bool = True
    apps: bool = False
    retain_activity_days: int = 90  # sittings, stints, hourly activity
    retain_answers_days: int = 180
    retain_summaries_days: int = 365  # daily summaries and daily app totals
    retain_history_days: int = 365  # preference history

    def __post_init__(self) -> None:
        for days in (
            self.retain_activity_days,
            self.retain_answers_days,
            self.retain_summaries_days,
            self.retain_history_days,
        ):
            if not RETENTION_MIN_DAYS <= days <= RETENTION_MAX_DAYS:
                raise ValueError("retention must be 30 to 365 days")

    def allows(self, category: Category) -> bool:
        if not self.enabled:
            return False
        return {
            Category.ANSWERS: self.answers,
            Category.ACTIVITY: self.activity,
            Category.APPS: self.apps,
        }[category]


# -- Events: what a recorder hands to memory -----------------------------------


@dataclass(frozen=True, slots=True)
class PreferenceStated:
    """Something the user said they want, where config.toml has no key for
    it. In force at once (``MemoryPort.stated_preferences``); on disk within
    a second. ``subject_kind`` is 'global', 'topic' or 'app'."""

    span: Span
    subject_kind: str
    attribute: str
    value: str = field(repr=False)
    source: str  # 'reply' | 'menu' | 'settings' | 'memory_window'
    topic: str | None = None
    bundle_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class SettingChanged:
    """A change to a preference or to a config.toml setting, for the
    history. Values are identifiers or numbers; app lists are never copied
    (their change is recorded as 'changed')."""

    span: Span
    setting: str
    new_value: str = field(repr=False)
    source: str
    old_value: str | None = field(default=None, repr=False)
    topic: str | None = None
    bundle_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AnswerRecorded:
    """An answer the user clicked. Never built for an ignored or dismissed
    bubble. ``sitting_key`` is the recorder's own number for the sitting it
    happened in (see ``SittingUpdate.key``)."""

    span: Span
    thread_id: int
    kind: str
    topic: str
    started_by: str  # 'moyena' | 'user' | 'follow_up'
    reply: str
    mode: str  # 'quiet' | 'balanced' | 'companion'
    policy_version: int
    moment: str | None = None
    line_id: str | None = None
    sitting_key: int | None = None
    sitting_min: int | None = None
    # Only with app memory on; never a private app.
    bundle_id: str | None = field(default=None, repr=False)
    app_category: str | None = None


@dataclass(frozen=True, slots=True)
class HourDelta:
    """Activity to add to one local hour: seconds active, and seconds memory
    was recording."""

    day: str
    hour: int
    active_s: int
    observed_s: int


@dataclass(frozen=True, slots=True)
class SittingUpdate:
    """A sitting as it stands: sent when it starts, at each flush while it
    runs (``end_reason == 'open'``) and when it ends. ``key`` is the
    recorder's own increasing number for it within this run of the app; the
    store maps it to a row. ``active_s`` is the total so far; ``hours`` is
    what was added since the last update."""

    span: Span
    key: int
    active_s: int
    start_kind: str  # 'app_start' | 'return' | 'unlock' | 'wake' | 'resume'
    end_reason: str  # 'open' | 'idle' | 'lock' | 'sleep' | 'other'
    hours: tuple[HourDelta, ...] = ()


@dataclass(frozen=True, slots=True)
class StintFinished:
    """A finished stretch in one non-private app, of any length. The store
    gives it a row of its own from 60 active seconds; every stint adds to
    the per-sitting, per-hour and per-day app totals."""

    span: Span
    bundle_id: str = field(repr=False)  # lower case
    app_category: str
    active_s: int
    sitting_key: int | None = None


@dataclass(frozen=True, slots=True)
class PrivateTime:
    """Active time that was counted and may not stay: the stretch in
    progress in an app the user has just made private. It names no app and
    leaves no row. Its seconds are taken out of the sitting, the hours and
    the day they were counted in, as if that stretch had been a private
    period from its start."""

    span: Span
    active_s: int
    sitting_key: int | None = None


MemoryEvent = (
    PreferenceStated | SettingChanged | AnswerRecorded | SittingUpdate | StintFinished | PrivateTime
)


def category_of(event: MemoryEvent) -> Category:
    """Which of the user's choices an event falls under."""
    if isinstance(event, StintFinished):
        return Category.APPS
    if isinstance(event, SittingUpdate | PrivateTime):
        return Category.ACTIVITY
    return Category.ANSWERS


@dataclass(frozen=True, slots=True)
class PreferenceKey:
    subject_kind: str
    attribute: str
    topic: str | None = None
    bundle_id: str | None = field(default=None, repr=False)


# -- Forgetting -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgetEverything:
    pass


@dataclass(frozen=True, slots=True)
class ForgetDay:
    day: str


@dataclass(frozen=True, slots=True)
class ForgetRange:
    from_at: int
    to_at: int


@dataclass(frozen=True, slots=True)
class ForgetCategory:
    category: Category


@dataclass(frozen=True, slots=True)
class ForgetApp:
    bundle_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ForgetRecord:
    table: str
    row_id: int


@dataclass(frozen=True, slots=True)
class ForgetRecentChoices:
    """Answers and preference changes of the last ``days`` days."""

    days: int = 7


@dataclass(frozen=True, slots=True)
class ForgetLegacyCounts:
    """The reply counts that were brought along from the older
    feedback.json ("Delete reply counts"). Nothing else."""


ForgetScope = (
    ForgetEverything
    | ForgetDay
    | ForgetRange
    | ForgetCategory
    | ForgetApp
    | ForgetRecord
    | ForgetRecentChoices
    | ForgetLegacyCounts
)


# -- Reading ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DaySummaryQuery:
    day: str


@dataclass(frozen=True, slots=True)
class AppUsageQuery:
    since_day: str
    limit: int = 50


@dataclass(frozen=True, slots=True)
class RecentAnswersQuery:
    since_at: int
    topic: str | None = None
    limit: int = 50


@dataclass(frozen=True, slots=True)
class PreferencesQuery:
    pass


@dataclass(frozen=True, slots=True)
class TablePageQuery:
    """One page of one table, for the Memory window: every column."""

    table: str
    offset: int = 0
    limit: int = 200


@dataclass(frozen=True, slots=True)
class CountsQuery:
    """Rows per table, the file's size and the oldest and newest day."""


@dataclass(frozen=True, slots=True)
class RecallQuery:
    """What Moyena takes into a new run: yesterday's summary, the end of the
    last sitting, the current stated preferences."""


MemoryQuery = (
    DaySummaryQuery
    | AppUsageQuery
    | RecentAnswersQuery
    | PreferencesQuery
    | TablePageQuery
    | CountsQuery
    | RecallQuery
)


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Rows as plain mappings of column name to value. ``generation`` is the
    file's generation when it was read: a result older than the port's
    current generation has been forgotten and must be thrown away. ``ok`` is
    False when memory is off, late or failing, and when anything at all was
    forgotten after the read began; ``rows`` is then empty."""

    generation: int
    rows: tuple[Mapping[str, object], ...] = field(default=(), repr=False)
    ok: bool = True
    complete: bool = True


OnResult = Callable[[QueryResult], None]
OnDone = Callable[[bool], None]


class MemoryPort(Protocol):
    """Memory as the rest of Moyena sees it. Every method returns at once;
    nothing here touches the disk on the caller's thread."""

    @property
    def state(self) -> MemoryState: ...

    @property
    def generation(self) -> int:
        """Raised by turning memory off and by forgetting everything."""
        ...

    @property
    def preferences_loaded(self) -> bool:
        """False from launch until the stated preferences are in RAM. While
        it is False, hold anything a stated preference could forbid."""
        ...

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        """The current stated preferences, from RAM. Never a query."""
        ...

    def submit(self, event: MemoryEvent) -> None: ...

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        """``on_done(True)`` only once the delete is on disk."""
        ...

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        """The private list as it stands: at launch and at every change.
        Every listed app is removed from the file before anything is read."""
        ...

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        """Called on the caller's thread, before a forget is queued, so that
        whoever holds something in RAM drops it."""
        ...

    def tick(self, wall: float, monotonic: float) -> None:
        """From the 1-second tick: lets memory flush, close a day and purge."""
        ...

    def flush(self) -> None:
        """Write what is waiting now: a sitting ended, the screen locked."""
        ...

    def query(
        self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05
    ) -> None: ...

    def export(self, path: Path, on_done: OnDone) -> None: ...

    def close(self, timeout_s: float = 2.0) -> None: ...


class NullMemory:
    """The port while memory is off. Does nothing, holds nothing."""

    @property
    def state(self) -> MemoryState:
        return MemoryState.OFF

    @property
    def generation(self) -> int:
        return 0

    @property
    def preferences_loaded(self) -> bool:
        return True  # there are none to wait for

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return {}

    def submit(self, event: MemoryEvent) -> None:
        return None

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        if on_done is not None:
            on_done(True)  # there is nothing to forget

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        return None

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        return None

    def tick(self, wall: float, monotonic: float) -> None:
        return None

    def flush(self) -> None:
        return None

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        on_result(QueryResult(generation=0, ok=False))

    def export(self, path: Path, on_done: OnDone) -> None:
        on_done(False)

    def close(self, timeout_s: float = 2.0) -> None:
        return None
