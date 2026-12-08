"""Reliability assessment and the single-frame pipeline, with synthetic landmarks."""

from __future__ import annotations

import pytest

from moyena.perception.events import PerceptionObservation
from moyena.perception.pipeline import PerceptionPipeline
from moyena.perception.schema import CapturedFrame, LandmarkResult, ObservationStatus
from tests.conftest import FakeClock
from tests.synthetic import FakeExtractor, frame, make_face, result

S = ObservationStatus


def pipeline_for(
    results: list[LandmarkResult], clock: FakeClock
) -> tuple[PerceptionPipeline, FakeExtractor]:
    ex = FakeExtractor(lambda n: results[min(n, len(results) - 1)])
    return PerceptionPipeline(ex, clock=clock), ex


def captured(clock: FakeClock, n: int = 1, age: float = 0.0) -> CapturedFrame:
    return CapturedFrame(frame(n), clock.now - age, n)


@pytest.mark.parametrize(
    ("res", "status", "count"),
    [
        (result(), S.NO_FACE, 0),
        (result(make_face(), make_face(cx=0.2)), S.MULTIPLE_FACES, 2),
        (result(make_face(yaw=70)), S.POOR_TRACKING, 1),
        (result(make_face()), S.VALID, 1),
    ],
)
def test_status_classification(
    clock: FakeClock, res: LandmarkResult, status: ObservationStatus, count: int
) -> None:
    p, _ = pipeline_for([res], clock)
    obs = p.process(captured(clock))
    assert obs.status is status
    assert obs.face_count == count
    assert (obs.features is not None) is (status is S.VALID)
    assert (obs.temporal is not None) is (status is S.VALID)


def test_stale_frame_is_rejected_before_inference(clock: FakeClock) -> None:
    p, ex = pipeline_for([result(make_face())], clock)
    obs = p.process(captured(clock, age=1.0))
    assert obs.status is S.STALE
    assert ex.calls == 0


def test_observation_cannot_carry_features_unless_valid() -> None:
    with pytest.raises(ValueError, match="VALID"):
        PerceptionObservation(S.VALID, 0.0)


def test_lost_face_never_reuses_closed_eye_state(clock: FakeClock) -> None:
    """The legacy bug: closed eyes, then nobody in view. Every observation while
    the face is missing must be NO_FACE with no measurements, and the closure
    must restart from zero when a face returns."""
    script = [result(make_face(ear=0.30))] * 20 + [result(make_face(ear=0.05))] * 30
    script += [result()] * 60 + [result(make_face(ear=0.05))]
    p, _ = pipeline_for(script, clock)
    seen: list[PerceptionObservation] = []
    for n in range(len(script)):
        clock.advance(1 / 30)
        seen.append(p.process(captured(clock, n)))
    closing = seen[49]
    assert closing.temporal is not None and closing.temporal.eye_closure_duration > 0.9
    for obs in seen[50:110]:
        assert obs.status is S.NO_FACE
        assert obs.features is None and obs.temporal is None
    back = seen[110]
    assert back.temporal is not None
    assert back.temporal.eye_closure_duration == 0.0


def test_missing_frame_and_camera_loss_interrupt_continuity(clock: FakeClock) -> None:
    p, _ = pipeline_for([result(make_face(ear=0.05))], clock)
    for n in range(10):
        clock.advance(1 / 30)
        p.process(captured(clock, n))
    assert p.missing_frame(clock.now).status is S.MISSING_FRAME
    clock.advance(1 / 30)
    obs = p.process(captured(clock, 11))
    assert obs.temporal is not None and obs.temporal.eye_closure_duration == 0.0
    assert p.camera_lost(clock.now).status is S.CAMERA_UNAVAILABLE


def test_latency_and_timestamps_are_reported(clock: FakeClock) -> None:
    p, ex = pipeline_for([result(make_face())], clock)
    obs = p.process(captured(clock, 3, age=0.05))
    assert obs.latency == pytest.approx(0.05)
    assert obs.sequence == 3
    assert ex.timestamps == [int((clock.now - 0.05) * 1000)]


def test_close_releases_the_extractor(clock: FakeClock) -> None:
    p, ex = pipeline_for([result()], clock)
    p.close()
    assert ex.closed
