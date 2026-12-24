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
    FOREARM,
    SHIN,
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
    return Ground(Point(x, y), Point(x if home is None else home, y), SIZE, SCREEN, 8, K)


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


def film(walk: Stroll, *, fps: int = FPS, until: float | None = None) -> Iterator[Shot]:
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


def contact(shot: Shot, i: int) -> tuple[float, float]:
    """Where the drawn foot touches the ground, on the screen."""
    assert shot.frame.rig is not None
    foot, ankle = shot.frame.rig.feet[i], shot.joints.ankle[i]
    ax, up, _ = ankle_over(foot.yaw, foot.pitch)
    return shot.left + ankle[0] - ax, ankle[1] + up


def test_a_foot_on_the_ground_stays_where_it_is(shots: list[Shot]) -> None:
    """Heel, flat or on the ball, the point of contact does not move; it goes
    from one to the next along the shoe. Under a third of a pixel in a frame."""
    worst = 0.0
    for a, b in itertools.pairwise(shots):
        if a.planted is None or b.planted is None:
            continue
        for i in range(2):
            fa, fb = (s.frame.rig.feet[i] for s in (a, b) if s.frame.rig is not None)
            same = (fa.pitch > 0.0) == (fb.pitch > 0.0) and (fa.pitch < 0.0) == (fb.pitch < 0.0)
            if a.planted[i] and b.planted[i] and same:
                worst = max(worst, math.dist(contact(a, i), contact(b, i)) * K)
    assert worst < 0.33


def test_feet_step_through_the_air(shots: list[Shot]) -> None:
    low = max(contact(s, i)[1] for s in shots if s.planted for i in range(2))
    lift = [
        low - contact(s, i)[1] for s in shots if s.planted for i in range(2) if not s.planted[i]
    ]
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


def test_no_joint_jumps(shots: list[Shot]) -> None:
    limit = {"hip": 2.5, "knee": 5.0, "ankle": 7.0, "shoulder": 3.0, "elbow": 13.0, "hand": 9.0}
    for t, joint, moved in paths(shots):
        assert moved < limit[joint[:-1]], (round(t, 2), joint, round(moved, 1))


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


def test_the_frame_rate_changes_nothing() -> None:
    walk = straight()
    for t in (0.4, 1.7, 3.33, 5.01):
        assert walk.sample(t) == straight().sample(t)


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
    assert walk.end < budget + 1.5  # what is over is cut short on the way
    for i in range(int(walk.end * 10)):
        m = walk.at(i / 10)
        assert 0.0 <= m.left <= SCREEN.right - SIZE.width
    assert 8.0 <= walk.target <= SCREEN.right - SIZE.width - 8.0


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


def test_there_is_no_walk_without_room() -> None:
    tiny = Rect(0, 0, 200, 600)
    g = Ground(Point(20, 450), Point(20, 450), SIZE, tiny, 8, K)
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
