"""Worker threads, camera lifecycle, disconnection and recovery, with fakes."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import pytest

from moyena.perception.camera import OpenOutcome
from moyena.perception.engine import EngineConfig, PerceptionEngine
from moyena.perception.events import PerceptionObservation
from moyena.perception.isolation import IsolatedWorkerLost
from moyena.perception.schema import CameraState, LandmarkResult, ObservationStatus
from tests.synthetic import FakeCamera, FakeExtractor, make_face, result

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


def wait_for(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    """Poll until ``cond`` holds. The timeout only bounds a failure; a passing
    test returns as soon as the condition is met, so it can be generous."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def perception_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("moyena-")]


_ENGINES: list[tuple[PerceptionEngine, FakeCamera | None]] = []


def track(engine: PerceptionEngine, cam: FakeCamera | None = None) -> PerceptionEngine:
    _ENGINES.append((engine, cam))
    return engine


@pytest.fixture(autouse=True)
def no_leaked_threads() -> Iterator[None]:
    """Every engine a test created is stopped here, even if the test failed, so
    one failure cannot leave workers behind that break the following tests.
    A worker that still does not exit fails this test only."""
    yield
    for engine, cam in _ENGINES:
        if cam is not None:
            cam.unstick.set()
        engine.stop()
    _ENGINES.clear()
    for t in perception_threads():
        t.join(5.0)
    assert perception_threads() == []


def make(
    camera: FakeCamera | None = None, extractor: FakeExtractor | None = None
) -> tuple[PerceptionEngine, FakeCamera, FakeExtractor, Sink]:
    cam = camera or FakeCamera()
    ex = extractor or FakeExtractor()
    sink = Sink()
    engine = PerceptionEngine(lambda: cam, lambda: ex, sink, config=FAST)
    return track(engine, cam), cam, ex, sink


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
    wait_for(lambda: cam.open_calls >= 1)  # the camera opens once the extractor is ready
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

    def recovered() -> bool:
        # Individual MISSING_FRAME items share the newest-frame slot with real
        # frames and can be overwritten before inference takes them (by design:
        # the buffer never queues). The camera-lost flag is sticky, so
        # CAMERA_UNAVAILABLE is guaranteed; MISSING_FRAME delivery is tested
        # deterministically in test_frame_buffer.py.
        statuses = sink.statuses()
        if ObservationStatus.CAMERA_UNAVAILABLE not in statuses:
            return False
        lost = statuses.index(ObservationStatus.CAMERA_UNAVAILABLE)
        return ObservationStatus.VALID in statuses[lost:]

    engine.start()
    # Wait for what is checked, not for a proxy: inference can lag behind the
    # camera, so the newest status may still be a VALID from before the loss
    # when the camera already reports ACTIVE again.
    wait_for(lambda: cam.open_calls >= 2 and engine.state is CameraState.ACTIVE)
    wait_for(recovered)
    engine.stop()
    assert recovered()
    assert CameraState.RECONNECTING in sink.states
    assert engine.stats().reconnects == 1
    assert cam.release_calls == 2  # once at the disconnection, once at stop


def test_model_failure_reports_unavailable_and_releases_camera() -> None:
    cam = FakeCamera()
    sink = Sink()

    def broken() -> FakeExtractor:
        return FakeExtractor(fail_on_create=True)

    engine = track(PerceptionEngine(lambda: cam, broken, sink, config=FAST))
    engine.start()
    wait_for(lambda: not engine.running)
    assert ObservationStatus.CAMERA_UNAVAILABLE in sink.statuses()
    assert CameraState.UNAVAILABLE in sink.states
    assert not cam.is_open
    engine.stop()


@pytest.mark.parametrize("fails", [False, True])
def test_a_failure_is_not_called_off_before_the_camera_is_released(fails: bool) -> None:
    """The menu words UNAVAILABLE and ISOLATION_UNAVAILABLE as "off"."""
    cam = FakeCamera()
    cam.fail_release = fails
    released_first: list[bool] = []

    class Watching(Sink):
        def camera_state(
            self, previous: CameraState, current: CameraState, detail: str, init: float | None
        ) -> None:
            if current is CameraState.ISOLATION_UNAVAILABLE:
                released_first.append(not cam.is_open)
            super().camera_state(previous, current, detail, init)

    def script(n: int) -> LandmarkResult:
        if n >= 3:
            raise IsolatedWorkerLost("test")
        return result(make_face())

    sink = Watching()
    engine = track(
        PerceptionEngine(lambda: cam, lambda: FakeExtractor(script), sink, config=SHORT), cam
    )
    engine.start()
    wait_for(lambda: not engine.running)
    if fails:
        assert engine.state is CameraState.RELEASE_UNCONFIRMED
        assert CameraState.ISOLATION_UNAVAILABLE not in sink.states
    else:
        assert released_first == [True]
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
    engine = track(PerceptionEngine(lambda: cam, FakeExtractor, sink, config=SHORT), cam)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.stuck.set()
    assert cam.blocked.wait(5.0)  # the capture thread is now inside a stuck read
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
    engine = track(PerceptionEngine(lambda: cam, FakeExtractor, Sink(), config=SHORT))
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.fail_release = True
    assert engine.stop() is False
    assert engine.state is CameraState.RELEASE_UNCONFIRMED


def test_stop_timing_with_one_second_reads() -> None:
    """OpenCV's AVFoundation read waits at most 1 s; the 3 s default join covers it."""
    cam = FakeCamera(read_delay=1.0)
    engine = track(PerceptionEngine(lambda: cam, FakeExtractor, Sink()))
    engine.start()
    wait_for(lambda: cam.read_calls >= 1 or cam.open_calls >= 1)
    started = time.monotonic()
    assert engine.stop() is True
    assert time.monotonic() - started < EngineConfig().join_timeout


# -- Phase 3.1: non-blocking stop (request_stop / finish_stop) ---------------


def test_request_stop_returns_while_a_worker_is_still_blocked() -> None:
    cam = FakeCamera()
    finished = threading.Event()
    engine = track(PerceptionEngine(lambda: cam, FakeExtractor, Sink(), config=FAST), cam)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.stuck.set()
    assert cam.blocked.wait(5.0)
    engine.request_stop(finished.set)  # must not wait for the stuck read
    assert not finished.is_set() and not engine.workers_finished
    assert cam.is_open  # the device really is still held
    cam.unstick.set()
    assert finished.wait(5.0)
    assert engine.workers_finished
    assert engine.finish_stop() is True
    assert engine.state is CameraState.DISABLED and not cam.is_open


def test_on_finished_runs_at_once_if_workers_already_exited() -> None:
    engine, _, _, _ = make(FakeCamera(opens=[OpenOutcome.PERMISSION_DENIED]))
    engine.start()
    wait_for(lambda: engine.workers_finished)
    called: list[str] = []
    engine.request_stop(lambda: called.append(threading.current_thread().name))
    assert called == [threading.current_thread().name]
    assert engine.finish_stop() is True


def test_finish_stop_before_exit_reports_release_unconfirmed_then_reaps() -> None:
    cam = FakeCamera()
    engine = track(PerceptionEngine(lambda: cam, FakeExtractor, Sink(), config=FAST), cam)
    engine.start()
    wait_for(lambda: engine.state is CameraState.ACTIVE)
    cam.stuck.set()
    assert cam.blocked.wait(5.0)
    engine.request_stop()
    assert engine.finish_stop() is False  # the deadline passed with a worker inside read()
    assert engine.state is CameraState.RELEASE_UNCONFIRMED
    assert engine.start() is False
    cam.unstick.set()
    wait_for(engine.reap)
    assert engine.state is CameraState.DISABLED and not cam.is_open


# -- Phase 3.1: processing-rate cap -------------------------------------------


def test_process_fps_caps_inference_and_counts_skips_separately() -> None:
    cam = FakeCamera(read_delay=0.005)  # about 200 frames/s
    ex = FakeExtractor()
    cfg = EngineConfig(take_timeout=0.05, process_fps=10.0)
    engine = track(PerceptionEngine(lambda: cam, lambda: ex, Sink(), config=cfg), cam)
    engine.start()
    wait_for(lambda: ex.calls >= 3)
    started, calls0 = time.monotonic(), ex.calls
    wait_for(lambda: time.monotonic() - started >= 1.0)
    rate = (ex.calls - calls0) / (time.monotonic() - started)
    engine.stop()
    stats = engine.stats()
    assert rate <= 12.0  # about 10/s (0.9 x interval tolerance)
    assert stats.frames_skipped > 0
    assert stats.frames_processed == ex.calls


def test_process_fps_zero_runs_no_inference() -> None:
    ex = FakeExtractor()
    engine, cam, _, _ = make(extractor=ex)
    engine = track(
        PerceptionEngine(
            lambda: cam, lambda: ex, Sink(), config=EngineConfig(take_timeout=0.05, process_fps=0)
        ),
        cam,
    )
    engine.start()
    wait_for(lambda: engine.stats().frames_skipped >= 20)
    engine.stop()
    assert ex.calls == 0


@pytest.mark.parametrize("rate", [5.0, 10.0, 15.0, 20.0, 30.0])
def test_frame_rate_cap_keeps_the_target_rate_from_jittery_capture(rate: float) -> None:
    """Measured on the M3: the camera delivers ~22.5 fps with jitter. The old
    'interval since last kept' rule kept ~11/s under a 20 fps cap."""
    import random  # noqa: PLC0415

    from moyena.perception.engine import FrameRateCap  # noqa: PLC0415

    rng = random.Random(7)
    cap = FrameRateCap(rate)
    t, kept, seconds = 0.0, 0, 120.0
    while t < seconds:
        t += rng.uniform(0.030, 0.059)  # mean 44.5 ms, about 22.5 fps
        kept += cap.admit(t)
    expected = min(rate, 1 / 0.0445)
    assert kept / seconds == pytest.approx(expected, rel=0.05)


def test_frame_rate_cap_never_bursts_after_a_pause() -> None:
    from moyena.perception.engine import FrameRateCap  # noqa: PLC0415

    cap = FrameRateCap(5.0)
    assert cap.admit(0.0)
    assert [cap.admit(10.0), cap.admit(10.01), cap.admit(10.02)] == [True, True, False]


# -- fewer frames while nobody is there ---------------------------------------


class AwayRig:
    """A camera at about 200 fps, a switchable face, and no process_fps cap, so
    every skipped frame was skipped because of the absence."""

    def __init__(self) -> None:
        self.face = False
        self.camera_works = True
        self.cam = FakeCamera(reads=lambda _n: self.camera_works)
        self.ex = FakeExtractor(lambda _n: result(make_face()) if self.face else result())
        self.sink = Sink()
        cfg = EngineConfig(failures_before_reconnect=10_000, take_timeout=0.05, away_fps=5.0)
        self.engine = track(
            PerceptionEngine(lambda: self.cam, lambda: self.ex, self.sink, config=cfg), self.cam
        )
        self.engine.start()
        self.wait_results(10)

    @property
    def skipped(self) -> int:
        return self.engine.stats().frames_skipped

    def wait_results(self, n: int) -> None:
        goal = self.ex.calls + n
        wait_for(lambda: self.ex.calls >= goal)

    def confirm_absence(self) -> None:
        self.engine.set_absence(time.monotonic())
        before = self.skipped
        wait_for(lambda: self.skipped > before + 10)


def test_model_gets_about_five_frames_per_second_while_absence_is_confirmed() -> None:
    rig = AwayRig()
    assert rig.skipped == 0  # no face yet, but absence was never confirmed
    rig.confirm_absence()
    started, calls, before = time.monotonic(), rig.ex.calls, rig.engine.stats()
    wait_for(lambda: time.monotonic() - started >= 1.5)
    seconds, after = time.monotonic() - started, rig.engine.stats()
    assert 1 <= rig.ex.calls - calls <= 5 * seconds + 2
    assert after.frames_captured - before.frames_captured > 10 * (rig.ex.calls - calls)
    rig.engine.set_absence(None)  # presence is no longer a confirmed absence
    rig.wait_results(2)  # the first may have been admitted before the change
    skipped = rig.skipped
    rig.wait_results(20)
    assert rig.skipped == skipped
    rig.engine.stop()
    stats = rig.engine.stats()
    assert stats.frames_processed == rig.ex.calls


def test_first_face_restores_the_full_rate_without_the_presence_logic() -> None:
    rig = AwayRig()
    rig.confirm_absence()
    stale_confirmation = time.monotonic()
    rig.face = True
    wait_for(lambda: ObservationStatus.VALID in rig.sink.statuses())
    skipped = rig.skipped
    rig.wait_results(20)
    # A confirmation from before the face, still on its way, must not slow it down.
    rig.engine.set_absence(stale_confirmation)
    rig.wait_results(20)
    rig.face = False  # one lost face is not a new absence either
    rig.wait_results(20)
    assert rig.skipped == skipped
    rig.confirm_absence()  # only a newer confirmation is


def test_a_camera_failure_restores_the_full_rate() -> None:
    rig = AwayRig()
    rig.confirm_absence()
    rig.camera_works = False
    wait_for(lambda: ObservationStatus.MISSING_FRAME in rig.sink.statuses())
    rig.camera_works = True
    skipped = rig.skipped
    rig.wait_results(20)
    assert rig.skipped == skipped


def test_a_new_session_starts_at_the_full_rate() -> None:
    rig = AwayRig()
    rig.confirm_absence()
    assert rig.engine.stop()
    rig.engine.start()
    rig.wait_results(20)
    assert rig.skipped == 0


@pytest.mark.parametrize("capture_fps", [15.0, 22.5, 30.0])
def test_away_rate_keeps_gaps_below_the_continuity_limit(capture_fps: float) -> None:
    """Observations more than 0.3 s apart count as broken off (state/evidence.py)."""
    import itertools  # noqa: PLC0415
    import random  # noqa: PLC0415

    from moyena.config import PerceptionSettings  # noqa: PLC0415
    from moyena.perception.engine import FrameRateCap  # noqa: PLC0415
    from moyena.state.evidence import MAX_OBSERVATION_STEP  # noqa: PLC0415

    rng = random.Random(3)
    cap = FrameRateCap(PerceptionSettings().away_fps)
    times = [i / capture_fps + rng.uniform(0, 0.01) for i in range(5000)]
    kept = [t for t in times if cap.admit(t)]
    assert max(b - a for a, b in itertools.pairwise(kept)) < MAX_OBSERVATION_STEP
    assert len(kept) / times[-1] == pytest.approx(5.0, rel=0.05)
