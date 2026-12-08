"""Turns per-frame measurements into time-based signals.

Tracks eye closure (with hysteresis), blinks, blink rate, continuous eye-closure
duration and mouth-opening duration over monotonic timestamps.

The central rule, which fixes the legacy drowsiness script's bug: only
consecutive *valid* samples build up durations. Any invalid observation, or a
gap between valid samples longer than ``max_gap``, calls ``interrupt()``, which
forgets the in-progress closure, mouth opening and half-seen blink. Missing data
therefore always reads as "unknown", never as "eyes closed for a long time".

Nothing here outlives the camera session: ``reset()`` on deactivation clears the
eye-openness baseline and counters, so no per-person profile is kept.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from moyena.perception.schema import FaceFeatures


@dataclass(frozen=True, slots=True)
class TemporalConfig:
    # Eye closure thresholds as fractions of the user's open-eye baseline. Closing
    # needs a lower value than re-opening (hysteresis), so noise near one
    # threshold does not produce phantom blinks.
    close_fraction: float = 0.65
    open_fraction: float = 0.80
    default_baseline: float = 0.28  # EAR used until enough samples are seen
    baseline_window: float = 30.0  # seconds of valid samples for the baseline
    baseline_min_samples: int = 15
    baseline_percentile: float = 90.0
    baseline_limits: tuple[float, float] = (0.15, 0.45)
    max_blink: float = 0.5  # closures longer than this are not blinks
    blink_rate_window: float = 60.0
    blink_rate_min_observed: float = 10.0  # need this much valid time for a rate
    mouth_open_threshold: float = 0.30
    mouth_close_threshold: float = 0.20
    max_gap: float = 0.3  # longer gaps between valid samples break continuity


@dataclass(frozen=True, slots=True)
class TemporalSnapshot:
    """Time-based signals after one valid sample."""

    eyes_closed: bool
    eye_closure_duration: float  # seconds of continuous closure, 0 when open
    blink_count: int  # blinks since the camera was activated
    blinks_per_minute: float | None  # None until enough valid time is observed
    last_blink_duration: float | None
    blink_completed: bool  # a blink finished on this sample
    mouth_open: bool
    mouth_open_duration: float
    eye_baseline: float


class TemporalProcessor:
    def __init__(self, config: TemporalConfig | None = None) -> None:
        self.config = config or TemporalConfig()
        self._open_samples: deque[tuple[float, float]] = deque()
        self._blinks: deque[float] = deque()
        self._observed: deque[tuple[float, float]] = deque()  # (end time, duration)
        self.reset()

    def reset(self) -> None:
        """Forget everything, including the baseline and blink count."""
        self._open_samples.clear()
        self._blinks.clear()
        self._observed.clear()
        self._blink_count = 0
        self._last_blink: float | None = None
        self.interrupt()

    def interrupt(self) -> None:
        """Tracking was lost: drop all continuity-dependent state."""
        self._last_t: float | None = None
        self._eyes_closed = False
        self._closed_since: float | None = None
        # A blink needs its start *and* end observed. Right after an
        # interruption the eyes may already be closing, so a closure is only
        # eligible to count as a blink once an open-eye sample has been seen.
        self._seen_open = False
        self._closure_onset_seen = False
        self._mouth_open = False
        self._mouth_since: float | None = None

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

    def update(self, t: float, features: FaceFeatures) -> TemporalSnapshot:
        """Add one valid sample taken at monotonic time ``t``."""
        c = self.config
        if self._last_t is not None and (t <= self._last_t or t - self._last_t > c.max_gap):
            # Out-of-order or too far apart: the two samples are not continuous.
            self.interrupt()
        if self._last_t is not None:
            self._observed.append((t, t - self._last_t))
        self._last_t = t
        self._prune(t)

        baseline = self.baseline
        ear = features.eye_openness
        blink_completed = False
        if self._eyes_closed:
            if ear >= baseline * c.open_fraction:
                assert self._closed_since is not None
                duration = t - self._closed_since
                self._eyes_closed = False
                self._closed_since = None
                if duration <= c.max_blink and self._closure_onset_seen:
                    self._blink_count += 1
                    self._blinks.append(t)
                    self._last_blink = duration
                    blink_completed = True
        elif ear <= baseline * c.close_fraction:
            self._eyes_closed = True
            self._closed_since = t
            self._closure_onset_seen = self._seen_open
        if not self._eyes_closed and ear >= baseline * c.open_fraction:
            self._open_samples.append((t, ear))
            self._seen_open = True

        mouth = features.mouth_openness
        if self._mouth_open and mouth < c.mouth_close_threshold:
            self._mouth_open, self._mouth_since = False, None
        elif not self._mouth_open and mouth > c.mouth_open_threshold:
            self._mouth_open, self._mouth_since = True, t

        return TemporalSnapshot(
            eyes_closed=self._eyes_closed,
            eye_closure_duration=t - self._closed_since if self._closed_since is not None else 0.0,
            blink_count=self._blink_count,
            blinks_per_minute=self.blinks_per_minute(),
            last_blink_duration=self._last_blink,
            blink_completed=blink_completed,
            mouth_open=self._mouth_open,
            mouth_open_duration=t - self._mouth_since if self._mouth_since is not None else 0.0,
            eye_baseline=baseline,
        )
