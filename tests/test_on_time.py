"""She keeps her word on time, and she is not mute while a video may be on.

A simulated Mac: a monotonic clock that stops while it sleeps, a wall clock
that does not, and an idle time, lock, display and microphone the test sets.
It drives the real state controller, engine and policy one second at a time;
a stand-in for the character shows what is decided, as ``StateReactions`` does.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import pairwise

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")

from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    InteractionMode,
)
from moyena.character.interactions import InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged
from moyena.dialogue.feedback import Reply
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.events import BehaviourDecided
from moyena.state.policy import LATE_AFTER, WATCH_AFTER, WATCH_SPACING, PolicyConfig
from moyena.state.schema import DecisionKind, Topic
from moyena.ui.state_controller import StateController

OC = InteractionOutcome
MIN = 60.0
HOUR = 3600.0
TEN = 10 * MIN

PLAYER = AppIdentity("com.example.player", "Player", AppCategory.MEDIA)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
SLIDES = AppIdentity("com.example.slides", "Slides", AppCategory.DOCUMENTS)
EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
OTHER = AppIdentity("com.example.other", "Other", AppCategory.OTHER)
CALLS = AppIdentity("com.example.calls", "Calls", AppCategory.MEETING)
HUSH = AppIdentity("com.example.hush", "Hush", AppCategory.MEDIA)


@dataclass
class Shown:
    at: float  # on the wall clock
    kind: DecisionKind
    topic: Topic | None
    request_id: int


@dataclass
class Mac:
    """The computer, its user and the character's place on the screen."""

    awareness: bool = True
    mode: InteractionMode = InteractionMode.BALANCED
    config: dict[str, object] = field(default_factory=dict)
    front: AppIdentity | None = EDITOR
    mono: float = 1000.0
    wall: float = 1000.0
    typing: bool = True
    kept_awake: bool | None = False
    mic: bool | None = False
    display_asleep: bool | None = False
    locked: bool = False
    busy: bool = False  # the character: picked up, mid-hop
    stays_up: float = 30.0

    idle_available = True
    lock_available = True

    def __post_init__(self) -> None:
        self.last_input = self.mono
        self.shown: list[Shown] = []
        self.closes: tuple[int, float] | None = None
        bus = EventBus()
        base: dict[str, object] = {"startup_hold": False, "session_reminder": False}
        base |= {"check_in_after": 10 * HOUR} | self.config
        self.sc = StateController(
            bus,
            activity_source=self,
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=lambda: self.wall),
            clock=self.clock,
            app_sensor=self,
            today=lambda: date(2026, 12, 23),
            policy_config=PolicyConfig(mode=self.mode, **base),  # type: ignore[arg-type]
        )
        self.bus = bus
        self.policy = self.sc.policy
        bus.subscribe(BehaviourDecided, self._decided)
        self.sc._sleep.poll()
        quiet = frozenset({HUSH.bundle_id})
        self.settings = AwarenessSettings(enabled=self.awareness, mode=self.mode, quiet_apps=quiet)
        self.sc.set_awareness(self.settings)

    # The clock, the activity source and the app sensor, all in one.
    def clock(self) -> float:
        return self.mono

    def sample(self) -> ActivitySample:
        if self.typing:
            self.last_input = self.mono
        return ActivitySample(
            self.mono,
            self.mono - self.last_input,
            self.locked,
            self.kept_awake,
            self.mic,
            self.display_asleep,
        )

    def set_settings(self, settings: AwarenessSettings) -> None: ...

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        return ForegroundObservation(at, self.front, source) if self.front else None

    # The character.
    def _decided(self, event: BehaviourDecided) -> None:
        d, now = event.decision, self.mono
        assert d.request_id is not None
        if self.policy.revalidate(d.request_id, now) is not None:
            return
        if self.busy:
            assert self.policy.acknowledge(d.request_id, OC.REJECTED, now, "character busy")
            return
        assert self.closes is None, "two bubbles at once"
        assert self.policy.acknowledge(d.request_id, OC.DISPLAYED, now)
        self.closes = (d.request_id, now + self.stays_up)
        self.shown.append(Shown(self.wall, d.kind, d.topic, d.request_id))

    def close(self, outcome: InteractionOutcome = OC.COMPLETED) -> None:
        if self.closes is not None:
            self.policy.acknowledge(self.closes[0], outcome, self.mono)
            self.closes = None

    # Time.
    def run(self, seconds: float) -> list[Shown]:
        """Awake for ``seconds``; what was shown meanwhile. A tick a second
        whenever something may happen, else one every five."""
        before = len(self.shown)
        left = round(seconds)
        while left > 0:
            due = self.policy.follow_up_due_in(self.mono)
            near = due is not None and 0.0 < due <= 10.0
            step = 1 if left <= 75 or near or self.closes is not None else 5
            left -= step
            self.mono += step
            self.wall += step
            if self.closes is not None and self.mono >= self.closes[1]:
                self.close()
            self.sc.tick()
        return self.shown[before:]

    def sleep(self, seconds: float) -> None:
        """Asleep: only the wall clock runs, and nobody ticks."""
        self.wall += seconds

    def switch(self, app: AppIdentity) -> None:
        self.front = app
        self.sc.on_app_switched()

    def ask(self, reply: Reply = Reply.REMIND_IN_A_BIT) -> float:
        """A click on her, answered "Ask me in a bit"; when (on the wall
        clock) the follow-up is due."""
        talk = self.policy.start_conversation(self.mono)
        assert talk is not None and talk.request_id is not None
        assert self.policy.acknowledge(talk.request_id, OC.DISPLAYED, self.mono)
        assert self.policy.acknowledge(talk.request_id, OC.ANSWERED, self.mono)
        assert self.policy.feedback(talk.request_id, reply, self.mono)
        return self.wall + self.policy.config.remind_later

    def watch(self, app: AppIdentity = PLAYER) -> None:
        self.switch(app)
        self.typing = False
        self.kept_awake = True

    def late(self, shown: Shown) -> float | None:
        context = self.policy.speech_context(shown.request_id)
        assert context is not None
        return context.late_seconds

    def follow_ups(self) -> list[Shown]:
        return [s for s in self.shown if s.topic is Topic.FOLLOW_UP]

    def company(self) -> list[float]:
        return [s.at for s in self.shown if s.topic is Topic.COMPANION_WATCHING]


def one_follow_up(mac: Mac) -> Shown:
    [found] = mac.follow_ups()
    return found


# -- a follow-up comes when it was promised ----------------------------------------


def test_a_follow_up_is_on_time_while_typing() -> None:
    mac = Mac()
    due = mac.ask()
    mac.run(12 * MIN)
    found = one_follow_up(mac)
    assert 0.0 <= found.at - due <= 1.0
    assert mac.late(found) is None  # on time: nothing to say sorry for


def test_a_follow_up_is_on_time_after_forty_idle_minutes() -> None:
    mac = Mac(config={"remind_later": 40 * MIN})
    due = mac.ask()
    mac.typing = False
    mac.run(41 * MIN)
    assert 0.0 <= one_follow_up(mac).at - due <= 1.0


def test_a_follow_up_is_on_time_during_a_video() -> None:
    mac = Mac()
    due = mac.ask()
    mac.watch()
    mac.run(12 * MIN)
    assert 0.0 <= one_follow_up(mac).at - due <= 1.0


def test_a_follow_up_needs_no_app_awareness_and_no_room_under_the_cap() -> None:
    mac = Mac(awareness=False)
    due = mac.ask()
    mac.policy._shown_times.extend(mac.mono - i for i in range(8))  # the hour is used up
    assert mac.policy.gate_wait(mac.mono + TEN) > 0
    mac.run(11 * MIN)
    assert 0.0 <= one_follow_up(mac).at - due <= 1.0


def test_time_asleep_counts() -> None:
    """Four minutes awake, five asleep, one more awake: ten in all."""
    mac = Mac()
    due = mac.ask()
    mac.run(4 * MIN)
    mac.sleep(5 * MIN)
    mac.run(MIN - 5.0)  # (a hello after the wake, meanwhile)
    assert mac.follow_ups() == []
    mac.run(10.0)
    assert abs(one_follow_up(mac).at - due) <= 2.0


def test_due_during_sleep_it_comes_on_the_wake_and_says_how_late() -> None:
    mac = Mac()
    due = mac.ask()
    mac.run(2 * MIN)
    mac.sleep(HOUR)
    woke = mac.wall
    mac.run(5.0)
    found = one_follow_up(mac)
    assert found.at - woke <= 1.0
    late = mac.late(found)
    assert late is not None and late == pytest.approx(found.at - due, abs=1.5)


def test_a_stall_between_ticks_is_not_counted_twice() -> None:
    """The engine reads a stall as a sleep, but the monotonic clock ran on."""
    mac = Mac()
    due = mac.ask()
    mac.run(MIN)
    mac.mono += 3 * MIN
    mac.wall += 3 * MIN
    mac.run(7 * MIN)
    assert 0.0 <= one_follow_up(mac).at - due <= 1.0


@pytest.mark.parametrize("sleeps", [False, True])
def test_due_while_locked_it_comes_on_the_unlock(sleeps: bool) -> None:
    mac = Mac()
    due = mac.ask()
    mac.locked, mac.typing = True, False
    mac.run(5 * MIN)
    if sleeps:
        mac.sleep(5 * MIN)
    mac.run(25 * MIN)
    assert mac.shown == []
    mac.locked, mac.typing = False, True
    unlocked = mac.wall
    mac.run(3.0)
    found = one_follow_up(mac)
    assert found.at - unlocked <= 1.0
    assert mac.late(found) == pytest.approx(found.at - due, abs=1.5)


def test_due_on_a_dark_display_it_waits_for_the_light() -> None:
    mac = Mac()
    mac.ask()
    mac.typing = False
    mac.run(5 * MIN)
    mac.display_asleep = True
    assert mac.run(20 * MIN) == []
    mac.display_asleep, mac.typing = False, True
    lit = mac.wall
    mac.run(3.0)
    assert one_follow_up(mac).at - lit <= 1.0


def test_due_while_another_bubble_shows_it_comes_right_after_it() -> None:
    mac = Mac()
    due = mac.ask()
    mac.run(TEN - 5.0)
    talk = mac.policy.start_conversation(mac.mono)
    assert talk is not None and talk.request_id is not None
    mac.policy.acknowledge(talk.request_id, OC.DISPLAYED, mac.mono)
    mac.closes = (talk.request_id, mac.mono + 30.0)
    mac.run(40.0)
    closed = due - 5.0 + 30.0
    found = one_follow_up(mac)
    assert 0.0 < found.at - closed <= 4.0  # the last words of the other are read
    assert mac.late(found) is None and found.at - due < LATE_AFTER


@pytest.mark.parametrize("why", ["meeting", "quiet app", "private app", "microphone", "paused"])
def test_due_inside_a_silence_it_is_kept_and_comes_as_soon_as_that_ends(why: str) -> None:
    mac = Mac()
    due = mac.ask()
    mac.run(5 * MIN)

    def silence(on: bool) -> None:
        if why == "microphone":
            mac.mic = on
        elif why == "paused":
            mac.bus.publish(PausedChanged(on))
        else:
            app = {"meeting": CALLS, "quiet app": HUSH, "private app": PRIVATE_APP}[why]
            mac.switch(app if on else EDITOR)

    silence(True)
    assert mac.run(30 * MIN) == []
    silence(False)
    ended = mac.wall
    mac.run(3.0)
    found = one_follow_up(mac)
    assert found.at - ended <= 1.0
    assert mac.late(found) == pytest.approx(found.at - due, abs=1.5)


def test_a_busy_character_only_delays_it_by_seconds() -> None:
    """Picked up and carried around for a minute: she keeps trying."""
    mac = Mac()
    mac.ask()
    mac.busy = True
    assert mac.run(TEN + 90.0) == []
    mac.busy = False
    free = mac.wall
    mac.run(5.0)
    assert one_follow_up(mac).at - free <= 2.0


def test_a_pending_bubble_of_hers_gives_way_to_it() -> None:
    mac = Mac(config={"check_in_after": 9.5 * MIN, "check_in_request_ttl": 120.0})
    mac.busy = True
    due = mac.ask()
    mac.run(TEN - 1.0)
    pending = mac.policy.interactions.undelivered()
    assert [r.topic for r in pending] == [Topic.CHECK_IN_ACTIVE.value]
    mac.busy = False
    mac.run(3.0)
    assert 0.0 <= mac.shown[0].at - due <= 1.0
    assert mac.shown[0].topic is Topic.FOLLOW_UP


def test_it_is_dropped_only_after_four_hours() -> None:
    for waited, kept in ((4 * HOUR - 60.0, True), (4 * HOUR + 60.0, False)):
        mac = Mac()
        mac.ask()
        mac.run(5.0)
        mac.sleep(TEN + waited)
        mac.run(5.0)
        assert bool(mac.follow_ups()) is kept
        assert mac.policy.follow_up_due_in(mac.mono) is None


@pytest.mark.parametrize("how", ["quiet mode", "don't disturb", "quit"])
def test_asking_for_quiet_or_quitting_drops_it(how: str) -> None:
    mac = Mac()
    mac.ask()
    assert mac.policy.follow_up_due_in(mac.mono) == TEN
    if how == "quiet mode":
        mac.sc.set_quiet(True)
        mac.sc.set_quiet(False)
    elif how == "don't disturb":
        mac.ask(Reply.DONT_DISTURB)
        mac.policy.end_do_not_disturb()
    else:
        mac.sc.stop()
    assert mac.policy.follow_up_due_in(mac.mono) is None


def test_the_time_left_is_there_for_her_clock() -> None:
    mac = Mac()
    assert mac.policy.follow_up_due_in(mac.mono) is None
    mac.ask()
    mac.run(MIN)
    assert mac.policy.follow_up_due_in(mac.mono) == TEN - MIN
    mac.locked = True
    mac.run(TEN)
    assert mac.policy.follow_up_due_in(mac.mono) == 0.0  # due, and waiting


def test_unanswered_while_nobody_looks_is_not_a_no() -> None:
    mac = Mac()
    mac.ask()
    mac.typing = False
    mac.run(TEN + 40.0)
    assert len(mac.follow_ups()) == 1 and mac.closes is None
    assert mac.policy.curiosity_factor() == 1.0


# -- what the log keeps for judging her timing -------------------------------------


def told(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The policy's own log lines so far."""
    return [r.getMessage() for r in caplog.records if r.name == "moyena.state.policy"]


def test_the_log_tells_a_follow_up_from_due_to_shown(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    mac = Mac()
    mac.ask()
    mac.run(TEN - 30.0)
    mac.locked = True
    mac.run(90.0)
    mac.locked = False
    mac.run(2.0)
    follow = one_follow_up(mac)
    assert mac.policy.feedback(follow.request_id, Reply.GOING_WELL, mac.mono)
    lines = told(caplog)
    # Nothing at the click: that she was asked for it is the user's answer.
    assert lines[:2] == ["Bubble shown: chat_plain (balanced)", "Follow-up due"]
    assert "Bubble shown: follow_up (balanced)" in lines
    [late] = [ln for ln in lines if ln.startswith("Follow-up shown, ")]
    assert 60 <= int(late.split()[2]) <= 62
    assert not [ln for ln in lines if "going_well" in ln]  # an answer is the user's own
    assert lines.count("Follow-up due") == 1  # once, however long it is held


@pytest.mark.parametrize("why", ["quiet mode", "don't disturb", "quit", "asked again"])
def test_the_log_does_not_tell_when_the_user_ended_a_follow_up(
    why: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Only a quit: the rest would say which answer was clicked."""
    caplog.set_level("INFO")
    mac = Mac()
    mac.ask()
    if why == "quiet mode":
        mac.sc.set_quiet(True)
    elif why == "quit":
        mac.sc.stop()
    else:
        mac.ask(Reply.DONT_DISTURB if why == "don't disturb" else Reply.REMIND_IN_A_BIT)
    dropped = [ln for ln in told(caplog) if "dropped" in ln]
    assert dropped == (["Follow-up dropped: quit"] if why == "quit" else [])


def test_the_log_says_a_follow_up_came_too_late(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    mac = Mac()
    mac.ask()
    mac.run(5.0)
    mac.sleep(TEN + 4 * HOUR + 60.0)
    mac.run(5.0)
    assert "Follow-up dropped: too late" in told(caplog)


def test_the_log_names_no_app_and_not_what_holds_a_follow_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    mac = Mac()
    mac.ask()
    mac.switch(HUSH)
    mac.run(TEN + 30.0)
    mac.watch()
    mac.run(12 * MIN)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "State watching: yes" in text and "Follow-up due" in text
    for app in (EDITOR, HUSH, PLAYER):
        assert app.bundle_id not in text and app.display_name not in text
    assert "in front" not in text


# -- the break offer's "Remind me later" -------------------------------------------


def offered_a_break(**kw: object) -> tuple[Mac, float]:
    """The hour's break offer, put off: when the reminder is due."""
    mac = Mac(config={"session_reminder": True}, **kw)  # type: ignore[arg-type]
    mac.run(HOUR + 5.0)
    [offer] = [s for s in mac.shown if s.kind is DecisionKind.SUGGEST_BREAK]
    assert mac.policy.acknowledge(offer.request_id, OC.ANSWERED, mac.mono)
    assert mac.policy.feedback(offer.request_id, Reply.REMIND_LATER, mac.mono)
    mac.closes = None
    return mac, mac.wall + mac.policy.config.remind_later


def reminders(mac: Mac) -> list[float]:
    return [s.at for s in mac.shown if s.topic is Topic.BREAK_REMINDER]


def test_a_break_reminder_is_on_time_at_the_keyboard_and_during_a_video() -> None:
    for watching in (False, True):
        mac, due = offered_a_break(awareness=False)
        if watching:
            mac.typing, mac.kept_awake = False, True
        mac.run(12 * MIN)
        [at] = reminders(mac)
        assert 0.0 <= at - due <= 1.0


def test_a_break_reminder_waits_for_a_short_lock_to_end() -> None:
    mac, due = offered_a_break()
    mac.run(TEN - MIN)
    mac.locked, mac.typing = True, False
    mac.run(3 * MIN)
    assert reminders(mac) == []
    mac.locked, mac.typing = False, True
    mac.run(3.0)
    [at] = reminders(mac)
    assert at - (due + 2 * MIN) <= 2.0


def test_a_break_reminder_still_comes_when_there_is_only_no_input() -> None:
    """Reading, perhaps: she said she would remind them, so she does."""
    mac, due = offered_a_break()
    mac.typing = False
    mac.run(12 * MIN)
    [at] = reminders(mac)
    assert 0.0 <= at - due <= 1.0


def test_a_follow_up_waiting_for_her_outlives_the_app_context() -> None:
    """She is being dragged as it comes due, and App Awareness is cleared."""
    mac = Mac()
    due = mac.ask()
    mac.busy = True
    mac.run(TEN + 2.0)
    assert mac.follow_ups() == []
    mac.policy.forget_app_context(mac.mono)
    mac.busy = False
    mac.run(5.0)
    assert one_follow_up(mac).at - due <= 10.0


@pytest.mark.parametrize("how", ["locked", "dark", "asleep"])
def test_a_break_that_was_taken_needs_no_reminder(how: str) -> None:
    mac, _due = offered_a_break()
    if how == "asleep":
        mac.sleep(6 * MIN)
    else:
        mac.typing, mac.locked, mac.display_asleep = False, how == "locked", how == "dark"
        mac.run(8 * MIN)  # five of them are a break
        mac.typing, mac.locked, mac.display_asleep = True, False, False
    mac.run(15 * MIN)
    assert reminders(mac) == []
    assert mac.policy.follow_up_due_in(mac.mono) is None


# -- what "watching" is ---------------------------------------------------------------


def watching(mac: Mac) -> bool:
    assert mac.sc.last is not None
    return mac.sc.last.state.watching


def test_watching_needs_every_sign_and_unknown_is_no_sign() -> None:
    mac = Mac()
    mac.watch()
    mac.run(59.0)
    assert not watching(mac)
    mac.run(2.0)
    assert watching(mac)
    signs: list[tuple[str, object]] = [
        ("kept_awake", False),
        ("kept_awake", None),
        ("mic", True),
        ("display_asleep", True),
        ("locked", True),
    ]
    for name, value in signs:
        before = getattr(mac, name)
        setattr(mac, name, value)
        mac.run(1.0)
        assert not watching(mac), name
        setattr(mac, name, before)
        mac.run(1.0)
        assert watching(mac)
    mac.mic = None  # could not tell: as without the signal
    mac.run(1.0)
    assert watching(mac)


def test_a_touch_of_the_trackpad_is_the_same_film() -> None:
    mac = Mac()
    mac.watch()
    mac.run(5 * MIN)
    since = mac.sc.last.state.watching_since if mac.sc.last else None
    assert since is not None
    mac.typing = True
    mac.run(1.0)
    mac.typing = False
    mac.run(2 * MIN)
    assert mac.sc.last is not None and mac.sc.last.state.watching_since == since
    mac.typing = True
    mac.run(4 * MIN)  # something else now
    assert mac.sc.last.state.watching_since is None


def test_a_change_is_told_in_categories() -> None:
    mac = Mac()
    mac.watch()
    told: list[str] = []
    for _ in range(70):
        mac.run(1.0)
        assert mac.sc.last is not None
        told += [t for t in mac.sc.last.transitions if t.startswith("watching")]
    mac.typing = True
    mac.run(1.0)
    assert mac.sc.last is not None
    told += [t for t in mac.sc.last.transitions if t.startswith("watching")]
    assert told == ["watching: yes (display kept awake)", "watching: no (display kept awake)"]


# -- a word while watching ------------------------------------------------------------


@pytest.mark.parametrize("app", [PLAYER, BROWSER, OTHER])
def test_company_after_eight_minutes_and_then_twenty_apart(app: AppIdentity) -> None:
    mac = Mac(mode=InteractionMode.COMPANION)
    mac.run(5.0)
    mac.watch(app)
    started = mac.wall
    mac.run(HOUR)
    first, *more = mac.company()
    assert WATCH_AFTER <= first - started <= WATCH_AFTER + 65.0
    assert len(more) == 2
    times = [first, *more]
    gaps = [b - a for a, b in pairwise(times)]
    assert all(WATCH_SPACING <= gap <= WATCH_SPACING + 60.0 for gap in gaps)


@pytest.mark.parametrize("case", ["documents", "code", "meeting", "quiet", "private", "no app"])
def test_no_company_where_it_may_be_a_presentation_or_a_silence(case: str) -> None:
    app = {
        "documents": SLIDES,
        "code": EDITOR,
        "meeting": CALLS,
        "quiet": HUSH,
        "private": PRIVATE_APP,
        "no app": PLAYER,
    }[case]
    mac = Mac(awareness=case != "no app")
    mac.watch(app)
    mac.run(30 * MIN)
    assert mac.company() == []


def _mic(mac: Mac) -> None:
    mac.mic = True


def _quiet_mode(mac: Mac) -> None:
    mac.sc.set_quiet(True)


def _check_ins_off(mac: Mac) -> None:
    mac.policy.set_frequency("off")


def _quiet(mac: Mac) -> None:
    mac.policy.set_mode(InteractionMode.QUIET)


@pytest.mark.parametrize("hush", [_mic, _quiet_mode, _check_ins_off, _quiet])
def test_every_silence_and_quiet_hold_it(hush: Callable[[Mac], None]) -> None:
    mac = Mac()
    hush(mac)
    mac.watch()
    mac.run(30 * MIN)
    assert mac.company() == []


def test_not_now_ends_it_for_that_stretch() -> None:
    mac = Mac(mode=InteractionMode.COMPANION)
    mac.watch()
    mac.run(TEN)
    [shown] = [s for s in mac.shown if s.topic is Topic.COMPANION_WATCHING]
    # It was up when it timed out: ask again for one that is answered.
    mac.run(20 * MIN - 60.0)
    while len(mac.company()) < 2:
        mac.run(1.0)
    second = mac.shown[-1]
    assert second.request_id != shown.request_id
    assert mac.policy.acknowledge(second.request_id, OC.ANSWERED, mac.mono)
    assert mac.policy.feedback(second.request_id, Reply.NOT_NOW, mac.mono)
    mac.closes = None
    mac.run(HOUR)
    assert len(mac.company()) == 2


def test_the_first_input_after_ten_minutes_is_a_moment_too() -> None:
    """The mode's gap held it during the video: it comes as input returns."""
    mac = Mac(mode=InteractionMode.COMPANION)
    mac.watch()
    mac.run(MIN)
    mac.policy._shown_times.append(mac.mono + 9 * MIN)  # the gap ends at 14 min or so
    mac.run(11 * MIN)
    assert mac.company() == []
    mac.policy._shown_times.clear()
    mac.typing = True
    back = mac.wall
    mac.run(3.0)
    [at] = mac.company()
    assert at - back <= 2.0


def test_company_counts_under_the_cap_and_adds_up() -> None:
    mac = Mac(mode=InteractionMode.COMPANION)
    mac.watch()
    mac.run(HOUR)
    assert len(mac.company()) == 3
    assert len(mac.policy._shown_times) == len(mac.shown)
    stats = mac.sc.engagement.summary()
    seen = dict(stats.opportunities)["watching"]
    lost = dict(stats.missed_kinds).get("watching", 0)
    waiting = mac.policy.open_opportunities().get("watching", 0)
    assert seen == dict(stats.started)[Topic.COMPANION_WATCHING.value] + lost + waiting


def test_the_front_category_is_known_only_with_app_awareness() -> None:
    mac = Mac()
    mac.watch(BROWSER)
    mac.run(2.0)
    assert mac.sc.front_category is AppCategory.BROWSER
    mac.switch(PRIVATE_APP)
    mac.run(2.0)
    assert mac.sc.front_category is None
    mac.switch(BROWSER)
    mac.run(2.0)
    mac.sc.set_awareness(replace(mac.settings, enabled=False))
    assert mac.sc.front_category is None
