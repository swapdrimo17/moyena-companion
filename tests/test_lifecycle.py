from __future__ import annotations

import logging

import pytest

from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, QuitRequested, VisibilityChanged
from moyena.core.lifecycle import Lifecycle, LifecycleError, Phase
from tests.conftest import Recorder


@pytest.fixture
def lc(bus: EventBus) -> Lifecycle:
    return Lifecycle(bus)


def test_start_and_active(lc: Lifecycle) -> None:
    assert lc.phase is Phase.CREATED
    assert not lc.is_active
    lc.start()
    assert lc.phase is Phase.RUNNING
    assert lc.is_active


def test_cannot_start_twice(lc: Lifecycle) -> None:
    lc.start()
    with pytest.raises(LifecycleError):
        lc.start()


def test_pause_and_hide_deactivate(bus: EventBus, lc: Lifecycle) -> None:
    rec = Recorder(bus, PausedChanged, VisibilityChanged)
    lc.start()
    assert lc.set_paused(True)
    assert not lc.set_paused(True)  # no duplicate event
    assert not lc.is_active
    assert lc.set_paused(False)
    assert lc.set_visible(False)
    assert not lc.is_active
    assert lc.set_visible(True)
    assert lc.is_active
    assert rec.events == [
        PausedChanged(True),
        PausedChanged(False),
        VisibilityChanged(False),
        VisibilityChanged(True),
    ]


def test_state_changes_ignored_before_start(lc: Lifecycle) -> None:
    assert not lc.set_paused(True)
    assert not lc.paused


def test_start_paused(lc: Lifecycle) -> None:
    lc.start(paused=True)
    assert lc.paused
    assert not lc.is_active


def test_quit_requested_once(bus: EventBus, lc: Lifecycle) -> None:
    rec = Recorder(bus, QuitRequested)
    lc.start()
    lc.request_quit("SIGTERM")
    lc.request_quit("menu")
    assert rec.events == [QuitRequested("SIGTERM")]


def test_stop_runs_hooks_once_in_reverse(lc: Lifecycle) -> None:
    order: list[str] = []
    lc.add_shutdown_hook("a", lambda: order.append("a"))
    lc.add_shutdown_hook("b", lambda: order.append("b"))
    lc.start()
    lc.stop()
    lc.stop()
    assert order == ["b", "a"]
    assert lc.phase is Phase.STOPPED
    assert not lc.is_active


def test_failing_hook_does_not_block_others(
    lc: Lifecycle, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[str] = []

    def bad() -> None:
        raise OSError("disk full")

    lc.add_shutdown_hook("first", lambda: ran.append("first"))
    lc.add_shutdown_hook("bad", bad)
    lc.start()
    with caplog.at_level(logging.ERROR):
        lc.stop()
    assert ran == ["first"]
    assert "disk full" in caplog.text
    assert lc.phase is Phase.STOPPED


def test_no_hooks_or_changes_after_stop(lc: Lifecycle) -> None:
    lc.start()
    lc.stop()
    with pytest.raises(LifecycleError):
        lc.add_shutdown_hook("late", lambda: None)
    assert not lc.set_paused(True)


def test_stop_without_start(lc: Lifecycle) -> None:
    lc.stop()
    assert lc.phase is Phase.STOPPED
