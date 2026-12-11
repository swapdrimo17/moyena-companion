"""In-memory personal baseline: what is normal for this person, this session.

Tracks typical open-eye EAR, typical blink rate and blink duration, and the
usual head orientation, so that later rules compare the person with
themselves rather than with population constants.

Rules:
* Learns only from reliable observations: a single well-tracked face, eye
  state measurable (not pose-gated), and not during or just after a closure
  longer than a blink.
* Blink rate is learned per complete minute, and only from minutes that were
  mostly observed and contained no prolonged closure.
* Learning pauses while fatigue evidence is elevated (``hold``), so the
  baseline does not drift towards the very behaviour it is compared with.
* Nothing is written to disk. ``reset()`` forgets everything; the engine calls
  it whenever the camera is turned off, and quitting forgets it too.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from statistics import median

from moyena.perception.events import PerceptionObservation
from moyena.perception.temporal import ClosureKind, EyeState
from moyena.state.evidence import WindowEvidence


class BaselineStatus(Enum):
    EMPTY = "empty"
    LEARNING = "learning"
    READY = "ready"


@dataclass(frozen=True, slots=True)
class BaselineConfig:
    min_quality: float = 0.7
    sample_interval: float = 0.2  # keep at most 5 open-eye samples per second
    open_ear_capacity: int = 3000  # about 10 minutes at the sample interval
    open_ear_min: int = 300  # about 60 s of open-eye observation
    blink_minutes_capacity: int = 30
    blink_minutes_min: int = 3
    minute_min_eye_seconds: float = 45.0
    blink_duration_capacity: int = 200
    pose_capacity: int = 3000
    freeze_after_closure: float = 10.0  # seconds after a slow/prolonged closure


@dataclass(frozen=True, slots=True)
class BaselineSnapshot:
    status: BaselineStatus
    open_ear: float | None
    open_ear_samples: int
    blink_rate: float | None  # blinks per minute
    blink_minutes: int
    blink_duration: float | None  # seconds
    pitch: float | None
    yaw: float | None
    frozen_reason: str | None


class PersonalBaseline:
    def __init__(self, config: BaselineConfig | None = None) -> None:
        self.config = config or BaselineConfig()
        c = self.config
        self._ear: deque[float] = deque(maxlen=c.open_ear_capacity)
        self._minutes: deque[float] = deque(maxlen=c.blink_minutes_capacity)
        self._durations: deque[float] = deque(maxlen=c.blink_duration_capacity)
        self._pitch: deque[float] = deque(maxlen=c.pose_capacity)
        self._yaw: deque[float] = deque(maxlen=c.pose_capacity)
        self.reset()

    def reset(self) -> None:
        for d in (self._ear, self._minutes, self._durations, self._pitch, self._yaw):
            d.clear()
        self._last_sample: float | None = None
        self._frozen_until: float | None = None
        self._frozen_reason: str | None = None
        self._last_minute: int | None = None
        self.hold: str | None = None  # set by the engine to pause learning

    def _paused(self, t: float) -> bool:
        return self.hold is not None or self._frozen(t)

    def _frozen(self, t: float) -> bool:
        return self._frozen_until is not None and t < self._frozen_until

    def add_observation(self, obs: PerceptionObservation) -> None:
        c = self.config
        tm, f = obs.temporal, obs.features
        if tm is None or f is None:
            return
        t = obs.timestamp
        for event in tm.closure_events:
            if event.kind is ClosureKind.BLINK and not self._paused(t):
                self._durations.append(event.duration)
            elif event.kind in (ClosureKind.SLOW, ClosureKind.PROLONGED):
                self._frozen_until = t + c.freeze_after_closure
                self._frozen_reason = f"{event.kind.value} eye closure"
        if tm.eye_state is EyeState.CLOSED and tm.eye_closure_duration > 0.5:
            self._frozen_until = t + c.freeze_after_closure
            self._frozen_reason = "eye closure in progress"
        if self._paused(t) or (obs.quality or 0.0) < c.min_quality:
            return
        if tm.eye_state is not EyeState.OPEN:
            return  # closed or not measurable: neither is an open-eye sample
        if self._last_sample is not None and t - self._last_sample < c.sample_interval:
            return
        self._last_sample = t
        self._ear.append(f.eye_openness)
        if f.head_pose is not None:
            self._pitch.append(f.head_pose.pitch)
            self._yaw.append(f.head_pose.yaw)

    def add_minute(self, now: float, minute: WindowEvidence) -> None:
        """Offer the last 60 s window; learned at most once per minute."""
        index = int(now // 60)
        if self._last_minute == index:
            return
        self._last_minute = index
        if self._paused(now) or minute.prolonged_closures or minute.slow_closures:
            return
        if minute.eye_known_seconds < self.config.minute_min_eye_seconds:
            return
        if minute.blink_rate is not None:
            self._minutes.append(minute.blink_rate)

    def snapshot(self, now: float) -> BaselineSnapshot:
        c = self.config
        ear_ready = len(self._ear) >= c.open_ear_min
        blink_ready = len(self._minutes) >= c.blink_minutes_min
        if ear_ready and blink_ready:
            status = BaselineStatus.READY
        elif self._ear or self._minutes:
            status = BaselineStatus.LEARNING
        else:
            status = BaselineStatus.EMPTY
        return BaselineSnapshot(
            status=status,
            open_ear=median(self._ear) if ear_ready else None,
            open_ear_samples=len(self._ear),
            blink_rate=median(self._minutes) if blink_ready else None,
            blink_minutes=len(self._minutes),
            blink_duration=median(self._durations) if len(self._durations) >= 10 else None,
            pitch=median(self._pitch) if len(self._pitch) >= c.open_ear_min else None,
            yaw=median(self._yaw) if len(self._yaw) >= c.open_ear_min else None,
            frozen_reason=self.hold or (self._frozen_reason if self._frozen(now) else None),
        )
