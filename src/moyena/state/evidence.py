"""Temporal evidence: bounded rolling windows over raw observations.

Observations are folded into one-second buckets (at most five minutes of them,
so memory is fixed). Each window summary (15 s, 60 s, 5 min) reports both what
was seen and how much of the window was actually observed.

Missing information is explicit and never counts against the user: a second
in which the camera was off, blocked or saw no usable face adds nothing to
``eye_known`` and so cannot lower a blink rate or raise a closure share. Rates
are ``None`` until enough of the window was observed.

All times are ``time.monotonic()`` seconds.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import ObservationStatus
from moyena.perception.temporal import ClosureEvent, ClosureKind, EyeState
from moyena.state.activity import ActivitySample

WINDOWS = (15, 60, 300)
MAX_OBSERVATION_STEP = 0.3  # longer gaps between frames are not counted as observed
MAX_ACTIVITY_STEP = 2.0  # activity polls are about 1 s apart
ACTIVE_INPUT_SECONDS = 5.0  # input within this counts as "actively using the computer"
LONG_MOUTH_OPENING = 1.5  # seconds; counted once per opening, not interpreted
# Degrees. Diagnostic only (no rule uses it). On the real Mac camera looking
# down reads as POSITIVE pitch: keyboard +2..+12, screen about -4..+1.
LOOKING_DOWN_PITCH = 5.0

# Bucket fields filled from the camera; the rest come from activity samples.
_CAMERA_FIELDS = (
    "camera",
    "valid",
    "face_seen",
    "no_face",
    "eye_known",
    "eye_closed",
    "looking_down",
    "blinks",
    "blink_time",
    "slow",
    "prolonged",
    "unknown_closures",
    "long_mouth",
    "pitch_sum",
    "yaw_sum",
    "pose_n",
)

_FACE_SEEN = (
    ObservationStatus.VALID,
    ObservationStatus.POOR_TRACKING,
    ObservationStatus.MULTIPLE_FACES,
)


@dataclass(slots=True)
class _Bucket:
    second: int
    camera: float = 0.0  # seconds with the camera delivering observations
    valid: float = 0.0  # seconds with one well-tracked face
    face_seen: float = 0.0
    no_face: float = 0.0
    eye_known: float = 0.0  # seconds with eye state OPEN or CLOSED
    eye_closed: float = 0.0
    looking_down: float = 0.0
    blinks: int = 0
    blink_time: float = 0.0
    slow: int = 0
    prolonged: int = 0
    unknown_closures: int = 0
    long_mouth: int = 0
    pitch_sum: float = 0.0
    yaw_sum: float = 0.0
    pose_n: int = 0
    activity_known: float = 0.0
    input_active: float = 0.0


@dataclass(frozen=True, slots=True)
class WindowEvidence:
    """Evidence over the last ``length`` seconds."""

    length: int
    observed_span: float  # seconds of this window since the engine started
    camera_coverage: float  # share of span with camera observations
    visual_coverage: float  # share of span with a valid, measurable face
    face_seen_coverage: float
    eye_known_seconds: float
    eye_closed_share: float | None  # of eye-known time
    blinks: int
    blink_rate: float | None  # per minute of eye-known time; None if too little
    mean_blink_duration: float | None
    slow_closures: int
    prolonged_closures: int
    unknown_closures: int
    long_mouth_openings: int
    mean_pitch: float | None
    mean_yaw: float | None
    looking_down_share: float | None  # of valid-face time
    activity_coverage: float
    input_active_share: float | None  # of activity-known time


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    timestamp: float
    windows: dict[int, WindowEvidence]
    idle_seconds: float | None  # latest reading; None if unknown
    seconds_since_input: float | None  # idle time adjusted to ``timestamp``
    last_visual_observation: float | None  # monotonic time of the last VALID frame


class EvidenceAggregator:
    def __init__(
        self,
        *,
        min_rate_fraction: float = 0.5,
        min_rate_seconds: float = 10.0,
        windows: tuple[int, ...] = WINDOWS,
    ) -> None:
        if not set(WINDOWS) <= set(windows):
            raise ValueError(f"windows must include {WINDOWS}")
        self.windows = tuple(sorted(windows))
        self.min_rate_fraction = min_rate_fraction
        self.min_rate_seconds = min_rate_seconds
        self._buckets: deque[_Bucket] = deque()
        self.reset()

    def reset(self) -> None:
        self._buckets.clear()
        self._started: float | None = None
        self._last_obs: float | None = None
        self._last_valid: float | None = None
        self._mouth_counted = False
        self._last_activity: ActivitySample | None = None
        self._last_activity_t: float | None = None

    def clear_camera(self) -> None:
        """Forget everything the camera contributed (the camera was turned
        off). Activity evidence is kept, so idle-time rules keep working."""
        for b in self._buckets:
            for name in _CAMERA_FIELDS:
                setattr(b, name, type(getattr(b, name))())
        self._last_obs = None
        self._last_valid = None
        self._mouth_counted = False

    def discontinuity(self) -> None:
        """Forget continuity (for example after sleep); keep collected buckets."""
        self._last_obs = None
        self._last_activity_t = None
        self._mouth_counted = False

    # -- ingestion ---------------------------------------------------------

    def _bucket(self, t: float) -> _Bucket:
        if self._started is None:
            self._started = t
        second = math.floor(t)
        if not self._buckets or self._buckets[-1].second < second:
            self._buckets.append(_Bucket(second))
        elif self._buckets[-1].second > second:
            # Out-of-order sample: attribute it to the newest bucket.
            return self._buckets[-1]
        while self._buckets and second - self._buckets[0].second >= self.windows[-1]:
            self._buckets.popleft()
        return self._buckets[-1]

    def add_observation(self, obs: PerceptionObservation) -> None:
        t = obs.timestamp
        step = 0.0
        if self._last_obs is not None and 0.0 < t - self._last_obs <= MAX_OBSERVATION_STEP:
            step = t - self._last_obs
        self._last_obs = t
        if obs.status in (ObservationStatus.CAMERA_DISABLED, ObservationStatus.CAMERA_UNAVAILABLE):
            self._last_obs = None
            self._mouth_counted = False
            return
        b = self._bucket(t)
        b.camera += step
        if obs.status in _FACE_SEEN:
            b.face_seen += step
        elif obs.status is ObservationStatus.NO_FACE:
            b.no_face += step
        tm, f = obs.temporal, obs.features
        if tm is None or f is None:
            self._mouth_counted = False
            return
        self._last_valid = t
        b.valid += step
        _count_closures(b, tm.closure_events)
        if tm.eye_state is not EyeState.UNKNOWN:
            b.eye_known += step
            if tm.eye_state is EyeState.CLOSED:
                b.eye_closed += step
        self._mouth(b, tm.mouth_open, tm.mouth_open_duration)
        pose = f.head_pose
        if pose is not None:
            b.pitch_sum += pose.pitch
            b.yaw_sum += pose.yaw
            b.pose_n += 1
            if pose.pitch > LOOKING_DOWN_PITCH:
                b.looking_down += step

    def _mouth(self, b: _Bucket, is_open: bool, duration: float) -> None:
        """Count each long mouth opening once, when it crosses the threshold."""
        if not is_open:
            self._mouth_counted = False
        elif duration >= LONG_MOUTH_OPENING and not self._mouth_counted:
            b.long_mouth += 1
            self._mouth_counted = True

    def add_activity(self, sample: ActivitySample) -> None:
        t = sample.timestamp
        step = 0.0
        if (
            self._last_activity_t is not None
            and 0.0 < t - self._last_activity_t <= MAX_ACTIVITY_STEP
        ):
            step = t - self._last_activity_t
        self._last_activity_t = t
        self._last_activity = sample
        if sample.idle_seconds is None:
            return
        b = self._bucket(t)
        b.activity_known += step
        if sample.idle_seconds <= ACTIVE_INPUT_SECONDS:
            b.input_active += step

    # -- summaries ---------------------------------------------------------

    def _window(self, now: float, length: int) -> WindowEvidence:
        first = math.floor(now) - length + 1
        sel = [b for b in self._buckets if b.second >= first]
        span = 0.0 if self._started is None else min(float(length), max(0.0, now - self._started))
        total = _Bucket(first)
        for b in sel:
            for name in _Bucket.__slots__:
                if name != "second":
                    setattr(total, name, getattr(total, name) + getattr(b, name))
        need = max(self.min_rate_seconds, self.min_rate_fraction * length)
        known = total.eye_known
        return WindowEvidence(
            length=length,
            observed_span=round(span, 2),
            camera_coverage=_share(total.camera, span),
            visual_coverage=_share(total.valid, span),
            face_seen_coverage=_share(total.face_seen, span),
            eye_known_seconds=round(known, 2),
            eye_closed_share=total.eye_closed / known if known > 0 else None,
            blinks=total.blinks,
            blink_rate=total.blinks * 60.0 / known if known >= need else None,
            mean_blink_duration=total.blink_time / total.blinks if total.blinks else None,
            slow_closures=total.slow,
            prolonged_closures=total.prolonged,
            unknown_closures=total.unknown_closures,
            long_mouth_openings=total.long_mouth,
            mean_pitch=total.pitch_sum / total.pose_n if total.pose_n else None,
            mean_yaw=total.yaw_sum / total.pose_n if total.pose_n else None,
            looking_down_share=total.looking_down / total.valid if total.valid > 0 else None,
            activity_coverage=_share(total.activity_known, span),
            input_active_share=(
                total.input_active / total.activity_known if total.activity_known > 0 else None
            ),
        )

    def snapshot(self, now: float) -> EvidenceSnapshot:
        a = self._last_activity
        idle = a.idle_seconds if a is not None else None
        since_input = None
        if a is not None and a.idle_seconds is not None and now - a.timestamp <= 5.0:
            since_input = a.idle_seconds + max(0.0, now - a.timestamp)
        return EvidenceSnapshot(
            timestamp=now,
            windows={w: self._window(now, w) for w in self.windows},
            idle_seconds=idle,
            seconds_since_input=since_input,
            last_visual_observation=self._last_valid,
        )


def _count_closures(b: _Bucket, events: tuple[ClosureEvent, ...]) -> None:
    for event in events:
        if event.kind is ClosureKind.BLINK:
            b.blinks += 1
            b.blink_time += event.duration
        elif event.kind is ClosureKind.SLOW:
            b.slow += 1
        elif event.kind is ClosureKind.PROLONGED:
            b.prolonged += 1
        else:
            b.unknown_closures += 1


def _share(part: float, whole: float) -> float:
    return round(min(part / whole, 1.0), 4) if whole > 0 else 0.0
