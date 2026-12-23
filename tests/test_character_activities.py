"""What she does by herself: sixteen activities with a prop, chosen to fit the
moment (Qt-free, deterministic)."""

from __future__ import annotations

import itertools
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import simulate_character_day as day

from moyena.appearance.expressions import (
    ACTIVITY_EXPRESSIONS,
    EXPRESSION_BLEND_SECONDS,
    Expression,
    expression_for,
)
from moyena.awareness.model import AppCategory
from moyena.character.ambient import AmbientDirector
from moyena.character.behaviours import (
    ACTIVITIES,
    ACTIVITY_FREQUENCIES,
    BY_ID,
    CATALOGUE,
    Fit,
    Interruption,
    activity_for,
    pose_of,
)
from moyena.character.state import CharacterModel
from moyena.character.utility import (
    MISFIT,
    TURNED_OFF,
    Context,
    Surroundings,
    context_multiplier,
    cooldown_for,
    suppression,
)
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.state.schema import ActivityState, ComputerState
from tests.conftest import FakeClock
from tests.test_character_ambient import inputs, run, scores

ACTIVE, IDLE = ActivityState.ACTIVE, ActivityState.IDLE
C = AppCategory
QUARTER = 15 * 60.0


def fits(context: Context) -> dict[str, float]:
    """Context multiplier of every activity the context allows."""
    return {
        bid: context_multiplier(BY_ID[bid], context)
        for bid in ACTIVITIES
        if suppression(BY_ID[bid], context) is None
        and context_multiplier(BY_ID[bid], context) >= MISFIT
    }


def favourites(context: Context, n: int) -> set[str]:
    ranked = fits(context)
    return set(sorted(ranked, key=lambda bid: -ranked[bid])[:n])


# -- the records ----------------------------------------------------------------------


def test_the_activities_are_the_sixteen_of_the_prop_contract() -> None:
    assert (
        frozenset(
            [
                "newspaper",
                "phone_chat",
                "handheld",
                "popcorn",
                "tea",
                "book",
                "headphones",
                "laptop",
                "ball",
                "bubbles",
                "plant",
                "nightcap",
                "paper_plane",
                "sketch",
                "telescope",
                "clock",
            ]
        )
        == ACTIVITIES
    )
    assert {b.id for b in CATALOGUE if b.activity} == ACTIVITIES


@pytest.mark.parametrize("bid", sorted(ACTIVITIES))
def test_an_activity_takes_its_time_and_gives_way(bid: str) -> None:
    b = BY_ID[bid]
    assert 10.0 <= b.duration[0] < b.duration[1] <= 40.0
    assert b.cooldown >= QUARTER and b.not_in_last >= 1
    assert b.interruption is Interruption.YIELD
    assert b.flourish and not b.on_demand
    assert not b.fast_frames  # drawn at the idle frame rate


@pytest.mark.parametrize("bid", sorted(ACTIVITIES))
def test_each_activity_moves_in_its_own_way(bid: str) -> None:
    """Visibly more than breathing, and unlike every other activity."""

    def film(b: str) -> list[tuple[float, ...]]:
        seconds = sum(BY_ID[bid].duration) / 2.0
        poses = [pose_of(b, i / 200, seconds * i / 200) for i in range(201)]
        return [(p.squash, p.stretch, p.look, p.look_y, p.lift) for p in poses]

    def apart(a: str, b: str) -> float:
        frames = zip(film(a), film(b), strict=True)
        return max(abs(x - y) for f, g in frames for x, y in zip(f, g, strict=True))

    assert apart(bid, "breathe") > 0.3
    assert min(apart(bid, other) for other in ACTIVITIES - {bid}) > 0.1


def test_mirrored_activities_look_the_other_way() -> None:
    for bid in ("ball", "paper_plane", "plant", "telescope", "clock"):
        for i in range(1, 20):
            there, back = (pose_of(bid, i / 20, 4.2, m).look for m in (False, True))
            assert there == pytest.approx(-back)


def test_the_nap_ends_with_a_start() -> None:
    film = [(i / 1000, pose_of("nightcap", i / 1000, 3.0).eyes) for i in range(1001)]
    asleep = [p for p, eyes in film if eyes == "closed"]
    startled = [p for p, eyes in film if eyes == "wide"]
    assert len(asleep) > 450 and startled
    assert min(startled) > 0.7 and max(p for p in asleep if p < min(startled)) > 0.7


# -- faces on the way -------------------------------------------------------------------


def test_expressions_follow_the_story_of_an_activity() -> None:
    assert set(ACTIVITY_EXPRESSIONS) == ACTIVITIES
    for bid, beats in ACTIVITY_EXPRESSIONS.items():
        starts = [start for start, _ in beats]
        assert starts[0] == 0.0 and starts[-1] < 1.0
        assert len(beats) >= 2, bid
        assert all(a is not b for (_, a), (_, b) in itertools.pairwise(beats)), bid
        for a, b in itertools.pairwise([*starts, 1.0]):
            # Every face is held for longer than the blends into and out of it.
            assert (b - a) * BY_ID[bid].duration[0] > 2.0 * EXPRESSION_BLEND_SECONDS, bid
        for start, expression in beats:
            assert expression_for(CharacterState.IDLE, bid, start) is expression
    idle = CharacterState.IDLE
    assert expression_for(idle, "handheld", 0.36) is Expression.SURPRISED
    assert expression_for(idle, "handheld", 0.8) is Expression.EXCITED
    assert expression_for(idle, "nightcap", 0.5) is Expression.SLEEPY
    assert expression_for(idle, "nightcap", 1.0) is Expression.SLEEPY


# -- what suits the moment ----------------------------------------------------------------


def test_fit_is_neutral_until_something_is_known() -> None:
    for b in CATALOGUE:
        assert context_multiplier(b, Context()) == 1.0, b.id
    fit = Fit(watching=3.0, long_stretch=2.0, categories={C.CODE: 4.0}, hours=((22, 5, 5.0),))
    assert fit.multiplier() == 1.0
    assert fit.multiplier(watching=True, category=C.CODE) == 12.0
    assert fit.multiplier(category=C.BROWSER, long_stretch=True) == 2.0


@pytest.mark.parametrize(
    ("hour", "inside"), [(21, False), (22, True), (0, True), (4, True), (5, False)]
)
def test_fit_hours_wrap_past_midnight(hour: int, inside: bool) -> None:
    assert Fit(hours=((22, 5, 5.0),)).multiplier(hour=hour) == (5.0 if inside else 1.0)


@pytest.mark.parametrize(
    "bad",
    [{"watching": -1.0}, {"hours": ((3, 25, 1.0),)}, {"categories": {C.CODE: -2.0}}],
)
def test_fit_is_validated(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Fit(**bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        (Context(category=C.CODE), {"laptop", "tea", "headphones"}),
        (Context(category=C.DESIGN), {"sketch"}),
        (Context(category=C.DOCUMENTS), {"book", "newspaper"}),
        (Context(category=C.MEDIA), {"popcorn", "headphones"}),
        (Context(category=C.MESSAGING), {"phone_chat"}),
        (Context(category=C.GAMES), {"handheld"}),
        (Context(category=C.BROWSER), {"newspaper", "book"}),
        (Context(category=C.CHAT_AI), {"laptop", "sketch"}),
        (Context(hour=7), {"newspaper", "tea", "plant"}),
        (Context(hour=14), {"paper_plane", "ball", "sketch"}),
        (Context(hour=20), {"book", "handheld", "phone_chat"}),
        (Context(hour=23), {"nightcap", "telescope", "tea", "book"}),
        (Context(watching=True), {"popcorn", "tea", "headphones", "nightcap"}),
        (Context(long_stretch=True), {"tea"}),
        (
            Context(activity=IDLE),
            {"ball", "handheld", "phone_chat", "nightcap", "bubbles", "paper_plane"},
        ),
        (
            Context(activity=ACTIVE),
            {"newspaper", "book", "laptop", "headphones", "tea", "sketch"},
        ),
    ],
)
def test_what_she_likes_best_fits_the_moment(context: Context, expected: set[str]) -> None:
    assert favourites(context, len(expected)) == expected


def test_popcorn_is_the_clear_favourite_when_something_may_be_on() -> None:
    now = fits(Context(watching=True, activity=IDLE, hour=20, category=C.MEDIA))
    second = max(v for bid, v in now.items() if bid != "popcorn")
    assert now["popcorn"] > 3.0 * second
    noisy = {"ball", "bubbles", "paper_plane"}
    assert not noisy & now.keys()
    s = scores(inputs(context=Context(watching=True, activity=IDLE)))
    for bid in (*noisy, "hop", "explore"):
        assert s[bid] == (0.0, "does not suit the moment")


def test_nothing_flies_about_while_the_user_types() -> None:
    now = fits(Context(activity=ACTIVE))
    assert not {"ball", "bubbles", "paper_plane"} & now.keys()
    seated = {"newspaper", "book", "laptop", "headphones", "tea", "sketch"}
    assert min(now[b] for b in seated) > 3.0 * max(v for b, v in now.items() if b not in seated)


def test_at_night_she_is_sleepier_and_jumps_less() -> None:
    def score(bid: str, hour: int | None) -> float:
        return scores(inputs(context=Context(hour=hour)))[bid][0]

    for bid in ("doze", "nightcap"):
        assert score(bid, 23) >= 3.0 * score(bid, None)
    for bid in ("hop", "ball"):
        assert 0.0 < score(bid, 23) < 0.5 * score(bid, None)
    assert score("nightcap", 9) == score("telescope", 9) == 0.0


def test_a_long_stretch_makes_her_stretch() -> None:
    plain, long_ = (scores(inputs(context=Context(long_stretch=x))) for x in (False, True))
    assert long_["stretch"][0] == pytest.approx(5.0 * plain["stretch"][0])


def test_a_poor_fit_also_comes_back_later() -> None:
    tea = BY_ID["tea"]
    assert cooldown_for(tea, 3.0) == cooldown_for(tea, 1.0) == tea.cooldown
    assert cooldown_for(tea, 0.8) == pytest.approx(tea.cooldown / 0.8)
    assert cooldown_for(tea, 0.25) == 2.0 * tea.cooldown
    assert cooldown_for(BY_ID["hop"], 0.3) == BY_ID["hop"].cooldown  # activities only


@pytest.mark.parametrize("meeting", [Context(category=C.MEETING), Context(mic_in_use=True)])
def test_a_meeting_or_a_call_leaves_only_breathing_and_blinking(meeting: Context) -> None:
    s = scores(inputs(context=meeting))
    assert {bid for bid, (v, _) in s.items() if v > 0} == {"breathe", "blink"}
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    assert d.preview("newspaper", 1.0)
    assert d.set_context(meeting, 5.0)  # and the paper is put away at once
    view = d.view(5.0)
    assert view is not None and view.id in ("breathe", "blink")
    assert "breathing and blinking only" in str(d.play("arrive", 6.0))


@pytest.mark.parametrize("change", [Context(quiet=True), Context(calm=True)])
def test_quiet_and_calm_end_a_running_activity(change: Context) -> None:
    for bid in ACTIVITIES:
        d = AmbientDirector(seed=1)
        d.enter(0.0)
        assert d.preview(bid, 1.0)
        assert d.set_context(change, 2.0)
        assert d.last_interruption.startswith(f"{bid} yielded")


# -- the clock and a promise ----------------------------------------------------------------


def clock_starts(d: AmbientDirector, seconds: float, start: float) -> list[float]:
    return [at for at, bid in run(d, seconds, start) if bid == "clock"]


def test_she_checks_the_clock_once_while_a_promise_is_pending() -> None:
    soon = 0
    for seed in range(20):
        d = AmbientDirector(seed=seed)
        d.set_context(Context(), 0.0)
        d.enter(0.0)
        assert clock_starts(d, 600.0, 0.0) == []
        now = d.deadline
        assert now is not None
        d.advance(now)
        d.set_context(Context(promise_pending=True), now)
        looked = clock_starts(d, 600.0, now)
        assert len(looked) <= 1
        soon += len(looked)
    assert soon >= 18  # ten minutes are nearly always enough


def test_a_new_promise_lets_her_check_again() -> None:
    d = AmbientDirector(seed=3)
    waiting = Context(promise_pending=True)
    d.set_context(waiting, 0.0)
    d.enter(0.0)
    assert len(clock_starts(d, 3 * 3600.0, 0.0)) == 1
    now = d.deadline
    assert now is not None
    d.advance(now)
    d.set_context(Context(), now)
    d.set_context(waiting, now)
    assert len(clock_starts(d, 1800.0, now)) == 1


def test_a_kept_promise_puts_the_clock_away() -> None:
    d = AmbientDirector(seed=3)
    d.set_context(Context(promise_pending=True), 0.0)
    d.enter(0.0)
    assert d.preview("clock", 1.0)
    assert d.set_context(Context(), 3.0)
    assert "no check-in is promised" in d.last_interruption


def test_the_model_passes_the_promise_on(clock: FakeClock) -> None:
    model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=1)
    model.set_context(surroundings=Surroundings(hour=9, promise_pending=True))
    snap = model.snapshot().ambient
    assert snap is not None and snap.context.promise_pending and snap.context.hour == 9
    model.set_context(surroundings=Surroundings())
    snap = model.snapshot().ambient
    assert snap is not None and not snap.context.promise_pending


# -- the preference ---------------------------------------------------------------------------


def share(level: str, seed: int = 4) -> float:
    d = AmbientDirector(seed=seed)
    d.set_preferences(hop_frequency="normal", arrival=True, activity_frequency=level)
    d.enter(0.0)
    busy = 0.0
    for at, bid in run(d, 2 * 3600.0):
        assert d.deadline is not None
        busy += (d.deadline - at) if bid in ACTIVITIES else 0.0
    return busy / (2 * 3600.0)


def test_off_now_and_then_and_often() -> None:
    assert list(ACTIVITY_FREQUENCIES) == ["off", "now_and_then", "often"]
    off, some, often = (share(level) for level in ACTIVITY_FREQUENCIES)
    assert off == 0.0
    assert 0.05 < some < 0.6 * often
    assert activity_for("tea", "often") == BY_ID["tea"] == activity_for("tea", "off")


def test_off_says_why_and_leaves_the_small_flourishes() -> None:
    d = AmbientDirector(seed=5)
    d.set_preferences(hop_frequency="normal", arrival=True, activity_frequency="off")
    assert d.disabled >= ACTIVITIES
    d.enter(0.0)
    seen = {bid for _, bid in run(d, 3600.0)}
    assert {"look_around", "stretch", "fidget", "hop"} <= seen
    assert d.last_selection is not None
    assert {c.excluded for c in d.last_selection.candidates if c.id in ACTIVITIES} == {TURNED_OFF}
    with pytest.raises(ValueError, match="unknown activity frequency"):
        d.set_preferences(hop_frequency="normal", arrival=True, activity_frequency="always")


# -- a session ----------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_two_varied_hours(seed: int) -> None:
    mix = day.activity_mix(day.MIX_SESSIONS["varied afternoon"], seed)
    assert mix.seconds == 2 * 3600.0
    assert len(ACTIVITIES & mix.counts.keys()) >= 12
    assert mix.closest_repeat() >= QUARTER
    assert mix.counts["hop"] / mix.counts.total() < 0.3
    assert 0.35 < mix.share() < 0.6
    assert mix.share(ACTIVITIES) > 0.75 * mix.share()  # mostly the long ones, not twitches


def test_each_moment_has_its_own_mix() -> None:
    def counts(name: str) -> dict[str, int]:
        return dict(day.activity_mix(day.MIX_SESSIONS[name], 7).counts)

    assert counts("meeting") == {}
    video = counts("evening video")
    assert not {"ball", "bubbles", "paper_plane", "hop", "laptop", "phone_chat"} & video.keys()
    assert video["popcorn"] == max(video.get(bid, 0) for bid in ACTIVITIES)
    assert not {"nightcap", "telescope"} & counts("morning coding").keys()
    assert {"nightcap", "telescope", "doze"} <= counts("late-night idle").keys()


def test_first_choices_show_the_moment() -> None:
    """Over many sessions, what she turns to first is what suits the moment."""

    def first_three(context: Context) -> list[str]:
        out: list[str] = []
        for seed in range(40):
            d = AmbientDirector(seed=seed)
            d.set_context(replace(context, computer=ComputerState.AVAILABLE), 0.0)
            d.enter(0.0)
            out += [bid for _, bid in run(d, 900.0) if bid in ACTIVITIES][:3]
        return out

    video = first_three(Context(activity=IDLE, watching=True, category=C.MEDIA, hour=20))
    assert video.count("popcorn") > 30  # of 40 sessions
    coding = first_three(Context(activity=ACTIVE, category=C.CODE, hour=11))
    assert sum(b in ("laptop", "tea", "headphones") for b in coding) > 0.6 * len(coding)
