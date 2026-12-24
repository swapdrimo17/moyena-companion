"""FOLD's walks in the app's window: the still strip she walks in, the hand
that takes her off it, the menu, the settings, and when she must not walk."""

from __future__ import annotations

import gc
import itertools
import os
import random
import time
import weakref
from collections.abc import Iterator

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from moyena import config as cfg
from moyena.app import create_qt_app
from moyena.appearance.skins import SKINS
from moyena.character.fold.activities import catalogue_for
from moyena.character.fold.actor import Actor, Cue
from moyena.character.fold.stroll import Ground, Stroll, plan_crossing
from moyena.character.movement import Point, Rect, Size
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.state.schema import ActivityState
from moyena.ui.fold_painter import FoldPainter
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.stage import Stage


@pytest.fixture(scope="module")
def qt() -> Iterator[None]:
    create_qt_app([])
    yield


class Desk:
    """Her window on a clock that the test turns."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, skin: str = "fold") -> None:
        self.now = 5000.0
        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        self.model = CharacterModel(EventBus(), clock=lambda: self.now, ambient=True, seed=3)
        self.model.set_catalogue(catalogue_for(SKINS[skin]))
        self.renderer = CharacterRenderer(SKINS[skin], seed=3)
        self.window = OverlayWindow(
            self.model, self.renderer, height=120, idle_fps=24, active_fps=60
        )
        monkeypatch.setattr(self.window, "is_exposed", lambda: True)
        self.window.show()
        self.window.place(Point(60, 500))
        self.window.set_animating(True)
        self.run(0.2)

    @property
    def stage(self) -> Stage | None:
        return self.window._stage

    def run(self, seconds: float) -> None:
        """Only turns the clock and the event loop: whatever must be painted,
        her window has to ask for itself."""
        for _ in range(round(seconds * 60)):
            self.now += 1 / 60
            self.window._on_frame()
            QApplication.processEvents()

    def mouse(
        self,
        kind: QEvent.Type,
        x: float,
        y: float,
        button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    ) -> None:
        stage = self.stage or self._held
        assert stage is not None
        self._held = stage
        up = kind is QEvent.Type.MouseButtonRelease
        held = Qt.MouseButton.NoButton if up else button
        event = QMouseEvent(
            kind,
            QPointF(x - stage.x(), y - stage.y()),
            QPointF(x, y),
            button,
            held,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(stage, event)

    _held: Stage | None = None


@pytest.fixture
def desk(qt: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    d = Desk(monkeypatch)
    yield d
    d.window.shutdown()


def test_the_strip_stays_still_while_she_walks(desk: Desk) -> None:
    assert desk.window.take_a_walk()
    stage = desk.stage
    assert stage is not None and stage.isVisible()
    spot, x = stage.geometry(), desk.window.x()
    desk.run(6.0)
    assert desk.stage is stage and stage.geometry() == spot
    assert desk.window.x() > x + 60  # her own window goes along, for the bubble
    assert desk.window.grab().toImage().pixelColor(69, 60).alpha() == 0  # and is empty


def test_she_is_never_missing_nor_left_behind(desk: Desk) -> None:
    """At both ends of a walk one frame shows her in both windows, not in none."""
    window = desk.window

    def ink(widget: OverlayWindow | Stage) -> bool:
        image = widget.grab().toImage()
        return any(
            image.pixelColor(x, y).alpha() > 200
            for x in range(0, image.width(), 6)
            for y in range(0, image.height(), 6)
        )

    assert window.take_a_walk() and desk.stage is not None
    assert ink(window) or ink(desk.stage)
    desk.run(2.0)
    window.locomotion.settle(desk.now)
    for _ in range(600):
        stage = desk.stage
        desk.run(1 / 60)
        if desk.stage is None:
            assert stage is not None and stage.isVisible()
            assert ink(window)
            break
    QTest.qWait(120)
    assert not isValid(stage)


def test_a_click_on_her_stops_the_walk(desk: Desk) -> None:
    clicks: list[bool] = []
    desk.window.clicked.connect(lambda: clicks.append(True))
    desk.window.take_a_walk()
    desk.run(4.0)
    x, y = desk.window.x() + desk.window.width() / 2, desk.window.y() + 60.0
    desk.mouse(QEvent.Type.MouseButtonPress, x, y)
    assert not desk.window.locomotion.moving and desk.stage is None
    desk.mouse(QEvent.Type.MouseButtonRelease, x, y)
    assert clicks == [True]


def test_she_can_be_picked_up_from_the_strip(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    here = desk.window.x()
    x, y = here + desk.window.width() / 2, desk.window.y() + 60.0
    desk.mouse(QEvent.Type.MouseButtonPress, x, y)
    desk.mouse(QEvent.Type.MouseMove, x + 60, y - 40)
    assert desk.model.state is S.DRAGGING
    assert abs(desk.window.x() - here - 60) <= 1
    desk.mouse(QEvent.Type.MouseButtonRelease, x + 60, y - 40)
    assert desk.model.state is not S.DRAGGING
    assert desk.window.locomotion.home == Point(desk.window.x(), desk.window.y())


def test_a_press_beside_her_is_not_taken(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(3.0)
    desk.mouse(QEvent.Type.MouseButtonPress, desk.window.x() + 400.0, desk.window.y() + 60.0)
    assert desk.window.locomotion.moving


def test_a_word_to_her_ends_the_walk_on_her_feet(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    desk.model.click()
    desk.window.sync()
    assert desk.window.locomotion.purpose == "settle" and desk.stage is not None
    desk.run(4.0)
    assert not desk.window.locomotion.moving and desk.stage is None


def test_hiding_her_takes_the_strip_away(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(2.0)
    stage = desk.stage
    desk.window.hide()
    desk.window.set_animating(False)
    assert stage is not None and desk.stage is None and not stage.isVisible()


def test_the_whole_way_and_home(desk: Desk) -> None:
    assert desk.window.take_a_walk()
    trip = desk.window.locomotion.trip
    assert isinstance(trip, Stroll)
    desk.run(trip.end - desk.now + 0.2)
    assert not desk.window.locomotion.moving
    assert abs(desk.window.x() - 60) <= 1 and desk.stage is None


def test_reduce_motion_keeps_her_where_she_is(desk: Desk) -> None:
    desk.renderer.set_motion_preferences(reduced=True)
    assert not desk.window.take_a_walk()
    assert desk.stage is None and not desk.window.locomotion.moving


def test_only_a_character_with_legs_walks(qt: None, monkeypatch: pytest.MonkeyPatch) -> None:
    d = Desk(monkeypatch, "jelly_mochi")
    assert not d.window.take_a_walk() and d.stage is None
    d.window.shutdown()


def test_another_appearance_ends_the_walk(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(2.0)
    desk.renderer.set_skin(SKINS["jelly_mochi"])
    desk.window.fit_skin()
    assert desk.stage is None and desk.window.locomotion.walks is None


def test_roaming_reaches_the_whole_screen() -> None:
    mv = cfg.MovementSettings(mode="wander")
    assert mv.explores and mv.reach == 1.0
    assert cfg.MovementSettings(mode="explore").reach == cfg.MovementSettings().range_fraction
    assert not cfg.MovementSettings().explores


# -- found in review --------------------------------------------------------------------


def test_her_own_window_empties_by_itself(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(0.5)
    assert desk.window._blank
    desk.window.locomotion.settle(desk.now)
    desk.run(6.0)
    assert desk.stage is None and not desk.window._blank


def test_the_button_comes_up_on_a_strip_nobody_holds(desk: Desk) -> None:
    """The press ends the walk, and with it the window's hold on the strip."""
    clicks: list[bool] = []
    desk.window.clicked.connect(lambda: clicks.append(True))
    desk.window.take_a_walk()
    desk.run(4.0)
    x, y = desk.window.x() + desk.window.width() / 2, desk.window.y() + 60.0
    desk.mouse(QEvent.Type.MouseButtonPress, x, y)
    ref, desk._held = weakref.ref(desk._held), None
    gc.collect()
    QTest.qWait(120)
    strip = ref()
    assert strip is not None and strip.isVisible() and strip.empty
    desk._held = strip
    desk.mouse(QEvent.Type.MouseButtonRelease, x, y)
    assert clicks == [True] and desk.window._press_global is None


def test_a_second_button_does_not_lose_the_first(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    x, y = desk.window.x() + desk.window.width() / 2, desk.window.y() + 60.0
    desk.mouse(QEvent.Type.MouseButtonPress, x, y)
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        desk.mouse(kind, x, y, Qt.MouseButton.RightButton)
    desk.mouse(QEvent.Type.MouseButtonRelease, x, y)
    assert desk.window._press_global is None


def test_a_pause_on_the_way_leaves_no_strip(desk: Desk) -> None:
    """The frame timer stops with the walk; the strip goes all the same."""
    desk.window.take_a_walk()
    desk.run(3.0)
    strip = desk.stage
    desk.window.set_animating(False)
    while desk.window.locomotion.moving:
        desk.run(1 / 60)
    assert not desk.window.frame_timer_active
    QTest.qWait(120)
    assert strip is not None and not isValid(strip)


def test_back_home_from_a_step_away(desk: Desk) -> None:
    """Too near to walk: she is put there, and does not freeze on the strip."""
    desk.window.take_a_walk()
    desk.run(1.4)
    assert desk.window.return_home()
    desk.run(5.0)
    assert desk.stage is None and not desk.window._blank
    assert abs(desk.window.x() - 60) <= 1 and not desk.window.locomotion.moving


def test_quiet_mode_ends_a_walk_she_was_asked_for(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    desk.model.set_context(quiet=True)
    desk.window.sync()
    assert desk.window.locomotion.purpose == "settle"


def test_asked_in_quiet_mode_she_goes(desk: Desk) -> None:
    desk.model.set_context(quiet=True)
    assert desk.window.take_a_walk()
    desk.run(4.0)
    assert desk.window.locomotion.purpose == "cross"


def test_typing_does_not_call_her_back(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    desk.model.set_context(activity=ActivityState.ACTIVE)
    desk.window.sync()
    assert desk.window.locomotion.purpose == "cross"


def test_reduce_motion_on_the_way_stops_her_at_once(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(4.0)
    desk.renderer.set_motion_preferences(reduced=True)
    desk.run(1 / 60)
    x = desk.window.x()
    desk.run(1.0)
    assert desk.stage is None and desk.window.x() == x


def test_no_clip_begins_while_she_crosses(desk: Desk) -> None:
    desk.window.take_a_walk()
    trip = desk.window.locomotion.trip
    assert trip is not None
    desk.run(1.0)
    key = desk.model.revision
    desk.run(min(trip.end - desk.now - 1.0, 30.0))
    assert desk.model.revision == key


def test_one_moment_in_both_windows(desk: Desk) -> None:
    """Painting twice does not move her on twice."""
    desk.window.take_a_walk()
    desk.run(2.0)
    stage = desk.stage
    assert stage is not None
    first = stage.grab().toImage()
    assert stage.grab().toImage() == first


@pytest.mark.parametrize("since", [0.0, 0.62])
def test_nothing_pops_as_she_turns(qt: None, since: float) -> None:
    """Pictures a two-hundredth of a second apart: what goes behind her, or
    comes round the side of her head, does so bit by bit."""
    ground = Ground(
        Point(60, 500), Point(60, 500), Size(166, 180), Rect(0, 0, 1280, 800), 180 / 208
    )
    walk = plan_crossing(ground, now=0.0, rng=random.Random(4), purpose="cross")
    assert walk is not None
    actor, painter, shots = Actor(4), FoldPainter(), []
    for i in range(round((since + 0.6) * 200)):
        t = i / 200
        frame = actor.frame(Cue(t=t, state=S.IDLE, key=0, stride=walk.at(t)))
        if t < since:
            continue
        image = QImage(166, 180, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        p = QPainter(image)
        painter.draw(p, 166, 180, frame)
        p.end()
        pixels = np.frombuffer(image.constBits(), np.uint8).reshape(180, 166, 4)[..., :3]
        shots.append(pixels.astype(np.int16))
    changed = [int((np.abs(b - a).max(axis=2) > 60).sum()) for a, b in itertools.pairwise(shots)]
    assert max(changed) < 3 * sorted(changed)[len(changed) // 2] + 90, changed


def test_one_picture_for_each_frame(desk: Desk) -> None:
    desk.window.take_a_walk()
    desk.run(3.0)
    stage = desk.stage
    assert stage is not None
    before = stage.frames
    desk.run(1.0)
    assert 58 <= stage.frames - before <= 62
