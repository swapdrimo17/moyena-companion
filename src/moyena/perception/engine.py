"""Runs perception on two worker threads and reports through a sink.

    capture thread:   camera.read() -> LatestFrameBuffer (newest frame wins)
    inference thread: buffer.take() -> PerceptionPipeline -> sink.observation()

The capture thread owns the camera for its whole life, including opening,
reconnecting and releasing it. The inference thread owns the landmark model and
the pipeline's temporal state. Only one inference job can run at a time because
there is only one inference thread, and it only ever holds one frame.

The sink is called from the worker threads. The Qt bridge forwards to the UI
thread; nothing here touches Qt or the event bus.

``stop()`` is deterministic: it signals both threads, wakes them, joins them
with a timeout, and only then reports DISABLED. Python cannot cancel a thread
that is blocked inside native camera code, so the guarantee rests on every
blocking call being bounded: OpenCV's AVFoundation backend waits at most 1 s
per ``read()`` (``grabFrame(1)`` in cap_avfoundation_mac.mm). If a worker still
does not exit, or the camera's ``release()`` never returned, ``stop()`` reports
RELEASE_UNCONFIRMED instead of DISABLED and the engine refuses to start again
until the old workers are gone (``reap()``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from moyena.perception.camera import CameraSource, OpenOutcome
from moyena.perception.events import PerceptionObservation
from moyena.perception.frame_buffer import LatestFrameBuffer, MissingFrame
from moyena.perception.landmarks import LandmarkExtractor
from moyena.perception.pipeline import PerceptionPipeline
from moyena.perception.schema import CameraState, CapturedFrame, ObservationStatus

log = logging.getLogger(__name__)

PERMISSION_HELP = (
    "Camera access is off for this app. Allow it in System Settings > "
    "Privacy & Security > Camera, then turn the camera on again."
)

Clock = Callable[[], float]


class PerceptionSink(Protocol):
    def observation(self, observation: PerceptionObservation) -> None: ...

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class EngineConfig:
    failures_before_reconnect: int = 10  # consecutive failed reads
    reconnect_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 15.0)
    join_timeout: float = 3.0
    take_timeout: float = 0.5


@dataclass(frozen=True, slots=True)
class EngineStats:
    frames_captured: int
    frames_processed: int
    frames_dropped: int
    read_failures: int
    reconnects: int


class PerceptionEngine:
    def __init__(
        self,
        camera_factory: Callable[[], CameraSource],
        extractor_factory: Callable[[], LandmarkExtractor],
        sink: PerceptionSink,
        *,
        config: EngineConfig | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._camera_factory = camera_factory
        self._extractor_factory = extractor_factory
        self._sink = sink
        self.config = config or EngineConfig()
        self._clock = clock
        self._lock = threading.Lock()
        self._state = CameraState.DISABLED
        self._stop = threading.Event()
        self._buffer = LatestFrameBuffer()
        self._threads: list[threading.Thread] = []
        self._lingering: list[threading.Thread] = []  # workers that missed the deadline
        self._released = threading.Event()  # set once the capture thread let go
        self._captured = self._failures = self._reconnects = 0

    # -- control (any thread, normally the UI thread) --------------------

    @property
    def state(self) -> CameraState:
        with self._lock:
            return self._state

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    @property
    def release_confirmed(self) -> bool:
        """False while a stopped worker may still hold the camera."""
        return not any(t.is_alive() for t in self._lingering)

    def reap(self) -> bool:
        """Forget lingering workers that have since exited. Returns True when
        none remain, and then reports DISABLED."""
        self._lingering = [t for t in self._lingering if t.is_alive()]
        if self._lingering:
            return False
        if self.state is CameraState.RELEASE_UNCONFIRMED:
            self._set_state(CameraState.DISABLED, "camera released late")
        return True

    def stats(self) -> EngineStats:
        return EngineStats(
            frames_captured=self._captured,
            frames_processed=self._buffer.delivered,
            frames_dropped=self._buffer.dropped,
            read_failures=self._failures,
            reconnects=self._reconnects,
        )

    def start(self) -> bool:
        """Start both workers. Calling it while running does nothing. Refuses
        (returns False) while workers from a previous run may hold the camera."""
        if self.running:
            return True
        if not self.reap():
            log.error("Not starting: a previous camera worker has not exited")
            return False
        self._stop = threading.Event()
        self._released = threading.Event()
        self._buffer = LatestFrameBuffer()
        self._captured = self._failures = self._reconnects = 0
        stop, buffer, released = self._stop, self._buffer, self._released
        self._threads = [
            threading.Thread(
                target=self._capture_loop,
                args=(stop, buffer, released),
                name="moyena-capture",
                daemon=True,
            ),
            threading.Thread(
                target=self._inference_loop,
                args=(stop, buffer),
                name="moyena-inference",
                daemon=True,
            ),
        ]
        self._set_state(CameraState.STARTING)
        for t in self._threads:
            t.start()
        return True

    def stop(self) -> bool:
        """Stop and join both workers. Returns True if both exited in time and the
        camera was released; otherwise reports RELEASE_UNCONFIRMED."""
        if not self._threads:
            if self.reap():
                self._set_state(CameraState.DISABLED)
                return True
            return False
        self._stop.set()
        self._buffer.close()
        deadline = time.monotonic() + self.config.join_timeout
        for t in self._threads:
            t.join(max(0.0, deadline - time.monotonic()))
        late = [t for t in self._threads if t.is_alive()]
        self._threads = []
        self._lingering.extend(late)
        if late or not self._released.is_set():
            names = ", ".join(t.name for t in late) or "none"
            log.error(
                "Camera release not confirmed %.1f s after stop (still running: %s)",
                self.config.join_timeout,
                names,
            )
            self._set_state(
                CameraState.RELEASE_UNCONFIRMED,
                f"worker did not stop within {self.config.join_timeout:.0f} s ({names})",
            )
            return False
        self._set_state(CameraState.DISABLED)
        return True

    # -- shared helpers ---------------------------------------------------

    def _set_state(
        self, new: CameraState, detail: str = "", init_seconds: float | None = None
    ) -> None:
        with self._lock:
            old = self._state
            if old is new:
                return
            self._state = new
        log.info("Camera %s -> %s %s", old.value, new.value, detail)
        try:
            self._sink.camera_state(old, new, detail, init_seconds)
        except Exception:
            log.exception("Perception sink failed on camera state change")

    def _emit(self, observation: PerceptionObservation) -> None:
        try:
            self._sink.observation(observation)
        except Exception:
            log.exception("Perception sink failed on observation")

    # -- capture thread ---------------------------------------------------

    def _capture_loop(
        self, stop: threading.Event, buffer: LatestFrameBuffer, released: threading.Event
    ) -> None:
        camera: CameraSource | None = None
        attempt = 0
        sequence = 0
        try:
            camera = self._camera_factory()
            while not stop.is_set():
                opened_at = self._clock()
                outcome = camera.open()
                if stop.is_set():
                    break
                if outcome is OpenOutcome.PERMISSION_DENIED:
                    self._set_state(CameraState.PERMISSION_DENIED, PERMISSION_HELP)
                    return  # retrying cannot help until the user changes the setting
                if outcome is not OpenOutcome.OK:
                    self._wait_before_retry(stop, outcome, attempt)
                    attempt += 1
                    continue
                sequence, delivered = self._read_frames(stop, buffer, camera, opened_at, sequence)
                if delivered:
                    attempt = 0
                camera.release()
                if stop.is_set():
                    break
                # The device stopped delivering frames: invalidate and reconnect.
                self._reconnects += 1
                buffer.interrupt(self._clock())
                self._set_state(CameraState.RECONNECTING, "camera stopped delivering frames")
                stop.wait(self.config.reconnect_delays[0])
        except Exception:
            log.exception("Capture thread failed")
            buffer.interrupt(self._clock())
            self._set_state(CameraState.UNAVAILABLE, "camera error; see log")
        finally:
            try:
                if camera is not None:
                    camera.release()
                released.set()
            except Exception:
                log.exception("Camera release failed")
            # If capture ended on its own (permission denied, error), end inference too.
            stop.set()
            buffer.close()

    def _wait_before_retry(self, stop: threading.Event, outcome: OpenOutcome, attempt: int) -> None:
        delays = self.config.reconnect_delays
        delay = delays[min(attempt, len(delays) - 1)]
        if outcome is OpenOutcome.PERMISSION_PENDING:
            self._set_state(CameraState.AWAITING_PERMISSION, "waiting for camera permission")
        elif self._reconnects:
            self._set_state(CameraState.RECONNECTING, f"camera lost; retrying in {delay:.0f} s")
        else:
            self._set_state(CameraState.UNAVAILABLE, f"no camera; retrying in {delay:.0f} s")
        stop.wait(delay)

    def _read_frames(
        self,
        stop: threading.Event,
        buffer: LatestFrameBuffer,
        camera: CameraSource,
        opened_at: float,
        sequence: int,
    ) -> tuple[int, bool]:
        """Read until stopped or until reads keep failing. Returns the last frame
        number and whether any frame was delivered."""
        failures = 0
        delivered = False
        while not stop.is_set():
            image = camera.read()
            now = self._clock()
            if image is None:
                failures += 1
                self._failures += 1
                buffer.put(MissingFrame(now))
                if failures >= self.config.failures_before_reconnect:
                    break
                continue
            if not delivered:
                delivered = True
                self._set_state(CameraState.ACTIVE, camera.describe(), init_seconds=now - opened_at)
            failures = 0
            sequence += 1
            self._captured += 1
            buffer.put(CapturedFrame(image, now, sequence))
        return sequence, delivered

    # -- inference thread -------------------------------------------------

    def _inference_loop(self, stop: threading.Event, buffer: LatestFrameBuffer) -> None:
        pipeline: PerceptionPipeline | None = None
        try:
            pipeline = PerceptionPipeline(self._extractor_factory(), clock=self._clock)
            while not stop.is_set():
                taken = buffer.take(self.config.take_timeout)
                if taken is None or stop.is_set():
                    continue
                if taken.interrupted_at is not None:
                    self._emit(pipeline.camera_lost(taken.interrupted_at))
                item = taken.item
                if isinstance(item, MissingFrame):
                    self._emit(pipeline.missing_frame(item.timestamp))
                elif item is not None:
                    self._emit(pipeline.process(item))
        except Exception:
            log.exception("Inference thread failed")
            self._emit(PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, self._clock()))
            self._set_state(CameraState.UNAVAILABLE, "perception model error; see log")
            stop.set()  # without inference there is no reason to keep the camera on
        finally:
            if pipeline is not None:
                pipeline.close()
