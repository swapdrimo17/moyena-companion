"""FOLD's pose: joints and face as plain numbers. No Qt.

Reference units (see the package docstring). Hands are given as in the
reference drawing, before the body's own offset is added; feet stand on the
ground, whatever the body does above them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from moyena.character.fold.skeleton import Rig

GROUND = 205.0
SEAT_DROP = 23.0  # how far the body comes down to sit
HIP = 138.0  # height of the torso's pivot

# Every eye she has. All 36 activities of the reference draw on this set.
EYES = (
    "open",
    "joy",
    "closed",
    "tired",
    "wow",
    "star",
    "effort",
    "doubt",
    "wink",
    "focus",
    "sad",
)


@dataclass(slots=True)
class FoldPose:
    """Where every joint is. Mutable on purpose: one is built per frame and
    each layer adds to it."""

    x: float = 0.0  # the whole body, sideways
    y: float = 0.0  # the body on its legs; > 0 crouches
    lift: float = 0.0  # height above the ground while in the air
    torso: float = 0.0  # degrees, > 0 leans right
    chest: float = 0.0  # breath, -1 (empty) to 1 (full)
    head: float = -5.0  # degrees
    head_x: float = 0.0
    head_y: float = 0.0  # the head on its neck; > 0 sinks
    lx: float = -37.0  # left hand
    ly: float = 150.0
    rx: float = 38.0  # right hand
    ry: float = 150.0
    lfx: float = -19.0  # left foot: place, height above ground, angle
    lfy: float = 0.0
    lfa: float = 0.0
    rfx: float = 19.0
    rfy: float = 0.0
    rfa: float = 0.0
    sit: float = 0.0  # 0 standing, 1 sitting on the floor
    look: float = 0.0  # gaze, in reference units on the display
    look_y: float = 0.0
    yaw: float = 0.0  # the body turned on its feet, degrees, > 0 to the right
    head_yaw: float = 0.0  # which way she faces, the same way round
    step: float = 0.0  # her toes: 0 apart, 1 both to the right, -1 both to the left


JOINTS: tuple[str, ...] = tuple(f.name for f in fields(FoldPose))


@dataclass(frozen=True, slots=True)
class Effect:
    """A mark beside her: rays, sparks, drifting letters z, and those of
    ``moyena.ui.fold_props``."""

    kind: str
    x: float = 0.0
    y: float = 0.0
    angle: float = 0.0
    amount: float = 1.0  # opacity or size
    phase: float = 0.0  # seconds or progress, for the ones that move


@dataclass(frozen=True, slots=True)
class Prop:
    """Something she holds or uses. ``x``, ``y`` is a place in the drawing, like
    a hand's: it comes along with her body. ``grip`` takes it to where the hand
    ``side`` really is on the screen, ``x``, ``y`` away from it: what she holds
    never leaves her hand, however late the hand is."""

    kind: str
    amount: float = 1.0  # 0 folded away, 1 fully there
    angle: float = 0.0
    turn: float = 0.0  # its own movement: a page turning, a lid opening
    x: float = 0.0
    y: float = 0.0
    grip: float = 0.0
    side: int = 1  # -1 her hand on the viewer's left
    ground: bool = False  # it stands on the floor and does not breathe with her
    layer: str = "hands"  # "behind" her, under her "hands", or "over" everything


@dataclass(frozen=True, slots=True)
class FoldFrame:
    """Everything the painter needs for one frame."""

    pose: FoldPose
    eyes: str = "open"
    lids: float = 0.0  # 0 open, 1 shut: blinks and changes of expression
    eye_scale: float = 1.0
    blush: float = 0.0
    arms_front: bool = False  # the arms pass in front of the head
    prop: Prop | None = None
    other: Prop | None = None  # a second thing: the pencil with the notebook
    effects: tuple[Effect, ...] = ()
    shadow: float = 1.0  # strength of the ground shadow, less while she is carried
    rig: Rig | None = None  # where her bones are, when the pose alone cannot say
    head_yaw: float = 0.0  # which way she faces, degrees, > 0 to the right
    swing: float = 0.0  # 1: the mittens hang along the forearms, as in a walk
    under: FoldFrame | None = None  # Reduce Motion: the picture this one fades over
    shown: float = 1.0  # and how far it has


def copy(pose: FoldPose) -> FoldPose:
    return replace(pose)


def on_torso(pose: FoldPose, x: float, y: float) -> tuple[float, float]:
    """A point of the torso, in the drawing, after its lean."""
    a = math.radians(pose.torso)
    dy = y - HIP
    base = body_y(pose)
    return (
        pose.x + x * math.cos(a) - dy * math.sin(a),
        HIP + base + x * math.sin(a) + dy * math.cos(a),
    )


def body_y(pose: FoldPose) -> float:
    """The body's vertical offset: crouch, jump and seat together."""
    return pose.y - pose.lift + SEAT_DROP * pose.sit


def head_at(pose: FoldPose) -> tuple[float, float]:
    return pose.x + 0.72 * pose.torso + pose.head_x, 82.0 + body_y(pose) + pose.head_y


def hands_at(pose: FoldPose) -> tuple[tuple[float, float], tuple[float, float]]:
    dy = body_y(pose)
    return (pose.lx + pose.x, pose.ly + dy), (pose.rx + pose.x, pose.ry + dy)
