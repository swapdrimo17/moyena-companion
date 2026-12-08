"""Turns behaviour decisions into character behaviour (rendering layer).

Only proactive decisions reach the character. The policy has already applied
cooldowns, duplicate suppression, dismissal and quiet mode; this layer only
asks the character model, which in turn refuses to interrupt anything but
plain IDLE.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.state.events import BehaviourDecided
from moyena.state.schema import DecisionKind

log = logging.getLogger(__name__)


class StateReactions:
    def __init__(
        self,
        bus: EventBus,
        model: CharacterModel,
        *,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._bus = bus
        self._model = model
        self._on_change = on_change
        self._unsubscribe: Callable[[], None] | None = None
        self.last_acted: DecisionKind | None = None

    def attach(self) -> None:
        if self._unsubscribe is None:
            self._unsubscribe = self._bus.subscribe(BehaviourDecided, self.on_decision)

    def detach(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    def on_decision(self, event: BehaviourDecided) -> None:
        d = event.decision
        acted = False
        if d.kind is DecisionKind.GREET:
            acted = self._model.greet()
        elif d.kind is DecisionKind.SUGGEST_BREAK:
            acted = self._model.suggest_break()
        if acted:
            self.last_acted = d.kind
            log.info("Character: %s (%s)", d.kind.value, d.reason)
        else:
            log.info("Character busy; %s not shown (%s)", d.kind.value, d.reason)
        if self._on_change is not None:
            self._on_change()
