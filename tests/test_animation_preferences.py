"""Phase 4 final: animation and window preferences.

Hop frequency (off, fewer, normal, more), the arrival jump on or off, and the
macOS window mode (always visible, or the gentler floating level). Saved in
config.toml and changed from the menu.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.character.ambient import AmbientDirector
from moyena.character.behaviours import ACTIVITIES, BY_ID, HOP_FREQUENCIES
from moyena.character.utility import TURNED_OFF, Context
from moyena.ui import macos
from tests.test_character_ambient import run
from tests.test_macos import VIEW, WINDOW, FakeObjC

# -- the character ------------------------------------------------------------------


def _hops_per_hour(level: str, seed: int, hours: float = 4.0) -> float:
    d = AmbientDirector(seed=seed)
    d.set_preferences(hop_frequency=level, arrival=True)
    d.enter(0.0)
    seen = Counter(bid for _, bid in run(d, hours * 3600.0))
    return seen["hop"] / hours


def test_hop_frequency_levels_are_ordered_and_off_means_none() -> None:
    rates = {lv: sum(_hops_per_hour(lv, s) for s in (1, 2, 3)) / 3 for lv in HOP_FREQUENCIES}
    assert rates["off"] == 0
    assert 0 < rates["fewer"] < rates["normal"] < rates["more"]


def test_off_is_excluded_with_a_reason_and_normal_is_the_phase_4_tuning() -> None:
    d = AmbientDirector(seed=5)
    d.set_preferences(hop_frequency="off", arrival=True)
    d.enter(0.0)
    for now, _ in run(d, 1800.0):
        sel = d.last_selection
        assert sel is not None
        if sel.flourish_due:
            hop = next(c for c in sel.candidates if c.id == "hop")
            assert (hop.score, hop.excluded) == (0.0, TURNED_OFF), now
            break
    normal = BY_ID["hop"]
    assert HOP_FREQUENCIES["normal"] == (normal.base_weight, normal.cooldown)


def test_arrival_can_be_turned_off_and_on_again() -> None:
    d = AmbientDirector(seed=1)
    d.set_context(Context(), 0.0)
    d.enter(0.0)
    d.set_preferences(hop_frequency="normal", arrival=False)
    assert d.play("arrive", 20.0) == TURNED_OFF
    d.set_preferences(hop_frequency="normal", arrival=True)
    assert d.play("arrive", 21.0) is None


def test_unknown_hop_frequency_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown hop frequency"):
        AmbientDirector(seed=1).set_preferences(hop_frequency="lots", arrival=True)


def test_a_running_hop_finishes_when_hops_are_turned_off() -> None:
    d = AmbientDirector(seed=1)
    d.enter(0.0)
    assert d.preview("hop", 20.0)
    d.set_preferences(hop_frequency="off", arrival=True)
    view = d.view(20.5)
    assert view is not None and view.id == "hop"


# -- config -------------------------------------------------------------------------


def test_preferences_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    c = cfg.Config(window_mode="floating").with_character(hop_frequency="fewer", arrival_jump=False)
    cfg.save(c, path)
    loaded = cfg.load(path)
    assert loaded.window_mode == "floating"
    assert loaded.character.hop_frequency == "fewer"
    assert loaded.character.arrival_jump is False


def test_defaults_keep_phase_4_behaviour(tmp_path: Path) -> None:
    c = cfg.load(tmp_path / "missing.toml")
    assert c.window_mode == "always_visible"
    assert c.character.hop_frequency == "normal"
    assert c.character.activity_frequency == "often"
    assert c.character.arrival_jump is True


def test_bad_preference_values_fall_back(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[window]\nmode = "sideways"\n[character]\nhop_frequency = 3\n'
        'activity_frequency = "always"\narrival_jump = "yes"\n'
    )
    c = cfg.load(path)
    assert c.window_mode == "always_visible"
    assert c.character.hop_frequency == "normal"
    assert c.character.activity_frequency == "often"
    assert c.character.arrival_jump is True


# -- the macOS window ---------------------------------------------------------------


def test_floating_mode_uses_the_floating_level_and_skips_full_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeObjC()
    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setattr(macos, "_objc", lambda: fake)
    assert macos.float_above_all_spaces(VIEW, "floating") is True
    assert fake.sent == [
        (VIEW, b"window", None),
        (WINDOW, b"setCollectionBehavior:", 1 | 16 | 64),  # every Space, not full screen
        (WINDOW, b"setLevel:", 3),
        (WINDOW, b"setHidesOnDeactivate:", False),
    ]
    sent = {sel for _r, sel, _a in fake.sent}
    assert not sent & {b"makeKeyAndOrderFront:", b"orderFront:", b"activateIgnoringOtherApps:"}


# -- the app ------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_menu_changes_hops_and_arrival_and_saves_them(app: MoyenaApp) -> None:
    menu = app.menu
    assert set(menu.hop_actions) == set(HOP_FREQUENCIES)
    assert menu.hop_actions["normal"].isChecked()
    menu.hop_actions["more"].trigger()
    assert menu.hop_actions["more"].isChecked() and not menu.hop_actions["normal"].isChecked()
    director: Any = app.model._director
    assert director.hop_frequency == "more"
    assert menu.arrival_action is not None and menu.arrival_action.isChecked()
    menu.arrival_action.trigger()
    assert not menu.arrival_action.isChecked()
    assert "arrive" in director.disabled
    saved = cfg.load(app.config_path)
    assert saved.character.hop_frequency == "more"
    assert saved.character.arrival_jump is False


def test_menu_changes_her_activities_and_saves_them(app: MoyenaApp) -> None:
    menu = app.menu
    labels = [a.text() for a in menu.activity_actions.values()]
    assert labels == ["Off", "Now and then", "Often"]
    assert menu.activity_actions["often"].isChecked()
    menu.activity_actions["now_and_then"].trigger()
    director: Any = app.model._director
    assert director.activity_frequency == "now_and_then"
    assert not menu.activity_actions["often"].isChecked()
    menu.activity_actions["off"].trigger()
    assert director.disabled >= {"fold_page_turn", "fold_fast_asleep"}  # FOLD's own
    app.set_skin("jelly_mochi")
    assert director.disabled >= ACTIVITIES  # and the preference follows a new look
    menu.hop_actions["fewer"].trigger()  # one preference does not reset the other
    assert director.activity_frequency == "off"
    saved = cfg.load(app.config_path).character
    assert (saved.activity_frequency, saved.hop_frequency) == ("off", "fewer")


def test_the_app_tells_her_the_hour_and_about_a_promise(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = app.state.engine.tick(time.monotonic())
    seen = app._surroundings(out)
    assert seen.hour is not None and 0 <= seen.hour <= 23
    due: list[float | None] = [120.0]
    monkeypatch.setattr(
        type(app.state.policy), "follow_up_due_in", lambda _self, _now: due[0], raising=False
    )
    assert app._surroundings(out).promise_pending
    due[0] = None
    assert not app._surroundings(out).promise_pending


def test_window_mode_toggle_saves_and_reaches_the_overlay(app: MoyenaApp) -> None:
    app.toggle_window_mode()
    assert app.overlay.window_mode == "floating"
    assert cfg.load(app.config_path).window_mode == "floating"
    app.toggle_window_mode()
    assert app.overlay.window_mode == "always_visible"


def test_preferences_from_config_reach_the_character(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config().with_character(hop_frequency="off", arrival_jump=False), path)
    a = MoyenaApp(create_qt_app([]), path)
    try:
        director: Any = a.model._director
        # Explore is off too: movement is stationary unless the user opts in.
        leaps = {"fold_happy_hops", "fold_skip_along", "fold_victory_leap"}
        assert director.disabled == frozenset({*leaps, "arrive", "explore"})
        a.set_skin("jelly_mochi")
        assert director.disabled == frozenset({"hop", "arrive", "explore"})
        assert director.activity_frequency == "often"  # the default
        assert a.menu.hop_actions["off"].isChecked()
    finally:
        a.lifecycle.stop()


def test_floating_mode_drops_stay_on_top_only_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt  # noqa: PLC0415

    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    top = Qt.WindowType.WindowStaysOnTopHint
    monkeypatch.setattr(overlay_module, "IS_MACOS", True)
    assert overlay_module.window_flags("always_visible") & top
    assert not overlay_module.window_flags("floating") & top
    assert overlay_module.window_flags("floating") & Qt.WindowType.WindowDoesNotAcceptFocus
    monkeypatch.setattr(overlay_module, "IS_MACOS", False)
    assert overlay_module.window_flags("floating") & top  # nothing else keeps it on top


def test_switching_mode_keeps_the_window_shown(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt  # noqa: PLC0415

    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    monkeypatch.setattr(overlay_module, "IS_MACOS", True)
    app.start()
    assert app.overlay.isVisible()
    app.toggle_window_mode()
    assert app.overlay.isVisible()
    assert not app.overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    app.toggle_window_mode()
    assert app.overlay.isVisible()
    assert app.overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
