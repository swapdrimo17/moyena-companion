"""FOLD's activities, as functions of elapsed seconds. No Qt.

A performance has an entrance, the thing itself, a recovery and a way back to
standing. It moves the pose it is handed (how she stands by herself at that
moment), and the springs carry every joint there, so the last part of each
recovery needs no words: letting go is enough.

The key poses are the reference's (``fold.js``). The timing is not. The
reference loops every 4.8 s; here everything happens once, jumps fall under
gravity, and a ``Take`` changes the size, the pace and the number of beats
each time.

Everything is written in seconds from the start. A performance whose length
varies (a book can be read for as long as you like) hangs its ending on
``stage.length``.
"""

from __future__ import annotations

import math

from moyena.character.fold.pose import Effect, Prop
from moyena.character.fold.springs import GRAVITY
from moyena.character.fold.stage import Stage, arc, gate, pulse, ramp
from moyena.character.pose import clamp01, smoothstep


def air_time(height: float) -> float:
    """Seconds between take-off and landing of a jump of ``height``."""
    return 2.0 * math.sqrt(2.0 * height / GRAVITY)


# -- 01 Hello there --------------------------------------------------------------------


def hello(s: Stage) -> None:
    """She leans away to make room for a wide, loose wave."""
    take, end = s.take, s.length
    dip = arc(s.u, 0.0, 0.34)  # the arm drops before it swings up
    up = gate(s.u, 0.2, end - 0.35, 0.34, 0.45)
    s.pose.y += 2.6 * dip
    s.pose.ry += 5.0 * dip
    s.pose.torso += 2.4 * dip
    s.hands((-27.0, 150.0), None, gate(s.u, 0.1, end - 0.1, 0.45, 0.5))
    # Each swing a little smaller than the one before.
    since = max(0.0, s.u - 0.5)
    fade = math.exp(-since * 0.42) * gate(s.u, 0.42, end - 0.45, 0.2, 0.3)
    swing = math.sin(math.tau * since / (0.46 / take.tempo)) * fade
    x, y = 66.0 + 11.5 * swing, 75.0 + 5.0 * abs(swing) - 4.0 * take.size
    s.hands(None, (x, y), up)
    s.pose.head -= 10.0 * take.size * up + 1.8 * swing
    s.pose.torso -= 5.0 * take.size * up
    s.pose.x -= 2.2 * up
    s.pose.lfa -= 2.5 * up
    if 0.3 < s.u < end - 0.4:
        s.eyes = "joy"
    s.rays(76.0, 49.0, 15.0, gate(s.u, 0.55, end - 0.6, 0.12, 0.25) * (0.75 + 0.25 * swing))
    s.blink = s.at(0.02)


# -- 02 All ears -----------------------------------------------------------------------


def all_ears(s: Stage) -> None:
    """The eyes hear it first. Then the head tilts, a mitten comes up to the
    side of it, and she holds quite still to listen."""
    take, end = s.take, s.length
    s.pose.look += 5.0 * gate(s.u, 0.0, end - 0.5, 0.05, 0.2)
    s.pose.look_y -= 1.2 * gate(s.u, 0.0, end - 0.5, 0.05, 0.2)
    lean = gate(s.u, 0.22, end - 0.25, 0.42, 0.55)
    closer = gate(s.u, 0.5 * end, end - 0.3, 0.3, 0.4)  # what was that? nearer
    s.pose.torso += (8.0 + 2.0 * closer) * take.size * lean
    s.pose.head += (15.0 + 4.0 * closer) * take.size * lean
    s.pose.x += (5.0 + 2.0 * closer) * lean
    s.pose.lfa += 5.0 * closer
    s.pose.y -= 1.6 * gate(s.u, 0.05, 0.4, 0.1, 0.2)
    s.hands((-29.0, 149.0), None, lean)
    s.hands(None, (52.0, 97.0 + 1.5 * closer), gate(s.u, 0.34, end - 0.2, 0.36, 0.45))
    s.eye_scale = 1.0 + 0.1 * lean
    for beat in (0.95, 1.6, 0.5 * end + 0.5):
        s.rays(77.0, 68.0, 3.0, gate(s.u, beat, beat + 0.42, 0.08, 0.26))
    s.blink = s.at(0.2) or s.at(0.5 * end - 0.1)
    if s.u > end - 0.5:  # ah. nothing, or something nice
        s.eyes = "joy" if take.dice[0] > 0.5 else "open"
        s.pose.head_y += 2.2 * arc(s.u, end - 0.5, end - 0.1)


# -- 07 Happy hops, 24 Victory leap -------------------------------------------------------


def _spring_up(s: Stage, off: float, height: float, wind: float) -> None:
    """One jump that leaves the ground at ``off``: the knees fold over
    ``wind`` seconds, open again just before, and gravity does the rest.
    In calm mode she only comes up on her toes."""
    # The crouch starts at the wind-up and is let go just before take-off.
    fold = ramp(s.u, off - wind, wind * 0.75) * (1.0 - ramp(s.u, off - 0.07, 0.07))
    deep = min(5.0 + 0.24 * height, 14.0)
    s.pose.y += deep * fold
    s.pose.head_y += 2.4 * fold
    s.pose.torso += 2.6 * fold
    s.pose.head += 2.0 * fold
    s.pose.lx += 5.0 * fold
    s.pose.rx -= 5.0 * fold
    s.pose.y -= 5.0 * gate(s.u, off - 0.07, off + 0.16, 0.06, 0.12)
    s.jump_at(off, height)
    if not s.leaps:
        s.pose.y -= 3.0 * arc(s.u, off, off + 0.5)


def hop_times(take_tempo: float, heights: tuple[float, ...], start: float) -> list[float]:
    """When each hop of a series leaves the ground."""
    out, t = [], start
    for h in heights:
        out.append(t)
        t += air_time(h) + 0.27 / take_tempo
    return out


def _hop_heights(s: Stage) -> tuple[float, ...]:
    size = s.take.size
    three = s.take.dice[1] > 0.45 and s.length > 2.9
    if three:
        return 23.0 * size, 29.0 * size, 14.0 * size
    return 30.0 * size, 18.0 * size


def happy_hops(s: Stage) -> None:
    """She dips, springs into the air, and adds a smaller hop for good
    measure."""
    heights = _hop_heights(s)
    offs = hop_times(s.take.tempo, heights, 0.42)
    for i, (off, h) in enumerate(zip(offs, heights, strict=True)):
        _spring_up(s, off, h, 0.34 if i == 0 else 0.2)
    up = s.air
    s.hands((-63.0, 98.0), (60.0, 90.0), 0.35 * gate(s.u, 0.42, offs[-1] + 0.4) + 0.65 * up)
    lean = 3.0 if int(s.u * 1.4) % 2 else -3.0
    s.pose.head += (lean - 4.0) * up
    s.pose.torso += 0.6 * lean * up
    s.pose.lfx -= 9.0 * up
    s.pose.rfx += 9.0 * up
    s.pose.lfa += 9.0 * up  # toes hang while she is in the air
    s.pose.rfa -= 9.0 * up
    landed = offs[-1] + air_time(heights[-1])
    if 0.12 < s.u < landed + 0.75:
        s.eyes = "joy"
    s.blush = gate(s.u, 0.3, s.length, 0.3, 0.7)
    if s.leaps:
        for x, y, j in ((-74.0, 72.0, 0), (72.0, 58.0, 1)):
            late = clamp01(up * 1.3 - 0.25)
            s.effects.append(Effect("sparks", x, y, 14.0 * j + 20.0 * up, 0.95 * late))
    # After the last landing the head is the last to hear about it.
    s.pose.head += 4.0 * arc(s.u, landed + 0.05, landed + 0.35)
    s.pose.head -= 2.5 * arc(s.u, landed + 0.35, landed + 0.65)


def victory_leap(s: Stage) -> None:
    """She gathers herself, throws both hands high, lands deep and stands
    there, rather proud."""
    height = 34.0 * s.take.size
    off = 0.78
    _spring_up(s, off, height, 0.62)
    gather = gate(s.u, 0.05, off, 0.4, 0.05)
    if gather > 0.35:
        s.eyes = "effort"
        s.quiver_y = 0.5 * math.sin(s.u * 70.0) * ramp(s.u, 0.45, 0.2)
        s.quiver_head = 0.6 * math.sin(s.u * 61.0) * ramp(s.u, 0.45, 0.2)
    s.hands((-34.0, 152.0), (34.0, 152.0), gather)
    landed = off + air_time(height)
    # The arms stay up through the landing: the leap ends in the pose.
    high = gate(s.u, off - 0.03, landed + 0.75, 0.16, 0.5)
    pump = arc(s.u, landed + 0.3, landed + 0.62)
    s.hands((-65.0, 68.0 + 9.0 * pump), (63.0, 66.0 + 9.0 * pump), high)
    up = s.air
    s.pose.lfx -= 15.0 * up
    s.pose.rfx += 16.0 * up
    s.pose.lfy += 9.0 * up
    s.pose.rfy += 12.0 * up
    s.pose.lfa += 28.0 * up
    s.pose.rfa -= 26.0 * up
    s.pose.head -= 5.0 * high
    s.pose.torso -= 1.6 * high
    proud = gate(s.u, landed + 0.55, s.length - 0.2, 0.4, 0.5)
    s.pose.y -= 1.8 * proud
    s.pose.chest += 0.8 * proud
    s.hands((-28.0, 149.0), (30.0, 149.0), proud)  # hands on hips
    s.pose.head -= 3.5 * proud
    if off - 0.02 <= s.u < landed + 0.3:
        s.eyes, s.snap = "star", True
    elif landed + 0.3 <= s.u < s.length - 0.5:
        s.eyes = "joy"
    s.blush = gate(s.u, landed, s.length, 0.3, 0.6)
    if s.leaps:
        _burst(s, (s.u - off) / 0.95)


def _burst(s: Stage, u: float) -> None:
    """Seven paper stars, thrown up and falling."""
    if not 0.0 < u < 1.0:
        return
    for j in range(7):
        side = 1.0 if j % 2 else -1.0
        x = side * (60.0 + 20.0 * u + 5.0 * math.sin(j * 2.1))
        y = 118.0 - (74.0 + j * 6.0) * math.sin(u * 2.7) + j * 7.0
        size = math.sin(u * math.pi) * (0.62 + 0.3 * math.sin(j * 1.7))
        s.effects.append(Effect("sparks", x, y, side * 60.0 * u, size))


# -- 08 The giggles ------------------------------------------------------------------------


def giggles(s: Stage) -> None:
    """She hides behind her mittens, but her shoulders give her away. She
    nearly has it under control, and then it gets her again."""
    take, end = s.take, s.length
    second = 0.52 * end
    w = gate(s.u, 0.06, end - 0.45, 0.3, 0.5)
    s.arms_front = 0.08 < s.u < end - 0.12
    first = gate(s.u, 0.3, second - 0.28, 0.12, 0.45)
    again = 0.8 * gate(s.u, second, end - 0.5, 0.1, 0.7)
    laugh = max(first, again) * take.size
    beat = math.sin(math.tau * s.u * 4.7 * take.tempo)
    s.hands((-17.0, 117.0), (11.0, 114.0), w)
    s.pose.lx += 0.8 * beat * laugh
    s.pose.head -= 7.0 * w + 2.0 * again * math.sin(s.u * 5.0)
    s.pose.torso += 1.5 * w
    s.pose.y += 2.4 * w + 1.6 * laugh
    s.pose.head_y += 2.0 * w
    s.quiver_y = 1.35 * abs(beat) * laugh
    s.quiver_head = 1.7 * beat * laugh
    s.blush = w
    # In between she takes a breath and looks whether you noticed.
    between = second - 0.34 < s.u < second + 0.02
    s.eyes = "open" if between or s.u > end - 0.4 or s.u < 0.12 else "joy"
    if between:
        s.pose.chest += 1.2
        s.pose.y -= 1.6
        s.pose.look, s.pose.look_y = 1.0, -1.0
    s.rays(56.0, 44.0, 4.0, max(first, again) * (0.55 + 0.45 * abs(beat)))


# -- sitting down and getting up again ----------------------------------------------------------

SIT_DOWN = 0.95  # seconds until she is settled on the floor


def _seat(s: Stage, up_at: float) -> float:
    """Down on the floor at the start, up again at ``up_at``: 0 to 1."""
    bend = arc(s.u, 0.05, 0.62)
    s.pose.y += 6.0 * bend
    s.pose.torso += 4.0 * bend
    s.pose.look_y += 3.0 * gate(s.u, 0.0, 0.5, 0.1, 0.15)  # a look at the floor first
    down = 0.34 < s.u < up_at
    s.pose.sit = 1.0 if down else 0.0
    # Hands go to the floor beside her for a moment, both ways.
    prop = max(gate(s.u, 0.2, 0.95, 0.2, 0.3), gate(s.u, up_at - 0.4, up_at + 0.3, 0.2, 0.3))
    s.hands((-38.0, 160.0), (39.0, 160.0), prop)
    s.pose.torso += 5.0 * gate(s.u, up_at - 0.35, up_at + 0.2, 0.25, 0.25)
    push = arc(s.u, up_at, up_at + 0.5)
    s.pose.y += 5.0 * push
    return gate(s.u, 0.5, up_at, 0.35, 0.3)


# -- 13 Page turn -------------------------------------------------------------------------------

BOOK_OPENS = 1.05
READ_LINE = 1.75  # seconds for one line


def _page_turns(s: Stage, shut: float) -> list[float]:
    """When the pages turn: never evenly, a reader's pace."""
    out, t = [], BOOK_OPENS + 3.2 + 2.0 * s.take.dice[0]
    i = 1
    while t < shut - 2.2:
        out.append(t)
        t += 5.2 + 3.0 * s.take.dice[i % 6]
        i += 1
    return out


def page_turn(s: Stage) -> None:
    """She sits down with a book. The eyes run along the lines, the head
    follows the page over the spine, and one passage makes her look up."""
    end = s.length
    shut = end - 1.5
    seated = _seat(s, end - 0.75)
    book = gate(s.u, BOOK_OPENS - 0.3, shut + 0.35, 0.4, 0.35)
    turns = _page_turns(s, shut)
    turning, flip = 0.0, 0.0
    for t in turns:
        if t - 0.35 <= s.u < t + 0.75:
            flip = smoothstep((s.u - t) / 0.62)
            turning = gate(s.u, t - 0.35, t + 0.75, 0.25, 0.25)
    # The passage she likes: about two thirds in, away from a page turn.
    nice = 0.62 * end + 1.2 * s.take.dice[3]
    if any(abs(nice - t) < 1.3 for t in turns):
        nice += 1.7
    smile = gate(s.u, nice, nice + 1.9, 0.2, 0.4)

    s.hands((-29.0, 161.0), (28.0, 160.0), book)
    if turning:
        # The right hand takes the corner across and comes back alone.
        x = 28.0 - 34.0 * flip * (1.0 - smoothstep((flip - 0.72) / 0.28))
        s.hands(None, (x, 152.0 - 7.0 * math.sin(math.pi * flip)), turning)

    s.pose.head_y += 3.6 * book
    s.pose.head += 4.0 * book
    if book > 0.6:
        # Along a line in small jumps, then quickly back to the next one.
        line = ((s.u - BOOK_OPENS) / READ_LINE) % 1.0
        word = min(math.floor(line * 6.0) / 5.0, 1.0) if line < 0.9 else 0.0
        row = math.floor((s.u - BOOK_OPENS) / READ_LINE) % 4
        # Concentration comes and goes: a frown is not her resting face.
        s.eyes = "open" if row == 0 else "focus"
        s.pose.look = -3.4 + 6.8 * word
        s.pose.look_y = 1.6 + 0.7 * row
        s.pose.head += -1.6 + 3.2 * word
        if turning > 0.4:
            s.pose.look = 4.0 - 8.0 * flip
            s.pose.head += 3.0 - 6.0 * flip
    if smile > 0.3:
        s.eyes = "joy" if s.u < nice + 1.15 else "open"
        s.pose.look, s.pose.look_y = 0.0, -0.6
        s.pose.head -= 6.0 * smile
        s.pose.head_y -= 2.6 * smile
        s.blush = 0.8 * smile
    s.blink = any(s.at(t + 0.3) for t in turns) or s.at(nice + 1.2)
    if book > 0.01:
        s.prop = Prop("book", book * seated**0.25, 1.2 * math.sin(s.u * 0.7), turn=flip % 1.0)
    if s.u > end - 0.5:
        s.eyes = "joy"


# -- 36 Fast asleep ------------------------------------------------------------------------------

ASLEEP_AT = 3.0  # seconds until she is really gone


def _sleeping(s: Stage, w: float) -> None:
    """The pose itself: head on her folded arms."""
    p = s.pose
    p.head += (-17.0 - p.head) * w
    p.torso += (-9.0 - p.torso) * w
    p.head_y += 11.0 * w
    p.y += 6.0 * w
    s.hands((5.0, 139.0), (-18.0, 133.0), w)


def _letters(s: Stage, since: float, amount: float) -> None:
    """Letters z, rising and swaying, one every two seconds or so."""
    if amount <= 0.0 or since <= 0.0:
        return
    for j in range(2):
        u = since / 4.2 - 0.5 * j
        if u < 0.0:
            continue
        u %= 1.0
        x = 55.0 + 15.0 * u + 2.4 * math.sin(5.0 * u + j)
        rise = 104.0 - 50.0 * u
        s.effects.append(
            Effect("zz", x, rise, 10.0 * math.sin(4.0 * u), amount * math.sin(math.pi * u), u)
        )


def fast_asleep(s: Stage) -> None:
    """The lids get heavy, the head sinks, jerks up once, and gives in. She
    sits down, folds her arms and sleeps; now and then she dreams."""
    end = s.length
    wake = end - 2.3
    nod = arc(s.u, 0.3, 1.25)
    if s.u < 1.75:
        s.lids = clamp01(0.25 + 0.5 * ramp(s.u, 0.0, 0.9)) if s.u < 1.18 else 0.2
    s.pose.head += 9.0 * nod
    s.pose.head_y += 7.0 * nod
    s.pose.ly += 2.0 * nod
    s.pose.ry += 2.0 * nod
    s.pose.head -= 3.0 * arc(s.u, 1.2, 1.5)  # caught it
    if 1.55 < s.u < end - 0.55:
        s.pose.sit = 1.0
        s.pose.y += 4.0 * arc(s.u, 1.45, 1.95)
    deep = gate(s.u, 2.05, wake, 0.95, 0.7)
    _sleeping(s, deep)
    s.arms_front = 2.3 < s.u < wake + 0.1
    if 1.75 <= s.u < wake + 0.3:
        s.eyes = "closed"
    # A dream: a twitch of one mitten, a small turn of the head.
    for at in (0.42 * end, 0.42 * end + 0.35, 0.7 * end + 2.0 * s.take.dice[2]):
        if ASLEEP_AT + 1.0 < at < wake - 1.0:
            s.pose.rx += 2.4 * pulse(s.u, at, 0.09) * deep
            s.pose.head += 1.8 * pulse(s.u, at + 0.25, 0.3) * deep
    _letters(s, s.u - ASLEEP_AT, gate(s.u, ASLEEP_AT, wake, 0.6, 0.5))
    if s.u >= wake + 0.3:  # where was I?
        s.lids = 0.45 * (1.0 - ramp(s.u, wake + 0.9, 0.5))
        s.pose.look = 4.0 * (gate(s.u, wake + 0.75, wake + 1.15, 0.05, 0.05))
        s.pose.look -= 4.0 * (gate(s.u, wake + 1.15, wake + 1.55, 0.05, 0.05))
    s.blink = s.at(wake + 0.7) or s.at(wake + 1.15)
    s.pose.torso += 4.0 * gate(s.u, end - 0.9, end - 0.3, 0.3, 0.3)


def asleep_for_good(s: Stage) -> None:
    """Paused: she settles down quickly and stays. The frames stop soon after,
    so everything is in place within ``PAUSE_SETTLE`` seconds."""
    s.pose.sit = 1.0 if s.u > 0.12 else 0.0
    _sleeping(s, ramp(s.u, 0.15, 0.6))
    s.arms_front = s.u > 0.4
    s.eyes = "closed"
    s.effects.append(Effect("zz", 58.0, 95.0, 4.0, 0.95 * ramp(s.u, 0.9, 0.7), 0.15))
    s.effects.append(Effect("zz", 66.0, 74.0, -6.0, 0.6 * ramp(s.u, 1.2, 0.7), 0.62))


PAUSE_SETTLE = 2.3


# -- answers to the user: small, and at once ------------------------------------------------------


def perk(s: Stage) -> None:
    """Touched: she starts, looks up at you and is glad."""
    start = arc(s.u, 0.0, 0.3)
    s.pose.y -= 3.6 * start
    s.pose.look = s.pose.look_y = 0.0
    lean = gate(s.u, 0.2, s.length, 0.25, 0.45)
    s.pose.head += 7.0 * lean * s.take.side
    s.pose.torso += 1.6 * lean * s.take.side
    s.pose.y -= 1.4 * lean
    s.hands((-41.0, 141.0), (42.0, 141.0), 0.8 * start)
    if s.u < 0.26:
        s.eyes, s.snap = "wow", True
        s.eye_scale = 1.08
    elif s.u < s.length - 0.15:
        s.eyes = "joy"
    s.blush = 0.8 * lean


def attend(s: Stage) -> None:
    """She has something to say, or you have: half a wave and she turns to
    you."""
    s.pose.look = s.pose.look_y = 0.0
    w = gate(s.u, 0.05, s.length - 0.1, 0.25, 0.4)
    wag = math.sin(math.tau * max(s.u - 0.3, 0.0) / 0.4) * gate(s.u, 0.3, 1.1, 0.1, 0.3)
    s.hands(None, (50.0 + 5.0 * wag, 112.0), w)
    s.pose.head -= 5.0 * w
    s.pose.torso -= 2.0 * w
    s.pose.y -= 2.0 * arc(s.u, 0.0, 0.3)
    s.eye_scale = 1.0 + 0.1 * arc(s.u, 0.0, 0.45)


def nod(s: Stage) -> None:
    """All right."""
    dip = arc(s.u, 0.03, 0.33) + 0.55 * arc(s.u, 0.42, 0.7)
    s.pose.look = 0.0
    s.pose.look_y = 2.0 * dip
    s.pose.head_y += 7.5 * dip
    s.pose.head += 2.0 * dip
    s.pose.y += 1.5 * dip
    if s.u > 0.36:
        s.eyes = "joy"


def settle(s: Stage) -> None:
    """Fine, I will be over here. A long breath out."""
    down = gate(s.u, 0.05, s.length, 0.45, 0.6)
    s.pose.y += 2.2 * down
    s.pose.head_y += 3.0 * down
    s.pose.head += 3.0 * down
    s.pose.ly += 2.0 * down
    s.pose.ry += 2.0 * down
    s.pose.look, s.pose.look_y = 0.0, 2.0 * down
    s.lids = 0.5 * down


def glad_hop(s: Stage) -> None:
    """One light hop, straight away: you are here."""
    height = 17.0 * s.take.size
    s.jump_at(0.02, height)
    if not s.leaps:
        s.pose.y -= 3.0 * arc(s.u, 0.0, 0.45)
    s.hands((-52.0, 118.0), (52.0, 115.0), max(s.air, 0.4 * arc(s.u, 0.0, 0.5)))
    s.pose.lfa += 8.0 * s.air
    s.pose.rfa -= 8.0 * s.air
    s.pose.head -= 3.0 * s.air
    if s.u < s.length - 0.05:
        s.eyes = "joy"


def dangling(s: Stage) -> None:
    """Held up by the user: legs loose, arms out, then rather enjoying it."""
    kick = math.sin(s.u * 9.0) * math.exp(-s.u * 0.8)
    swim = math.sin(s.u * 2.3)
    s.pose.lfx, s.pose.rfx = -15.0 + 5.0 * kick, 15.0 + 5.0 * kick
    s.pose.lfy, s.pose.rfy = -5.0 + 2.0 * swim, -5.0 - 2.0 * swim
    s.pose.lfa, s.pose.rfa = 16.0, -16.0
    s.hands((-52.0, 122.0 - 2.0 * swim), (52.0, 120.0 + 2.0 * swim), 0.9)
    s.pose.look, s.pose.look_y = 0.0, 1.8 * gate(s.u, 0.0, 0.7, 0.1, 0.1)
    if s.u < 0.6:
        s.eyes, s.snap, s.eye_scale = "wow", True, 1.1
    elif s.u % 5.0 < 2.6:
        s.eyes = "joy"
