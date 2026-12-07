"""Single-threaded processing of one frame into one observation.

Frame -> landmark extraction -> feature extraction -> reliability assessment
-> temporal processing. The pipeline owns the temporal state, so it must only
ever be used from one thread (the inference worker).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from moyena.perception.events import PerceptionObservation
from moyena.perception.landmarks import LandmarkExtractor
from moyena.perception.reliability import ReliabilityAssessor
from moyena.perception.schema import CapturedFrame, ObservationStatus
from moyena.perception.temporal import TemporalProcessor

Clock = Callable[[], float]


class PerceptionPipeline:
    def __init__(
        self,
        extractor: LandmarkExtractor,
        *,
        assessor: ReliabilityAssessor | None = None,
        temporal: TemporalProcessor | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self.extractor = extractor
        self.assessor = assessor or ReliabilityAssessor()
        self.temporal = temporal or TemporalProcessor()
        self._clock = clock

    def process(self, frame: CapturedFrame) -> PerceptionObservation:
        start = self._clock()
        if self.assessor.is_stale(start - frame.timestamp):
            self.temporal.interrupt()
            return PerceptionObservation(
                ObservationStatus.STALE, frame.timestamp, sequence=frame.sequence
            )
        result = self.extractor.detect(frame.image, int(frame.timestamp * 1000))
        inferred = self._clock()
        verdict = self.assessor.assess(result)
        temporal = None
        if verdict.status is ObservationStatus.VALID:
            assert verdict.features is not None
            temporal = self.temporal.update(frame.timestamp, verdict.features)
        else:
            self.temporal.interrupt()
        done = self._clock()
        return PerceptionObservation(
            verdict.status,
            frame.timestamp,
            face_count=verdict.face_count,
            features=verdict.features,
            temporal=temporal,
            quality=verdict.quality,
            latency=done - frame.timestamp,
            inference_time=inferred - start,
            sequence=frame.sequence,
        )

    def missing_frame(self, timestamp: float) -> PerceptionObservation:
        self.temporal.interrupt()
        return PerceptionObservation(ObservationStatus.MISSING_FRAME, timestamp)

    def camera_lost(self, timestamp: float) -> PerceptionObservation:
        self.temporal.interrupt()
        return PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, timestamp)

    def close(self) -> None:
        self.temporal.reset()
        self.extractor.close()
