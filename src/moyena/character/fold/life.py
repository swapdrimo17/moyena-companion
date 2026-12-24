"""What FOLD does while she does nothing. No Qt.

Four things that never stop, each on a clock of its own so that no two
moments look alike:

* breath: in quickly, out slowly, a short rest; no two of the same depth
* gaze: the eyes jump and then hold still, as eyes do; the head follows a
  larger look a moment later (its spring is slower than theirs)
* weight: she stands on one leg, then after a while on the other, and the
  shoulders and head lean the other way to keep her balance
* moments: small things she does for nobody, a few seconds long and well
  apart: a tap of the foot, a hand on her button, a long sigh. None of them
  comes back while it is among the last few

A ``Mood`` colours all four and fades by itself: after a leap she breathes
faster and stands taller for a while; at night she sinks a little and her
lids get heavy. It is a mood of the character's own. It says nothing about
the user and nothing about them feeds it but the hour.

Hushed (quiet or calm mode, a call, a locked screen) leaves only breathing
and blinking, the rule for every skin.
"""

from __future__ import annotations

import math
import random
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

from moyena.appearance.expressions import blink_closure
from moyena.character.fold.pose import FoldPose
from moyena.character.fold.stage import Score, Stage, Take, arc, gate, pulse, ramp
from moyena.character.pose import clamp01, smoothstep

REST_BREATH = 3.7  # seconds, calm and awake
SLEEP_BREATH = 5.6
# Seconds of plain standing between two moments: mostly these, and one time in
# four a long quiet spell.
MOMENT_GAP = (4.0, 9.5)
LONG_GAP = (13.0, 24.0)
SHIFT_SECONDS = (0.9, 1.4)  # to bring her weight onto the other leg
STANCE_GAP = (7.0, 17.0)
RECENT_MOMENTS = 3


@dataclass(slots=True)
class Mood:
    """Two feelings that fade and one that follows the night."""

    energy: float = 0.0  # after moving about: 0 calm, 1 out of breath
    warmth: float = 0.0  # after something nice
    drowsy: float = 0.0

    ENERGY_FADES = 7.0
    WARMTH_FADES = 24.0

    def feel(self, *, energy: float = 0.0, warmth: float = 0.0) -> None:
        self.energy = clamp01(max(self.energy, energy))
        self.warmth = clamp01(max(self.warmth, warmth))

    def step(self, dt: float, drowsy: float) -> None:
        self.energy *= math.exp(-dt / self.ENERGY_FADES)
        self.warmth *= math.exp(-dt / self.WARMTH_FADES)
        self.drowsy += (drowsy - self.drowsy) * (1.0 - math.exp(-dt / 4.0))


class Breath:
    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._phase = rng.random()
        self._pace = 1.0
        self._depth = 1.0
        self._sigh = False
        self.sighing = False  # the breath under way is a sigh
        self.value = 0.0  # 0 empty, 1 a normal breath, more for a sigh

    def sigh(self) -> None:
        """The next breath is a long, deep one."""
        self._sigh = True

    def step(self, dt: float, mood: Mood, *, asleep: bool) -> float:
        period = SLEEP_BREATH if asleep else REST_BREATH * (1.0 + 0.25 * mood.drowsy)
        period *= self._pace / (1.0 + 0.85 * mood.energy)
        self._phase += dt / period
        if self._phase >= 1.0:
            self._phase %= 1.0
            self._pace = self._rng.uniform(0.9, 1.14)
            self._depth = self._rng.uniform(0.85, 1.12) * (1.0 + 0.5 * mood.energy)
            if asleep:
                self._depth *= 1.5
            self.sighing = self._sigh
            if self._sigh:
                self._sigh, self._pace, self._depth = False, 1.25, 2.1
        p = self._phase
        shape = smoothstep(p / 0.38) * (1.0 - smoothstep((p - 0.43) / 0.47))
        self.value = shape * self._depth
        return self.value


class Lids:
    """Blinks. More when she looks somewhere else, slower when she is tired."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._start: float | None = None
        self._length = 0.15
        self._next = 1.5
        self._again = False
        self._t = 0.0
        self.count = 0

    @property
    def due(self) -> bool:
        """A blink is under way or about to begin."""
        return self._start is not None or self._next - self._t < 0.12

    def _draw(self, drowsy: float) -> None:
        self._next = self._t + self._rng.uniform(2.4, 6.4) * (1.0 - 0.25 * drowsy)

    def blink(self, drowsy: float = 0.0) -> None:
        if self._start is None:
            self._start = self._t
            self._length = 0.15 + 0.16 * drowsy
            self.count += 1

    def step(self, dt: float, drowsy: float, *, shut: bool) -> float:
        self._t += dt
        if shut:  # the eyes are closed already
            self._start = None
            self._draw(drowsy)
            return 0.0
        if self._start is None and self._t >= self._next:
            self.blink(drowsy)
            self._again = self._rng.random() < 0.16
        if self._start is None:
            return 0.0
        x = (self._t - self._start) / self._length
        if x < 1.0:
            return blink_closure(x)
        self._start = None
        self._draw(drowsy)
        if self._again:
            self._again, self._next = False, self._t + 0.07
        return 0.0


class Gaze:
    """Where she looks when nothing asks for her eyes: mostly ahead, at the
    user, with the tiny corrections of a living eye, and now and then away."""

    AWAY: tuple[tuple[float, float], ...] = (
        (5.0, -0.5),
        (-5.0, -0.5),
        (4.0, -3.0),
        (-4.0, -3.0),
        (3.4, 2.4),
        (-3.4, 2.4),
    )

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self.x = self.y = 0.0
        self._left = 1.0
        self._away = False
        self.jumped = False  # a large look began in this step

    def centre(self) -> None:
        self.x = self.y = 0.0
        self._left, self._away = 1.2, False

    def step(self, dt: float, mood: Mood) -> None:
        self.jumped = False
        self._left -= dt
        if self._left > 0.0:
            return
        rng = self._rng
        curious = 0.24 * (1.0 - 0.6 * mood.drowsy)
        if not self._away and rng.random() < curious:
            self._away = self.jumped = True
            self.x, self.y = rng.choice(self.AWAY)
            self.x += rng.uniform(-0.8, 0.8)
            self._left = rng.uniform(0.7, 2.2)
            return
        self.jumped, self._away = self._away, False
        self.x = rng.uniform(-0.7, 0.7)
        self.y = rng.uniform(-0.4, 0.5) + 1.1 * mood.drowsy
        self._left = rng.uniform(0.7, 2.8) * (1.0 + 0.6 * mood.drowsy)


# -- moments -------------------------------------------------------------------------


def _smile(s: Stage) -> None:
    """Something pleasant crosses her mind."""
    w = gate(s.u, 0.1, s.length, 0.3, 0.5)
    s.pose.head += 4.5 * w * s.take.side
    s.pose.y -= 0.8 * w
    if 0.35 < s.u < s.length - 0.55:
        s.eyes = "joy"


def _wonder(s: Stage) -> None:
    """Head to one side: a question she keeps to herself."""
    w = gate(s.u, 0.0, s.length, 0.35, 0.6)
    s.pose.head += (9.0 if s.take.side > 0 else -7.0) * w
    s.pose.look, s.pose.look_y = 3.6 * w * s.take.side, -2.6 * w
    s.eye_scale = 1.0 + 0.06 * w


def _button(s: Stage) -> None:
    """Looks down, sets her button straight, gives it two pats."""
    w = gate(s.u, 0.35, s.length - 0.2, 0.4, 0.5)
    pats = pulse(s.u, 1.25, 0.08) + 0.8 * pulse(s.u, 1.6, 0.08)
    s.hands(None, (10.0 + 3.0 * pats, 128.0 - 2.0 * pats), w)
    down = gate(s.u, 0.0, s.length - 0.5, 0.2, 0.3)
    s.pose.look, s.pose.look_y = 2.2 * down, 4.6 * down
    s.pose.head += 5.0 * down
    s.pose.head_y += 1.6 * down
    if s.u > s.length - 0.75:
        s.eyes = "joy"


def _clasp(s: Stage) -> None:
    """Hands folded in front, a slow sway."""
    w = gate(s.u, 0.0, s.length, 0.7, 0.8)
    s.hands((-5.0, 146.0), (7.0, 147.5), w)
    sway = math.sin(math.tau * s.u / 3.1) * w * s.take.side
    s.pose.x += 1.9 * sway
    s.pose.torso += 1.6 * sway
    s.pose.head -= 1.4 * sway
    down = gate(s.u, 0.33 * s.length, 0.33 * s.length + 1.1, 0.1, 0.15)
    s.pose.look_y += 3.6 * down  # a glance at her own hands
    s.pose.head_y += 0.9 * down


def _ponder(s: Stage) -> None:
    """A mitten to her chin, her eyes up in a corner. Either that... or that.
    Yes, that."""
    d, end = s.take.side, s.length
    w = gate(s.u, 0.1, end - 0.7, 0.5, 0.45)
    turn = ramp(s.u, 0.46 * end, 0.45)
    taps = pulse(s.u, 1.3, 0.07) + pulse(s.u, 1.56, 0.07) + pulse(s.u, 0.46 * end + 0.9, 0.08)
    chin = (d * (3.0 - 3.0 * turn), 116.0 - 1.6 * taps)
    rest = (-d * 9.0, 142.0)  # the other hand holds the elbow up
    s.hands(chin if d < 0 else rest, rest if d < 0 else chin, w)
    s.pose.look += 3.6 * d * w * (1.0 - 1.9 * turn)
    s.pose.look_y -= 3.4 * w * (1.0 - 0.4 * turn)
    s.pose.head += d * w * (5.5 - 9.5 * turn)
    s.pose.torso += 1.6 * d * w * (1.0 - 1.6 * turn)
    s.pose.x += 2.4 * d * w * (1.0 - 1.7 * turn)
    nod = pulse(s.u, end - 0.85, 0.12) + 0.6 * pulse(s.u, end - 0.5, 0.11)
    s.pose.head_y += 2.6 * nod
    if s.u > end - 0.9:
        s.eyes = "joy"


def _toes(s: Stage) -> None:
    """Taps one foot, three or four times, then stops herself."""
    beats = 3 + (s.take.dice[0] > 0.6)
    w = gate(s.u, 0.0, s.length, 0.3, 0.4)
    tap = sum(arc(s.u, 0.45 + 0.36 * i, 0.69 + 0.36 * i) for i in range(beats))
    if s.take.side > 0:
        s.pose.rfa -= 15.0 * tap
        s.pose.rfx += 1.5 * w
    else:
        s.pose.lfa += 15.0 * tap
        s.pose.lfx -= 1.5 * w
    s.pose.x -= 2.0 * w * s.take.side  # the weight goes to the other leg
    s.pose.head += 1.2 * tap
    glance = gate(s.u, 0.3, 1.3, 0.1, 0.1)
    s.pose.look, s.pose.look_y = 2.0 * glance * s.take.side, 4.0 * glance


def _sigh(s: Stage) -> None:
    """A deep breath, shoulders up, and everything let go. The breath itself
    is ``Breath.sigh``: this is what the rest of her does with it."""
    up, down = gate(s.u, 0.0, 2.2, 1.6, 0.45), gate(s.u, 2.0, s.length, 0.6, 0.9)
    s.pose.y -= 1.2 * up - 2.2 * down
    s.pose.ly -= 2.6 * up - 1.6 * down
    s.pose.ry -= 2.6 * up - 1.6 * down
    s.pose.head -= 2.0 * up
    s.pose.head_y += 2.2 * down
    s.lids = 0.42 * down


def _rock(s: Stage) -> None:
    """Up on the toes and back on the heels, twice, for the feel of it."""
    w = gate(s.u, 0.0, s.length, 0.5, 0.7)
    r = math.sin(math.tau * s.u / 1.5) * w
    s.pose.y -= 1.9 * max(r, 0.0)
    s.pose.x += 1.6 * r
    s.pose.torso += 1.8 * r
    back, up = max(-r, 0.0), max(r, 0.0)
    s.pose.lfa += 5.0 * back - 6.0 * up  # her left shoe is the mirror image
    s.pose.rfa -= 5.0 * back - 6.0 * up
    s.pose.lfy += 1.0 * up
    s.pose.rfy += 1.0 * up
    s.pose.ly += 1.4 * r
    s.pose.ry += 1.4 * r


def _follow(s: Stage) -> None:
    """Watches something small drift past, up there. A speck of dust, perhaps."""
    w = gate(s.u, 0.0, s.length, 0.12, 0.15)
    across = (2.0 * ramp(s.u, 0.2, s.length - 0.9) - 1.0) * s.take.side
    s.pose.look = 6.0 * across * w
    s.pose.look_y = (-3.4 + 1.6 * math.sin(3.0 * s.u)) * w
    s.pose.head += 5.0 * across * gate(s.u, 0.2, s.length, 0.4, 0.5)
    s.pose.head_y -= 1.0 * w


def _wobble(s: Stage) -> None:
    """Her balance slips for a moment; an arm goes out and she has it again."""
    slip = arc(s.u, 0.15, 0.75)
    back = arc(s.u, 0.7, 1.2)
    side = s.take.side
    s.pose.torso += side * (6.0 * slip - 2.2 * back)
    s.pose.x += side * (2.6 * slip - 0.8 * back)
    s.pose.head -= side * 6.5 * slip
    if side > 0:
        s.pose.lx -= 13.0 * slip
        s.pose.ly -= 14.0 * slip
        s.pose.lfy += 2.6 * slip
    else:
        s.pose.rx += 13.0 * slip
        s.pose.ry -= 14.0 * slip
        s.pose.rfy += 2.6 * slip
    if slip > 0.25:
        s.eye_scale = 1.12
    s.pose.look *= 1.0 - slip
    if 1.3 < s.u < 1.95:  # did anyone see that?
        s.pose.look = -4.0 * side
    s.blink = s.at(1.35)


@dataclass(frozen=True, slots=True)
class Moment:
    id: str
    score: Score
    seconds: tuple[float, float]
    weight: Callable[[Mood], float]
    eyes: bool = True  # it looks somewhere; else her gaze goes on by itself


MOMENTS: tuple[Moment, ...] = (
    Moment("smile", _smile, (1.7, 2.3), lambda m: 0.6 + 1.8 * m.warmth, eyes=False),
    Moment("wonder", _wonder, (1.9, 3.0), lambda m: 1.0 - 0.6 * m.drowsy),
    Moment("button", _button, (2.6, 3.0), lambda m: 0.7),
    Moment("ponder", _ponder, (4.6, 6.2), lambda m: 0.9 * (1.0 - 0.6 * m.drowsy)),
    Moment("clasp", _clasp, (5.0, 8.0), lambda m: 0.9, eyes=False),
    Moment("toes", _toes, (2.0, 2.4), lambda m: 0.7 * (1.0 - 0.8 * m.drowsy)),
    Moment("sigh", _sigh, (4.4, 4.8), lambda m: 0.4 + 1.4 * m.drowsy + 0.8 * m.energy, eyes=False),
    Moment("rock", _rock, (3.0, 3.6), lambda m: 0.6 * (1.0 - 0.8 * m.drowsy), eyes=False),
    Moment("follow", _follow, (2.8, 3.8), lambda m: 0.7 * (1.0 - 0.5 * m.drowsy)),
    Moment("wobble", _wobble, (2.0, 2.2), lambda m: 0.3 + 0.4 * m.energy + 0.3 * m.drowsy),
)


class Life:
    """The layer under everything else: gives the pose she has by herself."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self.mood = Mood()
        self.breath = Breath(rng)
        self.lids = Lids(rng)
        self.gaze = Gaze(rng)
        self._stance = 0.0  # -1 on her left leg, 1 on her right
        self._stance_from = self._stance_to = 0.0
        self._shift = 1.0  # how far the weight has gone over, 0 to 1
        self._shift_seconds = 1.0
        self._stance_left = rng.uniform(3.0, 8.0)
        self._gap = rng.uniform(2.5, 5.0)
        self.moment: Moment | None = None
        self._next: Moment | None = None  # chosen, and waiting for its breath
        self._take = Take()
        self._u = 0.0
        self._length = 1.0
        self._recent: deque[str] = deque(maxlen=RECENT_MOMENTS)

    def rest(self) -> None:
        """Drop the moment under way: something else needs her now."""
        self.moment = self._next = None
        self._gap = max(self._gap, self._rng.uniform(1.6, 4.0))

    def _next_moment(self) -> Moment:
        open_ = [m for m in MOMENTS if m.id not in self._recent]
        weights = [max(m.weight(self.mood), 0.01) for m in open_]
        return self._rng.choices(open_, weights)[0]

    def play(self, moment: Moment) -> None:
        self.moment, self._u = moment, 0.0
        self._length = self._rng.uniform(*moment.seconds)
        self._take = Take.draw(self._rng)
        if moment.score is _toes and abs(self._stance) > 0.3:
            # Only the foot without her weight on it can tap.
            self._take = replace(self._take, side=-math.copysign(1.0, self._stance))
        self._recent.append(moment.id)

    def step(
        self, dt: float, *, busy: bool, hushed: bool, asleep: bool, drowsy: float
    ) -> tuple[Stage, float]:
        """Advance ``dt`` seconds. Returns the stage as she stands by herself
        and the breath (0 to about 1). ``busy``: a performance has her hands
        and eyes, so only the breath goes on underneath it."""
        rng, mood = self._rng, self.mood
        mood.step(dt, drowsy)
        b = self.breath.step(dt, mood, asleep=asleep)
        still = busy or hushed or asleep
        if still:
            self.moment = None
        if hushed or asleep:
            self.gaze.centre()
            self._stand_on(0.0)
        else:
            self._stance_left -= dt
            if self._stance_left <= 0.0 and not busy and self.moment is None:
                self._stance_left = rng.uniform(*STANCE_GAP)
                other = [s for s in (-1.0, 0.0, 1.0) if abs(s - self._stance) > 0.5]
                self._stand_on(rng.choice(other) * rng.uniform(0.8, 1.15))
            if not busy and (self.moment is None or not self.moment.eyes):
                self.gaze.step(dt, mood)
                if self.gaze.jumped and rng.random() < 0.4:
                    self.lids.blink(mood.drowsy)
        self._shift = min(1.0, self._shift + dt / self._shift_seconds)
        gone = smoothstep(self._shift)
        self._stance = self._stance_from + (self._stance_to - self._stance_from) * gone
        stage = Stage(self._standing(b, 0.25 if busy else 1.0))
        if not still:
            self._step_moment(dt, stage)
        return stage, b

    def _stand_on(self, stance: float) -> None:
        if stance != self._stance_to:
            self._stance_from, self._stance_to, self._shift = self._stance, stance, 0.0
            self._shift_seconds = self._rng.uniform(*SHIFT_SECONDS)

    def _step_moment(self, dt: float, stage: Stage) -> None:
        if self.moment is None:
            self._gap -= dt
            if self._gap > 0.0:
                return
            if self._next is None:
                self._next = self._next_moment()
                if self._next.score is _sigh:
                    self.breath.sigh()
            if self._next.score is _sigh and not self.breath.sighing:
                return  # it begins where that breath begins
            self.play(self._next)
            self._next = None
        assert self.moment is not None
        stage.before, self._u = self._u if self._u else -1.0, self._u + dt
        stage.u, stage.length, stage.take = self._u, self._length, self._take
        self.moment.score(stage)
        if self._u >= self._length:
            self.moment = None
            gap = LONG_GAP if self._rng.random() < 0.25 else MOMENT_GAP
            self._gap = self._rng.uniform(*gap) * (1.0 + 0.7 * self.mood.drowsy)

    def _standing(self, b: float, free: float) -> FoldPose:
        """Rest, breath, weight and gaze. ``free`` scales the last two."""
        s, mood = self._stance * free, self.mood
        look, look_y = self.gaze.x * free, self.gaze.y * free
        tired = mood.drowsy
        bounce = 1.0 + 0.4 * mood.energy
        # On the way over the knees give a little and the free foot is set anew.
        way = math.copysign(1.0, self._stance_to - self._stance_from) * free
        over = math.sin(math.pi * self._shift) * abs(way)
        # The head follows the hips a moment later.
        late = smoothstep(self._shift * 1.25 - 0.25)
        h = (self._stance_from + (self._stance_to - self._stance_from) * late) * free
        return FoldPose(
            x=4.4 * s,
            y=-1.25 * b * bounce + 1.4 * tired - 1.0 * mood.energy + 1.0 * over,
            torso=-2.4 * s,
            chest=2.0 * b - 1.0,
            head=-4.0 + 2.8 * h + 0.75 * look + 0.5 * b + 1.5 * tired,
            head_x=0.32 * look,
            head_y=-1.0 * b * bounce + 0.35 * look_y + 2.4 * tired,
            lx=-37.0 - 0.7 * b + (6.0 * -s if s < 0 else 0.0),
            ly=150.0 - 0.7 * b + 1.0 * tired,
            rx=38.0 + 0.7 * b - (4.0 * s if s > 0 else 0.0),
            ry=150.0 - 0.7 * b + 1.0 * tired,
            lfx=-19.0 - (1.6 * s if s > 0 else 0.0),
            lfy=1.5 * over if way > 0 else 0.0,
            lfa=-3.0 * s if s > 0 else 0.0,
            rfx=19.0 - (1.6 * s if s < 0 else 0.0),
            rfy=1.5 * over if way < 0 else 0.0,
            rfa=-3.0 * s if s < 0 else 0.0,
            look=look,
            look_y=look_y,
        )
