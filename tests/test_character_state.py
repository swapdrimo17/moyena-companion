from __future__ import annotations

import pytest

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.core.events import CharacterStateChanged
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
        CharacterStateChanged(S.REACTING, S.IDLE),
    ]


def test_rejects_non_positive_duration(bus: EventBus) -> None:
    with pytest.raises(ValueError):
        CharacterModel(bus, reaction_duration=0)
