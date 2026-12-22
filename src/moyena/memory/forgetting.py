"""Forgetting: what keeps a deleted thing from coming back.

Three of the four mechanisms of the design live here; the fourth, the
generation, is a number the service raises.

* An ``Order`` is a delete in its absolute form: what the store carries out
  and what the marker file names.
* The ``Marker`` is the small synced file ``forget.pending``. An order is
  written to it before its delete starts and taken out when the delete has
  committed. One found at open is carried out before anything is read, so a
  delete survives a kill.
* A ``Tombstone`` is the same delete as a rule in the writer's RAM. Every
  event is checked against the rules inside the transaction that would write
  it, by ``Rules.apply``: it is dropped, or clipped to the part outside the
  deleted range. This is what stops a batch the writer already holds, or a
  sitting that began before the delete and ends after it.

Nothing here logs, and no error text or repr carries an app.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetLegacyCounts,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    HourDelta,
    MemoryEvent,
    PreferenceStated,
    PrivateTime,
    SettingChanged,
    SittingUpdate,
    StintFinished,
)

MARKER_NAME = "forget.pending"
WITHDRAWN_NAME = "consent.withdrawn"  # see ``note_withdrawal``
FOREVER = 2**62
_HOUR = 3600
_DAY = 86400
_DAY_STARTS_S = 4 * _HOUR
_MAX_HOURS = 49  # a stretch is never split into more pieces than two days of hours
_MAX_TOMBSTONES = 64
_MARKER_VERSION = 1
_BUNDLE_MAX = 255

EVERYTHING = "everything"
PRIVATE = "private"
DAY = "day"
RANGE = "range"
CATEGORY = "category"
APP = "app"
RECORD = "record"
CHOICES = "choices"
LEGACY = "legacy"
_KINDS = frozenset({EVERYTHING, PRIVATE, DAY, RANGE, CATEGORY, APP, RECORD, CHOICES, LEGACY})
RECORD_TABLES = frozenset(
    {"app", "sitting", "app_stint", "interaction", "preference", "preference_event"}
)


# -- Hours ------------------------------------------------------------------------


def day_start(day: str, utc_offset_min: int) -> int:
    """The UTC second at which memory day ``day`` starts (04:00 local)."""
    midnight = dt.datetime.fromisoformat(day).replace(tzinfo=dt.UTC)
    return int(midnight.timestamp()) + _DAY_STARTS_S - utc_offset_min * 60


def hour_start(day: str, hour: int, utc_offset_min: int) -> int:
    """The UTC second at which local hour ``hour`` of memory day ``day``
    starts. Hours 0 to 3 are the last hours of a memory day."""
    midnight = day_start(day, utc_offset_min) - _DAY_STARTS_S
    return midnight + hour * _HOUR + (_DAY if hour < _DAY_STARTS_S // _HOUR else 0)


def hour_shares(at: Span, seconds: int) -> tuple[tuple[str, int, int], ...]:
    """``seconds`` of a stretch, split across the local hours the stretch
    covers in proportion to elapsed time: (memory day, hour, seconds). The
    parts add up to ``seconds`` exactly, so what was added to the hourly and
    daily totals can be taken out again to the second."""
    offset = at.utc_offset_min * 60
    pieces: list[tuple[int, int]] = []
    cursor = at.from_at
    while cursor < at.to_at and len(pieces) < _MAX_HOURS:
        until = min(at.to_at, ((cursor + offset) // _HOUR + 1) * _HOUR - offset)
        pieces.append((cursor, until - cursor))
        cursor = until
    if not pieces:
        pieces.append((at.from_at, 1))
    total = sum(width for _, width in pieces)
    amount = max(seconds, 0)
    parts = [amount * width // total for _, width in pieces]
    # Largest remainder first, the earlier hour on a tie.
    order = sorted(range(len(pieces)), key=lambda i: (-(amount * pieces[i][1] % total), i))
    for i in order[: amount - sum(parts)]:
        parts[i] += 1
    out: list[tuple[str, int, int]] = []
    for (start, _), part in zip(pieces, parts, strict=True):
        local = start + offset
        out.append((memory_day(start, at.utc_offset_min), (local // _HOUR) % 24, part))
    return tuple(out)


# -- Orders -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Order:
    """A delete in absolute form. Times are a half-open range of UTC seconds.
    ``bundle_id`` is set only for an app the user asked to forget; the sweep
    of private apps is named by its kind alone, never by an app."""

    kind: str
    day: str | None = None
    from_at: int = -FOREVER
    to_at: int = FOREVER
    utc_offset_min: int = 0
    category: str | None = None
    bundle_id: str | None = field(default=None, repr=False)
    table: str | None = None
    row_id: int | None = None

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {"kind": self.kind}
        for name in ("day", "category", "bundle_id", "table", "row_id"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.kind in (RANGE, CHOICES):
            out.update(from_at=self.from_at, to_at=self.to_at, utc_offset_min=self.utc_offset_min)
        return out


def order_for(  # noqa: PLR0911 (one return per scope)
    scope: ForgetScope, issued_at: int, utc_offset_min: int
) -> Order:
    """The order that carries out ``scope``, issued at ``issued_at``."""
    if isinstance(scope, ForgetDay):
        return Order(DAY, day=scope.day)
    if isinstance(scope, ForgetRange):
        return Order(
            RANGE, from_at=scope.from_at, to_at=scope.to_at + 1, utc_offset_min=utc_offset_min
        )
    if isinstance(scope, ForgetCategory):
        return Order(CATEGORY, category=scope.category.value)
    if isinstance(scope, ForgetApp):
        return Order(APP, bundle_id=scope.bundle_id.lower())
    if isinstance(scope, ForgetRecord):
        return Order(RECORD, table=scope.table, row_id=scope.row_id)
    if isinstance(scope, ForgetRecentChoices):
        start = issued_at - max(scope.days, 0) * _DAY
        return Order(CHOICES, from_at=start, to_at=issued_at + 1, utc_offset_min=utc_offset_min)
    if isinstance(scope, ForgetLegacyCounts):
        return Order(LEGACY)
    if isinstance(scope, ForgetEverything):
        return Order(EVERYTHING)
    raise TypeError("not a forget scope")


def _is_day(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _order_from_json(raw: object) -> Order:
    """An order read back from the marker. Anything not exactly as written
    raises ``ValueError``."""
    if not isinstance(raw, dict) or raw.get("kind") not in _KINDS:
        raise ValueError("not an order")
    kind = str(raw["kind"])
    day, category, bundle_id = raw.get("day"), raw.get("category"), raw.get("bundle_id")
    table, row_id = raw.get("table"), raw.get("row_id")
    from_at, to_at = raw.get("from_at", -FOREVER), raw.get("to_at", FOREVER)
    offset = raw.get("utc_offset_min", 0)
    checks = (
        (kind == DAY) == (day is not None) and (day is None or _is_day(day)),
        (kind == CATEGORY) == (category is not None)
        and (category is None or category in {c.value for c in Category}),
        (kind == APP) == (bundle_id is not None)
        and (
            bundle_id is None
            or (
                isinstance(bundle_id, str)
                and 0 < len(bundle_id) <= _BUNDLE_MAX
                and bundle_id == bundle_id.lower()
            )
        ),
        (kind == RECORD) == (table is not None)
        and (table is None or (table in RECORD_TABLES and _whole(row_id))),
        _whole(from_at) and _whole(to_at) and _whole(offset),
    )
    if not all(checks):
        raise ValueError("not an order")
    assert isinstance(from_at, int) and isinstance(to_at, int) and isinstance(offset, int)
    return Order(
        kind,
        day=day if isinstance(day, str) else None,
        from_at=from_at,
        to_at=to_at,
        utc_offset_min=offset,
        category=category if isinstance(category, str) else None,
        bundle_id=bundle_id if isinstance(bundle_id, str) else None,
        table=table if isinstance(table, str) else None,
        row_id=row_id if isinstance(row_id, int) else None,
    )


# -- The durable marker -------------------------------------------------------------


def _sync_folder(folder: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Marker:
    """The file that makes a delete survive a kill. It lists the orders whose
    delete has started and not yet committed; it does not exist while there
    are none. Written to a temporary file, synced, renamed over the old one,
    and the folder synced, so it is never seen half written."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._path = folder / MARKER_NAME
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def pending(self) -> tuple[Order, ...]:
        """The orders a previous run did not finish. A marker that cannot be
        read is taken to say "everything": a delete is never lost, and the
        only one that covers whatever it said is the widest."""
        with self._lock:
            return self._read()

    def add(self, order: Order) -> None:
        """Name ``order`` before its delete starts. Raises ``OSError``."""
        with self._lock:
            held = self._read()
            if order not in held:
                self._write((*held, order))

    def remove(self, order: Order) -> None:
        """Its delete has committed."""
        with self._lock:
            held = self._read()
            if order in held:
                self._write(tuple(o for o in held if o != order))

    def clear(self) -> None:
        with self._lock:
            self._write(())

    def _read(self) -> tuple[Order, ...]:
        with contextlib.suppress(OSError):
            (self._folder / (MARKER_NAME + ".tmp")).unlink()  # a write that never finished
        try:
            data = self._path.read_bytes()
        except FileNotFoundError:
            return ()
        except OSError:
            return (Order(EVERYTHING),)
        try:
            raw = json.loads(data.decode("utf-8"))
            if not isinstance(raw, dict) or raw.get("v") != _MARKER_VERSION:
                raise ValueError("not a marker")
            orders = raw["orders"]
            if not isinstance(orders, list):
                raise ValueError("not a marker")
            return tuple(_order_from_json(item) for item in orders)
        except (ValueError, KeyError):
            return (Order(EVERYTHING),)

    def _write(self, orders: tuple[Order, ...]) -> None:
        if not orders:
            with contextlib.suppress(FileNotFoundError):
                self._path.unlink()
            _sync_folder(self._folder)
            return
        body = json.dumps({"v": _MARKER_VERSION, "orders": [o.to_json() for o in orders]})
        tmp = self._folder / (MARKER_NAME + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, body.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self._path)
        _sync_folder(self._folder)


# -- The end of the agreement ---------------------------------------------------------
#
# The user's agreement is stored in the memory file and ends when memory is
# turned off. A file that cannot be opened just then cannot be told, so an
# empty note beside it says that the agreement has ended; whoever opens the
# file next ends it there and removes the note. A file of its own, not an
# order in the marker: an older Moyena takes an order it does not know for
# "delete everything".


def note_withdrawal(folder: Path) -> None:
    """The agreement has ended and the file could not be told. ``OSError``."""
    fd = os.open(folder / WITHDRAWN_NAME, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _sync_folder(folder)


def withdrawal_noted(folder: Path) -> bool:
    return (folder / WITHDRAWN_NAME).exists()


def drop_withdrawal(folder: Path) -> None:
    """The file has been told, or is gone."""
    with contextlib.suppress(FileNotFoundError):
        (folder / WITHDRAWN_NAME).unlink()
        _sync_folder(folder)


# -- Tombstones ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tombstone:
    """A delete as a rule for events still on their way. ``seq`` orders it
    among the submits: an event submitted before it is covered by the whole
    scope; one submitted after it only where it reaches back before
    ``issued_at``."""

    seq: int
    issued_at: int
    kind: str
    day: str | None = None
    from_at: int = -FOREVER
    to_at: int = FOREVER
    category: Category | None = None
    bundle_id: str | None = field(default=None, repr=False)

    def bounds(self, seq: int, utc_offset_min: int) -> tuple[int, int]:
        """The half-open range of UTC seconds this rule covers for an event
        with number ``seq`` and that offset."""
        low, high = self.from_at, self.to_at
        if self.kind == DAY and self.day is not None:
            low = day_start(self.day, utc_offset_min)
            high = low + _DAY
        if seq > self.seq:
            high = min(high, self.issued_at)
        return low, high


def tombstone_for(  # noqa: PLR0911 (one return per scope)
    scope: ForgetScope, seq: int, issued_at: int
) -> Tombstone | None:
    """The rule a delete leaves behind, or None when it needs none (a single
    record is a stored row; nothing on its way can be that row)."""
    if isinstance(scope, ForgetEverything):
        return Tombstone(seq, issued_at, EVERYTHING)
    if isinstance(scope, ForgetDay):
        return Tombstone(seq, issued_at, DAY, day=scope.day)
    if isinstance(scope, ForgetRange):
        return Tombstone(seq, issued_at, RANGE, from_at=scope.from_at, to_at=scope.to_at + 1)
    if isinstance(scope, ForgetCategory):
        return Tombstone(seq, issued_at, CATEGORY, category=scope.category)
    if isinstance(scope, ForgetApp):
        return Tombstone(seq, issued_at, APP, bundle_id=scope.bundle_id.lower())
    if isinstance(scope, ForgetRecentChoices):
        start = issued_at - max(scope.days, 0) * _DAY
        return Tombstone(seq, issued_at, CHOICES, from_at=start)
    if isinstance(scope, ForgetLegacyCounts):
        return Tombstone(seq, issued_at, LEGACY)  # stops an import that is still on its way
    return None


@dataclass(frozen=True, slots=True)
class AppTime:
    """App time that must leave the totals around it: the seconds of one
    app's stint that was dropped because the app was forgotten or is private.
    It names no app; only where the time sat."""

    sitting_key: int | None
    seconds: int
    hours: tuple[tuple[str, int, int], ...]  # (memory day, hour, seconds)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What may be written of an event. ``event`` None: nothing. ``history``
    False: the preference itself, without a row in its history. ``removed``:
    time to take out of the totals around a dropped stint."""

    event: MemoryEvent | None = field(repr=False)  # it may name an app
    history: bool = True
    removed: tuple[AppTime, ...] = ()


@dataclass(slots=True)
class AppTotals:
    """Stints whose rows were given up because the queue was full. Their
    time is kept, to the second, for the per-sitting, hourly and daily
    totals of the app."""

    bundle_id: str = field(repr=False)
    app_category: str
    sitting_key: int | None
    utc_offset_min: int
    first_day: str
    last_day: str
    stints: dict[str, int] = field(default_factory=dict)  # memory day -> count
    hours: dict[tuple[str, int], int] = field(default_factory=dict)

    def add(self, stint: StintFinished) -> None:
        self.first_day = min(self.first_day, stint.span.day)
        self.last_day = max(self.last_day, stint.span.day)
        self.stints[stint.span.day] = self.stints.get(stint.span.day, 0) + 1
        for day, hour, seconds in hour_shares(stint.span, stint.active_s):
            self.hours[(day, hour)] = self.hours.get((day, hour), 0) + seconds

    @property
    def seconds(self) -> int:
        return sum(self.hours.values())


def totals_of(stint: StintFinished) -> AppTotals:
    out = AppTotals(
        stint.bundle_id,
        stint.app_category,
        stint.sitting_key,
        stint.span.utc_offset_min,
        stint.span.day,
        stint.span.day,
    )
    out.add(stint)
    return out


def _clip(at: Span, low: int, high: int) -> tuple[int, int] | None:
    """The part of ``at`` outside [low, high): the whole of it, None, or the
    longer of the two parts left (the later on a tie)."""
    if at.to_at == at.from_at:
        return None if low <= at.from_at < high else (at.from_at, at.to_at)
    if at.to_at <= low or at.from_at >= high:
        return at.from_at, at.to_at
    before = low - at.from_at
    after = at.to_at - high
    if before <= 0 and after <= 0:
        return None
    if before > after:
        return at.from_at, low
    return high, at.to_at


def _covered(start: int, end: int, low: int, high: int) -> int:
    return max(0, min(end, high) - max(start, low))


def _clip_hours(event: SittingUpdate, low: int, high: int) -> tuple[HourDelta, ...]:
    """The hourly figures of a sitting, each scaled to the part of its hour
    that the sitting covered outside [low, high)."""
    kept: list[HourDelta] = []
    offset = event.span.utc_offset_min
    for delta in event.hours:
        start = hour_start(delta.day, delta.hour, offset)
        seen_from = max(start, event.span.from_at)
        seen_to = min(start + _HOUR, event.span.to_at)
        if seen_to <= seen_from:
            seen_from, seen_to = start, start + _HOUR
        width = seen_to - seen_from
        outside = width - _covered(seen_from, seen_to, low, high)
        if outside <= 0:
            continue
        kept.append(
            replace(
                delta,
                active_s=delta.active_s * outside // width,
                observed_s=delta.observed_s * outside // width,
            )
        )
    return tuple(kept)


def _respan(at: Span, part: tuple[int, int]) -> Span:
    return Span(part[0], part[1], at.utc_offset_min, memory_day(part[0], at.utc_offset_min))


def _scaled(seconds: int, at: Span, part: tuple[int, int]) -> int:
    return seconds * (part[1] - part[0]) // (at.to_at - at.from_at)


_MOMENTS = (PreferenceStated, SettingChanged, AnswerRecorded)


class Rules:
    """The tombstones and the writer's own copy of the private list, applied
    to every event inside the transaction that would write it."""

    def __init__(self, private: Collection[str] = ()) -> None:
        self._tombstones: list[Tombstone] = []
        self._private: frozenset[str] = frozenset(private)

    def __len__(self) -> int:
        return len(self._tombstones)

    def set_private(self, bundle_ids: Collection[str]) -> None:
        self._private = frozenset(bundle_ids)

    @property
    def private(self) -> frozenset[str]:
        return self._private

    def add(self, tombstone: Tombstone) -> None:
        self._tombstones.append(tombstone)
        if len(self._tombstones) > _MAX_TOMBSTONES:
            # Bounded: the older half becomes one rule that covers everything
            # submitted before the newest of them. It can only forget more.
            half = self._tombstones[: _MAX_TOMBSTONES // 2]
            merged = Tombstone(max(t.seq for t in half), max(t.issued_at for t in half), EVERYTHING)
            self._tombstones = [merged, *self._tombstones[_MAX_TOMBSTONES // 2 :]]

    def apply(self, event: MemoryEvent, seq: int) -> Verdict:
        """What may be written of ``event``, submitted as number ``seq``."""
        verdict = self._apply_private(event)
        for tombstone in self._tombstones:
            if verdict.event is None:
                break
            verdict = _apply_one(tombstone, verdict, seq)
        return verdict

    def apply_totals(
        self, totals: AppTotals, seq: int
    ) -> tuple[AppTotals | None, tuple[AppTime, ...]]:
        """The same for stints that were folded into totals."""
        if totals.bundle_id in self._private:
            return None, (_time_of_totals(totals),)
        for tombstone in self._tombstones:
            before = seq < tombstone.seq
            if tombstone.kind == APP:
                if tombstone.bundle_id == totals.bundle_id and before:
                    return None, (_time_of_totals(totals),)
                continue
            if tombstone.kind == CATEGORY and tombstone.category is not Category.APPS:
                continue
            if tombstone.kind in (CHOICES, LEGACY):
                continue
            low, high = tombstone.bounds(seq, totals.utc_offset_min)
            for day, hour in list(totals.hours):
                start = hour_start(day, hour, totals.utc_offset_min)
                # Submitted before the delete: any hour the range touches.
                # After it: only an hour that lies wholly before the delete.
                touched = start < high and start + _HOUR > low
                inside = start >= low and start + _HOUR <= high
                if touched if before else inside:
                    del totals.hours[(day, hour)]
            if not totals.hours:
                return None, ()
        return totals, ()

    def forgot_legacy(self, seq: int) -> bool:
        """Whether the older reply counts were deleted after number ``seq``:
        an import asked for before that delete may not bring them back."""
        return any(
            tombstone.seq > seq
            and (
                tombstone.kind in (EVERYTHING, LEGACY)
                or (tombstone.kind == CATEGORY and tombstone.category is Category.ANSWERS)
            )
            for tombstone in self._tombstones
        )

    def _apply_private(self, event: MemoryEvent) -> Verdict:
        bundle_id = getattr(event, "bundle_id", None)
        if bundle_id is None or bundle_id not in self._private:
            return Verdict(event)
        if isinstance(event, StintFinished):
            return Verdict(None, removed=(_time_of_stint(event, event.active_s, event.span),))
        if isinstance(event, AnswerRecorded):
            return Verdict(replace(event, bundle_id=None, app_category=None))
        return Verdict(None)


def _time_of_stint(stint: StintFinished, seconds: int, at: Span) -> AppTime:
    return AppTime(stint.sitting_key, seconds, hour_shares(at, seconds))


def _time_of_totals(totals: AppTotals) -> AppTime:
    hours = tuple((day, hour, seconds) for (day, hour), seconds in totals.hours.items())
    return AppTime(totals.sitting_key, totals.seconds, hours)


def _concerns(tombstone: Tombstone, event: MemoryEvent) -> bool:
    """Whether a rule is about this kind of event at all."""
    kind = tombstone.kind
    if kind in (EVERYTHING, DAY, RANGE, LEGACY):
        return kind != LEGACY  # the older counts are no event: see ``Rules.forgot_legacy``
    if kind == CHOICES:
        return isinstance(event, _MOMENTS)
    bundle_id = getattr(event, "bundle_id", None)
    if kind == APP:
        return bundle_id is not None and bundle_id == tombstone.bundle_id
    if tombstone.category is Category.ANSWERS:
        return isinstance(event, _MOMENTS)
    if tombstone.category is Category.ACTIVITY:
        return isinstance(event, SittingUpdate | PrivateTime)
    return isinstance(event, StintFinished) or bundle_id is not None


def _apply_one(tombstone: Tombstone, verdict: Verdict, seq: int) -> Verdict:
    event = verdict.event
    if event is None or not _concerns(tombstone, event):
        return verdict
    low, high = tombstone.bounds(seq, event.span.utc_offset_min)
    if high <= low:
        return verdict
    if isinstance(event, SittingUpdate):
        return _apply_to_sitting(event, verdict, low, high)
    if isinstance(event, StintFinished):
        return _apply_to_stint(tombstone, event, verdict, low, high)
    if isinstance(event, PrivateTime):
        return _apply_to_private_time(event, verdict, low, high)
    inside = low <= event.span.from_at < high
    return _apply_to_moment(tombstone, event, verdict) if inside else verdict


def _apply_to_moment(
    tombstone: Tombstone,
    event: PreferenceStated | SettingChanged | AnswerRecorded,
    verdict: Verdict,
) -> Verdict:
    about_apps = tombstone.kind == APP or (
        tombstone.kind == CATEGORY and tombstone.category is Category.APPS
    )
    if about_apps:
        if isinstance(event, AnswerRecorded):  # the answer stays; its link to the app goes
            return replace(verdict, event=replace(event, bundle_id=None, app_category=None))
        return replace(verdict, event=None)
    if isinstance(event, PreferenceStated) and tombstone.kind in (DAY, RANGE):
        # What was stated stays in force; its entry in the history is not written.
        return replace(verdict, history=False)
    # The recent choices: a preference stated in the range goes with them.
    return replace(verdict, event=None)


def _apply_to_sitting(event: SittingUpdate, verdict: Verdict, low: int, high: int) -> Verdict:
    part = _clip(event.span, low, high)
    if part is None:
        return replace(verdict, event=None)
    # Its hours can reach back before the sitting itself: seconds observed with
    # no sitting open travel with it. They are held to the range on their own.
    hours = _clip_hours(event, low, high)
    if part == (event.span.from_at, event.span.to_at):
        return (
            verdict if hours == event.hours else replace(verdict, event=replace(event, hours=hours))
        )
    clipped = replace(
        event,
        span=_respan(event.span, part),
        active_s=_scaled(event.active_s, event.span, part),
        hours=hours,
    )
    return replace(verdict, event=clipped)


def _apply_to_stint(
    tombstone: Tombstone, event: StintFinished, verdict: Verdict, low: int, high: int
) -> Verdict:
    part = _clip(event.span, low, high)
    whole = (event.span.from_at, event.span.to_at)
    if part == whole:
        return verdict
    owed = tombstone.kind == APP  # only then is the time still inside the totals around it
    if part is None:
        gone = (_time_of_stint(event, event.active_s, event.span),) if owed else ()
        return replace(verdict, event=None, removed=verdict.removed + gone)
    kept = _scaled(event.active_s, event.span, part)
    removed = verdict.removed
    if owed:
        cut = (whole[0], part[0]) if part[0] > whole[0] else (part[1], whole[1])
        removed += (_time_of_stint(event, event.active_s - kept, _respan(event.span, cut)),)
    clipped = replace(event, span=_respan(event.span, part), active_s=kept)
    return replace(verdict, event=clipped, removed=removed)


def _apply_to_private_time(event: PrivateTime, verdict: Verdict, low: int, high: int) -> Verdict:
    """Time to take out of totals a delete has already removed is not taken
    out a second time: only the part outside the deleted range is."""
    part = _clip(event.span, low, high)
    if part is None:
        return replace(verdict, event=None)
    if part == (event.span.from_at, event.span.to_at):
        return verdict
    clipped = replace(
        event,
        span=_respan(event.span, part),
        active_s=_scaled(event.active_s, event.span, part),
    )
    return replace(verdict, event=clipped)


Step = Callable[[str], None]


def describe(orders: Iterable[Order]) -> Mapping[str, int]:
    """How many orders of each kind: all that may be logged about them."""
    out: dict[str, int] = {}
    for order in orders:
        out[order.kind] = out.get(order.kind, 0) + 1
    return out
