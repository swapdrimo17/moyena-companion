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
