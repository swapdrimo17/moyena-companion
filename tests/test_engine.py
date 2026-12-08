"""Worker threads, camera lifecycle, disconnection and recovery, with fakes."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import pytest

from moyena.perception.camera import OpenOutcome
from moyena.perception.engine import EngineConfig, PerceptionEngine
from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import CameraState, ObservationStatus
from tests.synthetic import FakeCamera, FakeExtractor

FAST = EngineConfig(
    failures_before_reconnect=3, reconnect_delays=(0.02, 0.04), join_timeout=2.0, take_timeout=0.05
)


class Sink:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.observations: list[PerceptionObservation] = []
        self.states: list[CameraState] = []
        self.init_seconds: list[float] = []
        self.threads: set[str] = set()

    def observation(self, observation: PerceptionObservation) -> None:
        with self.lock:
            self.threads.add(threading.current_thread().name)
            self.observations.append(observation)

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None:
        with self.lock:
            self.states.append(current)
            if init_seconds is not None:
                self.init_seconds.append(init_seconds)

    def statuses(self) -> list[ObservationStatus]:
        with self.lock:
            return [o.status for o in self.observations]


def wait_for(cond: Callable[[], bool], timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def perception_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("moyena-")]


@pytest.fixture(autouse=True)
def no_leaked_threads() -> Iterator[None]:
    yield
    assert perception_threads() == []


def make(
    camera: FakeCamera | None = None, extractor: FakeExtractor | None = None
) -> tuple[PerceptionEngine, FakeCamera, FakeExtractor, Sink]:
    cam = camera or FakeCamera()
    ex = extractor or FakeExtractor()
    sink = Sink()
    return PerceptionEngine(lambda: cam, lambda: ex, sink, config=FAST), cam, ex, sink


def test_start_delivers_observations_and_stop_releases_everything() -> None:
    engine, cam, ex, sink = make()
    engine.start()
    wait_for(lambda: ObservationStatus.VALID in sink.statuses())
    assert engine.state is CameraState.ACTIVE
    assert sink.states[:2] == [CameraState.STARTING, CameraState.ACTIVE]
    assert sink.init_seconds and sink.init_seconds[0] >= 0
    assert engine.stop() is True
    assert engine.state is CameraState.DISABLED
    assert cam.release_calls == 1 and not cam.is_open
    assert ex.closed
    assert not engine.running
    # The camera was only touched from the capture thread.
    assert cam.threads == {"moyena-capture"}
    assert sink.threads == {"moyena-inference"}


def test_start_twice_does_not_start_a_second_set_of_workers() -> None:
    engine, cam, _, _ = make()
    engine.start()
    engine.start()
    assert len(perception_threads()) == 2
    engine.stop()
    assert cam.open_calls == 1


def test_inference_never_overlaps_and_slow_inference_drops_frames() -> None:
    engine, _, ex, _ = make(extractor=FakeExtractor(delay=0.03))
    engine.start()
    wait_for(lambda: ex.calls >= 5)
    engine.stop()
    stats = engine.stats()
    assert ex.max_concurrent == 1
    assert stats.frames_dropped > 0  # frames arrive every 5 ms, inference takes 30 ms
    assert stats.frames_processed <= stats.frames_captured


def test_permission_denied_reports_once_and_stops_without_retrying() -> None:
    engine, cam, _, sink = make(FakeCamera(opens=[OpenOutcome.PERMISSION_DENIED]))
    engine.start()
    wait_for(lambda: not engine.running)
    assert engine.state is CameraState.PERMISSION_DENIED
    assert cam.open_calls == 1
    assert ObservationStatus.VALID not in sink.statuses()
    engine.stop()
    assert engine.state is CameraState.DISABLED


def test_no_camera_retries_with_backoff_then_recovers() -> None:
    cam = FakeCamera(opens=[OpenOutcome.UNAVAILABLE, OpenOutcome.UNAVAILABLE, OpenOutcome.OK])
    engine, _, _, sink = make(cam)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    assert CameraState.UNAVAILABLE in sink.states
    assert cam.open_calls == 3
    engine.stop()


def test_pending_permission_prompt_is_retried() -> None:
    cam = FakeCamera(opens=[OpenOutcome.PERMISSION_PENDING, OpenOutcome.OK])
    engine, _, _, sink = make(cam)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    assert CameraState.AWAITING_PERMISSION in sink.states
    engine.stop()


def test_disconnection_invalidates_then_reconnects() -> None:
    # Frames 0-19 arrive, then the device goes quiet for 5 reads, then recovers.
    cam = FakeCamera(reads=lambda n: not 20 <= n < 25)
    engine, _, _, sink = make(cam)
    engine.start()
    wait_for(lambda: cam.open_calls >= 2 and engine.state is CameraState.ACTIVE)
    wait_for(lambda: sink.statuses()[-1] is ObservationStatus.VALID)
    engine.stop()
    statuses = sink.statuses()
    assert ObservationStatus.MISSING_FRAME in statuses
    lost = statuses.index(ObservationStatus.CAMERA_UNAVAILABLE)
    assert ObservationStatus.VALID in statuses[lost:]
    assert CameraState.RECONNECTING in sink.states
    assert engine.stats().reconnects == 1
    assert cam.release_calls == 2  # once at the disconnection, once at stop


def test_model_failure_reports_unavailable_and_releases_camera() -> None:
    cam = FakeCamera()
    sink = Sink()

    def broken() -> FakeExtractor:
        return FakeExtractor(fail_on_create=True)

    engine = PerceptionEngine(lambda: cam, broken, sink, config=FAST)
    engine.start()
    wait_for(lambda: not engine.running)
    assert ObservationStatus.CAMERA_UNAVAILABLE in sink.statuses()
    assert CameraState.UNAVAILABLE in sink.states
    assert not cam.is_open
    engine.stop()


def test_repeated_activation_leaks_no_threads_or_camera_handles() -> None:
    cam = FakeCamera()
    engine, _, _, sink = make(cam)
    before = threading.active_count()
    for _ in range(15):
        engine.start()
        wait_for(lambda: engine.state is CameraState.ACTIVE)
        assert engine.stop()
    assert threading.active_count() == before
    assert cam.open_calls == cam.release_calls == 15
    assert not cam.is_open
    assert sink.states.count(CameraState.DISABLED) == 15


def test_stop_is_fast_and_safe_when_never_started() -> None:
    engine, _, _, _ = make()
    assert engine.stop()
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    started = time.monotonic()
    engine.stop()
    assert time.monotonic() - started < 0.5


# -- Phase 2.1: shutdown safety (A4) ----------------------------------------

SHORT = EngineConfig(
    failures_before_reconnect=3, reconnect_delays=(0.02,), join_timeout=0.2, take_timeout=0.05
)


def test_stuck_camera_read_is_reported_not_hidden() -> None:
    cam = FakeCamera()
    sink = Sink()
    engine = PerceptionEngine(lambda: cam, FakeExtractor, sink, config=SHORT)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.stuck.set()
    time.sleep(0.05)
    assert engine.stop() is False
    assert engine.state is CameraState.RELEASE_UNCONFIRMED
    assert CameraState.DISABLED not in sink.states[sink.states.index(CameraState.ACTIVE) :]
    assert not engine.release_confirmed
    assert engine.start() is False  # never a second worker on the same device
    assert not engine.reap()
    cam.unstick.set()  # the driver eventually returns
    wait_for(engine.reap)
    assert engine.state is CameraState.DISABLED
    assert cam.release_calls == 1 and not cam.is_open
    assert engine.start() is True
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    assert engine.stop() is True


def test_failed_release_is_not_reported_as_disabled() -> None:
    cam = FakeCamera()
    engine = PerceptionEngine(lambda: cam, FakeExtractor, Sink(), config=SHORT)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.fail_release = True
    assert engine.stop() is False
    assert engine.state is CameraState.RELEASE_UNCONFIRMED


def test_stop_timing_with_one_second_reads() -> None:
    """OpenCV's AVFoundation read waits at most 1 s; the 3 s default join covers it."""
    cam = FakeCamera(read_delay=1.0)
    engine = PerceptionEngine(lambda: cam, FakeExtractor, Sink())
    engine.start()
    wait_for(lambda: cam.read_calls >= 1 or cam.open_calls >= 1)
    started = time.monotonic()
    assert engine.stop() is True
    assert time.monotonic() - started < EngineConfig().join_timeout
