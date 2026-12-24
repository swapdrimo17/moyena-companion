"""FOLD on screen: her painter, her window, her frame rates and her place in
the appearance menu."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.appearance.expressions import Expression
from moyena.appearance.skins import SKINS
from moyena.character.ambient import AmbientView
from moyena.character.fold.activities import FOLD_CATALOGUE, SCORES
from moyena.character.fold.actor import Actor, Cue
from moyena.character.fold.pose import GROUND, FoldFrame
from moyena.character.movement import Point
from moyena.character.reactions import CharacterReactions
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import Awareness
from moyena.core.events import CharacterState as S
from moyena.dialogue.feedback import Reply
from moyena.ui.fold_painter import FOOT, SPAN, FoldPainter, rest_frame
from moyena.ui.overlay import SLOW_FPS, OverlayWindow
from moyena.ui.renderer import CharacterRenderer

W, H = 138, 150  # her window at the default height of 120
RECORDS = {b.id: b for b in FOLD_CATALOGUE}


@pytest.fixture(scope="module")
def qt() -> Iterator[None]:
    create_qt_app([])
    yield


def drawn(painter: FoldPainter, frame: FoldFrame, *, pad: int = 0, dpr: int = 1) -> QImage:
    image = QImage((W + 2 * pad) * dpr, (H + 2 * pad) * dpr, QImage.Format.Format_ARGB32)
    image.setDevicePixelRatio(dpr)
    image.fill(0)
    p = QPainter(image)
    p.translate(pad, pad)
    painter.draw(p, W, H, frame)
    p.end()
    return image


def ink_outside(image: QImage, pad: int) -> int:
    inside = range(pad, pad + W), range(pad, pad + H)
    return sum(
        image.pixelColor(x, y).alpha() > 12
        for y in range(image.height())
        for x in range(image.width())
        if x not in inside[0] or y not in inside[1]
    )


# -- the painter -----------------------------------------------------------------------


def test_she_has_her_colours_and_a_transparent_background(qt: None) -> None:
    image = drawn(FoldPainter(), rest_frame(), dpr=2)
    for x, y in ((0, 0), (2 * W - 1, 0), (4, H)):
        assert image.pixelColor(x, y).alpha() == 0
    k = 2 * H / SPAN

    def near(x: float, y: float) -> tuple[int, int, int]:
        """The mean colour of a small square (the paper has a grain)."""
        cx, cy = round(W + x * k), round(2 * H - (GROUND + FOOT - y) * k)
        some = [image.pixelColor(cx + i, cy + j) for i in range(-3, 4) for j in range(-3, 4)]
        n = len(some)
        return (
            sum(c.red() for c in some) // n,
            sum(c.green() for c in some) // n,
            sum(c.blue() for c in some) // n,
        )

    r, g, b = near(-10.0, 98.0)  # the display: warm cream
    assert r > 225 and r > g > b > 170
    r, g, b = near(42.0, 78.0)  # the panel: sage
    assert g > r + 15 and g > 80
    r, g, b = near(-16.0, 152.0)  # the body: charcoal
    assert max(r, g, b) < 100


@pytest.mark.parametrize("behaviour", sorted(SCORES))
def test_nothing_is_cut_off_by_the_window(qt: None, behaviour: str) -> None:
    painter, pad = FoldPainter(), 20
    length = sum(RECORDS[behaviour].duration) / 2
    for seed in (1, 2):
        actor = Actor(seed)
        for i in range(round(length * 30)):
            view = AmbientView(behaviour, i / (length * 30), False, length)
            frame = actor.frame(Cue(t=i / 30, state=S.IDLE, key=1, ambient=view))
            if i % 5 == 0:
                assert ink_outside(drawn(painter, frame, pad=pad), pad) == 0, (seed, i / 30)


def test_paper_is_cut_once_and_then_only_placed(qt: None) -> None:
    painter = FoldPainter()
    first = painter.pieces(1.5)
    drawn(painter, rest_frame())
    drawn(painter, rest_frame())
    scale = H / SPAN
    assert painter.pieces(scale) is painter.pieces(scale)
    assert painter.pieces(scale) is not first
    cost = sum(p.pixmap.width() * p.pixmap.height() * 4 for p in painter.pieces(2 * scale).values())
    assert cost < 3_000_000  # bytes, at Retina


def test_every_look_is_a_different_picture(qt: None) -> None:
    painter, images = FoldPainter(), []
    for expression in Expression:
        actor = Actor(1)
        for i in range(60):
            cue = Cue(t=i / 30, state=S.CONVERSING, key=1, expression=expression)
            frame = actor.frame(cue)
        images.append(drawn(painter, frame))
    for i, a in enumerate(images):
        assert all(a != b for b in images[i + 1 :])


# -- the window ---------------------------------------------------------------------------


@pytest.fixture
def window(qt: None) -> Iterator[OverlayWindow]:
    model = CharacterModel(EventBus(), ambient=True, seed=4)
    model.set_catalogue(FOLD_CATALOGUE)
    w = OverlayWindow(
        model, CharacterRenderer(SKINS["fold"], seed=2), height=120, idle_fps=24, active_fps=60
    )
    w.place(Point(300, 300))
    w.show()
    w.is_exposed = lambda: True  # type: ignore[method-assign]
    w.set_animating(True)
    yield w
    w.shutdown()


def frames(w: OverlayWindow, n: int) -> None:
    for _ in range(n):
        w.grab()
        w._on_frame()


def interval(w: OverlayWindow) -> int:
    assert w.frame_timer_active
    return w._frame_timer.interval()


def test_the_window_draws_as_often_as_she_needs(window: OverlayWindow) -> None:
    frames(window, 3)
    assert interval(window) == round(1000 / 24)
    assert window._model.click()
    window.sync()
    assert interval(window) == round(1000 / 60)
    window._model.dismiss_suggestion()


def test_quiet_mode_draws_a_breath_slowly(window: OverlayWindow) -> None:
    window._model.set_context(quiet=True)
    window.sync()
    seen = set()
    for _ in range(40):
        frames(window, 1)
        seen.add(interval(window))
        time.sleep(0.01)
    assert round(1000 / SLOW_FPS) in seen


def test_a_pause_stops_every_timer_once_she_has_sat_down(window: OverlayWindow) -> None:
    frames(window, 2)
    window._model.set_paused(True)
    window.set_animating(False)
    assert not window.frame_timer_active and window.settle_timer_active
    window._on_frame()  # a frame already on its way starts nothing again
    assert not window.frame_timer_active
    window._settle_until = 0.0
    window._settle_frame()
    window._settle_timer.stop()
    assert not window.settle_timer_active


def press(w: OverlayWindow, at: QPointF) -> None:
    w.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            at,
            w.mapToGlobal(at),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )


def test_a_press_is_answered_before_the_button_is_let_go(window: OverlayWindow) -> None:
    frames(window, 3)
    fold = window._renderer.fold
    assert fold is not None
    assert fold.actor.frame_shown is not None
    before = fold.actor.frame_shown.eye_scale
    press(window, QPointF(W / 2, H / 2))
    window.grab()
    assert window._model.state is S.IDLE  # not a click yet
    assert fold.actor.frame_shown.eye_scale > before + 0.1
    window._on_frame()
    assert interval(window) == round(1000 / 60)


def test_a_press_beside_her_is_not_hers(window: OverlayWindow) -> None:
    press(window, QPointF(2.0, 2.0))
    assert window._press_global is None


def test_a_new_look_keeps_her_feet_and_her_place(window: OverlayWindow) -> None:
    foot = window.x() + window.width() / 2, window.y() + window.height()
    window._renderer.set_skin(SKINS["jelly_mochi"])
    window.fit_skin()
    assert (window.width(), window.height()) == (102, 120)
    assert (window.x() + 51, window.y() + 120) == foot
    home = window.locomotion.home
    assert home is not None and (home.x, home.y) == (window.x(), window.y())
    window._renderer.set_skin(SKINS["fold"])
    window.fit_skin()
    assert (window.width(), window.height()) == (W, H)
    assert (window.x() + W / 2, window.y() + H) == foot
    assert (window.locomotion.size.width, window.locomotion.size.height) == (W, H)


def test_a_look_that_does_not_fit_is_undone_without_a_trace(window: OverlayWindow) -> None:
    window._renderer.set_skin(SKINS["jelly_mochi"])
    window.fit_skin()
    area = window.screen().availableGeometry()
    for corner in (Point(area.x(), area.y()), Point(area.right() - 101, area.y())):
        window.place(corner)
        start = window.pos()
        for skin in ("fold", "jelly_mochi", "fold", "jelly_mochi"):
            window._renderer.set_skin(SKINS[skin])
            window.fit_skin()
            assert area.contains(window.geometry())
        assert window.pos() == start
        assert window.locomotion.home == Point(start.x(), start.y())


def test_with_reduce_motion_she_does_not_travel(window: OverlayWindow) -> None:
    window.set_movement(True, 0.5)
    window._model.set_movement("more")
    window._renderer.set_motion_preferences(reduced=True)
    assert window._model.preview("explore")
    window.sync()
    assert not window.locomotion.moving
    window._renderer.set_motion_preferences(reduced=False)
    assert window._model.preview("explore")
    window.sync()
    assert window.locomotion.moving


def test_a_paused_character_is_painted_once_for_each_later_change(window: OverlayWindow) -> None:
    window._model.set_paused(True)
    window.set_animating(False)
    window._settle_timer.stop()  # as when it has run out
    for _ in range(3):
        window.sync()
        assert not window.settle_timer_active
    window._model.set_paused(False)
    window.set_animating(True)
    window._model.set_paused(True)
    window.set_animating(False)
    assert window.settle_timer_active


def test_an_answer_painted_late_is_still_answered(qt: None) -> None:
    clock = [0.0]
    renderer = CharacterRenderer(SKINS["fold"], seed=1)
    renderer.reactions = CharacterReactions(lambda: clock[0])
    image = QImage(W, H, QImage.Format.Format_ARGB32)

    def paint(state: S, key: int) -> None:
        p = QPainter(image)
        renderer.paint(p, W, H, state, t=clock[0], key=key)
        p.end()

    paint(S.CONVERSING, 1)
    renderer.reactions.answered(Reply.STILL_WORKING)
    clock[0] = 0.9  # something held the main thread up: the reaction itself is over
    paint(S.REACTING, 2)
    assert renderer.fold is not None and renderer.fold.actor.performing == "nod"
    clock[0] = 1.0
    paint(S.REACTING, 2)
    assert renderer.fold.actor.performing == "nod"  # once


def test_clicks_land_on_her_body(qt: None) -> None:
    renderer = CharacterRenderer(SKINS["fold"])
    body, hit = renderer.body_rect(W, H), renderer.hit_rect(W, H)
    assert hit.contains(body) and hit.top() >= 0.0 and hit.left() >= 0.0
    image = drawn(FoldPainter(), rest_frame())
    ink = [
        (x, y) for y in range(H) for x in range(W) if image.pixelColor(x, y).alpha() > 200
    ]  # solid paper, not the shadow
    assert all(hit.contains(QPointF(x, y)) for x, y in ink)


# -- in the app -----------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_fold_and_mochi_change_places_from_the_menu(app: MoyenaApp) -> None:
    assert app.renderer.skin.id == "fold" and "fold_page_turn" in app.model.behaviours
    app.menu.skin_actions["jelly_mochi"].trigger()
    assert app.renderer.fold is None and app.renderer.pace is None
    assert "fold_page_turn" not in app.model.behaviours and "tea" in app.model.behaviours
    assert app.overlay.height() == app.config.height
    assert cfg.load(app.config_path).character.skin == "jelly_mochi"
    app.menu.skin_actions["fold"].trigger()
    assert app.renderer.fold is not None and "tea" not in app.model.behaviours
    assert app.overlay.height() == round(1.25 * app.config.height)


def test_the_saved_place_belongs_to_the_window_that_is_saved(app: MoyenaApp) -> None:
    app.set_skin("jelly_mochi")
    app.overlay.place(Point(200, 200))
    app._on_moved(app.overlay.pos())
    app.set_skin("fold")
    saved = cfg.load(app.config_path).position
    assert saved == Point(app.overlay.x(), app.overlay.y()) != Point(200, 200)


def test_a_saved_mochi_stays_mochi(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config().with_character(skin="jelly_mochi"), path)
    a = MoyenaApp(create_qt_app([]), path)
    try:
        assert a.renderer.skin.id == "jelly_mochi" and a.renderer.fold is None
        assert "tea" in a.model.behaviours
    finally:
        a.lifecycle.stop()


def test_the_camera_light_shows_with_fold_too(qt: None) -> None:
    def picture(awareness: Awareness) -> QImage:
        image = QImage(W, H, QImage.Format.Format_ARGB32)
        image.fill(0)
        p = QPainter(image)
        renderer = CharacterRenderer(SKINS["fold"], seed=1)
        renderer.paint(p, W, H, S.IDLE, t=0.0, awareness=awareness, key=1)
        p.end()
        return image

    r = max(3.5, H * 0.045)
    at = round(W - r - 2), round(r + 2)
    assert picture(Awareness.OFF).pixelColor(*at).alpha() == 0
    light = picture(Awareness.WATCHING).pixelColor(*at)
    assert light.alpha() == 255 and light.green() > light.red()
