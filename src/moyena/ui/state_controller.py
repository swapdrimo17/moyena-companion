"""Qt side of the human-state engine: feeds it and ticks it on the UI thread.

Perception events already arrive on the UI thread through the bus, so the
engine (which is not thread-safe) is only ever touched here. A 1 s timer polls
the non-camera activity sensors (microseconds per poll), checks for sleep,
ticks the engine, and publishes ``HumanStateUpdated`` and, for proactive
decisions, ``BehaviourDecided``.

The engine runs with the camera off too: presence and activity then come from
the activity sensors, and fatigue evidence reports INSUFFICIENT.
"""

from __future__ import annotations

import logging
import time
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
from moyena.state.engine import EngineOutput, HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated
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
    ) -> None:
        super().__init__()
        self._bus = bus
        self._clock = clock
        self.source = activity_source or create_activity_source()
        self._sleep = sleep_detector or SleepDetector()
        self.engine = HumanStateEngine(
            policy=BehaviourPolicy(policy_config),
            activity_available=self.source.idle_available,
            lock_available=self.source.lock_available,
        )
        self.last: EngineOutput | None = None
        self.tick_seconds: list[float] = []  # recent tick costs, for diagnostics
        self._timer = QTimer(self)
        self._timer.setInterval(max(1, round(interval * 1000)))
        self._timer.timeout.connect(self.tick)
        self._unsubscribe = [
            bus.subscribe(PerceptionObservation, self.engine.on_observation),
            bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current)),
            bus.subscribe(CameraStateChanged, lambda e: self.engine.on_camera_state(e.current)),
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
        self.engine.reset_baseline()  # nothing biometric outlives the session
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

    def _on_paused(self, event: PausedChanged) -> None:
        kind = SystemEventKind.APP_PAUSED if event.paused else SystemEventKind.APP_RESUMED
        self.engine.on_system(SystemEvent(kind, self._clock()))

    def _on_visibility(self, event: VisibilityChanged) -> None:
        kind = SystemEventKind.APP_SHOWN if event.visible else SystemEventKind.APP_HIDDEN
        self.engine.on_system(SystemEvent(kind, self._clock()))

    def tick(self) -> None:
        started = time.perf_counter()
        woke = self._sleep.poll()
        if woke is not None:
            log.info("System woke after %.0f s asleep", woke.seconds or 0.0)
            self.engine.on_system(woke)
        self.engine.on_activity(self.source.sample())
        out = self.engine.tick(self._clock())
        self.last = out
        for t in out.transitions:
            log.info("State %s", t)
        self.tick_seconds = [*self.tick_seconds[-59:], time.perf_counter() - started]
        self._bus.publish(HumanStateUpdated(out))
        if out.decision.proactive:
            log.info("Decision %s: %s", out.decision.kind.value, out.decision.reason)
            self._bus.publish(BehaviourDecided(out.decision))
