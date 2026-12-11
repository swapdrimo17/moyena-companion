"""Runs perception on two worker threads and reports through a sink.

    capture thread:   camera.read() -> LatestFrameBuffer (newest frame wins)
    inference thread: buffer.take() -> PerceptionPipeline -> sink.observation()

The capture thread owns the camera for its whole life, including opening,
reconnecting and releasing it. The inference thread owns the landmark model and
the pipeline's temporal state. Only one inference job can run at a time because
there is only one inference thread, and it only ever holds one frame.

The camera is opened only once the landmark extractor is ready: the capture
thread waits for the inference thread to construct it. If that fails (no model,
or the network-isolated perception process could not be set up), the camera is
never opened. The sink is called from the worker threads. The Qt bridge forwards to the UI
thread; nothing here touches Qt or the event bus.

While nobody is there (``set_absence``, from the presence logic) only ``away_fps``
frames per second reach the model; capture goes on as before. The inference
thread itself goes back to the full rate on the first result that is anything
but "no face", without waiting for the presence logic to hear of it.

Stopping comes in two forms. ``request_stop()`` only signals the workers and
returns at once; the caller is told through ``on_finished`` (called from the last
worker thread to exit) and then calls ``finish_stop()``, or calls it when its own
deadline passes. The UI uses this so that it never waits on a join. ``stop()`` is
the blocking form (used at quit and in tests): it signals, joins with a timeout,
and only then reports DISABLED. Python cannot cancel a thread
that is blocked inside native camera code, so the guarantee rests on every
blocking call being bounded: OpenCV's AVFoundation backend waits at most 1 s
per ``read()`` (``grabFrame(1)`` in cap_avfoundation_mac.mm). If a worker still
does not exit, or the camera's ``release()`` never returned, ``stop()`` reports
RELEASE_UNCONFIRMED instead of DISABLED and the engine refuses to start again
until the old workers are gone (``reap()``).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from moyena.perception.camera import CameraSource, OpenOutcome
from moyena.perception.events import PerceptionObservation
from moyena.perception.frame_buffer import LatestFrameBuffer, MissingFrame
from moyena.perception.isolation.errors import IsolationUnavailable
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


class FrameRateCap:
    """Admits at most ``rate`` frames per second from an irregular stream.

    A token bucket: credit grows with elapsed time at ``rate`` per second and
    each admitted frame spends one. Credit is capped at 2, so a pause never
    turns into a burst. Unlike "keep a frame once 1/rate has passed since the
    last one", this does not alias: 22 fps of jittery capture under a 20 fps
    cap keeps about 20 per second, not 11 (measured on the M3 in Phase 3.1).
    """

    MAX_CREDIT = 2.0

    def __init__(self, rate: float) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.rate = rate
        self._credit = 1.0
        self._last: float | None = None

    def admit(self, t: float) -> bool:
        if self._last is not None:
            self._credit = min(self.MAX_CREDIT, self._credit + max(0.0, t - self._last) * self.rate)
        self._last = t
        if self._credit >= 1.0:
            self._credit -= 1.0
            return True
        return False


@dataclass(frozen=True, slots=True)
class EngineConfig:
    failures_before_reconnect: int = 10  # consecutive failed reads
    reconnect_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 15.0)
    join_timeout: float = 3.0
    take_timeout: float = 0.5
    # Run the model on at most this many frames per second (None: every frame
    # the inference thread can take). Frames in between are skipped on
    # purpose and counted separately from frames dropped because inference
    # was busy. 0 runs no inference at all (capture-cost measurement only).
    process_fps: float | None = None
    # The lower limit while absence is confirmed (None: no lower limit). At least
    # 5, so that gaps stay below the 0.3 s at which observations count as broken off.
    away_fps: float | None = None


@dataclass(frozen=True, slots=True)
class EngineStats:
    frames_captured: int
    frames_processed: int
    frames_dropped: int
    read_failures: int
    reconnects: int
    frames_skipped: int = 0  # skipped by the process_fps and away_fps caps


class _Run:
    """Everything one start()..stop() cycle shares with its workers."""

    def __init__(self, workers: int) -> None:
        self.stop = threading.Event()
        self.released = threading.Event()  # set once the capture thread let go
        self.extractor_ready = threading.Event()  # the camera may open after this
        self.done = threading.Event()  # set when every worker has left its loop
        self.buffer = LatestFrameBuffer()
        self._lock = threading.Lock()
        self._left = workers
        self._on_finished: Callable[[], None] | None = None
        self.stop_requested_at: float | None = None  # time.monotonic(), for diagnostics
        if workers == 0:
            self.done.set()

    def worker(self, loop: Callable[..., None], *args: object) -> None:
        try:
            loop(*args)
        finally:
            if self.stop_requested_at is not None:
                log.info(
                    "Worker %s left %.0f ms after the stop request",
                    threading.current_thread().name,
                    (time.monotonic() - self.stop_requested_at) * 1000,
                )
            with self._lock:
                self._left -= 1
                finished = self._left == 0
                callback = self._on_finished if finished else None
            if finished:
                self.done.set()
            if callback is not None:
                try:
                    callback()
                except Exception:
                    log.exception("Stop notification failed")

    def notify_when_done(self, callback: Callable[[], None]) -> None:
        with self._lock:
            already = self._left == 0
            if not already:
                self._on_finished = callback
        if already:
            callback()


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
        self._run = _Run(0)
        self._threads: list[threading.Thread] = []
        # Workers that missed the stop deadline, with their run (for its done flag).
        self._lingering: list[tuple[threading.Thread, _Run]] = []
        self._captured = self._failures = self._reconnects = self._skipped = 0
        self._absent_at: float | None = None  # see set_absence()
        # Set (to the user-facing reason) when isolation failed in this engine.
        # Kept here, not only sent as a state change: the controller may drop that
        # event (the session was already stopping) or the state may say
        # RELEASE_UNCONFIRMED instead, and the failure must not be forgotten.
        self.isolation_failure: str | None = None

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
        return not any(t.is_alive() for t, _ in self._lingering)

    def reap(self) -> bool:
        """Forget lingering workers that have since exited. Returns True when
        none remain, and then reports DISABLED. Never blocks for long: a worker
        is only joined once its run says it has finished its last statement."""
        for t, run in self._lingering:
            if run.done.is_set():
                t.join(0.1)
        self._lingering = [(t, r) for t, r in self._lingering if t.is_alive()]
        if self._lingering:
            return False
        if self.state is CameraState.RELEASE_UNCONFIRMED:
            self._set_state(CameraState.DISABLED, "camera released late")
        return True

    def stats(self) -> EngineStats:
        return EngineStats(
            frames_captured=self._captured,
            frames_processed=self._run.buffer.delivered - self._skipped,
            frames_dropped=self._run.buffer.dropped,
            read_failures=self._failures,
            reconnects=self._reconnects,
            frames_skipped=self._skipped,
        )

    def start(self) -> bool:
        """Start both workers. Calling it while running does nothing. Refuses
        (returns False) while workers from a previous run may hold the camera."""
        if self.running:
            return True
        if not self.reap():
            log.error("Not starting: a previous camera worker has not exited")
            return False
        run = self._run = _Run(2)
        self._captured = self._failures = self._reconnects = self._skipped = 0
        self._absent_at = None
        stop, buffer, released, ready = run.stop, run.buffer, run.released, run.extractor_ready
        self._threads = [
            threading.Thread(
                target=run.worker,
                args=(self._capture_loop, stop, buffer, released, ready),
                name="moyena-capture",
                daemon=True,
            ),
            threading.Thread(
                target=run.worker,
                args=(self._inference_loop, stop, buffer, released, ready),
                name="moyena-inference",
                daemon=True,
            ),
        ]
        self._set_state(CameraState.STARTING)
        for t in self._threads:
            t.start()
        return True

    def set_absence(self, confirmed_at: float | None) -> None:
        """Absence is confirmed as of the observation with this timestamp, or
        (None) it is not. Never blocks. A confirmation older than the newest
        result with a face has no effect, so a late one cannot slow tracking."""
        self._absent_at = confirmed_at

    def request_stop(self, on_finished: Callable[[], None] | None = None) -> None:
        """Signal both workers to stop and return immediately. ``on_finished`` is
        called once both have exited: from the last worker thread, or right here
        if they already have. It must be cheap and thread-safe (the Qt side emits
        a queued signal)."""
        run = self._run
        if run.stop_requested_at is None:
            run.stop_requested_at = time.monotonic()
        run.stop.set()
        run.buffer.close()
        if on_finished is not None:
            run.notify_when_done(on_finished)

    @property
    def camera_released(self) -> bool:
        """True once the capture thread has let the camera go, or never opened it."""
        return self._run.released.is_set()

    @property
    def workers_finished(self) -> bool:
        """True once every worker of the current run has left its loop."""
        return not self._threads or self._run.done.is_set()

    def finish_stop(self) -> bool:
        """Conclude a stop without waiting. Returns True and reports DISABLED if
        both workers have exited and the camera was released; otherwise keeps
        the late workers for ``reap()`` and reports RELEASE_UNCONFIRMED."""
        if not self._threads:
            if self.reap():
                self._set_state(CameraState.DISABLED)
                return True
            return False
        run = self._run
        if run.done.is_set():
            for t in self._threads:
                t.join(0.1)  # past their last statement: returns at once
        late = [t for t in self._threads if t.is_alive()]
        self._threads = []
        self._lingering.extend((t, run) for t in late)
        if late or not run.released.is_set():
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

    def stop_wait(self, timeout: float) -> bool:
        """Block up to ``timeout`` seconds for the workers to finish (quit path)."""
        return self._run.done.wait(timeout) if self._threads else True

    def stop(self) -> bool:
        """Stop and join both workers (blocking, bounded by ``join_timeout``).
        Returns True if both exited in time and the camera was released;
        otherwise reports RELEASE_UNCONFIRMED."""
        if self._threads:
            self.request_stop()
            self._run.done.wait(self.config.join_timeout)
        return self.finish_stop()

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
        self,
        stop: threading.Event,
        buffer: LatestFrameBuffer,
        released: threading.Event,
        extractor_ready: threading.Event,
    ) -> None:
        camera: CameraSource | None = None
        attempt = 0
        sequence = 0
        try:
            while not extractor_ready.wait(0.05):
                if stop.is_set():
                    return  # no extractor: the camera is never opened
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

    def _fail(self, released: threading.Event, state: CameraState, detail: str) -> None:
        """Report a session that ended by itself. The state says the camera is off,
        so it waits (bounded) until the capture thread has let the camera go."""
        self._emit(PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, self._clock()))
        if not released.wait(self.config.join_timeout):
            log.error("Camera release not confirmed after a perception failure")
            self._set_state(
                CameraState.RELEASE_UNCONFIRMED, "camera release not confirmed after a failure"
            )
            return  # stays so until the session is stopped and the camera checked again
        self._set_state(state, detail)

    def _inference_loop(
        self,
        stop: threading.Event,
        buffer: LatestFrameBuffer,
        released: threading.Event,
        extractor_ready: threading.Event,
    ) -> None:
        pipeline: PerceptionPipeline | None = None
        rate = self.config.process_fps
        cap = FrameRateCap(rate) if rate else None
        away_rate = self.config.away_fps
        away_cap = FrameRateCap(away_rate) if away_rate and away_rate < (rate or math.inf) else None
        # Time of the newest result that was not "no face" (a face, or no evidence).
        not_absent_at = -math.inf
        try:
            pipeline = PerceptionPipeline(self._extractor_factory(), clock=self._clock)
            extractor_ready.set()
            while not stop.is_set():
                taken = buffer.take(self.config.take_timeout)
                if taken is None or stop.is_set():
                    continue
                if taken.interrupted_at is not None:
                    not_absent_at = taken.interrupted_at
                    self._emit(pipeline.camera_lost(taken.interrupted_at))
                item = taken.item
                if isinstance(item, MissingFrame):
                    not_absent_at = item.timestamp
                    self._emit(pipeline.missing_frame(item.timestamp))
                elif item is not None:
                    if rate == 0 or (cap is not None and not cap.admit(item.timestamp)):
                        self._skipped += 1
                        continue
                    absent_at = self._absent_at
                    away = absent_at is not None and absent_at > not_absent_at
                    if away and away_cap is not None and not away_cap.admit(item.timestamp):
                        self._skipped += 1
                        continue
                    observation = pipeline.process(item)
                    if observation.status is not ObservationStatus.NO_FACE:
                        not_absent_at = item.timestamp
                    self._emit(observation)
        except IsolationUnavailable as exc:
            # Never retried here and never replaced by an unisolated model.
            log.error("Camera perception off: %s", exc)
            self.isolation_failure = exc.user_message
            stop.set()
            self._fail(released, CameraState.ISOLATION_UNAVAILABLE, exc.user_message)
        except Exception:
            log.exception("Inference thread failed")
            stop.set()  # without inference there is no reason to keep the camera on
            self._fail(released, CameraState.UNAVAILABLE, "perception model error; see log")
        finally:
            if pipeline is not None:
                pipeline.close()
