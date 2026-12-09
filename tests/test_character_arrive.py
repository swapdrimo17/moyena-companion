"""The arrival: a little jump and glance when the user switches app or desktop."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from moyena.character.behaviours import BY_ID
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.state.schema import ComputerState
from moyena.ui import macos
from tests.conftest import FakeClock

ARRIVE = BY_ID["arrive"]


@pytest.fixture
def model(bus: EventBus, clock: FakeClock) -> CharacterModel:
    m = CharacterModel(bus, clock=clock, ambient=True, seed=7)
    clock.advance(30.0)  # past any re-entry settle
    m.update()
    return m


def playing(model: CharacterModel) -> str | None:
    view = model.ambient
    return None if view is None else view.id


def finish_clip(model: CharacterModel, clock: FakeClock) -> None:
    deadline = model.next_deadline()
    assert deadline is not None
    clock.advance(deadline - clock.now + 0.001)
    model.update()


def test_utility_never_chooses_the_arrival(model: CharacterModel, clock: FakeClock) -> None:
    for _ in range(3000):
        assert playing(model) != "arrive"
        finish_clip(model, clock)


def test_arrival_plays_in_plain_idle(model: CharacterModel, clock: FakeClock) -> None:
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    revision = model.revision
    assert model.arrive() is None
    assert playing(model) == "arrive"
    assert model.revision == revision + 1
    snap = model.snapshot().ambient
    assert snap is not None and snap.source == "event"
    finish_clip(model, clock)
    assert playing(model) != "arrive"


def test_arrival_never_overrides_a_higher_mode(model: CharacterModel) -> None:
    model.click()
    assert model.state is S.REACTING
    assert model.arrive() == "character is reacting"
    model.begin_drag()
    assert model.arrive() == "character is dragging"
    model.end_drag()
    model.set_paused(True)
    assert model.arrive() == "character is sleeping"


def test_arrival_respects_quiet_calm_and_a_locked_screen(model: CharacterModel) -> None:
    model.set_context(quiet=True)
    assert model.arrive() == "quiet mode"
    model.set_context(quiet=False, calm=True)
    assert model.arrive() is not None and "calm" in str(model.arrive())
    model.set_context(calm=False, computer=ComputerState.LOCKED)
    assert "needs the screen" in str(model.arrive())


def test_a_burst_of_switches_plays_it_once(model: CharacterModel, clock: FakeClock) -> None:
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    assert model.arrive() is None
    finish_clip(model, clock)
    assert model.arrive() == "cooldown"
    clock.advance(ARRIVE.cooldown)
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    assert model.arrive() is None


def test_arrival_does_not_cut_a_running_flourish(model: CharacterModel) -> None:
    assert model.preview("hop")
    assert model.arrive() == "busy with hop"
    assert playing(model) == "hop"


def test_arrival_jumps_and_lands_at_rest() -> None:
    poses = [ARRIVE.curve(i / 400, 0.0, False) for i in range(401)]
    assert 0.1 < max(p.lift for p in poses) <= 0.15  # inside BOUNCE_FRACTION
    assert poses[0].lift == 0.0 and poses[-1].lift == 0.0
    assert abs(poses[-1].squash - 1.0) < 0.01 and abs(poses[-1].look) < 0.01
    assert any(p.look > 0.5 for p in poses) and any(p.look < -0.5 for p in poses)
    mirrored = [ARRIVE.curve(i / 400, 0.0, True).look for i in range(401)]
    assert mirrored[300] == pytest.approx(-poses[300].look)


# -- the macOS switch watcher -----------------------------------------------------


def test_switch_watcher_does_nothing_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    calls: list[int] = []
    watcher = macos.SwitchWatcher(lambda: calls.append(1))
    assert watcher.start() is False
    assert not watcher.running
    watcher.stop()
    assert calls == []


class FrontApp:
    """Fake runtime: answers frontmostApplication.processIdentifier."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def cls(self, name: bytes) -> int:
        return 1

    def sel(self, name: bytes) -> bytes:
        return name

    def send0(self, receiver: int, sel: bytes) -> int:
        return 2

    def send_int(self, receiver: int, sel: bytes) -> int:
        return self.pid


@pytest.mark.parametrize(("pid", "expected"), [(os.getpid(), []), (1, [1])])
def test_moyena_coming_to_the_front_is_not_a_switch(pid: int, expected: list[int]) -> None:
    calls: list[int] = []
    watcher = macos.SwitchWatcher(lambda: calls.append(1))
    watcher._objc = FrontApp(pid)  # type: ignore[assignment]
    watcher._notified()
    assert calls == expected


@pytest.mark.skipif(not macos.IS_MACOS, reason="macOS only")
def test_switch_watcher_registers_and_unregisters_on_macos() -> None:
    watcher = macos.SwitchWatcher(lambda: None)
    assert watcher.start() is True
    assert watcher.running
    watcher.stop()
    assert not watcher.running
    # A second watcher reuses the registered Objective-C class.
    again = macos.SwitchWatcher(lambda: None)
    assert again.start() is True
    again.stop()


# -- app wiring -----------------------------------------------------------------------


def test_app_plays_the_arrival_after_a_switch(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    try:
        app.start()
        assert not app.switches.running  # offscreen: the watcher is not started
        played: list[str | None] = []
        real = app.model.arrive
        app.model.arrive = lambda: played.append(real()) or played[-1]  # type: ignore[method-assign]
        app.overlay.hide()
        app._on_switched()
        assert played == []  # nothing to show while hidden
        app.overlay.show()
        app._on_switched()
        assert len(played) == 1
    finally:
        app.lifecycle.stop()
