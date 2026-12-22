"""MemoryService: memory as the rest of Moyena holds it.

The service lives on the caller's thread (the UI thread). It never touches
the disk and never waits: it checks an event at the gate, numbers it, and
puts it on one of the writer's two lanes. Everything that comes back (a
finished delete, a query's rows, an export) arrives through ``post``, which
runs a callable on the caller's thread.

What it keeps in RAM:

* The consent state. ``state`` is ON only when memory is turned on, the file
  is open and the file holds the user's agreement.
* The generation: a number raised by turning memory off and by forgetting
  everything. Every event and every answer carries it, and what is older is
  thrown away wherever it is.
* The forget epoch: a number raised by every forget of any scope, a newly
  private app included. A query is stamped with it, and an answer that was
  read before a later forget is delivered as "not available" (``ok`` False,
  no rows): it may hold what was just forgotten.
* The stated preferences, written through: one is in force the moment it is
  stated, before the file hears of it, and it stays in force and is tried
  again if the file cannot take it. Consumers read this copy and nothing
  else, so a query that fails or is late can never cost a preference.

Until memory is on this module imports no ``sqlite3``: the writer thread
brings the store in when it starts, and no thread starts while memory is off
and nothing needs the file.

Logs hold fixed words and counts. Never an app, a value or a row.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from moyena.memory import forgetting as fg
from moyena.memory import vocab
from moyena.memory import writer as wr
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetEverything,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryEvent,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    OnDone,
    OnResult,
    PreferenceKey,
    PreferenceStated,
    PrivateTime,
    QueryResult,
    SittingUpdate,
    StintFinished,
)
from moyena.memory.gate import MemoryGate, canonical_bundle_id, private_keys

if TYPE_CHECKING:
    from moyena.memory.store import StoredPreference

log = logging.getLogger(__name__)

CONSENT_VERSION = 1  # raised when what memory stores changes: the user is asked again
FILENAME = "memory.sqlite3"
FLUSH_EVERY_S = 300.0
FLUSH_AFTER_EVENTS = 50
STALL_S = 30.0  # a writer that makes no progress for this long is given up
ASK_GRACE_S = 1.0  # past its deadline, before a query is answered "not available"
WAITING_MAX = 256  # callbacks that may wait for the memory thread at once
RETRY_FIRST_S = 5.0
RETRY_MAX_S = 300.0
LEGACY_ROWS_MAX = 4096
_LEGACY_OUTCOMES = frozenset({"accepted", "declined", "snoozed"})
_COUNT_MAX = 2**53

# Why memory is not recording although it is turned on. The first three are
# about opening the file; the others end recording for this run of the app.
_NEWER = wr.NEWER
_MIGRATION = wr.MIGRATION
_UNAVAILABLE = wr.UNAVAILABLE
_STORAGE = wr.STORAGE
_STALLED = "stalled"
_CRASHED = "crashed"
_OPEN_FAILURES = frozenset({_NEWER, _MIGRATION, _UNAVAILABLE})

# What the Memory window shows. Fixed sentences: none holds a value.
NOTICE_NEWER = (
    "This memory file was written by a newer Moyena. It is not opened. "
    "Deleting everything is the only thing that can be done with it here."
)
NOTICE_MIGRATION = (
    "The memory file could not be brought up to date. It was left as it was and nothing "
    "is recorded."
)
NOTICE_UNAVAILABLE = (
    "The memory file cannot be used right now. Nothing is recorded. Moyena tries again by herself."
)
NOTICE_STORAGE = "The disk is full or failing. Memory stopped recording."
NOTICE_STALLED = "Memory stopped itself: the writer did not answer."
NOTICE_CRASHED = (
    "Memory stopped itself after a fault. Nothing more is recorded until Moyena starts again."
)
NOTICE_DAMAGED = "The memory file was damaged and has been replaced by an empty one."
NOTICE_CLOCK = (
    "This Mac's clock is more than seven days away from the last time memory was written. "
    "Nothing is removed for being old until the clock is confirmed."
)
NOTICE_FULL = (
    "The memory file has reached its size limit. Activity is no longer recorded. "
    "Your answers and what you told Moyena still are."
)
NOTICE_TRIMMED = (
    "The memory file grew large, so the oldest sittings and stretches in one app were removed."
)
NOTICE_PREFERENCES_UNKNOWN = (
    "What you told Moyena could not be read yet. Until it can, she holds back everything "
    "you may have asked her not to bring up."
)
NOTICE_PREFERENCES_UNSAVED = (
    "Something you told Moyena is in force but could not be saved to the file yet. "
    "She keeps trying."
)
NOTICE_CONSENT = (
    "Memory is turned on in the settings, but you have not agreed to it yet. Nothing is recorded."
)
_FAILURE_NOTICES: Mapping[str, str] = {
    _NEWER: NOTICE_NEWER,
    _MIGRATION: NOTICE_MIGRATION,
    _UNAVAILABLE: NOTICE_UNAVAILABLE,
    _STORAGE: NOTICE_STORAGE,
    _STALLED: NOTICE_STALLED,
    _CRASHED: NOTICE_CRASHED,
}
_NOTE_ORDER: tuple[str, ...] = (NOTICE_DAMAGED, NOTICE_CLOCK, NOTICE_FULL, NOTICE_TRIMMED)

_FORGET = "forget"
_ASK = "ask"
_EXPORT = "export"
_LEGACY = "legacy"


@dataclass(slots=True)
class _Waiting:
    """A callback that waits for the memory thread, and the writer it waits on."""

    kind: str
    writer: wr.Writer | None
    done: OnDone | None = None
    result: OnResult | None = None
    due: float = 0.0
    job: wr.ExportJob | None = None
    everything: bool = False
    epoch: int = 0  # the forget epoch a query was asked in


def _local_offset(wall: Callable[[], float]) -> Callable[[], int]:
    def offset() -> int:
        try:
            return int((time.localtime(wall()).tm_gmtoff or 0) // 60)
        except (OverflowError, OSError, ValueError):
            return 0

    return offset


class MemoryService:
    """The memory port of a running Moyena. See the module's docstring; the
    methods are those of ``contract.MemoryPort`` and the few the app needs
    besides (consent, settings, the Memory window, the older reply counts)."""

    def __init__(
        self,
        folder: Path,
        *,
        settings: MemorySettings,
        post: Callable[[Callable[[], None]], None],
        private_apps: Collection[str] = (),
        wall: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        utc_offset_min: Callable[[], int] | None = None,
        limits: wr.Limits | None = None,
        step: fg.Step | None = None,
    ) -> None:
        self._folder = folder
        self._settings = settings
        self._post = post
        self._wall = wall
        self._monotonic = monotonic
        self._offset = utc_offset_min or _local_offset(wall)
        self._limits = limits
        self._step = step
        self._lock = threading.RLock()
        self._gate = MemoryGate(settings, private_apps)
        self._private = private_keys(private_apps)
        self._listeners: list[Callable[[ForgetScope], None]] = []
        self._writer: wr.Writer | None = None
        self._previous: wr.Writer | None = None
        self._blind: wr.Writer | None = None  # started only to delete a file it may not open
        self._started = False
        self._closed = False
        self._opening = False
        self._consented = False
        self._file = False
        self._failure: str | None = None
        self._notes: set[str] = set()
        self._grant: tuple[OnDone | None, wr.Writer] | None = None
        self._grant_preferences: tuple[StoredPreference, ...] = ()
        self._generation = 1
        self._seq = 0
        self._epoch = 0
        self._ticket = 0
        self._waiting: dict[int, _Waiting] = {}
        self._asks = 0
        self._holds = 0
        self._prefs: dict[PreferenceKey, str] = {}
        self._prefs_view: Mapping[PreferenceKey, str] = MappingProxyType(self._prefs)
        self._prefs_loaded = True
        # Stated, in force, and not yet known to be on disk: the event, and
        # the number it is on its way under (0: waiting to be tried again).
        self._unsaved: dict[PreferenceKey, tuple[PreferenceStated, int]] = {}
        self._on_its_way: dict[int, PreferenceKey] = {}
        self._retry_at = 0.0
        self._retry_in = RETRY_FIRST_S
        self._reopen_at: float | None = None
        self._reopen_in = RETRY_FIRST_S
        self._since_flush = 0
        self._flushed_at: float | None = None
        self._maintained_day: str | None = None
        # Counts and durations, for ``stats``.
        self._submit_longest_s = 0.0
        self._refused = 0
        self._dropped = 0
        self._faults = 0
        self._commits = 0
        self._unit_longest_s = 0.0
        self._high_water = 0

    def __repr__(self) -> str:
        return f"MemoryService(state={self.state.value}, generation={self._generation})"

    # -- What the caller may read ---------------------------------------------------

    @property
    def state(self) -> MemoryState:
        if self._recording():
            return MemoryState.ON
        return MemoryState.PAUSED if self._file else MemoryState.OFF

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def preferences_loaded(self) -> bool:
        return self._prefs_loaded

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return self._prefs_view

    @property
    def keeps_preferences(self) -> bool:
        """True while a preference stated now is kept: memory is on by the
        user's choice, with consent and with Answers on. A file that is
        failing does not make it False: the preference is in force from RAM
        and is written when the file takes it."""
        settings = self._settings
        return (
            not self._closed
            and settings.enabled
            and self._gate.consented
            and settings.allows(Category.ANSWERS)
        )

    @property
    def needs_consent(self) -> bool:
        return (
            self._settings.enabled
            and not self._consented
            and not self._opening
            and self._grant is None
            and self._failure is None
        )

    @property
    def file_path(self) -> Path:
        return self._folder / FILENAME

    @property
    def settings(self) -> MemorySettings:
        return self._settings

    def notices(self) -> tuple[str, ...]:
        with self._lock:
            out: list[str] = []
            if self._settings.enabled and self._failure is not None:
                out.append(_FAILURE_NOTICES[self._failure])
            out.extend(note for note in _NOTE_ORDER if note in self._notes)
            if not self._prefs_loaded and self._failure is not None:
                out.append(NOTICE_PREFERENCES_UNKNOWN)
            if any(seq == 0 for _, seq in self._unsaved.values()):
                out.append(NOTICE_PREFERENCES_UNSAVED)
            if self.needs_consent:
                out.append(NOTICE_CONSENT)
            return tuple(out)

    def stats(self) -> Mapping[str, float]:
        with self._lock:
            writer = self._writer
            commits, unit, high = self._commits, self._unit_longest_s, self._high_water
            dropped = self._dropped
            if writer is not None:
                commits += writer.commits
                unit = max(unit, writer.unit_longest_s)
                high = max(high, writer.lanes.high_water)
                dropped += writer.lanes.observations_dropped
            return {
                "commits": commits,
                "longest_unit_s": unit,
                "queue_high_water": high,
                "dropped": dropped,
                "refused": self._refused + sum(self._gate.rejections.values()),
                "submit_longest_s": self._submit_longest_s,
            }

    # -- Starting, consent, settings ------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started or self._closed:
                return
            self._started = True
            self._file = self._exists()
            if self._settings.enabled:
                self._resume()
            elif self._file or (self._folder / fg.MARKER_NAME).exists():
                # Turned off with the file kept. What is kept is still looked
                # after once at every launch: an app made private since leaves
                # it, a delete that a kill cut short is finished, and what is
                # past its retention is purged. Then the thread stops again.
                # Without a file no thread is started at all.
                writer = self._start_writer()
                writer.lanes.put_control(wr.Maintain(self._today()), always=True)
                self._stop_when_idle(writer)

    def grant_consent(
        self,
        *,
        answers: bool,
        activity: bool,
        apps: bool,
        on_done: OnDone | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            self._started = True
            settings = replace(
                self._settings, enabled=True, answers=answers, activity=activity, apps=apps
            )
            self._settings = self._gate.settings = settings
            if self._failure in (_NEWER, _MIGRATION):
                self._answer(on_done, False)  # a file that may not be opened: delete it first
                return
            self._failure = None  # the user asked again: one more try
            self._reopen_at = None
            old = self._grant
            self._retire_writer()
            writer = self._start_writer(consent=CONSENT_VERSION)
            self._grant = (on_done, writer)
            self._grant_preferences = ()
            writer.lanes.put_control(wr.Consent(CONSENT_VERSION), always=True)
            if old is not None:
                self._answer(old[0], False)  # asked twice: the first is overtaken

    def set_settings(self, settings: MemorySettings) -> None:
        with self._lock:
            old, self._settings = self._settings, settings
            self._gate.settings = settings
            if old == settings or self._closed or not self._started:
                return
            if old.enabled and not settings.enabled:
                self._pause()
                return
            if settings.enabled and not old.enabled:
                if self._failure in (_STORAGE, _STALLED, _CRASHED):
                    self._failure = None  # turned off and on again: one more try
                self._file = self._exists()
                self._resume()
                return
            if settings.enabled:
                for category in Category:
                    if old.allows(category) and not settings.allows(category):
                        self._stop_category(category)
            lowered = any(
                new < before
                for new, before in (
                    (settings.retain_activity_days, old.retain_activity_days),
                    (settings.retain_answers_days, old.retain_answers_days),
                    (settings.retain_summaries_days, old.retain_summaries_days),
                    (settings.retain_history_days, old.retain_history_days),
                )
            )
            writer = self._file_writer() if lowered else self._live_writer()
            if writer is None:
                return
            writer.lanes.put_control(wr.Configure(settings), always=True)
            if lowered:  # a lower limit purges at once
                writer.lanes.put_control(wr.Maintain(self._today()), always=True)
                self._stop_when_idle(writer)

    def confirm_clock(self) -> None:
        """The user says the clock is right: the purge may run again."""
        with self._lock:
            self._notes.discard(NOTICE_CLOCK)
            writer = self._file_writer()
            if writer is not None:
                writer.lanes.put_control(wr.Maintain(self._today(), True), always=True)
                self._stop_when_idle(writer)

    def hold_open(self) -> None:
        with self._lock:
            self._holds += 1
            if self._closed or self._recording() or self._opening:
                return
            writer = self._file_writer()
            if writer is not None:
                writer.lanes.put_control(wr.Hold(), always=True)

    def release(self) -> None:
        with self._lock:
            self._holds = max(0, self._holds - 1)
            writer = self._live_writer()
            if writer is not None:
                self._stop_when_idle(writer)

    # -- Submitting -----------------------------------------------------------------

    def submit(self, event: MemoryEvent) -> None:
        started = time.perf_counter()
        try:
            with self._lock:
                self._submit(event)
        except Exception as error:  # a recorder must never be broken by memory
            self._faults += 1
            log.warning("memory: a submit failed (%s)", type(error).__name__)
        took = time.perf_counter() - started
        self._submit_longest_s = max(self._submit_longest_s, took)

    def _submit(self, event: MemoryEvent) -> None:
        if self._closed:
            return
        admitted = self._gate.admit(event)
        if admitted is None:
            return
        self._seq += 1
        if isinstance(admitted, PreferenceStated):
            self._state(admitted, self._seq)
            return
        writer = self._writer
        if writer is None or not self._recording():
            self._refused += 1
            return
        item = wr.Write(admitted, self._seq, self._generation, self._epoch)
        if isinstance(admitted, PrivateTime):
            # Never refused and never behind a flush: it takes time out. It
            # counts as a forget: what was read before it holds that time.
            self._epoch += 1
            item.epoch = self._epoch
            writer.lanes.put_control(item, always=True)
        elif isinstance(admitted, SittingUpdate | StintFinished):
            if writer.lanes.put_observation(item):
                self._since_flush += 1
        elif writer.lanes.put_control(item) != wr.PUT_OK:
            self._dropped += 1

    def _state(self, event: PreferenceStated, seq: int) -> None:
        """A stated preference: in force now, whatever the file does."""
        key = PreferenceKey(event.subject_kind, event.attribute, event.topic, event.bundle_id)
        self._prefs[key] = event.value
        self._unsaved[key] = (event, 0)
        writer = self._writer if self._recording() else None
        if writer is not None:
            self._send_preference(writer, key, event, seq)

    def _send_preference(
        self, writer: wr.Writer, key: PreferenceKey, event: PreferenceStated, seq: int
    ) -> bool:
        item = wr.Write(event, seq, self._generation, self._epoch)
        if writer.lanes.put_control(item) != wr.PUT_OK:
            return False  # the lane is full or closed: kept here, tried again
        self._unsaved[key] = (event, seq)
        self._on_its_way[seq] = key
        return True

    # -- Forgetting -----------------------------------------------------------------

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            private = False
            if isinstance(scope, ForgetApp):
                bundle_id = canonical_bundle_id(scope.bundle_id)
                if bundle_id is None:
                    self._answer(on_done, True)  # not an app: nothing of it can be stored
                    return
                private = self._gate.is_private(scope.bundle_id)
                scope = ForgetApp(bundle_id)
            self._tell_listeners(scope)
            self._forget_in_ram(scope)
            self._cancel_exports()
            self._seq += 1
            self._epoch += 1
            if isinstance(scope, ForgetEverything):
                self._forget_everything(on_done)
                return
            if private and on_done is None:
                return  # the sweep of private apps has it, or will before anything is read
            if isinstance(scope, ForgetRecord) and scope.table not in fg.RECORD_TABLES:
                self._answer(on_done, False)
                return
            writer = self._file_writer()
            if writer is None:
                self._answer(on_done, not self._file)  # no file: nothing to forget
                return
            issued = int(self._wall())
            order = tombstone = None
            if not private:
                order = fg.order_for(scope, issued, self._offset())
                tombstone = fg.tombstone_for(scope, self._seq, issued)
            ticket = self._wait(_Waiting(_FORGET, writer, done=on_done))
            command = wr.Forget(order, tombstone, ticket, self._seq, issued)
            writer.lanes.put_control(command, always=True)
            if isinstance(scope, ForgetRecentChoices):
                # What is in force follows the file: a preference stated in
                # the range is gone, one stated before it stands again.
                writer.lanes.put_control(wr.Reload(), always=True)
            self._stop_when_idle(writer)

    def _forget_everything(self, on_done: OnDone | None) -> None:
        self._generation += 1
        self._consented = self._gate.consented = False
        self._opening = False
        self._clear_preferences()
        self._since_flush = 0
        grant, self._grant = self._grant, None
        if grant is not None:
            self._answer(grant[0], False)
        writer = self._live_writer()
        if writer is None:
            if not self._folder.is_dir():
                self._file = False
                self._answer(on_done, True)  # nothing was ever kept
                return
            # A file that could not be opened is deleted without opening it.
            writer = self._blind = self._start_writer(open_file=False)
        writer.generation = writer.wiped_generation = self._generation
        writer.lanes.discard_observations()
        ticket = self._wait(_Waiting(_FORGET, writer, done=on_done, everything=True))
        tombstone = fg.Tombstone(self._seq, int(self._wall()), fg.EVERYTHING)
        writer.lanes.put_control(wr.Forget(fg.Order(fg.EVERYTHING), tombstone, ticket), always=True)
        writer.lanes.put_control(wr.Stop(when_idle=True), always=True)
        writer.interrupt()

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        with self._lock:
            if self._closed:
                return
            private = private_keys(bundle_ids)
            if private == self._private:
                return
            added = private - self._private
            self._private = private
            self._gate.set_private_apps(bundle_ids)
            writer = self._live_writer()
            if not added:
                if writer is not None:  # fewer apps are private: the writer's copy follows
                    writer.lanes.put_control(wr.Sweep(private), always=True)
                return
            for bundle_id in sorted(added):
                scope = ForgetApp(bundle_id)
                self._tell_listeners(scope)
                self._forget_in_ram(scope)
            self._cancel_exports()
            self._epoch += 1
            writer = self._file_writer()
            if writer is not None:
                writer.lanes.put_control(wr.Sweep(private), always=True)
                self._stop_when_idle(writer)

    def _tell_listeners(self, scope: ForgetScope) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(scope)
            except Exception as error:
                self._faults += 1
                log.warning("memory: a forget listener failed (%s)", type(error).__name__)

    def _forget_in_ram(self, scope: ForgetScope) -> None:
        """What a forget takes out of the stated preferences held here. A
        day or a range leaves them: what was stated stays in force, only the
        record of when it was said goes. The recent choices take every
        preference stated in their range: those not on disk yet go here, and
        those in the file when the writer names them (``_forgot``)."""
        if isinstance(scope, ForgetEverything):
            return  # cleared with everything else
        if isinstance(scope, ForgetRecentChoices):
            start = int(self._wall()) - max(scope.days, 0) * 86400
            gone = [key for key, held in self._unsaved.items() if held[0].span.from_at >= start]
        elif isinstance(scope, ForgetApp):
            gone = [key for key in self._prefs if key.bundle_id == scope.bundle_id]
        elif isinstance(scope, ForgetCategory) and scope.category is Category.ANSWERS:
            gone = list(self._prefs)
        elif isinstance(scope, ForgetCategory) and scope.category is Category.APPS:
            gone = [key for key in self._prefs if key.bundle_id is not None]
        else:
            return
        for key in gone:
            self._drop_preference(key)

    def _drop_preference(self, key: PreferenceKey) -> None:
        self._prefs.pop(key, None)
        held = self._unsaved.pop(key, None)
        if held is not None:
            self._on_its_way.pop(held[1], None)

    def _clear_preferences(self) -> None:
        self._prefs.clear()
        self._unsaved.clear()
        self._on_its_way.clear()
        self._prefs_loaded = True

    def _stop_category(self, category: Category) -> None:
        """A category was turned off: nothing of it that is still on its way
        may be written. What is stored stays."""
        self._seq += 1
        self._epoch += 1
        writer = self._live_writer()
        if writer is None:
            return
        tombstone = fg.Tombstone(self._seq, int(self._wall()), fg.CATEGORY, category=category)
        writer.lanes.put_control(wr.Forget(None, tombstone, None), always=True)

    # -- The tick -------------------------------------------------------------------

    def tick(self, wall: float, monotonic: float) -> None:
        with self._lock:
            if self._closed or not self._started:
                return
            writer = self._writer
            if (
                writer is not None
                and not writer.idle
                and writer.is_alive()
                and self._monotonic() - writer.progress_at > STALL_S
            ):
                self._give_up(writer)
                writer = None
            if self._asks:
                self._expire_asks()
            if self._unsaved and monotonic >= self._retry_at:
                self._retry_preferences(monotonic)
            if self._reopen_at is not None and self._monotonic() >= self._reopen_at:
                self._reopen(monotonic)
            if writer is None or not self._recording():
                return
            if self._flushed_at is None:
                self._flushed_at = monotonic
            due = monotonic - self._flushed_at >= FLUSH_EVERY_S
            if self._since_flush >= FLUSH_AFTER_EVENTS or (due and self._since_flush):
                self._ask_flush(writer, monotonic)
            elif due:
                self._flushed_at = monotonic
            today = memory_day(int(wall), self._offset())
            if today != self._maintained_day:
                # At launch and when a day closes: summarise it, purge what is old.
                self._maintained_day = today
                writer.lanes.put_control(wr.Maintain(today), always=True)

    def flush(self) -> None:
        with self._lock:
            writer = self._writer
            if self._closed or writer is None or not self._recording():
                return
            if self._since_flush or writer.lanes.observation_count():
                self._ask_flush(writer, None)

    def _ask_flush(self, writer: wr.Writer, monotonic: float | None) -> None:
        self._since_flush = 0
        if monotonic is not None:
            self._flushed_at = monotonic
        writer.lanes.put_control(wr.Flush(), always=True)

    def _give_up(self, writer: wr.Writer) -> None:
        """The writer made no progress for half a minute: memory turns
        itself off for this run and says so."""
        log.warning("memory: the writer stopped answering")
        writer.abandon()
        self._failure = _STALLED
        self._retired(writer)

    def _expire_asks(self) -> None:
        now = self._monotonic()
        late = [
            ticket
            for ticket, waiting in self._waiting.items()
            if waiting.kind == _ASK and now > waiting.due + ASK_GRACE_S
        ]
        for ticket in late:
            self._fail(ticket)

    def _retry_preferences(self, monotonic: float) -> None:
        """What was stated and is not on disk yet is handed over again."""
        waiting = [(key, held[0]) for key, held in self._unsaved.items() if held[1] == 0]
        if not waiting or not self._settings.enabled or not self._consented:
            return
        self._retry_at = monotonic + self._retry_in
        self._retry_in = min(self._retry_in * 2, RETRY_MAX_S)
        if self._failure in (_NEWER, _MIGRATION):
            return
        writer = self._live_writer()
        if writer is None:
            writer = self._start_writer(consent=CONSENT_VERSION)
        for key, event in waiting:
            self._seq += 1
            if not self._send_preference(writer, key, event, self._seq):
                break
        self._stop_when_idle(writer)

    def _try_again_later(self) -> None:
        """The file could not be read, so what the user stated is not known:
        opening it is tried again from the tick, ever more rarely. A file
        that may not be opened at all is not tried."""
        if self._reopen_at is not None or not self._settings.enabled:
            return
        if self._failure in (_NEWER, _MIGRATION) or (
            self._prefs_loaded and self._failure != _UNAVAILABLE
        ):
            return
        self._reopen_at = self._monotonic() + self._reopen_in
        self._reopen_in = min(self._reopen_in * 2, RETRY_MAX_S)

    def _reopen(self, monotonic: float) -> None:
        self._reopen_at = None
        if not self._settings.enabled or self._failure in (None, _NEWER, _MIGRATION):
            return
        if self._live_writer() is None:
            self._file = self._exists()
            self._failure = None
            self._resume()

    # -- Reading and export ---------------------------------------------------------

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        with self._lock:
            if self._closed:
                return
            writer = self._file_writer() if len(self._waiting) < WAITING_MAX else None
            if writer is None:
                self._post_result(on_result, QueryResult(self._generation, ok=False))
                return
            due = self._monotonic() + max(deadline_s, 0.0)
            waiting = _Waiting(_ASK, writer, result=on_result, due=due, epoch=self._epoch)
            ticket = self._wait(waiting)
            ask = wr.Ask(query, self._generation, due, self._today(), ticket)
            if writer.lanes.put_control(ask) != wr.PUT_OK:
                self._fail(ticket)
                return
            self._stop_when_idle(writer)

    def export(self, path: Path, on_done: OnDone) -> None:
        with self._lock:
            if self._closed:
                return
            writer = self._file_writer() if len(self._waiting) < WAITING_MAX else None
            if writer is None:
                self._answer(on_done, False)
                return
            job = wr.ExportJob(path, 0)
            job.ticket = self._wait(_Waiting(_EXPORT, writer, done=on_done, job=job))
            if writer.lanes.put_control(job) != wr.PUT_OK:
                self._fail(job.ticket)
                return
            self._stop_when_idle(writer)

    def cancel_export(self) -> None:
        with self._lock:
            self._cancel_exports()

    def _cancel_exports(self) -> None:
        """Any forget cancels an export: it must not carry out what is being
        deleted."""
        for waiting in self._waiting.values():
            if waiting.job is not None:
                waiting.job.cancelled = True

    def import_legacy_counts(self, rows: Sequence[tuple[str, str, int]], on_done: OnDone) -> None:
        with self._lock:
            if self._closed:
                return
            kept = tuple(
                (topic, outcome, count)
                for topic, outcome, count in list(rows)[:LEGACY_ROWS_MAX]
                if topic in vocab.TOPICS
                and outcome in _LEGACY_OUTCOMES
                and type(count) is int
                and 0 <= count < _COUNT_MAX
            )
            agreed = self._consented or self._grant is not None
            writer = self._live_writer()
            if writer is None or not agreed or not self._settings.allows(Category.ANSWERS):
                self._answer(on_done, False)
                return
            ticket = self._wait(_Waiting(_LEGACY, writer, done=on_done))
            self._seq += 1
            writer.lanes.put_control(wr.Legacy(kept, ticket, self._seq), always=True)

    def import_export(self, path: Path, on_done: OnDone) -> None:
        """Build the memory file from an export. For the round-trip test: the
        folder must hold no memory file, and memory must not be running."""
        with self._lock:
            if self._closed or self._writer is not None or self._exists():
                self._answer(on_done, False)
                return
            thread = threading.Thread(
                target=self._import_export, args=(path, on_done), name=wr.THREAD_NAME, daemon=True
            )
            thread.start()

    def _import_export(self, path: Path, on_done: OnDone) -> None:
        ok = False
        try:
            from moyena.memory import export as exporting  # noqa: PLC0415 (brings in sqlite3)

            exporting.import_export(path, self._folder)
            ok = True
        except Exception as error:
            log.warning("memory: an import failed (%s)", type(error).__name__)
        with contextlib.suppress(Exception):
            self._post(lambda: self._imported(ok, on_done))

    def _imported(self, ok: bool, on_done: OnDone) -> None:
        with self._lock:
            if self._closed:
                return
            self._file = self._exists()
            if ok and self._started and self._settings.enabled and self._writer is None:
                self._resume()
        self._call(on_done, ok)

    # -- Closing --------------------------------------------------------------------

    def close(self, timeout_s: float = 2.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._waiting.clear()
            self._asks = 0
            writer, previous = self._writer, self._previous
            self._writer = self._previous = None
        # Not under the lock: a report of the writer may be waiting for it.
        if writer is not None and writer.is_alive():
            writer.lanes.put_control(wr.Stop(), always=True)
            writer.interrupt()
            writer.join(max(timeout_s, 0.0))
            if writer.is_alive():
                log.warning("memory: the writer did not stop in time")
                writer.abandon()
        if previous is not None and previous.is_alive():
            previous.abandon()
        if writer is not None:
            with self._lock:
                self._keep_counts(writer)

    # -- The writer -----------------------------------------------------------------

    def _exists(self) -> bool:
        try:
            return self.file_path.exists()
        except OSError:
            return False

    def _today(self) -> str:
        return memory_day(int(self._wall()), self._offset())

    def _recording(self) -> bool:
        return (
            self._consented
            and self._settings.enabled
            and self._failure is None
            and self._writer is not None
        )

    def _live_writer(self) -> wr.Writer | None:
        """The writer, if it can still be handed a command."""
        writer = self._writer
        if writer is None or writer.abandoned or writer.lanes.closed or not writer.is_alive():
            return None
        return writer

    def _file_writer(self) -> wr.Writer | None:
        """A writer for something that needs the file: the one that runs, or
        one started for it. None when there is no file to need."""
        writer = self._live_writer()
        if writer is not None:
            return writer
        if self._writer is None and not self._recording():
            self._file = self._exists()
        if not self._file and not (self._folder / fg.MARKER_NAME).exists():
            return None
        return self._start_writer()

    def _start_writer(self, *, consent: int = 0, open_file: bool = True) -> wr.Writer:
        old = self._writer
        if old is not None:
            self._keep_counts(old)
            if old.is_alive():
                self._previous = old
        after = self._previous if self._previous is not None and self._previous.is_alive() else None
        writer = wr.Writer(
            self._folder,
            settings=self._settings,
            private=self._private,
            consent=consent or (CONSENT_VERSION if self._consented else 0),
            report=self._report,
            wall=self._wall,
            monotonic=self._monotonic,
            after=after,
            open_file=open_file,
            limits=self._limits,
            step=self._step,
        )
        writer.generation = writer.wiped_generation = self._generation
        self._writer = writer
        writer.start()
        return writer

    def _retire_writer(self) -> None:
        """Let the writer finish what it holds and stop; a new one follows it."""
        writer = self._live_writer()
        if writer is not None:
            writer.lanes.put_control(wr.Stop(when_idle=True), always=True)

    def _stop_when_idle(self, writer: wr.Writer) -> None:
        """Memory is not recording and nobody holds the file open: the
        thread that was started for one job stops when the job is done."""
        if self._holds or self._opening or self._grant is not None or self._recording():
            return
        writer.lanes.put_control(wr.Stop(when_idle=True), always=True)

    def _keep_counts(self, writer: wr.Writer) -> None:
        if writer.counted:
            return
        writer.counted = True
        self._commits += writer.commits
        self._unit_longest_s = max(self._unit_longest_s, writer.unit_longest_s)
        self._high_water = max(self._high_water, writer.lanes.high_water)
        self._dropped += writer.lanes.observations_dropped

    def _resume(self) -> None:
        """Memory is turned on: open the file if there is one. Whether it
        holds the user's agreement is known when it has been opened."""
        if not self._file:
            self._prefs_loaded = True  # nothing was ever stated to a file that is not there
            if (self._folder / fg.MARKER_NAME).exists():
                # A delete of everything that a kill cut short after the file
                # itself was gone: the memory thread finishes it, then stops.
                self._stop_when_idle(self._start_writer())
            return
        self._prefs_loaded = False
        self._opening = True
        self._retire_writer()
        self._start_writer()

    def _pause(self) -> None:
        """Memory is turned off and the file kept: nothing more is recorded,
        and what was on its way is thrown away."""
        self._generation += 1
        self._epoch += 1
        self._consented = self._gate.consented = False
        self._opening = False
        self._reopen_at = None
        self._clear_preferences()
        self._since_flush = 0
        grant, self._grant = self._grant, None
        if grant is not None:
            self._answer(grant[0], False)
        # No thread runs when the file could not be opened: one is started, so
        # that the agreement ends all the same (``Writer._withdraw``).
        writer = self._file_writer()
        if writer is None:
            return
        writer.generation = writer.wiped_generation = self._generation
        writer.lanes.discard_observations()
        writer.lanes.put_control(wr.Configure(self._settings), always=True)
        self._stop_when_idle(writer)

    # -- What comes back from the memory thread ---------------------------------------

    def _report(self, writer: wr.Writer, report: wr.Report) -> None:
        """Called on the memory thread: hands the report to the caller's."""
        self._post(lambda: self._on_report(writer, report))

    def _on_report(self, writer: wr.Writer, report: wr.Report) -> None:  # noqa: PLR0912
        with self._lock:
            if self._closed:
                return
            if isinstance(report, wr.Opened):
                self._opened(writer, report)
            elif isinstance(report, wr.Forgot):
                self._forgot(report)
            elif isinstance(report, wr.Answered):
                waiting = self._take(report.ticket)
                if waiting is not None and waiting.result is not None:
                    result = report.result
                    if result.generation != self._generation or waiting.epoch != self._epoch:
                        # Read before a forget, of whatever scope: it may hold
                        # what was forgotten, so none of it is passed on.
                        result = QueryResult(self._generation, ok=False)
                    self._post_result(waiting.result, result)
            elif isinstance(report, wr.Exported | wr.Imported):
                waiting = self._take(report.ticket)
                if waiting is not None:
                    self._answer(waiting.done, report.ok)
            elif isinstance(report, wr.Saved):
                self._saved(report)
            elif isinstance(report, wr.Consented):
                self._consent_stored(writer, report.ok)
            elif isinstance(report, wr.Loaded):
                if writer is self._writer and self._recording():
                    self._load(report.preferences)
            elif isinstance(report, wr.Trouble):
                self._trouble(writer, report.kind)
            else:
                self._stopped(writer, report)

    def _opened(self, writer: wr.Writer, report: wr.Opened) -> None:
        if writer is not self._writer:
            return
        self._opening = False
        self._file = report.file
        if writer is self._blind:
            return  # it only deletes: what the file holds was not looked at
        if report.replaced_damaged:
            self._notes.add(NOTICE_DAMAGED)
        if report.failure is not None:
            self._failure = report.failure
            self._try_again_later()
            return  # the writer stops by itself; ``_stopped`` answers who waits
        if self._failure in _OPEN_FAILURES:
            self._failure = None
        self._reopen_in = RETRY_FIRST_S
        if self._grant is not None and self._grant[1] is writer:
            self._grant_preferences = report.preferences or ()
            return  # the agreement is being written: ``_consent_stored`` follows
        if not self._settings.enabled:
            return  # opened for the Memory window or a delete: nothing is loaded
        if report.consent_version >= CONSENT_VERSION and report.preferences is not None:
            self._consented = self._gate.consented = True
            self._load(report.preferences)
        else:
            # A file without the user's agreement: nothing in it is in force.
            self._consented = self._gate.consented = False
            self._prefs_loaded = True
            self._stop_when_idle(writer)

    def _load(self, preferences: Sequence[StoredPreference]) -> None:
        """The file's stated preferences into RAM. What was stated since and
        is not on disk yet stays on top."""
        self._prefs.clear()
        for stored in preferences:
            self._prefs[stored.key] = stored.value
        for key, held in self._unsaved.items():
            self._prefs[key] = held[0].value
        self._prefs_loaded = True

    def _consent_stored(self, writer: wr.Writer, ok: bool) -> None:
        grant = self._grant
        if grant is None or grant[1] is not writer:
            return
        self._grant = None
        if ok and self._settings.enabled:
            self._file = True
            self._consented = self._gate.consented = True
            self._load(self._grant_preferences)
        self._grant_preferences = ()
        self._answer(grant[0], ok and self._settings.enabled)
        if not self._recording():
            self._stop_when_idle(writer)

    def _forgot(self, report: wr.Forgot) -> None:
        waiting = self._take(report.ticket)
        for key in report.preferences:
            self._drop_preference(key)
        if report.app is not None:  # a record of the app table: as ``ForgetApp``
            self._forget_in_ram(ForgetApp(report.app))
        if waiting is None:
            return
        if waiting.writer is self._writer or self._writer is None:
            self._file = report.file
        if waiting.everything and report.ok:
            self._notes.clear()
            self._gate.full = False
            if self._failure in _OPEN_FAILURES:
                self._failure = None
        self._answer(waiting.done, report.ok)

    def _saved(self, report: wr.Saved) -> None:
        for seq in report.seqs:
            key = self._on_its_way.pop(seq, None)
            held = None if key is None else self._unsaved.get(key)
            if key is None or held is None or held[1] != seq:
                continue  # stated again since, or forgotten
            if report.ok:
                del self._unsaved[key]
                self._retry_in = RETRY_FIRST_S
            else:
                self._unsaved[key] = (held[0], 0)
                self._retry_at = self._monotonic() + self._retry_in

    def _trouble(self, writer: wr.Writer, kind: str) -> None:
        if kind == wr.STORAGE:
            if writer is self._writer and self._failure is None:
                self._failure = _STORAGE
        elif kind == wr.CLOCK:
            self._notes.add(NOTICE_CLOCK)
        elif kind == wr.SIZE_FULL:
            self._gate.full = True
            self._notes.add(NOTICE_FULL)
        elif kind == wr.SIZE_OK:
            self._gate.full = False
            self._notes.discard(NOTICE_FULL)
        elif kind == wr.SIZE_TRIMMED:
            self._notes.add(NOTICE_TRIMMED)

    def _stopped(self, writer: wr.Writer, report: wr.Stopped) -> None:
        if writer is self._previous:
            self._previous = None
        if writer is not self._writer:
            self._orphaned(writer)
            return
        self._file = report.file
        was_recording = self._recording()
        if report.crashed and self._failure is None:
            self._failure = _CRASHED
        elif was_recording:
            self._failure = _CRASHED  # it stopped without being asked to
        self._retired(writer)

    def _retired(self, writer: wr.Writer) -> None:
        """The writer is gone: whoever waited on it is told, and what was on
        its way to the file is kept to be tried again."""
        self._keep_counts(writer)
        if writer is self._writer:
            self._writer = None
            self._opening = False
            self._since_flush = 0
            self._on_its_way.clear()
            for key, held in self._unsaved.items():
                self._unsaved[key] = (held[0], 0)
            self._retry_at = self._monotonic() + self._retry_in
            self._try_again_later()
        if writer is self._blind:
            self._blind = None
        self._orphaned(writer)

    def _orphaned(self, writer: wr.Writer) -> None:
        grant = self._grant
        if grant is not None and grant[1] is writer:
            self._grant = None
            self._answer(grant[0], False)
        for ticket in [t for t, waiting in self._waiting.items() if waiting.writer is writer]:
            self._fail(ticket)

    # -- Callbacks ------------------------------------------------------------------

    def _wait(self, waiting: _Waiting) -> int:
        self._ticket += 1
        self._waiting[self._ticket] = waiting
        if waiting.kind == _ASK:
            self._asks += 1
        return self._ticket

    def _take(self, ticket: int) -> _Waiting | None:
        waiting = self._waiting.pop(ticket, None)
        if waiting is not None and waiting.kind == _ASK:
            self._asks -= 1
        return waiting

    def _fail(self, ticket: int) -> None:
        waiting = self._take(ticket)
        if waiting is None:
            return
        if waiting.result is not None:
            self._post_result(waiting.result, QueryResult(self._generation, ok=False))
        else:
            self._answer(waiting.done, False)

    def _answer(self, on_done: OnDone | None, ok: bool) -> None:
        if on_done is not None:
            self._post(lambda: self._call(on_done, ok))

    def _post_result(self, on_result: OnResult, result: QueryResult) -> None:
        """Hand a result to the caller's thread. A forget that is issued
        while it waits there voids it too."""
        epoch = self._epoch

        def deliver() -> None:
            current = result
            if result.ok and (epoch != self._epoch or result.generation != self._generation):
                current = QueryResult(self._generation, ok=False)
            self._call(on_result, current)

        self._post(deliver)

    def _call(self, callback: Callable[..., None], value: object) -> None:
        """On the caller's thread: never after ``close`` returned, and a
        callback that raises breaks nothing."""
        if self._closed:
            return
        try:
            callback(value)
        except Exception as error:
            self._faults += 1
            log.warning("memory: a callback failed (%s)", type(error).__name__)
