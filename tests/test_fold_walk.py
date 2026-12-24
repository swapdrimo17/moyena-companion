"""How FOLD walks: what an eye would catch, measured. No Qt.

Everything is in reference units (about 0.72 px each on screen) and taken from
the frames her actor gives, not from the plan behind them.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from moyena.character.fold.actor import Actor, Cue
from moyena.character.fold.gait import BRISK, EASY, STROLL, Pace, Walk, plan
from moyena.character.fold.pose import FoldFrame, FoldPose
from moyena.character.fold.skeleton import (
    ANKLE,
    BALL,
    FOREARM,
    SHIN,
    SOLE,
    THIGH,
    UPPER_ARM,
    Joints,
    ankle_over,
    rig_from_pose,
    solve,
)
from moyena.character.fold.stroll import (
    LEAN,
    Ground,
    Moment,
    Stroll,
    plan_crossing,
    plan_stroll,
)
from moyena.character.movement import Point, Rect, Size
from moyena.core.events import CharacterState as S

FPS = 60
K = 150 / 208  # px in a unit, at her usual size
SCREEN = Rect(0, 25, 1470, 870)
SIZE = Size(138, 150)


def ground(x: int = 60, home: int | None = None) -> Ground:
    y = SCREEN.bottom - SIZE.height
    return Ground(Point(x, y), Point(x if home is None else home, y), SIZE, SCREEN, K)


def crossing(seed: int = 4) -> Stroll:
    walk = plan_crossing(ground(), now=0.5, rng=random.Random(seed), purpose="cross")
    assert walk is not None
    return walk


@dataclass
class Shot:
    t: float
    left: float  # the window's corner, units
    frame: FoldFrame
    joints: Joints
    planted: tuple[bool, bool] | None


def film(walk: Stroll | Lap, *, fps: int = FPS, until: float | None = None) -> Iterator[Shot]:
    actor = Actor(4)
    for n in range(int((walk.end + 0.5 if until is None else until) * fps)):
        t = n / fps
        now = walk.at(t) if t >= walk.start else None
        stride = None if now is None or now.done else now
        left = (walk.x_start if now is None else now.left) / K
        frame = actor.frame(Cue(t=t, state=S.IDLE, key=0, stride=stride, place=left))
        rig = rig_from_pose(frame.pose) if frame.rig is None else frame.rig
        gait = None if stride is None else stride.gait
        yield Shot(t, left, frame, solve(rig), None if gait is None else gait.planted)


@pytest.fixture(scope="module")
def shots() -> list[Shot]:
    return list(film(crossing()))


def lengths(
    a: list[tuple[float, float, float]], b: list[tuple[float, float, float]]
) -> list[float]:
    return [math.dist(p, q) for p, q in zip(a, b, strict=True)]


# -- bones ------------------------------------------------------------------------------


def test_limbs_keep_their_length(shots: list[Shot]) -> None:
    for s in shots:
        j = s.joints
        assert lengths(j.hip, j.knee) == pytest.approx([THIGH] * 2, abs=1e-6)
        assert lengths(j.knee, j.ankle) == pytest.approx([SHIN] * 2, abs=1e-6)
        assert lengths(j.shoulder, j.elbow) == pytest.approx([UPPER_ARM] * 2, abs=1e-6)
        assert lengths(j.elbow, j.hand) == pytest.approx([FOREARM] * 2, abs=1e-6)


def test_knees_bend_forwards_only(shots: list[Shot]) -> None:
    for s in shots:
        if s.planted is None or abs(s.frame.rig.yaw if s.frame.rig else 0.0) < 50.0:
            continue
        d = math.copysign(1.0, s.frame.rig.yaw) if s.frame.rig else 1.0
        for hip, knee, ankle in zip(s.joints.hip, s.joints.knee, s.joints.ankle, strict=True):
            share = (knee[1] - hip[1]) / (ankle[1] - hip[1])
            straight = hip[0] + (ankle[0] - hip[0]) * share
            assert (knee[0] - straight) * d > -0.6


# -- feet -------------------------------------------------------------------------------


def touch(shot: Shot, i: int, pitch: float | None = None) -> tuple[float, float, float]:
    """Where the drawn foot touches the ground (screen): on its heel, or, once
    that is up, on its ball. ``pitch`` asks for the point of another moment."""
    assert shot.frame.rig is not None
    foot, ankle = shot.frame.rig.feet[i], shot.joints.ankle[i]
    ball = (foot.pitch if pitch is None else pitch) > 0.0
    ax, up, az = ankle_over(foot.yaw, max(foot.pitch, 1e-9) if ball else foot.pitch)
    return shot.left + ankle[0] - ax, ankle[1] + up, ankle[2] - az


def slides(shots: list[Shot]) -> Iterator[tuple[float, float, float]]:
    """(when, px in this frame, px since it came down) of each foot on the ground."""
    for i in range(2):
        gone = [0.0, 0.0, 0.0]
        for a, b in itertools.pairwise(shots):
            if a.planted is None or b.planted is None or not (a.planted[i] and b.planted[i]):
                gone = [0.0, 0.0, 0.0]
                continue
            assert b.frame.rig is not None
            pitch = b.frame.rig.feet[i].pitch
            step = [q - p for p, q in zip(touch(a, i, pitch), touch(b, i), strict=True)]
            gone = [g + d for g, d in zip(gone, step, strict=True)]
            yield b.t, math.hypot(*step) * K, math.hypot(*gone) * K


class Lap:
    """There and back without a pause, as a stroll the actor can be shown."""

    x_start = start = 0.0

    def __init__(self, seed: int, pace: Pace) -> None:
        self.walk = plan(0.0, 0.0, [320.0, 40.0], random.Random(seed), pace)
        self.end = self.walk.end

    def at(self, t: float) -> Moment:
        gait = self.walk.sample(t)
        there = t >= self.end
        return Moment(self.walk.goal * K if there else 0.0, gait.speed, gait, None, there)


LAPS = [(seed, pace) for seed in (1, 2, 5) for pace in (EASY, STROLL)]


@pytest.fixture(scope="module", params=LAPS, ids=lambda p: f"{p[0]}-{p[1].step:.0f}")
def lap(request: pytest.FixtureRequest) -> list[Shot]:
    return list(film(Lap(*request.param)))


def check_feet(shots: list[Shot]) -> None:
    for t, now, since in slides(shots):
        assert now < 0.33, (round(t, 2), now)
        assert since < 0.5, (round(t, 2), since)


def test_a_foot_on_the_ground_stays_where_it_is(shots: list[Shot]) -> None:
    """From heel to ball, and in all the time that it is down."""
    check_feet(shots)


def test_nor_does_it_slide_while_she_turns(lap: list[Shot]) -> None:
    check_feet(lap)


def test_no_shoe_goes_through_the_floor(shots: list[Shot], lap: list[Shot]) -> None:
    for s in itertools.chain(shots, lap):
        rig = s.frame.rig
        if s.planted is None or rig is None:
            continue
        for foot, ankle in zip(rig.feet, s.joints.ankle, strict=True):
            a = math.radians(foot.pitch)
            # Toes that stay flat are at the height of the ball.
            toe = 18.0 if foot.toe < 0.5 else BALL
            for along in (-8.0, BALL, toe):
                y = ankle[1] + ANKLE * math.cos(a) + along * math.sin(a)
                assert y < SOLE + 1.2, (round(s.t, 2), foot.pitch, along)


def test_feet_step_through_the_air(shots: list[Shot]) -> None:
    low = max(touch(s, i)[1] for s in shots if s.planted for i in range(2))
    lift = [low - touch(s, i)[1] for s in shots if s.planted for i in range(2) if not s.planted[i]]
    assert min(lift) > -0.3
    assert 3.0 < max(lift) < 16.0


def test_one_foot_is_always_down(shots: list[Shot]) -> None:
    assert all(any(s.planted) for s in shots if s.planted is not None)


# -- nothing jumps ----------------------------------------------------------------------


def paths(shots: list[Shot]) -> Iterator[tuple[float, str, float]]:
    """(when, which joint, units it moved on the screen in that frame)"""
    for a, b in itertools.pairwise(shots):
        for name in ("hip", "knee", "ankle", "shoulder", "elbow", "hand"):
            for i, (p, q) in enumerate(
                zip(getattr(a.joints, name), getattr(b.joints, name), strict=True)
            ):
                moved = math.hypot(b.left + q[0] - a.left - p[0], q[1] - p[1])
                yield b.t, f"{name}{i}", moved


LIMIT = {"hip": 2.5, "knee": 5.0, "ankle": 7.0, "shoulder": 3.0, "elbow": 12.5, "hand": 9.0}


def test_no_joint_jumps(shots: list[Shot], lap: list[Shot]) -> None:
    for t, joint, moved in itertools.chain(paths(shots), paths(lap)):
        assert moved < LIMIT[joint[:-1]], (round(t, 2), joint, round(moved, 1))


def test_nor_does_her_head(shots: list[Shot], lap: list[Shot]) -> None:
    for a, b in itertools.chain(itertools.pairwise(shots), itertools.pairwise(lap)):
        if b.t < a.t:
            continue
        assert abs(b.frame.head_yaw - a.frame.head_yaw) < 5.0, round(b.t, 2)
        assert abs(b.frame.pose.head - a.frame.pose.head) < 1.6, round(b.t, 2)
        assert abs(b.frame.pose.look - a.frame.pose.look) < 2.5, round(b.t, 2)


UPPER = ("yaw", "hips", "twist", "lean", "list", "z", "w", "look", "head", "head_yaw")


@pytest.mark.parametrize("frame", range(0, 78, 2))
@pytest.mark.parametrize("since", ["setting off", "cruising", "turning"])
def test_a_change_of_plan_shows_nowhere(since: str, frame: int) -> None:
    """She is called at any moment of a stride: whatever is drawn goes on from
    where it was, the head as well as the feet."""
    walk = plan(0.0, 0.0, [320.0, 40.0], random.Random(2), STROLL)
    first = walk.legs[0]
    at = {"setting off": first.begin, "cruising": first.lands[4], "turning": first.lands[-1] - 0.3}
    t = at[since] + frame / FPS
    new = walk.stopped(t)
    a, b, c = walk.sample(t), new.sample(t), new.sample(t + 1 / FPS)
    for name in UPPER:
        assert abs(getattr(b, name) - getattr(a, name)) < 0.02, name
        assert abs(getattr(c, name) - getattr(b, name)) < 6.0, name
    for p, q in zip(a.arms, b.arms, strict=True):
        assert math.hypot(q.out - p.out, q.down - p.down, q.ahead - p.ahead) < 0.05
    for f, g in zip(a.feet, b.feet, strict=True):
        assert math.dist((f.x, f.y, f.z), (g.x, g.y, g.z)) < 0.05
        assert abs(g.yaw - f.yaw) < 0.5
    assert math.hypot(b.x - a.x, b.y - a.y) < 0.05


@pytest.mark.parametrize("at", [0.7, 1.2, 1.6, 2.4, 6.0, 15.9, 17.4, 18.6, 21.0, 24.5, 26.5])
@pytest.mark.parametrize("how", ["settle", "cancel"])
def test_she_can_be_stopped_at_any_time(at: float, how: str) -> None:
    """By a word (she finishes the step) or by a hand (she stands at once):
    nothing jumps, and she ends up standing."""
    walk: Stroll | None = crossing()
    actor, last, left = Actor(4), None, 0.0
    ended = None
    for n in range(int((at + 9.0) * FPS)):
        t = n / FPS
        if t >= at and ended is None:
            assert walk is not None
            ended = t
            left = round(walk.at(t).left) / K
            walk = walk.settled(t, "settle") if how == "settle" else None
        now = None if walk is None or t < walk.start else walk.at(t)
        if now is not None:
            left = now.left / K
        stride = None if now is None or now.done else now
        frame = actor.frame(Cue(t=t, state=S.IDLE, key=0, stride=stride, place=left))
        j = solve(rig_from_pose(frame.pose) if frame.rig is None else frame.rig)
        at_now = [
            (left + p[0], p[1]) for name in ("hip", "ankle", "hand") for p in getattr(j, name)
        ]
        if last is not None and t >= at:
            assert max(map(math.dist, at_now, last)) < 9.0, round(t, 2)
        last = at_now
    assert walk is None or walk.at(at + 9.0).done
    assert frame.rig is None


# -- the way a body goes ----------------------------------------------------------------


def straight(pace: Pace = STROLL, far: float = 420.0, seed: int = 1) -> Walk:
    return plan(0.0, 0.0, [far], random.Random(seed), pace)


def test_she_looks_before_she_goes() -> None:
    walk = straight()
    leg = walk.legs[0]
    first = walk.sample(0.3)
    assert first.look > 3.0 and first.head_yaw > 5.0
    assert abs(first.yaw) < 1.0 and all(first.planted)
    # Her weight goes onto the leg that stays, then the other foot leaves.
    assert walk.pelvis(leg.begin)[0] > 5.0
    assert all(walk.sample(leg.begin - 0.02).planted)
    assert not all(walk.sample(leg.begin + 0.1).planted)


def test_she_gathers_speed_and_loses_it() -> None:
    walk = straight()
    t0, t1 = walk.legs[0].begin, walk.legs[0].lands[-1]
    speed = [walk.pelvis(t0 + (t1 - t0) * i / 40)[2] for i in range(41)]
    cruise = sorted(speed)[24]
    assert speed[0] < 0.8 * cruise and speed[-1] < 0.8 * cruise
    assert min(speed[8:33]) > 0.5 * cruise and max(speed) < 1.5 * cruise


def test_she_goes_a_little_too_far_and_comes_back() -> None:
    walk = straight()
    late = [walk.pelvis(walk.end - 1.4 + i / 60)[0] - walk.goal for i in range(84)]
    assert max(late) > 3.0 and min(late) < -0.2
    assert walk.pelvis(walk.end)[0] == pytest.approx(walk.goal, abs=0.05)


def test_arms_go_against_the_legs() -> None:
    walk = straight()
    leg = walk.legs[0]
    for land in leg.lands[2:-2]:
        g = walk.sample(land + 0.04)
        front = 0 if g.feet[0].x > g.feet[1].x else 1
        assert g.arms[1 - front].ahead > g.arms[front].ahead + 12.0


def test_no_two_steps_are_the_same() -> None:
    leg = straight().legs[0]
    steps = [round(b - a, 3) for a, b in itertools.pairwise(leg.places[1:-1])]
    assert len(set(steps)) > len(steps) // 2


def test_paces_differ() -> None:
    def cruise(pace: Pace) -> float:
        leg = straight(pace, 600.0).legs[0]
        return (leg.places[-3] - leg.places[2]) / (leg.lands[-3] - leg.lands[2])

    easy, stroll, brisk = cruise(EASY), cruise(STROLL), cruise(BRISK)
    assert easy < 0.92 * stroll and brisk > 1.15 * stroll


def test_she_turns_round_through_the_front() -> None:
    """Eyes, head, body, feet, in that order, and never through her back."""
    walk = plan(0.0, 0.0, [320.0, 40.0], random.Random(2))
    a, b = walk.legs[0].lands[-1] - 0.5, walk.legs[1].begin + 1.0
    times = [a + i / 60 for i in range(int((b - a) * 60))]
    yaw = [walk.sample(t).yaw for t in times]
    head = [walk.sample(t).head_yaw for t in times]
    assert yaw[0] > 45.0 and yaw[-1] < -45.0 and max(map(abs, yaw)) < 75.0
    assert next(i for i, h in enumerate(head) if h < -15) < next(
        i for i, y in enumerate(yaw) if y < -15
    )


def test_the_turn_is_one_movement() -> None:
    """She does not stop half-way to face us."""
    for seed in range(8):
        walk = plan(0.0, 0.0, [320.0, 40.0], random.Random(seed))
        a = walk.legs[0].lands[-1] - 0.5
        yaw = [walk.sample(a + i / 60).yaw for i in range(120)]
        through = [i for i, y in enumerate(yaw) if abs(y) < 45.0]
        assert len(through) < 0.75 * 60
        assert all(yaw[i + 1] < yaw[i] for i in through[:-1])


def test_the_head_follows_the_body() -> None:
    """It nods a little after the step that makes it, never before."""
    walk = straight()
    t0, t1 = walk.legs[0].lands[2], walk.legs[0].lands[-3]
    n = int((t1 - t0) * 60)
    body = [walk.sample(t0 + i / 60).list for i in range(n)]
    head = [walk.sample(t0 + i / 60).head for i in range(n + 30)]

    def alike(late: int) -> float:
        there = head[late : late + n]
        ma, mb = sum(body) / n, sum(there) / n
        return abs(sum((a - ma) * (b - mb) for a, b in zip(body, there, strict=True)))

    assert 4 <= max(range(30), key=alike) <= 24


def test_her_weight_is_over_the_foot_that_carries_it() -> None:
    """Mid-step, with one foot in the air, the pelvis is over the other one."""
    walk = straight()
    for a, b in itertools.pairwise(walk.legs[0].lands[1:-2]):
        g = walk.sample(a + 0.62 * (b - a))
        assert g.planted.count(True) == 1
        on = g.feet[g.planted.index(True)]
        assert abs(g.x - on.x) < 9.0
        assert g.z * on.z > 0.0  # and towards its side


def test_she_leans_with_her_weight() -> None:
    """Without the edge under her hand she would fall over."""
    walk = crossing()
    pause = next(p for p in walk.parts if p.kind == LEAN)
    for s in film(walk, until=pause.end):
        if pause.start + 1.8 < s.t < pause.end - 1.8:
            chest = sum(p[0] for p in s.joints.shoulder) / 2.0
            assert chest > s.joints.ankle[1][0] + 1.0  # the foot she stands on


def test_the_frame_rate_changes_nothing() -> None:
    slow, fast = (list(film(crossing(), fps=fps, until=30.0)) for fps in (24, 60))
    seen = {round(s.t, 4): s for s in fast}
    shared = [(s, seen[round(s.t, 4)]) for s in slow if round(s.t, 4) in seen]
    assert len(shared) > 200
    for a, b in shared:
        if a.planted is None:
            continue
        for name in ("hip", "knee", "ankle"):
            for p, q in zip(getattr(a.joints, name), getattr(b.joints, name), strict=True):
                assert math.dist(p, q) < 1.0, (a.t, name)


# -- where she goes ---------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(60))
def test_every_way_fits_the_time_and_the_screen(seed: int) -> None:
    rng = random.Random(seed)
    here, home = rng.randrange(8, 1320), rng.randrange(8, 1320)
    budget = rng.uniform(18.0, 52.0)
    walk = plan_stroll(
        ground(here, home), range_px=1470.0, budget=budget, now=0.0, rng=rng, purpose="explore"
    )
    assert walk is not None
    assert walk.end < budget
    for i in range(int(walk.end * 10)):
        m = walk.at(i / 10)
        assert 0.0 <= m.left <= SCREEN.right - SIZE.width
    assert 0.0 <= walk.target <= SCREEN.right - SIZE.width


def test_a_crossing_goes_to_both_edges_and_home() -> None:
    walk = crossing()
    leans = [p for p in walk.parts if p.kind == LEAN and p.walk is None]
    assert [p.side for p in leans] == [1, -1]
    lo, hi = walk.reach
    assert lo < 0.06 * SCREEN.width and hi > 0.94 * SCREEN.width
    assert walk.target == pytest.approx(60.0)


def test_leaning_keeps_the_hand_on_the_edge() -> None:
    walk = crossing()
    pause = next(p for p in walk.parts if p.kind == LEAN)
    hands = [
        s.left + SIZE.width / 2.0 / K + s.joints.hand[1][0]
        for s in film(walk, until=pause.end)
        if pause.start + 1.2 < s.t < pause.end - 1.2
    ]
    assert max(hands) - min(hands) < 0.05
    assert hands[0] == pytest.approx(SCREEN.right / K - 7.0, abs=0.1)


def test_a_plan_costs_nothing_until_it_is_walked() -> None:
    """It is made between two frames, and so is a change of it, late in a long
    walk as well."""
    wide = Rect(0, 25, 3840, 870)
    here = Point(60, wide.bottom - SIZE.height)
    walk = plan_crossing(
        Ground(here, here, SIZE, wide, K), now=0.0, rng=random.Random(4), purpose="cross"
    )
    assert walk is not None and walk.parts[0].walk is not None
    assert not walk.parts[0].walk._wished
    late = walk.start + 0.9 * (walk.parts[0].end - walk.start)
    short = walk.settled(late, "settle").parts[0].walk
    assert short is not None and len(short._wished) < 40


def test_she_stops_soon_wherever_she_is() -> None:
    walk = crossing()
    for i in range(200):
        t = walk.start + (walk.end - walk.start) * i / 200
        assert walk.settled(t, "settle").end - t < 3.2


def test_there_is_no_walk_without_room() -> None:
    tiny = Rect(0, 0, 200, 600)
    g = Ground(Point(20, 450), Point(20, 450), SIZE, tiny, K)
    rng = random.Random(1)
    assert plan_crossing(g, now=0.0, rng=rng, purpose="cross") is None
    assert plan_stroll(g, range_px=5.0, budget=30, now=0, rng=rng, purpose="explore") is None
    assert plan_stroll(ground(), range_px=400, budget=3, now=0, rng=rng, purpose="explore") is None


def test_standing_poses_are_as_they_were_drawn() -> None:
    """Bones change nothing about a hand's or a foot's place in a pose."""
    pose = FoldPose()
    j = solve(rig_from_pose(pose))
    assert j.hand[0][:2] == pytest.approx((pose.lx, pose.ly), abs=0.6)
    assert j.hand[1][:2] == pytest.approx((pose.rx, pose.ry), abs=0.6)
    assert j.ankle[0][0] == pytest.approx(pose.lfx, abs=0.3)
