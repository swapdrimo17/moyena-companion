"""The app tracker: stints, estimated active time and switches. Pure logic.

``AppTracker`` turns the sensor's ``ForegroundObservation`` readings and the
once-a-second activity samples into ``AppActivity``. It has no Qt and reads
no clock: every input carries its own ``time.monotonic()`` time (``at``) and
the wall-clock date arrives as ``sample(..., today=date)``.

Rules:

* Active time is an estimate. Time in the current stint counts only between
  two samples at most ``MAX_SAMPLE_GAP`` apart, when the later sample shows
  input more recent than ``ACTIVE_BELOW`` seconds (the activity estimator's
  threshold) and the screen is not locked. Locked or sleeping time never
  counts.
* Lock and sleep close the current stint. After a wake or an unlock the front
  app is unknown (``current`` is ``None``) until the next observation. A gap
  of more than ``MAX_SAMPLE_GAP`` since the last sample (seen by ``sample`` or
  ``observe``) is treated like a wake, and the gap never counts.
* An unlock or a wake is often seen twice: in the samples (``locked`` turning
  false for an unlock, a stall for a wake) and as a ``system_event``.
  Whichever comes first closes the stint; the other, arriving within
  ``MAX_SAMPLE_GAP``, is the same event and does not close the app read in
  between. An unlock seen in the samples is never taken for a wake, nor a
  stall for an unlock. The integration polls the sensor after it handles an
  UNLOCKED or WOKE event; a WOKE event that the samples could not see (macOS
  stops the monotonic clock in sleep) still closes whatever was read before
  it, and a switch read after the last sample before that sleep (a switch
  notification that came before the first tick after the wake) is not
  counted.
* While Moyena itself is in front the sensor reports nothing, so the app
  before it keeps its stint: clicking Moyena neither ends the stint nor adds
  to it beyond ordinary active-time counting.
* A missed activation notification is never guessed at: when a poll shows a
  different app, the old stint ends when that app was last confirmed (with
  the active time it had then) and the new one starts at the poll. A poll of
  the same app confirms it. A failed read makes the app unknown.
* Apps are compared by bundle id, case-insensitively: an app that quits and
  relaunches is the same app. Every private app is the one ``PRIVATE_APP``.
* Switches between different known apps are counted over the last five
  minutes. A lock, sleep or stall forgets which app came before, so the first
  app seen after one is not a switch. A private app is neither the source nor
  the target of a switch: it is skipped over, so editor, private app, editor
  is no switch at all, and private use can never look like hopping around.
* A private app is never timed, listed in ``recent`` or sent to the sink.
  Making an app private later scrubs it from ``recent``, from ``current`` and
  from the memory of which app came before.
* An app made private while it is in front was being timed until that
  moment, and a sink may hold that time inside a total (a sitting, an hour).
  Before the scrub its stint in progress is therefore handed to the sink
  once, as a stint of ``PRIVATE_APP``: its times and active seconds and no
  app. A sink takes exactly that time out of what it holds. It is not kept
  in ``recent``, and nothing else is ever sent for a private app.
* Disabling App Awareness, or ``clear()``, drops all app data at once.
* Why reading stops decides what becomes of the stint in progress
  (Milestone 2). Lock and sleep end it and it goes to the sink. So does
  ``suspend(at)``, for Moyena quitting, being hidden or being paused: it was
  observed with consent, and only the app data in RAM is dropped, as before.
  The user's own withdrawal drops it and tells the sink to forget what is
  unfinished (``ForgetUnfinished``): ``set_settings`` turning App Awareness
  off (which is also how "pause for an hour" arrives) and ``clear()``.
* The sink is told of every app newly on the private list
  (``ForgetStintsOfApp``, the bundle id in lower case), in the
  ``set_settings`` call that scrubs it here, and whether or not anything is
  being read: an app can be marked private while App Awareness is off or
  Moyena is hidden. The first ``set_settings`` names the whole list, since
  the tracker cannot know what a sink already holds.
* ``recent`` holds today's finished stints, newest first (by end), at most
  ``RECENT_MAX``: past that the oldest stint is merged into the next oldest
  stint of the same app (or dropped if there is none). It is emptied when
  ``today`` changes; a stint that spans midnight is kept whole and lands in
  the new day's list when it ends. Each finished, non-private stint also goes
  to the ``StintSink``.

Nothing here logs a name or a bundle id.
"""

from __future__ import annotations

import logging
from collections import deque
from datetime import date

from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    ForgetStintsOfApp,
    ForgetUnfinished,
    NullStintSink,
    StintForget,
    StintSink,
)
from moyena.state.activity import SystemEventKind
from moyena.state.estimation import ActivityConfig

log = logging.getLogger(__name__)

ACTIVE_BELOW: float = ActivityConfig().active_below  # seconds since input (60)
MAX_SAMPLE_GAP = 10.0  # a longer gap between samples is treated like a wake
SWITCH_WINDOW = 5 * 60.0
RECENT_MAX = 2000
_SWITCHES_MAX = 4096  # far more than five minutes can hold at human speed

_PRIVATE_KEY = ""  # every private app shares one identity


def _key(app: AppIdentity) -> str:
    return _PRIVATE_KEY if app.is_private else app.bundle_id.strip().casefold()


class AppTracker:
    """See the module docstring. Call everything from one thread."""

    def __init__(
        self,
        settings: AwarenessSettings | None = None,
        sink: StintSink | None = None,
    ) -> None:
        self._sink: StintSink = sink if sink is not None else NullStintSink()
        self._settings = AwarenessSettings()
        self._private: frozenset[str] = frozenset()
        self._suspended = False  # ``suspend``: on, but nothing is read for now
        self._today: date | None = None
        # Activity samples.
        self._last_sample: float | None = None
        self._idle: float | None = None
        self._locked: bool | None = None  # as last sampled, for the output
        self._lock_gate = False  # known locked (event or sample)
        # App data.
        self._current: AppIdentity | None = None
        self._since: float | None = None
        self._active = 0.0
        self._confirmed: float | None = None
        self._active_at_confirmed = 0.0
        self._last_known: str | None = None  # key of the last known non-private app
        self._reopened_at: float | None = None  # unlock or wake seen in the samples
        self._reopened_by: SystemEventKind | None = None  # which of the two it was
        self._switches: deque[float] = deque(maxlen=_SWITCHES_MAX)
        self._recent: list[AppStint] = []  # oldest first
        self._recent_view: tuple[AppStint, ...] | None = ()
        if settings is not None:
            self.set_settings(settings)

    def __repr__(self) -> str:
        return (
            f"AppTracker(enabled={self.enabled}, "
            f"known={self._current is not None}, recent={len(self._recent)})"
        )

    # -- inputs ----------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """On and not suspended: readings are taken."""
        return self._settings.enabled and not self._suspended

    def set_settings(self, settings: AwarenessSettings) -> None:
        """The user's settings. Turning App Awareness off here is the user's
        withdrawal: all app data is dropped, the stint in progress with it,
        and the sink is told to forget what is unfinished. Reading that stops
        for another reason goes through ``suspend``."""
        was_on = self._settings.enabled
        known = self._private
        self._settings = settings
        self._private = frozenset(b.strip().casefold() for b in settings.private_apps)
        # An app made private now is scrubbed from what is already known, and
        # the sink is told to forget it. This runs with App Awareness off or
        # suspended too: the sink may hold stints from before.
        self._hand_over_private()
        self._scrub_private()
        for bundle_id in sorted(self._private - known):
            if bundle_id:
                self._forget(ForgetStintsOfApp(bundle_id))
        if not settings.enabled:
            self._drop_app_data()
            if was_on:
                self._forget(ForgetUnfinished())

    def suspend(self, at: float) -> None:
        """Reading stops at ``at`` and not because the user withdrew: Moyena
        quits, is hidden or is paused. The stint in progress is ended and
        goes to the sink like any other (at the last sample, if that is more
        than ``MAX_SAMPLE_GAP`` ago). Then all app data in RAM is dropped, as
        when App Awareness is off, and readings are ignored until ``resume``.
        The sink is not told to forget anything."""
        if self._suspended:
            return
        self._suspended = True
        if not self._settings.enabled:
            return
        last = self._last_sample
        self._close(last if last is not None and at - last > MAX_SAMPLE_GAP else at)
        self._drop_app_data()

    def resume(self) -> None:
        """End a ``suspend``. The tracker starts from nothing."""
        self._suspended = False

    def clear(self) -> None:
        """The user's "Clear what Moyena knows": forget all app data and the
        last samples, and tell the sink to forget what is unfinished.
        Settings are kept."""
        self._drop_app_data()
        self._idle = None
        self._locked = None
        self._forget(ForgetUnfinished())

    def observe(self, obs: ForegroundObservation) -> None:
        if not self.enabled or self._lock_gate:
            return
        at = obs.at
        if self._last_sample is not None and at - self._last_sample > MAX_SAMPLE_GAP:
            self._close(self._last_sample)  # a stall: like a wake
            self._last_sample = at
            self._reopened(at, SystemEventKind.WOKE)
        if self._since is not None:
            at = max(at, self._since)
        app = self._screen(obs.app)
        poll = obs.source is ForegroundSource.POLL
        current = self._current
        if current is not None and app is not None and _key(app) == _key(current):
            if not app.is_private:
                self._current = app  # same app; the name may have changed
            if self._confirmed is None or at > self._confirmed:
                self._confirmed = at
            self._active_at_confirmed = self._active
            return
        if current is not None:
            if poll:
                confirmed = at if self._confirmed is None else self._confirmed
                self._end(confirmed, self._active_at_confirmed)
            else:
                self._end(at, self._active)
        if app is None:
            return  # unknown until the next reading; the app before is remembered
        if not app.is_private:
            key = _key(app)
            if self._last_known is not None and self._last_known != key:
                self._switches.append(at)
        self._start(app, at)

    def sample(
        self,
        at: float,
        idle_seconds: float | None,
        locked: bool | None,
        *,
        today: date | None = None,
    ) -> None:
        """One activity sample, about once a second. ``today`` is the local
        date (``date.today()``); when it changes, ``recent`` is emptied."""
        if today is not None:
            if self._today is not None and today != self._today:
                self._recent.clear()
                self._recent_view = ()
            self._today = today
        prev, self._last_sample = self._last_sample, at
        self._idle = idle_seconds
        self._locked = locked
        stalled = prev is not None and at - prev > MAX_SAMPLE_GAP
        if stalled and prev is not None:
            self._close(prev)  # a stall: like a wake, ending at the last sample
            self._reopened(at, SystemEventKind.WOKE)
        if locked is True and not self._lock_gate:
            self._lock(at)
        elif locked is False and self._lock_gate:
            self._unlock(at)
            self._reopened(at, SystemEventKind.UNLOCKED)
        if stalled or prev is None or self._lock_gate:
            return
        current, since = self._current, self._since
        if current is None or since is None or current.is_private:
            return
        if idle_seconds is None or idle_seconds >= ACTIVE_BELOW:
            return
        self._active += max(0.0, at - max(prev, since))

    def system_event(self, kind: SystemEventKind, at: float, seconds: float | None = None) -> None:
        """LOCKED, UNLOCKED and WOKE matter here; other kinds are ignored.
        ``seconds`` (how long the Mac slept) is accepted and not needed."""
        if kind is SystemEventKind.LOCKED:
            if not self._lock_gate:
                self._lock(at)
        elif kind is SystemEventKind.UNLOCKED:
            if self._lock_gate or not self._seen_in_samples(kind, at):
                self._unlock(at)
        elif kind is SystemEventKind.WOKE:
            if self._seen_in_samples(kind, at):
                return  # the stall in the samples was this wake: keep what was read since
            # The stint ends at the last sample before the sleep, and a switch
            # read since then came after the sleep: no app before it is known.
            last = self._last_sample
            if last is not None:
                while self._switches and self._switches[-1] > last:
                    self._switches.pop()
            self._close(at if last is None else last)
            self._last_sample = at

    # -- output ----------------------------------------------------------------

    def activity(self, now: float) -> AppActivity:
        while self._switches and self._switches[0] <= now - SWITCH_WINDOW:
            self._switches.popleft()
        switches = sum(1 for t in self._switches if t <= now)
        current = self._current
        timed = current is not None and not current.is_private
        if self._recent_view is None:
            self._recent_view = tuple(reversed(self._recent))
        return AppActivity(
            at=now,
            current=current,
            current_since=self._since if timed else None,
            current_active_seconds=self._active if timed else 0.0,
            switches_last_5_min=switches,
            idle_seconds=self._idle,
            locked=self._locked,
            recent=self._recent_view,
        )

    # -- internals ---------------------------------------------------------------

    def _screen(self, app: AppIdentity | None) -> AppIdentity | None:
        """The app as the tracker may keep it: private apps become ``PRIVATE_APP``."""
        if app is None:
            return None
        if app.is_private:
            return PRIVATE_APP
        key = _key(app)
        if not key:
            return None  # no bundle id: not something that can be told apart
        if key in self._private:
            return PRIVATE_APP
        return app

    def _hand_over_private(self) -> None:
        """The app in front is on the private list now and was timed until
        this moment: the sink gets its stint in progress without the app, so
        that it can take that time out of any total it went into."""
        current, since = self._current, self._since
        if current is None or since is None or current.is_private:
            return
        if _key(current) not in self._private or self._active <= 0.0:
            return
        last = self._last_sample
        ended = since if last is None else max(last, since)
        if ended <= since:
            return
        stint = AppStint(app=PRIVATE_APP, started=since, ended=ended, active_seconds=self._active)
        try:
            self._sink.record_stint(stint)
        except Exception as exc:
            log.warning("The stint sink failed (%s)", type(exc).__name__)

    def _scrub_private(self) -> None:
        """Take every app on the private list out of what is already known."""
        if any(_key(s.app) in self._private for s in self._recent):
            self._recent = [s for s in self._recent if _key(s.app) not in self._private]
            self._recent_view = None
        current = self._current
        if current is not None and not current.is_private and _key(current) in self._private:
            self._current = PRIVATE_APP
            self._active = self._active_at_confirmed = 0.0
        if self._last_known is not None and self._last_known in self._private:
            self._last_known = None  # e.g. after a failed read: no longer a switch source

    def _start(self, app: AppIdentity, at: float) -> None:
        self._current = app
        self._since = self._confirmed = at
        self._active = self._active_at_confirmed = 0.0
        if not app.is_private:
            self._last_known = _key(app)

    def _end(self, ended: float, active: float) -> None:
        app, since = self._current, self._since
        self._current = self._since = self._confirmed = None
        self._active = self._active_at_confirmed = 0.0
        if app is None or since is None or app.is_private or ended <= since:
            return
        stint = AppStint(app=app, started=since, ended=ended, active_seconds=active)
        self._remember(stint)
        try:
            self._sink.record_stint(stint)
        except Exception as exc:
            log.warning("The stint sink failed (%s)", type(exc).__name__)

    def _forget(self, scope: StintForget) -> None:
        """Tell the sink what to forget. Like ``record_stint``, a sink that
        raises breaks nothing, and only the kind of error is logged."""
        try:
            self._sink.forget(scope)
        except Exception as exc:
            log.warning("The stint sink failed to forget (%s)", type(exc).__name__)

    def _remember(self, stint: AppStint) -> None:
        self._recent.append(stint)
        self._recent_view = None
        if len(self._recent) <= RECENT_MAX:
            return
        oldest = self._recent.pop(0)
        key = _key(oldest.app)
        for i, later in enumerate(self._recent):
            if _key(later.app) == key:
                self._recent[i] = AppStint(
                    app=later.app,
                    started=oldest.started,
                    ended=later.ended,
                    active_seconds=later.active_seconds + oldest.active_seconds,
                )
                break

    def _close(self, at: float) -> None:
        """End the current stint at ``at`` (lock, sleep, stall) and forget the
        app before, so the next app seen is not counted as a switch."""
        if self._current is not None:
            since = at if self._since is None else self._since
            self._end(max(at, since), self._active)
        self._last_known = None

    def _lock(self, at: float) -> None:
        self._lock_gate = True
        self._reopened_at = self._reopened_by = None
        self._close(at)

    def _unlock(self, at: float) -> None:
        self._lock_gate = False
        self._close(at)  # unknown until the next observation

    def _reopened(self, at: float, kind: SystemEventKind) -> None:
        self._reopened_at, self._reopened_by = at, kind

    def _seen_in_samples(self, kind: SystemEventKind, at: float) -> bool:
        """Whether the samples already showed this unlock or wake (and used it up).
        Only the same kind matches: an unlock is not a wake."""
        seen = self._reopened_at
        if seen is None or self._reopened_by is not kind or abs(at - seen) > MAX_SAMPLE_GAP:
            return False
        self._reopened_at = self._reopened_by = None
        return True

    def _drop_app_data(self) -> None:
        self._current = self._since = self._confirmed = None
        self._active = self._active_at_confirmed = 0.0
        self._last_known = None
        self._switches.clear()
        self._recent.clear()
        self._recent_view = ()
