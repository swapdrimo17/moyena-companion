"""Synthetic observation sequences for tests and evaluation (no camera).

A scenario is a list of phases (working, reading, away, looking down, camera
off, tracking dropouts, fatigue-like behaviour, screen lock, sleep, covered
camera). ``generate()`` turns it into the time-ordered inputs the engine
receives in the real app: perception observations at ``fps`` (through the real
``TemporalProcessor``, so closure events are produced the same way), activity
samples once a second, camera-state and system events, and ticks.

The behaviour parameters are plausible engineering values, not physiological
data. Results on synthetic sequences show how the rules behave, not how
accurate they are on people.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import Enum

from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState, FaceFeatures, HeadPose, ObservationStatus
from moyena.perception.temporal import TemporalProcessor
from moyena.state.activity import ActivitySample, SystemEvent, SystemEventKind
from moyena.state.engine import EngineOutput, HumanStateEngine


class Kind(Enum):
    WORK = "work"  # at the desk, typing, normal blinks, glances at the keyboard
    READING = "reading"  # at the desk, little input, fewer blinks
    AWAY = "away"  # not at the desk
    FATIGUE = "fatigue"  # at the desk with fatigue-like eye behaviour
    LOCKED = "locked"  # away with the screen locked
    SLEEP = "sleep"  # computer asleep: no inputs at all, then a wake event


@dataclass(frozen=True)
class FatigueStyle:
    """How a FATIGUE phase looks. The default is the Phase 3 behaviour, where
    every indicator moves together (they are correlated by construction).
    Other styles move one indicator alone, and ``is_fatigue=False`` turns the
    phase into a confounder (e.g. dry eyes, talking on a call) that looks
    partly like fatigue but is not."""

    blink_rate: float = 28.0  # per minute
    blink_duration: tuple[float, float] = (0.2, 0.35)
    long_every: tuple[float, float] | None = (40.0, 80.0)  # prolonged closures
    long_duration: tuple[float, float] = (1.2, 2.5)
    mouth_every: tuple[float, float] | None = (60.0, 120.0)  # long mouth openings
    is_fatigue: bool = True


@dataclass(frozen=True)
class Phase:
    kind: Kind
    seconds: float
    camera: bool = True  # camera on (False: camera disabled by the user)
    dropout: float = 0.0  # share of frames lost to tracking problems
    obstructed: bool = False  # camera covered for the whole phase
    label: str = ""
    style: FatigueStyle | None = None  # FATIGUE phases only; None = default style


@dataclass(frozen=True)
class Truth:
    """Ground truth for one second of the scenario."""

    t: float
    present: bool
    active: bool
    fatigue: bool
    label: str


@dataclass(frozen=True)
class Profile:
    blink_rate: float = 15.0  # per minute
    blink_duration: float = 0.15
    open_ear: float = 0.30
    look_down_every: float = 25.0  # seconds between glances at the keyboard
    look_down_for: tuple[float, float] = (2.0, 6.0)
    typing_gap: tuple[float, float] = (0.5, 12.0)  # seconds between inputs while working


@dataclass
class _Eyes:
    closed_until: float = -1.0
    next_blink: float = 0.0
    down_until: float = -1.0
    next_down: float = 0.0
    mouth_until: float = -1.0
    next_mouth: float = math.inf
    next_long: float = math.inf


Item = tuple[str, object]  # ("obs"|"activity"|"camera"|"system"|"tick"|"truth", payload)


@dataclass
class Generator:
    phases: list[Phase]
    fps: float = 20.0
    seed: int = 1
    profile: Profile = field(default_factory=Profile)
    start: float = 1000.0
    activity_sensor: bool = True  # False: idle time and lock state are unknown

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.temporal = TemporalProcessor()
        self.eyes = _Eyes()
        self.last_input = self.start - 1.0

    def _features(self, t: float, kind: Kind, style: FatigueStyle | None = None) -> FaceFeatures:
        p, e, rng = self.profile, self.eyes, self.rng
        fatigue = kind is Kind.FATIGUE
        st = style or FatigueStyle()
        if fatigue and math.isinf(e.next_long) and math.isinf(e.next_mouth):
            if st.long_every is not None:
                e.next_long = t + rng.uniform(10.0, 30.0)
            if st.mouth_every is not None:
                e.next_mouth = t + rng.uniform(20.0, 60.0)
        elif not fatigue:
            e.next_long = e.next_mouth = math.inf
        rate = {Kind.READING: 8.0 * p.blink_rate / 15.0, Kind.FATIGUE: st.blink_rate}.get(
            kind, p.blink_rate
        )
        if t >= e.next_blink and t >= e.closed_until:
            dur = rng.uniform(*st.blink_duration) if fatigue else rng.uniform(0.1, 0.2)
            e.closed_until = t + dur
            e.next_blink = t + dur + rng.expovariate(rate / 60.0)
        if fatigue and st.long_every is not None and t >= e.next_long:
            e.closed_until = t + rng.uniform(*st.long_duration)  # prolonged closure
            e.next_long = t + rng.uniform(*st.long_every)
        if fatigue and st.mouth_every is not None and t >= e.next_mouth:
            e.mouth_until = t + rng.uniform(1.8, 3.0)  # long mouth opening
            e.next_mouth = t + rng.uniform(*st.mouth_every)
        if kind is Kind.WORK and t >= e.next_down:
            e.down_until = t + rng.uniform(*p.look_down_for)
            e.next_down = e.down_until + rng.expovariate(1.0 / p.look_down_every)
        down = t < e.down_until
        # Real Mac data (Phase 2.1): looking down ~0.15-0.20 against ~0.29 open,
        # at about +7 deg pitch; closed ~0.02.
        ear = p.open_ear * (0.63 if down else 1.0)
        if t < e.closed_until:
            ear = 0.06
        ear += rng.gauss(0.0, 0.01)
        pitch = (7.0 if down else -2.0) + rng.gauss(0.0, 1.5)
        mouth = 0.45 if t < e.mouth_until else 0.03
        return FaceFeatures(ear, ear, mouth, HeadPose(rng.gauss(0, 3), pitch, 0.0), 0.3, 0.9)

    def _observation(self, t: float, ph: Phase) -> PerceptionObservation:
        if ph.obstructed:
            self.temporal.interrupt()
            return PerceptionObservation(ObservationStatus.CAMERA_OBSTRUCTED, t)
        if ph.kind in (Kind.AWAY, Kind.LOCKED):
            self.temporal.interrupt()
            return PerceptionObservation(ObservationStatus.NO_FACE, t)
        if ph.dropout and self.rng.random() < ph.dropout:
            self.temporal.interrupt()
            status = self.rng.choice(
                (ObservationStatus.MISSING_FRAME, ObservationStatus.POOR_TRACKING)
            )
            return PerceptionObservation(status, t, face_count=int(status.value == "poor_tracking"))
        f = self._features(t, ph.kind, ph.style)
        snap = self.temporal.update(t, f)
        return PerceptionObservation(
            ObservationStatus.VALID, t, face_count=1, features=f, temporal=snap, quality=0.9
        )

    def _input(self, t: float, ph: Phase) -> None:
        if ph.kind is Kind.WORK or ph.kind is Kind.FATIGUE:
            if t - self.last_input >= self.rng.uniform(*self.profile.typing_gap):
                self.last_input = t
        elif ph.kind is Kind.READING and self.rng.random() < (1.0 / self.fps) / 90.0:
            self.last_input = t  # a scroll about every 90 s

    def __iter__(self) -> Iterator[Item]:
        t = self.start
        camera_on = False
        dt = 1.0 / self.fps
        for ph in self.phases:
            end = t + ph.seconds
            if ph.kind is Kind.SLEEP:
                # Python's monotonic clock stops during sleep on macOS; the wake
                # is reported by the sleep detector instead.
                yield ("system", SystemEvent(SystemEventKind.WOKE, t, ph.seconds))
                self.last_input = t - ph.seconds  # idle time includes the sleep
                self.temporal.interrupt()
                continue
            if ph.camera != camera_on:
                camera_on = ph.camera
                state = CameraState.ACTIVE if camera_on else CameraState.DISABLED
                yield ("camera", state)
                if not camera_on:
                    self.temporal.reset()
                    yield ("obs", PerceptionObservation(ObservationStatus.CAMERA_DISABLED, t))
            next_second = math.floor(t) + 1.0
            while t < end:
                if camera_on:
                    yield ("obs", self._observation(t, ph))
                self._input(t, ph)
                if t >= next_second:
                    locked = ph.kind is Kind.LOCKED
                    if self.activity_sensor:
                        sample = ActivitySample(t, t - self.last_input, locked)
                    else:
                        sample = ActivitySample(t, None, None)
                    yield ("activity", sample)
                    yield (
                        "truth",
                        Truth(
                            t,
                            present=ph.kind not in (Kind.AWAY, Kind.LOCKED),
                            active=ph.kind in (Kind.WORK, Kind.FATIGUE),
                            fatigue=ph.kind is Kind.FATIGUE
                            and (ph.style is None or ph.style.is_fatigue),
                            label=ph.label or ph.kind.value,
                        ),
                    )
                    yield ("tick", t)
                    next_second += 1.0
                t += dt


@dataclass
class Run:
    outputs: list[EngineOutput]
    truth: list[Truth]


def drive(engine: HumanStateEngine, items: Iterator[Item] | Generator) -> Run:
    """Feed a generated sequence to the engine the way the app does: camera
    presence and confirmed absence come from the real ``PresenceTracker``;
    one tick per second."""
    bus = EventBus()
    tracker = PresenceTracker(bus)
    tracker.attach()
    bus.subscribe(PresenceChanged, lambda e: engine.on_camera_presence(e.current))
    camera = CameraState.DISABLED
    run = Run([], [])
    for kind, payload in items:
        if kind == "obs":
            assert isinstance(payload, PerceptionObservation)
            bus.publish(payload)
            engine.on_observation(payload)
            engine.on_camera_absence(tracker.absence_confirmed)
        elif kind == "activity":
            assert isinstance(payload, ActivitySample)
            engine.on_activity(payload)
        elif kind == "camera":
            assert isinstance(payload, CameraState)
            bus.publish(CameraStateChanged(camera, payload))
            engine.on_camera_state(payload)
            camera = payload
        elif kind == "system":
            assert isinstance(payload, SystemEvent)
            engine.on_system(payload)
        elif kind == "truth":
            assert isinstance(payload, Truth)
            run.truth.append(payload)
        elif kind == "tick":
            assert isinstance(payload, float)
            run.outputs.append(engine.tick(payload))
    tracker.detach()
    return run
