"""Moyena's short reactions around the speech bubble (Phase 5C.2), as pure
timelines and as a player on a fake clock."""

from __future__ import annotations

import itertools

import pytest

from moyena.appearance.expressions import FACES, Expression
from moyena.appearance.schema import Face
from moyena.character.pose import Pose
from moyena.character.reactions import (
    CALM,
    FADE_SECONDS,
    IDENTITY,
    MAX_SQUASH,
    REDUCED_FACE_SECONDS,
    WIND_UP_LEAD,
    CharacterReactions,
    Motion,
    ReactionFrame,
    ReactionKind,
    apply_to_face,
    apply_to_pose,
    duration,
    frame_at,
    reaction_for_reply,
)
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import Reply
from tests.conftest import FakeClock

K = ReactionKind
S = CharacterState
STEP = 0.002
ALL = list(itertools.product(ReactionKind, Motion))


def samples(kind: ReactionKind, motion: Motion) -> list[tuple[float, ReactionFrame]]:
    end = duration(kind, motion)
    n = round(end / STEP)
    return [(i * STEP, frame_at(kind, motion, i * STEP)) for i in range(n + 1)]


def face_amount(f: ReactionFrame) -> float:
    return f.eye_widen + f.brow_raise + f.gaze_y + f.smile + f.lids + f.face_mix


# -- timelines ------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "motion"), ALL)
def test_every_reaction_starts_and_ends_exactly_at_rest(kind: ReactionKind, motion: Motion) -> None:
    end = duration(kind, motion)
    assert frame_at(kind, motion, 0.0) == IDENTITY
    assert frame_at(kind, motion, end) == IDENTITY
    assert frame_at(kind, motion, end + 5.0) == IDENTITY
    assert any(f != IDENTITY for _, f in samples(kind, motion))
    assert end <= 0.6


@pytest.mark.parametrize(("kind", "motion"), ALL)
def test_reactions_are_continuous(kind: ReactionKind, motion: Motion) -> None:
    """No jumps: consecutive 2 ms samples stay close (the first and last too)."""
    frames = [f for _, f in samples(kind, motion)]
    for a, b in itertools.pairwise(frames):
        assert abs(a.squash - b.squash) < 0.004
        assert abs(a.lift - b.lift) < 0.002
        assert abs(face_amount(a) - face_amount(b)) < 0.06


def test_the_timings_asked_for() -> None:
    n = Motion.NORMAL
    # Wind-up: ~7 % squash at 140 ms, eyes ~30 % wider, brows up, then released.
    peak = frame_at(K.WIND_UP, n, 0.14)
    assert peak.squash == pytest.approx(1.07)
    assert peak.eye_widen == pytest.approx(0.30)
    assert peak.brow_raise > 0.4
    assert min(f.squash for _, f in samples(K.WIND_UP, n)) < 1.0  # the soft spring's pop
    assert duration(K.WIND_UP, n) == pytest.approx(0.44)
    assert WIND_UP_LEAD < 0.14  # the bubble starts while Moyena is still winding up
    # Take a break: a happy squint and a small hop, 560 ms.
    assert duration(K.HAPPY_HOP, n) == pytest.approx(0.56)
    happy = frame_at(K.HAPPY_HOP, n, 0.24)
    assert happy.face is Expression.HAPPY and happy.face_mix == pytest.approx(1.0)
    assert max(f.lift for _, f in samples(K.HAPPY_HOP, n)) == pytest.approx(0.05, abs=1e-3)
    # Still working: one gentle dip, 300-460 ms.
    assert 0.30 <= duration(K.NOD, n) <= 0.46
    dips = [f.squash for _, f in samples(K.NOD, n)]
    peaks = [b for a, b, c in zip(dips, dips[1:], dips[2:], strict=False) if a < b >= c]
    assert len(peaks) == 1 and peaks[0] == pytest.approx(1.05, abs=1e-3)
    # Settle: soft, no lift, no overshoot.
    assert all(f.lift == 0.0 and f.squash >= 1.0 for _, f in samples(K.SETTLE, n))


@pytest.mark.parametrize(("kind", "motion"), ALL)
def test_no_reaction_squashes_more_than_the_hit_room_allows(
    kind: ReactionKind, motion: Motion
) -> None:
    assert all(f.squash <= MAX_SQUASH + 1e-9 for _, f in samples(kind, motion))


@pytest.mark.parametrize("kind", list(ReactionKind))
def test_calm_is_smaller_with_no_overshoot_and_no_hop(kind: ReactionKind) -> None:
    normal = samples(kind, Motion.NORMAL)
    calm = samples(kind, Motion.CALM)
    biggest = max(abs(f.squash - 1.0) for _, f in normal)
    for _, f in calm:
        assert f.lift == 0.0
        assert 1.0 <= f.squash <= 1.0 + CALM * biggest + 1e-9  # never below rest: no pop
        assert f.eye_widen <= CALM * 0.30 + 1e-9
    assert max(abs(f.squash - 1.0) for _, f in calm) > 0.0


@pytest.mark.parametrize("kind", list(ReactionKind))
def test_reduced_motion_changes_the_face_only_and_quickly(kind: ReactionKind) -> None:
    frames = samples(kind, Motion.REDUCED)
    assert all(not f.moves_body for _, f in frames)
    amounts = [(t, face_amount(f)) for t, f in frames]
    top = max(a for _, a in amounts)
    assert top > 0.0
    start = next(t for t, a in amounts if a > 0.0)
    full = next(t for t, a in amounts if a >= top - 1e-6)
    last_full = max(t for t, a in amounts if a >= top - 1e-6)
    gone = next(t for t, a in amounts if t > last_full and a == 0.0)
    assert full - start <= REDUCED_FACE_SECONDS + STEP
    assert gone - last_full <= REDUCED_FACE_SECONDS + STEP


def test_every_reply_has_a_reaction() -> None:
    assert reaction_for_reply(Reply.TAKE_BREAK) is K.HAPPY_HOP
    assert reaction_for_reply(Reply.STILL_WORKING) is K.NOD
    assert reaction_for_reply(Reply.JUST_BROWSING) is K.NOD
    for reply in (Reply.DONT_DISTURB, Reply.SKIP, Reply.REMIND_LATER):
        assert reaction_for_reply(reply) is K.SETTLE
    assert {reaction_for_reply(r) for r in Reply} <= set(ReactionKind)


# -- composing --------------------------------------------------------------------------


def test_identity_changes_nothing() -> None:
    pose = Pose(0.02, 1.01, "open", look=0.3)
    face = FACES[Expression.CURIOUS]
    assert apply_to_pose(pose, IDENTITY) is pose
    assert apply_to_face(face, IDENTITY) is face


def test_the_squash_keeps_the_volume() -> None:
    """The renderer draws x by squash and y by 1/squash, so area is kept."""
    from moyena.ui.renderer import CharacterRenderer  # noqa: PLC0415 (Qt-free use)

    r = CharacterRenderer()
    rest = r._body(102, 120, Pose(0.0, 1.0, "open"))
    for kind, motion in ALL:
        for _, f in samples(kind, motion)[::10]:
            body = r._body(102, 120, apply_to_pose(Pose(0.0, 1.0, "open"), f))
            area = body.width() * body.height()
            assert area == pytest.approx(rest.width() * rest.height(), rel=1e-9)


def test_face_offsets_stay_in_range() -> None:
    for kind, motion in ALL:
        for _, f in samples(kind, motion)[::5]:
            for expression in Expression:
                apply_to_face(FACES[expression], f)  # Face validates its ranges
    wide = apply_to_face(Face(eye_scale=1.5), ReactionFrame(eye_widen=0.3))
    assert wide.eye_scale == 1.6


# -- the player -----------------------------------------------------------------------------


@pytest.fixture
def player(clock: FakeClock) -> CharacterReactions:
    return CharacterReactions(clock)


@pytest.mark.parametrize("kind", list(ReactionKind))
def test_each_reaction_stops_by_itself(
    player: CharacterReactions, clock: FakeClock, kind: ReactionKind
) -> None:
    changes: list[int] = []
    player.on_change = lambda: changes.append(1)
    assert player.play(kind)
    assert changes == [1]
    assert player.active() and player.kind is kind
    clock.advance(0.05)
    assert player.frames() != ()
    clock.advance(duration(kind, Motion.NORMAL))
    assert not player.active()
    assert player.kind is None
    assert player.frames() == ()
    assert player.remaining() == 0.0


def compose(player: CharacterReactions) -> tuple[Pose, Face]:
    pose, face = Pose(0.0, 1.0, "open"), FACES[Expression.CURIOUS]
    for f in player.frames():
        pose, face = apply_to_pose(pose, f), apply_to_face(face, f)
    return pose, face


def test_a_new_reaction_takes_over_without_a_jump(
    player: CharacterReactions, clock: FakeClock
) -> None:
    player.play(K.WIND_UP)
    clock.advance(0.12)  # wound up
    before = compose(player)
    player.play(K.NOD)
    assert compose(player) == before  # the same instant: nothing jumps
    clock.advance(FADE_SECONDS + 1e-9)
    (frame,) = player.frames()  # the wind-up has faded out
    assert frame.squash == pytest.approx(frame_at(K.NOD, Motion.NORMAL, FADE_SECONDS).squash)
    clock.advance(1.0)
    assert not player.active()


def test_stop_fades_out_what_is_shown_then_nothing(
    player: CharacterReactions, clock: FakeClock
) -> None:
    player.play(K.HAPPY_HOP)
    clock.advance(0.2)
    before = compose(player)
    player.stop()
    assert compose(player) == before
    assert player.kind is None and player.active()
    clock.advance(FADE_SECONDS / 2)
    halfway = player.frames()
    assert len(halfway) == 1 and 0.0 < halfway[0].lift < before[0].lift
    clock.advance(FADE_SECONDS / 2 + 1e-9)
    assert not player.active() and player.frames() == ()
    player.stop()  # nothing playing: harmless
    assert not player.active()


def test_clear_drops_everything_at_once(player: CharacterReactions, clock: FakeClock) -> None:
    player.play(K.WIND_UP)
    clock.advance(0.1)
    player.play(K.SETTLE)
    player.clear()
    assert not player.active() and player.frames() == ()
    assert not player.holds(CharacterState.REACTING, 1)


def test_preferences_choose_the_variant(player: CharacterReactions, clock: FakeClock) -> None:
    assert player.motion is Motion.NORMAL
    assert player.wind_up() == WIND_UP_LEAD
    player.set_preferences(calm=True)
    assert player.motion is Motion.CALM
    assert player.wind_up() == WIND_UP_LEAD
    player.set_preferences(reduced=True)
    assert player.motion is Motion.REDUCED  # wins over calm
    assert player.wind_up() == 0.0  # face only: the bubble need not wait
    assert player.active()
    player.set_preferences(reduced=False, calm=False)
    assert player.motion is Motion.NORMAL


def test_a_reaction_keeps_the_variant_it_started_with(
    player: CharacterReactions, clock: FakeClock
) -> None:
    player.play(K.HAPPY_HOP)
    player.set_preferences(reduced=True)
    clock.advance(0.24)
    (frame,) = player.frames()
    assert frame.lift > 0.0


def test_quiet_mode_has_no_wind_up_but_answers_still_react(
    player: CharacterReactions,
) -> None:
    player.set_preferences(quiet=True)
    changes: list[int] = []
    player.on_change = lambda: changes.append(1)
    assert player.wind_up() == 0.0
    assert not player.play(K.WIND_UP)
    assert not player.active() and changes == []
    assert player.answered(Reply.STILL_WORKING)
    assert player.kind is K.NOD


def test_an_answer_holds_the_resting_pose_for_its_reacting(
    player: CharacterReactions, clock: FakeClock
) -> None:
    player.answered(Reply.TAKE_BREAK)
    assert not player.holds(S.CHECKING_IN, 4)  # not answered yet (or a frame before)
    assert player.holds(S.REACTING, 5)
    clock.advance(2.0)  # the reaction is over; the REACTING it follows may still run
    assert player.holds(S.REACTING, 5)
    assert not player.holds(S.REACTING, 6)  # a click restarted it: the click hop is drawn
    assert not player.holds(S.REACTING, 5)  # and the hold is gone for good


def test_a_hold_ends_when_the_state_moves_on(player: CharacterReactions) -> None:
    player.answered(Reply.SKIP)
    assert player.holds(S.REACTING, 9)
    assert not player.holds(S.IDLE, 10)
    assert not player.holds(S.REACTING, 9)


def test_a_hold_that_never_comes_lapses(player: CharacterReactions, clock: FakeClock) -> None:
    player.answered(Reply.SKIP)
    clock.advance(1.0)
    assert not player.holds(CharacterState.IDLE, 1)
    assert not player.holds(CharacterState.REACTING, 2)


def test_the_wind_up_holds_nothing(player: CharacterReactions) -> None:
    player.wind_up()
    assert not player.holds(CharacterState.REACTING, 1)
