"""Pose values and easing helpers shared by behaviours and the renderer. No Qt.

A pose is a handful of continuous numbers plus one discrete eye style, so any
two poses can be blended and any behaviour can be drawn by the same painter.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

BREATH_PERIOD = 3.2  # seconds
BREATH_AMPLITUDE = 0.018  # fraction of the body width


@dataclass(frozen=True, slots=True)
class Pose:
    lift: float  # upward offset as a fraction of height
    squash: float  # >1 wider and shorter
    eyes: str  # "open", "closed", "happy", "wide", "sleep"
    look: float = 0.0  # gaze, -1 (left) to 1 (right); moves the pupils only
    stretch: float = 1.0  # >1 taller without getting narrower (a stretch)
    roll: float = 0.0  # body rotation in radians while rolling (Phase 5); the face stays upright
    look_y: float = 0.0  # gaze, -1 (up) to 1 (down); 0 leaves it to the expression


def breath(t: float, period: float = BREATH_PERIOD, amplitude: float = BREATH_AMPLITUDE) -> float:
    """Squash offset of a calm breath at time ``t``. Continuous in ``t``, so
    every behaviour that breathes stays in phase with every other one."""
    return math.sin(t * 2.0 * math.pi / period) * amplitude


def clamp01(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def smoothstep(x: float) -> float:
    """Ease in and out on [0, 1]; flat at both ends, so motion starts and
    stops without a jolt."""
    x = clamp01(x)
    return x * x * (3.0 - 2.0 * x)


def bump(p: float, start: float, end: float) -> float:
    """0 outside [start, end], easing up to 1 in the middle and back down."""
    if not start < p < end:
        return 0.0
    x = (p - start) / (end - start)
    return smoothstep(min(x, 1.0 - x) * 2.0)
