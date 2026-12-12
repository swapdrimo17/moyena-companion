"""Release fixes for the camera.

A. Proactive offers are held while reliable camera observations confirm that
   the user has left; without a camera opinion the activity-based rules apply
   unchanged.
B. Everything camera-derived is forgotten in the same event that ends the
   camera (off, failed, isolation lost); computer-activity information stays.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import FeedbackRecord, Reply
from moyena.interpretation.presence import Presence
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState, ObservationStatus
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.engine import HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.state.simulation import Generator, Kind, Phase, drive
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock, Recorder
from tests.test_interactions import T0, break_request, fatigue, greet_request, human, rid, status

OC = InteractionOutcome
AWAY = "user away (camera)"


class Sink:
    def __init__(self) -> None:
        self.records: list[FeedbackRecord] = []

    def record(self, feedback: FeedbackRecord) -> None:
        self.records.append(feedback)


def check_in(pol: BehaviourPolicy, at: float = T0 + 60.0) -> BehaviourDecision:
    """A check-in after a minute of activity (``check_in_after=60``)."""
    pol.decide(human(T0))
    d = pol.decide(human(at))
    assert d.kind is DecisionKind.CHECK_IN and d.request_id is not None
    return d


def checking_policy(sink: Sink | None = None) -> BehaviourPolicy:
    return BehaviourPolicy(PolicyConfig(check_in_after=60.0), feedback=sink)


# -- A. the policy while the camera sees nobody ------------------------------------


def test_nothing_proactive_starts_while_the_camera_confirms_absence() -> None:
    pol = checking_policy()
    pol.decide(human(T0))
    pol.set_camera_away(True)
    for t in range(60, 120, 10):
        d = pol.decide(human(T0 + t))
        assert (d.kind, d.reason) == (DecisionKind.STAY_QUIET, AWAY)
    assert pol.interactions.snapshot().open == ()
    # The user is back: normal behaviour resumes, one offer, no burst.
    pol.set_camera_away(False)
    decisions = [pol.decide(human(T0 + 120 + t)) for t in range(0, 60, 10)]
    assert [d.kind for d in decisions if d.proactive] == [DecisionKind.CHECK_IN]


def test_a_greeting_and_a_break_offer_are_held_too() -> None:
    pol = BehaviourPolicy()
    pol.decide(human(T0, "absent", T0, "idle"))
    pol.set_camera_away(True)
    d = pol.decide(human(T0 + 200, "present", T0 + 200))
    assert d.kind is not DecisionKind.GREET and "greet: user away (camera)" in d.suppressed
    pol = BehaviourPolicy()
    pol.set_camera_away(True)
    d = pol.decide(fatigue(T0 + 100))
    assert (d.kind, d.reason) == (DecisionKind.STAY_QUIET, AWAY)


def test_an_offer_on_screen_is_withdrawn_not_answered_and_not_dismissed() -> None:
    sink = Sink()
    pol = checking_policy(sink)
    d = check_in(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    assert pol.withdrawals(d.timestamp) == []  # nothing while the camera has no opinion
    pol.set_camera_away(True)
    assert pol.withdrawals(d.timestamp + 1) == [(rid(d), AWAY)]
    assert status(pol, rid(d)) is OC.CANCELLED
    assert pol.withdrawals(d.timestamp + 2) == []  # once
    # The character's own report that follows is ignored, and so is a late click.
    assert not pol.acknowledge(rid(d), OC.CANCELLED, d.timestamp + 1)
    assert not pol.acknowledge(rid(d), OC.DISMISSED, d.timestamp + 1)
    assert not pol.accepts(rid(d), Reply.SKIP)
    assert not pol.feedback(rid(d), Reply.SKIP, d.timestamp + 1)
    assert sink.records == []
    assert "dismissed" not in pol.cooldowns(d.timestamp + 1)


def test_a_break_offer_on_screen_is_withdrawn_without_a_snooze() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    pol.set_camera_away(True)
    assert pol.withdrawals(d.timestamp + 1) == [(rid(d), AWAY)]
    assert "dismissed" not in pol.cooldowns(d.timestamp + 1)


def test_a_greeting_on_screen_is_left_alone() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    pol.set_camera_away(True)
    assert pol.withdrawals(d.timestamp + 1) == []
    assert status(pol, rid(d)) is OC.DISPLAYED


def test_a_pending_request_is_revalidated_away_and_never_held_over() -> None:
    pol = checking_policy()
    d = check_in(pol)
    pol.set_camera_away(True)
    assert pol.revalidate(rid(d), d.timestamp) == AWAY
    assert status(pol, rid(d)) is OC.CANCELLED

    pol = checking_policy()
    d = check_in(pol)
    pol.acknowledge(rid(d), OC.REJECTED, d.timestamp, "busy")
    pol.set_camera_away(True)
    pol.decide(human(d.timestamp + 20))
    assert status(pol, rid(d)) is OC.CANCELLED  # no retry waits for the return
    pol.set_camera_away(False)
    later = [pol.decide(human(d.timestamp + 20 + t)) for t in range(10, 120, 10)]
    assert not any(x.proactive for x in later)  # that episode was spoken for


# -- A. what counts as a reliable camera opinion ------------------------------------


def camera_engine() -> HumanStateEngine:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    eng.on_camera_state(CameraState.ACTIVE)
    eng.on_camera_presence(Presence.ABSENT)
    return eng


def away_after_tick(eng: HumanStateEngine, idle: float | None = 10.0) -> bool:
    eng.on_activity(ActivitySample(T0, idle, False))
    eng.tick(T0)
    return eng.policy._camera_away


def test_confirmed_absence_with_no_recent_input_holds_the_policy() -> None:
    eng = camera_engine()
    eng.on_camera_absence(True)
    assert away_after_tick(eng)
    eng.on_camera_absence(False)  # a face again: lifted at once, before any tick
    assert not eng.policy._camera_away


@pytest.mark.parametrize(
    "case", ["not confirmed", "recent input", "obstructed", "presence unknown", "camera ended"]
)
def test_anything_short_of_a_reliable_absence_is_no_camera_opinion(case: str) -> None:
    eng = camera_engine()
    eng.on_camera_absence(case != "not confirmed")
    idle = 1.0 if case == "recent input" else 10.0  # input outranks the camera
    if case == "obstructed":
        eng.on_observation(PerceptionObservation(ObservationStatus.CAMERA_OBSTRUCTED, T0))
    if case == "presence unknown":
        eng.on_camera_presence(Presence.UNKNOWN)
    if case == "camera ended":
        eng.on_camera_state(CameraState.ISOLATION_UNAVAILABLE)
        eng.on_camera_absence(True)  # even a late, stale confirmation
    assert not away_after_tick(eng, idle)


@pytest.mark.parametrize("state", [CameraState.RECONNECTING, CameraState.STARTING])
def test_any_camera_state_change_lifts_the_hold_at_once(state: CameraState) -> None:
    eng = camera_engine()
    eng.on_camera_absence(True)
    assert away_after_tick(eng)
    eng.on_camera_state(state)
    assert not eng.policy._camera_away


def _check_ins(camera: bool) -> list[tuple[float, str]]:
    """A check-in falls due a few seconds after the user leaves."""
    eng = HumanStateEngine(
        policy=BehaviourPolicy(PolicyConfig(check_in_after=200.0)),
        activity_available=True,
        lock_available=True,
    )
    phases = [
        Phase(Kind.WORK, 190, camera=camera),
        Phase(Kind.AWAY, 60, camera=camera),
        Phase(Kind.WORK, 60, camera=camera),
    ]
    run = drive(eng, Generator(phases))
    start = run.truth[0].t
    return [
        (o.state.timestamp - start, o.decision.reason)
        for o in run.outputs
        if o.decision.kind is DecisionKind.CHECK_IN
    ]


def test_with_the_camera_a_check_in_waits_for_the_users_return() -> None:
    offers = _check_ins(camera=True)
    assert len(offers) == 1 and offers[0][0] >= 249.5  # on the return, once


def test_with_the_camera_off_the_activity_rules_are_unchanged() -> None:
    offers = _check_ins(camera=False)
    assert len(offers) == 1 and 190 <= offers[0][0] < 250  # idle input does not hold it


# -- the state controller and the app ------------------------------------------------


class Activity:
    idle_available = True
    lock_available = True

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.idle = 0.0

    def sample(self) -> ActivitySample:
        return ActivitySample(self.clock(), self.idle, False)


class Controller:
    def __init__(self, config: PolicyConfig | None = None) -> None:
        create_qt_app([])
        self.bus = EventBus()
        self.clock = FakeClock(T0)
        self.activity = Activity(self.clock)
        self.absent = False
        self.state = StateController(
            self.bus,
            activity_source=self.activity,
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=self.clock),
            policy_config=config,
            clock=self.clock,
            absence_confirmed=lambda: self.absent,
        )
        self.events = Recorder(self.bus, OfferWithdrawn, HumanStateUpdated)
        self.policy = self.state.engine.policy

    def tick(self, seconds: float = 1.0) -> None:
        self.clock.advance(seconds)
        self.state.tick()

    def camera(self, old: CameraState, new: CameraState) -> None:
        self.bus.publish(CameraStateChanged(old, new))

    def observe(self, status: ObservationStatus) -> None:
        self.bus.publish(PerceptionObservation(status, self.clock()))

    def withdrawn(self) -> list[tuple[int, str]]:
        return [
            (e.request_id, e.reason) for e in self.events.events if isinstance(e, OfferWithdrawn)
        ]


def test_the_controller_withdraws_an_offer_when_the_camera_sees_nobody() -> None:
    c = Controller(PolicyConfig(check_in_after=30.0))
    c.camera(CameraState.DISABLED, CameraState.ACTIVE)
    c.bus.publish(PerceptionObservation(ObservationStatus.NO_FACE, c.clock()))
    c.state.engine.on_camera_presence(Presence.ABSENT)
    decided = Recorder(c.bus, BehaviourDecided)
    while not decided.events:
        c.tick(5.0)
    d = decided.events[0]
    assert isinstance(d, BehaviourDecided) and d.request_id is not None
    c.policy.acknowledge(d.request_id, OC.DISPLAYED, c.clock())
    c.activity.idle = 10.0  # the user has left the keyboard
    c.absent = True
    c.observe(ObservationStatus.NO_FACE)
    assert c.withdrawn() == []  # takes effect on the tick, where recent input is known
    c.tick()
    assert c.withdrawn() == [(d.request_id, AWAY)]
    assert c.state.last is not None and c.state.last.decision.reason == AWAY
    c.absent = False
    c.observe(ObservationStatus.POOR_TRACKING)  # a face: the hold ends with this observation
    assert not c.policy._camera_away


# -- the app: the bubble goes with the withdrawn offer --------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    a.lifecycle.start()
    a.overlay.place(None)
    a.overlay.show()
    try:
        yield a
    finally:
        a.lifecycle.stop()


def show_offer(app: MoyenaApp, topic: Topic, episode: str) -> int:
    policy = app.state.engine.policy
    now = time.monotonic()
    kind = (
        InteractionKind.CHECK_IN
        if topic is Topic.CHECK_IN_ACTIVE
        else InteractionKind.SUGGEST_BREAK
    )
    req = policy.interactions.issue(kind, "test", (episode, now), now, 60.0, topic=topic.value)
    policy._last_state = None  # revalidation then checks the switches only
    decision = BehaviourDecision(
        DecisionKind(kind.value), "test", now, request_id=req.id, attempt=1, topic=topic
    )
    app.bus.publish(BehaviourDecided(decision))
    assert app.speech.spoken is not None and app.speech.spoken.request_id == req.id
    assert app.model.state in (CharacterState.CHECKING_IN, CharacterState.SUGGESTING_BREAK)
    return req.id


def test_the_app_takes_down_an_offer_when_the_camera_sees_nobody(app: MoyenaApp) -> None:
    policy = app.state.engine.policy
    request_id = show_offer(app, Topic.CHECK_IN_ACTIVE, "check_in")
    policy.set_camera_away(True)
    app.state._withdraw()
    assert app.model.state is not CharacterState.CHECKING_IN
    assert app.speech.spoken is None
    req = policy.interactions.get(request_id)
    assert req is not None and req.status is OC.CANCELLED and req.detail == AWAY
    assert "dismissed" not in policy.cooldowns(time.monotonic())
