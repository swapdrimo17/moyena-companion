"""Phase 5B: exploration is chosen by the utility selector like any other
flourish, and only when the user has turned movement on."""

from __future__ import annotations

import itertools

import pytest

from moyena.character.ambient import AmbientDirector
from moyena.character.behaviours import (
    BY_ID,
    EXPLORE,
    EXPLORE_FREQUENCIES,
    Interruption,
    explore_for,
)
from moyena.character.state import CharacterModel
from moyena.character.utility import TURNED_OFF, Context
from moyena.core.event_bus import EventBus
from moyena.state.schema import ActivityState, ComputerState
from tests.conftest import FakeClock


def starts(d: AmbientDirector, seconds: float, t0: float = 0.0) -> list[tuple[float, str]]:
    """(start time, behaviour) of every clip the director plays."""
    out: list[tuple[float, str]] = []
    d.enter(t0)
    view = d.view(t0)
    assert view is not None
    out.append((t0, view.id))
    t = t0
    while t < t0 + seconds:
        deadline = d.deadline
        assert deadline is not None
        t = deadline
        if d.advance(t):
            view = d.view(t)
            assert view is not None
            out.append((t, view.id))
    return out


def explore_starts(frequency: str | None, seed: int = 3, hours: float = 4.0) -> list[float]:
    d = AmbientDirector(seed=seed)
    d.set_movement(frequency)
    return [t for t, bid in starts(d, hours * 3600.0) if bid == EXPLORE]


def candidate(d: AmbientDirector, now: float) -> tuple[float, str | None]:
    sel = d.last_selection
    assert sel is not None
    c = next(c for c in sel.candidates if c.id == EXPLORE)
    return c.score, c.excluded


def test_explore_is_a_scored_flourish_that_needs_a_quiet_screen() -> None:
    b = BY_ID[EXPLORE]
    assert b.flourish and not b.on_demand and not b.fast_frames
    assert b.interruption is Interruption.YIELD  # quiet, calm or typing: it settles at once
    assert {"screen_available", "no_recent_input"} == set(b.requires)
    assert b.min_settled > 0 and b.cooldown >= 120.0
    pose = b.curve(0.5, 1.0, False)
    assert pose.roll == 0.0 and pose.lift == 0.0  # the motion comes from the controller


def test_stationary_is_the_default_and_never_explores() -> None:
    d = AmbientDirector(seed=1)
    assert d.explore_frequency is None and EXPLORE in d.disabled
    assert explore_starts(None) == []
    d.enter(0.0)
    assert candidate(d, 0.0) == (0.0, TURNED_OFF)


def test_movement_on_lets_the_selector_choose_explore_occasionally() -> None:
    times = explore_starts("normal")
    assert len(times) >= 4  # in four hours
    cooldown = EXPLORE_FREQUENCIES["normal"][1]
    assert all(b - a >= cooldown for a, b in itertools.pairwise(times))
    assert (
        len(times) <= 4 * 3600.0 / cooldown + 1
    )  # occasional: never more than the cooldown allows


def test_frequency_levels_order_and_are_validated() -> None:
    fewer, normal, more = (len(explore_starts(f, seed=5, hours=6.0)) for f in EXPLORE_FREQUENCIES)
    assert fewer < normal < more
    assert explore_for("more").cooldown < explore_for("fewer").cooldown
    with pytest.raises(ValueError):
        AmbientDirector().set_movement("always")


def test_turning_movement_off_again_excludes_explore() -> None:
    d = AmbientDirector(seed=2)
    d.set_movement("more")
    assert EXPLORE not in d.disabled
    d.set_movement(None)
    assert EXPLORE in d.disabled
    assert [bid for _, bid in starts(d, 3600.0) if bid == EXPLORE] == []


def test_movement_and_animation_preferences_combine() -> None:
    d = AmbientDirector(seed=2)
    d.set_movement("normal")
    d.set_preferences(hop_frequency="off", arrival=False)
    assert d.disabled == frozenset({"hop", "arrive"})
    d.set_movement(None)
    assert d.disabled == frozenset({"hop", "arrive", EXPLORE})
    d.set_preferences(hop_frequency="normal", arrival=True)
    assert d.disabled == frozenset({EXPLORE})


@pytest.mark.parametrize(
    ("context", "reason"),
    [
        (Context(quiet=True), "quiet mode"),
        (Context(calm=True), "calm mode"),
        (Context(activity=ActivityState.ACTIVE), "typing"),
        (Context(computer=ComputerState.LOCKED), "needs the screen"),
    ],
)
def test_explore_is_excluded_in_quiet_calm_typing_and_locked(context: Context, reason: str) -> None:
    d = AmbientDirector(seed=4)
    d.set_movement("more")
    d.set_context(context, 0.0)
    explored = [bid for _, bid in starts(d, 3 * 3600.0) if bid == EXPLORE]
    assert explored == []
    score, why = candidate(d, 0.0)
    assert score == 0.0 and why is not None and reason in why


def _until_explore(d: AmbientDirector) -> float:
    d.enter(0.0)
    t = 0.0
    while True:
        view = d.view(t)
        if view is not None and view.id == EXPLORE:
            return t
        deadline = d.deadline
        assert deadline is not None and t < 4 * 3600.0
        t = deadline
        d.advance(t)


@pytest.mark.parametrize("change", [Context(quiet=True), Context(calm=True)])
def test_a_running_exploration_yields_to_quiet_and_calm(change: Context) -> None:
    d = AmbientDirector(seed=6)
    d.set_movement("more")
    t = _until_explore(d)
    assert d.set_context(change, t + 1.0)  # the clip changed
    view = d.view(t + 1.0)
    assert view is not None and view.id in ("breathe", "blink")
    assert "explore yielded" in d.last_interruption


def test_a_running_exploration_yields_when_the_user_starts_typing() -> None:
    d = AmbientDirector(seed=6)
    d.set_movement("normal")
    t = _until_explore(d)
    assert d.set_context(Context(activity=ActivityState.ACTIVE), t + 0.5)
    view = d.view(t + 0.5)
    assert view is not None and view.id != EXPLORE


def test_camera_independent_exploration() -> None:
    """Nothing about the camera or the user is needed: unknown context is
    neutral, so a camera-off character explores just the same."""
    d = AmbientDirector(seed=3)
    d.set_movement("normal")
    assert not d.context.available
    assert explore_starts("normal") != []


def test_model_passes_movement_through(clock: FakeClock) -> None:
    model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=1)
    model.set_movement("more")
    snap = model.snapshot().ambient
    assert snap is not None
    model.set_movement(None)
    CharacterModel(EventBus(), clock=clock).set_movement("more")  # no ambient: no-op
