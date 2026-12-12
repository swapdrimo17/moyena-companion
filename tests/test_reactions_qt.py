"""Phase 5C.2 reactions in the real renderer and overlay window: what is
drawn, where clicks land, and when the overlay repaints.

Most tests share one fake clock between the model, the overlay and the
reactions, and run the frame callback by hand, so every run is the same.
The last ones run the real event loop and count paints."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication, QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.app import create_qt_app
from moyena.appearance.expressions import Expression
from moyena.appearance.skins import SKINS
from moyena.character.movement import Point, Rect
from moyena.character.reactions import (
    FADE_SECONDS,
    CharacterReactions,
    Motion,
    ReactionKind,
    duration,
)
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import Reply
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from tests.conftest import FakeClock

S = CharacterState
K = ReactionKind
DT = 1.0 / 60.0
W, H = 102, 120
SCREEN = Rect(0, 25, 1440, 875)


class FakeTime:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock

    def monotonic(self) -> float:
        return self.clock.now


def image(scale: float = 1.0) -> QImage:
    img = QImage(round(W * scale), round(H * scale), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    return img


def paint(
    renderer: CharacterRenderer, state: S, t: float, key: int, progress: float = 0.0
) -> QImage:
    img = image()
    p = QPainter(img)
    try:
        renderer.paint(p, W, H, state, t=t, reaction_progress=progress, key=key)
    finally:
        p.end()
    return img


# -- the renderer ----------------------------------------------------------------------


@pytest.fixture
def qt() -> None:
    create_qt_app([])


def make_renderer(clock: FakeClock, skin: str = "jelly_mochi") -> CharacterRenderer:
    r = CharacterRenderer(SKINS[skin], seed=3)
    r.reactions = CharacterReactions(clock)
    return r


def test_nothing_changes_when_no_reaction_plays(qt: None) -> None:
    """A renderer whose reaction has ended draws exactly what one that never
    played draws, frame for frame."""
    clock_a, clock_b = FakeClock(), FakeClock()
    a, b = make_renderer(clock_a), make_renderer(clock_b)
    b.reactions.play(K.WIND_UP)
    clock_b.advance(1.0)
    for i in range(30):
        t = 10.0 + i * 0.07
        state = S.CHECKING_IN if i < 15 else S.IDLE
        key = 1 if i < 15 else 2
        assert paint(a, state, t, key) == paint(b, state, t, key)
    assert a.pose_drawn == b.pose_drawn


def test_a_reaction_is_drawn_and_then_gone(qt: None) -> None:
    clock = FakeClock()
    r = make_renderer(clock)
    rest = paint(r, S.CHECKING_IN, 10.0, 1)
    r.reactions.play(K.WIND_UP)
    clock.advance(0.14)
    wound = paint(r, S.CHECKING_IN, 10.0, 1)
    assert wound != rest
    assert r.pose_drawn is not None and r.pose_drawn.squash > 1.04
    clock.advance(1.0)
    assert paint(r, S.CHECKING_IN, 10.0, 1) == rest


def test_no_reaction_over_a_drag_or_sleep(qt: None) -> None:
    clock = FakeClock()
    plain, r = make_renderer(FakeClock()), make_renderer(clock)
    r.reactions.play(K.WIND_UP)
    clock.advance(0.14)
    for state in (S.DRAGGING, S.SLEEPING):
        assert paint(r, state, 10.0, 7) == paint(plain, state, 10.0, 7)


def test_an_answer_replaces_the_click_hop_until_its_reacting_ends(qt: None) -> None:
    clock = FakeClock()
    r = make_renderer(clock)
    paint(r, S.CHECKING_IN, 10.0, 1)
    r.reactions.answered(Reply.STILL_WORKING)
    t = 10.0
    for _ in range(round(1.2 / DT)):  # the whole REACTING that follows the answer
        clock.advance(DT)
        t += DT
        progress = min((t - 10.0) / 1.2, 1.0)
        paint(r, S.REACTING, t, 2, progress)
        assert r.pose_drawn is not None
        assert r.pose_drawn.lift == 0.0  # never the click's hop
        assert r.pose_drawn.squash <= 1.07
    # A click during it plays the click's own hop again (after the pose blend).
    clock.advance(DT)
    paint(r, S.REACTING, t + 0.01, 3, 0.0)
    paint(r, S.REACTING, t + 0.3, 3, 0.25)
    assert r.pose_drawn is not None and r.pose_drawn.lift > 0.05


def sweep(
    r: CharacterRenderer, clock: FakeClock, state: S, kind: ReactionKind
) -> list[tuple[float, float, float]]:
    """Body rectangles (left, right, top) drawn through a whole reaction.
    An answer's REACTING follows the check-in it answered."""
    out = []
    t = 50.0
    paint(r, S.CHECKING_IN if state is S.REACTING else state, t, 1)
    r.reactions.play(kind)
    for _ in range(round(0.7 / 0.005)):
        clock.advance(0.005)
        t += 0.005
        paint(r, state, t, 2)
        assert r.pose_drawn is not None
        body = r._body(W, H, r.pose_drawn)
        out.append((body.left(), body.right(), body.top()))
    return out


@pytest.mark.parametrize("skin", ["jelly_mochi", "classic"])
@pytest.mark.parametrize("motion", list(Motion))
def test_the_click_area_covers_the_body_through_every_reaction(
    qt: None, skin: str, motion: Motion
) -> None:
    """The bubble keeps clear of ``hit_rect``, so the body must stay inside
    it while it squashes and hops, over the widest offer sway."""
    for state, kind in [
        (S.SUGGESTING_BREAK, K.WIND_UP),
        (S.CHECKING_IN, K.WIND_UP),
        (S.REACTING, K.HAPPY_HOP),
        (S.REACTING, K.NOD),
        (S.REACTING, K.SETTLE),
    ]:
        clock = FakeClock()
        r = make_renderer(clock, skin)
        r.set_motion_preferences(calm=motion is Motion.CALM, reduced=motion is Motion.REDUCED)
        hit = r.hit_rect(W, H)
        for left, right, top in sweep(r, clock, state, kind):
            assert hit.left() <= left + 1e-6 and right <= hit.right() + 1e-6
            assert hit.top() <= top


def test_the_drawn_pixels_stay_inside_the_click_area(qt: None) -> None:
    """At the widest moment of the wind-up (over the widest sway), the
    jelly's pixels are inside ``hit_rect`` at the sides. (A neutral face:
    an expression's accent mark, such as the break offer's sweat drop, may
    sit outside the body at rest too.)"""
    import numpy as np  # noqa: PLC0415

    clock = FakeClock()
    r = make_renderer(clock)
    r.speech_expression = Expression.NEUTRAL
    t = 0.75  # SUGGESTING_BREAK's sway is at its widest
    paint(r, S.SUGGESTING_BREAK, t, 1)
    r.reactions.play(K.WIND_UP)
    clock.advance(0.14)
    scale = 4.0
    img = image(scale)
    p = QPainter(img)
    p.scale(scale, scale)
    r.paint(p, W, H, S.SUGGESTING_BREAK, t=t, key=1)
    p.end()
    bits = img.constBits()
    alpha = np.frombuffer(bits, np.uint8).reshape(img.height(), img.width(), 4)[:, :, 3]
    cols = np.where((alpha > 40).any(axis=0))[0]
    hit = r.hit_rect(W, H)
    assert cols.min() / scale >= hit.left() - 0.5
    assert (cols.max() + 1) / scale <= hit.right() + 0.5


def test_reduced_motion_shortens_expression_changes() -> None:
    r = CharacterRenderer()
    normal = r.expressions.duration
    r.set_motion_preferences(reduced=True)
    assert r.expressions.duration <= 0.12
    r.set_motion_preferences(calm=True)  # reduced stays
    assert r.expressions.duration <= 0.12
    r.set_motion_preferences(reduced=False)
    assert r.expressions.duration == normal


# -- the overlay ---------------------------------------------------------------------------


@dataclass
class Rig:
    clock: FakeClock
    model: CharacterModel
    overlay: OverlayWindow
    renderer: CharacterRenderer

    @property
    def reactions(self) -> CharacterReactions:
        return self.renderer.reactions

    @property
    def fast(self) -> bool:
        assert self.overlay.frame_timer_active
        return self.overlay._frame_timer.interval() == self.overlay._active_interval

    def frames(self, seconds: float) -> None:
        for _ in range(round(seconds / DT)):
            self.clock.advance(DT)
            self.model.update()
            if self.overlay.frame_timer_active:
                self.overlay._on_frame()


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    create_qt_app([])
    clock = FakeClock(1000.0)
    monkeypatch.setattr(overlay_module, "time", FakeTime(clock))
    monkeypatch.setattr(overlay_module, "available_areas", lambda: [SCREEN])
    monkeypatch.setattr(overlay_module, "primary_area", lambda: SCREEN)
    model = CharacterModel(EventBus(), clock=clock, ambient=False)
    renderer = make_renderer(clock)
    window = OverlayWindow(model, renderer, height=120, idle_fps=24, active_fps=60)
    window.place(Point(600, 500))
    window.show()
    window.set_animating(True)
    for _ in range(5):
        QCoreApplication.processEvents()
    assert window.is_exposed()
    yield Rig(clock, model, window, renderer)
    window.shutdown()


def test_the_overlay_speeds_up_only_while_a_reaction_runs(rig: Rig) -> None:
    assert not rig.fast  # idle rate
    assert rig.reactions.play(K.WIND_UP)
    assert rig.fast
    rig.frames(duration(K.WIND_UP, Motion.NORMAL) - 0.05)
    assert rig.fast
    rig.frames(0.1)
    assert not rig.reactions.active()
    assert not rig.fast  # back to the idle rate by itself
    ticks = rig.overlay.frame_ticks
    rig.frames(1.0)
    assert rig.overlay.frame_ticks - ticks <= 60  # the fake frames run; the rate is idle
    assert rig.overlay._frame_timer.interval() == rig.overlay._idle_interval


def test_a_check_in_with_a_wind_up_then_back_to_its_own_rate(rig: Rig) -> None:
    assert rig.model.check_in()
    rig.overlay.sync()
    assert not rig.fast  # the check-in sways at the idle rate
    rig.reactions.wind_up()
    assert rig.fast
    rig.frames(0.6)
    assert not rig.fast


def test_a_new_reaction_replaces_the_running_one(rig: Rig) -> None:
    rig.reactions.play(K.WIND_UP)
    rig.frames(0.1)
    rig.reactions.play(K.NOD)
    assert rig.reactions.kind is K.NOD
    rig.frames(duration(K.NOD, Motion.NORMAL) + FADE_SECONDS)
    assert not rig.reactions.active() and not rig.fast


def test_pause_stops_a_reaction_cleanly(rig: Rig) -> None:
    rig.reactions.play(K.HAPPY_HOP)
    rig.frames(0.1)
    rig.model.set_paused(True)
    rig.overlay.set_animating(False)
    assert rig.reactions.kind is None
    assert not rig.overlay.frame_timer_active  # only the short settle frames
    rig.clock.advance(FADE_SECONDS + 0.01)
    assert not rig.reactions.active() and rig.reactions.frames() == ()
    assert not rig.reactions.play(K.WIND_UP) or not rig.reactions.active()  # refused while paused


def test_hide_stops_a_reaction_cleanly(rig: Rig) -> None:
    rig.reactions.play(K.WIND_UP)
    rig.frames(0.05)
    rig.overlay.hide()
    rig.overlay.set_animating(False)
    assert rig.reactions.kind is None
    rig.clock.advance(1.0)
    assert not rig.reactions.active()
    rig.overlay.show()
    rig.overlay.set_animating(True)
    assert rig.reactions.frames() == ()


def _mouse(overlay: OverlayWindow, kind: QMouseEvent.Type, local: QPoint) -> None:
    held = Qt.MouseButton.LeftButton
    button = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseMove else held
    buttons = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseButtonRelease else held
    global_pos = QPointF(overlay.mapToGlobal(local))
    event = QMouseEvent(
        kind, QPointF(local), global_pos, button, buttons, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(overlay, event)


def test_a_drag_stops_a_reaction_cleanly(rig: Rig) -> None:
    rig.reactions.play(K.WIND_UP)
    rig.frames(0.1)
    centre = QPoint(rig.overlay.width() // 2, int(rig.overlay.height() * 0.7))
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonPress, centre)
    _mouse(rig.overlay, QMouseEvent.Type.MouseMove, centre + QPoint(40, 0))
    assert rig.model.state is S.DRAGGING
    assert rig.reactions.kind is None
    rig.frames(0.2)
    assert not rig.reactions.active()
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonRelease, centre + QPoint(40, 0))
    assert rig.model.state is S.IDLE
    assert rig.reactions.frames() == ()


# -- the real event loop: paints ------------------------------------------------------------


def run_for(seconds: float) -> None:
    loop = QEventLoop()
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    loop.exec()


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[OverlayWindow, list[float]]]:
    """A real-time overlay that counts its paints."""
    create_qt_app([])
    monkeypatch.setattr(overlay_module, "available_areas", lambda: [SCREEN])
    monkeypatch.setattr(overlay_module, "primary_area", lambda: SCREEN)
    model = CharacterModel(EventBus(), ambient=False)
    renderer = CharacterRenderer(SKINS["jelly_mochi"])
    painted: list[float] = []
    real = renderer.paint

    def counting(*args: object, **kwargs: object) -> None:
        painted.append(time.monotonic())
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(renderer, "paint", counting)
    window = OverlayWindow(model, renderer, height=120, idle_fps=24, active_fps=60)
    window.place(Point(600, 500))
    window.show()
    for _ in range(5):
        QCoreApplication.processEvents()
    yield window, painted
    window.shutdown()


def test_no_paints_in_an_idle_second_after_a_reaction(
    live: tuple[OverlayWindow, list[float]],
) -> None:
    """Paused (no frame timer): a reaction asked for is dropped, the settle
    frames end, and then nothing paints at all."""
    window, painted = live
    window.set_animating(False)
    window._renderer.reactions.play(K.WIND_UP)
    run_for(0.4)
    assert not window.frame_timer_active and not window.settle_timer_active
    painted.clear()
    run_for(1.0)
    assert painted == []


def test_after_a_reaction_the_overlay_paints_at_its_idle_rate(
    live: tuple[OverlayWindow, list[float]],
) -> None:
    window, painted = live
    window.set_animating(True)
    run_for(0.3)
    painted.clear()
    window._renderer.reactions.play(K.HAPPY_HOP)
    run_for(0.56)
    during = len(painted)
    run_for(0.15)
    painted.clear()
    run_for(1.0)
    assert window._frame_timer.interval() == window._idle_interval
    assert during >= 15  # ~60 fps while it ran
    assert len(painted) <= 28  # ~24 fps (idle) afterwards, not 60
