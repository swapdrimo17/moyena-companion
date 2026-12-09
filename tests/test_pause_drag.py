"""Phase 4 final: pausing during a drag.

Pause stops the camera and proactive offers at once. The drag in progress is
never cut off: the character keeps following the pointer, and enters the
paused (sleeping) state when it is put down.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.perception.schema import CameraState
from moyena.state.schema import (
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
)
from moyena.ui.overlay import OverlayWindow
from tests.conftest import FakeClock
from tests.test_perception_qt import Rig, pump

S = CharacterState


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.camera.unstick.set()
        r.app.lifecycle.stop()


def _mouse(overlay: OverlayWindow, kind: QMouseEvent.Type, local: QPoint) -> None:
    held = Qt.MouseButton.LeftButton
    button = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseMove else held
    buttons = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseButtonRelease else held
    global_pos = QPointF(overlay.mapToGlobal(local))
    event = QMouseEvent(
        kind, QPointF(local), global_pos, button, buttons, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(overlay, event)


def _press_and_drag(overlay: OverlayWindow) -> QPoint:
    centre = QPoint(overlay.width() // 2, int(overlay.height() * 0.6))
    _mouse(overlay, QMouseEvent.Type.MouseButtonPress, centre)
    _mouse(overlay, QMouseEvent.Type.MouseMove, centre - QPoint(30, 0))
    return centre


def _break_worthy(now: float) -> HumanState:
    def est(dim: str, state: str, since: float) -> Estimate:
        return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)

    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        est("presence", "present", 0.0),
        est("activity", "active", now),
        est("fatigue", "elevated", now - 3600.0),
        sensors,
        now,
    )


def test_pause_mid_drag_stops_camera_and_offers_now_and_sleeps_on_drop(rig: Rig) -> None:
    app = rig.app
    app.overlay.show()
    rig.enable_and_wait_present()
    centre = _press_and_drag(app.overlay)
    assert app.model.state is S.DRAGGING

    app.toggle_paused()
    # Camera: stopped at once, not on drop.
    assert not rig.controller.running
    rig.wait_released()
    assert not rig.camera.is_open
    # Offers: the policy is blocked at once.
    d = app.state.engine.policy.decide(_break_worthy(10_000.0))
    assert d.kind is DecisionKind.NONE
    assert any("app paused" in s for s in d.suppressed)
    # The drag itself carries on: the character still follows the pointer.
    assert app.model.state is S.DRAGGING
    before = app.overlay.pos()
    _mouse(app.overlay, QMouseEvent.Type.MouseMove, centre - QPoint(60, 0))
    assert app.overlay.pos().x() < before.x()
    assert app.model.state is S.DRAGGING

    _mouse(app.overlay, QMouseEvent.Type.MouseButtonRelease, centre - QPoint(60, 0))
    assert app.model.state is S.SLEEPING

    app.toggle_paused()
    assert app.model.state is S.IDLE
    pump(lambda: rig.controller.camera_state is CameraState.ACTIVE)


def test_pause_then_resume_within_one_drag_ends_awake(rig: Rig) -> None:
    app = rig.app
    app.overlay.show()
    centre = _press_and_drag(app.overlay)
    app.toggle_paused()
    app.toggle_paused()
    assert app.model.state is S.DRAGGING
    _mouse(app.overlay, QMouseEvent.Type.MouseButtonRelease, centre)
    assert app.model.state is S.IDLE
    assert not app.lifecycle.paused


OPS = ("pause", "resume", "drag", "drop")


@pytest.mark.parametrize("length", [1, 2, 3, 4, 5, 6])
def test_every_short_sequence_of_pause_drag_and_resume(length: int) -> None:
    """All 4**n orders of pause, resume, drag and drop: while held the character
    stays held; when not held it is asleep exactly when paused."""
    for seq in itertools.product(OPS, repeat=length):
        clock = FakeClock()
        model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=1)
        paused = held = False
        for op in seq:
            clock.advance(0.05)
            if op == "pause":
                model.set_paused(True)
                paused = True
            elif op == "resume":
                model.set_paused(False)
                paused = False
            elif op == "drag":
                model.begin_drag()
                held = True
            else:
                model.end_drag()
                held = False
            model.update()
            expected = S.DRAGGING if held else (S.SLEEPING if paused else S.IDLE)
            assert model.state is expected, (seq, op)
            assert model.paused is paused
