"""Ambient behaviours, utility selection and personality (Qt-free, deterministic)."""

from __future__ import annotations

import itertools
import math
import random
import statistics
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace

import pytest

from moyena.character.ambient import (
    FLOURISH_GAP,
    FLOURISH_HISTORY,
    HISTORY,
    REENTRY_SETTLE,
    AmbientDirector,
)
from moyena.character.behaviours import (
    ACTIVITIES,
    BY_ID,
    CATALOGUE,
    FALLBACK,
    AmbientBehaviour,
    Interruption,
    pose_of,
)
from moyena.character.personality import Personality
from moyena.character.utility import Context, Inputs, score, select, suppression
from moyena.state.schema import ActivityState, ComputerState

# What a default director chooses when nothing is known: not explore (opt-in,
# Phase 5B) and not the clock (only while a check-back is promised).
FLOURISHES = [
    b.id for b in CATALOGUE if b.flourish and not b.on_demand and b.id not in ("explore", "clock")
]


def run(
    director: AmbientDirector, seconds: float, start: float = 0.0
) -> Iterator[tuple[float, str]]:
    """Step a running director from clip to clip, yielding (start, id)."""
    now = start
    while now < start + seconds:
        view = director.view(now)
        assert view is not None
        yield now, view.id
        deadline = director.deadline
        assert deadline is not None and deadline > now  # never stuck
        now = deadline
        assert director.advance(now)


def sequence(seed: int, seconds: float = 1800.0, **kw: object) -> list[tuple[float, str]]:
    d = AmbientDirector(seed=seed, **kw)  # type: ignore[arg-type]
    d.enter(0.0)
    return list(run(d, seconds))


def inputs(**changes: object) -> Inputs:
    base = Inputs(
        personality=Personality(),
        context=Context(),
        now=1000.0,
        flourish_due=True,
        flourish_in=0.0,
        settled_for=1000.0,
        recent=(),
        recent_flourishes=(),
        last_started={},
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def scores(inp: Inputs) -> dict[str, tuple[float, str | None]]:
    return {b.id: (c.score, c.excluded) for b in CATALOGUE for c in [score(b, inp)]}


# -- personality ----------------------------------------------------------------------


def test_default_personality_is_calm_and_restrained() -> None:
    p = Personality()
    assert (p.energy, p.curiosity, p.sleepiness, p.restraint) == (0.3, 0.5, 0.3, 0.8)
    assert p.gap_scale() == pytest.approx(1.0)
    assert p.affinity(None) == 1.0
    assert p.affinity("curiosity") == pytest.approx(1.0)


@pytest.mark.parametrize(
    "bad",
    [
        {"energy": -0.1},
        {"curiosity": 1.01},
        {"sleepiness": math.nan},
        {"restraint": math.inf},
        {"energy": True},
        {"curiosity": "high"},
    ],
)
def test_personality_rejects_invalid_values(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Personality(**bad)  # type: ignore[arg-type]


def test_personality_bounds_are_inclusive() -> None:
    eager = Personality(energy=1, curiosity=1, sleepiness=0, restraint=0)
    reserved = Personality(energy=0, curiosity=0, sleepiness=1, restraint=1)
    assert eager.gap_scale() < 0.5
    assert reserved.gap_scale() > 1.2
    with pytest.raises(ValueError):
        eager.affinity("mood")


def test_curiosity_drives_looking_around() -> None:
    def share(curiosity: float) -> float:
        p = Personality(curiosity=curiosity)
        seen = [b for _, b in sequence(5, 4 * 3600.0, personality=p) if b in FLOURISHES]
        return seen.count("look_around") / len(seen)

    assert share(1.0) > share(0.5) > share(0.0)


def test_energy_shortens_gaps() -> None:
    def flourishes(p: Personality) -> int:
        return sum(1 for _, b in sequence(9, 3600.0, personality=p) if b in FLOURISHES)

    # Cooldowns cap the rate, so an eager character is livelier but not frantic:
    # it cannot start each flourish more often than its cooldown allows.
    eager = flourishes(Personality(energy=1.0, restraint=0.0))
    cap = sum(3600 / b.cooldown for b in CATALOGUE if b.flourish and not b.on_demand)
    assert flourishes(Personality()) * 1.25 < eager < cap


# -- catalogue ------------------------------------------------------------------------


def test_catalogue_has_the_calm_fallback_and_unique_ids() -> None:
    assert len(BY_ID) == len(CATALOGUE)
    assert not BY_ID[FALLBACK].flourish
    assert {
        "breathe",
        "blink",
        "look_around",
        "stretch",
        "fidget",
        "hop",
        "doze",
        "arrive",
        "explore",  # Phase 5B: off unless the user turns movement on
    } | ACTIVITIES == set(BY_ID)


@pytest.mark.parametrize(
    "bad",
    [
        {"duration": (2.0, 1.0)},
        {"duration": (0.0, 1.0)},
        {"base_weight": 0.0},
        {"cooldown": -1.0},
        {"requires": frozenset({"camera_on"})},
        {"trait": "mood"},
        {"active_factor": -1.0},
        {"idle_factor": -1.0},
    ],
)
def test_behaviour_records_are_validated(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(BY_ID["look_around"], **bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("behaviour", CATALOGUE, ids=lambda b: b.id)
def test_curves_are_finite_and_bounded(behaviour: AmbientBehaviour) -> None:
    for i in range(101):
        for mirrored in (False, True):
            pose = behaviour.curve(i / 100, i * 0.37, mirrored)
            for value in (pose.lift, pose.squash, pose.look, pose.stretch, pose.look_y):
                assert math.isfinite(value)
            assert -1.0 <= pose.look <= 1.0 and -1.0 <= pose.look_y <= 1.0
            assert 0.85 < pose.squash < 1.15 and 0.9 < pose.stretch < 1.15
            if behaviour.id in ("hop", "arrive"):
                assert 0.0 <= pose.lift <= 0.15  # the renderer's headroom (BOUNCE_FRACTION)
            elif behaviour.id == "handheld":
                assert 0.0 <= pose.lift <= 0.05  # small victory bounces, idle frame rate
            else:
                assert pose.lift == 0.0  # nothing else leaves the ground
            assert pose.eyes in {"open", "closed", "happy", "wide"}


def test_curves_start_and_end_near_rest() -> None:
    """Clips begin and end close to plain breathing, so chaining them is smooth."""
    for b in CATALOGUE:
        for p in (0.0, 1.0):
            pose = b.curve(p, 0.0, False)
            assert abs(pose.look) < 0.05 and abs(pose.stretch - 1.0) < 0.02, b.id


def test_curves_are_continuous() -> None:
    """No pose jumps inside a clip: played back at its own speed and sampled
    densely, every step is small."""
    for b in CATALOGUE:
        if not b.flourish:
            continue
        seconds = b.duration[0]
        n = max(4000, round(seconds * 1000))  # a long clip: a step every millisecond
        for mirrored in (False, True):
            prev = b.curve(0.0, 5.0, mirrored)
            for i in range(1, n + 1):
                pose = b.curve(i / n, 5.0 + seconds * i / n, mirrored)
                for a, c in (
                    (prev.lift, pose.lift),
                    (prev.squash, pose.squash),
                    (prev.look, pose.look),
                    (prev.stretch, pose.stretch),
                    (prev.look_y, pose.look_y),
                ):
                    assert abs(c - a) < 0.005, (b.id, i / n)
                prev = pose


def test_look_around_and_fidget_are_visible_but_small() -> None:
    """Owner feedback: too still. A glance now perks up a little and goes
    all the way to the side; a fidget wiggles a bit wider. Still subtle."""
    look = [pose_of("look_around", i / 200, 0.0) for i in range(201)]
    assert max(abs(p.look) for p in look) == pytest.approx(1.0)
    assert 1.03 < max(p.stretch for p in look) <= 1.04
    wiggle = [pose_of("fidget", i / 400, 0.0).squash - 1.0 for i in range(401)]
    assert 0.03 < max(abs(w) for w in wiggle) < 0.05


def test_unknown_pose_falls_back_to_breathing() -> None:
    assert pose_of("juggle", 0.5, 1.0) == pose_of(FALLBACK, 0.5, 1.0)


# -- the hop -------------------------------------------------------------------------


def _hop_samples(n: int = 6000) -> list[tuple[float, float, float]]:
    """(progress, lift, squash) at a fixed clock, so breathing does not move."""
    curve = BY_ID["hop"].curve
    return [
        (i / n, curve(i / n, 3.0, False).lift, curve(i / n, 3.0, False).squash)
        for i in range(n + 1)
    ]


def test_hop_starts_and_ends_at_the_breathing_pose() -> None:
    for p in (0.0, 1.0):
        for t in (0.0, 0.8, 2.1):
            hop, rest = pose_of("hop", p, t), pose_of(FALLBACK, p, t)
            assert (hop.lift, hop.look, hop.stretch, hop.eyes) == (0.0, 0.0, 1.0, "open")
            assert hop.squash == pytest.approx(rest.squash, abs=1e-9)


def test_hop_is_continuous_across_hop_boundaries() -> None:
    samples = _hop_samples()
    steps = [(abs(b[1] - a[1]), abs(b[2] - a[2])) for a, b in itertools.pairwise(samples)]
    assert max(lift for lift, _ in steps) < 0.001
    assert max(squash for _, squash in steps) < 0.001
    # Three separate hops: back on the ground between them.
    airborne = [lift > 0.0 for _, lift, _ in samples]
    take_offs = sum(1 for a, b in itertools.pairwise(airborne) if b and not a)
    assert take_offs == 3


def test_hop_heights_decrease_and_stay_in_the_headroom() -> None:
    samples = _hop_samples()
    lifts = [lift for _, lift, _ in samples]
    assert min(lifts) >= 0.0
    assert 0.1 <= max(lifts) <= 0.15  # renderer BOUNCE_FRACTION; the click hop uses all of it
    peaks: list[float] = []
    for (_, a, _), (_, b, _), (_, c, _) in zip(samples, samples[1:], samples[2:], strict=False):
        if b > 0 and b >= a and b > c:
            peaks.append(b)
    assert len(peaks) == 3 and peaks[0] > peaks[1] > peaks[2]
    squashes = [sq for _, _, sq in samples]
    assert max(squashes) > 1.05  # a visible anticipation and landing squash


def test_hop_is_happy_and_excluded_in_calm_and_quiet_mode() -> None:
    assert pose_of("hop", 0.5, 0.0).eyes == "happy"
    assert scores(inputs(context=Context(calm=True)))["hop"][0] == 0.0
    assert scores(inputs(context=Context(quiet=True)))["hop"] == (0.0, "quiet mode")
    locked = scores(inputs(context=Context(computer=ComputerState.LOCKED)))["hop"]
    assert locked[0] == 0.0 and "needs the screen" in str(locked[1])


def test_hop_follows_energy_and_activity() -> None:
    def hop(**kw: object) -> float:
        return scores(inputs(**kw))["hop"][0]

    lazy = hop(personality=Personality(energy=0.0))
    lively = hop(personality=Personality(energy=1.0))
    assert lively == pytest.approx(lazy * 7.0)  # affinity 1.75 vs 0.25
    assert hop() == pytest.approx(0.7 * Personality().affinity("energy") * 1.5)  # fresh
    active = hop(context=Context(activity=ActivityState.ACTIVE))
    idle = hop(context=Context(activity=ActivityState.IDLE))
    assert active == pytest.approx(hop() * 0.6) and idle == pytest.approx(hop() * 1.2)


# -- utility scoring ------------------------------------------------------------------


def test_scores_follow_weights_personality_and_context() -> None:
    s = scores(inputs())
    assert s["look_around"][0] == pytest.approx(1.0 * 1.0 * 1.5)  # weight x curiosity x fresh
    idle = scores(inputs(context=Context(activity=ActivityState.IDLE)))
    assert idle["doze"][0] > s["doze"][0]
    active = scores(inputs(context=Context(activity=ActivityState.ACTIVE)))
    assert active["fidget"][0] < s["fidget"][0]
    assert active["doze"] == (0.0, "not while the user is typing or moving the mouse")


def test_missing_context_is_neutral() -> None:
    assert not Context().available
    assert Context(computer=ComputerState.AVAILABLE).available
    neutral = scores(inputs())
    assert all(  # nothing assumed
        reason is None
        for bid, (_, reason) in neutral.items()
        if not BY_ID[bid].on_demand and bid != "clock"
    )
    for b in CATALOGUE:
        if b.id != "clock":  # a promise is hers, not a sensor's: no promise, no clock
            assert suppression(b, Context()) is None


@pytest.mark.parametrize("computer", [ComputerState.LOCKED, ComputerState.SLEEPING])
def test_locked_computer_excludes_flourishes(computer: ComputerState) -> None:
    s = scores(inputs(context=Context(computer=computer)))
    for fid in FLOURISHES:
        assert s[fid][0] == 0.0 and "needs the screen" in str(s[fid][1])
    assert s["breathe"][0] > 0


def test_calm_mode_allows_only_breathing_and_blinking() -> None:
    s = scores(inputs(context=Context(calm=True)))
    assert {k for k, (v, _) in s.items() if v > 0} == {"breathe", "blink"}
    assert s["doze"][1] == "calm mode: breathing and blinking only"


def test_quiet_mode_allows_only_breathing_and_blinking() -> None:
    """Phase 4 final: quiet mode is minimal. Every flourish is out, look_around
    and doze included, and the arrival jump is refused (see test_character_arrive)."""
    quiet = scores(inputs(context=Context(quiet=True)))
    assert {k for k, (v, _) in quiet.items() if v > 0} == {"breathe", "blink"}
    for fid in FLOURISHES:
        assert quiet[fid] == (0.0, "quiet mode")
    assert suppression(BY_ID["arrive"], Context(quiet=True)) == "quiet mode"


def test_cooldown_history_settling_and_due_exclusions() -> None:
    s = scores(inputs(last_started={"look_around": 990.0}))
    assert s["look_around"] == (0.0, "cooldown (35 s left)")
    s = scores(inputs(recent_flourishes=("stretch", "fidget")))
    assert s["fidget"] == (0.0, "among the last 1")
    assert s["stretch"] == (0.0, "among the last 2")
    assert s["look_around"][0] > 0
    s = scores(inputs(recent=("breathe", "blink")))
    assert s["blink"] == (0.0, "among the last 1")
    s = scores(inputs(settled_for=30.0))
    assert s["stretch"] == (0.0, "settling (30 of 60 s)")
    s = scores(inputs(flourish_due=False, flourish_in=12.4))
    assert s["look_around"] == (0.0, "not due (next flourish in 12 s)")


def test_due_flourish_takes_precedence_over_base_clips() -> None:
    sel = select(CATALOGUE, inputs(), random.Random(1), seed=1, draw=0)
    assert sel.chosen in FLOURISHES
    reasons = {c.id: c.excluded for c in sel.candidates}
    assert reasons["breathe"] == reasons["blink"] == "a flourish is due"
    assert len(sel.candidates) == len(CATALOGUE)


def test_nothing_eligible_falls_back_to_breathing() -> None:
    picky = tuple(replace(BY_ID[b], min_settled=10.0) for b in ("breathe", "look_around"))
    sel = select(picky, inputs(settled_for=0.0), random.Random(0), seed=0, draw=3)
    assert (sel.chosen, sel.fallback, sel.draw) == (FALLBACK, True, 3)


def test_selection_records_seed_and_roll() -> None:
    rng = random.Random(42)
    expected_roll = random.Random(42).random()
    sel = select(CATALOGUE, inputs(flourish_due=False), rng, seed=42, draw=0)
    assert (sel.seed, sel.roll, sel.source) == (42, expected_roll, "utility")
    assert sel.chosen in {"breathe", "blink"}


# -- the director ---------------------------------------------------------------------


def test_same_seed_same_behaviour_and_different_seed_differs() -> None:
    a, b = sequence(1234), sequence(1234)
    assert a == b
    assert sequence(4321) != a


def test_seed_is_reported_and_random_when_not_given() -> None:
    assert AmbientDirector(seed=7).seed == 7
    assert isinstance(AmbientDirector().seed, int)


def test_flourish_gaps_and_no_identical_consecutive_flourish() -> None:
    d = AmbientDirector(seed=3)
    d.enter(0.0)
    starts: list[tuple[float, str, float]] = []
    for at, bid in run(d, 4 * 3600.0):
        if bid in FLOURISHES:
            assert d.deadline is not None
            starts.append((at, bid, d.deadline))
    gaps = [nxt[0] - prev[2] for prev, nxt in itertools.pairwise(starts)]
    lo, hi = FLOURISH_GAP
    assert min(gaps) >= lo - 1e-9
    assert sum(g <= hi + 0.5 for g in gaps) / len(gaps) > 0.95
    ids = [bid for _, bid, _ in starts]
    assert all(x != y for x, y in itertools.pairwise(ids))
    counts = Counter(ids)
    assert max(counts.values()) / len(ids) < 0.5
    assert set(counts) == set(FLOURISHES)  # every flourish appears in four hours


def test_blinks_vary_and_never_double() -> None:
    blinks: list[float] = []
    previous = ""
    for at, bid in sequence(11, 1800.0):
        assert not (bid == previous == "blink")
        previous = bid
        if bid == "blink":
            blinks.append(at)
    intervals = [b - a for a, b in itertools.pairwise(blinks)]
    assert min(intervals) >= 1.5  # blink cooldown
    assert statistics.pstdev(intervals) > 1.0  # not a fixed period
    assert 3.0 < statistics.median(intervals) < 8.0


def test_first_flourish_waits_for_a_gap() -> None:
    first = next(at for at, bid in sequence(2, 600.0) if bid in FLOURISHES)
    assert FLOURISH_GAP[0] <= first <= FLOURISH_GAP[1]


def test_history_is_bounded() -> None:
    d = AmbientDirector(seed=8)
    d.enter(0.0)
    for _ in run(d, 3600.0):
        pass
    snap = d.snapshot(3600.0)
    assert len(snap.history) == HISTORY
    assert len(snap.recent_flourishes) == FLOURISH_HISTORY


def test_calm_director_only_breathes_and_blinks() -> None:
    d = AmbientDirector(seed=4)
    d.set_context(Context(calm=True), 0.0)
    d.enter(0.0)
    assert {bid for _, bid in run(d, 3600.0)} == {"breathe", "blink"}


def test_quiet_director_only_breathes_and_blinks() -> None:
    d = AmbientDirector(seed=4)
    d.set_context(Context(quiet=True), 0.0)
    d.enter(0.0)
    seen = Counter(bid for _, bid in run(d, 3 * 3600.0))
    assert set(seen) == {"breathe", "blink"}
    assert d.play("arrive", 3 * 3600.0 + 1) == "quiet mode"


def _play(d: AmbientDirector, behaviour_id: str, now: float) -> None:
    assert d.preview(behaviour_id, now)
    view = d.view(now)
    assert view is not None and view.id == behaviour_id


def test_yielding_flourish_ends_when_suppressed() -> None:
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    _play(d, "doze", 1.0)
    assert d.set_context(Context(activity=ActivityState.ACTIVE), 2.0)  # the user types
    view = d.view(2.0)
    assert view is not None and view.id != "doze"
    assert d.last_interruption.startswith("doze yielded at")


def test_finishing_flourish_plays_on_when_suppressed() -> None:
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    _play(d, "fidget", 1.0)
    assert not d.set_context(Context(quiet=True), 1.2)
    view = d.view(1.2)
    assert view is not None and view.id == "fidget"


def test_hop_finishes_even_when_suppressed() -> None:
    """Cutting a hop mid-air would look broken: it lands first."""
    assert BY_ID["hop"].interruption is Interruption.FINISH
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    _play(d, "hop", 1.0)
    assert not d.set_context(Context(quiet=True), 1.5)
    assert not d.set_context(Context(calm=True), 1.6)
    view = d.view(1.6)
    assert view is not None and view.id == "hop"


def test_unrelated_context_change_keeps_the_clip() -> None:
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    _play(d, "look_around", 1.0)
    assert not d.set_context(Context(activity=ActivityState.IDLE), 1.5)


def test_suspended_director_has_no_deadline_and_restarts_fresh() -> None:
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    _play(d, "stretch", 1.0)
    assert d.set_suspended(True, 2.0)
    assert d.deadline is None and d.view(2.0) is None and not d.advance(99.0)
    assert d.last_interruption.startswith("stretch cut at")
    assert d.set_suspended(False, 500.0)
    assert d.deadline is not None and d.deadline > 500.0
    snap = d.snapshot(500.0)
    assert snap.next_flourish_in is not None and snap.next_flourish_in >= REENTRY_SETTLE


def test_preview_ignores_calm_but_needs_a_running_director() -> None:
    d = AmbientDirector(seed=1)
    assert not d.preview("stretch", 0.0)  # not in Ambient yet
    d.set_context(Context(calm=True), 0.0)
    d.enter(0.0)
    assert not d.preview("juggle", 0.0)
    _play(d, "stretch", 0.0)
    assert d.last_selection is not None and d.last_selection.source == "preview"
    assert d.snapshot(0.5).source == "preview"


def test_snapshot_and_latency() -> None:
    d = AmbientDirector(seed=99)
    d.enter(0.0)
    for _ in run(d, 120.0):
        pass
    snap = d.snapshot(120.0)
    assert snap.running and snap.behaviour is not None and snap.seed == 99
    assert snap.selection is not None and len(snap.selection.candidates) == len(CATALOGUE)
    assert snap.personality == Personality() and snap.context == Context()
    assert all(left > 0 for left in snap.cooldowns.values())
    assert snap.latency.count > 10
    assert 0 < snap.latency.last_us <= snap.latency.max_us
    assert snap.latency.mean_us > 0


def test_missing_fallback_is_rejected() -> None:
    with pytest.raises(ValueError):
        AmbientDirector(catalogue=(BY_ID["blink"],))
