"""Character behaviour state machine. No Qt imports.

States:
    IDLE      default; gentle idle animation
    REACTING  temporary reaction after a click, ends at a monotonic deadline
    DRAGGING  user is moving the character
    SLEEPING  app is paused
    GREETING  temporary acknowledgement when the user returns
    SUGGESTING_BREAK  optional break offer; a click dismisses it, and it ends
              by itself after ``suggestion_duration`` (that is not a dismissal)

Which state may follow which is decided by the transition table in
``moyena.character.transitions``; the methods here only name the trigger and
run the entry and exit actions.

Separately from the state, ``awareness`` says what the camera currently tells
the character (off, watching, user away, unavailable). It only changes the
drawing.

The machine never polls. Callers ask for ``next_deadline()`` and schedule a
single timer, then call ``update()`` when it fires.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from moyena.character.transitions import MODE_OF, TABLE, TIMED, Mode, Rule, Trigger, resolve_target
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    Awareness,
    AwarenessChanged,
    CharacterState,
    CharacterStateChanged,
    ExitCause,
)

Clock = Callable[[], float]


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
        self._reaction_started: float | None = None  # start of the current timed state
        self._greeting_duration = greeting_duration
        self._suggestion_duration = suggestion_duration
        self._awareness = Awareness.OFF
        self._revision = 0
        self.last_interruption = ""  # why the last timed state was cut off, for diagnostics

    @property
    def state(self) -> CharacterState:
        return self._state

    @property
    def mode(self) -> Mode:
        return MODE_OF[self._state]

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def awareness(self) -> Awareness:
        return self._awareness

    @property
    def revision(self) -> int:
        """Increments on every state entry or restart. The renderer starts a
        pose blend whenever it changes."""
        return self._revision

    # -- transitions ---------------------------------------------------------

    def _fire(self, trigger: Trigger) -> bool:
        """Apply the table row for ``trigger``. True if a state was entered."""
        rule = TABLE[(self._state, trigger)]
        target = resolve_target(rule, paused=self._paused)
        if target is None or (target is self._state and not rule.restart):
            return False
        self._enter(target, rule, trigger)
        return True

    def _enter(self, target: CharacterState, rule: Rule, trigger: Trigger) -> None:
        now = self._clock()
        old = self._state
        self._revision += 1
        if target is old:  # restart: fresh deadline, no state change to announce
            self._reaction_started = now
            return
        # Exit actions.
        if rule.cause is ExitCause.INTERRUPTED:
            self.last_interruption = f"{old.value} interrupted by {trigger.value} ({rule.note})"
        # Entry actions.
        self._state = target
        self._reaction_started = now if target in TIMED else None
        self._bus.publish(CharacterStateChanged(old, target, rule.cause))

    # -- public API ----------------------------------------------------------

    def set_awareness(self, awareness: Awareness) -> None:
        if awareness is self._awareness:
            return
        old, self._awareness = self._awareness, awareness
        if awareness is not Awareness.WATCHING:
            self._fire(Trigger.AWARENESS_LOST)  # ends a greeting: nobody left to greet
        self._bus.publish(AwarenessChanged(old, awareness))

    def _duration(self) -> float:
        if self._state is CharacterState.GREETING:
            return self._greeting_duration
        if self._state is CharacterState.SUGGESTING_BREAK:
            return self._suggestion_duration
        return self._reaction_duration

    def click(self) -> bool:
        """Start (or restart) a reaction. Returns True if a reaction started."""
        return self._fire(Trigger.CLICK)

    def greet(self) -> bool:
        """Acknowledge the user's arrival. Only from plain IDLE, so it never
        interrupts a click reaction, a drag or sleep. True if it is now shown."""
        return self._fire(Trigger.GREET)

    def suggest_break(self) -> bool:
        """Offer a break. Only from plain IDLE: never over a reaction, a drag,
        a greeting or sleep. True if it is now shown."""
        return self._fire(Trigger.SUGGEST_BREAK)

    def dismiss_suggestion(self) -> bool:
        """The user dismissed the break offer. Returns True if one was showing."""
        return self._fire(Trigger.DISMISS)

    def begin_drag(self) -> None:
        self._fire(Trigger.DRAG_START)

    def end_drag(self) -> None:
        self._fire(Trigger.DRAG_END)

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._fire(Trigger.PAUSE if paused else Trigger.RESUME)

    def next_deadline(self) -> float | None:
        """Monotonic time at which ``update()`` must next be called, if any."""
        if self._state in TIMED and self._reaction_started is not None:
            return self._reaction_started + self._duration()
        return None

    def reaction_progress(self) -> float:
        """Progress of the current reaction or greeting in [0, 1], else 0."""
        if self._state not in TIMED or self._reaction_started is None:
            return 0.0
        elapsed = self._clock() - self._reaction_started
        return min(max(elapsed / self._duration(), 0.0), 1.0)

    def update(self) -> CharacterState:
        """Apply any expired deadline and return the current state."""
        deadline = self.next_deadline()
        if deadline is not None and self._clock() >= deadline:
            self._fire(Trigger.DEADLINE)
        return self._state
