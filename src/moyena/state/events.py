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
    """Published when the policy asks the character to do something."""

    decision: BehaviourDecision
