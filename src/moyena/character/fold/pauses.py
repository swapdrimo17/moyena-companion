"""What FOLD does between two walks: a look round, or a lean on the edge of the
screen while she thinks something over. No Qt.

A pause shapes the pose like any performance, and the springs carry it. What
has to stay exactly where it is, a hand on the wall and the tip of a crossed
foot, is given as a ``Hold`` and applied after them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from moyena.character.fold.skeleton import (
    ANKLE,
    BALL,
    SHOULDER_WIDTH,
    SHOULDER_Y,
    SOLE,
    ArmGoal,
    FootGoal,
    Rig,
    ankle_over,
    on_body,
    turned,
)
from moyena.character.fold.stage import Stage, arc, gate, pulse, ramp
from moyena.character.fold.stroll import LEAN, Pause

__all__ = ["Hold", "applied", "pause_on"]

HAND_HIGH = 101.0  # where the hand rests on the edge


@dataclass(frozen=True, slots=True)
class Hold:
    yaw: float = 0.0
    head_yaw: float = 0.0
    hand: float = 0.0  # 0 her own, 1 flat on the edge
    side: int = 1
    wall: float = 0.0
    foot: FootGoal | None = None  # the crossed one, relative to her middle


def pause_on(s: Stage, p: Pause) -> Hold:
    s.u, s.before, s.length = p.u, -1.0, p.length
    return _lean(s, p) if p.kind == LEAN else _look(s, p)


def _look(s: Stage, p: Pause) -> Hold:
    """So this is what it looks like from here. Eyes first, the head after."""
    d, long = float(p.side), p.length
    there = gate(s.u, 0.05, 0.52 * long, 0.4, 0.45)
    back = gate(s.u, 0.5 * long, long, 0.42, 0.4)
    s.pose.look += 4.2 * d * gate(s.u, 0.0, 0.46 * long, 0.08, 0.1)
    s.pose.look -= 4.2 * d * gate(s.u, 0.46 * long, 0.92 * long, 0.08, 0.1)
    s.pose.look_y -= 1.6 * there
    s.pose.head += 2.4 * d * there - 2.0 * d * back
    s.pose.torso += 1.2 * d * there - 1.0 * d * back
    s.blink = abs(s.u - 0.48 * long) < 0.03
    return Hold(yaw=9.0 * d * there - 7.0 * d * back, head_yaw=30.0 * d * there - 25.0 * d * back)


def _lean(s: Stage, p: Pause) -> Hold:
    """One hand on the edge of the screen, the weight goes after it, one foot
    crosses over. A mitten finds her chin. Hm. ... Oh!"""
    d, end = p.side, p.length
    reach = gate(s.u, 0.05, end - 0.2, 0.42, 0.45)
    rests = gate(s.u, 0.3, end - 0.3, 0.75, 0.8)
    # Past the foot she stands on: without the edge she would fall. The elbow
    # gives a little as it takes her.
    gives = arc(s.u, 0.75, 1.5)
    s.pose.x += d * (20.0 * rests + 1.6 * gives)
    s.pose.torso += 6.5 * d * rests
    s.pose.y += 2.2 * rests + 0.8 * gives
    s.pose.head -= 2.5 * d * rests

    thinks = gate(s.u, 1.7, end - 1.75, 0.5, 0.4)
    idea = end - 2.3  # it comes to her
    muse = gate(s.u, 1.9, idea, 0.45, 0.12)
    turn = ramp(s.u, 1.9 + 0.48 * (idea - 1.9), 0.4)  # on the other hand...
    chin = (-d * 1.0 + 2.0 * d * turn, 112.0 - 1.6 * _taps(s.u, 2.7) * muse)
    if d > 0:
        s.hands(chin, None, thinks)
    else:
        s.hands(None, chin, thinks)
    s.pose.look += muse * d * (-3.4 + 6.4 * turn)
    s.pose.look_y -= 3.4 * muse * (1.0 - 0.45 * turn)
    s.pose.head += muse * d * (5.0 - 9.0 * turn)
    if muse > 0.6 and turn > 0.5 and s.u < idea - 0.2:
        s.eyes = "doubt"
    if idea <= s.u < idea + 0.42:
        s.eyes, s.snap = "wow", True
    elif idea + 0.42 <= s.u < end - 0.5:
        s.eyes = "joy"
    s.pose.head_y -= 2.6 * arc(s.u, idea - 0.04, idea + 0.4)
    s.pose.y -= 1.6 * arc(s.u, idea - 0.02, idea + 0.5)
    s.blush = 0.6 * gate(s.u, idea + 0.4, end, 0.3, 0.6)
    s.blink = any(abs(s.u - t) < 0.03 for t in (0.25, 1.65))
    return Hold(
        yaw=-11.0 * d * rests,
        head_yaw=-14.0 * d * rests * (1.0 - 0.8 * muse) + 12.0 * d * muse * (2.0 * turn - 1.0),
        hand=reach,
        side=d,
        wall=p.wall - p.x,
        foot=_crossed(s.u, end, d),
    )


def _taps(u: float, first: float) -> float:
    """A finger on the chin: twice, a wait, once more."""
    return pulse(u, first, 0.07) + pulse(u, first + 0.27, 0.07) + pulse(u, first + 1.5, 0.08)


def _crossed(u: float, end: float, d: int) -> FootGoal | None:
    """The free foot steps over the other and stands on its tip."""
    there, back = 0.95, end - 1.25
    w = ramp(u, there, 0.62) * (1.0 - ramp(u, back, 0.6))
    if w <= 0.0:
        return None
    pitch, yaw = 58.0 * w, d * (-90.0 + 150.0 * w)
    x = d * (-19.0 + 49.0 * w)
    px, pz = turned(0.0, BALL, yaw)
    ax, up, az = ankle_over(yaw, pitch)
    lift = 5.0 * (arc(u, there, there + 0.62) + arc(u, back, back + 0.6))
    # Flat, the shoe turns about its ankle; on its tip, about the ball.
    tip = min(w * 1.6, 1.0)
    return FootGoal(
        x + (px + ax) * tip,
        SOLE - (ANKLE + (up - ANKLE) * tip) - lift,
        8.0 * w + (pz + az) * tip,
        yaw,
        pitch,
    )


def applied(rig: Rig, hold: Hold) -> Rig:
    """``rig`` with what the pause holds in place."""
    feet, arms = list(rig.feet), list(rig.arms)
    if hold.foot is not None:
        feet[0 if hold.side > 0 else 1] = hold.foot
    if hold.hand > 0.0:
        i, side = (1, 1) if hold.side > 0 else (0, -1)
        sx, sy, _ = on_body(rig, side, SHOULDER_WIDTH, SHOULDER_Y, hold.yaw)
        # The palm is as thick as a mitten.
        across, turn = hold.wall - side * 7.0 - sx, math.radians(hold.yaw)
        goal = ArmGoal(
            side * across * math.cos(turn), HAND_HIGH - sy, across * math.sin(turn), 25.0
        )
        arms[i] = mixed(arms[i], goal, hold.hand)
    return replace(rig, yaw=hold.yaw, feet=(feet[0], feet[1]), arms=(arms[0], arms[1]))


def mixed(a: ArmGoal, b: ArmGoal, w: float) -> ArmGoal:
    # Between her chin and her side the hand goes round the shoulder, close to
    # the chest: straight past the joint, the elbow would whip about.
    passes = min(max(-a.down * b.down, 0.0) / 150.0, max(-a.out * b.out, 0.0) / 150.0, 1.0)
    bow = 40.0 * w * (1.0 - w) * passes
    return ArmGoal(
        a.out + (b.out - a.out) * w - bow,
        a.down + (b.down - a.down) * w,
        a.ahead + (b.ahead - a.ahead) * w,
        a.swivel + (b.swivel - a.swivel) * w + 3.0 * bow,
    )
