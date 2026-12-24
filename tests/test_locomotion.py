"""Autonomous movement, the pure part: trips, bounds, displays, settle and
cancel, long sessions. Deterministic: explicit times and seeded randomness."""

from __future__ import annotations

import itertools
import math
import random

import pytest

from moyena.character.locomotion import (
    BRAKE,
    EDGE_MARGIN,
    HOP_HEIGHT,
    MIN_STEP,
    RAMP,
    RANGE_LIMITS,
    REST,
    ROLL_SPEED,
    TRIP_EXPLORE,
    TRIP_RETURN,
    TRIP_SETTLE,
    Locomotion,
    MotionSample,
    Trip,
    apply_motion,
    explore_lane,
    lane_for,
    plan_exploration,
    plan_return,
    roll_progress,
    roll_speed,
    roll_time,
    sample_trip,
)
from moyena.character.movement import Point, Rect, Size, area_for
from moyena.character.pose import Pose

SIZE = Size(102, 120)
RADIUS = 40.8  # the placeholder body: 0.8 of the window width, halved
PRIMARY = Rect(0, 25, 1440, 875)  # 1440x900 with a 25 px menu bar
HOME = Point(1314, 756)  # bottom-right default position
DT = 1.0 / 60.0


def loco(home: Point = HOME, seed: int = 1, range_fraction: float = 0.2) -> Locomotion:
    m = Locomotion(SIZE, radius=RADIUS, seed=seed, range_fraction=range_fraction)
    m.set_home(home)
    return m


def run_trip(m: Locomotion, start: float, areas: list[Rect]) -> list[MotionSample]:
    """Frames of the current trip at 60 fps until it ends."""
    frames: list[MotionSample] = []
    t = start
    while m.moving:
        s = m.frame(t, areas)
        assert s is not None
        frames.append(s)
        t += DT
        assert t - start < 60.0, "a trip never ends"
    return frames


def inside(p: Point, area: Rect) -> bool:
    return area.x <= p.x and p.x + SIZE.width <= area.right and area.y <= p.y
    # (the row never changes, so the bottom edge is the start's)


# -- the velocity profile ---------------------------------------------------------


@pytest.mark.parametrize("a", [0.1, 0.25, 0.5])
def test_roll_profile_is_smooth_and_complete(a: float) -> None:
    assert roll_progress(0.0, a) == 0.0
    assert roll_progress(1.0, a) == pytest.approx(1.0)
    assert roll_speed(0.0, a) == 0.0 and roll_speed(1.0, a) == 0.0  # starts and ends at rest
    n = 2000
    prev = 0.0
    for i in range(1, n + 1):
        u = i / n
        p = roll_progress(u, a)
        assert p >= prev - 1e-12  # never goes backwards
        # Numerical derivative matches the speed: position and speed are continuous.
        assert (p - prev) * n == pytest.approx(roll_speed(u - 0.5 / n, a), abs=2e-3)
        prev = p


def test_roll_time_grows_with_distance_and_has_a_floor() -> None:
    assert roll_time(0) == roll_time(10) == 2 * RAMP
    assert roll_time(400) == pytest.approx(RAMP + 400 / ROLL_SPEED)
    assert roll_time(-400) == roll_time(400)


def test_peak_speed_is_gentle() -> None:
    m = loco()
    m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    speeds = [abs(s.velocity) for s in run_trip(m, 0.0, [PRIMARY])]
    assert 0 < max(speeds) <= ROLL_SPEED + 1e-6


# -- rolling: the body turns by distance / radius ----------------------------------


def test_roll_angle_matches_the_distance_rolled() -> None:
    m = loco()
    start = Point(700, 500)
    m.set_home(start)
    trip = plan_return(start, Point(900, 500), SIZE, PRIMARY, now=0.0)
    assert isinstance(trip, Trip)
    for s in (sample_trip(trip, t, RADIUS) for t in (0.0, 0.7, 1.2, trip.end)):
        assert s.roll == pytest.approx((s.x - 700) / RADIUS)
    end = sample_trip(trip, trip.end, RADIUS)
    assert end.roll == pytest.approx(200 / RADIUS) and end.roll > 0  # to the right: clockwise
    left = plan_return(start, Point(500, 500), SIZE, PRIMARY, now=0.0)
    assert left is not None
    assert sample_trip(left, left.end, RADIUS).roll == pytest.approx(-200 / RADIUS)


def test_roll_is_kept_between_trips_and_continues_from_there() -> None:
    m = loco(home=Point(500, 500))
    m.go_home(0.0, Point(700, 500), [PRIMARY])
    run_trip(m, 0.0, [PRIMARY])
    assert m.roll == pytest.approx(-200 / RADIUS)
    motion = m.pose_motion(100.0)
    assert motion is not None and motion.roll == m.roll and motion.look is None
    m.set_home(Point(600, 500))
    trip = m.go_home(100.0, Point(500, 500), [PRIMARY])
    assert isinstance(trip, Trip) and trip.roll0 == m.roll


def test_no_motion_layer_before_the_first_roll() -> None:
    assert loco().pose_motion(0.0) is None  # stationary users: the pose is untouched


def test_apply_motion_layers_on_the_pose() -> None:
    pose = Pose(0.02, 1.01, "happy", look=0.3, stretch=1.05)
    moving = MotionSample(10.0, 5, roll=1.5, lift=0.05, squash=0.02, look=-1.0, active=True)
    out = apply_motion(pose, moving)
    assert out.roll == 1.5 and out.lift == pytest.approx(0.07)
    assert out.squash == pytest.approx(1.03) and out.look == -1.0
    assert out.eyes == "happy" and out.stretch == 1.05  # the face is the animation's
    resting = apply_motion(pose, MotionSample(0.0, 0, roll=2.0))
    assert resting.look == 0.3 and resting.lift == 0.02 and resting.roll == 2.0


# -- an exploration ---------------------------------------------------------------


def test_exploration_shape_and_budget() -> None:
    for seed in range(40):
        m = loco(seed=seed)
        trip = m.explore(10.0, HOME, [PRIMARY], budget=8.0)
        assert isinstance(trip, Trip) and trip.purpose == TRIP_EXPLORE
        kinds = [s.kind for s in trip.segments]
        assert kinds[:3] == ["ready", "roll", "look"] and kinds[-1] == "rest"
        assert set(kinds) <= {"ready", "roll", "look", "hop", "turn", "rest"}
        assert kinds.count("hop") <= 1 and kinds.count("roll") <= 2
        assert trip.start == 10.0 and trip.end <= 10.0 + 8.0  # fits in the clip
        assert abs(trip.segments[1].x1 - trip.segments[1].x0) >= MIN_STEP
        for a, b in itertools.pairwise(trip.segments):
            assert a.end == pytest.approx(b.start) and a.x1 == b.x0  # no gaps, no jumps


def test_exploration_starts_and_ends_at_rest_and_is_continuous() -> None:
    for seed in range(20):
        m = loco(seed=seed)
        m.explore(0.0, HOME, [PRIMARY], budget=10.0)
        frames = run_trip(m, 0.0, [PRIMARY])
        first, last = frames[0], frames[-1]
        assert first.look == pytest.approx(0.0) and first.lift == 0.0
        assert last.lift == 0.0 and last.squash == 0.0 and not last.active
        assert frames[-2].look == pytest.approx(0.0, abs=0.02)  # gaze back to the middle
        for a, b in itertools.pairwise(frames):
            assert abs(b.x - a.x) <= ROLL_SPEED * DT + 1e-6
            assert abs(b.lift - a.lift) < 0.02 and abs(b.squash - a.squash) < 0.02
            if a.look is not None and b.look is not None:
                assert abs(b.look - a.look) < 0.2  # the turn: across in 0.45 s
        assert all(0.0 <= f.lift <= HOP_HEIGHT + 1e-9 for f in frames)  # inside the headroom
        assert all(f.look is None or -1.0 <= f.look <= 1.0 for f in frames)


def test_some_explorations_hop_turn_and_roll_back() -> None:
    kinds = []
    for seed in range(60):
        trip = loco(seed=seed).explore(0.0, HOME, [PRIMARY], budget=10.0)
        assert isinstance(trip, Trip)
        kinds.append([s.kind for s in trip.segments])
    assert any("hop" in k for k in kinds) and any("hop" not in k for k in kinds)
    assert any("turn" in k for k in kinds) and any("turn" not in k for k in kinds)


def test_a_short_clip_gives_a_short_trip_or_none() -> None:
    trip = loco().explore(0.0, HOME, [PRIMARY], budget=3.5)
    assert isinstance(trip, Trip) and trip.end <= 3.5
    assert [s.kind for s in trip.segments] == ["ready", "roll", "look", "rest"]
    assert loco().explore(0.0, HOME, [PRIMARY], budget=1.0) is None


def test_same_seed_same_trips() -> None:
    def trips(seed: int) -> list[tuple[str, float, float]]:
        m = loco(seed=seed)
        out = []
        pos, t = HOME, 0.0
        for _ in range(10):
            m.explore(t, pos, [PRIMARY], budget=9.0)
            frames = run_trip(m, t, [PRIMARY])
            pos, t = frames[-1].position, t + 60.0
            out.append((m.last_outcome, round(frames[-1].x, 6), round(m.roll, 9)))
        return out

    assert trips(5) == trips(5)
    assert trips(5) != trips(6)


def test_no_room_no_trip() -> None:
    narrow = Rect(0, 0, SIZE.width + 30, 400)  # a screen barely wider than the window
    assert loco(home=Point(0, 200)).explore(0.0, Point(0, 200), [narrow], budget=10.0) is None
    tiny = loco(range_fraction=RANGE_LIMITS[0])  # 72 px of range, MIN_STEP 40, at the edge
    tiny_trip = tiny.explore(0.0, HOME, [PRIMARY], budget=10.0)
    assert isinstance(tiny_trip, Trip)
    assert tiny_trip is None or all(
        HOME.x - 0.05 * 1440 <= s.x1 <= HOME.x + 0.05 * 1440 for s in tiny_trip.segments
    )


def test_one_trip_at_a_time() -> None:
    m = loco()
    assert m.explore(0.0, HOME, [PRIMARY], budget=9.0) is not None
    assert m.explore(0.5, HOME, [PRIMARY], budget=9.0) is None
    assert m.trips == 1


@pytest.mark.parametrize("bad", [0.0, 0.01, 0.6, -0.2])
def test_range_is_validated(bad: float) -> None:
    with pytest.raises(ValueError):
        Locomotion(SIZE, radius=RADIUS, range_fraction=bad)
    with pytest.raises(ValueError):
        Locomotion(SIZE, radius=0.0)


# -- boundaries -------------------------------------------------------------------


def test_lanes_respect_the_available_area_and_margin() -> None:
    lo, hi = lane_for(PRIMARY, SIZE)
    assert lo == PRIMARY.x + EDGE_MARGIN and hi == PRIMARY.right - SIZE.width - EDGE_MARGIN
    assert explore_lane(1314, 288, (lo, hi)) == (1314 - 288, hi)
    neg = Rect(-1920, -300, 1920, 1080)
    assert lane_for(neg, SIZE) == (-1920 + EDGE_MARGIN, -SIZE.width - EDGE_MARGIN)


@pytest.mark.parametrize("seed", range(10))
def test_every_frame_stays_inside_the_screen_and_the_range(seed: int) -> None:
    m = loco(seed=seed)
    range_px = 0.2 * PRIMARY.width
    pos, t = HOME, 0.0
    for _ in range(30):
        m.explore(t, pos, [PRIMARY], budget=10.0)
        for f in run_trip(m, t, [PRIMARY]):
            assert inside(f.position, PRIMARY)
            assert PRIMARY.x + EDGE_MARGIN <= f.x <= PRIMARY.right - SIZE.width - EDGE_MARGIN
            assert abs(f.x - HOME.x) <= range_px + 1e-6
            assert f.y == HOME.y  # rolls along its row; never up or down the screen
            pos = f.position
        t += 300.0


# Multiple displays, in Qt's global logical coordinates.
SIDE_BY_SIDE = [Rect(0, 25, 1440, 875), Rect(1440, 0, 1920, 1055)]
STACKED = [Rect(0, 25, 1440, 875), Rect(-240, -1080, 1920, 1080)]
DIFFERENT_SIZES = [Rect(0, 25, 1512, 957), Rect(1512, 300, 1024, 768)]
NEGATIVE = [Rect(0, 25, 1440, 875), Rect(-2560, -200, 2560, 1415)]


@pytest.mark.parametrize(
    ("areas", "start"),
    [
        (SIDE_BY_SIDE, Point(1450, 900)),  # left edge of the right-hand display
        (SIDE_BY_SIDE, Point(1300, 700)),  # right edge of the left-hand display
        (STACKED, Point(600, -200)),  # bottom of the display above
        (STACKED, Point(600, 30)),  # top of the display below
        (DIFFERENT_SIZES, Point(1520, 900)),
        (DIFFERENT_SIZES, Point(1400, 800)),
        (NEGATIVE, Point(-120, 1000)),  # right edge of a display at negative x
        (NEGATIVE, Point(-2560, -200)),  # its top-left corner
    ],
    ids=lambda v: str(v) if isinstance(v, Point) else "",
)
def test_explorations_never_leave_the_starting_display(areas: list[Rect], start: Point) -> None:
    home_area = area_for(start, SIZE, areas)
    for seed in range(8):
        m = loco(home=start, seed=seed, range_fraction=0.5)
        pos, t = start, 0.0
        for _ in range(12):
            if m.explore(t, pos, areas, budget=10.0) is None:
                break
            for f in run_trip(m, t, areas):
                assert inside(f.position, home_area), (seed, f)
                assert area_for(f.position, SIZE, areas) == home_area
                pos = f.position
            t += 300.0


def test_home_on_another_display_is_reanchored_not_crossed() -> None:
    right = SIDE_BY_SIDE[1]
    m = loco(home=Point(200, 500))  # resting place on the left display
    start = Point(2000, 600)  # but it is on the right one now
    trip = m.explore(0.0, start, SIDE_BY_SIDE, budget=10.0)
    assert m.home == start
    assert isinstance(trip, Trip)
    assert all(right.x <= s.x1 <= right.right - SIZE.width for s in trip.segments)


def test_display_removed_mid_move_stops_and_stays_on_screen() -> None:
    left = SIDE_BY_SIDE[0]
    start = Point(2400, 900)
    m = loco(home=start, seed=2)
    assert m.explore(0.0, start, SIDE_BY_SIDE, budget=10.0) is not None
    s = m.frame(1.0, SIDE_BY_SIDE)
    assert s is not None and s.active
    # The right-hand display is unplugged mid-roll.
    stopped = m.frame(1.0 + DT, [left])
    assert stopped is not None and not stopped.active and not m.moving
    assert m.last_outcome == "display changed"
    assert inside(stopped.position, left)  # pulled onto the remaining display
    assert m.frame(2.0, [left]) is None  # nothing more to do


def test_display_resized_mid_move_stops() -> None:
    m = loco(seed=3)
    m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    smaller = Rect(0, 25, 1280, 775)  # e.g. the Dock grew or the resolution changed
    s = m.frame(1.0, [smaller])
    assert s is not None and not s.active and not m.moving
    assert inside(s.position, smaller) and s.position.y + SIZE.height <= smaller.bottom


def test_every_frame_is_constrained_to_the_current_screens() -> None:
    m = loco(seed=4)
    trip = m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    assert isinstance(trip, Trip)
    s = m.frame(0.9, [])  # a moment with no screens at all: stop, do not crash
    assert s is not None and not s.active


# -- settle and cancel -----------------------------------------------------------


def _mid_roll(m: Locomotion) -> float:
    trip = m.trip
    assert isinstance(trip, Trip)
    roll = next(s for s in trip.segments if s.kind == "roll")
    return (roll.start + roll.end) / 2.0


def test_cancel_stops_on_the_spot() -> None:
    m = loco(seed=1)
    m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    t = _mid_roll(m)
    here = m.frame(t, [PRIMARY])
    assert here is not None and here.active and abs(here.velocity) > 50
    stopped = m.cancel(t)
    assert stopped is not None and not m.moving and not stopped.active
    assert stopped.x == pytest.approx(here.x) and stopped.lift == 0.0
    # The body keeps its angle (for the whole pixel the window stops on).
    assert m.roll == pytest.approx(here.roll, abs=0.5 / RADIUS)
    assert m.last_outcome == "explore cancelled"
    assert m.cancel(t) is None


def test_settle_coasts_to_a_stop_without_reversing() -> None:
    m = loco(seed=1)
    m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    t = _mid_roll(m)
    here = m.frame(t, [PRIMARY])
    assert here is not None
    m.settle(t)
    assert m.purpose == TRIP_SETTLE
    frames = run_trip(m, t, [PRIMARY])
    assert frames[0].x == pytest.approx(here.x)
    assert len(frames) * DT <= BRAKE + 0.1 + 3 * DT  # stops promptly
    direction = math.copysign(1.0, here.velocity)
    xs = [f.x for f in frames]
    assert all((b - a) * direction >= -1e-9 for a, b in itertools.pairwise(xs))
    speeds = [abs(f.velocity) for f in frames[:-1]]
    assert all(b <= a + 1e-9 for a, b in itertools.pairwise(speeds))  # slowing
    assert abs(xs[-1] - here.x) <= abs(here.velocity) * (BRAKE + 0.1) / 2 + 1e-6
    assert frames[-1].look is None and not frames[-1].active
    m.settle(t + 5)  # settling a stopped character does nothing


def test_settle_while_standing_still_just_settles_the_gaze() -> None:
    m = loco(seed=1)
    trip = m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    assert isinstance(trip, Trip)
    look = next(s for s in trip.segments if s.kind == "look")
    m.settle(look.start + 0.1)
    assert isinstance(m.trip, Trip) and [s.kind for s in m.trip.segments] == ["rest"]
    assert m.trip.end == pytest.approx(look.start + 0.1 + REST)


def test_settle_mid_hop_lands_first() -> None:
    for seed in range(60):
        m = loco(seed=seed)
        trip = m.explore(0.0, HOME, [PRIMARY], budget=10.0)
        assert isinstance(trip, Trip)
        hop = next((s for s in trip.segments if s.kind == "hop"), None)
        if hop is None:
            continue
        t = hop.start + 0.5 * hop.duration  # in the air
        assert sample_trip(trip, t, RADIUS).lift > 0.05
        m.settle(t)
        assert isinstance(m.trip, Trip) and m.trip.segments[0] == hop
        frames = run_trip(m, t, [PRIMARY])
        assert frames[-1].lift == 0.0
        assert max(f.lift for f in frames) <= HOP_HEIGHT
        return
    pytest.fail("no seed planned a hop")


def test_settle_never_crosses_the_lane() -> None:
    edge = Point(PRIMARY.right - SIZE.width - EDGE_MARGIN - 60, 700)
    for seed in range(30):
        m = loco(home=edge, seed=seed, range_fraction=0.5)
        trip = m.explore(0.0, edge, [PRIMARY], budget=10.0)
        assert trip is None or isinstance(trip, Trip)
        if trip is None:
            continue
        for t in [s.start + 0.6 * s.duration for s in trip.segments if s.kind == "roll"]:
            m2 = loco(home=edge, seed=seed, range_fraction=0.5)
            m2.explore(0.0, edge, [PRIMARY], budget=10.0)
            m2.settle(t)
            for f in run_trip(m2, t, [PRIMARY]):
                assert inside(f.position, PRIMARY)


# -- return to the resting place --------------------------------------------------


def test_return_home_rolls_back_along_the_row() -> None:
    m = loco(home=Point(400, 600))
    trip = m.go_home(0.0, Point(650, 600), [PRIMARY])
    assert isinstance(trip, Trip) and trip.purpose == TRIP_RETURN
    assert [s.kind for s in trip.segments] == ["ready", "roll", "rest"]
    frames = run_trip(m, 0.0, [PRIMARY])
    assert frames[-1].position == Point(400, 600)
    assert m.roll == pytest.approx(-250 / RADIUS)


def test_return_home_refused_when_there_or_elsewhere() -> None:
    m = loco(home=Point(400, 600))
    assert m.go_home(0.0, Point(400, 600), [PRIMARY]) is None  # already home
    assert m.go_home(0.0, Point(650, 300), [PRIMARY]) is None  # another row
    m.set_home(Point(1500, 600))
    assert m.go_home(0.0, Point(400, 600), SIDE_BY_SIDE) is None  # another display
    assert Locomotion(SIZE, radius=RADIUS).go_home(0.0, HOME, [PRIMARY]) is None  # no home


def test_return_home_reaches_a_home_at_the_very_edge() -> None:
    edge = Point(PRIMARY.right - SIZE.width, 600)  # dragged right into the corner
    trip = plan_return(Point(1000, 600), edge, SIZE, PRIMARY, now=0.0)
    assert isinstance(trip, Trip) and trip.target == edge.x


def test_return_home_interrupts_an_exploration() -> None:
    m = loco(seed=1)
    m.explore(0.0, HOME, [PRIMARY], budget=10.0)
    t = _mid_roll(m)
    here = m.frame(t, [PRIMARY])
    assert here is not None
    trip = m.go_home(t, here.position, [PRIMARY])
    assert isinstance(trip, Trip) and trip.purpose == TRIP_RETURN
    assert run_trip(m, t, [PRIMARY])[-1].position == HOME


# -- long sessions ----------------------------------------------------------------


@pytest.mark.parametrize("seed", [11, 12, 13])
def test_long_session_does_not_drift(seed: int) -> None:
    """A thousand explorations, some cut short as a click or a pause would:
    it stays within range of its resting place and inside the screen, and
    its roll angle stays tied to where it is (no wind-up)."""
    rng = random.Random(seed)
    m = loco(seed=seed)
    range_px = 0.2 * PRIMARY.width
    pos, t, trips = HOME, 0.0, 0
    for i in range(1000):
        trip = m.explore(t, pos, [PRIMARY], budget=rng.uniform(7.0, 10.0))
        if trip is None:
            t += 60.0
            continue
        trips += 1
        cut = rng.uniform(trip.start, trip.end) if i % 7 == 0 else None
        last: MotionSample | None = None
        while m.moving:
            if cut is not None and t >= cut:
                cut = None
                if i % 2:
                    m.settle(t)
                else:
                    last = m.cancel(t)
                    break
            last = m.frame(t, [PRIMARY])
            t += 0.1
        assert last is not None and not last.active
        pos = last.position
        assert inside(pos, PRIMARY) and pos.y == HOME.y
        assert abs(pos.x - HOME.x) <= range_px + 1e-6
        assert m.roll == pytest.approx((pos.x - HOME.x) / RADIUS, abs=1e-6)
        t += 300.0
    assert trips > 900


def test_trip_properties() -> None:
    trip = plan_return(Point(600, 500), Point(300, 500), SIZE, PRIMARY, now=5.0)
    assert isinstance(trip, Trip)
    assert trip.start == 5.0 and trip.target == 300 and trip.distance == 300
    assert plan_exploration(
        Point(600, 500),
        Point(600, 500),
        SIZE,
        PRIMARY,
        range_fraction=0.2,
        budget=10.0,
        now=0.0,
        rng=random.Random(1),
    )
