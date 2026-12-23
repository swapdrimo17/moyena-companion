"""The curiosity moment in the working memory (Milestone 1.1): scripted timelines.

``Moment.CURIOSITY`` is a good moment for a chat during ordinary use: nothing
needs to have happened. These tests drive the memory with the fake tracker of
tests/test_awareness_context.py (``Desk``), one reading a second, and check
when the moment is proposed, when its count starts again, what it carries,
and that it changes nothing about the other moments.
"""

from __future__ import annotations

import itertools
import logging
import random
from dataclasses import dataclass, field
from datetime import timedelta

import pytest

from moyena.awareness.context import LABELS, MAX_TICK_GAP, WorkingMemory
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    Knowledge,
    Moment,
    MomentCandidate,
    MomentThresholds,
)
from tests.test_awareness_context import (
    BROWSER,
    CANARY,
    CHAT,
    EDITOR,
    MAIL,
    MIN,
    NOTES,
    CompanionRules,
    Day,
    Desk,
    Session,
    all_labels,
    desk,
    labels,
)

ACTIVE = 4 * MIN  # curiosity_active_seconds
MAX_IDLE = 2 * MIN  # curiosity_max_idle_seconds
NEVER = MomentThresholds(curiosity_active_seconds=float("inf"))  # no curiosity moment at all


def _private(*bundle_ids: str) -> AwarenessSettings:
    return AwarenessSettings(enabled=True, private_apps=frozenset(bundle_ids))


def _held(memory: WorkingMemory) -> str:
    """Everything the memory holds, except the settings that list private ids."""
    return repr({k: v for k, v in vars(memory).items() if k != "_private"}).casefold()


def _curiosity(d: Desk) -> MomentCandidate:
    found = d.get(Moment.CURIOSITY)
    assert found is not None
    return found


# -- When it is proposed -------------------------------------------------------------


def test_curiosity_after_four_active_minutes_in_one_app() -> None:
    d = desk()
    started = d.t
    d.use(ACTIVE - 1)
    assert Moment.CURIOSITY not in {c.moment for c in d.seen}
    d.use(1)
    c = _curiosity(d)
    assert c.app == EDITOR
    assert c.episode == started  # the window began when the memory did
    assert c.minutes == pytest.approx(4.0)
    assert c.idle_seconds == 0.0
    assert not c.at_breakpoint  # continuous input: the strict rule is unchanged
    assert [(f.key, f.knowledge) for f in c.facts] == [
        ("front", Knowledge.OBSERVED),
        ("active_app", Knowledge.ESTIMATED),
        ("maybe_curiosity", Knowledge.INFERRED),
    ]
    assert [f.label for f in c.facts] == [
        "In front: Editor",
        "Active in it: about 4 min (estimated)",
        "Maybe a good moment for a chat",
    ]
    # Not used: it stays available, the same episode, while its condition holds.
    d.use(3 * MIN)
    later = _curiosity(d)
    assert later.episode == c.episode
    assert later.minutes == pytest.approx(7.0)


def test_the_thresholds_are_the_memorys_own() -> None:
    d = desk(MomentThresholds(curiosity_active_seconds=90, curiosity_max_idle_seconds=20))
    d.use(89)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    assert d.get(Moment.CURIOSITY) is not None
    d.idle(19)
    assert d.get(Moment.CURIOSITY) is not None
    d.idle(1)
    assert d.get(Moment.CURIOSITY) is None


def test_only_active_time_counts() -> None:
    # Three minutes of input, then none: the first minute without input still
    # counts as active (the tracker's estimate), the rest does not.
    d = desk()
    d.use(3 * MIN)
    d.idle(MAX_IDLE - 1)
    assert Moment.CURIOSITY not in {c.moment for c in d.seen}
    d.use(1)  # the 240th active second
    assert d.get(Moment.CURIOSITY) is not None


def test_no_curiosity_when_nobody_may_be_there() -> None:
    d = desk()
    d.use(5 * MIN)
    window = _curiosity(d).episode
    d.idle(MAX_IDLE - 1)
    c = _curiosity(d)
    assert c.idle_seconds == MAX_IDLE - 1
    assert c.at_breakpoint  # no input for a while
    d.idle(1)
    assert d.get(Moment.CURIOSITY) is None  # two minutes without input: not a chat
    d.idle(30)
    assert d.get(Moment.CURIOSITY) is None
    # Input again before it was a pause: the same window goes on, at a break point.
    d.use(1)
    back = _curiosity(d)
    assert back.episode == window
    assert back.at_breakpoint and back.idle_seconds == 0.0


def test_no_curiosity_when_the_idle_time_is_unknown() -> None:
    d = desk()
    d.use(5 * MIN)
    assert d.get(Moment.CURIOSITY) is not None
    d.idle_known = False
    d.use(MIN)
    assert d.get(Moment.CURIOSITY) is None  # unknown is not "around"


def test_no_curiosity_while_locked_stale_or_with_awareness_off() -> None:
    d = desk()
    d.use(5 * MIN)
    assert d.get(Moment.CURIOSITY) is not None
    assert d.memory.moments(d.t + MAX_TICK_GAP + 1) == []  # stale readings
    d.lock(30)  # asserts nothing is proposed while locked
    d.idle(1)
    assert d.now() == []  # unlocked, no input yet
    off = desk(enabled=False)
    off.use(30 * MIN)
    off.idle(30)
    off.use(MIN)
    assert off.seen == []
    assert "maybe_curiosity" not in labels(off.snapshot())


def test_curiosity_with_an_unknown_front_app_carries_no_app() -> None:
    d = desk()
    d.use(5 * MIN)
    d.switch(None)
    c = _curiosity(d)
    assert c.app is None and c.minutes is None
    assert [(f.key, f.knowledge) for f in c.facts] == [
        ("front", Knowledge.UNKNOWN),
        ("active_today", Knowledge.ESTIMATED),
        ("maybe_curiosity", Knowledge.INFERRED),
    ]
    assert c.facts[0].label == LABELS["front_unknown"]


def test_curiosity_when_the_front_app_is_never_known() -> None:
    # The app sensor reads nothing for the whole session: she is still curious.
    d = desk(app=None)
    started = d.t
    d.use(ACTIVE - 1)
    assert d.seen == []
    d.use(1)
    c = _curiosity(d)
    assert c.app is None and c.minutes is None
    assert c.episode == started
    assert [(f.key, f.knowledge, f.label) for f in c.facts] == [
        ("front", Knowledge.UNKNOWN, LABELS["front_unknown"]),
        (
            "active_today",
            Knowledge.ESTIMATED,
            "Active at the computer today: about 4 min (estimated)",
        ),
        ("maybe_curiosity", Knowledge.INFERRED, "Maybe a good moment for a chat"),
    ]
    # One per window, again and again, like in a known app.
    d.memory.mark_offered(c)
    d.use(ACTIVE - 1)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    assert _curiosity(d).episode == c.at
    # Of the unknown app nothing is kept but the plain seconds.
    assert d.memory._curiosity_unknown == ACTIVE
    assert d.memory._apps == {} and d.memory._curiosity_base == {}
    assert d.memory._stint is None and d.memory._front is None


def test_time_in_known_and_unknown_apps_adds_up() -> None:
    d = desk()
    d.use(2 * MIN)
    d.switch(None)  # the second of the change is nobody's: not counted
    d.use(2 * MIN - 1)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    assert _curiosity(d).app is None
    d.switch(BROWSER)  # known again: the moment is about the app in front
    assert _curiosity(d).app == BROWSER


def test_only_active_time_counts_while_the_front_app_is_unknown() -> None:
    d = desk(app=None)
    d.use(3 * MIN)
    d.idle(MAX_IDLE - 1)  # the first minute without input still counts, the rest does not
    assert d.seen == []
    d.use(1)  # the 240th active second
    assert d.get(Moment.CURIOSITY) is not None


def test_no_unknown_time_is_counted_with_awareness_off() -> None:
    d = desk(app=None, enabled=False)
    d.use(30 * MIN)
    d.idle(30)
    assert d.seen == [] and d.memory._curiosity_unknown == 0.0
    on = d.t
    d.memory.enable(on)  # turned on: the count is from nothing
    d.use(1)  # the first reading of the new memory: no time has passed in it yet
    d.use(ACTIVE - 1)
    assert d.seen == []
    d.use(1)
    assert _curiosity(d).episode == on


def test_time_in_a_private_app_is_not_counted_as_unknown_time() -> None:
    d = desk(app=None)
    d.use(3 * MIN)
    d.switch(PRIVATE_APP)
    d.use(30 * MIN)
    d.idle(20)
    assert d.now() == [] and d.seen == []
    assert d.memory._curiosity_unknown == 3 * MIN  # not one second of the private app
    d.switch(None)  # the second of the change may have been the private app's
    d.use(MIN - 1)
    assert d.get(Moment.CURIOSITY) is None  # three counted minutes and 59 s, not thirty-four
    d.use(1)
    assert _curiosity(d).app is None
    # The same for an app on the user's private list: screened on the way in.
    listed = desk(app=None)
    listed.memory.set_settings(_private(CANARY.bundle_id), listed.t)
    listed.use(3 * MIN)
    listed.switch(CANARY)
    listed.use(30 * MIN)
    listed.switch(None)
    listed.use(MIN - 1)
    assert listed.seen == []
    listed.use(1)
    assert _curiosity(listed).app is None
    assert "zzcanary" not in _held(listed.memory)


@pytest.mark.parametrize("how", ["private", "clear", "disable", "pause", "lock", "midnight"])
def test_the_unknown_seconds_start_again_with_the_count(how: str) -> None:
    d = desk(app=None)
    d.use(3 * MIN)
    assert d.memory._curiosity_unknown == 3 * MIN
    if how == "private":
        # The app made private may have been the one that could not be read.
        d.memory.set_settings(_private(CANARY.bundle_id), d.t)
    elif how == "clear":
        d.memory.clear(d.t)
        d.use(1)  # the first reading of the emptied memory
    elif how == "disable":
        d.memory.disable(d.t)
        d.use(MIN)  # off: nothing is counted
        d.memory.enable(d.t)
        d.use(1)
    elif how == "pause":
        d.idle(3 * MIN)
        d.use(1)
    elif how == "lock":
        d.lock(30)
        d.use(1)
    else:
        d.midnight()
    assert d.memory._curiosity_unknown == 0.0
    d.seen.clear()
    d.use(ACTIVE - 1)
    assert Moment.CURIOSITY not in {c.moment for c in d.seen}
    d.use(1)
    assert _curiosity(d).app is None
    assert "zzcanary" not in _held(d.memory)


def test_curiosity_in_an_app_without_a_usable_name() -> None:
    blank = AppIdentity("com.example.blank", "", AppCategory.OTHER)
    d = desk(app=blank)
    d.use(5 * MIN)
    c = _curiosity(d)
    assert c.app == blank
    assert c.facts[0].label == LABELS["front_unnamed"]


def test_the_panel_shows_the_possibility_only_while_it_holds() -> None:
    d = desk()
    d.use(MIN)
    assert "maybe_curiosity" not in labels(d.snapshot())
    d.use(4 * MIN)
    assert labels(d.snapshot())["maybe_curiosity"] == (
        Knowledge.INFERRED,
        "Maybe a good moment for a chat",
    )
    d.memory.mark_offered(_curiosity(d))
    assert "maybe_curiosity" not in labels(d.snapshot())


# -- When the count starts again -----------------------------------------------------


def test_offering_it_starts_a_new_window_with_a_new_episode() -> None:
    d = desk()
    d.use(5 * MIN)
    first = _curiosity(d)
    d.memory.mark_offered(first)
    assert d.get(Moment.CURIOSITY) is None
    offered_at = d.t
    d.use(ACTIVE - 1)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    second = _curiosity(d)
    assert second.episode == offered_at
    assert second.episode > first.episode
    assert second.minutes == pytest.approx(9.0)  # the stint goes on: nine minutes in it


def test_any_offered_moment_starts_the_count_again() -> None:
    d = desk(MomentThresholds(settled_seconds=5 * MIN))
    d.switch(NOTES)
    d.use(5 * MIN + 5)
    assert {Moment.SETTLED_IN, Moment.CURIOSITY} <= d.kinds()
    window = _curiosity(d).episode
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None
    d.memory.mark_offered(settled)
    assert d.kinds() == set()
    offered_at = d.t
    d.use(ACTIVE - 1)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    again = _curiosity(d)
    assert again.episode == offered_at and again.episode != window


def test_offering_curiosity_uses_up_no_other_moment() -> None:
    d = desk(MomentThresholds(settled_seconds=5 * MIN, long_day_seconds=5 * MIN))
    d.switch(NOTES)
    d.use(5 * MIN + 5)
    assert d.kinds() == {Moment.SETTLED_IN, Moment.LONG_DAY, Moment.CURIOSITY}
    d.memory.mark_offered(_curiosity(d))
    assert d.kinds() == {Moment.SETTLED_IN, Moment.LONG_DAY}
    # Nor is it used up by theirs: only its count starts again.
    for kind in (Moment.SETTLED_IN, Moment.LONG_DAY):
        other = d.get(kind)
        assert other is not None
        d.memory.mark_offered(other)
    d.use(ACTIVE)
    assert d.kinds() == {Moment.CURIOSITY}


def test_an_offered_curiosity_leaves_the_short_pause_count_alone() -> None:
    """The short pause's own rule is 15 active minutes in the app since the
    last offered moment. A curiosity bubble does not start that again: in
    Companion one comes every six minutes or so, and the question for a
    pause would never be asked. Any other offer still does."""
    d = desk()
    d.use(16 * MIN)
    d.idle(90)
    assert {Moment.SHORT_PAUSE, Moment.CURIOSITY} <= d.kinds()
    d.memory.mark_offered(_curiosity(d))
    assert d.kinds() == {Moment.SHORT_PAUSE}  # its own window is used; the pause's is not
    pause = d.get(Moment.SHORT_PAUSE)
    assert pause is not None
    d.memory.mark_offered(pause)
    assert d.kinds() == set()
    d.use(MIN)
    d.idle(4 * MIN)  # a real pause: the stretch starts again (no short pause in a long one)
    d.use(11 * MIN)
    d.idle(90)
    assert d.kinds() == {Moment.CURIOSITY}  # 13 active minutes since the short pause was offered
    d.use(2 * MIN)
    d.idle(90)
    assert d.kinds() == {Moment.SHORT_PAUSE, Moment.CURIOSITY}


def test_a_pause_starts_the_count_again_when_input_comes_back() -> None:
    d = desk()
    d.use(5 * MIN)
    window = _curiosity(d).episode
    d.idle(3 * MIN)  # a pause: the pause moments own it
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    returned = d.t
    assert d.get(Moment.CURIOSITY) is None
    d.use(ACTIVE - 2)
    assert d.get(Moment.CURIOSITY) is None
    d.use(2)
    c = _curiosity(d)
    assert c.episode == returned and c.episode != window
    # A gap shorter than a pause does not: see test_no_curiosity_when_nobody_may_be_there.


def test_back_from_a_long_pause_comes_without_curiosity() -> None:
    d = desk()
    d.use(10 * MIN)
    d.idle(6 * MIN)
    d.use(2)
    assert d.kinds() == {Moment.BACK_FROM_PAUSE}


def test_the_date_changing_starts_the_count_again() -> None:
    d = desk()
    d.use(3 * MIN)
    d.day += timedelta(days=1)
    d.use(1)
    rolled = d.t
    d.use(ACTIVE - 2)
    assert d.get(Moment.CURIOSITY) is None  # seven minutes in all, under four of them today
    d.use(2)
    assert _curiosity(d).episode == rolled


@pytest.mark.parametrize("how", ["clear", "off_and_on", "settings"])
def test_the_count_starts_when_the_memory_does(how: str) -> None:
    d = desk()
    d.use(10 * MIN)
    assert d.get(Moment.CURIOSITY) is not None
    if how == "clear":
        d.memory.clear(d.t)
    elif how == "off_and_on":
        d.memory.disable(d.t)
        d.use(10 * MIN)  # off: nothing is counted
        assert d.now() == []
        d.memory.enable(d.t)
    else:
        d.memory.set_settings(AwarenessSettings(enabled=False), d.t)
        d.memory.set_settings(AwarenessSettings(enabled=True), d.t)
    started = d.t
    assert d.now() == []
    d.use(ACTIVE - 5)
    assert d.get(Moment.CURIOSITY) is None  # nothing from before it is used
    d.use(10)
    c = _curiosity(d)
    assert c.episode == started
    assert c.minutes is not None and 4 <= c.minutes < 4.2  # only what this memory saw


@pytest.mark.parametrize("how", ["lock", "sleep", "note_wake", "idle_jump"])
def test_a_lock_or_sleep_drops_it_and_the_next_input_starts_the_count(how: str) -> None:
    d = desk()
    d.use(5 * MIN)
    window = _curiosity(d).episode
    if how == "lock":
        d.lock(20)
    elif how == "sleep":
        d.sleep(20)
    elif how == "note_wake":
        d.memory.note_wake(d.t)
    else:  # the clock stopped in sleep, but idle time kept counting
        d.idle(2)
        d.last_input -= 30
    d.idle(1)
    assert d.now() == []  # no burst on wake or unlock, though input was recent
    d.use(1)
    returned = d.t
    d.use(ACTIVE - 2)
    assert d.get(Moment.CURIOSITY) is None
    d.use(2)
    c = _curiosity(d)
    assert c.episode == returned and c.episode != window


def test_no_curiosity_between_an_unlock_and_the_first_input_after_it() -> None:
    # Not on offer yet at the lock. Unlocked without a key press, the last
    # input is still recent, so active time goes on counting: the moment waits
    # for input all the same, and that input starts the count again.
    d = desk()
    d.use(ACTIVE - 20)
    d.lock(10)
    d.idle(40)
    assert Moment.CURIOSITY not in {c.moment for c in d.seen}
    d.use(1)
    returned = d.t
    assert d.get(Moment.CURIOSITY) is None
    d.use(ACTIVE)
    assert _curiosity(d).episode == returned


def test_a_candidate_reported_late_cannot_bring_an_older_window_back() -> None:
    d = desk()
    d.use(5 * MIN)
    first = _curiosity(d)
    d.memory.mark_offered(first)
    d.use(5 * MIN)
    second = _curiosity(d)
    d.memory.mark_offered(second)
    d.use(2 * MIN)
    d.memory.mark_offered(first)  # the rules report the first one again, late
    late = d.t
    d.use(ACTIVE - 1)
    assert d.get(Moment.CURIOSITY) is None
    d.use(1)
    third = _curiosity(d)
    assert third.episode == late
    assert len({first.episode, second.episode, third.episode}) == 3


# -- A long session in one app -------------------------------------------------------


def test_an_hour_in_one_app_proposes_it_again_after_each_offer() -> None:
    d = desk()
    offered: list[MomentCandidate] = []
    for _ in range(60 * 60):
        d.tick()
        found = d.now()
        assert {c.moment for c in found} <= {Moment.CURIOSITY}  # nothing else in such an hour
        if found:
            offered.append(found[0])
            d.memory.mark_offered(found[0])
            assert d.now() == []
    assert len(offered) == 15  # one for every four active minutes
    assert all(b.at - a.at == ACTIVE for a, b in itertools.pairwise(offered))
    episodes = [c.episode for c in offered]
    assert episodes == sorted(set(episodes))  # a new episode every time
    assert all(c.app == EDITOR for c in offered)
    assert [c.minutes for c in offered] == pytest.approx([4.0 * (n + 1) for n in range(15)])
    # Windows that are over are not kept: the memory does not grow with the hour.
    own = Moment.CURIOSITY.value
    assert sum(1 for key in d.memory._spent if key[0] == own) <= 1
    assert sum(1 for key in d.memory._spends if key[0] == own) <= 1


def test_an_hour_of_ordinary_use_in_one_app_has_openings_within_companion_limits() -> None:
    # Typing with short reading gaps, no switches, no pauses: before Milestone
    # 1.1 such an hour had no moment at all.
    d = Day(WorkingMemory(enabled=True))
    d.rules = CompanionRules(curiosity=True)
    d.app, d.since = EDITOR, d.t
    d.push()
    start = d.t
    d.work_in(60 * MIN)
    shown = d.rules.shown
    assert {m for _, m in shown} == {Moment.CURIOSITY}
    assert 4 <= len(shown) <= 6
    times = [t for t, _ in shown]
    assert times[0] - start >= ACTIVE
    assert all(5 * MIN <= b - a <= 10 * MIN for a, b in itertools.pairwise(times))


@dataclass
class WatchingRules(CompanionRules):
    """The stand-in rules, also keeping everything that was on offer to them."""

    on_offer: list[MomentCandidate] = field(default_factory=list)

    def consider(self, memory: WorkingMemory, now: float) -> None:
        self.on_offer += memory.moments(now)
        super().consider(memory, now)


def _companion_session(
    seed: int,
    thresholds: MomentThresholds | None,
    *,
    curiosity: bool,
    rules_type: type[WatchingRules] = WatchingRules,
) -> tuple[Session, WatchingRules]:
    """Three hours of the editor, the browser and chat in turns, with thinking
    pauses, a look at a private app now and then, a locked lunch, a while in
    the notes and a burst of switching, under stand-in rules."""
    rng = random.Random(seed)
    d = Session(WorkingMemory(thresholds, enabled=True))
    d.rules = rules = rules_type(curiosity=curiosity)
    d.run_since = d.last_switch = d.t
    d.during_input = []
    d.app, d.since = EDITOR, d.t
    d.push()
    end = d.t + 180 * MIN
    lunch = d.t + 90 * MIN
    while d.t < end:
        d.work_in(int(rng.uniform(5, 12) * MIN))
        roll = rng.random()
        if roll < 0.4:
            d.idle(int(rng.uniform(60, 150)), collect=False)
        elif roll < 0.5:
            d.idle(int(rng.uniform(4, 7) * MIN), collect=False)
        d.switch(BROWSER)
        d.work_in(int(rng.uniform(60, 240)))
        if rng.random() < 0.5:
            d.switch(rng.choice([CHAT, MAIL, PRIVATE_APP]))
            d.work_in(int(rng.uniform(40, 150)))
        if d.t > lunch:
            lunch = end
            d.locked = True
            d.idle(20 * MIN, collect=False)
            d.locked = False
            d.switch(NOTES)
            d.work_in(int(rng.uniform(16, 20) * MIN))
            for app in (MAIL, CHAT, BROWSER) * 3:
                d.switch(app)
                d.work_in(25)
        d.switch(EDITOR)
    return d, rules


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_curiosity_on_offer_changes_no_other_moment(seed: int) -> None:
    # The same session twice: once with the curiosity moment there (and never
    # used), once with a memory that never proposes it. Everything else on
    # offer is the same on every reading, and so is what the rules used.
    _, with_it = _companion_session(seed, None, curiosity=False)
    _, without = _companion_session(seed, NEVER, curiosity=False)
    there = [c for c in with_it.on_offer if c.moment is Moment.CURIOSITY]
    assert len(there) > 60 * MIN  # on offer for most of the session
    assert not any(c.moment is Moment.CURIOSITY for c in without.on_offer)
    assert [c for c in with_it.on_offer if c.moment is not Moment.CURIOSITY] == without.on_offer
    assert with_it.shown == without.shown
    assert len({c.moment for c in without.on_offer}) >= 4  # a session with things in it


@dataclass
class FactCheckingRules(WatchingRules):
    """Rules that also hold every candidate's facts against the whole snapshot."""

    checked: set[Moment] = field(default_factory=set)

    def consider(self, memory: WorkingMemory, now: float) -> None:
        # ``moments`` runs on every tick and leaves the possibilities out of
        # the items it builds; the snapshot builds them all. A candidate's
        # facts must be the snapshot's items all the same.
        full = {item.key: item for item in memory.snapshot(now).items}
        conditions = {cond.moment: cond for cond in memory._candidates_raw(now)}
        for c in memory.moments(now):
            cond = conditions[c.moment]
            carried = tuple(full[key] for key in cond.fact_keys if key in full)
            assert c.facts[:-1] == carried + cond.extra_facts
            assert c.facts[-1].knowledge is Knowledge.INFERRED
            assert c.facts[-1] == full[c.facts[-1].key]
            self.checked.add(c.moment)
        super().consider(memory, now)


@pytest.mark.parametrize("seed", [0, 1])
def test_a_candidates_facts_are_the_snapshots_items(seed: int) -> None:
    _, rules = _companion_session(seed, None, curiosity=True, rules_type=FactCheckingRules)
    assert isinstance(rules, FactCheckingRules)
    assert Moment.CURIOSITY in rules.checked and len(rules.checked) >= 5


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_a_mixed_session_with_curiosity_keeps_the_companion_limits(seed: int) -> None:
    d, _ = _companion_session(seed, None, curiosity=True)
    times = [t for t, _ in d.rules.shown]
    assert all(b - a >= 5 * MIN for a, b in itertools.pairwise(times))
    assert all(sum(1 for u in times if t <= u < t + 3600) <= 6 for t in times)
    assert not any(d.during_input)  # at_breakpoint keeps its strict meaning
    kinds = [m for _, m in d.rules.shown]
    assert kinds.count(Moment.CURIOSITY) >= 10  # the cap, not a lack of moments, is the limit


# -- Idle time on every candidate ----------------------------------------------------


@dataclass
class Watched(Desk):
    """A desk that checks, on every reading, the idle time each candidate carries."""

    kinds_seen: set[Moment] = field(default_factory=set)

    def push(self) -> None:
        super().push()
        idle = self.t - self.last_input + self.idle_jitter if self.idle_known else None
        for c in self.memory.moments(self.t):
            self.kinds_seen.add(c.moment)
            assert c.idle_seconds == idle, c.moment
            assert c.at == self.t


def test_every_candidate_carries_the_observed_idle_time() -> None:
    thresholds = MomentThresholds(long_day_seconds=3600, settled_seconds=5 * MIN)
    d = Watched(WorkingMemory(thresholds, enabled=True))
    d.app, d.since = EDITOR, d.t
    d.push()
    d.midnight()
    d.use(16 * MIN)
    d.idle(90)  # a short pause
    d.use(35 * MIN)
    d.idle(6 * MIN)  # a pause after a stretch, a long stretch
    d.use(2)  # back from a pause
    d.switch(BROWSER)  # a long stretch, just left
    d.use(16 * MIN)
    d.switch(EDITOR)  # a return
    d.idle_jitter = 0.3  # real idle readings are never exact
    for app in (BROWSER, MAIL, CHAT, EDITOR) * 2:  # frequent switching
        d.switch(app)
        d.use(20)
    d.switch(NOTES)
    d.use(6 * MIN)  # settled in
    d.idle(20)
    d.sleep(9 * 3600, next_day=True)
    d.use(1)  # the first activity of the day
    assert d.kinds_seen == set(Moment)


def test_the_idle_time_is_none_when_unknown() -> None:
    d = Watched(WorkingMemory(MomentThresholds(settled_seconds=5 * MIN), enabled=True))
    d.app, d.since = EDITOR, d.t
    d.push()
    d.use(MIN)
    d.idle_known = False
    d.switch(NOTES)
    d.use(6 * MIN)
    assert d.kinds_seen == {Moment.SETTLED_IN}  # and no curiosity: nobody is known to be there
    settled = d.get(Moment.SETTLED_IN)
    assert settled is not None and settled.idle_seconds is None


BAD_IDLE = [float("nan"), float("inf"), float("-inf"), -5.0]


@pytest.mark.parametrize("bad", BAD_IDLE, ids=["nan", "inf", "-inf", "negative"])
def test_an_idle_time_that_is_no_reading_does_not_raise_with_curiosity_on_offer(
    bad: float,
) -> None:
    # A value that is not a number once raised on the tick, in ``moments``.
    d = desk()
    d.use(5 * MIN)
    window = _curiosity(d).episode
    d.idle_jitter = bad
    for _ in range(3):
        d.tick()
        found = d.now()  # does not raise
        assert Moment.CURIOSITY not in {c.moment for c in found}  # unknown is not "around"
        assert all(c.idle_seconds is None for c in found)
        assert labels(d.snapshot())["idle"] == (Knowledge.UNKNOWN, LABELS["idle_unknown"])
    d.idle_jitter = 0.0
    d.use(1)  # a real reading again: the same window goes on
    back = _curiosity(d)
    assert back.episode == window and back.idle_seconds == 0.0


# -- Privacy -------------------------------------------------------------------------


def test_no_curiosity_in_a_private_app_and_its_time_is_never_counted() -> None:
    d = desk()
    d.use(3 * MIN)
    d.switch(PRIVATE_APP)
    d.use(30 * MIN)
    d.idle(20)
    assert d.now() == []  # nothing while a private app is in front
    d.switch(EDITOR)
    assert d.get(Moment.CURIOSITY) is None  # three counted minutes, not thirty-three
    d.use(MIN - 2)
    assert d.get(Moment.CURIOSITY) is None
    d.use(2)
    c = _curiosity(d)
    assert c.app == EDITOR
    assert c.minutes == pytest.approx(1.0)  # this stint of the editor
    assert all(s.app is None or not s.app.is_private for s in d.seen)


def test_marking_the_front_app_private_drops_the_pending_curiosity() -> None:
    d = desk(app=CANARY)
    d.use(5 * MIN)
    pending = _curiosity(d)
    assert pending.app == CANARY
    d.memory.set_settings(_private(CANARY.bundle_id.upper()), d.t)
    assert d.now() == []  # at once, before any update
    assert "maybe_curiosity" not in labels(d.snapshot())
    d.memory.mark_offered(pending)  # the rules report it after the change: not kept
    assert "zzcanary" not in _held(d.memory)
    d.use(10 * MIN)  # the fake tracker still names it: screened on the way in
    d.idle(20)
    assert d.now() == []
    # Its time went with it: in the next app the count is from nothing.
    d.switch(BROWSER)
    d.use(ACTIVE - 5)
    assert d.get(Moment.CURIOSITY) is None
    d.use(10)
    c = _curiosity(d)
    assert c.app == BROWSER
    assert c.episode == pending.episode  # the ignored report started no new window
    assert "zzcanary" not in (all_labels(c.facts) + repr(c)).casefold()
    assert "zzcanary" not in _held(d.memory)


def test_an_app_made_private_later_takes_its_time_out_of_the_count() -> None:
    d = desk(app=CANARY)
    d.use(3 * MIN)
    d.switch(BROWSER)
    d.use(2 * MIN)
    c = _curiosity(d)
    assert c.app == BROWSER  # five minutes in two apps
    d.memory.set_settings(_private(CANARY.bundle_id), d.t)
    assert d.get(Moment.CURIOSITY) is None  # two of them are left
    d.use(2 * MIN + 1)
    assert _curiosity(d).app == BROWSER
    assert "zzcanary" not in _held(d.memory)


@pytest.mark.parametrize("drop", ["offer", "lock"])
def test_nothing_kept_about_a_curiosity_moment_names_its_app(drop: str) -> None:
    d = desk(app=CANARY)
    d.use(5 * MIN)
    c = _curiosity(d)
    if drop == "offer":
        d.memory.mark_offered(c)
    else:
        d.lock(5)  # dropped as on every interruption
    # What is kept of the window is a time, never the app it was about.
    own = Moment.CURIOSITY.value
    kept = [app for key, app in d.memory._spent.items() if key[0] == own]
    assert all(app is None for app in kept)
    d.memory.set_settings(_private(CANARY.bundle_id), d.t)
    assert "zzcanary" not in _held(d.memory)


def test_curiosity_never_puts_an_app_name_in_a_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    d = desk(app=CANARY)
    d.use(5 * MIN)
    c = _curiosity(d)
    logging.getLogger("test").debug("candidate %r in %r", c, d.memory)
    d.memory.mark_offered(c)
    d.lock(5)
    d.use(5 * MIN)
    d.memory.set_settings(_private(CANARY.bundle_id), d.t)
    d.memory.clear(d.t)
    assert "candidate" in caplog.text and "interruption" in caplog.text  # logging did run
    assert "zzcanary" not in caplog.text.casefold()
