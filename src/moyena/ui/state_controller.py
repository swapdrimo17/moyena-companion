"""Qt side of the human-state engine: feeds it and ticks it on the UI thread.

Perception events already arrive on the UI thread through the bus, so the
engine (which is not thread-safe) is only ever touched here. A 1 s timer polls
the non-camera activity sensors (microseconds per poll), checks for sleep,
ticks the engine, and publishes ``HumanStateUpdated`` and, for proactive
decisions, ``BehaviourDecided``.

The engine runs with the camera off too: presence and activity then come from
the activity sensors, and fatigue evidence reports INSUFFICIENT.

When the camera ends (turned off, failed, isolation lost) the engine forgets
its data in that same event, and ``last`` is replaced at once by a copy
without camera data, republished so no subscriber keeps the old one. The
presence logic's ``absence_confirmed`` is passed to the engine after every
observation; an offer the policy withdraws is announced as ``OfferWithdrawn``.

Logging: only categorical text reaches the log (``out.transitions``,
``decision.reason``). Measurements stay in ``transition_details`` and
``decision.detail``, which only the diagnostics panel shows.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer

from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, VisibilityChanged
from moyena.interpretation.presence import PresenceChanged
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.state.activity import (
    ActivitySource,
    SleepDetector,
    SystemEvent,
    SystemEventKind,
    create_activity_source,
)
from moyena.state.engine import CAMERA_OFF, EngineOutput, HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.policy import BehaviourPolicy, PolicyConfig

log = logging.getLogger(__name__)

Clock = Callable[[], float]


class StateController(QObject):
    def __init__(
        self,
        bus: EventBus,
        *,
        activity_source: ActivitySource | None = None,
        sleep_detector: SleepDetector | None = None,
        policy_config: PolicyConfig | None = None,
        interval: float = 1.0,
        clock: Clock = time.monotonic,
        absence_confirmed: Callable[[], bool] = lambda: False,
    ) -> None:
        """``absence_confirmed``: the presence logic's verdict that nobody is
        in view (``PresenceTracker.absence_confirmed``)."""
        super().__init__()
        self._bus = bus
        self._clock = clock
        self._absence_confirmed = absence_confirmed
        self.source = activity_source or create_activity_source()
        self._sleep = sleep_detector or SleepDetector()
        self.engine = HumanStateEngine(
            policy=BehaviourPolicy(policy_config),
            activity_available=self.source.idle_available,
            lock_available=self.source.lock_available,
        )
        self.last: EngineOutput | None = None
        self.tick_seconds: list[float] = []  # recent tick costs, for diagnostics
        # Per-stage wall times (s) of recent ticks, for profiling (Phase 3.1).
        self.tick_stages: deque[dict[str, float]] = deque(maxlen=3600)
        self._timer = QTimer(self)
        self._timer.setInterval(max(1, round(interval * 1000)))
        self._timer.timeout.connect(self.tick)
        self._unsubscribe = [
            bus.subscribe(PerceptionObservation, self._on_observation),
            bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current)),
            bus.subscribe(CameraStateChanged, self._on_camera_state),
            bus.subscribe(PausedChanged, self._on_paused),
            bus.subscribe(VisibilityChanged, self._on_visibility),
        ]

    # -- control -------------------------------------------------------------

    def start(self) -> None:
        self.engine.on_system(SystemEvent(SystemEventKind.APP_STARTED, self._clock()))
        self._sleep.poll()
        self._timer.start()
        self.tick()

    def stop(self) -> None:
        self._timer.stop()
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        self.engine.forget_camera_data(self._clock())  # nothing biometric outlives the session
        self.last = None
        closer = getattr(self.source, "close", None)
        if callable(closer):
            closer()

    @property
    def quiet(self) -> bool:
        return self.engine.policy.quiet

    def set_quiet(self, quiet: bool) -> None:
        self.engine.policy.set_quiet(quiet)
        log.info("Quiet mode %s", "on" if quiet else "off")

    def dismiss(self) -> None:
        self.engine.policy.dismiss(self._clock())
        log.info("Break suggestion dismissed")

    def reset_baseline(self) -> None:
        self.engine.reset_baseline()
        log.info("Personal baseline reset")

    # -- events --------------------------------------------------------------

    def _on_observation(self, obs: PerceptionObservation) -> None:
        self.engine.on_observation(obs)
        self.engine.on_camera_absence(self._absence_confirmed())

    def _on_camera_state(self, event: CameraStateChanged) -> None:
        self.engine.on_camera_state(event.current, self._clock())
        if event.current in CAMERA_OFF and self.last is not None:
            # Nothing camera-derived may wait for the next tick to be dropped.
            self.last = self.engine.without_camera(self.last)
            self._bus.publish(HumanStateUpdated(self.last))
        self._withdraw()

    def _withdraw(self) -> None:
        """Take down offers on screen whose basis is gone (policy decides)."""
        for request_id, reason in self.engine.policy.withdrawals(self._clock()):
            log.info("Offer #%d withdrawn: %s", request_id, reason)  # categorical
            self._bus.publish(OfferWithdrawn(request_id, reason))

    def _on_paused(self, event: PausedChanged) -> None:
        kind = SystemEventKind.APP_PAUSED if event.paused else SystemEventKind.APP_RESUMED
        self.engine.on_system(SystemEvent(kind, self._clock()))

    def _on_visibility(self, event: VisibilityChanged) -> None:
        kind = SystemEventKind.APP_SHOWN if event.visible else SystemEventKind.APP_HIDDEN
        self.engine.on_system(SystemEvent(kind, self._clock()))

    def tick(self) -> None:
        pc = time.perf_counter
        started, cpu0 = pc(), time.thread_time()
        woke = self._sleep.poll()
        if woke is not None:
            log.info("System woke after %.0f s asleep", woke.seconds or 0.0)
            self.engine.on_system(woke)
        t1 = pc()
        sample = self.source.sample()
        t2 = pc()
        self.engine.on_activity(sample)
        self.engine.on_camera_absence(self._absence_confirmed())
        out = self.engine.tick(self._clock())
        t3 = pc()
        self.last = out
        for t in out.transitions:  # categorical: never a measurement
            log.info("State %s", t)
        self.tick_seconds = [*self.tick_seconds[-59:], t3 - started]
        self._bus.publish(HumanStateUpdated(out))
        self._withdraw()
        if out.decision.proactive:
            log.info("Decision %s: %s", out.decision.kind.value, out.decision.reason)
            self._bus.publish(BehaviourDecided(out.decision))
        t4 = pc()
        self.tick_stages.append(
            {
                "at": started,
                "sleep_poll": t1 - started,
                "sensor_poll": t2 - t1,
                "engine": t3 - t2,
                "publish": t4 - t3,
                "total": t4 - started,
                "cpu": time.thread_time() - cpu0,
            }
        )
