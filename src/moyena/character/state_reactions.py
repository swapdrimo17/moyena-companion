"""Turns behaviour decisions into character behaviour (rendering layer).

Only proactive decisions reach the character. The policy has already applied
cooldowns, duplicate suppression, dismissal and quiet mode; this layer asks
the character model, which refuses to interrupt anything but plain IDLE, and
reports back what happened to the request (Phase 4 delivery acknowledgement):

* the model showed it: ACCEPTED, then DISPLAYED (that is "delivered");
* the model was busy: REJECTED (the policy may retry later);
* when the character leaves the greeting or break offer: COMPLETED,
  INTERRUPTED, DISMISSED or CANCELLED, from ``CharacterStateChanged.cause``.

A model that does not report a cause yet (``ExitCause.NONE``) is read as
COMPLETED if the display deadline had passed and INTERRUPTED otherwise.

Phase 5C.1: check-ins are shown the same way (CHECKING_IN). Right before the
character is asked, the policy revalidates the request (``Revalidator``); a
request that no longer fits the moment is dropped there and never shown.
Once the character shows it, ``on_presented`` puts the words on screen (the
speech bubble) before DISPLAYED is reported, so "delivered" still means
"presented". An option clicked on the bubble ends it ANSWERED.

Milestone 1: a context moment is shown like a check-in (CHECKING_IN), and a
conversation the user started with a click is shown as CONVERSING. A click
on a proactive bubble turns it into the conversation: the character leaves
the proactive state INTERRUPTED (already closed by the policy) and the
conversation is the one request on screen.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from moyena.character.interactions import Acknowledger, InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState, CharacterStateChanged, ExitCause
from moyena.state.events import BehaviourDecided
from moyena.state.schema import BehaviourDecision, DecisionKind

log = logging.getLogger(__name__)

Clock = Callable[[], float]

_SHOWN_AS = {
    DecisionKind.GREET: CharacterState.GREETING,
    DecisionKind.SUGGEST_BREAK: CharacterState.SUGGESTING_BREAK,
    DecisionKind.CHECK_IN: CharacterState.CHECKING_IN,
    DecisionKind.CONTEXT: CharacterState.CHECKING_IN,
    DecisionKind.CONVERSATION: CharacterState.CONVERSING,
}
_EXIT = {
    ExitCause.COMPLETED: InteractionOutcome.COMPLETED,
    ExitCause.INTERRUPTED: InteractionOutcome.INTERRUPTED,
    ExitCause.DISMISSED: InteractionOutcome.DISMISSED,
    ExitCause.CANCELLED: InteractionOutcome.CANCELLED,
    ExitCause.ANSWERED: InteractionOutcome.ANSWERED,
}
_DEADLINE_SLACK = 0.05  # s: a timer firing a little early still counts as completed


class Presenter(Protocol):
    """The part of ``CharacterModel`` this adapter uses."""

    @property
    def state(self) -> CharacterState: ...

    def greet(self) -> bool: ...

    def suggest_break(self) -> bool: ...

    def check_in(self) -> bool: ...

    def converse(self) -> bool: ...

    def next_deadline(self) -> float | None: ...


@runtime_checkable
class Revalidator(Protocol):
    """Phase 5C.1: the policy's last check before a request is shown."""

    def revalidate(self, request_id: int, now: float) -> str | None: ...


@dataclass(frozen=True, slots=True)
class _Showing:
    request_id: int
    state: CharacterState
    deadline: float | None


class StateReactions:
    def __init__(
        self,
        bus: EventBus,
        model: Presenter,
        *,
        on_change: Callable[[], None] | None = None,
        policy: Acknowledger | None = None,
        clock: Clock = time.monotonic,
        on_presented: Callable[[BehaviourDecision], None] | None = None,
    ) -> None:
        self._bus = bus
        self._model = model
        self._on_change = on_change
        self._policy = policy
        self._clock = clock
        self.on_presented = on_presented  # Phase 5C.1: the speech bubble
        self._unsubscribe: list[Callable[[], None]] = []
        self._showing: _Showing | None = None
        self._handled: deque[tuple[int, int]] = deque(maxlen=16)  # (request id, attempt)
        self.last_acted: DecisionKind | None = None

    @property
    def attached(self) -> bool:
        return bool(self._unsubscribe)

    def attach(self) -> None:
        if not self._unsubscribe:
            self._unsubscribe = [
                self._bus.subscribe(BehaviourDecided, self.on_decision),
                self._bus.subscribe(CharacterStateChanged, self.on_state_changed),
            ]

    def detach(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        self._showing = None

    def _ack(self, request_id: int | None, outcome: InteractionOutcome, detail: str = "") -> None:
        if request_id is not None and self._policy is not None:
            self._policy.acknowledge(request_id, outcome, self._clock(), detail)

    def on_decision(self, event: BehaviourDecided) -> None:
        d = event.decision
        target = _SHOWN_AS.get(d.kind)
        if target is None:
            return
        rid = d.request_id
        if rid is not None:
            key = (rid, d.attempt)
            if key in self._handled:
                log.debug("Ignoring repeated decision for request #%d", rid)
                return
            self._handled.append(key)
            why = self._revalidate(rid)
            if why is not None:
                log.info("Not shown, %s no longer fits: %s", d.kind.value, why)
                return
        if self._show(target):
            self.last_acted = d.kind
            if rid is not None:
                self._showing = _Showing(rid, target, self._model.next_deadline())
            self._ack(rid, InteractionOutcome.ACCEPTED)
            if self.on_presented is not None:
                self.on_presented(d)
            self._ack(rid, InteractionOutcome.DISPLAYED)
            log.info("Character: %s (%s)", d.kind.value, d.reason)
        else:
            busy = self._model.state.value
            self._ack(rid, InteractionOutcome.REJECTED, f"character {busy}")
            log.info("Character busy (%s); %s not shown (%s)", busy, d.kind.value, d.reason)
        if self._on_change is not None:
            self._on_change()

    def _revalidate(self, request_id: int) -> str | None:
        policy: object = self._policy  # an Acknowledger that may also revalidate
        if isinstance(policy, Revalidator):
            return policy.revalidate(request_id, self._clock())
        return None

    def _show(self, target: CharacterState) -> bool:
        if target is CharacterState.GREETING:
            return self._model.greet()
        if target is CharacterState.CHECKING_IN:
            return self._model.check_in()
        if target is CharacterState.CONVERSING:
            return self._model.converse()
        return self._model.suggest_break()

    def on_state_changed(self, event: CharacterStateChanged) -> None:
        showing = self._showing
        if showing is None or event.previous is not showing.state:
            return
        if event.current is showing.state:
            return
        self._showing = None
        outcome = _EXIT.get(event.cause)
        if outcome is None:  # the model did not say why: judge by the deadline
            done = showing.deadline is not None and (
                self._clock() >= showing.deadline - _DEADLINE_SLACK
            )
            outcome = InteractionOutcome.COMPLETED if done else InteractionOutcome.INTERRUPTED
        self._ack(
            showing.request_id,
            outcome,
            f"{event.previous.value} -> {event.current.value} ({event.cause.value})",
        )
