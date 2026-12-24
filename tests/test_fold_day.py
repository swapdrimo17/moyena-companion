"""What FOLD chooses to do over a day: she works while the user works, watches
along with a film, and everything has its turn. The real register and the real
director; only the clock is the test's."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import replace

import pytest

from moyena.awareness.model import AppCategory
from moyena.character.ambient import AmbientDirector
from moyena.character.fold.activities import FOLD_CATALOGUE, implemented
from moyena.character.utility import Context
from moyena.state.schema import ActivityState, ComputerState

RECORDS = {b.id: b for b in FOLD_CATALOGUE}
HOUR = 3600.0
CODING = Context(ActivityState.ACTIVE, ComputerState.AVAILABLE, category=AppCategory.CODE, hour=14)
FILM = Context(
    ActivityState.IDLE,
    ComputerState.AVAILABLE,
    watching=True,
    category=AppCategory.BROWSER,
    hour=20,
)
LAPTOP, TABLET = "fold_typing_away", "fold_watching_along"


def director(seed: int, context: Context, now: float = 0.0) -> AmbientDirector:
    d = AmbientDirector(seed=seed, catalogue=FOLD_CATALOGUE)
    d.set_preferences(hop_frequency="normal", arrival=True, activity_frequency="often")
    d.set_context(context, now)
    d.enter(now)
    return d


def live(d: AmbientDirector, start: float, end: float) -> list[tuple[str, float]]:
    """What plays between two moments, and for how long."""
    seen, now = [], start
    while now < end:
        view = d.view(now)
        assert view is not None and d.deadline is not None
        until = min(max(d.deadline, now + 0.01), end)
        seen.append((view.id, until - now))
        now = until
        d.advance(now)
    return seen


def shares(context: Context, hours: float = 3.0, seeds: int = 12) -> dict[str, float]:
    """The part of her time each thing takes, over several afternoons."""
    out: defaultdict[str, float] = defaultdict(float)
    for seed in range(seeds):
        for name, seconds in live(director(seed, context), 0.0, hours * HOUR):
            out[name] += seconds / (seeds * hours * HOUR)
    return out


@pytest.mark.parametrize(
    ("context", "companion", "low", "high"),
    [(CODING, LAPTOP, 0.4, 0.65), (FILM, TABLET, 0.45, 0.76)],
)
def test_she_keeps_company_with_what_the_user_does(
    context: Context, companion: str, low: float, high: float
) -> None:
    mean = shares(context)
    assert low < mean[companion] < high
    assert mean[TABLET if companion == LAPTOP else LAPTOP] < 0.03


def test_switching_apps_does_not_leave_her_idle_for_long() -> None:
    d, longest, idle, now = director(3, CODING), 0.0, 0.0, 0.0
    for _ in range(80):  # an app switch every three minutes or so
        for name, seconds in live(d, now, now + 170.0):
            idle = 0.0 if RECORDS[name].flourish else idle + seconds
            longest = max(longest, idle)
        now += 170.0
        d.play("arrive", now)
    assert longest < 45.0


def test_when_the_film_begins_the_laptop_goes_away() -> None:
    d, now = director(5, CODING), 0.0
    while (view := d.view(now)) is None or view.id != LAPTOP:
        assert d.deadline is not None
        now = d.deadline
        d.advance(now)
    assert d.set_context(FILM, now + 10.0)
    view = d.view(now + 10.0)
    assert view is not None and view.id != LAPTOP
    assert d.last_interruption is not None and "no longer suits" in d.last_interruption


def test_everything_has_its_turn_in_a_few_mixed_days() -> None:
    rng = random.Random(1)
    seen: set[str] = set()
    kinds = [AppCategory.CODE, AppCategory.DOCUMENTS, AppCategory.BROWSER, AppCategory.MESSAGING]
    d, now = director(8, CODING), 0.0
    for _day in range(3):
        for hour in range(8, 24):
            for part in range(4):
                watching = hour >= 19 and part < 2
                at_work = not watching and rng.random() < 0.7
                context = Context(
                    ActivityState.ACTIVE if at_work else ActivityState.IDLE,
                    ComputerState.AVAILABLE,
                    watching=watching,
                    category=AppCategory.MEDIA if watching else rng.choice(kinds),
                    hour=hour,
                    long_stretch=at_work and part == 3,
                    promise_pending=hour == 11,
                )
                d.set_context(context, now)
                seen |= {name for name, _ in live(d, now, now + HOUR / 4)}
                now += HOUR / 4
    assert {a.id for a in implemented()} <= seen


@pytest.mark.parametrize("fact", ["quiet", "calm", "mic_in_use"])
def test_she_is_still_when_stillness_is_asked(fact: str) -> None:
    free = Context(ActivityState.IDLE, ComputerState.AVAILABLE, hour=14)
    context = replace(free, **{fact: True})  # type: ignore[arg-type]
    played = {name for name, _ in live(director(2, context), 0.0, HOUR)}
    assert not {name for name in played if RECORDS[name].flourish}
