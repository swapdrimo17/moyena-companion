"""How FOLD walks: footsteps first, and a body that follows them. No Qt.

A walk is planned as footprints on the ground, each with the moment the foot
leaves it and the moment the other one lands. Everything else is worked out
from that:

* a planted foot turns over its heel, stands flat, then turns over its ball,
  and the point it stands on does not move by a hair;
* a swinging foot travels a curve that starts and ends where those left off;
* the pelvis passes over each foot in turn, and hangs as high as the legs that
  carry it allow;
* shoulders, arms and head follow the pelvis, each a little later.

``Walk.sample`` is a function of time and nothing else, so 24 and 60 frames a
second, slow motion and a test all see the same walk. The variation from step
to step is drawn when the walk is planned.

Distances are reference units, along the screen. ``facing`` is 1 to the right.
"""

from __future__ import annotations

import bisect
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from moyena.character.fold.pose import HIP
from moyena.character.fold.skeleton import (
    ANKLE,
    BALL,
    FOREARM,
    HEEL,
    HIP_WIDTH,
    HIP_Y,
    SOLE,
    UPPER_ARM,
    ArmGoal,
    FootGoal,
    ankle_over,
    turned,
)
from moyena.character.pose import clamp01, smoothstep

__all__ = ["BRISK", "EASY", "STROLL", "Gait", "Pace", "Walk"]

STAND = 19.0  # her feet are this far to either side when she stands
WALK_YAW = 62.0  # three quarters: we see where she goes, and still her face
HIP_YAW = 86.0  # but her legs go where she is going
HEAD_YAW = 46.0
PELVIS, SHOULDERS = 5.0, -11.0  # degrees they turn with each step, one against the other
TRACK = 4.5  # each foot keeps to its own line, this far from the middle

DOUBLE = 0.24  # share of a step with both feet down
HALF = DOUBLE / 2.0
FLAT = 0.18  # after landing: the sole is down
HEEL_OFF = 0.70  # and the heel comes up again
STRIKE, PUSH = -17.0, 38.0  # degrees of the foot as it lands and as it leaves

PIVOT = 0.32  # seconds a foot takes to turn on its heel before a walk, and after it
ROLLS = 0.17  # and to come up on its ball, out of standing
GLANCE = 0.42  # seconds she looks before anything else moves
SHIFT = 0.42  # and lets her weight sink onto one leg
READY = 15.0  # where a foot points, nearly at us, as she sets off or arrives
CHANGES = 0.4  # seconds the upper body takes over to another plan
SETTLE = 1.0  # from the last footfall to complete rest
LONGEST = 42.55  # hip to ankle, just short of a locked knee


@dataclass(frozen=True, slots=True)
class Pace:
    """How she walks. Length and rhythm change together, as they do in people."""

    step: float
    seconds: float
    lean: float
    swing: float  # of the arms, degrees
    bounce: float


EASY = Pace(22.0, 0.58, 2.2, 18.0, 0.9)
STROLL = Pace(27.0, 0.52, 3.2, 25.0, 1.1)
BRISK = Pace(32.0, 0.44, 5.0, 33.0, 1.3)


@dataclass(frozen=True, slots=True)
class Print:
    """A foot standing flat: the place under its ankle, and where it points."""

    x: float
    z: float
    yaw: float


@dataclass(frozen=True, slots=True)
class Footstep:
    side: int
    lift: float
    land: float
    start: Print
    to: Print
    push: float  # degrees of heel when it leaves
    strike: float  # and of toe when it lands
    height: float  # how far it clears the ground
    seconds: float  # the length of the step it belongs to
    settles: float | None = None  # where it turns to on its heel once it is down


@dataclass(frozen=True, slots=True)
class Gait:
    """Her whole body at one moment of a walk. ``w`` says how much of the
    upper body belongs to the walk; the rest is still her standing self."""

    x: float
    y: float
    z: float
    yaw: float
    hips: float
    twist: float
    lean: float
    list: float
    feet: tuple[FootGoal, FootGoal]
    arms: tuple[ArmGoal, ArmGoal]
    w: float
    head: float
    head_yaw: float
    head_x: float
    head_y: float
    look: float
    planted: tuple[bool, bool]
    speed: float = 0.0
    legs: float = 1.0  # like ``w``, for how she holds the pelvis: earlier, and longer


# -- curves ---------------------------------------------------------------------------


class Spline:
    """A curve through its keys with no jump in speed or acceleration, at rest
    at both ends."""

    def __init__(self, keys: Sequence[tuple[float, float]]) -> None:
        self.t = [t for t, _ in keys]
        self.x = [x for _, x in keys]
        self.v = self._speeds()

    def _speeds(self) -> list[float]:
        t, x, n = self.t, self.x, len(self.t)
        # The usual tridiagonal system for the speed at each key.
        c, d = [0.0] * n, [0.0] * n
        for i in range(1, n - 1):
            h0, h1 = t[i] - t[i - 1], t[i + 1] - t[i]
            a, b, e = 1.0 / h0, 2.0 / h0 + 2.0 / h1, 1.0 / h1
            r = 3.0 * ((x[i] - x[i - 1]) / h0**2 + (x[i + 1] - x[i]) / h1**2)
            m = b - a * c[i - 1]
            c[i], d[i] = e / m, (r - a * d[i - 1]) / m
        v = [0.0] * n
        for i in range(n - 2, 0, -1):
            v[i] = d[i] - c[i] * v[i + 1]
        return v

    def at(self, t: float) -> tuple[float, float]:
        """(value, speed)"""
        if t <= self.t[0]:
            return self.x[0], 0.0
        if t >= self.t[-1]:
            return self.x[-1], 0.0
        i = bisect.bisect_right(self.t, t) - 1
        return hermite(t - self.t[i], self.t[i + 1] - self.t[i], self.x[i : i + 2], self.v[i:])


def hermite(t: float, h: float, x: Sequence[float], v: Sequence[float]) -> tuple[float, float]:
    u = t / h
    a, b = x[1] - x[0], h
    p = 3.0 * a - b * (2.0 * v[0] + v[1])
    q = -2.0 * a + b * (v[0] + v[1])
    return (
        x[0] + u * (b * v[0] + u * (p + u * q)),
        v[0] + u * (2.0 * p + 3.0 * q * u) / h,
    )


class Ramps:
    """A value that eases from one level to the next at given times."""

    def __init__(self, first: float = 0.0) -> None:
        self.first = first
        self.moves: list[tuple[float, float, float]] = []

    def to(self, level: float, start: float, seconds: float) -> None:
        self.moves.append((start, seconds, level))

    def at(self, t: float) -> float:
        value = last = self.first
        for start, seconds, level in self.moves:
            if t <= start:
                break
            value += (level - last) * smoothstep(min((t - start) / seconds, 1.0))
            last = level
        return value


# How high the sole is over the ground through a swing: up at once, low past
# the standing foot, a little up again before it reaches.
_CLEAR = ((0.0, 0.0), (0.26, 1.0), (0.58, 0.46), (0.84, 0.5), (1.0, 0.0))
_CLEARANCE = Spline(_CLEAR)


# -- planning -------------------------------------------------------------------------


@dataclass(slots=True)
class Leg:
    """One stretch in one direction, from standing to standing."""

    x: float
    facing: int
    begin: float  # when the first foot leaves the ground
    lands: list[float]  # footfalls: when
    places: list[float]  # and how far along
    pace: Pace
    opens: float = 0.0  # when the last foot lands beside the other
    turns: bool = False  # she goes straight on the other way
    glance: float | None = None

    @property
    def goal(self) -> float:
        return self.x + self.facing * (self.places[-1] - STAND)


def step_count(distance: float, step: float) -> int:
    """An even number: she sets off with one foot and arrives on the other."""
    return max(2, 2 * round(distance / step / 2.0 + 0.4))


def _shares(n: int) -> list[float]:
    """The first steps grow, the last ones shrink."""
    share = [1.0] * n
    share[0] = 0.64
    if n >= 4:
        share[1] = 0.92
        share[-2] = 0.86
    share[-1] = 0.6
    return share


def plan_leg(
    x: float, target: float, begin: float, pace: Pace, rng: random.Random, *, slow: bool = False
) -> Leg:
    """The footfalls from ``x`` to ``target``, the first foot leaving at
    ``begin``. ``slow``: she has seen something and dawdles in the middle."""
    distance = abs(target - x)
    n = step_count(distance, pace.step)
    share = _shares(n)
    seconds = [pace.seconds] * n
    for i in range(1, n - 1):
        k = rng.uniform(0.96, 1.05)
        share[i] *= k
        seconds[i] *= 0.6 + 0.4 * k + rng.uniform(-0.015, 0.02)
    if slow and n >= 10:
        middle = rng.uniform(0.45, 0.6) * n
        for i in range(n):
            ease = math.exp(-(((i - middle) / 1.9) ** 2))
            share[i] *= 1.0 - 0.38 * ease
            seconds[i] *= 1.0 + 0.24 * ease
    seconds[0] *= 0.86  # from lift to landing: no double support before it
    seconds[-1] *= 1.08
    unit = distance / sum(share)
    lands, places, t, s = [], [], begin, STAND
    for i in range(n):
        t += seconds[i]
        s += share[i] * unit
        lands.append(t)
        places.append(s)
    return Leg(x, 1 if target >= x else -1, begin, lands, places, pace)


@dataclass(slots=True)
class _Carry:
    """What is left of the old motion after a change of plan: it dies away."""

    t: float
    x: float
    v: float
    y: float

    def at(self, t: float) -> tuple[float, float]:
        u = max(t - self.t, 0.0)
        fade = math.exp(-u / 0.11)
        return (self.x + (self.v + self.x / 0.11) * u) * fade, self.y * fade


@dataclass(frozen=True, slots=True)
class _Late:
    """How far a foot is from where a new plan would have it."""

    since: float
    until: float
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0

    def on(self, f: FootGoal, k: float) -> FootGoal:
        return FootGoal(
            f.x + self.x * k,
            f.y + self.y * k,
            f.z + self.z * k,
            f.yaw + self.yaw * k,
            f.pitch + self.pitch * k,
            f.toe,
        )


_ON_TIME = _Late(0.0, 1.0)


def _between(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


def _turned_over(a: Gait, b: Gait, w: float) -> Gait:
    """The upper body goes from plan ``a`` to plan ``b``; the feet and the
    weight are b's already."""
    arms = [
        ArmGoal(*(_between(getattr(p, k), getattr(q, k), w) for k in ArmGoal.__slots__))
        for p, q in zip(a.arms, b.arms, strict=True)
    ]

    def mixed(name: str) -> float:
        return _between(getattr(a, name), getattr(b, name), w)

    return replace(
        b,
        arms=(arms[0], arms[1]),
        yaw=mixed("yaw"),
        hips=mixed("hips"),
        twist=mixed("twist"),
        lean=mixed("lean"),
        list=mixed("list"),
        z=mixed("z"),
        w=mixed("w"),
        legs=mixed("legs"),
        look=mixed("look"),
        head=mixed("head"),
        head_yaw=mixed("head_yaw"),
        head_x=mixed("head_x"),
        head_y=mixed("head_y"),
    )


_NEAR = 4  # samples either side that the pelvis is smoothed over
_BELL = [1.0 + math.cos(math.pi * k / (_NEAR + 1)) for k in range(-_NEAR, _NEAR + 1)]
_BELL = [b / sum(_BELL) for b in _BELL]


class Walk:
    """One or more stretches, sampled at any time."""

    def __init__(self, start: float, legs: Sequence[Leg], *, carry: _Carry | None = None) -> None:
        self.start = start
        self.legs = list(legs)
        self._carry = carry
        self.steps: tuple[list[Footstep], list[Footstep]] = ([], [])
        self._first: tuple[Print, Print] = self._stand(self.legs[0].x)
        self._yaw, self._head = Ramps(), Ramps()
        self._look, self._w, self._go = Ramps(), Ramps(), Ramps()
        self._legs = Ramps()
        self._beats: list[tuple[float, int, float]] = []  # footfall, side, length of step
        keys = [(start, self.legs[0].x)]
        for leg in self.legs:
            self._lay(leg, keys)
        self.end = keys[-1][0]
        self.goal = self.legs[-1].goal
        self._x = Spline(keys)
        self._was: tuple[Walk, float] | None = None  # the plan before, and when it changed
        self._late: tuple[_Late, _Late] | None = None  # and what its feet were still doing
        self._beat_times = [b[0] for b in self._beats]
        self._wished: dict[int, float] = {}
        self._y: dict[int, float] = {}

    # -- laying it out ----------------------------------------------------------------

    @staticmethod
    def _stand(x: float) -> tuple[Print, Print]:
        return Print(x - STAND, 0.0, -90.0), Print(x + STAND, 0.0, 90.0)

    def _foot_now(self, side: int) -> Print:
        steps = self.steps[side > 0]
        if not steps:
            return self._first[side > 0]
        last = steps[-1]
        return last.to if last.settles is None else self._spun(last.to, last.settles)

    @staticmethod
    def _spun(p: Print, yaw: float) -> Print:
        """The same foot after turning on its heel."""
        x0, z0 = turned(0.0, HEEL, p.yaw)
        x1, z1 = turned(0.0, HEEL, yaw)
        return Print(p.x + x0 - x1, p.z + z0 - z1, yaw)

    def _lay(self, leg: Leg, keys: list[tuple[float, float]]) -> None:
        d, pace, x0 = leg.facing, leg.pace, leg.x
        first = leg.begin
        moving = any(e.turns and e.goal == x0 for e in self.legs)  # she came round without a stop
        if not moving:
            # The pressure goes back and out; the weight sinks onto the leg that stays.
            keys.append((first - SHIFT, x0))
            keys.append((first - 0.55 * SHIFT, x0 + 1.5 * d))
        keys.append((first, x0 + (6.0 if moving else 9.5) * d))

        # Eyes, head, then shoulders and hips.
        early = first - 0.2 if leg.glance is None else leg.glance
        if not moving:
            self._look.to(4.5 * d, early, 0.09)
            self._head.to(HEAD_YAW * d, early + 0.07, 0.42)
        if not moving:
            self._yaw.to(WALK_YAW * d, first - 0.34, 0.8)
        self._look.to(1.6 * d, first + 0.5, 0.2)
        self._w.to(1.0, first - 0.2, 0.62)
        self._legs.to(1.0, min(early, first - 0.4), 0.34)

        lift, before = first, leg.begin
        side = -d
        for i, (land, place) in enumerate(zip(leg.lands, leg.places, strict=True)):
            whole = land - before if i else pace.seconds
            last = i == len(leg.lands) - 1
            # Each foot keeps to its own line, but standing still both share one.
            to = Print(x0 + d * place, 0.0 if last else -side * d * TRACK, 90.0 * d)
            calm = i == 0 or last
            self.steps[side > 0].append(
                Footstep(
                    side,
                    lift,
                    land,
                    # Out of standing it has turned the way she goes before it leaves.
                    self._foot_now(side) if i else self._spun(self._foot_now(side), READY * d),
                    to,
                    24.0 if i == 0 else PUSH * min(1.0, 0.4 + 0.6 * pace.step / STROLL.step),
                    STRIKE * (0.6 if calm else 1.0),
                    6.0 if i == 0 else 4.2 + 0.05 * pace.step,
                    whole,
                )
            )
            self._beats.append((land, side, whole))
            behind = leg.places[i - 1] if i else STAND
            if not last:
                # Half-way between the feet while both carry her, over the foot
                # that stands half a step later.
                nxt = leg.lands[i + 1] - land
                ahead = leg.places[i + 1] - place
                keys.append((land, x0 + d * (behind + (0.5 - HALF * 1.1) * (place - behind))))
                keys.append((land + (0.5 + HALF) * nxt, x0 + d * (place - 0.015 * ahead)))
                lift = land + DOUBLE * nxt
            before, side = land, -side
        self._arrive(leg, keys)

    def _arrive(self, leg: Leg, keys: list[tuple[float, float]]) -> None:
        """She catches her weight on the front leg, brings the other round to
        stand, and comes back over both."""
        d, goal, fell = leg.facing, leg.goal, leg.lands[-1]
        beat = leg.pace.seconds
        lift = fell + 0.42 * beat
        leg.opens = lift + 0.4
        keys.append((fell, goal + 6.5 * d))
        keys.append((lift + 0.1, goal + 11.0 * d))
        side = -d
        stands = Print(goal + side * STAND, 0.0, side * 90.0)
        self.steps[side > 0].append(
            Footstep(
                side,
                lift,
                leg.opens,
                self._foot_now(side),
                self._spun(stands, -READY * d),
                20.0,
                0.0,
                3.6,
                beat,
                settles=stands.yaw,
            )
        )
        if leg.turns:
            # Eyes, head, body, in one go from this way to that: she never stops
            # half-way to face us.
            self._look.to(-4.5 * d, fell - 0.42, 0.12)
            self._head.to(-HEAD_YAW * d, fell - 0.34, 0.66)
            self._yaw.to(-WALK_YAW * d, fell - 0.16, 0.86)
            keys[-1] = (lift + 0.1, goal + 9.0 * d)
            keys.append((leg.opens, goal + 0.5 * d))
            return
        self._head.to(0.0, fell - 0.25, 0.5)
        self._look.to(0.0, fell - 0.3, 0.12)
        self._yaw.to(0.0, fell - 0.1, 0.62)
        self._w.to(0.0, fell + 0.1, 0.62)
        self._legs.to(0.0, leg.opens + 0.34, SETTLE - 0.4)
        keys.append((leg.opens, goal + 6.0 * d))
        keys.append((leg.opens + 0.34, goal - 0.7 * d))
        keys.append((leg.opens + SETTLE, goal))

    # -- the feet -----------------------------------------------------------------------

    @staticmethod
    def _roll(p: Print, pitch: float) -> FootGoal:
        """A foot on the ground: the point it turns over stays where it is."""
        along = BALL if pitch > 0.0 else HEEL
        px, pz = turned(0.0, along, p.yaw)
        ax, up, az = ankle_over(p.yaw, pitch)
        # On the ball the toes stay flat on the ground: the shoe bends.
        toe = 1.0 if pitch > 0.0 else 0.0
        return FootGoal(p.x + px + ax, SOLE - up, p.z + pz + az, p.yaw, pitch, toe)

    def _pitch_down(self, came: Footstep | None, goes: Footstep | None, t: float) -> float:
        """Of a foot on the ground: the toes come down, later the heel comes up."""
        if came is not None and came.strike < 0.0:
            u = (t - came.land) / (FLAT * came.seconds)
            if u < 1.0:
                return came.strike * (1.0 - u) ** 2 * (1.0 + 0.6 * u)
        if goes is not None:
            begin = goes.lift - (1.0 + DOUBLE - HEEL_OFF) * goes.seconds
            if came is None or came.to.yaw != goes.start.yaw:
                begin = goes.lift - ROLLS  # it has to turn on its heel first
            begin = max(begin, came.land + 0.02 if came is not None else begin)
            if t > begin:
                u = (t - begin) / (goes.lift - begin)
                return goes.push * u * u * (1.6 - 0.6 * u)
        return 0.0

    def _swing(self, step: Footstep, t: float) -> FootGoal:
        u = (t - step.lift) / (step.land - step.lift)
        a = self._roll(step.start, step.push)
        b = self._roll(step.to, step.strike)
        span = step.land - step.lift
        # It leaves with the speed the push gave it and is nearly still when it lands.
        go = step.to.x - step.start.x
        v0 = 0.55 * go / span
        x, _ = hermite(u * span, span, (a.x, b.x), (v0, 0.12 * go / span))
        z = a.z + (b.z - a.z) * smoothstep(u)
        if step.start.yaw != step.to.yaw:  # round the standing foot, on our side
            z += 7.0 * math.sin(math.pi * u)
        fall = 1.0 - smoothstep(u / 0.5)
        reach = smoothstep((u - 0.42) / 0.5)
        pitch = step.push * fall + step.strike * reach
        yaw = step.start.yaw + (step.to.yaw - step.start.yaw) * smoothstep(u * 1.12)
        # The lowest point of the shoe is what has to clear the ground.
        r = math.radians(pitch)
        soft = 0.12 * math.sin(math.pi * u)
        tip = (BALL - HEEL) / 2.0 * math.sqrt(math.sin(r) ** 2 + soft * soft)
        up = ANKLE * math.cos(r) + (BALL + HEEL) / 2.0 * math.sin(r) + tip
        up += step.height * _CLEARANCE.at(u)[0]
        return FootGoal(x, SOLE - up, z, yaw, pitch, 1.0 - smoothstep((u - 0.06) / 0.34))

    def foot(self, side: int, t: float) -> tuple[FootGoal, bool]:
        """(the foot, whether it is on the ground)"""
        steps = self.steps[side > 0]
        i = bisect.bisect_right(steps, t, key=lambda s: s.lift) - 1
        late, k = self._still_late(side, t)
        if i >= 0 and t < steps[i].land:
            foot = self._swing(steps[i], t)
            return (foot if k <= 0.0 else late.on(foot, k)), False
        came = steps[i] if i >= 0 else None
        goes = steps[i + 1] if i + 1 < len(steps) else None
        at = came.to if came is not None else self._first[side > 0]
        pitch, turning = self._pitch_down(came, goes, t), 0.0
        if came is not None and came.settles is not None:
            turning = min((t - came.land) / PIVOT, 1.0)
            at = self._spun(at, _between(at.yaw, came.settles, smoothstep(turning)))
        if goes is not None and goes.start.yaw != at.yaw and t > goes.lift - PIVOT - ROLLS:
            turning = min((t - goes.lift + PIVOT + ROLLS) / PIVOT, 1.0)
            at = self._spun(at, _between(at.yaw, goes.start.yaw, smoothstep(turning)))
        if pitch <= 0.0:
            pitch -= 7.0 * math.sin(math.pi * turning)  # the toes come off the floor
        if k > 0.0:
            at, pitch = self._spun(at, at.yaw + late.yaw * k), pitch + late.pitch * k
        return self._roll(at, pitch), True

    def _still_late(self, side: int, t: float) -> tuple[_Late, float]:
        """What a foot was doing when the plan changed, and how much of it is left."""
        if self._late is None:
            return _ON_TIME, 0.0
        late = self._late[side > 0]
        return late, 1.0 - smoothstep((t - late.since) / (late.until - late.since))

    def _catch_up(self, old: Walk, now: float) -> None:
        """The feet go on from where the old plan has them. One in the air has
        until it lands; one on the ground turns and rolls where it stands."""

        def late(side: int) -> _Late:
            a, (b, down) = old.foot(side, now)[0], self.foot(side, now)
            steps = self.steps[side > 0]
            times = [s.lift for s in steps] if down else [s.land for s in steps]
            until = min([t for t in times if t > now + 0.02] or [math.inf])
            if down:
                until = min(until, now + PIVOT)
            return _Late(
                now, until, a.x - b.x, a.y - b.y, a.z - b.z, a.yaw - b.yaw, a.pitch - b.pitch
            )

        self._late = (late(-1), late(1))

    # -- the pelvis ---------------------------------------------------------------------

    def _beat(self, t: float) -> tuple[int, float, float]:
        """(index of the last footfall, share of the step since, its length)"""
        i = bisect.bisect_right(self._beat_times, t) - 1
        if i < 0:
            return -1, 0.0, STROLL.seconds
        whole = self._beats[i][2]
        if i + 1 < len(self._beats):
            whole = self._beats[i + 1][0] - self._beats[i][0]
        return i, (t - self._beats[i][0]) / whole, whole

    def _busy(self, t: float) -> float:
        """0 standing, 1 in the middle of a stretch."""
        out = 0.0
        for leg in self.legs:
            up = smoothstep((t - leg.begin + 0.1) / 0.6)
            down = 1.0 - smoothstep((t - leg.lands[-1] + 0.1) / 0.55)
            out = max(out, min(up, down))
        return out

    def _pace(self, t: float) -> Pace:
        for leg in self.legs:
            if t < leg.opens + 0.2:
                return leg.pace
        return self.legs[-1].pace

    def _sway(self, t: float) -> tuple[float, float]:
        """(towards us, which hip hangs): the weight is over the foot that stands."""
        i, share, _ = self._beat(t)
        if i < 0:
            return 0.0, 0.0
        side = self._beats[i][1]
        over = math.sin(math.pi * min(share, 1.0))
        d = self._pace_facing(t)
        busy = self._busy(t)
        return -side * d * 2.3 * over * busy, -side * 3.0 * over * busy

    def _pace_facing(self, t: float) -> int:
        for leg in self.legs:
            if t < leg.opens:
                return leg.facing
        return self.legs[-1].facing

    def _twist(self, t: float) -> float:
        """The pelvis turns with the leg that swings forward: all the way over
        at every footfall. It gets there with the first step and lets go after
        the last."""
        for leg in self.legs:
            if leg.begin <= t < leg.lands[0]:
                u = (t - leg.begin) / (leg.lands[0] - leg.begin)
                return -leg.facing * smoothstep(u) * self._busy(t)
            if t < leg.begin:
                return 0.0  # standing, or come round and not yet off again
            if t < leg.opens:
                break
        i, share, _ = self._beat(t)
        if i < 0:
            return 0.0
        return self._beats[i][1] * math.cos(math.pi * min(share, 1.0)) * self._busy(t)

    def _wish(self, t: float) -> float:
        """How far the pelvis has to come down for the legs to reach."""
        x, (z, hang) = self._x.at(t)[0], self._sway(t)
        lean = math.radians(self._lean(t))
        c, s, below = math.cos(lean), math.sin(lean), HIP_Y - HIP
        yaw = self._yaw.at(t) * HIP_YAW / WALK_YAW
        yaw += PELVIS * self._twist(t) * self._pace_facing(t)
        most = 0.0
        for side in (-1, 1):
            foot, down = self.foot(side, t)
            if not down:
                continue
            hx, hz = turned(side * HIP_WIDTH, 0.0, yaw)
            dx, dz = foot.x - x - hx * c + below * s, foot.z - z - hz
            hip = HIP + hx * s + below * c + side * HIP_WIDTH * math.sin(math.radians(hang))
            flat = min(dx * dx + dz * dz, LONGEST * LONGEST)
            most = max(most, foot.y - hip - math.sqrt(LONGEST * LONGEST - flat))
        i, share, _ = self._beat(t)
        if i >= 0:
            # The knee takes the landing, then she rises over the straight leg.
            pace, busy = self._pace(t), self._busy(t)
            most = max(
                most, busy * pace.bounce * (1.0 + math.cos(math.tau * (min(share, 1.2) - 0.14)))
            )
        return most

    _RATE = 60.0

    def _low(self, i: int) -> float:
        """The lowest that the legs ask for around sample ``i``."""
        for n in range(i - _NEAR, i + _NEAR + 1):
            if n not in self._wished:
                self._wished[n] = self._wish(self.start + n / self._RATE)
        return max(self._wished[n] for n in range(i - _NEAR, i + _NEAR + 1))

    def _down(self, i: int) -> float:
        """How far down the pelvis is at sample ``i``: low enough for both legs
        at every moment, and smooth. A hard limit would show as a jerk of the
        knee. Worked out when it is needed: a plan is made between two frames,
        and most of a long one may never be walked."""
        i = min(max(i, 0), math.ceil((self.end - self.start) * self._RATE) + 1)
        if i not in self._y:
            self._y[i] = sum(
                b * self._low(i + k) for k, b in zip(range(-_NEAR, _NEAR + 1), _BELL, strict=True)
            )
        return self._y[i]

    def _height(self, t: float) -> float:
        at = max((t - self.start) * self._RATE, 0.0)
        i = int(at)
        # Catmull-Rom, so that the speed is smooth as well.
        before, a, b, after = (self._down(n) for n in range(i - 1, i + 3))
        return hermite(at - i, 1.0, (a, b), (0.5 * (b - before), 0.5 * (after - a)))[0]

    def pelvis(self, t: float) -> tuple[float, float, float]:
        """(x, how far down, speed along the screen)"""
        x, v = self._x.at(t)
        y = self._height(t)
        if self._carry is not None:
            dx, dy = self._carry.at(t)
            x, y = x + dx, y + dy
        return x, y, v

    # -- everything above it ------------------------------------------------------------

    def _arm(self, side: int, t: float, pace: Pace) -> ArmGoal:
        """Forward with the other leg. The elbow is later than the shoulder."""
        shoulder = -side * self._twist(t - 0.035)
        fore = -side * self._twist(t - 0.09)
        swing = pace.swing * (1.0 if side > 0 else 0.88)  # nobody swings both alike
        a = math.radians(-4.0 + swing * shoulder * (1.0 if shoulder > 0 else 0.86))
        bend = math.radians(27.0 + 0.45 * swing * fore)
        ahead = UPPER_ARM * math.sin(a) + FOREARM * math.sin(a + bend)
        down = UPPER_ARM * math.cos(a) + FOREARM * math.cos(a + bend)
        return ArmGoal(7.0 + 1.5 * max(shoulder, 0.0), down, ahead, 72.0)

    def _tilt(self, t: float) -> float:
        """The body leans into the way it is speeding up, and against a stop."""
        v = self._x.at(t)[1]
        dt = 0.09
        pull = (self._x.at(t + dt)[1] - self._x.at(t - dt)[1]) / (2.0 * dt)
        cruise = clamp01(abs(v) / 50.0)
        return math.copysign(self._pace(t).lean * cruise, v) + max(-5.0, min(5.0, 0.035 * pull))

    def _lean(self, t: float) -> float:
        return 0.5 * (self._tilt(t) + self._tilt(t - 0.05))

    def sample(self, t: float) -> Gait:
        now = self._sample(t)
        if self._was is None:
            return now
        old, since = self._was
        w = smoothstep((t - since) / CHANGES)
        return now if w >= 1.0 else _turned_over(old.sample(t), now, w)

    def _sample(self, t: float) -> Gait:
        pace, busy = self._pace(t), self._busy(t)
        x, y, v = self.pelvis(t)
        z, hang = self._sway(t)
        turn = self._twist(t)
        yaw = self._yaw.at(t)
        lean = self._lean(t)
        # The head is heavy: it hears of everything about a twelfth of a second later.
        late = 0.085
        nod = 0.8 * (self._height(t - late) - self._height(t))
        d = self._pace_facing(t)
        left, ldown = self.foot(-1, t)
        right, rdown = self.foot(1, t)
        return Gait(
            x=x,
            y=y,
            z=z,
            yaw=yaw + PELVIS * turn * d,
            hips=yaw * (HIP_YAW / WALK_YAW - 1.0),
            twist=SHOULDERS * self._twist(t - 0.04) * d,
            lean=lean,
            list=hang,
            feet=(left, right),
            arms=(self._arm(-1, t, pace), self._arm(1, t, pace)),
            w=self._w.at(t),
            legs=self._legs.at(t),
            head=0.9 * lean
            - 0.55 * self._tilt(t - 0.2) * busy
            + 1.1 * self._twist(t - 0.12) * busy,
            head_yaw=self._head.at(t) + 2.0 * self._twist(t - 0.1) * d,
            head_x=-0.35 * (self._tilt(t) - self._tilt(t - 0.16)),
            head_y=nod,
            look=self._look.at(t),
            planted=(ldown, rdown),
            speed=v,
        )

    # -- changes of plan ----------------------------------------------------------------

    def stopped(self, now: float) -> Walk:
        """The same walk, ending as soon as her feet allow. A foot in the air
        lands where it was going; her weight carries on over it."""
        done = [leg for leg in self.legs if leg.opens <= now]
        rest = self.legs[len(done) :]
        if not rest:
            return self
        leg = rest[0]
        x, y, v = self.pelvis(now)
        if now < leg.begin - 0.05 and not (done and done[-1].turns):
            return self._stand_down(now, x)
        gone = sum(1 for t in [leg.begin, *leg.lands[:-1]] if t <= now)
        # Lifts happen a little after the footfall before them.
        n = max(2, gone + gone % 2)
        if n < len(leg.lands):
            places, lands = leg.places[:n], leg.lands[:n]
            if n > gone:  # the last one is still to be taken: make it short
                before = places[-2]
                places[-1] = before + 0.62 * (places[-1] - before)
            leg = Leg(leg.x, leg.facing, leg.begin, lands, places, leg.pace, glance=leg.glance)
        else:
            leg = Leg(
                leg.x, leg.facing, leg.begin, leg.lands, leg.places, leg.pace, glance=leg.glance
            )
        new = Walk(self.start, [*done, leg])
        nx, ny, nv = new.pelvis(now)
        new._carry = _Carry(now, x - nx, v - nv, y - ny)
        new._was = (self, now)
        new._catch_up(self, now)
        return new

    def _stand_down(self, now: float, x: float) -> Walk:
        """She thought better of it before a foot had left the ground."""
        return Hesitation(self, now, x)


@dataclass(slots=True)
class _Still:
    gait: Gait
    since: float = field(default=0.0)


class Hesitation(Walk):
    """The weight comes back, the eyes return; no step is taken."""

    BACK = 0.55

    def __init__(self, walk: Walk, now: float, x: float) -> None:
        del x
        self.start, self.legs = walk.start, walk.legs
        self._from = _Still(walk.sample(now), now)
        self._home = walk.legs[0].x if now < walk.legs[0].begin else walk.goal
        self.end = now + self.BACK
        self.goal = self._home

    def _foot_back(self, i: int, k: float) -> FootGoal:
        """It turns back on its heel, if it had begun to turn."""
        stands, was = self._stand(self._home)[i], self._from.gait.feet[i]
        return self._roll(self._spun(stands, _between(stands.yaw, was.yaw, k)), was.pitch * k)

    def pelvis(self, t: float) -> tuple[float, float, float]:
        g = self.sample(t)
        return g.x, g.y, 0.0

    def sample(self, t: float) -> Gait:
        g = self._from.gait
        k = 1.0 - smoothstep((t - self._from.since) / self.BACK)
        return Gait(
            x=self._home + (g.x - self._home) * k,
            y=g.y * k,
            z=g.z * k,
            yaw=g.yaw * k,
            hips=g.hips * k,
            twist=g.twist * k,
            lean=g.lean * k,
            list=g.list * k,
            feet=(self._foot_back(0, k), self._foot_back(1, k)),
            arms=g.arms,
            w=g.w * k,
            legs=g.legs * k,
            head=g.head * k,
            head_yaw=g.head_yaw * k,
            head_x=g.head_x * k,
            head_y=g.head_y * k,
            look=g.look * k,
            planted=(True, True),
        )

    def stopped(self, now: float) -> Walk:
        del now
        return self


def plan(
    start: float, x: float, targets: Sequence[float], rng: random.Random, pace: Pace = STROLL
) -> Walk:
    """From standing at ``x`` to each target in turn, without a stop between."""
    legs: list[Leg] = []
    begin = start + GLANCE + SHIFT
    for i, target in enumerate(targets):
        leg = plan_leg(x, target, begin, pace, rng, slow=rng.random() < 0.5)
        leg.glance = start if i == 0 else begin - 0.62
        leg.turns = i + 1 < len(targets)
        leg.opens = leg.lands[-1] + 0.42 * pace.seconds + 0.4
        legs.append(leg)
        x, begin = leg.goal, leg.opens + 0.18
    return Walk(start, legs)
