"""Temporary character reactions to presence, to prove the integration.

This is deliberately minimal and not the character's personality:

    user appears           -> short GREETING, awareness WATCHING
    user leaves            -> awareness USER_AWAY (character idles)
    camera not working     -> awareness UNAVAILABLE (badge)
    camera view blocked    -> awareness UNAVAILABLE (badge), never "user away"
    camera switched off    -> awareness OFF (normal Phase 1 behaviour)

Since Phase 3 the app passes ``greet=False``: greetings come from the
behaviour policy (after a confirmed return), and this class only sets the
camera badge. Presence is already debounced by ``PresenceTracker``. On top of that, a greeting
has a cooldown, so someone hovering at the edge of the frame is not greeted
over and over.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import Awareness
from moyena.interpretation.presence import Presence, PresenceChanged

Clock = Callable[[], float]

_AWARENESS = {
    Presence.DISABLED: Awareness.OFF,
    Presence.UNAVAILABLE: Awareness.UNAVAILABLE,
    Presence.OBSTRUCTED: Awareness.UNAVAILABLE,
    Presence.UNKNOWN: Awareness.WATCHING,
    Presence.PRESENT: Awareness.WATCHING,
    Presence.ABSENT: Awareness.USER_AWAY,
}


class PerceptionReactions:
    def __init__(
        self,
        bus: EventBus,
        model: CharacterModel,
        *,
        greet_cooldown: float = 30.0,
        greet: bool = True,
        on_change: Callable[[], None] | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._bus = bus
        self._model = model
        self._cooldown = greet_cooldown
        self._greet = greet  # False when the behaviour policy owns greetings
        self._on_change = on_change
        self._clock = clock
        self._last_greeting: float | None = None
        self._unsubscribe: Callable[[], None] | None = None

    def attach(self) -> None:
        """Subscribe once. A second call does nothing, so handlers never double up."""
        if self._unsubscribe is None:
            self._unsubscribe = self._bus.subscribe(PresenceChanged, self.on_presence)

    def detach(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    def on_presence(self, event: PresenceChanged) -> None:
        self._model.set_awareness(_AWARENESS[event.current])
        if event.current is Presence.DISABLED:
            self._last_greeting = None  # a fresh camera session may greet again
        if event.current is Presence.PRESENT and self._greet:
            now = self._clock()
            cooled = self._last_greeting is None or now - self._last_greeting >= self._cooldown
            if cooled and self._model.greet():
                self._last_greeting = now
        if self._on_change is not None:
            self._on_change()
