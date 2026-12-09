from __future__ import annotations

import pytest

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import Awareness, CharacterStateChanged, ExitCause
from moyena.core.events import CharacterState as S
from tests.conftest import FakeClock, Recorder


@pytest.fixture
def model(bus: EventBus, clock: FakeClock) -> CharacterModel:
    return CharacterModel(bus, reaction_duration=1.0, clock=clock)


def test_starts_idle_with_no_deadline(model: CharacterModel) -> None:
    assert model.state is S.IDLE
    assert model.next_deadline() is None


def test_click_reacts_then_returns_to_idle(model: CharacterModel, clock: FakeClock) -> None:
    assert model.click()
    assert model.state is S.REACTING
    assert model.next_deadline() == pytest.approx(clock.now + 1.0)
    clock.advance(0.5)
    assert model.update() is S.REACTING
    assert model.reaction_progress() == pytest.approx(0.5)
    clock.advance(0.5)
    assert model.update() is S.IDLE
    assert model.next_deadline() is None


def test_second_click_restarts_reaction(model: CharacterModel, clock: FakeClock) -> None:
    model.click()
    clock.advance(0.8)
    model.click()
    clock.advance(0.5)
    assert model.update() is S.REACTING


def test_drag_from_reaction_and_back_to_idle(model: CharacterModel) -> None:
    model.click()
    model.begin_drag()
    assert model.state is S.DRAGGING
    assert model.next_deadline() is None
    assert not model.click()
    model.end_drag()
    assert model.state is S.IDLE


def test_pause_sleeps_and_blocks_reactions(model: CharacterModel) -> None:
    model.set_paused(True)
    assert model.state is S.SLEEPING
    assert not model.click()
    model.set_paused(False)
    assert model.state is S.IDLE


def test_pause_during_drag_takes_effect_on_drop(model: CharacterModel) -> None:
    model.begin_drag()
    model.set_paused(True)
    assert model.state is S.DRAGGING
    model.end_drag()
    assert model.state is S.SLEEPING


def test_end_drag_without_drag_is_noop(model: CharacterModel) -> None:
    model.end_drag()
    assert model.state is S.IDLE


def test_transitions_publish_events(bus: EventBus, model: CharacterModel, clock: FakeClock) -> None:
    rec = Recorder(bus, CharacterStateChanged)
    model.click()
    clock.advance(2)
    model.update()
    model.update()  # no change, no event
    assert rec.events == [
        CharacterStateChanged(S.IDLE, S.REACTING),
        CharacterStateChanged(S.REACTING, S.IDLE, ExitCause.COMPLETED),
    ]


def test_rejects_non_positive_duration(bus: EventBus) -> None:
    with pytest.raises(ValueError):
        CharacterModel(bus, reaction_duration=0)


# -- Phase 4 contract: how a timed state ended -------------------------------------


def _causes(bus: EventBus) -> Recorder:
    return Recorder(bus, CharacterStateChanged)


def _last(rec: Recorder) -> CharacterStateChanged:
    event = rec.events[-1]
    assert isinstance(event, CharacterStateChanged)
    return event


@pytest.mark.parametrize("start", ["click", "greet", "suggest_break"])
def test_deadline_ends_with_completed(bus: EventBus, clock: FakeClock, start: str) -> None:
    model = CharacterModel(bus, reaction_duration=1.0, suggestion_duration=5.0, clock=clock)
    rec = _causes(bus)
    assert getattr(model, start)() is True
    entered = _last(rec)
    assert entered.cause is ExitCause.NONE  # leaving IDLE: nothing to report
    deadline = model.next_deadline()
    assert deadline is not None
    clock.now = deadline
    model.update()
    assert _last(rec) == CharacterStateChanged(entered.current, S.IDLE, ExitCause.COMPLETED)


@pytest.mark.parametrize("start", ["click", "greet", "suggest_break"])
@pytest.mark.parametrize("cut", ["begin_drag", "pause"])
def test_drag_or_pause_interrupts(bus: EventBus, clock: FakeClock, start: str, cut: str) -> None:
    model = CharacterModel(bus, clock=clock)
    rec = _causes(bus)
    getattr(model, start)()
    shown = model.state
    if cut == "pause":
        model.set_paused(True)
    else:
        model.begin_drag()
    assert _last(rec).previous is shown
    assert _last(rec).cause is ExitCause.INTERRUPTED
    assert model.next_deadline() is None


def test_click_on_greeting_interrupts(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    rec = _causes(bus)
    model.greet()
    assert model.click()
    assert _last(rec) == CharacterStateChanged(S.GREETING, S.REACTING, ExitCause.INTERRUPTED)


def test_dismissed_break_offer(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    rec = _causes(bus)
    model.suggest_break()
    assert model.dismiss_suggestion()
    assert _last(rec) == CharacterStateChanged(S.SUGGESTING_BREAK, S.IDLE, ExitCause.DISMISSED)
    assert not model.dismiss_suggestion()  # nothing left to dismiss, no second event
    assert len(rec.events) == 2


def test_awareness_change_cancels_greeting(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    model.set_awareness(Awareness.WATCHING)
    rec = _causes(bus)
    model.greet()
    model.set_awareness(Awareness.USER_AWAY)
    assert _last(rec) == CharacterStateChanged(S.GREETING, S.IDLE, ExitCause.CANCELLED)


def test_awareness_change_leaves_break_offer(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    model.suggest_break()
    model.set_awareness(Awareness.USER_AWAY)
    assert model.state is S.SUGGESTING_BREAK


def test_greet_and_suggest_return_true_only_when_shown(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    rec = _causes(bus)
    model.click()
    assert not model.greet()
    assert not model.suggest_break()
    model.begin_drag()
    assert not model.greet()
    model.end_drag()
    model.set_paused(True)
    assert not model.suggest_break()
    model.set_paused(False)
    assert model.suggest_break()
    assert not model.greet()  # never over an offer
    assert [e.current for e in rec.events if isinstance(e, CharacterStateChanged)] == [
        S.REACTING,
        S.DRAGGING,
        S.IDLE,
        S.SLEEPING,
        S.IDLE,
        S.SUGGESTING_BREAK,
    ]


def test_restart_publishes_nothing(bus: EventBus, clock: FakeClock) -> None:
    model = CharacterModel(bus, clock=clock)
    model.click()
    rec = _causes(bus)
    model.click()
    assert rec.events == []
