"""Phase 5B in the real overlay window: the frame timer moves the window
while a trip runs, and anything the user does wins at once.

Time is a fake clock shared by the model and the overlay; frames are driven
by calling the frame callback, so every run is the same. The screens are a
mock list of available areas.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.app import create_qt_app
from moyena.character.behaviours import EXPLORE
from moyena.character.locomotion import TRIP_EXPLORE, TRIP_RETURN, TRIP_SETTLE
from moyena.character.movement import Point, Rect, Size
from moyena.character.pose import Pose
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.state.schema import ActivityState
from moyena.ui.overlay import MotionBlender, OverlayWindow
from moyena.ui.renderer import CharacterRenderer, PoseBlender
from tests.conftest import FakeClock

S = CharacterState
DT = 1.0 / 60.0
SCREEN = Rect(0, 25, 1440, 875)
HOME = Point(1000, 700)


class FakeTime:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock

    def monotonic(self) -> float:
        return self.clock.now


@dataclass
class Rig:
    clock: FakeClock
    model: CharacterModel
    overlay: OverlayWindow
    areas: list[Rect]

    @property
    def pos(self) -> Point:
        return Point(self.overlay.x(), self.overlay.y())

    def frames(self, seconds: float) -> list[Point]:
        """Advance the clock and run the frame callback, as the timer would."""
        out = []
        for _ in range(round(seconds / DT)):
            self.clock.advance(DT)
            self.model.update()
            if self.overlay.frame_timer_active:
                self.overlay._on_frame()
            out.append(self.pos)
        return out

    def explore(self) -> None:
        """Start an explore clip now (developer preview), as the selector would."""
        assert self.model.preview(EXPLORE)
        self.overlay.sync()

    def until_stopped(self, limit: float = 15.0) -> list[Point]:
        out: list[Point] = []
        t = 0.0
        while self.overlay.locomotion.moving:
            out += self.frames(0.1)
            t += 0.1
            assert t < limit, "the trip never ended"
        return out


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    create_qt_app([])
    clock = FakeClock(1000.0)
    areas = [SCREEN]
    monkeypatch.setattr(overlay_module, "time", FakeTime(clock))
    monkeypatch.setattr(overlay_module, "available_areas", lambda: list(areas))
    monkeypatch.setattr(overlay_module, "primary_area", lambda: areas[0])
    model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=5)
    window = OverlayWindow(model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60)
    window.place(HOME)
    window.show()
    window.set_animating(True)
    for _ in range(5):
        QCoreApplication.processEvents()
    assert window.is_exposed()
    r = Rig(clock, model, window, areas)
    yield r
    window.shutdown()


def _mouse(overlay: OverlayWindow, kind: QMouseEvent.Type, local: QPoint) -> None:
    held = Qt.MouseButton.LeftButton
    button = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseMove else held
    buttons = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseButtonRelease else held
    global_pos = QPointF(overlay.mapToGlobal(local))
    event = QMouseEvent(
        kind, QPointF(local), global_pos, button, buttons, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(overlay, event)


def _centre(overlay: OverlayWindow) -> QPoint:
    return QPoint(overlay.width() // 2, int(overlay.height() * 0.6))


def _rolling(rig: Rig, seconds: float = 1.0) -> None:
    """Explore and run until it is mid-roll."""
    rig.overlay.set_movement(True)
    rig.explore()
    rig.frames(seconds)
    assert rig.overlay.locomotion.purpose == TRIP_EXPLORE
    assert rig.pos != HOME


# -- off by default -----------------------------------------------------------------


def test_stationary_by_default_even_when_explore_plays(rig: Rig) -> None:
    assert not rig.overlay.movement_enabled
    rig.explore()
    assert not rig.overlay.locomotion.moving
    assert set(rig.frames(3.0)) == {HOME}
    assert rig.overlay._frame_timer.interval() == rig.overlay._idle_interval
    assert rig.overlay.locomotion.pose_motion(rig.clock.now) is None  # the pose is untouched


def test_the_motion_layer_is_installed_only_once_movement_is_used() -> None:
    create_qt_app([])
    model = CharacterModel(EventBus(), ambient=True, seed=1)
    renderer = CharacterRenderer()
    window = OverlayWindow(model, renderer, height=120, idle_fps=24, active_fps=60)
    try:
        # Stationary: the renderer's own blender, so it paints exactly as before.
        assert type(renderer.blender) is PoseBlender
        window.set_movement(True)
        assert isinstance(renderer.blender, MotionBlender)
        pose = renderer.blender.pose(1, Pose(0.0, 1.0, "open"), 0.0)
        assert pose == Pose(0.0, 1.0, "open")  # nothing to add before the first roll
        window.set_movement(False)
        assert isinstance(renderer.blender, MotionBlender)  # keeps the body's angle
    finally:
        window.shutdown()


# -- an exploration -----------------------------------------------------------------


def test_explore_moves_the_window_inside_the_screen_and_rolls_the_body(rig: Rig) -> None:
    rig.overlay.set_movement(True)
    rig.explore()
    loco = rig.overlay.locomotion
    assert loco.moving and loco.purpose == TRIP_EXPLORE
    assert rig.overlay._frame_timer.interval() == rig.overlay._active_interval  # smooth motion
    blender = rig.overlay._renderer.blender
    seen_roll = False
    for _ in range(40):
        rig.frames(0.1)
        p = rig.pos
        assert SCREEN.x <= p.x and p.x + rig.overlay.width() <= SCREEN.right
        assert p.y == HOME.y
        pose = blender.pose(rig.model.revision, Pose(0.0, 1.0, "open"), rig.clock.now)
        motion = loco.pose_motion(rig.clock.now)
        if motion is not None and loco.moving:
            assert pose.roll == pytest.approx(motion.roll)
            seen_roll = seen_roll or abs(pose.roll) > 0.5
    assert seen_roll
    rig.until_stopped()
    assert loco.roll == pytest.approx((rig.pos.x - HOME.x) / loco.radius)
    # Back to the resting frame rate once it has stopped.
    assert rig.overlay._frame_timer.interval() == rig.overlay._idle_interval


def test_one_trip_per_explore_clip(rig: Rig) -> None:
    rig.overlay.set_movement(True)
    rig.explore()
    rig.until_stopped()
    trips = rig.overlay.locomotion.trips
    rig.overlay.sync()
    rig.frames(0.5)
    assert rig.overlay.locomotion.trips == trips  # the same clip does not start another


def test_window_follows_every_frame(rig: Rig) -> None:
    rig.overlay.set_movement(True)
    rig.explore()
    positions = rig.frames(2.5)
    assert len(set(positions)) > 30  # moved on many frames, not in jumps
    steps = [abs(b.x - a.x) for a, b in itertools.pairwise(positions)]
    assert max(steps) <= 3  # 140 px/s at 60 fps


# -- the user wins ------------------------------------------------------------------


def test_press_stops_at_once_and_a_drag_sets_a_new_resting_place(rig: Rig) -> None:
    _rolling(rig)
    centre = _centre(rig.overlay)
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonPress, centre)
    assert not rig.overlay.locomotion.moving  # cancelled on press, before any drag
    held = rig.pos
    assert set(rig.frames(0.5)) == {held}
    _mouse(rig.overlay, QMouseEvent.Type.MouseMove, centre - QPoint(60, 40))
    assert rig.model.state is S.DRAGGING
    dropped = rig.pos
    assert dropped == Point(held.x - 60, held.y - 40)
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonRelease, centre - QPoint(60, 40))
    assert rig.overlay.locomotion.home == dropped
    assert rig.overlay.resting_position == dropped
    assert set(rig.frames(1.0)) == {dropped}


def test_a_click_reaction_settles_the_trip(rig: Rig) -> None:
    _rolling(rig)
    assert rig.model.click()
    rig.overlay.sync()
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    stopped = rig.until_stopped(limit=1.0)
    assert len(set(stopped)) >= 2  # it coasted, it did not freeze
    assert set(rig.frames(1.0)) == {rig.pos}


@pytest.mark.parametrize("offer", ["greet", "suggest_break"])
def test_greeting_or_break_offer_settles_the_trip(rig: Rig, offer: str) -> None:
    _rolling(rig)
    assert getattr(rig.model, offer)()
    rig.overlay.sync()
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    rig.until_stopped(limit=1.0)


@pytest.mark.parametrize("mode", ["quiet", "calm"])
def test_quiet_and_calm_mode_settle_the_trip(rig: Rig, mode: str) -> None:
    _rolling(rig)
    changed = (
        rig.model.set_context(quiet=True) if mode == "quiet" else rig.model.set_context(calm=True)
    )
    assert changed  # the explore clip yields
    rig.overlay.sync()
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    rig.until_stopped(limit=1.0)
    assert set(rig.frames(2.0)) == {rig.pos}


def test_typing_settles_the_trip(rig: Rig) -> None:
    _rolling(rig)
    assert rig.model.set_context(activity=ActivityState.ACTIVE)
    rig.overlay.sync()
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    rig.until_stopped(limit=1.0)


def test_pause_settles_then_stops_every_timer(rig: Rig) -> None:
    _rolling(rig)
    rig.model.set_paused(True)
    rig.overlay.set_animating(False)
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    assert rig.overlay.frame_timer_active  # frames only until it has stopped
    rig.until_stopped(limit=1.0)
    assert not rig.overlay.frame_timer_active
    assert not rig.overlay.deadline_timer_active


def test_hide_stops_on_the_spot(rig: Rig) -> None:
    _rolling(rig)
    here = rig.pos
    rig.overlay.hide()
    rig.overlay.set_animating(False)
    assert not rig.overlay.locomotion.moving
    assert abs(rig.pos.x - here.x) <= 3
    assert not rig.overlay.frame_timer_active and not rig.overlay.settle_timer_active


def test_turning_movement_off_settles_where_it_is(rig: Rig) -> None:
    _rolling(rig)
    rig.overlay.set_movement(False)
    assert rig.overlay.locomotion.purpose == TRIP_SETTLE
    rig.until_stopped(limit=1.0)
    assert rig.pos != HOME  # stays where it stopped; Return to Resting Place brings it back


# -- displays -----------------------------------------------------------------------


def test_screen_change_cancels_and_reclamps(rig: Rig) -> None:
    _rolling(rig)
    rig.areas[:] = [Rect(0, 25, 1024, 743)]  # resolution dropped mid-roll
    rig.overlay.reclamp()
    assert not rig.overlay.locomotion.moving
    p = rig.pos
    assert p.x + rig.overlay.width() <= 1024 and p.y + rig.overlay.height() <= 768
    home = rig.overlay.locomotion.home
    assert home is not None and home.x + rig.overlay.width() <= 1024  # still reachable


def test_display_removed_without_a_signal_stops_on_the_next_frame(rig: Rig) -> None:
    second = Rect(1440, 0, 1920, 1080)
    rig.areas[:] = [SCREEN, second]
    start = Point(2400, 900)
    rig.overlay.move(start.x, start.y)
    rig.overlay.locomotion.set_home(start)
    rig.overlay.set_movement(True, 0.3)
    rig.explore()
    rig.frames(1.0)
    assert rig.overlay.locomotion.moving
    rig.areas[:] = [SCREEN]  # unplugged; the notification has not arrived yet
    rig.frames(DT)
    assert not rig.overlay.locomotion.moving
    p = rig.pos
    assert SCREEN.x <= p.x and p.x + rig.overlay.width() <= SCREEN.right
    assert SCREEN.y <= p.y and p.y + rig.overlay.height() <= SCREEN.bottom


# -- return to the resting place ----------------------------------------------------


def test_return_home_rolls_back(rig: Rig) -> None:
    rig.overlay.set_movement(True)
    rig.explore()
    rig.until_stopped()
    away = rig.pos
    if away == HOME:  # this seed rolled back by itself; move off home first
        rig.overlay.move(HOME.x - 200, HOME.y)
    assert rig.overlay.return_home()
    assert rig.overlay.locomotion.purpose == TRIP_RETURN
    rig.until_stopped()
    assert rig.pos == HOME


def test_return_home_works_while_stationary_and_jumps_when_paused(rig: Rig) -> None:
    rig.overlay.move(HOME.x - 300, HOME.y)
    assert rig.overlay.return_home()  # a user command: allowed in stationary mode
    rig.until_stopped()
    assert rig.pos == HOME
    rig.overlay.move(HOME.x - 300, HOME.y)
    rig.model.set_paused(True)
    rig.overlay.set_animating(False)
    assert rig.overlay.return_home()
    assert rig.pos == HOME and not rig.overlay.locomotion.moving  # placed directly


def test_return_home_across_rows_places_directly(rig: Rig) -> None:
    rig.overlay.move(200, 300)
    assert rig.overlay.return_home()
    assert rig.pos == HOME and not rig.overlay.locomotion.moving


# -- never takes focus, never fakes input --------------------------------------------


def test_moving_never_activates_or_focuses(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object) -> None:
        raise AssertionError("movement must never activate or raise the window")

    for name in ("activateWindow", "raise_", "setFocus"):
        monkeypatch.setattr(rig.overlay, name, refuse)
    # (The offscreen platform marks any shown window active, so compare.)
    active_before = rig.overlay.isActiveWindow()
    rig.overlay.set_movement(True)
    rig.explore()
    rig.until_stopped()
    rig.overlay.return_home()
    rig.until_stopped()
    assert rig.overlay.isActiveWindow() == active_before
    assert QApplication.focusWidget() is None
    flags = rig.overlay.windowFlags()
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus


def test_size_constant_is_the_window(rig: Rig) -> None:
    assert rig.overlay.locomotion.size == Size(rig.overlay.width(), rig.overlay.height())
