"""Phase 5A: the QPainter backend draws every skin and expression, blinks on
top of any expression, follows the roll, and switches skins at run time.
Also the skin setting in the config and menu, with the camera off.
"""

from __future__ import annotations

import itertools
import logging
import math
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QColor, QImage, QPainter

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.appearance.expressions import FACES, Blinker, Expression
from moyena.appearance.schema import Face
from moyena.appearance.skins import BLOBS, SKINS
from moyena.character.ambient import AmbientView
from moyena.character.pose import Pose
from moyena.core.events import CharacterState as S
from moyena.ui.renderer import CharacterRenderer

W, H = 102, 120  # the normal desktop size: height 120, width 0.85 of it
E = Expression
REST = Pose(0.0, 1.0, "open")


@pytest.fixture(scope="module")
def qt() -> Iterator[None]:
    create_qt_app([])
    yield


def draw(
    renderer: CharacterRenderer, face: Face, pose: Pose = REST, closure: float = 0.0
) -> QImage:
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(236, 239, 244))
    painter = QPainter(image)
    try:
        renderer.draw(painter, W, H, pose, face, closure=closure)
    finally:
        painter.end()
    return image


def differing_pixels(a: QImage, b: QImage, threshold: int = 40) -> int:
    n = 0
    for y in range(H):
        for x in range(W):
            ca, cb = a.pixelColor(x, y), b.pixelColor(x, y)
            d = abs(ca.red() - cb.red()) + abs(ca.green() - cb.green()) + abs(ca.blue() - cb.blue())
            n += d > threshold
    return n


@pytest.mark.parametrize("skin", BLOBS)
def test_every_skin_draws_every_expression(qt: None, skin: str) -> None:
    renderer = CharacterRenderer(SKINS[skin], seed=1)
    background = QColor(236, 239, 244)
    for e in Expression:
        image = draw(renderer, FACES[e])
        assert image.pixelColor(51, 90) != background, e  # the body is there


@pytest.mark.parametrize("skin", BLOBS)
def test_expressions_are_distinguishable_at_normal_size(qt: None, skin: str) -> None:
    """At 102 x 120 px every pair of expressions differs in a clearly visible
    number of pixels (a proxy for "recognisable"; the preview sheet is the
    human check)."""
    renderer = CharacterRenderer(SKINS[skin], seed=1)
    images = {e: draw(renderer, FACES[e]) for e in Expression}
    worst = min(
        (differing_pixels(images[a], images[b]), a.value, b.value)
        for a, b in itertools.combinations(Expression, 2)
    )
    assert worst[0] >= 150, worst  # measured minimum ~300 (happy vs playful)


def test_blink_closes_the_eyes_over_any_expression(qt: None) -> None:
    renderer = CharacterRenderer(SKINS["classic"], seed=1)
    for e in Expression:
        face = FACES[e]
        open_, shut = draw(renderer, face), draw(renderer, face, closure=1.0)
        if e is E.HAPPY:  # ^ ^ eyes are already arches; a blink barely changes them
            continue
        assert differing_pixels(open_, shut) >= 15, e


@pytest.mark.parametrize("skin", BLOBS)
def test_accent_marks_stay_inside_the_window(qt: None, skin: str) -> None:
    """Marks beside the head stay whole in the window even where the body is
    highest (the top of the click hop, when the "!" shows) or widest (the
    crouch before a hop, with sparkles; asleep, with the z z): drawn into a
    larger image, nothing may land outside the window's area."""
    renderer = CharacterRenderer(SKINS[skin], seed=1)
    pad = 24
    background = QColor(236, 239, 244)
    # rest, the top of the click hop, the crouch before a hop, asleep
    poses = (REST, Pose(0.15, 0.94, "open"), Pose(0.0, 1.07, "open"), Pose(0.0, 1.04, "sleep"))
    for e, pose in itertools.product(Expression, poses):
        image = QImage(W + 2 * pad, H + 2 * pad, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(background)
        painter = QPainter(image)
        try:
            painter.translate(pad, pad)
            renderer.draw(painter, W, H, pose, FACES[e])
        finally:
            painter.end()
        outside = [
            (x - pad, y - pad)
            for y in range(image.height())
            for x in range(image.width())
            if not (pad <= x < pad + W and pad <= y < pad + H)
            and image.pixelColor(x, y) != background
        ]
        assert not outside, (e.value, pose, outside[:5])


def _blink_peak(seed: int, step: float) -> float:
    blinker, t = Blinker(seed), 0.0
    while blinker.closure(t) < 0.95:
        t += step
    return t


def test_a_blink_does_not_wait_for_an_expression_blend(qt: None) -> None:
    """Drive the real paint path. Just before the blinker's first blink, a
    click starts a new expression; at the blink's peak the expression is still
    blending and the eyes are closed anyway."""
    step = 1 / 120
    peak = _blink_peak(7, step)
    renderer = CharacterRenderer(SKINS["jelly_mochi"], seed=7)
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    try:
        t, key, state = 0.0, 1, S.IDLE
        view = AmbientView("breathe", 0.5, False)
        while t < peak - step / 2:
            if state is S.IDLE and t >= peak - 0.05:
                key, state = 2, S.REACTING  # clicked: surprised, blending in
            progress = 0.05 if state is S.REACTING else 0.0
            renderer.paint(
                painter, W, H, state, t=t, reaction_progress=progress, ambient=view, key=key
            )
            t += step
        renderer.paint(painter, W, H, state, t=peak, reaction_progress=0.05, key=key)
    finally:
        painter.end()
    assert renderer.expression is E.SURPRISED
    assert renderer.expressions.remaining(peak) > 0.0  # still blending
    assert renderer.closure >= 0.95  # and the eyes are shut


def test_ambient_blink_clip_closes_the_eyes_smoothly(qt: None) -> None:
    renderer = CharacterRenderer(seed=1)
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    closures = []
    try:
        for i in range(11):
            view = AmbientView("blink", i / 10, False)
            renderer.paint(painter, W, H, S.IDLE, t=100.0 + i * 0.015, ambient=view, key=1)
            closures.append(renderer.closure)
    finally:
        painter.end()
    assert closures[0] < 0.05 and max(closures) > 0.95 and closures[-1] < 0.05


def test_roll_turns_the_body_but_not_the_face(qt: None) -> None:
    for skin in BLOBS:
        renderer = CharacterRenderer(SKINS[skin], seed=1)
        upright = draw(renderer, FACES[E.NEUTRAL])
        rolled = draw(renderer, FACES[E.NEUTRAL], Pose(0.0, 1.0, "open", roll=math.pi * 0.75))
        assert differing_pixels(upright, rolled, threshold=12) > 60, skin  # the body turned
        # The eyes are in the same place: the face stays upright.
        rest = renderer.body_rect(W, H)
        style = SKINS[skin].face
        ey = round(rest.top() + rest.height() * style.eye_height)
        for side in (-1, 1):
            ex = round(rest.center().x() + side * rest.width() * style.eye_spacing / 2)
            assert upright.pixelColor(ex, ey) == rolled.pixelColor(ex, ey), skin


def test_switching_skin_keeps_pose_expression_and_blink_state(qt: None) -> None:
    renderer = CharacterRenderer(seed=3)
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    try:
        renderer.paint(painter, W, H, S.GREETING, t=5.0, reaction_progress=0.3, key=4)
        blinker, expressions = renderer.blinker, renderer.expressions
        before = draw(renderer, FACES[E.HAPPY])
        renderer.set_skin(SKINS["fluffy_puff"])
        assert renderer.skin.id == "fluffy_puff"
        assert renderer.blinker is blinker and renderer.expressions is expressions
        assert renderer.expression is E.HAPPY
        assert differing_pixels(before, draw(renderer, FACES[E.HAPPY])) > 200
        renderer.paint(painter, W, H, S.GREETING, t=5.02, reaction_progress=0.31, key=4)
    finally:
        painter.end()
    assert renderer.body_rect(W, H).width() == pytest.approx(W * SKINS["fluffy_puff"].shape.width)


def test_icons_do_not_touch_the_live_layers(qt: None) -> None:
    renderer = CharacterRenderer(seed=2)
    image = QImage(22, 22, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    try:
        renderer.paint(painter, 22, 22, S.REACTING, t=1.0, reaction_progress=0.1)
    finally:
        painter.end()
    assert renderer.expressions.shown is None and renderer.expression is E.NEUTRAL


# -- config and menu ------------------------------------------------------------------


def test_skin_config_defaults_round_trips_and_falls_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "config.toml"
    assert cfg.load(path).character.skin == "fold"  # the maintainer's primary character
    cfg.save(cfg.Config().with_character(skin="cosmic_bubble"), path)
    assert 'skin = "cosmic_bubble"' in path.read_text()
    assert cfg.load(path).character.skin == "cosmic_bubble"
    with caplog.at_level(logging.WARNING):
        for bad in ('"sparkly_unicorn"', "3", "true", '""'):
            path.write_text(f"[character]\nskin = {bad}\n")
            assert cfg.load(path).character.skin == "fold", bad
    assert caplog.text.count("Config skin is not one of") == 4
    assert "sparkly_unicorn" not in caplog.text  # the key is named, never the value


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_menu_switches_and_saves_the_skin_with_the_camera_off(app: MoyenaApp) -> None:
    menu = app.menu
    assert list(menu.skin_actions) == list(SKINS)
    assert menu.skin_actions["fold"].isChecked()
    assert app.renderer.skin.id == "fold"
    assert "prototype" in menu.skin_actions["fluffy_puff"].text()
    assert "prototype" not in menu.skin_actions["fold"].text()
    assert "prototype" not in menu.skin_actions["jelly_mochi"].text()
    assert "prototype" not in menu.skin_actions["classic"].text()
    menu.skin_actions["classic"].trigger()
    assert app.renderer.skin.id == "classic"
    assert menu.skin_actions["classic"].isChecked()
    assert not menu.skin_actions["fold"].isChecked()
    assert cfg.load(app.config_path).character.skin == "classic"
    assert not app.perception.enabled  # the camera was never involved


def test_expressions_follow_the_character_with_the_camera_off(app: MoyenaApp) -> None:
    """Everything works with the camera off (the default): a click shows the
    surprised-then-playful reaction, drawn by the real overlay."""
    app.start()
    for _ in range(5):
        QCoreApplication.processEvents()
    assert not app.perception.enabled
    app.overlay.grab()
    assert app.renderer.expression in (E.NEUTRAL, E.CURIOUS, E.HAPPY, E.PLAYFUL, E.EXCITED)
    assert app.model.click()
    app.overlay.sync()
    app.overlay.grab()
    assert app.renderer.expression in (E.SURPRISED, E.PLAYFUL)
    app.set_skin("cosmic_bubble")
    app.overlay.grab()
    assert app.renderer.skin.id == "cosmic_bubble"
    assert not app.perception.enabled


def test_skin_from_config_reaches_the_renderer(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config().with_character(skin="fluffy_puff"), path)
    a = MoyenaApp(create_qt_app([]), path)
    try:
        assert a.renderer.skin.id == "fluffy_puff"
        assert a.menu.skin_actions["fluffy_puff"].isChecked()
    finally:
        a.lifecycle.stop()
