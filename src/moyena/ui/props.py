"""The little things she holds, wears or plays with: sixteen vector props.

``draw_prop`` draws one prop for one moment. It is called twice per frame, once
before the body (``layer="back"``) and once after the face (``layer="front"``),
and is a pure function of its arguments: no clock, no randomness, no state.

How the art is built, so that a new prop looks like the others:

- **Two frames.** Things she touches are drawn in the *body frame* (origin at
  the middle of the body's top edge, the body ``BODY_W`` x ``BODY_H`` units), so
  they breathe and squash with her. Things in the air (stars, notes, the paper
  plane) use the *window frame* (origin at the middle of the window's top edge,
  the window ``WINDOW_H`` units high), so they do not wobble with her breath.
  One unit is one logical pixel at the default window height.
- **Her face stays free.** Nothing sits above ``EYE_LINE`` between her eyes'
  outer corners, except the telescope, which is held to one eye.
- **Mitts.** She has no arms: whatever is held is held by two small round
  mitts, in the colour of her body when the caller gives it. Things that
  stand, fly or are worn have none.
- **Skins differ**, so props bring their own warm palette with a soft brown
  outline. Thin marks in the air also get a pale halo, to read on any wallpaper.
- **Cost.** Paths, pens and brushes are built once; a frame sets transforms and
  mostly plain fills (``_Layers``). There is no text: letters and notes are paths.

Loops run on ``t``; anything that tells a small story (the sprout, the drawing)
runs on ``progress``, so that it always finishes within its clip.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property, lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QRadialGradient,
    QTransform,
)

from moyena.character.pose import clamp01, smoothstep

__all__ = ["PROP_IDS", "draw_prop"]

BODY_W, BODY_H = 84.0, 78.0  # the body in body-frame units
WINDOW_H = 120.0  # the window's height in window-frame units
EYE_LINE = 46.0  # body frame: just below the lowest eyes of any skin
GROUND = 78.0  # body frame: where standing things stand
ENTER = 0.06  # share of the clip used to come in, and again to leave

_NO_PEN = QPen(Qt.PenStyle.NoPen)
_NO_BRUSH = QBrush(Qt.BrushStyle.NoBrush)


# -- palette ----------------------------------------------------------------------------


def _pen(colour: QColor, width: float) -> QPen:
    pen = QPen(colour, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _down(y0: float, y1: float, top: QColor, bottom: QColor) -> QBrush:
    """A soft top-to-bottom shade."""
    grad = QLinearGradient(0.0, y0, 0.0, y1)
    grad.setColorAt(0.0, top)
    grad.setColorAt(1.0, bottom)
    return QBrush(grad)


INK = QColor(98, 66, 58)
CREAM = QColor(255, 248, 234)
PAPER = QColor(255, 251, 241)
PAPER_SHADE = QColor(233, 217, 194)
CORAL = QColor(242, 114, 98)
CORAL_DARK = QColor(208, 78, 72)
MUSTARD = QColor(252, 196, 84)
MUSTARD_DARK = QColor(226, 152, 52)
PLUM = QColor(142, 104, 164)
PLUM_DARK = QColor(108, 76, 134)
SKY = QColor(140, 206, 238)
LEAF = QColor(134, 194, 92)
TERRACOTTA = QColor(222, 128, 84)
STEEL = QColor(226, 222, 226)
STEEL_DARK = QColor(178, 172, 184)
NIGHT = QColor(58, 48, 66)

_OUTLINE = _pen(INK, 1.5)
_FINE = _pen(INK, 1.1)
_HALO = _pen(QColor(255, 248, 234, 215), 3.4)
_MARK = _pen(INK, 1.8)
_TEXT = QBrush(QColor(98, 66, 58, 150))
_INK_FILL = QBrush(INK)
_CREAM_FILL = QBrush(CREAM)
_CORAL_FILL = QBrush(CORAL)
_MUSTARD_FILL = QBrush(MUSTARD)
_WHITE_FILL = QBrush(QColor(255, 255, 255, 215))
_HALO_FILL = QBrush(QColor(255, 248, 234, 215))
_SHADOW = QBrush(QColor(40, 26, 30, 46))


# -- outlined shapes --------------------------------------------------------------------

_FINER = 4.0  # curves are flattened at this scale, so they stay smooth on Retina


class _Layers:
    """A shape taken apart into plain fills, the outermost first.

    Stroking a path costs many times what filling one does, and a stroked
    group of overlapping discs would show a line around every disc. So each
    wanted layer becomes a path of its own, once, when it is first drawn:
    ("grow", w) is the shape with a line of width w around it, ("shrink", w)
    the shape inside that line, and ("line", w) the line alone."""

    def __init__(self, path: QPainterPath, *layers: tuple[str, float]) -> None:
        self._source = path
        self._wanted = layers

    @cached_property
    def paths(self) -> tuple[QPainterPath, ...]:
        shape = QTransform().scale(_FINER, _FINER).map(self._source)
        shape.setFillRule(Qt.FillRule.WindingFill)
        if any(kind != "line" for kind, _ in self._wanted):
            shape = shape.simplified()  # overlapping parts become one lump
        out = []
        for kind, width in self._wanted:
            pencil = QPainterPathStroker(_pen(INK, width * _FINER))
            layer = pencil.createStroke(shape)
            layer.setFillRule(Qt.FillRule.WindingFill)
            if kind == "grow":
                layer = layer.simplified().united(shape)
            elif kind == "shrink":
                layer = shape.subtracted(layer.simplified())
            small = QTransform().scale(1.0 / _FINER, 1.0 / _FINER)
            out.append(small.map(layer.simplified()))
        return tuple(out)


def _inked(path: QPainterPath, width: float = 1.5) -> _Layers:
    """A closed shape with an outline."""
    return _Layers(path, ("grow", width), ("shrink", width))


def _mark(path: QPainterPath) -> _Layers:
    """A small shape in the air: a pale halo, an outline and the shape."""
    return _Layers(path, ("grow", 4.0), ("grow", 1.1), ("shrink", 1.1))


# -- easing -----------------------------------------------------------------------------


def _ease(x: float, start: float, length: float) -> float:
    """0 before ``start``, eased up to 1 over ``length``."""
    return smoothstep((x - start) / length)


def _back_out(x: float, overshoot: float = 1.3) -> float:
    """Ease out past 1 and settle: a small thing arriving. Played backwards it
    swells a little before it shrinks, which is the anticipation of leaving."""
    x = clamp01(x) - 1.0
    return 1.0 + x * x * ((overshoot + 1.0) * x + overshoot)


def _plateau(x: float, start: float, end: float, ramp: float) -> float:
    """Eased up over ``ramp`` after ``start``, held, eased down before ``end``."""
    return smoothstep((x - start) / ramp) * smoothstep((end - x) / ramp)


def _wave(t: float, period: float, phase: float = 0.0) -> float:
    return math.sin(2.0 * math.pi * (t / period + phase))


def _mix(a: float, b: float, k: float) -> float:
    return a + (b - a) * k


# -- the stage --------------------------------------------------------------------------


@dataclass(slots=True)
class _Stage:
    """One frame of one prop: where to draw, and at what moment."""

    painter: QPainter
    t: float
    act: float  # 0-1 between the entrance and the exit
    look: float  # her gaze, positive towards the prop's own side
    flip: float  # -1 when mirrored: letters and notes turn back to be readable
    room: float  # free units above the body in the body frame
    opacity: float
    body: QTransform
    window: QTransform
    mitt: QBrush
    mitt_pen: QPen

    def at(
        self,
        x: float = 0.0,
        y: float = 0.0,
        turn: float = 0.0,
        sx: float = 1.0,
        sy: float | None = None,
        *,
        spin: float = 0.0,
        air: bool = False,
    ) -> None:
        """Draw next at (x, y): turned, then scaled, then spun inside the scale."""
        place = QTransform(self.window if air else self.body)
        place.translate(x, y)
        if turn:
            place.rotate(turn)
        if sx != 1.0 or sy is not None:
            place.scale(sx, sx if sy is None else sy)
        if spin:
            place.rotate(spin)
        self.painter.setTransform(place)

    def fade(self, alpha: float = 1.0) -> None:
        self.painter.setOpacity(self.opacity * alpha)

    def draw(self, path: QPainterPath, brush: QBrush = _NO_BRUSH, pen: QPen = _NO_PEN) -> None:
        self.painter.setPen(pen)
        self.painter.setBrush(brush)
        self.painter.drawPath(path)

    def lay(self, layers: _Layers, *brushes: QBrush) -> None:
        for path, brush in zip(layers.paths, brushes, strict=True):
            self.draw(path, brush)

    def ink(self, shape: _Layers, brush: QBrush) -> None:
        """An ``_inked`` shape in one colour."""
        edge, core = shape.paths
        self.draw(edge, _INK_FILL)
        self.draw(core, brush)

    def dot(
        self, x: float, y: float, rx: float, ry: float, *, brush: QBrush, pen: QPen = _NO_PEN
    ) -> None:
        self.painter.setPen(pen)
        self.painter.setBrush(brush)
        self.painter.drawEllipse(QPointF(x, y), rx, ry)

    def paw(self, x: float, y: float, r: float = 5.0) -> None:
        """One of her mitts, in the body frame."""
        self.at(x, y)
        self.dot(0.0, 0.0, r, r * 0.92, brush=self.mitt, pen=self.mitt_pen)


def _held(t: float) -> float:
    """What is held follows her breath a moment late, so it seems to have weight."""
    return 0.7 * _wave(t, 3.2, -0.12)


# -- path helpers -----------------------------------------------------------------------


def _boxes(*boxes: tuple[float, float, float, float, float]) -> QPainterPath:
    """Rounded rectangles (x, y, width, height, radius) as one path."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    for x, y, w, h, r in boxes:
        path.addRoundedRect(QRectF(x, y, w, h), r, r)
    return path


def _line(*points: tuple[float, float], close: bool = False) -> QPainterPath:
    path = QPainterPath(QPointF(*points[0]))
    for p in points[1:]:
        path.lineTo(*p)
    if close:
        path.closeSubpath()
    return path


def _curve(
    start: tuple[float, float], *parts: tuple[float, ...], close: bool = False
) -> QPainterPath:
    """A path from ``start``: 2 numbers are a line, 4 a quad curve, 6 a cubic."""
    path = QPainterPath(QPointF(*start))
    for part in parts:
        if len(part) == 2:
            path.lineTo(*part)
        elif len(part) == 4:
            path.quadTo(*part)
        else:
            path.cubicTo(*part)
    if close:
        path.closeSubpath()
    return path


def _discs(*discs: tuple[float, float, float]) -> QPainterPath:
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    for x, y, r in discs:
        path.addEllipse(QPointF(x, y), r, r)
    return path


def _joined(*paths: QPainterPath) -> QPainterPath:
    out = QPainterPath()
    out.setFillRule(Qt.FillRule.WindingFill)
    for path in paths:
        out.addPath(path)
    return out


def _star(size: float, waist: float = 0.3) -> QPainterPath:
    points = []
    for i in range(8):
        a = math.pi / 4.0 * i - math.pi / 2.0
        r = size if i % 2 == 0 else size * waist
        points.append((r * math.cos(a), r * math.sin(a)))
    return _line(*points, close=True)


HEART = _curve(
    (0.0, 4.2),
    (-6.4, -0.2, -4.6, -5.0, 0.0, -2.2),
    (4.6, -5.0, 6.4, -0.2, 0.0, 4.2),
    close=True,
)
NOTE = _mark(
    _joined(
        QTransform().rotate(-20.0).map(_boxes((-2.7, -2.0, 5.4, 4.0, 2.0))),
        _curve(
            (1.6, 0.0),
            (1.6, -10.0),
            (3.6, -9.4, 6.0, -8.0, 5.2, -4.2),
            (4.6, -6.4, 3.0, -6.6),
            (3.0, 0.0),
            close=True,
        ),
    )
)
NOTES = _mark(
    _joined(
        QTransform().translate(-3.6, 1.0).rotate(-20.0).map(_boxes((-2.5, -1.9, 5.0, 3.8, 1.9))),
        QTransform().translate(4.2, 0.0).rotate(-20.0).map(_boxes((-2.5, -1.9, 5.0, 3.8, 1.9))),
        _line(
            (-2.4, 0.6),
            (-2.4, -8.4),
            (6.6, -10.2),
            (6.6, -0.4),
            (5.2, -0.4),
            (5.2, -6.9),
            (-1.0, -5.6),
            (-1.0, 0.6),
            close=True,
        ),
    )
)
LETTER_Z = _Layers(
    _line((-3.0, -3.4), (3.0, -3.4), (-3.0, 3.4), (3.0, 3.4)), ("line", 4.0), ("line", 1.8)
)


# -- newspaper --------------------------------------------------------------------------

_PAGE = _curve(
    (0.0, 2.6), (9.0, -1.8, 24.0, -0.8, 37.0, 0.4), (37.0, 30.0), (24.0, 29.0, 9.0, 28.4, 0.0, 32.4)
)
_PAGE.closeSubpath()
_RIGHT_PAGE = _inked(_PAGE)
_LEFT_PAGE = _inked(QTransform().scale(-1.0, 1.0).map(_PAGE))
_MASTHEAD = _boxes((5.0, 3.4, 27.0, 5.2, 1.0))
_PHOTO = _boxes((5.0, 11.4, 13.0, 9.4, 0.8))
_FRONT_TEXT = _boxes(
    *((21.0, 11.6 + 3.3 * i, 11.0 if i != 2 else 8.0, 1.5, 0.6) for i in range(3)),
    *((5.0, 22.8 + 3.0 * i, 12.6 if i == 0 else 9.0, 1.4, 0.6) for i in range(2)),
    *((21.0, 21.6 + 3.0 * i, 11.0 if i == 0 else 7.0, 1.4, 0.6) for i in range(2)),
)
_ADVERT = _boxes((-17.0, 17.6, 12.0, 9.2, 0.8))
_BACK_TEXT = _boxes(
    (-32.0, 4.0, 27.0, 2.6, 0.8),
    *((-32.0, 9.4 + 3.2 * i, 12.0 if i % 3 != 2 else 8.0, 1.4, 0.6) for i in range(6)),
    *((-17.0, 9.4 + 3.2 * i, 12.0, 1.4, 0.6) for i in range(2)),
)
_PAGE_FILL = QLinearGradient(0.0, 0.0, 37.0, 0.0)
_PAGE_FILL.setColorAt(0.0, PAPER_SHADE)
_PAGE_FILL.setColorAt(0.28, PAPER)
_PAGE_FILL.setColorAt(1.0, CREAM)
_RIGHT_PAPER = QBrush(_PAGE_FILL)
_PAGE_FILL = QLinearGradient(0.0, 0.0, -37.0, 0.0)
_PAGE_FILL.setColorAt(0.0, PAPER_SHADE)
_PAGE_FILL.setColorAt(0.2, PAPER)
_PAGE_FILL.setColorAt(1.0, CREAM)
_LEFT_PAPER = QBrush(_PAGE_FILL)


def _front_page(s: _Stage) -> None:
    s.ink(_RIGHT_PAGE, _RIGHT_PAPER)
    s.draw(_MASTHEAD, _INK_FILL)
    s.draw(_PHOTO, _CORAL_FILL)
    s.draw(_FRONT_TEXT, _TEXT)


def _back_page(s: _Stage) -> None:
    s.ink(_LEFT_PAGE, _LEFT_PAPER)
    s.draw(_BACK_TEXT, _TEXT)
    s.draw(_ADVERT, _MUSTARD_FILL)


def _newspaper(s: _Stage) -> None:
    clock = s.t % 5.6
    turn = _ease(clock, 3.8, 0.75)
    back = _ease(clock, 4.6, 0.6)
    y = EYE_LINE + 1.0 + _held(s.t)
    tilt = 0.8 * _wave(s.t, 4.4) + 1.2 * math.sin(math.pi * turn)
    s.at(0.0, y, tilt)
    _back_page(s)
    s.at(0.0, y, tilt)
    _front_page(s)
    reach = math.cos(math.pi * turn)
    if 0.0 < turn < 1.0:
        # The turning page swings over the fold, its outer edge lifted.
        s.at(0.0, y + 1.0 * math.sin(math.pi * turn), tilt, max(abs(reach), 0.02), 1.0)
        if reach > 0.0:
            _front_page(s)
        else:
            _back_page(s)
    s.paw(-38.0, y + 18.0)
    hand = 38.0 * (reach if back <= 0.0 else _mix(-1.0, 1.0, back))
    s.paw(hand, y + 18.0 + 7.0 * math.sin(math.pi * back) - 1.5 * math.sin(math.pi * turn))


# -- book -------------------------------------------------------------------------------

_COVER = _inked(
    _joined(
        _curve(
            (0.0, 2.0),
            (8.0, -1.0, 17.0, -0.6, 24.0, 0.6),
            (24.0, 25.0),
            (16.0, 24.0, 8.0, 23.6, 0.0, 26.6),
            (-8.0, 23.6, -16.0, 24.0, -24.0, 25.0),
            (-24.0, 0.6),
            (-17.0, -0.6, -8.0, -1.0, 0.0, 2.0),
            close=True,
        )
    )
)
_COVER_FILL = _down(0.0, 26.0, QColor(168, 126, 190), PLUM)
_SPINE = _curve((-3.0, 1.0), (0.0, 2.4, 3.0, 1.0), (3.0, 25.4), (0.0, 27.4, -3.0, 25.4), close=True)
_SPINE_FILL = QBrush(PLUM_DARK)
_LEAVES = _inked(
    _curve(
        (0.0, 1.6),
        (7.0, -4.4, 16.0, -4.0, 22.0, -2.4),
        (22.0, 4.0),
        (-22.0, 4.0),
        (-22.0, -2.4),
        (-16.0, -4.0, -7.0, -4.4, 0.0, 1.6),
        close=True,
    ),
    1.1,
)
_BOOK_STAR = QTransform().translate(13.4, 12.4).map(_star(6.0, 0.42))
_BOOK_LINES = _boxes((-18.4, 8.0, 10.4, 2.0, 1.0), (-18.4, 12.2, 7.4, 2.0, 1.0))


def _book(s: _Stage) -> None:
    turn = _ease(s.t % 4.4, 2.9, 0.8)
    y = EYE_LINE + 6.0 + _held(s.t)
    tilt = 1.4 * _wave(s.t, 5.0)
    s.at(0.0, y, tilt)
    s.ink(_LEAVES, _CREAM_FILL)
    if 0.0 < turn < 1.0:
        a = math.pi * turn
        tip_x, tip_y = 21.0 * math.cos(a), -2.6 - 4.6 * math.sin(a)
        leaf = _curve(
            (0.0, 2.0),
            (tip_x * 0.35, tip_y - 1.4, tip_x, tip_y),
            (tip_x, 4.0),
            (0.0, 6.0),
            close=True,
        )
        s.draw(leaf, _WHITE_FILL, _FINE)
    s.ink(_COVER, _COVER_FILL)
    s.draw(_SPINE, _SPINE_FILL)
    s.draw(_BOOK_STAR, _MUSTARD_FILL)
    s.draw(_BOOK_LINES, _CREAM_FILL)
    s.paw(-24.0, y + 15.0)
    s.paw(24.0, y + 15.0 - 1.6 * math.sin(math.pi * turn))


# -- phone ------------------------------------------------------------------------------

_PHONE = _inked(_boxes((-6.4, -11.5, 12.8, 23.0, 3.2)))
_PHONE_FILL = _down(-11.0, 11.0, QColor(250, 142, 122), CORAL)
_CAMERA = _boxes((-4.4, -9.4, 5.4, 5.4, 1.8))
_LENS = _discs((-1.7, -6.7, 1.3))
_CHAT = _inked(
    _joined(
        _boxes((-9.0, -6.5, 18.0, 12.0, 5.0)),
        _line((-4.0, 4.0), (1.6, 5.0), (-7.0, 9.4), close=True),
    )
)
_SQUIGGLE = _Layers(
    _curve((-5.4, -0.4), (-3.6, -3.6, -1.8, -0.4), (0.0, 2.8, 1.8, -0.4), (3.6, -3.6, 5.4, -0.4)),
    ("line", 1.8),
)
_CHAT_FILLS = (_CREAM_FILL, _MUSTARD_FILL, QBrush(QColor(255, 206, 196)))


def _phone_chat(s: _Stage) -> None:
    for i in range(2):
        cycle, u = divmod(s.t / 3.0 + 0.5 * i, 1.0)
        kind = int(cycle * 2 + i) % 3
        x = 37.0 - 12.0 * smoothstep(u) + 1.6 * _wave(s.t, 1.9, 0.5 * i)
        y = -2.0 - (s.room - 10.0) * u
        size = 0.88 * _back_out(u / 0.16) * (1.0 - 0.25 * _ease(u, 0.86, 0.14))
        s.fade(clamp01(u / 0.06) * (1.0 - _ease(u, 0.84, 0.16)))
        s.at(x, y, 4.0 * _wave(s.t, 2.3, 0.3 * i), size)
        s.ink(_CHAT, _CHAT_FILLS[kind])
        s.at(x, y, 4.0 * _wave(s.t, 2.3, 0.3 * i), size * s.flip, size)
        s.lay(_SQUIGGLE, _INK_FILL)
    s.fade()
    talk = 0.5 + 0.5 * _wave(s.t, 0.9)
    x, y = 34.8, 43.0 + _held(s.t)
    turn = 17.0 + 3.0 * talk * _plateau(s.t % 3.0, 0.0, 1.9, 0.3)
    s.at(x, y, turn, 1.1)
    s.ink(_PHONE, _PHONE_FILL)
    s.draw(_CAMERA, _INK_FILL)
    s.draw(_LENS, QBrush(SKY))
    s.paw(x + 0.5, y + 10.0)


# -- handheld ---------------------------------------------------------------------------

_CONSOLE = _inked(_boxes((-22.0, -10.0, 44.0, 20.0, 8.0)))
_CONSOLE_FILL = _down(-10.0, 10.0, QColor(255, 214, 118), MUSTARD_DARK)
_BEZEL = _boxes((-9.6, -7.4, 19.2, 14.8, 2.4))
_SCREEN = _boxes((-7.6, -5.6, 15.2, 11.2, 1.0))
_PAD = _boxes((-18.2, -3.0, 6.6, 2.4, 0.7), (-16.1, -5.1, 2.4, 6.6, 0.7))
_SCREENS = tuple(QBrush(c) for c in (QColor(150, 232, 214), QColor(178, 226, 255)))
_HILLS = _boxes((-7.6, 3.2, 15.2, 2.4, 0.4))
_HERO = _boxes((-1.4, -1.4, 2.8, 2.8, 0.5))
_BRICK = _boxes((-1.1, -1.5, 2.2, 3.0, 0.3))
_GLOW = QRadialGradient(0.0, 0.0, 1.0)
_GLOW.setColorAt(0.0, QColor(226, 252, 255, 220))
_GLOW.setColorAt(1.0, QColor(214, 250, 255, 0))
_GLOW_FILL = QBrush(_GLOW)


def _flicker(t: float) -> float:
    """A screen's light: never steady, never strobing."""
    return 0.72 + 0.16 * _wave(t, 0.53) + 0.12 * _wave(t, 1.31, 0.2)


def _handheld(s: _Stage) -> None:
    y = 66.0 + _held(s.t)
    tilt = 5.0 * _wave(s.t, 2.7) * (0.6 + 0.4 * _wave(s.t, 7.1))
    light = _flicker(s.t)
    s.fade(light * 0.8)
    s.at(0.0, y - 9.0, 0.0, 28.0, 12.0)
    s.dot(0.0, 0.0, 1.0, 1.0, brush=_GLOW_FILL)
    s.fade()
    s.at(0.0, y, tilt)
    s.ink(_CONSOLE, _CONSOLE_FILL)
    s.draw(_BEZEL, QBrush(NIGHT))
    s.draw(_SCREEN, _SCREENS[int(s.t / 4.0) % 2])
    s.draw(_HILLS, QBrush(LEAF))
    # The game: a block hops over bricks that keep coming.
    run = s.t / 1.1 % 1.0
    hop = clamp01((run - 0.42) / 0.4)
    s.at(0.0, y, tilt)
    s.painter.translate(6.0 - 12.0 * run, 1.8)
    s.draw(_BRICK, _CORAL_FILL)
    s.at(0.0, y, tilt)
    s.painter.translate(-2.6, 1.8 - 5.0 * 4.0 * hop * (1.0 - hop))
    s.draw(_HERO, _INK_FILL)
    s.at(0.0, y, tilt)
    s.draw(_PAD, _CREAM_FILL)
    jump = 0.4 < run < 0.62
    s.dot(13.0, 0.4, 2.0, 2.0, brush=_WHITE_FILL if jump else _CORAL_FILL)
    s.dot(17.0, -3.6, 2.0, 2.0, brush=_WHITE_FILL if run > 0.85 else QBrush(PLUM))
    lean = math.radians(tilt)
    for side in (-1.0, 1.0):
        press = 0.9 if side > 0 and jump else 0.0
        s.paw(side * 21.5, y + side * 21.5 * math.sin(lean) + 5.4 + press)


# -- popcorn ----------------------------------------------------------------------------

_TUB = _line((-13.0, 0.0), (13.0, 0.0), (9.6, 23.0), (-9.6, 23.0), close=True)
_TUB_EDGE = _Layers(_TUB, ("line", 1.5))
_TUB_STRIPES = _joined(
    _line((-13.0, 0.0), (-7.8, 0.0), (-5.8, 23.0), (-9.6, 23.0), close=True),
    _line((-2.6, 0.0), (2.6, 0.0), (1.9, 23.0), (-1.9, 23.0), close=True),
    _line((13.0, 0.0), (7.8, 0.0), (5.8, 23.0), (9.6, 23.0), close=True),
)
_HEAP = _inked(
    _discs(
        (-9.0, -1.6, 4.4),
        (-3.6, -4.6, 4.8),
        (3.8, -4.4, 4.8),
        (9.2, -1.4, 4.2),
        (0.4, -7.6, 4.0),
        (0.0, -0.6, 5.0),
    )
)
_HEAP_FILL = QBrush(QColor(255, 236, 178))
_HEAP_SHINE = _discs((-5.0, -6.4, 1.9), (3.4, -5.6, 1.9), (-10.2, -2.8, 1.5), (8.8, -2.8, 1.5))
_KERNEL = _inked(_discs((-2.1, -0.6, 2.7), (1.9, -1.2, 2.7), (0.2, 1.8, 2.6)), 1.1)
_TUB_LIP = _line((-13.0, 0.0), (13.0, 0.0))


def _popcorn(s: _Stage) -> None:
    u = s.t / 1.7 % 1.0
    x, y = 25.0, 60.6 + _held(s.t)
    # The tub dips as the kernel leaves it, and settles.
    kick = math.sin(math.pi * clamp01((u - 0.24) / 0.22))
    tilt = -5.0 + 1.6 * _wave(s.t, 3.7)
    s.at(x, y + 1.3 * kick, tilt, 0.92, 0.82)
    s.ink(_HEAP, _HEAP_FILL)
    s.draw(_HEAP_SHINE, _WHITE_FILL)
    s.draw(_TUB, _CREAM_FILL)
    s.draw(_TUB_STRIPES, _CORAL_FILL)
    s.lay(_TUB_EDGE, _INK_FILL)
    flight = clamp01((u - 0.3) / 0.36)
    if u < 0.3:  # a wriggle on the heap before the jump
        wind = _ease(u, 0.12, 0.18)
        grow = _back_out(u / 0.12)
        s.at(x - 6.0, y - 4.6 + 1.2 * wind, 12.0 * _wave(u, 0.08) * wind, grow, grow - 0.2 * wind)
        s.ink(_KERNEL, _HEAP_FILL)
    elif flight < 1.0:
        kx = _mix(x - 6.0, 1.5, flight)
        ky = _mix(y - 5.0, 51.0, flight) - 4.0 * 3.2 * flight * (1.0 - flight)
        shrink = 1.0 - 0.45 * _ease(flight, 0.75, 0.25)
        s.at(kx, ky, -420.0 * flight, 1.1 * shrink)
        s.ink(_KERNEL, _HEAP_FILL)
    else:  # crumbs
        crumb = clamp01((u - 0.66) / 0.2)
        if crumb < 1.0:
            s.fade(1.0 - crumb)
            for dx in (-1.0, 1.0):
                s.at(1.5 + dx * (4.0 + 5.0 * crumb), 53.0 - 5.0 * crumb + 9.0 * crumb * crumb)
                s.dot(0.0, 0.0, 1.1, 1.1, brush=_HEAP_FILL)
            s.fade()
    s.paw(x - 10.8, y + 11.0 + 1.3 * kick)
    s.paw(x + 10.8, y + 10.4 + 1.3 * kick)


# -- tea --------------------------------------------------------------------------------

_CUP = _inked(
    _curve(
        (-11.0, 0.0),
        (11.0, 0.0),
        (11.0, 9.0, 8.0, 15.0, 0.0, 15.0),
        (-8.0, 15.0, -11.0, 9.0, -11.0, 0.0),
        close=True,
    )
)
_CUP_FILL = _down(0.0, 15.0, PAPER, PAPER_SHADE)
_CUP_HANDLE = _Layers(
    _curve((10.4, 2.4), (18.6, 1.4, 17.4, 11.0, 8.0, 10.4)), ("line", 5.0), ("line", 2.2)
)
_TEA_TOP = _inked(QTransform().scale(1.0, 2.8 / 11.0).map(_discs((0.0, 0.0, 11.0))), 1.1)
_TEA_FILL = QBrush(QColor(214, 138, 78))
_CUP_HEART = QTransform().translate(0.0, 7.8).scale(0.86, 0.86).map(HEART)
_STEAM = _Layers(
    _curve((0.0, 0.0), (-4.0, -4.0, 4.0, -7.0, 0.0, -11.0), (-2.6, -13.6, -0.6, -15.4, 0.4, -17.0)),
    ("line", 4.0),
    ("line", 2.5),
)
_STEAM_FILL = QBrush(QColor(255, 252, 246, 235))
_STEAM_EDGE = QBrush(QColor(98, 66, 58, 70))


def _tea(s: _Stage) -> None:
    clock = s.t % 5.4
    # Down a little first, then up to her mouth, a held sip, and back.
    dip = math.sin(math.pi * clamp01((clock - 1.7) / 0.35))
    sip = _plateau(clock, 2.0, 4.4, 0.65)
    x = _mix(23.0, 2.0, sip)
    y = _mix(60.0, 53.0, sip) + 1.6 * dip + _held(s.t)
    tilt = -13.0 * _plateau(clock, 2.5, 4.0, 0.4) + 1.5 * _wave(s.t, 3.3)
    calm = 1.0 - _ease(sip, 0.0, 0.2)  # no steam across her face
    if calm > 0.0:
        for i in range(2):
            u = (s.t / 2.2 + 0.5 * i) % 1.0
            s.fade(calm * math.sin(math.pi * u) ** 0.7)
            s.at(x + 5.0 + 5.0 * i, y - 1.0 - 8.0 * u, 0.0, 0.7 + 0.35 * u, 0.9)
            s.lay(_STEAM, _STEAM_EDGE, _STEAM_FILL)
        s.fade()
    s.at(x, y, tilt, 1.1)
    s.lay(_CUP_HANDLE, _INK_FILL, _CREAM_FILL)
    s.ink(_CUP, _CUP_FILL)
    s.ink(_TEA_TOP, _TEA_FILL)
    s.draw(_CUP_HEART, _CORAL_FILL)
    s.paw(x - 11.4, y + 10.4)
    s.paw(x + 11.0, y + 12.6)


# -- headphones -------------------------------------------------------------------------

_BAND = _curve((-42.0, 30.0), (-42.0, -15.0, 42.0, -15.0, 42.0, 30.0))
# One long curve is cheaper to stroke than to fill as ``_Layers``.
_BAND_OUT, _BAND_IN = _pen(INK, 7.6), _pen(CORAL, 4.8)
_BAND_SHINE = QBrush(QColor(255, 190, 176))
_BAND_LIGHT = _Layers(_curve((-24.0, -0.4), (-15.0, -4.6, -4.0, -5.4)), ("line", 1.4))
_CUP_OUTER = _inked(_boxes((-5.5, -11.0, 10.5, 22.0, 5.0)))
_CUP_PAD = _inked(_boxes((-9.0, -9.0, 6.0, 18.0, 3.0)))
_CUP_DOT = _boxes((-1.8, -5.0, 3.2, 10.0, 1.6))
_EAR_FILL = _down(-11.0, 11.0, QColor(250, 142, 122), CORAL_DARK)
_NOTE_FILLS = (QBrush(PLUM), _MUSTARD_FILL, _CORAL_FILL)
BEAT = 0.62  # seconds


def _headphones(s: _Stage) -> None:
    for i in range(3):
        cycle, u = divmod(s.t / 3.3 + i / 3.0, 1.0)
        side = 1.0 if (i + int(cycle)) % 2 else -1.0
        x = side * (40.0 - 13.0 * u + 2.4 * _wave(s.t, 1.6, i / 3.0))
        s.fade(_plateau(u, 0.0, 1.0, 0.18))
        size = 0.8 + 0.35 * u
        s.at(
            x,
            33.0 - 19.0 * u,
            12.0 * _wave(s.t, BEAT * 2.0, i / 3.0),
            size * s.flip,
            size,
            air=True,
        )
        s.lay(NOTES if i == 1 else NOTE, _HALO_FILL, _INK_FILL, _NOTE_FILLS[i])
    s.fade()
    pulse = max(0.0, _wave(s.t, BEAT)) ** 2
    s.at(0.0, -0.6 * pulse)
    s.draw(_BAND, _NO_BRUSH, _BAND_OUT)
    s.draw(_BAND, _NO_BRUSH, _BAND_IN)
    s.lay(_BAND_LIGHT, _BAND_SHINE)
    for side in (-1.0, 1.0):
        s.at(side * 40.6, 37.0, 0.0, side * (1.0 + 0.05 * pulse), 1.0 + 0.05 * pulse)
        s.ink(_CUP_PAD, QBrush(PLUM_DARK))
        s.ink(_CUP_OUTER, _EAR_FILL)
        s.draw(_CUP_DOT, _CREAM_FILL)


# -- laptop -----------------------------------------------------------------------------

_LID = _inked(
    _curve(
        (-22.0, 24.0),
        (-23.6, 3.0),
        (-23.8, 0.0, -20.8, 0.0),
        (20.8, 0.0),
        (23.8, 0.0, 23.6, 3.0),
        (22.0, 24.0),
        close=True,
    )
)
_LID_FILL = _down(0.0, 24.0, QColor(246, 242, 244), STEEL_DARK)
_BASE = _inked(_boxes((-28.0, 23.0, 56.0, 4.6, 2.2)))
_BASE_FILL = _down(23.0, 27.6, STEEL, QColor(156, 148, 164))
_LID_HEART = QTransform().translate(0.0, 12.0).scale(1.15, 1.15).map(HEART)
_TICKS = _Layers(
    _joined(
        _line((-4.0, -2.0), (-6.4, -5.0)),
        _line((0.0, -3.4), (0.0, -7.2)),
        _line((4.0, -2.0), (6.4, -5.0)),
    ),
    ("line", 4.0),
    ("line", 1.8),
)


def _laptop(s: _Stage) -> None:
    y = EYE_LINE + 5.4 + 0.4 * _held(s.t)
    light = _flicker(s.t)
    s.fade(light)
    s.at(0.0, y + 1.0, 0.0, 36.0, 14.0)
    s.dot(0.0, 0.0, 1.0, 1.0, brush=_GLOW_FILL)
    s.fade()
    # Typing comes in bursts, left and right in turn, with pauses to think.
    burst = _plateau(s.t % 3.6, 0.0, 2.6, 0.25)
    beat = s.t / 0.17
    shake = 0.35 * burst * math.sin(math.pi * beat)
    s.at(0.0, y + shake)
    s.ink(_LID, _LID_FILL)
    s.fade(0.75 + 0.25 * light)
    s.draw(_LID_HEART, _CORAL_FILL)
    s.fade()
    s.ink(_BASE, _BASE_FILL)
    for i, side in enumerate((-1.0, 1.0)):
        tap = burst * max(0.0, math.sin(math.pi * (beat + i)))
        s.paw(side * 27.0, y + 21.6 - 4.4 * tap)
        if tap < 0.35 and burst > 0.5:
            s.at(side * 36.0, y + 19.0, side * 38.0, 0.72)
            s.lay(_TICKS, _HALO_FILL, _INK_FILL)


# -- ball -------------------------------------------------------------------------------

_BALL_R = 9.0
_BALL = _discs((0.0, 0.0, _BALL_R))
_BALL_EDGE = _Layers(_BALL, ("line", 1.5))


def _ball_panels(first: int) -> QPainterPath:
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    box = QRectF(-_BALL_R, -_BALL_R, 2.0 * _BALL_R, 2.0 * _BALL_R)
    for i in range(first, 6, 3):
        path.moveTo(0.0, 0.0)
        path.arcTo(box, 60.0 * i, 60.0)
        path.closeSubpath()
    return path


_BALL_CORAL, _BALL_MUSTARD = _ball_panels(0), _ball_panels(1)
_BALL_CAP = _discs((0.0, 0.0, 1.9))
_BALL_SHINE = _boxes((-5.8, -6.0, 4.6, 2.8, 1.4))
_CONTACT = 0.16  # share of a bounce spent squashed on her head


def _ball(s: _Stage) -> None:
    count, u = divmod(s.t / 0.92, 1.0)
    height = max(4.0, min(20.0, s.room - 2.0 * _BALL_R - 2.6))
    if u < _CONTACT:
        press = math.sin(math.pi * u / _CONTACT)
        up, squash = 0.0, 0.3 * press
    else:
        v = (u - _CONTACT) / (1.0 - _CONTACT)
        up = height * 4.0 * v * (1.0 - v)  # a true parabola: only gravity
        squash = -0.13 * abs(1.0 - 2.0 * v) ** 2 * clamp01(v * 8.0) * clamp01((1.0 - v) * 8.0)
    x = 1.6 * _wave(s.t, 5.3)
    near = 1.0 - up / height
    s.fade(0.35 + 0.65 * near)
    s.at(x, 1.6, 0.0, 0.55 + 0.45 * near, 1.0)
    s.dot(0.0, 0.0, 8.0, 2.0, brush=_SHADOW)
    s.fade()
    sx, sy = 1.0 + squash * 0.8, 1.0 - squash
    y = -up - _BALL_R * sy + 1.0
    s.at(x, y, 0.0, sx, sy, spin=(count + max(0.0, u - _CONTACT)) * 95.0)
    s.draw(_BALL, _CREAM_FILL)
    s.draw(_BALL_CORAL, _CORAL_FILL)
    s.draw(_BALL_MUSTARD, _MUSTARD_FILL)
    s.draw(_BALL_CAP, _CREAM_FILL)
    s.at(x, y, 0.0, sx, sy)
    s.draw(_BALL_SHINE, _WHITE_FILL)
    s.lay(_BALL_EDGE, _INK_FILL)


# -- bubbles ----------------------------------------------------------------------------

_FILM = QRadialGradient(0.0, 0.0, 10.0)
_FILM.setColorAt(0.0, QColor(255, 255, 255, 30))
_FILM.setColorAt(0.7, QColor(206, 232, 255, 80))
_FILM.setColorAt(1.0, QColor(214, 186, 255, 170))
_FILM_FILL = QBrush(_FILM)
_RAINBOW = QConicalGradient(0.0, 0.0, 40.0)
for _i, _c in enumerate(
    (
        QColor(236, 116, 176),
        QColor(246, 178, 84),
        QColor(104, 196, 176),
        QColor(92, 158, 232),
        QColor(156, 116, 220),
        QColor(236, 116, 176),
    )
):
    _RAINBOW.setColorAt(_i / 5.0, _c)
_RAINBOW_FILL = QBrush(_RAINBOW)
_SOAP = _discs((0.0, 0.0, 10.0))
_SOAP_RIM = _Layers(_SOAP, ("line", 2.4))
_SOAP_SHINE = _joined(
    QTransform().translate(-4.0, -4.6).rotate(-42.0).map(_boxes((-3.0, -1.4, 6.0, 2.8, 1.4))),
    _discs((4.6, 4.8, 1.2)),
)
_POP = QPainterPath()  # uneven flicks of soap, and droplets between them
for _i, _long in enumerate((3.6, 0.1, 2.0, 0.1, 3.0, 0.1, 1.4, 2.6, 0.1)):
    _a = 2.0 * math.pi * (_i + 0.3) / 9.0
    _r = 7.0 if _long > 1.0 else 9.6
    _POP.moveTo(_r * math.cos(_a), _r * math.sin(_a))
    _POP.lineTo((_r + _long) * math.cos(_a), (_r + _long) * math.sin(_a))
_POP_PEN = QPen(_RAINBOW_FILL, 1.9)
_POP_PEN.setCapStyle(Qt.PenCapStyle.RoundCap)
_WAND_HEART = QTransform().scale(2.1, 2.1).map(HEART)
_WAND = _Layers(_joined(_WAND_HEART, _line((0.0, 8.8), (0.0, 20.0))), ("line", 5.0), ("line", 2.6))
# Where each bubble ends (x in the window frame), its size and its delay.
_BUBBLES = ((32.0, 0.74, 0.0), (4.0, 0.56, 0.26), (38.0, 0.48, 0.5), (16.0, 0.8, 0.74))


def _soap(s: _Stage, x: float, y: float, sx: float, sy: float) -> None:
    s.at(x, y, 0.0, sx, sy, air=True)
    s.draw(_SOAP, _FILM_FILL)
    s.lay(_SOAP_RIM, _RAINBOW_FILL)
    s.draw(_SOAP_SHINE, _WHITE_FILL)


def _bubbles(s: _Stage) -> None:
    wand_x, wand_y = 25.0, 58.0 + _held(s.t)
    for end_x, size, delay in _BUBBLES:
        u = (s.t / 4.8 + delay) % 1.0
        pops = size > 0.6
        life = 0.8 if pops else 1.0
        # Out past her cheek first, then up beside her and over her head.
        rise = u**1.25
        bend = (1.0 - rise) ** 2, 2.0 * rise * (1.0 - rise), rise * rise
        x = bend[0] * (wand_x + 4.0) + bend[1] * 60.0 + bend[2] * end_x
        y = bend[0] * 91.0 + bend[1] * 54.0 + bend[2] * 8.0
        x = min(x + 1.4 * _wave(s.t, 2.1, delay), 47.4 - 11.0 * size)
        if u < life:
            grow = _back_out(u / 0.13)
            wobble = 0.07 * _wave(s.t, 0.7, delay) * (1.6 - u)
            s.fade(clamp01(u / 0.05) * (1.0 if pops else 1.0 - _ease(u, 0.86, 0.14)))
            _soap(s, x, y, size * grow * (1.0 + wobble), size * grow * (1.0 - wobble))
        elif u < life + 0.07:
            burst = (u - life) / 0.07
            s.fade(0.7 * clamp01(1.0 - 2.5 * burst))  # the film gives way
            _soap(s, x, y, size * (1.0 + 0.3 * burst), size * (1.0 + 0.3 * burst))
            s.fade(1.0 - burst * burst)
            s.at(x, y, 0.0, size * (0.8 + 0.5 * burst), air=True)
            s.draw(_POP, _NO_BRUSH, _HALO)
            s.draw(_POP, _NO_BRUSH, _POP_PEN)
    s.fade()
    puff = _wave(s.t, 1.2)
    s.at(wand_x, wand_y, -14.0 + 2.0 * puff)
    s.draw(_WAND_HEART, _FILM_FILL)
    s.lay(_WAND, _INK_FILL, _CORAL_FILL)
    s.paw(wand_x + 4.6, wand_y + 16.6)


# -- plant ------------------------------------------------------------------------------

_POT = _inked(_line((-8.4, 4.0), (8.4, 4.0), (6.0, 15.0), (-6.0, 15.0), close=True))
_POT_RIM = _inked(_boxes((-10.0, 0.0, 20.0, 5.4, 1.8)))
_POT_FILL = _down(0.0, 15.0, TERRACOTTA, QColor(190, 96, 62))
_LEAF = _inked(_curve((0.0, 0.0), (3.0, -6.4, 11.0, -5.6), (9.0, 2.4, 0.0, 0.0), close=True))
_LEAF_FILL = QBrush(LEAF)
_STEM_OUT, _STEM_IN = _pen(INK, 4.2), _pen(QColor(110, 170, 78), 2.0)
_PETALS = _inked(
    _discs(
        *(
            (3.4 * math.cos(2.0 * math.pi * i / 5.0), 3.4 * math.sin(2.0 * math.pi * i / 5.0), 2.6)
            for i in range(5)
        )
    )
)
_CAN = _inked(
    _curve(
        (-6.6, -6.0),
        (6.6, -6.0),
        (8.4, 5.0),
        (8.6, 7.6, 6.0, 7.6),
        (-6.0, 7.6),
        (-8.6, 7.6, -8.4, 5.0),
        close=True,
    )
)
_CAN_BAND = _line((-7.2, -1.6), (7.2, -1.6), (7.7, 1.6), (-7.7, 1.6), close=True)
_CAN_FILL = _down(-6.0, 7.0, QColor(168, 220, 244), QColor(92, 160, 206))
_SPOUT = _inked(
    _curve((6.6, 1.0), (12.0, 0.0, 14.4, -8.0), (17.4, -7.0), (15.4, 4.6, 7.6, 6.0), close=True)
)
_CAN_HANDLE = _Layers(
    _curve((4.0, -6.0), (2.0, -16.4, -16.6, -14.0, -8.0, 4.0)), ("line", 5.0), ("line", 2.2)
)
_ROSE = _inked(
    QTransform().translate(16.4, -8.4).rotate(16.0).map(_boxes((-4.0, -1.6, 8.0, 3.2, 1.4)))
)
_DROP = _inked(
    _curve(
        (0.0, -2.6), (2.4, 0.4, 1.9, 2.2, 0.0, 2.2), (-1.9, 2.2, -2.4, 0.4, 0.0, -2.6), close=True
    ),
    1.1,
)
_CAN_GRIP = QBrush(QColor(128, 190, 226))
_DROP_FILL = QBrush(QColor(96, 176, 232))


def _plant(s: _Stage) -> None:
    pour = max(_plateau(s.act, 0.1, 0.36, 0.05), _plateau(s.act, 0.66, 0.86, 0.05))
    perk = _back_out((s.act - 0.3) / 0.14, 3.0)
    bloom = _back_out((s.act - 0.5) / 0.08, 2.6)
    px, py = 28.0, GROUND - 15.0
    s.at(px, GROUND + 0.4)
    s.dot(0.0, 0.0, 9.0, 2.0, brush=_SHADOW)
    # The sprout hangs its head, then stands up and unfolds.
    sway = 1.0 * _wave(s.t, 2.6) * perk
    tip_x = _mix(7.0, -0.4 + sway, perk)
    tip_y = _mix(-6.0, -13.0, perk)
    stem = _curve((0.0, 1.0), (_mix(-1.0, 0.8, perk), _mix(-14.0, -7.0, perk), tip_x, tip_y))
    s.at(px, py)
    s.draw(stem, _NO_BRUSH, _STEM_OUT)
    s.draw(stem, _NO_BRUSH, _STEM_IN)
    s.at(px + 0.4, py - 5.0, _mix(38.0, -14.0 + 3.0 * sway, perk), _mix(0.6, 0.86, perk))
    s.ink(_LEAF, _LEAF_FILL)
    s.at(px + 0.4, py - 5.0, _mix(-24.0, 12.0 + 3.0 * sway, perk), -_mix(0.6, 0.86, perk), 0.8)
    s.ink(_LEAF, _LEAF_FILL)
    s.at(px + tip_x, py + tip_y - 0.6, 8.0 * _wave(s.t, 3.0), _mix(0.42, 1.0, bloom))
    if bloom > 0.0:
        s.ink(_PETALS, _CORAL_FILL)
        s.dot(0.0, 0.0, 2.4, 2.4, brush=_MUSTARD_FILL)
    else:
        s.dot(0.0, 0.0, 4.6, 5.4, brush=_LEAF_FILL, pen=_OUTLINE)
    s.at(px, py)
    s.ink(_POT, _POT_FILL)
    s.ink(_POT_RIM, _POT_FILL)
    if pour > 0.75:
        for i in range(3):
            u = (s.t / 0.5 + i / 3.0) % 1.0
            s.fade(clamp01(u * 6.0) * clamp01((1.0 - u) * 5.0))
            s.at(18.0 + 6.0 * u + 1.6 * (i - 1), 59.0 + 5.0 * u * u)
            s.ink(_DROP, _DROP_FILL)
        s.fade()
    x, y = -5.0 - 2.0 * (1.0 - pour), 68.6 - 2.4 * pour + _held(s.t)
    tilt = 34.0 * pour - 4.0
    s.at(x, y, tilt)
    s.lay(_CAN_HANDLE, _INK_FILL, _CAN_GRIP)
    s.ink(_SPOUT, _CAN_FILL)
    s.ink(_CAN, _CAN_FILL)
    s.draw(_CAN_BAND, _CREAM_FILL)
    s.ink(_ROSE, _CAN_FILL)
    a = math.radians(tilt)
    s.paw(x - 9.0 * math.cos(a) + 9.0 * math.sin(a), y - 9.0 * math.sin(a) - 9.0 * math.cos(a))


# -- nightcap ---------------------------------------------------------------------------

_BRIM = _inked(
    _curve(
        (-27.0, 11.0),
        (-15.0, -3.2, 15.0, -3.2, 27.0, 11.0),
        (28.6, 14.4, 25.0, 17.0, 21.8, 15.0),
        (11.0, 5.4, -11.0, 5.4, -21.8, 15.0),
        (-25.0, 17.0, -28.6, 14.4, -27.0, 11.0),
        close=True,
    )
)
_CAP_FILL = _down(-24.0, 12.0, QColor(150, 128, 206), QColor(110, 88, 170))
_CAP_STRIPE = _pen(QColor(255, 222, 150), 2.6)
_POMPOM = _inked(
    _discs(
        *((2.6 * math.cos(a * 1.0472), 2.6 * math.sin(a * 1.0472), 2.8) for a in range(6)),
        (0.0, 0.0, 3.4),
    )
)


def _nightcap(s: _Stage) -> None:
    for i in range(3):
        u = (s.t / 4.2 + i / 3.0) % 1.0
        x = -24.0 - 17.0 * u + 3.0 * _wave(u, 0.8, 0.1 * i)
        s.fade(_plateau(u, 0.0, 0.93, 0.15))
        size = 0.45 + 0.75 * u
        s.at(x, 36.0 - 26.0 * u, -10.0 * s.flip, size * s.flip, size, air=True)
        s.lay(LETTER_Z, _HALO_FILL, _INK_FILL)
    s.fade()
    # The cap folds over; its tip follows the breath late and swings on.
    peak = min(22.0, s.room - 5.0)
    bob = _wave(s.t, 3.2, -0.2)
    swing = _wave(s.t, 3.2, -0.34)
    tip_x, tip_y = 38.0 + 1.6 * swing, 3.0 + 3.4 * bob
    cap = _curve(
        (-22.0, 8.0),
        (-15.0, -peak * 0.62, -4.0, -peak - 1.0 + bob, 9.0, -peak + bob),
        (24.0, -peak + 1.0 + bob, 35.0, -10.0 + bob, tip_x + 2.0, tip_y - 1.0),
        (tip_x - 3.0, tip_y + 1.0),
        (28.0, -4.0 + bob, 21.0, -6.4 + bob, 16.0, -5.0),
        (20.0, 0.0, 22.0, 4.0, 22.0, 8.0),
        close=True,
    )
    s.at()
    s.draw(cap, _CAP_FILL, _OUTLINE)
    stripe = _curve((-9.0, -peak * 0.7), (-3.0, -peak * 0.35, -4.4, 1.0))
    stripe.moveTo(13.0, -peak + 2.6 + bob)
    stripe.quadTo(8.0, -8.0, 10.6, 1.0)
    stripe.moveTo(26.4, -peak + 7.6 + bob)
    stripe.quadTo(23.6, -8.0 + bob, 24.4, -5.6 + bob)
    s.draw(stripe, _NO_BRUSH, _CAP_STRIPE)
    s.ink(_BRIM, _CREAM_FILL)
    s.at(tip_x, tip_y + 2.0, 14.0 * swing)
    s.ink(_POMPOM, _CREAM_FILL)


# -- paper plane ------------------------------------------------------------------------

_PLANE_WING = _inked(_line((10.0, 0.6), (-9.0, -8.4), (-5.4, 0.6), close=True))
_PLANE_KEEL = _inked(_line((10.0, 0.6), (-5.4, 0.6), (-8.0, 6.4), close=True))
_PLANE_KEEL_FILL = QBrush(QColor(222, 200, 176))
_TRAIL_DASHES = 5
_LAP = 4.6  # seconds


def _flight(t: float) -> tuple[float, float, float]:
    """Where the plane is in the window frame, and how near (-1 behind her, 1 before)."""
    a = 2.0 * math.pi * t / _LAP
    a += 0.22 * math.sin(a)  # slower over her head, quicker as it swoops
    near = math.sin(a)
    x = 38.0 * math.cos(a)
    return x, 56.0 + 36.0 * near + 3.0 * math.sin(2.0 * a), near


def _paper_plane(s: _Stage, front: bool) -> None:
    for i in range(_TRAIL_DASHES, 0, -1):
        x, y, near = _flight(s.t - 0.15 * i - 0.1)
        if (near >= 0.0) is front:
            x2, y2, _ = _flight(s.t - 0.15 * i - 0.045)
            s.fade((1.0 - i / (_TRAIL_DASHES + 1.0)) * 0.95)
            s.at(air=True)
            dash = _line((x, y), (x2, y2))
            s.draw(dash, _NO_BRUSH, _HALO)
            s.draw(dash, _NO_BRUSH, _MARK)
    s.fade()
    x, y, near = _flight(s.t)
    if (near >= 0.0) is not front:
        return
    ahead = _flight(s.t + 0.03)
    dx, dy = ahead[0] - x, ahead[1] - y
    # Banks through edge-on at the sides instead of flying upside down.
    bank = dx / math.hypot(dx, dy)
    bank = math.copysign(max(abs(bank), 0.55), bank)
    size = 1.12 + 0.18 * near
    s.at(x, y, math.degrees(math.atan2(dy, dx)), size, size * bank, air=True)
    s.ink(_PLANE_KEEL, _PLANE_KEEL_FILL)
    s.ink(_PLANE_WING, _CREAM_FILL)


# -- sketch -----------------------------------------------------------------------------

_SHEET = _boxes((-18.0, -13.0, 36.0, 27.0, 2.0))
_SHEET_FILL = _down(-13.0, 14.0, PAPER, QColor(246, 234, 214))
_PAD_BACK = _inked(_boxes((-19.0, -15.0, 38.0, 31.0, 2.6)))
_RINGS = _inked(_boxes(*((-15.6 + 5.2 * i, -17.0, 2.0, 5.0, 1.0) for i in range(7))), 1.1)
_PENCIL = _inked(_boxes((-2.4, -20.0, 4.8, 15.0, 0.4)))
_PENCIL_TIP = _inked(_line((-2.4, -5.2), (0.0, 0.0), (2.4, -5.2), close=True))
_PENCIL_END = _inked(_boxes((-2.4, -23.0, 4.8, 4.0, 1.2)))
_LEAD = _pen(QColor(120, 74, 90), 1.7)
_LEAD_FILL = QBrush(QColor(120, 74, 90))


def _strokes() -> list[list[tuple[float, float]]]:
    """Her drawing: herself (round, two eyes, a smile) and a heart beside her."""

    def arc(
        cx: float, cy: float, rx: float, ry: float, *, a0: float, a1: float, n: int
    ) -> list[tuple[float, float]]:
        steps = [math.radians(a0 + (a1 - a0) * i / n) for i in range(n + 1)]
        return [(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in steps]

    heart = [HEART.pointAtPercent(i / 24.0) for i in range(25)]
    return [
        arc(-5.0, 1.6, 9.6, 8.8, a0=-90.0, a1=278.0, n=36),
        arc(-8.0, 0.2, 0.5, 1.2, a0=-90.0, a1=270.0, n=8),
        arc(-2.0, 0.2, 0.5, 1.2, a0=-90.0, a1=270.0, n=8),
        arc(-5.0, 2.8, 2.4, 2.0, a0=160.0, a1=20.0, n=12),
        [(11.0 + p.x() * 0.85, -4.0 + p.y() * 0.85) for p in heart],
    ]


_PEN_UP = 7  # steps the pencil spends in the air between two strokes


@lru_cache(maxsize=1)
def _drawing_plan() -> list[tuple[float, float, int]]:
    """Every step of the pencil: where the tip is, and which stroke it is
    drawing (0 while it is in the air on its way to the next one)."""
    plan: list[tuple[float, float, int]] = []
    for number, stroke in enumerate(_strokes(), start=1):
        if plan:
            (x0, y0, _), (x1, y1) = plan[-1], stroke[0]
            for i in range(1, _PEN_UP):
                k = smoothstep(i / _PEN_UP)
                plan.append((_mix(x0, x1, k), _mix(y0, y1, k), 0))
        plan.extend((x, y, number) for x, y in stroke)
    return plan


@lru_cache(maxsize=8)
def _finished(strokes: int) -> _Layers:
    """The first ``strokes`` strokes of the drawing."""
    return _Layers(_joined(*(_line(*stroke) for stroke in _strokes()[:strokes])), ("line", 1.7))


def _sketch(s: _Stage) -> None:
    plan = _drawing_plan()
    done = clamp01((s.act - 0.03) / 0.8)
    step = done * (len(plan) - 1)
    i = int(step)
    here, following = plan[i], plan[min(i + 1, len(plan) - 1)]
    tip_x = _mix(here[0], following[0], step - i)
    tip_y = _mix(here[1], following[1], step - i)
    # Finished: the pencil goes aside and she holds the page up a little.
    proud = _back_out((s.act - 0.85) / 0.07)
    x, y = -7.0, 65.6 + _held(s.t) - 1.6 * proud
    tilt = -4.0 + 1.2 * _wave(s.t, 3.9) + 4.0 * proud
    s.at(x, y, tilt)
    s.ink(_PAD_BACK, QBrush(PLUM))
    s.draw(_SHEET, _SHEET_FILL)
    # Finished strokes are one fill; only the one in progress is a live line.
    drawn = [step[:2] for step in plan[: i + 1] if step[2] and step[2] == here[2]]
    before = max(step[2] for step in plan[: i + 1])
    s.lay(_finished(before - 1 if drawn else before), _LEAD_FILL)
    if len(drawn) > 1:
        s.draw(_line(*drawn), _NO_BRUSH, _LEAD)
    s.ink(_RINGS, _CREAM_FILL)
    s.paw(x - 19.0, y + 5.0)
    a = math.radians(tilt)
    lift = 0.0 if here[2] else 2.0
    pen_x = x + tip_x * math.cos(a) - tip_y * math.sin(a) + 9.0 * proud
    pen_y = y + tip_x * math.sin(a) + tip_y * math.cos(a) - lift
    lean = 52.0 + (5.0 * _wave(s.t, 0.42) if done < 1.0 else 0.0)
    pen_x, pen_y = _mix(pen_x, 21.0, proud), _mix(pen_y, 72.0, proud)
    s.at(pen_x, pen_y, lean)
    s.ink(_PENCIL_TIP, _CREAM_FILL)
    s.ink(_PENCIL, _MUSTARD_FILL)
    s.ink(_PENCIL_END, _CORAL_FILL)
    b = math.radians(lean)
    s.paw(pen_x + 13.0 * math.sin(b), pen_y - 13.0 * math.cos(b) + 1.0)


# -- telescope --------------------------------------------------------------------------

_EYEPIECE = _inked(_boxes((-6.6, -8.6, 9.6, 17.2, 4.6)))
_EYE_CUP = _inked(_boxes((-8.0, -9.4, 5.6, 18.8, 2.8)))
_TUBE_THIN = _inked(_line((2.0, -4.6), (15.0, -4.8), (15.0, 4.8), (2.0, 4.6), close=True))
_TUBE_WIDE = _inked(_line((13.0, -5.6), (28.0, -6.8), (28.0, 6.8), (13.0, 5.6), close=True))
_TUBE_RIM = _inked(_boxes((26.6, -8.0, 4.6, 16.0, 1.8)))
_TUBE_FILL = _down(-8.0, 7.0, QColor(168, 126, 190), PLUM_DARK)
_BRASS = _down(-8.0, 8.0, QColor(255, 218, 128), MUSTARD_DARK)
_STAR_SHAPE = _mark(_star(7.0, 0.36))
_STARS = ((-38.0, 17.0, 0.95, 0.0), (-9.0, 11.0, 0.72, 0.37), (17.0, 14.0, 0.62, 0.7))


def _telescope_stars(s: _Stage) -> None:
    for i, (x, y, size, phase) in enumerate(_STARS):
        arrive = _back_out((s.act - 0.05 - 0.09 * i) / 0.07)
        if arrive <= 0.0:
            continue
        twinkle = 0.5 + 0.5 * _wave(s.t, 1.7 + 0.4 * i, phase)
        k = size * arrive * (0.78 + 0.3 * twinkle)
        s.at(x, y, 14.0 * (twinkle - 0.5), k, air=True)
        s.lay(_STAR_SHAPE, _HALO_FILL, _INK_FILL, _MUSTARD_FILL)


def _telescope(s: _Stage) -> None:
    x, y = 15.0 + 9.4 * min(s.look, 0.6), 36.6
    # A slow sweep of the sky, stopping where something catches her eye.
    sweep = 5.0 * _wave(s.t, 6.4) + 1.6 * _wave(s.t, 2.7)
    turn = -52.0 + sweep
    s.at(x, y, turn)
    s.ink(_TUBE_THIN, _BRASS)
    s.ink(_TUBE_WIDE, _TUBE_FILL)
    s.ink(_TUBE_RIM, _BRASS)
    s.ink(_EYEPIECE, _BRASS)
    s.ink(_EYE_CUP, _TUBE_FILL)
    a = math.radians(turn)
    s.paw(x + 14.0 * math.cos(a) + 4.0, y + 14.0 * math.sin(a) + 6.0)


# -- clock ------------------------------------------------------------------------------

_CLOCK_R = 13.0
_CLOCK_SIZE = 0.92
_CLOCK_CASE = _inked(_discs((0.0, 0.0, _CLOCK_R)))
_CLOCK_FACE = _inked(_discs((0.0, 0.0, 9.6)), 1.1)
_CLOCK_FEET = _Layers(
    _joined(_line((-6.6, 9.0), (-9.6, 14.6)), _line((6.6, 9.0), (9.6, 14.6))),
    ("line", 4.6),
    ("line", 1.8),
)
_BELL = _inked(_curve((-5.6, 0.0), (-5.6, -7.6, 5.6, -7.6, 5.6, 0.0), close=True))
_HAMMER = _inked(_boxes((-1.2, -18.4, 2.4, 6.0, 1.0), (-3.4, -19.6, 6.8, 2.8, 1.4)), 1.1)
_HOURS = _discs(
    *(
        (7.6 * math.sin(math.pi / 2.0 * i), -7.6 * math.cos(math.pi / 2.0 * i), 0.9)
        for i in range(4)
    )
)
_HOUR_HAND, _MINUTE_HAND = _line((0.0, 0.0), (0.0, -4.4)), _line((0.0, 0.0), (0.0, -6.6))
_HAND_PEN, _SECOND_PEN = _pen(INK, 2.0), _pen(CORAL_DARK, 1.6)


def _clock(s: _Stage) -> None:
    count, u = divmod(s.t, 1.0)
    # The hand jumps, goes a little too far and swings back; the case feels it.
    seconds = (count + _back_out(u / 0.28, 2.6)) * 30.0
    jolt = math.exp(-7.0 * u) * math.sin(26.0 * u)
    size = _CLOCK_SIZE
    x, y = 27.0, GROUND + 0.6 - 15.0 * size
    s.at(x, GROUND + 0.6)
    s.dot(0.0, 0.0, 12.0, 2.0, brush=_SHADOW)
    lean = 2.6 * jolt
    s.at(x, y, lean, size)
    s.lay(_CLOCK_FEET, _INK_FILL, _MUSTARD_FILL)
    s.ink(_HAMMER, _MUSTARD_FILL)
    for side in (-1.0, 1.0):
        s.at(x, y, lean + side * 36.0, size)
        s.painter.translate(0.0, -12.4)
        s.ink(_BELL, _MUSTARD_FILL)
    s.at(x, y, lean, size)
    s.ink(_CLOCK_CASE, _EAR_FILL)
    s.ink(_CLOCK_FACE, _CREAM_FILL)
    s.draw(_HOURS, _INK_FILL)
    minutes = s.t * 6.0
    s.at(x, y, lean + 300.0 + minutes / 12.0, size)
    s.draw(_HOUR_HAND, _NO_BRUSH, _HAND_PEN)
    s.at(x, y, lean + minutes, size)
    s.draw(_MINUTE_HAND, _NO_BRUSH, _HAND_PEN)
    s.at(x, y, lean + seconds, size)
    s.draw(_MINUTE_HAND, _NO_BRUSH, _SECOND_PEN)
    s.dot(0.0, 0.0, 1.5, 1.5, brush=_INK_FILL)


# -- the catalogue ----------------------------------------------------------------------

_Draw = Callable[[_Stage], None]


@dataclass(frozen=True, slots=True)
class _Prop:
    front: _Draw
    back: _Draw | None = None
    pivot: tuple[float, float] = (0.0, 78.0)  # grows out of here, body frame
    slide: float = 1.5  # and comes from this far below (negative: from above)


_PROPS: dict[str, _Prop] = {
    "newspaper": _Prop(_newspaper),
    "phone_chat": _Prop(_phone_chat, pivot=(36.0, 56.0)),
    "handheld": _Prop(_handheld),
    "popcorn": _Prop(_popcorn, pivot=(25.0, 78.0)),
    "tea": _Prop(_tea, pivot=(23.0, 76.0)),
    "book": _Prop(_book),
    "headphones": _Prop(_headphones, pivot=(0.0, 30.0), slide=-4.0),
    "laptop": _Prop(_laptop, pivot=(0.0, 76.0)),
    "ball": _Prop(_ball, pivot=(0.0, -8.0), slide=-3.0),
    "bubbles": _Prop(_bubbles, pivot=(30.0, 76.0)),
    "plant": _Prop(_plant, pivot=(12.0, 76.0), slide=6.0),
    "nightcap": _Prop(_nightcap, pivot=(0.0, 6.0), slide=-4.0),
    "paper_plane": _Prop(lambda s: _paper_plane(s, True), lambda s: _paper_plane(s, False)),
    "sketch": _Prop(_sketch),
    "telescope": _Prop(_telescope, _telescope_stars, (17.0, 37.0)),
    "clock": _Prop(_clock, pivot=(27.0, 78.0), slide=2.0),
}

PROP_IDS: frozenset[str] = frozenset(_PROPS)


@lru_cache(maxsize=16)
def _mitt_style(rgba: int | None) -> tuple[QBrush, QPen]:
    if rgba is None:
        return _down(-5.0, 5.0, QColor(255, 252, 244), QColor(250, 224, 196)), _OUTLINE
    colour = QColor.fromRgba(rgba)
    return _down(-5.0, 5.0, colour.lighter(112), colour), _pen(colour.darker(210), 1.5)


def draw_prop(
    painter: QPainter,
    prop: str,
    *,
    body: QRectF,
    width: float,
    height: float,
    progress: float,
    t: float,
    mirrored: bool,
    look: float,
    layer: str,
    mitt: QColor | None = None,
) -> None:
    """Draw ``prop`` at ``progress`` (0-1) of its clip and overlay time ``t``.

    ``body`` is the posed body in window coordinates and ``look`` her gaze
    (-1 left to 1 right). Props on one side of her are on the right, or on the
    left when ``mirrored``. ``layer`` is "back" (before the body) or "front"
    (after the face). ``mitt`` colours the mitts like her body; without it they
    are cream. An unknown id, an empty layer and both ends of the clip draw
    nothing. The painter is left as it was."""
    art = _PROPS.get(prop)
    if art is None or not 0.0 < progress < 1.0 or body.isEmpty() or height <= 0.0:
        return
    draw = art.front if layer == "front" else art.back if layer == "back" else None
    if draw is None:
        return
    shown = min(progress, 1.0 - progress) / ENTER
    flip = -1.0 if mirrored else 1.0
    centre = body.center().x()
    if mirrored:
        centre = width - centre
    unit_x, unit_y = body.width() / BODY_W, body.height() / BODY_H
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        base = painter.transform()
        if mirrored:
            base = QTransform(-1.0, 0.0, 0.0, 1.0, width, 0.0) * base
        still = base  # what is in the air only fades: it is not held by anything
        if shown < 1.0:
            # Pop out of the pivot, sliding the last bit into place.
            x, y = centre + art.pivot[0] * unit_x, body.top() + art.pivot[1] * unit_y
            size = _mix(0.5, 1.0, _back_out(shown))
            slide = art.slide * unit_y * (1.0 - smoothstep(shown))
            base = QTransform(size, 0.0, 0.0, size, x - x * size, y - y * size + slide) * base
        scale = height / WINDOW_H
        opacity = painter.opacity() * smoothstep(shown * 1.8)
        painter.setOpacity(opacity)
        fill, pen = _mitt_style(None if mitt is None else mitt.rgba())
        draw(
            _Stage(
                painter=painter,
                t=t,
                act=clamp01((progress - ENTER) / (1.0 - 2.0 * ENTER)),
                look=min(max(look * flip, -1.0), 1.0),
                flip=flip,
                room=max(0.0, body.top() / unit_y),
                opacity=opacity,
                body=QTransform(unit_x, 0.0, 0.0, unit_y, centre, body.top()) * base,
                window=QTransform(scale, 0.0, 0.0, scale, width / 2.0, 0.0) * still,
                mitt=fill,
                mitt_pen=pen,
            )
        )
    finally:
        painter.restore()
