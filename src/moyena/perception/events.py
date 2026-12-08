"""Typed events published by the perception subsystem.

They are published on the UI thread (the Qt bridge hands them over from the
worker threads), like every other event on the bus.
"""

from __future__ import annotations

from dataclasses import dataclass

from moyena.core.events import Event
from moyena.perception.frame_quality import FrameStats
from moyena.perception.schema import CameraState, FaceFeatures, ObservationStatus
from moyena.perception.temporal import TemporalSnapshot


@dataclass(frozen=True, slots=True)
class PerceptionObservation(Event):
    """One perception update.

    ``features`` and ``temporal`` are set only when ``status`` is VALID. Any
    other status means "unknown": consumers must not reuse an earlier valid
    observation in its place.
    """

    status: ObservationStatus
    timestamp: float  # monotonic capture time of the frame, or when the state arose
    face_count: int = 0
    features: FaceFeatures | None = None
    temporal: TemporalSnapshot | None = None
    quality: float | None = None  # tracking quality of the single face, if any
    latency: float | None = None  # capture to end of processing, seconds
    inference_time: float | None = None  # landmark model time only, seconds
    sequence: int | None = None  # camera frame number in this session
    frame_stats: FrameStats | None = None  # whole-frame brightness/contrast/detail

    def __post_init__(self) -> None:
        valid = self.status is ObservationStatus.VALID
        if valid != (self.features is not None) or valid != (self.temporal is not None):
            raise ValueError("features and temporal must be set exactly when status is VALID")

    @property
    def is_valid(self) -> bool:
        return self.status is ObservationStatus.VALID


@dataclass(frozen=True, slots=True)
class CameraStateChanged(Event):
    previous: CameraState
    current: CameraState
    detail: str = ""
    init_seconds: float | None = None  # open to first frame, when becoming ACTIVE
