"""Release fixes for the camera.

A. Proactive offers are held while reliable camera observations confirm that
   the user has left; without a camera opinion the activity-based rules apply
   unchanged. An offer on screen is taken down only after a sustained absence
   (``camera_withdraw_after``), never for a look away, and nothing a camera
   hold ends counts as offered: it comes back, one bubble at a time.
B. Everything camera-derived is forgotten in the same event that ends the
   camera (off, failed, isolation lost), the presence verdict included;
   computer-activity information stays.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import MODE_LIMITS, InteractionMode
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import FeedbackRecord, Reply
from moyena.interpretation.presence import Presence
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState, ObservationStatus
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.engine import EngineOutput, HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.state.simulation import Generator, Kind, Phase, drive
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock, Recorder, per_kind_rules
from tests.test_interactions import T0, break_request, fatigue, greet_request, human, rid, status
from tests.test_log_privacy import MEASUREMENT

OC = InteractionOutcome
AWAY = "user away (camera)"
HOLD = PolicyConfig().camera_withdraw_after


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
    pol.set_camera_away(T0)
    for t in range(60, 120, 10):
        d = pol.decide(human(T0 + t))
        assert (d.kind, d.reason) == (DecisionKind.STAY_QUIET, AWAY)
    assert pol.interactions.snapshot().open == ()
    # The user is back: normal behaviour resumes, one offer, no burst.
    pol.set_camera_away(None)
    decisions = [pol.decide(human(T0 + 120 + t)) for t in range(0, 60, 10)]
    assert [d.kind for d in decisions if d.proactive] == [DecisionKind.CHECK_IN]


def test_a_greeting_and_a_break_offer_are_held_too() -> None:
    pol = BehaviourPolicy()
    pol.decide(human(T0, "absent", T0, "idle"))
    pol.set_camera_away(T0)
    d = pol.decide(human(T0 + 200, "present", T0 + 200))
    assert d.kind is not DecisionKind.GREET and "greet: user away (camera)" in d.suppressed
    pol = BehaviourPolicy()
    pol.set_camera_away(T0)
    d = pol.decide(fatigue(T0 + 100))
    assert (d.kind, d.reason) == (DecisionKind.STAY_QUIET, AWAY)


def test_an_offer_on_screen_is_withdrawn_not_answered_and_not_dismissed() -> None:
    sink = Sink()
    pol = checking_policy(sink)
    d = check_in(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    assert pol.withdrawals(d.timestamp) == []  # nothing while the camera has no opinion
    pol.set_camera_away(d.timestamp)
    assert pol.withdrawals(d.timestamp + HOLD - 1) == []  # not for a short absence
    assert pol.withdrawals(d.timestamp + HOLD) == [(rid(d), AWAY)]
    assert status(pol, rid(d)) is OC.CANCELLED
    assert pol.withdrawals(d.timestamp + HOLD + 1) == []  # once
    # The character's own report that follows is ignored, and so is a late click.
    later = d.timestamp + HOLD + 1
    assert not pol.acknowledge(rid(d), OC.CANCELLED, later)
    assert not pol.acknowledge(rid(d), OC.DISMISSED, later)
    assert not pol.accepts(rid(d), Reply.SKIP)
    assert not pol.feedback(rid(d), Reply.SKIP, later)
    assert sink.records == []
    assert "dismissed" not in pol.cooldowns(later)


def test_a_break_offer_on_screen_is_withdrawn_without_a_snooze() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    pol.set_camera_away(d.timestamp)
    assert pol.withdrawals(d.timestamp + HOLD) == [(rid(d), AWAY)]
    assert "dismissed" not in pol.cooldowns(d.timestamp + HOLD)


def test_a_greeting_on_screen_is_left_alone() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    pol.set_camera_away(d.timestamp)
    assert pol.withdrawals(d.timestamp + 10 * HOLD) == []
    assert status(pol, rid(d)) is OC.DISPLAYED


def test_the_hold_takes_the_time_the_absence_began() -> None:
    with pytest.raises(TypeError):
        BehaviourPolicy().set_camera_away(True)


@pytest.mark.parametrize("kind", ["check-in", "break"])
def test_a_look_away_leaves_an_offer_on_screen(kind: str) -> None:
    """B1: eight seconds out of view is not leaving."""
    pol = checking_policy() if kind == "check-in" else BehaviourPolicy()
    d = check_in(pol) if kind == "check-in" else break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    pol.set_camera_away(d.timestamp + 1)
    for t in range(1, 9):
        assert pol.withdrawals(d.timestamp + t) == []
    pol.set_camera_away(None)  # a face again
    assert pol.withdrawals(d.timestamp + 60) == []
    assert status(pol, rid(d)) is OC.DISPLAYED


@pytest.mark.parametrize("kind", ["check-in", "break"])
def test_a_withdrawn_offer_is_not_spent_and_comes_back(kind: str) -> None:
    """B1: taken down by the camera, not answered by the user: the episode is
    not offered, no cooldown runs, and the same offer comes back once. Since
    Milestone 1 the mode's gate keeps its count (a withdrawal never gives it
    back), so it comes back as soon as the mode's gap allows."""
    check = kind == "check-in"
    pol = checking_policy() if check else BehaviourPolicy(PolicyConfig(frequency="off"))
    d = check_in(pol) if check else break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    away = d.timestamp + 1
    pol.set_camera_away(away)
    assert pol.withdrawals(away + HOLD) == [(rid(d), AWAY)]
    now = away + 2 * HOLD
    assert pol.offered_episodes() == {}
    assert set(pol.cooldowns(now)) <= {"bubble_gap", "interaction_limit"}
    pol.set_camera_away(None)  # back
    state = human if check else fatigue
    back = [pol.decide(state(now + t)) for t in range(0, 1800, 10)]  # before the hour
    offers = [x for x in back if x.proactive]
    assert [x.kind for x in offers] == [d.kind] and offers[0].topic == d.topic
    due = max(now, d.timestamp + MODE_LIMITS[pol.mode].min_gap_seconds)
    assert due <= offers[0].timestamp < due + 10  # the gate, not a cooldown
    assert pol.offered_episodes() != {}  # this time it is spoken for


def test_a_withdrawn_reminder_is_due_again() -> None:
    pol = BehaviourPolicy(PolicyConfig(remind_later=60.0))
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, d.timestamp)
    assert pol.feedback(rid(d), Reply.REMIND_LATER, d.timestamp + 1)
    pol.acknowledge(rid(d), OC.ANSWERED, d.timestamp + 1)
    r = pol.decide(fatigue(d.timestamp + 61))
    assert r.topic is Topic.BREAK_REMINDER
    pol.acknowledge(rid(r), OC.DISPLAYED, r.timestamp)
    pol.set_camera_away(r.timestamp)
    assert pol.withdrawals(r.timestamp + HOLD) == [(rid(r), AWAY)]
    pol.set_camera_away(None)
    again = pol.decide(fatigue(r.timestamp + HOLD + 10))
    assert again.topic is Topic.BREAK_REMINDER and again.request_id != r.request_id


def test_a_pending_request_is_revalidated_away_and_offered_on_the_return() -> None:
    """B2: a request the camera cancels before it is shown is not spent."""
    pol = checking_policy()
    d = check_in(pol)
    pol.set_camera_away(d.timestamp)
    assert pol.revalidate(rid(d), d.timestamp) == AWAY
    assert status(pol, rid(d)) is OC.CANCELLED
    pol.set_camera_away(None)
    again = pol.decide(human(d.timestamp + 8))
    assert again.kind is DecisionKind.CHECK_IN and again.request_id != d.request_id

    pol = checking_policy()
    d = check_in(pol)
    pol.acknowledge(rid(d), OC.REJECTED, d.timestamp, "busy")
    pol.set_camera_away(d.timestamp + 1)
    pol.decide(human(d.timestamp + 4))
    assert status(pol, rid(d)) is OC.CANCELLED  # no retry waits for the return
    pol.set_camera_away(None)
    later = [pol.decide(human(d.timestamp + 9 + t)) for t in range(0, 1800, 10)]
    assert [x.kind for x in later if x.proactive] == [DecisionKind.CHECK_IN]  # once


def test_a_pending_break_offer_is_offered_on_the_return() -> None:
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, d.timestamp, "busy")
    pol.set_camera_away(d.timestamp + 1)
    assert pol.decide(fatigue(d.timestamp + 4)).reason == AWAY
    assert status(pol, rid(d)) is OC.CANCELLED
    pol.set_camera_away(None)
    later = [pol.decide(fatigue(d.timestamp + 9 + t)) for t in range(0, 3600, 10)]
    offers = [x for x in later if x.proactive]
    assert [x.topic for x in offers] == [Topic.BREAK_FATIGUE]
    assert offers[0].timestamp == d.timestamp + 9


def test_a_pending_greeting_is_offered_on_the_return() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.set_camera_away(d.timestamp + 1)
    pol.decide(human(d.timestamp + 4, "present", d.timestamp))
    assert status(pol, rid(d)) is OC.CANCELLED
    pol.set_camera_away(None)
    later = [pol.decide(human(d.timestamp + 9 + t, "present", d.timestamp)) for t in range(60)]
    assert [x.kind for x in later if x.proactive] == [DecisionKind.GREET]


def test_on_the_return_a_check_in_comes_before_a_greeting() -> None:
    """One bubble on a return, the higher one: break offer, check-in, greeting."""
    pol = BehaviourPolicy(PolicyConfig(check_in_after=60.0, min_absence=30.0))
    pol.decide(human(T0))
    pol.decide(human(T0 + 30, "absent", T0 + 30, "idle"))
    back = T0 + 100
    decisions = [pol.decide(human(back + t, "present", back)) for t in range(0, 1200, 10)]
    offers = [x for x in decisions if x.proactive]
    assert [x.kind for x in offers] == [DecisionKind.CHECK_IN]
    assert "greet: a check-in comes first" in decisions[0].suppressed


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


# -- A. end to end: the real presence logic, the policy and a character ---------------


class Acted(HumanStateEngine):
    """An engine followed, after every tick, by the character's part as the
    app plays it: withdrawals first, then a proactive decision is revalidated
    and shown (or rejected while busy); an offer left alone closes after
    ``on_screen`` seconds."""

    def __init__(self, config: PolicyConfig, busy_until: float = 0.0) -> None:
        super().__init__(
            policy=BehaviourPolicy(config), activity_available=True, lock_available=True
        )
        self.busy_until = busy_until
        self.on_screen: dict[int, float] = {}
        self.shown: list[tuple[float, Topic | None]] = []
        self.withdrawn: list[float] = []
        self.away: list[float] = []  # ticks on which the camera hold was on

    def tick(self, now: float) -> EngineOutput:
        out = super().tick(now)
        pol = self.policy
        if pol._camera_away:
            self.away.append(now)
        for request_id, _why in pol.withdrawals(now):
            self.withdrawn.append(now)
            self.on_screen.pop(request_id, None)
        for request_id, shown in list(self.on_screen.items()):
            if now - shown >= 40.0:
                pol.acknowledge(request_id, OC.COMPLETED, now)
                del self.on_screen[request_id]
        d = out.decision
        if d.proactive and d.request_id is not None:
            if now < self.busy_until or self.on_screen:
                pol.acknowledge(d.request_id, OC.REJECTED, now, "busy")
            elif pol.revalidate(d.request_id, now) is None:
                pol.acknowledge(d.request_id, OC.ACCEPTED, now)
                pol.acknowledge(d.request_id, OC.DISPLAYED, now)
                self.on_screen[d.request_id] = now
                self.shown.append((now, d.topic))
        return out


START = 1000.0
# Built at import, so the per-kind settings are given here (``per_kind_rules``).
BREAK_ONLY = PolicyConfig(
    session_limit=120.0, frequency="off", mode=InteractionMode.COMPANION, startup_hold=False
)


def test_a_look_away_leaves_the_break_offer_up_and_it_is_not_lost() -> None:
    """B1 as reviewed: the offer goes up, the user turns away for eight seconds.
    The hold engages, yet the offer stays up until its own timeout."""
    eng = Acted(BREAK_ONLY)
    drive(eng, Generator([Phase(Kind.WORK, 125), Phase(Kind.AWAY, 8), Phase(Kind.WORK, 3600)]))
    assert eng.away, "the camera hold engaged during the look away"
    assert eng.withdrawn == []
    assert [topic for _t, topic in eng.shown] == [Topic.BREAK_SESSION]


def test_a_break_offer_withdrawn_for_a_real_absence_is_offered_again_on_the_return() -> None:
    eng = Acted(BREAK_ONLY)
    drive(eng, Generator([Phase(Kind.WORK, 125), Phase(Kind.AWAY, 100), Phase(Kind.WORK, 600)]))
    assert len(eng.withdrawn) == 1
    back = START + 225
    assert [topic for _t, topic in eng.shown] == [Topic.BREAK_SESSION] * 2
    # On the return, once; the first showing still counts in the mode's gate
    # (Milestone 1: a withdrawal never gives the count back).
    due = max(back, eng.shown[0][0] + MODE_LIMITS[InteractionMode.COMPANION].min_gap_seconds)
    assert due <= eng.shown[1][0] < due + 5


def test_a_look_away_does_not_lose_an_offer_waiting_to_be_shown() -> None:
    """B2: the character is busy when the offer comes; the user turns away
    for eight seconds. The offer is shown once they are back."""
    eng = Acted(BREAK_ONLY, busy_until=START + 128)
    drive(eng, Generator([Phase(Kind.WORK, 125), Phase(Kind.AWAY, 8), Phase(Kind.WORK, 3600)]))
    assert eng.away and eng.withdrawn == []
    assert [topic for _t, topic in eng.shown] == [Topic.BREAK_SESSION]
    assert eng.shown[0][0] < START + 140  # as soon as the user is back


def test_one_bubble_on_the_return_the_check_in_before_the_greeting() -> None:
    """A check-in on screen is withdrawn for a real absence long enough to be
    greeted. On the return only the check-in comes, then nothing for a while."""
    eng = Acted(PolicyConfig(check_in_after=120.0, min_absence=30.0))
    drive(eng, Generator([Phase(Kind.WORK, 125), Phase(Kind.AWAY, 100), Phase(Kind.WORK, 900)]))
    assert len(eng.withdrawn) == 1
    assert [topic for _t, topic in eng.shown] == [Topic.CHECK_IN_ACTIVE] * 2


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
    assert c.policy._camera_away  # nothing new starts from here
    assert c.state.last is not None and c.state.last.decision.reason == AWAY
    for _ in range(int(HOLD) - 1):  # but the offer on screen stays a while
        c.tick()
        assert c.withdrawn() == []
    c.tick()
    assert c.withdrawn() == [(d.request_id, AWAY)]
    c.absent = False
    c.observe(ObservationStatus.POOR_TRACKING)  # a face: the hold ends with this observation
    assert not c.policy._camera_away


def test_input_or_a_face_starts_the_withdrawal_wait_over() -> None:
    c = Controller(PolicyConfig(check_in_after=30.0))
    c.camera(CameraState.DISABLED, CameraState.ACTIVE)
    c.state.engine.on_camera_presence(Presence.ABSENT)
    decided = Recorder(c.bus, BehaviourDecided)
    while not decided.events:
        c.tick(5.0)
    d = decided.events[0]
    assert isinstance(d, BehaviourDecided) and d.request_id is not None
    c.policy.acknowledge(d.request_id, OC.DISPLAYED, c.clock())
    c.activity.idle, c.absent = 10.0, True
    for _ in range(int(HOLD) - 5):
        c.tick()
    c.activity.idle = 0.0  # a key press
    c.tick()
    c.activity.idle = 10.0
    for _ in range(int(HOLD) - 5):
        c.tick()
    c.absent = False  # a glance back at the screen
    c.observe(ObservationStatus.POOR_TRACKING)
    c.absent = True
    for _ in range(int(HOLD) - 1):
        c.tick()
    assert c.withdrawn() == []
    assert status(c.policy, d.request_id) is OC.DISPLAYED


@pytest.fixture
def fatigued() -> Iterator[Controller]:
    """A controller whose engine has a fatigue break offer on screen."""
    c = Controller(PolicyConfig(break_request_ttl=3600.0))
    eng = c.state.engine
    run = drive(eng, Generator([Phase(Kind.WORK, 900), Phase(Kind.FATIGUE, 900)]))
    offer = next(o.decision for o in run.outputs if o.decision.topic is Topic.BREAK_FATIGUE)
    assert offer.request_id is not None
    c.clock.now = run.outputs[-1].state.timestamp
    c.policy.acknowledge(offer.request_id, OC.DISPLAYED, c.clock())
    c.offer = offer.request_id  # type: ignore[attr-defined]
    c.state.last = run.outputs[-1]
    c.session = eng.policy._session_start  # type: ignore[attr-defined]
    assert MEASUREMENT.search(c.state.last.decision.detail or "fatigue 3 ms")
    yield c
    c.state.stop()


@pytest.mark.parametrize(
    "ending",
    [CameraState.DISABLED, CameraState.STOPPING, CameraState.ISOLATION_UNAVAILABLE],
)
def test_the_camera_ending_forgets_everything_at_once_but_keeps_activity(
    fatigued: Controller, ending: CameraState
) -> None:
    c, eng, pol = fatigued, fatigued.state.engine, fatigued.policy
    now = c.clock()
    before = c.state.last
    assert before is not None and before.state.fatigue.state == "elevated"
    activity = before.evidence.windows[300].activity_coverage
    session, computer = eng.policy.session_seconds(now), eng.computer.state
    published = len(c.events.events)

    c.camera(CameraState.ACTIVE, ending)  # no tick in between

    # The fatigue offer on screen lost its basis.
    offer: int = c.offer  # type: ignore[attr-defined]
    assert c.withdrawn() == [(offer, "camera off")]
    assert status(pol, offer) is OC.CANCELLED
    assert "dismissed" not in pol.cooldowns(now)
    # Every holder of camera data, in this same event.
    after = c.state.last
    assert after is not None and after is not before
    assert c.events.events[published:][0] == HumanStateUpdated(after)
    assert after.state.fatigue.state == "insufficient" and after.state.fatigue.evidence == ()
    assert after.decision.detail == ""
    assert after.transition_details == after.transitions
    w = after.evidence.windows[300]
    assert (w.blinks, w.eye_known_seconds, w.camera_coverage, w.mean_pitch) == (0, 0.0, 0.0, None)
    assert after.baseline.open_ear_samples == 0 and after.baseline.status.value != "ready"
    assert eng.fatigue.state.value == "insufficient"
    assert eng._previous is not None and eng._previous.fatigue.evidence == ()
    assert pol._last_state is eng._previous
    assert "fatigue" not in pol.offered_episodes()
    for text in (*after.transition_details, after.decision.detail, *after.state.presence.evidence):
        assert not MEASUREMENT.search(text)
    # Computer activity stays as it was.
    assert w.activity_coverage == activity
    assert eng.policy.session_seconds(now) == session
    assert eng.policy._session_start == c.session  # type: ignore[attr-defined]
    assert eng.computer.state == computer
    # The next tick logs the change in categories only.
    c.tick()
    assert c.state.last is not None
    assert "fatigue: elevated -> insufficient (camera off)" in c.state.last.transitions


def test_a_short_glitch_is_not_the_camera_ending(fatigued: Controller) -> None:
    c = fatigued
    before = c.state.last
    c.camera(CameraState.ACTIVE, CameraState.RECONNECTING)
    assert c.withdrawn() == [] and c.state.last is before
    assert c.state.engine.baseline.snapshot(c.clock()).open_ear_samples > 0


def test_a_camera_absence_is_forgotten_when_the_camera_ends() -> None:
    """No greeting for a return the camera can no longer vouch for, and
    presence goes back to the activity rules at once."""
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 120), Phase(Kind.AWAY, 120)])).outputs
    assert out[-1].state.presence.state == "absent" and eng.policy._absent_since is not None
    eng.on_camera_state(CameraState.ISOLATION_UNAVAILABLE, out[-1].state.timestamp)
    assert eng.presence.state.value == "unknown"
    assert eng.policy._absent_since is None
    rest = drive(
        eng, Generator([Phase(Kind.WORK, 60, camera=False)], start=out[-1].state.timestamp)
    ).outputs
    assert not any(o.decision.kind is DecisionKind.GREET for o in rest)
    assert "presence: absent -> unknown (camera off)" in rest[0].transitions


@pytest.mark.parametrize("ending", [CameraState.DISABLED, CameraState.ISOLATION_UNAVAILABLE])
def test_a_camera_seen_presence_ends_with_the_camera(ending: CameraState) -> None:
    """R6: reading, face in view, no input for a while. The face was all that
    kept presence PRESENT, so it goes at once, as input alone would say."""
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 60), Phase(Kind.READING, 40)])).outputs
    last = out[-1]
    assert last.state.presence.state == "present"
    assert last.state.presence.evidence == ("face in view",)
    now = last.state.timestamp
    activity, computer = eng.activity.state, eng.computer.state
    session = eng.policy.session_seconds(now)
    eng.on_camera_state(ending, now)
    assert eng.presence.state.value == "unknown"
    p = eng._previous.presence if eng._previous is not None else None
    assert p is not None and p.state == "unknown" and p.evidence == ()
    assert p.transition_reason == p.transition_detail == "present -> unknown (camera off)"
    assert eng.policy._last_state is eng._previous
    assert (eng.activity.state, eng.computer.state) == (activity, computer)
    assert eng.policy.session_seconds(now) == session
    nxt = eng.tick(now + 1)
    assert nxt.state.presence.state == "unknown"
    assert "presence: present -> unknown (camera off)" in nxt.transitions
    for text in (*nxt.transitions, *nxt.transition_details, *nxt.state.presence.evidence):
        assert "face" not in text


def test_presence_from_input_outlives_the_camera_without_its_face() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 60)])).outputs
    now = out[-1].state.timestamp
    eng.on_activity(ActivitySample(now, 1.0, False))  # typing right now
    eng.on_camera_state(CameraState.DISABLED, now)
    assert eng._previous is not None
    p = eng._previous.presence
    assert p.state == "present" and p.since == out[-1].state.presence.since
    assert p.transition_reason == "present (camera off)" and p.evidence == ()
    nxt = eng.tick(now + 1)
    assert nxt.state.presence.state == "present"
    assert not any(t.startswith("presence:") for t in nxt.transitions)


@pytest.mark.parametrize("ending", [CameraState.DISABLED, CameraState.ISOLATION_UNAVAILABLE])
def test_in_the_app_camera_presence_ends_with_the_camera(ending: CameraState) -> None:
    c = Controller()
    c.camera(CameraState.DISABLED, CameraState.ACTIVE)
    c.state.engine.on_camera_presence(Presence.PRESENT)
    c.activity.idle = 20.0  # reading
    for _ in range(3):
        c.tick()
    before = c.state.last
    assert before is not None and before.state.presence.evidence == ("face in view",)
    c.camera(CameraState.ACTIVE, ending)
    after = c.state.last
    assert after is not None and after is not before
    p = after.state.presence
    assert p.state == "unknown" and p.evidence == ()
    texts = (*after.transitions, *after.transition_details, p.transition_reason or "")
    assert not any("face" in t for t in texts)
    assert after.state.activity == before.state.activity
    assert after.state.computer == before.state.computer
    c.tick()
    assert c.state.last is not None and c.state.last.state.presence.state == "unknown"
    assert "presence: present -> unknown (camera off)" in c.state.last.transitions
    c.state.stop()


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
    # Away for the full withdrawal delay on the app's own clock (T0 is not that clock).
    policy.set_camera_away(time.monotonic() - policy.config.camera_withdraw_after)
    app.state._withdraw()
    assert app.model.state is not CharacterState.CHECKING_IN
    assert app.speech.spoken is None
    req = policy.interactions.get(request_id)
    assert req is not None and req.status is OC.CANCELLED and req.detail == AWAY
    assert "dismissed" not in policy.cooldowns(time.monotonic())


def test_the_app_takes_down_a_fatigue_offer_when_isolation_fails(app: MoyenaApp) -> None:
    request_id = show_offer(app, Topic.BREAK_FATIGUE, "fatigue")
    app.bus.publish(CameraStateChanged(CameraState.ACTIVE, CameraState.ISOLATION_UNAVAILABLE))
    assert app.model.state is not CharacterState.SUGGESTING_BREAK
    assert app.speech.spoken is None
    req = app.state.engine.policy.interactions.get(request_id)
    assert req is not None and req.status is OC.CANCELLED and req.detail == "camera off"


def test_a_session_break_offer_outlives_the_camera(app: MoyenaApp) -> None:
    """Time on task comes from the computer, not the camera."""
    request_id = show_offer(app, Topic.BREAK_SESSION, "session")
    app.bus.publish(CameraStateChanged(CameraState.ACTIVE, CameraState.DISABLED))
    assert app.model.state is CharacterState.SUGGESTING_BREAK
    assert app.speech.spoken is not None and app.speech.spoken.request_id == request_id


def test_withdrawal_reasons_are_categorical() -> None:
    for reason in (AWAY, "camera off"):
        assert not MEASUREMENT.search(reason) and not re.search(r"\d", reason)


# -- the diagnostics panel -------------------------------------------------------------


def test_the_diagnostics_panel_drops_camera_values_when_the_camera_ends(
    tmp_path: Path,
) -> None:
    from tests.test_diagnostics import Rig  # noqa: PLC0415 (Qt rig, this test only)

    rig = Rig(tmp_path)
    try:
        rig.show("Perception")
        obs = next(
            p
            for kind, p in Generator([Phase(Kind.WORK, 2)])
            if kind == "obs" and isinstance(p, PerceptionObservation) and p.is_valid
        )
        rig.bus.publish(obs)
        rig.panel.refresh()
        assert rig.text("eyes") != "n/a" and MEASUREMENT.search(rig.text("pose"))
        rig.panel._last_transition = "fatigue: low -> elevated: 24 blinks/min"
        rig.bus.publish(CameraStateChanged(CameraState.ACTIVE, CameraState.DISABLED))
        assert rig.panel._last is None and rig.panel._last_transition == "n/a"
        assert rig.text("eyes") == "n/a" and rig.text("pose") == "n/a"
        assert not any(MEASUREMENT.search(label.text()) for label in rig.panel.labels.values())
    finally:
        rig.close()


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
