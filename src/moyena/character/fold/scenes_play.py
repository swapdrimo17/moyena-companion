"""FOLD's scenes, moving about and playing. No Qt.

Written like ``performances``: see there and in ``stage``. Feet are placed
first and the weight follows them: a foot leaves the floor only after her
weight has left it, and gets it back only once it has landed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

from moyena.character.fold.performances import air_time, spring_up
from moyena.character.fold.pose import Effect, Prop
from moyena.character.fold.skeleton import ANKLE, BALL, HEEL
from moyena.character.fold.stage import Stage, arc, gate, ramp
from moyena.character.pose import clamp01, smoothstep

_Pt = tuple[float, float]


# -- small tools -------------------------------------------------------------------------


def _along(u: float, *keys: _Pt) -> float:
    """From key to key, each ``(second, value)``, with a soft stop at every one."""
    value = keys[0][1]
    for (t0, a), (t1, b) in pairwise(keys):
        if u <= t0:
            break
        value = a + (b - a) * smoothstep((u - t0) / max(t1 - t0, 1e-6))
    return value


def _way(u: float, *keys: tuple[float, float, float]) -> _Pt:
    """The same for a place: ``(second, x, y)``."""
    return (
        _along(u, *((t, x) for t, x, _y in keys)),
        _along(u, *((t, y) for t, _x, y in keys)),
    )


def _hand(s: Stage, side: float, place: _Pt, w: float) -> None:
    """One hand, given as for her right side of the picture and mirrored."""
    if side < 0.0:
        s.hands((-place[0], place[1]), None, w)
    else:
        s.hands(None, place, w)


def _foot(s: Stage, side: float, dx: float, up: float = 0.0, pitch: float = 0.0) -> None:
    """Move a foot by ``dx`` and ``up``. ``pitch`` > 0 lifts its heel over the
    ball, < 0 its toes over the heel, and the point it stands on stays put."""
    p, a = s.pose, math.radians(pitch)
    along = BALL if pitch > 0.0 else HEEL
    toes = side if p.step * side >= 0.0 else side + 2.0 * p.step
    dx += toes * (along * (1.0 - math.cos(a)) + ANKLE * math.sin(a))
    up += ANKLE * (math.cos(a) - 1.0) + along * math.sin(a)
    if side < 0.0:
        p.lfx, p.lfy, p.lfa = p.lfx + dx, p.lfy + up, p.lfa - pitch
    else:
        p.rfx, p.rfy, p.rfa = p.rfx + dx, p.rfy + up, p.rfa + pitch


def _face(s: Stage, yaw: float) -> None:
    """Turn her head. She stands turned a little to her right as it is, so to the
    other side the same glance takes a wider turn."""
    s.pose.head_yaw += yaw * (3.0 if yaw > 0.0 else 1.0)


def _swing(u: float, start: float, end: float) -> _Pt:
    """A step in the air: how far along, and how high (0 to 1). It is over its
    new place before it comes down, so it does not slide."""
    x = (u - start) / (end - start)
    return smoothstep((x - 0.12) / 0.62), arc(u, start, end)


# -- 19 Tiptoe ---------------------------------------------------------------------------


def _linger(s: Stage, start: float, side: float) -> None:
    """The feeling outlasts the action: her weight stays on one leg, the other
    heel hangs, and she is home only at the very end."""
    p, w = s.pose, gate(s.u, start, s.length - 0.05, 0.45, 0.35)
    p.x += 4.0 * side * w
    p.torso -= 2.5 * side * w
    p.head += (11.0 if side > 0.0 else -7.0) * w  # she carries it to one side as it is
    _foot(s, -side, 0.0, 0.0, 13.0 * w)
    s.blush = max(s.blush, 0.7 * w)
    if start + 0.1 < s.u < s.length - 0.15:
        s.eyes = "joy"


def _own_way(s: Stage, start: float, end: float) -> None:
    """Nobody carries their head the same way twice."""
    a, b = s.take.dice[2] - 0.5, s.take.dice[4] - 0.5
    w = gate(s.u, start, end, 0.7, 0.4)
    s.pose.head += (11.0 * a - 8.0 * b) * w
    s.pose.torso -= 3.0 * a * w


def tiptoe(s: Stage) -> None:
    """She sneaks off, foot by foot, low and with her paws up. A noise: she
    freezes on one leg, looks who saw it, and sneaks back again, a little
    quicker. One time in three the leg she froze on gives a little."""
    _own_way(s, 0.4, s.length - 0.4)
    d, size, p, dice = s.take.side, s.take.size, s.pose, s.take.dice
    v = s.u * 6.5 / s.length
    high = gate(v, 0.4, 5.85, 0.5, 0.3)
    # The shoe behind turns round while it is off the floor, and quickly.
    p.step = d * gate(v, 0.62, 6.12, 0.22, 0.22)
    p.yaw += d * 27.0 * gate(v, 0.45, 6.1, 0.55, 0.5)

    # Out and home: the foot in front, then the one behind it.
    later = 0.3 * (dice[2] - 0.5)
    out1, up1 = _swing(v, 1.3, 1.8)
    out2, up2 = _swing(v, 2.2 + later, 2.7 + later)
    back2, down2 = _swing(v, 4.5, 4.85)
    back1, down1 = _swing(v, 5.1, 5.45)
    held = gate(v, 3.1, 4.3, 0.36, 0.3)
    far = 12.5 * size
    lead, trail = far * (out1 - back1), far * (out2 - back2)
    turn = 13.0 * (arc(v, 0.5, 1.05) + arc(v, 5.78, 6.35))
    _foot(s, d, d * (lead + 6.0 * held), 22.0 * up1 + 25.0 * size * held + 11.0 * down1, 20 * high)
    _foot(s, -d, d * (trail + 6.0 * high), 17.0 * up2 + 11.0 * down2 + turn, 20.0 * high)
    weight = _along(
        v,
        (0.3, 0.0),
        (0.58, 0.9),
        (1.0, 0.9),
        (1.27, -1.0),
        (1.8, -1.0),
        (2.1, 1.0),
        (2.75, 1.0),
        (3.05, -1.0),
        (4.25, -1.0),
        (4.45, 0.9),
        (4.82, 0.9),
        (5.02, -0.8),
        (5.4, -0.8),
        (5.7, 0.9),
        (6.45, 0.7),
    ) * (1.0 - ramp(v, 6.25, 0.25))
    p.x += d * (0.5 * (lead + trail) + 3.0 * high + 7.5 * weight)
    p.torso += d * (12.0 * high - 2.5 * weight)

    # Low on bent knees, her head between her shoulders, paws out in front.
    p.y += (8.5 * high - 3.0 * (up1 + up2) - 2.0 * (down1 + down2)) * size
    p.head_y += 5.0 * high
    start = gate(v, 3.2, 4.2, 0.1, 0.3)
    p.y -= 5.0 * start
    _hand(s, d, (57.0 + 3.0 * start, 133.0 - 4.0 * start + 3.0 * weight), high)
    _hand(s, -d, (-33.0, 133.0 - 5.0 * start - 4.0 * weight), gate(v, 0.55, 5.95, 0.5, 0.3))
    if dice[4] > 0.66:  # wait, wait
        rock = math.sin(11.0 * (v - 3.45)) * gate(v, 3.45, 4.45, 0.15, 0.35)
        p.torso += 8.0 * rock
        p.x += 3.0 * rock
        _hand(s, d, (75.0, 131.0 + 7.0 * rock), gate(v, 3.35, 4.6, 0.3, 0.4))

    # Is anybody there? One side, the other side, and off.
    p.look = d * _along(
        v,
        (0.0, 0.0),
        (0.04, 6.0),
        (0.5, 6.0),
        (0.54, -6.0),
        (1.0, -6.0),
        (1.04, 5.0),
        (3.2, 5.0),
        (3.24, -6.0),
        (3.72, -6.0),
        (3.76, 0.0),
        (4.35, 0.0),
        (4.4, -4.0),
        (5.7, -4.0),
        (5.75, 0.0),
    )
    p.look_y = _along(v, (1.0, 0.0), (1.1, 2.5), (3.18, 2.5), (3.22, 0.0))
    p.head_yaw += d * _along(
        v,
        (0.08, 0.0),
        (0.4, 26.0),
        (0.6, 26.0),
        (0.95, -20.0),
        (1.1, -20.0),
        (1.5, 30.0),
        (3.28, 30.0),
        (3.55, -22.0),
        (3.8, -22.0),
        (4.05, 2.0),
        (5.8, 2.0),
        (6.2, 0.0),
    )
    p.head += d * (4.0 * high - 7.0 * gate(v, 3.3, 4.3, 0.25, 0.4))
    if 3.2 < v < 3.74:
        s.eyes, s.snap = "wow", True
    s.eye_scale = 1.0 + 0.08 * start

    # Back on her heels, and the breath she had been holding.
    sigh = gate(v, 5.9, 6.45, 0.25, 0.25)
    p.y += 3.4 * sigh
    p.head_y += 3.0 * sigh
    p.chest -= 0.8 * sigh
    if 5.9 < v < 6.4:
        s.eyes = "joy"


# -- 20 Skip along -----------------------------------------------------------------------


def _skips(s: Stage) -> tuple[tuple[float, float, float], ...]:
    """Each skip: when it leaves the ground, when it is back, and how high."""
    heights = [10.0, 14.0, 13.0, 8.0]
    if s.length > 4.8:
        heights.insert(2, 11.5)
    out, t = [], 0.62
    for i, height in enumerate(heights):
        h = height * s.take.size
        land = t + air_time(h)
        out.append((t, land, h))
        t = land + (0.36 if i % 2 else 0.29) / s.take.tempo  # long, short
    return tuple(out)


def skip_along(s: Stage) -> None:
    """Step, hop, step, hop: a knee and the other arm go up together, and two
    little steps bring her to a stop."""
    p, d = s.pose, s.take.side
    skips = _skips(s)
    calm = 1.0 if s.leaps else 0.5
    swing = 0.0
    p.y += 5.0 * arc(s.u, 0.08, 0.5)
    for i, (off, land, h) in enumerate(skips):
        q = d if i % 2 else -d  # the foot she hops on
        big = h / 14.0
        spring_up(s, off, h, 0.3 if i == 0 else 0.24, 0.55)
        knee = gate(s.u, off - 0.2, land + 0.2, 0.22, 0.24) * calm
        air = arc(s.u, off - 0.04, land + 0.02) * calm
        _foot(s, -q, q * 5.0 * knee, (10.0 + 9.0 * big) * knee, 16.0 * knee)
        _foot(s, q, -q * 3.0 * knee, 0.0, 24.0 * air)
        p.x += q * 8.0 * knee
        p.torso -= q * 3.0 * knee
        p.yaw += q * 13.0 * knee
        swing += q * big * gate(s.u, off - 0.16, land + 0.22, 0.3, 0.3)
        # The head hears of it later.
        p.head += q * 6.0 * gate(s.u, off, land + 0.34, 0.3, 0.3)
        _face(s, q * 9.0 * gate(s.u, off - 0.05, land + 0.3, 0.3, 0.3))
    last, q = skips[-1][1], d if len(skips) % 2 else -d
    for at, side in ((last + 0.22, q), (last + 0.48, -q)):
        _foot(s, side, 0.0, 5.0 * arc(s.u, at, at + 0.22), 8.0 * arc(s.u, at, at + 0.22))
        p.x -= side * 3.5 * arc(s.u, at - 0.06, at + 0.26)
        p.y += 1.6 * arc(s.u, at + 0.16, at + 0.42)
    swing += 0.6 * q * arc(s.u, last + 0.2, last + 0.62)  # the arms go once more
    swing -= 0.3 * q * arc(s.u, last + 0.6, last + 1.0)
    busy = gate(s.u, 0.3, last + 0.9, 0.35, 0.5)
    for side in (-1.0, 1.0):
        w = side * swing
        fore, aft = max(w, 0.0), max(-w, 0.0)
        # The hand that goes up stays clear of her head.
        _hand(s, side, (47.0 + 20.0 * fore + 4.0 * aft, 140.0 - 40.0 * fore + 5.0 * aft), busy)
    glad = gate(s.u, 0.25, s.length - 0.1, 0.4, 0.4)
    p.look = 3.0 * d * gate(s.u, 0.0, 0.5, 0.05, 0.05)
    s.blush = 0.8 * glad
    if 0.3 < s.u < s.length - 0.25:
        s.eyes = "joy"
    # Out of breath, and pleased with it.
    _linger(s, last + 0.55, q)
    puff = gate(s.u, last + 0.6, s.length - 0.2, 0.2, 0.3)
    s.quiver_y = 1.3 * puff * math.sin(8.0 * (s.u - last))


# -- 22 Side shuffle ---------------------------------------------------------------------


def _shuffles(s: Stage) -> tuple[tuple[tuple[float, float, float], ...], float]:
    """The steps, each ``(start, which way, how far)``, and when they are over."""
    beat, d = 0.47 / s.take.tempo, s.take.side
    slip = s.take.dice[4] > 0.62
    out, t = [], 0.42
    ways = [(d, 1.0), (d, 0.85), (-d, 1.1), (-d, 0.75)]
    if s.length > (5.6 if slip else 4.6):
        ways += [(-d, 0.8), (d, 0.8)]
    for i, (way, far) in enumerate(ways):
        out.append((t, way, 11.5 * far))
        t += beat * (1.12 if i % 2 else 1.0)
    return tuple(out), -t if slip else t


def side_shuffle(s: Stage) -> None:
    """A small dance to a tune only she hears, and she is very cool about it: all
    of it is in the hips, elbows in, lids half down. Only a wrong step makes her
    laugh; without one it ends with a wink."""
    p, d, size = s.pose, s.take.side, s.take.size
    steps, over = _shuffles(s)
    slip, over = over < 0.0, abs(over)
    if slip:  # the wrong way; no, back
        steps = (*steps, (over, d, 7.0), (over + 0.62, -d, 7.0))
        after = over + 1.15
    else:
        after = over
    sway = -d * gate(s.u, 0.05, steps[0][0] + 0.1, 0.3, 0.25)
    for at, way, far in steps:
        first, up1 = _swing(s.u, at, at + 0.21)
        close, up2 = _swing(s.u, at + 0.25, at + 0.45)
        _foot(s, way, way * far * first, 6.0 * up1, 10.0 * up1)
        _foot(s, -way, way * far * close, 4.5 * up2, 12.0 * up2)
        p.x += way * far * ramp(s.u, at + 0.05, 0.28)
        p.y += 3.4 * arc(s.u, at + 0.08, at + 0.42)
        sway += way * gate(s.u, at + 0.02, at + 0.56, 0.24, 0.26)
    end = min(after + 0.4, s.length - 0.95)
    hip = gate(s.u, end - 0.28, s.length - 0.1, 0.2, 0.35)  # and one to finish, held
    sway -= 1.3 * d * hip
    dance = gate(s.u, 0.12, s.length - 0.1, 0.35, 0.35)
    # The hips go one way, her chest the other; the head stays out of it.
    p.x += 6.0 * size * sway
    p.torso -= 11.0 * size * sway
    p.head += 4.0 * sway
    p.yaw += 15.0 * sway
    _face(s, 4.0 * sway)
    p.y += 4.0 * dance + 2.0 * abs(hip)
    # Elbows in, forearms up, fists rolling a little.
    for side in (-1.0, 1.0):
        w = side * sway
        _hand(s, side, (35.0 + 6.0 * w, 134.0 - 6.5 * w), dance)
    p.look = 4.0 * sway
    laugh = gate(s.u, over + 0.75, s.length - 0.1, 0.12, 0.4) if slip else 0.0
    if slip and over + 0.3 < s.u < over + 0.72:
        s.eyes, s.snap, p.look, p.look_y = "wow", True, -5.0 * d, 1.5
    elif slip and over + 0.72 <= s.u < s.length - 0.15:
        s.eyes = "joy"
    elif not slip and end < s.u < s.length - 0.2:
        s.eyes, p.look = "wink", 0.0
    elif s.u < s.length - 0.2:
        s.lids = 0.5 * dance
    s.quiver_y = -1.8 * laugh * math.sin(s.u * 15.0) ** 2
    s.blush = laugh


# -- 23 Balancing act --------------------------------------------------------------------


def _on_one_leg(s: Stage, v: float, d: float, span: _Pt, high: float) -> float:
    """Her weight goes over one foot at the start of ``span``, and the other,
    ``d``, leaves the floor half a second later, until the end of it. Returns how
    far she is over it."""
    p, (at, off) = s.pose, span
    over = gate(v, at, off + 0.42, 0.42, 0.4)
    stance, hop = _swing(v, at, at + 0.3)
    home, hop2 = _swing(v, off + 0.35, off + 0.65)
    _foot(s, -d, d * 9.0 * (stance - home), 2.5 * (hop + hop2))
    free = gate(v, at + 0.55, off, 0.5, 0.15)
    _foot(s, d, d * 11.0 * free, high * free, 14.0 * free)
    p.x -= d * 9.0 * over
    p.y += 2.0 * arc(v, at, at + 0.5) - 0.8 * free
    return over


def balancing_act(s: Stage) -> None:
    """One leg, one arm high and one low, and never quite still. It goes well
    until she corrects too much; the second try, on the other leg, is the one to
    be proud of."""
    _own_way(s, 0.4, s.length - 0.4)
    p, d, size, dice = s.pose, s.take.side, s.take.size, s.take.dice
    v = s.u * 10.0 / s.length
    fall = 4.35
    one = _on_one_leg(s, v, d, (0.45, fall), 15.0)
    two = _on_one_leg(s, v, -d, (5.45, 7.75), 19.0)
    aloft = max(gate(v, 1.1, fall, 0.4, 0.2), gate(v, 6.0, 7.75, 0.4, 0.2))

    # Too far, too far back, and much too far: each time later and more.
    def tilt(t: float) -> float:
        first = 3.0 * arc(t, 2.35, 2.95) - 5.0 * arc(t, 2.9, 3.6) + 9.0 * arc(t, 3.52, 4.75)
        second = 3.4 * arc(t, 6.95, 7.5) - 3.0 * arc(t, 6.4, 7.0)
        second *= 1.5 if dice[4] > 0.6 else 0.8  # some days that one is close too
        small = 1.2 * math.sin(5.3 * t + 6.0 * dice[1]) + 0.7 * math.sin(8.9 * t)
        return size * d * (first + second) + small * aloft

    lean, late = tilt(v), tilt(v - 0.1)
    p.torso += lean - d * 2.5 * (one - two)
    p.x += 0.55 * lean
    wide = max(
        gate(v, 0.75, fall + 0.75, 0.5, 0.35),
        gate(v, 5.8, 8.0, 0.55, 0.3),
    )
    p.y -= 1.0 * wide
    odd = d * (1.0 if dice[2] > 0.5 else -1.0) * (1.0 if v < 5.3 else -1.0)
    for side in (-1.0, 1.0):
        up = side * odd  # one arm high, the other low
        _hand(s, side, (63.0 + 2.0 * up, 118.0 - 15.0 * up + side * 2.6 * late), wide)
    p.head += 5.0 * wide - 0.35 * lean  # level

    # Down it comes.
    p.y += 5.5 * gate(v, fall - 0.05, fall + 0.95, 0.14, 0.4)
    p.head_y += 2.0 * gate(v, fall, fall + 0.95, 0.12, 0.4)

    # Ta-da. Nobody saw the first one.
    proud = gate(v, 8.1, 9.9, 0.32, 0.4)
    _hand(s, d, (69.0, 82.0), proud)
    other = (66.0, 92.0) if dice[2] > 0.4 else (57.0, 133.0)
    _hand(s, -d, other, gate(v, 8.27, 9.75, 0.32, 0.5))
    p.y -= 2.2 * proud
    p.y += 3.0 * arc(v, 7.9, 8.25)
    p.x -= d * 4.0 * proud
    p.torso -= d * 3.0 * proud
    p.head -= d * 5.0 * gate(v, 8.35, 9.95, 0.4, 0.4)
    _foot(s, d, 0.0, 0.0, 14.0 * gate(v, 8.4, 9.95, 0.3, 0.3))
    p.look = d * (3.0 * one + 3.5 * gate(v, 4.55, 5.0, 0.04, 0.04)) - 3.0 * d * two
    p.look_y = 1.2 * max(one, two) + 3.2 * gate(v, 0.1, 0.6, 0.04, 0.04)
    _face(s, d * 9.0 * (one - two))
    if fall - 0.1 < v < fall + 0.5:
        s.eyes, s.snap = "wow", True
    elif 2.95 < v <= fall - 0.1:
        s.eyes = "effort"
    elif 5.6 < v < 6.6:
        s.eyes = "focus"
    elif 7.95 < v < 9.85:
        s.eyes = "joy"
    s.blush = max(0.9 * gate(v, fall + 0.45, 5.6, 0.2, 0.4), gate(v, 8.2, 10.0, 0.4, 0.3))


# -- taking things out and putting them away ---------------------------------------------


def _reach_back(s: Stage, start: float) -> None:
    """Her right hand goes to her back at ``start``, and out again 0.55 later:
    the eyes first, then the hip gives way to it."""
    w = gate(s.u, start, start + 0.95, 0.35, 0.4)
    s.pose.yaw += 38.0 * w
    s.pose.head_yaw += 24.0 * w
    s.pose.torso -= 2.0 * w
    s.pose.head += 4.0 * w
    s.pose.look += 5.0 * gate(s.u, start - 0.1, start + 0.7, 0.05, 0.1)
    s.pose.look_y += 3.0 * gate(s.u, start - 0.1, start + 0.7, 0.05, 0.1)


HIDDEN = (27.0, 147.0)  # her hand while the thing it holds is behind her back


# -- 21 Ball bounce ----------------------------------------------------------------------

FLOOR = 192.0  # the middle of the ball when it touches the ground
FALL = 430.0  # it lingers a little longer than a real one: it is paper
SPRING = 0.8  # of its speed that a bounce gives back
PUSH = 13.0  # how far her hand stays with it
OUT = 63.0  # where it bounces
TOP = 122.0  # how high it comes: her hand is over it, higher than her elbow


@dataclass(frozen=True, slots=True)
class _Bounce:
    """From the hand to the floor and up to ``peak``."""

    start: float
    top: float
    peak: float
    x0: float
    x1: float

    @property
    def rebound(self) -> float:
        return math.sqrt(2.0 * FALL * (FLOOR - self.peak))

    @property
    def pushed(self) -> float:
        """Speed as it leaves the hand."""
        room = 2.0 * FALL * (FLOOR - self.top - PUSH)
        return math.sqrt(max((self.rebound / SPRING) ** 2 - room, 110.0**2))

    @property
    def leaves(self) -> float:
        return self.start + 2.0 * PUSH / self.pushed

    @property
    def hits(self) -> float:
        v, room = self.pushed, FLOOR - self.top - PUSH
        return self.leaves + (math.sqrt(v * v + 2.0 * FALL * room) - v) / FALL

    @property
    def end(self) -> float:
        return self.hits + self.rebound / FALL

    def at(self, u: float) -> _Pt:
        x = self.x0 + (self.x1 - self.x0) * clamp01((u - self.hits) / (self.end - self.hits))
        if u < self.leaves:
            w = clamp01((u - self.start) / (self.leaves - self.start))
            return x, self.top + PUSH * w * w
        if u < self.hits:
            t = u - self.leaves
            return x, self.top + PUSH + self.pushed * t + 0.5 * FALL * t * t
        t = u - self.hits
        return x, FLOOR - self.rebound * t + 0.5 * FALL * t * t


@dataclass(frozen=True, slots=True)
class _Game:
    first: tuple[_Bounce, ...]  # the last of them runs away from her
    second: tuple[_Bounce, ...]  # the last of them goes high
    caught: float
    away: float  # when she puts it away


CATCH = (49.0, 138.0)  # both hands reach out for it
HUGGED = (22.0, 141.0)  # and bring it in
BEGIN = 1.75


@lru_cache(maxsize=8)
def _game(dice: tuple[float, ...], length: float) -> _Game:
    ones = 3 + (dice[0] > 0.62) + (length > 17.0) + (length > 20.0)
    tops = [TOP + 6.0 * dice[i % 6] * (-1.0) ** i for i in range(14)]

    def row(start: float, n: int, seed: int, last: float, x: float) -> tuple[_Bounce, ...]:
        out, t, top = [], start, TOP
        for i in range(n):
            final = i == n - 1
            peak = last if final else tops[(i + seed) % 14]
            out.append(_Bounce(t, top, peak, OUT, x if final else OUT))
            t, top = out[-1].end, peak
        return tuple(out)

    first = row(BEGIN, ones, 0, 134.0, OUT + 12.0)
    away = length - 1.65
    again = first[-1].end + 2.0 + 0.06 * (length - 14.0)

    def rest(n: int) -> tuple[tuple[_Bounce, ...], float]:
        row_ = row(again, n, 5, 82.0 + 6.0 * dice[2], OUT + 11.0)
        high = row_[-1]
        return row_, high.end + math.sqrt(2.0 * (CATCH[1] - high.peak) / FALL)

    twos = 2
    while twos < 8 and rest(twos + 1)[1] < away - 1.1:
        twos += 1
    second, caught = rest(twos)
    return _Game(first, second, caught, away)


def _ball_at(game: _Game, u: float) -> _Pt:
    for b in (*game.first, *game.second):
        if b.start <= u < b.end:
            return b.at(u)
    high = game.second[-1]
    if high.end <= u:
        t = min(u, game.caught) - high.end
        w = t / (game.caught - high.end)
        # Past the corner of her head first, and only then towards her.
        return high.x1 + (CATCH[0] - high.x1) * w * w, high.peak + 0.5 * FALL * t * t
    if u >= game.first[-1].end:
        return game.first[-1].x1, game.first[-1].peak
    return OUT, TOP


def _dribbling(row: tuple[_Bounce, ...], u: float) -> _Bounce | None:
    return next((b for b in row if b.start <= u < b.end), None)


def _palm(game: _Game, u: float) -> _Pt:
    """Where on the screen her hand should be while the ball is on its way: with
    it, a little further, and up again to meet it."""
    b = _dribbling(game.first, u) or _dribbling(game.second, u)
    if b is None:
        x, y = _ball_at(game, u)
        return x, y - 16.0
    x, y = b.at(u)
    if u < b.leaves:
        return x, y - 16.0
    # The forearm goes on a little, and folds up again long before it is back.
    low = b.top + PUSH - 16.0
    follow = 4.0 * arc(u, b.leaves, b.leaves + 0.3)
    meet = smoothstep((u - b.leaves - 0.12) / (0.8 * (b.end - b.leaves)))
    return x, low + follow + (max(b.peak, 114.0) - 16.0 - low) * meet


def ball_bounce(s: Stage) -> None:
    """She bounces a ball and gets the feel of it. Then she looks at you, and it
    runs away; got it. The last one goes high, for both hands."""
    p, u, end = s.pose, s.u, s.length
    game = _game(s.take.dice, end)
    wide, high = game.first[-1], game.second[-1]
    grab, again, caught, away = wide.end, game.second[0].start, game.caught, game.away
    one = gate(u, BEGIN - 0.5, grab + 0.25, 0.5, 0.35)
    two = gate(u, again - 0.5, caught, 0.5, 0.4)
    play = max(one, two)

    _own_way(s, BEGIN - 0.5, end - 0.4)
    if s.take.dice[2] > 0.4:  # the other arm is out for balance, or hangs
        s.hands((-52.0, 131.0), None, play)

    # Turned to it, weight on the far leg, knees soft.
    p.yaw += 17.0 * play
    p.x -= 6.0 * play
    p.torso += 5.0 * play
    p.y += 5.5 * play  # low: the elbow hangs under the hand
    p.head += 9.0 * play
    p.head_yaw += 22.0 * play
    for b in (*game.first, *game.second):
        hard = 2.2 if b is high else 1.0
        p.y += 2.4 * hard * gate(u, b.start - 0.06, b.hits + 0.1, 0.14, 0.25)
        p.torso += 1.5 * hard * gate(u, b.start - 0.06, b.hits + 0.1, 0.14, 0.25)

    # It gets away from her.
    stretch = gate(u, wide.hits + 0.08, grab + 0.4, 0.26, 0.4)
    p.x += 11.0 * stretch
    p.torso += 7.0 * stretch
    _foot(s, -1.0, 0.0, 2.0 * stretch, 16.0 * stretch)
    _hand(s, -1.0, (56.0, 122.0), stretch)

    # Her right hand: out of her back, on the ball, at her hip, both, and back.
    if u < BEGIN:
        place = _way(
            u,
            (0.1, 38.0, 150.0),
            (0.5, *HIDDEN),
            (0.7, *HIDDEN),
            (1.2, 58.0, 138.0),
            (BEGIN, OUT + 6.0, TOP - 16.0),
        )
        reach = ramp(u, 0.1, 0.4)
    elif u < grab or again <= u < caught:
        x, y = _palm(game, u + 0.055)
        place, reach = (x - p.x, y - p.y), 1.0
    elif u < again:
        place = _way(
            u,
            (grab, 72.0, 118.0),
            (grab + 0.55, 47.0, 145.0),
            (again - 0.62, 47.0, 145.0),
            (again, OUT + 6.0, TOP - 16.0),
        )
        reach = 1.0
    else:
        place = _way(
            u,
            (caught, 65.0, 139.0),
            (caught + 0.12, 63.0, 144.0),
            (caught + 0.75, 37.0, 146.0),
            (away, 37.0, 141.0),
            (away + 0.5, 58.0, 146.0),
            (away + 0.85, 57.0, 147.0),
            (away + 1.2, *HIDDEN),
        )
        reach = 1.0 - ramp(u, away + 1.25, 0.4)
    # Before a high one falls into both hands, they come together for it.
    both = gate(u, high.end - 0.05, away + 0.15, 0.4, 0.3)
    if high.hits < u < caught:
        ready = smoothstep((u - high.hits + 0.05) / 0.5)
        place = place[0] + (65.0 - place[0]) * ready, place[1] + (139.0 - place[1]) * ready
    _hand(s, 1.0, place, reach)
    hug = ramp(u, caught + 0.12, 0.63)
    s.hands((34.0 - 26.0 * hug, 145.0 - 1.0 * hug), None, both)
    p.torso -= 5.0 * gate(u, high.hits, caught, 0.35, 0.25)  # out of its way
    p.y += 4.0 * arc(u, caught - 0.02, caught + 0.4)
    _reach_back(s, 0.1)
    _reach_back(s, away + 0.7)

    _watch_ball(s, game)
    _put_ball(s, game)


def _watch_ball(s: Stage, game: _Game) -> None:
    """Her eyes go down with it and wait there for it to come up."""
    p, u = s.pose, s.u
    wide, high = game.first[-1], game.second[-1]
    grab, again, caught = wide.end, game.second[0].start, game.caught
    if BEGIN - 0.2 < u < grab or again - 0.2 < u < caught:
        y = _ball_at(game, u)[1]
        b = _dribbling(game.first, u) or _dribbling(game.second, u)
        waiting = b is not None and b.leaves + 0.05 < u < b.hits + 0.55 * (b.end - b.hits)
        p.look = 6.0
        p.look_y = 5.5 if waiting else 3.0
        if u > high.hits + 0.1:
            p.look, p.look_y = 5.0, max(-5.0, min(5.0, (y - 120.0) / 7.0))
    lift = gate(u, high.hits + 0.1, caught - 0.05, 0.3, 0.25)
    p.head -= 11.0 * lift
    p.head_y -= 2.0 * lift
    # Look, no eyes. That is when it happens.
    shown = game.first[-2].start
    show = gate(u, shown, wide.hits + 0.05, 0.3, 0.12)
    if show > 0.3:
        p.look, p.look_y = 0.0, -0.5
        s.eyes = "joy"
    p.head_yaw -= 22.0 * show
    p.head -= 12.0 * show
    if wide.hits + 0.05 < u < grab + 0.45:
        s.eyes, s.snap, p.look, p.look_y = "wow", True, 7.0, 3.0
    # Got it. On her hip, and a long breath.
    calm = gate(u, grab + 0.45, again - 0.5, 0.5, 0.4)
    p.x += 3.0 * calm
    p.y += 2.0 * calm
    p.head -= 6.0 * calm
    p.head_y += 2.2 * gate(u, grab + 0.7, grab + 1.4, 0.3, 0.4)
    if grab + 0.65 < u < again - 0.55:
        s.eyes = "joy"
    if grab + 0.45 < u < grab + 0.65:
        p.look, p.look_y = 4.0, 4.0
    happy = gate(u, caught + 0.1, s.length, 0.4, 0.5)
    if caught + 0.15 < u < game.away + 0.5:
        s.eyes = "joy"
    _linger(s, game.away + 1.2, -1.0)
    p.head -= 5.0 * gate(u, caught + 0.1, game.away + 0.4, 0.35, 0.4)
    s.blush = 0.8 * max(happy, calm)


def _put_ball(s: Stage, game: _Game) -> None:
    u = s.u
    grab, again = game.first[-1].end, game.second[0].start
    caught, away = game.caught, game.away
    gone = away + 1.35
    if not 0.55 < u < gone:
        return
    free = max(
        gate(u, BEGIN - 0.02, grab + 0.1, 0.08, 0.1), gate(u, again - 0.02, caught + 0.1, 0.08, 0.1)
    )
    x, y = _ball_at(game, u)
    if caught < u:
        hug = ramp(u, caught + 0.12, 0.63)
        x, y = CATCH[0] + (HUGGED[0] - CATCH[0]) * hug, CATCH[1] + (HUGGED[1] - CATCH[1]) * hug
    if u < again + 0.2:
        hold = _way(
            u,
            (0.7, -19.0, -4.0),
            (1.2, 2.0, 13.0),
            (grab, 2.0, 15.0),
            (grab + 0.5, -8.0, 7.0),
            (again - 0.55, -8.0, 7.0),
            (again, 0.0, 16.0),
        )
    else:
        hold = _way(
            u,
            (caught, -16.0, -3.0),
            (away, -16.0, -3.0),
            (away + 0.45, 7.0, 15.0),
            (away + 0.7, 7.0, 14.0),
            (away + 1.2, -19.0, -4.0),
        )
    # ``spot`` mixes the free place with the hand's; so must what it is given.
    grip = 1.0 - free
    px, py = x + (hold[0] - x) * grip, y + (hold[1] - y) * grip
    squash = 0.0
    spin = 40.0 * math.sin(0.6 * u) if grip > 0.99 else 0.0
    for b in (*game.first, *game.second):
        squash = max(squash, 0.18 * (1.0 - abs(u - b.hits) / 0.06))
        spin += 130.0 * clamp01((u - b.leaves) / (b.end - b.leaves))
    shown = gate(u, 0.55, gone, 0.4, 0.3)
    layer = "behind" if u < 1.14 or u > away + 0.62 else "hands"
    s.prop = Prop(
        "play_ball_game", 0.55 + 0.45 * shown, spin, squash, px, py, grip, ground=True, layer=layer
    )


# -- 32 Paper plane ----------------------------------------------------------------------

# The way round her: second, place, heading (0 right, 90 away from us, 180 left,
# 270 towards us) and how far the nose points down.
_Mark = tuple[float, float, float, float, float]
_ROUND: tuple[_Mark, ...] = (
    (0.0, 74.0, 84.0, 0.0, -14.0),
    (0.45, 80.0, 50.0, 88.0, -12.0),
    (1.25, 4.0, 25.0, 180.0, 2.0),
    (1.95, -76.0, 58.0, 268.0, 12.0),
    (2.65, 0.0, 128.0, 360.0, 6.0),
    (3.25, 77.0, 96.0, 450.0, -12.0),
    (3.85, 0.0, 76.0, 540.0, 0.0),
    (4.4, -77.0, 74.0, 628.0, 6.0),
)
_TO_HAND: tuple[_Mark, ...] = ((4.85, -28.0, 116.0, 712.0, 6.0), (5.25, 45.0, 112.0, 720.0, -4.0))
_TO_HEAD: tuple[_Mark, ...] = ((4.95, -40.0, 28.0, 706.0, -4.0), (5.5, 0.0, 43.0, 720.0, 4.0))


def _flight(t: float, lands: bool) -> _Mark:
    """A smooth line through the marks."""
    marks = _ROUND + (_TO_HEAD if lands else _TO_HAND)
    t = min(max(t, 0.0), marks[-1][0])
    i = next(i for i in range(len(marks) - 1) if t <= marks[i + 1][0])
    a, b = marks[i], marks[i + 1]
    before, after = marks[max(i - 1, 0)], marks[min(i + 2, len(marks) - 1)]
    h = b[0] - a[0]
    w = (t - a[0]) / h
    out = [t]
    for j in range(1, 5):
        va = (b[j] - before[j]) / (b[0] - before[0]) * h
        vb = (after[j] - a[j]) / (after[0] - a[0]) * h
        out.append(
            a[j] * (1.0 + 2.0 * w) * (1.0 - w) ** 2
            + va * w * (1.0 - w) ** 2
            + b[j] * w * w * (3.0 - 2.0 * w)
            + vb * w * w * (w - 1.0)
        )
    return out[0], out[1], out[2], out[3], out[4]


def _practice(t: float, careful: bool) -> float:
    """Small and smaller, or one slow swing."""
    if careful:
        return 1.1 * arc(t, 0.55, 1.3)
    return arc(t, 0.5, 0.95) + 0.75 * arc(t, 1.0, 1.4)


def paper_plane(s: Stage) -> None:
    """A last stroke along the fold, two swings to measure, and off it goes: once
    round her, with all of her helping it along, and home."""
    _own_way(s, 0.4, s.length - 0.4)
    p, u, dice = s.pose, s.u, s.take.dice
    lands = dice[2] < 0.4 and s.length > 13.8  # on her head, of all places
    pace = 1.0 if lands else min(0.95 + 0.085 * max(s.length - 12.0, 0.0), 1.15)
    round_her = pace * (5.5 if lands else 5.25)
    spare = s.length - round_her - (8.65 if lands else 7.1)
    aim = 2.9 + max(0.28 * spare, -0.2)
    throw = aim + 1.95 + 0.12 * max(spare, 0.0)
    back = throw + round_her
    away = s.length - 1.45

    _reach_back(s, 0.1)
    _reach_back(s, away + 0.45)
    # Smoothing the fold: the left hand holds it, the right thumb runs along.
    smooth = gate(u, 1.0, aim + 0.1, 0.4, 0.35)
    s.hands((-15.0, 145.0), None, smooth)
    p.head += (5.0 + 8.0 * dice[4]) * smooth
    p.head_y += 2.6 * smooth
    p.look_y += 5.0 * smooth
    p.look += 1.5 * smooth
    # The distance: a glance out there, one at the nose, out there again.
    out = gate(u, aim, throw + 0.2, 0.4, 0.3)
    p.yaw += 20.0 * out
    p.head_yaw += 26.0 * out
    if aim < u < throw + 0.1:
        p.look, p.look_y = 6.0, -2.0 if not aim + 0.55 < u < aim + 0.85 else 3.0
        s.eyes = "focus" if u > aim + 0.4 else "open"
    test = _practice(u - aim, dice[1] > 0.7)  # and then all of her goes back
    wind = gate(u, throw - 0.5, throw + 0.02, 0.4, 0.1)
    fling = gate(u, throw - 0.09, throw + 0.8, 0.14, 0.5)
    p.x += -6.0 * out + 1.5 * test - 5.0 * wind + 4.0 * fling
    p.torso += 1.5 * test - 8.0 * wind + 10.0 * fling
    p.y += 3.0 * wind + 2.0 * fling
    p.head += -4.0 * wind + 4.0 * fling
    _foot(s, 1.0, 0.0, 2.5 * wind, -10.0 * wind)
    _foot(s, -1.0, 0.0, 0.0, 22.0 * fling)
    s.hands((-52.0, 128.0), None, gate(u, throw - 0.45, throw + 0.6, 0.35, 0.4))

    stroke = _along(u, (1.6, 0.0), (1.95, 20.0), (2.2, 2.0), (2.6, 21.0))
    if u < throw:
        rest = max(aim, 2.75)
        place = _way(
            u,
            (0.1, 38.0, 150.0),
            (0.5, *HIDDEN),
            (0.7, *HIDDEN),
            (1.1, 48.0, 142.0),
            (1.2, 48.0, 142.0),
            (1.6, 12.0, 143.0),
            (rest - 0.05, 12.0, 143.0),
            (rest + 0.45, 66.0, 103.0),
            (throw - 0.5, 66.0, 103.0),
            (throw - 0.12, 61.0, 95.0),
            (throw, 72.0, 94.0),
        )
        place = place[0] + stroke * gate(u, 1.6, rest, 0.01, 0.2) + 4.0 * test, place[1] - test
        _hand(s, 1.0, place, ramp(u, 0.1, 0.4))
    else:
        follow = _way(
            u, (throw, 72.0, 94.0), (throw + 0.1, 72.0, 104.0), (throw + 0.38, 46.0, 148.0)
        )
        _hand(s, 1.0, follow, gate(u, throw - 0.01, throw + 1.2, 0.01, 0.6))
    if throw < u:
        _follow_plane(s, throw, back, pace, lands)
    grabbed = _plane_home(s, back, away, lands)
    _linger(s, away + 0.95, -1.0)
    _put_plane(s, (aim, throw, back, grabbed, away), lands)


def _follow_plane(s: Stage, throw: float, back: float, pace: float, lands: bool) -> None:
    """Eyes, head, body: each a little later, and she leans to help it round."""
    p, u = s.pose, s.u
    w = gate(u, throw + 0.12, back + 0.1, 0.3, 0.3)

    def seen(late: float) -> _Mark:
        return _flight((u - throw - late) / pace, lands)

    eyes, head, body = seen(0.0), seen(0.12), seen(0.3)
    p.look += (max(-7.0, min(7.0, eyes[1] / 9.0)) - p.look) * w
    p.look_y += (max(-6.0, min(6.0, (eyes[2] - 82.0) / 9.0)) - p.look_y) * w
    p.head_yaw += 0.5 * head[1] * w
    p.head += (0.05 * head[1] + 0.05 * (head[2] - 75.0)) * w
    p.yaw += 0.26 * body[1] * w
    p.torso += 0.05 * body[1] * w
    p.x += 0.03 * body[1] * w
    p.y -= 1.6 * clamp01((70.0 - head[2]) / 40.0) * w
    lean = body[1] / 77.0 * w
    s.pose.lx -= 9.0 * max(-lean, 0.0)
    s.pose.ly -= 14.0 * max(-lean, 0.0)
    s.pose.rx += 9.0 * max(lean, 0.0)
    s.pose.ry -= 14.0 * max(lean, 0.0)


def _plane_home(s: Stage, back: float, away: float, lands: bool) -> float:
    """She catches it; or it finds her head, and she tips it into her hand.
    Returns when it is in her hand."""
    p, u = s.pose, s.u
    got = back + 1.55 if lands else back
    if lands:
        # Quite still. Only the eyes go up.
        p.y += 2.0 * gate(u, back - 0.02, back + 0.5, 0.08, 0.3)
        if back - 0.05 < u < back + 0.35:
            s.eyes, s.snap = "effort", True
        if back + 0.35 <= u < got:
            p.look, p.look_y = 2.0, -5.5
        tip = gate(u, back + 0.95, got + 0.5, 0.5, 0.45)
        p.head += 21.0 * tip
        p.torso += 3.0 * tip
        ready = _way(
            u,
            (back + 0.6, 44.0, 140.0),
            (back + 1.2, 65.0, 104.0),
            (got, 65.0, 104.0),
            (got + 0.4, 50.0, 126.0),
        )
        _hand(s, 1.0, ready, gate(u, back + 0.6, away + 0.4, 0.4, 0.2))
    else:
        ready = _way(
            u,
            (back - 0.55, 56.0, 126.0),
            (back - 0.05, 40.0, 116.0),
            (back + 0.15, 46.0, 119.0),
            (back + 0.6, 50.0, 124.0),
        )
        _hand(s, 1.0, ready, gate(u, back - 0.6, away + 0.4, 0.4, 0.2))
        p.y += 3.0 * arc(u, back - 0.1, back + 0.4)
    if s.take.dice[4] > 0.6:  # up with it: did you see?
        _hand(s, 1.0, (67.0, 97.0), gate(u, got + 0.3, away + 0.1, 0.45, 0.45))
    glad = gate(u, got + 0.25, away + 0.35, 0.4, 0.4)
    p.head -= 6.0 * glad
    p.y -= 1.2 * glad
    if got + 0.2 < u < away + 0.3:
        s.eyes = "joy"
    s.blush = 0.8 * glad
    last = _way(
        u,
        (away, 50.0, 124.0),
        (away + 0.4, 51.0, 143.0),
        (away + 0.6, 50.0, 146.0),
        (away + 0.98, *HIDDEN),
    )
    _hand(s, 1.0, last, gate(u, away, away + 1.4, 0.05, 0.35))
    return got


def _put_plane(s: Stage, times: tuple[float, ...], lands: bool) -> None:
    u = s.u
    aim, throw, back, got, away = times
    pace = (back - throw) / (5.5 if lands else 5.25)
    if not 0.5 < u < away + 1.1:
        return
    size = 0.6 + 0.4 * gate(u, 0.55, away + 1.1, 0.5, 0.35)
    layer = "behind" if u < 1.13 or u > away + 0.55 else "hands"
    if throw + 0.03 < u < back:
        _t, x, y, heading, tilt = _flight((u - throw - 0.03) / pace, lands)
        # First over her head, then in front of her, and behind her at the third pass.
        behind = 450.0 < heading < 628.0
        held = 1.0 - ramp(u, throw + 0.03, 0.12)
        if not lands:
            held += ramp(u, back - 0.14, 0.14)
        s.prop = Prop(
            "play_glider",
            1.0,
            tilt,
            heading,
            x + (4.0 - x) * held,
            y + (-5.0 - y) * held,
            held,
            ground=True,
            layer="behind" if behind else "hands",
        )
    elif lands and back <= u < got:
        slide = smoothstep((u - back - 1.0) / 0.5) ** 2
        x, y = 0.0 + 62.0 * slide, -39.0 + 16.0 * max(slide - 0.75, 0.0) * 4.0
        s.prop = Prop(
            "play_glider", 1.0, 3.0 * (1.0 - slide), 0.0, x, y, 1.0 - ramp(u, got - 0.2, 0.2), 0
        )
    else:
        if u < throw + 0.1:
            x, y = _way(
                u, (0.7, -19.0, -4.0), (1.1, 17.0, -1.0), (1.2, 17.0, -1.0), (1.5, 2.0, -5.0)
            )
            flat = gate(u, 1.3, max(aim, 2.75) + 0.35, 0.25, 0.4)
            tilt = _along(u, (0.7, 78.0), (1.15, -8.0), (aim, 4.0), (aim + 0.4, -12.0))
        else:
            x, y = _way(
                u,
                (away, 4.0, -5.0),
                (away + 0.45, 17.0, -1.0),
                (away + 0.6, 17.0, -1.0),
                (away + 0.98, -19.0, -4.0),
            )
            flat = 0.0
            tilt = _along(
                u, (got, -4.0), (got + 0.4, -12.0), (away + 0.55, -8.0), (away + 0.95, 78.0)
            )
        # While she strokes it, it is the left hand that has it.
        s.prop = Prop("play_glider", size, tilt, 0.0, x, y, 1.0, layer=layer)
        if flat > 0.0:
            s.prop = Prop(
                "play_glider",
                size,
                tilt,
                0.0,
                x + (4.0 - x) * flat,
                y + (140.0 - y) * flat,
                1.0 - flat,
                layer=layer,
            )


# -- 33 Plant care -----------------------------------------------------------------------

POT = (65.0, 204.0)
ROSE = (49.0, -11.0)  # from her hand on the handle to where the water comes out


def _turned(x: float, y: float, angle: float) -> _Pt:
    a = math.radians(angle)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def _drops(s: Stage, tip: _Pt, falls: tuple[float, ...]) -> None:
    for i, at in enumerate(falls):
        t = s.u - at
        y = tip[1] + 3.0 + 18.0 * t + 0.5 * 520.0 * t * t
        if t > 0.0 and y < 181.0:
            x = tip[0] + 1.8 * math.sin(2.4 * i) + 7.0 * t
            size = min(1.0, 0.5 + 6.0 * t) * (0.85 + 0.15 * math.cos(1.7 * i))
            s.effects.append(Effect("play_drop", x, y, -4.0, size))


@dataclass(frozen=True, slots=True)
class _Care:
    """When things happen. What time there is to spare goes into the slow parts."""

    pour: float
    stop: float
    lifts: float  # the leaf
    more: float  # the extra drop
    up: float  # she straightens
    can_away: float
    pick: float  # the pot is picked up again


def _care(length: float) -> _Care:
    spare = max(length - 16.0, 0.0)
    pour = 4.75 + 0.12 * spare
    stop = pour + 2.3 + 0.18 * spare
    lifts = stop + 1.75 + 0.15 * spare
    more = lifts + 1.55
    return _Care(pour, stop, lifts, more, more + 0.65, length - 3.25, length - 2.0)


def plant_care(s: Stage) -> None:
    """A thirsty little plant. She waters it, waits for it with her head on one
    side, and gives it one more drop because it asked."""
    _own_way(s, 0.4, s.length - 0.4)
    c = _care(s.length)
    _tend(s, c)
    _mind(s, c)
    _pleased(s, c)
    place, w = _green_hand(s, c)
    _hand(s, 1.0, place, w)
    _put_garden(s, c, place)


def _tend(s: Stage, c: _Care) -> None:
    """Her body: down with the pot, beside the plant, and close to it."""
    p, u = s.pose, s.u
    pour, stop, lifts = c.pour, c.stop, c.lifts
    more, up, can_away, pick = c.more, c.up, c.can_away, c.pick

    # The pot: from behind her to the floor, and at the end back again.
    set_down = gate(u, 1.15, 2.5, 0.6, 0.55) + gate(u, pick - 0.35, pick + 0.85, 0.55, 0.5)
    p.y += 11.0 * set_down
    p.torso += 15.0 * set_down
    p.head += 5.0 * set_down
    p.x += 2.0 * set_down
    s.hands((-50.0, 134.0), None, set_down)
    _reach_back(s, 0.1)
    _reach_back(s, 2.45)
    _reach_back(s, can_away + 0.3)
    _reach_back(s, pick + 0.95)

    # Beside it: a look at the leaf, her head hanging as it does.
    near = gate(u, 3.5, up + 0.3, 0.6, 0.7)
    p.x -= 9.0 * near
    p.yaw += 14.0 * near
    p.head_yaw += 20.0 * near
    p.head += 8.0 * near * (1.0 - 0.9 * ramp(u, lifts + 0.1, 1.1))
    busy = gate(u, pour - 0.15, stop + 0.4, 0.6, 0.5) + 0.6 * gate(
        u, more - 0.4, more + 0.4, 0.3, 0.4
    )
    p.torso += 6.0 * busy
    p.y += 3.0 * busy
    s.hands((-55.0, 127.0), None, gate(u, pour - 0.05, stop + 0.6, 0.5, 0.5))
    close = gate(u, stop + 0.8, lifts + 0.7, 0.45, 0.6)
    if s.take.dice[4] > 0.6:  # right down to it, a mitten on her knee
        p.torso += 11.0 * close
        p.y += 8.0 * close
        s.hands((-31.0, 158.0), None, close)
    else:  # or a look from up here, her head on one side
        p.torso += 5.0 * close
        p.y += 2.0 * close
        p.head += 7.0 * close
    p.head_y += 2.0 * close
    p.x += 4.0 * close

    # Straight again in two goes, and a nod to the pot.
    p.y -= 1.8 * gate(u, up + 0.5, can_away, 0.4, 0.5)
    p.head_y += 6.0 * arc(u, up + 0.95, up + 1.35)
    p.head += 4.0 * arc(u, up + 0.95, up + 1.35)


def _pleased(s: Stage, c: _Care) -> None:
    """The leaf is up. Some days it touches her, some days it gets a wave."""
    u, p, dice = s.u, s.pose, s.take.dice
    if dice[2] < 0.5:  # a mitten to her chest
        w = gate(u, c.lifts + 0.7, c.up + 0.9, 0.6, 0.6)
        s.hands((-6.0, 130.0), None, w)
        p.head += 5.0 * w
    else:
        w = gate(u, c.up + 0.5, c.up + 2.1, 0.5, 0.5)
        wag = math.sin(math.tau * (u - c.up) / 0.52) * gate(u, c.up + 0.8, c.up + 1.9, 0.2, 0.3)
        s.hands((-68.0 + 6.0 * wag, 98.0), None, w)
        p.torso += 4.0 * w
    _linger(s, c.pick + 1.35, 1.0)


def _mind(s: Stage, c: _Care) -> None:
    """Her eyes, and what she thinks of it."""
    p, u = s.pose, s.u
    pour, stop, lifts = c.pour, c.stop, c.lifts
    more, up, can_away, pick = c.more, c.up, c.can_away, c.pick
    spare = s.length - 16.0
    # Still there? Still well. The longer she has, the longer she admires it.
    fond = gate(u, up + 1.7, can_away - 0.1, 0.6, 0.6) * smoothstep(spare / 3.0)
    p.torso += 5.0 * fond
    p.y += 2.5 * fond
    p.head += 9.0 * fond
    p.head_yaw += 24.0 * fond

    watching = 1.0 < u < 2.5 or 3.4 < u < can_away or pick - 0.4 < u < pick + 0.6
    if watching:
        p.look, p.look_y = 6.0, 3.0 if lifts + 0.4 < u < can_away else 5.5
    if up + 0.4 < u < up + 0.85 or (up + 1.6 < u < can_away - 0.1 and fond < 0.3):
        p.look, p.look_y = 0.0, 0.0  # did you see that?
    if 3.75 < u < pour - 0.1:
        s.eyes = "sad"
    elif lifts + 0.75 < u < more - 0.45 or up + 0.3 < u < can_away + 0.3:
        s.eyes = "joy"
    s.blush = 0.8 * gate(u, lifts + 0.8, can_away + 0.4, 0.5, 0.5)
    s.blink = s.at(stop + 1.3)


def _green_hand(s: Stage, c: _Care) -> tuple[_Pt, float]:
    """Her right hand, from job to job, and how much of it is hers."""
    u = s.u
    pour, stop, more = c.pour, c.stop, c.more
    can_away, pick = c.can_away, c.pick
    across = 5.0 * smoothstep((u - pour - 0.7) / (stop - pour - 0.7))
    if u < 2.6:
        place = _way(
            u,
            (0.1, 38.0, 150.0),
            (0.5, *HIDDEN),
            (0.7, *HIDDEN),
            (1.25, 54.0, 142.0),
            (1.95, 47.0, 170.0),
            (2.2, 47.0, 170.0),
            (2.6, 42.0, 148.0),
        )
        w = ramp(u, 0.1, 0.4)
    elif u < can_away + 1.05:
        place = _way(
            u,
            (2.55, 42.0, 148.0),
            (2.95, *HIDDEN),
            (3.05, *HIDDEN),
            (3.6, 40.0, 149.0),
            (pour - 0.1, 39.0, 149.0),
            (pour + 0.5, 25.0, 127.0),
            (stop, 25.0, 127.0),
            (stop + 0.6, 34.0, 146.0),
            (more - 0.6, 34.0, 146.0),
            (more - 0.1, 26.0, 130.0),
            (more + 0.2, 26.0, 130.0),
            (more + 0.9, 12.0, 149.0),
            (can_away - 0.4, 12.0, 149.0),
            (can_away + 0.08, 41.0, 126.0),
            (can_away + 0.32, 41.0, 126.0),
            (can_away + 0.7, *HIDDEN),
        )
        place = place[0] + across * gate(u, pour, stop + 0.3, 0.1, 0.4), place[1]
        w = 1.0
    else:
        place = _way(
            u,
            (can_away + 0.8, *HIDDEN),
            (pick, 47.0, 170.0),
            (pick + 0.2, 47.0, 170.0),
            (pick + 0.85, 55.0, 143.0),
            (pick + 1.0, 54.0, 144.0),
            (pick + 1.4, *HIDDEN),
        )
        w = 1.0 - ramp(u, pick + 1.45, 0.35)
    return place, w


def _put_garden(s: Stage, c: _Care, place: _Pt) -> None:
    p, u = s.pose, s.u
    pour, stop, lifts = c.pour, c.stop, c.lifts
    more, up, can_away, pick = c.more, c.up, c.can_away, c.pick
    # The can: heavy, so the shoulder comes down with it.
    tilt = 27.0 * gate(u, pour, stop + 0.3, 0.6, 0.35) + 19.0 * gate(
        u, more - 0.35, more + 0.35, 0.3, 0.3
    )
    level = -6.0 + tilt

    if 0.5 < u < pick + 1.55:
        s.prop = _plant_prop(
            u, pick, ramp(u, lifts, 1.15) + 0.08 * arc(u, lifts + 1.0, lifts + 1.5)
        )
    if 2.95 < u < can_away + 0.8:
        folded = 1.0 - ramp(u, 3.05, 0.5) + ramp(u, can_away + 0.32, 0.38)
        size = 1.0 - 0.45 * folded
        angle = level - 60.0 * folded
        x, y = _turned(20.0 * size, 1.0, angle)
        s.other = Prop(
            "play_can",
            size,
            angle,
            0.0,
            x - 12.0 * folded,
            y,
            1.0,
            layer="behind" if u < 3.45 or u > can_away + 0.31 else "hands",
        )

    rose = _turned(*ROSE, 21.0)
    tip = p.x + place[0] + rose[0], place[1] + p.y + rose[1]
    n = int((stop - pour - 0.75) / 0.115)
    rain = tuple(pour + 0.78 + 0.115 * i + 0.02 * math.sin(3.1 * i) for i in range(n))
    if pour < u < up:
        _drops(s, tip, (*rain, stop + 0.32, stop + 0.85, more + 0.08))


def _plant_prop(u: float, pick: float, well: float) -> Prop:
    """In her hand by the rim, or on the floor."""
    carried = 1.0 - ramp(u, 1.95, 0.2) + ramp(u, pick + 0.02, 0.15)
    out = gate(u, 0.6, pick + 1.45, 0.55, 0.4)
    x, y = _way(
        u,
        (0.7, -20.0, 14.0),
        (1.25, 14.0, 24.0),
        (pick + 1.0, 14.0, 24.0),
        (pick + 1.4, -20.0, 14.0),
    )
    layer = "behind" if u < 1.2 or u > pick + 0.9 else "hands"
    return Prop(
        "play_plant",
        0.55 + 0.45 * out,
        0.0,
        well,
        POT[0] + (x - POT[0]) * carried,
        POT[1] + (y - POT[1]) * carried,
        carried,
        ground=True,
        layer=layer,
    )
