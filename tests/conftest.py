from __future__ import annotations

import pytest

from moyena.core.event_bus import EventBus
from moyena.core.events import Event


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Recorder:
    def __init__(self, bus: EventBus, *types: type[Event]) -> None:
        self.events: list[Event] = []
        for t in types:
            bus.subscribe(t, self.events.append)


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests of the per-kind rules (cooldowns, retries, episodes, the
    spacing between kinds) written before Milestone 1: build every
    ``PolicyConfig`` in Companion mode without the startup hold unless a test
    says otherwise. Companion's gap and cap do not bind before those rules do
    in these scenarios, so each keeps testing what it was written for. The
    gate itself (every mode, the hold, the cap) is tested in
    ``tests/test_interaction_gate.py`` with the shipped defaults."""
    from moyena.awareness.model import InteractionMode  # noqa: PLC0415
    from moyena.state.policy import PolicyConfig  # noqa: PLC0415

    init = PolicyConfig.__init__
    names = list(init.__code__.co_varnames[1 : init.__code__.co_argcount])
    defaults = list(init.__defaults__ or ())
    offset = len(names) - len(defaults)
    defaults[names.index("mode") - offset] = InteractionMode.COMPANION
    defaults[names.index("startup_hold") - offset] = False
    monkeypatch.setattr(init, "__defaults__", tuple(defaults))
