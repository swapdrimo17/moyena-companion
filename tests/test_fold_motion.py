"""FOLD's acting, without Qt: gravity, follow-through, her performances,
and above all what she does when she does nothing."""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from dataclasses import astuple

import pytest

from moyena.appearance.expressions import Expression
from moyena.appearance.skins import SKINS
from moyena.awareness.model import AppCategory
from moyena.character.ambient import AmbientDirector, AmbientView
from moyena.character.behaviours import CATALOGUE
from moyena.character.fold.activities import (
    ACTIVITIES,
    FOLD_CATALOGUE,
    SCORES,
    catalogue_for,
    implemented,
)
from moyena.character.fold.actor import FAST, IDLE, SLOW, Actor, Cue
from moyena.character.fold.life import MOMENTS, RECENT_MOMENTS
from moyena.character.fold.pose import JOINTS, FoldFrame, FoldPose
from moyena.character.fold.springs import GRAVITY, Air, Springs
from moyena.character.reactions import ReactionKind
from moyena.character.state import CharacterModel
from moyena.character.utility import Context, context_multiplier, drowsiness, stillness, suppression
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.state.schema import ActivityState, ComputerState
from moyena.ui.fold_props import desk, feel, play, talk

RECORDS = {b.id: b for b in FOLD_CATALOGUE}
PLAYED = sorted(SCORES)
LEAPS = ("fold_happy_hops", "fold_victory_leap", "arrive")
SKIPS = "fold_skip_along"  # leaves the ground too, a little


def film(
    seconds: float,
    cue: Callable[..., dict[str, object]] = lambda _t: {},
    *,
    fps: int = 60,
    seed: int = 1,
    actor: Actor | None = None,
    start: float = 0.0,
) -> list[FoldFrame]:
    actor = actor or Actor(seed)
    out = []
    for i in range(round(seconds * fps)):
        t = start + i / fps
        base: dict[str, object] = {"t": t, "state": S.IDLE, "key": 0}
        out.append(actor.frame(Cue(**(base | cue(t)))))  # type: ignore[arg-type]
    return out


def clip(behaviour: str, length: float, start: float = 1.0) -> Callable[[float], dict[str, object]]:
    """The director's clip, from ``start`` on, then plain breathing."""

    def cue(t: float) -> dict[str, object]:
        if not start <= t < start + length:
            return {"key": 0 if t < start else 2}
        view = AmbientView(behaviour, (t - start) / length, False, length)
        return {"key": 1, "ambient": view}

    return cue


def seconds_of(behaviour: str) -> float:
    return sum(RECORDS[behaviour].duration) / 2.0


# -- the register ----------------------------------------------------------------------


def test_the_register_holds_all_36_and_ours() -> None:
    assert [a.number for a in ACTIVITIES] == list(range(1, 38))
    assert len({a.id for a in ACTIVITIES}) == 37
    assert implemented() == ACTIVITIES  # all but natural idle, which is ``Life``: it never stops
    for a in ACTIVITIES:
        assert a.record is not None
        assert a.record.id == a.id and a.record in FOLD_CATALOGUE
    assert ACTIVITIES[0].group == "Hello & attention" and ACTIVITIES[35].group == "After hours"
    assert ACTIVITIES[36].group == ACTIVITIES[14].group == "At the desk"


def test_no_two_animators_gave_a_thing_the_same_name() -> None:
    for table in ("PIECES", "PROPS", "MARKS"):
        names = [n for m in (talk, feel, desk, play) for n in getattr(m, table)]
        assert len(names) == len(set(names)), table


def test_only_fold_has_folds_activities() -> None:
    assert catalogue_for(SKINS["fold"]) == FOLD_CATALOGUE
    assert catalogue_for(SKINS["jelly_mochi"]) == CATALOGUE
    assert not {a.id for a in ACTIVITIES} & {b.id for b in CATALOGUE}


# -- springs and gravity ---------------------------------------------------------------


def test_springs_trace_the_same_motion_at_any_frame_rate() -> None:
    seen = []
    for fps in (24, 60, 120):
        s = Springs()
        for _ in range(fps // 2):
            s.step(FoldPose(head=20.0, y=8.0, ry=80.0), 1.0 / fps)
        seen.append((s.at.head, s.at.y, s.at.ry))
    for a, b in itertools.pairwise(seen):
        assert a == pytest.approx(b, abs=1.6)


def test_the_head_overshoots_and_the_feet_do_not() -> None:
    s = Springs()
    s.snap(FoldPose(head=0.0))
    heads, feet = [], []
    for _ in range(120):
        s.step(FoldPose(head=10.0, lfx=-9.0), 1 / 60)
        heads.append(s.at.head)
        feet.append(s.at.lfx)
    assert max(heads) > 10.8 and heads[-1] == pytest.approx(10.0, abs=0.1)
    assert max(feet) < -9.0 + 0.1


@pytest.mark.parametrize("height", [10.0, 30.0])
@pytest.mark.parametrize("fps", [24, 60])
def test_a_jump_obeys_gravity(height: float, fps: int) -> None:
    air, t, top = Air(), 0.0, 0.0
    air.jump(height)
    impact = 0.0
    while air.flying:
        impact = air.step(1 / fps)
        t += 1 / fps
        top = max(top, air.height)
    assert t == pytest.approx(2.0 * math.sqrt(2.0 * height / GRAVITY), abs=1.5 / fps)
    assert top == pytest.approx(height, rel=0.06)
    assert impact == pytest.approx(math.sqrt(2.0 * GRAVITY * height), rel=1e-6)


# -- the performances ------------------------------------------------------------------


@pytest.mark.parametrize("fps", [24, 60])
@pytest.mark.parametrize("behaviour", PLAYED)
def test_nothing_jumps_and_she_comes_back_to_rest(behaviour: str, fps: int) -> None:
    length = seconds_of(behaviour)
    frames = film(length + 4.0, clip(behaviour, length), fps=fps)
    limits = {"look": 9.0, "look_y": 9.0, "lift": 260.0 / fps}
    for a, b in itertools.pairwise(frames):
        for joint in JOINTS:
            step = abs(getattr(a.pose, joint) - getattr(b.pose, joint))
            assert step <= limits.get(joint, 900.0 / fps), (behaviour, joint, step)
    last = frames[-1]
    assert last.pose.sit < 0.02 and last.pose.lift == 0.0 and last.prop is None
    assert last.pose.ly == pytest.approx(150.0, abs=26.0)
    assert last.eyes in ("open", "joy")  # a small moment may have begun


@pytest.mark.parametrize("behaviour", PLAYED)
def test_every_performance_does_something_and_no_two_takes_are_alike(behaviour: str) -> None:
    length = seconds_of(behaviour)
    takes = [film(length, clip(behaviour, length, 0.5), fps=30, seed=s) for s in (1, 2)]
    for frames in takes:
        span = max(
            max(getattr(f.pose, j) for f in frames) - min(getattr(f.pose, j) for f in frames)
            for j in JOINTS
        )
        assert span > (10.0 if behaviour != "arrive" else 6.0)
    gap = max(abs(a.pose.head - b.pose.head) for a, b in zip(*takes, strict=True))
    assert gap > (1.0 if behaviour != "arrive" else 0.2)


@pytest.mark.parametrize("behaviour", LEAPS)
def test_a_leap_is_wound_up_flies_and_lands_with_a_rebound(behaviour: str) -> None:
    length = seconds_of(behaviour)
    frames = film(length + 1.0, clip(behaviour, length))
    lifts = [f.pose.lift for f in frames]
    off = next(i for i, x in enumerate(lifts) if x > 0.5)
    down = next(i for i in range(off, len(lifts)) if lifts[i] == 0.0)
    rest = frames[55].pose.y
    if behaviour != "arrive":  # that one starts at once, as the maintainer asked
        assert max(f.pose.y for f in frames[60:off]) > rest + 4.0  # the crouch
    landing = [f.pose.y for f in frames[down : down + 40]]
    assert max(landing[:14]) > rest + 4.0  # the knees take it up
    assert max(lifts) > 10.0


def test_she_pushes_off_with_straight_knees_and_lands_on_her_feet() -> None:
    length = seconds_of("fold_victory_leap")
    frames = film(length + 1.0, clip("fold_victory_leap", length), fps=120)
    lifts = [f.pose.lift for f in frames]
    off = next(i for i, x in enumerate(lifts) if x > 0.2)
    down = next(i for i in range(off, len(lifts)) if lifts[i] == 0.0)
    assert frames[off].pose.y < 3.5
    touch = frames[down].pose
    assert abs(touch.lfx + 19.0) < 6.0 and touch.lfy < 3.0


def test_a_leap_cut_in_the_air_still_comes_down() -> None:
    length = seconds_of("fold_victory_leap")
    actor = Actor(3)
    play = clip("fold_victory_leap", length, 0.0)
    t = 0.0
    while actor.springs.at.lift < 12.0:
        actor.frame(Cue(**({"t": t, "state": S.IDLE, "key": 0} | play(t))))  # type: ignore[arg-type]
        t += 1 / 60
        assert t < length
    after = film(1.5, lambda _t: {"key": 9}, actor=actor, start=t)
    assert after[0].pose.lift > 8.0 and after[-1].pose.lift == 0.0
    assert max(f.pose.lift for f in after) < 45.0


def test_reading_has_a_book_and_sleeping_has_closed_eyes() -> None:
    length = seconds_of("fold_page_turn")
    reading = film(length, clip("fold_page_turn", length, 0.0), fps=24)
    assert any(f.prop is not None and 0.2 < f.prop.turn < 0.8 for f in reading)
    assert max(f.pose.sit for f in reading) > 0.95
    length = seconds_of("fold_fast_asleep")
    asleep = film(length, clip("fold_fast_asleep", length, 0.0), fps=24)
    middle = asleep[len(asleep) // 2]
    assert middle.eyes == "closed" and any(e.kind == "zz" for e in middle.effects)


# -- doing nothing ---------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_she_is_never_frozen_and_never_bounces(seed: int) -> None:
    frames = film(240.0, fps=24, seed=seed)
    for i in range(0, len(frames) - 48, 24):
        window = frames[i : i + 48]
        assert max(f.pose.y for f in window) - min(f.pose.y for f in window) > 0.2
    assert all(f.pose.lift == 0.0 for f in frames)
    # Quiet: from one frame to the next no limb moves faster than a gesture.
    fastest = max(abs(a.pose.y - b.pose.y) for a, b in itertools.pairwise(frames)) * 24
    assert fastest < 60.0
    assert len({f.eyes for f in frames}) >= 2  # and sometimes she smiles


def test_her_weight_goes_from_one_leg_to_the_other() -> None:
    xs = [f.pose.x for f in film(120.0, fps=24, seed=4)]
    assert max(xs) > 2.0 and min(xs) < -2.0


def test_no_two_minutes_of_idling_are_alike() -> None:
    frames = film(120.0, fps=24, seed=5)
    a, b = frames[: 60 * 24], frames[60 * 24 :]
    apart = sum(abs(x.pose.head - y.pose.head) > 1.0 for x, y in zip(a, b, strict=True))
    assert apart > 0.4 * len(a)


def test_small_moments_come_at_irregular_times_and_do_not_repeat() -> None:
    actor = Actor(6)
    starts: list[tuple[float, str]] = []
    was = None
    for i in range(600 * 24):
        actor.frame(Cue(t=i / 24, state=S.IDLE, key=0))
        now = actor.life.moment
        if now is not None and now is not was:
            starts.append((i / 24, now.id))
        was = now
    names = [name for _t, name in starts]
    assert 30 < len(names) < 90 and len(set(names)) >= len(MOMENTS) - 1
    for i in range(RECENT_MOMENTS, len(names)):
        assert names[i] not in names[i - RECENT_MOMENTS : i]
    gaps = [b - a for (a, _), (b, _) in itertools.pairwise(starts)]
    assert max(gaps) - min(gaps) > 10.0  # and now and then a long quiet spell


def test_blinks_are_quick_and_irregular() -> None:
    lids = [f.lids for f in film(120.0, fps=60, seed=7)]
    shut = [i / 60 for i in range(1, len(lids)) if lids[i] > 0.5 >= lids[i - 1]]
    assert 14 < len(shut) < 70
    gaps = [b - a for a, b in itertools.pairwise(shut)]
    assert max(gaps) > 2.0 * sorted(gaps)[len(gaps) // 4]


def test_her_eyes_live_on_through_a_long_moment() -> None:
    """Hands folded for seven seconds is no reason to stare."""
    clasp = next(m for m in MOMENTS if m.id == "clasp")
    stares = []
    for seed in range(12):
        actor = Actor(seed)
        film(1.0, actor=actor)
        actor.life.play(clasp)
        looks = [f.pose.look for f in film(5.0, actor=actor, start=1.0)]
        stares.append(max(looks) - min(looks))
    assert min(stares) > 0.1 and sorted(stares)[6] > 0.6


def test_only_the_foot_without_her_weight_taps() -> None:
    toes = next(m for m in MOMENTS if m.id == "toes")
    for stance in (-1.0, 1.0):
        for seed in range(6):
            actor = Actor(seed)
            actor.life._stand_on(stance)
            film(2.0, actor=actor)
            actor.life.play(toes)
            frames = film(2.0, actor=actor, start=2.0)
            taps = [max(abs(getattr(f.pose, j)) for f in frames) for j in ("lfa", "rfa")]
            assert (taps[0] > taps[1]) == (stance > 0)


def test_a_sigh_is_one_breath() -> None:
    actor, t = Actor(3), 0.0
    sighs = 0
    was = None
    for _ in range(900 * 24):
        frame = actor.frame(Cue(t=t, state=S.IDLE, key=0))
        now = actor.life.moment
        if now is not None and now.id == "sigh" and now is not was:
            assert actor.life.breath.sighing
            assert actor.life.breath.value < 0.2  # it starts at the bottom of the breath
            sighs += 1
        was, t = now, t + 1 / 24
        assert frame.pose.lift == 0.0
    assert sighs >= 2


def test_reading_has_no_metronome() -> None:
    length = seconds_of("fold_page_turn")
    frames = film(length, clip("fold_page_turn", length, 0.0), fps=30)
    looks = [f.pose.look for f in frames[60:-60]]
    back = [i / 30 for i in range(3, len(looks)) if looks[i] < looks[i - 3] - 4.0]
    lines = [b - a for a, b in itertools.pairwise(back) if b - a > 0.5]
    assert len(lines) > 6 and max(lines) - min(lines) > 0.8
    frowning = sum(f.eyes == "focus" for f in frames) / len(frames)
    assert 0.08 < frowning < 0.4


def test_hushed_leaves_breathing_and_blinking() -> None:
    actor = Actor(2)
    frames = film(60.0, lambda _t: {"hushed": True}, actor=actor, fps=24)[48:]
    for joint in ("x", "torso", "lfx", "rfx", "lfa", "rfa", "look", "look_y", "lift", "sit"):
        values = [getattr(f.pose, joint) for f in frames]
        assert max(values) - min(values) < 0.05, joint
    assert max(f.pose.y for f in frames) - min(f.pose.y for f in frames) > 0.5
    assert max(f.lids for f in frames) > 0.6
    assert {f.eyes for f in frames} == {"open"}


def test_at_night_she_sinks_and_her_lids_get_heavy() -> None:
    day = film(60.0, fps=24, seed=8)[-240:]
    night = film(60.0, lambda _t: {"drowsy": 0.9}, fps=24, seed=8)[-240:]

    def mean(frames: list[FoldFrame], of: Callable[[FoldFrame], float]) -> float:
        return sum(map(of, frames)) / len(frames)

    assert mean(night, lambda f: f.pose.head_y) > mean(day, lambda f: f.pose.head_y) + 1.0
    assert mean(night, lambda f: f.lids) > mean(day, lambda f: f.lids) + 0.2


# -- answering -------------------------------------------------------------------------


def test_a_touch_shows_in_the_next_frame_whatever_she_is_doing() -> None:
    for state in (S.IDLE, S.CONVERSING, S.CHECKING_IN):
        actor, still = Actor(3), Actor(3)
        for i in range(120):
            cue = Cue(t=i / 60, state=state, key=1)
            actor.frame(cue)
            still.frame(cue)
        actor.touch()
        cue = Cue(t=2.0, state=state, key=1)
        touched, plain = actor.frame(cue), still.frame(cue)
        assert touched.eye_scale > plain.eye_scale + 0.1
        assert abs(touched.pose.y - plain.pose.y) + abs(touched.pose.head - plain.pose.head) > 0.5
        assert actor.pace == FAST


def test_clicks_bring_different_answers() -> None:
    actor, t, seen = Actor(1), 0.0, []
    for key in range(3):
        film(0.2, lambda _t, k=key: {"state": S.REACTING, "key": k}, actor=actor, start=t)
        seen.append(actor.performing)
        t += 0.2
        film(4.0, lambda _t, k=key: {"key": 10 + k}, actor=actor, start=t)
        assert actor.performing is None
        t += 4.0
    assert len(set(seen)) == 3


def test_good_news_is_not_always_celebrated_the_same_way() -> None:
    actor, seen = Actor(2), []
    for i in range(4):
        answer = Cue(
            t=5.0 * i, state=S.REACTING, key=i, reaction=ReactionKind.HAPPY_HOP, answering=True
        )
        actor.frame(answer)
        seen.append(actor.performing)
        film(4.9, lambda _t, k=i: {"key": 10 + k}, actor=actor, start=5.0 * i + 0.05)
    assert set(seen) == {"happy_hops", "giggles", "victory_leap"}
    assert all(a != b for a, b in itertools.pairwise(seen))


def test_her_words_have_a_face_that_does_not_freeze() -> None:
    for expression in Expression:
        frames = film(
            9.0, lambda _t, e=expression: {"state": S.CONVERSING, "key": 1, "expression": e}
        )[120:]
        heads = [f.pose.head for f in frames]
        assert max(heads) - min(heads) > 0.8, expression


def test_an_interrupted_book_folds_away() -> None:
    actor = Actor(1)
    length = seconds_of("fold_page_turn")
    film(length / 2, clip("fold_page_turn", length, 0.0), actor=actor, fps=30)
    after = film(1.0, lambda _t: {"state": S.CONVERSING, "key": 5}, actor=actor, start=length / 2)
    assert after[0].prop is not None and after[-1].prop is None
    amounts = [f.prop.amount for f in after if f.prop is not None]
    assert amounts == sorted(amounts, reverse=True)


# -- quiet settings --------------------------------------------------------------------


def test_calm_mode_keeps_her_on_the_ground() -> None:
    for kind in (ReactionKind.HAPPY_HOP,) * 4:
        frames = film(
            4.0,
            lambda t, k=kind: {
                "state": S.REACTING,
                "key": 1,
                "calm": True,
                "answering": True,
                "reaction": k if t == 0.0 else None,
            },
        )
        assert all(f.pose.lift == 0.0 for f in frames)


@pytest.mark.parametrize("behaviour", [b for b in PLAYED if b != "arrive"])
def test_reduce_motion_is_one_still_picture_that_fades_in(behaviour: str) -> None:
    length = seconds_of(behaviour)
    play = clip(behaviour, length, 0.5)
    frames = film(length, lambda t: play(t) | {"reduced": True}, fps=30)
    shown = [f for f in frames[20:] if f.under is None]
    assert len(shown) > 10
    for joint in JOINTS:
        values = [getattr(f.pose, joint) for f in shown]
        assert max(values) - min(values) < 2.5, joint  # a breath, no more
    assert all(f.pose.lift == 0.0 for f in frames)
    assert any(f.under is not None and 0.0 < f.shown < 1.0 for f in frames)


def test_reduce_motion_never_shows_an_old_picture_again() -> None:
    actor = Actor(1)
    length = seconds_of("fold_page_turn")
    play = clip("fold_page_turn", length, 0.0)
    film(5.0, lambda t: play(t) | {"reduced": True}, actor=actor, fps=30)
    film(5.0, lambda _t: {"key": 3}, actor=actor, start=5.0)
    again = film(1.0, lambda _t: {"key": 3, "reduced": True}, actor=actor, start=10.0)
    assert again[0].under is not None and again[0].under.prop is None
    assert again[-1].under is None


def test_a_very_low_frame_rate_does_not_freeze_her() -> None:
    length = seconds_of("fold_page_turn")
    frames = film(length, clip("fold_page_turn", length, 0.0), fps=1)
    assert max(f.pose.sit for f in frames) > 0.9


def test_she_asks_for_frames_only_when_she_needs_them() -> None:
    actor = Actor(1)
    film(4.0, actor=actor)
    assert actor.pace == IDLE
    film(4.0, lambda _t: {"hushed": True}, actor=actor, start=4.0)
    paces = set()
    for i in range(1200):
        actor.frame(Cue(t=8.0 + i / 60, state=S.IDLE, key=0, hushed=True))
        paces.add(actor.pace)
        assert actor.frame_shown is not None
        if actor.pace == SLOW:
            assert actor.frame_shown.lids == 0.0
    assert paces == {SLOW, IDLE}  # quicker only for a blink
    actor.frame(Cue(t=28.1, state=S.DRAGGING, key=1))
    assert actor.pace == FAST


def test_a_pause_is_taken_up_where_it_was_left() -> None:
    actor = Actor(1)
    asleep = film(3.0, lambda _t: {"state": S.SLEEPING, "key": 1}, actor=actor)[-1]
    assert asleep.pose.sit > 0.95 and asleep.eyes == "closed"
    woken = actor.frame(Cue(t=600.0, state=S.IDLE, key=2))
    assert woken.pose.sit == pytest.approx(asleep.pose.sit, abs=0.05)
    assert film(2.0, lambda _t: {"key": 2}, actor=actor, start=600.02)[-1].pose.sit < 0.05


# -- when what fits --------------------------------------------------------------------


@pytest.mark.parametrize(
    "context",
    [
        Context(quiet=True),
        Context(calm=True),
        Context(mic_in_use=True),
        Context(category=AppCategory.MEETING),
        Context(computer=ComputerState.LOCKED),
    ],
)
def test_calls_and_quiet_mode_rule_out_every_activity(context: Context) -> None:
    for b in FOLD_CATALOGUE:
        if b.flourish:
            assert suppression(b, context) is not None, b.id
    if context.computer is not ComputerState.LOCKED:
        assert stillness(context) is not None


def test_the_model_hushes_her_behind_a_locked_screen_too() -> None:
    model = CharacterModel(EventBus(), ambient=True, seed=1)
    assert not model.still
    for computer in (ComputerState.LOCKED, ComputerState.SLEEPING):
        model.set_context(computer=computer)
        assert model.still
    model.set_context(computer=ComputerState.AVAILABLE)
    assert not model.still
    model.set_context(quiet=True)
    assert model.still


def test_a_context_with_nothing_special_leaves_her_free() -> None:
    assert stillness(Context()) is None
    assert stillness(Context(activity=ActivityState.ACTIVE, hour=3)) is None


def test_night_and_long_sessions_change_what_she_chooses() -> None:
    def suits(bid: str, **facts: object) -> float:
        return context_multiplier(RECORDS[bid], Context(**facts))  # type: ignore[arg-type]

    assert suits("fold_fast_asleep", hour=1) > 4 * suits("fold_fast_asleep", hour=15)
    assert suits("fold_happy_hops", hour=1) < 0.5 * suits("fold_happy_hops", hour=15)
    assert suits("fold_page_turn", long_stretch=True) > 2 * suits("fold_page_turn")
    assert suits("fold_page_turn", activity=ActivityState.ACTIVE) > 1.0
    assert drowsiness(Context(hour=2)) > 0.5 > drowsiness(Context(hour=22)) > 0.0
    assert drowsiness(Context(hour=14)) == drowsiness(Context()) == 0.0


def day(director: AmbientDirector, seconds: float, start: float = 0.0) -> list[str]:
    seen, now = [], start
    while now < start + seconds:
        assert director.deadline is not None
        now = director.deadline
        director.advance(now)
        view = director.view(now)
        assert view is not None
        seen.append(view.id)
    return seen


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_she_keeps_herself_busy_without_repeating_herself(seed: int) -> None:
    director = AmbientDirector(seed=seed, catalogue=FOLD_CATALOGUE)
    director.enter(0.0)
    played = [b for b in day(director, 4 * 3600.0) if RECORDS[b].flourish]
    assert len(set(played)) > 18  # over a whole week: ``test_fold_day``
    for before, after in itertools.pairwise(played):
        assert before != after
    assert 20 < len(played) < 90 * 4


def test_a_new_look_keeps_preferences_history_and_cooldowns() -> None:
    director = AmbientDirector(seed=1, catalogue=CATALOGUE)
    director.set_preferences(hop_frequency="off", arrival=False, activity_frequency="now_and_then")
    director.enter(0.0)
    day(director, 1800.0)
    history = director.history
    now = 1900.0
    director.set_catalogue(FOLD_CATALOGUE, now)
    assert set(history[1:]) <= {*director.history} | {b.id for b in CATALOGUE}
    assert {*LEAPS, SKIPS, "explore"} == director.disabled
    page = next(b for b in director._catalogue if b.id == "fold_page_turn")
    assert page.cooldown > RECORDS["fold_page_turn"].cooldown
    view = director.view(now)
    assert view is not None and view.id in RECORDS
    assert set(director.cooldowns(now)) <= set(RECORDS)
    director.set_preferences(hop_frequency="more", arrival=True, activity_frequency="often")
    hops = next(b for b in director._catalogue if b.id == "fold_happy_hops")
    assert hops.cooldown < RECORDS["fold_happy_hops"].cooldown
    assert not director.set_catalogue(FOLD_CATALOGUE, now)  # nothing to do
    with pytest.raises(ValueError):
        director.set_catalogue((RECORDS["fold_page_turn"],), now)


def test_the_same_seed_gives_the_same_performance() -> None:
    a, b = (film(20.0, fps=24, seed=11) for _ in range(2))
    assert [astuple(f.pose) for f in a] == [astuple(f.pose) for f in b]
    assert a[-1] == b[-1]
