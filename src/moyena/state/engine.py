"""The human-state engine: observations in, estimates and decisions out.

Single-threaded and clock-driven: the owner feeds observations and events as
they arrive and calls ``tick()`` about once a second. No Qt, no event bus, no
threads, so it can be replayed deterministically in tests and evaluations.

Privacy: everything the camera contributed (the camera evidence windows and
the personal baseline) is forgotten as soon as the camera is turned off, so
no biometric measurement outlives the camera session. Computer-activity
evidence (idle time) is kept, so time-on-task break offers work with the
camera off.

Camera absence (``on_camera_absence``): while the presence logic confirms that
nobody is in view, the policy holds every proactive behaviour. Only a reliable
opinion counts: the camera running unobstructed, absence confirmed (not one
missed face), and no keyboard or mouse input for ``input_present`` seconds,
since input outranks the camera. Anything else leaves the policy to the
activity-based rules, exactly as with the camera off.

``EngineOutput.transitions`` is categorical and safe to log;
``transition_details`` holds the facts with their numbers for the on-screen
diagnostics only.
"""

from __future__ import annotations

from dataclasses import dataclass

from moyena.interpretation.presence import Presence
from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import CameraState, ObservationStatus
from moyena.state.activity import ActivitySample, SystemEvent, SystemEventKind
from moyena.state.baseline import BaselineSnapshot, PersonalBaseline
from moyena.state.estimation import (
    ActivityEstimator,
    ComputerEstimator,
    Context,
    FatigueEstimator,
    PresenceEstimator,
)
from moyena.state.evidence import EvidenceAggregator, EvidenceSnapshot
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import BehaviourDecision, HumanState, SensorReport, SensorStatus

MAX_TICK_GAP = 10.0  # a longer pause between ticks is treated like a sleep


@dataclass(frozen=True, slots=True)
class EngineOutput:
    state: HumanState
    decision: BehaviourDecision
    evidence: EvidenceSnapshot
    baseline: BaselineSnapshot
    session_seconds: float
    # Dimension changes on this tick, with categorical reasons only: safe to log.
    transitions: tuple[str, ...]
    # The same changes with their facts and numbers: on-screen diagnostics only.
    transition_details: tuple[str, ...] = ()


_CAMERA_SENSOR = {
    CameraState.ACTIVE: SensorStatus.AVAILABLE,
    CameraState.DISABLED: SensorStatus.DISABLED,
}
# The camera is off, or on its way off: camera-derived data is forgotten.
# STARTING and AWAITING_PERMISSION never follow a session that could have
# measured anything, and RECONNECTING is a short device glitch mid-session.
_CAMERA_OFF = frozenset(
    {
        CameraState.DISABLED,
        CameraState.STOPPING,
        CameraState.RELEASE_UNCONFIRMED,
        CameraState.UNAVAILABLE,
        CameraState.PERMISSION_DENIED,
        CameraState.ISOLATION_UNAVAILABLE,  # the face tracking died mid-session
    }
)


class HumanStateEngine:
    def __init__(
        self,
        *,
        evidence: EvidenceAggregator | None = None,
        baseline: PersonalBaseline | None = None,
        presence: PresenceEstimator | None = None,
        activity: ActivityEstimator | None = None,
        fatigue: FatigueEstimator | None = None,
        policy: BehaviourPolicy | None = None,
        activity_available: bool = False,
        lock_available: bool = False,
    ) -> None:
        self.evidence = evidence or EvidenceAggregator()
        self.baseline = baseline or PersonalBaseline()
        self.presence = presence or PresenceEstimator()
        self.activity = activity or ActivityEstimator()
        self.fatigue = fatigue or FatigueEstimator()
        self.policy = policy or BehaviourPolicy()
        self.computer = ComputerEstimator()
        self._slept_note: str | None = None
        self._activity_sensor = (
            SensorStatus.AVAILABLE if activity_available else SensorStatus.UNAVAILABLE
        )
        self._lock_sensor = SensorStatus.AVAILABLE if lock_available else SensorStatus.UNAVAILABLE
        self._camera_state = CameraState.DISABLED
        self._camera_presence = Presence.DISABLED
        self._absence_confirmed = False  # see on_camera_absence()
        self._obstructed = False
        self._locked: bool | None = None
        self._last_wake: float | None = None
        self._last_tick: float | None = None
        self._previous: HumanState | None = None
        self.events: list[SystemEvent] = []  # recent system events, newest last

    # -- inputs --------------------------------------------------------------

    def on_camera_state(self, state: CameraState) -> None:
        self._camera_state = state
        self._absence_confirmed = False  # the presence logic starts over
        self.policy.set_camera_away(False)
        if state is not CameraState.ACTIVE:
            self._obstructed = False
        if state in _CAMERA_OFF:
            self.forget_camera_data()

    def on_camera_presence(self, presence: Presence) -> None:
        self._camera_presence = presence

    def on_camera_absence(self, confirmed: bool) -> None:
        """The presence logic's ``absence_confirmed``. A hold is lifted at
        once; a new one takes effect on the next tick, where recent input is
        known."""
        self._absence_confirmed = confirmed
        if not confirmed:
            self.policy.set_camera_away(False)

    def on_observation(self, obs: PerceptionObservation) -> None:
        if obs.status is ObservationStatus.CAMERA_OBSTRUCTED:
            self._obstructed = True
        elif obs.status not in (ObservationStatus.UNUSABLE_FRAME, ObservationStatus.STALE):
            self._obstructed = False
        self.evidence.add_observation(obs)
        self.baseline.add_observation(obs)

    def on_activity(self, sample: ActivitySample) -> None:
        self.evidence.add_activity(sample)
        if sample.screen_locked is not None and sample.screen_locked != self._locked:
            if self._locked is not None:
                kind = SystemEventKind.LOCKED if sample.screen_locked else SystemEventKind.UNLOCKED
                self.on_system(SystemEvent(kind, sample.timestamp))
            self._locked = sample.screen_locked

    def on_system(self, event: SystemEvent) -> None:
        self.events = [*self.events[-19:], event]
        if event.kind is SystemEventKind.WOKE:
            self._last_wake = event.timestamp
            self.evidence.discontinuity()
            seconds = event.seconds or 0.0
            self.policy.note_sleep(event.timestamp, seconds)
            self.computer.note_sleep(event.timestamp, seconds)
            self._slept_note = f"computer: asleep for {seconds / 60:.1f} min (seen on wake)"
        elif event.kind is SystemEventKind.APP_PAUSED:
            self.policy.set_paused(True)
        elif event.kind is SystemEventKind.APP_RESUMED:
            self.policy.set_paused(False)
        elif event.kind in (SystemEventKind.APP_HIDDEN, SystemEventKind.APP_SHOWN):
            self.policy.set_hidden(event.kind is SystemEventKind.APP_HIDDEN)

    def reset_baseline(self) -> None:
        self.baseline.reset()

    def forget_camera_data(self) -> None:
        """Drop every camera-derived measurement held in memory: the camera
        evidence windows and the personal baseline. Activity evidence stays."""
        self.evidence.clear_camera()
        self.baseline.reset()

    # -- output --------------------------------------------------------------

    def sensors(self) -> SensorReport:
        camera = _CAMERA_SENSOR.get(self._camera_state, SensorStatus.UNAVAILABLE)
        if camera is SensorStatus.AVAILABLE and self._obstructed:
            camera = SensorStatus.OBSTRUCTED
        return SensorReport(camera, self._activity_sensor, self._lock_sensor)

    def tick(self, now: float) -> EngineOutput:
        if self._last_tick is not None and now - self._last_tick > MAX_TICK_GAP:
            self.on_system(SystemEvent(SystemEventKind.WOKE, now, now - self._last_tick))
        self._last_tick = now
        evidence = self.evidence.snapshot(now)
        self.policy.set_camera_away(self._camera_away(evidence.seconds_since_input))
        self.baseline.add_minute(now, evidence.windows[60])
        baseline = self.baseline.snapshot(now)
        sensors = self.sensors()
        ctx = Context(
            now=now,
            evidence=evidence,
            baseline=baseline,
            camera=sensors.camera,
            camera_presence=self._camera_presence,
            activity_sensor=sensors.activity,
            screen_locked=self._locked,
            seconds_since_wake=None if self._last_wake is None else now - self._last_wake,
        )
        state = HumanState(
            presence=self.presence.update(ctx),
            activity=self.activity.update(ctx),
            fatigue=self.fatigue.update(ctx),
            sensors=sensors,
            timestamp=now,
            computer=self.computer.update(ctx),
        )
        elevated = state.fatigue.state == "elevated"
        self.baseline.hold = "fatigue evidence elevated" if elevated else None
        transitions, details = [], []
        if self._slept_note is not None:
            transitions.append(self._slept_note)  # computer sleep, not a measurement
            details.append(self._slept_note)
            self._slept_note = None
        prev = self._previous
        if prev is not None:
            pairs = [
                (prev.presence, state.presence),
                (prev.activity, state.activity),
                (prev.fatigue, state.fatigue),
            ]
            if prev.computer is not None and state.computer is not None:
                pairs.append((prev.computer, state.computer))
            for old, new in pairs:
                if old.state != new.state:
                    change = f"{old.state} -> {new.state}"
                    transitions.append(f"{new.dimension}: {new.transition_reason or change}")
                    details.append(f"{new.dimension}: {new.transition_detail or change}")
        self._previous = state
        decision = self.policy.decide(state)
        return EngineOutput(
            state=state,
            decision=decision,
            evidence=evidence,
            baseline=baseline,
            session_seconds=self.policy.session_seconds(now),
            transitions=tuple(transitions),
            transition_details=tuple(details),
        )

    def _camera_away(self, seconds_since_input: float | None) -> bool:
        """Reliable camera observations confirm that nobody is there."""
        return (
            self._absence_confirmed
            and self._camera_state is CameraState.ACTIVE
            and not self._obstructed
            and self._camera_presence is Presence.ABSENT
            and (
                seconds_since_input is None
                or seconds_since_input >= self.presence.config.input_present
            )
        )
