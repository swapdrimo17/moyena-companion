"""The activity recorders: sittings from activity samples, events from stints.

Pure logic for the UI thread. Nothing here reads a clock, a sensor or the
disk: every input arrives as an argument, and the only output is a frozen
event handed to a ``MemoryPort``. Two recorders live here.

``SittingRecorder`` is called once for each 1-second activity sample and
keeps one fact: whether the user is sitting at the Mac, and since when. A
sitting is continuous use between pauses.

* A sitting exists only while App Awareness and the Activity choice are on,
  memory is on, the screen is unlocked, no private app is in front and the
  user was active within ``idle_ends_after`` seconds. It starts at a sample
  that counts as active (see below), so a sitting never starts on old input.
* It ends for one of four reasons. ``idle``: no input for
  ``idle_ends_after``; it is then dated to where activity stopped, not to
  where the limit was reached. ``lock`` and ``sleep``. ``other`` for
  everything else: quit, hide, pause, App Awareness or Activity turned off,
  a private app coming to the front, a stall, idle time that cannot be read.
  A private period is sent exactly as a pause is, on purpose: the record
  shows a gap and nothing says which kind it was. ``private_seen`` covers a
  private app that came and went between two samples.
* The first sitting is an ``app_start``. After that the start kind says what
  came before, and the latest cause wins: ``unlock`` after a lock, ``wake``
  after a sleep, ``return`` after idle, ``resume`` after anything else.
* Active time uses the tracker's rule, so that a sitting and the stints in
  it are counted alike: the time between two samples at most
  ``MAX_SAMPLE_GAP`` apart is active when the later one shows input more
  recent than ``ACTIVE_BELOW`` seconds. Time across a longer gap or a sleep
  is never counted. Time is counted in whole seconds, each one added to the
  local hour it fell in.
* Observed time is every second the recorder was able to notice activity
  (all of the conditions above except activity itself, with an idle reading
  it can use), whether or not a sitting was open. Seconds observed while no
  sitting is open travel with the next sitting's first update, because a
  ``SittingUpdate`` is the only carrier there is; at most
  ``PENDING_HOURS_MAX`` hours wait, and older ones are dropped and counted.
* Every time is dated through the ``WallAnchor``, which this recorder also
  feeds, so a sitting that ended when the Mac fell asleep is dated to the
  evening and not to the morning it was noticed in.
* With memory not on, nothing is built, kept or sent.

``StintRecorder`` is the tracker's ``StintSink``. It turns each finished
stint of a non-private app into a ``StintFinished`` and passes the tracker's
forget calls on. It never raises into the tracker. A stint of
``PRIVATE_APP`` is the stretch in progress in an app the user has just made
private: it becomes a ``PrivateTime``, which names no app and takes those
seconds out of the sitting and the hours they were counted in, whether or
not the Apps choice is on.

No app identity is logged, counted by name or put in a ``repr`` here.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable

from moyena.awareness.model import (
    AppActivity,
    AppStint,
    ForgetAllStints,
    ForgetStintsOfApp,
    ForgetUnfinished,
    StintForget,
)
from moyena.memory.clock import Span, WallAnchor, local_hour, memory_day, span
from moyena.memory.contract import (
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRange,
    ForgetScope,
    HourDelta,
    MemoryPort,
    MemoryState,
    PrivateTime,
    SittingUpdate,
    StintFinished,
)

log = logging.getLogger(__name__)

# The tracker's two figures (``moyena.awareness.tracker``). This package may
# not import the tracker, so they are repeated here and a test holds the two
# pairs together.
ACTIVE_BELOW = 60.0  # input more recent than this counts as active
MAX_SAMPLE_GAP = 10.0  # a longer gap between samples is never counted

PENDING_HOURS_MAX = 26  # hours of activity that may wait for the next update
BUNDLE_ID_MAX = 255  # the schema's limit for a bundle identifier

WOKE = "woke"  # ``awake_event`` for a sample that follows a sleep

# What a sitting's start is called after the one before ended this way.
_AFTER = {"idle": "return", "lock": "unlock", "sleep": "wake", "other": "resume"}


def _idle_reading(idle: float | None) -> float | None:
    """The idle time as a reading: missing, not a number, endless or below
    zero is unknown (the same rule as the working memory's)."""
    if idle is None or not math.isfinite(idle) or idle < 0.0:
        return None
    return idle


class SittingRecorder:
    """See the module docstring. Call everything from one thread."""

    def __init__(
        self,
        port: MemoryPort,
        anchor: WallAnchor,
        *,
        utc_offset_min: Callable[[], int],
        idle_ends_after: float = 300.0,
    ) -> None:
        if not math.isfinite(idle_ends_after) or idle_ends_after <= 0.0:
            raise ValueError("idle_ends_after must be a positive number of seconds")
        self._port = port
        self._anchor = anchor
        self._utc_offset_min = utc_offset_min
        self._idle_ends_after = idle_ends_after
        # A sitting starts on input at least this recent. Never above the
        # idle limit, or a short limit would end and restart it in turns.
        self._starts_below = min(ACTIVE_BELOW, idle_ends_after)
        self.faults = 0  # updates the port refused by raising
        self.hours_dropped = 0  # hours of observed time that waited too long
        # Samples.
        self._last: float | None = None  # monotonic time of the last sample
        self._counted_from: float | None = None  # the last sample, if time counts from it
        self._private_seen = False  # a private app was in front since the last sample
        self._offset = 0  # minutes ahead of UTC, as last read
        self._carry = 0.0  # observed time not yet a whole second
        self._active_carry = 0.0  # the same for the open sitting's active time
        # The open sitting.
        self._key = 0  # the last key given out
        self._open = False
        self._next_start = "app_start"
        self._start_kind = "app_start"
        self._started = 0.0  # monotonic
        self._from_at = 0  # UTC seconds
        self._from_offset = 0
        self._from_day = ""
        self._active_s = 0
        self._last_active = 0.0  # monotonic time of the last sample that counted as active
        self._last_known = 0.0  # monotonic time of the last sample with a usable idle reading
        # The sitting before, for a stint that outlived it.
        self._ended_key: int | None = None
        self._ended = 0.0  # monotonic
        # Seconds not yet sent, by local hour: [active, observed].
        self._pending: dict[tuple[str, int], list[int]] = {}
        self._bucket: tuple[str, int] = ("", 0)
        self._bucket_from = 0.0  # wall-clock bounds of the hour being counted into
        self._bucket_to = 0.0
        self._bucket_offset: int | None = None

    def __repr__(self) -> str:
        return (
            f"SittingRecorder(open={self._open}, sittings={self._key}, "
            f"pending_hours={len(self._pending)})"
        )

    # -- inputs ----------------------------------------------------------------

    def sample(
        self,
        monotonic: float,
        wall: float,
        *,
        idle_seconds: float | None,
        locked: bool,
        awake_event: str | None,
        private_in_front: bool,
        awareness_on: bool,
        activity_on: bool,
    ) -> None:
        """One activity sample, once a second.

        ``monotonic`` and ``wall`` are ``time.monotonic()`` and ``time.time()``
        read together. ``awake_event`` is ``"woke"`` on the sample after a
        sleep and None otherwise. ``private_in_front`` is true when a private
        app is in front, and should be true as well when the front app
        cannot be read, since it might be one. ``awareness_on`` is App
        Awareness as it is running now (off while Moyena is paused or
        hidden); ``activity_on`` is the user's Activity choice.
        """
        if not (math.isfinite(monotonic) and math.isfinite(wall)):
            return  # no clock, no sample
        self._anchor.note(monotonic, wall)
        prev, self._last = self._last, monotonic
        if self._private_seen:
            private_in_front, self._private_seen = True, False
        if self._port.state is not MemoryState.ON:
            self._drop()
            return
        if prev is None:
            self._counted_from = None
        else:
            slept = awake_event == WOKE
            if slept or not 0.0 <= monotonic - prev <= MAX_SAMPLE_GAP:
                # What happened in between was not seen: the sitting ends at
                # the last sample before it, and the time is never counted.
                self._close("sleep" if slept else "other", prev)
                if slept:
                    self._cause("wake")
                self._counted_from = None
        if locked:
            self._block("lock", "unlock", prev)
            return
        if private_in_front or not (awareness_on and activity_on):
            self._block("other", "resume", prev)
            return
        idle = _idle_reading(idle_seconds)
        if idle is None:
            # Unknown neither starts nor extends a sitting, and is not
            # observed time: nothing could have been noticed.
            self._counted_from = None
            if self._open and monotonic - self._last_known >= self._idle_ends_after:
                self._close("other", self._last_known)
            return
        self._watch(monotonic, wall, idle)

    def _watch(self, monotonic: float, wall: float, idle: float) -> None:
        """A sample at which a sitting may exist: count the time since the
        sample before, then end the sitting on idle or start one on input."""
        self._offset = self._utc_offset_min()
        at_wall = self._anchor.wall(monotonic)
        if at_wall is None:
            at_wall = wall
        if self._counted_from is not None:
            dt = monotonic - self._counted_from
            self._carry += dt
            observed = int(self._carry)
            self._carry -= observed
            active = 0
            if self._open:
                if idle < ACTIVE_BELOW:
                    self._active_carry += dt
                    self._last_active = monotonic
                active = int(self._active_carry)
                self._active_carry -= active
            if observed or active:
                # An active second that found no observed second to stand in
                # waits for the next one.
                self._active_carry += self._count(at_wall, dt, observed, active)
        if self._open:
            self._last_known = monotonic
            if idle >= self._idle_ends_after:
                self._close("idle", self._last_active)
        elif idle < self._starts_below:
            self._start(monotonic, at_wall)
        self._counted_from = monotonic

    def private_seen(self) -> None:
        """A private app was in front just now, perhaps for less than a
        second. The next sample is taken as if it still were, so that a
        private app that came and went between two samples ends the sitting
        like any other and none of its time is counted."""
        self._private_seen = True

    def flush(self) -> None:
        """Send the open sitting as it stands, with the hours added since the
        last update. The wiring calls this every five minutes. Without an
        open sitting there is nothing to send."""
        if self._port.state is not MemoryState.ON:
            self._drop()
        elif self._open:
            self._emit("open", self._last_known)

    def suspend(self, reason: str) -> None:
        """Quit, hide or pause: the sitting ends now, at the last sample.

        ``reason`` is for the caller's reading only. Every reason is sent as
        ``other``, so that a pause, a hidden Moyena and a private app cannot
        be told apart in what is stored.
        """
        if self._port.state is not MemoryState.ON:
            self._drop()
            return
        if self._last is not None:
            self._close("other", self._last)
        self._cause("resume")
        self._counted_from = None

    def forget(self) -> None:
        """Live forget: drop the open sitting and every second not yet sent.
        Nothing further is sent for it; the next sitting gets a new key."""
        self._drop()

    def on_forget(self, scope: ForgetScope) -> None:
        """A listener for ``MemoryPort.add_forget_listener``: drops what is
        held here when a forget reaches it. Everything, the Activity
        category, and a day or a range that the open sitting touches drop
        the sitting. A day or a range with no sitting open drops the
        observed seconds still waiting, so that none can be written into a
        day that was just deleted; with one open that it does not touch, it
        drops the waiting hours it does touch, which are from before the
        sitting. Other scopes hold nothing here."""
        if isinstance(scope, ForgetEverything):
            self._drop()
        elif isinstance(scope, ForgetCategory):
            if scope.category is Category.ACTIVITY:
                self._drop()
        elif isinstance(scope, ForgetDay | ForgetRange):
            if not self._open:
                self._pending.clear()
                self._carry = 0.0
            elif self._touches(scope):
                self._drop()
            else:
                for day, hour in [h for h in self._pending if self._hour_in(scope, *h)]:
                    del self._pending[(day, hour)]

    # -- outputs ---------------------------------------------------------------

    def open_sitting(self) -> tuple[int, int] | None:
        """The open sitting's key and the whole minutes since it started, or
        None when there is none."""
        if not self._open or self._last is None:
            return None
        return self._key, int(max(0.0, self._last - self._started) // 60)

    def sitting_key_at(self, started: float) -> int | None:
        """The key of the sitting that something which began at monotonic
        ``started`` and ends now belongs to: the open sitting, or the one
        before if it was still running at ``started``. A stint often ends
        just after its sitting did (the screen saver comes to the front, or
        the user returns and switches at once)."""
        if self._open:
            return self._key
        if self._ended_key is not None and started < self._ended:
            return self._ended_key
        return None

    @property
    def pending_hours(self) -> int:
        """How many local hours hold seconds not yet sent. Bounded."""
        return len(self._pending)

    # -- internals -------------------------------------------------------------

    def _cause(self, start_kind: str) -> None:
        """What the next sitting's start will be called. The first sitting
        is always an ``app_start``."""
        if self._key:
            self._next_start = start_kind

    def _block(self, end_reason: str, next_start: str, prev: float | None) -> None:
        """A sample at which no sitting may exist: the open one ended at the
        sample before, and no time counts from here."""
        if prev is not None:
            self._close(end_reason, prev)
        self._cause(next_start)
        self._counted_from = None

    def _start(self, monotonic: float, at_wall: float) -> None:
        kind = self._next_start
        self._key += 1
        self._open = True
        self._start_kind = kind
        self._started = self._last_active = self._last_known = monotonic
        self._from_at = round(at_wall)
        self._from_offset = self._offset
        self._from_day = memory_day(self._from_at, self._offset)
        self._active_s = 0
        self._active_carry = 0.0
        self._emit("open", monotonic)

    def _close(self, end_reason: str, ended: float) -> None:
        if not self._open:
            return
        ended = max(ended, self._started)
        self._emit(end_reason, ended)
        self._open = False
        self._ended_key, self._ended = self._key, ended
        self._cause(_AFTER[end_reason])

    def _drop(self) -> None:
        """Forget what is held without sending anything."""
        self._open = False
        self._ended_key = None
        self._pending.clear()
        self._carry = 0.0
        self._counted_from = None
        self._cause("resume")

    def _emit(self, end_reason: str, ended: float) -> None:
        end_wall = self._anchor.wall(ended)
        to_at = self._from_at if end_wall is None else max(self._from_at, round(end_wall))
        hours = tuple(
            HourDelta(day, hour, active, observed)
            for (day, hour), (active, observed) in self._pending.items()
        )
        self._pending.clear()
        event = SittingUpdate(
            Span(self._from_at, to_at, self._from_offset, self._from_day),
            self._key,
            self._active_s,
            self._start_kind,
            end_reason,
            hours,
        )
        try:
            self._port.submit(event)
        except Exception as exc:
            self.faults += 1
            if self.faults == 1:  # once: a broken port fails every time
                log.warning("Memory refused a sitting update (%s)", type(exc).__name__)

    def _count(self, at_wall: float, dt: float, observed: int, active: int) -> int:
        """Add whole seconds of the stretch of ``dt`` that ends at
        ``at_wall`` to the local hour, or the two hours, it fell in. Returns
        the active seconds that could not be placed yet."""
        offset = self._offset
        began = at_wall - dt
        if offset != self._bucket_offset or not self._bucket_from <= began < self._bucket_to:
            self._enter(began, offset)
        if self._bucket_from <= at_wall < self._bucket_to:
            return self._put(observed, active)
        left = 0
        if at_wall >= self._bucket_to and dt > 0.0:
            # The stretch crosses into the next hour: the part before the
            # hour goes to the hour it belongs to.
            part = (self._bucket_to - began) / dt
            head_observed = min(observed, round(observed * part))
            head_active = min(active, round(active * part))
            left = self._put(head_observed, head_active)
            observed -= head_observed
            active -= head_active
        self._enter(at_wall, offset)
        return left + self._put(observed, active)

    def _enter(self, at_wall: float, offset: int) -> None:
        """Count into the local hour that holds ``at_wall`` from now on."""
        shift = offset * 60.0
        start = math.floor((at_wall + shift) / 3600.0) * 3600.0 - shift
        self._bucket_from, self._bucket_to, self._bucket_offset = start, start + 3600.0, offset
        at = int(start)
        self._bucket = (memory_day(at, offset), local_hour(at, offset))

    def _put(self, observed: int, active: int) -> int:
        """Add to the hour being counted into. Active seconds never exceed
        the observed seconds of their hour; the rest is returned."""
        cell = self._pending.get(self._bucket)
        if cell is None:
            if not observed:
                return active
            if len(self._pending) >= PENDING_HOURS_MAX:
                self._shed()
            cell = self._pending[self._bucket] = [0, 0]
        cell[1] += observed
        placed = min(active, cell[1] - cell[0])
        cell[0] += placed
        self._active_s += placed
        return active - placed

    def _shed(self) -> None:
        """Too many hours are waiting. With a sitting open they are sent now;
        without one there is no carrier, and the oldest hour is dropped."""
        if self._open:
            self._emit("open", self._last_known)
        else:
            del self._pending[next(iter(self._pending))]
            self.hours_dropped += 1

    def _hour_in(self, scope: ForgetDay | ForgetRange, day: str, hour: int) -> bool:
        """Whether a local hour lies in a forgotten day or touches a range."""
        if isinstance(scope, ForgetDay):
            return day == scope.day
        now_at = self._now_at()  # no waiting hour is later, and a range may end in the far future
        if scope.from_at > now_at:
            return False
        first, last = (
            (memory_day(at, self._offset), (local_hour(at, self._offset) - 4) % 24)
            for at in (scope.from_at, min(scope.to_at, now_at))
        )
        return first <= (day, (hour - 4) % 24) <= last  # a memory day starts at 04:00

    def _now_at(self) -> int:
        """The wall-clock second of the last sample, never before the sitting began."""
        now_wall = None if self._last is None else self._anchor.wall(self._last)
        return self._from_at if now_wall is None else max(self._from_at, round(now_wall))

    def _touches(self, scope: ForgetDay | ForgetRange) -> bool:
        """Whether a forgotten day or range overlaps the open sitting."""
        now_at = self._now_at()
        if isinstance(scope, ForgetDay):
            # ISO dates sort as text.
            return self._from_day <= scope.day <= memory_day(now_at, self._offset)
        return scope.from_at <= now_at and scope.to_at >= self._from_at


class StintRecorder:
    """The tracker's sink while memory is on: finished stints become
    ``StintFinished`` events, and the tracker's forget calls are passed on.

    ``apps_on`` is the user's Apps choice. ``sitting`` is
    ``SittingRecorder.open_sitting``; ``sitting_at``, when given, is
    ``SittingRecorder.sitting_key_at`` and is asked instead, so that a stint
    that ends just after its sitting still belongs to it. ``forget_sitting``
    is ``SittingRecorder.forget``. ``canonical`` gives the form a bundle
    identifier is stored in (lower case; a web app as its browser).

    Stints of any length are handed over: the store decides what gets a row.
    A stint that cannot be recorded is dropped and counted, never logged:
    ``refused`` (unfinished, from before ``start_after``, or without a usable
    identifier), ``undated`` (the anchor has no sample yet) and ``faults``
    (something raised). A stint of ``PRIVATE_APP`` is never recorded: its
    time is taken out (see the module's docstring).
    """

    def __init__(
        self,
        port: MemoryPort,
        anchor: WallAnchor,
        *,
        utc_offset_min: Callable[[], int],
        apps_on: Callable[[], bool],
        sitting: Callable[[], tuple[int, int] | None],
        canonical: Callable[[str], str] = str.casefold,
        forget_sitting: Callable[[], None] | None = None,
        sitting_at: Callable[[float], int | None] | None = None,
    ) -> None:
        self._port = port
        self._anchor = anchor
        self._utc_offset_min = utc_offset_min
        self._apps_on = apps_on
        self._sitting = sitting
        self._sitting_at = sitting_at
        self._canonical = canonical
        self._forget_sitting = forget_sitting
        self._not_before: float | None = None
        self.refused = 0
        self.undated = 0
        self.faults = 0

    def __repr__(self) -> str:
        return (
            f"StintRecorder(refused={self.refused}, undated={self.undated}, faults={self.faults})"
        )

    def start_after(self, monotonic: float) -> None:
        """Record no stint that began before ``monotonic``. Call it when
        memory or the Apps choice is turned on: the stint in progress began
        before the user agreed, and none of it may be kept."""
        if self._not_before is None or monotonic > self._not_before:
            self._not_before = monotonic

    def record_stint(self, stint: AppStint) -> None:
        try:
            if self._port.state is not MemoryState.ON:
                return  # not asked for: nothing is built
            event = self._private_time(stint) if stint.app.is_private else self._event(stint)
            if event is not None:
                self._port.submit(event)
        except Exception as exc:
            self._fault(exc)

    def forget(self, scope: StintForget) -> None:
        try:
            if isinstance(scope, ForgetUnfinished):
                # The tracker dropped its unfinished stint; the open sitting
                # goes with it. Nothing already recorded is touched.
                if self._forget_sitting is not None:
                    self._forget_sitting()
            elif isinstance(scope, ForgetStintsOfApp):
                bundle_id = self._canonical(scope.bundle_id.strip())
                if bundle_id:
                    self._port.forget(ForgetApp(bundle_id))
            elif isinstance(scope, ForgetAllStints):
                self._port.forget(ForgetCategory(Category.APPS))
        except Exception as exc:
            self._fault(exc)

    def _event(self, stint: AppStint) -> StintFinished | None:
        if not self._apps_on():
            return None  # not asked for: nothing is built
        app, ended, active = stint.app, stint.ended, stint.active_seconds
        if ended is None or not math.isfinite(active):
            self.refused += 1
            return None
        if self._not_before is not None and stint.started < self._not_before:
            self.refused += 1
            return None
        bundle_id = self._canonical(app.bundle_id.strip())
        if not 1 <= len(bundle_id) <= BUNDLE_ID_MAX:
            self.refused += 1
            return None
        # Dated by its end: the tracker hands over a stint that ended before
        # a sleep only after the wake, and no stint runs across a sleep, so
        # its start is its end less its length.
        end_wall = self._anchor.wall(ended)
        if end_wall is None or not math.isfinite(end_wall):
            self.undated += 1
            return None
        length = max(0.0, ended - stint.started)
        when = span(end_wall - length, end_wall, self._utc_offset_min())
        if self._sitting_at is not None:
            key = self._sitting_at(stint.started)
        else:
            open_sitting = self._sitting()
            key = None if open_sitting is None else open_sitting[0]
        active_s = min(max(0, int(active)), when.to_at - when.from_at)
        return StintFinished(when, bundle_id, app.category.value, active_s, key)

    def _private_time(self, stint: AppStint) -> PrivateTime | None:
        """The stretch in progress in an app made private just now: what was
        counted of it must go. Dated like a stint, and without an app. Of a
        stretch that began before ``start_after`` only the part since then
        can have been counted, so no more than that is taken out."""
        ended, active = stint.ended, stint.active_seconds
        if ended is None or not math.isfinite(active):
            self.refused += 1
            return None
        started = stint.started
        if self._not_before is not None and started < self._not_before:
            started = min(self._not_before, ended)
        end_wall = self._anchor.wall(ended)
        if end_wall is None or not math.isfinite(end_wall):
            self.undated += 1
            return None
        length = max(0.0, ended - started)
        when = span(end_wall - length, end_wall, self._utc_offset_min())
        if self._sitting_at is not None:
            key = self._sitting_at(stint.started)
        else:
            open_sitting = self._sitting()
            key = None if open_sitting is None else open_sitting[0]
        active_s = min(max(0, math.ceil(active)), when.to_at - when.from_at)
        return PrivateTime(when, active_s, key) if active_s else None

    def _fault(self, exc: Exception) -> None:
        self.faults += 1
        if self.faults == 1:  # the kind of error only: never what it was about
            log.warning("The stint recorder failed (%s)", type(exc).__name__)


def front_app_for_answers(
    activity: AppActivity | None, canonical: Callable[[str], str] = str.casefold
) -> tuple[str, str] | None:
    """The app in front, for an answer the user just clicked: its stored
    bundle identifier and its category, or None when no app is known, the
    app is private or it has no usable identifier.

    The answer recorder fills ``AnswerRecorded.bundle_id`` and
    ``app_category`` from this, and only while the Apps choice is on.
    """
    if activity is None:
        return None
    app = activity.current
    if app is None or app.is_private:
        return None
    bundle_id = canonical(app.bundle_id.strip())
    if not 1 <= len(bundle_id) <= BUNDLE_ID_MAX:
        return None
    return bundle_id, app.category.value
