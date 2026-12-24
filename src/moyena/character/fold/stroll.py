"""Where FOLD walks, and what she does when she gets there. No Qt.

A ``Stroll`` takes the place of a ``locomotion.Trip`` for a character with legs:
walks, with pauses between them, planned in one go. In a pause she looks about,
or, at the edge of the screen, leans on it and thinks. The window follows her;
she may stand a little nearer to the edge than the window can go.

Places are pixels of the window's left edge, as everywhere in ``locomotion``.
Inside, everything is in reference units from where she set out.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

from moyena.character.fold.gait import BRISK, EASY, GLANCE, SHIFT, STROLL, Gait, Pace, Walk, plan
from moyena.character.movement import Point, Rect, Size

__all__ = ["FROM_WALL", "LEAN", "LOOK", "Pause", "Stroll", "plan_crossing", "plan_stroll"]

LOOK, LEAN = "look", "lean"
FROM_WALL = 97.0  # units between her middle and the edge she leans on: her window just fits
NEAREST = 44.0  # units: a shorter way is not worth setting out for
A_STEP = 10.0  # but she goes home from anywhere, unless she as good as stands there
FAR = 650.0  # units: over this she walks briskly, when somebody is watching
OVERHEAD = GLANCE + SHIFT + 1.9  # seconds of a walk that are not steps
LOOKS = (1.3, 2.6)
LEANS = (7.5, 10.5)
TO_THE_EDGE = 0.6  # when it is near enough to go there, lean and come back
TURNS_BACK = 0.3  # of the walks that could: straight round, without a stop


@dataclass(frozen=True, slots=True)
class Pause:
    """Standing somewhere on the way. ``u`` seconds in, of ``length``."""

    kind: str
    side: int  # the way she came: the edge is there
    u: float
    length: float
    x: float  # her middle, units from the middle of the window
    wall: float  # and the edge


@dataclass(frozen=True, slots=True)
class Moment:
    """What ``Stroll.at`` gives: where the window goes, and her in it."""

    left: float  # px
    speed: float  # px / s
    gait: Gait | None
    pause: Pause | None
    done: bool


@dataclass(frozen=True, slots=True)
class _Part:
    start: float
    end: float
    walk: Walk | None
    x: float  # where a pause is spent
    kind: str = LOOK
    side: int = 1


@dataclass(frozen=True, slots=True)
class Stroll:
    parts: tuple[_Part, ...]
    lane: tuple[float, float]  # px, the window's left edge
    origin: float  # px, the window's left edge at x = 0
    scale: float  # px in a unit
    wide: float  # px, the window
    area: Rect
    y: int
    purpose: str
    pace: Pace = STROLL

    @property
    def start(self) -> float:
        return self.parts[0].start

    @property
    def end(self) -> float:
        return self.parts[-1].end

    @property
    def x_start(self) -> float:
        return self.origin

    @property
    def target(self) -> float:
        return self._window(self._last(self.parts[-1]))

    @property
    def distance(self) -> float:
        """px walked, out and back counted separately."""
        out = 0.0
        for part in self.parts:
            if part.walk is not None:
                out += sum(abs(leg.goal - leg.x) for leg in part.walk.legs)
        return out * self.scale

    @property
    def reach(self) -> tuple[float, float]:
        """px: how far left and right the middle of her comes, over the whole way."""
        xs = [0.0]
        for part in self.parts:
            if part.walk is None:
                xs.append(part.x)
            else:
                xs += [x for leg in part.walk.legs for x in (leg.x, leg.goal)]
        middle = self.origin + self.wide / 2.0
        return middle + min(xs) * self.scale, middle + max(xs) * self.scale

    @staticmethod
    def _last(part: _Part) -> float:
        return part.x if part.walk is None else part.walk.goal

    def _window(self, x: float) -> float:
        return min(max(self.origin + x * self.scale, self.lane[0]), self.lane[1])

    def _wall(self, side: int) -> float:
        """The edge of the screen, in units from where she set out."""
        edge = self.area.right if side > 0 else self.area.x
        return (edge - self.origin - self.wide / 2.0) / self.scale

    def at(self, t: float) -> Moment:
        part = next((p for p in self.parts if t < p.end), self.parts[-1])
        done = t >= self.end
        if part.walk is not None:
            gait = part.walk.sample(min(t, part.end))
            left = self._window(gait.x)
            off = (left - self.origin) / self.scale
            feet = tuple(replace(f, x=f.x - off) for f in gait.feet)
            gait = replace(gait, x=gait.x - off, feet=(feet[0], feet[1]))
            return Moment(left, gait.speed * self.scale, gait, None, done)
        left = self._window(part.x)
        off = (left - self.origin) / self.scale
        length = part.end - part.start
        pause = Pause(
            part.kind, part.side, t - part.start, length, part.x - off, self._wall(part.side) - off
        )
        return Moment(left, 0.0, None, pause, done)

    def settled(self, now: float, purpose: str) -> Stroll:
        """She stops as soon as her feet allow. If she stands where the window
        cannot follow, she comes back in first."""
        i = next((i for i, p in enumerate(self.parts) if now < p.end), len(self.parts) - 1)
        part, kept = self.parts[i], list(self.parts[:i])
        if part.walk is not None:
            walk = part.walk.stopped(now)
            kept.append(_Part(part.start, walk.end, walk, walk.goal))
        else:
            # A pause is let go of over its last second and a half.
            end = min(part.end, now + LET_GO)
            kept.append(replace(part, start=min(part.start, end - LET_GO), end=end))
        x = self._last(kept[-1])
        inside = (self._window(x) - self.origin) / self.scale
        if abs(inside - x) > 1.0:
            home = inside + math.copysign(max(NEAREST - abs(inside - x), 0.0), inside - x)
            walk = plan(kept[-1].end, x, [home], random.Random(0), EASY)
            kept.append(_Part(walk.start, walk.end, walk, walk.goal))
        return replace(self, parts=tuple(kept), purpose=purpose)


LET_GO = 1.5


class _Way:
    """Builds a stroll, one part after the other."""

    def __init__(self, now: float, rng: random.Random, pace: Pace, scale: float) -> None:
        self.scale = scale
        self.t, self.x, self.rng, self.pace = now, 0.0, rng, pace
        self.parts: list[_Part] = []
        self.side = 1

    def walk(self, *targets: float) -> None:
        # On whole pixels, where a window can stand.
        targets = tuple(round(x * self.scale) / self.scale for x in targets)
        walk = plan(self.t, self.x, targets, self.rng, self.pace)
        self.side = walk.legs[-1].facing
        self.parts.append(_Part(self.t, walk.end, walk, walk.goal))
        self.t, self.x = walk.end, walk.goal

    def fit(self, end: float) -> None:
        """Steps differ, so a way can take longer than was reckoned: the last
        walk is made shorter, or left out."""
        while self.t > end and len(self.parts) > 1 and self.parts[-1].walk is not None:
            gone, before = self.parts.pop(), self.parts[-1]
            self.t, self.x = before.end, before.x
            far = 0.85 * (gone.x - self.x)
            if abs(far) >= NEAREST:
                self.walk(self.x + far)

    def pause(self, kind: str, seconds: float) -> None:
        self.parts.append(_Part(self.t, self.t + seconds, None, self.x, kind, self.side))
        self.t += seconds


def _lane(area: Rect, size: Size) -> tuple[float, float]:
    lo, hi = float(area.x), float(area.right - size.width)
    return (lo, hi) if hi > lo else (lo, lo)


def _seconds(units: float, pace: Pace) -> float:
    return OVERHEAD + abs(units) / pace.step * pace.seconds * 1.13


@dataclass(frozen=True, slots=True)
class Ground:
    """Where she is, and how big."""

    pos: Point
    home: Point
    size: Size
    area: Rect
    scale: float


def plan_stroll(
    ground: Ground,
    *,
    range_px: float,
    budget: float,
    now: float,
    rng: random.Random,
    purpose: str,
) -> Stroll | None:
    """Out, a look round (or, at the edge of the screen, a lean on it), and often
    back, within ``budget`` seconds. None: no room, or no time."""
    lane, k, x0 = _lane(ground.area, ground.size), ground.scale, float(ground.pos.x)
    lo, hi = max(lane[0], ground.home.x - range_px), min(lane[1], ground.home.x + range_px)
    if lo > hi:
        return None
    pace = rng.choice((EASY, STROLL, STROLL))
    near = NEAREST * k
    left, right = max(0.0, min(hi, x0 - near) - lo), max(0.0, hi - max(lo, x0 + near))
    longest = (budget - _seconds(0.0, pace) - LOOKS[0]) * pace.step / pace.seconds / 1.18 * k
    if left + right <= 0.0 or longest < near:
        return None
    # Mostly the roomier way, and a good part of it: a walk goes somewhere.
    if rng.random() * (left + right) < left:
        target = lo + left * rng.random() * 0.6
    else:
        target = hi - right * rng.random() * 0.6
    wall = lo if target < x0 else hi
    if wall in lane and near < abs(wall - x0) < 0.45 * longest and rng.random() < TO_THE_EDGE:
        target = wall
    if abs(target - x0) > longest:
        target = x0 + math.copysign(longest, target - x0)
    way = _Way(now, rng, pace, k)
    out = (target - x0) / k
    spare = budget - _seconds(out, pace)
    facing = 1 if out > 0 else -1
    edge = lane[1] if facing > 0 else lane[0]
    home = (min(max(float(ground.home.x), lo), hi) - x0) / k
    if abs(target - edge) < 60.0 * k and spare > LEANS[0] + _seconds(out, pace):
        way.walk(_beside(ground, x0, facing))
        way.pause(LEAN, rng.uniform(*LEANS))
    else:
        could = abs(out - home) > 2.0 * NEAREST and spare > _seconds(out - home, pace)
        if could and rng.random() < TURNS_BACK:  # she remembers something: round, and home
            way.walk(out, home)
            return _stroll(way, ground, lane, purpose)
        way.walk(out)
        way.pause(LOOK, min(rng.uniform(*LOOKS), max(spare, LOOKS[0])))
    left_over = budget - (way.t - now)
    must = way.parts[-1].kind == LEAN
    if must or (abs(home - way.x) > NEAREST and rng.random() < 0.6):
        if abs(home - way.x) < NEAREST:
            home = way.x - facing * NEAREST
        most = (left_over - OVERHEAD) * pace.step / pace.seconds / 1.18
        if must or most > NEAREST:
            way.walk(way.x + math.copysign(min(abs(home - way.x), max(most, 60.0)), home - way.x))
    way.fit(now + budget)
    return _stroll(way, ground, lane, purpose)


def _beside(ground: Ground, x0: float, facing: int) -> float:
    """Where to stand to lean on the edge of the screen."""
    edge = ground.area.right if facing > 0 else ground.area.x
    return (edge - x0 - ground.size.width / 2.0) / ground.scale - facing * FROM_WALL


def plan_crossing(ground: Ground, *, now: float, rng: random.Random, purpose: str) -> Stroll | None:
    """To the far edge of the screen, a lean on it, then all the way to the other
    edge, and home. The user asked to see her walk."""
    lane, k, x0 = _lane(ground.area, ground.size), ground.scale, float(ground.pos.x)
    if lane[1] - lane[0] < 3.0 * NEAREST * k:
        return None
    first = 1 if lane[1] - x0 >= x0 - lane[0] else -1
    way = _Way(now, rng, STROLL, k)
    for i, facing in enumerate((first, -first)):
        target = _beside(ground, x0, facing)
        if abs(target - way.x) >= NEAREST:
            way.pace = BRISK if abs(target - way.x) > FAR else STROLL
            way.walk(target)
            way.pause(LEAN, rng.uniform(*LEANS) - 1.5 * i)
    home = (min(max(float(ground.home.x), lane[0]), lane[1]) - x0) / k
    if abs(home - way.x) < NEAREST:
        home = way.x - way.side * NEAREST
    way.pace = STROLL  # the last way she takes her time
    way.walk(home)
    return _stroll(way, ground, lane, purpose)


def plan_way_back(ground: Ground, *, now: float, rng: random.Random, purpose: str) -> Stroll | None:
    way = _Way(now, rng, STROLL, ground.scale)
    distance = (ground.home.x - ground.pos.x) / ground.scale
    if abs(distance) < A_STEP:
        return None
    way.walk(distance)
    return _stroll(way, ground, _lane(ground.area, ground.size), purpose)


def _stroll(way: _Way, ground: Ground, lane: tuple[float, float], purpose: str) -> Stroll:
    x0 = float(ground.pos.x)
    return Stroll(
        parts=tuple(way.parts),
        lane=(min(lane[0], x0), max(lane[1], x0)),  # she may stand outside it now
        origin=x0,
        scale=ground.scale,
        wide=float(ground.size.width),
        area=ground.area,
        y=ground.pos.y,
        purpose=purpose,
        pace=way.pace,
    )
