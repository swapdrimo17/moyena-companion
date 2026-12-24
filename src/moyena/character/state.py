"""Character behaviour state machine. No Qt imports.

States:
    IDLE      default; gentle idle animation
    REACTING  temporary reaction after a click, ends at a monotonic deadline
    DRAGGING  user is moving the character
    SLEEPING  app is paused
    GREETING  temporary acknowledgement when the user returns
    SUGGESTING_BREAK  optional break offer; a click dismisses it, and it ends
              by itself after ``suggestion_duration`` (that is not a dismissal)
    CHECKING_IN  Phase 5C.1: a check-in bubble with options; like the break
              offer, a click dismisses it, an option answers it, and it ends by
              itself after ``check_in_duration`` (ignored is not a "no")
    CONVERSING  M1: the user clicked her and she answers with a bubble and
              replies; ends by itself after ``conversation_duration``

Which state may follow which is decided by the transition table in
``moyena.character.transitions``; the methods here only name the trigger and
run the entry and exit actions.

With ``ambient=True`` an ``AmbientDirector`` plays varied ambient behaviours
(breathing, blinking, looking around, ...) while the state is IDLE. The public
state stays IDLE; the current behaviour is exposed separately as ``ambient``.

Separately from the state, ``awareness`` says what the camera currently tells
the character (off, watching, user away, unavailable). It only changes the
drawing.

The machine never polls. Callers ask for ``next_deadline()`` and schedule a
single timer, then call ``update()`` when it fires.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from moyena.character.ambient import AmbientDirector, AmbientSnapshot, AmbientView
from moyena.character.behaviours import DEFAULT_ACTIVITY_FREQUENCY, AmbientBehaviour
from moyena.character.personality import Personality
from moyena.character.transitions import MODE_OF, TABLE, TIMED, Mode, Rule, Trigger, resolve_target
from moyena.character.utility import Surroundings, drowsiness, stillness
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    Awareness,
    AwarenessChanged,
    CharacterState,
    CharacterStateChanged,
    ExitCause,
)
from moyena.state.schema import ActivityState, ComputerState

Clock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class CharacterSnapshot:
    """Everything a diagnostics view needs, built on request (cheap; nothing
    is collected while nobody asks)."""

    state: CharacterState
    mode: Mode
    priority: int
    paused: bool
    awareness: Awareness
    revision: int
    deadline_in: float | None  # seconds until update() is next needed
    last_interruption: str  # the last timed state cut off by a higher mode
    ambient: AmbientSnapshot | None  # None when ambient behaviour is off


class CharacterModel:
    def __init__(
        self,
        bus: EventBus,
        *,
        reaction_duration: float = 1.2,
        greeting_duration: float = 1.6,
        suggestion_duration: float = 45.0,
        check_in_duration: float = 30.0,
        conversation_duration: float = 30.0,
        clock: Clock = time.monotonic,
        ambient: bool = False,
        personality: Personality | None = None,
        seed: int | None = None,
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
        self._check_in_duration = check_in_duration
        self._conversation_duration = conversation_duration
        self._awareness = Awareness.OFF
        self._revision = 0
        self.last_interruption = ""  # why the last timed state was cut off, for diagnostics
        self._director: AmbientDirector | None = None
        if ambient:
            self._director = AmbientDirector(personality=personality, seed=seed)
            self._director.enter(clock())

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

    def _fire(self, trigger: Trigger, cause: ExitCause | None = None) -> bool:
        """Apply the table row for ``trigger``. True if a state was entered.
        ``cause`` overrides the row's exit cause (the guard still applies)."""
        rule = TABLE[(self._state, trigger)]
        if cause is not None and not rule.refused:
            rule = replace(rule, cause=cause)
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
        if self._director is not None and MODE_OF[old] is Mode.AMBIENT:
            self._director.leave(now, trigger.value)
        if rule.cause is ExitCause.INTERRUPTED:
            self.last_interruption = f"{old.value} interrupted by {trigger.value} ({rule.note})"
        # Entry actions.
        self._state = target
        self._reaction_started = now if target in TIMED else None
        if self._director is not None and MODE_OF[target] is Mode.AMBIENT:
            self._director.enter(now)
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
        if self._state is CharacterState.CHECKING_IN:
            return self._check_in_duration
        if self._state is CharacterState.CONVERSING:
            return self._conversation_duration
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

    def check_in(self) -> bool:
        """Phase 5C.1: show a check-in. Only from plain IDLE, like a break
        offer. True if it is now shown."""
        return self._fire(Trigger.CHECK_IN)

    def converse(self) -> bool:
        """M1: the user clicked the character: start the one conversation.
        From IDLE, over a click reaction, or over a proactive bubble (which
        ends INTERRUPTED, never DISMISSED). Refused while dragged, asleep or
        already conversing. True if the conversation is now shown."""
        return self._fire(Trigger.CONVERSE)

    def answer(self) -> bool:
        """Phase 5C.1: the user clicked an option on the check-in, break
        offer or (M1) conversation. It ends ANSWERED and a short acknowledgement reaction plays.
        True if an offer with options was showing."""
        return self._fire(Trigger.ANSWER)

    def complete_check_in(self) -> bool:
        """Phase 5C.1: end a check-in that asks nothing (a hello after a quiet
        stretch) once its words have been read, as if its deadline had passed
        (COMPLETED). True if one was showing."""
        if self._state is not CharacterState.CHECKING_IN:
            return False
        return self._fire(Trigger.DEADLINE)

    def dismiss_suggestion(self) -> bool:
        """The user dismissed the break offer, check-in or (M1) conversation.
        Returns True if one was showing."""
        return self._fire(Trigger.DISMISS)

    def withdraw_suggestion(self) -> bool:
        """The app withdraws the break offer or check-in (e.g. quiet mode turned on). Same
        guard as a dismissal, but the offer ends CANCELLED: the user did not
        say "not now", so no dismissal snooze follows. True if one was showing."""
        return self._fire(Trigger.DISMISS, ExitCause.CANCELLED)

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
        if self._director is not None:
            return self._director.deadline  # end of the current ambient clip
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
            if self._state in TIMED:
                self._fire(Trigger.DEADLINE)
            elif self._director is not None and self._director.advance(self._clock()):
                self._revision += 1
        return self._state

    # -- ambient behaviour ---------------------------------------------------

    @property
    def ambient(self) -> AmbientView | None:
        """The ambient behaviour being played (id, progress, mirrored), or None
        when the character is not in Ambient or ambient behaviour is off."""
        if self._director is None:
            return None
        return self._director.view(self._clock())

    @property
    def behaviours(self) -> tuple[str, ...]:
        """Ids of the ambient behaviours the character has, () when it has none."""
        return () if self._director is None else self._director.behaviours

    @property
    def still(self) -> bool:
        """Only breathing and blinking suit the moment (quiet or calm mode, a
        call, a locked screen): the rule that ambient clips follow, for a character that also
        moves between them."""
        if self._director is None:
            return False
        context = self._director.context
        locked = context.computer in (ComputerState.LOCKED, ComputerState.SLEEPING)
        return locked or stillness(context) is not None

    @property
    def drowsiness(self) -> float:
        """0 by day, up to 1 in the small hours."""
        return 0.0 if self._director is None else drowsiness(self._director.context)

    def set_catalogue(self, catalogue: tuple[AmbientBehaviour, ...]) -> bool:
        """Another appearance, other things to do. True if the running clip
        changed (the caller should re-sync its timers)."""
        if self._director is None:
            return False
        changed = self._director.set_catalogue(catalogue, self._clock())
        if changed:
            self._revision += 1
        return changed

    @property
    def personality(self) -> Personality | None:
        return None if self._director is None else self._director.personality

    @property
    def seed(self) -> int | None:
        return None if self._director is None else self._director.seed

    def set_context(
        self,
        *,
        activity: ActivityState | None = None,
        computer: ComputerState | None = None,
        quiet: bool | None = None,
        calm: bool | None = None,
        surroundings: Surroundings | None = None,
    ) -> bool:
        """Update what the ambient selector may consider; None keeps a value.

        Only the character's own behaviour depends on this. Returns True when
        the running clip changed (the caller should re-sync its timers).
        """
        if self._director is None:
            return False
        old = self._director.context
        new = replace(
            old,
            activity=old.activity if activity is None else activity,
            computer=old.computer if computer is None else computer,
            quiet=old.quiet if quiet is None else quiet,
            calm=old.calm if calm is None else calm,
        )
        if surroundings is not None:
            new = replace(
                new,
                watching=surroundings.watching,
                mic_in_use=surroundings.mic_in_use,
                category=surroundings.category,
                hour=surroundings.hour,
                long_stretch=surroundings.long_stretch,
                promise_pending=surroundings.promise_pending,
            )
        if new == old:
            return False
        changed = self._director.set_context(new, self._clock())
        if changed:
            self._revision += 1
        return changed

    def set_preferences(
        self,
        *,
        hop_frequency: str,
        arrival: bool,
        activity_frequency: str = DEFAULT_ACTIVITY_FREQUENCY,
    ) -> None:
        """The user's animation preferences (see AmbientDirector.set_preferences)."""
        if self._director is not None:
            self._director.set_preferences(
                hop_frequency=hop_frequency,
                arrival=arrival,
                activity_frequency=activity_frequency,
            )

    def set_movement(self, frequency: str | None) -> None:
        """Phase 5B: None keeps the character stationary; a frequency level lets
        the ambient selector choose short explorations (see
        AmbientDirector.set_movement)."""
        if self._director is not None:
            self._director.set_movement(frequency)

    def set_ambient_suspended(self, suspended: bool) -> bool:
        """Stop choosing ambient clips while the character cannot be seen
        (hidden, covered, locked screen). True if the deadline changed."""
        if self._director is None:
            return False
        changed = self._director.set_suspended(suspended, self._clock())
        if changed:
            self._revision += 1
        return changed

    def arrive(self) -> str | None:
        """The user switched app or desktop and the character is now seen on
        the new screen: play the arrival. Only in plain IDLE, so it never
        overrides a click, drag, pause, greeting or break offer. Returns None
        if it started, else why not (for the log)."""
        if self._director is None:
            return "ambient behaviour is off"
        if self._state is not CharacterState.IDLE:
            return f"character is {self._state.value}"
        reason = self._director.play("arrive", self._clock())
        if reason is None:
            self._revision += 1
        return reason

    def preview(self, behaviour_id: str) -> bool:
        """DEVELOPER ONLY. Play one ambient behaviour now, regardless of utility,
        cooldowns, calm or quiet mode. Refused (False) unless the character is
        in Ambient, so it never overrides a click, drag, pause or offer. It does
        not touch the human state or the behaviour policy."""
        if self._director is None or self._state is not CharacterState.IDLE:
            return False
        if not self._director.preview(behaviour_id, self._clock()):
            return False
        self._revision += 1
        return True

    def snapshot(self) -> CharacterSnapshot:
        now = self._clock()
        deadline = self.next_deadline()
        return CharacterSnapshot(
            state=self._state,
            mode=self.mode,
            priority=self.mode.priority,
            paused=self._paused,
            awareness=self._awareness,
            revision=self._revision,
            deadline_in=None if deadline is None else deadline - now,
            last_interruption=self.last_interruption,
            ambient=None if self._director is None else self._director.snapshot(now),
        )
