"""Phase 5B in the app: the [movement] settings, the Movement menu, and the
app's own controls (quiet, pause, hide) stopping a trip."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.character.behaviours import EXPLORE
from moyena.character.locomotion import TRIP_EXPLORE, TRIP_SETTLE
from moyena.character.movement import Point
from moyena.ui import overlay as overlay_module

# -- settings -----------------------------------------------------------------------


def test_movement_is_stationary_by_default(tmp_path: Path) -> None:
    mv = cfg.load(tmp_path / "missing.toml").movement
    assert mv.mode == "stationary" and not mv.explores
    assert mv.frequency == "normal" and mv.range_fraction == 0.2


def test_movement_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    c = cfg.Config().with_movement(mode="explore", frequency="fewer", range_fraction=0.35)
    cfg.save(c, path)
    assert "[movement]" in path.read_text()
    loaded = cfg.load(path).movement
    assert (loaded.mode, loaded.frequency, loaded.range_fraction) == ("explore", "fewer", 0.35)


@pytest.mark.parametrize(
    "table",
    [
        'mode = "teleport"\nfrequency = "always"\nrange = 2.0',
        "mode = 1\nfrequency = true\nrange = true",
        'mode = "explore"\nrange = "far"',
        "range = 0.01",
    ],
)
def test_invalid_movement_values_fall_back(tmp_path: Path, table: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f"[movement]\n{table}\n")
    mv = cfg.load(path).movement
    d = cfg.MovementSettings()
    assert mv.mode in ("stationary", "explore") and mv.frequency == d.frequency
    assert mv.range_fraction == d.range_fraction


# -- the app ------------------------------------------------------------------------


@pytest.fixture
def make_app(tmp_path: Path) -> Iterator[Any]:
    apps: list[MoyenaApp] = []

    def make(config: cfg.Config | None = None) -> MoyenaApp:
        path = tmp_path / "config.toml"
        if config is not None:
            cfg.save(config, path)
        app = MoyenaApp(create_qt_app([]), path)
        apps.append(app)
        return app

    yield make
    for a in apps:
        a.lifecycle.stop()


def test_default_app_never_explores(make_app: Any) -> None:
    a = make_app()
    director: Any = a.model._director
    assert EXPLORE in director.disabled
    assert not a.overlay.movement_enabled
    assert a.menu.movement_actions["stationary"].isChecked()
    assert not any(x.isEnabled() for x in a.menu.movement_frequency_actions.values())
    assert a.menu.return_home_action is not None and a.menu.return_home_action.isEnabled()


def test_config_reaches_the_character_and_the_menu(make_app: Any) -> None:
    a = make_app(cfg.Config().with_movement(mode="explore", frequency="more", range_fraction=0.3))
    director: Any = a.model._director
    assert EXPLORE not in director.disabled and director.explore_frequency == "more"
    assert a.overlay.movement_enabled and a.overlay.locomotion.range_fraction == 0.3
    assert a.menu.movement_actions["explore"].isChecked()
    assert a.menu.movement_frequency_actions["more"].isChecked()
    assert all(x.isEnabled() for x in a.menu.movement_frequency_actions.values())


def test_menu_changes_apply_and_persist(make_app: Any, tmp_path: Path) -> None:
    a = make_app()
    a.menu.movement_actions["explore"].trigger()
    assert a.overlay.movement_enabled
    assert cfg.load(tmp_path / "config.toml").movement.mode == "explore"
    a.menu.movement_frequency_actions["fewer"].trigger()
    director: Any = a.model._director
    assert director.explore_frequency == "fewer"
    assert cfg.load(tmp_path / "config.toml").movement.frequency == "fewer"
    a.menu.movement_actions["stationary"].trigger()
    assert not a.overlay.movement_enabled and EXPLORE in director.disabled
    assert cfg.load(tmp_path / "config.toml").movement.mode == "stationary"


def _start(a: MoyenaApp) -> None:
    a.start()
    for _ in range(5):  # let the window be exposed
        QCoreApplication.processEvents()
    assert a.overlay.is_exposed()


def test_return_to_resting_place_from_the_menu(make_app: Any) -> None:
    a = make_app()
    _start(a)
    home = a.overlay.resting_position
    a.overlay.move(home.x - 150, home.y)
    assert a.menu.return_home_action is not None
    a.menu.return_home_action.trigger()
    assert a.overlay.locomotion.moving  # rolls back (stationary mode allows it)
    a.overlay.locomotion.cancel(0.0)


class FakeTime:
    def __init__(self, now: float) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now


def test_quit_saves_the_resting_place_not_where_it_wandered(
    make_app: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTime(time.monotonic())
    monkeypatch.setattr(overlay_module, "time", fake)  # frames on a fake clock
    a = make_app(cfg.Config().with_position(Point(600, 400)))
    _exploring(a)
    home = a.overlay.resting_position
    assert home == Point(600, 400)
    for _ in range(90):
        fake.now += 1 / 60
        a.overlay._on_frame()
    assert Point(a.overlay.x(), a.overlay.y()) != home  # it has rolled away
    a.lifecycle.stop()
    assert cfg.load(tmp_path / "config.toml").position == home


def _exploring(a: MoyenaApp) -> None:
    a.set_movement_mode("explore")
    _start(a)
    assert a.model.preview(EXPLORE)
    a.overlay.sync()
    assert a.overlay.locomotion.purpose == TRIP_EXPLORE


def test_app_quiet_mode_settles_a_trip(make_app: Any) -> None:
    a = make_app()
    _exploring(a)
    a.toggle_quiet()
    assert a.overlay.locomotion.purpose == TRIP_SETTLE


def test_app_calm_mode_settles_a_trip(make_app: Any) -> None:
    a = make_app()
    _exploring(a)
    a.toggle_calm()
    assert a.overlay.locomotion.purpose == TRIP_SETTLE


def test_app_pause_settles_and_hide_cancels(make_app: Any) -> None:
    a = make_app()
    _exploring(a)
    a.toggle_paused()
    assert a.overlay.locomotion.purpose == TRIP_SETTLE
    a.lifecycle.set_visible(False)
    assert not a.overlay.locomotion.moving
    assert not a.overlay.frame_timer_active


def test_camera_stays_off_while_exploring(make_app: Any) -> None:
    a = make_app()
    _exploring(a)
    assert not a.perception.enabled  # movement never needs or starts the camera
