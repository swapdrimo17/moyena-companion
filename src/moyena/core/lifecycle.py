"""Application lifecycle state, independent of Qt.

Tracks whether the app is running, paused or hidden, and runs shutdown hooks
exactly once in reverse registration order.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import Enum

from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, QuitRequested, VisibilityChanged

log = logging.getLogger(__name__)


class Phase(Enum):
    CREATED = "created"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


class LifecycleError(RuntimeError):
    pass


class Lifecycle:
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._phase = Phase.CREATED
        self._paused = False
        self._visible = True
        self._quit_requested = False
        self._hooks: list[tuple[str, Callable[[], None]]] = []

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def is_active(self) -> bool:
        """True when the character should animate and consume CPU."""
        return self._phase is Phase.RUNNING and self._visible and not self._paused

    def start(self, *, paused: bool = False, visible: bool = True) -> None:
        if self._phase is not Phase.CREATED:
            raise LifecycleError(f"cannot start from {self._phase.value}")
        self._paused = paused
        self._visible = visible
        self._phase = Phase.RUNNING
        log.info("Lifecycle running (paused=%s, visible=%s)", paused, visible)

    def set_paused(self, paused: bool) -> bool:
        """Change paused state. Returns True if the state changed."""
        if self._phase is not Phase.RUNNING or paused == self._paused:
            return False
        self._paused = paused
        self._bus.publish(PausedChanged(paused))
        return True

    def set_visible(self, visible: bool) -> bool:
        """Change visibility. Returns True if the state changed."""
        if self._phase is not Phase.RUNNING or visible == self._visible:
            return False
        self._visible = visible
        self._bus.publish(VisibilityChanged(visible))
        return True

    def request_quit(self, reason: str = "user") -> None:
        """Ask the application to quit. Only the first request is published."""
        if self._quit_requested or self._phase in (Phase.STOPPING, Phase.STOPPED):
            return
        self._quit_requested = True
        log.info("Quit requested (%s)", reason)
        self._bus.publish(QuitRequested(reason))

    def add_shutdown_hook(self, name: str, hook: Callable[[], None]) -> None:
        if self._phase in (Phase.STOPPING, Phase.STOPPED):
            raise LifecycleError("cannot add hooks during or after shutdown")
        self._hooks.append((name, hook))

    def stop(self) -> None:
        """Run shutdown hooks once, newest first. Safe to call repeatedly."""
        if self._phase in (Phase.STOPPING, Phase.STOPPED):
            return
        self._phase = Phase.STOPPING
        log.info("Shutting down")
        for name, hook in reversed(self._hooks):
            try:
                hook()
            except Exception:
                log.exception("Shutdown hook %r failed", name)
        self._hooks.clear()
        self._phase = Phase.STOPPED
        log.info("Shutdown complete")
