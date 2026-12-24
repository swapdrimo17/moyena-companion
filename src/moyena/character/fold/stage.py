"""The stage a performance acts on, and the shapes its timing is made of. No Qt."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field

from moyena.character.fold.pose import Effect, FoldPose, Prop
from moyena.character.pose import clamp01, smoothstep

__all__ = ["Score", "Stage", "Take", "arc", "gate", "pulse", "ramp"]


def ramp(u: float, start: float, seconds: float) -> float:
    """0 before ``start``, easing to 1 over ``seconds``."""
    return smoothstep((u - start) / seconds)


def gate(u: float, start: float, end: float, rise: float = 0.25, fall: float = 0.3) -> float:
    """Up at ``start``, down again by ``end``."""
    return ramp(u, start, rise) * (1.0 - ramp(u, end - fall, fall))


def pulse(u: float, at: float, width: float) -> float:
    """A soft bump of 1 at ``at``."""
    return math.exp(-(((u - at) / width) ** 2))


def arc(u: float, start: float, end: float) -> float:
    """Half a sine between ``start`` and ``end``, 0 outside."""
    x = (u - start) / (end - start)
    return math.sin(math.pi * x) if 0.0 < x < 1.0 else 0.0


@dataclass(frozen=True, slots=True)
class Take:
    """What makes this time different from the last: drawn once per performance."""

    size: float = 1.0  # how big the gestures are
    tempo: float = 1.0  # how quick
    side: float = 1.0  # -1 or 1, where a choice of side is free
    dice: tuple[float, ...] = (0.5,) * 6

    @classmethod
    def draw(cls, rng: random.Random, *, size: float = 1.0) -> Take:
        return cls(
            size=size * rng.uniform(0.86, 1.1),
            tempo=rng.uniform(0.92, 1.1),
            side=rng.choice((-1.0, 1.0)),
            dice=tuple(rng.random() for _ in range(6)),
        )


@dataclass(slots=True)
class Stage:
    """One frame of a performance in the making. ``pose`` arrives holding how
    she stands by herself; the performance moves it to where it wants her."""

    pose: FoldPose
    take: Take = field(default_factory=Take)
    u: float = 0.0  # seconds since it began
    before: float = -1.0  # the same, one frame ago
    length: float = 1.0
    air: float = 0.0  # 0 on the ground, 1 at the top of the jump
    feet: float = 0.0  # the same for the feet, which come home before they land
    flying: bool = False
    leaps: bool = True  # False in calm mode: she stays on the ground
    eyes: str = "open"
    eye_scale: float = 1.0
    lids: float = 0.0
    blush: float = 0.0
    snap: bool = False  # change the eyes at once, not behind a blink
    arms_front: bool = False
    prop: Prop | None = None
    other: Prop | None = None
    effects: list[Effect] = field(default_factory=list)
    # Quick, small motion that must not be smoothed away by the springs.
    quiver_y: float = 0.0
    quiver_head: float = 0.0
    jumps: list[float] = field(default_factory=list)
    blink: bool = False  # ask for one blink now

    def at(self, moment: float) -> bool:
        """True in the one frame that passes ``moment``."""
        return self.before < moment <= self.u

    def jump_at(self, moment: float, height: float) -> None:
        if self.leaps and self.at(moment):
            self.jumps.append(height)

    def hands(
        self,
        left: tuple[float, float] | None,
        right: tuple[float, float] | None,
        w: float,
    ) -> None:
        """Bring the hands ``w`` of the way to a place."""
        p = self.pose
        if left is not None:
            p.lx += (left[0] - p.lx) * w
            p.ly += (left[1] - p.ly) * w
        if right is not None:
            p.rx += (right[0] - p.rx) * w
            p.ry += (right[1] - p.ry) * w

    def rays(self, x: float, y: float, angle: float, amount: float) -> None:
        if amount > 0.01:
            self.effects.append(Effect("rays", x, y, angle, clamp01(amount)))


Score = Callable[[Stage], None]
