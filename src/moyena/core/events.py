"""Typed application events.

Events are small immutable values. Subscribers register for a concrete event
class, so handlers receive a precisely typed argument.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True, slots=True)
class Event:
    """Base class for all events."""


class CharacterState(Enum):
    IDLE = "idle"
    REACTING = "reacting"
    DRAGGING = "dragging"
    SLEEPING = "sleeping"


@dataclass(frozen=True, slots=True)
class CharacterStateChanged(Event):
    previous: CharacterState
    current: CharacterState


@dataclass(frozen=True, slots=True)
class PausedChanged(Event):
    paused: bool


@dataclass(frozen=True, slots=True)
class VisibilityChanged(Event):
    visible: bool


@dataclass(frozen=True, slots=True)
class PositionChanged(Event):
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class QuitRequested(Event):
    reason: str = "user"
