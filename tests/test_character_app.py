"""App wiring of the character core: context feed, Calm Mode and personality."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.state.activity import ActivitySample
from moyena.state.events import HumanStateUpdated
from moyena.state.schema import ActivityState, ComputerState


class FakeActivity:
    """Says the user is typing and the screen is unlocked."""

    idle_available = True
    lock_available = True

    def __init__(self) -> None:
        self.idle_seconds: float | None = 0.5

    def sample(self) -> ActivitySample:
        return ActivitySample(time.monotonic(), self.idle_seconds, False)


Factory = Callable[..., MoyenaApp]


@pytest.fixture
def make_app(tmp_path: Path) -> Iterator[Factory]:
    apps: list[MoyenaApp] = []

    def build(activity_source: FakeActivity | None = None) -> MoyenaApp:
        a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml", activity_source=activity_source)
        apps.append(a)
        return a

    yield build
    for a in apps:
        a.lifecycle.stop()


def context(app: MoyenaApp) -> tuple[ActivityState, ComputerState, bool, bool]:
    snap = app.model.snapshot().ambient
    assert snap is not None
    c = snap.context
    return c.activity, c.computer, c.quiet, c.calm


def test_app_runs_ambient_behaviour_with_default_personality(make_app: Factory) -> None:
    app = make_app()
    assert app.model.personality == cfg.CharacterSettings().personality
    assert isinstance(app.model.seed, int)
    assert context(app) == (ActivityState.UNKNOWN, ComputerState.UNKNOWN, False, False)


def test_human_state_ticks_feed_the_character(make_app: Factory) -> None:
    source = FakeActivity()
    app = make_app(activity_source=source)
    seen: list[HumanStateUpdated] = []
    app.bus.subscribe(HumanStateUpdated, seen.append)
    app.state.tick()
    assert seen
    activity, computer, quiet, calm = context(app)
    assert activity.value == seen[-1].output.state.activity.state
    computer_estimate = seen[-1].output.state.computer
    assert computer_estimate is not None and computer.value == computer_estimate.state
    assert (quiet, calm) == (False, False)


def test_the_character_hears_of_its_surroundings_as_guesses_and_kinds(make_app: Factory) -> None:
    """The guess at a video, the hour, and the kind of app only while App
    Awareness is on; never which app."""

    class Watching(FakeActivity):
        def sample(self) -> ActivitySample:
            return ActivitySample(time.monotonic(), 90.0, False, True, False, False)

    app = make_app(activity_source=Watching())
    app.state.tick()
    snap = app.model.snapshot().ambient
    assert snap is not None
    assert snap.context.watching is True
    assert snap.context.category is None  # App Awareness is off
    assert snap.context.hour in range(24)
    assert snap.context.long_stretch is False


def test_camera_stays_off_while_the_character_lives(make_app: Factory) -> None:
    app = make_app(activity_source=FakeActivity())
    app.start()
    for _ in range(3):
        app.state.tick()
    assert not app.perception.enabled  # ambient behaviour never turns the camera on


def test_quiet_toggle_reaches_the_character(make_app: Factory) -> None:
    app = make_app()
    app.toggle_quiet()
    assert context(app)[2] is True
    app.toggle_quiet()
    assert context(app)[2] is False


def test_calm_mode_menu_toggles_and_persists(make_app: Factory, tmp_path: Path) -> None:
    app = make_app()
    action = app.menu.calm_action
    assert action is not None and action.isCheckable() and not action.isChecked()
    app.toggle_calm()
    assert action.isChecked() and context(app)[3] is True
    assert cfg.load(tmp_path / "config.toml").character.calm_mode is True
    app.toggle_calm()
    assert not action.isChecked() and context(app)[3] is False
    assert cfg.load(tmp_path / "config.toml").character.calm_mode is False


def test_personality_and_calm_mode_come_from_config(make_app: Factory, tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config().with_character(curiosity=0.9, calm_mode=True), path)
    app = make_app()
    assert app.model.personality is not None and app.model.personality.curiosity == 0.9
    assert context(app)[3] is True
    assert app.menu.calm_action is not None and app.menu.calm_action.isChecked()


def test_context_subscription_is_released_at_shutdown(make_app: Factory) -> None:
    app = make_app()
    before = app.bus.handler_count(HumanStateUpdated)
    app.lifecycle.start()
    app.lifecycle.stop()
    assert app.bus.handler_count(HumanStateUpdated) < before
