"""Turns per-frame measurements into time-based signals.

Tracks eye state (with hysteresis), eye-closure events, blink rate and
mouth-opening duration over monotonic timestamps.

Two rules keep missing or untrustworthy data from looking like closed eyes:

* Only consecutive *valid* samples build up durations. Any invalid observation,
  or a gap between valid samples longer than ``max_gap``, calls ``interrupt()``.
  A closure that was in progress is then finished as an UNKNOWN closure event
  with the duration actually observed; it never becomes a blink.
* Head pose gates the eye measurement. When the head is turned or pitched
  down too far, eyelids are foreshortened and the eye aspect ratio (EAR) drops
  although the eyes are open. Eye state is then UNKNOWN, not CLOSED. The raw
  EAR is still reported in the features; only its interpretation is withheld.

Closure categories (provisional engineering thresholds, not medical ones):
BLINK up to ``max_blink`` (0.5 s), SLOW up to ``max_slow_closure`` (1 s),
PROLONGED above that, and UNKNOWN when the start or end was not observed.

Nothing here outlives the camera session: ``reset()`` on deactivation clears the
eye-openness baseline and counters, so no per-person profile is kept.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum

import numpy as np

from moyena.perception.schema import FaceFeatures, HeadPose

_EPS = 1e-6  # timestamps are floats; a closure of exactly 0.5 s is a blink


class EyeState(Enum):
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"  # measured, but the measurement cannot be interpreted


class ClosureKind(Enum):
    BLINK = "blink"  # <= 0.5 s, start and end observed
    SLOW = "slow"  # > 0.5 s and <= 1 s, start and end observed
    PROLONGED = "prolonged"  # > 1 s, start and end observed
    UNKNOWN = "unknown"  # start or end not observed; duration is a lower bound


@dataclass(frozen=True, slots=True)
class ClosureEvent:
    kind: ClosureKind
    duration: float  # seconds actually observed closed
    ended_at: float  # monotonic time the closure ended or was cut off
    reason: str  # "completed", or why the event is UNKNOWN


@dataclass(frozen=True, slots=True)
class TemporalConfig:
    # Eye closure thresholds as fractions of the user's open-eye baseline. Closing
    # needs a lower value than re-opening (hysteresis), so noise near one
    # threshold does not produce phantom blinks.
    # Tuned on the first real labelled session (Phase 2.1, exploratory, one
    # person): open ~0.29, looking at the keyboard ~0.15-0.20, closed ~0.02.
    # The earlier 0.65 cut-off sat inside the looking-down range.
    close_fraction: float = 0.40
    open_fraction: float = 0.55
    default_baseline: float = 0.28  # EAR used until enough samples are seen
    baseline_window: float = 30.0  # seconds of valid samples for the baseline
    baseline_min_samples: int = 15
    baseline_percentile: float = 90.0
    baseline_limits: tuple[float, float] = (0.15, 0.45)
    max_blink: float = 0.5  # closures up to this long are blinks
    max_slow_closure: float = 1.0  # longer closures are prolonged
    blink_rate_window: float = 60.0
    blink_rate_min_observed: float = 10.0  # need this much valid time for a rate
    mouth_open_threshold: float = 0.30
    mouth_close_threshold: float = 0.20
    max_gap: float = 0.3  # longer gaps between valid samples break continuity
    # Head-pose gate for eye state, in degrees, with hysteresis. Measured on a
    # real Mac camera, pitch is POSITIVE when looking down (keyboard +2..+12°).
    # The gate is a safety net for steep tilts only; the closure threshold
    # above is what separates looking down from closed eyes. ``None``
    # disables that part of the gate.
    eye_gate_pitch_down: float | None = 15.0
    eye_gate_pitch_release: float = 12.0
    eye_gate_yaw: float | None = 25.0
    eye_gate_yaw_release: float = 20.0


@dataclass(frozen=True, slots=True)
class TemporalSnapshot:
    """Time-based signals after one valid sample."""

    eye_state: EyeState
    eye_state_reason: str | None  # why eye state is UNKNOWN, if it is
    eye_closure_duration: float  # seconds of continuous closure, 0 when not closed
    blink_count: int  # completed blinks since the camera was activated
    slow_closure_count: int
    prolonged_closure_count: int
    unknown_closure_count: int
    blinks_per_minute: float | None  # None until enough eye-measurable time
    last_blink_duration: float | None
    blink_completed: bool  # a blink finished on this sample
    closure_events: tuple[ClosureEvent, ...]  # closures finalised since the last sample
    mouth_open: bool
    mouth_open_duration: float
    eye_baseline: float

    @property
    def eyes_closed(self) -> bool:
        return self.eye_state is EyeState.CLOSED


class TemporalProcessor:
    def __init__(self, config: TemporalConfig | None = None) -> None:
        self.config = config or TemporalConfig()
        self._open_samples: deque[tuple[float, float]] = deque()
        self._blinks: deque[float] = deque()
        self._observed: deque[tuple[float, float]] = deque()  # (end time, duration)
        self._pending: list[ClosureEvent] = []
        self.reset()

    def reset(self) -> None:
        """Forget everything, including the baseline and counters."""
        self._open_samples.clear()
        self._blinks.clear()
        self._observed.clear()
        self._counts = dict.fromkeys(ClosureKind, 0)
        self._last_blink: float | None = None
        self._closed_since: float | None = None
        self.interrupt()
        self._pending.clear()

    def interrupt(self, reason: str = "tracking lost") -> None:
        """Tracking was lost: drop all continuity-dependent state."""
        self._interrupt_eyes(reason)
        self._last_t: float | None = None
        self._gated = False
        self._mouth_open = False
        self._mouth_since: float | None = None

    def _interrupt_eyes(self, reason: str) -> None:
        """Eye measurement is no longer continuous. A closure in progress ends as
        UNKNOWN with the duration observed so far."""
        if self._closed_since is not None and self._last_t is not None:
            self._finish(
                ClosureKind.UNKNOWN, self._last_t - self._closed_since, self._last_t, reason
            )
        self._eyes_closed = False
        self._closed_since = None
        # A closure only counts as complete when its start was seen, which
        # needs an open-eye sample first.
        self._seen_open = False
        self._closure_onset_seen = False

    def _finish(self, kind: ClosureKind, duration: float, at: float, reason: str) -> None:
        self._counts[kind] += 1
        self._pending.append(ClosureEvent(kind, duration, at, reason))

    @property
    def baseline(self) -> float:
        c = self.config
        if len(self._open_samples) < c.baseline_min_samples:
            return c.default_baseline
        values = np.fromiter((v for _, v in self._open_samples), dtype=np.float64)
        lo, hi = c.baseline_limits
        return float(min(max(np.percentile(values, c.baseline_percentile), lo), hi))

    def _prune(self, now: float) -> None:
        c = self.config
        while self._open_samples and now - self._open_samples[0][0] > c.baseline_window:
            self._open_samples.popleft()
        while self._blinks and now - self._blinks[0] > c.blink_rate_window:
            self._blinks.popleft()
        while self._observed and now - self._observed[0][0] > c.blink_rate_window:
            self._observed.popleft()

    def blinks_per_minute(self) -> float | None:
        observed = sum(d for _, d in self._observed)
        if observed < self.config.blink_rate_min_observed:
            return None
        return len(self._blinks) * 60.0 / observed

    def _gate(self, pose: HeadPose | None) -> str | None:
        """Why the eye measurement cannot be interpreted, or None if it can.
        Hysteresis: once gated, the pose must come back past the release angle."""
        c = self.config
        if pose is None:
            return None  # no pose estimate: no evidence that the pose is bad
        reason = None
        if c.eye_gate_pitch_down is not None:
            limit = c.eye_gate_pitch_release if self._gated else c.eye_gate_pitch_down
            if pose.pitch > limit:
                reason = f"looking down ({pose.pitch:.0f}°)"
        if reason is None and c.eye_gate_yaw is not None:
            limit = c.eye_gate_yaw_release if self._gated else c.eye_gate_yaw
            if abs(pose.yaw) > limit:
                reason = f"head turned ({pose.yaw:.0f}°)"
        self._gated = reason is not None
        return reason

    def update(self, t: float, features: FaceFeatures) -> TemporalSnapshot:
        """Add one valid sample taken at monotonic time ``t``."""
        c = self.config
        if self._last_t is not None and (t <= self._last_t or t - self._last_t > c.max_gap):
            # Out-of-order or too far apart: the two samples are not continuous.
            self.interrupt("gap between samples")
        gate = self._gate(features.head_pose)
        if gate is not None:
            self._interrupt_eyes("head pose")
        elif self._last_t is not None:
            self._observed.append((t, t - self._last_t))
        self._last_t = t
        self._prune(t)

        baseline = self.baseline
        blink_completed = False
        if gate is None:
            blink_completed = self._update_eyes(t, features.eye_openness, baseline)
        self._update_mouth(t, features.mouth_openness)

        events = tuple(self._pending)
        self._pending.clear()
        if gate is not None:
            state = EyeState.UNKNOWN
        else:
            state = EyeState.CLOSED if self._eyes_closed else EyeState.OPEN
        return TemporalSnapshot(
            eye_state=state,
            eye_state_reason=gate,
            eye_closure_duration=t - self._closed_since if self._closed_since is not None else 0.0,
            blink_count=self._counts[ClosureKind.BLINK],
            slow_closure_count=self._counts[ClosureKind.SLOW],
            prolonged_closure_count=self._counts[ClosureKind.PROLONGED],
            unknown_closure_count=self._counts[ClosureKind.UNKNOWN],
            blinks_per_minute=self.blinks_per_minute(),
            last_blink_duration=self._last_blink,
            blink_completed=blink_completed,
            closure_events=events,
            mouth_open=self._mouth_open,
            mouth_open_duration=t - self._mouth_since if self._mouth_since is not None else 0.0,
            eye_baseline=baseline,
        )

    def _update_eyes(self, t: float, ear: float, baseline: float) -> bool:
        """Advance the eye state machine. Returns True when a blink completed."""
        c = self.config
        blink_completed = False
        if self._eyes_closed:
            if ear >= baseline * c.open_fraction:
                assert self._closed_since is not None
                duration = t - self._closed_since
                self._eyes_closed = False
                self._closed_since = None
                if not self._closure_onset_seen:
                    self._finish(ClosureKind.UNKNOWN, duration, t, "start not observed")
                elif duration <= c.max_blink + _EPS:
                    self._finish(ClosureKind.BLINK, duration, t, "completed")
                    self._blinks.append(t)
                    self._last_blink = duration
                    blink_completed = True
                elif duration <= c.max_slow_closure + _EPS:
                    self._finish(ClosureKind.SLOW, duration, t, "completed")
                else:
                    self._finish(ClosureKind.PROLONGED, duration, t, "completed")
        elif ear <= baseline * c.close_fraction:
            self._eyes_closed = True
            self._closed_since = t
            self._closure_onset_seen = self._seen_open
        if not self._eyes_closed and ear >= baseline * c.open_fraction:
            self._open_samples.append((t, ear))
            self._seen_open = True
        return blink_completed

    def _update_mouth(self, t: float, mouth: float) -> None:
        c = self.config
        if self._mouth_open and mouth < c.mouth_close_threshold:
            self._mouth_open, self._mouth_since = False, None
        elif not self._mouth_open and mouth > c.mouth_open_threshold:
            self._mouth_open, self._mouth_since = True, t
