"""Camera obstruction and low-light handling (Phase 2.1, A2)."""

from __future__ import annotations

import numpy as np
import pytest

from moyena.perception.frame_quality import (
    FrameCondition,
    FrameQualityConfig,
    ObstructionDetector,
    classify,
    frame_stats,
)
from moyena.perception.pipeline import PerceptionPipeline
from moyena.perception.schema import CapturedFrame, Frame, ObservationStatus
from tests.conftest import FakeClock
from tests.synthetic import FakeExtractor, frame, result, uniform_frame

S = ObservationStatus
CFG = FrameQualityConfig()


def scene(brightness: float, seed: int = 1) -> Frame:
    """A structured scene (random blocks) scaled to a mean brightness."""
    rng = np.random.default_rng(seed)
    blocks = rng.uniform(0.3, 1.7, size=(12, 16, 3))
    img = np.kron(blocks, np.ones((40, 40, 1))) * brightness
    out: Frame = np.clip(img, 0, 255).astype(np.uint8)
    return out


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        (uniform_frame(3), FrameCondition.UNIFORM),  # lens cover, black
        (uniform_frame(3, noise=8.0), FrameCondition.UNIFORM),  # black + sensor noise
        (uniform_frame(120, noise=4.0), FrameCondition.UNIFORM),  # finger lit from behind
        (scene(120), FrameCondition.USABLE),
        (scene(18), FrameCondition.DARK),  # dim room: dark but structured
    ],
    ids=["black", "black-noisy", "grey-flat", "normal", "dim-room"],
)
def test_frame_classification(image: Frame, expected: FrameCondition) -> None:
    assert classify(frame_stats(image), CFG) is expected


def test_dark_is_not_obstructed() -> None:
    """A dark frame with structure must never count as a covered camera."""
    stats = frame_stats(scene(10))
    assert stats.brightness < CFG.dark_brightness
    assert classify(stats, CFG) is not FrameCondition.UNIFORM


def test_obstruction_needs_temporal_confirmation() -> None:
    d = ObstructionDetector(FrameQualityConfig(confirm_obstructed=1.0, confirm_clear=0.5))
    assert not d.update(0.0, FrameCondition.UNIFORM)
    assert not d.update(0.9, FrameCondition.UNIFORM)
    assert d.update(1.0, FrameCondition.UNIFORM)
    # One clear frame does not end it; half a second of clear frames does.
    assert d.update(1.1, FrameCondition.USABLE)
    assert d.update(1.2, FrameCondition.UNIFORM)
    assert d.update(1.3, FrameCondition.USABLE)
    assert not d.update(1.8, FrameCondition.DARK)


def test_a_brief_uniform_frame_does_not_confirm() -> None:
    d = ObstructionDetector()
    for i in range(10):
        d.update(i * 0.1, FrameCondition.UNIFORM if i % 3 == 0 else FrameCondition.USABLE)
    assert not d.obstructed


def run_frames(
    p: PerceptionPipeline, clock: FakeClock, image: Frame, seconds: float, start: int = 0
) -> list[ObservationStatus]:
    out = []
    n = start
    end = clock.now + seconds
    while clock.now <= end + 1e-9:
        out.append(p.process(CapturedFrame(image, clock.now, n)).status)
        n += 1
        clock.advance(1 / 30)
    return out


def test_pipeline_covered_camera(clock: FakeClock) -> None:
    ex = FakeExtractor(lambda _n: result())
    p = PerceptionPipeline(ex, clock=clock)
    statuses = run_frames(p, clock, uniform_frame(4, noise=5.0), 1.5)
    assert statuses[0] is S.UNUSABLE_FRAME
    assert statuses[-1] is S.CAMERA_OBSTRUCTED
    assert S.NO_FACE not in statuses  # never read as "nobody there"
    assert ex.calls == 0  # uniform frames skip the model


def test_pipeline_dark_room_without_face_is_low_light(clock: FakeClock) -> None:
    p = PerceptionPipeline(FakeExtractor(lambda _n: result()), clock=clock)
    assert run_frames(p, clock, scene(15), 0.2)[-1] is S.LOW_LIGHT
    assert run_frames(p, clock, frame(), 0.2)[-1] is S.NO_FACE


def test_observation_carries_only_aggregate_frame_numbers(clock: FakeClock) -> None:
    p = PerceptionPipeline(FakeExtractor(lambda _n: result()), clock=clock)
    obs = p.process(CapturedFrame(frame(), clock.now, 1))
    assert obs.frame_stats is not None
    assert set(obs.frame_stats.__slots__) == {"brightness", "contrast", "detail"}
