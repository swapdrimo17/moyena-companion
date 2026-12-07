"""Character behaviour state machine. No Qt imports.

States:
    IDLE      default; gentle idle animation
    REACTING  temporary reaction after a click, ends at a monotonic deadline
    DRAGGING  user is moving the character
    SLEEPING  app is paused

The machine never polls. Callers ask for ``next_deadline()`` and schedule a
single timer, then call ``update()`` when it fires.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState, CharacterStateChanged

Clock = Callable[[], float]


class CharacterModel:
    def __init__(
        self,
        bus: EventBus,
        *,
        reaction_duration: float = 1.2,
        clock: Clock = time.monotonic,
    ) -> None:
        if reaction_duration <= 0:
            raise ValueError("reaction_duration must be positive")
        self._bus = bus
        self._clock = clock
        self._reaction_duration = reaction_duration
        self._state = CharacterState.IDLE
        self._paused = False
        self._reaction_started: float | None = None

    @property
    def state(self) -> CharacterState:
        return self._state

    @property
    def paused(self) -> bool:
        return self._paused

    def _rest_state(self) -> CharacterState:
        return CharacterState.SLEEPING if self._paused else CharacterState.IDLE

    def _transition(self, new: CharacterState) -> None:
        if new is self._state:
            return
        old = self._state
        self._state = new
        if new is not CharacterState.REACTING:
            self._reaction_started = None
        self._bus.publish(CharacterStateChanged(old, new))

    def click(self) -> bool:
        """Start (or restart) a reaction. Returns True if a reaction started."""
        if self._state in (CharacterState.SLEEPING, CharacterState.DRAGGING):
            return False
        self._reaction_started = self._clock()
        self._transition(CharacterState.REACTING)
        return True

    def begin_drag(self) -> None:
        self._transition(CharacterState.DRAGGING)

    def end_drag(self) -> None:
        if self._state is CharacterState.DRAGGING:
            self._transition(self._rest_state())

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        if self._state is not CharacterState.DRAGGING:
            self._transition(self._rest_state())

    def next_deadline(self) -> float | None:
        """Monotonic time at which ``update()`` must next be called, if any."""
        if self._state is CharacterState.REACTING and self._reaction_started is not None:
            return self._reaction_started + self._reaction_duration
        return None

    def reaction_progress(self) -> float:
        """Progress of the current reaction in [0, 1], or 0 when not reacting."""
        if self._state is not CharacterState.REACTING or self._reaction_started is None:
            return 0.0
        elapsed = self._clock() - self._reaction_started
        return min(max(elapsed / self._reaction_duration, 0.0), 1.0)

    def update(self) -> CharacterState:
        """Apply any expired deadline and return the current state."""
        deadline = self.next_deadline()
        if deadline is not None and self._clock() >= deadline:
            self._transition(self._rest_state())
        return self._state
