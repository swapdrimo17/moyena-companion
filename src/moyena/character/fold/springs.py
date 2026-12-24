"""Follow-through: every joint chases its target on a damped spring. No Qt.

A layer above says where a joint should be; the spring decides how it gets
there. A loose one (the head) trails and overshoots a little, a firm one (the
feet) hardly does. Nothing can jump: an interruption is only a new target, met
with whatever speed the joint already has.

The step is the exact solution of the damped oscillator, not an Euler step,
so 24 and 60 frames a second trace the same motion. This is not a physics
engine: no contacts, no collisions, no joint limits. The one body in free
fall is ``Air``.
"""

from __future__ import annotations

import math
from functools import lru_cache

from moyena.character.fold.pose import JOINTS, FoldPose

GRAVITY = 640.0  # reference units / s^2: a hop of 32 units lasts 0.63 s
MAX_STEP = 1.0 / 50.0

# joint -> (stiffness as rad/s, damping; below 1 it overshoots)
_FIRM: dict[str, tuple[float, float]] = {
    "x": (11.0, 0.85),
    "y": (17.0, 0.5),  # the knees: a landing sinks in and rebounds once
    "torso": (12.0, 0.68),
    "chest": (30.0, 1.0),
    "head": (12.5, 0.55),  # the heaviest part on the thinnest neck
    "head_x": (12.0, 0.7),
    "head_y": (18.0, 0.46),
    "lx": (19.0, 0.62),
    "ly": (19.0, 0.6),
    "rx": (19.0, 0.62),
    "ry": (19.0, 0.6),
    "lfx": (24.0, 0.9),
    "lfy": (28.0, 0.9),
    "lfa": (24.0, 0.7),
    "rfx": (24.0, 0.9),
    "rfy": (28.0, 0.9),
    "rfa": (24.0, 0.7),
    "sit": (11.5, 0.86),
    "yaw": (10.0, 0.8),  # hips are slow to turn, a head is quick
    "head_yaw": (15.0, 0.72),
    "step": (20.0, 1.0),
    "look": (70.0, 1.0),  # eyes jump, they do not glide
    "look_y": (70.0, 1.0),
}
# ``lift`` belongs to ``Air``.
_SPRUNG: tuple[tuple[str, float, float], ...] = tuple(
    (name, *_FIRM[name]) for name in JOINTS if name != "lift"
)


@lru_cache(maxsize=512)
def step_matrix(omega: float, zeta: float, h: float) -> tuple[float, float, float, float]:
    """(a, b, c, d): after ``h`` seconds an offset e with speed v becomes
    a*e + b*v, and the speed c*e + d*v."""
    decay = math.exp(-zeta * omega * h)
    if zeta >= 1.0:
        return (
            decay * (1.0 + omega * h),
            decay * h,
            -decay * omega * omega * h,
            decay * (1.0 - omega * h),
        )
    root = math.sqrt(1.0 - zeta * zeta)
    wd = omega * root
    s, c = math.sin(wd * h), math.cos(wd * h)
    k = zeta / root
    return decay * (c + k * s), decay * s / wd, -decay * omega * s / root, decay * (c - k * s)


class Springs:
    """The joints as they are on screen, with their speeds."""

    def __init__(self) -> None:
        self.at = FoldPose()
        self._speed = dict.fromkeys(JOINTS, 0.0)
        self._target = FoldPose()

    def snap(self, target: FoldPose) -> None:
        """Be there already, at rest: after a gap nobody saw."""
        for name in JOINTS:
            setattr(self.at, name, getattr(target, name))
            setattr(self._target, name, getattr(target, name))
            self._speed[name] = 0.0

    def kick(self, joint: str, speed: float) -> None:
        self._speed[joint] += speed

    def step(self, target: FoldPose, dt: float) -> None:
        """Advance ``dt`` seconds while the target moves in a straight line
        from where it was to ``target``."""
        n = max(1, math.ceil(dt / MAX_STEP - 1e-9))
        # Rounded, so the matrices of a steady frame rate are found again.
        h = round(dt / n, 4)
        at, speed, old = self.at, self._speed, self._target
        for name, omega, zeta in _SPRUNG:
            a, b, c, d = step_matrix(omega, zeta, h)
            pos, v = getattr(at, name), speed[name]
            goal, last = getattr(target, name), getattr(old, name)
            stride = (goal - last) / n
            for i in range(1, n + 1):
                aim = last + stride * i
                e = pos - aim
                pos, v = aim + a * e + b * v, c * e + d * v
            setattr(at, name, pos)
            setattr(old, name, goal)
            speed[name] = v
        at.sit = min(max(at.sit, 0.0), 1.0)

    def restless(self) -> bool:
        """Still visibly on the move (faster than a slow idle)."""
        s = self._speed
        return max(abs(s["y"]), abs(s["lx"]), abs(s["ly"]), abs(s["rx"]), abs(s["ry"])) > 66.0


class Air:
    """Height above the ground under gravity. A jump that loses its reason
    half-way still comes down."""

    def __init__(self) -> None:
        self.height = 0.0
        self.speed = 0.0
        self.peak = 1.0  # of the jump under way
        self.held = False  # carried by the user's hand

    @property
    def flying(self) -> bool:
        return self.height > 0.0 or self.speed > 0.0

    @property
    def share(self) -> float:
        """0 on the ground, 1 at the top of the jump."""
        return min(self.height / self.peak, 1.0) if self.peak > 0 else 0.0

    def ahead(self, seconds: float) -> float:
        """``share``, but on the way down that of ``seconds`` later: feet that
        listen to it are back under her when the ground comes."""
        if self.speed >= 0.0 or self.held or self.peak <= 0.0:
            return self.share
        later = self.height + self.speed * seconds - 0.5 * GRAVITY * seconds * seconds
        return min(max(later, 0.0) / self.peak, 1.0)

    def jump(self, height: float) -> None:
        if height > 0.0 and not self.flying:
            self.peak = height
            self.speed = math.sqrt(2.0 * GRAVITY * height)

    def hold(self, height: float, dt: float) -> None:
        self.held, self.speed, self.peak = True, 0.0, max(height, 1.0)
        self.height += (height - self.height) * (1.0 - math.exp(-14.0 * dt))

    def step(self, dt: float) -> float:
        """Advance; returns the speed of impact in the step that lands, else 0."""
        self.held = False
        if not self.flying:
            return 0.0
        self.height += self.speed * dt - 0.5 * GRAVITY * dt * dt
        self.speed -= GRAVITY * dt
        if self.height > 0.0:
            return 0.0
        # The exact speed at the ground, whatever the frame overshot by.
        impact = math.sqrt(max(self.speed * self.speed + 2.0 * GRAVITY * self.height, 0.0))
        self.height = self.speed = 0.0
        return impact
