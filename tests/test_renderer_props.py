"""Props around the character: when the renderer draws them, how an interrupted
one fades, and what Reduce Motion leaves of an activity."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from moyena.character.ambient import AmbientView
from moyena.character.behaviours import ACTIVITIES
from moyena.core.events import CharacterState
from moyena.ui import renderer as renderer_module
from moyena.ui.props import PROP_IDS, draw_prop
from moyena.ui.renderer import PROP_FADE_SECONDS, SETTLE_SECONDS, CharacterRenderer, pose_for

S = CharacterState
W, H = 102, 120
READING = AmbientView("newspaper", 0.4, False)
BREATHING = AmbientView("breathe", 0.0, False)


@pytest.fixture(scope="module")
def qt() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    yield
    del app


class Drawn:
    """Stands in for the artwork and records every call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, painter: QPainter, prop: str, **kw: Any) -> None:
        self.calls.append({"prop": prop, "opacity": painter.opacity(), **kw})
        painter.setOpacity(0.01)  # an artist may leave the painter in any state
        painter.translate(500, 500)


@pytest.fixture
def drawn(qt: None, monkeypatch: pytest.MonkeyPatch) -> Drawn:
    spy = Drawn()
    monkeypatch.setattr(renderer_module, "draw_prop", spy)
    return spy


def paint(
    r: CharacterRenderer,
    t: float,
    ambient: AmbientView | None,
    key: int | None = 1,
    state: S = S.IDLE,
) -> QImage:
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    r.paint(painter, W, H, state, t=t, ambient=ambient, key=key)
    painter.end()
    return image


def test_the_contract_names_the_activities(qt: None) -> None:
    assert PROP_IDS == ACTIVITIES
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    draw_prop(
        painter, "no such prop", body=QRectF(10, 40, 80, 70), width=W, height=H,
        progress=0.5, t=1.0, mirrored=False, look=0.0, layer="front",
    )  # fmt: skip
    painter.end()
    blank = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    blank.fill(0)
    assert image == blank


@pytest.mark.parametrize("key", [1, None], ids=["live", "preview"])
def test_a_prop_is_drawn_behind_and_in_front(drawn: Drawn, key: int | None) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 3.0, AmbientView("ball", 0.4, True), key)
    back, front = drawn.calls
    assert (back["layer"], front["layer"]) == ("back", "front")
    for call in drawn.calls:
        assert (call["prop"], call["progress"], call["t"]) == ("ball", 0.4, 3.0)
        assert call["mirrored"] is True and call["opacity"] == 1.0
        assert (call["width"], call["height"]) == (W, H)
        assert call["look"] == pytest.approx(
            pose_for(S.IDLE, 3.0, 0.0, AmbientView("ball", 0.4, True)).look
        )
        assert call["body"].width() < W


def test_other_clips_and_states_have_no_prop(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 0.0, BREATHING)
    paint(r, 0.1, AmbientView("hop", 0.5, False), key=2)
    for i, state in enumerate(S):
        if state is not S.IDLE:
            paint(r, 1.0 + i, None, key=3 + i, state=state)
    assert drawn.calls == []


@pytest.mark.parametrize("state", [S.REACTING, S.DRAGGING, S.CHECKING_IN, S.SLEEPING, S.IDLE])
def test_an_interrupted_prop_fades_out_quickly(drawn: Drawn, state: S) -> None:
    """A click, a drag, a bubble, a pause or a yielding clip."""
    r = CharacterRenderer(seed=1)
    paint(r, 10.0, READING)
    drawn.calls.clear()
    after = BREATHING if state is S.IDLE else None
    seen = []
    for i in range(1, 13):
        drawn.calls.clear()
        paint(r, 10.0 + i / 60, after, key=2, state=state)
        seen.append([c["opacity"] for c in drawn.calls if c["layer"] == "front"])
    fading = [o[0] for o in seen if o]
    assert len(fading) >= 5 and fading == sorted(fading, reverse=True)
    assert fading[0] > 0.9 and fading[-1] < 0.2
    assert seen[-1] == []  # 0.2 s on, nothing is left
    assert 0.0 < PROP_FADE_SECONDS <= 0.2
    assert PROP_FADE_SECONDS <= SETTLE_SECONDS  # a pause still paints the whole fade


def test_a_fading_prop_stays_as_it_was(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 10.0, READING)
    before = drawn.calls[-1]
    drawn.calls.clear()
    paint(r, 10.05, BREATHING, key=2)
    for name in ("prop", "progress", "t", "mirrored", "look"):
        assert drawn.calls[-1][name] == before[name]


def test_one_prop_gives_way_to_the_next(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 10.0, READING)
    drawn.calls.clear()
    paint(r, 10.05, AmbientView("tea", 0.01, False), key=2)
    front = [(c["prop"], c["opacity"] < 1.0) for c in drawn.calls if c["layer"] == "front"]
    assert front == [("newspaper", True), ("tea", False)]


def test_nothing_reappears_after_being_hidden(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 10.0, READING)
    drawn.calls.clear()
    paint(r, 300.0, BREATHING, key=2)
    paint(r, 300.05, BREATHING, key=2)
    assert drawn.calls == []


def test_icons_leave_the_prop_on_screen_alone(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    paint(r, 10.0, READING)
    drawn.calls.clear()
    paint(r, 0.0, None, key=None)
    assert drawn.calls == []
    paint(r, 10.04, READING)
    assert [c["opacity"] for c in drawn.calls] == [1.0, 1.0]


def test_reduce_motion_shows_a_still_picture(drawn: Drawn) -> None:
    r = CharacterRenderer(seed=1)
    r.set_motion_preferences(reduced=True)
    paint(r, 0.0, BREATHING, key=1)
    calls = []
    for i in range(100):
        drawn.calls.clear()
        paint(r, 5.0 + i / 10, AmbientView("ball", (i + 1) / 101, False), key=2)
        calls.append(drawn.calls[-1])
        pose = r.pose_drawn
        assert pose is not None
        assert (pose.lift, pose.look, pose.look_y, pose.stretch) == (0.0, 0.0, 0.0, 1.0)
        assert abs(pose.squash - 1.0) < 0.02  # breathing only
    assert {(c["progress"], c["t"], c["look"]) for c in calls} == {(0.5, 0.0, 0.0)}
    assert calls[0]["opacity"] == 0.0 and calls[1]["opacity"] < 1.0  # it fades in ...
    assert {c["opacity"] for c in calls[2:]} == {1.0}
    drawn.calls.clear()
    paint(r, 14.95, BREATHING, key=3)
    assert 0.0 < drawn.calls[-1]["opacity"] < 1.0  # ... and out
    r.set_motion_preferences(reduced=False)
    paint(r, 20.0, READING, key=4)
    assert drawn.calls[-1]["progress"] == READING.progress


def test_the_eyes_go_up_and_down(qt: None) -> None:
    """The vertical gaze reaches the drawing, and blends like the rest."""
    r = CharacterRenderer(seed=1)
    up = paint(r, 1.0, AmbientView("telescope", 0.5, False), key=None)
    assert up != paint(r, 1.0, BREATHING, key=None)
    a, b = (
        renderer_module.Pose(0.0, 1.0, "open"),
        renderer_module.Pose(0.0, 1.0, "open", look_y=1.0),
    )
    assert renderer_module.blend_poses(a, b, 0.5).look_y == pytest.approx(0.5)
