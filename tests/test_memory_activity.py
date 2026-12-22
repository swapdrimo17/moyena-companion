"""The activity recorders: sittings from samples, memory events from stints."""

from __future__ import annotations

import ast
import datetime as dt
import logging
import random
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from moyena.awareness import tracker as tracker_module
from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    ForgetAllStints,
    ForgetStintsOfApp,
    ForgetUnfinished,
    StintSink,
)
from moyena.awareness.tracker import AppTracker
from moyena.memory import activity as activity_module
from moyena.memory.activity import (
    ACTIVE_BELOW,
    MAX_SAMPLE_GAP,
    PENDING_HOURS_MAX,
    SittingRecorder,
    StintRecorder,
    front_app_for_answers,
)
from moyena.memory.clock import WallAnchor, span
from moyena.memory.contract import (
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    HourDelta,
    MemoryEvent,
    MemoryState,
    NullMemory,
    OnDone,
    PrivateTime,
    SittingUpdate,
    StintFinished,
)
from moyena.memory.vocab import APP_CATEGORIES, END_REASONS, START_KINDS
from moyena.state.activity import SystemEventKind

CANARY_ID = "com.zzcanary.secretapp"
CANARY = AppIdentity(CANARY_ID, "ZZCANARY App", AppCategory.OTHER)
EDITOR = AppIdentity("com.microsoft.VSCode", "Code", AppCategory.CODE)
BROWSER = AppIdentity("com.apple.Safari", "Safari", AppCategory.BROWSER)

EASTERN = -300
DAY = "2026-12-17"
NEXT_DAY = "2026-12-18"


def clock(day: int, hour: int, minute: int = 0, second: float = 0.0, *, offset: int = 0) -> float:
    """Wall-clock seconds for a local time in December 2026."""
    local = dt.datetime(2026, 12, day, hour, minute, tzinfo=dt.UTC) + dt.timedelta(seconds=second)
    return local.timestamp() - offset * 60


TEN = clock(17, 10)  # 10:00:00 UTC on the 17th
TEN_AT = round(TEN)


class FakePort(NullMemory):
    """A port that keeps what it is given."""

    def __init__(self, state: MemoryState = MemoryState.ON) -> None:
        self.now = state
        self.events: list[MemoryEvent] = []
        self.forgets: list[ForgetScope] = []

    @property
    def state(self) -> MemoryState:
        return self.now

    def submit(self, event: MemoryEvent) -> None:
        self.events.append(event)

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        self.forgets.append(scope)


class BrokenPort(FakePort):
    def submit(self, event: MemoryEvent) -> None:
        raise RuntimeError(f"cannot keep {event!r}")

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        raise RuntimeError(f"cannot forget {scope!r}")


class Desk:
    """A scripted Mac: both clocks kept by hand, one sample a second."""

    def __init__(
        self,
        *,
        wall: float = TEN,
        offset: int = 0,
        state: MemoryState = MemoryState.ON,
        idle_ends_after: float = 300.0,
        port: FakePort | None = None,
    ) -> None:
        self.port = port if port is not None else FakePort(state)
        self.anchor = WallAnchor()
        self.offset = offset
        self.rec = SittingRecorder(
            self.port,
            self.anchor,
            utc_offset_min=lambda: self.offset,
            idle_ends_after=idle_ends_after,
        )
        self.mono = 1000.0
        self.wall = wall
        self.flush_every: int | None = None
        self._ticks = 0

    def tick(
        self,
        idle: float | None = 0.0,
        *,
        locked: bool = False,
        woke: bool = False,
        private: bool = False,
        awareness: bool = True,
        activity: bool = True,
        step: float = 1.0,
    ) -> None:
        """A sample now, then ``step`` seconds pass."""
        self.rec.sample(
            self.mono,
            self.wall,
            idle_seconds=idle,
            locked=locked,
            awake_event="woke" if woke else None,
            private_in_front=private,
            awareness_on=awareness,
            activity_on=activity,
        )
        self.mono += step
        self.wall += step
        self._ticks += 1
        if self.flush_every is not None and self._ticks % self.flush_every == 0:
            self.rec.flush()

    def use(self, seconds: int, **how: bool) -> None:
        """Input at every sample."""
        for _ in range(seconds):
            self.tick(0.0, **how)

    def away(self, seconds: int, **how: bool) -> None:
        """No input: the idle time grows by a second a sample."""
        for second in range(1, seconds + 1):
            self.tick(float(second), **how)

    def sleep(self, seconds: float) -> None:
        """The Mac sleeps: the monotonic clock stops, the wall clock does not."""
        self.wall += seconds

    @property
    def sent(self) -> list[SittingUpdate]:
        return [e for e in self.port.events if isinstance(e, SittingUpdate)]

    def shape(self) -> list[tuple[int, str, str]]:
        return [(e.key, e.start_kind, e.end_reason) for e in self.sent]


def closed(desk: Desk) -> list[SittingUpdate]:
    return [e for e in desk.sent if e.end_reason != "open"]


# -- start and end ---------------------------------------------------------------


def test_the_first_sitting_is_an_app_start_and_opens_with_nothing_counted() -> None:
    desk = Desk()
    desk.use(1)
    (opened,) = desk.sent
    assert (opened.key, opened.start_kind, opened.end_reason) == (1, "app_start", "open")
    assert (opened.span.from_at, opened.span.to_at) == (TEN_AT, TEN_AT)
    assert (opened.span.day, opened.span.utc_offset_min) == (DAY, 0)
    assert (opened.active_s, opened.hours) == (0, ())
    desk.use(120)
    assert desk.shape() == [(1, "app_start", "open")]  # nothing is sent per sample


def test_an_idle_sitting_ends_where_activity_stopped_not_where_the_limit_was_reached() -> None:
    desk = Desk()
    desk.use(120)  # input at every sample up to 10:01:59
    desk.away(400)
    (ended,) = closed(desk)
    assert ended.end_reason == "idle"
    # Input counts as activity for ACTIVE_BELOW seconds, as in the tracker:
    # the last sample that counted is 59 seconds after the last input.
    stopped = 119 + 59
    assert ended.span.to_at == TEN_AT + stopped
    assert ended.active_s == stopped == ended.span.to_at - ended.span.from_at
    # The limit was reached 300 seconds after the last input; all of that
    # time was observed, none of it past the first minute was active.
    assert ended.hours == (HourDelta(DAY, 10, stopped, 119 + 300),)


def test_the_sitting_after_idle_is_a_return_with_the_next_key() -> None:
    desk = Desk()
    desk.use(120)
    desk.away(400)
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "idle"),
        (2, "return", "open"),
    ]
    back = desk.sent[-1]
    assert back.span.from_at == TEN_AT + 520
    # The seconds watched while nobody was there travel with the next update.
    assert back.hours == (HourDelta(DAY, 10, 0, 101),)


def test_a_lock_ends_the_sitting_and_the_next_one_is_an_unlock() -> None:
    desk = Desk()
    desk.use(60)
    for _ in range(30):
        desk.tick(0.0, locked=True)
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "lock"),
        (2, "unlock", "open"),
    ]
    locked, unlocked = desk.sent[1], desk.sent[2]
    assert (locked.span.to_at, locked.active_s) == (TEN_AT + 59, 59)
    assert locked.hours == (HourDelta(DAY, 10, 59, 59),)
    assert (unlocked.span.from_at, unlocked.hours) == (
        TEN_AT + 90,
        (),
    )  # locked time is not observed


def test_sleep_ends_the_sitting_at_the_last_sample_before_it_and_the_next_is_a_wake() -> None:
    desk = Desk()
    desk.use(60)
    desk.sleep(3600)
    desk.tick(0.0, woke=True)
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "sleep"),
        (2, "wake", "open"),
    ]
    slept, woke = desk.sent[1], desk.sent[2]
    assert (slept.span.to_at, slept.active_s) == (TEN_AT + 59, 59)
    assert woke.span.from_at == TEN_AT + 60 + 3600
    desk.rec.flush()
    assert desk.sent[-1].active_s == 5  # the hour asleep was never counted


def test_a_sitting_that_ended_when_the_mac_slept_at_23_is_dated_23_not_7() -> None:
    """Monotonic time stops in sleep, so the end is only noticed at 07:00."""
    desk = Desk(wall=clock(17, 22, 59, offset=EASTERN), offset=EASTERN)
    desk.use(61)  # the last sample is at 23:00:00
    desk.sleep(8 * 3600 - 1)
    desk.tick(0.0, woke=True)  # 07:00:00
    opened, slept, woke = desk.sent
    assert slept.end_reason == "sleep"
    assert slept.span.to_at == round(clock(17, 23, offset=EASTERN))
    assert (slept.span.day, slept.span.utc_offset_min) == (DAY, EASTERN)
    assert slept.hours == (HourDelta(DAY, 22, 60, 60),)  # the minute up to 23:00:00
    assert opened.span.from_at == slept.span.from_at
    assert woke.start_kind == "wake"
    assert (woke.span.from_at, woke.span.day) == (round(clock(18, 7, offset=EASTERN)), NEXT_DAY)


def test_a_sitting_that_ended_at_half_past_one_belongs_to_the_day_before() -> None:
    desk = Desk(wall=clock(18, 1, 29, offset=EASTERN), offset=EASTERN)
    desk.use(61)  # until 01:30:00
    desk.sleep(6 * 3600)
    desk.tick(0.0, woke=True)
    _, slept, woke = desk.sent
    assert (slept.span.day, slept.span.to_at) == (DAY, round(clock(18, 1, 30, offset=EASTERN)))
    assert {h.day for h in slept.hours} == {DAY}
    assert woke.span.day == NEXT_DAY


@pytest.mark.parametrize("reason", ["quit", "hidden", "paused"])
def test_quit_hide_and_pause_end_the_sitting_as_other_and_the_next_is_a_resume(reason: str) -> None:
    desk = Desk()
    desk.use(60)
    desk.rec.suspend(reason)
    for _ in range(30):
        desk.tick(0.0, awareness=False)
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "other"),
        (2, "resume", "open"),
    ]
    assert (desk.sent[1].span.to_at, desk.sent[1].active_s) == (TEN_AT + 59, 59)
    assert reason not in repr(desk.port.events)


def test_suspending_twice_or_with_nothing_open_sends_nothing_more() -> None:
    desk = Desk()
    desk.rec.suspend("quit")
    desk.use(10)
    desk.rec.suspend("hidden")
    desk.rec.suspend("quit")
    assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "other")]


def test_a_private_app_coming_to_the_front_ends_the_sitting_at_the_sample_before() -> None:
    desk = Desk()
    desk.use(60)
    desk.use(600, private=True)
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "other"),
        (2, "resume", "open"),
    ]
    ended, resumed = desk.sent[1], desk.sent[2]
    assert (ended.span.to_at, ended.active_s) == (TEN_AT + 59, 59)
    assert (resumed.span.from_at, resumed.hours) == (TEN_AT + 660, ())  # none of it observed


def test_a_private_app_that_came_and_went_between_two_samples_ends_the_sitting_too() -> None:
    desk = Desk()
    desk.use(60)
    desk.rec.private_seen()  # the switch handler saw one, and it was gone by the next sample
    desk.use(60)
    desk.rec.suspend("quit")
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "other"),
        (2, "resume", "open"),
        (2, "resume", "other"),
    ]
    assert [e.active_s for e in closed(desk)] == [59, 58]  # the two seconds around it are left out
    assert sum(h.observed_s for e in desk.sent for h in e.hours) == 59 + 58


def _around_a_gap(gap: Callable[[Desk], None]) -> list[MemoryEvent]:
    desk = Desk(wall=clock(17, 9, 48))
    desk.flush_every = 300
    desk.use(900)
    gap(desk)
    desk.use(900)
    desk.rec.suspend("quit")
    return desk.port.events


@pytest.mark.parametrize("minutes", [1, 7, 45])
def test_a_private_period_is_sent_exactly_as_a_hidden_moyena_is(minutes: int) -> None:
    def private(desk: Desk) -> None:
        desk.use(minutes * 60, private=True)

    def hidden(desk: Desk) -> None:
        desk.rec.suspend("hidden")
        desk.use(minutes * 60, awareness=False)

    def paused(desk: Desk) -> None:
        desk.rec.suspend("paused")
        desk.away(minutes * 60, awareness=False)

    events = _around_a_gap(private)
    assert events == _around_a_gap(hidden) == _around_a_gap(paused)
    assert [e.end_reason for e in events if isinstance(e, SittingUpdate)].count("other") == 2
    assert repr(events) == repr(_around_a_gap(hidden))


def test_what_happened_in_a_private_app_changes_nothing_that_is_sent() -> None:
    def typing(desk: Desk) -> None:
        desk.use(700, private=True)

    def reading(desk: Desk) -> None:
        desk.away(700, private=True)

    def unreadable(desk: Desk) -> None:
        for _ in range(700):
            desk.tick(None, private=True)

    assert _around_a_gap(typing) == _around_a_gap(reading) == _around_a_gap(unreadable)


def test_with_app_awareness_or_activity_off_nothing_is_sent() -> None:
    for how in ({"awareness": False}, {"activity": False}):
        desk = Desk()
        desk.use(900, **how)
        desk.away(400, **how)
        desk.rec.flush()
        desk.rec.suspend("quit")
        assert desk.port.events == []
        assert desk.rec.pending_hours == 0


@pytest.mark.parametrize("off", ["awareness", "activity"])
def test_turning_awareness_or_activity_off_ends_the_sitting_as_other(off: str) -> None:
    desk = Desk()
    desk.use(60)
    desk.use(30, **{off: False})
    desk.use(5)
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "other"),
        (2, "resume", "open"),
    ]
    assert desk.sent[1].span.to_at == TEN_AT + 59


def test_every_start_kind_and_end_reason_is_from_the_closed_lists() -> None:
    desk = Desk()
    desk.use(30)
    desk.away(400)  # idle, then a return
    desk.use(30)
    desk.tick(0.0, locked=True)  # lock, then an unlock
    desk.use(30)
    desk.sleep(600)
    desk.tick(0.0, woke=True)  # sleep, then a wake
    desk.use(30)
    desk.rec.suspend("hidden")  # other, then a resume
    desk.use(30)
    desk.rec.flush()
    assert {e.start_kind for e in desk.sent} == START_KINDS
    assert {e.end_reason for e in desk.sent} == END_REASONS
    assert [e.key for e in closed(desk)] == [1, 2, 3, 4]


def test_the_latest_cause_names_the_next_start() -> None:
    desk = Desk()
    desk.use(30)
    desk.away(400)  # ended as idle
    for _ in range(60):
        desk.tick(460.0, locked=True)  # then the screen locked by itself
    desk.sleep(3600)
    desk.tick(4000.0, woke=True)  # then the Mac slept, and woke unlocked
    desk.use(5)
    assert desk.shape()[-1] == (2, "wake", "open")
    desk.away(400)
    for _ in range(10):
        desk.tick(0.0, private=True)  # idle, then a private app
    desk.use(5)
    assert desk.shape()[-1] == (3, "resume", "open")


def test_the_first_sitting_is_an_app_start_whatever_came_before_it() -> None:
    desk = Desk()
    for _ in range(5):
        desk.tick(0.0, awareness=False)  # App Awareness is applied a moment after launch
    for _ in range(5):
        desk.tick(0.0, locked=True)
    desk.use(5)
    assert desk.shape() == [(1, "app_start", "open")]


def test_a_sitting_does_not_start_on_old_input() -> None:
    desk = Desk()
    for _ in range(30):
        desk.tick(ACTIVE_BELOW)  # no input within the last minute
    assert desk.port.events == []
    desk.tick(ACTIVE_BELOW - 0.5)
    assert desk.shape() == [(1, "app_start", "open")]


def test_a_short_idle_limit_does_not_end_and_restart_the_sitting_in_turns() -> None:
    desk = Desk(idle_ends_after=30.0)
    desk.use(10)
    desk.away(200)
    assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "idle")]
    with pytest.raises(ValueError):
        Desk(idle_ends_after=0.0)


# -- idle time that cannot be read -----------------------------------------------


@pytest.mark.parametrize("reading", [None, float("nan"), float("inf"), float("-inf"), -1.0])
def test_an_idle_reading_that_cannot_be_used_never_starts_a_sitting(reading: float | None) -> None:
    desk = Desk()
    for _ in range(900):
        desk.tick(reading)
    desk.rec.flush()
    assert desk.port.events == []
    assert desk.rec.pending_hours == 0  # and is not observed time


@pytest.mark.parametrize("reading", [None, float("nan"), float("inf"), -1.0])
def test_unknown_idle_does_not_extend_a_sitting_and_ends_it_as_other(reading: float | None) -> None:
    desk = Desk()
    desk.use(60)  # the last reading is at 10:00:59
    for _ in range(299):
        desk.tick(reading)
    assert desk.shape() == [(1, "app_start", "open")]
    desk.tick(reading)
    assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "other")]
    ended = desk.sent[-1]
    assert (ended.span.to_at, ended.active_s) == (TEN_AT + 59, 59)
    assert ended.hours == (HourDelta(DAY, 10, 59, 59),)  # nothing counted while unknown
    desk.use(5)
    assert desk.shape()[-1] == (2, "resume", "open")


def test_a_reading_that_comes_back_within_the_limit_keeps_the_sitting() -> None:
    desk = Desk()
    desk.use(60)
    for _ in range(100):
        desk.tick(None)
    desk.use(60)
    desk.rec.flush()
    assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "open")]
    # 59 seconds before, 59 after; the first second after the gap is not
    # counted either, because what came before it was not seen.
    assert desk.sent[-1].active_s == 118


# -- memory not on ----------------------------------------------------------------


@pytest.mark.parametrize("state", [MemoryState.OFF, MemoryState.PAUSED])
def test_with_memory_not_on_nothing_is_built_kept_or_sent(state: MemoryState) -> None:
    desk = Desk(state=state)
    desk.use(900)
    desk.away(400)
    desk.rec.flush()
    desk.rec.suspend("quit")
    assert desk.port.events == []
    assert desk.rec.pending_hours == 0
    assert desk.rec.open_sitting() is None


@pytest.mark.parametrize("state", [MemoryState.OFF, MemoryState.PAUSED])
def test_turning_memory_off_drops_the_open_sitting_without_a_word(state: MemoryState) -> None:
    desk = Desk()
    desk.use(600)
    desk.port.now = state
    desk.rec.flush()
    desk.use(60)
    desk.rec.suspend("quit")
    assert desk.shape() == [(1, "app_start", "open")]
    desk.port.now = MemoryState.ON
    desk.use(5)
    assert desk.shape() == [(1, "app_start", "open"), (2, "resume", "open")]
    assert desk.sent[-1].hours == ()  # nothing from before memory came back


# -- active and observed seconds -------------------------------------------------


def test_the_recorder_uses_the_trackers_two_figures_and_the_wake_events_name() -> None:
    assert tracker_module.ACTIVE_BELOW == ACTIVE_BELOW
    assert tracker_module.MAX_SAMPLE_GAP == MAX_SAMPLE_GAP
    assert SystemEventKind.WOKE.value == activity_module.WOKE


class _Stints:
    def __init__(self) -> None:
        self.stints: list[AppStint] = []

    def record_stint(self, stint: AppStint) -> None:
        self.stints.append(stint)

    def forget(self, scope: object) -> None:
        return None


@pytest.mark.parametrize("seed", range(5))
def test_a_sitting_and_the_stint_in_it_count_active_time_alike(seed: int) -> None:
    """One app in front for a whole sitting: the tracker's active seconds for
    the stint and the recorder's for the sitting are the same number."""
    rng = random.Random(seed)
    sink = _Stints()
    tracker = AppTracker(AwarenessSettings(enabled=True), sink)
    desk = Desk()
    tracker.observe(ForegroundObservation(desk.mono, EDITOR, ForegroundSource.SWITCH))
    idle = 0.0
    for _ in range(3000):
        step = rng.choice([0.97, 1.0, 1.0, 1.03, 2.5])
        idle = 0.0 if rng.random() < 0.02 else min(idle + step, 280.0)
        tracker.sample(desk.mono, idle, False)
        desk.tick(idle, step=step)
    tracker.observe(ForegroundObservation(desk.mono - 1e-6, BROWSER, ForegroundSource.SWITCH))
    desk.rec.flush()
    (stint,) = sink.stints
    assert desk.sent[-1].key == 1
    assert 0 <= int(stint.active_seconds) - desk.sent[-1].active_s <= 1


def test_time_across_a_stall_is_never_counted_and_the_sitting_ends_as_other() -> None:
    desk = Desk()
    desk.use(60)
    desk.mono += 30.0  # the tick stalled: nothing was seen for half a minute
    desk.wall += 30.0
    desk.use(10)
    desk.rec.flush()
    assert desk.shape() == [
        (1, "app_start", "open"),
        (1, "app_start", "other"),
        (2, "resume", "open"),
        (2, "resume", "open"),
    ]
    assert (desk.sent[1].span.to_at, desk.sent[1].active_s) == (TEN_AT + 59, 59)
    assert desk.sent[-1].active_s == 9
    assert sum(h.observed_s for e in desk.sent for h in e.hours) == 59 + 9


def test_a_gap_of_up_to_ten_seconds_between_samples_counts() -> None:
    desk = Desk()
    desk.tick(0.0, step=MAX_SAMPLE_GAP)
    desk.tick(0.0)
    desk.rec.flush()
    assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "open")]
    assert desk.sent[-1].active_s == 10


def test_a_clock_that_runs_backwards_or_is_not_a_number_counts_nothing() -> None:
    desk = Desk()
    desk.use(10)
    desk.rec.sample(
        float("nan"),
        desk.wall,
        idle_seconds=0.0,
        locked=False,
        awake_event=None,
        private_in_front=False,
        awareness_on=True,
        activity_on=True,
    )
    desk.mono -= 5.0
    desk.use(10)
    desk.rec.flush()
    assert [e.active_s for e in desk.sent] == [0, 9, 0, 9]
    assert [e.end_reason for e in desk.sent] == ["open", "other", "open", "open"]


def test_a_flush_sends_the_sitting_as_it_stands_with_what_was_added_since() -> None:
    desk = Desk()
    desk.rec.flush()  # nothing open: nothing to send
    assert desk.port.events == []
    desk.use(301)
    desk.rec.flush()
    desk.use(300)
    desk.rec.flush()
    first, second = desk.sent[1], desk.sent[2]
    assert (first.end_reason, first.active_s, first.span.to_at) == ("open", 300, TEN_AT + 300)
    assert first.hours == (HourDelta(DAY, 10, 300, 300),)
    assert (second.end_reason, second.active_s, second.span.to_at) == ("open", 600, TEN_AT + 600)
    assert second.hours == (HourDelta(DAY, 10, 300, 300),)  # the same hour again: a delta
    assert first.span.from_at == second.span.from_at == TEN_AT


def test_hours_split_at_the_hour() -> None:
    desk = Desk(wall=clock(17, 9, 59, 30))
    desk.use(61)  # 09:59:30 to 10:00:30
    desk.rec.flush()
    assert desk.sent[-1].active_s == 60
    assert desk.sent[-1].hours == (HourDelta(DAY, 9, 30, 30), HourDelta(DAY, 10, 30, 30))


def test_a_long_step_across_the_hour_is_shared_between_the_two_hours() -> None:
    desk = Desk(wall=clock(17, 9, 59, 56))
    desk.tick(0.0, step=10.0)  # 09:59:56, then 10:00:06
    desk.tick(0.0)
    desk.rec.flush()
    assert desk.sent[-1].hours == (HourDelta(DAY, 9, 4, 4), HourDelta(DAY, 10, 6, 6))


def test_a_sitting_across_four_in_the_morning_keeps_its_day_and_its_hours_keep_theirs() -> None:
    desk = Desk(wall=clock(18, 3, 59, 30, offset=EASTERN), offset=EASTERN)
    desk.use(61)
    desk.rec.suspend("quit")
    opened, ended = desk.sent
    assert opened.span.day == ended.span.day == DAY  # 03:59 still belongs to the 17th
    assert ended.hours == (HourDelta(DAY, 3, 30, 30), HourDelta(NEXT_DAY, 4, 30, 30))


def test_hours_are_local_hours_also_in_a_half_hour_time_zone() -> None:
    india = 330
    desk = Desk(wall=clock(17, 9, 59, 30, offset=india), offset=india)
    desk.use(61)
    desk.rec.flush()
    assert desk.sent[-1].span.utc_offset_min == india
    assert desk.sent[-1].hours == (HourDelta(DAY, 9, 30, 30), HourDelta(DAY, 10, 30, 30))


def test_a_change_of_time_zone_moves_the_hours_and_not_the_sittings_start() -> None:
    desk = Desk(wall=clock(17, 10, 20, offset=EASTERN), offset=EASTERN)
    desk.use(61)
    desk.offset = EASTERN + 60  # the clocks went forward
    desk.use(60)
    desk.rec.flush()
    update = desk.sent[-1]
    assert (update.span.utc_offset_min, update.span.day) == (EASTERN, DAY)
    assert update.hours == (HourDelta(DAY, 10, 60, 60), HourDelta(DAY, 11, 60, 60))


@pytest.mark.parametrize("seed", range(6))
def test_hour_deltas_add_up_to_each_sittings_total(seed: int) -> None:
    rng = random.Random(seed)
    desk = Desk(wall=clock(17, 2, 40, offset=EASTERN), offset=EASTERN)
    start_wall = desk.wall
    for _ in range(120):
        seconds = rng.randrange(1, 240)
        what = rng.choice(["use", "use", "use", "away", "lock", "private", "flush", "unknown"])
        if what == "use":
            for _ in range(seconds):
                desk.tick(0.0, step=rng.choice([0.98, 1.0, 1.02]))
        elif what == "away":
            desk.away(seconds * 3)
        elif what == "lock":
            desk.use(seconds, locked=True)
        elif what == "private":
            desk.use(seconds, private=True)
        elif what == "unknown":
            for _ in range(seconds):
                desk.tick(None)
        else:
            desk.rec.flush()
    desk.rec.suspend("quit")
    active: dict[int, int] = {}
    final: dict[int, SittingUpdate] = {}
    for event in desk.sent:
        active[event.key] = active.get(event.key, 0) + sum(h.active_s for h in event.hours)
        final[event.key] = event
        assert all(0 <= h.active_s <= h.observed_s for h in event.hours)
        assert all(h.observed_s > 0 and 0 <= h.hour <= 23 for h in event.hours)
        assert event.active_s <= event.span.to_at - event.span.from_at + 1
    assert len(final) > 5
    assert all(update.end_reason != "open" for update in final.values())
    assert {key: update.active_s for key, update in final.items()} == active
    assert list(final) == list(range(1, len(final) + 1))  # keys go up by one
    observed = sum(h.observed_s for e in desk.sent for h in e.hours)
    assert sum(active.values()) <= observed <= desk.wall - start_wall
    assert {h.day for e in desk.sent for h in e.hours} <= {"2026-12-16", DAY}


# -- forgetting --------------------------------------------------------------------


def test_forget_drops_the_open_sitting_and_sends_nothing_further_for_it() -> None:
    desk = Desk()
    desk.use(400)
    desk.rec.forget()
    assert desk.rec.open_sitting() is None
    desk.rec.flush()
    desk.rec.suspend("quit")
    assert desk.shape() == [(1, "app_start", "open")]
    desk.use(5)
    assert desk.shape() == [(1, "app_start", "open"), (2, "resume", "open")]
    assert desk.sent[-1].hours == ()  # the seconds that waited went with it
    desk.rec.suspend("quit")
    assert desk.sent[-1].active_s == 4


def test_forget_also_drops_seconds_that_waited_without_a_sitting() -> None:
    desk = Desk()
    desk.use(10)
    desk.away(500)
    assert desk.rec.pending_hours == 1
    desk.rec.forget()
    assert desk.rec.pending_hours == 0
    desk.use(5)
    assert desk.sent[-1].hours == ()


def _sitting_since(wall: float) -> Desk:
    desk = Desk(wall=wall, offset=EASTERN)
    desk.use(120)
    return desk


@pytest.mark.parametrize(
    ("scope", "dropped"),
    [
        (ForgetEverything(), True),
        (ForgetCategory(Category.ACTIVITY), True),
        (ForgetCategory(Category.APPS), False),
        (ForgetCategory(Category.ANSWERS), False),
        (ForgetApp("com.example.editor"), False),
        (ForgetRecentChoices(), False),
        (ForgetRecord("sitting", 7), False),
        (ForgetDay(DAY), True),
        (ForgetDay("2026-12-16"), False),
        (ForgetDay(NEXT_DAY), False),
        (ForgetRange(0, round(clock(17, 9, 59, offset=EASTERN))), False),
        (ForgetRange(0, round(clock(17, 10, 1, offset=EASTERN))), True),
        (ForgetRange(round(clock(17, 10, 1, offset=EASTERN)), 2**40), True),
        (ForgetRange(round(clock(17, 11, offset=EASTERN)), 2**40), False),
    ],
)
def test_a_forget_that_reaches_the_present_drops_the_open_sitting(
    scope: ForgetScope, dropped: bool
) -> None:
    desk = _sitting_since(clock(17, 10, offset=EASTERN))
    desk.rec.on_forget(scope)
    assert (desk.rec.open_sitting() is None) == dropped
    desk.use(5)
    desk.rec.suspend("quit")
    if dropped:
        assert desk.shape() == [
            (1, "app_start", "open"),
            (2, "resume", "open"),
            (2, "resume", "other"),
        ]
        assert desk.sent[-1].active_s == 4
    else:
        assert desk.shape() == [(1, "app_start", "open"), (1, "app_start", "other")]
        assert desk.sent[-1].active_s == 124


def test_forgetting_a_day_drops_a_sitting_that_began_in_it() -> None:
    desk = _sitting_since(clock(18, 3, 59, offset=EASTERN))  # the 17th until 04:00
    assert desk.sent[0].span.day == DAY
    desk.rec.on_forget(ForgetDay(NEXT_DAY))  # it is 04:01 on the 18th by now
    assert desk.rec.open_sitting() is None
    again = _sitting_since(clock(18, 3, 59, offset=EASTERN))
    again.rec.on_forget(ForgetDay(DAY))
    assert again.rec.open_sitting() is None


def test_forgetting_a_day_drops_the_seconds_that_waited_without_a_sitting() -> None:
    desk = Desk()
    desk.use(10)
    desk.away(500)  # idle, with observed seconds waiting for the next sitting
    assert desk.rec.pending_hours == 1
    desk.rec.on_forget(ForgetDay(DAY))
    desk.use(5)
    assert desk.shape()[-1] == (2, "return", "open")
    # Nothing from before can land in the deleted day: only the second since.
    assert desk.sent[-1].hours == (HourDelta(DAY, 10, 0, 1),)


# -- for the other recorders -------------------------------------------------------


def test_the_open_sitting_is_its_key_and_whole_minutes() -> None:
    desk = Desk()
    assert desk.rec.open_sitting() is None
    desk.use(60)
    assert desk.rec.open_sitting() == (1, 0)
    desk.use(1)
    assert desk.rec.open_sitting() == (1, 1)
    desk.use(600)
    assert desk.rec.open_sitting() == (1, 11)
    desk.rec.suspend("hidden")
    assert desk.rec.open_sitting() is None


def test_a_stint_that_outlived_its_sitting_still_belongs_to_it() -> None:
    desk = Desk()
    began = desk.mono
    assert desk.rec.sitting_key_at(began) is None
    desk.use(60)
    assert desk.rec.sitting_key_at(began) == 1
    desk.away(400)  # the sitting ended as idle
    assert desk.rec.open_sitting() is None
    assert desk.rec.sitting_key_at(began + 30.0) == 1  # in front since before it ended
    assert desk.rec.sitting_key_at(desk.mono - 10.0) is None  # came to the front after
    desk.use(5)
    assert desk.rec.sitting_key_at(began) == 2
    desk.rec.forget()
    assert desk.rec.sitting_key_at(began) is None


# -- bounds and faults -----------------------------------------------------------


def _held(recorder: object) -> int:
    """The size of everything the recorder holds that has a size."""
    return sum(len(v) for v in vars(recorder).values() if isinstance(v, list | dict | set | tuple))


def test_three_days_of_samples_leave_nothing_that_grew() -> None:
    desk = Desk(wall=clock(14, 9))
    desk.flush_every = 300
    for _ in range(3 * 24):
        desk.use(2700)
        desk.away(900)
    assert desk.rec.pending_hours <= 2
    assert _held(desk.rec) <= 2 * 2
    assert len(desk.port.events) > 3 * 24 * 9
    assert len(vars(desk.anchor)["_mono"]) <= 4096


def test_a_sitting_nobody_flushes_sends_itself_before_too_many_hours_wait() -> None:
    desk = Desk(wall=clock(14, 9))
    desk.use(60 * 3600)  # two and a half days at the keyboard, never flushed
    assert desk.rec.pending_hours <= PENDING_HOURS_MAX
    assert desk.shape() == [(1, "app_start", "open")] * 3
    desk.rec.suspend("quit")
    assert sum(h.active_s for e in desk.sent for h in e.hours) == desk.sent[-1].active_s
    assert desk.sent[-1].active_s == 60 * 3600 - 1
    assert desk.rec.hours_dropped == 0


def test_hours_watched_with_nobody_there_are_capped_and_the_oldest_dropped() -> None:
    desk = Desk(wall=clock(14, 9))
    desk.use(10)
    desk.away(60 * 3600)  # awake, unlocked and empty for two and a half days
    assert desk.rec.pending_hours == PENDING_HOURS_MAX
    assert desk.rec.hours_dropped == 61 - PENDING_HOURS_MAX  # 09:00 to 21:00, 61 hours touched
    desk.use(5)
    assert len(desk.sent[-1].hours) == PENDING_HOURS_MAX
    assert all(h.active_s == 0 for h in desk.sent[-1].hours)


def test_a_port_that_raises_does_not_stop_the_recorder(caplog: pytest.LogCaptureFixture) -> None:
    desk = Desk(port=BrokenPort())
    with caplog.at_level(logging.DEBUG):
        desk.use(400)
        desk.rec.flush()
        desk.away(400)
        desk.use(5)
        desk.rec.suspend("quit")
    assert desk.rec.faults == 5
    assert desk.rec.open_sitting() is None
    assert [r.getMessage() for r in caplog.records] == [
        "Memory refused a sitting update (RuntimeError)"
    ]


def test_the_recorders_say_nothing_about_an_app_in_their_repr() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(120)
    mac.front(BROWSER)
    text = repr(mac.rec) + repr(mac.stints)
    assert "com." not in text.casefold() and "code" not in text.casefold()


# -- the stint recorder ------------------------------------------------------------

WOKE = SystemEventKind.WOKE


class Mac(Desk):
    """The tracker and both recorders, fed in the order the tick will use:
    the tracker first, so that a stint it hands over finds its sitting still
    open, then the sitting recorder with what the tracker now shows."""

    def __init__(
        self,
        *,
        wall: float = TEN,
        offset: int = 0,
        private: frozenset[str] = frozenset(),
        port: FakePort | None = None,
        canonical: Callable[[str], str] = str.casefold,
    ) -> None:
        super().__init__(wall=wall, offset=offset, port=port)
        self.apps_on = True
        self.stints = StintRecorder(
            self.port,
            self.anchor,
            utc_offset_min=lambda: self.offset,
            apps_on=lambda: self.apps_on,
            sitting=self.rec.open_sitting,
            canonical=canonical,
            forget_sitting=self.rec.forget,
            sitting_at=self.rec.sitting_key_at,
        )
        sink: StintSink = self.stints
        self.tracker = AppTracker(AwarenessSettings(enabled=True, private_apps=private), sink)
        self.app: AppIdentity | None = None

    def front(self, app: AppIdentity | None) -> None:
        """A switch notification: ``app`` comes to the front now."""
        self.app = app
        self.tracker.observe(ForegroundObservation(self.mono, app, ForegroundSource.SWITCH))

    def tick(
        self,
        idle: float | None = 0.0,
        *,
        locked: bool = False,
        woke: bool = False,
        private: bool = False,
        awareness: bool = True,
        activity: bool = True,
        step: float = 1.0,
    ) -> None:
        tracker = self.tracker
        was_locked = tracker.activity(self.mono).locked
        if woke:
            tracker.system_event(WOKE, self.mono)
        tracker.sample(self.mono, idle, locked)
        if (woke or was_locked) and not locked:  # the controller reads the front app again
            tracker.observe(ForegroundObservation(self.mono, self.app, ForegroundSource.POLL))
        current = tracker.activity(self.mono).current
        super().tick(
            idle,
            locked=locked,
            woke=woke,
            private=private or current is None or current.is_private,
            awareness=awareness,
            activity=activity,
            step=step,
        )

    @property
    def finished(self) -> list[StintFinished]:
        return [e for e in self.port.events if isinstance(e, StintFinished)]


def test_a_finished_stint_becomes_an_event_with_a_lower_case_id_and_its_sitting() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(90)
    mac.front(BROWSER)
    (stint,) = mac.finished
    assert stint.bundle_id == "com.microsoft.vscode"
    assert stint.app_category == "code" and stint.app_category in APP_CATEGORIES
    assert (stint.span.from_at, stint.span.to_at, stint.span.day) == (TEN_AT, TEN_AT + 90, DAY)
    assert stint.active_s == 89  # whole seconds, by the tracker's count
    assert stint.sitting_key == 1
    assert "Code" not in repr(stint)  # an id and a category, never a name


def test_a_stint_of_any_length_is_handed_over() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(3)
    mac.front(BROWSER)
    mac.use(2)
    mac.front(EDITOR)
    assert [(s.bundle_id, s.active_s) for s in mac.finished] == [
        ("com.microsoft.vscode", 2),
        ("com.apple.safari", 1),
    ]


def test_a_stint_that_ended_before_a_sleep_is_dated_before_it() -> None:
    """The tracker hands the stint over only after the wake, eight hours on."""
    mac = Mac(wall=clock(17, 22, 30, offset=EASTERN), offset=EASTERN)
    mac.front(EDITOR)
    mac.use(30 * 60 + 1)  # the last sample is at 23:00:00
    assert mac.finished == []
    mac.sleep(8 * 3600 - 1)
    mac.tick(0.0, woke=True)  # 07:00:00
    (stint,) = mac.finished
    assert stint.span.from_at == round(clock(17, 22, 30, offset=EASTERN))
    assert stint.span.to_at == round(clock(17, 23, offset=EASTERN))
    assert (stint.span.day, stint.span.utc_offset_min) == (DAY, EASTERN)
    assert stint.active_s == 30 * 60
    assert stint.sitting_key == 1  # the evening's sitting, not the morning's
    assert [e.key for e in mac.sent if e.end_reason == "sleep"] == [1]
    assert mac.rec.open_sitting() == (2, 0)


def test_a_stint_that_ends_at_a_lock_is_dated_at_the_lock() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(60)
    mac.tick(0.0, locked=True)
    (stint,) = mac.finished
    assert (stint.span.from_at, stint.span.to_at) == (TEN_AT, TEN_AT + 60)
    assert stint.sitting_key == 1


def test_a_stint_that_ends_after_its_sitting_went_idle_keeps_the_sittings_key() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(120)
    mac.away(600)  # the sitting ended as idle; the editor is still in front
    assert mac.rec.open_sitting() is None
    mac.front(BROWSER)  # something else comes to the front by itself
    (stint,) = mac.finished
    assert (stint.sitting_key, stint.active_s) == (1, 178)


def test_without_the_sitting_lookup_the_open_sitting_is_used() -> None:
    port = FakePort()
    anchor = WallAnchor()
    anchor.note(1000.0, TEN)
    open_now: list[tuple[int, int] | None] = [(4, 12)]
    recorder = StintRecorder(
        port, anchor, utc_offset_min=lambda: 0, apps_on=lambda: True, sitting=lambda: open_now[0]
    )
    recorder.record_stint(AppStint(EDITOR, 1000.0, 1090.0, 80.5))
    open_now[0] = None
    recorder.record_stint(AppStint(EDITOR, 1090.0, 1100.0, 10.0))
    first, second = (e for e in port.events if isinstance(e, StintFinished))
    assert (first.sitting_key, first.active_s) == (4, 80)
    assert (second.sitting_key, second.active_s) == (None, 10)


def test_with_the_apps_choice_off_no_stint_is_sent() -> None:
    mac = Mac()
    mac.apps_on = False
    mac.front(EDITOR)
    mac.use(90)
    mac.front(BROWSER)
    mac.use(90)
    mac.front(EDITOR)
    assert mac.finished == []
    assert len(mac.sent) == 1  # the sitting is the Activity choice, and goes on
    assert (mac.stints.refused, mac.stints.undated, mac.stints.faults) == (0, 0, 0)


@pytest.mark.parametrize("state", [MemoryState.OFF, MemoryState.PAUSED])
def test_with_memory_not_on_no_stint_is_sent(state: MemoryState) -> None:
    mac = Mac(port=FakePort(state))
    mac.front(EDITOR)
    mac.use(90)
    mac.front(BROWSER)
    assert mac.port.events == []


def test_a_private_identity_is_never_recorded() -> None:
    port = FakePort()
    anchor = WallAnchor()
    anchor.note(1000.0, TEN)
    recorder = StintRecorder(
        port, anchor, utc_offset_min=lambda: 0, apps_on=lambda: True, sitting=lambda: (1, 0)
    )
    recorder.record_stint(AppStint(EDITOR, 1000.0, None, 80.0))  # unfinished: not for memory
    recorder.record_stint(AppStint(AppIdentity("  ", "", AppCategory.OTHER), 1000.0, 1090.0, 80.0))
    recorder.record_stint(AppStint(EDITOR, 1000.0, 1090.0, float("nan")))
    assert port.events == []
    assert (recorder.refused, recorder.faults) == (3, 0)
    # The stretch in progress in an app made private just now is handed over
    # without the app. It is not recorded: its time is taken out, and that
    # happens with the Apps choice off as well.
    for choice in (lambda: True, lambda: False):
        port.events.clear()
        taker = StintRecorder(
            port, anchor, utc_offset_min=lambda: 0, apps_on=choice, sitting=lambda: (1, 0)
        )
        taker.record_stint(AppStint(PRIVATE_APP, 1000.0, 1090.0, 80.0))
        assert port.events == [PrivateTime(span(TEN, TEN + 90, 0), 80, 1)]
        assert not hasattr(port.events[0], "bundle_id")
        assert (taker.refused, taker.faults) == (0, 0)


def test_a_stint_the_anchor_cannot_date_is_dropped_and_counted() -> None:
    port = FakePort()
    recorder = StintRecorder(
        port, WallAnchor(), utc_offset_min=lambda: 0, apps_on=lambda: True, sitting=lambda: None
    )
    recorder.record_stint(AppStint(EDITOR, 1000.0, 1090.0, 80.0))
    assert port.events == []
    assert (recorder.undated, recorder.refused) == (1, 0)


def test_a_stint_that_began_before_the_user_agreed_is_not_recorded() -> None:
    mac = Mac()
    mac.apps_on = False
    mac.front(EDITOR)
    mac.use(600)
    mac.apps_on = True  # the Apps choice is ticked now
    mac.stints.start_after(mac.mono)
    mac.use(60)
    mac.front(BROWSER)  # the editor's stint began ten minutes before that
    mac.use(60)
    mac.front(EDITOR)
    assert [s.bundle_id for s in mac.finished] == ["com.apple.safari"]
    assert mac.stints.refused == 1


def test_the_stored_form_of_an_id_is_the_callers_to_decide() -> None:
    def as_browser(bundle_id: str) -> str:
        return "com.apple.safari" if "webapp" in bundle_id.casefold() else bundle_id.casefold()

    mac = Mac(canonical=as_browser)
    mac.front(AppIdentity("com.apple.Safari.WebApp.1234", "A site", AppCategory.BROWSER))
    mac.use(30)
    mac.front(EDITOR)
    mac.stints.forget(ForgetStintsOfApp("com.apple.Safari.WebApp.1234"))
    assert [s.bundle_id for s in mac.finished] == ["com.apple.safari"]
    assert mac.port.forgets == [ForgetApp("com.apple.safari")]


def test_the_stint_in_progress_being_dropped_drops_the_open_sitting_and_nothing_else() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(90)
    before = list(mac.port.events)
    mac.stints.forget(ForgetUnfinished())
    assert mac.rec.open_sitting() is None
    assert mac.port.events == before
    assert mac.port.forgets == []


def test_an_app_marked_private_is_forgotten_by_its_stored_id() -> None:
    mac = Mac()
    mac.apps_on = False  # also when the Apps choice is off now: it may have been on
    mac.stints.forget(ForgetStintsOfApp(" Com.Example.Editor "))
    mac.stints.forget(ForgetStintsOfApp("  "))
    assert mac.port.forgets == [ForgetApp("com.example.editor")]
    assert mac.port.events == []


def test_forgetting_all_stints_forgets_the_apps_category() -> None:
    mac = Mac()
    mac.front(EDITOR)
    mac.use(10)
    mac.stints.forget(ForgetAllStints())
    assert mac.port.forgets == [ForgetCategory(Category.APPS)]
    assert mac.rec.open_sitting() == (1, 0)  # the sitting is not app memory


def test_the_stint_recorder_never_raises_into_the_tracker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(bundle_id: str) -> str:
        raise KeyError(bundle_id)

    with caplog.at_level(logging.DEBUG):
        mac = Mac(port=BrokenPort())
        mac.front(EDITOR)
        mac.use(90)
        mac.front(BROWSER)
        mac.stints.forget(ForgetStintsOfApp(CANARY_ID))
        mac.stints.forget(ForgetAllStints())
        assert mac.stints.faults == 3
        other = Mac(canonical=broken)
        other.front(EDITOR)
        other.use(90)
        other.front(BROWSER)
        other.stints.forget(ForgetStintsOfApp(CANARY_ID))
        assert other.stints.faults == 2
        assert other.port.events == other.sent
    text = caplog.text.casefold()
    assert "the stint recorder failed (runtimeerror)" in text
    assert "zzcanary" not in text and "vscode" not in text and "safari" not in text


# -- private apps -----------------------------------------------------------------


def _a_day_with_a_private_app(mac: Mac) -> None:
    mac.flush_every = 300
    mac.front(EDITOR)
    mac.use(400)
    mac.front(CANARY)
    mac.use(700)
    mac.front(BROWSER)
    mac.use(200)
    mac.front(CANARY)
    mac.away(500)
    mac.tick(0.0, locked=True)
    mac.use(20)
    mac.sleep(3600)
    mac.tick(0.0, woke=True)  # wakes with the private app still in front
    mac.use(100)
    mac.front(EDITOR)
    mac.use(100)
    mac.rec.suspend("hidden")
    mac.use(100, awareness=False)
    mac.front(CANARY)
    mac.use(50)
    mac.front(None)  # a read that failed
    mac.use(50)
    mac.front(EDITOR)
    mac.use(50)
    mac.stints.forget(ForgetUnfinished())
    mac.use(50)
    mac.rec.on_forget(ForgetDay(DAY))
    mac.use(50)
    mac.rec.suspend("quit")


@pytest.mark.parametrize("canonical", [str.casefold, str.upper])
def test_a_private_app_appears_in_nothing_that_is_sent_or_logged(
    canonical: Callable[[str], str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        mac = Mac(private=frozenset({CANARY_ID}), canonical=canonical)
        _a_day_with_a_private_app(mac)
        broken = Mac(private=frozenset({CANARY_ID}), port=BrokenPort())
        _a_day_with_a_private_app(broken)
    assert len(mac.finished) >= 3 and len(mac.sent) >= 8
    for text in (
        *(repr(event) for event in mac.port.events),
        repr(mac.rec),
        repr(mac.stints),
        repr(broken.rec),
        repr(broken.stints),
        caplog.text,
    ):
        assert "zzcanary" not in text.casefold()
    assert {s.bundle_id.casefold() for s in mac.finished} == {
        "com.microsoft.vscode",
        "com.apple.safari",
    }


def test_time_with_a_private_app_in_front_is_in_no_figure() -> None:
    def day(private_minutes: int) -> list[MemoryEvent]:
        mac = Mac(private=frozenset({CANARY_ID}))
        mac.front(EDITOR)
        mac.use(600)
        mac.front(CANARY)
        mac.use(private_minutes * 60)
        mac.front(EDITOR)
        mac.use(600)
        mac.rec.suspend("quit")
        return mac.port.events

    short, long = day(5), day(50)
    seconds = [
        sum(e.active_s for e in events if isinstance(e, SittingUpdate) and e.end_reason != "open")
        for events in (short, long)
    ]
    assert seconds[0] == seconds[1] == 599 + 599
    observed = [
        sum(h.observed_s for e in events if isinstance(e, SittingUpdate) for h in e.hours)
        for events in (short, long)
    ]
    assert observed[0] == observed[1] == 599 + 599


def test_an_app_that_cannot_be_read_is_treated_as_it_might_be_private() -> None:
    """The harness passes ``private_in_front`` for an unknown front app, as
    the wiring should: what cannot be seen might be a private app."""
    mac = Mac()
    mac.front(EDITOR)
    mac.use(60)
    mac.front(None)
    mac.use(60)
    assert mac.shape() == [(1, "app_start", "open"), (1, "app_start", "other")]


# -- the helper for answers ---------------------------------------------------------


def _activity(current: AppIdentity | None) -> AppActivity:
    return AppActivity(
        at=1.0,
        current=current,
        current_since=None,
        current_active_seconds=0.0,
        switches_last_5_min=0,
        idle_seconds=0.0,
        locked=False,
    )


def test_the_app_in_front_for_an_answer_is_an_id_and_a_category_or_nothing() -> None:
    assert front_app_for_answers(_activity(EDITOR)) == ("com.microsoft.vscode", "code")
    assert front_app_for_answers(_activity(EDITOR), str.upper) == ("COM.MICROSOFT.VSCODE", "code")
    assert front_app_for_answers(_activity(PRIVATE_APP)) is None
    assert front_app_for_answers(_activity(None)) is None
    assert front_app_for_answers(None) is None
    assert front_app_for_answers(_activity(AppIdentity(" ", "", AppCategory.OTHER))) is None


# -- what the module may import ------------------------------------------------------


def test_the_recorders_import_only_the_contract_and_the_awareness_value_types() -> None:
    source = Path(activity_module.__file__).read_text(encoding="utf-8")
    allowed = {
        "moyena.awareness.model",
        "moyena.memory.clock",
        "moyena.memory.contract",
    }
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module in allowed or module.split(".")[0] in sys.stdlib_module_names
        elif isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in sys.stdlib_module_names for alias in node.names)


def test_importing_the_recorders_brings_in_no_sqlite_no_qt_and_no_tracker() -> None:
    code = (
        "import sys; import moyena.memory.activity; "
        "heavy = ('sqlite3', '_sqlite3', 'PySide6', 'moyena.awareness.tracker', 'moyena.ui'); "
        "print(sorted(m for m in sys.modules if m in heavy or m.split('.')[0] in heavy))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
