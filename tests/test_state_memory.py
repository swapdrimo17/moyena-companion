"""Milestone 2: persistent memory wired into the state controller and the policy.

The controller is memory's clock: once a tick the port is told the time and
the sitting recorder gets a sample that says the truth about that second
(idle, locked, just woke, a private or unreadable app in front, App Awareness
as it runs now, the user's Activity choice). It tells the recorder why
reading stops, the way it tells the tracker. The policy asks the recall gate
before a bubble of her own and never for one the user asked for.

No real memory here: the port, the recorder and the gate are small fakes,
or the real recorders and the real gate over a fake port. Nothing touches
the disk.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Collection, Mapping
from datetime import date
from itertools import pairwise

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")

from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    ForgetUnfinished,
    InteractionMode,
    Moment,
    MomentCandidate,
    StintForget,
)
from moyena.character.interactions import InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, VisibilityChanged
from moyena.dialogue.feedback import Reply
from moyena.memory import activity as memory_activity
from moyena.memory.activity import SittingRecorder, StintRecorder
from moyena.memory.clock import WallAnchor
from moyena.memory.contract import (
    MemoryEvent,
    MemoryState,
    NullMemory,
    PreferenceKey,
    SittingUpdate,
    StintFinished,
)
from moyena.memory.recall import COMPANION_GOVERNED, RECALL_HOLD_S, RecallGate
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.events import BehaviourDecided
from moyena.state.policy import (
    BREAKPOINT_TIERS,
    COMPANION_ORDER,
    BehaviourPolicy,
    PolicyConfig,
)
from moyena.state.schema import (
    COMPANION_TOPICS,
    BehaviourDecision,
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
    Topic,
)
from moyena.ui import state_controller
from moyena.ui.state_controller import SITTING_FLUSH_SECONDS, StateController
from tests.conftest import FakeClock, Recorder

OC = InteractionOutcome
C = InteractionMode.COMPANION
HOUR = 3600.0
DAY = date(2026, 12, 17)
HELD = "held for stated preferences"

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
CANARY_ID = "com.zzcanary.app"
CANARY = AppIdentity(CANARY_ID, "ZZCANARY App", AppCategory.DOCUMENTS)
ON = AwarenessSettings(enabled=True)
OFF = AwarenessSettings(enabled=False)
CANARY_PRIVATE = AwarenessSettings(enabled=True, private_apps=frozenset({CANARY_ID}))


# == Fakes =================================================================================


class Port(NullMemory):
    """Memory that is on and writes down what it is told. ``broken`` makes
    ``tick`` raise, with a canary in the message that must reach no log."""

    def __init__(self, events: list[str] | None = None) -> None:
        self.order = events if events is not None else []
        self.ticks: list[tuple[float, float]] = []
        self.submitted: list[MemoryEvent] = []
        self.flushed = 0
        self.broken = False
        self.loaded = True
        self.stated: dict[PreferenceKey, str] = {}

    @property
    def state(self) -> MemoryState:
        return MemoryState.ON

    @property
    def preferences_loaded(self) -> bool:
        return self.loaded

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return self.stated

    def tick(self, wall: float, monotonic: float) -> None:
        if self.broken:
            raise RuntimeError(f"no tick for {CANARY_ID}")
        self.ticks.append((wall, monotonic))

    def submit(self, event: MemoryEvent) -> None:
        self.submitted.append(event)
        self.order.append(type(event).__name__)

    def flush(self) -> None:
        self.flushed += 1
        self.order.append("port flush")


class Sitting(SittingRecorder):
    """A sitting recorder that only writes down what it is told."""

    def __init__(self, events: list[str] | None = None) -> None:
        super().__init__(NullMemory(), WallAnchor(), utc_offset_min=lambda: 0)
        self.order = events if events is not None else []
        self.samples: list[dict[str, object]] = []
        self.broken = False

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
        if self.broken:
            raise RuntimeError(f"no sample for {CANARY_ID}")
        self.samples.append(
            {
                "monotonic": monotonic,
                "wall": wall,
                "idle_seconds": idle_seconds,
                "locked": locked,
                "awake_event": awake_event,
                "private_in_front": private_in_front,
                "awareness_on": awareness_on,
                "activity_on": activity_on,
            }
        )

    def private_seen(self) -> None:
        self.order.append("private seen")

    def suspend(self, reason: str) -> None:
        self.order.append(f"suspend {reason}")

    def flush(self) -> None:
        self.order.append("flush")

    def forget(self) -> None:
        self.order.append("forget")

    @property
    def last(self) -> dict[str, object]:
        return self.samples[-1]


class Sink:
    """A stint sink that writes into the same list as the other fakes."""

    def __init__(self, events: list[str]) -> None:
        self.order = events

    def record_stint(self, stint: AppStint) -> None:
        self.order.append("stint")

    def forget(self, scope: StintForget) -> None:
        if isinstance(scope, ForgetUnfinished):
            self.order.append("sink forgets the unfinished")


class Sensor:
    """The front app as the real sensor reports it: a private app has no
    identity, and ``front`` None is an app that could not be read."""

    def __init__(self) -> None:
        self.front: AppIdentity | None = EDITOR
        self.settings = AwarenessSettings()

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        assert self.settings.enabled, "read while off"
        app = self.front
        listed = {b.strip().casefold() for b in self.settings.private_apps}
        if app is not None and app.bundle_id.casefold() in listed:
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class Activity:
    idle_available = True
    lock_available = True

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.idle: float | None = 0.0
        self.locked = False

    def sample(self) -> ActivitySample:
        return ActivitySample(self.clock(), self.idle, self.locked)


class Desk:
    """A state controller on a fake clock that starts at 1000, with whatever
    parts of memory a test gives it. ``asleep`` is the clock that keeps
    running while the Mac sleeps."""

    def __init__(
        self,
        *,
        port: Port | None = None,
        sitting: SittingRecorder | None = None,
        gate: RecallGate | None = None,
        sink: Sink | StintRecorder | None = None,
        policy_config: PolicyConfig | None = None,
        clock: FakeClock | None = None,
    ) -> None:
        self.clock = clock if clock is not None else FakeClock(1000.0)
        self.asleep = FakeClock(self.clock())
        self.bus = EventBus()
        self.decided = Recorder(self.bus, BehaviourDecided)
        self.sensor = Sensor()
        self.activity = Activity(self.clock)
        self.sc = StateController(
            self.bus,
            activity_source=self.activity,
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=self.asleep),
            policy_config=policy_config,
            clock=self.clock,
            app_sensor=self.sensor,
            today=lambda: DAY,
            stint_sink=sink,
            memory_port=port,
            sitting=sitting,
            recall_gate=gate,
        )
        self.sc.tick()

    def use(self, seconds: int = 1) -> None:
        for _ in range(seconds):
            self.clock.advance(1.0)
            self.asleep.advance(1.0)
            self.sc.tick()

    def switch(self, app: AppIdentity | None) -> None:
        self.sensor.front = app
        self.sc.on_app_switched()

    def sleep(self, seconds: float) -> None:
        self.asleep.advance(seconds)  # the monotonic clock stops while asleep
        self.use(1)

    def topics(self) -> list[Topic | None]:
        return [e.decision.topic for e in self.decided.events if isinstance(e, BehaviourDecided)]


def recording() -> tuple[Desk, Sitting, Port]:
    """A desk with memory on, App Awareness on and Activity chosen, a second
    into the editor."""
    order: list[str] = []
    sitting, port = Sitting(order), Port(order)
    d = Desk(port=port, sitting=sitting)
    d.sc.set_awareness(ON)
    d.sc.set_memory_choices(activity=True, apps=False)
    d.use(1)
    order.clear()
    return d, sitting, port


# == The tick reaches memory ===============================================================


def test_the_port_is_told_the_time_once_a_tick_with_both_clocks() -> None:
    port = Port()
    wall_before, mono_before = time.time(), time.monotonic()
    d = Desk(port=port)
    d.use(2)
    wall_after, mono_after = time.time(), time.monotonic()
    assert len(port.ticks) == 3  # the first tick and two more: once each
    for wall, monotonic in port.ticks:
        assert wall_before <= wall <= wall_after  # time.time(), not the engine's clock
        assert mono_before <= monotonic <= mono_after  # time.monotonic(), read with it
    assert [m for _, m in port.ticks] == sorted(m for _, m in port.ticks)


def test_the_engine_keeps_its_own_clock() -> None:
    d = Desk(port=Port())
    d.use(5)
    assert d.sc.last is not None
    assert d.sc.last.state.timestamp == 1005.0  # the injected clock, not the port's


def test_a_port_that_raises_does_not_break_the_tick_and_logs_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    port, sitting = Port(), Sitting()
    port.broken = True
    d = Desk(port=port, sitting=sitting)
    d.use(5)
    assert d.sc.last is not None and d.sc.last.state.timestamp == 1005.0  # ticking went on
    assert len(sitting.samples) == 6  # and the recorder was fed all the same
    assert d.sc.memory_faults == 6  # every failure counted
    assert caplog.text.count("Memory failed in the state controller (RuntimeError)") == 1
    assert "zzcanary" not in caplog.text.casefold()
    assert all(r.exc_info is None for r in caplog.records)  # no traceback with the message


def test_a_recorder_that_raises_does_not_break_the_tick_or_stop_the_port(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    port, sitting = Port(), Sitting()
    sitting.broken = True
    d = Desk(port=port, sitting=sitting)
    d.use(3)
    assert len(port.ticks) == 4
    assert d.sc.memory_faults == 4
    assert "zzcanary" not in caplog.text.casefold()


def test_with_memory_off_the_tick_touches_nothing() -> None:
    d = Desk()
    d.sc.set_awareness(ON)
    d.use(3)
    d.sc.clear_awareness()
    d.sc.stop()
    assert d.sc.memory_faults == 0


def test_the_word_for_a_wake_is_the_recorder_s_own() -> None:
    assert state_controller._WOKE == memory_activity.WOKE


# == What a sample says ====================================================================


def test_a_sample_at_work_says_active_and_carries_both_clocks() -> None:
    before = time.time()
    d, sitting, _ = recording()
    d.use(1)
    assert sitting.last == {
        "monotonic": 1002.0,  # the controller's clock: the one the tracker's stints are on
        "wall": sitting.last["wall"],
        "idle_seconds": 0.0,
        "locked": False,
        "awake_event": None,
        "private_in_front": False,
        "awareness_on": True,
        "activity_on": True,
    }
    wall = sitting.last["wall"]
    assert isinstance(wall, float) and before <= wall <= time.time()
    assert len(sitting.samples) == 3  # one a tick


def test_an_idle_sample_carries_the_idle_time() -> None:
    d, sitting, _ = recording()
    d.activity.idle = 400.0
    d.use(1)
    assert sitting.last["idle_seconds"] == 400.0
    d.activity.idle = None  # it could not be read
    d.use(1)
    assert sitting.last["idle_seconds"] is None


def test_a_locked_screen_is_said_as_locked() -> None:
    d, sitting, _ = recording()
    d.activity.locked = True
    d.use(1)
    assert sitting.last["locked"] is True
    d.activity.locked = False
    d.use(1)
    assert sitting.last["locked"] is False


def test_the_sample_after_a_sleep_says_woke_and_the_next_does_not() -> None:
    d, sitting, _ = recording()
    d.sleep(8 * HOUR)
    assert sitting.last["awake_event"] == "woke"
    d.use(1)
    assert sitting.last["awake_event"] is None


def test_a_private_app_in_front_is_said_as_private() -> None:
    d, sitting, _ = recording()
    d.sc.set_awareness(CANARY_PRIVATE)
    d.switch(CANARY)
    d.use(1)
    assert sitting.last["private_in_front"] is True
    d.switch(EDITOR)
    d.use(1)
    assert sitting.last["private_in_front"] is False


def test_a_front_app_that_cannot_be_read_counts_as_private() -> None:
    d, sitting, _ = recording()
    d.switch(None)  # the read failed: it might be a private app
    d.use(1)
    assert sitting.last["private_in_front"] is True
    assert sitting.last["awareness_on"] is True


def test_an_app_marked_private_while_in_front_is_private_from_the_next_sample() -> None:
    d, sitting, _ = recording()
    d.switch(CANARY)
    d.use(1)
    assert sitting.last["private_in_front"] is False
    d.sc.set_awareness(CANARY_PRIVATE)
    d.use(1)
    assert sitting.last["private_in_front"] is True


def test_app_awareness_off_is_said_as_off() -> None:
    d, sitting, _ = recording()
    d.sc.set_awareness(OFF)
    d.use(1)
    assert sitting.last["awareness_on"] is False


@pytest.mark.parametrize("how", ["paused", "hidden", "pause_hour"])
def test_app_awareness_is_off_in_a_sample_while_paused_hidden_or_in_the_pause_hour(
    how: str,
) -> None:
    d, sitting, _ = recording()

    def stopped(stop: bool) -> None:
        if how == "paused":
            d.bus.publish(PausedChanged(stop))
        elif how == "hidden":
            d.bus.publish(VisibilityChanged(not stop))
        else:
            d.sc.suspend_awareness("pause_hour", stop)

    stopped(True)
    d.use(1)
    assert sitting.last["awareness_on"] is False
    assert sitting.last["activity_on"] is True  # the user's choice has not changed
    stopped(False)
    d.use(1)
    assert sitting.last["awareness_on"] is True
    assert sitting.last["private_in_front"] is False  # read again at once


def test_the_activity_choice_is_off_until_the_app_says_otherwise() -> None:
    sitting = Sitting()
    d = Desk(port=Port(), sitting=sitting)
    d.sc.set_awareness(ON)
    d.use(1)
    assert sitting.last["activity_on"] is False
    assert (d.sc.memory_activity_on, d.sc.memory_apps_on) == (False, False)
    d.sc.set_memory_choices(activity=True, apps=True)
    d.use(1)
    assert sitting.last["activity_on"] is True
    assert (d.sc.memory_activity_on, d.sc.memory_apps_on) == (True, True)
    d.sc.set_memory_choices(activity=False, apps=True)
    d.use(1)
    assert sitting.last["activity_on"] is False


# -- between two samples -----------------------------------------------------------------


def test_a_private_app_seen_between_two_samples_is_passed_on_at_once() -> None:
    d, sitting, _ = recording()
    d.sc.set_awareness(CANARY_PRIVATE)
    d.switch(CANARY)
    assert sitting.order == ["private seen"]
    d.switch(EDITOR)  # gone again within the second
    assert sitting.order == ["private seen"]
    d.use(1)
    assert sitting.last["private_in_front"] is False  # the recorder remembers; the sample is true


def test_an_unreadable_app_seen_between_two_samples_is_passed_on_too() -> None:
    d, sitting, _ = recording()
    d.switch(None)
    assert sitting.order == ["private seen"]


def test_an_ordinary_switch_is_not_passed_on() -> None:
    d, sitting, _ = recording()
    d.switch(BROWSER)
    d.use(31)  # and a reconciliation read
    assert "private seen" not in sitting.order


# == Why reading stops =====================================================================


@pytest.mark.parametrize("how", ["paused", "hidden"])
def test_pausing_and_hiding_end_the_sitting_and_hand_it_over_once(how: str) -> None:
    d, sitting, _ = recording()
    event = PausedChanged(True) if how == "paused" else VisibilityChanged(False)
    d.bus.publish(event)
    assert sitting.order == [f"suspend {how}"]
    d.sc.set_awareness(ON)  # anything that applies the settings again
    d.use(2)
    assert sitting.order == [f"suspend {how}"]  # said once
    d.bus.publish(PausedChanged(False) if how == "paused" else VisibilityChanged(True))
    assert sitting.order == [f"suspend {how}"]  # resuming is told by the samples


def test_pausing_again_later_is_said_again() -> None:
    d, sitting, _ = recording()
    d.bus.publish(PausedChanged(True))
    d.bus.publish(PausedChanged(False))
    d.use(5)
    d.bus.publish(PausedChanged(True))
    assert sitting.order == ["suspend paused", "suspend paused"]


def test_the_pause_hour_is_a_withdrawal_and_drops_what_is_unfinished() -> None:
    d, sitting, _ = recording()
    d.sc.suspend_awareness("pause_hour", True)
    assert sitting.order == ["forget"]  # dropped, not handed over


def test_app_awareness_turned_off_drops_what_is_unfinished() -> None:
    d, sitting, _ = recording()
    d.sc.set_awareness(OFF)
    assert sitting.order == ["forget"]
    d.sc.set_awareness(OFF)
    assert sitting.order == ["forget"]  # once


def test_clear_what_moyena_knows_makes_the_recorder_forget() -> None:
    d, sitting, _ = recording()
    d.sc.clear_awareness()
    assert sitting.order == ["forget"]


def test_quit_ends_the_sitting_hands_it_over_and_flushes() -> None:
    d, sitting, port = recording()
    d.sc.stop()
    assert sitting.order == ["suspend quit", "flush", "port flush"]
    assert port.flushed == 1


def test_quit_after_a_withdrawal_hands_over_nothing_that_was_dropped() -> None:
    d, sitting, _ = recording()
    d.sc.suspend_awareness("pause_hour", True)
    d.sc.stop()
    assert sitting.order == ["forget", "suspend quit", "flush", "port flush"]


def test_the_recorder_hears_after_the_tracker_so_the_last_stint_has_its_sitting() -> None:
    order: list[str] = []
    sitting, port = Sitting(order), Port(order)
    d = Desk(port=port, sitting=sitting, sink=Sink(order))
    d.sc.set_awareness(ON)
    d.use(30)
    order.clear()
    d.sc.stop()
    assert order == ["stint", "suspend quit", "flush", "port flush"]


def test_a_withdrawal_reaches_the_sink_and_then_the_recorder() -> None:
    order: list[str] = []
    sitting = Sitting(order)
    d = Desk(port=Port(order), sitting=sitting, sink=Sink(order))
    d.sc.set_awareness(ON)
    d.use(30)
    order.clear()
    d.sc.suspend_awareness("pause_hour", True)
    assert order == ["sink forgets the unfinished", "forget"]


def test_the_open_sitting_is_sent_every_five_minutes() -> None:
    d, sitting, _ = recording()
    d.use(int(SITTING_FLUSH_SECONDS) - 2)
    assert sitting.order == []
    d.use(2)
    assert sitting.order == ["flush"]
    d.use(int(SITTING_FLUSH_SECONDS))
    assert sitting.order == ["flush", "flush"]


def test_a_recorder_that_fails_to_forget_or_suspend_breaks_nothing() -> None:
    class Stubborn(Sitting):
        def suspend(self, reason: str) -> None:
            raise RuntimeError(CANARY_ID)

        def forget(self) -> None:
            raise RuntimeError(CANARY_ID)

        def flush(self) -> None:
            raise RuntimeError(CANARY_ID)

    port = Port()
    d = Desk(port=port, sitting=Stubborn())
    d.sc.set_awareness(ON)
    d.bus.publish(PausedChanged(True))
    d.sc.clear_awareness()
    d.sc.set_awareness(OFF)
    d.sc.stop()
    assert d.sc.memory_faults == 5  # pause, clear, off, and at quit the suspend and the flush
    assert port.flushed == 1  # the port is still asked to write


# -- the real recorders ------------------------------------------------------------------


def test_the_last_sitting_and_its_stint_are_with_memory_when_the_controller_stops() -> None:
    port = Port()
    anchor = WallAnchor()
    sitting = SittingRecorder(port, anchor, utc_offset_min=lambda: 0)
    stints = StintRecorder(
        port,
        anchor,
        utc_offset_min=lambda: 0,
        apps_on=lambda: True,
        sitting=sitting.open_sitting,
        sitting_at=sitting.sitting_key_at,
        forget_sitting=sitting.forget,
    )
    d = Desk(port=port, sitting=sitting, sink=stints)
    d.sc.set_awareness(ON)
    d.sc.set_memory_choices(activity=True, apps=True)
    d.use(120)
    d.sc.stop()
    updates = [e for e in port.submitted if isinstance(e, SittingUpdate)]
    finished = [e for e in port.submitted if isinstance(e, StintFinished)]
    assert updates[0].end_reason == "open" and updates[-1].end_reason == "other"
    assert updates[-1].active_s >= 118
    assert len(finished) == 1 and finished[0].sitting_key == updates[-1].key
    assert finished[0].active_s >= 118
    assert port.order[-2:] == ["SittingUpdate", "port flush"]  # handed over, then written
    assert stints.undated == 0  # the stint was dated by the anchor the samples fed


def test_a_private_period_ends_the_sitting_like_a_pause_does() -> None:
    def ends(private: bool) -> list[str]:
        port = Port()
        sitting = SittingRecorder(port, WallAnchor(), utc_offset_min=lambda: 0)
        d = Desk(port=port, sitting=sitting)
        d.sc.set_awareness(CANARY_PRIVATE)
        d.sc.set_memory_choices(activity=True, apps=False)
        d.use(60)
        if private:
            d.switch(CANARY)
            d.use(30)
            d.switch(EDITOR)
        else:
            d.bus.publish(PausedChanged(True))
            d.use(30)
            d.bus.publish(PausedChanged(False))
        d.use(60)
        d.sc.stop()
        return [
            f"{e.start_kind} {e.end_reason}"
            for e in port.submitted
            if isinstance(e, SittingUpdate) and e.end_reason != "open"
        ]

    assert ends(private=True) == ends(private=False) == ["app_start other", "resume other"]


def test_the_pause_hour_sends_nothing_of_the_unfinished_sitting() -> None:
    port = Port()
    sitting = SittingRecorder(port, WallAnchor(), utc_offset_min=lambda: 0)
    d = Desk(port=port, sitting=sitting)
    d.sc.set_awareness(ON)
    d.sc.set_memory_choices(activity=True, apps=False)
    d.use(60)
    sent = len(port.submitted)
    d.sc.suspend_awareness("pause_hour", True)
    d.use(30)
    d.sc.stop()
    assert len(port.submitted) == sent  # dropped: no closing update ever follows


# -- memory turned on or off while running ---------------------------------------------


def test_memory_turned_on_later_is_fed_from_then_and_off_again_is_left_alone() -> None:
    d = Desk()
    d.sc.set_awareness(ON)
    d.use(5)
    order: list[str] = []
    port, sitting = Port(order), Sitting(order)
    d.sc.set_memory(memory_port=port, sitting=sitting, recall_gate=None)
    d.sc.set_memory_choices(activity=True, apps=False)
    d.use(3)
    assert len(port.ticks) == 3 and len(sitting.samples) == 3
    d.sc.set_memory()
    assert order == ["forget"]  # the recorder that goes drops what it had not finished
    d.use(3)
    assert len(port.ticks) == 3 and len(sitting.samples) == 3


# == The recall gate, through the controller ===============================================


def check_in_soon() -> PolicyConfig:
    return PolicyConfig(mode=C, startup_hold=False, check_in_after=30.0, session_reminder=False)


class Asked(RecallGate):
    """The real gate, writing down what it was asked."""

    def __init__(self, port: Port, launched_at: float) -> None:
        super().__init__(port, launched_at=launched_at)
        self.asked: list[tuple[Topic | str, float]] = []

    def blocks(self, topic: Topic | str, now: float) -> bool:
        self.asked.append((topic, now))
        return super().blocks(topic, now)


def test_without_a_gate_the_check_in_comes() -> None:
    d = Desk(policy_config=check_in_soon())
    d.use(60)
    assert d.topics() == [Topic.CHECK_IN_ACTIVE]


def test_the_policy_asks_the_gate_on_the_controller_s_clock_and_a_never_keeps_her_quiet() -> None:
    port = Port()
    port.stated = {PreferenceKey("global", "frequency"): "never"}
    clock = FakeClock(1000.0)
    gate = Asked(port, launched_at=clock())
    d = Desk(port=port, gate=gate, policy_config=check_in_soon(), clock=clock)
    d.use(60)
    assert d.topics() == []
    assert gate.asked and all(topic is Topic.CHECK_IN_ACTIVE for topic, _ in gate.asked)
    assert all(1000.0 < now <= 1060.0 for _, now in gate.asked)  # the engine's clock
    port.stated = {}  # the preference no longer stands
    d.use(2)
    assert d.topics() == [Topic.CHECK_IN_ACTIVE]


def test_an_open_gate_changes_nothing_in_the_controller() -> None:
    port = Port()
    d = Desk(port=port, gate=RecallGate(port, launched_at=1000.0), policy_config=check_in_soon())
    d.use(60)
    assert d.topics() == [Topic.CHECK_IN_ACTIVE]


def test_a_gate_given_later_is_asked_and_one_taken_away_is_not() -> None:
    port = Port()
    port.stated = {PreferenceKey("global", "frequency"): "never"}
    d = Desk(policy_config=check_in_soon())
    d.sc.set_memory(memory_port=port, recall_gate=RecallGate(port, launched_at=1000.0))
    d.use(60)
    assert d.topics() == []
    d.sc.set_memory()
    d.use(2)
    assert d.topics() == [Topic.CHECK_IN_ACTIVE]


# == The recall gate in the policy =========================================================


def _est(dim: str, state: str, now: float, since: float = 0.0) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(now: float, *, computer: str = "available", computer_since: float = 0.0) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _est("presence", "present", now),
        _est("activity", "active", now, now),
        _est("fatigue", "insufficient", now),
        sensors,
        now,
        _est("computer", computer, now, computer_since),
    )


def config(**kw: object) -> PolicyConfig:
    """Companion mode without the startup hold, and nothing due unless a
    test asks for it: no check-in within the day, no break offer."""
    base: dict[str, object] = {
        "mode": C,
        "startup_hold": False,
        "check_in_after": 10 * HOUR,
        "session_reminder": False,
    }
    base.update(kw)
    return PolicyConfig(**base)  # type: ignore[arg-type]


class Gate:
    """The policy's gate as a test sets it: every topic while ``shut``, or
    the ``blocked`` ones. Writes down what it was asked."""

    def __init__(self, blocked: Collection[Topic] = (), *, shut: bool = False) -> None:
        self.blocked = set(blocked)
        self.shut = shut
        self.asked: list[tuple[Topic, float]] = []

    def __call__(self, topic: Topic, now: float) -> bool:
        self.asked.append((topic, now))
        return self.shut or topic in self.blocked

    def topics(self) -> set[Topic]:
        return {topic for topic, _ in self.asked}


def moment(
    t: float,
    which: Moment = Moment.CURIOSITY,
    *,
    episode: float = 0.0,
    at_breakpoint: bool = True,
    idle: float | None = None,
) -> MomentCandidate:
    return MomentCandidate(which, t, episode, EDITOR, 12.0, at_breakpoint, None, (), idle)


def show(pol: BehaviourPolicy, d: BehaviourDecision, now: float) -> int:
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.ACCEPTED, now)
    assert pol.acknowledge(d.request_id, OC.DISPLAYED, now)
    return d.request_id


def answer(pol: BehaviourPolicy, rid: int, reply: Reply, now: float) -> None:
    assert pol.accepts(rid, reply)
    assert pol.acknowledge(rid, OC.ANSWERED, now)
    assert pol.feedback(rid, reply, now)


Shown = list[tuple[float, DecisionKind, Topic | None]]


class Script:
    """A second hand, the least of a working memory and the character. On
    every tick the curiosity moment is on offer at a break point (in a new
    episode each time a moment was shown), with whatever ``extra`` moments a
    test adds. Every proactive decision is shown at once and runs out five
    seconds later, unanswered."""

    def __init__(self, pol: BehaviourPolicy, *, curious: bool = True) -> None:
        self.pol = pol
        self.curious = curious
        self.extra: tuple[MomentCandidate, ...] = ()
        self.episode = 0.0
        self.shown: Shown = []
        self.open: tuple[int, float] | None = None
        pol.mark_offered = self._offered

    def _offered(self, candidate: MomentCandidate) -> None:
        self.episode += 1.0

    def tick(self, t: float) -> BehaviourDecision:
        if self.open is not None and t >= self.open[1]:
            rid, _ = self.open
            self.open = None
            req = self.pol.interactions.get(rid)
            if req is not None and req.status is OC.DISPLAYED:
                assert self.pol.acknowledge(rid, OC.COMPLETED, t)
        moments = (moment(t, episode=self.episode), *self.extra) if self.curious else self.extra
        self.pol.set_context(t, moments, EDITOR)
        d = self.pol.decide(human(t))
        if d.proactive:
            self.shown.append((t, d.kind, d.topic))
            self.open = (show(self.pol, d, t), t + 5.0)
        return d

    def run(self, start: float, end: float) -> Shown:
        """Tick every second from ``start`` to ``end``; what showed in that time."""
        t = start
        while t < end:
            self.tick(t)
            t += 1.0
        return [entry for entry in self.shown if entry[0] >= start]


def held(d: BehaviourDecision, what: str) -> bool:
    return f"{what}: {HELD}" in d.suppressed


# -- held: not now, and later ---------------------------------------------------------------


def test_a_check_in_the_gate_holds_is_not_shown_and_comes_when_the_gate_lets_it() -> None:
    gate = Gate(shut=True)
    s = Script(BehaviourPolicy(config(check_in_after=600.0), proactive_gate=gate), curious=False)
    assert s.run(0.0, 900.0) == []
    assert held(s.tick(900.0), "check-in")
    gate.shut = False
    assert s.tick(901.0).topic is Topic.CHECK_IN_ACTIVE  # held, not used up


def test_a_break_offer_she_starts_is_held_and_then_follows() -> None:
    gate = Gate(shut=True)
    cfg = config(session_reminder=True, session_limit=600.0)
    s = Script(BehaviourPolicy(cfg, proactive_gate=gate), curious=False)
    assert s.run(0.0, 900.0) == []
    assert held(s.tick(900.0), "break")
    gate.shut = False
    d = s.tick(901.0)
    assert (d.kind, d.topic) == (DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION)


def test_a_moment_the_gate_holds_waits_and_another_is_said_in_its_place() -> None:
    gate = Gate({Topic.MOMENT_SETTLED})
    pol = BehaviourPolicy(config(), proactive_gate=gate)
    settled = moment(10.0, Moment.SETTLED_IN, episode=1.0)
    switching = moment(10.0, Moment.FREQUENT_SWITCHING, episode=1.0)
    pol.set_context(10.0, (settled,), EDITOR)
    d = pol.decide(human(10.0))
    assert not d.proactive and held(d, "context")
    pol.set_context(11.0, (settled, switching), EDITOR)
    assert pol.decide(human(11.0)).topic is Topic.MOMENT_SWITCHING


def test_a_companion_topic_the_gate_holds_is_passed_over_for_the_next() -> None:
    free = Script(BehaviourPolicy(config()))
    assert (
        free.tick(0.0).topic is COMPANION_ORDER[1]
    )  # the control: the first in turn without memory
    s = Script(BehaviourPolicy(config(), proactive_gate=Gate({COMPANION_ORDER[1]})))
    assert s.tick(0.0).topic is COMPANION_ORDER[2]


def test_with_every_companion_topic_held_the_curiosity_moment_is_held_for_that_reason() -> None:
    s = Script(BehaviourPolicy(config(), proactive_gate=Gate(COMPANION_TOPICS)))
    d = s.tick(0.0)
    assert not d.proactive and held(d, "context")


def test_a_greeting_the_gate_holds_is_not_said() -> None:
    def back_after_a_lock(pol: BehaviourPolicy) -> BehaviourDecision:
        pol.decide(human(0.0))
        pol.decide(human(100.0, computer="locked", computer_since=100.0))
        return pol.decide(human(700.0, computer_since=700.0))

    assert back_after_a_lock(BehaviourPolicy(config())).kind is DecisionKind.GREET  # the control
    gate = Gate({Topic.GREET_RESUMED})
    d = back_after_a_lock(BehaviourPolicy(config(), proactive_gate=gate))
    assert not d.proactive and held(d, "greet")


def test_a_request_the_gate_comes_to_hold_is_not_shown_and_is_given_back() -> None:
    gate = Gate()
    pol = BehaviourPolicy(config(check_in_after=600.0), proactive_gate=gate)
    pol.decide(human(0.0))
    d = pol.decide(human(600.0))
    assert d.topic is Topic.CHECK_IN_ACTIVE and d.request_id is not None
    gate.shut = True  # stated between the decision and the bubble
    assert pol.revalidate(d.request_id, 601.0) == HELD
    req = pol.interactions.get(d.request_id)
    assert req is not None and req.status is OC.CANCELLED
    assert not pol.decide(human(602.0)).proactive
    gate.shut = False
    assert pol.decide(human(603.0)).topic is Topic.CHECK_IN_ACTIVE  # not spoken for


def test_a_rejected_request_is_not_tried_again_while_the_gate_holds_it() -> None:
    gate = Gate()
    pol = BehaviourPolicy(config(check_in_after=600.0), proactive_gate=gate)
    pol.decide(human(0.0))
    d = pol.decide(human(600.0))
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.REJECTED, 600.0)
    gate.shut = True
    again = pol.decide(human(620.0))
    assert not again.proactive
    assert f"check-in: retry held, {HELD}" in again.suppressed
    gate.shut = False
    assert pol.decide(human(621.0)).request_id == d.request_id


# -- never for what the user asked for -------------------------------------------------------


def test_a_break_reminder_the_user_asked_for_is_never_asked_about() -> None:
    gate = Gate()
    cfg = config(session_reminder=True, session_limit=600.0, remind_later=120.0)
    pol = BehaviourPolicy(cfg, proactive_gate=gate)
    pol.decide(human(0.0))
    offer = pol.decide(human(600.0))
    assert offer.topic is Topic.BREAK_SESSION
    answer(pol, show(pol, offer, 600.0), Reply.REMIND_LATER, 605.0)
    gate.shut = True  # everything of her own is held from here
    gate.asked.clear()
    t = 606.0
    while not (d := pol.decide(human(t))).proactive:
        t += 1.0
    assert d.topic is Topic.BREAK_REMINDER and t == 725.0  # when it was asked for
    assert d.request_id is not None and pol.revalidate(d.request_id, t) is None  # and shown
    assert Topic.BREAK_REMINDER not in gate.topics()


def test_a_follow_up_the_user_asked_for_is_never_asked_about() -> None:
    gate = Gate(shut=True)
    pol = BehaviourPolicy(config(remind_later=300.0), proactive_gate=gate)
    pol.decide(human(0.0))
    talk = pol.start_conversation(10.0)
    assert talk is not None and talk.kind is DecisionKind.CONVERSATION
    assert talk.request_id is not None and pol.revalidate(talk.request_id, 10.0) is None
    answer(pol, show(pol, talk, 10.0), Reply.REMIND_IN_A_BIT, 15.0)
    t = 16.0
    while not (d := pol.decide(human(t))).proactive:
        t += 1.0
    assert d.topic is Topic.FOLLOW_UP and t == 315.0  # when it was asked for
    assert d.request_id is not None and pol.revalidate(d.request_id, t) is None
    assert gate.asked == []  # nothing here was hers to start


def test_a_click_is_answered_whatever_the_gate_says() -> None:
    def broken(topic: Topic, now: float) -> bool:
        raise RuntimeError(CANARY_ID)

    for gate in (Gate(shut=True), broken):
        pol = BehaviourPolicy(config(), proactive_gate=gate)
        pol.decide(human(0.0))
        talk = pol.start_conversation(5.0)
        assert talk is not None and talk.request_id is not None
        assert pol.revalidate(talk.request_id, 5.0) is None


# -- the real gate: "never", and preferences that are not loaded yet ---------------------------


def test_a_stated_never_for_one_topic_forbids_it_while_it_stands() -> None:
    def said(port: Port | None) -> set[Topic | None]:
        gate = None if port is None else RecallGate(port, launched_at=0.0).blocks
        s = Script(BehaviourPolicy(config(), proactive_gate=gate))
        return {topic for _, _, topic in s.run(0.0, 6 * HOUR)}

    assert Topic.COMPANION_PLAY in said(None)  # the control
    port = Port()
    port.stated = {PreferenceKey("topic", "frequency", topic="companion_play"): "never"}
    topics = said(port)
    assert Topic.COMPANION_PLAY not in topics
    assert {Topic.CURIOSITY_APP, Topic.COMPANION_CHAT, Topic.COMPANION_CHEER} <= topics


def test_a_stated_never_for_everything_keeps_her_quiet_until_it_is_taken_back() -> None:
    port = Port()
    port.stated = {PreferenceKey("global", "frequency"): "never"}
    cfg = config(check_in_after=600.0, session_reminder=True, session_limit=1200.0)
    pol = BehaviourPolicy(cfg, proactive_gate=RecallGate(port, launched_at=0.0).blocks)
    s = Script(pol)
    assert s.run(0.0, 3 * HOUR) == []
    assert pol.start_conversation(3 * HOUR) is not None  # a click is still answered
    port.stated = {}
    assert s.run(3 * HOUR + 600.0, 4 * HOUR) != []


def test_until_the_preferences_are_loaded_companion_topics_wait_however_long_it_takes() -> None:
    port = Port()
    port.loaded = False
    pol = BehaviourPolicy(config(), proactive_gate=RecallGate(port, launched_at=0.0).blocks)
    s = Script(pol)
    assert s.run(0.0, 6 * HOUR) == []  # no timeout, and never "no preferences"
    port.loaded = True
    assert s.tick(6 * HOUR).topic in COMPANION_TOPICS


def test_until_then_other_topics_wait_only_for_the_gate_s_short_cap() -> None:
    port = Port()
    port.loaded = False
    cfg = config(check_in_after=1.0)
    gate = RecallGate(port, launched_at=0.0, governed=COMPANION_GOVERNED)
    pol = BehaviourPolicy(cfg, proactive_gate=gate.blocks)
    s = Script(pol, curious=False)
    shown = s.run(0.0, 60.0)
    assert [topic for _, _, topic in shown] == [Topic.CHECK_IN_ACTIVE]
    assert shown[0][0] == RECALL_HOLD_S  # held for the cap, then let through


def test_a_never_loaded_after_the_wait_is_in_force_at_once() -> None:
    port = Port()
    port.loaded = False
    pol = BehaviourPolicy(config(), proactive_gate=RecallGate(port, launched_at=0.0).blocks)
    s = Script(pol)
    s.run(0.0, 600.0)
    port.stated = {PreferenceKey("global", "frequency"): "never"}
    port.loaded = True
    assert s.run(600.0, 2 * HOUR) == []


# -- a gate that fails -------------------------------------------------------------------------


def test_a_gate_that_fails_holds_and_logs_no_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    def broken(topic: Topic, now: float) -> bool:
        raise RuntimeError(f"no answer about {CANARY_ID}")

    pol = BehaviourPolicy(config(check_in_after=600.0), proactive_gate=broken)
    s = Script(pol)
    assert s.run(0.0, HOUR) == []  # not knowing is not "nothing stated"
    assert pol.gate_faults > 1
    assert caplog.text.count("The recall gate failed (RuntimeError): held") == 1
    assert "zzcanary" not in caplog.text.casefold()
    assert all(r.exc_info is None for r in caplog.records)


# -- with no gate, and with one that holds nothing, nothing changes ----------------------------


def day_at_the_desk(pol: BehaviourPolicy) -> Shown:
    """Four hours with the shipped settings for everything but the mode:
    the startup hold, check-ins, break offers and moments all take part."""
    s = Script(pol)
    shown: Shown = []
    for start in range(0, 4 * 3600, 600):
        t = float(start)
        s.extra = (
            moment(t, Moment.SETTLED_IN, episode=t),
            moment(t, Moment.LONG_STRETCH, episode=t, at_breakpoint=False, idle=6.0),
        )
        shown += s.run(t, t + 600.0)
    return shown


def test_with_no_gate_and_with_an_open_one_the_same_bubbles_come_at_the_same_times() -> None:
    cfg = PolicyConfig(mode=C)
    plain = day_at_the_desk(BehaviourPolicy(cfg))
    assert day_at_the_desk(BehaviourPolicy(cfg, proactive_gate=None)) == plain
    assert day_at_the_desk(BehaviourPolicy(cfg, proactive_gate=Gate())) == plain
    loaded = RecallGate(Port(), launched_at=0.0)
    assert day_at_the_desk(BehaviourPolicy(cfg, proactive_gate=loaded.blocks)) == plain
    off = RecallGate(NullMemory(), launched_at=0.0)
    assert day_at_the_desk(BehaviourPolicy(cfg, proactive_gate=off.blocks)) == plain
    kinds = {kind for _, kind, _ in plain}
    assert {DecisionKind.CHECK_IN, DecisionKind.SUGGEST_BREAK, DecisionKind.CONTEXT} <= kinds
    assert len(plain) >= 12  # a session with something in it


def test_a_gate_can_only_take_bubbles_away() -> None:
    cfg = PolicyConfig(mode=C)
    plain = day_at_the_desk(BehaviourPolicy(cfg))
    gated = day_at_the_desk(BehaviourPolicy(cfg, proactive_gate=Gate(COMPANION_TOPICS)))
    assert 0 < len(gated) <= len(plain)
    assert not {topic for _, _, topic in gated} & COMPANION_TOPICS


# -- the end of a hold ----------------------------------------------------------------------


def test_held_bubbles_do_not_come_out_in_a_burst_when_the_hold_ends() -> None:
    gate = Gate(shut=True)
    cfg = config(check_in_after=600.0, session_reminder=True, session_limit=1200.0)
    s = Script(BehaviourPolicy(cfg, proactive_gate=gate))
    s.extra = (moment(0.0, Moment.SETTLED_IN, episode=1.0),)
    assert s.run(0.0, HOUR) == []  # a check-in, a break offer and two moments are waiting
    gate.shut = False
    s.extra = (moment(HOUR, Moment.SETTLED_IN, episode=1.0),)
    shown = s.run(HOUR, 2 * HOUR)
    times = [t for t, _, _ in shown]
    gap = MODE_LIMITS[C].min_gap_seconds
    assert times[0] == HOUR and shown[0][1] is DecisionKind.SUGGEST_BREAK  # one, the first in rank
    assert all(later - earlier >= gap for earlier, later in pairwise(times))
    assert len(times) <= MODE_LIMITS[C].max_per_hour


def test_the_end_of_a_hold_is_not_taken_for_a_break_point() -> None:
    tiers = BREAKPOINT_TIERS[C]
    assert tiers is not None

    def first_said(hold: tuple[float, float] | None) -> float:
        """A moment on offer in the middle of typing from the start, its
        topic held by the gate from ``hold[0]`` to ``hold[1]``."""
        gate = Gate()
        s = Script(BehaviourPolicy(config(), proactive_gate=gate), curious=False)
        t, idle = 0.0, tiers.soft_idle
        while not s.shown:
            holding = hold is not None and hold[0] <= t < hold[1]
            gate.blocked = {Topic.MOMENT_SETTLED} if holding else set()
            typing = moment(t, Moment.SETTLED_IN, episode=1.0, at_breakpoint=False, idle=idle)
            s.extra = (typing,)
            s.tick(t)
            t += 1.0
        return s.shown[0][0]

    assert first_said(None) == tiers.soft_after  # the control: she waits for a softer one
    # Held from the start: the wait begins when the hold ends.
    assert first_said((0.0, 1000.0)) == 1000.0 + tiers.soft_after
    # Held after she had begun to wait: that wait does not count either.
    assert first_said((tiers.soft_after / 2, 1000.0)) == 1000.0 + tiers.soft_after


# == Apps are told apart ignoring case =======================================================


def test_a_browser_and_its_web_app_are_one_app_to_the_policy() -> None:
    safari = AppIdentity("com.apple.Safari", "Safari", AppCategory.BROWSER)
    web_app = AppIdentity("com.apple.safari", "Safari", AppCategory.BROWSER)

    def clicked_after(second: AppIdentity) -> Topic | None:
        pol = BehaviourPolicy(config())
        pol.set_context(0.0, (), safari)
        pol.decide(human(0.0))
        pol.set_context(1.0, (), second)
        pol.decide(human(1.0))
        talk = pol.start_conversation(2.0)
        assert talk is not None
        return talk.topic

    assert clicked_after(EDITOR) is Topic.CHAT_SWITCHED  # the control: a real switch
    assert clicked_after(web_app) is not Topic.CHAT_SWITCHED


# == Nothing here names an app in the log ====================================================


def test_no_app_identity_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    port = Port()
    anchor = WallAnchor()
    sitting = SittingRecorder(port, anchor, utc_offset_min=lambda: 0)
    stints = StintRecorder(
        port, anchor, utc_offset_min=lambda: 0, apps_on=lambda: True, sitting=sitting.open_sitting
    )
    gate = RecallGate(port, launched_at=1000.0)
    d = Desk(port=port, sitting=sitting, gate=gate, sink=stints, policy_config=check_in_soon())
    d.sc.set_awareness(ON)
    d.sc.set_memory_choices(activity=True, apps=True)
    d.switch(CANARY)
    d.use(90)
    d.switch(EDITOR)
    d.sc.set_awareness(CANARY_PRIVATE)
    d.switch(CANARY)
    d.use(5)
    port.broken = True
    d.use(5)
    d.bus.publish(PausedChanged(True))
    d.bus.publish(PausedChanged(False))
    d.sleep(600.0)
    d.sc.suspend_awareness("pause_hour", True)
    d.sc.clear_awareness()
    d.sc.stop()
    assert d.topics() == [Topic.CHECK_IN_ACTIVE]  # something was said and logged
    assert any(isinstance(e, StintFinished) for e in port.submitted)  # and something recorded
    text = caplog.text.casefold()
    assert "zzcanary" not in text and CANARY_ID not in text
    assert "com.example" not in text and "editor" not in text
