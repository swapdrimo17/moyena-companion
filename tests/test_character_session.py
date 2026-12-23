"""CharacterModel with ambient behaviour: integration with the modes, the
developer preview, snapshots, and a long simulated session (fake clock,
seeded randomness, no Qt)."""

from __future__ import annotations

import itertools
import random
from collections import Counter

import pytest

from moyena.character.ambient import FLOURISH_GAP, HISTORY, REENTRY_SETTLE
from moyena.character.behaviours import ACTIVITIES, CATALOGUE
from moyena.character.personality import Personality
from moyena.character.state import CharacterModel
from moyena.character.transitions import Mode
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    AwarenessChanged,
    CharacterState,
    CharacterStateChanged,
    Event,
    PositionChanged,
)
from moyena.state.schema import ActivityState, ComputerState
from tests.conftest import FakeClock, Recorder

S = CharacterState
# Not explore (Phase 5B, opt-in) and not the clock (only while a check-back is
# promised): a default director never chooses them.
FLOURISHES = {
    b.id for b in CATALOGUE if b.flourish and not b.on_demand and b.id not in ("explore", "clock")
}


def make(clock: FakeClock, bus: EventBus | None = None, seed: int = 1) -> CharacterModel:
    return CharacterModel(bus or EventBus(), clock=clock, ambient=True, seed=seed)


def to_deadline(model: CharacterModel, clock: FakeClock) -> None:
    deadline = model.next_deadline()
    assert deadline is not None
    clock.now = max(clock.now, deadline)
    model.update()


def test_ambient_is_off_by_default() -> None:
    model = CharacterModel(EventBus(), clock=FakeClock())
    assert model.ambient is None and model.next_deadline() is None
    assert model.personality is None and model.seed is None
    assert not model.preview("stretch") and not model.set_context(quiet=True)
    assert model.snapshot().ambient is None


def test_idle_plays_ambient_clips_without_state_events(clock: FakeClock) -> None:
    bus = EventBus()
    rec = Recorder(bus, CharacterStateChanged)
    model = make(clock, bus)
    seen = set()
    for _ in range(200):
        view = model.ambient
        assert view is not None and 0.0 <= view.progress <= 1.0
        seen.add(view.id)
        revision = model.revision
        to_deadline(model, clock)
        assert model.revision > revision  # the renderer blends on every clip change
    assert model.state is S.IDLE and rec.events == []  # clips are not state changes
    assert {"breathe", "blink"} <= seen


def test_higher_modes_cut_the_clip_and_ambient_resumes_fresh(clock: FakeClock) -> None:
    model = make(clock)
    assert model.preview("stretch")
    clock.advance(1.0)
    assert model.click()
    assert model.ambient is None
    assert model.mode is Mode.INTERACTING
    snap = model.snapshot().ambient
    assert snap is not None and snap.last_interruption.startswith("stretch cut at")
    to_deadline(model, clock)  # reaction completes
    assert model.state is S.IDLE
    view = model.ambient
    assert view is not None and view.id not in FLOURISHES
    snap = model.snapshot().ambient
    assert snap is not None and snap.next_flourish_in is not None
    assert snap.next_flourish_in >= REENTRY_SETTLE - 1e-9


@pytest.mark.parametrize("busy", ["click", "begin_drag", "pause", "greet", "suggest_break"])
def test_preview_respects_higher_modes(clock: FakeClock, busy: str) -> None:
    model = make(clock)
    if busy == "pause":
        model.set_paused(True)
    else:
        getattr(model, busy)()
    assert not model.preview("look_around")
    assert model.ambient is None


def test_preview_is_isolated_from_human_state_and_policy(clock: FakeClock) -> None:
    bus = EventBus()
    seen: list[Event] = []
    original = bus.publish

    def spy(event: Event) -> None:
        seen.append(event)
        original(event)

    bus.publish = spy  # type: ignore[method-assign]
    model = make(clock, bus)
    model.set_context(calm=True)
    assert model.preview("doze")  # plays even in calm mode
    view = model.ambient
    assert view is not None and view.id == "doze"
    assert seen == []  # nothing published: no fake human-state or policy events


def test_pause_and_suspension_remove_the_ambient_deadline(clock: FakeClock) -> None:
    model = make(clock)
    model.set_paused(True)
    assert model.state is S.SLEEPING and model.next_deadline() is None
    model.set_paused(False)
    assert model.next_deadline() is not None
    assert model.set_ambient_suspended(True)
    assert model.next_deadline() is None and model.ambient is None
    assert not model.set_ambient_suspended(True)  # idempotent
    clock.advance(600)
    assert model.update() is S.IDLE
    assert model.set_ambient_suspended(False)
    deadline = model.next_deadline()
    assert deadline is not None and deadline > clock.now


def test_timed_states_keep_their_deadline_while_suspended(clock: FakeClock) -> None:
    """Hidden or not, a break offer still ends on time (delivery tracking needs it)."""
    model = make(clock)
    model.set_ambient_suspended(True)
    assert model.suggest_break()
    assert model.next_deadline() == pytest.approx(clock.now + 45.0)


def test_context_feed(clock: FakeClock) -> None:
    model = make(clock)
    assert model.set_context(activity=ActivityState.IDLE) is False  # breathing: unaffected
    snap = model.snapshot().ambient
    assert snap is not None
    assert snap.context.activity is ActivityState.IDLE
    assert snap.context.computer is ComputerState.UNKNOWN  # never assumed
    model.preview("doze")
    revision = model.revision
    assert model.set_context(activity=ActivityState.ACTIVE)  # the doze yields
    assert model.revision == revision + 1
    assert not model.set_context(activity=ActivityState.ACTIVE)  # unchanged: no work


def test_snapshot_fields(clock: FakeClock) -> None:
    model = CharacterModel(
        EventBus(), clock=clock, ambient=True, seed=5, personality=Personality(curiosity=0.9)
    )
    model.greet()
    model.begin_drag()
    snap = model.snapshot()
    assert (snap.state, snap.mode, snap.priority) == (S.DRAGGING, Mode.HELD, 100)
    assert not snap.paused
    assert snap.deadline_in is None
    assert snap.last_interruption.startswith("greeting interrupted by drag_start")
    assert snap.ambient is not None
    assert snap.ambient.seed == 5 and snap.ambient.personality.curiosity == 0.9
    assert snap.ambient.behaviour is None  # not in Ambient while held
    model.end_drag()
    snap = model.snapshot()
    assert snap.deadline_in is not None and snap.deadline_in > 0
    assert snap.ambient is not None and snap.ambient.behaviour is not None


# -- long simulated session -------------------------------------------------------------

HOURS = 8.0


class Session:
    """Drives a model with random user actions and context changes, waking only
    at model deadlines and event times, as the overlay's single timer does."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.clock = FakeClock(0.0)
        self.bus = EventBus()
        self.model = make(self.clock, self.bus, seed=seed + 1)
        self.suspended = False
        self.held_until: float | None = None
        self.next_event = 0.0
        self.steps = 0
        self.flourishes: list[str] = []
        self.gaps: list[float] = []  # from one flourish's end to the next one's start
        self._rev = -1
        self._end: float | None = None
        self._clip_end: float | None = None

    def resting(self) -> bool:
        m = self.model
        return m.state in (S.SLEEPING, S.DRAGGING) or (m.state is S.IDLE and self.suspended)

    def step(self) -> None:
        self.steps += 1
        now, deadline = self.clock.now, self.model.next_deadline()
        # No deadlock: anything not resting always has a future deadline.
        assert self.resting() or (deadline is not None and deadline > now)
        wake = [self.next_event, *(t for t in (deadline, self.held_until) if t is not None)]
        self.clock.now = max(now, min(wake))
        self.model.update()
        if self.held_until is not None and self.clock.now >= self.held_until:
            self.model.end_drag()
            self.held_until = None
        if self.clock.now >= self.next_event:
            self.act()
            self.next_event = self.clock.now + self.rng.expovariate(1 / 90.0)  # ~90 s apart
        self.observe()

    def act(self) -> None:
        m, rng = self.model, self.rng
        roll = rng.random()
        if self.held_until is not None:
            return
        if roll < 0.25:
            m.click()
        elif roll < 0.35:
            m.begin_drag()
            self.held_until = self.clock.now + rng.uniform(0.5, 4.0)
        elif roll < 0.42:
            m.set_paused(not m.paused)
        elif roll < 0.50:
            self.suspended = not self.suspended
            m.set_ambient_suspended(self.suspended)
        elif roll < 0.58:
            m.greet()
        elif roll < 0.64:
            m.suggest_break()
        elif roll < 0.70:
            m.dismiss_suggestion()
        else:
            m.set_context(
                activity=rng.choice(list(ActivityState)),
                computer=rng.choice(list(ComputerState)),
                quiet=rng.random() < 0.2,
            )

    def observe(self) -> None:
        """Record flourish starts and gaps. A new revision means a new clip or state."""
        m, now = self.model, self.clock.now
        if m.revision == self._rev:
            return
        self._rev = m.revision
        if self._clip_end is not None:  # the previous flourish ended here or on time
            self._end, self._clip_end = min(self._clip_end, now), None
        view = m.ambient
        if view is not None and view.id in FLOURISHES and view.progress == 0.0:
            if self._end is not None:
                self.gaps.append(now - self._end)
            self.flourishes.append(view.id)
            self._clip_end = m.next_deadline()


def test_long_session_has_no_deadlock_accumulation_or_excess_repetition() -> None:
    sim = Session(2024)
    states = Recorder(sim.bus, CharacterStateChanged)
    positions = Recorder(sim.bus, PositionChanged)
    watched = (CharacterStateChanged, AwarenessChanged, PositionChanged)
    handlers = {t: sim.bus.handler_count(t) for t in watched}
    while sim.clock.now < HOURS * 3600.0:
        sim.step()

    snap = sim.model.snapshot().ambient
    assert snap is not None
    assert len(snap.history) <= HISTORY
    assert {t: sim.bus.handler_count(t) for t in watched} == handlers  # nothing accumulates
    assert positions.events == []  # the character never moves itself
    assert len(states.events) / HOURS < 200  # state transitions per hour stay modest
    assert sim.steps / HOURS < 2500  # timer wake-ups per hour (clips + events)

    ids = sim.flourishes
    counts = Counter(ids)
    assert len(ids) > 40  # paused, hidden, locked or quiet much of the time, yet lively
    # Every small flourish; of the fifteen activities, a session cut up every
    # minute and a half has room for most (tests/test_character_activities.py
    # covers undisturbed hours).
    assert FLOURISHES - ACTIVITIES <= set(counts) <= FLOURISHES
    assert len(set(counts) & ACTIVITIES) >= 12
    assert max(counts.values()) / len(ids) < 0.5  # no flourish dominates
    assert all(a != b for a, b in itertools.pairwise(ids))  # never the same one twice in a row
    assert min(sim.gaps) >= FLOURISH_GAP[0] - 1e-6  # never closer than the shortest gap
    assert snap.latency.count > 0 and snap.latency.mean_us < 1000.0


def test_undisturbed_session_keeps_flourishes_within_the_gap() -> None:
    sim = Session(7)
    sim.next_event = float("inf")  # nobody touches it
    while sim.clock.now < 2 * 3600.0:
        sim.step()
    assert len(sim.gaps) > 100
    lo, hi = FLOURISH_GAP
    assert min(sim.gaps) >= lo - 1e-6
    within = sum(g <= hi + 0.5 for g in sim.gaps) / len(sim.gaps)
    assert within > 0.95  # the rest wait for a flourish to come off cooldown
