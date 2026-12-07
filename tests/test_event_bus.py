from __future__ import annotations

import logging
from dataclasses import dataclass

import pytest

from moyena.core.event_bus import EventBus
from moyena.core.events import Event, PausedChanged, VisibilityChanged


@dataclass(frozen=True, slots=True)
class Ping(Event):
    n: int


def test_delivers_to_subscribers_of_exact_type(bus: EventBus) -> None:
    pings: list[Ping] = []
    pauses: list[PausedChanged] = []
    bus.subscribe(Ping, pings.append)
    bus.subscribe(PausedChanged, pauses.append)

    bus.publish(Ping(1))
    bus.publish(PausedChanged(True))

    assert pings == [Ping(1)]
    assert pauses == [PausedChanged(True)]


def test_no_subscribers_is_fine(bus: EventBus) -> None:
    bus.publish(VisibilityChanged(False))


def test_handlers_run_in_subscription_order(bus: EventBus) -> None:
    order: list[str] = []
    bus.subscribe(Ping, lambda _e: order.append("a"))
    bus.subscribe(Ping, lambda _e: order.append("b"))
    bus.publish(Ping(0))
    assert order == ["a", "b"]


def test_unsubscribe(bus: EventBus) -> None:
    got: list[Ping] = []
    unsubscribe = bus.subscribe(Ping, got.append)
    unsubscribe()
    unsubscribe()  # idempotent
    bus.publish(Ping(1))
    assert got == []
    assert bus.handler_count(Ping) == 0


def test_failing_handler_is_logged_and_others_still_run(
    bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    got: list[Ping] = []

    def boom(_e: Ping) -> None:
        raise RuntimeError("boom")

    bus.subscribe(Ping, boom)
    bus.subscribe(Ping, got.append)
    with caplog.at_level(logging.ERROR):
        bus.publish(Ping(7))
    assert got == [Ping(7)]
    assert "boom" in caplog.text


def test_handler_may_unsubscribe_during_dispatch(bus: EventBus) -> None:
    calls: list[int] = []
    unsub: list[object] = []

    def once(e: Ping) -> None:
        calls.append(e.n)
        fn = unsub[0]
        assert callable(fn)
        fn()

    unsub.append(bus.subscribe(Ping, once))
    bus.publish(Ping(1))
    bus.publish(Ping(2))
    assert calls == [1]
