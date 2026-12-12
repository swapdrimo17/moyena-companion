"""Qt side of perception: owns the engine, moves results onto the UI thread,
and switches the camera with the user's choice and the app's lifecycle.

Rules enforced here:

* The camera starts disabled and only runs after ``set_enabled(True)``, which
  comes from an explicit menu action.
* It runs only while the app is visible and not paused. Pausing, hiding or
  disabling asks the workers to stop without waiting on the UI thread: the state
  is STOPPING (camera badge still shown) until the last worker reports that it
  has exited and the camera was released; only then is it DISABLED. Quitting
  stops and joins the workers (bounded), since the process is about to end.
* Only one camera session at a time: a new one cannot start until the previous
  one has finished stopping. Rapid toggles are coalesced: the newest choice is
  applied once the old session is gone.
* Each camera session has a generation number. Anything a worker sends after
  its session ended is dropped, so a late result can never reach the character.
* Observations are coalesced: if the UI thread is busy, only the newest one is
  delivered, so the event queue cannot grow.
* A watchdog publishes STALE when the camera is supposedly on but no result has
  arrived for ``stale_after`` seconds.
* If stopping cannot confirm that the camera was released (a worker missed its
  deadline), the state is RELEASE_UNCONFIRMED, not DISABLED, and the camera
  cannot be restarted until a reaper timer sees the old workers exit.
* MediaPipe runs only in a network-isolated worker process
  (``IsolatedFaceLandmarker``). If that cannot be set up or verified, the
  state is ISOLATION_UNAVAILABLE and the camera is never opened. It is not
  retried on resume or show, only when the user turns the camera off and on
  again; the rest of the companion carries on without the camera. The engine
  keeps the failure too, and it is read when the session is concluded, so a
  failure whose state change was dropped (the session was already stopping) or
  overtaken by RELEASE_UNCONFIRMED still keeps the camera off.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from moyena.config import PerceptionSettings
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, VisibilityChanged
from moyena.core.lifecycle import Lifecycle
from moyena.perception.camera import CameraSettings, CameraSource, OpenCVCamera
from moyena.perception.engine import EngineConfig, EngineStats, PerceptionEngine
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.isolation.client import IsolatedFaceLandmarker
from moyena.perception.landmarks import LandmarkExtractor
from moyena.perception.macos_camera import (
    CameraAuthorization,
    camera_authorization,
    request_camera_access,
)
from moyena.perception.schema import CameraState, ObservationStatus

log = logging.getLogger(__name__)

CameraFactory = Callable[[], CameraSource]
ExtractorFactory = Callable[[], LandmarkExtractor]
AuthorizationCheck = Callable[[], CameraAuthorization]
AccessRequest = Callable[[Callable[[bool], None]], bool]

_REFUSED = (CameraAuthorization.DENIED, CameraAuthorization.RESTRICTED)
PERMISSION_DENIED_HELP = (
    "Camera access is off for the app that started Moyena. Allow it in System "
    "Settings > Privacy & Security > Camera, then turn the camera on again."
)


class _SessionSink:
    """Engine sink for one camera session; tags everything with its generation."""

    def __init__(self, owner: PerceptionController, generation: int) -> None:
        self._owner = owner
        self._generation = generation

    def observation(self, observation: PerceptionObservation) -> None:
        self._owner._post_observation(self._generation, observation)

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None:
        self._owner._camera_signal.emit(
            (self._generation, CameraStateChanged(previous, current, detail, init_seconds))
        )


class PerceptionController(QObject):
    _observation_signal = Signal()
    _camera_signal = Signal(object)
    _permission_signal = Signal(bool)
    _workers_done_signal = Signal()
    #: emitted on the UI thread after the user-facing camera state changes
    state_changed = Signal()

    def __init__(
        self,
        bus: EventBus,
        lifecycle: Lifecycle,
        settings: PerceptionSettings,
        model_path: Path,
        *,
        camera_factory: CameraFactory | None = None,
        extractor_factory: ExtractorFactory | None = None,
        stale_after: float = 1.0,
        authorization: AuthorizationCheck | None = None,
        request_access: AccessRequest | None = None,
        engine_config: EngineConfig | None = None,
        absence_confirmed: Callable[[], bool] = lambda: False,
    ) -> None:
        """``absence_confirmed`` is asked after each published observation; while
        it says True the engine runs the model at ``settings.away_fps`` only."""
        super().__init__()
        self._absence_confirmed = absence_confirmed
        self._engine_config = engine_config or EngineConfig(
            process_fps=settings.process_fps, away_fps=settings.away_fps
        )
        self._bus = bus
        self._lifecycle = lifecycle
        self._model_path = model_path
        cam = CameraSettings(
            settings.camera_index,
            settings.capture_width,
            settings.capture_height,
            settings.capture_fps,
        )
        self._camera_factory = camera_factory or (lambda: OpenCVCamera(cam))
        # The real model must exist before the camera is opened at all.
        self._needs_model_file = extractor_factory is None
        self._extractor_factory = extractor_factory or (lambda: IsolatedFaceLandmarker(model_path))
        # Fake cameras in tests need no OS permission unless a test supplies one.
        real_camera = camera_factory is None
        self._authorization: AuthorizationCheck = authorization or (
            camera_authorization if real_camera else (lambda: CameraAuthorization.AUTHORIZED)
        )
        self._request_access: AccessRequest = request_access or request_camera_access
        self._awaiting_permission = False
        # Set when isolation failed; cleared only by the user turning the camera off.
        self._isolation_failure: str | None = None
        # Counts the user's "off" choices. A session's isolation failure counts
        # only if the user has not turned the camera off since it started.
        self._off_choices = 0
        self._session_off_choices = 0
        self._enabled = False
        self._engine: PerceptionEngine | None = None
        self._generation = 0
        self._camera_state = CameraState.DISABLED
        self._camera_detail = ""
        self._last_init_seconds: float | None = None
        self._pending: tuple[int, PerceptionObservation] | None = None
        self._pending_lock = threading.Lock()
        self._last_stats: EngineStats | None = None
        self._last_stop_ms: float | None = None

        # Queued connections: emitted from worker threads, run on the UI thread.
        queued = Qt.ConnectionType.QueuedConnection
        self._observation_signal.connect(self._deliver_observation, queued)
        self._camera_signal.connect(self._deliver_camera_state, queued)
        self._permission_signal.connect(self._on_permission_answer, queued)
        self._workers_done_signal.connect(self._on_workers_done, queued)

        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.setInterval(max(1, round(stale_after * 1000)))
        self._watchdog.timeout.connect(self._on_watchdog)

        # The session being stopped, until its workers have exited and released
        # the camera. While set, no new session may start.
        self._retiring: PerceptionEngine | None = None
        self._retire_started = 0.0
        self._session_started = 0.0
        self._join_timeout = (engine_config or EngineConfig()).join_timeout
        # Fires if the workers miss the stop deadline: RELEASE_UNCONFIRMED.
        self._retire_deadline = QTimer(self)
        self._retire_deadline.setSingleShot(True)
        self._retire_deadline.setInterval(max(1, round(self._join_timeout * 1000)))
        self._retire_deadline.timeout.connect(self._on_retire_deadline)
        # Backstop while RELEASE_UNCONFIRMED: checks whether late workers exited.
        self._reaper = QTimer(self)
        self._reaper.setInterval(500)
        self._reaper.timeout.connect(self._reap)

        self._unsubscribe = [
            bus.subscribe(PausedChanged, lambda _e: self._reconcile()),
            bus.subscribe(VisibilityChanged, lambda _e: self._reconcile()),
        ]

    # -- public API (UI thread) -------------------------------------------

    @property
    def enabled(self) -> bool:
        """The user's choice. The camera may still be off while paused or hidden."""
        return self._enabled

    @property
    def running(self) -> bool:
        return self._engine is not None

    @property
    def camera_state(self) -> CameraState:
        return self._camera_state

    @property
    def camera_detail(self) -> str:
        return self._camera_detail

    @property
    def last_init_seconds(self) -> float | None:
        return self._last_init_seconds

    @property
    def release_confirmed(self) -> bool:
        return self._retiring is None

    @property
    def last_stop_ms(self) -> float | None:
        """Request-to-release time of the last completed stop, in ms."""
        return self._last_stop_ms

    @property
    def model_available(self) -> bool:
        return self._model_path.is_file()

    def stats(self) -> EngineStats | None:
        if self._engine is not None:
            self._last_stats = self._engine.stats()
        return self._last_stats

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self._enabled:
            return
        self._enabled = enabled
        if not enabled:
            self._isolation_failure = None  # the next explicit "on" may try again
            self._off_choices += 1
        log.info("Perception %s by user", "enabled" if enabled else "disabled")
        self._reconcile()

    def toggle(self) -> None:
        self.set_enabled(not self._enabled)

    def shutdown(self) -> bool:
        """Stop everything; used by the app's shutdown hook. Returns False when
        camera release could not be confirmed (the OS releases the device when
        the process exits; the caller logs it)."""
        self._enabled = False
        self._stop_engine()
        engine = self._retiring
        if engine is not None:
            # Quitting: wait (bounded) for the workers instead of returning to
            # an event loop that is about to end.
            remaining = self._join_timeout - (time.monotonic() - self._retire_started)
            if not engine.workers_finished:
                engine.stop_wait(max(0.0, remaining))
            self._conclude_retirement(final=True)
        self._retire_deadline.stop()
        self._reaper.stop()
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        return self._retiring is None

    # -- engine management -------------------------------------------------

    def _should_run(self) -> bool:
        lc = self._lifecycle
        return self._enabled and lc.visible and not lc.paused

    def _reconcile(self) -> None:
        if self._should_run():
            self._start_engine()
        else:
            self._stop_engine()

    def _start_engine(self) -> None:
        if self._engine is not None:
            return
        if self._retiring is not None:
            # One session at a time. _conclude_retirement() reconciles again
            # once the old workers have exited and released the camera.
            self._note_isolation_failure(self._retiring)
            log.info("Camera start deferred: the previous session is still stopping")
            return
        if self._needs_model_file and not self.model_available:
            log.error("Face landmarker model missing at %s", self._model_path)
            self._report_unavailable(
                CameraState.UNAVAILABLE, "face model not installed; run scripts/fetch_model.py"
            )
            return
        if self._isolation_failure is not None:
            self._report_unavailable(CameraState.ISOLATION_UNAVAILABLE, self._isolation_failure)
            return
        if not self._camera_permitted():
            return
        self._generation += 1
        self._session_off_choices = self._off_choices
        self._last_stats = None
        engine = PerceptionEngine(
            self._camera_factory,
            self._extractor_factory,
            _SessionSink(self, self._generation),
            config=self._engine_config,
        )
        self._engine = engine
        self._session_started = time.monotonic()
        engine.start()
        self._watchdog.start()

    def _camera_permitted(self) -> bool:
        """Check, and if needed ask for, OS camera permission before any open.

        The question is asked from the UI thread; the answer comes back through
        a queued signal and re-runs ``_reconcile``. Nothing opens the camera
        while waiting.
        """
        status = self._authorization()
        if status in _REFUSED:
            self._report_unavailable(CameraState.PERMISSION_DENIED, PERMISSION_DENIED_HELP)
            return False
        if status is not CameraAuthorization.NOT_DETERMINED:
            return True  # AUTHORIZED, or UNKNOWN: let the open attempt decide
        if self._awaiting_permission:
            return False
        if not self._request_access(self._permission_signal.emit):
            return True  # could not ask; fall back to opening and reporting failure
        self._awaiting_permission = True
        self._set_camera_state(
            CameraStateChanged(
                self._camera_state,
                CameraState.AWAITING_PERMISSION,
                "waiting for your answer to the macOS camera prompt",
            )
        )
        return False

    def _on_permission_answer(self, granted: bool) -> None:
        self._awaiting_permission = False
        log.info("Camera permission %s", "granted" if granted else "refused")
        if not self._should_run():
            return
        if granted:
            self._reconcile()
        else:
            self._report_unavailable(CameraState.PERMISSION_DENIED, PERMISSION_DENIED_HELP)

    def _report_unavailable(self, state: CameraState, detail: str) -> None:
        self._set_camera_state(CameraStateChanged(self._camera_state, state, detail))
        self._bus.publish(
            PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, time.monotonic())
        )

    def _stop_engine(self) -> None:
        engine = self._engine
        if engine is None:
            if self._camera_state is not CameraState.DISABLED and self._retiring is None:
                self._publish_disabled()
            return
        # Invalidate the session first, so nothing it still sends gets through.
        self._generation += 1
        self._engine = None
        self._watchdog.stop()
        with self._pending_lock:
            self._pending = None
        self._last_stats = engine.stats()
        self._retiring = engine
        self._retire_started = time.monotonic()
        self._set_camera_state(
            CameraStateChanged(self._camera_state, CameraState.STOPPING, "turning the camera off")
        )
        self._retire_deadline.start()
        # Returns at once; the last worker to exit emits _workers_done_signal.
        engine.request_stop(self._workers_done_signal.emit)

    def _on_workers_done(self) -> None:
        """UI thread: the retiring session's workers have left their loops."""
        if self._retiring is not None:
            self._conclude_retirement()

    def _on_retire_deadline(self) -> None:
        engine = self._retiring
        if engine is None or self._camera_state is CameraState.RELEASE_UNCONFIRMED:
            return
        if engine.workers_finished:
            self._conclude_retirement()
            return
        if engine.camera_released:
            # Only the model is late, usually because it was still starting. The
            # camera is off, so do not warn about it; _on_workers_done concludes.
            log.info("Camera released; still waiting for face tracking to end")
            return
        engine.finish_stop()  # keeps the late workers; reports RELEASE_UNCONFIRMED
        log.error(
            "Camera release not confirmed %.1f s after stop was requested", self._join_timeout
        )
        self._set_camera_state(
            CameraStateChanged(
                self._camera_state,
                CameraState.RELEASE_UNCONFIRMED,
                "camera worker did not stop in time; release not confirmed",
            )
        )
        self._bus.publish(
            PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, time.monotonic())
        )
        self._reaper.start()

    def _note_isolation_failure(self, engine: PerceptionEngine) -> None:
        """Keep the camera off after an isolation failure, even if its state
        change never reached the UI thread, unless the user has turned the
        camera off since that session started."""
        failure = engine.isolation_failure
        if failure is not None and self._session_off_choices == self._off_choices:
            self._isolation_failure = failure

    def _conclude_retirement(self, final: bool = False) -> None:
        engine = self._retiring
        if engine is None:
            return
        self._note_isolation_failure(engine)
        if self._camera_state is CameraState.RELEASE_UNCONFIRMED:
            clean = engine.reap()
            if clean:
                log.warning("Camera released late by the previous session")
        else:
            clean = engine.finish_stop()
            if not clean:
                # Workers exited but release() did not confirm (it raised).
                self._set_camera_state(
                    CameraStateChanged(
                        self._camera_state,
                        CameraState.RELEASE_UNCONFIRMED,
                        "camera release not confirmed",
                    )
                )
                self._bus.publish(
                    PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, time.monotonic())
                )
                if not final:
                    self._reaper.start()
                return
        if not clean:
            return
        self._last_stop_ms = (time.monotonic() - self._retire_started) * 1000
        log.info("Perception stopped; camera released after %.0f ms", self._last_stop_ms)
        if self._last_stats is not None:
            log.info(
                "Session of %.0f s: %d frames captured, %d processed, %d skipped, %d dropped",
                self._retire_started - self._session_started,
                self._last_stats.frames_captured,
                self._last_stats.frames_processed,
                self._last_stats.frames_skipped,
                self._last_stats.frames_dropped,
            )
        self._retiring = None
        self._retire_deadline.stop()
        self._reaper.stop()
        self._publish_disabled()
        if not final:
            self._reconcile()

    def _reap(self) -> None:
        if self._retiring is None:
            self._reaper.stop()
            return
        self._conclude_retirement()

    def _publish_disabled(self) -> None:
        self._set_camera_state(CameraStateChanged(self._camera_state, CameraState.DISABLED))
        self._bus.publish(
            PerceptionObservation(ObservationStatus.CAMERA_DISABLED, time.monotonic())
        )

    def _set_camera_state(self, event: CameraStateChanged) -> None:
        if event.current is self._camera_state:
            return
        event = CameraStateChanged(
            self._camera_state, event.current, event.detail, event.init_seconds
        )
        self._camera_state = event.current
        self._camera_detail = event.detail
        if event.init_seconds is not None:
            self._last_init_seconds = event.init_seconds
        self._bus.publish(event)
        self.state_changed.emit()

    # -- delivery from worker threads -------------------------------------

    def _post_observation(self, generation: int, observation: PerceptionObservation) -> None:
        """Worker thread: keep only the newest result and wake the UI thread once."""
        with self._pending_lock:
            wake = self._pending is None
            self._pending = (generation, observation)
        if wake:
            self._observation_signal.emit()

    def _deliver_observation(self) -> None:
        with self._pending_lock:
            pending, self._pending = self._pending, None
        if pending is None:
            return
        generation, observation = pending
        if generation != self._generation or self._engine is None:
            return
        self._watchdog.start()
        self._bus.publish(observation)
        self._report_absence(observation.timestamp)

    def _report_absence(self, at: float) -> None:
        """Tell the engine what the presence logic made of the latest observation."""
        if self._engine is not None:  # a handler may have stopped it
            self._engine.set_absence(at if self._absence_confirmed() else None)

    def _deliver_camera_state(self, payload: object) -> None:
        assert isinstance(payload, tuple)
        generation, event = payload
        if generation != self._generation or self._engine is None:
            return
        assert isinstance(event, CameraStateChanged)
        if event.current is CameraState.DISABLED:
            return  # only the controller itself declares the camera disabled
        if event.current is CameraState.ISOLATION_UNAVAILABLE:
            self._isolation_failure = event.detail
        if event.current is not CameraState.ACTIVE:
            # Measurements from before the problem must not be reused: a
            # result still waiting for the UI thread is dropped with them,
            # and the model goes back to the full rate.
            with self._pending_lock:
                self._pending = None
            self._engine.set_absence(None)
        self._set_camera_state(event)
        if event.current is not CameraState.ACTIVE:
            self._bus.publish(
                PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, time.monotonic())
            )
            self._report_absence(time.monotonic())

    def _on_watchdog(self) -> None:
        if self._engine is None:
            return
        if self._camera_state is CameraState.ACTIVE:
            self._bus.publish(PerceptionObservation(ObservationStatus.STALE, time.monotonic()))
            self._report_absence(time.monotonic())
        self._watchdog.start()
