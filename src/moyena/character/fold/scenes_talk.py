"""FOLD's scenes, getting your attention and little reminders. No Qt.

Written like ``performances``: see there and in ``stage``. Each scene is written
for one length and stretched a little to the one it is given (``_scaled``).
"""

from __future__ import annotations

import math

from moyena.character.fold.pose import Prop
from moyena.character.fold.stage import Stage, arc, gate, pulse, ramp

SLIP = 0.67  # a die above this: the small human slip of about one take in three


def _moment(s: Stage, written: float, seconds: float) -> float:
    x = seconds / s.length
    if not 0.0 < x < 1.0:
        return x * written
    # A quick take hurries at both ends and lingers in the middle, a slow one
    # the other way round: the beats never fall quite the same.
    bend = 1.3 * (s.take.tempo - 1.0)
    return written * (x + bend * math.sin(math.tau * x) / math.tau)


def _scaled(s: Stage, written: float) -> float:
    """The moment of a scene written ``written`` seconds long."""
    return _moment(s, written, s.u)


def _tilt(s: Stage, u: float, start: float, end: float, most: float = 4.0) -> None:
    """How she holds her head this time."""
    s.pose.head += 2.0 * most * (s.take.dice[4] - 0.5) * gate(u, start, end, 0.5, 0.6)


def _gaze(s: Stage, x: float, y: float, w: float = 1.0) -> None:
    """Eyes on a place, ``w`` of the way from where they wander by themselves."""
    s.pose.look += (x - s.pose.look) * w
    s.pose.look_y += (y - s.pose.look_y) * w


def _passes(s: Stage, written: float, moment: float) -> bool:
    """``Stage.at`` for a moment of the scene as written."""
    return _moment(s, written, s.before) < moment <= _moment(s, written, s.u)


# -- 03 Double take --------------------------------------------------------------------


def double_take(s: Stage) -> None:
    """Something over there. Nothing special. Half a second later it reaches
    her what it was."""
    take, u = s.take, _scaled(s, 3.0)
    _tilt(s, u, 1.1, 2.6)
    side, size = take.side, take.size
    p = s.pose
    glance = gate(u, 0.05, 0.42, 0.05, 0.05)
    _gaze(s, 5.0 * side * glance, 0.3 * glance, gate(u, 0.0, 2.95, 0.05, 0.2))
    p.head += 2.5 * side * gate(u, 0.12, 0.55, 0.15, 0.2)
    if _passes(s, 3.0, 0.4):
        s.blink = True

    # The lids shut, the head ducks away from it: the spring is wound up.
    wind = gate(u, 0.86, 1.1, 0.12, 0.05)
    s.lids = gate(u, 0.88, 1.06, 0.07, 0.03)
    p.head_y += 5.0 * wind
    p.head -= 5.0 * side * wind
    p.head_yaw -= 16.0 * side * wind
    p.y += 3.0 * wind

    what = gate(u, 1.06, 2.6, 0.06, 0.5)
    nearer = gate(u, 1.8, 2.95, 0.35, 0.4)
    p.head_yaw += 27.0 * side * what
    # Cocked right over: it does not get into her head.
    p.head += (5.0 + 17.0 * side * size) * what
    p.yaw += 12.0 * side * gate(u, 1.1, 2.7, 0.12, 0.45)
    p.y -= 4.0 * size * gate(u, 1.06, 1.75, 0.07, 0.3)
    p.x -= 5.0 * side * gate(u, 1.06, 1.85, 0.1, 0.3)
    p.torso -= 4.5 * side * gate(u, 1.06, 1.85, 0.1, 0.35)
    p.x += 4.0 * side * nearer
    p.torso += 4.0 * side * nearer
    p.head_y += 1.5 * nearer
    if u > 1.1:
        _gaze(s, 4.0 * side, 0.0, gate(u, 1.06, 2.9, 0.06, 0.08))
    # The hands fly up a little after the head, the one below its low corner
    # wide of it, and come down one by one.
    low, high = (61.0, 133.0), (53.0, 121.0)
    left, right = (low, high) if side < 0 else (high, low)
    late = 0.35 if side > 0 else 0.0
    s.hands((-left[0], left[1]), None, gate(u, 1.13, 2.4 + late, 0.12, 0.45))
    s.hands(None, right, gate(u, 1.18, 2.75 - late, 0.12, 0.45))
    if 1.07 < u < 1.85:
        s.eyes, s.snap = "wow", u < 1.2
        s.eye_scale = 1.0 + 0.1 * gate(u, 1.07, 1.5, 0.05, 0.3)
    if _passes(s, 3.0, 1.86) or _passes(s, 3.0, 2.82):
        s.blink = True
    if take.dice[0] > SLIP:  # it is still there, is it?
        again = gate(u, 2.5, 2.9, 0.08, 0.1)
        p.look += 3.0 * side * again
        p.head_yaw += 18.0 * side * again
    ticks = gate(u, 1.12, 1.95, 0.07, 0.3)
    s.rays(74.0 * side, 48.0, -20.0 if side > 0 else -92.0, ticks)


# -- 04 Shy peek -----------------------------------------------------------------------

DOOR = 14.0  # where the free edge of the paper screen stands


def _hiding(u: float) -> float:
    """Where her body is along the scene: behind the screen, out, back, out
    further, back, home."""
    x = -40.5 * ramp(u, 0.25, 0.5)
    x += 32.0 * gate(u, 1.2, 2.56, 0.36, 0.16)
    x += 4.0 * gate(u, 2.4, 3.0, 0.16, 0.3)  # she stops herself: no overshoot past the screen
    x += 41.0 * gate(u, 3.02, 4.42, 0.55, 0.26)
    return x + 40.5 * ramp(u, 4.42, 0.42)


def shy_peek(s: Stage) -> None:
    """A paper screen, and she is behind it. Fingers first, then one eye. Seen!
    The second time she is braver."""
    take, u = s.take, _scaled(s, 5.1)
    _tilt(s, u, 3.0, 4.4)
    p = s.pose
    screen = gate(u, 0.02, 4.95, 0.46, 0.5)
    first = gate(u, 1.22, 2.54, 0.36, 0.15)
    second = gate(u, 3.04, 4.4, 0.55, 0.26)
    if take.dice[0] > SLIP:  # half-way out she hesitates
        second *= 1.0 - 0.35 * arc(u, 3.25, 3.62)
    p.x += _hiding(u)
    p.y += 3.0 * gate(u, 0.4, 4.5, 0.3, 0.3) - 2.0 * second
    p.torso += 11.0 * first + 13.0 * second
    p.head_x += 20.0 * first + 11.0 * second
    p.head += 9.0 * first + 8.0 * second + 3.0 * take.size * second
    p.head += 5.0 * gate(u, 0.4, 4.5, 0.3, 0.3) - 5.0 * (first + second)

    # Behind the screen the feet stand wide, so that she can lean out over one.
    p.lfx -= 31.0 * gate(u, 0.42, 4.88, 0.26, 0.26)
    p.rfx -= 34.0 * gate(u, 0.24, 4.72, 0.26, 0.26)
    p.rfx += 26.0 * gate(u, 3.12, 4.36, 0.3, 0.24)
    p.lfy += 5.0 * (arc(u, 0.42, 0.68) + arc(u, 4.62, 4.88))
    p.rfy += 5.0 * (arc(u, 0.24, 0.5) + arc(u, 4.46, 4.72) + 0.6 * arc(u, 3.12, 3.42))

    # The hands hold the edge wherever the body is. The body's spring is later
    # than theirs, by this much.
    edge = DOOR + 2.0 - _hiding(u - 0.09)
    hold = gate(u, 0.82, 4.62, 0.26, 0.24)
    s.hands((-25.0, 151.0), None, gate(u, 0.4, 4.7, 0.35, 0.3))  # elbows in, back there
    s.hands(None, (edge, 153.0), hold)
    s.hands((edge, 127.0), None, gate(u, 3.36, 4.42, 0.3, 0.24))

    # Eyes: anywhere but at you, then at you, and gone.
    seen = ramp(u, 2.0, 0.05) * (1.0 - ramp(u, 2.6, 0.05)) + ramp(u, 3.5, 0.05)
    _gaze(s, 4.0 * (1.0 - seen), -0.5 + 1.5 * seen, gate(u, 0.9, 4.9, 0.1, 0.2))
    s.eye_scale = 1.0 + 0.12 * gate(u, 2.02, 2.6, 0.08, 0.1)
    if _passes(s, 5.1, 1.72) or _passes(s, 5.1, 3.52):
        s.blink = True
    if 3.72 < u < 4.95:
        s.eyes = "joy"
    s.blush = gate(u, 2.05, 5.1, 0.25, 0.5)
    if screen > 0.01:
        s.prop = Prop("paper_screen", screen, turn=hold, x=DOOR, y=206.0, ground=True, layer="over")


# -- 05 Yes, yes -----------------------------------------------------------------------


def yes_yes(s: Stage) -> None:
    """A real nod, a second smaller one, and a late little one to herself."""
    take, u = s.take, _scaled(s, 2.7)
    _tilt(s, u, 0.4, 2.6)
    size, p = take.size, s.pose
    _gaze(s, 0.0, 0.0, gate(u, 0.0, 2.5, 0.05, 0.3))
    if _passes(s, 2.7, 0.08):
        s.blink = True
    one = gate(u, 0.42, 0.86, 0.17, 0.25)
    two = gate(u, 0.92, 1.28, 0.15, 0.2)
    late = gate(u, 1.62, 2.0, 0.17, 0.2)
    lift = arc(u, 0.24, 0.46)
    nod = one + 0.62 * two + 0.34 * late
    p.head_y += 9.0 * size * nod - 3.0 * lift
    p.look_y += 3.2 * nod - 1.2 * lift
    # Never quite straight: each nod falls a little to another side.
    p.head += 5.0 * one - 1.5 * two + 3.0 * late - 2.0 * lift
    p.y += 3.0 * one + 0.8 * two - 1.2 * lift
    p.torso += 2.0 * one + 1.0 * two
    warm = gate(u, 0.95, 2.65, 0.4, 0.5)
    p.head += 3.5 * take.side * warm
    p.x += 2.0 * take.side * warm
    p.torso += 1.2 * take.side * warm
    # One hand opens with the word, palm up: of course.
    open_hand = gate(u, 0.5, 2.2, 0.38, 0.6)
    s.hands((-49.0, 138.0 + 2.5 * one + 2.0 * two), None, open_hand)
    s.hands(None, (35.0, 151.0), warm)
    if 1.05 < u < 2.55:
        s.eyes = "joy"
    s.rays(63.0, 58.0, 8.0, 0.9 * gate(u, 1.0, 1.7, 0.1, 0.3))
    if take.dice[1] > SLIP:  # one more, already on her way out of it
        p.head_y += 3.0 * arc(u, 2.2, 2.5)


# -- 06 Nope ---------------------------------------------------------------------------


def nope(s: Stage) -> None:
    """Arms folded, eyes shut, and a slow shake of the head. One eye opens to
    see whether you got it."""
    take, u = s.take, _scaled(s, 3.1)
    _tilt(s, u, 0.4, 2.8)
    size, side, p = take.size, take.side, s.pose
    _gaze(s, 0.0, 3.0 * gate(u, 0.0, 0.3, 0.05, 0.1), gate(u, 0.0, 2.8, 0.05, 0.3))
    breath = arc(u, 0.08, 0.62)
    p.chest += 1.2 * breath
    p.y -= 3.0 * breath
    p.head_y -= 1.5 * breath
    hip = gate(u, 0.45, 3.1, 0.4, 0.4)
    p.x += 4.5 * side * hip
    p.torso -= 3.5 * side * hip
    p.y += 1.5 * hip
    # An X across her chest: the left arm first, its mitten tucked in under the other.
    s.hands((18.0, 130.0), None, gate(u, 0.2, 3.02, 0.42, 0.42))
    s.hands(None, (-19.0, 137.0), gate(u, 0.34, 2.8, 0.42, 0.45))
    tucked = gate(u, 0.66, 2.5, 0.14, 0.14)
    if tucked > 0.01:
        s.prop = Prop("folded_arm", tucked, p.torso, layer="over")
    # From side to side, each swing smaller and slower than the last.
    swings = ((0.84, 0.30, 1.0), (1.14, 0.34, -0.92), (1.48, 0.38, 0.72), (1.86, 0.42, -0.4))
    shake = sum(way * arc(u, at, at + long) for at, long, way in swings)
    p.head_yaw += 42.0 * size * side * shake
    p.head += 2.5 * side * shake + 4.0 * hip
    p.torso -= 1.6 * side * shake
    p.head_y -= 1.5 * hip
    # Two flat lines, no smile in them; then one opens: got it?
    s.lids = gate(u, 0.28, 2.14, 0.1, 0.08)
    if 0.6 < u < 2.7:
        s.eyes = "wink"
    check = gate(u, 2.04, 2.95, 0.15, 0.3)
    p.head += 5.0 * check
    p.look += 1.5 * check
    if take.dice[2] > SLIP:  # and once more, for good measure
        p.head_yaw -= 14.0 * side * arc(u, 2.55, 2.92)


# -- 25 Time check ---------------------------------------------------------------------


def _watch(s: Stage, u: float, facing: float, near: float) -> None:
    """The pocket watch on its short chain: out of her back pocket at the
    right, under her hand, and back again."""
    if not 0.3 < u < 6.45:
        return
    held = gate(u, 0.42, 6.3, 0.3, 0.32)
    layer = "hands" if 0.86 < u < 5.86 else "behind"
    # It hangs from the hand and swings when that stops.
    swing = 13.0 * math.exp(-max(u - 1.0, 0.0) * 2.2) * math.sin(max(u - 1.0, 0.0) * 8.0)
    swing += 9.0 * math.exp(-max(u - 4.4, 0.0) * 2.4) * math.sin(max(u - 4.4, 0.0) * 8.0)
    x, y, size = 6.0 * (1.0 - held), 132.0 * (1.0 - held), 0.8 + 0.2 * held + 0.22 * near
    s.prop = Prop("watch", size, swing, facing, x, y, held, 1, layer=layer)
    s.other = Prop(
        "watch_hands", size, swing, facing + math.floor(u * 2.0), x, y, held, 1, layer=layer
    )


def _fetch_and_carry(s: Stage, u: float, show: float) -> None:
    """The hands: to the pocket, up under her eyes, out to you, and home."""
    s.hands(None, (31.0, 149.0), gate(u, 0.14, 0.8, 0.28, 0.3))
    s.hands(None, (50.0, 141.0), gate(u, 0.6, 1.3, 0.25, 0.4))
    s.hands(None, (53.0, 131.0), gate(u, 0.95, 5.5, 0.42, 0.5))
    s.hands(None, (60.0, 118.0), show)
    s.hands(None, (50.0, 142.0), gate(u, 5.1, 6.1, 0.45, 0.35))
    s.hands(None, (31.0, 149.0), gate(u, 5.8, 6.85, 0.35, 0.45))
    if u > 0.3:
        s.hands((-31.0, 151.0), None, gate(u, 0.4, 6.4, 0.5, 0.6))


def time_check(s: Stage) -> None:
    """She promised to be back. The watch comes out, she reads it, does not
    quite believe it, reads it again and shows it to you."""
    take, u = s.take, _scaled(s, 7.5)
    _tilt(s, u, 0.9, 6.9)
    p = s.pose
    fetch = gate(u, 0.12, 1.0, 0.3, 0.35)
    read = gate(u, 0.95, 2.35, 0.4, 0.35)
    again = gate(u, 2.95, 3.72, 0.22, 0.3)
    show = gate(u, 4.05, 5.6, 0.45, 0.5)
    away = gate(u, 5.45, 6.6, 0.35, 0.45)

    _fetch_and_carry(s, u, show)

    # Eyes first, the head comes down to the watch after them.
    jumps = 1.6 * (ramp(u, 1.55, 0.04) - 2.0 * ramp(u, 1.92, 0.04) + ramp(u, 2.2, 0.04))
    jumps += 1.6 * (ramp(u, 3.2, 0.04) - ramp(u, 3.5, 0.04))
    down = max(gate(u, 0.8, 2.36, 0.06, 0.06), gate(u, 2.9, 3.62, 0.06, 0.06))
    _gaze(s, 0.0, 0.0, gate(u, 0.0, 6.9, 0.05, 0.4))
    _gaze(s, 5.0, 4.5, max(gate(u, 0.0, 0.8, 0.05, 0.05), gate(u, 5.4, 6.2, 0.06, 0.1)))
    _gaze(s, 5.0 + jumps, 5.0, down)
    p.head += 6.0 * fetch + 11.0 * read + 9.0 * again + 5.0 * away
    p.head_y += 2.0 * fetch + 6.0 * read + 5.0 * again + 1.5 * away
    p.head_yaw += 23.0 * max(read, again)
    p.torso += 2.0 * fetch + 2.5 * read + 2.0 * again
    # Really? She leans back and thinks; nothing moves.
    doubt = gate(u, 2.35, 3.0, 0.25, 0.2)
    p.torso -= 3.0 * doubt
    p.head -= 3.0 * doubt
    p.head_y -= 1.5 * doubt
    if 2.38 < u < 2.96:
        s.eyes = "doubt"
    # To you: here, look.
    p.head -= 4.0 * show
    p.torso -= 2.5 * show
    p.x -= 2.0 * show
    p.yaw += 8.0 * gate(u, 0.2, 3.8, 0.4, 0.4)
    if 4.35 < u < 5.0:
        p.head_y += 2.5 * arc(u, 4.5, 4.85)
    # Then the weight goes over to the other foot: off we go.
    ready = gate(u, 6.3, 7.4, 0.35, 0.4)
    p.x += 4.0 * take.side * ready
    p.y += 2.2 * arc(u, 6.25, 6.6) - 2.0 * ready
    p.head -= 3.0 * ready
    s.eye_scale = 1.0 + 0.1 * gate(u, 3.0, 3.7, 0.15, 0.2)
    if any(_passes(s, 7.5, at) for at in (0.75, 2.42, 3.68, 5.38)):
        s.blink = True
    if take.dice[3] > SLIP:  # she gives it a little shake: is it running?
        s.hands(None, (49.0, 127.0), 0.8 * pulse(u, 2.62, 0.07) + 0.6 * pulse(u, 2.88, 0.07))
    if u > 6.35:
        s.eyes = "joy" if u < 7.2 else "open"
    facing = 0.25 * gate(u, 0.9, 4.1, 0.4, 0.4)
    _watch(s, u, facing, show)
    s.rays(78.0, 106.0, 12.0, gate(u, 4.5, 5.1, 0.12, 0.25))


# -- 26 A gentle tap -------------------------------------------------------------------


TOUCH, REST = 0.16, 0.3  # after a knock sets out: the hand is there, and leaves


def gentle_tap(s: Stage) -> None:
    """There is glass between you and her. May I? Two taps, and she listens."""
    take, u = s.take, _scaled(s, 4.5)
    _tilt(s, u, 0.5, 4.2)
    p = s.pose
    pane = gate(u, 0.0, 4.35, 0.4, 0.45)
    lean = gate(u, 0.38, 4.4, 0.45, 0.6)
    listen = gate(u, 2.0, 2.86, 0.3, 0.25)
    _gaze(s, 0.0, 0.0, gate(u, 0.0, 4.45, 0.05, 0.2))
    _gaze(s, 5.5, 1.0, max(gate(u, 0.02, 0.42, 0.05, 0.05), gate(u, 1.18, 1.95, 0.05, 0.05)))
    _gaze(s, 4.0, 1.0, gate(u, 2.72, 3.08, 0.05, 0.05))
    p.x += 6.0 * lean
    p.torso += 5.0 * lean
    p.yaw += 12.0 * lean
    p.head_yaw += 26.0 * (gate(u, 0.08, 0.62, 0.2, 0.22) + gate(u, 1.12, 2.02, 0.2, 0.25))
    p.lfa += 6.0 * lean  # the other foot is light
    p.head += 4.0 * lean + 9.0 * take.size * listen
    p.head_y += 1.5 * listen
    s.hands((-33.0, 150.0), None, lean)

    # Each knock rests on the glass for a moment before it comes back.
    taps = ((1.34, 1.0), (1.7, 1.0), (2.84, 0.95))
    knock = sum(w * gate(u, at, at + REST, 0.06, 0.07) for at, w in taps)
    x, y = 55.0 + 18.0 * knock, 126.0 - 7.0 * knock + 3.0 * listen
    s.hands(None, (50.0, 140.0), gate(u, 0.42, 0.95, 0.25, 0.3))
    s.hands(None, (x, y), gate(u, 0.6, 4.0, 0.4, 0.5))
    # It was you! A small wave with the same hand, clear of her head.
    since = max(0.0, u - 3.32)
    wag = math.sin(math.tau * since / 0.44) * gate(u, 3.32, 4.05, 0.1, 0.25)
    s.hands(None, (74.0 + 5.0 * take.size * wag, 101.0), gate(u, 3.14, 4.15, 0.25, 0.42))
    if 3.2 < u < 4.42:
        s.eyes = "joy"
    p.head -= 9.0 * gate(u, 3.18, 4.5, 0.25, 0.4)
    p.y -= 2.0 * arc(u, 3.12, 3.5)
    if _passes(s, 4.5, 0.5) or _passes(s, 4.5, 2.4):
        s.blink = True
    if take.dice[4] > SLIP:  # she leans in still a little: hello?
        p.torso += 3.0 * gate(u, 2.25, 2.85, 0.25, 0.25)
        p.head_x += 3.0 * gate(u, 2.25, 2.85, 0.25, 0.25)
    shiver = 0.0
    for at, w in taps:
        since = u - at - TOUCH
        if since > 0.0:
            shiver += 1.2 * w * math.exp(-since * 11.0) * math.sin(since * 50.0)
        s.rays(80.0, 98.0, -58.0, w * gate(u, at + TOUCH, at + 0.44, 0.03, 0.2))
    if pane > 0.01:
        s.prop = Prop("tap_pane", pane, turn=shiver, x=82.5, y=130.0, ground=True, layer="behind")


# -- 29 Look over here -----------------------------------------------------------------


def look_over_here(s: Stage) -> None:
    """Over there! Are you looking? There!"""
    take, u = s.take, _scaled(s, 3.7)
    _tilt(s, u, 0.4, 3.4)
    size, p = take.size, s.pose
    point = gate(u, 0.42, 3.3, 0.4, 0.5)
    _gaze(s, 0.0, 0.0, gate(u, 0.0, 3.65, 0.05, 0.15))
    there = max(
        gate(u, 0.0, 0.42, 0.05, 0.05),
        gate(u, 0.8, 1.32, 0.05, 0.05),
        gate(u, 1.98, 2.42, 0.05, 0.05),
        gate(u, 2.9, 3.6, 0.05, 0.08),
    )
    _gaze(s, 6.0, -1.0, there)
    # The head goes where the eyes have gone, a little later and not as far.
    p.head_yaw += 28.0 * gate(u, 0.08, 0.6, 0.18, 0.22)
    p.head_yaw += 38.0 * gate(u, 0.86, 1.5, 0.22, 0.26)
    p.head_yaw += 34.0 * gate(u, 2.02, 2.6, 0.22, 0.28)
    p.head_yaw += 22.0 * gate(u, 2.95, 3.7, 0.2, 0.3)
    p.head -= 7.0 * size * point
    p.torso += 6.0 * size * point
    p.x -= 4.0 * point  # her weight stays behind the long arm
    p.yaw += 15.0 * point
    p.lfa += 7.0 * gate(u, 0.42, 3.6, 0.4, 0.35)
    p.y += 2.0 * arc(u, 0.18, 0.6)
    # The elbow opens first; going home it is the first to fold again.
    s.hands(None, (52.0, 138.0), gate(u, 0.24, 0.9, 0.3, 0.35))
    push = 4.0 * arc(u, 1.06, 1.36) + 4.0 * arc(u, 2.16, 2.44)
    s.hands(None, (74.0 + push, 117.0 + 0.3 * push), point)
    s.hands(None, (50.0, 134.0), gate(u, 2.9, 3.65, 0.35, 0.4))
    s.hands((-31.0, 147.0), None, gate(u, 0.42, 3.6, 0.4, 0.45))
    out = gate(u, 0.6, 3.15, 0.25, 0.25)
    if out > 0.01:
        s.prop = Prop("finger", out, 82.0, 0.0, 3.0 * out, 0.0, 1.0, 1)
    if _passes(s, 3.7, 2.86):
        s.blink = True
    # Did you see?
    if 1.42 < u < 1.96:
        s.eyes = "wink"
    p.head -= 3.0 * gate(u, 1.42, 2.0, 0.15, 0.2)
    # You see it. One nod.
    p.head_y += 6.0 * gate(u, 2.56, 2.88, 0.12, 0.18)
    if 2.54 < u < 3.5:
        s.eyes = "joy"
    if take.dice[5] > SLIP:  # up on her toes, to see it herself
        p.y -= 3.0 * gate(u, 2.0, 2.6, 0.2, 0.25)
    s.rays(80.0, 98.0, -28.0, max(gate(u, 1.1, 1.6, 0.08, 0.25), gate(u, 2.2, 2.65, 0.08, 0.25)))


# -- 30 Quiet, please ------------------------------------------------------------------


def quiet_please(s: Stage) -> None:
    """Who might hear us? A finger to her mouth, and not a move."""
    take, u = s.take, _scaled(s, 4.0)
    _tilt(s, u, 0.5, 3.8)
    side, p = take.side, s.pose
    hush = gate(u, 0.3, 3.85, 0.4, 0.55)
    finger = gate(u, 0.4, 3.55, 0.58, 0.75)
    _gaze(s, 0.0, 0.0, gate(u, 0.0, 3.8, 0.05, 0.3))
    _gaze(s, 6.0 * side, 0.5, gate(u, 0.0, 0.34, 0.05, 0.05))
    _gaze(s, -6.0 * side, 0.5, 0.8 * gate(u, 0.36, 0.72, 0.05, 0.05))
    p.head_yaw += 26.0 * side * gate(u, 0.06, 0.52, 0.18, 0.2)
    p.head_yaw -= 16.0 * side * gate(u, 0.42, 0.95, 0.18, 0.25)
    p.head_y += 3.5 * hush
    p.y += 3.0 * hush
    p.torso += 3.0 * hush
    p.head -= 6.0 * take.size * hush
    s.arms_front = 0.12 < u < 3.7
    s.hands(None, (21.0, 134.0), gate(u, 0.3, 0.95, 0.3, 0.35))
    s.hands(None, (-1.0, 117.0), finger)
    s.hands(None, (22.0, 135.0), gate(u, 3.0, 3.75, 0.4, 0.4))
    # The other hand lays the noise on the floor, twice.
    pats = gate(u, 2.05, 2.36, 0.14, 0.16) + 0.75 * gate(u, 2.5, 2.8, 0.13, 0.16)
    s.hands((-48.0, 137.0 + 9.0 * pats), None, gate(u, 1.78, 3.2, 0.35, 0.5))
    s.lids = 0.36 * gate(u, 0.85, 1.42, 0.3, 0.08)
    if 1.34 < u < 2.5:  # you have understood; she listens to how quiet it is
        s.eyes = "closed"
    if 2.85 < u < 3.8:
        s.eyes = "joy"
    up = gate(u, 0.62, 3.3, 0.25, 0.3)
    if up > 0.01:
        s.prop = Prop("finger", up, -4.0, 0.0, -1.0, -5.0, 1.0, 1)
    if take.dice[1] > SLIP:  # did you hear that?
        p.look += 5.0 * side * gate(u, 2.56, 2.86, 0.05, 0.05)
