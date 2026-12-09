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
    GREETING = "greeting"  # brief acknowledgement that the user arrived
    SUGGESTING_BREAK = "suggesting_break"  # optional, dismissible break offer


class Awareness(Enum):
    """What the character currently knows from the camera. Shown as a small
    badge; it changes the drawing, never the click/drag behaviour."""

    OFF = "off"  # camera disabled: normal, non-perception behaviour
    WATCHING = "watching"  # camera on, user present or not yet known
    USER_AWAY = "user_away"  # camera on, nobody at the desk
    UNAVAILABLE = "unavailable"  # camera enabled but not working


@dataclass(frozen=True, slots=True)
class CharacterStateChanged(Event):
    previous: CharacterState
    current: CharacterState


@dataclass(frozen=True, slots=True)
class AwarenessChanged(Event):
    previous: Awareness
    current: Awareness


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
