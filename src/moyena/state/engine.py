"""The human-state engine: observations in, estimates and decisions out.

Single-threaded and clock-driven: the owner feeds observations and events as
they arrive and calls ``tick()`` about once a second. No Qt, no event bus, no
threads, so it can be replayed deterministically in tests and evaluations.

Privacy: everything the camera contributed (the camera evidence windows, the
personal baseline, the fatigue verdict and its evidence, a presence verdict
the camera supported, and what the policy kept of them) is forgotten as soon
as the camera is turned off or fails, in that same call, so no biometric
measurement outlives the camera session. Presence becomes at once what
keyboard and mouse input alone say. Computer-activity evidence (idle time, the
session, sleep and pause tracking) is kept, so time-on-task break offers work
with the camera off.

Camera absence (``on_camera_absence``): while the presence logic confirms that
nobody is in view, the policy holds every proactive behaviour. Only a reliable
opinion counts: the camera running unobstructed, absence confirmed (not one
missed face), and no keyboard or mouse input for ``input_present`` seconds,
since input outranks the camera. Anything else leaves the policy to the
activity-based rules, exactly as with the camera off. The policy is told
since when the absence has held without a break (a face, input or any camera
change starts it over), so it can wait longer before taking down an offer
already on screen (``PolicyConfig.camera_withdraw_after``).

``EngineOutput.transitions`` is categorical and safe to log;
``transition_details`` holds the facts with their numbers for the on-screen
diagnostics only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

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
    WatchingEstimator,
)
from moyena.state.evidence import EvidenceAggregator, EvidenceSnapshot
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import (
    BehaviourDecision,
    Estimate,
    FatigueEvidence,
    HumanState,
    PresenceState,
    Reliability,
    SensorReport,
    SensorStatus,
)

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
CAMERA_OFF = frozenset(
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
        self.watching = WatchingEstimator()
        self._kept_awake: bool | None = None  # the latest aggregate readings
        self._mic_in_use: bool | None = None
        self._display_asleep: bool | None = None
        self._notes: list[str] = []  # categorical transitions for the next tick
        self._activity_sensor = (
            SensorStatus.AVAILABLE if activity_available else SensorStatus.UNAVAILABLE
        )
        self._lock_sensor = SensorStatus.AVAILABLE if lock_available else SensorStatus.UNAVAILABLE
        self._camera_state = CameraState.DISABLED
        self._camera_presence = Presence.DISABLED
        self._absence_confirmed = False  # see on_camera_absence()
        self._away_since: float | None = None  # reliable camera absence, unbroken
        self._obstructed = False
        self._locked: bool | None = None
        self._last_wake: float | None = None
        self._last_tick: float | None = None
        self._previous: HumanState | None = None
        self.events: list[SystemEvent] = []  # recent system events, newest last

    # -- inputs --------------------------------------------------------------

    def on_camera_state(self, state: CameraState, now: float | None = None) -> None:
        """A camera state in ``CAMERA_OFF`` forgets the camera's data at once."""
        self._camera_state = state
        self._absence_confirmed = False  # the presence logic starts over
        self._away_since = None
        self.policy.set_camera_away(None)
        if state is not CameraState.ACTIVE:
            self._obstructed = False
        if state in CAMERA_OFF:
            self.forget_camera_data(now)

    def on_camera_presence(self, presence: Presence) -> None:
        self._camera_presence = presence

    def on_camera_absence(self, confirmed: bool) -> None:
        """The presence logic's ``absence_confirmed``. A hold is lifted at
        once; a new one takes effect on the next tick, where recent input is
        known."""
        self._absence_confirmed = confirmed
        if not confirmed:
            self._away_since = None
            self.policy.set_camera_away(None)

    def on_observation(self, obs: PerceptionObservation) -> None:
        if obs.status is ObservationStatus.CAMERA_OBSTRUCTED:
            self._obstructed = True
        elif obs.status not in (ObservationStatus.UNUSABLE_FRAME, ObservationStatus.STALE):
            self._obstructed = False
        self.evidence.add_observation(obs)
        self.baseline.add_observation(obs)

    def on_activity(self, sample: ActivitySample) -> None:
        self.evidence.add_activity(sample)
        self._kept_awake = sample.display_kept_awake
        self._mic_in_use = sample.mic_in_use
        self._display_asleep = sample.display_asleep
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
            self.policy.note_sleep(event.timestamp, seconds, counted=event.counted)
            self.computer.note_sleep(event.timestamp, seconds)
            # Computer sleep, not a measurement.
            self._notes.append(f"computer: asleep for {seconds / 60:.1f} min (seen on wake)")
        elif event.kind is SystemEventKind.APP_PAUSED:
            self.policy.set_paused(True)
        elif event.kind is SystemEventKind.APP_RESUMED:
            self.policy.set_paused(False)
        elif event.kind in (SystemEventKind.APP_HIDDEN, SystemEventKind.APP_SHOWN):
            self.policy.set_hidden(event.kind is SystemEventKind.APP_HIDDEN)

    def reset_baseline(self) -> None:
        self.baseline.reset()

    def forget_camera_data(self, now: float | None = None) -> None:
        """Drop everything the camera contributed, here and in the policy: the
        camera evidence windows, the personal baseline, the fatigue verdict
        and its evidence, the presence verdict (now what input alone says),
        and the camera-absence hold. Activity evidence, the session and sleep
        tracking stay."""
        at = now if now is not None else (self._last_tick or 0.0)
        self.evidence.clear_camera()
        self.baseline.reset()
        self.fatigue.reset()
        self._absence_confirmed = False
        self._away_since = None
        if self._camera_presence not in (Presence.DISABLED, Presence.UNAVAILABLE):
            off = self._camera_state is CameraState.DISABLED
            self._camera_presence = Presence.DISABLED if off else Presence.UNAVAILABLE
        evidence = self.evidence.snapshot(at)
        presence = self.presence.forget_camera(
            self._context(at, evidence, self.baseline.snapshot(at))
        )
        prev = self._previous
        if prev is not None:
            if prev.fatigue.state != FatigueEvidence.INSUFFICIENT.value:
                self._notes.append(f"fatigue: {prev.fatigue.state} -> insufficient (camera off)")
            if prev.presence.state != presence.state:
                self._notes.append(f"presence: {presence.transition_reason}")
            prev = self._previous = self._without_camera(prev, at, presence)
        self.policy.forget_camera_data(at, prev)

    def _without_camera(
        self, s: HumanState, now: float, presence: Estimate | None = None
    ) -> HumanState:
        """``s`` with nothing the camera contributed: no fatigue verdict, no
        camera-seen presence or absence, no evidence text. ``presence``: the
        estimate from input alone, if known."""
        fatigue = Estimate(
            "fatigue",
            FatigueEvidence.INSUFFICIENT.value,
            (),
            0.0,
            Reliability.LOW,
            s.timestamp,
            now,
            abstain_reason="camera off",
        )
        p = s.presence
        if presence is None and p.state == PresenceState.ABSENT.value:
            presence = Estimate(
                "presence",
                PresenceState.UNKNOWN.value,
                (),
                0.0,
                Reliability.LOW,
                s.timestamp,
                now,
                abstain_reason="camera off",
            )
        elif presence is None:
            presence = replace(p, evidence=(), transition_reason=None, transition_detail=None)
        return replace(s, presence=presence, fatigue=fatigue, sensors=self.sensors())

    def without_camera(self, out: EngineOutput) -> EngineOutput:
        """``out`` (the last tick's output) once camera data is forgotten: for
        anyone still holding it, such as the diagnostics panel."""
        at = out.state.timestamp
        # That tick's presence and fatigue changes came from what is now forgotten.
        kept = tuple(t for t in out.transitions if not t.startswith(("presence:", "fatigue:")))
        return replace(
            out,
            state=self._previous or self._without_camera(out.state, at),
            decision=replace(out.decision, detail=""),
            evidence=self.evidence.snapshot(at),
            baseline=self.baseline.snapshot(at),
            transitions=kept,
            transition_details=kept,
        )

    # -- output --------------------------------------------------------------

    def sensors(self) -> SensorReport:
        camera = _CAMERA_SENSOR.get(self._camera_state, SensorStatus.UNAVAILABLE)
        if camera is SensorStatus.AVAILABLE and self._obstructed:
            camera = SensorStatus.OBSTRUCTED
        return SensorReport(camera, self._activity_sensor, self._lock_sensor)

    def tick(self, now: float) -> EngineOutput:
        if self._last_tick is not None and now - self._last_tick > MAX_TICK_GAP:
            stall = now - self._last_tick
            self.on_system(SystemEvent(SystemEventKind.WOKE, now, stall, counted=True))
        self._last_tick = now
        evidence = self.evidence.snapshot(now)
        if not self._camera_away(evidence.seconds_since_input):
            self._away_since = None
        elif self._away_since is None:
            self._away_since = now
        self.policy.set_camera_away(self._away_since)
        self.baseline.add_minute(now, evidence.windows[60])
        baseline = self.baseline.snapshot(now)
        sensors = self.sensors()
        ctx = self._context(now, evidence, baseline)
        was_watching = self.watching.watching
        watching = self.watching.update(ctx)
        if watching != was_watching:  # categorical, and a guess: see HumanState.watching
            self._notes.append(f"watching: {'yes' if watching else 'no'} (display kept awake)")
        state = HumanState(
            presence=self.presence.update(ctx),
            activity=self.activity.update(ctx),
            fatigue=self.fatigue.update(ctx),
            sensors=sensors,
            timestamp=now,
            computer=self.computer.update(ctx),
            watching=watching,
            watching_since=self.watching.since,
            mic_in_use=self._mic_in_use,
            display_asleep=self._display_asleep,
        )
        elevated = state.fatigue.state == "elevated"
        self.baseline.hold = "fatigue evidence elevated" if elevated else None
        transitions, details = list(self._notes), list(self._notes)  # categorical
        self._notes.clear()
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

    def _context(
        self, now: float, evidence: EvidenceSnapshot, baseline: BaselineSnapshot
    ) -> Context:
        sensors = self.sensors()
        return Context(
            now=now,
            evidence=evidence,
            baseline=baseline,
            camera=sensors.camera,
            camera_presence=self._camera_presence,
            activity_sensor=sensors.activity,
            screen_locked=self._locked,
            seconds_since_wake=None if self._last_wake is None else now - self._last_wake,
            display_kept_awake=self._kept_awake,
            mic_in_use=self._mic_in_use,
            display_asleep=self._display_asleep,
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
