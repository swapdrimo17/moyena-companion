"""How the character moves while it is busy with something of its own: one pose
curve per activity (reading the paper, a nap with a nightcap, ...). No Qt.

A curve is a function of (progress, clock seconds, mirrored), like every
ambient curve. Two kinds of time are mixed on purpose:

* story beats (a page turned, the last level won) sit at fixed progress, so
  they always happen, however long the clip was drawn;
* rhythms (reading along a line, chewing, nodding to music) run on the clock,
  so their tempo is the same in a short and a long clip.

Every rhythm is faded by an envelope that is 0 at both ends, so each clip
starts and ends in the plain breathing pose. A beat has a small anticipation,
eases in and out, and holds; nothing trembles. Amplitudes stay small enough
for the idle frame rate.

The prop itself is drawn by ``moyena.ui.props``; it enters in the first and
leaves in the last 6 % of the clip, which is what ``_ENTER`` follows.
"""

from __future__ import annotations

import math

from moyena.character.pose import Pose, breath, bump, clamp01, smoothstep

_ENTER = 0.07  # progress over which she settles in and back out
_TAU = 2.0 * math.pi


# Seconds per round of the props that loop, so that eyes and body keep time with
# them (``moyena.ui.props`` runs on the same clock ``t``).
NEWSPAPER_PAGE = 5.6
BOOK_PAGE = 4.4
TYPING = 3.6
SIP = 5.4
KERNEL = 1.7
BALL_BOUNCE = 0.92
BUBBLE = 4.8
PLANE_LAP = 4.6


def _side(mirrored: bool) -> float:
    return -1.0 if mirrored else 1.0


def _settle(p: float) -> float:
    """1 while the activity is under way, easing to 0 at both ends."""
    return smoothstep(min(p, 1.0 - p) / _ENTER)


def _held(p: float, start: float, end: float, ease: float = 0.03) -> float:
    """0 outside [start, end], 1 inside, taking ``ease`` to rise and to fall."""
    return smoothstep((p - start) / ease) * smoothstep((end - p) / ease)


def _wave(t: float, period: float) -> float:
    return math.sin(t * _TAU / period)


def _pulse(t: float, period: float, share: float = 0.5) -> float:
    """A soft 0-1-0 bump in the first ``share`` of every period, then a rest."""
    return bump((t / period) % 1.0, 0.0, share)


def _along_the_line(t: float, seconds: float, stops: int = 4) -> float:
    """Eyes along one line of text, from -1 to 1 in ``stops`` small moves with
    a hold after each, then one quick sweep back to the next line."""
    x = (t / seconds) % 1.0
    back = 0.18
    if x >= 1.0 - back:
        return 1.0 - 2.0 * smoothstep((x - (1.0 - back)) / back)
    s = x / (1.0 - back) * stops
    whole = math.floor(s)
    return -1.0 + 2.0 * (whole + smoothstep((s - whole) * 1.8)) / stops


def _pose(
    p: float,
    t: float,
    *,
    squash: float = 0.0,
    stretch: float = 0.0,
    look: float = 0.0,
    look_y: float = 0.0,
    lift: float = 0.0,
    eyes: str = "open",
    calm: float = 1.0,
) -> Pose:
    """Breathing plus these deviations, all faded in and out with the clip.
    ``calm`` scales the breath (a deep sleeper, a held breath)."""
    on = _settle(p)
    return Pose(
        lift=lift * on,
        squash=1.0 + breath(t) * (1.0 + (calm - 1.0) * on) + squash * on,
        eyes=eyes,
        look=min(max(look, -1.0), 1.0) * on,
        stretch=1.0 + stretch * on,
        look_y=min(max(look_y, -1.0), 1.0) * on,
    )


# -- seated and calm ----------------------------------------------------------------


def newspaper(p: float, t: float, mirrored: bool) -> Pose:
    """Reads two lines, follows the page as it turns, reads on; once she peeks
    over the top."""
    clock = t % NEWSPAPER_PAGE
    turning = _held(clock, 3.6, 5.3, 0.3)
    page = math.cos(math.pi * smoothstep((clock - 3.8) / 0.75))  # +1 to -1, with the page
    peek = _held(p, 0.5, 0.58, 0.02)
    reading = (1.0 - turning) * (1.0 - peek)
    turn = turning * (1.0 - peek)
    return _pose(
        p,
        t,
        look=0.45 * _along_the_line(clock, NEWSPAPER_PAGE / 3) * reading
        + 0.5 * _side(mirrored) * page * turn,
        look_y=0.45 * (1.0 - peek) - 0.25 * peek,
        squash=0.02 - 0.02 * turn,
        stretch=0.03 * peek + 0.012 * turn,
    )


def book(p: float, t: float, mirrored: bool) -> Pose:
    """Deep in a story: slower lines, a page now and then, and a pause to
    savour a good bit."""
    clock = t % BOOK_PAGE
    turning = _held(clock, 2.8, 4.0, 0.3)
    page = math.cos(math.pi * smoothstep((clock - 2.9) / 0.8))
    savour = _held(p, 0.74, 0.86)
    reading = (1.0 - turning) * (1.0 - savour)
    turn = turning * (1.0 - savour)
    return _pose(
        p,
        t,
        look=0.42 * _along_the_line(clock, BOOK_PAGE / 2) * reading
        + 0.35 * _side(mirrored) * page * turn,
        look_y=0.55 - 0.5 * savour,
        squash=0.025 + 0.012 * savour,
        stretch=-0.01 + 0.012 * turn,
        eyes="closed" if 0.77 < p < 0.83 else "open",
        calm=1.0 + 0.3 * savour,
    )


def laptop(p: float, t: float, mirrored: bool) -> Pose:
    """Types in bursts, looks up to think, types again, nods at the result."""
    side = _side(mirrored)
    think = _held(p, 0.4, 0.55)
    done = _held(p, 0.82, 0.93)
    typing = (1.0 - think) * (1.0 - done)
    burst = _held(t % TYPING, 0.0, 2.6, 0.25)  # a run of keys, then a rest
    nod = bump(p, 0.84, 0.875) + bump(p, 0.885, 0.92)
    return _pose(
        p,
        t,
        look=0.3 * _along_the_line(t, 1.9, stops=3) * typing + 0.55 * side * think,
        look_y=0.4 * typing - 0.6 * think + 0.45 * nod,
        squash=0.015 + 0.007 * burst * typing * _wave(t, 0.34) + 0.02 * nod,
        stretch=0.02 * think,
    )


def sketch(p: float, t: float, mirrored: bool) -> Pose:
    """Looks up at the subject, down to draw a few strokes, up again; at the end
    leans back and admires it."""
    side = _side(mirrored)
    admire = _held(p, 0.8, 0.94)
    drawing = 1.0 - admire
    up = smoothstep(2.0 * _pulse(t, 5.2, 0.34))
    strokes = (1.0 - up) * drawing
    return _pose(
        p,
        t,
        look=(0.28 * _wave(t, 1.5) * strokes) + 0.45 * side * up * drawing,
        look_y=0.55 * strokes - 0.2 * up * drawing + 0.2 * admire,
        squash=0.018 * strokes + 0.006 * _wave(t, 1.5) * strokes,
        stretch=0.012 * up * drawing + 0.045 * admire,
    )


def headphones(p: float, t: float, mirrored: bool) -> Pose:
    """Nods on every beat (96 a minute) and sways over four of them; the
    middle of the song is best with closed eyes."""
    into_it = 0.6 + 0.4 * _held(p, 0.3, 0.85, 0.08)
    beat = _pulse(t, 0.625, 0.8)
    return _pose(
        p,
        t,
        look=_side(mirrored) * 0.35 * into_it * _wave(t, 2.5),
        look_y=(0.45 * beat - 0.1) * into_it,
        squash=0.026 * beat * into_it,
        eyes="closed" if 0.36 < p < 0.58 else "open",
        calm=0.4,
    )


def tea(p: float, t: float, mirrored: bool) -> Pose:
    """Blows on it, sips with closed eyes, sinks into a warm sigh, and again."""
    clock = t % SIP
    blow = _held(clock, 0.5, 1.7, 0.3)
    sip = _held(clock, 2.0, 4.4, 0.6)
    sigh = bump(clock, 4.2, 5.4)
    rest = 1.0 - min(blow + sip + sigh, 1.0)
    eyes = "closed" if 2.7 < clock < 4.0 else "happy" if 4.4 < clock < 5.2 else "open"
    return _pose(
        p,
        t,
        look=_side(mirrored) * (0.4 * blow + 0.2 * rest),
        look_y=0.5 * blow + 0.25 * rest - 0.1 * sip,
        squash=0.04 * sigh - 0.012 * blow - 0.01 * sip,
        stretch=0.035 * sip,
        eyes=eyes if _ENTER < p < 1.0 - _ENTER else "open",
    )


# -- company and play ---------------------------------------------------------------


def popcorn(p: float, t: float, mirrored: bool) -> Pose:
    """Watches, glances at a kernel as it jumps, catches it and munches. One
    gasp and a laugh at the good bit."""
    side = _side(mirrored)
    gasp = _held(p, 0.52, 0.6, 0.015)
    laugh = _held(p, 0.61, 0.73, 0.02)
    snack = (1.0 - gasp) * (1.0 - laugh)
    kernel = (t / KERNEL) % 1.0
    glance = bump(kernel, 0.18, 0.64) * snack
    catch = bump(kernel, 0.6, 0.76)
    munch = bump(kernel, 0.74, 0.96) + bump((kernel + 0.1) % 1.0, 0.06, 0.28)
    return _pose(
        p,
        t,
        look=side * (0.12 + 0.1 * _wave(t, 7.0)) * (1.0 - glance) + 0.45 * side * glance,
        look_y=0.5 * glance - 0.15 * (1.0 - glance),
        squash=(0.024 * munch - 0.012 * catch) * snack
        - 0.03 * gasp
        + 0.03 * laugh * _wave(t, 0.42),
        stretch=0.012 * catch * snack + 0.05 * gasp,
        eyes="wide" if 0.53 < p < 0.6 else "open",
        calm=0.5,
    )


def phone_chat(p: float, t: float, mirrored: bool) -> Pose:
    """On the phone to a friend: chats, listens and nods, laughs, chats on,
    says goodbye."""
    side = _side(mirrored)
    talk = _held(p, 0.07, 0.28) + _held(p, 0.62, 0.86)
    listen = _held(p, 0.28, 0.46)
    laugh = _held(p, 0.46, 0.6)
    bye = bump(p, 0.87, 0.93)
    phrase = 0.35 + 0.65 * _pulse(t, 2.3, 0.8)  # words come in phrases
    hum = _pulse(t, 1.7, 0.4)  # a slow "mm-hm"
    return _pose(
        p,
        t,
        look=side * (0.3 * listen + 0.4 * _wave(t, 4.1) * talk),
        look_y=0.35 * hum * listen - 0.25 * laugh + 0.4 * bye,
        squash=0.024 * talk * phrase * _wave(t, 0.46)
        + 0.015 * hum * listen
        + 0.038 * laugh * _wave(t, 0.38)
        + 0.03 * bye,
        stretch=0.02 * laugh,
        calm=0.6,
    )


def handheld(p: float, t: float, mirrored: bool) -> Pose:
    """Leans in, tenser and tenser, one close call, then the level is won:
    a crouch, three happy bounces, and a breath out."""
    side = _side(mirrored)
    close_call = bump(p, 0.36, 0.43)
    won = _held(p, 0.73, 0.92, 0.02)
    tense = smoothstep(p / 0.65) * (1.0 - won)
    playing = 1.0 - won
    bounce = clamp01((p - 0.75) / 0.14)
    arc = abs(math.sin(bounce * 3.0 * math.pi)) * (1.0 - 0.6 * bounce)
    steer = _wave(t, 2.7) * (0.6 + 0.4 * _wave(t, 7.1))  # the console tilts with her
    return _pose(
        p,
        t,
        look=(0.35 * steer * side * (1.0 - close_call) + 0.5 * side * close_call) * playing,
        look_y=0.55 * playing - 0.2 * won,
        squash=0.03 * tense - 0.03 * close_call + 0.05 * bump(p, 0.7, 0.755) - 0.02 * arc,
        stretch=-0.025 * tense + 0.04 * close_call + 0.03 * won,
        lift=0.05 * arc,
        eyes="wide" if 0.375 < p < 0.42 else "open",
        calm=1.0 - 0.7 * tense,
    )


def ball(p: float, t: float, mirrored: bool) -> Pose:
    """Heads the ball: a little crouch under each landing, a push, and eyes that
    go up with it and come down with it."""
    bounce = (t / BALL_BOUNCE) % 1.0
    push = bump(bounce, 0.0, 0.34)
    reach = bump(bounce, 0.72, 1.0)  # up to meet it
    flight = clamp01((bounce - 0.16) / 0.84)
    height = 4.0 * flight * (1.0 - flight)
    return _pose(
        p,
        t,
        look=0.3 * _side(mirrored) * _wave(t, 5.3),
        look_y=-0.45 - 0.5 * height,
        squash=0.05 * push - 0.012 * reach,
        stretch=0.02 * reach,
        calm=0.3,
    )


def bubbles(p: float, t: float, mirrored: bool) -> Pose:
    """Breathes in, blows, and follows the big bubble past her cheek and up
    over her head; then the next one."""
    u = (t / BUBBLE) % 1.0
    inhale = bump((u + 0.2) % 1.0, 0.0, 0.2)
    blow = bump(u, 0.0, 0.2)
    follow = smoothstep((u - 0.1) / 0.55) * (1.0 - smoothstep((u - 0.76) / 0.12))
    return _pose(
        p,
        t,
        look=_side(mirrored) * (0.6 - 0.25 * follow),
        look_y=0.5 - 1.35 * follow,
        squash=0.035 * blow - 0.025 * inhale,
        stretch=0.035 * inhale + 0.02 * follow,
        calm=0.5,
    )


def paper_plane(p: float, t: float, mirrored: bool) -> Pose:
    """Follows the glide round and round: wide past her on the near side, up
    over her head on the far one, with a lean into each swoop."""
    angle = _TAU * t / PLANE_LAP
    angle += 0.22 * math.sin(angle)
    near = math.sin(angle)
    return _pose(
        p,
        t,
        look=0.85 * _side(mirrored) * math.cos(angle),
        look_y=0.75 * near,
        squash=0.022 * near,
        stretch=0.012 - 0.022 * near,
        calm=0.4,
    )


# -- quiet little rituals -----------------------------------------------------------


def plant(p: float, t: float, mirrored: bool) -> Pose:
    """Leans over to water it, watches it perk up and stands a bit taller
    herself, delighted at the flower, and gives it a drop more."""
    pour = _held(p, 0.13, 0.38, 0.05) + _held(p, 0.63, 0.83, 0.05)
    grow = smoothstep((p - 0.33) / 0.12) - 0.6 * _held(p, 0.62, 0.84, 0.05)
    flower = bump(p, 0.49, 0.6)
    return _pose(
        p,
        t,
        look=_side(mirrored) * 0.6,
        look_y=0.6 - 0.3 * grow,
        squash=0.032 * pour - 0.02 * flower,
        stretch=-0.015 * pour + 0.03 * grow + 0.025 * flower,
    )


def nightcap(p: float, t: float, _mirrored: bool) -> Pose:
    """Nods off twice (sinks slowly, catches herself), sleeps deeply, starts
    awake at nothing, looks round, and drowses on."""
    sink = _nod_off(p, 0.08, 0.17) + _nod_off(p, 0.17, 0.27)
    asleep = _held(p, 0.29, 0.76, 0.05)
    startle = bump(p, 0.77, 0.83)
    round_ = bump(p, 0.82, 0.88) - bump(p, 0.87, 0.94)
    shut = 0.29 < p < 0.77 or 0.135 < p < 0.165 or 0.235 < p < 0.265 or p > 0.95
    return _pose(
        p,
        t,
        look=0.5 * round_,
        look_y=0.4 * (1.0 - asleep) * (1.0 - startle),
        squash=0.035 * sink + 0.025 * asleep + 0.035 * _wave(t, 5.0) * asleep - 0.04 * startle,
        stretch=-0.03 * sink - 0.03 * asleep + 0.055 * startle,
        eyes="closed" if shut else ("wide" if 0.775 < p < 0.82 else "open"),
        calm=1.0 - asleep,  # the slow sleeping breath replaces the waking one
    )


def _nod_off(p: float, start: float, end: float) -> float:
    """Sinks over most of [start, end] and comes back up much quicker."""
    x = clamp01((p - start) / (end - start))
    return smoothstep(x / 0.75) * (1.0 - smoothstep((x - 0.8) / 0.2))


def telescope(p: float, t: float, mirrored: bool) -> Pose:
    """Leans in and pans slowly across the sky, finds something, stays on it."""
    side = _side(mirrored)
    lean = _held(p, 0.1, 0.9, 0.05)
    pan = smoothstep((p - 0.18) / 0.38)
    found = bump(p, 0.56, 0.62)
    return _pose(
        p,
        t,
        look=side * (0.25 + 0.5 * pan),
        look_y=-0.35 - 0.4 * pan,
        squash=0.02 * lean - 0.03 * found,
        stretch=0.02 * lean + 0.035 * found,
        eyes="wide" if 0.57 < p < 0.62 else "open",
        calm=0.6,  # hold still, or the stars shake
    )


def clock(p: float, t: float, mirrored: bool) -> Pose:
    """Checks the time, taps along with a few seconds, and nods: not long now."""
    side = _side(mirrored)
    check = _held(p, 0.08, 0.6, 0.05)
    tap = _pulse(t, 1.0, 0.35) * _held(p, 0.25, 0.6, 0.05)
    nod = bump(p, 0.68, 0.77) + bump(p, 0.78, 0.87)
    return _pose(
        p,
        t,
        look=0.6 * side * check,
        look_y=-0.1 * check + 0.5 * nod,
        squash=0.018 * tap + 0.025 * nod,
        stretch=0.02 * check,
    )
