"""Integration checks for the Qt layer, run on Qt's offscreen platform."""

from __future__ import annotations

import os
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication, Qt, QTimer  # noqa: E402

from moyena import config as cfg  # noqa: E402
from moyena.app import MoyenaApp, create_qt_app  # noqa: E402
from moyena.character.movement import Point  # noqa: E402
from moyena.core.events import CharacterState, QuitRequested  # noqa: E402
from moyena.core.lifecycle import Phase  # noqa: E402
from moyena.ui import macos  # noqa: E402
from moyena.ui.macos import LaunchFocusGuard  # noqa: E402


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    qt = create_qt_app([])
    a = MoyenaApp(qt, tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_window_flags(app: MoyenaApp) -> None:
    w = app.overlay
    flags = w.windowFlags()
    for f in (
        Qt.WindowType.FramelessWindowHint,
        Qt.WindowType.WindowStaysOnTopHint,
        Qt.WindowType.WindowDoesNotAcceptFocus,
    ):
        assert flags & f
    assert w.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert w.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert w.focusPolicy() is Qt.FocusPolicy.NoFocus
    assert w.height() == round(120 * app.renderer.skin.window_scale)


def test_transparent_corners_and_opaque_body(app: MoyenaApp) -> None:
    app.start()
    image = app.overlay.grab().toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() - 1, 0).alpha() == 0
    centre = image.pixelColor(image.width() // 2, int(image.height() * 0.65))  # above her hem
    assert centre.alpha() == 255


def start_and_expose(app: MoyenaApp) -> None:
    app.start()
    for _ in range(5):  # let the platform deliver the expose event
        QCoreApplication.processEvents()
    assert app.overlay.is_exposed()


def test_timers_stop_when_paused_or_hidden(app: MoyenaApp) -> None:
    start_and_expose(app)
    assert app.overlay.frame_timer_active
    app.toggle_paused()
    assert app.model.state is CharacterState.SLEEPING
    assert not app.overlay.frame_timer_active
    app.toggle_paused()
    assert app.overlay.frame_timer_active
    app.lifecycle.set_visible(False)
    assert not app.overlay.isVisible()
    assert not app.overlay.frame_timer_active
    app.lifecycle.set_visible(True)
    assert app.overlay.isVisible()
    for _ in range(5):
        QCoreApplication.processEvents()
    assert app.overlay.frame_timer_active


def test_click_reaction_ends_via_deadline_timer(app: MoyenaApp) -> None:
    app.model._reaction_duration = 0.05
    app.start()
    assert app.model.click()
    assert app.model.state is CharacterState.REACTING
    QTimer.singleShot(300, app.qt.quit)
    app.qt.exec()
    assert app.model.state is CharacterState.IDLE


def test_click_conversation_ends_via_deadline_timer(app: MoyenaApp) -> None:
    """Milestone 1: a click opens the conversation; unanswered, it closes by
    itself at its deadline."""
    app.model._conversation_duration = 0.05
    app.start()
    app.overlay.clicked.emit()
    assert app.model.state is CharacterState.CONVERSING
    QTimer.singleShot(300, app.qt.quit)
    app.qt.exec()
    assert app.model.state is CharacterState.IDLE


def test_quit_saves_position_and_stops(app: MoyenaApp, tmp_path: Path) -> None:
    app.start()
    app.overlay.move(10, 20)
    QTimer.singleShot(0, lambda: app.lifecycle.request_quit("test"))
    app.qt.exec()
    app.lifecycle.stop()
    assert app.lifecycle.phase is Phase.STOPPED
    saved = cfg.load(tmp_path / "config.toml").position
    assert saved is not None
    assert saved == Point(app.overlay.x(), app.overlay.y())


def test_sigterm_quits_event_loop(app: MoyenaApp) -> None:
    reasons: list[str] = []
    app.bus.subscribe(QuitRequested, lambda e: reasons.append(e.reason))
    app.start()
    QTimer.singleShot(50, lambda: os.kill(os.getpid(), signal.SIGTERM))
    QTimer.singleShot(3000, app.qt.quit)  # safety net if the signal path fails
    app.qt.exec()
    QCoreApplication.processEvents()
    app.lifecycle.stop()
    assert app.lifecycle.phase is Phase.STOPPED
    assert reasons == ["SIGTERM"]


def test_frame_timer_stops_while_window_not_exposed(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_and_expose(app)
    assert app.overlay.frame_timer_active
    monkeypatch.setattr(app.overlay, "is_exposed", lambda: False)
    app.overlay.sync()
    assert not app.overlay.frame_timer_active
    monkeypatch.setattr(app.overlay, "is_exposed", lambda: True)
    app.overlay.sync()
    assert app.overlay.frame_timer_active


def test_focus_guard_off_macos_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    guard = LaunchFocusGuard()
    assert guard.start(create_qt_app([])) is False
    assert not guard.armed
    guard.user_acted()
    assert guard.outcome is None
