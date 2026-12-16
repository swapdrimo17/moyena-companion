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
    CHECKING_IN = "checking_in"  # Phase 5C.1: a short check-in bubble with options
    CONVERSING = "conversing"  # M1: the user clicked her; a bubble with replies


class Awareness(Enum):
    """What the character currently knows from the camera. Shown as a small
    badge; it changes the drawing, never the click/drag behaviour."""

    OFF = "off"  # camera disabled: normal, non-perception behaviour
    WATCHING = "watching"  # camera on, user present or not yet known
    USER_AWAY = "user_away"  # camera on, nobody at the desk
    UNAVAILABLE = "unavailable"  # camera enabled but not working


class ExitCause(Enum):
    """Why the character left a state. Phase 4 contract between the character
    model (which knows) and interaction delivery tracking (which needs it)."""

    NONE = "none"  # not applicable (entering from a resting state)
    COMPLETED = "completed"  # ran to its natural end (deadline reached)
    INTERRUPTED = "interrupted"  # cut off by a higher-priority mode (drag, pause, click)
    DISMISSED = "dismissed"  # the user dismissed it (break offer)
    CANCELLED = "cancelled"  # withdrawn without the user acting (e.g. nobody left to greet)
    ANSWERED = "answered"  # Phase 5C.1: the user clicked one of the bubble's options


@dataclass(frozen=True, slots=True)
class CharacterStateChanged(Event):
    previous: CharacterState
    current: CharacterState
    # How ``previous`` ended. Defaults keep the Phase 1-3 two-argument form valid.
    cause: ExitCause = ExitCause.NONE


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


@dataclass(frozen=True, slots=True)
class ReduceMotionChanged(Event):
    """The system's Reduce Motion setting (macOS accessibility) changed."""

    enabled: bool
