"""Minimal synchronous, typed publish/subscribe bus.

Dispatch is synchronous and happens on the caller's thread. A handler that
raises is logged and does not stop delivery to other handlers. The log names
the handler and the event's type, never the event's contents: perception and
state events carry biometric measurements. Background components added later
should hand events to the UI thread (for example with a queued Qt signal)
before publishing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, TypeVar

from moyena.core.events import Event

log = logging.getLogger(__name__)

E = TypeVar("E", bound=Event)
Handler = Callable[[E], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[type[Event], list[Callable[[Any], None]]] = {}

    def subscribe(self, event_type: type[E], handler: Handler[E]) -> Callable[[], None]:
        """Register ``handler`` for ``event_type``. Returns an unsubscribe function."""
        handlers = self._handlers.setdefault(event_type, [])
        handlers.append(handler)

        def unsubscribe() -> None:
            if handler in handlers:
                handlers.remove(handler)

        return unsubscribe

    def publish(self, event: Event) -> None:
        """Deliver ``event`` to handlers of its exact type, in subscription order."""
        # Copy so handlers may unsubscribe during dispatch.
        for handler in list(self._handlers.get(type(event), ())):
            try:
                handler(event)
            except Exception:
                log.exception(
                    "Event handler %s failed for %s", _name(handler), type(event).__name__
                )

    def handler_count(self, event_type: type[Event]) -> int:
        return len(self._handlers.get(event_type, ()))


def _name(handler: Callable[..., object]) -> str:
    """A handler's qualified name. Not ``repr``: a bound method's repr would
    include its object's, which may hold measurements."""
    name = getattr(handler, "__qualname__", None)
    return name if isinstance(name, str) else type(handler).__qualname__
