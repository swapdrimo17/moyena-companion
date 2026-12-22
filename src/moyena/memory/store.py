"""The memory file: one SQLite database, and the only code that touches it.

This is the one module in Moyena that imports ``sqlite3``, and nothing
imports this module until memory is turned on. A ``Store`` belongs to the
thread that opened it (the writer) and refuses every other thread, so no
SQLite call can ever run on the UI thread.

What the schema can hold is fixed here: times, counts, and short lowercase
identifiers. No column can take free text, a name or a binary value; the
closed lists of identifiers are the gate's business. An app is held as its
bundle identifier alone, and that column takes only what a bundle identifier
is made of (letters, digits, dots, hyphens, underscores): not a sentence,
not an address.

Deleting is exact. The day tables are running totals, so every delete takes
its amounts out of them in the same transaction, and deleting an app takes
its time out of every sitting, hour and day it sat in before its rows go
(the per-sitting and per-hour app tables exist for that).

Nothing here logs a value, a row or an app.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from moyena.memory import durability, vocab
from moyena.memory import forgetting as fg
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    Category,
    HourDelta,
    MemoryEvent,
    MemorySettings,
    PreferenceKey,
    PreferenceStated,
    PrivateTime,
    SettingChanged,
    SittingUpdate,
    StintFinished,
)

FILENAME = "memory.sqlite3"
JOURNAL_SUFFIX = "-journal"
BACKUP_SUFFIX = ".bak"
APPLICATION_ID = 0x4D6F7931  # "Moy1"
SCHEMA_VERSION = 1
SUMMARY_VERSION = 1
RECORDER_VERSION = 1

STINT_ROW_MIN_S = 60  # a shorter stint only adds to the totals
STINT_ROWS_PER_DAY = 500
PURGE_CHUNK = 500
VACUUM_PAGES = 256
SOFT_LIMIT_BYTES = 40 * 1024 * 1024  # purge the oldest sittings and stints
HARD_LIMIT_BYTES = 50 * 1024 * 1024  # stop recording observations
CLOCK_GUARD_S = 7 * 86400
BUSY_TIMEOUT_MS = 2000
HEAP_LIMIT_BYTES = 8 * 1024 * 1024
PAGE_LIMIT_MAX = 1000

_LIVE_SITTINGS = 16
_WAITING_APPS = 256  # apps whose time waits for their sitting's first update
_WAITING_ROWS = 64  # stint and answer rows that wait for it
_DEBTS = 48
_DAYS_COUNTED = 4
_SETTINGS_REMEMBERED = 32
_MERGE_WITHIN_S = 1
_HEADER = b"SQLite format 3\x00"
_UNKNOWN_CATEGORY = "other"

TABLES: tuple[str, ...] = (
    "meta",
    "app",
    "sitting",
    "app_stint",
    "interaction",
    "preference",
    "preference_event",
    "day_summary",
    "day_hour",
    "day_app",
    "sitting_app",
    "hour_app",
    "legacy_reply_count",
)
_KEYS: Mapping[str, tuple[str, ...]] = {
    "meta": ("key",),
    "app": ("app_id",),
    "sitting": ("sitting_id",),
    "app_stint": ("stint_id",),
    "interaction": ("interaction_id",),
    "preference": ("pref_id",),
    "preference_event": ("event_id",),
    "day_summary": ("day",),
    "day_hour": ("day", "hour"),
    "day_app": ("day", "app_id"),
    "sitting_app": ("sitting_id", "app_id"),
    "hour_app": ("day", "hour", "app_id"),
    "legacy_reply_count": ("topic", "outcome"),
}
LEGACY_OUTCOMES = frozenset({"accepted", "declined", "snoozed"})


class StoreError(Exception):
    """A fault of the memory file. The text is fixed: it never holds a value."""


class NewerSchemaError(StoreError):
    """The file was written by a newer Moyena. It is not opened."""


class StoreUnavailableError(StoreError):
    """The file cannot be used now (busy, full disk, I/O). It is left alone."""


class MigrationError(StoreError):
    """A migration did not verify. The file is as it was before."""


class WrongThreadError(StoreError):
    """The store was called from a thread other than the one that opened it."""


class _DamagedError(sqlite3.DatabaseError):
    """The file opens but is not a sound memory file of ours."""


INTERRUPTED = "interrupted"
FULL = "full"
BUSY = "busy"
IO = "io"
CORRUPT = "corrupt"
CONSTRAINT = "constraint"
OTHER = "other"
_CODES: Mapping[int, str] = {
    sqlite3.SQLITE_INTERRUPT: INTERRUPTED,
    sqlite3.SQLITE_FULL: FULL,
    sqlite3.SQLITE_BUSY: BUSY,
    sqlite3.SQLITE_LOCKED: BUSY,
    sqlite3.SQLITE_IOERR: IO,
    sqlite3.SQLITE_READONLY: IO,
    sqlite3.SQLITE_CANTOPEN: IO,
    sqlite3.SQLITE_PERM: IO,
    sqlite3.SQLITE_CORRUPT: CORRUPT,
    sqlite3.SQLITE_NOTADB: CORRUPT,
    sqlite3.SQLITE_CONSTRAINT: CONSTRAINT,
}


def classify(error: BaseException) -> str:  # noqa: PLR0911 (one return per cause)
    """Why an operation failed, as one fixed word. All that is ever logged
    or shown of an error."""
    if isinstance(error, _DamagedError):
        return CORRUPT
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", None)
        if isinstance(code, int):
            return _CODES.get(code & 0xFF, OTHER)
        if isinstance(error, sqlite3.IntegrityError):
            return CONSTRAINT
        return OTHER
    if isinstance(error, OSError):
        return IO
    if isinstance(error, StoreUnavailableError):
        return BUSY
    return OTHER


# -- Schema -----------------------------------------------------------------------


def _ident(column: str) -> str:
    """A short lowercase identifier. NULL passes, as in every CHECK."""
    return (
        f"CHECK (length({column}) BETWEEN 1 AND {vocab.IDENT_MAX} "
        f"AND {column} GLOB '[a-z]*' AND {column} NOT GLOB '*[^a-z0-9_]*')"
    )


def _value(column: str) -> str:
    """An identifier or a plain number."""
    return (
        f"CHECK (length({column}) BETWEEN 1 AND {vocab.IDENT_MAX} AND ("
        f"({column} GLOB '[a-z]*' AND {column} NOT GLOB '*[^a-z0-9_]*') "
        f"OR {column} NOT GLOB '*[^0-9.-]*'))"
    )


def _day(column: str) -> str:
    return f"CHECK ({column} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]')"


_SOURCES = "('reply','menu','settings','memory_window')"

SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE meta (
      key   TEXT PRIMARY KEY {_ident("key")},
      value TEXT NOT NULL {_value("value")}
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE app (
      app_id    INTEGER PRIMARY KEY AUTOINCREMENT,
      bundle_id TEXT NOT NULL UNIQUE CHECK (bundle_id = lower(bundle_id)
                                            AND length(bundle_id) BETWEEN 1 AND 255
                                            AND bundle_id GLOB '[a-z0-9]*'
                                            AND bundle_id NOT GLOB '*[^a-z0-9._-]*'),
      category  TEXT NOT NULL {_ident("category")},
      first_day TEXT NOT NULL {_day("first_day")},
      last_day  TEXT NOT NULL {_day("last_day")}
    ) STRICT""",
    f"""CREATE TABLE sitting (
      sitting_id     INTEGER PRIMARY KEY AUTOINCREMENT,
      day            TEXT NOT NULL {_day("day")},
      started_at     INTEGER NOT NULL,
      ended_at       INTEGER NOT NULL CHECK (ended_at >= started_at),
      utc_offset_min INTEGER NOT NULL,
      active_s       INTEGER NOT NULL CHECK (active_s >= 0),
      start_kind     TEXT NOT NULL {_ident("start_kind")},
      end_reason     TEXT NOT NULL {_ident("end_reason")}
    ) STRICT""",
    "CREATE INDEX sitting_day ON sitting(day)",
    f"""CREATE TABLE app_stint (
      stint_id       INTEGER PRIMARY KEY AUTOINCREMENT,
      app_id         INTEGER NOT NULL REFERENCES app(app_id) ON DELETE CASCADE,
      sitting_id     INTEGER REFERENCES sitting(sitting_id) ON DELETE SET NULL,
      day            TEXT NOT NULL {_day("day")},
      started_at     INTEGER NOT NULL,
      ended_at       INTEGER NOT NULL CHECK (ended_at >= started_at),
      utc_offset_min INTEGER NOT NULL,
      active_s       INTEGER NOT NULL CHECK (active_s >= 0)
    ) STRICT""",
    "CREATE INDEX app_stint_day ON app_stint(day)",
    "CREATE INDEX app_stint_app ON app_stint(app_id, started_at)",
    "CREATE INDEX app_stint_sitting ON app_stint(sitting_id)",
    f"""CREATE TABLE interaction (
      interaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
      day            TEXT NOT NULL {_day("day")},
      at             INTEGER NOT NULL,
      utc_offset_min INTEGER NOT NULL,
      thread_id      INTEGER NOT NULL,
      kind           TEXT NOT NULL {_ident("kind")},
      topic          TEXT NOT NULL {_ident("topic")},
      started_by     TEXT NOT NULL CHECK (started_by IN ('moyena','user','follow_up')),
      reply          TEXT NOT NULL {_ident("reply")},
      moment         TEXT {_ident("moment")},
      line_id        TEXT {_ident("line_id")},
      mode           TEXT NOT NULL CHECK (mode IN ('quiet','balanced','companion')),
      sitting_id     INTEGER REFERENCES sitting(sitting_id) ON DELETE SET NULL,
      sitting_min    INTEGER,
      app_id         INTEGER REFERENCES app(app_id) ON DELETE SET NULL,
      policy_version INTEGER NOT NULL
    ) STRICT""",
    "CREATE INDEX interaction_day ON interaction(day)",
    "CREATE INDEX interaction_topic ON interaction(topic, at)",
    "CREATE INDEX interaction_app ON interaction(app_id) WHERE app_id IS NOT NULL",
    "CREATE INDEX interaction_sitting ON interaction(sitting_id) WHERE sitting_id IS NOT NULL",
    f"""CREATE TABLE preference (
      pref_id        INTEGER PRIMARY KEY AUTOINCREMENT,
      subject_kind   TEXT NOT NULL CHECK (subject_kind IN ('global','topic','app')),
      topic          TEXT {_ident("topic")},
      app_id         INTEGER REFERENCES app(app_id) ON DELETE CASCADE,
      attribute      TEXT NOT NULL {_ident("attribute")},
      value          TEXT NOT NULL {_ident("value")},
      stated_at      INTEGER NOT NULL,
      utc_offset_min INTEGER NOT NULL,
      source         TEXT NOT NULL CHECK (source IN {_SOURCES}),
      CHECK ((subject_kind = 'global' AND topic IS NULL     AND app_id IS NULL)
          OR (subject_kind = 'topic'  AND topic IS NOT NULL AND app_id IS NULL)
          OR (subject_kind = 'app'    AND topic IS NULL     AND app_id IS NOT NULL))
    ) STRICT""",
    "CREATE UNIQUE INDEX preference_global ON preference(attribute) WHERE subject_kind = 'global'",
    "CREATE UNIQUE INDEX preference_topic ON preference(topic, attribute)"
    " WHERE subject_kind = 'topic'",
    "CREATE UNIQUE INDEX preference_app ON preference(app_id, attribute)"
    " WHERE subject_kind = 'app'",
    f"""CREATE TABLE preference_event (
      event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
      day            TEXT NOT NULL {_day("day")},
      at             INTEGER NOT NULL,
      utc_offset_min INTEGER NOT NULL,
      setting        TEXT NOT NULL {_ident("setting")},
      topic          TEXT {_ident("topic")},
      app_id         INTEGER REFERENCES app(app_id) ON DELETE CASCADE,
      old_value      TEXT {_value("old_value")},
      new_value      TEXT NOT NULL {_value("new_value")},
      source         TEXT NOT NULL CHECK (source IN {_SOURCES})
    ) STRICT""",
    "CREATE INDEX preference_event_day ON preference_event(day)",
    "CREATE INDEX preference_event_app ON preference_event(app_id) WHERE app_id IS NOT NULL",
    f"""CREATE TABLE day_summary (
      day               TEXT PRIMARY KEY {_day("day")},
      utc_offset_min    INTEGER NOT NULL,
      first_activity_q  INTEGER,
      last_activity_q   INTEGER,
      active_s          INTEGER NOT NULL,
      observed_s        INTEGER NOT NULL,
      sittings          INTEGER NOT NULL,
      longest_sitting_s INTEGER NOT NULL,
      answered          INTEGER NOT NULL,
      dirty             INTEGER NOT NULL CHECK (dirty IN (0,1)),
      capped            INTEGER NOT NULL CHECK (capped IN (0,1)),
      summary_version   INTEGER NOT NULL,
      computed_at       INTEGER NOT NULL
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX day_summary_dirty ON day_summary(day) WHERE dirty = 1",
    f"""CREATE TABLE day_hour (
      day        TEXT NOT NULL {_day("day")},
      hour       INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
      active_s   INTEGER NOT NULL,
      observed_s INTEGER NOT NULL,
      PRIMARY KEY (day, hour)
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE day_app (
      day      TEXT NOT NULL {_day("day")},
      app_id   INTEGER NOT NULL REFERENCES app(app_id) ON DELETE CASCADE,
      active_s INTEGER NOT NULL,
      stints   INTEGER NOT NULL,
      PRIMARY KEY (day, app_id)
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX day_app_app ON day_app(app_id)",
    """CREATE TABLE sitting_app (
      sitting_id INTEGER NOT NULL REFERENCES sitting(sitting_id) ON DELETE CASCADE,
      app_id     INTEGER NOT NULL REFERENCES app(app_id) ON DELETE CASCADE,
      active_s   INTEGER NOT NULL CHECK (active_s >= 0),
      stints     INTEGER NOT NULL CHECK (stints >= 0),
      PRIMARY KEY (sitting_id, app_id)
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX sitting_app_app ON sitting_app(app_id)",
    f"""CREATE TABLE hour_app (
      day      TEXT NOT NULL {_day("day")},
      hour     INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
      app_id   INTEGER NOT NULL REFERENCES app(app_id) ON DELETE CASCADE,
      active_s INTEGER NOT NULL CHECK (active_s >= 0),
      PRIMARY KEY (day, hour, app_id)
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX hour_app_app ON hour_app(app_id)",
    f"""CREATE TABLE legacy_reply_count (
      topic       TEXT NOT NULL {_ident("topic")},
      outcome     TEXT NOT NULL CHECK (outcome IN ('accepted','declined','snoozed')),
      count       INTEGER NOT NULL CHECK (count >= 0),
      imported_at INTEGER NOT NULL,
      PRIMARY KEY (topic, outcome)
    ) STRICT, WITHOUT ROWID""",
)

# A migration takes the open connection, inside a transaction, from the
# version it is listed under to the next one. Version 1 is the first.
Migration = Callable[[sqlite3.Connection], None]
MIGRATIONS: Mapping[int, Migration] = {}

# Where each figure of a daily summary comes from. ``{d}`` is the day. A
# source that has no rows left (purged, or never there) yields NULL, and the
# figure already stored then stands.
_MIDNIGHT = "CAST(strftime('%s', {d}) AS INTEGER)"
_QUARTER = "(({of}(s.{at} + s.utc_offset_min * 60) - " + _MIDNIGHT + ") / 60 + 7) / 15 * 15"
_SUMMARY_SOURCES: tuple[tuple[str, str], ...] = (
    (
        "utc_offset_min",
        "(SELECT s.utc_offset_min FROM sitting s WHERE s.day = {d} ORDER BY s.started_at LIMIT 1)",
    ),
    (
        "first_activity_q",
        "(SELECT " + _QUARTER.replace("{of}", "MIN").replace("{at}", "started_at") + " "
        "FROM sitting s WHERE s.day = {d})",
    ),
    (
        "last_activity_q",
        "(SELECT " + _QUARTER.replace("{of}", "MAX").replace("{at}", "ended_at") + " "
        "FROM sitting s WHERE s.day = {d})",
    ),
    # A day's active time is that of its hours, not of the sittings that
    # started in it: a sitting can run past four in the morning, and an app's
    # time is taken out of a day by its hours too (see ``_remove_app``).
    ("active_s", "(SELECT SUM(h.active_s) FROM day_hour h WHERE h.day = {d})"),
    ("observed_s", "(SELECT SUM(h.observed_s) FROM day_hour h WHERE h.day = {d})"),
    ("sittings", "(SELECT NULLIF(COUNT(*), 0) FROM sitting s WHERE s.day = {d})"),
    ("longest_sitting_s", "(SELECT MAX(s.active_s) FROM sitting s WHERE s.day = {d})"),
    ("answered", "(SELECT NULLIF(COUNT(*), 0) FROM interaction i WHERE i.day = {d})"),
)
_SUMMARISE = (
    "UPDATE day_summary SET "
    + ", ".join(
        f"{column} = COALESCE({source.format(d='day_summary.day')}, {column})"
        for column, source in _SUMMARY_SOURCES
    )
    + ", dirty = 0, summary_version = ?, computed_at = ? "
    "WHERE day IN (SELECT day FROM day_summary WHERE dirty = 1 AND day < ? ORDER BY day LIMIT ?)"
)
_NULLABLE = frozenset({"first_activity_q", "last_activity_q"})
_SUMMARY_NOW = (
    "SELECT d.day AS day, "
    + ", ".join(
        f"COALESCE({source.format(d='d.day')}, ds.{column}"
        + ("" if column in _NULLABLE else ", 0")
        + f") AS {column}"
        for column, source in _SUMMARY_SOURCES
    )
    + ", 1 AS dirty, COALESCE(ds.capped, 0) AS capped, ? AS summary_version, ? AS computed_at "
    "FROM (SELECT ? AS day) d LEFT JOIN day_summary ds ON ds.day = d.day"
)

# The UTC second at which a memory day, or a local hour of one, starts.
_DAY_START = "(CAST(strftime('%s', {day}) AS INTEGER) + 14400 - {offset} * 60)"
_HOUR_START = (
    "(CAST(strftime('%s', day) AS INTEGER) + hour * 3600 + (hour < 4) * 86400 - {offset} * 60)"
)
_DAY_OF = "date({at} + utc_offset_min * 60 - 14400, 'unixepoch')"

_ORPHANS = "DELETE FROM app WHERE " + " AND ".join(
    f"NOT EXISTS (SELECT 1 FROM {table} t WHERE t.app_id = app.app_id)"
    for table in (
        "app_stint",
        "day_app",
        "hour_app",
        "sitting_app",
        "interaction",
        "preference",
        "preference_event",
    )
)


# Every day an app has anything on, by app: what its first and last day are
# worked out from after a delete. One pass over each table.
_APP_DAYS = (
    "SELECT app_id, day FROM app_stint "
    "UNION ALL SELECT app_id, day FROM day_app "
    "UNION ALL SELECT app_id, day FROM hour_app "
    "UNION ALL SELECT app_id, day FROM interaction WHERE app_id IS NOT NULL "
    "UNION ALL SELECT app_id, day FROM preference_event WHERE app_id IS NOT NULL "
    "UNION ALL SELECT sa.app_id, s.day FROM sitting_app sa "
    "JOIN sitting s ON s.sitting_id = sa.sitting_id "
    f"UNION ALL SELECT app_id, {_DAY_OF.format(at='stated_at')} FROM preference "
    "WHERE app_id IS NOT NULL"
)
_APP_SPANS = (
    "UPDATE app SET first_day = x.low, last_day = x.high FROM "
    f"(SELECT app_id, MIN(day) AS low, MAX(day) AS high FROM ({_APP_DAYS}) GROUP BY app_id) x "
    "WHERE x.app_id = app.app_id AND (app.first_day != x.low OR app.last_day != x.high)"
)


def _shift(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=days)).isoformat()


def _utc_day(at: int, days: int = 0) -> str:
    """A calendar date well clear of ``at``, for narrowing a scan by day."""
    clamped = min(max(at, 0), 4_000_000_000)
    return (dt.datetime.fromtimestamp(clamped, dt.UTC).date() + dt.timedelta(days=days)).isoformat()


@dataclass(slots=True)
class _Live:
    """A sitting of this run of the app: the recorder's number for it, its
    row, and the seconds a forgotten app took out of it. The recorder goes
    on reporting its own total; ``removed`` keeps the forgotten time out."""

    row: int | None = None
    removed: int = 0
    gone: bool = False  # the user deleted this very sitting
    # A stint or an answer can be written before the first update of the
    # sitting it happened in (the recorder sends that at its next flush).
    # What they would have put under the sitting's row waits here for it:
    # app -> (seconds, stints), and the rows to be linked.
    waiting: dict[int, tuple[int, int]] = field(default_factory=dict)
    stint_rows: list[int] = field(default_factory=list)
    answer_rows: list[int] = field(default_factory=list)

    def copy(self) -> _Live:
        return _Live(
            self.row,
            self.removed,
            self.gone,
            dict(self.waiting),
            list(self.stint_rows),
            list(self.answer_rows),
        )


@dataclass(slots=True)
class _Ram:
    """What the store remembers between transactions. Copied when one
    begins and put back if it fails, so RAM never runs ahead of the file."""

    sittings: dict[int, _Live] = field(default_factory=dict)
    stale_below: int = 0
    debt: dict[tuple[str, int], int] = field(default_factory=dict)
    stint_rows: dict[str, int] = field(default_factory=dict)
    last_setting: dict[tuple[str, str | None, int | None], tuple[int, int]] = field(
        default_factory=dict
    )

    def copy(self) -> _Ram:
        return _Ram(
            {k: v.copy() for k, v in self.sittings.items()},
            self.stale_below,
            dict(self.debt),
            dict(self.stint_rows),
            dict(self.last_setting),
        )


@dataclass(frozen=True, slots=True)
class Deleted:
    """What a delete did, for the caller's RAM: the stated preferences that
    went with it. ``done`` is False for an order the store cannot carry out."""

    done: bool = True
    preferences: tuple[PreferenceKey, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class StoredPreference:
    key: PreferenceKey = field(repr=False)  # it may name an app: never in a repr
    value: str
    stated_at: int


def exists(folder: Path) -> bool:
    """Whether a memory file is there. Does not open it."""
    return (folder / FILENAME).exists()


def leftovers(folder: Path) -> tuple[Path, ...]:
    """Every file of the store in the order it must be unlinked: any backup,
    the journal, and the main file last."""
    main = folder / FILENAME
    return (Path(str(main) + BACKUP_SUFFIX), Path(str(main) + JOURNAL_SUFFIX), main)


def destroy_files(folder: Path, step: Callable[[str], None] | None = None) -> None:
    """Delete everything: backup, journal, then the file itself, and sync
    the folder. The main file goes last, so that a kill in between leaves
    either a file the marker still condemns or nothing."""
    for path, name in zip(leftovers(folder), ("backup", "journal", "main"), strict=True):
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        if step is not None:
            step(name + "_unlinked")
    fg._sync_folder(folder)


def _peek(path: Path, target: int) -> str:
    """Look at the file's header without opening it as a database: 'new',
    'ok' or 'damaged'. A file from a newer Moyena raises instead; an older
    app must not read or half-delete it, and must not roll its journal back."""
    with open(path, "rb") as handle:
        header = handle.read(100)
    if not header:
        return "new"
    if len(header) < 100 or not header.startswith(_HEADER):
        return "damaged"
    user_version = int.from_bytes(header[60:64], "big")
    application_id = int.from_bytes(header[68:72], "big")
    if application_id == APPLICATION_ID and user_version > target:
        raise NewerSchemaError("the memory file is from a newer version")
    if application_id not in (0, APPLICATION_ID):
        return "damaged"
    return "ok"


class Store:
    """One open memory file. Every method must be called on the thread that
    opened it; ``interrupt`` alone may be called from another."""

    def __init__(
        self, conn: sqlite3.Connection, folder: Path, monotonic: Callable[[], float]
    ) -> None:
        self._conn = conn
        self._folder = folder
        self._owner = threading.get_ident()
        self._monotonic = monotonic
        self._deadline: float | None = None
        self._ram = _Ram()
        self._in_write = False
        self._touched: set[str] = set()
        self.replaced_damaged = False
        self.late_updates = 0  # updates for a sitting that is long over, or deleted
        self.commits = 0  # write transactions that reached the disk
        conn.set_progress_handler(self._out_of_time, 1000)

    # -- Opening ------------------------------------------------------------------

    @classmethod
    def open(
        cls,
        folder: Path,
        *,
        now: int,
        monotonic: Callable[[], float] = time.monotonic,
        migrations: Mapping[int, Migration] | None = None,
        target: int = SCHEMA_VERSION,
    ) -> Store:
        """Open the file in ``folder``, creating folder and file if they are
        missing. A damaged file is deleted and replaced by an empty one
        (``replaced_damaged``); a newer one raises ``NewerSchemaError`` and
        is left untouched; a busy, full or failing disk raises
        ``StoreUnavailableError`` and nothing is deleted."""
        steps = MIGRATIONS if migrations is None else migrations
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
            path = folder / FILENAME
            replaced = False
            if path.exists() and _peek(path, target) == "damaged":
                destroy_files(folder)
                replaced = True
            store = cls._open_checked(folder, now, monotonic, steps, target)
        except OSError:
            raise StoreUnavailableError("the memory folder cannot be used") from None
        store.replaced_damaged = store.replaced_damaged or replaced
        return store

    @classmethod
    def _open_checked(
        cls,
        folder: Path,
        now: int,
        monotonic: Callable[[], float],
        steps: Mapping[int, Migration],
        target: int,
    ) -> Store:
        try:
            return cls._open_once(folder, now, monotonic, steps, target)
        except sqlite3.Error as error:
            if classify(error) != CORRUPT:
                raise StoreUnavailableError("the memory file cannot be used now") from None
        # A real corruption error, and only that: no copy of the file is kept.
        destroy_files(folder)
        try:
            store = cls._open_once(folder, now, monotonic, steps, target)
        except sqlite3.Error:
            raise StoreUnavailableError("the memory file cannot be used now") from None
        store.replaced_damaged = True
        return store

    @classmethod
    def _open_once(
        cls,
        folder: Path,
        now: int,
        monotonic: Callable[[], float],
        steps: Mapping[int, Migration],
        target: int,
    ) -> Store:
        path = folder / FILENAME
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        os.chmod(path, 0o600)
        conn = sqlite3.connect(
            str(path), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None, cached_statements=64
        )
        try:
            _configure(conn)
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > target:
                raise NewerSchemaError("the memory file is from a newer version")
            store = cls(conn, folder, monotonic)
            store._prepare(version, now, steps, target)
        except BaseException:
            conn.close()
            raise
        return store

    def _prepare(self, version: int, now: int, steps: Mapping[int, Migration], target: int) -> None:
        tables = int(self._x("SELECT COUNT(*) FROM sqlite_schema").fetchone()[0])
        if version == 0 and tables == 0:
            self._create(now)
            return
        check = self._x("PRAGMA quick_check(1)").fetchone()
        ours = int(self._x("PRAGMA application_id").fetchone()[0]) == APPLICATION_ID
        if check is None or check[0] != "ok" or not ours or version == 0:
            raise _DamagedError("damaged")
        backup = Path(str(self._folder / FILENAME) + BACKUP_SUFFIX)
        with contextlib.suppress(FileNotFoundError):
            backup.unlink()  # left by a migration that was killed
        if version < target:
            self._migrate(version, target, steps)
        self._note_versions()

    def _create(self, now: int) -> None:
        # auto_vacuum only takes effect if it is set before the first table.
        self._x("PRAGMA auto_vacuum = INCREMENTAL")
        self._x("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA:
                self._x(statement)
            self._x(f"PRAGMA application_id = {APPLICATION_ID}")
            self._x(f"PRAGMA user_version = {SCHEMA_VERSION}")
            rows = {
                "schema_version": str(SCHEMA_VERSION),
                "store_uuid": "s" + uuid.uuid4().hex,
                "revision": "0",
                "vocab_version": str(vocab.VOCAB_VERSION),
                "recorder_version": str(RECORDER_VERSION),
            }
            self._conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", rows.items())
            self._x("COMMIT")
            self.commits += 1
        except BaseException:
            self._rollback()
            raise

    def _note_versions(self) -> None:
        """Keep the vocabulary and recorder versions in the bookkeeping
        table current, so a later reader knows what wrote the rows."""
        want = {
            "vocab_version": str(vocab.VOCAB_VERSION),
            "recorder_version": str(RECORDER_VERSION),
        }
        have = self.meta()
        if all(have.get(key) == value for key, value in want.items()):
            return
        with self.write():
            for key, value in want.items():
                self._set_meta(key, value)

    def _migrate(self, version: int, target: int, steps: Mapping[int, Migration]) -> None:
        """Forward only, one migration per transaction. The backup copy is
        deleted as soon as its migration verifies, so no copy of the data
        outlives a later delete."""
        path = self._folder / FILENAME
        backup = Path(str(path) + BACKUP_SUFFIX)
        while version < target:
            step = steps.get(version)
            if step is None:
                raise MigrationError("no migration from this version")
            _copy_private(path, backup)
            try:
                self._x("BEGIN IMMEDIATE")
                step(self._conn)
                self._x(f"PRAGMA user_version = {version + 1}")
                self._set_meta("schema_version", str(version + 1))
                self._x("COMMIT")
                verified = self._verifies(version + 1)
            except Exception:
                self._rollback()
                backup.unlink()
                raise MigrationError("a migration failed") from None
            if not verified:
                self._conn.close()
                os.replace(backup, path)
                raise MigrationError("a migration did not verify")
            backup.unlink()
            fg._sync_folder(self._folder)
            version += 1

    def _verifies(self, version: int) -> bool:
        check = self._x("PRAGMA quick_check(1)").fetchone()
        broken = self._x("PRAGMA foreign_key_check").fetchone()
        now = int(self._x("PRAGMA user_version").fetchone()[0])
        return check is not None and check[0] == "ok" and broken is None and now == version

    def close(self) -> None:
        """Close the connection. An open transaction is rolled back."""
        with contextlib.suppress(sqlite3.Error):
            self._conn.close()

    def interrupt(self) -> None:
        """Stop the statement that is running. Safe from any thread."""
        with contextlib.suppress(sqlite3.Error):
            self._conn.interrupt()

    # -- Plumbing -----------------------------------------------------------------

    def _guard(self) -> None:
        if threading.get_ident() != self._owner:
            raise WrongThreadError("the memory file belongs to the memory thread")

    def _x(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        self._guard()
        return self._conn.execute(sql, params)

    def _one(self, sql: str, params: Sequence[object] = ()) -> object | None:
        row = self._x(sql, params).fetchone()
        return None if row is None else row[0]

    def _count(self, sql: str, params: Sequence[object] = ()) -> int:
        value = self._one(sql, params)
        return value if isinstance(value, int) else 0

    def _rows(self, sql: str, params: Sequence[object] = ()) -> tuple[Mapping[str, object], ...]:
        cursor = self._x(sql, params)
        names = [column[0] for column in cursor.description]
        return tuple(dict(zip(names, row, strict=True)) for row in cursor.fetchall())

    def _rollback(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")

    def _out_of_time(self) -> int:
        return int(self._deadline is not None and self._monotonic() > self._deadline)

    @contextlib.contextmanager
    def deadline(self, at: float | None) -> Iterator[None]:
        """Statements inside stop with an error once the clock passes ``at``."""
        self._deadline = at
        try:
            yield
        finally:
            self._deadline = None

    @contextlib.contextmanager
    def write(
        self, now: int | None = None, *, flushed: bool = False, bump: bool = True
    ) -> Iterator[None]:
        """One explicit write transaction. On success the file's revision is
        raised and, with ``flushed``, the time of the last flush is noted.
        On any failure the transaction is rolled back and so is the store's
        own RAM."""
        self._guard()
        if self._in_write:
            raise StoreError("a write is already open")
        before = self._ram.copy()
        self._touched = set()
        self._x("BEGIN IMMEDIATE")
        self._in_write = True
        try:
            yield
            if bump:
                self._x(
                    "UPDATE meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
                    "WHERE key = 'revision'"
                )
            if flushed and now is not None:
                self._set_meta("last_flush_at", str(now))
            self._x("COMMIT")
            self.commits += 1
        except BaseException:
            self._rollback()
            self._ram = before
            raise
        finally:
            self._in_write = False

    def _writing(self) -> None:
        self._guard()
        if not self._in_write:
            raise StoreError("not inside a write")

    def _set_meta(self, key: str, value: str) -> None:
        self._x(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def set_meta(self, key: str, value: str) -> None:
        self._writing()
        self._set_meta(key, value)

    def meta(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in self._x("SELECT key, value FROM meta").fetchall()}

    def _meta_int(self, key: str) -> int | None:
        value = self._one("SELECT value FROM meta WHERE key = ?", (key,))
        try:
            return int(str(value)) if value is not None else None
        except ValueError:
            return None

    def _touch(self, day: str, utc_offset_min: int) -> None:
        """A row was added to ``day``: its summary is no longer final."""
        if day in self._touched:
            return
        self._touched.add(day)
        self._x(
            "INSERT INTO day_summary(day, utc_offset_min, active_s, observed_s, sittings, "
            "longest_sitting_s, answered, dirty, capped, summary_version, computed_at) "
            "VALUES (?, ?, 0, 0, 0, 0, 0, 1, 0, ?, 0) "
            "ON CONFLICT(day) DO UPDATE SET dirty = 1 WHERE dirty = 0",
            (day, utc_offset_min, SUMMARY_VERSION),
        )

    # -- Consent ------------------------------------------------------------------

    def consent_version(self) -> int:
        return self._meta_int("consent_version") or 0

    def set_consent(self, version: int, now: int) -> None:
        self._writing()
        self._set_meta("consent_version", str(version))
        self._set_meta("consent_at", str(now))

    # -- Writing events ---------------------------------------------------------------

    def put(self, event: MemoryEvent, *, history: bool = True) -> None:
        """Write one event. Must be inside ``write``."""
        self._writing()
        if isinstance(event, PreferenceStated):
            self._put_preference(event, history)
        elif isinstance(event, SettingChanged):
            self._put_setting(event)
        elif isinstance(event, AnswerRecorded):
            self._put_answer(event)
        elif isinstance(event, SittingUpdate):
            self._put_sitting(event)
        elif isinstance(event, PrivateTime):
            # No row: the seconds leave the sitting, hours and day they sat in.
            shares = fg.hour_shares(event.span, event.active_s)
            self.remove_app_time(fg.AppTime(event.sitting_key, event.active_s, shares))
        else:
            self._put_stint(event)

    def _app(self, bundle_id: str, category: str | None, day: str) -> int:
        """The app's row, made or brought up to date. Lower case always. An
        app first met through a preference has no category yet."""
        lowered = bundle_id.lower()
        known = self._x(
            "SELECT app_id, category, first_day, last_day FROM app WHERE bundle_id = ?", (lowered,)
        ).fetchone()
        if known is None:
            cursor = self._x(
                "INSERT INTO app(bundle_id, category, first_day, last_day) VALUES (?, ?, ?, ?)",
                (lowered, category or _UNKNOWN_CATEGORY, day, day),
            )
            return int(cursor.lastrowid or 0)
        app_id, had, first, last = known
        want = had if category is None else category
        if want != had or day < first or day > last:
            self._x(
                "UPDATE app SET category = ?, first_day = ?, last_day = ? WHERE app_id = ?",
                (want, min(first, day), max(last, day), app_id),
            )
        return int(app_id)

    def _put_preference(self, event: PreferenceStated, history: bool) -> None:
        at = event.span
        app_id = None if event.bundle_id is None else self._app(event.bundle_id, None, at.day)
        found = self._x(
            "SELECT pref_id, value FROM preference WHERE subject_kind = ? AND attribute = ? "
            "AND topic IS ? AND app_id IS ?",
            (event.subject_kind, event.attribute, event.topic, app_id),
        ).fetchone()
        if found is None:
            self._x(
                "INSERT INTO preference(subject_kind, topic, app_id, attribute, value, "
                "stated_at, utc_offset_min, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.subject_kind,
                    event.topic,
                    app_id,
                    event.attribute,
                    event.value,
                    at.from_at,
                    at.utc_offset_min,
                    event.source,
                ),
            )
        else:
            self._x(
                "UPDATE preference SET value = ?, stated_at = ?, utc_offset_min = ?, source = ? "
                "WHERE pref_id = ?",
                (event.value, at.from_at, at.utc_offset_min, event.source, found[0]),
            )
        if history:
            old = None if found is None else str(found[1])
            self._history(
                at,
                event.attribute,
                event.topic,
                app_id,
                old_value=old,
                new_value=event.value,
                source=event.source,
            )

    def _put_setting(self, event: SettingChanged) -> None:
        at = event.span
        app_id = None if event.bundle_id is None else self._app(event.bundle_id, None, at.day)
        self._history(
            at,
            event.setting,
            event.topic,
            app_id,
            old_value=event.old_value,
            new_value=event.new_value,
            source=event.source,
        )

    def _history(
        self,
        at: Span,
        setting: str,
        topic: str | None,
        app_id: int | None,
        *,
        old_value: str | None,
        new_value: str,
        source: str,
    ) -> None:
        """One row of history. A change to the same setting within a second
        of the last one is merged into that row: the value before, and the
        value it ended on."""
        key = (setting, topic, app_id)
        last = self._ram.last_setting.get(key)
        if last is not None and 0 <= at.from_at - last[1] <= _MERGE_WITHIN_S:
            merged = self._x(
                "UPDATE preference_event SET new_value = ?, source = ? WHERE event_id = ?",
                (new_value, source, last[0]),
            )
            if merged.rowcount:
                return
        cursor = self._x(
            "INSERT INTO preference_event(day, at, utc_offset_min, setting, topic, app_id, "
            "old_value, new_value, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                at.day,
                at.from_at,
                at.utc_offset_min,
                setting,
                topic,
                app_id,
                old_value,
                new_value,
                source,
            ),
        )
        remembered = self._ram.last_setting
        remembered.pop(key, None)
        remembered[key] = (int(cursor.lastrowid or 0), at.from_at)
        if len(remembered) > _SETTINGS_REMEMBERED:
            del remembered[next(iter(remembered))]

    def _put_answer(self, event: AnswerRecorded) -> None:
        at = event.span
        app_id = None
        if event.bundle_id is not None:
            app_id = self._app(event.bundle_id, event.app_category, at.day)
        live = self._attached(event.sitting_key)
        cursor = self._x(
            "INSERT INTO interaction(day, at, utc_offset_min, thread_id, kind, topic, "
            "started_by, reply, moment, line_id, mode, sitting_id, sitting_min, app_id, "
            "policy_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                at.day,
                at.from_at,
                at.utc_offset_min,
                event.thread_id,
                event.kind,
                event.topic,
                event.started_by,
                event.reply,
                event.moment,
                event.line_id,
                event.mode,
                None if live is None else live.row,
                event.sitting_min,
                app_id,
                event.policy_version,
            ),
        )
        if live is not None and live.row is None and len(live.answer_rows) < _WAITING_ROWS:
            live.answer_rows.append(int(cursor.lastrowid or 0))
        self._touch(at.day, at.utc_offset_min)

    def _live(self, key: int) -> _Live | None:
        """The sitting the recorder numbers ``key``, or None when it is too
        old to be told from a new one."""
        ram = self._ram
        if key < ram.stale_below:
            return None
        live = ram.sittings.get(key)
        if live is None:
            live = ram.sittings[key] = _Live()
            if len(ram.sittings) > _LIVE_SITTINGS:
                oldest = min(ram.sittings)
                del ram.sittings[oldest]
                ram.stale_below = max(ram.stale_below, oldest + 1)
                if oldest == key:
                    return None
        return live

    def _attached(self, key: int | None) -> _Live | None:
        """The sitting something happened in, if it can still be told: one
        of this run, not deleted. Its row may not exist yet."""
        if key is None:
            return None
        live = self._live(key)
        return None if live is None or live.gone else live

    def _link_waiting(self, live: _Live) -> None:
        """The sitting has its row: what was written before it is put under it."""
        for app_id, (seconds, stints) in live.waiting.items():
            self._add_sitting_app(live.row, app_id, seconds, stints)
        for table, key, waiting in (
            ("app_stint", "stint_id", live.stint_rows),
            ("interaction", "interaction_id", live.answer_rows),
        ):
            for row_id in waiting:
                self._x(f"UPDATE {table} SET sitting_id = ? WHERE {key} = ?", (live.row, row_id))
        live.waiting.clear()
        live.stint_rows.clear()
        live.answer_rows.clear()

    def _add_sitting_app(self, sitting_id: int | None, app_id: int, seconds: int, n: int) -> None:
        self._x(
            "INSERT INTO sitting_app(sitting_id, app_id, active_s, stints) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(sitting_id, app_id) DO UPDATE SET "
            "active_s = active_s + excluded.active_s, stints = stints + excluded.stints",
            (sitting_id, app_id, seconds, n),
        )

    def _put_sitting(self, event: SittingUpdate) -> None:
        live = self._live(event.key)
        if live is None or live.gone:
            self.late_updates += 1
            return
        at = event.span
        active = max(0, event.active_s - live.removed)
        if live.row is not None:
            updated = self._x(
                "UPDATE sitting SET day = ?, started_at = ?, ended_at = ?, utc_offset_min = ?, "
                "active_s = ?, end_reason = ? WHERE sitting_id = ?",
                (
                    at.day,
                    at.from_at,
                    at.to_at,
                    at.utc_offset_min,
                    active,
                    event.end_reason,
                    live.row,
                ),
            )
            if not updated.rowcount:
                live.row = None  # a delete took the row; what is left starts a new one
        if live.row is None:
            cursor = self._x(
                "INSERT INTO sitting(day, started_at, ended_at, utc_offset_min, active_s, "
                "start_kind, end_reason) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    at.day,
                    at.from_at,
                    at.to_at,
                    at.utc_offset_min,
                    active,
                    event.start_kind,
                    event.end_reason,
                ),
            )
            live.row = cursor.lastrowid
            self._link_waiting(live)
        self._touch(at.day, at.utc_offset_min)
        for delta in event.hours:
            self._add_hour(delta, at.utc_offset_min)

    def _add_hour(self, delta: HourDelta, utc_offset_min: int) -> None:
        active = delta.active_s
        key = (delta.day, delta.hour)
        owed = self._ram.debt.get(key, 0)
        if owed:
            # Time of a forgotten app that this hour had not been told of yet.
            paid = min(owed, active)
            active -= paid
            if owed == paid:
                del self._ram.debt[key]
            else:
                self._ram.debt[key] = owed - paid
        self._x(
            "INSERT INTO day_hour(day, hour, active_s, observed_s) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(day, hour) DO UPDATE SET active_s = active_s + excluded.active_s, "
            "observed_s = observed_s + excluded.observed_s",
            (delta.day, delta.hour, active, delta.observed_s),
        )
        self._touch(delta.day, utc_offset_min)

    def _put_stint(self, event: StintFinished) -> None:
        at = event.span
        app_id = self._app(event.bundle_id, event.app_category, at.day)
        live = self._attached(event.sitting_key)
        if event.active_s >= STINT_ROW_MIN_S:
            row = self._stint_row(event, app_id, None if live is None else live.row)
            if live is not None and live.row is None and row is not None:
                live.stint_rows[_WAITING_ROWS - 1 :] = []  # bounded: the oldest are linked
                live.stint_rows.append(row)
        shares = fg.hour_shares(at, event.active_s)
        self._add_app_time(app_id, live, {at.day: 1}, shares, at.utc_offset_min)

    def _stint_row(self, event: StintFinished, app_id: int, sitting_id: int | None) -> int | None:
        at = event.span
        counted = self._ram.stint_rows
        if at.day not in counted:
            if len(counted) >= _DAYS_COUNTED:
                del counted[next(iter(counted))]
            counted[at.day] = self._count("SELECT COUNT(*) FROM app_stint WHERE day = ?", (at.day,))
        if counted[at.day] >= STINT_ROWS_PER_DAY:
            self._touch(at.day, at.utc_offset_min)
            self._x("UPDATE day_summary SET capped = 1 WHERE day = ?", (at.day,))
            return None
        counted[at.day] += 1
        cursor = self._x(
            "INSERT INTO app_stint(app_id, sitting_id, day, started_at, ended_at, "
            "utc_offset_min, active_s) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (app_id, sitting_id, at.day, at.from_at, at.to_at, at.utc_offset_min, event.active_s),
        )
        return cursor.lastrowid

    def add_totals(self, totals: fg.AppTotals) -> None:
        """Stints that lost their rows to a full queue: the time still counts."""
        self._writing()
        app_id = self._app(totals.bundle_id, totals.app_category, totals.first_day)
        self._x(
            "UPDATE app SET last_day = max(last_day, ?) WHERE app_id = ?",
            (totals.last_day, app_id),
        )
        hours = tuple((day, hour, seconds) for (day, hour), seconds in totals.hours.items())
        self._add_app_time(
            app_id,
            self._attached(totals.sitting_key),
            totals.stints,
            hours,
            totals.utc_offset_min,
        )

    def _add_app_time(
        self,
        app_id: int,
        live: _Live | None,
        stints: Mapping[str, int],
        hours: Iterable[tuple[str, int, int]],
        utc_offset_min: int,
    ) -> None:
        """Every stint, of any length, adds to the app's time per hour, per
        day and per sitting. These are what a later delete of the app takes
        out of the totals around it. A sitting that has no row yet keeps its
        share in RAM until it has one."""
        per_day: dict[str, int] = dict.fromkeys(stints, 0)
        for day, hour, seconds in hours:
            per_day[day] = per_day.get(day, 0) + seconds
            if seconds:
                self._x(
                    "INSERT INTO hour_app(day, hour, app_id, active_s) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(day, hour, app_id) DO UPDATE SET "
                    "active_s = active_s + excluded.active_s",
                    (day, hour, app_id, seconds),
                )
        for day, seconds in per_day.items():
            self._x(
                "INSERT INTO day_app(day, app_id, active_s, stints) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(day, app_id) DO UPDATE SET active_s = active_s + excluded.active_s, "
                "stints = stints + excluded.stints",
                (day, app_id, seconds, stints.get(day, 0)),
            )
            self._touch(day, utc_offset_min)
        if live is None:
            return
        seconds, count = sum(per_day.values()), sum(stints.values())
        if live.row is not None:
            self._add_sitting_app(live.row, app_id, seconds, count)
        elif app_id in live.waiting or len(live.waiting) < _WAITING_APPS:
            held = live.waiting.get(app_id, (0, 0))
            live.waiting[app_id] = (held[0] + seconds, held[1] + count)

    def remove_app_time(self, gone: fg.AppTime) -> None:
        """Take the time of a stint that will never be stored (its app was
        forgotten or is private) out of the sitting, hours and days it sat
        in. Whatever of it those have not been told of yet is remembered and
        taken from the next figures that arrive."""
        self._writing()
        live = None if gone.sitting_key is None else self._live(gone.sitting_key)
        if live is not None:
            live.removed += gone.seconds
            if live.row is not None:
                self._x(
                    "UPDATE sitting SET active_s = max(0, active_s - ?) WHERE sitting_id = ?",
                    (gone.seconds, live.row),
                )
        per_day: dict[str, int] = {}
        for day, hour, seconds in gone.hours:
            per_day[day] = per_day.get(day, 0) + seconds
            self._take_from_hour(day, hour, seconds, owe=True)
        for day, seconds in per_day.items():
            self._x(
                "UPDATE day_summary SET active_s = max(0, active_s - ?), dirty = 1 WHERE day = ?",
                (seconds, day),
            )

    def _take_from_hour(self, day: str, hour: int, seconds: int, *, owe: bool) -> None:
        have = self._count("SELECT active_s FROM day_hour WHERE day = ? AND hour = ?", (day, hour))
        taken = min(have, seconds)
        if taken:
            self._x(
                "UPDATE day_hour SET active_s = active_s - ? WHERE day = ? AND hour = ?",
                (taken, day, hour),
            )
        if owe and seconds > taken:
            self._owe(day, hour, seconds - taken)

    def _owe(self, day: str, hour: int, seconds: int) -> None:
        debt = self._ram.debt
        debt[(day, hour)] = debt.pop((day, hour), 0) + seconds
        if len(debt) > _DEBTS:
            del debt[min(debt)]

    # -- Summaries --------------------------------------------------------------------

    def summarise_closed_days(self, today: str, now: int, limit: int = 31) -> int:
        """Write the summary of every closed day that is marked dirty, in
        SQL. Each figure is recomputed from its rows while they exist; where
        retention has already taken them, the stored figure stands. Returns
        the number of days done; call again while it equals ``limit``."""
        self._writing()
        return self._x(_SUMMARISE, (SUMMARY_VERSION, now, today, limit)).rowcount

    # -- Deleting -----------------------------------------------------------------------

    def carry_out(self, order: fg.Order, private: Collection[str] = ()) -> Deleted:
        """Carry out one delete. Must be inside ``write``: a delete is one
        transaction."""
        self._writing()
        kind = order.kind
        result = Deleted()
        if kind == fg.DAY and order.day is not None:
            self.delete_day(order.day)
        elif kind == fg.RANGE:
            self.delete_range(order.from_at, order.to_at, order.utc_offset_min)
        elif kind == fg.CHOICES:
            result = self.delete_choices(order.from_at, order.to_at)
        elif kind == fg.CATEGORY and order.category is not None:
            self.delete_category(Category(order.category))
        elif kind == fg.APP and order.bundle_id is not None:
            self.delete_app(order.bundle_id)
        elif kind == fg.RECORD and order.table is not None and order.row_id is not None:
            result = self.delete_record(order.table, order.row_id)
        elif kind == fg.PRIVATE:
            self.delete_private(private)
        elif kind == fg.LEGACY:
            self.delete_legacy_counts()
        else:
            result = Deleted(done=False)
        return result

    def _after_delete(self) -> None:
        """Rows went: forget which sittings of this run had one, and how
        many stint rows each day holds."""
        self._ram.stint_rows.clear()
        for live in self._ram.sittings.values():
            if live.row is not None and not self._count(
                "SELECT 1 FROM sitting WHERE sitting_id = ?", (live.row,)
            ):
                live.row = None
            for app_id in [a for a in live.waiting if not self._has("app", "app_id", a)]:
                del live.waiting[app_id]
            live.stint_rows = [r for r in live.stint_rows if self._has("app_stint", "stint_id", r)]
            live.answer_rows = [
                r for r in live.answer_rows if self._has("interaction", "interaction_id", r)
            ]
        self._tidy_apps()

    def _tidy_apps(self) -> None:
        """After rows went: an app left with nothing (no time, no answer, no
        preference, no history) loses its row, and every other app's first
        and last day are worked out again from what is left, so that neither
        goes on naming a day that was deleted."""
        self._x(_ORPHANS)
        self._x(_APP_SPANS)

    def _has(self, table: str, key: str, row_id: int) -> bool:
        return bool(self._count(f"SELECT 1 FROM {table} WHERE {key} = ?", (row_id,)))

    def delete_day(self, day: str) -> None:
        """A day: its sittings, stints, answers, preference history and all
        its totals. A sitting or stint of the day before that runs into it
        is cut off where the day starts."""
        self._writing()
        for table in (
            "app_stint",
            "sitting",
            "interaction",
            "preference_event",
            "day_summary",
            "day_hour",
            "day_app",
            "hour_app",
        ):
            self._x(f"DELETE FROM {table} WHERE day = ?", (day,))
        start = _DAY_START.format(day="?1", offset="utc_offset_min")
        self._scale_apps(
            f"{start} - started_at",
            f"day < ?1 AND day >= ?2 AND ended_at > {start} AND started_at < {start}",
            (day, _shift(day, -3)),
        )
        for table in ("sitting", "app_stint"):
            self._x(
                f"UPDATE {table} SET active_s = active_s * ({start} - started_at) "
                f"/ (ended_at - started_at), ended_at = {start} "
                f"WHERE day < ?1 AND day >= ?2 AND ended_at > {start} AND started_at < {start}",
                (day, _shift(day, -3)),
            )
        for key in [k for k in self._ram.debt if k[0] == day]:
            del self._ram.debt[key]
        self._after_delete()

    def delete_range(self, from_at: int, to_at: int, utc_offset_min: int) -> None:
        """Everything observed in [from_at, to_at): answers and preference
        history in it, sittings and stints inside it (one that reaches out
        of it keeps the longer part outside), and the hourly figures of
        every local hour it touches."""
        self._writing()
        first, last = _utc_day(from_at, -3), _utc_day(to_at, 2)
        days = (first, last)
        for table in ("interaction", "preference_event"):
            self._x(
                f"DELETE FROM {table} WHERE at >= ? AND at < ? AND day BETWEEN ? AND ?",
                (from_at, to_at, *days),
            )
        for table in ("sitting", "app_stint"):
            self._cut_range(table, from_at, to_at, days)
        hour = _HOUR_START.format(offset="?1")
        touched = f"{hour} < ?3 AND {hour} + 3600 > ?2 AND day BETWEEN ?4 AND ?5"
        params = (utc_offset_min, from_at, to_at, *days)
        self._x(
            "UPDATE day_app SET active_s = max(0, day_app.active_s - x.s) FROM "
            f"(SELECT day, app_id, SUM(active_s) AS s FROM hour_app WHERE {touched} "
            "GROUP BY day, app_id) x WHERE x.day = day_app.day AND x.app_id = day_app.app_id",
            params,
        )
        self._x(f"DELETE FROM hour_app WHERE {touched}", params)
        self._x(f"DELETE FROM day_hour WHERE {touched}", params)
        self._x(
            "DELETE FROM day_app WHERE day BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM "
            "hour_app h WHERE h.day = day_app.day AND h.app_id = day_app.app_id)",
            days,
        )
        low = memory_day(max(from_at, 0), utc_offset_min)
        high = memory_day(min(max(to_at - 1, 0), 4_000_000_000), utc_offset_min)
        self._x("DELETE FROM day_summary WHERE day BETWEEN ? AND ?", (low, high))
        self._restart_summaries(low, high)
        for key in [k for k in self._ram.debt if low <= k[0] <= high]:
            del self._ram.debt[key]
        self._after_delete()

    def _scale_apps(self, part: str, where: str, params: tuple[object, ...]) -> None:
        """The app time of each sitting about to be cut, scaled as the
        sitting is: ``part`` is the length of it that stays."""
        self._x(
            "UPDATE sitting_app SET active_s = sitting_app.active_s * x.part / x.whole FROM "
            f"(SELECT sitting_id, {part} AS part, ended_at - started_at AS whole FROM sitting "
            f"WHERE {where}) x WHERE x.sitting_id = sitting_app.sitting_id",
            params,
        )

    def _cut_range(self, table: str, from_at: int, to_at: int, days: tuple[str, str]) -> None:
        between = "day BETWEEN ?3 AND ?4"
        params = (from_at, to_at, *days)
        self._x(
            f"DELETE FROM {table} WHERE started_at >= ?1 AND ended_at <= ?2 AND {between}", params
        )
        head = (
            "started_at < ?1 AND ended_at > ?1 "
            f"AND (ended_at <= ?2 OR (?1 - started_at) > (ended_at - ?2)) AND {between}"
        )
        tail = f"ended_at > ?2 AND started_at < ?2 AND {between}"
        if table == "sitting":
            self._scale_apps("?1 - started_at", head, params)
        self._x(
            f"UPDATE {table} SET active_s = active_s * (?1 - started_at) / (ended_at - started_at),"
            f" ended_at = ?1 WHERE {head}",
            params,
        )
        if table == "sitting":
            self._scale_apps("ended_at - ?2", tail, params)
        self._x(
            f"UPDATE {table} SET active_s = active_s * (ended_at - ?2) / (ended_at - started_at), "
            f"started_at = ?2, day = {_DAY_OF.format(at='?2')} WHERE {tail}",
            params,
        )

    def _restart_summaries(self, low: str, high: str) -> None:
        """Days whose summary was deleted but which still hold rows get an
        empty one marked dirty, to be recomputed from what is left."""
        self._x(
            "INSERT OR IGNORE INTO day_summary(day, utc_offset_min, active_s, observed_s, "
            "sittings, longest_sitting_s, answered, dirty, capped, summary_version, computed_at) "
            "SELECT day, MIN(utc_offset_min), 0, 0, 0, 0, 0, 1, 0, ?1, 0 FROM ("
            "SELECT day, utc_offset_min FROM sitting WHERE day BETWEEN ?2 AND ?3 "
            "UNION ALL SELECT day, utc_offset_min FROM interaction WHERE day BETWEEN ?2 AND ?3 "
            "UNION ALL SELECT day, 0 FROM day_hour WHERE day BETWEEN ?2 AND ?3"
            ") GROUP BY day",
            (SUMMARY_VERSION, low, high),
        )

    def delete_choices(self, from_at: int, to_at: int) -> Deleted:
        """Answers and preference changes of a range: the answers, the
        history, and every preference that was stated in the range. A
        preference stated then is itself a change of that range, and its
        row says when it was stated. One stated before the range stays."""
        self._writing()
        first = _utc_day(from_at, -3)
        for table in ("interaction", "preference_event"):
            self._x(
                f"DELETE FROM {table} WHERE at >= ? AND at < ? AND day >= ?",
                (from_at, to_at, first),
            )
        stated = "stated_at >= ? AND stated_at < ?"
        preferences = tuple(p.key for p in self._preferences(f"WHERE p.{stated}", (from_at, to_at)))
        self._x(f"DELETE FROM preference WHERE {stated}", (from_at, to_at))
        self._x(
            "UPDATE day_summary SET answered = (SELECT COUNT(*) FROM interaction i "
            "WHERE i.day = day_summary.day) WHERE day >= ?",
            (first,),
        )
        self._ram.last_setting.clear()
        self._after_delete()
        return Deleted(preferences=preferences)

    def delete_category(self, category: Category) -> None:
        """All rows of one of the user's three choices, and what was derived
        from them."""
        self._writing()
        if category is Category.ANSWERS:
            for table in ("interaction", "preference", "preference_event", "legacy_reply_count"):
                self._x(f"DELETE FROM {table}")
            self._x("UPDATE day_summary SET answered = 0")
            self._ram.last_setting.clear()
        elif category is Category.ACTIVITY:
            for table in ("sitting", "day_hour", "day_summary"):
                self._x(f"DELETE FROM {table}")
            self._restart_summaries("0000-00-00", "9999-99-99")
            self._ram.debt.clear()
        else:
            self._x("DELETE FROM app")
        self._after_delete()

    def bundle_of(self, app_id: int) -> str | None:
        """The identifier of the app with this record number, if there is one."""
        found = self._one("SELECT bundle_id FROM app WHERE app_id = ?", (app_id,))
        return found if isinstance(found, str) else None

    def delete_app(self, bundle_id: str) -> bool:
        """One app, and every second of it in every total."""
        self._writing()
        app_id = self._one("SELECT app_id FROM app WHERE bundle_id = ?", (bundle_id.lower(),))
        if not isinstance(app_id, int):
            return False
        self._remove_app(app_id)
        self._after_delete()
        return True

    def delete_private(self, bundle_ids: Collection[str]) -> int:
        """The sweep: every app on the private list leaves every table, with
        its time. Returns how many apps went."""
        self._writing()
        private = {b.lower() for b in bundle_ids}
        listed = [
            int(app_id)
            for app_id, bundle_id in self._x("SELECT app_id, bundle_id FROM app").fetchall()
            if bundle_id in private
        ]
        for app_id in listed:
            self._remove_app(app_id)
        if listed:
            self._after_delete()
        return len(listed)

    def has_private(self, bundle_ids: Collection[str]) -> bool:
        """Whether the sweep has anything to do."""
        private = {b.lower() for b in bundle_ids}
        return any(row[0] in private for row in self._x("SELECT bundle_id FROM app").fetchall())

    def _remove_app(self, app_id: int) -> None:
        """Delete an app exactly. Before the cascade removes its per-sitting,
        per-hour and per-day rows, their seconds are taken out of the
        sittings, hours and days they were counted in (never below zero).
        After this no figure in the file holds any time of that app."""
        for live in self._ram.sittings.values():
            if live.row is not None:
                live.removed += self._count(
                    "SELECT active_s FROM sitting_app WHERE sitting_id = ? AND app_id = ?",
                    (live.row, app_id),
                )
            live.removed += live.waiting.pop(app_id, (0, 0))[0]
        if self._ram.sittings:
            # A sitting of this run may not have reported all its hours yet.
            # Where an hour holds less than the app's time in it, the rest is
            # taken from the figures that are still to come.
            owed = self._x(
                "SELECT ha.day, ha.hour, ha.active_s - COALESCE(dh.active_s, 0) FROM hour_app ha "
                "LEFT JOIN day_hour dh ON dh.day = ha.day AND dh.hour = ha.hour "
                "WHERE ha.app_id = ? AND ha.active_s > COALESCE(dh.active_s, 0) "
                "AND ha.day >= (SELECT COALESCE(date(MAX(day), '-1 day'), '') FROM day_hour) "
                "ORDER BY ha.day DESC, ha.hour DESC LIMIT ?",
                (app_id, _DEBTS),
            ).fetchall()
            for day, hour, seconds in owed:
                self._owe(str(day), int(hour), int(seconds))
        self._x(
            "UPDATE sitting SET active_s = max(0, sitting.active_s - sa.active_s) "
            "FROM sitting_app sa WHERE sa.sitting_id = sitting.sitting_id AND sa.app_id = ?",
            (app_id,),
        )
        self._x(
            "UPDATE day_hour SET active_s = max(0, day_hour.active_s - ha.active_s) "
            "FROM hour_app ha WHERE ha.day = day_hour.day AND ha.hour = day_hour.hour "
            "AND ha.app_id = ?",
            (app_id,),
        )
        self._x(
            "UPDATE day_summary SET active_s = max(0, day_summary.active_s - da.active_s), "
            "dirty = 1 FROM day_app da WHERE da.day = day_summary.day AND da.app_id = ?",
            (app_id,),
        )
        # The longest sitting: from the sittings that are left while there are
        # any. Where retention has taken them it cannot be known how much of
        # the stored figure was this app, so all of the app's time that day
        # is taken out of it.
        self._x(
            "UPDATE day_summary SET longest_sitting_s = COALESCE("
            "(SELECT MAX(s.active_s) FROM sitting s WHERE s.day = day_summary.day), "
            "max(0, min(day_summary.active_s, day_summary.longest_sitting_s - da.active_s))) "
            "FROM day_app da WHERE da.day = day_summary.day AND da.app_id = ? "
            "AND day_summary.computed_at > 0",  # a day never summarised has no figure yet
            (app_id,),
        )
        self._x("DELETE FROM app WHERE app_id = ?", (app_id,))

    def delete_record(self, table: str, row_id: int) -> Deleted:
        """One row. The totals it was counted in are reduced by its amount."""
        self._writing()
        if table not in fg.RECORD_TABLES:
            return Deleted(done=False)
        preferences: tuple[PreferenceKey, ...] = ()
        if table == "app":
            preferences = tuple(p.key for p in self._preferences("WHERE p.app_id = ?", (row_id,)))
            self._remove_app(row_id)
        elif table == "app_stint":
            self._delete_stint(row_id)
        elif table == "sitting":
            self._delete_sitting(row_id)
        elif table == "interaction":
            self._x(
                "UPDATE day_summary SET answered = max(0, answered - 1) WHERE day = "
                "(SELECT day FROM interaction WHERE interaction_id = ?)",
                (row_id,),
            )
            self._x("DELETE FROM interaction WHERE interaction_id = ?", (row_id,))
        elif table == "preference":
            preferences = tuple(p.key for p in self._preferences("WHERE p.pref_id = ?", (row_id,)))
            self._x("DELETE FROM preference WHERE pref_id = ?", (row_id,))
        else:
            self._x("DELETE FROM preference_event WHERE event_id = ?", (row_id,))
            self._ram.last_setting.clear()
        self._after_delete()
        return Deleted(preferences=preferences)

    def _delete_stint(self, stint_id: int) -> None:
        row = self._x(
            "SELECT app_id, sitting_id, day, started_at, ended_at, utc_offset_min, active_s "
            "FROM app_stint WHERE stint_id = ?",
            (stint_id,),
        ).fetchone()
        if row is None:
            return
        app_id, sitting_id, day, started_at, ended_at, offset, seconds = row
        shares = fg.hour_shares(Span(started_at, ended_at, offset, day), seconds)
        per_day: dict[str, int] = {day: 0}
        for share_day, hour, part in shares:
            per_day[share_day] = per_day.get(share_day, 0) + part
            self._x(
                "UPDATE hour_app SET active_s = max(0, active_s - ?) "
                "WHERE day = ? AND hour = ? AND app_id = ?",
                (part, share_day, hour, app_id),
            )
            self._take_from_hour(share_day, hour, part, owe=bool(self._ram.sittings))
        for share_day, part in per_day.items():
            self._x(
                "UPDATE day_app SET active_s = max(0, active_s - ?), stints = max(0, stints - ?) "
                "WHERE day = ? AND app_id = ?",
                (part, int(share_day == day), share_day, app_id),
            )
            self._x(
                "UPDATE day_summary SET active_s = max(0, active_s - ?), dirty = 1 WHERE day = ?",
                (part, share_day),
            )
        self._x("DELETE FROM hour_app WHERE app_id = ? AND active_s = 0", (app_id,))
        self._x("DELETE FROM day_app WHERE app_id = ? AND active_s = 0 AND stints = 0", (app_id,))
        if sitting_id is not None:
            self._shrink_sitting(sitting_id, app_id, seconds)
        self._x("DELETE FROM app_stint WHERE stint_id = ?", (stint_id,))

    def _shrink_sitting(self, sitting_id: int, app_id: int, seconds: int) -> None:
        self._x(
            "UPDATE sitting_app SET active_s = max(0, active_s - ?), stints = max(0, stints - 1) "
            "WHERE sitting_id = ? AND app_id = ?",
            (seconds, sitting_id, app_id),
        )
        self._x(
            "DELETE FROM sitting_app WHERE app_id = ? AND active_s = 0 AND stints = 0", (app_id,)
        )
        self._x(
            "UPDATE sitting SET active_s = max(0, active_s - ?) WHERE sitting_id = ?",
            (seconds, sitting_id),
        )
        for live in self._ram.sittings.values():
            if live.row == sitting_id:
                live.removed += seconds

    def _delete_sitting(self, sitting_id: int) -> None:
        row = self._x(
            "SELECT day, started_at, ended_at, utc_offset_min, active_s FROM sitting "
            "WHERE sitting_id = ?",
            (sitting_id,),
        ).fetchone()
        if row is None:
            return
        day, started_at, ended_at, offset, seconds = row
        at = Span(started_at, ended_at, offset, day)
        watched = fg.hour_shares(at, ended_at - started_at)
        per_day: dict[str, tuple[int, int]] = {}
        for (share_day, hour, part), (_, _, elapsed) in zip(
            fg.hour_shares(at, seconds), watched, strict=True
        ):
            had = per_day.get(share_day, (0, 0))
            per_day[share_day] = (had[0] + part, had[1] + elapsed)
            self._x(
                "UPDATE day_hour SET active_s = max(0, active_s - ?), "
                "observed_s = max(0, observed_s - ?) WHERE day = ? AND hour = ?",
                (part, elapsed, share_day, hour),
            )
        self._x("DELETE FROM sitting WHERE sitting_id = ?", (sitting_id,))
        for share_day, (part, elapsed) in per_day.items():
            self._x(
                "UPDATE day_summary SET active_s = max(0, active_s - ?), "
                "observed_s = max(0, observed_s - ?), dirty = 1 WHERE day = ?",
                (part, elapsed, share_day),
            )
        self._x(
            "UPDATE day_summary SET sittings = max(0, sittings - 1), dirty = 1, "
            "longest_sitting_s = COALESCE("
            "(SELECT MAX(s.active_s) FROM sitting s WHERE s.day = day_summary.day), "
            "CASE WHEN sittings <= 1 THEN 0 ELSE longest_sitting_s END) WHERE day = ?",
            (day,),
        )
        for live in self._ram.sittings.values():
            if live.row == sitting_id:
                live.gone = True

    def delete_legacy_counts(self) -> None:
        """The counts imported from the older reply-count file."""
        self._writing()
        self._x("DELETE FROM legacy_reply_count")

    # -- Retention --------------------------------------------------------------------

    def clock_ok(self, now: int) -> bool:
        """False when the clock is more than seven days from the last flush.
        A wrong system clock would otherwise make the purge erase everything."""
        last = self._meta_int("last_flush_at")
        return last is None or abs(now - last) <= CLOCK_GUARD_S

    def purge_step(self, today: str, settings: MemorySettings, limit: int = PURGE_CHUNK) -> int:
        """Delete one chunk of rows that are past their retention. Returns
        the number deleted; 0 when nothing is left to purge. Must be inside
        ``write``; summarise the closed days first."""
        self._writing()
        activity = _shift(today, -settings.retain_activity_days)
        summaries = _shift(today, -settings.retain_summaries_days)
        plan: tuple[tuple[str, str], ...] = (
            ("app_stint", activity),
            ("sitting", activity),
            ("day_hour", activity),
            ("hour_app", activity),
            ("interaction", _shift(today, -settings.retain_answers_days)),
            ("preference_event", _shift(today, -settings.retain_history_days)),
            ("day_app", summaries),
            ("day_summary", summaries),
        )
        for table, before in plan:
            keys = ", ".join(_KEYS[table])
            gone = self._x(
                f"DELETE FROM {table} WHERE ({keys}) IN "
                f"(SELECT {keys} FROM {table} WHERE day < ? LIMIT ?)",
                (before, limit),
            ).rowcount
            if gone:
                self._ram.stint_rows.clear()
                return gone
        return 0

    def trim_oldest(self, today: str, limit: int = PURGE_CHUNK) -> int:
        """The file is too large: the oldest sittings and stints of closed
        days go first. Returns the number of rows deleted."""
        self._writing()
        gone = 0
        for table, key in (("app_stint", "stint_id"), ("sitting", "sitting_id")):
            gone += self._x(
                f"DELETE FROM {table} WHERE {key} IN "
                f"(SELECT {key} FROM {table} WHERE day < ? ORDER BY {key} LIMIT ?)",
                (today, limit),
            ).rowcount
        return gone

    def remove_orphan_apps(self) -> int:
        """After a purge: apps left with nothing go, and the others' first
        and last day follow what is left. Returns how many apps went."""
        self._writing()
        gone = self._x(_ORPHANS).rowcount
        self._x(_APP_SPANS)
        return gone

    def vacuum_step(self, pages: int = VACUUM_PAGES) -> bool:
        """Give up to ``pages`` free pages back to the disk. True while more
        are left. Freed pages were already zeroed (secure_delete)."""
        self._guard()
        if not self._count("PRAGMA freelist_count"):
            return False
        self._x(f"PRAGMA incremental_vacuum({int(pages)})").fetchall()
        return self._count("PRAGMA freelist_count") > 0

    def used_bytes(self) -> int:
        """The size of what the file holds, free pages not counted."""
        pages = self._count("PRAGMA page_count") - self._count("PRAGMA freelist_count")
        return pages * self._count("PRAGMA page_size")

    def file_bytes(self) -> int:
        return self._count("PRAGMA page_count") * self._count("PRAGMA page_size")

    # -- The older reply counts ---------------------------------------------------------

    def import_legacy_counts(self, rows: Iterable[tuple[str, str, int]], now: int) -> bool:
        """Bring the older reply counts in, once. A marker in the
        bookkeeping table makes a second import do nothing; returns False
        then. Must be inside ``write``."""
        self._writing()
        if self._one("SELECT value FROM meta WHERE key = 'legacy_import'") is not None:
            return False
        for topic, outcome, count in rows:
            self._x(
                "INSERT INTO legacy_reply_count(topic, outcome, count, imported_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(topic, outcome) DO UPDATE SET "
                "count = count + excluded.count",
                (topic, outcome, count, now),
            )
        self._set_meta("legacy_import", "done")
        return True

    def legacy_counts(self) -> dict[tuple[str, str], int]:
        rows = self._x("SELECT topic, outcome, count FROM legacy_reply_count").fetchall()
        return {(str(t), str(o)): int(c) for t, o, c in rows}

    def legacy_imported(self) -> bool:
        return self._one("SELECT value FROM meta WHERE key = 'legacy_import'") is not None

    # -- Reading ------------------------------------------------------------------------

    def _preferences(
        self, where: str = "", params: Sequence[object] = ()
    ) -> list[StoredPreference]:
        rows = self._x(
            "SELECT p.subject_kind, p.attribute, p.topic, a.bundle_id, p.value, p.stated_at "
            f"FROM preference p LEFT JOIN app a ON a.app_id = p.app_id {where} ORDER BY p.pref_id",
            params,
        ).fetchall()
        return [
            StoredPreference(PreferenceKey(kind, attribute, topic, bundle_id), value, stated_at)
            for kind, attribute, topic, bundle_id, value, stated_at in rows
        ]

    def stated_preferences(self) -> list[StoredPreference]:
        """The current stated preferences, for the copy the service keeps."""
        return self._preferences()

    def day_summary(self, day: str, now: int) -> tuple[Mapping[str, object], ...]:
        """A day's summary: the stored one when it is final, otherwise the
        figures as they stand now. Empty when the day holds nothing."""
        stored = self._rows("SELECT * FROM day_summary WHERE day = ? AND dirty = 0", (day,))
        if stored:
            return stored
        known = self._one(
            "SELECT 1 WHERE EXISTS (SELECT 1 FROM day_summary WHERE day = ?1) "
            "OR EXISTS (SELECT 1 FROM sitting WHERE day = ?1) "
            "OR EXISTS (SELECT 1 FROM interaction WHERE day = ?1)",
            (day,),
        )
        if known is None:
            return ()
        return self._rows(_SUMMARY_NOW, (SUMMARY_VERSION, now, day))

    def app_usage(self, since_day: str, limit: int) -> tuple[Mapping[str, object], ...]:
        """App time per day since ``since_day``: one ``day_app`` row with its
        app per day and app, the newest day and the most time first."""
        return self._rows(
            "SELECT d.day AS day, d.app_id AS app_id, a.bundle_id AS bundle_id, "
            "a.category AS category, d.active_s AS active_s, d.stints AS stints "
            "FROM day_app d JOIN app a ON a.app_id = d.app_id "
            "WHERE d.day >= ? ORDER BY d.day DESC, d.active_s DESC, d.app_id LIMIT ?",
            (since_day, _page(limit)),
        )

    def recent_answers(
        self, since_at: int, topic: str | None, limit: int
    ) -> tuple[Mapping[str, object], ...]:
        select = (
            "SELECT i.*, a.bundle_id AS bundle_id FROM interaction i "
            "LEFT JOIN app a ON a.app_id = i.app_id "
        )
        if topic is not None:
            return self._rows(
                select + "WHERE i.topic = ? AND i.at >= ? "
                "ORDER BY i.at DESC, i.interaction_id DESC LIMIT ?",
                (topic, since_at, _page(limit)),
            )
        return self._rows(
            select + "WHERE i.day >= ? AND i.at >= ? "
            "ORDER BY i.at DESC, i.interaction_id DESC LIMIT ?",
            (_utc_day(since_at, -3), since_at, _page(limit)),
        )

    def preferences(self) -> tuple[Mapping[str, object], ...]:
        return self._rows(
            "SELECT p.pref_id AS pref_id, p.subject_kind AS subject_kind, p.topic AS topic, "
            "a.bundle_id AS bundle_id, p.attribute AS attribute, p.value AS value, "
            "p.stated_at AS stated_at, p.utc_offset_min AS utc_offset_min, p.source AS source "
            "FROM preference p LEFT JOIN app a ON a.app_id = p.app_id ORDER BY p.pref_id"
        )

    def table_page(self, table: str, offset: int, limit: int) -> tuple[Mapping[str, object], ...]:
        """One page of one table, every column, in key order. The table name
        comes from the allowlist or the page is refused."""
        if table not in _KEYS:
            raise ValueError("not a table of the memory file")
        keys = ", ".join(_KEYS[table])
        return self._rows(
            f"SELECT * FROM {table} ORDER BY {keys} LIMIT ? OFFSET ?",
            (_page(limit), max(offset, 0)),
        )

    def counts(self) -> tuple[Mapping[str, object], ...]:
        """Rows per table (one row each: ``table``, ``rows``), then one row
        with the file's size and the oldest and newest day."""
        out: list[Mapping[str, object]] = [
            {"table": table, "rows": self._count(f"SELECT COUNT(*) FROM {table}")}
            for table in TABLES
        ]
        out.append(
            {
                "size_bytes": self.file_bytes(),
                "oldest_day": self._one("SELECT MIN(day) FROM day_summary"),
                "newest_day": self._one("SELECT MAX(day) FROM day_summary"),
            }
        )
        return tuple(out)

    def recall(self, today: str, now: int) -> tuple[Mapping[str, object], ...]:
        """What Moyena takes into a new run: yesterday's summary, the end of
        the last sitting, the current stated preferences. Each row says
        which table it is from under ``table``."""
        out: list[Mapping[str, object]] = []
        for row in self.day_summary(_shift(today, -1), now):
            out.append({"table": "day_summary", **row})
        last = self._rows(
            "SELECT sitting_id, day, started_at, ended_at, utc_offset_min, active_s, "
            "start_kind, end_reason FROM sitting ORDER BY ended_at DESC, sitting_id DESC LIMIT 1"
        )
        out.extend({"table": "sitting", **row} for row in last)
        out.extend({"table": "preference", **row} for row in self.preferences())
        return tuple(out)

    # -- Export and its round trip ----------------------------------------------------------

    def columns(self, table: str) -> tuple[str, ...]:
        if table not in _KEYS:
            raise ValueError("not a table of the memory file")
        return tuple(str(row[1]) for row in self._x(f"PRAGMA table_info({table})").fetchall())

    def slice_after(
        self, table: str, after: Sequence[object] | None, limit: int = 1000
    ) -> list[tuple[object, ...]]:
        """The next ``limit`` rows of ``table`` in key order, after the row
        whose key is ``after``. Each slice is a query of its own, so a write
        between two slices cannot disturb a cursor."""
        if table not in _KEYS:
            raise ValueError("not a table of the memory file")
        keys = ", ".join(_KEYS[table])
        if after is None:
            cursor = self._x(f"SELECT * FROM {table} ORDER BY {keys} LIMIT ?", (limit,))
        else:
            marks = ", ".join("?" for _ in _KEYS[table])
            cursor = self._x(
                f"SELECT * FROM {table} WHERE ({keys}) > ({marks}) ORDER BY {keys} LIMIT ?",
                (*after, limit),
            )
        return [tuple(row) for row in cursor.fetchmany(limit)]

    def key_of(self, table: str, row: Sequence[object]) -> tuple[object, ...]:
        names = self.columns(table)
        return tuple(row[names.index(key)] for key in _KEYS[table])

    def sequences(self) -> dict[str, int]:
        """The highest id ever given per table, so ids stay unused after a
        round trip."""
        rows = self._x("SELECT name, seq FROM sqlite_sequence ORDER BY name").fetchall()
        return {str(name): int(seq) for name, seq in rows}

    def load_table(
        self, table: str, columns: Sequence[str], rows: Iterable[Sequence[object]]
    ) -> None:
        """Put exported rows back, as they were. For the round-trip test."""
        self._writing()
        if table not in _KEYS or list(columns) != list(self.columns(table)):
            raise ValueError("not a table of the memory file")
        if table == "meta":
            self._x("DELETE FROM meta")
        marks = ", ".join("?" for _ in columns)
        self._conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)

    def load_sequences(self, sequences: Mapping[str, int]) -> None:
        self._writing()
        for table, seq in sequences.items():
            if table not in _KEYS:
                raise ValueError("not a table of the memory file")
            changed = self._x("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (seq, table))
            if not changed.rowcount:
                self._x("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, seq))


def _page(limit: int) -> int:
    return min(max(limit, 1), PAGE_LIMIT_MAX)


def _configure(conn: sqlite3.Connection) -> None:
    """The settings of every open. The two that deletion depends on are read
    back: without foreign keys a deleted app would keep its rows, and without
    secure_delete freed pages would keep their contents."""
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute(f"PRAGMA hard_heap_limit = {HEAP_LIMIT_BYTES}")
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA journal_mode = DELETE").fetchall()
    conn.execute(f"PRAGMA synchronous = {durability.SYNCHRONOUS}")
    conn.execute(f"PRAGMA fullfsync = {'ON' if durability.FULLFSYNC else 'OFF'}")
    conn.execute("PRAGMA secure_delete = ON").fetchall()
    conn.execute("PRAGMA foreign_keys = ON")
    held = (
        conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        and conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        and conn.execute("PRAGMA locking_mode").fetchone()[0] == "normal"
    )
    if not held:
        raise StoreUnavailableError("a safety setting of the memory file did not hold")


def _copy_private(source: Path, target: Path) -> None:
    """Copy ``source`` to ``target``, readable by the user alone, synced."""
    with contextlib.suppress(FileNotFoundError):
        target.unlink()
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(source, "rb") as handle:
            while chunk := handle.read(1 << 20):
                os.write(fd, chunk)
        os.fsync(fd)
    finally:
        os.close(fd)
