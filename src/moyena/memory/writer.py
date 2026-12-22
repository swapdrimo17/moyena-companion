"""The memory thread: the only code that holds the connection.

The caller's thread puts small commands on two bounded lanes and never
waits. The control lane carries what must not wait (forgets, close, stated
preferences, answers, queries); the observation lane carries sittings and
stints, which are written only when a flush is asked for. The writer blocks
on the lanes and has no timer of its own.

It works in units of about 30 ms (one grouped commit, one batch of
observations, one purge chunk, one export slice, one vacuum step) and looks
at the control lane between units, so a forget or a preference never waits
behind an export or a purge.

Every event is checked against the forget rules inside the transaction that
writes it. A delete is named in the marker file before it starts and taken
out after it commits; only then is it reported as done.

Logs hold counts, durations and fixed words. Never an app, a value or a row.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections import deque
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from moyena.memory import forgetting as fg
from moyena.memory.contract import (
    AppUsageQuery,
    CountsQuery,
    DaySummaryQuery,
    HourDelta,
    MemoryEvent,
    MemoryQuery,
    MemorySettings,
    PreferenceKey,
    PreferencesQuery,
    PreferenceStated,
    QueryResult,
    RecentAnswersQuery,
    SettingChanged,
    SittingUpdate,
    StintFinished,
    TablePageQuery,
)
from moyena.memory.export import Exporter, forget_note, remove_stale

if TYPE_CHECKING:
    from types import ModuleType

    from moyena.memory.store import Deleted, Store, StoredPreference

log = logging.getLogger(__name__)

THREAD_NAME = "moyena-memory"
CONTROL_CAP = 64
OBSERVATION_CAP = 512
BATCH = 64  # observations per transaction: one unit of work
MERGE_WITHIN_S = 1
CLOSE_BUDGET_S = 1.5  # of the two seconds a quit may take
PAGE_ROWS_MAX = 999  # the most rows one answer carries (the store reads one more)
JOIN_PREVIOUS_S = 5.0

PUT_OK = 0
PUT_FULL = 1
PUT_CLOSED = 2

# Why the file could not be opened, and what the writer may tell the service.
NEWER = "newer"
MIGRATION = "migration"
UNAVAILABLE = "unavailable"
STORAGE = "storage"
CLOCK = "clock"
SIZE_TRIMMED = "size_trimmed"
SIZE_FULL = "size_full"
SIZE_OK = "size_ok"


# -- Commands: what the service puts on the control lane -----------------------------


@dataclass(slots=True)
class Write:
    """An event on its way: with the generation it was submitted in, its
    number among all submits and forgets, and the forget epoch (events on
    either side of a forget are never merged)."""

    event: MemoryEvent = field(repr=False)  # it may name an app: never in a repr
    seq: int
    generation: int
    epoch: int


@dataclass(slots=True)
class Forget:
    """A delete. ``order`` None: only what is still on its way is dropped
    (a category was turned off; what is stored stays)."""

    order: fg.Order | None
    tombstone: fg.Tombstone | None
    ticket: int | None
    seq: int = 0  # where it stands among the submits, and when it was issued:
    issued_at: int = 0  # for the rule of a delete only the file can name


@dataclass(slots=True)
class Sweep:
    """The private list as it stands now."""

    private: frozenset[str] = field(repr=False)


@dataclass(slots=True)
class Ask:
    query: MemoryQuery
    generation: int
    deadline: float  # on the monotonic clock
    today: str
    ticket: int


@dataclass(slots=True)
class Flush:
    pass


@dataclass(slots=True)
class Maintain:
    """Summarise the closed days and purge what is past its retention."""

    today: str
    clock_confirmed: bool = False


@dataclass(slots=True)
class Configure:
    settings: MemorySettings


@dataclass(slots=True)
class Consent:
    version: int


@dataclass(slots=True)
class Legacy:
    """The older reply counts, to be brought in once. ``seq`` orders the
    request among the forgets."""

    rows: tuple[tuple[str, str, int], ...]
    ticket: int
    seq: int = 0


@dataclass(slots=True)
class ExportJob:
    """Shared with the service, which cancels it the moment a forget is asked."""

    path: Path
    ticket: int
    cancelled: bool = False


@dataclass(slots=True)
class Reload:
    """Read the stated preferences again."""


@dataclass(slots=True)
class Hold:
    """Stay open (the Memory window is)."""


@dataclass(slots=True)
class Stop:
    """``when_idle``: finish what is queued, then stop. Otherwise: close now."""

    when_idle: bool = False


Command = (
    Write
    | Forget
    | Sweep
    | Ask
    | Flush
    | Maintain
    | Configure
    | Consent
    | Legacy
    | ExportJob
    | Reload
    | Hold
    | Stop
)

# -- Reports: what the writer tells the service ---------------------------------------


@dataclass(frozen=True, slots=True)
class Opened:
    """The file was opened, or not. ``preferences`` None: a file is there
    but could not be read, so what the user stated is not known."""

    failure: str | None
    file: bool
    consent_version: int
    preferences: tuple[StoredPreference, ...] | None = field(repr=False)
    legacy_imported: bool
    replaced_damaged: bool


@dataclass(frozen=True, slots=True)
class Forgot:
    ticket: int
    ok: bool
    preferences: tuple[PreferenceKey, ...] = field(default=(), repr=False)
    file: bool = True
    app: str | None = field(default=None, repr=False)  # the app a record of ``app`` was


@dataclass(frozen=True, slots=True)
class Answered:
    ticket: int
    result: QueryResult


@dataclass(frozen=True, slots=True)
class Saved:
    """Stated preferences, by their numbers: on disk, or not."""

    seqs: tuple[int, ...]
    ok: bool


@dataclass(frozen=True, slots=True)
class Consented:
    version: int
    ok: bool


@dataclass(frozen=True, slots=True)
class Exported:
    ticket: int
    ok: bool


@dataclass(frozen=True, slots=True)
class Imported:
    ticket: int
    ok: bool


@dataclass(frozen=True, slots=True)
class Loaded:
    preferences: tuple[StoredPreference, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Trouble:
    kind: str  # one of the fixed words above


@dataclass(frozen=True, slots=True)
class Stopped:
    file: bool
    crashed: bool = False


Report = (
    Opened
    | Forgot
    | Answered
    | Saved
    | Consented
    | Exported
    | Imported
    | Loaded
    | Trouble
    | Stopped
)


# -- The lanes ---------------------------------------------------------------------


@dataclass(slots=True)
class Batch:
    sittings: list[Write] = field(default_factory=list)
    totals: list[tuple[fg.AppTotals, int, int]] = field(default_factory=list)  # seq, generation
    stints: list[Write] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.sittings) + len(self.totals) + len(self.stints)


def _merge_hours(old: tuple[HourDelta, ...], new: tuple[HourDelta, ...]) -> tuple[HourDelta, ...]:
    merged: dict[tuple[str, int], HourDelta] = {}
    for delta in (*old, *new):
        key = (delta.day, delta.hour)
        held = merged.get(key)
        if held is None:
            merged[key] = delta
        else:
            merged[key] = replace(
                held,
                active_s=held.active_s + delta.active_s,
                observed_s=held.observed_s + delta.observed_s,
            )
    return tuple(merged.values())


def _same_setting(a: SettingChanged, b: SettingChanged) -> bool:
    return (
        a.setting == b.setting
        and a.topic == b.topic
        and a.bundle_id == b.bundle_id
        and 0 <= b.span.from_at - a.span.from_at <= MERGE_WITHIN_S
    )


class Lanes:
    """The two bounded queues between the caller's thread and the writer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._control: deque[Command] = deque()
        self._capped = 0  # commands in the control lane that count against its cap
        self._flush_waits = False  # a flush is queued: a second one would add nothing
        self._stints: deque[Write] = deque()
        self._sittings: dict[tuple[int, int, int], Write] = {}
        self._totals: dict[tuple[str, int | None, int, int], tuple[fg.AppTotals, int, int]] = {}
        self._closed = False
        self.stint_rows_dropped = 0  # a stint kept only its totals: the lane was full
        self.observations_dropped = 0  # nothing could be kept
        self.control_refused = 0
        self.settings_merged = 0
        self.high_water = 0  # the most that ever waited in both lanes together

    @property
    def closed(self) -> bool:
        return self._closed

    def put_control(self, command: Command, *, always: bool = False) -> int:
        """Queue a command. ``always`` (forget, close and the service's own
        bookkeeping) ignores the cap of 64."""
        with self._ready:
            if self._closed:
                return PUT_CLOSED
            if not always:
                if isinstance(command, Write) and self._merged(command):
                    return PUT_OK
                if self._capped >= CONTROL_CAP:
                    self.control_refused += 1
                    return PUT_FULL
                self._capped += 1
            elif isinstance(command, Flush):
                if self._flush_waits:
                    return PUT_OK  # so a writer that is stuck is not sent one a tick
                self._flush_waits = True
            self._control.append(command)
            self._note_depth()
            self._ready.notify()
            return PUT_OK

    def _merged(self, command: Write) -> bool:
        """Repeated changes to one setting within a second become one."""
        new = command.event
        if not isinstance(new, SettingChanged):
            return False
        for queued in self._control:
            if not isinstance(queued, Write) or queued.epoch != command.epoch:
                continue
            old = queued.event
            if isinstance(old, SettingChanged) and _same_setting(old, new):
                queued.event = replace(old, new_value=new.new_value, source=new.source)
                self.settings_merged += 1
                return True
        return False

    def put_observation(self, item: Write) -> bool:
        """Queue a sitting or a stint. The lane never grows past its cap:
        updates of one sitting become one, and when it is full the oldest
        stints give up their rows and keep their totals."""
        event = item.event
        with self._lock:
            if self._closed:
                return False
            if isinstance(event, SittingUpdate):
                key = (event.key, item.epoch, item.generation)
                held = self._sittings.get(key)
                if held is not None:
                    earlier = held.event
                    assert isinstance(earlier, SittingUpdate)
                    held.event = replace(event, hours=_merge_hours(earlier.hours, event.hours))
                    held.seq = item.seq
                    return True
                if not self._room():
                    return False
                self._sittings[key] = item
                self._note_depth()
                return True
            if not self._room():
                assert isinstance(event, StintFinished)
                return self._fold(item)
            self._stints.append(item)
            self._note_depth()
            return True

    def _note_depth(self) -> None:
        depth = len(self._control) + self._count()
        self.high_water = max(self.high_water, depth)

    def _count(self) -> int:
        return len(self._stints) + len(self._sittings) + len(self._totals)

    def _room(self) -> bool:
        while self._count() >= OBSERVATION_CAP and self._stints:
            self._fold(self._stints.popleft())
        if self._count() >= OBSERVATION_CAP:
            self.observations_dropped += 1
            return False
        return True

    def _fold(self, item: Write) -> bool:
        stint = item.event
        assert isinstance(stint, StintFinished)
        key = (stint.bundle_id, stint.sitting_key, item.epoch, item.generation)
        held = self._totals.get(key)
        if held is None:
            if self._count() >= OBSERVATION_CAP:
                return False
            self._totals[key] = (fg.totals_of(stint), item.seq, item.generation)
        else:
            held[0].add(stint)
            self._totals[key] = (held[0], max(held[1], item.seq), held[2])
        self.stint_rows_dropped += 1
        return True

    def take_control(self, block: bool) -> list[Command]:
        """Every queued command, in order. With ``block``, waits for one."""
        with self._ready:
            while block and not self._control and not self._closed:
                self._ready.wait()
            commands = list(self._control)
            self._control.clear()
            self._capped = 0
            self._flush_waits = False
            return commands

    def has_control(self) -> bool:
        with self._lock:
            return bool(self._control)

    def take_observations(self, limit: int) -> Batch:
        """The next batch: every sitting and folded total, and stints up to
        ``limit`` in all. Sittings come first so their stints find them."""
        with self._lock:
            batch = Batch(list(self._sittings.values()), list(self._totals.values()))
            self._sittings.clear()
            self._totals.clear()
            while self._stints and len(batch) < max(limit, len(batch) - len(batch.stints) + 1):
                batch.stints.append(self._stints.popleft())
            return batch

    def observation_count(self) -> int:
        with self._lock:
            return self._count()

    def discard_observations(self) -> int:
        with self._lock:
            dropped = self._count()
            self._stints.clear()
            self._sittings.clear()
            self._totals.clear()
            return dropped

    def close_if_idle(self) -> bool:
        """Close unless a command is waiting. After this every put is refused."""
        with self._ready:
            if self._control:
                return False
            self._closed = True
            return True

    def close(self) -> list[Command]:
        """Close and hand back what was never taken."""
        with self._ready:
            self._closed = True
            left = list(self._control)
            self._control.clear()
            self._ready.notify_all()
            return left


def _asked_for(query: MemoryQuery) -> int:
    """How many rows a query may return. One more is read, to know whether
    the answer is complete."""
    if isinstance(query, AppUsageQuery | RecentAnswersQuery | TablePageQuery):
        return min(max(query.limit, 1), PAGE_ROWS_MAX)
    return PAGE_ROWS_MAX


# -- The writer --------------------------------------------------------------------


class _StaleError(Exception):
    """The generation moved while a batch was being written."""


@dataclass(frozen=True, slots=True)
class Limits:
    soft_bytes: int
    hard_bytes: int


class Writer(threading.Thread):
    """Owns the connection. Started by the service; stopped by ``Stop``, by
    ``abandon`` or by a fault it cannot work past."""

    def __init__(
        self,
        folder: Path,
        *,
        settings: MemorySettings,
        private: Collection[str],
        consent: int,
        report: Callable[[Writer, Report], None],
        wall: Callable[[], float],
        monotonic: Callable[[], float],
        after: Writer | None = None,
        open_file: bool = True,
        limits: Limits | None = None,
        step: fg.Step | None = None,
    ) -> None:
        super().__init__(name=THREAD_NAME, daemon=True)
        self.lanes = Lanes()
        self.generation = 0  # set by the service; what is older is thrown away
        self.wiped_generation = 0  # control writes older than this were deleted with everything
        self.idle = False
        self.progress_at = monotonic()
        self.abandoned = False
        self.unit_longest_s = 0.0
        self.counted = False  # the service has taken this writer's counts
        self._commits_before = 0  # of files this writer has closed since
        self._folder = folder
        self._settings = settings
        self._consent = consent
        self._report_to = report
        self._wall = wall
        self._monotonic = monotonic
        self._after = after
        self._open_file = open_file
        self._limits = limits
        self._hook = step
        self._rules = fg.Rules(private)
        self._marker = fg.Marker(folder)
        self._module: ModuleType | None = None
        self._store: Store | None = None
        self._jobs: deque[Iterator[None]] = deque()
        self._held: Batch | None = None
        self._flushing = False
        self._maintaining = False
        self._export: tuple[Exporter, ExportJob] | None = None
        self._stop_when_idle = False
        self._closing = False
        self._broken = False
        self._clock_suspect = False
        self._full = False

    # -- From other threads ---------------------------------------------------------

    def interrupt(self) -> None:
        """Stop the statement that is running: for close and delete-everything."""
        store = self._store
        if store is not None:
            store.interrupt()

    @property
    def commits(self) -> int:
        """Write transactions that reached the disk. A count, for the budget."""
        store = self._store
        return self._commits_before + (store.commits if store is not None else 0)

    def _close_store(self) -> None:
        store = self._store
        if store is not None:
            self._commits_before += store.commits
            self._store = None
            store.close()

    def abandon(self) -> None:
        """The service has given up on this thread. It stops at its next
        look, without writing anything more."""
        self.abandoned = True
        self.interrupt()
        self.lanes.close()

    # -- The thread -----------------------------------------------------------------

    def run(self) -> None:
        crashed = False
        try:
            if self._after is not None:
                self._after.join(JOIN_PREVIOUS_S)
                self._after = None
            from moyena.memory import store as module  # noqa: PLC0415 (brings in sqlite3)

            self._module = module
            self._open_phase()
            self._loop()
        except BaseException as error:  # the app must not notice more than a notice
            crashed = True
            log.warning("memory: the writer stopped (%s)", type(error).__name__)
        finally:
            self._shutdown(crashed)

    def _step(self, name: str) -> None:
        if self._hook is not None:
            self._hook(name)

    def _report(self, report: Report) -> None:
        with contextlib.suppress(Exception):
            self._report_to(self, report)

    def _now(self) -> int:
        return int(self._wall())

    def _may_create(self) -> bool:
        return self._settings.enabled and self._consent > 0

    def _file_exists(self) -> bool:
        return self._module is not None and bool(self._module.exists(self._folder))

    def _loop(self) -> None:
        while not (self._closing or self._broken or self.abandoned):
            if self._stop_when_idle and not self._jobs and self.lanes.close_if_idle():
                break
            block = not self._jobs
            self.idle = block
            commands = self.lanes.take_control(block)
            self.idle = False
            started = self.progress_at = self._monotonic()
            if commands:
                self._handle(commands)
            elif self._jobs:
                self._unit()
            self.unit_longest_s = max(self.unit_longest_s, self._monotonic() - started)

    def _shutdown(self, crashed: bool) -> None:
        self.idle = False
        left = self.lanes.close()
        store = self._store
        try:
            if store is not None and not (crashed or self.abandoned or self._broken):
                self._drain(left)
        except BaseException as error:
            crashed = True
            log.warning("memory: the last flush failed (%s)", type(error).__name__)
        for command in left:
            # Turned off, and this thread ended before it took the news.
            if isinstance(command, Configure) and not command.settings.enabled:
                self._settings = command.settings
                self._withdraw()
        self._cancel_export()
        self._close_store()
        file = False
        with contextlib.suppress(Exception):
            file = self._file_exists()
        self.idle = True
        self._report(Stopped(file, crashed))

    def _drain(self, left: list[Command]) -> None:
        """Closing: what is still queued is written, within the time a quit
        may take. A forget that is still queued is carried out first."""
        until = self._monotonic() + CLOSE_BUDGET_S
        if left:
            self._handle(left)
        self._jobs.clear()
        while self._monotonic() < until and not self._broken:
            batch = self._held or self.lanes.take_observations(BATCH)
            if not batch:
                break
            self._held = batch
            if not self._write_batch(batch) and not self._write_batch(batch):
                break  # interrupted twice, or the disk fails: what is left is lost

    # -- Opening --------------------------------------------------------------------

    def _open_phase(self) -> None:
        assert self._module is not None
        pending: tuple[fg.Order, ...] = ()
        if self._folder.is_dir():
            pending = self._marker.pending()
            remove_stale(self._folder)  # the partial export of a run that was killed
        if any(order.kind == fg.EVERYTHING for order in pending):
            # A delete of everything that a kill cut short: finish it first.
            self._destroy()
            pending = ()
        failure = None
        if self._open_file and (self._file_exists() or self._may_create()):
            failure = self._open_store()
        if self._store is not None:
            for order in pending:
                self._carry_out(order)
            self._sweep()
        self._end_noted_agreement()
        self._withdraw()
        self._report(self._opened(failure))
        if failure is not None:
            self._broken = True

    def _open_store(self) -> str | None:
        """Open the file. Returns why not, as a fixed word."""
        module = self._module
        assert module is not None
        started = self._monotonic()
        try:
            self._store = module.Store.open(
                self._folder, now=self._now(), monotonic=self._monotonic
            )
        except module.NewerSchemaError:
            return NEWER
        except module.MigrationError:
            return MIGRATION
        except Exception as error:
            log.warning("memory: the file could not be opened (%s)", type(error).__name__)
            return UNAVAILABLE
        store = self._store
        assert store is not None
        try:
            self._clock_suspect = not store.clock_ok(self._now())
            self._check_size()
        except Exception as error:
            return self._close_after(error)
        log.debug("memory: opened in %.1f ms", (self._monotonic() - started) * 1000)
        return None

    def _close_after(self, error: BaseException) -> str:
        log.warning("memory: the file could not be read (%s)", type(error).__name__)
        self._close_store()
        return UNAVAILABLE

    def _opened(self, failure: str | None) -> Opened:
        store = self._store
        file = self._file_exists()
        if store is None:
            return Opened(failure, file, 0, None if file else (), False, False)
        try:
            return Opened(
                failure,
                True,
                store.consent_version(),
                tuple(store.stated_preferences()),
                store.legacy_imported(),
                store.replaced_damaged,
            )
        except Exception as error:
            return Opened(self._close_after(error), True, 0, None, False, False)

    # -- Commands -------------------------------------------------------------------

    def _handle(self, commands: list[Command]) -> None:
        group: list[Write] = []
        for command in commands:
            if isinstance(command, Write):
                group.append(command)  # consecutive writes share one commit
                continue
            if group:
                self._write_group(group)
                group = []
            try:
                self._dispatch(command)
            except Exception as error:
                self._failed(command, error)
            if self._closing or self._broken:
                break
        if group:
            self._write_group(group)

    def _dispatch(self, command: Command) -> None:  # noqa: PLR0912 (one branch per command)
        if isinstance(command, Forget):
            self._forget(command)
        elif isinstance(command, Sweep):
            self._rules.set_private(command.private)
            self._sweep()
        elif isinstance(command, Ask):
            self._ask(command)
        elif isinstance(command, Flush):
            self._start_flush()
        elif isinstance(command, Maintain):
            self._start_maintenance(command)
        elif isinstance(command, Configure):
            self._settings = command.settings
            self._withdraw()
        elif isinstance(command, Consent):
            self._consented(command)
        elif isinstance(command, Legacy):
            self._import_legacy(command)
        elif isinstance(command, ExportJob):
            self._start_export(command)
        elif isinstance(command, Reload):
            if self._store is not None:
                self._report(Loaded(tuple(self._store.stated_preferences())))
        elif isinstance(command, Hold):
            self._stop_when_idle = False
        elif isinstance(command, Stop):
            self._stop_when_idle = self._stop_when_idle or command.when_idle
            self._closing = not command.when_idle

    def _withdraw(self) -> None:
        """Memory is off, so the agreement kept in the file ends with it. The
        consent screen gives a new one; an edited config.toml does not. A
        file that cannot be written now is told when it is next opened."""
        if self._settings.enabled:
            return
        self._consent = 0
        store = self._store
        if store is not None and not store.consent_version():
            return
        try:
            if store is None:
                if self._file_exists():
                    fg.note_withdrawal(self._folder)
                return
            with store.write(self._now()):
                store.set_consent(0, self._now())
        except Exception:
            if store is not None:
                with contextlib.suppress(OSError):
                    fg.note_withdrawal(self._folder)
            log.warning("memory: the end of the agreement could not be written to the file")

    def _end_noted_agreement(self) -> None:
        """Memory was turned off while the file could not be told. It can be
        now, before anything in it is taken to be agreed to."""
        if not fg.withdrawal_noted(self._folder):
            return
        store = self._store
        if store is not None:
            if store.consent_version():
                with store.write(self._now()):
                    store.set_consent(0, self._now())
        elif self._file_exists():
            return  # still not open: the note stays
        with contextlib.suppress(OSError):
            fg.drop_withdrawal(self._folder)

    def _failed(self, command: Command, error: BaseException) -> None:
        """A command raised. Whoever waits for it is told, and a failing disk
        ends recording."""
        kind = self._trouble(error)
        log.warning("memory: %s failed (%s)", type(command).__name__.lower(), kind)
        if isinstance(command, Forget) and command.ticket is not None:
            self._report(Forgot(command.ticket, False, file=self._file_exists()))
        elif isinstance(command, Ask):
            self._report(Answered(command.ticket, QueryResult(command.generation, ok=False)))
        elif isinstance(command, Legacy):
            self._report(Imported(command.ticket, False))
        elif isinstance(command, ExportJob):
            self._report(Exported(command.ticket, False))
        elif isinstance(command, Consent):
            self._report(Consented(command.version, False))

    def _trouble(self, error: BaseException) -> str:
        """Classify a fault. A full or failing disk, or a damaged file, ends
        this writer: memory turns itself off with a notice."""
        module = self._module
        kind = module.classify(error) if module is not None else "other"
        if kind in ("full", "io", "corrupt"):
            self._broken = True
            self._report(Trouble(STORAGE))
        return str(kind)

    def _ensure_store(self) -> Store | None:
        """The open file; created now if the user has agreed and there is none."""
        if self._store is None and not self._broken and self._may_create():
            failure = self._open_store()
            if failure is not None:
                self._broken = True
                self._report(Trouble(STORAGE))
                return None
            created = self._current_store()
            if created is not None:
                with created.write(self._now()):
                    created.set_consent(self._consent, self._now())
        return self._store

    def _current_store(self) -> Store | None:
        """The store as it stands now (it changes under ``_open_store``)."""
        return self._store

    def _consented(self, command: Consent) -> None:
        self._consent = command.version
        store = self._ensure_store()
        if store is None:
            self._report(Consented(command.version, False))
            return
        with store.write(self._now()):
            store.set_consent(command.version, self._now())
        self._report(Consented(command.version, True))

    # -- Writing --------------------------------------------------------------------

    def _apply(self, store: Store, item: Write) -> None:
        """Write one event, as far as the forget rules allow. This runs
        inside the write transaction: nothing can slip in between the check
        and the row."""
        verdict = self._rules.apply(item.event, item.seq)
        for gone in verdict.removed:
            store.remove_app_time(gone)
        if verdict.event is not None:
            store.put(verdict.event, history=verdict.history)

    def _write_group(self, group: list[Write]) -> None:
        """Control-lane writes: at once, in one grouped transaction."""
        live = [item for item in group if item.generation >= self.wiped_generation]
        stated = tuple(item.seq for item in live if isinstance(item.event, PreferenceStated))
        ok = False
        try:
            store = self._ensure_store()
            if store is not None:
                ok = self._commit_group(store, live)
        except Exception as error:
            log.warning("memory: a write failed (%s)", self._trouble(error))
        if stated:
            self._report(Saved(stated, ok))

    def _commit_group(self, store: Store, items: list[Write]) -> bool:
        module = self._module
        assert module is not None
        for attempt in range(2):
            try:
                with store.write(self._now(), flushed=not self._clock_suspect):
                    for item in items:
                        self._apply(store, item)
                    self._step("group_before_commit")
                return True
            except Exception as error:
                kind = module.classify(error)
                if kind == module.CONSTRAINT:
                    return self._commit_singly(store, items)
                if kind != module.INTERRUPTED or attempt:
                    raise
        return False

    def _commit_singly(self, store: Store, items: list[Write]) -> bool:
        """One of them is refused by the file itself. Each gets its own
        transaction; the one that fails is dropped and counted."""
        module = self._module
        assert module is not None
        refused = 0
        for item in items:
            try:
                with store.write(self._now(), flushed=not self._clock_suspect):
                    self._apply(store, item)
            except Exception as error:
                if module.classify(error) != module.CONSTRAINT:
                    raise
                refused += 1
        if refused:
            log.warning("memory: the file refused %d of %d writes", refused, len(items))
        return not any(isinstance(item.event, PreferenceStated) for item in items) or not refused

    def _start_flush(self) -> None:
        if not self._flushing:
            self._flushing = True
            self._jobs.append(self._flush_job())

    def _flush_job(self) -> Iterator[None]:
        try:
            while True:
                batch = self._held or self.lanes.take_observations(BATCH)
                if not batch:
                    return
                self._held = batch
                self._step("batch_held")
                if self.lanes.has_control():
                    yield  # the control lane goes first; the batch waits in RAM
                if not self._write_batch(batch):
                    return  # kept, and tried again at the next flush
                yield
        finally:
            self._flushing = False

    def _write_batch(self, batch: Batch) -> bool:
        """One batch of observations, one transaction. False: not written,
        and still held."""
        store = self._ensure_store()
        if store is None or self._full:
            self._held = None  # nowhere to put it
            return True
        started = self._monotonic()
        generation = self.generation
        try:
            with store.write(self._now(), flushed=not self._clock_suspect):
                self._apply_batch(store, batch, generation)
                self._step("batch_before_commit")
                if self.generation != generation:
                    raise _StaleError
        except _StaleError:
            return False
        except Exception as error:
            return self._batch_failed(batch, error)
        self._held = None
        log.debug(
            "memory: flushed %d observations in %.1f ms",
            len(batch),
            (self._monotonic() - started) * 1000,
        )
        self._check_size()
        return True

    def _apply_batch(self, store: Store, batch: Batch, generation: int) -> None:
        for item in batch.sittings:
            if item.generation >= generation:
                self._apply(store, item)
        for totals, seq, born in batch.totals:
            if born >= generation:
                kept, removed = self._rules.apply_totals(totals, seq)
                for gone in removed:
                    store.remove_app_time(gone)
                if kept is not None:
                    store.add_totals(kept)
        for item in batch.stints:
            if item.generation >= generation:
                self._apply(store, item)

    def _batch_failed(self, batch: Batch, error: BaseException) -> bool:
        module = self._module
        assert module is not None
        kind = self._trouble(error)
        if kind == module.CONSTRAINT:
            # A row the file itself refuses would block every later flush.
            # The batch is dropped and counted; the gate should have caught it.
            log.warning("memory: the file refused a batch of %d observations", len(batch))
            self._held = None
            return True
        log.warning("memory: a flush failed (%s)", kind)
        return False

    def _check_size(self) -> None:
        store, limits = self._store, self._limits
        if store is None:
            return
        module = self._module
        assert module is not None
        soft = limits.soft_bytes if limits else module.SOFT_LIMIT_BYTES
        hard = limits.hard_bytes if limits else module.HARD_LIMIT_BYTES
        used = store.used_bytes()
        was_full = self._full
        self._full = used >= hard
        if self._full != was_full:
            self._report(Trouble(SIZE_FULL if self._full else SIZE_OK))
        self._over_soft = used >= soft

    _over_soft = False

    # -- Forgetting -------------------------------------------------------------------

    def _forget(self, command: Forget) -> None:
        self._cancel_export()
        order, tombstone = command.order, command.tombstone
        app = self._app_of_record(order)
        if app is not None:
            # A record of the app table is the app: what is still on its way
            # for it is dropped as after ``ForgetApp``, or it would come back.
            tombstone = fg.Tombstone(command.seq, command.issued_at, fg.APP, bundle_id=app)
        if tombstone is not None:
            self._rules.add(tombstone)
        ok, deleted = True, None
        if order is not None and order.kind == fg.EVERYTHING:
            ok = self._wipe()
        elif order is not None:
            ok, deleted = self._carry_out(order)
        elif self._store is not None:
            # An app that is private already: the sweep has it, unless the
            # sweep failed. "Deleted" is said only when nothing is left.
            self._sweep()
            ok = not self._store.has_private(self._rules.private)
        if command.ticket is not None:
            preferences = deleted.preferences if deleted is not None else ()
            self._report(Forgot(command.ticket, ok, preferences, self._file_exists(), app))

    def _app_of_record(self, order: fg.Order | None) -> str | None:
        """The app a delete of one record of the ``app`` table names."""
        store = self._store
        if store is None or order is None or order.kind != fg.RECORD or order.table != "app":
            return None
        try:
            return store.bundle_of(order.row_id) if order.row_id is not None else None
        except Exception as error:
            log.warning("memory: an app's record could not be read (%s)", self._trouble(error))
            return None

    def _carry_out(self, order: fg.Order) -> tuple[bool, Deleted | None]:
        """One delete: named in the marker, carried out in one transaction,
        taken out of the marker. True only when it is on disk."""
        store = self._store
        if store is None:
            # No file: nothing to forget. A file that could not be opened: not done.
            return not self._file_exists(), None
        module = self._module
        assert module is not None
        started = self._monotonic()
        try:
            self._marker.add(order)
        except OSError:
            log.warning("memory: a delete could not be made durable first")
        self._step("marker_written")
        deleted: Deleted | None = None
        for attempt in range(2):
            try:
                with store.write(self._now()):
                    deleted = store.carry_out(order, self._rules.private)
                    self._step("delete_executed")
                break
            except Exception as error:
                if module.classify(error) != module.INTERRUPTED or attempt:
                    raise
        self._step("delete_committed")
        with contextlib.suppress(OSError):
            self._marker.remove(order)
        self._step("marker_removed")
        log.debug(
            "memory: forgot (%s) in %.1f ms", order.kind, (self._monotonic() - started) * 1000
        )
        return deleted is not None and deleted.done, deleted

    def _sweep(self) -> None:
        """Every app on the private list leaves the file. The marker names
        the sweep, never an app."""
        store = self._store
        if store is not None and store.has_private(self._rules.private):
            self._carry_out(fg.Order(fg.PRIVATE))

    def _wipe(self) -> bool:
        """Delete everything: connection closed, then backup, journal and the
        file itself unlinked, the file last. The user's agreement was in the
        file and goes with it, so no new file follows: one is made only when
        the user agrees again."""
        started = self._monotonic()
        self._held = None
        self._jobs.clear()
        self._flushing = self._maintaining = False
        self._consent = 0
        if not self._folder.is_dir():
            return True
        try:
            self._marker.add(fg.Order(fg.EVERYTHING))
        except OSError:
            log.warning("memory: the delete could not be made durable first")
        self._step("marker_written")
        self._close_store()
        self._step("closed")
        self._destroy()
        self._full = False
        log.debug("memory: deleted everything in %.1f ms", (self._monotonic() - started) * 1000)
        return not any(path.exists() for path in self._leftovers())

    def _leftovers(self) -> tuple[Path, ...]:
        assert self._module is not None
        paths: tuple[Path, ...] = self._module.leftovers(self._folder)
        return paths

    def _destroy(self) -> None:
        assert self._module is not None
        self._module.destroy_files(self._folder, self._step)
        forget_note(self._folder)
        with contextlib.suppress(OSError):
            fg.drop_withdrawal(self._folder)
        self._marker.clear()
        self._step("marker_removed")
        if not self._may_create():
            with contextlib.suppress(OSError):
                self._folder.rmdir()  # nothing is left of memory, not even its folder

    # -- Reading --------------------------------------------------------------------

    def _ask(self, command: Ask) -> None:
        store = self._store
        late = self._monotonic() > command.deadline or command.generation < self.generation
        if store is None or late:
            self._report(Answered(command.ticket, QueryResult(command.generation, ok=False)))
            return
        try:
            with store.deadline(command.deadline):
                rows = self._rows(store, command)
        except Exception as error:
            module = self._module
            assert module is not None
            if module.classify(error) != module.INTERRUPTED:
                raise
            rows = None
        if rows is None:
            result = QueryResult(command.generation, ok=False, complete=False)
        else:
            limit = _asked_for(command.query)
            result = QueryResult(command.generation, rows[:limit], complete=len(rows) <= limit)
        self._report(Answered(command.ticket, result))

    def _rows(self, store: Store, command: Ask) -> tuple[dict[str, object], ...] | None:
        query = command.query
        now = self._now()
        rows: object
        if isinstance(query, DaySummaryQuery):
            rows = store.day_summary(query.day, now)
        elif isinstance(query, AppUsageQuery):
            rows = store.app_usage(query.since_day, _asked_for(query) + 1)
        elif isinstance(query, RecentAnswersQuery):
            rows = store.recent_answers(query.since_at, query.topic, _asked_for(query) + 1)
        elif isinstance(query, PreferencesQuery):
            rows = store.preferences()
        elif isinstance(query, TablePageQuery):
            try:
                rows = store.table_page(query.table, query.offset, _asked_for(query) + 1)
            except ValueError:
                return None
        elif isinstance(query, CountsQuery):
            rows = store.counts()
        else:
            rows = store.recall(command.today, now)
        assert isinstance(rows, tuple)
        return rows

    # -- Long jobs, one unit at a time ----------------------------------------------------

    def _unit(self) -> None:
        job = self._jobs[0]
        try:
            next(job)
        except StopIteration:
            self._drop(job)
        except Exception as error:
            self._drop(job)
            log.warning("memory: a background step failed (%s)", self._trouble(error))

    def _drop(self, job: Iterator[None]) -> None:
        with contextlib.suppress(ValueError):
            self._jobs.remove(job)
        close = getattr(job, "close", None)
        if close is not None:
            close()

    def _start_maintenance(self, command: Maintain) -> None:
        if command.clock_confirmed:
            self._clock_suspect = False
            if self._store is not None:
                with self._store.write(self._now(), flushed=True):
                    pass
        if self._store is not None and not self._maintaining:
            self._maintaining = True
            self._jobs.append(self._maintenance_job(command.today))

    def _maintenance_job(self, today: str) -> Iterator[None]:
        """Summarise, purge by age, trim by size, give free pages back. Each
        chunk is its own transaction and its own unit of work."""
        module = self._module
        assert module is not None
        try:
            store = self._store
            if store is None:
                return
            started = self._monotonic()
            done = module.PURGE_CHUNK
            while done >= 31:
                with store.write(self._now()):
                    done = store.summarise_closed_days(today, self._now())
                yield
            if self._clock_suspect or not store.clock_ok(self._now()):
                # The clock is more than a week from the last flush. Purging
                # now could erase everything; the Memory window asks first.
                self._clock_suspect = True
                self._report(Trouble(CLOCK))
                return
            purged = 0
            gone = 1
            while gone:
                with store.write(self._now()):
                    gone = store.purge_step(today, self._settings)
                purged += gone
                yield
            self._check_size()
            trimmed = 0
            while self._over_soft and gone is not None:
                with store.write(self._now()):
                    cut = store.trim_oldest(today)
                trimmed += cut
                yield
                while store.vacuum_step():
                    yield
                self._check_size()
                if not cut:
                    break
            if trimmed:
                self._report(Trouble(SIZE_TRIMMED))
            with store.write(self._now()):
                store.remove_orphan_apps()
                store.set_meta("last_purge_at", str(self._now()))
            yield
            while store.vacuum_step():
                yield
            self._check_size()
            log.debug(
                "memory: purged %d rows, trimmed %d, in %.1f ms",
                purged,
                trimmed,
                (self._monotonic() - started) * 1000,
            )
        finally:
            self._maintaining = False

    def _start_export(self, job: ExportJob) -> None:
        module = self._module
        assert module is not None
        store = self._store
        if store is None or job.cancelled or self._export is not None:
            self._report(Exported(job.ticket, False))
            return
        remove_stale(self._folder)
        exporter = Exporter(store, job.path, module.TABLES, self._folder)
        self._export = (exporter, job)
        self._jobs.append(self._export_job(exporter, job))

    def _export_job(self, exporter: Exporter, job: ExportJob) -> Iterator[None]:
        ok = False
        try:
            while not job.cancelled and exporter.step():
                yield
            # Cancelled while the last step ran: the finished file goes too
            # (``abandon``), so that "not exported" leaves no export behind.
            ok = not job.cancelled
        except OSError as error:
            # The place the export was to go could not be written. That is
            # the export's failure, not the memory file's: recording goes on.
            log.warning("memory: an export could not be written (%s)", type(error).__name__)
        finally:
            if self._export is not None and self._export[1] is job:
                self._export = None
                if not ok:
                    exporter.abandon()
                self._report(Exported(job.ticket, ok))
                log.debug(
                    "memory: export %s, %d rows", "done" if ok else "stopped", exporter.rows_written
                )

    def _cancel_export(self) -> None:
        """Any forget cancels an export: it must not carry out what is being
        deleted."""
        held = self._export
        if held is None:
            return
        exporter, job = held
        job.cancelled = True
        self._export = None
        exporter.abandon()
        self._report(Exported(job.ticket, False))

    # -- The older reply counts ---------------------------------------------------------

    def _import_legacy(self, command: Legacy) -> None:
        # Counts the user deleted since this was asked for do not come back.
        store = None if self._rules.forgot_legacy(command.seq) else self._ensure_store()
        if store is None:
            self._report(Imported(command.ticket, False))
            return
        with store.write(self._now()):
            fresh = store.import_legacy_counts(command.rows, self._now())
        ok = store.legacy_imported()
        if fresh:
            # Read back before the caller may remove the older file.
            stored = store.legacy_counts()
            wanted: dict[tuple[str, str], int] = {}
            for topic, outcome, count in command.rows:
                wanted[(topic, outcome)] = wanted.get((topic, outcome), 0) + count
            ok = all(stored.get(key) == count for key, count in wanted.items())
        self._report(Imported(command.ticket, ok))
