"""Diagnostics panel on Qt's offscreen platform: tab refresh rules and the
Character tab. No camera is opened; the perception controller stays disabled."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import create_qt_app
from moyena.character.state import CharacterModel
from moyena.config import PerceptionSettings
from moyena.core.event_bus import EventBus
from moyena.core.lifecycle import Lifecycle
from moyena.interpretation.presence import Presence
from moyena.state.activity import NullActivitySource
from moyena.ui.diagnostics import DiagnosticsPanel
from moyena.ui.perception_controller import PerceptionController
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock
from tests.synthetic import FakeCamera, FakeExtractor

T0 = 1000.0


class Rig:
    def __init__(self, tmp_path: Path, *, seed: int = 7) -> None:
        create_qt_app([])
        self.bus = EventBus()
        self.clock = FakeClock(T0)
        self.lifecycle = Lifecycle(self.bus)
        self.lifecycle.start()
        self.controller = PerceptionController(
            self.bus,
            self.lifecycle,
            PerceptionSettings(),
            tmp_path / "unused.task",
            camera_factory=FakeCamera,
            extractor_factory=FakeExtractor,
        )
        self.model = CharacterModel(self.bus, ambient=True, seed=seed, clock=self.clock)
        self.state = StateController(
            self.bus, activity_source=NullActivitySource(), clock=self.clock
        )
        self.panel = DiagnosticsPanel(
            self.bus,
            self.controller,
            self.model,
            lambda: Presence.UNKNOWN,
            self.state,
            clock=self.clock,
        )

    def show(self, tab: str) -> None:
        self.panel.tabs.setCurrentWidget(self.panel.pages[tab])
        self.panel.show()

    def text(self, key: str) -> str:
        return self.panel.labels[key].text()

    def close(self) -> None:
        self.panel.close()
        self.state.stop()
        self.controller.shutdown()
        self.lifecycle.stop()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.close()


def counting(monkeypatch: pytest.MonkeyPatch, obj: object, name: str) -> list[int]:
    """Replace ``obj.name`` with a wrapper that counts calls."""
    calls: list[int] = []
    original: Callable[..., object] = getattr(obj, name)

    def wrapper(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(obj, name, wrapper)
    return calls


# -- refresh rules --------------------------------------------------------------


def test_timer_runs_only_while_the_panel_is_shown(rig: Rig) -> None:
    assert not rig.panel.refreshing
    rig.show("Perception")
    assert rig.panel.refreshing
    rig.panel.hide()
    assert not rig.panel.refreshing
    rig.panel.show()
    assert rig.panel.refreshing
    rig.panel.close()
    assert not rig.panel.refreshing
    assert not rig.panel.subscribed


def test_only_the_showing_tab_is_refreshed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    stats = counting(monkeypatch, rig.controller, "stats")
    rig.show("Human state")
    rig.panel.refresh()
    assert stats == []  # the Perception tab is not showing
    rig.panel.tabs.setCurrentWidget(rig.panel.pages["Perception"])  # switching refreshes it
    assert len(stats) == 1
    rig.panel.refresh()
    assert len(stats) == 2
    rig.panel.hide()
    rig.panel.refresh()
    assert len(stats) == 2
