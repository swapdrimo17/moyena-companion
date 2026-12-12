"""Bus events published by the human-state controller (on the UI thread)."""

from __future__ import annotations

from dataclasses import dataclass

from moyena.core.events import Event
from moyena.state.engine import EngineOutput
from moyena.state.schema import BehaviourDecision


@dataclass(frozen=True, slots=True)
class HumanStateUpdated(Event):
    """Published once per engine tick (about once a second)."""

    output: EngineOutput


@dataclass(frozen=True, slots=True)
class BehaviourDecided(Event):
    """Published when the policy asks the character to do something.

    The character must acknowledge ``decision.request_id`` (see
    ``moyena.character.interactions``); until it reports DISPLAYED the policy
    does not count the behaviour as delivered."""

    decision: BehaviourDecision

    @property
    def request_id(self) -> int | None:
        return self.decision.request_id


@dataclass(frozen=True, slots=True)
class OfferWithdrawn(Event):
    """An offer on screen lost its basis (the camera confirms the user left,
    or the camera that raised a fatigue offer ended) and must be taken down.
    The policy has already closed the request CANCELLED: not an answer, not a
    dismissal. ``reason`` is categorical and may be logged."""

    request_id: int
    reason: str
