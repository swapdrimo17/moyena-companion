"""Working memory for desktop awareness (Milestone 1): scripted timelines.

Every test runs on explicit monotonic timestamps through a small fake tracker
(``Desk``) that builds ``AppActivity`` values the way the contract describes
them, once a second. Nothing here depends on the real tracker or on Qt.
"""

from __future__ import annotations

import itertools
import logging
import random
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta

import pytest

from moyena.awareness.context import LABELS, MAX_TICK_GAP, WorkingMemory, format_duration
from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ContextItem,
    ContextSnapshot,
    Knowledge,
    Moment,
    MomentCandidate,
    MomentThresholds,
)

MIN = 60.0
DAY1 = date(2026, 12, 14)

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
MAIL = AppIdentity("com.example.mail", "Mail", AppCategory.MESSAGING)
CHAT = AppIdentity("com.example.chat", "Chat", AppCategory.MESSAGING)
NOTES = AppIdentity("com.example.notes", "Notes", AppCategory.DOCUMENTS)
CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.OTHER)


@dataclass
class Desk:
    """A fake tracker and desk: one ``AppActivity`` a second into the memory."""

    memory: WorkingMemory
    t: float = 1000.0
    day: date = DAY1
    app: AppIdentity | None = None
    since: float | None = None
    active: float = 0.0
    last_input: float = 1000.0
    locked: bool | None = False
    idle_known: bool = True
    idle_jitter: float = 0.0  # sampling noise added to the idle reading
    camera: bool | None = None
    switch_times: list[float] = field(default_factory=list)
    recent: list[AppStint] = field(default_factory=list)
    seen: list[MomentCandidate] = field(default_factory=list)

    # -- driving --------------------------------------------------------------

    def tick(self, *, typing: bool = True) -> None:
        self.t += 1.0
        if typing and not self.locked:
            self.last_input = self.t
        if not self.locked and self.t - self.last_input < 60 and self.app is not None:
            self.active += 1.0
        self.push()

    def push(self) -> None:
        window = [s for s in self.switch_times if self.t - s < 300]
        activity = AppActivity(
            at=self.t,
            current=self.app,
            current_since=self.since if self.app is not None else None,
            current_active_seconds=self.active if self.app is not None else 0.0,
            switches_last_5_min=len(window),
            idle_seconds=(self.t - self.last_input + self.idle_jitter) if self.idle_known else None,
            locked=self.locked,
            recent=tuple(self.recent[:20]),
        )
        self.memory.update(activity, today=self.day, camera_present=self.camera)

    def use(self, seconds: float, *, collect: bool = True) -> None:
        """Continuous input in the current app."""
        for _ in range(int(seconds)):
            self.tick()
            if collect:
                self.seen += self.memory.moments(self.t)

    def idle(self, seconds: float, *, collect: bool = True) -> None:
        for _ in range(int(seconds)):
            self.tick(typing=False)
            if collect:
                self.seen += self.memory.moments(self.t)

    def switch(self, app: AppIdentity | None) -> None:
        if self.app is not None and self.since is not None:
            self.recent.insert(0, AppStint(self.app, self.since, self.t, self.active))
        self.t += 1.0
        self.last_input = self.t
        self.app, self.since, self.active = app, self.t, 0.0
        self.switch_times.append(self.t)
        self.push()

    def lock(self, seconds: float) -> None:
        self.locked = True
        for _ in range(int(seconds)):
            self.tick(typing=False)
            assert self.memory.moments(self.t) == []
        self.locked = False

    def sleep(self, seconds: float, *, next_day: bool = False) -> None:
        """Nothing runs while asleep: the next update comes ``seconds`` later."""
        self.t += seconds
        if next_day:
            self.day += timedelta(days=1)

    def midnight(self) -> None:
        """The date changes between two ordinary updates: the memory saw the day begin."""
        self.day += timedelta(days=1)
        self.tick()

    def now(self) -> list[MomentCandidate]:
        return self.memory.moments(self.t)

    def kinds(self) -> set[Moment]:
        return {c.moment for c in self.now()}

    def get(self, moment: Moment) -> MomentCandidate | None:
        return next((c for c in self.now() if c.moment is moment), None)

    def snapshot(self) -> ContextSnapshot:
        return self.memory.snapshot(self.t)


def desk(
    thresholds: MomentThresholds | None = None,
    *,
    app: AppIdentity | None = EDITOR,
    enabled: bool = True,
) -> Desk:
    d = Desk(WorkingMemory(thresholds, enabled=enabled))
    d.app, d.since = app, d.t
    d.push()
    return d


def labels(snapshot: ContextSnapshot) -> dict[str, tuple[Knowledge, str]]:
    return {i.key: (i.knowledge, i.label) for i in snapshot.items}


def all_labels(items: Iterable[ContextItem]) -> str:
    return "\n".join(i.label for i in items)


# -- PAUSE_AFTER_STRETCH -------------------------------------------------------------


def test_pause_after_a_long_stretch_is_offered_once_during_the_pause() -> None:
    d = desk()
    d.use(26 * MIN)
    assert Moment.PAUSE_AFTER_STRETCH not in {c.moment for c in d.seen}
    d.idle(3 * MIN - 2)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is None  # not a pause yet
    d.idle(2)
    pause = d.get(Moment.PAUSE_AFTER_STRETCH)
    assert pause is not None
    assert pause.app == EDITOR
    assert pause.at_breakpoint
    assert pause.episode == pytest.approx(d.last_input)
    assert pause.minutes is not None and 26 <= pause.minutes <= 28
    facts = {f.key: f.knowledge for f in pause.facts}
    assert facts["why_pause"] is Knowledge.UNKNOWN
    assert facts["maybe_pause_after_stretch"] is Knowledge.INFERRED
    # Not used yet: it stays available while the pause lasts.
    d.idle(30)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is not None
    d.memory.mark_offered(pause)
    d.idle(60)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is None
    # The same gap is not a "back from a pause" either: one bubble per pause.
    d.idle(2 * MIN)
    d.use(5)
    assert d.get(Moment.BACK_FROM_PAUSE) is None


def test_pause_after_stretch_needs_a_new_stretch_after_a_pause() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(4 * MIN)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is not None
    d.use(3 * MIN)
    d.idle(4 * MIN)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is None
    d.use(25 * MIN)
    d.idle(4 * MIN)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is not None


def test_pause_after_stretch_ends_with_the_pause_window() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(10 * MIN + 2)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is None  # beyond pause_max: ask on return


def test_no_pause_moment_while_locked_or_after_a_lock() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(30)
    d.lock(5 * MIN)  # asserts nothing is offered while locked
    d.idle(MIN)  # unlocked, no input yet: the gap held a lock
    assert d.now() == []
    d.use(5)
    assert d.get(Moment.BACK_FROM_PAUSE) is None  # a lock return is greeted elsewhere


def test_no_pause_moment_after_sleep() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(30)
    d.sleep(4 * MIN)
    d.idle(5)
    assert d.now() == []


def test_continuous_input_is_never_a_break_point() -> None:
    d = desk(MomentThresholds(settled_seconds=5 * MIN))
    d.switch(NOTES)
    d.use(6 * MIN)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    assert not settled.at_breakpoint
    d.idle(15)
    assert d.get(Moment.SETTLED_IN) is not None
    assert d.get(Moment.SETTLED_IN).at_breakpoint  # type: ignore[union-attr]
    d.use(5)
    assert d.get(Moment.SETTLED_IN).at_breakpoint  # type: ignore[union-attr]  # input returned
    d.use(40)
    assert not d.get(Moment.SETTLED_IN).at_breakpoint  # type: ignore[union-attr]


# -- SHORT_PAUSE ---------------------------------------------------------------------


def test_a_short_pause_in_a_long_session_is_offered_once() -> None:
    d = desk()
    d.use(16 * MIN)
    assert Moment.SHORT_PAUSE not in {c.moment for c in d.seen}  # never during input
    d.idle(59)
    assert d.get(Moment.SHORT_PAUSE) is None  # not a pause yet
    gap_start = d.last_input
    d.idle(2)
    short = d.get(Moment.SHORT_PAUSE)
    assert short is not None
    assert short.app == EDITOR and short.at_breakpoint
    assert short.episode == pytest.approx(gap_start)
    assert short.minutes is not None and 16 <= short.minutes < 17
    facts = {f.key: f.knowledge for f in short.facts}
    assert facts["why_pause"] is Knowledge.UNKNOWN
    assert facts["maybe_short_pause"] is Knowledge.INFERRED
    d.memory.mark_offered(short)
    assert d.get(Moment.SHORT_PAUSE) is None
    # The same pause gets nothing else: not a pause after a stretch, not "back".
    d.idle(5 * MIN)
    d.use(2)
    assert d.kinds().isdisjoint({Moment.PAUSE_AFTER_STRETCH, Moment.BACK_FROM_PAUSE})


def test_a_short_pause_only_lasts_one_to_three_minutes() -> None:
    d = desk()
    d.use(16 * MIN)
    d.idle(3 * MIN - 1)
    assert d.get(Moment.SHORT_PAUSE) is not None
    d.idle(2)
    assert d.get(Moment.SHORT_PAUSE) is None


def test_a_short_pause_needs_15_minutes_since_the_last_offer() -> None:
    d = desk()
    d.use(14 * MIN)
    d.idle(90)
    assert d.get(Moment.SHORT_PAUSE) is None  # 14 min: not yet
    d.use(2 * MIN)
    d.idle(90)
    short = d.get(Moment.SHORT_PAUSE)
    assert short is not None
    # Any offered moment starts the count again.
    d.use(MIN)
    d.idle(4 * MIN)  # a real pause: the stretch starts again (no short pause in a long one)
    back = MomentCandidate(Moment.LONG_DAY, d.t, float(d.day.toordinal()))
    d.memory.mark_offered(back)
    d.use(14 * MIN)
    d.idle(90)
    assert d.get(Moment.SHORT_PAUSE) is None
    d.use(2 * MIN)
    d.idle(90)
    assert d.get(Moment.SHORT_PAUSE) is not None


def _long_stint_short_stretch() -> Desk:
    """51 minutes in the editor, broken by a real pause 30 minutes in: a long
    stint (long-stretch) whose stretch since that pause is short (21 min)."""
    d = desk()
    d.use(30 * MIN)
    d.idle(4 * MIN)
    d.use(21 * MIN)
    return d


def test_a_short_pause_never_shares_a_pause_with_a_long_stretch() -> None:
    # Offered first, the short pause uses up the pause.
    d = _long_stint_short_stretch()
    d.idle(90)
    short = d.get(Moment.SHORT_PAUSE)
    assert short is not None
    d.memory.mark_offered(short)
    d.idle(3 * MIN)
    assert Moment.LONG_STRETCH not in d.kinds()
    # At three minutes both hold; a long stretch offered uses up the short pause.
    d = _long_stint_short_stretch()
    d.idle(3 * MIN)
    assert {Moment.SHORT_PAUSE, Moment.LONG_STRETCH} <= d.kinds()
    stretch = d.get(Moment.LONG_STRETCH)
    assert stretch is not None
    d.memory.mark_offered(stretch)
    assert d.get(Moment.SHORT_PAUSE) is None


def test_after_a_long_stretch_the_pause_is_left_to_pause_after_stretch() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(3 * MIN + 5)
    assert Moment.SHORT_PAUSE not in {c.moment for c in d.seen}  # not at 1 min, nor later
    pause = d.get(Moment.PAUSE_AFTER_STRETCH)
    assert pause is not None and pause.app == EDITOR
    # Just under the stretch, the short pause comes at a minute as before.
    d = desk()
    d.use(16 * MIN)
    d.idle(4 * MIN)
    d.use(24 * MIN)
    d.idle(61)
    assert d.get(Moment.SHORT_PAUSE) is not None


def test_no_short_pause_without_a_named_app_or_while_locked() -> None:
    for app in (None, PRIVATE_APP):
        d = desk()
        d.use(16 * MIN)
        d.switch(app)
        d.use(16 * MIN)
        d.idle(90)
        assert d.get(Moment.SHORT_PAUSE) is None
    d = desk()
    d.use(16 * MIN)
    d.lock(90)
    assert d.get(Moment.SHORT_PAUSE) is None
    d = desk(enabled=False)
    d.use(16 * MIN)
    d.idle(90)
    assert d.get(Moment.SHORT_PAUSE) is None


# -- BACK_FROM_PAUSE -----------------------------------------------------------------


def test_back_from_a_pause_once_per_gap() -> None:
    d = desk()
    d.use(MIN)
    gap_start = d.last_input
    d.idle(6 * MIN)
    assert d.get(Moment.BACK_FROM_PAUSE) is None
    d.use(2)
    back = d.get(Moment.BACK_FROM_PAUSE)
    assert back is not None
    assert back.episode == pytest.approx(gap_start)
    assert back.at_breakpoint
    assert back.minutes is not None and 6 <= back.minutes < 6.2
    assert back.app == EDITOR
    assert "returned" in {f.key for f in back.facts}
    d.use(40)
    assert not d.get(Moment.BACK_FROM_PAUSE).at_breakpoint  # type: ignore[union-attr]
    d.memory.mark_offered(back)
    assert d.get(Moment.BACK_FROM_PAUSE) is None
    # A short gap is not a pause.
    d.idle(2 * MIN)
    d.use(2)
    assert d.get(Moment.BACK_FROM_PAUSE) is None


def test_back_from_pause_expires_when_not_used() -> None:
    d = desk()
    d.use(MIN)
    d.idle(6 * MIN)
    d.use(2)
    assert d.get(Moment.BACK_FROM_PAUSE) is not None
    d.use(2 * MIN)
    assert d.get(Moment.BACK_FROM_PAUSE) is None


def test_unknown_idle_time_is_not_time_without_input() -> None:
    d = desk()
    d.use(MIN)
    d.idle_known = False
    d.idle(6 * MIN)
    d.idle_known = True
    d.use(3)
    assert d.get(Moment.BACK_FROM_PAUSE) is None
    assert "returned" not in labels(d.snapshot())
    # Known idle time still counts.
    d.idle(6 * MIN)
    d.use(2)
    back = d.get(Moment.BACK_FROM_PAUSE)
    assert back is not None and back.minutes is not None and back.minutes < 6.2


@pytest.mark.parametrize("how", ["lock", "gap", "note_wake", "idle_jump"])
def test_no_back_from_pause_across_lock_or_sleep(how: str) -> None:
    d = desk()
    d.use(MIN)
    if how == "lock":
        d.lock(6 * MIN)
    elif how == "gap":
        d.sleep(6 * MIN)
    elif how == "note_wake":
        d.idle(6 * MIN)
        d.memory.note_wake(d.t)
    else:  # macOS: the monotonic clock stopped, but idle time kept counting
        d.idle(2)
        d.last_input -= 6 * MIN
        d.idle(1)
    d.use(3)
    assert d.get(Moment.BACK_FROM_PAUSE) is None
    # The next ordinary gap is a pause again.
    d.idle(6 * MIN)
    d.use(2)
    assert d.get(Moment.BACK_FROM_PAUSE) is not None


# -- LONG_STRETCH --------------------------------------------------------------------


def test_long_stretch_is_offered_right_after_switching_away() -> None:
    d = desk()
    started = d.since
    d.use(51 * MIN)
    assert Moment.LONG_STRETCH not in {c.moment for c in d.seen}  # never during input
    d.switch(BROWSER)
    long = d.get(Moment.LONG_STRETCH)
    assert long is not None
    assert long.app == EDITOR
    assert long.episode == started
    assert long.at_breakpoint
    assert long.minutes is not None and 50 <= long.minutes <= 52
    assert "left_app" in {f.key for f in long.facts}
    d.use(2 * MIN)
    assert d.get(Moment.LONG_STRETCH) is None  # only right after the switch


def test_long_stretch_during_a_pause_uses_up_the_pause() -> None:
    d = desk()
    d.use(51 * MIN)
    d.idle(3 * MIN + 5)
    assert {Moment.LONG_STRETCH, Moment.PAUSE_AFTER_STRETCH} <= d.kinds()
    long = d.get(Moment.LONG_STRETCH)
    assert long is not None
    d.memory.mark_offered(long)
    assert d.kinds() == set()
    d.use(MIN)
    d.switch(BROWSER)
    assert d.get(Moment.LONG_STRETCH) is None  # once per stint


@pytest.mark.parametrize("how", ["sleep", "lock", "note_wake"])
def test_an_app_change_across_lock_or_sleep_is_not_a_switch(how: str) -> None:
    d = desk()
    d.use(51 * MIN)
    if how == "sleep":
        d.sleep(8 * 3600)
    elif how == "lock":
        d.lock(MIN)
    else:
        d.memory.note_wake(d.t)
    d.switch(MAIL)
    assert d.get(Moment.LONG_STRETCH) is None
    assert "left_app" not in labels(d.snapshot())
    d.use(2)
    assert d.get(Moment.LONG_STRETCH) is None


def test_long_stretch_not_offered_for_a_restart_of_the_same_app() -> None:
    d = desk()
    d.use(51 * MIN)
    d.switch(EDITOR)  # the app quit and came back: a new stint, not a switch
    assert d.get(Moment.LONG_STRETCH) is None


# -- FREQUENT_SWITCHING --------------------------------------------------------------


def _switch_around(d: Desk, times: int) -> None:
    apps = [BROWSER, MAIL, CHAT, EDITOR]
    for i in range(times):
        d.switch(apps[i % len(apps)])
        d.use(20)


def test_frequent_switching_at_most_once_per_30_minutes() -> None:
    d = desk()
    d.use(MIN)
    _switch_around(d, 7)
    assert d.get(Moment.FREQUENT_SWITCHING) is None
    _switch_around(d, 1)
    sw = d.get(Moment.FREQUENT_SWITCHING)
    assert sw is not None and sw.app is None
    assert "switches" in {f.key for f in sw.facts}
    d.memory.mark_offered(sw)
    assert d.get(Moment.FREQUENT_SWITCHING) is None
    d.use(6 * MIN)  # the episode ends
    _switch_around(d, 8)  # a new episode, too soon
    assert d.get(Moment.FREQUENT_SWITCHING) is None
    d.use(25 * MIN)
    _switch_around(d, 8)
    assert d.get(Moment.FREQUENT_SWITCHING) is not None


# -- FIRST_ACTIVITY_OF_DAY -----------------------------------------------------------


def test_first_activity_of_the_day_after_a_night_asleep_comes_alone() -> None:
    d = desk(MomentThresholds(settled_seconds=5 * MIN))
    d.switch(NOTES)
    d.use(55 * MIN)  # settled in, a long stretch: none of it offered
    assert {Moment.SETTLED_IN} <= {c.moment for c in d.seen}
    d.idle(4 * MIN)  # a pause with a long stretch, not offered either
    d.sleep(9 * 3600, next_day=True)
    d.idle(1)
    assert d.now() == []  # woke, no input yet
    d.use(1)
    found = d.now()
    assert [c.moment for c in found] == [Moment.FIRST_ACTIVITY_OF_DAY]  # no burst
    first = found[0]
    assert first.episode == float(d.day.toordinal())
    assert first.at_breakpoint
    d.memory.mark_offered(first)
    d.use(MIN)
    assert d.get(Moment.FIRST_ACTIVITY_OF_DAY) is None


def test_first_activity_waits_for_the_unlock() -> None:
    d = desk()
    d.use(MIN)
    d.sleep(8 * 3600, next_day=True)
    d.locked = True
    d.tick()  # typing the password on the lock screen
    assert d.now() == []
    d.locked = False
    d.use(1)
    assert d.kinds() == {Moment.FIRST_ACTIVITY_OF_DAY}


@pytest.mark.parametrize("wake_first", [True, False])
def test_first_activity_when_the_clock_stopped_during_sleep(wake_first: bool) -> None:
    # macOS: the monotonic clock does not run in sleep, so only the sleep
    # detector and the date tell that a night went by.
    d = desk()
    d.use(MIN)
    d.day += timedelta(days=1)
    if wake_first:
        d.memory.note_wake(d.t)
        d.use(1)
    else:
        d.use(1)
        d.memory.note_wake(d.t)
        d.use(1)
    assert d.kinds() == {Moment.FIRST_ACTIVITY_OF_DAY}


def test_no_first_activity_at_start_or_at_midnight_while_active() -> None:
    d = desk()
    d.use(MIN)
    assert d.get(Moment.FIRST_ACTIVITY_OF_DAY) is None  # unknown what came before
    d.day += timedelta(days=1)
    d.use(MIN)
    assert d.get(Moment.FIRST_ACTIVITY_OF_DAY) is None


def test_first_activity_expires() -> None:
    d = desk()
    d.use(MIN)
    d.sleep(8 * 3600, next_day=True)
    d.use(1)
    assert d.get(Moment.FIRST_ACTIVITY_OF_DAY) is not None
    d.use(16 * MIN)
    assert d.get(Moment.FIRST_ACTIVITY_OF_DAY) is None


# -- RETURN_TO_APP -------------------------------------------------------------------


def test_return_to_an_app_used_earlier_today() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(EDITOR)
    ret = d.get(Moment.RETURN_TO_APP)
    assert ret is not None
    assert ret.app == EDITOR
    assert ret.episode == d.since
    assert ret.at_breakpoint
    assert ret.minutes is not None and 16 <= ret.minutes < 16.2
    assert "back_in_app" in {f.key for f in ret.facts}
    d.memory.mark_offered(ret)
    assert d.get(Moment.RETURN_TO_APP) is None


def test_no_return_after_a_short_time_elsewhere_or_a_brief_earlier_visit() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(5 * MIN)
    d.switch(EDITOR)
    assert d.get(Moment.RETURN_TO_APP) is None
    d.switch(MAIL)
    d.use(20)  # a glance
    d.switch(EDITOR)
    d.use(16 * MIN)
    d.switch(MAIL)
    assert d.get(Moment.RETURN_TO_APP) is None  # mail was only glanced at


def test_locked_asleep_and_private_time_is_not_time_in_other_apps() -> None:
    # Editor 5 min, mail 5 min, an hour locked, back in the editor: only 5 min elsewhere.
    d = desk()
    d.use(5 * MIN)
    d.switch(MAIL)
    d.use(5 * MIN)
    d.lock(60 * MIN)
    d.switch(EDITOR)
    assert d.get(Moment.RETURN_TO_APP) is None
    # 25 min in a private app and nothing else: no time in other apps at all.
    d.use(5 * MIN)
    d.switch(PRIVATE_APP)
    d.use(25 * MIN)
    d.switch(EDITOR)
    assert d.get(Moment.RETURN_TO_APP) is None
    assert "other apps" not in all_labels(d.snapshot().items)
    # Asleep in between: not counted either.
    d.use(5 * MIN)
    d.switch(MAIL)
    d.use(5 * MIN)
    d.sleep(30 * MIN)
    d.switch(EDITOR)
    assert d.get(Moment.RETURN_TO_APP) is None


def test_time_in_other_apps_skips_a_private_app_between() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(PRIVATE_APP)
    d.use(20 * MIN)
    d.switch(EDITOR)
    ret = d.get(Moment.RETURN_TO_APP)
    assert ret is not None and ret.minutes is not None and 16 <= ret.minutes < 16.2
    facts = {f.key: f.label for f in ret.facts}
    assert facts["back_in_app"] == "Back in Editor after 16 min in other apps"


def test_a_return_is_proposed_at_most_once_in_20_minutes() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(EDITOR)
    first = d.get(Moment.RETURN_TO_APP)
    assert first is not None
    d.memory.mark_offered(first)
    d.use(16 * MIN)
    d.switch(BROWSER)  # a return to the browser, 16 min after the first offer
    assert d.get(Moment.RETURN_TO_APP) is None
    d.use(16 * MIN)
    d.switch(EDITOR)  # 32 min after the first offer
    assert d.get(Moment.RETURN_TO_APP) is not None


def test_no_return_to_an_app_only_glanced_at_last_time() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(CHAT)
    d.use(4 * MIN)  # a quick look at the chat
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(CHAT)
    assert d.get(Moment.RETURN_TO_APP) is None
    d.use(6 * MIN)  # a real stretch this time
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(CHAT)
    assert d.get(Moment.RETURN_TO_APP) is not None


def test_return_to_app_expires() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(16 * MIN)
    d.switch(EDITOR)
    d.use(2 * MIN + 2)
    assert d.get(Moment.RETURN_TO_APP) is None


# -- SETTLED_IN ----------------------------------------------------------------------


def test_settled_in_a_new_app_once() -> None:
    d = desk()
    d.midnight()  # the memory has seen all of today
    d.use(MIN)
    d.switch(NOTES)
    started = d.since
    d.use(10 * MIN - 5)
    assert d.get(Moment.SETTLED_IN) is None
    d.use(10)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    assert settled.app == NOTES and settled.episode == started
    assert "not_seen_today" in {f.key for f in settled.facts}
    d.memory.mark_offered(settled)
    assert d.get(Moment.SETTLED_IN) is None


def test_not_settled_in_an_app_used_earlier_or_open_at_start() -> None:
    d = desk()
    d.use(11 * MIN)
    assert d.get(Moment.SETTLED_IN) is None  # in front at start: unknown before
    d.switch(BROWSER)
    d.use(MIN)
    d.switch(EDITOR)
    d.use(11 * MIN)
    assert d.get(Moment.SETTLED_IN) is None


def test_settled_in_after_a_brief_earlier_visit_does_not_claim_it_was_never_seen() -> None:
    d = desk()
    d.use(MIN)
    d.switch(NOTES)
    d.use(50)  # in front 50 s earlier today
    d.switch(EDITOR)
    d.use(MIN)
    d.switch(NOTES)
    d.use(10 * MIN + 5)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    facts = {f.key: f for f in settled.facts}
    assert "not_seen_today" not in facts
    assert facts["brief_earlier"].knowledge is Knowledge.ESTIMATED


def _settle_in_notes_again(d: Desk, forget: Callable[[], None]) -> MomentCandidate:
    """An hour in Notes, then the memory forgets (``forget``), then Notes again."""
    d.switch(NOTES)
    d.use(60 * MIN)
    d.switch(EDITOR)
    d.use(MIN)
    forget()
    d.use(MIN)
    d.switch(NOTES)
    d.use(10 * MIN + 5)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    return settled


def _off_and_on(d: Desk) -> None:
    d.memory.disable(d.t)
    d.memory.enable(d.t)


def _suspend(d: Desk) -> None:
    d.memory.set_settings(_settings(enabled=False), d.t)  # hidden, paused for an hour
    d.memory.set_settings(_settings(), d.t)


@pytest.mark.parametrize("forget", ["clear", "disable", "suspend"])
def test_not_seen_earlier_today_is_never_said_after_the_memory_forgot(forget: str) -> None:
    d = desk()
    d.midnight()
    actions: dict[str, Callable[[], None]] = {
        "clear": lambda: d.memory.clear(d.t),
        "disable": lambda: _off_and_on(d),
        "suspend": lambda: _suspend(d),
    }
    settled = _settle_in_notes_again(d, actions[forget])
    keys = {f.key for f in settled.facts}
    assert "not_seen_today" not in keys  # used for an hour: she cannot know otherwise
    assert "not_seen_today" not in {i.key for i in d.snapshot().items}
    # Once the memory sees a whole day again, it may be said.
    d.midnight()
    d.switch(MAIL)
    d.use(10 * MIN + 5)
    again = d.get(Moment.SETTLED_IN)
    assert again is not None
    assert "not_seen_today" in {f.key for f in again.facts}


def test_not_seen_earlier_today_is_not_said_on_the_day_moyena_started() -> None:
    d = desk()  # started part way through the day: earlier today is unseen
    d.use(MIN)
    d.switch(NOTES)
    d.use(10 * MIN + 5)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    keys = {f.key for f in settled.facts}
    assert "not_seen_today" not in keys and "brief_earlier" not in keys


def test_a_date_going_back_does_not_count_as_seeing_the_whole_day() -> None:
    d = desk()
    d.day -= timedelta(days=1)  # the clock was set back
    d.use(MIN)
    d.switch(NOTES)
    d.use(10 * MIN + 5)
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    assert "not_seen_today" not in {f.key for f in settled.facts}


# -- LONG_DAY ------------------------------------------------------------------------


def test_long_day_once_per_date() -> None:
    d = desk(MomentThresholds(long_day_seconds=2 * 3600))
    d.use(119 * MIN)
    assert d.get(Moment.LONG_DAY) is None
    d.use(MIN + 5)
    long_day = d.get(Moment.LONG_DAY)
    assert long_day is not None
    assert long_day.episode == float(d.day.toordinal())
    assert long_day.app is None
    d.memory.mark_offered(long_day)
    d.use(MIN)
    assert d.get(Moment.LONG_DAY) is None


def test_asleep_and_locked_time_is_not_active_time() -> None:
    d = desk(MomentThresholds(long_day_seconds=2 * 3600))
    d.use(MIN)
    d.sleep(3 * 3600)
    d.lock(3600)
    d.use(MIN)
    item = labels(d.snapshot())["active_today"]
    assert item == (Knowledge.ESTIMATED, LABELS["active_today"].format(duration="2 min"))
    assert d.get(Moment.LONG_DAY) is None


# -- Snapshot: the four kinds of knowledge -------------------------------------------


def test_snapshot_labels_each_item_with_how_it_is_known() -> None:
    d = desk()
    d.use(27 * MIN)
    d.idle(4 * MIN)
    snap = d.snapshot()
    assert snap.awareness_enabled
    got = labels(snap)
    assert got["front"] == (Knowledge.OBSERVED, "In front: Editor")
    assert got["idle"] == (Knowledge.OBSERVED, "No keyboard or mouse input for 4 min")
    assert got["screen"] == (Knowledge.OBSERVED, "Screen: unlocked")
    assert got["in_front_for"][0] is Knowledge.OBSERVED
    assert got["active_app"] == (Knowledge.ESTIMATED, "Active in it: about 27 min (estimated)")
    assert got["active_today"][0] is Knowledge.ESTIMATED
    assert got["maybe_pause_after_stretch"] == (
        Knowledge.INFERRED,
        "Maybe a pause after a long stretch",
    )
    assert got["maybe_quiet"][0] is Knowledge.INFERRED
    assert got["why_pause"] == (Knowledge.UNKNOWN, "Why the pause: unknown")
    assert got["at_desk"] == (Knowledge.UNKNOWN, "Whether you're at the desk: unknown")
    assert got["what_in_app"][0] is Knowledge.UNKNOWN
    # Every possibility is worded as one.
    for item in snap.items:
        if item.knowledge is Knowledge.INFERRED:
            assert "maybe" in item.label.lower()
        if item.knowledge is Knowledge.ESTIMATED:
            assert "(estimated)" in item.label


def test_camera_is_passed_through_and_shown() -> None:
    d = desk()
    d.camera = True
    d.use(MIN)
    d.idle(6 * MIN)
    d.use(1)
    back = d.get(Moment.BACK_FROM_PAUSE)
    assert back is not None and back.camera_present is True
    got = labels(d.snapshot())
    assert got["camera"] == (Knowledge.OBSERVED, "Camera: a face in view")
    assert "at_desk" not in got


def test_switches_are_observed() -> None:
    d = desk()
    _switch_around(d, 3)
    assert labels(d.snapshot())["switches"] == (
        Knowledge.OBSERVED,
        "App switches in the last 5 minutes: 3",
    )


def test_format_duration() -> None:
    assert format_duration(30) == "under a minute"
    assert format_duration(25 * MIN + 59) == "25 min"
    assert format_duration(3600) == "1 h"
    assert format_duration(2 * 3600 + 5 * MIN) == "2 h 5 min"


# -- Words that would claim more than is known ---------------------------------------

BANNED = re.compile(
    r"phone|distract|productiv|\bwork|lazy|procrastinat|slack(ing|er)|wast", re.IGNORECASE
)


def _scenario_items() -> list[ContextItem]:
    """Items from every situation the tests drive: snapshots and candidate facts."""
    items: list[ContextItem] = []
    d = desk(MomentThresholds(long_day_seconds=3600, settled_seconds=5 * MIN))

    def grab() -> None:
        items.extend(d.snapshot().items)
        items.extend(d.memory.snapshot(d.t + MAX_TICK_GAP + 1).items)  # stale
        for c in d.now():
            items.extend(c.facts)

    unnamed = AppIdentity("com.example.blank", "", AppCategory.OTHER)
    steps: tuple[Callable[[], None], ...] = (
        d.midnight,  # the memory sees the whole day: "not seen earlier today" can be said
        lambda: d.use(16 * MIN),
        lambda: d.idle(90),  # a short pause first
        lambda: d.use(35 * MIN),
        lambda: d.idle(6 * MIN),
        lambda: d.use(2),
        lambda: d.switch(BROWSER),
        lambda: d.use(16 * MIN),
        lambda: d.switch(EDITOR),
        lambda: _switch_around(d, 8),
        lambda: d.switch(NOTES),
        lambda: d.use(6 * MIN),
        lambda: d.switch(MAIL),  # seen briefly while switching around
        lambda: d.use(6 * MIN),
        lambda: d.switch(unnamed),
        lambda: d.idle(30),
        lambda: d.switch(PRIVATE_APP),
        lambda: d.switch(None),
        lambda: d.sleep(9 * 3600, next_day=True),
        lambda: d.use(1),
    )
    for step in steps:
        step()
        grab()
    d.locked = None
    d.idle_known = False
    d.tick()
    grab()
    for camera in (True, False):
        d.camera = camera
        d.tick()
        grab()
    d.locked = True
    d.tick()
    grab()
    d.memory.disable(d.t)
    d.tick()
    grab()
    return items


def _template(text: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\\\{\w+\\\}", ".+", re.escape(text)) + "$")


def test_no_label_claims_phone_use_distraction_or_work() -> None:
    for template in LABELS.values():
        assert not BANNED.search(template), template
    produced = _scenario_items()
    texts = {i.label for i in produced}
    uncovered = [
        key for key, text in LABELS.items() if not any(_template(text).match(t) for t in texts)
    ]
    assert uncovered == []  # the scenario produced every label the code has
    for item in produced:
        assert not BANNED.search(item.label), item.label


# -- Privacy -------------------------------------------------------------------------


def test_a_private_app_is_never_named_timed_or_proposed() -> None:
    private = PRIVATE_APP
    d = Desk(WorkingMemory(MomentThresholds(settled_seconds=5 * MIN), enabled=True))
    d.app, d.since = EDITOR, d.t
    d.push()
    d.use(2 * MIN)
    d.switch(private)
    assert d.memory.front_app(d.t) is PRIVATE_APP
    d.use(55 * MIN)  # long enough for every per-app moment
    got = labels(d.snapshot())
    assert got["front"] == (Knowledge.UNKNOWN, "Front app: unknown")  # same as unknown
    assert "active_app" not in got and "in_front_for" not in got
    assert d.now() == []  # nothing while a private app is in front
    d.idle(4 * MIN)
    assert d.now() == []
    d.use(5)
    d.switch(BROWSER)
    found = d.now()
    assert Moment.LONG_STRETCH not in {c.moment for c in found}
    d.use(MIN)
    d.switch(EDITOR)
    for c in d.seen + d.now():
        assert c.app is None or not c.app.is_private
    text = "\n".join(
        [all_labels(d.snapshot().items), repr(d.memory), repr(d.snapshot())]
        + [repr(c) + all_labels(c.facts) for c in d.seen + found]
    )
    assert "ZZCANARY" not in text and "zzcanary" not in text


def test_a_private_app_shows_exactly_like_an_unknown_one() -> None:
    def panel(app: AppIdentity | None) -> list[tuple[str, Knowledge, str]]:
        d = desk(app=EDITOR)
        d.use(MIN)
        d.switch(app)
        d.use(MIN)
        return [(i.key, i.knowledge, i.label) for i in d.snapshot().items]

    assert panel(PRIVATE_APP) == panel(None)


def _settings(*private: str, enabled: bool = True) -> AwarenessSettings:
    return AwarenessSettings(enabled=enabled, private_apps=frozenset(private))


def _memory_text(memory: WorkingMemory) -> str:
    """Everything the memory holds, except the settings that list private ids."""
    return repr({k: v for k, v in vars(memory).items() if k != "_private"})


def test_an_app_marked_private_in_front_is_scrubbed_at_once() -> None:
    d = desk(app=CANARY)
    d.use(33 * MIN)
    d.memory.set_settings(_settings(CANARY.bundle_id.upper()), d.t)
    assert d.memory.front_app(d.t) is PRIVATE_APP  # before any update
    assert "ZZCANARY" not in all_labels(d.snapshot().items)
    d.use(2 * MIN)  # the fake tracker still names it: screened on the way in
    d.idle(4 * MIN)
    assert d.now() == []
    d.switch(BROWSER)
    snap = all_labels(d.snapshot().items)
    assert "ZZCANARY" not in snap and "Before the switch" not in snap
    assert d.get(Moment.LONG_STRETCH) is None
    assert "zzcanary" not in _memory_text(d.memory).casefold()


def test_an_app_left_and_then_marked_private_is_scrubbed() -> None:
    d = desk(app=CANARY)
    d.use(58 * MIN)
    d.switch(BROWSER)
    assert d.get(Moment.LONG_STRETCH) is not None  # about the canary
    d.memory.set_settings(_settings(CANARY.bundle_id), d.t)
    assert d.now() == []
    assert "ZZCANARY" not in all_labels(d.snapshot().items)
    d.use(11 * MIN)
    d.switch(CANARY)  # a return to it is not a return: it is private now
    assert d.now() == []
    assert "zzcanary" not in _memory_text(d.memory).casefold()


def test_set_settings_turns_awareness_on_and_off() -> None:
    d = desk(enabled=False)
    d.memory.set_settings(_settings(), d.t)
    assert d.memory.enabled
    d.use(1)
    assert d.memory.front_app(d.t) == EDITOR
    d.memory.set_settings(_settings(enabled=False), d.t)
    assert not d.memory.enabled and d.memory.front_app(d.t) is None
    assert "editor" not in _memory_text(d.memory).casefold()


def test_apps_are_told_apart_by_bundle_id_in_any_case() -> None:
    shouting = AppIdentity(EDITOR.bundle_id.upper(), "Editor", AppCategory.CODE)
    d = desk()
    d.use(26 * MIN)
    d.switch(BROWSER)
    d.use(MIN)
    d.switch(shouting)
    d.use(25 * MIN)
    got = labels(d.snapshot())
    assert got["app_today"][1] == "In it today: about 51 min (estimated)"  # not 102


def test_the_memory_sends_stints_nowhere() -> None:
    # The tracker owns the stint sink; the memory has none to call or to fail.
    with pytest.raises(TypeError):
        WorkingMemory(enabled=True, stint_sink=object())  # type: ignore[call-arg]
    d = desk()
    d.use(MIN)
    d.switch(BROWSER)
    d.use(MIN)
    d.switch(EDITOR)
    assert not any("sink" in name for name in dir(d.memory))


def test_app_names_never_reach_logs_or_reprs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    d = desk(MomentThresholds(settled_seconds=5 * MIN, long_day_seconds=3600), app=CANARY)
    seen: list[ContextSnapshot] = []

    class Watcher:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            seen.append(snapshot)

    d.memory.add_observer(Watcher())
    d.use(51 * MIN)
    d.idle(4 * MIN)
    d.use(2)
    d.switch(BROWSER)
    d.use(11 * MIN)
    d.switch(CANARY)
    d.lock(MIN)
    d.sleep(9 * 3600, next_day=True)
    d.use(MIN)
    for c in d.seen:
        logging.getLogger("test").debug("candidate %r", c)
    logging.getLogger("test").debug("memory %r snapshot %r", d.memory, d.snapshot())
    d.memory.clear(d.t)
    d.memory.disable(d.t)
    assert any(c.app == CANARY for c in d.seen)  # the canary was really there
    assert any("ZZCANARY App" in all_labels(s.items) for s in seen)  # and shown to the user
    assert "ZZCANARY" not in caplog.text and "zzcanary" not in caplog.text
    assert "interruption" in caplog.text  # logging did run


def test_context_item_repr_hides_the_label() -> None:
    item = ContextItem("front", Knowledge.OBSERVED, "In front: ZZCANARY App")
    assert "ZZCANARY" not in repr(item) and "ZZCANARY" not in str(item)
    snap = ContextSnapshot(1.0, True, (item,))
    assert "ZZCANARY" not in repr(snap)
    cand = MomentCandidate(Moment.SETTLED_IN, 1.0, 1.0, app=CANARY, facts=(item,))
    for thing in (snap, cand, (cand,), [snap]):
        for text in (repr(thing), str(thing), f"{thing}"):
            assert "zzcanary" not in text.casefold()


def test_with_awareness_off_no_moment_is_proposed_at_all() -> None:
    # Moyena behaves as before desktop awareness for anyone who never turns it on.
    d = desk(MomentThresholds(long_day_seconds=3600), enabled=False)
    d.use(61 * MIN)  # a long day
    d.idle(6 * MIN)
    d.use(MIN)  # back from a pause
    d.sleep(9 * 3600, next_day=True)
    d.use(MIN)  # the first activity of the day
    d.idle(4 * MIN)
    assert d.seen == []
    inferred = {i.key for i in d.snapshot().items if i.knowledge is Knowledge.INFERRED}
    assert inferred <= {"maybe_quiet"}


def test_one_unreadable_idle_sample_does_not_start_a_second_pause() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(3 * MIN + 5)
    pause = d.get(Moment.PAUSE_AFTER_STRETCH)
    assert pause is not None
    d.memory.mark_offered(pause)
    d.idle_known = False
    d.tick(typing=False)  # one sample the idle time could not be read
    d.idle_known = True
    d.idle_jitter = 0.3  # real idle readings are never exact
    d.idle(2 * MIN)
    pause_kinds = {Moment.PAUSE_AFTER_STRETCH, Moment.SHORT_PAUSE, Moment.LONG_STRETCH}
    assert not pause_kinds & {c.moment for c in d.seen if c.at > pause.at}
    d.use(2)
    assert d.get(Moment.BACK_FROM_PAUSE) is None


def test_two_unreadable_idle_samples_forget_the_last_input() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(MIN)
    d.idle_known = False
    d.tick(typing=False)
    d.tick(typing=False)
    d.idle_known = True
    d.idle(3 * MIN)
    d.use(2)
    # The gap is not measured across the unknown time: no "back" from it.
    assert d.get(Moment.BACK_FROM_PAUSE) is None


@pytest.mark.parametrize("samples", [1, 3])
@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), float("-inf"), -1e6], ids=["nan", "inf", "-inf", "negative"]
)
def test_an_idle_time_that_is_no_reading_is_taken_as_unknown(bad: float, samples: int) -> None:
    # Not a number, endless or below zero: such a value says nothing about the
    # last input. It is treated exactly like a sample that could not be read,
    # in ``update`` (observers are told there) and in ``moments``, and it
    # leaves nothing behind for later readings.
    def session(unreadable: Callable[[Desk], None]) -> tuple[list[object], list[object]]:
        d = desk(MomentThresholds(long_day_seconds=20 * MIN))
        out: list[object] = []
        idle_shown: list[object] = []

        class Watcher:
            def on_snapshot(self, snapshot: ContextSnapshot) -> None:
                out.append(labels(snapshot))

        d.memory.add_observer(Watcher())
        d.use(26 * MIN)
        d.idle(3 * MIN + 5)  # a pause after a stretch and a long day are on offer
        assert {Moment.PAUSE_AFTER_STRETCH, Moment.LONG_DAY} <= d.kinds()
        unreadable(d)
        for _ in range(samples):
            d.tick(typing=False)
            out += [d.now(), labels(d.snapshot())]
            idle_shown.append(labels(d.snapshot())["idle"])
        d.idle_known, d.idle_jitter = True, 0.0
        for typing in (False, False, True, True, False):
            d.tick(typing=typing)
            out += [d.now(), labels(d.snapshot())]
        return out, idle_shown

    def not_a_reading(d: Desk) -> None:
        d.idle_jitter = bad

    def unknown(d: Desk) -> None:
        d.idle_known = False

    got, idle_shown = session(not_a_reading)
    assert idle_shown == [(Knowledge.UNKNOWN, LABELS["idle_unknown"])] * samples
    assert got == session(unknown)[0]


@pytest.mark.parametrize("forget", ["disable", "private", "clear"])
def test_a_candidate_marked_after_the_memory_let_go_of_its_app_is_not_kept(forget: str) -> None:
    d = desk(app=CANARY)
    d.use(26 * MIN)
    d.idle(3 * MIN + 5)
    pause = d.get(Moment.PAUSE_AFTER_STRETCH)
    assert pause is not None and pause.app == CANARY
    d.tick(typing=False)
    if forget == "disable":
        d.memory.disable(d.t)
    elif forget == "private":
        d.memory.set_settings(_settings(CANARY.bundle_id), d.t)
    else:
        d.memory.clear(d.t)
    d.memory.mark_offered(pause)  # the rules report it after the change
    assert "zzcanary" not in _memory_text(d.memory).casefold()


# -- Clear, disable, day rollover ----------------------------------------------------


def _busy(d: Desk) -> None:
    d.use(30 * MIN)
    d.switch(BROWSER)
    d.use(11 * MIN)
    d.switch(EDITOR)
    d.idle(4 * MIN)


def test_clear_drops_everything_at_once() -> None:
    d = desk()
    _busy(d)
    assert d.now() != []
    d.memory.clear(d.t)
    assert d.now() == []
    got = labels(d.snapshot())
    assert got["front"] == (Knowledge.UNKNOWN, "Front app: unknown")
    assert "active_today" not in got
    d.use(1)
    got = labels(d.snapshot())
    assert (
        got["active_today"][1] == "Active at the computer today: about under a minute (estimated)"
    )
    assert got["active_app"][1] == "Active in it: about under a minute (estimated)"
    assert got["app_today"][1] == "In it today: about under a minute (estimated)"
    # The browser is no longer "used earlier today", and nothing before the clear counts.
    d.switch(BROWSER)
    d.use(20)
    d.switch(EDITOR)
    d.use(11 * MIN)
    d.switch(BROWSER)
    assert d.get(Moment.RETURN_TO_APP) is None
    assert d.get(Moment.LONG_STRETCH) is None


def test_disable_forgets_and_keeps_no_app_identity() -> None:
    d = desk()
    _busy(d)
    d.memory.disable(d.t)
    assert not d.memory.enabled
    assert d.memory.front_app(d.t) is None
    snap = d.snapshot()
    assert not snap.awareness_enabled
    # A tracker that still sends an app is ignored.
    d.use(30 * MIN)
    d.switch(BROWSER)
    d.use(11 * MIN)
    d.switch(EDITOR)
    got = labels(d.snapshot())
    assert got["awareness"] == (Knowledge.OBSERVED, "App awareness: off")
    assert got["front"] == (Knowledge.UNKNOWN, "Front app: not read while App Awareness is off")
    assert "Editor" not in all_labels(d.snapshot().items)
    assert d.memory.front_app(d.t) is None
    app_moments = {
        Moment.PAUSE_AFTER_STRETCH,
        Moment.LONG_STRETCH,
        Moment.FREQUENT_SWITCHING,
        Moment.RETURN_TO_APP,
        Moment.SETTLED_IN,
    }
    assert not (app_moments & {c.moment for c in d.seen if c.at > d.t - 41 * MIN})
    # Nor any moment about the computer: with awareness off, nothing at all.
    d.use(MIN)
    d.idle(6 * MIN)
    d.use(1)
    assert d.now() == []
    d.memory.enable(d.t)
    assert d.memory.enabled
    d.use(1)
    assert d.memory.front_app(d.t) == EDITOR


def test_day_rollover_resets_day_totals_and_earlier_today() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(BROWSER)
    d.use(5 * MIN)
    d.day += timedelta(days=1)
    d.use(6 * MIN)
    got = labels(d.snapshot())
    assert got["active_today"][1] == "Active at the computer today: about 6 min (estimated)"
    assert got["app_today"][1] == "In it today: about 6 min (estimated)"
    d.switch(EDITOR)
    assert d.get(Moment.RETURN_TO_APP) is None  # the editor was used yesterday


# -- Missing data --------------------------------------------------------------------


def test_unknown_front_app_is_unknown_not_extrapolated() -> None:
    d = desk()
    d.use(26 * MIN)
    d.switch(None)
    assert d.memory.front_app(d.t) is None
    got = labels(d.snapshot())
    assert got["front"] == (Knowledge.UNKNOWN, "Front app: unknown")
    assert "active_app" not in got
    d.idle(4 * MIN)
    assert d.get(Moment.PAUSE_AFTER_STRETCH) is None
    assert d.get(Moment.LONG_STRETCH) is None


def test_stale_readings_are_unknown() -> None:
    d = desk()
    d.use(26 * MIN)
    d.idle(4 * MIN)
    assert d.now() != []
    later = d.t + MAX_TICK_GAP + 1
    assert d.memory.moments(later) == []
    assert d.memory.front_app(later) is None
    got = labels(d.memory.snapshot(later))
    assert got["front"][0] is Knowledge.UNKNOWN
    assert got["idle"] == (Knowledge.UNKNOWN, "Time since the last input: unknown")
    assert got["screen"] == (Knowledge.UNKNOWN, "Screen lock: unknown")


def test_unknown_idle_and_lock() -> None:
    d = desk()
    d.idle_known = False
    d.locked = None
    d.use(26 * MIN)
    got = labels(d.snapshot())
    assert got["idle"][0] is Knowledge.UNKNOWN
    assert got["screen"][0] is Knowledge.UNKNOWN
    assert d.now() == []


def test_a_finished_stint_takes_the_trackers_figures() -> None:
    # A missed switch: the memory saw 5 min of active time, but the tracker
    # ends the stint where the app was last confirmed, with 2 s. The tracker wins.
    d = desk(app=NOTES)
    d.use(MIN)
    d.switch(EDITOR)
    started = d.t
    d.use(5 * MIN)
    d.recent.insert(0, AppStint(EDITOR, started, started + 2, 2.0))
    d.app, d.since, d.active = BROWSER, d.t, 0.0
    d.switch_times.append(d.t)
    d.use(2)
    d.switch(EDITOR)
    d.use(2)
    got = labels(d.snapshot())["app_today"][1]
    assert got == "In it today: about under a minute (estimated)"  # not 5 min


def test_missed_stints_count_once() -> None:
    d = desk()
    d.use(MIN)
    # The tracker saw a short visit to mail between two of our readings.
    d.recent.insert(0, AppStint(EDITOR, d.since or 0.0, d.t, d.active))
    d.recent.insert(0, AppStint(MAIL, d.t, d.t + 0.5, 0.0))
    d.app, d.since, d.active = BROWSER, d.t + 0.5, 0.0
    for _ in range(3):
        d.use(1)
    got = labels(d.snapshot())
    assert got["front"][1] == "In front: Browser"
    assert got["active_today"][0] is Knowledge.ESTIMATED


# -- Observers -----------------------------------------------------------------------


def test_observers_hear_only_meaningful_changes() -> None:
    d = desk()
    heard: list[ContextSnapshot] = []

    class Watcher:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            heard.append(snapshot)

    w = Watcher()
    d.memory.add_observer(w)
    d.use(10 * MIN)
    assert 5 <= len(heard) <= 25  # minute-level changes, not 600 ticks
    count = len(heard)
    d.memory.clear(d.t)
    assert len(heard) == count + 1
    d.memory.remove_observer(w)
    d.use(5 * MIN)
    assert len(heard) == count + 1


def test_no_name_is_left_behind_for_observers_after_a_disable() -> None:
    d = desk(app=CANARY)

    class Watcher:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            pass

    w = Watcher()
    d.memory.add_observer(w)
    d.use(MIN)
    d.memory.remove_observer(w)
    d.memory.disable(d.t)
    assert "zzcanary" not in _memory_text(d.memory).casefold()


def test_an_observer_that_disables_stops_the_old_snapshot_reaching_the_rest() -> None:
    d = desk(app=CANARY)
    heard: list[str] = []

    class Disabler:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            if snapshot.awareness_enabled:
                d.memory.disable(snapshot.at)

    class Listener:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            heard.append(all_labels(snapshot.items))

    d.memory.add_observer(Disabler())
    d.memory.add_observer(Listener())
    d.use(1)
    assert heard and all("ZZCANARY" not in text for text in heard)


def test_a_failing_observer_does_not_stop_the_memory() -> None:
    d = desk()

    class Broken:
        def on_snapshot(self, snapshot: ContextSnapshot) -> None:
            raise RuntimeError("boom")

    d.memory.add_observer(Broken())
    d.use(5)
    assert d.memory.front_app(d.t) == EDITOR


# -- A simulated day in Companion mode -----------------------------------------------


@dataclass
class CompanionRules:
    """A stand-in for the engagement rules: Companion limits, break points only.

    The sessions below are about the moments that follow from something that
    happened, so the curiosity moment (Milestone 1.1) stays on offer and is
    not used unless ``curiosity`` is set: it is there on every tick all the
    same, and must change nothing about the others. With it used, the
    sessions are in tests/test_curiosity_moment.py.
    """

    min_gap: float = 5 * MIN
    max_per_hour: int = 6
    curiosity: bool = False
    shown: list[tuple[float, Moment]] = field(default_factory=list)

    def consider(self, memory: WorkingMemory, now: float) -> None:
        if self.shown and now - self.shown[-1][0] < self.min_gap:
            return
        if sum(1 for t, _ in self.shown if now - t < 3600) >= self.max_per_hour:
            return
        for c in memory.moments(now):
            if c.moment is Moment.CURIOSITY and not self.curiosity:
                continue
            if c.at_breakpoint:
                memory.mark_offered(c)
                self.shown.append((now, c.moment))
                return


class Day(Desk):
    rules: CompanionRules

    def tick(self, *, typing: bool = True) -> None:
        super().tick(typing=typing)
        if not self.locked:
            self.rules.consider(self.memory, self.t)

    def work_in(self, seconds: float) -> None:
        """Realistic use: typing with short reading gaps and an occasional longer look."""
        end = self.t + seconds
        n = 0
        while self.t < end:
            n += 1
            self.use(min(40, end - self.t), collect=False)
            gap = 20 if n % 5 == 0 else 8
            self.idle(min(gap, max(end - self.t, 0)), collect=False)


def test_a_companion_day_has_moments_at_a_sensible_rate() -> None:
    d = Day(WorkingMemory(enabled=True))
    d.rules = CompanionRules()
    d.app, d.since = NOTES, d.t
    d.push()
    d.work_in(10 * MIN)
    d.sleep(9 * 3600, next_day=True)  # overnight
    morning = d.t
    d.use(1, collect=False)
    # Ten minutes of mail, chat and the browser in quick turns.
    for app in [MAIL, CHAT, BROWSER] * 7:
        d.switch(app)
        d.work_in(28)
    d.work_in(3 * MIN)
    # Settle into the editor, pause, carry on, then the browser for a while.
    d.switch(EDITOR)
    d.work_in(30 * MIN)
    d.idle(4 * MIN, collect=False)
    d.work_in(25 * MIN)
    d.switch(BROWSER)
    d.work_in(15 * MIN + 30)
    d.switch(EDITOR)
    d.work_in(2 * MIN)
    eventful_end = d.t
    # Long, uneventful focus in the editor: short gaps only, no switches.
    d.work_in(100 * MIN)
    focus_end = d.t
    # Lunch with the screen locked, then the afternoon.
    d.locked = True
    d.idle(45 * MIN, collect=False)
    d.locked = False
    d.use(1, collect=False)
    d.work_in(40 * MIN)
    d.idle(5 * MIN, collect=False)
    d.work_in(30 * MIN)

    shown = d.rules.shown
    times = [t for t, _ in shown]
    morning_shown = [m for t, m in shown if morning <= t <= eventful_end]
    focus_shown = [m for t, m in shown if eventful_end < t <= focus_end]
    assert focus_shown == []
    assert morning_shown[0] is Moment.FIRST_ACTIVITY_OF_DAY
    assert {
        Moment.FREQUENT_SWITCHING,
        Moment.SETTLED_IN,
        Moment.LONG_STRETCH,
        Moment.RETURN_TO_APP,
    } <= set(morning_shown)
    # The pause after half an hour in the editor gets one bubble: a short pause
    # when one is due (it comes first), or else the pause after a stretch.
    assert {Moment.SHORT_PAUSE, Moment.PAUSE_AFTER_STRETCH} & set(morning_shown)
    morning_minutes = (eventful_end - morning) / MIN
    assert morning_minutes / len(morning_shown) <= 15  # roughly every 5 to 15 minutes
    gaps = [b - a for a, b in itertools.pairwise(times)]
    assert min(gaps) >= 5 * MIN
    for t in times:
        assert sum(1 for u in times if t <= u < t + 3600) <= 6
    assert Moment.LONG_DAY in {m for _, m in shown}
    assert len(set(shown)) == len(shown)
    # Each moment at most once per episode, even with the rules asking every second.
    assert len(shown) <= 12


# -- Simulated three-hour sessions in Companion mode ------------------------------------


class Session(Day):
    """A day that also notes whether each bubble came during continuous input."""

    run_since: float
    last_switch: float
    during_input: list[bool]

    def tick(self, *, typing: bool = True) -> None:
        before = self.last_input
        Desk.tick(self, typing=typing)
        if self.last_input == self.t and self.t - before >= 5:
            self.run_since = self.t  # input after a gap: a new run of input
        if self.locked:
            return
        shown = len(self.rules.shown)
        self.rules.consider(self.memory, self.t)
        if len(self.rules.shown) > shown:
            idle = self.t - self.last_input
            run = self.t - max(self.run_since, self.last_switch)
            self.during_input.append(idle < 5 and run >= 10)

    def switch(self, app: AppIdentity | None) -> None:
        super().switch(app)
        self.last_switch = self.t


def _session() -> Session:
    d = Session(WorkingMemory(enabled=True))
    d.rules = CompanionRules()
    d.run_since = d.last_switch = d.t
    d.during_input = []
    d.app, d.since = EDITOR, d.t
    d.push()
    return d


def _minutes(rng: random.Random, low: float, high: float) -> int:
    return int(rng.uniform(low, high) * MIN)


def _focus_session(seed: int) -> Session:
    """Three hours mostly in the editor: a few minutes of typing at a time, then
    a thinking pause (usually a minute or two, sometimes a glance away, now and
    then a longer break), and a short look at the browser every 35-55 minutes."""
    rng = random.Random(seed)
    d = _session()
    end = d.t + 180 * MIN
    look = d.t + _minutes(rng, 35, 55)
    while d.t < end:
        d.work_in(_minutes(rng, 4, 10))
        r = rng.random()
        if r < 0.6:
            d.idle(int(rng.uniform(60, 150)), collect=False)
        elif r < 0.9:
            d.idle(int(rng.uniform(20, 45)), collect=False)
        else:
            d.idle(_minutes(rng, 4, 7), collect=False)
        if d.t > look:
            d.switch(BROWSER)
            d.work_in(_minutes(rng, 2, 5))
            d.switch(EDITOR)
            look = d.t + _minutes(rng, 35, 55)
    return d


def _mixed_session(seed: int) -> Session:
    """Three hours of coding, the browser and chat in turns: the editor for 5-12
    minutes, the browser for a few minutes with some reading, often the chat
    for a minute or two, sometimes waiting there for a reply."""
    rng = random.Random(seed)
    d = _session()
    end = d.t + 180 * MIN
    while d.t < end:
        d.work_in(_minutes(rng, 5, 12))
        if rng.random() < 0.4:
            d.idle(int(rng.uniform(60, 120)), collect=False)
        d.switch(BROWSER)
        for _ in range(rng.randint(1, 3)):
            d.work_in(int(rng.uniform(60, 150)))
            if rng.random() < 0.5:
                d.idle(int(rng.uniform(30, 90)), collect=False)
        if rng.random() < 0.6:
            d.switch(CHAT)
            d.work_in(int(rng.uniform(40, 150)))
            if rng.random() < 0.4:
                d.idle(int(rng.uniform(60, 120)), collect=False)
        d.switch(EDITOR)
    return d


def _check_companion_limits(d: Session) -> None:
    times = [t for t, _ in d.rules.shown]
    assert all(b - a >= 5 * MIN for a, b in itertools.pairwise(times))
    assert all(sum(1 for u in times if t <= u < t + 3600) <= 6 for t in times)
    assert not any(d.during_input)  # never during continuous input
    assert len(d.during_input) == len(times)


SEEDS = (0, 1, 2, 3)


def test_a_focus_session_has_an_opening_about_every_35_active_minutes() -> None:
    # Short pauses open the first stretch; once the stretch is long, a pause
    # is left to the pause after a stretch, which needs three idle minutes.
    total_active = 0.0
    total_shown = 0
    for seed in SEEDS:
        d = _focus_session(seed)
        _check_companion_limits(d)
        active = d.memory._day_active / MIN
        shown = [m for _, m in d.rules.shown]
        assert active / len(shown) <= 60, (seed, active, shown)
        assert shown.count(Moment.SHORT_PAUSE) >= len(shown) // 2  # short pauses carry it
        total_active += active
        total_shown += len(shown)
    assert total_active / total_shown <= 40


def test_returns_do_not_crowd_out_a_mixed_session() -> None:
    for seed in SEEDS:
        d = _mixed_session(seed)
        _check_companion_limits(d)
        shown = [m for _, m in d.rules.shown]
        assert shown, seed
        assert shown.count(Moment.RETURN_TO_APP) <= max(2, round(len(shown) / 3)), (seed, shown)
        returns = [t for t, m in d.rules.shown if m is Moment.RETURN_TO_APP]
        assert all(b - a >= 20 * MIN for a, b in itertools.pairwise(returns))
