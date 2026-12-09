"""Character behaviour state machine. No Qt imports.

States:
    IDLE      default; gentle idle animation
    REACTING  temporary reaction after a click, ends at a monotonic deadline
    DRAGGING  user is moving the character
    SLEEPING  app is paused
    GREETING  temporary acknowledgement when the user returns
    SUGGESTING_BREAK  optional break offer; a click dismisses it, and it ends
              by itself after ``suggestion_duration`` (that is not a dismissal)

Separately from the state, ``awareness`` says what the camera currently tells
the character (off, watching, user away, unavailable). It only changes the
drawing.

The machine never polls. Callers ask for ``next_deadline()`` and schedule a
single timer, then call ``update()`` when it fires.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from moyena.core.event_bus import EventBus
from moyena.core.events import Awareness, AwarenessChanged, CharacterState, CharacterStateChanged

Clock = Callable[[], float]
_TIMED = (CharacterState.REACTING, CharacterState.GREETING, CharacterState.SUGGESTING_BREAK)


class CharacterModel:
    def __init__(
        self,
        bus: EventBus,
        *,
        reaction_duration: float = 1.2,
        greeting_duration: float = 1.6,
        suggestion_duration: float = 45.0,
        clock: Clock = time.monotonic,
    ) -> None:
        if reaction_duration <= 0 or greeting_duration <= 0:
            raise ValueError("reaction and greeting durations must be positive")
        self._bus = bus
        self._clock = clock
        self._reaction_duration = reaction_duration
        self._state = CharacterState.IDLE
        self._paused = False
        self._reaction_started: float | None = None
        self._greeting_duration = greeting_duration
        self._suggestion_duration = suggestion_duration
        self._awareness = Awareness.OFF

    @property
    def state(self) -> CharacterState:
        return self._state

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def awareness(self) -> Awareness:
        return self._awareness

    def set_awareness(self, awareness: Awareness) -> None:
        if awareness is self._awareness:
            return
        old, self._awareness = self._awareness, awareness
        if awareness is not Awareness.WATCHING and self._state is CharacterState.GREETING:
            self._transition(self._rest_state())  # nobody left to greet
        self._bus.publish(AwarenessChanged(old, awareness))

    def _timed(self) -> bool:
        return self._state in _TIMED

    def _duration(self) -> float:
        if self._state is CharacterState.GREETING:
            return self._greeting_duration
        if self._state is CharacterState.SUGGESTING_BREAK:
            return self._suggestion_duration
        return self._reaction_duration

    def _rest_state(self) -> CharacterState:
        return CharacterState.SLEEPING if self._paused else CharacterState.IDLE

    def _transition(self, new: CharacterState) -> None:
        if new is self._state:
            return
        old = self._state
        self._state = new
        if new not in _TIMED:
            self._reaction_started = None
        self._bus.publish(CharacterStateChanged(old, new))

    def click(self) -> bool:
        """Start (or restart) a reaction. Returns True if a reaction started."""
        if self._state in (CharacterState.SLEEPING, CharacterState.DRAGGING):
            return False
        self._reaction_started = self._clock()
        self._transition(CharacterState.REACTING)
        return True

    def greet(self) -> bool:
        """Acknowledge the user's arrival. Only from plain IDLE, so it never
        interrupts a click reaction, a drag or sleep."""
        if self._state is not CharacterState.IDLE:
            return False
        self._reaction_started = self._clock()
        self._transition(CharacterState.GREETING)
        return True

    def suggest_break(self) -> bool:
        """Offer a break. Only from plain IDLE: never over a reaction, a drag,
        a greeting or sleep."""
        if self._state is not CharacterState.IDLE:
            return False
        self._reaction_started = self._clock()
        self._transition(CharacterState.SUGGESTING_BREAK)
        return True

    def dismiss_suggestion(self) -> bool:
        """The user dismissed the break offer. Returns True if one was showing."""
        if self._state is not CharacterState.SUGGESTING_BREAK:
            return False
        self._transition(self._rest_state())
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
        if self._timed() and self._reaction_started is not None:
            return self._reaction_started + self._duration()
        return None

    def reaction_progress(self) -> float:
        """Progress of the current reaction or greeting in [0, 1], else 0."""
        if not self._timed() or self._reaction_started is None:
            return 0.0
        elapsed = self._clock() - self._reaction_started
        return min(max(elapsed / self._duration(), 0.0), 1.0)

    def update(self) -> CharacterState:
        """Apply any expired deadline and return the current state."""
        deadline = self.next_deadline()
        if deadline is not None and self._clock() >= deadline:
            self._transition(self._rest_state())
        return self._state
