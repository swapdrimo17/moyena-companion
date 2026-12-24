"""Autonomous desktop movement: short, bounded rolls along the screen. No Qt.

The movement controller is separate from the animation system. It owns where
the window is while the character explores, and how far the ball has rolled;
the animation system (ambient clips, reactions, the renderer) keeps owning the
body's shape and face. The two meet in ``apply_motion``, which adds the roll
angle, a hop's lift, a little squash and the gaze to whatever pose the
animation system produced.

A movement is a ``Trip``: a short, fixed sequence of segments planned in one
go, with absolute (monotonic) times. Nothing here reads a clock: every call
takes ``now``, so tests and the demo recorder drive it with a fake one.

An exploration looks like this (optional parts in brackets)::

    ready -> roll -> look [-> hop] [-> turn -> roll back] -> rest

* ``ready``: a small crouch while the eyes turn towards where it will go.
* ``roll``: accelerate, cruise, decelerate (smooth velocity, no jolts). The
  body turns by ``distance / radius`` radians, positive to the right
  (clockwise on screen, as in ``QPainter.rotate``), so it rolls rather than
  slides.
* ``look``: stop, glance back, then forward again.
* ``hop``: one short hop in place (Pose.lift only; the window stays put).
* ``turn``: the eyes swing round to the other side.
* ``rest``: the gaze settles back to the middle.

Bounds: the window's left edge stays inside a *lane*: the available area of
the screen it is on (menu bar and Dock already excluded by the OS), shrunk by
a margin, intersected with ``home.x +/- range``. ``home`` is the resting
place, where the user last put the character. Every target is drawn inside the
lane, so however many trips it makes it never wanders further than ``range``
from home and never crosses to another display. The row (y) never changes.

``settle`` eases a trip to a stop (pause, quiet or calm mode, a click
reaction); ``cancel`` stops it on the spot (a press or drag, a display change,
hidden).
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, replace

from moyena.character.fold.stroll import (
    Ground,
    Moment,
    Stroll,
    plan_crossing,
    plan_stroll,
    plan_way_back,
)
from moyena.character.movement import Point, Rect, Size, area_for, constrain
from moyena.character.pose import Pose, bump, smoothstep

MOVEMENT_MODES = ("stationary", "explore", "wander")
DEFAULT_MOVEMENT_MODE = "stationary"  # never moves unless the user opts in
RANGE_LIMITS = (0.05, 0.5)  # fraction of the current screen's available width
DEFAULT_RANGE = 0.2
WHOLE_SCREEN = 1.0  # the range of "wander"

ROLL_SPEED = 140.0  # peak speed, logical px/s: a gentle roll
RAMP = 0.45  # seconds to speed up, and to slow down
MIN_STEP = 40  # px: shorter rolls are not worth the fuss
EDGE_MARGIN = 4  # px kept free between the window and the screen's edge
READY = 0.4
LOOK = (1.0, 2.0)
LOOK_MIN = 0.6
HOP = 0.75
HOP_HEIGHT = 0.10  # of the window height; inside the renderer's headroom (0.15)
TURN = 0.45
REST = 0.35
BRAKE = 0.35  # settle: seconds to coast to a stop from full speed
HOP_CHANCE = 0.35
BACK_CHANCE = 0.55
FAR_FROM_HOME = 0.75  # beyond this share of the range it always heads back
BUDGET_SLACK = 0.2  # seconds left free at the end of the explore clip

TRIP_EXPLORE = "explore"  # a trip chosen by the ambient selector
TRIP_RETURN = "return"  # the user asked it to go back to its resting place
TRIP_CROSS = "cross"  # the user asked to see it cross the screen
TRIP_SETTLE = "settle"  # coasting to a stop


@dataclass(frozen=True, slots=True)
class Segment:
    kind: str  # "ready", "roll", "look", "hop", "turn", "rest" or "brake"
    start: float
    end: float
    x0: float
    x1: float
    facing: float  # -1 (left) or 1 (right): the way it is going or looking
    look0: float = 0.0  # rest and brake: the gaze at the start
    v0: float = 0.0  # brake: speed at the start, px/s (signed)

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class Trip:
    segments: tuple[Segment, ...]
    y: int
    lane: tuple[float, float]  # allowed range for the window's left edge
    area: Rect  # the screen area the trip stays on
    x_start: float
    roll0: float  # body angle at x_start
    purpose: str  # TRIP_EXPLORE, TRIP_RETURN or TRIP_SETTLE

    @property
    def start(self) -> float:
        return self.segments[0].start

    @property
    def end(self) -> float:
        return self.segments[-1].end

    @property
    def target(self) -> float:
        return self.segments[-1].x1

    @property
    def distance(self) -> float:
        """Total path length rolled (out and back count separately)."""
        return sum(abs(s.x1 - s.x0) for s in self.segments)


@dataclass(frozen=True, slots=True)
class MotionSample:
    """Where the window is and what the motion adds to the pose, at one moment."""

    x: float
    y: int
    roll: float  # body angle, radians, positive clockwise on screen
    lift: float = 0.0  # added to Pose.lift (fraction of the window height)
    squash: float = 0.0  # added to Pose.squash
    look: float | None = None  # replaces Pose.look while moving; None leaves it
    phase: str = "still"
    velocity: float = 0.0  # px/s, signed
    active: bool = False  # a trip is in progress
    stride: Moment | None = None  # a character with legs: her body on the way

    @property
    def position(self) -> Point:
        return Point(round(self.x), self.y)


# -- the velocity profile --------------------------------------------------------


def _ramp_area(x: float) -> float:
    """Integral of smoothstep from 0 to ``x`` in [0, 1] (0.5 at 1)."""
    x = min(max(x, 0.0), 1.0)
    return x * x * x - 0.5 * x**4


def roll_time(distance: float) -> float:
    """Seconds to roll ``distance`` px from rest to rest."""
    return max(RAMP + abs(distance) / ROLL_SPEED, 2.0 * RAMP)


def _ramp_fraction(duration: float) -> float:
    return min(RAMP / duration, 0.5) if duration > 0 else 0.5


def roll_progress(u: float, a: float) -> float:
    """Share of the distance covered at time share ``u``, with speed easing up
    (smoothstep) over the first ``a`` of the time and down over the last ``a``.
    Speed and position are continuous, so it never jolts."""
    u = min(max(u, 0.0), 1.0)
    total = 1.0 - a
    if u > 0.5:
        return 1.0 - roll_progress(1.0 - u, a)
    if u < a:
        return a * _ramp_area(u / a) / total
    return (0.5 * a + (u - a)) / total


def roll_speed(u: float, a: float) -> float:
    """d(roll_progress)/du: 0 at both ends, 1 / (1 - a) while cruising."""
    u = min(max(u, 0.0), 1.0)
    edge = min(u, 1.0 - u)
    v = smoothstep(edge / a) if edge < a else 1.0
    return v / (1.0 - a)


# -- lanes -----------------------------------------------------------------------


def lane_for(area: Rect, size: Size, margin: int = EDGE_MARGIN) -> tuple[float, float]:
    """Allowed range for the window's left edge on ``area``."""
    lo = area.x + margin
    hi = area.right - size.width - margin
    if hi < lo:  # a screen barely wider than the window: no room to roll
        mid = area.x + (area.width - size.width) / 2.0
        return mid, mid
    return float(lo), float(hi)


def explore_lane(home_x: float, range_px: float, lane: tuple[float, float]) -> tuple[float, float]:
    """The part of ``lane`` within ``range_px`` of home. Empty (lo > hi) when
    home is too far away on this screen."""
    return max(lane[0], home_x - range_px), min(lane[1], home_x + range_px)


# -- planning --------------------------------------------------------------------


class _Builder:
    def __init__(self, now: float, x: float) -> None:
        self.t = now
        self.x = x
        self.segments: list[Segment] = []

    def add(
        self,
        kind: str,
        duration: float,
        facing: float,
        *,
        to: float | None = None,
        look0: float = 0.0,
    ) -> None:
        x1 = self.x if to is None else to
        seg = Segment(kind, self.t, self.t + duration, self.x, x1, facing, look0=look0)
        self.segments.append(seg)
        self.t += duration
        self.x = x1


def _facing(x0: float, x1: float, default: float = 1.0) -> float:
    if x1 > x0:
        return 1.0
    if x1 < x0:
        return -1.0
    return default


def plan_exploration(
    pos: Point,
    home: Point,
    size: Size,
    area: Rect,
    *,
    range_fraction: float,
    budget: float,
    now: float,
    rng: random.Random,
    roll0: float = 0.0,
) -> Trip | None:
    """A short exploration from ``pos`` that ends within ``budget`` seconds,
    or None if there is no room (or time) for a worthwhile roll."""
    lane = lane_for(area, size)
    range_px = range_fraction * area.width
    lo, hi = explore_lane(home.x, range_px, lane)
    x = float(pos.x)
    if lo > hi:
        return None
    # Targets at least MIN_STEP away on either side, inside [lo, hi]. If the
    # character is outside [lo, hi] (the range was just made smaller), every
    # target lies back towards home.
    left = max(0.0, min(hi, x - MIN_STEP) - lo)
    right = max(0.0, hi - max(lo, x + MIN_STEP))
    fixed = READY + LOOK_MIN + REST
    if left + right <= 0 or budget < fixed + roll_time(MIN_STEP):
        return None
    if rng.random() * (left + right) < left:
        target = lo + rng.random() * left
    else:
        target = hi - rng.random() * right
    # Fit the outward roll in the time available, keeping at least MIN_STEP.
    max_roll = (budget - fixed - RAMP) * ROLL_SPEED
    if abs(target - x) > max_roll:
        target = x + math.copysign(max(max_roll, MIN_STEP), target - x)
    facing = _facing(x, target)
    look = rng.uniform(*LOOK)
    hop = rng.random() < HOP_CHANCE
    head_back = rng.random() < BACK_CHANCE or abs(target - home.x) > FAR_FROM_HOME * range_px
    back_to = min(max(float(home.x), lo), hi)
    if abs(back_to - target) < MIN_STEP:
        back_to = x  # home is right here: go back to where it started instead
    if abs(back_to - target) < MIN_STEP:
        head_back = False

    used = READY + roll_time(target - x) + REST
    look = max(LOOK_MIN, min(look, budget - used))
    used += look
    if hop and used + HOP > budget:
        hop = False
    used += HOP if hop else 0.0
    if head_back and used + TURN + roll_time(back_to - target) > budget:
        head_back = False

    b = _Builder(now, x)
    b.add("ready", READY, facing)
    b.add("roll", roll_time(target - x), facing, to=target)
    b.add("look", look, facing)
    if hop:
        b.add("hop", HOP, facing)
    if head_back:
        b.add("turn", TURN, facing)
        facing = -facing
        b.add("roll", roll_time(back_to - target), facing, to=back_to)
    b.add("rest", REST, facing, look0=facing)
    span = (min(lo, x), max(hi, x))  # the start is always inside, so nothing jumps
    return Trip(tuple(b.segments), pos.y, span, area, x, roll0, TRIP_EXPLORE)


def plan_return(
    pos: Point, home: Point, size: Size, area: Rect, *, now: float, roll0: float = 0.0
) -> Trip | None:
    """Roll back to ``home`` along the current row. None if it is already
    there or cannot roll there (another row or another display)."""
    lane = lane_for(area, size, margin=0)  # home may be right at the edge
    if home.y != pos.y or not lane[0] <= home.x <= lane[1]:
        return None
    x, target = float(pos.x), float(home.x)
    if abs(target - x) < 1.0:
        return None
    facing = _facing(x, target)
    b = _Builder(now, x)
    b.add("ready", READY, facing)
    b.add("roll", roll_time(target - x), facing, to=target)
    b.add("rest", REST, facing, look0=facing)
    span = (min(lane[0], x), max(lane[1], x))
    return Trip(tuple(b.segments), pos.y, span, area, x, roll0, TRIP_RETURN)


# -- sampling --------------------------------------------------------------------


def _hop_pose(u: float) -> tuple[float, float]:
    """(lift, squash) through one hop: crouch, air, landing."""
    if u < 0.25:
        return 0.0, 0.07 * bump(u / 0.25, 0.0, 1.0)
    if u < 0.8:
        arc = math.sin(math.pi * (u - 0.25) / 0.55)
        return HOP_HEIGHT * arc, -0.03 * arc
    return 0.0, 0.06 * bump((u - 0.8) / 0.2, 0.0, 1.0)


def _in_place(seg: Segment, u: float) -> tuple[float, float, float]:
    """(lift, squash, look) of a segment that does not travel."""
    f = seg.facing
    if seg.kind == "ready":  # a small crouch, eyes turning the way it will go
        return 0.0, 0.05 * bump(u, 0.0, 1.0), f * smoothstep(u)
    if seg.kind == "look":  # settle as it stops, glance back, look ahead again
        return 0.0, 0.03 * bump(u, 0.0, 0.25), f * (1.0 - 1.6 * bump(u, 0.3, 0.85))
    if seg.kind == "hop":
        lift, squash = _hop_pose(u)
        return lift, squash, f
    if seg.kind == "turn":  # the eyes swing round to the other side
        return 0.0, 0.02 * bump(u, 0.0, 1.0), f * math.cos(math.pi * smoothstep(u))
    return 0.0, 0.0, seg.look0 * (1.0 - smoothstep(u))  # rest: gaze back to the middle


def sample_segment(seg: Segment, t: float) -> tuple[float, float, float, float, float]:
    """(x, velocity, lift, squash, look) of ``seg`` at time ``t``."""
    span = seg.duration
    u = 1.0 if span <= 0 else min(max((t - seg.start) / span, 0.0), 1.0)
    if seg.kind == "roll":
        a = _ramp_fraction(span)
        d = seg.x1 - seg.x0
        x = seg.x0 + d * roll_progress(u, a)
        v = d / span * roll_speed(u, a) if span > 0 else 0.0
        return x, v, 0.0, 0.0, seg.facing
    if seg.kind == "brake":
        # Speed falls from v0 to 0 along 1 - smoothstep; distance v0 * span / 2.
        x = seg.x0 + seg.v0 * span * (u - _ramp_area(u))
        x = min(max(x, min(seg.x0, seg.x1)), max(seg.x0, seg.x1))
        ease = 1.0 - smoothstep(u)
        return x, seg.v0 * ease, 0.0, 0.0, seg.look0 * ease
    lift, squash, look = _in_place(seg, u)
    return seg.x0, 0.0, lift, squash, look


def _segment_at(trip: Trip, t: float) -> Segment:
    for seg in trip.segments:
        if t < seg.end:
            return seg
    return trip.segments[-1]


def sample_trip(trip: Trip | Stroll, t: float, radius: float) -> MotionSample:
    if isinstance(trip, Stroll):
        now = trip.at(t)
        phase = "roll" if now.gait is not None else "look"
        return MotionSample(
            now.left,
            trip.y,
            0.0,
            phase=phase if not now.done else "still",
            velocity=now.speed,
            active=not now.done,
            stride=None if now.done else now,
        )
    seg = _segment_at(trip, t)
    x, v, lift, squash, look = sample_segment(seg, t)
    x = min(max(x, trip.lane[0]), trip.lane[1])
    roll = trip.roll0 + (x - trip.x_start) / radius
    active = t < trip.end
    if not active:
        return MotionSample(x, trip.y, roll)
    return MotionSample(x, trip.y, roll, lift, squash, look, seg.kind, v, True)


def apply_motion(pose: Pose, motion: MotionSample) -> Pose:
    """The animation system's pose with the movement layered on top. Any other
    pose fields (expressions, later) pass through untouched."""
    return replace(
        pose,
        roll=motion.roll,
        lift=pose.lift + motion.lift,
        squash=pose.squash + motion.squash,
        look=pose.look if motion.look is None else motion.look,
    )


# -- the controller --------------------------------------------------------------


class Locomotion:
    """Plans, runs, settles and cancels trips for one character window.

    ``home`` is the resting place: where the user last put the character.
    ``roll`` is the body's angle, kept between trips, so a ball that rolled
    to the right and stopped is still turned that way.
    """

    def __init__(
        self,
        size: Size,
        *,
        radius: float,
        seed: int = 0,
        range_fraction: float = DEFAULT_RANGE,
    ) -> None:
        if radius <= 0:
            raise ValueError("radius must be positive")
        self.size = size
        self.radius = radius
        self.range_fraction = range_fraction
        self.home: Point | None = None
        self.roll = 0.0
        self.trip: Trip | Stroll | None = None
        self.walks: float | None = None  # px in a unit of a character that walks; else it rolls
        self._rng = random.Random(seed)
        self.trips = 0  # trips started, for diagnostics
        self.last_outcome = ""  # why the last trip ended, for the log

    @property
    def range_fraction(self) -> float:
        return self._range

    @range_fraction.setter
    def range_fraction(self, value: float) -> None:
        lo, hi = RANGE_LIMITS
        if not lo <= value <= hi and value != WHOLE_SCREEN:
            raise ValueError(f"range {value!r} outside [{lo}, {hi}]")
        self._range = value

    @property
    def moving(self) -> bool:
        return self.trip is not None

    @property
    def purpose(self) -> str | None:
        return None if self.trip is None else self.trip.purpose

    def set_home(self, home: Point) -> None:
        self.home = home

    def explore(
        self, now: float, pos: Point, areas: Sequence[Rect], *, budget: float
    ) -> Trip | Stroll | None:
        """Start an exploration from ``pos`` that fits in ``budget`` seconds."""
        if self.trip is not None or not areas:
            return None
        area = area_for(pos, self.size, areas)
        if self.home is None or area_for(self.home, self.size, areas) != area:
            # Home is on another display (or unknown): re-anchor here rather
            # than wander across, so the range still bounds where it goes.
            self.home = pos
        if self.walks is not None:
            return self._begin(
                plan_stroll(
                    self._ground(pos, self.home, area),
                    range_px=self.range_fraction * area.width,
                    budget=budget - BUDGET_SLACK,
                    now=now,
                    rng=self._rng,
                    purpose=TRIP_EXPLORE,
                )
            )
        trip = plan_exploration(
            pos,
            self.home,
            self.size,
            area,
            range_fraction=self.range_fraction,
            budget=budget - BUDGET_SLACK,
            now=now,
            rng=self._rng,
            roll0=self.roll,
        )
        return self._begin(trip)

    def _ground(self, pos: Point, home: Point, area: Rect) -> Ground:
        assert self.walks is not None
        return Ground(pos, home, self.size, area, EDGE_MARGIN, self.walks)

    def cross(self, now: float, pos: Point, areas: Sequence[Rect]) -> Trip | Stroll | None:
        """From one edge of the screen to the other, and home. Only for a
        character that walks."""
        if self.trip is not None or not areas or self.walks is None:
            return None
        area = area_for(pos, self.size, areas)
        home = self.home
        if home is None or area_for(home, self.size, areas) != area:
            home = pos
        ground = self._ground(pos, home, area)
        return self._begin(plan_crossing(ground, now=now, rng=self._rng, purpose=TRIP_CROSS))

    def go_home(self, now: float, pos: Point, areas: Sequence[Rect]) -> Trip | Stroll | None:
        """Roll back to the resting place. None if already there or it cannot
        roll there (then the caller may simply place the window)."""
        if self.home is None or not areas:
            return None
        self.cancel(now)
        area = area_for(pos, self.size, areas)
        if area_for(self.home, self.size, areas) != area:
            return None
        if self.walks is not None and self.home.y == pos.y:
            ground = self._ground(pos, self.home, area)
            return self._begin(plan_way_back(ground, now=now, rng=self._rng, purpose=TRIP_RETURN))
        trip = plan_return(pos, self.home, self.size, area, now=now, roll0=self.roll)
        return self._begin(trip)

    def _begin(self, trip: Trip | Stroll | None) -> Trip | Stroll | None:
        if trip is not None:
            self.trip = trip
            self.trips += 1
        return trip

    def sample(self, now: float) -> MotionSample | None:
        """The motion now, or None when not moving. Ends a finished trip."""
        trip = self.trip
        if trip is None:
            return None
        s = sample_trip(trip, now, self.radius)
        if not s.active:
            self.roll = self._settled_roll(trip, s)
            self.trip = None
            self.last_outcome = f"{trip.purpose} finished"
        return s

    def frame(self, now: float, areas: Sequence[Rect]) -> MotionSample | None:
        """``sample`` plus a safety net for each frame: if the trip's display
        has gone or changed, stop on the spot; the position is always
        constrained to the screens as they are now."""
        trip = self.trip
        if trip is None:
            return None
        if trip.area not in areas:
            current = sample_trip(trip, now, self.radius)
            self.cancel(now)
            self.last_outcome = "display changed"
            pos = constrain(current.position, self.size, areas) if areas else current.position
            return replace(current, x=float(pos.x), y=pos.y, active=False)
        s = self.sample(now)
        assert s is not None
        pos = constrain(s.position, self.size, areas)
        if pos != s.position:
            s = replace(s, x=float(pos.x), y=pos.y)
        return s

    def pose_motion(self, now: float) -> MotionSample | None:
        """What to layer on the pose now (None: nothing, the pose is as drawn).
        Does not end the trip; ``frame`` does that."""
        trip = self.trip
        if trip is not None:
            return sample_trip(trip, now, self.radius)
        if self.roll == 0.0:
            return None
        return MotionSample(0.0, 0, self.roll)

    def _settled_roll(self, trip: Trip | Stroll, s: MotionSample) -> float:
        """The angle for where the window really stops (a whole pixel), so the
        next trip, which starts from that pixel, continues it exactly and many
        trips never wind it up."""
        if isinstance(trip, Stroll):
            return 0.0
        return trip.roll0 + (round(s.x) - trip.x_start) / self.radius

    def settle(self, now: float) -> None:
        """Ease to a stop: coast down from the current speed, or finish a hop
        that is in the air, then let the gaze settle."""
        trip = self.trip
        if trip is None or trip.purpose == TRIP_SETTLE:
            return
        if isinstance(trip, Stroll):
            self.trip = trip.settled(now, TRIP_SETTLE)
            self.last_outcome = f"{trip.purpose} settled"
            return
        seg = _segment_at(trip, now)
        x, v, _lift, _squash, look = sample_segment(seg, now)
        x = min(max(x, trip.lane[0]), trip.lane[1])
        f = seg.facing
        segments: list[Segment] = []
        if seg.kind == "hop" and now < seg.end:
            segments.append(seg)  # stopping mid-air looks broken: land first
            segments.append(Segment("rest", seg.end, seg.end + REST, x, x, f, look0=f))
        elif abs(v) > 1.0:
            span = BRAKE * min(abs(v) / ROLL_SPEED, 1.0) + 0.1
            stop = x + v * span * 0.5
            stop = min(max(stop, trip.lane[0]), trip.lane[1])
            segments.append(Segment("brake", now, now + span, x, stop, f, look0=look, v0=v))
        else:
            segments.append(Segment("rest", now, now + REST, x, x, f, look0=look))
        roll = trip.roll0 + (x - trip.x_start) / self.radius
        self.trip = Trip(tuple(segments), trip.y, trip.lane, trip.area, x, roll, TRIP_SETTLE)
        self.last_outcome = f"{trip.purpose} settled"

    def cancel(self, now: float) -> MotionSample | None:
        """Stop on the spot. Returns where it stopped (None if not moving)."""
        trip = self.trip
        if trip is None:
            return None
        s = sample_trip(trip, now, self.radius)
        self.roll = self._settled_roll(trip, s)
        self.trip = None
        self.last_outcome = f"{trip.purpose} cancelled"
        return replace(s, lift=0.0, squash=0.0, look=None, active=False, velocity=0.0, stride=None)
