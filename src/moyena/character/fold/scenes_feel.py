"""FOLD's scenes, feelings, ideas and tired moments. No Qt.

Written like ``performances``: see there and in ``stage``.
"""

from __future__ import annotations

import math

from moyena.character.fold.performances import seat
from moyena.character.fold.pose import HIP, Effect, Prop
from moyena.character.fold.stage import Stage, arc, gate, ramp
from moyena.character.pose import clamp01

_Pt = tuple[float, float]


def _bring(s: Stage, side: int, to: _Pt, w: float, by: _Pt | None = None) -> None:
    """One hand ``w`` of the way to a place, in a bow past ``by``: a hand that
    goes straight past its own shoulder makes the elbow spin."""
    p = s.pose
    x, y = (p.lx, p.ly) if side < 0 else (p.rx, p.ry)
    if by is None:
        x, y = x + (to[0] - x) * w, y + (to[1] - y) * w
    else:
        a, b, c = (1.0 - w) ** 2, 2.0 * w * (1.0 - w), w * w
        x, y = a * x + b * by[0] + c * to[0], a * y + b * by[1] + c * to[1]
    if side < 0:
        p.lx, p.ly = x, y
    else:
        p.rx, p.ry = x, y


def _leaning(place: _Pt, lean: float) -> _Pt:
    """Where a raised hand goes when the body under it leans by ``lean``."""
    a, dy = math.radians(lean), place[1] - HIP
    return (
        place[0] * math.cos(a) - dy * math.sin(a),
        HIP + place[0] * math.sin(a) + dy * math.cos(a),
    )


def _on_toes(s: Stage, w: float) -> None:
    """Both heels off the floor, the balls of the feet stay."""
    s.pose.lfa -= 14.0 * w
    s.pose.rfa += 14.0 * w
    s.pose.lfy += 2.4 * w
    s.pose.rfy += 2.4 * w
    s.pose.y -= 3.0 * w


def _shut(u: float, start: float, seconds: float) -> float:
    """One long blink: down quickly, open slowly."""
    return gate(u, start, start + seconds, 0.3 * seconds, 0.45 * seconds)


# -- 09 Oh! ----------------------------------------------------------------------------


def oh(s: Stage) -> None:
    """Something startles her from one side. She is off the floor before she
    knows it, stands frozen, and then the breath comes out again."""
    take, end, way = s.take, s.length, s.take.side
    near = 1 if way > 0.0 else -1  # the hand on the side it came from
    out = 1.22 + 0.16 * take.dice[0]  # when she breathes again
    s.blink = s.at(0.02)
    cringe = gate(s.u, 0.0, 0.2, 0.07, 0.1)
    s.pose.y += 4.0 * cringe
    s.pose.head_y += 3.0 * cringe
    s.jump_at(0.17, 9.0 * take.size)
    if not s.leaps:
        s.pose.y -= 2.0 * arc(s.u, 0.17, 0.5)
    shock = gate(s.u, 0.13, out + 0.5, 0.13, 0.5)
    s.pose.y -= 2.4 * shock
    s.pose.torso -= 6.5 * way * take.size * shock
    s.pose.x -= 4.0 * way * shock
    s.pose.head -= (5.0 * way - 3.0) * shock
    s.pose.look += 4.0 * way * gate(s.u, 0.06, out + 0.1, 0.04, 0.1)
    s.pose.head_yaw += 24.0 * way * gate(s.u, 0.1, out + 0.6, 0.14, 0.45)
    s.pose.yaw += 7.0 * way * shock
    s.pose.chest += 1.0 * shock
    # The near hand is up first, and comes down last: it goes to her heart.
    _bring(s, near, (68.0 * near, 95.0), gate(s.u, 0.13, out + 0.38, 0.17, 0.4))
    _bring(s, -near, (-66.0 * near, 105.0), gate(s.u, 0.18, out + 0.62, 0.17, 0.5))
    if s.u < out:
        s.eye_scale = 1.0 + 0.16 * ramp(s.u, 0.12, 0.05)
    heart = gate(s.u, out + 0.05, end + 0.05, 0.42, 0.45)
    _bring(s, near, (6.0 * near, 133.0), heart, (34.0 * near, 142.0))
    relief = gate(s.u, out, end + 0.05, 0.5, 0.4)
    s.pose.y += 3.4 * relief
    s.pose.head_y += 2.6 * relief
    s.pose.head += 5.0 * way * relief
    s.pose.chest -= 1.4 * arc(s.u, out, out + 1.1)
    if 0.1 <= s.u < out + 0.05:
        s.eyes, s.snap = "wow", s.u < 0.3
    elif s.u < out + 0.62:
        s.eyes = "closed"
    elif s.u < end - 0.08 and take.dice[1] > 0.35:  # it was nothing
        s.eyes = "joy"
        s.blush = 0.6 * ramp(s.u, out + 0.6, 0.4)
    # She keeps half an eye on that side, and her weight away from it.
    wary = gate(s.u, out + 0.75, end + 0.05, 0.3, 0.35)
    s.pose.look += 3.5 * way * wary
    s.pose.head_yaw += 15.0 * way * wary
    s.pose.x -= 3.0 * way * wary
    s.pose.torso -= 2.0 * way * wary
    mark = gate(s.u, 0.2, out + 0.15, 0.12, 0.2)
    if mark > 0.0:
        tilt = 9.0 * way + 5.0 * math.sin(26.0 * s.u) * math.exp(-5.0 * s.u)
        s.prop = Prop("bang", mark, tilt, 0.0, 70.0 * way, 50.0, ground=True, layer="over")


# -- 10 A little shy ---------------------------------------------------------------------


def little_shy(s: Stage) -> None:
    """She looks at the floor, holds her warm cheeks, and once dares to look
    up at you without lifting her head."""
    take, end, way = s.take, s.length, s.take.side
    go = end - 0.95  # the hands come off
    w = gate(s.u, 0.12, end + 0.1, 0.55, 0.6)
    dare = 1.75 + 0.2 * take.dice[0]
    back = dare + 0.62 + 0.25 * take.dice[1]
    away = gate(s.u, 0.0, end, 0.06, 0.2) * (1.0 - gate(s.u, dare, back, 0.07, 0.07))
    s.pose.look = 4.0 * way * away
    s.pose.look_y = 5.0 * away - 1.6 * gate(s.u, dare, back, 0.07, 0.07)
    s.pose.head += (11.0 * way * take.size + 3.0) * w
    s.pose.head_yaw += 23.0 * way * gate(s.u, 0.06, end + 0.1, 0.5, 0.6)
    s.pose.yaw += 8.0 * way * w
    s.pose.head_y += 6.0 * w - 1.4 * gate(s.u, dare + 0.05, back, 0.25, 0.2)
    s.pose.y += 3.0 * w
    s.pose.torso += 2.5 * way * w
    # The knee on the free side turns in and its toe comes up.
    s.pose.x += 3.0 * way * w
    toe = gate(s.u, 0.5, end + 0.05, 0.5, 0.4)
    fidget = arc(s.u, back + 0.15, back + 0.75) * (1.0 if take.dice[2] < 0.6 else 0.0)
    if way > 0.0:
        s.pose.lfx += 7.0 * toe
        s.pose.lfa += (9.0 + 7.0 * fidget) * toe
    else:
        s.pose.rfx -= 7.0 * toe
        s.pose.rfa -= (9.0 + 7.0 * fidget) * toe
    s.hands(None, (31.0, 109.0), gate(s.u, 0.22, go + 0.75, 0.55, 0.75))
    # Turned to the left, her cheek is further out; the hand must not hide the eye.
    cheek = (-32.0, 109.0) if way > 0.0 else (-43.0, 113.0)
    s.hands(cheek, None, gate(s.u, 0.4, go + 1.0, 0.55, 0.8))
    s.arms_front = 0.3 < s.u < end - 0.3
    s.blush = gate(s.u, 0.15, end + 0.4, 0.8, 0.5)
    if back + 0.45 < s.u < end - 0.05:
        s.eyes = "joy"
    s.blink = s.at(back)


# -- 11 Not so sure ----------------------------------------------------------------------


def not_so_sure(s: Stage) -> None:
    """She turns it over in her mind, begins to shrug, thinks again, and
    shrugs all the same. Or maybe it is the other way round?"""
    take, end, way = s.take, s.length, s.take.side
    k = (end - 0.6) / 3.5
    start, full, other = 0.72 * k, (1.25 + 0.25 * take.dice[1]) * k, 2.35 * k
    p = s.pose
    first = gate(s.u, 0.0, other, 0.05, 0.08)
    second = gate(s.u, other - 0.02, end - 0.1, 0.05, 0.1)
    p.look += (4.5 * first - 4.0 * second) * way
    p.look_y -= 3.0 * first + 2.0 * second
    turn = ramp(s.u, 0.1, 0.4) - 1.96 * ramp(s.u, other + 0.08, 0.5)
    turn *= 1.0 - ramp(s.u, end - 0.4, 0.5)
    p.head_yaw += 23.0 * way * turn
    p.head += 9.5 * way * take.size * turn
    p.torso += 2.0 * way * turn
    p.x += 3.0 * way * turn
    half = 0.38 * ramp(s.u, start, 0.26)
    shrug = half + (1.0 - half) * ramp(s.u, full, 0.32)
    drop = end - 0.8
    # Open hands, one up and one down, as if she weighed the one against the
    # other. The high one is where her tilted head leaves room for it, and
    # when she looks the other way they change over.
    first_hand = -1 if way > 0.0 else 1
    swap = ramp(s.u, other + 0.16, 0.55)
    height = 104.0 + 9.0 * take.dice[2]
    up_first = (65.0 * first_hand, height + (138.0 - height) * swap)
    up_last = (-60.0 * first_hand, 139.0 - (139.0 - height) * swap)
    lazy = 1.0 if take.dice[3] > 0.35 else 0.5 + 0.5 * swap  # one hand will do at first
    _bring(s, first_hand, up_first, shrug * (1.0 - ramp(s.u, drop + 0.3, 0.45)))
    _bring(s, -first_hand, up_last, lazy * shrug * (1.0 - ramp(s.u, drop, 0.42)))
    lifted = shrug * (1.0 - ramp(s.u, drop, 0.4))
    p.head_y += 4.0 * lifted  # the shoulders come up to her chin
    p.y += 1.5 * lifted
    p.chest += 0.8 * lifted
    sigh = arc(s.u, drop + 0.1, end + 0.3)
    p.y += 2.0 * sigh
    p.chest -= 1.2 * sigh
    if 0.16 < s.u < end - 0.12:
        s.eyes = "doubt"
    s.blink = s.at(other - 0.03)
    mark = gate(s.u, 0.3, drop + 0.1, 0.25, 0.3)
    if mark > 0.0:
        tilt = 10.0 + 5.0 * math.sin(2.6 * s.u)
        s.prop = Prop("ask", mark, tilt, 0.0, 72.0, 52.0, ground=True, layer="over")


# -- 12 Big heart ------------------------------------------------------------------------


def big_heart(s: Stage) -> None:
    """A paper heart grows in her hands, rather bigger than she thought. She
    looks at it, offers it to you, and then hugs it back into herself."""
    take, end = s.take, s.length
    p = s.pose
    grown = 0.62
    offer, back = 1.55 + 0.3 * take.dice[0], end - 1.25
    cup = gate(s.u, 0.12, end + 0.1, 0.42, 0.45)
    grow = ramp(s.u, grown, 0.5)
    give = gate(s.u, offer, back + 0.1, 0.4, 0.45)
    hug = gate(s.u, back, end + 0.05, 0.4, 0.4)
    gone = ramp(s.u, back + 0.35, 0.42)
    heavy = arc(s.u, grown + 0.12, grown + 0.75)
    apart = 9.0 + 7.0 * grow * (1.0 - gone) + 1.5 * give - 3.0 * hug
    y = 141.0 + 4.0 * heavy + 1.5 * give - 6.0 * hug
    s.hands((-apart, y + 1.0), None, cup)
    s.hands(None, (apart, y), gate(s.u, 0.2, end - 0.1, 0.42, 0.5))
    down = gate(s.u, 0.0, offer - 0.1, 0.06, 0.1)
    p.look += 1.0 * down
    p.look_y += 5.0 * down
    sees = gate(s.u, 0.08, offer + 0.2, 0.35, 0.35)
    tilt = -6.0 if take.side > 0.0 else 10.0
    p.head += 6.0 * sees * (1.0 - give) + tilt * take.size * give + 5.0 * hug
    p.head_y += 3.0 * sees + 3.0 * hug
    p.torso -= 2.5 * give
    p.y += 1.4 * heavy + 2.0 * give - 1.2 * hug
    p.x += 1.5 * take.side * give
    p.yaw += 7.0 * take.side * hug
    p.chest += 1.0 * hug
    beats = arc(s.u, offer + 0.4, offer + 0.7) + 0.8 * arc(s.u, offer + 1.15, offer + 1.45)
    p.y -= 1.0 * beats
    if offer - 0.05 < s.u < back + 0.1:
        s.eyes = "joy"
    elif back + 0.1 <= s.u < end - 0.4:
        s.eyes = "closed"
    elif end - 0.4 <= s.u < end - 0.05:
        s.eyes = "joy"
    s.blush = gate(s.u, offer - 0.3, end + 0.3, 0.6, 0.6)
    size = grow * (1.0 - gone)
    if size > 0.0:
        angle = -7.0 + 4.0 * heavy + 3.0 * give
        s.prop = Prop("big_heart", size, angle, beats + 1.8 * give, 0.0, -5.0)


# -- 16 Aha! -----------------------------------------------------------------------------


def aha(s: Stage) -> None:
    """Her eyes wander, close for a moment, everything stops. Then it is
    there, all at once, with a light."""
    take, end, way = s.take, s.length, s.take.side
    hand = 1 if way > 0.0 else -1
    p = s.pose
    lit = 1.12 + 0.18 * take.dice[0]
    down = end - 0.95
    drift = gate(s.u, 0.0, lit - 0.1, 0.3, 0.05)
    p.look -= 4.0 * way * drift
    p.look_y -= 3.4 * drift
    p.head_yaw -= 22.0 * way * gate(s.u, 0.12, lit + 0.1, 0.45, 0.2)
    p.head -= 4.0 * way * gate(s.u, 0.12, lit + 0.1, 0.45, 0.2)
    s.lids = ramp(s.u, lit - 0.52, 0.16) if s.u < lit else 0.0
    dip = gate(s.u, lit - 0.12, lit + 0.1, 0.12, 0.1)
    p.y += 3.0 * dip
    up = gate(s.u, lit + 0.02, down + 0.35, 0.18, 0.6)
    p.y -= 1.6 * up
    p.head_y -= 2.0 * up
    p.head -= 7.0 * way * take.size * up
    p.torso -= 3.0 * way * up
    p.chest += 1.0 * up
    _on_toes(s, gate(s.u, lit + 0.05, lit + 1.15, 0.2, 0.4))
    pump = arc(s.u, lit + 0.85, lit + 1.2)
    raised = gate(s.u, lit + 0.12, end + 0.05, 0.26, 0.85)
    _bring(s, hand, (68.0 * hand, 90.0 + 7.0 * pump), raised)
    _bring(s, -hand, (-41.0 * hand, 140.0), gate(s.u, lit + 0.2, down, 0.3, 0.6))
    # While the hand is still coming down she is already planning.
    plan = gate(s.u, down - 0.05, end + 0.05, 0.06, 0.2)
    p.look += 4.5 * way * plan
    p.look_y += 1.5 * plan
    p.head_yaw += 23.0 * way * gate(s.u, down + 0.05, end + 0.1, 0.4, 0.4)
    going = gate(s.u, down + 0.1, end + 0.1, 0.45, 0.4)  # half on her way already
    p.x += 4.0 * way * going
    p.torso += 3.0 * way * going
    if lit <= s.u < down - 0.15:
        s.eyes, s.snap = "star", s.u < lit + 0.2
        s.eye_scale = 1.0 + 0.14 * math.exp(-5.0 * (s.u - lit))
    light = gate(s.u, lit + 0.1, down + 0.35, 0.14, 0.35)
    if light > 0.0:
        s.prop = Prop("bulb", light, 14.0 * way, 0.0, 71.0 * way, 48.0, ground=True, layer="over")
        shine = gate(s.u, lit + 0.22, down + 0.1, 0.1, 0.3) * (0.8 + 0.2 * math.cos(9.0 * s.u))
        s.rays(79.0 * way, 38.0, 6.0 if way > 0.0 else -62.0, 0.9 * shine)


# -- 18 One more idea --------------------------------------------------------------------

_CHIN: _Pt = (10.0, 111.0)
_BELOW: _Pt = (8.0, 149.0)  # she brings the hand up from under her chin


def one_more_idea(s: Stage) -> None:
    """Hand to her chin, eyes to one corner, then to the other. She has it,
    lowers the hand, stops: wait. And goes back to think it to the end."""
    take, end, way = s.take, s.length, s.take.side
    p = s.pose
    leave = end - 1.05
    wait = leave - 1.35  # the hand begins to go, and does not
    switch = 1.0 + 0.5 * (wait - 1.0)
    p.x -= 4.0 * way * gate(s.u, 0.15, end + 0.1, 0.5, 0.5)
    p.torso += 2.5 * way * gate(s.u, 0.15, end + 0.1, 0.5, 0.5)
    one = gate(s.u, 0.0, switch, 0.05, 0.07)
    two = gate(s.u, switch, wait, 0.07, 0.1)
    again = gate(s.u, wait + 0.36, leave - 0.1, 0.05, 0.1)
    p.look += 4.5 * way * (one + again) - 4.0 * way * two
    p.look_y -= 3.2 * (one + again) + 2.4 * two
    turn = gate(s.u, 0.12, switch + 0.4, 0.4, 0.45) - 0.96 * gate(
        s.u, switch + 0.08, wait + 0.3, 0.45, 0.4
    )
    turn += 0.8 * gate(s.u, wait + 0.42, end + 0.05, 0.3, 0.5)
    p.head_yaw += 23.0 * way * turn
    p.head += 6.0 * way * take.size * turn
    slip = gate(s.u, wait, wait + 0.95, 0.4, 0.5)
    chin = gate(s.u, 0.22, end - 0.1, 0.76, 0.95) * (1.0 - 0.42 * slip)
    taps = arc(s.u, switch - 0.62, switch - 0.34) + 0.7 * arc(s.u, switch - 0.26, switch + 0.02)
    _bring(s, 1, (_CHIN[0], _CHIN[1] + 4.0 * taps), chin, _BELOW)
    _bring(s, -1, (8.0, 148.0), gate(s.u, 0.42, end + 0.1, 0.6, 0.6))
    nod = arc(s.u, leave - 0.25, leave + 0.15)
    p.head_y += 1.6 * chin + 3.6 * nod
    p.y += 1.0 * nod
    s.eyes = "doubt" if 0.2 < s.u < wait - 0.02 or wait + 0.38 < s.u < leave - 0.15 else "open"
    if wait + 0.05 < s.u < wait + 0.36:
        s.eye_scale = 1.1
    if leave + 0.1 < s.u < end - 0.05:
        s.eyes = "joy"
    dots = gate(s.u, 0.95, wait + 0.15, 0.7, 0.3)
    dots = max(dots, gate(s.u, wait + 0.6, leave + 0.2, 0.4, 0.3))
    if dots > 0.0:
        s.prop = Prop("thought", dots, 0.0, s.u, 65.0, 57.0, ground=True, layer="over")


# -- 27 Stretch with me ------------------------------------------------------------------


def stretch(s: Stage) -> None:
    """A slow breath in, both arms up as far as they go, over to one side and
    to the other, and then all of it let go. Your turn."""
    take, end, way = s.take, s.length, s.take.side
    k = (end - 1.0) / 8.5
    p = s.pose
    rise, high, let = 0.95 * k, 2.55 * k, (5.4 + 0.6 * take.dice[1]) * k
    # 1: the hands find each other low down.
    meet = gate(s.u, 0.2, rise + 0.7, 0.6, 0.6)
    s.hands((-9.0, 157.0), (9.0, 156.0), meet)
    p.look_y += 2.5 * gate(s.u, 0.0, rise, 0.1, 0.2)
    p.head_y += 2.5 * gate(s.u, 0.1, rise + 0.3, 0.5, 0.5)
    p.y += 2.0 * gate(s.u, 0.2, rise + 0.3, 0.5, 0.5)
    # 2: up, one ahead of the other, and over to both sides.
    top = gate(s.u, rise + 0.3, let + 0.12, 1.3 * k, 0.2)
    over = 13.0 * way * gate(s.u, high + 0.85 * k, high + 2.05 * k, 0.6 * k, 0.6 * k)
    over -= 11.0 * way * gate(s.u, high + 1.75 * k, let + 0.1, 0.65 * k, 0.4)
    over *= take.size
    lead = 1 if way > 0.0 else -1
    for side in (-1, 1):
        late = 0.0 if side == lead else 0.2
        w = ramp(s.u, rise + late, 1.45 * k) * (1.0 - ramp(s.u, let + 0.6 * late, 0.42))
        # A wide V: both mittens clear of her head, the first one further out.
        wide = (side * 69.0, 82.0) if side == lead else (side * 65.0, 90.0)
        place = _leaning(wide, over)
        _bring(s, side, place, w, (side * 66.0, 128.0))
    p.torso += over
    p.head += 0.5 * over - 3.0 * way * top
    p.x -= 0.45 * over
    p.yaw += 0.9 * over
    p.head_x += 0.35 * over  # away from the arm that is up
    p.chest += 1.3 * gate(s.u, 0.2, let, 2.2 * k, 0.4)
    p.y -= 2.2 * top
    p.head_y += 4.0 * top  # between her shoulders
    _on_toes(s, gate(s.u, high - 0.35, high + 0.9 * k, 0.4, 0.4))
    if take.dice[0] < 0.35:  # so tall that she nearly loses her balance
        wobble = arc(s.u, high + 0.2 * k, high + 1.0 * k) * math.sin(9.0 * (s.u - high))
        p.x += 4.0 * wobble
        p.torso -= 4.0 * wobble
    strain = gate(s.u, high - 0.2, let, 0.3, 0.15)
    s.quiver_y = 0.4 * strain * math.sin(s.u * 47.0)
    s.quiver_head = 0.35 * strain * math.sin(s.u * 39.0)
    if high - 0.25 < s.u < let + 0.1:
        s.eyes = "effort"
    _let_go(s, let)


def _let_go(s: Stage, let: float) -> None:
    """The end of the stretch, and an open hand: your turn."""
    p, end, way = s.pose, s.length, s.take.side
    # 3: and let go: the arms fall, the knees give, a long breath out.
    p.y += 6.0 * arc(s.u, let + 0.1, let + 0.8)
    out = gate(s.u, let + 0.1, let + 1.9, 0.5, 0.8)
    p.y += 1.5 * out
    p.head_y += 4.0 * out
    p.head += 4.0 * way * out
    p.chest -= 1.3 * out
    # 4: one shoulder, for good measure.
    roll = arc(s.u, let + 1.25, let + 2.0)
    circle = arc(s.u, let + 1.45, let + 2.2)
    if way > 0.0:
        p.ry -= 13.0 * roll
        p.rx += 5.0 * circle
    else:
        p.ly -= 13.0 * roll
        p.lx -= 5.0 * circle
    p.torso -= 5.0 * way * roll
    if let + 0.1 <= s.u < let + 1.0:
        s.eyes = "closed"
    you = gate(s.u, let + 2.0, end + 0.1, 0.4, 0.45)
    if let + 2.05 < s.u < end - 0.05:
        s.eyes = "joy"
    p.head -= 7.0 * way * you
    s.blush = 0.7 * you
    side = 1 if way > 0.0 else -1
    _bring(s, side, (58.0 * side, 131.0), you)


# -- 34 Big yawn -------------------------------------------------------------------------


def big_yawn(s: Stage) -> None:
    """She has to sit down for this one. It takes its time coming, and none
    at all to let go of her."""
    take, end, way = s.take, s.length, s.take.side
    up_at = end - 0.85
    k = (end - 1.6) / 5.9
    p = s.pose
    start = 0.8
    peak = start + 2.6 * k
    fall = peak + 0.35 + 0.3 * take.dice[1]
    seat(s, up_at)
    s.hands((-25.0, 168.0), (24.0, 169.0), gate(s.u, 0.7, up_at - 0.05, 0.45, 0.35))
    fill = ramp(s.u, start, peak - start) * (1.0 - ramp(s.u, fall, 0.75))
    drop = gate(s.u, fall + 0.1, end, 0.8, 0.8)
    s.lids = 0.62 * ramp(s.u, 0.0, 0.5)
    s.lids = clamp01(s.lids) if s.u < start + 0.8 else 0.0
    p.head_y += 2.0 * gate(s.u, 0.1, start + 0.5, 0.5, 0.6)
    p.chest += 1.8 * fill
    p.y -= 4.0 * fill
    p.head_y -= 4.0 * fill
    p.head -= 12.0 * take.size * fill
    p.torso -= 4.0 * fill
    p.head_yaw -= 7.0 * fill
    # The hand remembers its manners rather late, the other arm just goes.
    cover = gate(s.u, start + 0.8 * k, fall + 1.15, 0.8, 0.8)
    _bring(s, 1, (-6.0, 102.0), cover, (5.0, 143.0))
    s.arms_front = start + 0.85 * k < s.u < fall + 1.1
    # Now and then the other arm stays where it is, half asleep on her knee.
    loose = 1.0 if take.dice[5] > 0.25 else 0.0
    _bring(
        s,
        -1,
        (-68.0, 96.0 + 14.0 * take.dice[2]),
        loose * gate(s.u, start + 1.2 * k, fall + 0.8, 1.1 * k, 0.6),
    )
    strain = gate(s.u, peak - 0.35, fall + 0.1, 0.3, 0.12)
    s.quiver_y = 0.4 * strain * math.sin(s.u * 51.0)
    s.quiver_head = 0.5 * strain * math.sin(s.u * 43.0)
    p.y += 4.5 * drop
    p.head_y += 5.0 * drop
    p.head += (9.0 if way > 0.0 else -6.0) * drop  # it hangs to one side
    p.torso += 3.0 * way * drop
    p.chest -= 1.4 * gate(s.u, fall, fall + 1.8, 0.6, 0.9)
    p.ly += 2.0 * drop
    p.ry += 2.0 * drop
    if start + 0.8 <= s.u < peak - 0.3:
        s.eyes = "tired"
    elif peak - 0.3 <= s.u < fall + 0.12:
        s.eyes = "effort"
    elif fall + 0.12 <= s.u < fall + 1.0:
        s.eyes = "closed"
    elif s.u >= fall + 1.0:
        # Two slow blinks, and a small shake to be rid of it.
        heavy = 0.5 * (1.0 - ramp(s.u, end - 0.35, 0.35))
        one = _shut(s.u, fall + 1.3, 0.55)
        two = _shut(s.u, fall + 2.05, 0.42)
        s.lids = max(heavy, one, two)
    if take.dice[0] > 0.3:
        shake = gate(s.u, fall + 1.55, fall + 2.4, 0.15, 0.4)
        p.head_yaw -= shake * (9.0 + 10.0 * way * math.sin(11.0 * (s.u - fall - 1.55)))


# -- 35 Nodding off ----------------------------------------------------------------------


def nodding_off(s: Stage) -> None:
    """She is not asleep. She was only looking at the floor. The third time
    she no longer says so."""
    take, end, way = s.take, s.length, s.take.side
    p = s.pose
    up_at = end - 0.8
    wake = end - 2.6
    # A longer scene is above all a longer sleep.
    k = 0.75 + 0.032 * (end - 15.0)
    seated = seat(s, up_at)
    s.hands((-25.0, 168.0), (24.0, 169.0), gate(s.u, 0.85, up_at - 0.05, 0.45, 0.35))

    def at(t: float) -> float:
        return 1.2 + t * k

    first, caught = at(2.6), at(4.9)
    second, again = at(6.9), at(9.6)
    third = at(10.7)
    # Lids first: every blink is longer than the one before.
    lids = 0.35 * gate(s.u, at(0.0), caught, 1.5, 0.05)
    for t, long in ((0.3, 0.3), (1.1, 0.6), (2.2, 1.0)):
        lids = max(lids, _shut(s.u, at(t), long))
    lids = max(lids, gate(s.u, first + 0.5, caught, 1.0, 0.04))
    lids = max(lids, 0.97 * gate(s.u, second - 0.5, again + 0.1, 1.4, 0.4))
    lids = max(lids, 0.6 * gate(s.u, again, third + 0.4, 0.4, 0.4), ramp(s.u, third - 0.2, 0.7))
    _caught_out(s, first, caught, second)
    # Slower and deeper, over to one side, and caught without much conviction.
    deep = ramp(s.u, second, 2.4 * k) * (1.0 - 0.7 * ramp(s.u, again, 0.7))
    deep += (1.0 - deep) * ramp(s.u, third, 1.5 * k)
    deep *= 1.0 - ramp(s.u, wake + 0.1, 1.0)
    last = ramp(s.u, third, 1.5 * k) * (1.0 - ramp(s.u, wake + 0.1, 1.0))
    p.head_y += 10.0 * deep + 4.0 * last
    p.head -= (12.0 * deep + 4.0 * last) * way * take.size
    p.torso -= 4.0 * way * deep
    gone = gate(s.u, third + 0.6, wake + 0.6, 1.2, 0.8)
    p.y += 4.0 * gone
    # One hand slides off its knee.
    slid = gate(s.u, third + 1.2 * k, wake + 0.9, 0.5, 0.5)
    s.hands((-34.0, 173.0) if way > 0.0 else None, None if way > 0.0 else (33.0, 174.0), slid)
    breath = math.sin(math.tau * (s.u - third) / 3.6)
    p.head_y += 0.9 * breath * gone
    p.chest += 0.8 * breath * gone
    # The closed eyes come from under lids that are shut already.
    s.lids = clamp01(lids) * (1.0 - ramp(s.u, third + 0.75, 0.4))
    if third + 0.55 <= s.u < wake:
        s.eyes = "closed"
    elif s.u >= wake:
        s.lids = 0.6 * ramp(s.u, wake, 0.15) - 0.6 * ramp(s.u, wake + 0.7, 0.7)
        s.lids = max(s.lids, _shut(s.u, wake + 0.35, 0.35), _shut(s.u, wake + 0.95, 0.25))
        p.look += 3.5 * way * gate(s.u, wake + 0.9, up_at, 0.05, 0.05)
    letters = gate(s.u, third + 1.0 * k, wake, 0.5, 0.4) * seated
    if letters > 0.0:
        _letters(s, s.u - third - 1.0 * k, letters, way)


def _caught_out(s: Stage, first: float, caught: float, second: float) -> None:
    """The first time: the head goes at ``first``, and is caught at ``caught``."""
    p, way = s.pose, s.take.side
    # The head sinks, slips, and is caught with a start.
    nod = 6.0 * ramp(s.u, first, 0.7 * (caught - first)) + 4.5 * ramp(s.u, caught - 0.42, 0.34)
    nod *= 1.0 - ramp(s.u, caught, 0.12)
    p.head_y += nod
    p.head += 0.8 * way * nod
    p.torso += 0.25 * way * nod
    awake = gate(s.u, caught, second, 0.12, 0.9)
    p.y -= 2.5 * awake
    p.head_y -= 2.0 * awake
    s.quiver_y = -1.5 * arc(s.u, caught, caught + 0.22)
    if caught <= s.u < caught + 0.62:
        s.eyes, s.snap, s.eye_scale = "wow", s.u < caught + 0.1, 1.12
    # Did anybody see? No? Then she was awake all the time.
    left = gate(s.u, caught + 0.55, caught + 1.0, 0.05, 0.05)
    right = gate(s.u, caught + 1.0, caught + 1.5, 0.05, 0.05)
    p.look += 5.0 * way * (left - right)
    p.head_yaw += 20.0 * way * gate(s.u, caught + 0.6, caught + 1.15, 0.2, 0.25)
    p.head_yaw -= 23.0 * way * gate(s.u, caught + 1.05, caught + 1.75, 0.25, 0.35)


def _letters(s: Stage, since: float, amount: float, way: float) -> None:
    """One z after another, up from the high side of her head."""
    for j in range(2):
        u = since / 3.4 - 0.5 * j
        if u > 0.0:
            u %= 1.0
            x = way * (56.0 + 14.0 * u + 2.0 * math.sin(5.0 * u + j))
            size = amount * math.sin(math.pi * u)
            s.effects.append(Effect("zz", x, 92.0 - 46.0 * u, 9.0 * math.sin(4.0 * u), size, u))
