from __future__ import annotations

from moyena.character.perception_reactions import PerceptionReactions
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import Awareness, AwarenessChanged, CharacterState
from moyena.interpretation.presence import Presence, PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.features import extract_features
from moyena.perception.schema import CameraState, ObservationStatus
from moyena.perception.temporal import TemporalProcessor
from tests.conftest import FakeClock, Recorder
from tests.synthetic import HEIGHT, WIDTH, make_face

S = ObservationStatus
DT = 1 / 30


def obs(status: ObservationStatus, t: float) -> PerceptionObservation:
    if status is S.VALID:
        f = extract_features(make_face(), WIDTH, HEIGHT)
        return PerceptionObservation(
            status, t, face_count=1, features=f, temporal=TemporalProcessor().update(t, f)
        )
    return PerceptionObservation(status, t)


def feed(
    tracker: PresenceTracker, status: ObservationStatus, start: float, seconds: float
) -> float:
    t = start
    while t <= start + seconds + 1e-9:
        tracker.on_observation(obs(status, t))
        t += DT
    return t


def active_tracker(bus: EventBus) -> PresenceTracker:
    tracker = PresenceTracker(bus)
    tracker.on_camera_state(CameraStateChanged(CameraState.STARTING, CameraState.ACTIVE))
    return tracker


def test_present_only_after_continuous_face(bus: EventBus) -> None:
    tracker = active_tracker(bus)
    assert tracker.state is Presence.UNKNOWN
    feed(tracker, S.VALID, 0.0, 0.3)
    assert tracker.state is Presence.UNKNOWN
    feed(tracker, S.VALID, 0.33, 0.3)
    assert tracker.state is Presence.PRESENT


def test_absent_needs_three_seconds_and_brief_gaps_do_not_flicker(bus: EventBus) -> None:
    rec = Recorder(bus, PresenceChanged)
    tracker = active_tracker(bus)
    t = feed(tracker, S.VALID, 0.0, 1.0)
    for _ in range(5):  # someone glances away for a second, five times
        t = feed(tracker, S.NO_FACE, t, 1.0)
        t = feed(tracker, S.VALID, t, 0.6)
    assert tracker.state is Presence.PRESENT
    feed(tracker, S.NO_FACE, t, 3.1)
    assert tracker.state is Presence.ABSENT
    currents = [e.current for e in rec.events if isinstance(e, PresenceChanged)]
    assert currents == [Presence.UNKNOWN, Presence.PRESENT, Presence.ABSENT]


def test_absence_is_confirmed_only_by_an_unbroken_run_without_a_face(bus: EventBus) -> None:
    """``absence_confirmed`` allows a lower frame rate, so one face must end it
    at once, long before PRESENT, and ABSENT alone must not bring it back."""
    tracker = active_tracker(bus)
    assert not tracker.absence_confirmed
    t = feed(tracker, S.NO_FACE, 0.0, 2.9)
    assert not tracker.absence_confirmed  # still unknown
    t = feed(tracker, S.NO_FACE, t, 0.2)
    assert tracker.absence_confirmed
    for interruption in (S.VALID, S.POOR_TRACKING, S.MULTIPLE_FACES, S.LOW_LIGHT, S.STALE):
        tracker.on_observation(obs(interruption, t))
        assert tracker.state is Presence.ABSENT and not tracker.absence_confirmed
        t = feed(tracker, S.NO_FACE, t + DT, 2.9)
        assert tracker.state is Presence.ABSENT and not tracker.absence_confirmed
        t = feed(tracker, S.NO_FACE, t, 0.2)
        assert tracker.absence_confirmed
    tracker.on_camera_state(CameraStateChanged(CameraState.ACTIVE, CameraState.RECONNECTING))
    assert not tracker.absence_confirmed


def test_poor_tracking_and_multiple_faces_still_mean_someone_is_there(bus: EventBus) -> None:
    tracker = active_tracker(bus)
    t = feed(tracker, S.POOR_TRACKING, 0.0, 0.6)
    assert tracker.state is Presence.PRESENT
    feed(tracker, S.MULTIPLE_FACES, t, 5.0)
    assert tracker.state is Presence.PRESENT


def test_missing_or_stale_data_becomes_unknown_never_absent(bus: EventBus) -> None:
    tracker = active_tracker(bus)
    t = feed(tracker, S.VALID, 0.0, 1.0)
    t = feed(tracker, S.STALE, t, 1.0)
    assert tracker.state is Presence.PRESENT  # short hiccup: keep the last answer
    feed(tracker, S.MISSING_FRAME, t, 1.5)
    assert tracker.state is Presence.UNKNOWN


def test_camera_states_map_to_presence(bus: EventBus) -> None:
    tracker = PresenceTracker(bus)
    assert tracker.state is Presence.DISABLED
    for cam, expected in [
        (CameraState.ACTIVE, Presence.UNKNOWN),
        (CameraState.RECONNECTING, Presence.UNAVAILABLE),
        (CameraState.PERMISSION_DENIED, Presence.UNAVAILABLE),
        (CameraState.DISABLED, Presence.DISABLED),
    ]:
        tracker.on_camera_state(CameraStateChanged(CameraState.ACTIVE, cam))
        assert tracker.state is expected
    tracker.on_observation(obs(S.CAMERA_UNAVAILABLE, 0.0))
    assert tracker.state is Presence.UNAVAILABLE
    tracker.on_observation(obs(S.CAMERA_DISABLED, 0.0))
    assert tracker.state is Presence.DISABLED


def test_attach_twice_subscribes_once(bus: EventBus) -> None:
    tracker = PresenceTracker(bus)
    tracker.attach()
    tracker.attach()
    assert bus.handler_count(PerceptionObservation) == 1
    tracker.detach()
    assert bus.handler_count(PerceptionObservation) == 0


# -- character reactions ----------------------------------------------------


def setup(bus: EventBus, clock: FakeClock) -> tuple[CharacterModel, PerceptionReactions]:
    model = CharacterModel(bus, clock=clock)
    reactions = PerceptionReactions(bus, model, greet_cooldown=30.0, clock=clock)
    reactions.attach()
    return model, reactions


def change(bus: EventBus, old: Presence, new: Presence) -> None:
    bus.publish(PresenceChanged(old, new))


def test_arrival_greets_then_returns_to_idle(bus: EventBus, clock: FakeClock) -> None:
    model, _ = setup(bus, clock)
    change(bus, Presence.DISABLED, Presence.UNKNOWN)
    assert model.awareness is Awareness.WATCHING
    change(bus, Presence.UNKNOWN, Presence.PRESENT)
    assert model.state is CharacterState.GREETING
    clock.advance(2.0)
    assert model.update() is CharacterState.IDLE


def test_greeting_has_a_cooldown(bus: EventBus, clock: FakeClock) -> None:
    model, _ = setup(bus, clock)
    change(bus, Presence.UNKNOWN, Presence.PRESENT)
    clock.advance(2.0)
    model.update()
    change(bus, Presence.PRESENT, Presence.ABSENT)
    change(bus, Presence.ABSENT, Presence.PRESENT)
    assert model.state is CharacterState.IDLE  # within 30 s: no second greeting
    change(bus, Presence.PRESENT, Presence.ABSENT)
    clock.advance(31.0)
    change(bus, Presence.ABSENT, Presence.PRESENT)
    assert model.state is CharacterState.GREETING


def test_leaving_unavailable_and_disabled_change_awareness(bus: EventBus, clock: FakeClock) -> None:
    rec = Recorder(bus, AwarenessChanged)
    model, _ = setup(bus, clock)
    change(bus, Presence.UNKNOWN, Presence.PRESENT)
    change(bus, Presence.PRESENT, Presence.ABSENT)
    assert model.awareness is Awareness.USER_AWAY
    assert model.state is CharacterState.IDLE  # greeting cut short: nobody to greet
    change(bus, Presence.ABSENT, Presence.UNAVAILABLE)
    assert model.awareness is Awareness.UNAVAILABLE
    change(bus, Presence.UNAVAILABLE, Presence.DISABLED)
    assert model.awareness is Awareness.OFF
    assert len(rec.events) == 4


def test_greeting_never_interrupts_sleep_drag_or_click(bus: EventBus, clock: FakeClock) -> None:
    model, _ = setup(bus, clock)
    model.set_paused(True)
    change(bus, Presence.UNKNOWN, Presence.PRESENT)
    assert model.state is CharacterState.SLEEPING
    model.set_paused(False)
    model.begin_drag()
    assert not model.greet()
    model.end_drag()
    model.click()
    assert not model.greet()
    assert model.state is CharacterState.REACTING


def test_click_during_greeting_reacts(bus: EventBus, clock: FakeClock) -> None:
    model, _ = setup(bus, clock)
    assert model.greet()
    assert model.click()
    assert model.state is CharacterState.REACTING


def test_reactions_attach_once(bus: EventBus, clock: FakeClock) -> None:
    _, reactions = setup(bus, clock)
    reactions.attach()
    assert bus.handler_count(PresenceChanged) == 1
    reactions.detach()
    assert bus.handler_count(PresenceChanged) == 0


def test_covered_camera_never_means_absent(bus: EventBus) -> None:
    """Phase 2 finding: a covered camera read as NO_FACE and the user went ABSENT."""
    tracker = active_tracker(bus)
    t = feed(tracker, S.VALID, 0.0, 1.0)
    assert tracker.state is Presence.PRESENT
    t = feed(tracker, S.UNUSABLE_FRAME, t, 1.0)
    t = feed(tracker, S.CAMERA_OBSTRUCTED, t, 30.0)
    assert tracker.state is Presence.OBSTRUCTED
    t = feed(tracker, S.UNUSABLE_FRAME, t, 5.0)  # still covered: stays obstructed
    assert tracker.state is Presence.OBSTRUCTED
    feed(tracker, S.VALID, t, 1.0)
    assert tracker.state is Presence.PRESENT


def test_low_light_is_not_evidence_of_absence(bus: EventBus) -> None:
    tracker = active_tracker(bus)
    t = feed(tracker, S.VALID, 0.0, 1.0)
    feed(tracker, S.LOW_LIGHT, t, 30.0)
    assert tracker.state is Presence.UNKNOWN


def test_obstruction_shows_the_unavailable_badge(bus: EventBus) -> None:
    model = CharacterModel(bus)
    PerceptionReactions(bus, model).attach()
    bus.publish(PresenceChanged(Presence.PRESENT, Presence.OBSTRUCTED))
    assert model.awareness is Awareness.UNAVAILABLE
