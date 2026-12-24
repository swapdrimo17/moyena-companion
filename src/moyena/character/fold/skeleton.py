"""FOLD's bones: where every joint is, from any side. No Qt.

She is made of paper, but she stands in a room: every joint has a place across
the screen (x), down it (y) and towards the viewer (z). Seen without
perspective, a turn about the vertical axis only narrows and shifts her pieces,
so flat paper can be looked at from every side.

A ``Rig`` says what is wanted: where the pelvis is, how it is turned, where the
hands and feet should be. ``solve`` finds the joints. Upper and lower limbs keep
their lengths whatever is asked: a hand that is asked too far away stops short,
and a hand that is nearer than the arm is long bends the elbow. Seen from the
front, a bend can point at the viewer, which is why a limb may look shorter
there than it is.

Angles are degrees. ``yaw`` 0 faces the viewer, 90 walks to the right of the
screen, -90 to the left, 180 shows her back. Side -1 is the arm and leg on the
viewer's left while she faces us.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from moyena.character.fold.pose import (
    GROUND,
    HIP,
    FoldPose,
    body_y,
    on_torso,
)
from moyena.character.pose import smoothstep

__all__ = [
    "ANKLE",
    "BALL",
    "HEEL",
    "PITCH",
    "SIDES",
    "ArmGoal",
    "FootGoal",
    "Joints",
    "Rig",
    "ankle_over",
    "on_body",
    "rig_from_pose",
    "solve",
    "turned",
    "two_bones",
]

V3 = tuple[float, float, float]
P2 = tuple[float, float]

THIGH, SHIN = 21.5, 21.5
UPPER_ARM, FOREARM = 31.0, 27.0
HIP_WIDTH, SHOULDER_WIDTH = 14.0, 19.0  # from the middle to either side
HIP_Y, SHOULDER_Y = 155.0, 119.0
SOLE = GROUND - 1.0
ANKLE = 8.0  # the ankle above the sole
HEEL, BALL = -7.0, 10.0  # the points a foot turns over, before and behind the ankle
STRETCH = 0.995  # a leg is never quite straight
PITCH = 0.12  # we look down on her a little: nearer is lower. The shadow's own slant
SIDES = (-1, 1)


@dataclass(frozen=True, slots=True)
class FootGoal:
    """A foot: its ankle, where the toes point (0 at us, 90 right) and how far
    the toes hang down (> 0, standing on the ball) or up (< 0, on the heel)."""

    x: float
    y: float
    z: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    toe: float = 0.0  # 1: the toes stay flat however the foot is pitched


@dataclass(frozen=True, slots=True)
class ArmGoal:
    """A hand, relative to its shoulder, in her own axes: outwards, down and
    forwards. ``swivel`` turns the elbow round the line from shoulder to hand:
    0 straight out to the side, 90 straight back."""

    out: float
    down: float
    ahead: float = 0.0
    swivel: float = 0.0


@dataclass(frozen=True, slots=True)
class Rig:
    x: float = 0.0  # the pelvis
    y: float = 0.0  # down from standing straight
    z: float = 0.0
    yaw: float = 0.0  # the pelvis, and what stands on it
    hips: float = 0.0  # the hip joints, further round than the body we are shown
    twist: float = 0.0  # the shoulders against the pelvis
    lean: float = 0.0  # degrees on the screen, > 0 to the right
    list: float = 0.0  # the pelvis drops on the viewer's right (> 0)
    feet: tuple[FootGoal, FootGoal] = (
        FootGoal(-19.0, SOLE - ANKLE, 0.0, -90.0),
        FootGoal(19.0, SOLE - ANKLE, 0.0, 90.0),
    )
    arms: tuple[ArmGoal, ArmGoal] = (ArmGoal(18.0, 31.0), ArmGoal(18.0, 31.0))
    knees: tuple[float, float] = (90.0, 90.0)  # swivel: 0 outwards, 90 forwards
    sit: float = 0.0


@dataclass(slots=True)
class Joints:
    """What the painter draws and the tests measure. Index 0 is side -1."""

    hip: list[V3] = field(default_factory=list)
    knee: list[V3] = field(default_factory=list)
    ankle: list[V3] = field(default_factory=list)
    shoulder: list[V3] = field(default_factory=list)
    elbow: list[V3] = field(default_factory=list)
    hand: list[V3] = field(default_factory=list)


def turned(out: float, ahead: float, yaw: float) -> tuple[float, float]:
    """(x, z) of a point ``out`` to her side (> 0 the viewer's right when she
    faces us) and ``ahead`` of her."""
    a = math.radians(yaw)
    c, s = math.cos(a), math.sin(a)
    return out * c + ahead * s, ahead * c - out * s


def ankle_over(yaw: float, pitch: float) -> tuple[float, float, float]:
    """Where the ankle is, seen from the point the foot stands on: the heel
    while the toes are up, the ball while the heel is, else the middle."""
    a = math.radians(pitch)
    along = -BALL if pitch > 0.0 else -HEEL
    ahead = along * math.cos(a) + ANKLE * math.sin(a)
    up = ANKLE * math.cos(a) - along * math.sin(a)
    x, z = turned(0.0, ahead, yaw)
    return x, up, z


def two_bones(start: V3, goal: V3, a: float, b: float, bend: V3) -> tuple[V3, V3]:
    """(middle joint, end) of two bones of lengths ``a`` and ``b`` from
    ``start`` towards ``goal``, folding in the direction of ``bend``."""
    dx, dy, dz = goal[0] - start[0], goal[1] - start[1], goal[2] - start[2]
    want = math.sqrt(dx * dx + dy * dy + dz * dz)
    if want < 1e-6:
        dx, dy, dz, want = 0.0, 1.0, 0.0, 1.0
    reach = min(max(want, abs(a - b) + 1e-3), (a + b) * STRETCH)
    ux, uy, uz = dx / want, dy / want, dz / want
    along = (a * a - b * b + reach * reach) / (2.0 * reach)
    off = math.sqrt(max(a * a - along * along, 0.0))
    # The part of ``bend`` that is square to the limb.
    dot = bend[0] * ux + bend[1] * uy + bend[2] * uz
    px, py, pz = bend[0] - dot * ux, bend[1] - dot * uy, bend[2] - dot * uz
    size = math.sqrt(px * px + py * py + pz * pz)
    if size < 1e-6:
        px, py, pz, size = 1.0, 0.0, 0.0, 1.0
    k = off / size
    middle = (
        start[0] + ux * along + px * k,
        start[1] + uy * along + py * k,
        start[2] + uz * along + pz * k,
    )
    end = (start[0] + ux * reach, start[1] + uy * reach, start[2] + uz * reach)
    return middle, end


def on_body(rig: Rig, side: int, wide: float, y: float, yaw: float) -> V3:
    """A point of the torso at ``wide`` from the middle and height ``y``."""
    a = math.radians(rig.lean)
    x, z = turned(side * wide, 0.0, yaw)
    dy = y - HIP
    base = HIP + rig.y
    return (
        rig.x + x * math.cos(a) - dy * math.sin(a),
        base + x * math.sin(a) + dy * math.cos(a),
        rig.z + z,
    )


def solve(rig: Rig) -> Joints:
    out = Joints()
    drop = math.radians(rig.list)
    for i, side in enumerate(SIDES):
        hip = on_body(rig, side, HIP_WIDTH, HIP_Y, rig.yaw + rig.hips)
        hip = (hip[0], hip[1] + side * HIP_WIDTH * math.sin(drop), hip[2])
        foot = rig.feet[i]
        a = math.radians(rig.knees[i])
        kx, kz = turned(side * math.cos(a), math.sin(a), rig.yaw + rig.hips)
        knee, ankle = two_bones(hip, (foot.x, foot.y, foot.z), THIGH, SHIN, (kx, 0.0, kz))
        out.hip.append(hip)
        out.knee.append(knee)
        out.ankle.append(ankle)

        yaw = rig.yaw + rig.twist
        shoulder = on_body(rig, side, SHOULDER_WIDTH, SHOULDER_Y, yaw)
        goal = rig.arms[i]
        hx, hz = turned(side * goal.out, goal.ahead, yaw)
        hand = (shoulder[0] + hx, shoulder[1] + goal.down, shoulder[2] + hz)
        a = math.radians(goal.swivel)
        ex, ez = turned(side * math.cos(a), -math.sin(a), yaw)
        elbow, hand = two_bones(shoulder, hand, UPPER_ARM, FOREARM, (ex, 0.35 * math.cos(a), ez))
        out.shoulder.append(shoulder)
        out.elbow.append(elbow)
        out.hand.append(hand)
    return out


# -- the drawing's own poses, as a rig ------------------------------------------------


def _swivel(reach: float, a: float, b: float, wanted: float) -> float:
    """How far the bend must turn away from us to look only ``wanted`` deep."""
    reach = min(max(reach, 1e-3), (a + b) * STRETCH)
    along = (a * a - b * b + reach * reach) / (2.0 * reach)
    deep = math.sqrt(max(a * a - along * along, 0.0))
    return math.degrees(math.acos(min(max(wanted / deep, -1.0), 1.0))) if deep > 1e-6 else 90.0


def rig_from_pose(pose: FoldPose) -> Rig:
    """Her front-view poses are drawn flat: hands and feet have a place on the
    paper and the limbs were stretched to fit. This gives them real bones: what
    a limb has too much of points towards us or away."""
    dy = body_y(pose)
    arms, feet, knees = [], [], []
    for side in SIDES:
        x, y = (pose.lx, pose.ly) if side < 0 else (pose.rx, pose.ry)
        sx, sy = on_torso(pose, side * SHOULDER_WIDTH, SHOULDER_Y)
        out, down = (pose.x + x - sx) * side, y + dy - sy
        # Hanging arms bend outwards; a raised or reaching arm straightens.
        wide = 5.0 + 8.0 * smoothstep((39.0 - abs(out)) / 16.0)
        reach = math.hypot(out, down) or 1.0
        low = 1.0 + 12.0 * smoothstep((24.0 - down) / 16.0)
        # Past the height of the shoulder it goes over from below to above.
        under = min(max(down / 9.0, -1.0), 1.0)
        bend = (wide * abs(down) - low * under * abs(out)) / reach
        arms.append(ArmGoal(out, down, 0.0, _swivel(reach, UPPER_ARM, FOREARM, bend)))

        fx, fy, turn = (
            (pose.lfx, pose.lfy, pose.lfa) if side < 0 else (pose.rfx, pose.rfy, pose.rfa)
        )
        ankle = SOLE - ANKLE - fy - pose.lift
        feet.append(FootGoal(fx, ankle, 0.0, side * 90.0, turn * side))
        hip = on_torso(pose, side * HIP_WIDTH, HIP_Y)
        reach = math.hypot(fx - hip[0], ankle - hip[1])
        bow = 1.0 + min(11.0, max(0.0, 41.3 - (ankle - hip[1])) * 0.65)
        knees.append(_swivel(reach, THIGH, SHIN, bow))
    return Rig(
        x=pose.x,
        y=dy,
        lean=pose.torso,
        feet=(feet[0], feet[1]),
        arms=(arms[0], arms[1]),
        knees=(knees[0], knees[1]),
        sit=pose.sit,
    )
