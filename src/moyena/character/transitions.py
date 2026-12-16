"""The character's mode hierarchy and its transition table, as data. No Qt.

Every way the character can change state is one row of ``TABLE``, keyed by
(current state, trigger). A row either names a target state or refuses, with
the reason written down. Keeping refusals as explicit rows is what makes the
table complete and reviewable: nothing is decided by an ``if`` hidden in a
method, and tests iterate the table instead of trusting it.

Modes group the public ``CharacterState`` values into a hierarchical layer.
Priorities say which mode may cut off which, but the rows
are the authority, not the numbers: a click on a break offer is a dismissal
(handled by the app before ``click()`` is ever called), and a greeting never
starts from a reaction, a drag or sleep even though nothing "outranks" it there
by number alone.

``cause`` on a row says how the *current* state ends if the row is taken. It
matters for the timed states (REACTING, GREETING, SUGGESTING_BREAK,
CHECKING_IN), whose exit
cause interaction delivery tracking relies on. Untimed states (IDLE, SLEEPING,
DRAGGING) always report ``ExitCause.NONE``.

Phase 5C.1 adds CHECKING_IN (a proactive check-in bubble with options, from
the behaviour policy) and two triggers: CHECK_IN, and ANSWER (the user clicked
one of the bubble's options). An answer ends the check-in or break offer with
cause ANSWERED and plays a short acknowledgement reaction.

Milestone 1 adds CONVERSING (Interacting): the user clicked the character and
she answers with a bubble and replies. CONVERSE starts it from IDLE, over a
click reaction, and over any proactive bubble (which ends INTERRUPTED: the
user's click is never read as "not now"). Nothing proactive starts over a
conversation, and a second CONVERSE (a double click) is refused, so there is
only ever one. A drag or pause cuts it off; DISMISS (a click on its words)
closes it; it ends by itself at its deadline; an ANSWER ends it like an offer.
A context moment from the behaviour policy is shown as CHECKING_IN.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from moyena.core.events import CharacterState, ExitCause

S = CharacterState
C = ExitCause


class Mode(Enum):
    """Parent states of the hierarchy, highest priority first."""

    HELD = "held"  # being dragged
    ASLEEP = "asleep"  # app paused
    INTERACTING = "interacting"  # click reaction or conversation
    PROACTIVE = "proactive"  # greeting, break offer or check-in, from the behaviour policy
    AMBIENT = "ambient"  # default; ambient behaviours are chosen inside it

    @property
    def priority(self) -> int:
        return PRIORITY[self]


PRIORITY: dict[Mode, int] = {
    Mode.HELD: 100,
    Mode.ASLEEP: 90,
    Mode.INTERACTING: 80,
    Mode.PROACTIVE: 60,
    Mode.AMBIENT: 10,
}

MODE_OF: dict[CharacterState, Mode] = {
    S.DRAGGING: Mode.HELD,
    S.SLEEPING: Mode.ASLEEP,
    S.REACTING: Mode.INTERACTING,
    S.CONVERSING: Mode.INTERACTING,
    S.GREETING: Mode.PROACTIVE,
    S.SUGGESTING_BREAK: Mode.PROACTIVE,
    S.CHECKING_IN: Mode.PROACTIVE,
    S.IDLE: Mode.AMBIENT,
}

# Which modes may cut a mode off (the design's interruption table).
INTERRUPTIBLE_BY: dict[Mode, frozenset[Mode]] = {
    Mode.HELD: frozenset(),
    Mode.ASLEEP: frozenset({Mode.HELD}),
    Mode.INTERACTING: frozenset({Mode.HELD, Mode.ASLEEP}),
    Mode.PROACTIVE: frozenset({Mode.HELD, Mode.ASLEEP, Mode.INTERACTING}),
    Mode.AMBIENT: frozenset({Mode.HELD, Mode.ASLEEP, Mode.INTERACTING, Mode.PROACTIVE}),
}

# States that end by themselves at a deadline.
TIMED: frozenset[CharacterState] = frozenset(
    {S.REACTING, S.GREETING, S.SUGGESTING_BREAK, S.CHECKING_IN, S.CONVERSING}
)
# States the character rests in when nothing else is going on.
RESTING: frozenset[CharacterState] = frozenset({S.IDLE, S.SLEEPING})


class Trigger(Enum):
    """Everything that can ask the character to change state."""

    CLICK = "click"
    GREET = "greet"
    SUGGEST_BREAK = "suggest_break"
    DISMISS = "dismiss"  # the user dismissed the break offer
    DRAG_START = "drag_start"
    DRAG_END = "drag_end"
    PAUSE = "pause"
    RESUME = "resume"
    AWARENESS_LOST = "awareness_lost"  # the camera no longer sees anyone to greet
    DEADLINE = "deadline"  # the timed state's deadline passed
    CHECK_IN = "check_in"  # Phase 5C.1: the policy checks in (a bubble with options)
    ANSWER = "answer"  # Phase 5C.1: the user clicked an option on the bubble
    CONVERSE = "converse"  # M1: the user clicked the character: a conversation


class Target(Enum):
    REST = "rest"  # SLEEPING while paused, otherwise IDLE


@dataclass(frozen=True, slots=True)
class Rule:
    """One row. ``target`` None means the trigger is refused (the guard failed)."""

    target: CharacterState | Target | None
    cause: ExitCause = C.NONE
    restart: bool = False  # re-enter the same timed state with a fresh deadline
    note: str = ""

    @property
    def refused(self) -> bool:
        return self.target is None


def _no(note: str) -> Rule:
    return Rule(None, note=note)


def _cut(target: CharacterState | Target, note: str) -> Rule:
    return Rule(target, C.INTERRUPTED, note=note)


_REST = Target.REST
_HELD_NO = "held: nothing interrupts a drag"
_ASLEEP_NO = "asleep: paused, ignores everything but a drag or resume"
_BUSY = "only from plain IDLE; never over a reaction, drag, sleep or another offer"
_NO_OPTIONS = "no options showing"
_ANSWERED = "user picked an option; a short acknowledgement follows"
_TALK = "the user clicked: a conversation"
_TALK_OVER = "the user clicked during it: a conversation instead, never a 'not now'"

TABLE: dict[tuple[CharacterState, Trigger], Rule] = {
    # -- IDLE (Ambient) ------------------------------------------------------
    (S.IDLE, Trigger.CLICK): Rule(S.REACTING, note="clicked"),
    (S.IDLE, Trigger.GREET): Rule(S.GREETING, note="user returned"),
    (S.IDLE, Trigger.SUGGEST_BREAK): Rule(S.SUGGESTING_BREAK, note="policy offers a break"),
    (S.IDLE, Trigger.DISMISS): _no("no break offer showing"),
    (S.IDLE, Trigger.DRAG_START): Rule(S.DRAGGING, note="picked up"),
    (S.IDLE, Trigger.DRAG_END): _no("not being dragged"),
    (S.IDLE, Trigger.PAUSE): Rule(S.SLEEPING, note="paused"),
    (S.IDLE, Trigger.RESUME): _no("already awake"),
    (S.IDLE, Trigger.AWARENESS_LOST): _no("not greeting"),
    (S.IDLE, Trigger.DEADLINE): _no("untimed"),
    (S.IDLE, Trigger.CHECK_IN): Rule(S.CHECKING_IN, note="policy checks in"),
    (S.IDLE, Trigger.ANSWER): _no(_NO_OPTIONS),
    (S.IDLE, Trigger.CONVERSE): Rule(S.CONVERSING, note=_TALK),
    # -- REACTING (Interacting) ----------------------------------------------
    (S.REACTING, Trigger.CLICK): Rule(S.REACTING, restart=True, note="clicked again"),
    (S.REACTING, Trigger.GREET): _no(_BUSY),
    (S.REACTING, Trigger.SUGGEST_BREAK): _no(_BUSY),
    (S.REACTING, Trigger.DISMISS): _no("no break offer showing"),
    (S.REACTING, Trigger.DRAG_START): _cut(S.DRAGGING, "picked up mid-reaction"),
    (S.REACTING, Trigger.DRAG_END): _no("not being dragged"),
    (S.REACTING, Trigger.PAUSE): _cut(S.SLEEPING, "paused mid-reaction"),
    (S.REACTING, Trigger.RESUME): _no("not paused; nothing to resume"),
    (S.REACTING, Trigger.AWARENESS_LOST): _no("not greeting"),
    (S.REACTING, Trigger.DEADLINE): Rule(_REST, C.COMPLETED, note="reaction finished"),
    (S.REACTING, Trigger.CHECK_IN): _no(_BUSY),
    (S.REACTING, Trigger.ANSWER): _no(_NO_OPTIONS),
    # Same mode: the reaction gives way and counts as finished.
    (S.REACTING, Trigger.CONVERSE): Rule(S.CONVERSING, C.COMPLETED, note=_TALK),
    # -- GREETING (Proactive) ------------------------------------------------
    (S.GREETING, Trigger.CLICK): _cut(S.REACTING, "clicked during the greeting"),
    (S.GREETING, Trigger.GREET): _no("already greeting"),
    (S.GREETING, Trigger.SUGGEST_BREAK): _no(_BUSY),
    (S.GREETING, Trigger.DISMISS): _no("no break offer showing"),
    (S.GREETING, Trigger.DRAG_START): _cut(S.DRAGGING, "picked up mid-greeting"),
    (S.GREETING, Trigger.DRAG_END): _no("not being dragged"),
    (S.GREETING, Trigger.PAUSE): _cut(S.SLEEPING, "paused mid-greeting"),
    (S.GREETING, Trigger.RESUME): _no("not paused; nothing to resume"),
    (S.GREETING, Trigger.AWARENESS_LOST): Rule(_REST, C.CANCELLED, note="nobody left to greet"),
    (S.GREETING, Trigger.DEADLINE): Rule(_REST, C.COMPLETED, note="greeting finished"),
    (S.GREETING, Trigger.CHECK_IN): _no(_BUSY),
    (S.GREETING, Trigger.ANSWER): _no("a greeting has no options"),
    (S.GREETING, Trigger.CONVERSE): _cut(S.CONVERSING, _TALK_OVER),
    # -- SUGGESTING_BREAK (Proactive) ----------------------------------------
    # The app turns a click on the offer into DISMISS before click() is called;
    # this row only applies to a direct model.click().
    (S.SUGGESTING_BREAK, Trigger.CLICK): _cut(S.REACTING, "clicked during the offer"),
    (S.SUGGESTING_BREAK, Trigger.GREET): _no(_BUSY),
    (S.SUGGESTING_BREAK, Trigger.SUGGEST_BREAK): _no("already offering"),
    (S.SUGGESTING_BREAK, Trigger.DISMISS): Rule(_REST, C.DISMISSED, note="user said not now"),
    (S.SUGGESTING_BREAK, Trigger.DRAG_START): _cut(S.DRAGGING, "picked up mid-offer"),
    (S.SUGGESTING_BREAK, Trigger.DRAG_END): _no("not being dragged"),
    (S.SUGGESTING_BREAK, Trigger.PAUSE): _cut(S.SLEEPING, "paused mid-offer"),
    (S.SUGGESTING_BREAK, Trigger.RESUME): _no("not paused; nothing to resume"),
    (S.SUGGESTING_BREAK, Trigger.AWARENESS_LOST): _no("a break offer needs no viewer"),
    (S.SUGGESTING_BREAK, Trigger.DEADLINE): Rule(_REST, C.COMPLETED, note="offer timed out"),
    (S.SUGGESTING_BREAK, Trigger.CHECK_IN): _no(_BUSY),
    (S.SUGGESTING_BREAK, Trigger.ANSWER): Rule(S.REACTING, C.ANSWERED, note=_ANSWERED),
    (S.SUGGESTING_BREAK, Trigger.CONVERSE): _cut(S.CONVERSING, _TALK_OVER),
    # -- CHECKING_IN (Proactive, Phase 5C.1) ---------------------------------
    # As for the break offer, the app turns a click on the character or the
    # bubble into DISMISS before click() is called.
    (S.CHECKING_IN, Trigger.CLICK): _cut(S.REACTING, "clicked during the check-in"),
    (S.CHECKING_IN, Trigger.GREET): _no(_BUSY),
    (S.CHECKING_IN, Trigger.SUGGEST_BREAK): _no(_BUSY),
    (S.CHECKING_IN, Trigger.DISMISS): Rule(_REST, C.DISMISSED, note="user closed the check-in"),
    (S.CHECKING_IN, Trigger.DRAG_START): _cut(S.DRAGGING, "picked up mid-check-in"),
    (S.CHECKING_IN, Trigger.DRAG_END): _no("not being dragged"),
    (S.CHECKING_IN, Trigger.PAUSE): _cut(S.SLEEPING, "paused mid-check-in"),
    (S.CHECKING_IN, Trigger.RESUME): _no("not paused; nothing to resume"),
    (S.CHECKING_IN, Trigger.AWARENESS_LOST): _no("a check-in needs no viewer"),
    # Ignored until its deadline: that is not a "no" and not a preference.
    (S.CHECKING_IN, Trigger.DEADLINE): Rule(_REST, C.COMPLETED, note="check-in timed out"),
    (S.CHECKING_IN, Trigger.CHECK_IN): _no("already checking in"),
    (S.CHECKING_IN, Trigger.ANSWER): Rule(S.REACTING, C.ANSWERED, note=_ANSWERED),
    (S.CHECKING_IN, Trigger.CONVERSE): _cut(S.CONVERSING, _TALK_OVER),
    # -- CONVERSING (Interacting, M1) -----------------------------------------
    # The app never calls click() during a conversation: further clicks on the
    # character are ignored, so a double click cannot start a second one.
    (S.CONVERSING, Trigger.CLICK): _no("a conversation is open; it is never started twice"),
    (S.CONVERSING, Trigger.GREET): _no(_BUSY),
    (S.CONVERSING, Trigger.SUGGEST_BREAK): _no(_BUSY),
    (S.CONVERSING, Trigger.DISMISS): Rule(_REST, C.DISMISSED, note="user closed the conversation"),
    (S.CONVERSING, Trigger.DRAG_START): _cut(S.DRAGGING, "picked up mid-conversation"),
    (S.CONVERSING, Trigger.DRAG_END): _no("not being dragged"),
    (S.CONVERSING, Trigger.PAUSE): _cut(S.SLEEPING, "paused mid-conversation"),
    (S.CONVERSING, Trigger.RESUME): _no("not paused; nothing to resume"),
    (S.CONVERSING, Trigger.AWARENESS_LOST): _no("a conversation needs no camera"),
    (S.CONVERSING, Trigger.DEADLINE): Rule(_REST, C.COMPLETED, note="conversation timed out"),
    (S.CONVERSING, Trigger.CHECK_IN): _no(_BUSY),
    (S.CONVERSING, Trigger.ANSWER): Rule(S.REACTING, C.ANSWERED, note=_ANSWERED),
    (S.CONVERSING, Trigger.CONVERSE): _no("already in a conversation"),
    # -- DRAGGING (Held) -----------------------------------------------------
    (S.DRAGGING, Trigger.CLICK): _no(_HELD_NO),
    (S.DRAGGING, Trigger.GREET): _no(_HELD_NO),
    (S.DRAGGING, Trigger.SUGGEST_BREAK): _no(_HELD_NO),
    (S.DRAGGING, Trigger.DISMISS): _no("no break offer showing"),
    (S.DRAGGING, Trigger.DRAG_START): _no("already held"),
    (S.DRAGGING, Trigger.DRAG_END): Rule(_REST, note="dropped"),
    # The app pauses camera and offers at once (lifecycle, perception and
    # policy all see PausedChanged); only the character's own state waits for
    # the drop, so the drag in the user's hand is never cut off.
    (S.DRAGGING, Trigger.PAUSE): _no("held: camera and offers pause now; asleep on drop"),
    (S.DRAGGING, Trigger.RESUME): _no("held: awake on drop"),
    (S.DRAGGING, Trigger.AWARENESS_LOST): _no("not greeting"),
    (S.DRAGGING, Trigger.DEADLINE): _no("untimed"),
    (S.DRAGGING, Trigger.CHECK_IN): _no(_HELD_NO),
    (S.DRAGGING, Trigger.ANSWER): _no(_HELD_NO),
    (S.DRAGGING, Trigger.CONVERSE): _no(_HELD_NO),
    # -- SLEEPING (Asleep) ---------------------------------------------------
    (S.SLEEPING, Trigger.CLICK): _no(_ASLEEP_NO),
    (S.SLEEPING, Trigger.GREET): _no(_ASLEEP_NO),
    (S.SLEEPING, Trigger.SUGGEST_BREAK): _no(_ASLEEP_NO),
    (S.SLEEPING, Trigger.DISMISS): _no("no break offer showing"),
    (S.SLEEPING, Trigger.DRAG_START): Rule(S.DRAGGING, note="picked up while asleep"),
    (S.SLEEPING, Trigger.DRAG_END): _no("not being dragged"),
    (S.SLEEPING, Trigger.PAUSE): _no("already asleep"),
    (S.SLEEPING, Trigger.RESUME): Rule(_REST, note="resumed"),
    (S.SLEEPING, Trigger.AWARENESS_LOST): _no("not greeting"),
    (S.SLEEPING, Trigger.DEADLINE): _no("untimed"),
    (S.SLEEPING, Trigger.CHECK_IN): _no(_ASLEEP_NO),
    (S.SLEEPING, Trigger.ANSWER): _no(_ASLEEP_NO),
    (S.SLEEPING, Trigger.CONVERSE): _no(_ASLEEP_NO),
}


def resolve_target(rule: Rule, *, paused: bool) -> CharacterState | None:
    """The concrete state a row leads to, given whether the app is paused."""
    if rule.target is Target.REST:
        return S.SLEEPING if paused else S.IDLE
    return rule.target
