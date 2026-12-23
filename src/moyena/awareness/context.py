"""Working memory for desktop awareness (Milestone 1). Pure logic: no Qt, no clock.

``WorkingMemory`` holds today's desktop context in RAM and nowhere else. It is
fed one ``AppActivity`` a second by the app tracker and answers three
questions, each at an explicit monotonic time ``now``:

* ``front_app(now)``: which app is in front, ``PRIVATE_APP`` for a private
  one, ``None`` when unknown or when App Awareness is off;
* ``snapshot(now)``: what Moyena knows, for the "What Moyena knows" panel,
  every item labelled with how it is known (``Knowledge``): observed facts,
  estimated activity, inferred possibilities and unknown information;
* ``moments(now)``: natural points to start a conversation
  (``MomentCandidate``). The engagement rules decide whether one becomes a
  bubble and report the ones they used through ``mark_offered``.

Rules it keeps:

* Nothing is extrapolated. A reading older than ``MAX_TICK_GAP`` is unknown,
  and ``AppActivity.current is None`` means the front app is unknown, not that
  there is none.
* Inactivity is only "no input": it never means away, on the phone or
  anything else. An app never means work, and nothing says the user is
  distracted. Possibilities are worded as possibilities ("Maybe ...").
* Sleep and lock are interruptions, not pauses: a gap that contains one is
  never a pause or a return from a pause (the human-state policy greets a
  return from lock or sleep). On an interruption every moment that was
  available is dropped, so nothing comes out as a burst on wake.
* Sleep is seen in three ways, whichever comes first: ``note_wake`` from the
  app's sleep detector, a gap between updates longer than ``MAX_TICK_GAP``,
  or idle time growing faster than the clock (time passed unseen).
* A private app is ``PRIVATE_APP`` here: an identity marked private, or one
  whose bundle id is on the private list this memory was given with
  ``set_settings``, is replaced on the way in. It is never named, timed per
  app, listed or counted toward "other apps"; the panel shows it exactly like
  an unknown front app; and no moment is proposed while it is in front.
* ``set_settings`` applies the user's settings at once. An app made private
  is scrubbed from every record in the same call, before any later update:
  the current stint, today's totals, the app just left or returned to, and
  the offered episodes that belong to it.
* With App Awareness off, no app identity is kept, even if one is passed in,
  and no moment is proposed at all: Moyena behaves as she did before desktop
  awareness for anyone who never turns it on. ``disable`` and ``clear`` drop
  everything at once.
* Apps are told apart by bundle id, ignoring case, like the tracker does.
* App identities are never logged; log lines name reasons only. ``repr``
  hides everything about apps.

Each moment is proposed at most once per episode (``MomentCandidate.episode``).
A candidate the rules did not use stays available while its condition holds.
Offering one moment can use up a related one: a pause gets one bubble, so a
short-pause offer, a pause offer, a long-stretch offer during that pause and a
"back" offer at its end exclude each other; a long-stretch offer uses up the
settled-in offer for the same stint.

A short pause (``Moment.SHORT_PAUSE``) is a pause of one to three minutes
while a named app has had at least ``short_pause_after_seconds`` of active
time since the last moment the rules offered (any ``mark_offered`` starts the
count again), so a long session in one app has a natural opening now and
then. It is not proposed when the app's stretch is already a long one
(``stretch_seconds``): that pause is left for the pause after a stretch.

A return to an app (``Moment.RETURN_TO_APP``) is proposed at most once
every ``RETURN_SPACING`` seconds, and only to an app last used for a real
stretch (``RETURN_STINT_SECONDS``), not one glanced at now and then; frequent
switching is proposed at most once every ``SWITCHING_SPACING``. Neither
crowds out the rest.

A pause is one episode from its last input on: one unreadable idle sample in
the middle of it does not start a new one.

A good moment for a chat (``Moment.CURIOSITY``, Milestone 1.1) needs nothing
to have happened: it is proposed during ordinary use, once the non-private
apps have had ``curiosity_active_seconds`` of active time since the count
last started, while there was input within ``curiosity_max_idle_seconds``
(longer without input is a pause, which the pause moments own, and nobody may
be there). Active time while the front app is unknown counts too, as plain
seconds; time in a private app never does. The count starts again, with a
new episode, whenever the rules offer a moment (any ``mark_offered``), when
the memory starts or is cleared, when the date changes, and when input comes
back after a pause or after a lock or sleep. So a long session in one app
has such a moment again and again, one per window, and offering it uses up no
other moment. How often it becomes a bubble in each mode is the engagement
rules' business.

An app is said to be "not seen in front earlier today" only when this memory
covers the whole day: it was running before the day began and was not
cleared, disabled or suspended since. Otherwise nothing is said about it.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ContextItem,
    ContextObserver,
    ContextSnapshot,
    Knowledge,
    Moment,
    MomentCandidate,
    MomentThresholds,
)

log = logging.getLogger(__name__)

MAX_TICK_GAP = 10.0  # longer between updates: the computer slept or the app was suspended
ACTIVE_IDLE_SECONDS = 60.0  # input this recent counts toward active time today
INPUT_RETURNED_SECONDS = 10.0  # idle below this: input has returned
RUN_GAP_SECONDS = 5.0  # a gap in input this long breaks a run of continuous input
BREAK_IDLE_SECONDS = 15.0  # no input this long: a break point
BREAK_WINDOW_SECONDS = 30.0  # a break point for this long after a switch or a return
FRESH_SECONDS = 120.0  # switch- and return-based moments stay available this long
FIRST_ACTIVITY_WINDOW = 15 * 60.0  # first-activity-of-day stays available this long
SWITCHING_SPACING = 30 * 60.0  # frequent switching is proposed at most this often
RETURN_SPACING = 20 * 60.0  # a return to an app is proposed at most this often
RETURN_STINT_SECONDS = 5 * 60.0  # active time in the app's last stint before a return
USED_EARLIER_SECONDS = 60.0  # active time that makes an app "used earlier today"
INPUT_JITTER = 0.5  # sampling noise in (time - idle) that is not new input
IDLE_JUMP_SECONDS = 5.0  # idle growing this much faster than the clock: time passed unseen


# -- Labels -----------------------------------------------------------------------
#
# Every label the working memory can produce, in one place, so a test can scan
# them all for words that would claim more than is known.

LABELS: dict[str, str] = {
    "awareness_on": "App awareness: on",
    "awareness_off": "App awareness: off",
    "front": "In front: {name}",
    "front_unnamed": "In front: an app without a usable name",
    "front_unknown": "Front app: unknown",
    "front_off": "Front app: not read while App Awareness is off",
    "in_front_for": "In front for {duration}",
    "switches": "App switches in the last 5 minutes: {count}",
    "switches_unknown": "App switches: unknown",
    "idle_now": "Keyboard or mouse input: just now",
    "idle_short": "No keyboard or mouse input for under a minute",
    "idle_long": "No keyboard or mouse input for {duration}",
    "idle_unknown": "Time since the last input: unknown",
    "locked": "Screen: locked",
    "unlocked": "Screen: unlocked",
    "lock_unknown": "Screen lock: unknown",
    "camera_face": "Camera: a face in view",
    "camera_no_face": "Camera: no face in view",
    "returned": "Input came back after {duration} without any",
    "first_input": "First input since the date changed",
    "back_in_app": "Back in {name} after {duration} in other apps",
    "not_seen_today": "Not seen in front earlier today",
    "brief_earlier": "Earlier today: under a minute active in it (estimated)",
    "active_app": "Active in it: about {duration} (estimated)",
    "app_today": "In it today: about {duration} (estimated)",
    "active_today": "Active at the computer today: about {duration} (estimated)",
    "left_app": "Before the switch: about {duration} active in {name} (estimated)",
    "maybe_quiet": "No input for a while: maybe reading, thinking or a break",
    "maybe_pause_after_stretch": "Maybe a pause after a long stretch",
    "maybe_short_pause": "Maybe a short pause",
    "maybe_long_stretch": "Maybe a long stretch in one app",
    "maybe_back": "Maybe back from a pause",
    "maybe_switching": "Maybe moving between several things",
    "maybe_return": "Maybe picking something up again from earlier today",
    "maybe_settled": "Maybe settling into something new",
    "maybe_long_day": "Maybe a long day at the computer",
    "maybe_new_day": "Maybe the start of the day at the computer",
    "maybe_curiosity": "Maybe a good moment for a chat",
    "why_pause": "Why the pause: unknown",
    "at_desk": "Whether you're at the desk: unknown",
    "what_in_app": "What you're doing in the app: unknown",
}

_INFERRED_KEY: dict[Moment, str] = {
    Moment.PAUSE_AFTER_STRETCH: "maybe_pause_after_stretch",
    Moment.LONG_STRETCH: "maybe_long_stretch",
    Moment.BACK_FROM_PAUSE: "maybe_back",
    Moment.FREQUENT_SWITCHING: "maybe_switching",
    Moment.RETURN_TO_APP: "maybe_return",
    Moment.SETTLED_IN: "maybe_settled",
    Moment.LONG_DAY: "maybe_long_day",
    Moment.FIRST_ACTIVITY_OF_DAY: "maybe_new_day",
    Moment.SHORT_PAUSE: "maybe_short_pause",
    Moment.CURIOSITY: "maybe_curiosity",
}


def format_duration(seconds: float) -> str:
    """Whole minutes, rounded down: "under a minute", "25 min", "1 h", "2 h 5 min"."""
    minutes = int(max(seconds, 0.0) // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h" if rest == 0 else f"{hours} h {rest} min"


def _label(key: str, **values: object) -> str:
    return LABELS[key].format(**values)


def _item(key: str, knowledge: Knowledge, label_key: str, **values: object) -> ContextItem:
    return ContextItem(key, knowledge, _label(label_key, **values))


def _app_key(app: AppIdentity) -> str:
    """How apps are told apart: by bundle id, ignoring case. "" for a private app."""
    return "" if app.is_private else app.bundle_id.strip().casefold()


def _bundle_keys(bundle_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(key for b in bundle_ids if (key := b.strip().casefold()))


# Moments about one app: when that app is made private, their offered episodes
# are forgotten with everything else about it. Spending a pause is never
# forgotten, so a pause still gets one bubble at most.
_APP_MOMENTS = frozenset(
    m.value
    for m in (
        Moment.PAUSE_AFTER_STRETCH,
        Moment.LONG_STRETCH,
        Moment.RETURN_TO_APP,
        Moment.SETTLED_IN,
        Moment.SHORT_PAUSE,
    )
) | {"settle"}


# -- Internal records -------------------------------------------------------------


@dataclass(slots=True)
class _Stint:
    """The current stint as this memory knows it. ``active`` is the tracker's
    estimate; ``mem_base`` is what it had before this memory started (not
    counted), ``day_base`` what it had before today began (not today's)."""

    app: AppIdentity
    started: float
    active: float
    mem_base: float
    day_base: float
    fresh: bool  # began after this memory and today started: may be "new today"

    def __repr__(self) -> str:
        return f"_Stint({self.app!r}, active={self.active:.0f})"

    @property
    def known_active(self) -> float:
        return max(self.active - self.mem_base, 0.0)

    @property
    def today_active(self) -> float:
        return max(self.active - self.day_base, 0.0)


@dataclass(slots=True)
class _AppDay:
    app: AppIdentity
    active: float = 0.0  # finished stints today
    last_ended: float | None = None

    def __repr__(self) -> str:
        return f"_AppDay({self.app!r}, active={self.active:.0f})"


@dataclass(frozen=True, slots=True)
class _Left:
    """The stint the user just switched away from (never a private one)."""

    app: AppIdentity
    started: float
    active: float
    switched: float

    def __repr__(self) -> str:
        return f"_Left({self.app!r}, active={self.active:.0f})"


@dataclass(frozen=True, slots=True)
class _Return:
    app: AppIdentity
    switched: float
    away: float

    def __repr__(self) -> str:
        return f"_Return({self.app!r}, away={self.away:.0f})"


@dataclass(frozen=True, slots=True)
class _Back:
    gap_start: float
    gap: float
    returned: float


@dataclass(frozen=True, slots=True)
class _Condition:
    """A moment whose condition holds, before the offered episodes are taken out.

    ``blocked_by``: keys that, once spent, stop it. ``spends``: keys spent when it
    is offered (its own key always among both).
    """

    moment: Moment
    episode: float
    app: AppIdentity | None
    minutes: float | None
    blocked_by: frozenset[tuple[str, float]]
    spends: frozenset[tuple[str, float]]
    fact_keys: tuple[str, ...]
    extra_facts: tuple[ContextItem, ...] = ()


def _own(moment: Moment, episode: float) -> tuple[str, float]:
    return (moment.value, episode)


def _cond(
    moment: Moment,
    episode: float,
    app: AppIdentity | None,
    seconds: float | None,
    fact_keys: tuple[str, ...],
    *,
    tags: tuple[tuple[str, float], ...] = (),
    uses: tuple[tuple[str, float], ...] = (),
    extra: tuple[ContextItem, ...] = (),
) -> _Condition:
    """``tags`` both block and are spent; ``uses`` are only spent."""
    blocked_by = frozenset({_own(moment, episode), *tags})
    minutes = None if seconds is None else seconds / 60.0
    return _Condition(
        moment, episode, app, minutes, blocked_by, blocked_by | set(uses), fact_keys, extra
    )


def _idle_reading(idle: float | None) -> float | None:
    """The idle time as a reading: not a number, endless or below zero is unknown.

    Such a value says nothing about the last input, and it must not reach the
    arithmetic or the labels (a NaN once raised there, on the UI tick).
    """
    if idle is None or not math.isfinite(idle) or idle < 0.0:
        return None
    return idle


def _input_items(idle: float | None, locked: bool | None, camera: bool | None) -> list[ContextItem]:
    obs, unk = Knowledge.OBSERVED, Knowledge.UNKNOWN
    if idle is None:
        items = [_item("idle", unk, "idle_unknown")]
    elif idle < INPUT_RETURNED_SECONDS:
        items = [_item("idle", obs, "idle_now")]
    elif idle < 60:
        items = [_item("idle", obs, "idle_short")]
    else:
        items = [_item("idle", obs, "idle_long", duration=format_duration(idle))]
    if locked is None:
        items.append(_item("screen", unk, "lock_unknown"))
    else:
        items.append(_item("screen", obs, "locked" if locked else "unlocked"))
    if camera is True:
        items.append(_item("camera", obs, "camera_face"))
    elif camera is False:
        items.append(_item("camera", obs, "camera_no_face"))
    return items


# -- Working memory ---------------------------------------------------------------


class WorkingMemory:
    """Today's desktop context, in RAM only. See the module docstring.

    The app calls ``update`` on every tick with the tracker's ``AppActivity``,
    ``note_wake`` when its sleep detector reports a wake, ``set_settings`` on
    every change to the App Awareness settings, and ``clear`` when the user
    clears it. The engagement rules call ``front_app`` and ``moments`` and
    report each candidate they turn into a bubble with ``mark_offered``. The
    transparency panel calls ``snapshot``; later milestones listen with
    ``add_observer``. Finished stints reach later milestones from the app
    tracker, which owns the ``StintSink``: this memory sends nothing anywhere.
    """

    def __init__(
        self,
        thresholds: MomentThresholds | None = None,
        *,
        enabled: bool = False,
    ) -> None:
        self.thresholds = thresholds or MomentThresholds()
        self._enabled = enabled
        self._private: frozenset[str] = frozenset()  # casefolded bundle ids
        self._observers: list[ContextObserver] = []
        self._generation = 0  # moves on every reset or scrub: older snapshots are stale
        self._reset(None)

    # -- lifecycle ----------------------------------------------------------------

    def _reset(self, at: float | None) -> None:
        self._generation += 1
        self._last_signature: tuple[object, ...] | None = None
        self._since = at  # this memory's start: nothing from before it is used
        self._last_at: float | None = None
        self._idle: float | None = None
        self._locked: bool | None = None
        self._camera: bool | None = None
        self._switches: int | None = None
        self._front: AppIdentity | None = None
        self._stint: _Stint | None = None
        self._apps: dict[str, _AppDay] = {}
        self._recorded: set[tuple[str, float]] = set()
        self._stretch_base: dict[str, float] = {}
        self._left: _Left | None = None
        self._prev_key: str | None = None  # last known non-private app, for switches
        self._return: _Return | None = None
        self._back: _Back | None = None
        self._last_switch_at: float | None = None
        self._last_input_at: float | None = None
        self._run_since: float | None = None
        self._returned_at: float | None = None
        self._gap_interrupted = False
        self._day: date | None = None
        self._day_start: float | None = None
        self._day_covered = False  # this memory saw the whole of today
        self._unknown_idle = 0  # unreadable idle samples in a row
        self._day_active = 0.0
        self._new_day = False
        self._rolled_at: float | None = None  # when the date last moved forward
        self._first_input_at: float | None = None
        self._switching_since: float | None = None
        self._switching_offered_at: float | None = None
        self._return_offered_at: float | None = None
        # Today's active time per app when the rules last offered a moment.
        self._offered_base: dict[str, float] = {}
        # The same when the curiosity count last started, and when that was
        # (its episode). See ``_restart_curiosity`` for what starts it again.
        self._curiosity_base: dict[str, float] = {}
        self._curiosity_since = at
        # Active seconds in that window while the front app was unknown: a
        # plain figure, with nothing about the app that could not be read.
        self._curiosity_unknown = 0.0
        # Offered episodes, each with the app it was about (``None`` if none).
        self._spent: dict[tuple[str, float], str | None] = {}
        self._spends: dict[tuple[str, float], tuple[frozenset[tuple[str, float]], str | None]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def clear(self, at: float) -> None:
        """Forget everything at once: stints, day totals, offered episodes."""
        self._reset(at)
        log.debug("working memory cleared")
        self._notify(at)

    def disable(self, at: float) -> None:
        """App Awareness turned off: forget everything and keep no app identity."""
        self._enabled = False
        self._reset(at)
        log.debug("working memory disabled and cleared")
        self._notify(at)

    def enable(self, at: float) -> None:
        """App Awareness turned on: start from an empty memory."""
        self._enabled = True
        self._reset(at)
        log.debug("working memory enabled")
        self._notify(at)

    def set_settings(self, settings: AwarenessSettings, at: float) -> None:
        """Apply the user's App Awareness settings at once, before any update.

        The integration calls this on every settings change. Turning awareness
        off drops everything (``disable``); turning it on starts from an empty
        memory (``enable``). An app newly on the private list is scrubbed from
        every record in this same call, so nothing later names, times or
        counts it. Other settings (generic names, quiet apps, the mode) are the
        engagement rules' business and change nothing here.
        """
        private = _bundle_keys(settings.private_apps)
        newly = private - self._private
        self._private = private
        if settings.enabled and not self._enabled:
            self.enable(at)
        elif not settings.enabled and self._enabled:
            self.disable(at)
        elif newly:
            self._scrub(newly)
            log.debug("working memory: apps made private were scrubbed")
            self._notify(at)

    def _scrub(self, keys: frozenset[str]) -> None:
        """Forget everything about the apps with these keys, at once."""
        self._generation += 1
        self._last_signature = None
        front = self._front
        if front is not None and _app_key(front) in keys:
            self._front = PRIVATE_APP
        stint = self._stint
        if stint is not None and _app_key(stint.app) in keys:
            self._stint = _Stint(PRIVATE_APP, stint.started, 0.0, 0.0, 0.0, fresh=False)
        for key in keys & self._apps.keys():
            del self._apps[key]
        self._recorded = {r for r in self._recorded if r[0] not in keys}
        self._stretch_base = {k: v for k, v in self._stretch_base.items() if k not in keys}
        self._offered_base = {k: v for k, v in self._offered_base.items() if k not in keys}
        self._curiosity_base = {k: v for k, v in self._curiosity_base.items() if k not in keys}
        # An app made private may have been the one in front while the front
        # app could not be read: none of that time is kept.
        self._curiosity_unknown = 0.0
        if self._prev_key in keys:
            self._prev_key = None
        if self._left is not None and _app_key(self._left.app) in keys:
            self._left = None
        if self._return is not None and _app_key(self._return.app) in keys:
            self._return = None
        self._spent = {k: a for k, a in self._spent.items() if a not in keys}
        self._spends = {k: v for k, v in self._spends.items() if v[1] not in keys}

    def _screen(self, app: AppIdentity | None) -> AppIdentity | None:
        """The app as this memory may keep it: private ones become ``PRIVATE_APP``."""
        if app is None:
            return None
        if app.is_private:
            return PRIVATE_APP
        key = _app_key(app)
        if not key:
            return None  # no bundle id: cannot be told apart, so unknown
        return PRIVATE_APP if key in self._private else app

    def _visible(self, recent: Iterable[AppStint]) -> tuple[AppStint, ...]:
        """The tracker's finished stints this memory may use: none of a private app."""
        return tuple(
            s
            for s in recent
            if not s.app.is_private and s.ended is not None and _app_key(s.app) not in self._private
        )

    def note_wake(self, at: float) -> None:
        """The computer woke from sleep (from the app's sleep detector).

        It may come just before or just after the first update after the wake;
        either way the gap counts as interrupted, and a date change seen on
        that update still leads to the first activity of the day.
        """
        self._interrupt("sleep")
        rolled = self._rolled_at
        if rolled is not None and at - rolled <= MAX_TICK_GAP and self._first_input_at is None:
            self._new_day = True

    def add_observer(self, observer: ContextObserver) -> None:
        self._observers.append(observer)

    def remove_observer(self, observer: ContextObserver) -> None:
        if observer in self._observers:
            self._observers.remove(observer)

    def __repr__(self) -> str:
        return (
            f"WorkingMemory(enabled={self._enabled}, apps_today={len(self._apps)}, "
            f"active_today={self._day_active:.0f}s)"
        )

    # -- input --------------------------------------------------------------------

    def update(self, activity: AppActivity, *, today: date, camera_present: bool | None) -> None:
        """Take the tracker's reading at ``activity.at`` (about once a second)."""
        at = activity.at
        if self._last_at is not None and at < self._last_at:
            return  # not monotonic: ignore rather than guess
        if self._since is None:
            self._since = at
        if self._curiosity_since is None:
            self._curiosity_since = at
        dt = None if self._last_at is None else at - self._last_at
        idle = _idle_reading(activity.idle_seconds)
        locked = activity.locked
        unseen = dt is not None and dt > MAX_TICK_GAP
        if unseen:
            self._interrupt("gap between updates")
        elif (
            dt is not None
            and idle is not None
            and self._idle is not None
            and idle > self._idle + dt + IDLE_JUMP_SECONDS
        ):
            unseen = True
            self._interrupt("idle time grew faster than the clock")
        if locked is True and self._locked is not True:
            self._interrupt("screen locked")

        active = (
            not unseen
            and dt is not None
            and locked is not True
            and idle is not None
            and idle < ACTIVE_IDLE_SECONDS
        )
        if (
            active
            and dt is not None
            and self._enabled
            and self._front is None
            and self._screen(activity.current) is None
        ):
            # The front app was unknown at both ends of this second, so the
            # second is in no app's total and in no private app. It is counted
            # for the curiosity moment as plain seconds, before anything below
            # may start that count again.
            self._curiosity_unknown += dt

        self._roll_day(at, today)
        if self._enabled:
            self._take_app(at, activity)
            self._switches = activity.switches_last_5_min
            if locked is True:
                self._prev_key = None  # the first app after the lock is not a switch
        else:
            self._front, self._stint, self._switches = None, None, None
        self._take_input(at, idle, locked)
        if locked is True:
            self._gap_interrupted = True
        if active and dt is not None:
            self._day_active += dt
        self._take_switching(at)

        self._idle, self._locked, self._camera = idle, locked, camera_present
        self._last_at = at
        self._notify(at)

    def _interrupt(self, reason: str) -> None:
        """Lock or sleep: drop what was available, and mark the gap as interrupted."""
        if self._last_at is not None:
            for cond in self._candidates_raw(self._last_at):
                self._spend(cond.spends, cond.app)
        self._gap_interrupted = True
        self._prev_key = None  # the first app after a lock or sleep is not a switch
        self._left = self._return = self._back = None
        self._returned_at = None
        self._first_input_at = None
        self._switching_since = None
        log.debug("working memory: interruption (%s)", reason)

    def _roll_day(self, at: float, today: date) -> None:
        if self._day == today:
            return
        previous = self._day
        self._day, self._day_start = today, at
        if previous is None:
            return
        self._new_day = today > previous
        # Only a forward rollover seen by this memory means it saw the day begin.
        self._day_covered = self._new_day
        self._rolled_at = at if self._new_day else None
        self._first_input_at = None
        self._day_active = 0.0
        self._apps = {}
        self._recorded = set()
        self._stretch_base = {}
        self._offered_base = {}
        self._return = None
        self._left = None
        self._spends = {}
        if self._stint is not None:
            self._stint.day_base = self._stint.active
            self._stint.fresh = False
        self._restart_curiosity(at)  # today's totals start again, and the count with them
        log.debug("working memory: new day")

    def _take_app(self, at: float, activity: AppActivity) -> None:
        current = self._screen(activity.current)
        recent = self._visible(activity.recent)
        self._front = current
        self._import_recent(recent)
        if current is None:
            return  # unknown: the current stint may go on; nothing is assumed
        key = _app_key(current)
        started = None if current.is_private else activity.current_since
        old = self._stint
        if started is None:
            started = old.started if old is not None and _app_key(old.app) == key else at
        if old is None or _app_key(old.app) != key or old.started != started:
            done = self._finish(old, recent) if old is not None else None
            self._left = self._return = None
            # A switch as the tracker counts one: from the last known app to
            # another, with no lock or sleep between, private apps skipped over.
            prev = self._prev_key
            if not current.is_private and prev is not None and prev != key:
                self._last_switch_at = started
                self._return = self._returning(current, started, recent)
                if old is not None and done is not None and _app_key(old.app) == prev:
                    self._left = _Left(old.app, old.started, old.known_active, done.ended or at)
            before = self._since is not None and started < self._since
            active = 0.0 if current.is_private else activity.current_active_seconds
            base = active if before else 0.0
            fresh = (
                not before
                and self._day_start is not None
                and started >= self._day_start
                and not (old is None and self._last_at is None)
            )
            self._stint = _Stint(current, started, active, base, base, fresh)
        else:
            old.app = current  # the display name may have been refreshed
            old.active = 0.0 if current.is_private else activity.current_active_seconds
        if not current.is_private:
            self._prev_key = key

    def _finish(self, stint: _Stint, recent: tuple[AppStint, ...]) -> AppStint | None:
        """Record a stint that ended (never a private one) with the tracker's own
        figures for it. A stint the tracker does not list (too short to count,
        or scrubbed) is not recorded: this memory keeps no timing of its own."""
        if stint.app.is_private:
            return None
        bundle = _app_key(stint.app)
        done = next(
            (d for d in recent if _app_key(d.app) == bundle and d.started == stint.started),
            None,
        )
        if done is None or done.ended is None:
            return None
        stint.active = done.active_seconds
        key = (bundle, stint.started)
        if key not in self._recorded:
            self._recorded.add(key)
            record = self._apps.setdefault(bundle, _AppDay(stint.app))
            record.app = stint.app
            record.active += stint.today_active
            if record.last_ended is None or done.ended > record.last_ended:
                record.last_ended = done.ended
        return done

    def _import_recent(self, recent: Iterable[AppStint]) -> None:
        """Stints this memory missed (between updates), counted once."""
        for done in recent:
            app = done.app
            if app.is_private or done.ended is None:
                continue
            if self._since is None or done.started < self._since:
                continue
            if self._day_start is not None and done.started < self._day_start:
                continue
            key = (_app_key(app), done.started)
            if key in self._recorded:
                continue
            stint = self._stint
            if stint is not None and (_app_key(stint.app), stint.started) == key:
                continue  # finished in ``_finish`` with the switch it belongs to
            self._recorded.add(key)
            record = self._apps.setdefault(key[0], _AppDay(app))
            record.active += done.active_seconds
            if record.last_ended is None or done.ended > record.last_ended:
                record.last_ended = done.ended

    def _returning(
        self, to: AppIdentity, at: float, recent: tuple[AppStint, ...]
    ) -> _Return | None:
        """A return to an app used earlier today, after enough time in other apps.

        Picking something up again means the app's last stint was a real
        stretch (``RETURN_STINT_SECONDS`` of active time), not a glance: coming
        back to a chat checked now and then is not a return. Time "in other
        apps" is only time another known, non-private app was in front, as the
        tracker timed it: locked, asleep, unknown and private time is not
        counted, and is never shown as anything.
        """
        key = _app_key(to)
        record = self._apps.get(key)
        if record is None or record.last_ended is None or record.active < USED_EARLIER_SECONDS:
            return None
        last = next((d for d in recent if _app_key(d.app) == key), None)
        if last is None or last.active_seconds < RETURN_STINT_SECONDS:
            return None
        left = record.last_ended
        away = sum(
            d.ended - d.started
            for d in recent
            if d.ended is not None
            and _app_key(d.app) != key
            and d.started >= left
            and d.ended <= at
        )
        if away < self.thresholds.return_after_seconds:
            return None
        return _Return(to, at, away)

    def _take_input(self, at: float, idle: float | None, locked: bool | None) -> None:
        if idle is None:
            # Unknown is not "no input". One unreadable sample is a blip: the
            # last input stays known (the next reading's idle time covers the
            # second it was unknown), so a pause stays the same episode. Two
            # in a row forget it, and nothing is said about the unknown time.
            self._unknown_idle += 1
            if self._unknown_idle > 1:
                self._run_since = self._last_input_at = None
            return
        self._unknown_idle = 0
        input_at = at - idle
        if self._last_input_at is None:
            self._last_input_at = input_at
            self._run_since = input_at if idle < RUN_GAP_SECONDS else None
            return
        if input_at <= self._last_input_at + INPUT_JITTER:
            return  # no new input since the last reading
        gap_start, gap = self._last_input_at, input_at - self._last_input_at
        interrupted, self._gap_interrupted = self._gap_interrupted, False
        self._last_input_at = input_at
        if gap >= RUN_GAP_SECONDS or self._run_since is None:
            self._run_since = input_at
        if gap >= BREAK_IDLE_SECONDS:
            self._returned_at = at
        if not interrupted and gap >= self.thresholds.back_after_seconds:
            self._back = _Back(gap_start, gap, at)
        if interrupted or gap >= self.thresholds.pause_min_seconds:
            self._stretch_base = self._totals()
            self._restart_curiosity(at)  # back from a pause, a lock or sleep
        if self._new_day and locked is not True:
            self._new_day = False
            if interrupted or gap >= self.thresholds.back_after_seconds:
                self._first_input_at = at

    def _take_switching(self, at: float) -> None:
        count = self._switches
        if count is not None and count >= self.thresholds.switching_count:
            if self._switching_since is None:
                self._switching_since = at
        else:
            self._switching_since = None

    # -- derived values -----------------------------------------------------------

    def _totals(self) -> dict[str, float]:
        totals = {bundle: record.active for bundle, record in self._apps.items()}
        stint = self._stint
        if stint is not None and not stint.app.is_private:
            bundle = _app_key(stint.app)
            totals[bundle] = totals.get(bundle, 0.0) + stint.today_active
        return totals

    @property
    def active_today(self) -> float | None:
        """Estimated active seconds counted today; None before the first reading."""
        return None if self._day is None else self._day_active

    def _app_today(self, bundle: str) -> float:
        return self._totals().get(bundle, 0.0)

    def _fresh(self, now: float) -> bool:
        return self._last_at is not None and now - self._last_at <= MAX_TICK_GAP

    def _named_front(self) -> AppIdentity | None:
        front = self._front
        return None if front is None or front.is_private else front

    def front_app(self, now: float) -> AppIdentity | None:
        """The front app: ``PRIVATE_APP`` if private, ``None`` if unknown or awareness is off."""
        if not self._enabled or not self._fresh(now) or self._front is None:
            return None
        return PRIVATE_APP if self._front.is_private else self._front

    def _at_breakpoint(self, now: float) -> bool:
        idle = self._idle
        recent_switch = (
            self._last_switch_at is not None and now - self._last_switch_at <= BREAK_WINDOW_SECONDS
        )
        if idle is None:
            return recent_switch
        if idle >= BREAK_IDLE_SECONDS:
            return True
        starts = [t for t in (self._run_since, self._last_switch_at) if t is not None]
        run_start = max(starts) if starts else None
        if (
            idle < RUN_GAP_SECONDS
            and run_start is not None
            and now - run_start >= self.thresholds.breakpoint_quiet_seconds
        ):
            return False  # continuous input in the same app
        returned = self._returned_at is not None and now - self._returned_at <= BREAK_WINDOW_SECONDS
        return recent_switch or returned

    def _in_pause(self) -> bool:
        idle = self._idle
        t = self.thresholds
        return (
            self._locked is False
            and idle is not None
            and t.pause_min_seconds <= idle <= t.pause_max_seconds
            and not self._gap_interrupted
            and self._last_input_at is not None
        )

    # -- moments ------------------------------------------------------------------

    def _candidates_raw(self, now: float) -> list[_Condition]:
        """Moments whose conditions hold at ``now``, offered or not."""
        if not self._enabled or not self._fresh(now) or self._locked is True:
            return []  # with App Awareness off, no moment at all
        if self._front is not None and self._front.is_private:
            return []  # nothing while a private app is in front
        found = [
            self._pause_after_stretch(),
            self._back_from_pause(now),
            self._first_activity(now),
            self._long_day(),
            self._long_stretch(now),
            self._frequent_switching(now),
            self._return_to_app(now),
            self._settled_in(),
            self._short_pause(),
            self._curiosity(),
        ]
        return [c for c in found if c is not None]

    def _named_stint(self) -> _Stint | None:
        """The current stint when its app is known, named and in front."""
        front = self._named_front() if self._enabled else None
        stint = self._stint
        if front is None or stint is None or _app_key(stint.app) != _app_key(front):
            return None
        return stint

    def _pause_after_stretch(self) -> _Condition | None:
        stint = self._named_stint()
        gap_start = self._last_input_at
        if stint is None or gap_start is None or not self._in_pause():
            return None
        stretch = self._stretch(stint)
        if stretch < self.thresholds.stretch_seconds:
            return None
        return _cond(
            Moment.PAUSE_AFTER_STRETCH,
            gap_start,
            stint.app,
            stretch,
            ("front", "idle", "active_app", "why_pause", "at_desk"),
            tags=(("pause", gap_start),),
        )

    def _stretch(self, stint: _Stint) -> float:
        """Active time in the stint's app since its last pause (today)."""
        bundle = _app_key(stint.app)
        return self._app_today(bundle) - self._stretch_base.get(bundle, 0.0)

    def _short_pause(self) -> _Condition | None:
        """A pause of a minute or so in a long session in one named app."""
        stint = self._named_stint()
        gap_start, idle, t = self._last_input_at, self._idle, self.thresholds
        if stint is None or gap_start is None or idle is None:
            return None
        if not t.short_pause_min_seconds <= idle <= t.short_pause_max_seconds:
            return None
        if self._locked is not False or self._gap_interrupted:
            return None
        if self._stretch(stint) >= t.stretch_seconds:
            return None  # a long stretch: this pause is the pause after it
        bundle = _app_key(stint.app)
        since = self._app_today(bundle) - self._offered_base.get(bundle, 0.0)
        if since < t.short_pause_after_seconds:
            return None
        return _cond(
            Moment.SHORT_PAUSE,
            gap_start,
            stint.app,
            since,
            ("front", "idle", "active_app", "why_pause", "at_desk"),
            tags=(("pause", gap_start),),
        )

    def _back_from_pause(self, now: float) -> _Condition | None:
        back = self._back
        if back is None or now - back.returned > FRESH_SECONDS:
            return None
        returned = _item(
            "returned", Knowledge.OBSERVED, "returned", duration=format_duration(back.gap)
        )
        return _cond(
            Moment.BACK_FROM_PAUSE,
            back.gap_start,
            self._named_front() if self._enabled else None,
            back.gap,
            ("idle", "why_pause", "at_desk"),
            tags=(("pause", back.gap_start),),
            extra=(returned,),
        )

    def _long_stretch(self, now: float) -> _Condition | None:
        limit = self.thresholds.long_stretch_seconds
        left = self._left
        if left is not None and left.active >= limit and now - left.switched <= FRESH_SECONDS:
            return _cond(
                Moment.LONG_STRETCH,
                left.started,
                left.app,
                left.active,
                ("left_app", "what_in_app"),
                uses=(("settle", left.started),),
            )
        stint = self._named_stint()
        gap_start = self._last_input_at
        if stint is None or gap_start is None or not self._in_pause():
            return None
        if stint.known_active < limit:
            return None
        return _cond(
            Moment.LONG_STRETCH,
            stint.started,
            stint.app,
            stint.known_active,
            ("front", "active_app", "idle", "what_in_app", "why_pause"),
            tags=(("pause", gap_start),),
            uses=(("settle", stint.started),),
        )

    def _frequent_switching(self, now: float) -> _Condition | None:
        since = self._switching_since
        offered = self._switching_offered_at
        if since is None or (offered is not None and now - offered < SWITCHING_SPACING):
            return None
        return _cond(Moment.FREQUENT_SWITCHING, since, None, None, ("switches", "what_in_app"))

    def _return_to_app(self, now: float) -> _Condition | None:
        ret = self._return
        stint = self._named_stint()
        if ret is None or stint is None or now - ret.switched > FRESH_SECONDS:
            return None
        offered = self._return_offered_at
        if offered is not None and now - offered < RETURN_SPACING:
            return None
        if _app_key(stint.app) != _app_key(ret.app):
            return None
        back_in = _item(
            "back_in_app",
            Knowledge.OBSERVED,
            "back_in_app",
            name=_display(stint.app) or "the app",
            duration=format_duration(ret.away),
        )
        return _cond(
            Moment.RETURN_TO_APP,
            ret.switched,
            stint.app,
            ret.away,
            ("front", "app_today", "what_in_app"),
            extra=(back_in,),
        )

    def _settled_in(self) -> _Condition | None:
        stint = self._named_stint()
        if stint is None or not stint.fresh:
            return None
        if stint.today_active < self.thresholds.settled_seconds:
            return None
        earlier = self._apps.get(_app_key(stint.app))
        if earlier is not None and earlier.active >= USED_EARLIER_SECONDS:
            return None
        if earlier is not None:  # in front earlier today, but only briefly
            extra: tuple[ContextItem, ...] = (
                _item("brief_earlier", Knowledge.ESTIMATED, "brief_earlier"),
            )
        elif self._day_covered:
            extra = (_item("not_seen_today", Knowledge.OBSERVED, "not_seen_today"),)
        else:
            extra = ()  # part of today is unseen: whether it was used is unknown
        return _cond(
            Moment.SETTLED_IN,
            stint.started,
            stint.app,
            stint.today_active,
            ("front", "active_app", "what_in_app"),
            tags=(("settle", stint.started),),
            extra=extra,
        )

    def _first_activity(self, now: float) -> _Condition | None:
        first, day = self._first_input_at, self._day
        if first is None or day is None or now - first > FIRST_ACTIVITY_WINDOW:
            return None
        return _cond(
            Moment.FIRST_ACTIVITY_OF_DAY,
            float(day.toordinal()),
            None,
            None,
            ("at_desk",),
            extra=(_item("first_input", Knowledge.OBSERVED, "first_input"),),
        )

    def _long_day(self) -> _Condition | None:
        day = self._day
        if day is None or self._day_active < self.thresholds.long_day_seconds:
            return None
        return _cond(
            Moment.LONG_DAY,
            float(day.toordinal()),
            None,
            self._day_active,
            ("active_today", "at_desk"),
        )

    def _restart_curiosity(self, at: float) -> None:
        """Start the curiosity count again at ``at``: a new window, a new episode.

        The count is the estimated active time (time with input in the last
        minute) since the latest of the events below: the tracker's figure for
        each known, non-private app, and this memory's own seconds while the
        front app was unknown (``update``). The events:

        * the last moment the rules offered, of any kind (``mark_offered``):
          she has just had something to say;
        * the memory starting: App Awareness turned on, or the memory cleared
          (``_reset``; nothing from before it is used);
        * the date changing: today's totals start again, so a base from
          yesterday would mean nothing;
        * input coming back after a pause of ``pause_min_seconds`` or after a
          lock or sleep: the pause moments and the greeting own that return,
          and the session starts again from it. Without this a moment dropped
          on a lock or sleep (``_interrupt``) would never come back.

        Time in a private app is in no total, so it is never counted here; an
        app made private later is taken out of the base with everything else,
        and the seconds with the front app unknown go with it (``_scrub``).
        Of an unknown app nothing but those seconds is kept. An older window
        can never come back, so its offered and pending episodes are forgotten
        rather than kept.
        """
        self._curiosity_base = self._totals()
        self._curiosity_since = at
        self._curiosity_unknown = 0.0
        own = Moment.CURIOSITY.value
        self._spent = {k: a for k, a in self._spent.items() if k[0] != own}
        self._spends = {k: v for k, v in self._spends.items() if k[0] != own}

    def _active_since_curiosity(self) -> float:
        """Estimated active time since the count last started, never in a private app."""
        base = self._curiosity_base
        # A finished stint takes the tracker's figure, which may be lower than
        # what was seen while it ran: an app never counts below zero.
        known = sum(
            max(active - base.get(bundle, 0.0), 0.0) for bundle, active in self._totals().items()
        )
        return known + self._curiosity_unknown

    def _curiosity(self) -> _Condition | None:
        """A good moment for a chat during ordinary use: nothing needs to have happened.

        Proposed while the user is around (input within
        ``curiosity_max_idle_seconds``: longer is a pause, which the pause
        moments own, and nobody may be there) once there has been
        ``curiosity_active_seconds`` of active time since the count last
        started (``_restart_curiosity``). Not between a lock or sleep and the
        first input after it: that input starts the count again. The front
        app may be unknown; then the candidate carries no app. It blocks and
        uses up nothing but its own window: another moment offered starts the
        count again through the base, not through the offered episodes.
        """
        idle, since, t = self._idle, self._curiosity_since, self.thresholds
        if since is None or idle is None or idle >= t.curiosity_max_idle_seconds:
            return None
        if self._gap_interrupted:
            return None
        if self._active_since_curiosity() < t.curiosity_active_seconds:
            return None
        stint = self._named_stint()
        if stint is None:
            # No known app in front: the day's figure is the estimate there is.
            return _cond(
                Moment.CURIOSITY, since, self._named_front(), None, ("front", "active_today")
            )
        facts = ("front", "active_app")
        return _cond(Moment.CURIOSITY, since, stint.app, stint.known_active, facts)

    def moments(self, now: float) -> list[MomentCandidate]:
        """Moments available at ``now``: their condition holds and they were not offered."""
        conditions = [
            c for c in self._candidates_raw(now) if not (c.blocked_by & self._spent.keys())
        ]
        if not conditions:
            return []
        items = {item.key: item for item in self._items(now, facts_only=True)}
        breakpoint_now = self._at_breakpoint(now)
        out: list[MomentCandidate] = []
        for cond in conditions:
            app_key = None if cond.app is None else _app_key(cond.app)
            self._spends[_own(cond.moment, cond.episode)] = (cond.spends, app_key)
            facts = tuple(items[k] for k in cond.fact_keys if k in items) + cond.extra_facts
            key = _INFERRED_KEY[cond.moment]
            out.append(
                MomentCandidate(
                    moment=cond.moment,
                    at=now,
                    episode=cond.episode,
                    app=cond.app,
                    minutes=cond.minutes,
                    at_breakpoint=breakpoint_now,
                    camera_present=self._camera,
                    facts=(*facts, _item(key, Knowledge.INFERRED, key)),
                    idle_seconds=self._idle,
                )
            )
        return out

    def mark_offered(self, candidate: MomentCandidate) -> None:
        """The rules used ``candidate``: never propose its episode (or what it uses up) again.

        A candidate from before a disable or a clear, or about an app made
        private since, is ignored: nothing about it may be kept.
        """
        app = candidate.app
        if not self._enabled or (self._since is not None and candidate.at < self._since):
            return
        if app is not None and not app.is_private and _app_key(app) in self._private:
            return
        own = _own(candidate.moment, candidate.episode)
        spends, _ = self._spends.pop(own, (frozenset(), None))
        self._spend(spends | {own}, app)
        if candidate.moment is Moment.FREQUENT_SWITCHING:
            self._switching_offered_at = candidate.at
        elif candidate.moment is Moment.RETURN_TO_APP:
            self._return_offered_at = candidate.at
        if candidate.moment is not Moment.CURIOSITY:
            # A short pause counts from here. Not from a curiosity bubble: in
            # Companion one comes every ten minutes or so, and the question
            # for a pause would then never be asked at all. The mode's gap
            # still keeps the two apart.
            self._offered_base = self._totals()
        # So does the curiosity moment, in a new window. The memory's own
        # clock names it, so a candidate reported late cannot bring an older
        # window back.
        at = candidate.at if self._last_at is None else max(candidate.at, self._last_at)
        self._restart_curiosity(at)

    def _spend(self, keys: Iterable[tuple[str, float]], app: AppIdentity | None) -> None:
        app_key = None if app is None or app.is_private else _app_key(app)
        for key in keys:
            self._spent[key] = app_key if key[0] in _APP_MOMENTS else None

    # -- transparency -------------------------------------------------------------

    def snapshot(self, now: float) -> ContextSnapshot:
        """What Moyena knows at ``now``, each item labelled with how she knows it."""
        return ContextSnapshot(now, self._enabled, tuple(self._items(now)))

    def _items(self, now: float, *, facts_only: bool = False) -> list[ContextItem]:
        """The items of a snapshot at ``now``.

        ``facts_only`` is for ``moments``, which runs on every tick: the same
        items without the possibilities. No moment carries those as a fact
        (each candidate adds its own), and they would mean working out every
        condition a second time.
        """
        fresh = self._fresh(now)
        on = "awareness_on" if self._enabled else "awareness_off"
        items = [_item("awareness", Knowledge.OBSERVED, on)]
        items += self._app_items(now, fresh)
        idle = self._idle if fresh else None
        locked = self._locked if fresh else None
        camera = self._camera if fresh else None
        items += _input_items(idle, locked, camera)
        if self._day is not None:
            items.append(
                _item(
                    "active_today",
                    Knowledge.ESTIMATED,
                    "active_today",
                    duration=format_duration(self._day_active),
                )
            )
        left = self._left
        if self._enabled and fresh and left is not None and now - left.switched <= FRESH_SECONDS:
            items.append(
                _item(
                    "left_app",
                    Knowledge.ESTIMATED,
                    "left_app",
                    duration=format_duration(left.active),
                    name=_display(left.app) or "the previous app",
                )
            )
        if not facts_only:
            # Possibilities, only while their conditions hold.
            if idle is not None and idle >= self.thresholds.pause_min_seconds and locked is False:
                items.append(_item("maybe_quiet", Knowledge.INFERRED, "maybe_quiet"))
            seen: set[str] = set()
            for cond in self._candidates_raw(now):
                key = _INFERRED_KEY[cond.moment]
                if key not in seen:
                    seen.add(key)
                    items.append(_item(key, Knowledge.INFERRED, key))
        # What cannot be told from the permitted signals.
        if idle is not None and idle >= BREAK_IDLE_SECONDS:
            items.append(_item("why_pause", Knowledge.UNKNOWN, "why_pause"))
        if camera is None:
            items.append(_item("at_desk", Knowledge.UNKNOWN, "at_desk"))
        front = self._front if fresh and self._enabled else None
        if front is not None and not front.is_private:
            items.append(_item("what_in_app", Knowledge.UNKNOWN, "what_in_app"))
        return items

    def _app_items(self, now: float, fresh: bool) -> list[ContextItem]:
        obs, est, unk = Knowledge.OBSERVED, Knowledge.ESTIMATED, Knowledge.UNKNOWN
        if not self._enabled:
            return [_item("front", unk, "front_off")]
        switches = (
            _item("switches", obs, "switches", count=self._switches)
            if fresh and self._switches is not None
            else _item("switches", unk, "switches_unknown")
        )
        front = self._front if fresh else None
        if front is None:
            return [_item("front", unk, "front_unknown"), switches]
        if front.is_private:
            # Shown exactly like an unknown app: the panel must not reveal that a
            # private app is in use.
            return [_item("front", unk, "front_unknown"), switches]
        name = _display(front)
        items = [
            _item("front", obs, "front", name=name)
            if name
            else _item("front", obs, "front_unnamed")
        ]
        stint = self._named_stint()
        if stint is not None:
            today = self._app_today(_app_key(front))
            items += [
                _item(
                    "in_front_for",
                    obs,
                    "in_front_for",
                    duration=format_duration(now - stint.started),
                ),
                _item(
                    "active_app", est, "active_app", duration=format_duration(stint.known_active)
                ),
                _item("app_today", est, "app_today", duration=format_duration(today)),
            ]
        items.append(switches)
        return items

    # -- observers ----------------------------------------------------------------

    def _notify(self, at: float) -> None:
        if not self._observers:
            return
        snapshot = self.snapshot(at)
        signature: tuple[object, ...] = (
            snapshot.awareness_enabled,
            tuple((i.key, i.knowledge, i.label) for i in snapshot.items),
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature
        generation = self._generation
        for observer in list(self._observers):
            if self._generation != generation:
                return  # an observer disabled, cleared or scrubbed: this snapshot is stale
            try:
                observer.on_snapshot(snapshot)
            except Exception as exc:  # an observer must not stop the memory
                log.warning("context observer failed: %s", type(exc).__name__)


def _display(app: AppIdentity) -> str:
    return "" if app.is_private else app.display_name


__all__ = [
    "ACTIVE_IDLE_SECONDS",
    "LABELS",
    "MAX_TICK_GAP",
    "WorkingMemory",
    "format_duration",
]
