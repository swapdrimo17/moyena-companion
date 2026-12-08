"""Decides whether a frame's measurements can be trusted.

The order of checks matters: a frame that is too old is rejected before any
face logic, and measurements are only computed for exactly one face.
"""

from __future__ import annotations

from dataclasses import dataclass

from moyena.perception.features import extract_features
from moyena.perception.schema import FaceFeatures, LandmarkResult, ObservationStatus


@dataclass(frozen=True, slots=True)
class ReliabilityConfig:
    max_frame_age: float = 0.25  # seconds from capture to processing start
    min_quality: float = 0.5


@dataclass(frozen=True, slots=True)
class Assessment:
    status: ObservationStatus
    face_count: int = 0
    features: FaceFeatures | None = None
    quality: float | None = None


class ReliabilityAssessor:
    def __init__(self, config: ReliabilityConfig | None = None) -> None:
        self.config = config or ReliabilityConfig()

    def is_stale(self, frame_age: float) -> bool:
        return frame_age > self.config.max_frame_age

    def assess(self, result: LandmarkResult) -> Assessment:
        count = len(result.faces)
        if count == 0:
            return Assessment(ObservationStatus.NO_FACE)
        if count > 1:
            # We cannot tell which face is the user, so nothing is measured.
            return Assessment(ObservationStatus.MULTIPLE_FACES, face_count=count)
        try:
            features = extract_features(result.faces[0], result.frame_width, result.frame_height)
        except ValueError:
            return Assessment(ObservationStatus.POOR_TRACKING, face_count=1)
        if features.tracking_quality < self.config.min_quality:
            return Assessment(
                ObservationStatus.POOR_TRACKING, face_count=1, quality=features.tracking_quality
            )
        return Assessment(
            ObservationStatus.VALID,
            face_count=1,
            features=features,
            quality=features.tracking_quality,
        )
