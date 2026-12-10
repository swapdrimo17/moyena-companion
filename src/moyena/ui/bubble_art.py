"""The speech bubble's drawn parts: the cloud outline, the tail, the small
outline icons on the reply pills and the illustration in the bubble.

Everything is a vector ``QPainterPath`` built from numbers here: no image
files, no emoji, no fonts. The outline and the illustration are painted once
into the bubble's cached backdrop (``moyena.ui.speech_bubble``); the pill
icons are a handful of strokes per paint.

The cloud ("Mochi Cloud" v3) is a ring of overlapping circles, the way a
marshmallow cloud is drawn: a big round lobe at each top corner, fewer and
rounder lobes rising highest along the top between them, broad flat lobes
underneath, and small round dips between the lobes (each dip is a little
circle touching its two neighbours, so there are no sharp creases). The
lobes grow with the cloud's height; the number of them follows its width.
The same size always gives the same outline.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)

from moyena.dialogue.feedback import Reply

# -- the cloud -------------------------------------------------------------------------

# Radii and positions are fractions of the cloud's height, so a taller cloud
# gets bigger lobes, not more of them; the width only decides how many lobes
# fit along the top and the bottom.
CORNER_LOBE = 0.40  # the big round lobe at each top corner
CORNER_DROP = 0.10  # the corner lobes sit this much lower than the middle
TOP_LOBE = 0.40  # the lobes along the top, between the corners
TOP_SPACING = 1.8  # distance between their centres, in their radii
END_LOBE = 0.36  # the lobe at each bottom corner
BOTTOM_LOBE = 0.36  # the broad, flat lobes underneath
BOTTOM_SPACING = 1.65
LOBE_MIN, LOBE_MAX = 14.0, 62.0  # lobe radius limits, logical px at 1x
DIP = 0.50  # radius of the rounded dip between two lobes, in top lobe radii
# A fixed, slightly uneven rhythm for the lobe sizes (no randomness).
_RHYTHM = (0.06, -0.05, 0.09, -0.02, 0.04, -0.07, 0.07, -0.03)


@dataclass(frozen=True, slots=True)
class _Circle:
    x: float
    y: float
    r: float


def _lobe(height: float, fraction: float) -> float:
    return min(max(height * fraction, LOBE_MIN), LOBE_MAX)


def bump_radius(height: float) -> float:
    """The radius of a lobe along the cloud's top."""
    return _lobe(height, TOP_LOBE)


def _row(x0: float, x1: float, spacing: float) -> list[float]:
    """Lobe centres between ``x0`` and ``x1``, at most about ``spacing`` apart."""
    n = max(1, math.ceil((x1 - x0) / spacing - 0.25))
    step = (x1 - x0) / n
    return [x0 + (i + 0.5) * step for i in range(n)]


def _ring(width: float, height: float) -> list[_Circle]:
    """The cloud's circles, clockwise from the top-left: a big lobe at each
    top corner, rounder lobes rising highest along the top in between, a
    lobe at each bottom corner and broad, flat lobes along the bottom. Each
    touches the box (0, 0, width, height) from inside."""
    corner = min(_lobe(height, CORNER_LOBE), width / 4)
    top = min(bump_radius(height), width / 5)
    end = min(_lobe(height, END_LOBE), width / 4)
    bottom = min(_lobe(height, BOTTOM_LOBE), width / 4)
    drop = CORNER_DROP * height

    def rhythm(i: int) -> float:
        return 1.0 + _RHYTHM[i % len(_RHYTHM)]

    out = [_Circle(corner, corner + drop, corner)]
    for i, x in enumerate(_row(corner * 1.5, width - corner * 1.5, TOP_SPACING * top)):
        ri = top * rhythm(i)
        out.append(_Circle(x, ri, ri))
    right = corner * 0.97
    out.append(_Circle(width - right, right + drop * 0.7, right))
    out.append(_Circle(width - end, height - end, end))
    under = _row(end * 1.3, width - end * 1.3, BOTTOM_SPACING * bottom)
    for i, x in enumerate(reversed(under)):
        ri = bottom * rhythm(i + 3)
        out.append(_Circle(x, height - ri, ri))
    left = end * 0.97
    out.append(_Circle(left, height - left, left))
    return out


def _angle(cx: float, cy: float, x: float, y: float) -> float:
    """Qt's arc angle (degrees, counter-clockwise on screen) of (x, y) about (cx, cy)."""
    return math.degrees(math.atan2(-(y - cy), x - cx))


def _dip(a: _Circle, b: _Circle, k: float) -> _Circle:
    """The small circle of radius ``k`` touching ``a`` and ``b`` from outside
    the cloud (the ring runs clockwise, so outside is on the left of a to b)."""
    dx, dy = b.x - a.x, b.y - a.y
    d = math.hypot(dx, dy)
    ra, rb = a.r + k, b.r + k
    along = (ra * ra - rb * rb + d * d) / (2 * d)
    h = math.sqrt(max(ra * ra - along * along, 0.0))
    mx, my = a.x + dx * along / d, a.y + dy * along / d
    # Outward normal of a clockwise ring on screen (y down): (dy, -dx).
    nx, ny = dy / d, -dx / d
    return _Circle(mx + nx * h, my + ny * h, k)


def _touch(c: _Circle, toward: _Circle) -> QPointF:
    dx, dy = toward.x - c.x, toward.y - c.y
    d = math.hypot(dx, dy) or 1.0
    return QPointF(c.x + dx / d * c.r, c.y + dy / d * c.r)


def _arc(path: QPainterPath, c: _Circle, start: QPointF, end: QPointF, clockwise: bool) -> None:
    a0 = _angle(c.x, c.y, start.x(), start.y())
    a1 = _angle(c.x, c.y, end.x(), end.y())
    sweep = -((a0 - a1) % 360.0) if clockwise else (a1 - a0) % 360.0
    if abs(sweep) > 359.0:
        sweep = 0.0
    path.arcTo(QRectF(c.x - c.r, c.y - c.r, 2 * c.r, 2 * c.r), a0, sweep)


def cloud_body(width: float, height: float) -> QPainterPath:
    """The puffy cloud filling the box (0, 0, width, height), without a tail."""
    ring = _ring(width, height)
    n = len(ring)
    dips = [_dip(ring[i], ring[(i + 1) % n], DIP * bump_radius(height)) for i in range(n)]
    path = QPainterPath()
    start = _touch(ring[0], dips[-1])
    path.moveTo(start)
    for i, c in enumerate(ring):
        entry = _touch(c, dips[i - 1])
        exit_ = _touch(c, dips[i])
        if i > 0:
            # The dip before this bump: a small arc curving the other way.
            prev = _touch(ring[i - 1], dips[i - 1])
            _arc(path, dips[i - 1], prev, entry, clockwise=False)
        _arc(path, c, entry, exit_, clockwise=True)
    _arc(path, dips[-1], _touch(ring[-1], dips[-1]), start, clockwise=False)
    path.closeSubpath()
    return path


TAIL_HALF = 12.0  # half the width of the tail's base
TAIL_BEND = 2.6  # the tail's tip curls this far to one side


def _tail_frame(tip: QPointF, direction: QPointF, depth: float) -> QTransform:
    """From the tail's own frame (x along the tail, 0 at the base, ``depth``
    at the tip) to the window's."""
    ux, uy = direction.x(), direction.y()
    d = math.hypot(ux, uy) or 1.0
    ux, uy = ux / d, uy / d
    t = QTransform(ux, uy, -uy, ux, 0.0, 0.0)  # rotate x onto the direction
    t *= QTransform.fromTranslate(
        tip.x() - ux * depth + uy * TAIL_BEND, tip.y() - uy * depth - ux * TAIL_BEND
    )
    return t


def tail_base(tip: QPointF, direction: QPointF, depth: float) -> tuple[QPointF, QPointF]:
    """The two corners of the base of ``tail_path(tip, direction, depth)``."""
    t = _tail_frame(tip, direction, depth)
    return t.map(QPointF(0.0, -TAIL_HALF)), t.map(QPointF(0.0, TAIL_HALF))


def tail_path(tip: QPointF, direction: QPointF, depth: float) -> QPainterPath:
    """A small curved tail whose tip is at ``tip``, pointing along
    ``direction`` (towards the character), its base ``depth`` back inside
    the body. Its sides are gently concave, its tip softly rounded, and it
    curls a little, like a drawn speech bubble's."""
    length = depth
    half = TAIL_HALF
    bend = TAIL_BEND
    p = QPainterPath()
    p.moveTo(0.0, -half)
    p.cubicTo(length * 0.50, -half * 1.0, length * 0.80, bend - 3.6, length - 1.0, bend - 0.8)
    p.quadTo(length + 0.5, bend + 0.2, length - 1.3, bend + 1.3)
    p.cubicTo(length * 0.70, bend + 4.6, length * 0.45, half * 0.95, 0.0, half)
    p.closeSubpath()
    return _tail_frame(tip, direction, length).map(p)


# -- pill icons ------------------------------------------------------------------------------

ICON = 16.0  # the icons' box, logical px
ICON_STROKE = 1.6  # outline icons, drawn with a round pen of this width


def _pen(ink: QColor, width: float = ICON_STROKE) -> QPen:
    pen = QPen(ink, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _laptop(p: QPainter, ink: QColor) -> None:
    p.setPen(_pen(ink))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(-5.4, -5.2, 10.8, 7.6), 1.4, 1.4)
    base = QPainterPath(QPointF(-7.4, 4.6))
    base.lineTo(7.4, 4.6)
    p.drawPath(base)


def _magnifier(p: QPainter, ink: QColor) -> None:
    p.setPen(_pen(ink))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(-1.4, -1.4), 4.6, 4.6)
    p.setPen(_pen(ink, ICON_STROKE * 1.35))
    p.drawLine(QPointF(2.2, 2.2), QPointF(6.2, 6.2))


def _moon(p: QPainter, ink: QColor) -> None:
    disc = QPainterPath()
    disc.addEllipse(QPointF(-0.6, 0.4), 6.4, 6.4)
    bite = QPainterPath()
    bite.addEllipse(QPointF(2.8, -2.6), 5.2, 5.2)
    p.setPen(_pen(ink))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(disc.subtracted(bite))


def _cup(p: QPainter, ink: QColor) -> None:
    p.setPen(_pen(ink))
    p.setBrush(Qt.BrushStyle.NoBrush)
    cup = QPainterPath(QPointF(-5.8, -0.6))
    cup.lineTo(3.8, -0.6)
    cup.cubicTo(3.8, 3.6, 2.0, 5.4, -1.0, 5.4)
    cup.cubicTo(-4.0, 5.4, -5.8, 3.6, -5.8, -0.6)
    cup.closeSubpath()
    p.drawPath(cup)
    handle = QPainterPath(QPointF(3.8, 0.6))
    handle.cubicTo(6.8, 0.2, 7.0, 3.4, 3.2, 3.6)
    p.drawPath(handle)
    p.drawLine(QPointF(-7.0, 7.2), QPointF(5.0, 7.2))
    p.setPen(_pen(ink, ICON_STROKE * 0.85))
    for dx in (-3.0, 0.8):
        s = QPainterPath(QPointF(dx, -2.8))
        s.cubicTo(dx - 1.4, -4.2, dx + 1.4, -5.4, dx, -7.0)
        p.drawPath(s)


def _bell(p: QPainter, ink: QColor) -> None:
    bell = QPainterPath(QPointF(-6.2, 3.6))
    bell.quadTo(-4.6, 2.2, -4.6, -0.6)
    bell.cubicTo(-4.6, -4.4, -2.6, -6.0, 0.0, -6.0)
    bell.cubicTo(2.6, -6.0, 4.6, -4.4, 4.6, -0.6)
    bell.quadTo(4.6, 2.2, 6.2, 3.6)
    bell.closeSubpath()
    p.setPen(_pen(ink))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(bell)
    clapper = QPainterPath(QPointF(-1.8, 5.6))
    clapper.quadTo(0.0, 7.6, 1.8, 5.6)
    p.drawPath(clapper)
    p.drawLine(QPointF(0.0, -6.0), QPointF(0.0, -7.2))


def _skip(p: QPainter, ink: QColor) -> None:
    p.setPen(_pen(ink, 1.2))
    p.setBrush(ink)
    for x in (-6.4, 0.2):
        t = QPainterPath(QPointF(x, -4.6))
        t.lineTo(x + 6.0, 0.0)
        t.lineTo(x, 4.6)
        t.closeSubpath()
        p.drawPath(t)


_ICONS: dict[Reply, Callable[[QPainter, QColor], None]] = {
    Reply.STILL_WORKING: _laptop,
    Reply.JUST_BROWSING: _magnifier,
    Reply.DONT_DISTURB: _moon,
    Reply.TAKE_BREAK: _cup,
    Reply.REMIND_LATER: _bell,
    Reply.SKIP: _skip,
}


def has_icon(reply: Reply) -> bool:
    return reply in _ICONS


def paint_icon(p: QPainter, reply: Reply, centre: QPointF, ink: QColor) -> None:
    """The reply's small outline icon (about ``ICON`` px), centred on
    ``centre``: a laptop, a magnifier, a crescent moon, a teacup, a bell or
    a double chevron."""
    draw = _ICONS.get(reply)
    if draw is None:
        return
    p.save()
    try:
        p.translate(centre)
        draw(p, ink)
    finally:
        p.restore()


# -- illustrations -------------------------------------------------------------------------

DECORATION = 36.0  # the illustration's box, logical px


class Decoration(Enum):
    SPARKLES = "sparkles"  # greeting
    SPROUT = "sprout"  # check-in
    TEACUP = "teacup"  # break offer
    HEART = "heart"  # acknowledgement


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


def _star(x: float, y: float, s: float, waist: float = 0.22) -> QPainterPath:
    p = QPainterPath()
    k = s * waist
    p.moveTo(x, y - s)
    p.quadTo(x + k, y - k, x + s, y)
    p.quadTo(x + k, y + k, x, y + s)
    p.quadTo(x - k, y + k, x - s, y)
    p.quadTo(x - k, y - k, x, y - s)
    p.closeSubpath()
    return p


def _sparkles(p: QPainter, dark: bool) -> None:
    edge = _c(214, 150, 52) if not dark else _c(240, 190, 96)
    p.setPen(_pen(edge, 1.5))
    p.setBrush(_c(252, 214, 120))
    p.drawPath(_star(2.0, -1.0, 12.0))
    p.setPen(_pen(_c(96, 168, 136) if not dark else _c(150, 214, 186), 1.3))
    p.setBrush(_c(190, 232, 210))
    p.drawPath(_star(-10.0, 9.0, 5.4))
    p.setPen(_pen(_c(226, 120, 146), 1.2))
    p.setBrush(_c(252, 200, 212))
    p.drawPath(_star(12.6, 10.6, 4.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(240, 180, 70))
    p.drawEllipse(QPointF(-10.0, -9.0), 1.6, 1.6)
    p.setBrush(_c(255, 255, 255, 220 if not dark else 160))
    p.drawEllipse(QPointF(-0.6, -4.4), 1.9, 1.9)


def _leaf(length: float, width: float, angle: float, at: QPointF) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(0, 0)
    p.cubicTo(length * 0.25, -width, length * 0.75, -width * 0.95, length, 0)
    p.cubicTo(length * 0.72, width * 0.85, length * 0.28, width * 0.85, 0, 0)
    p.closeSubpath()
    t = QTransform()
    t.translate(at.x(), at.y())
    t.rotate(angle)
    return t.map(p)


def _sprout(p: QPainter, dark: bool) -> None:
    p.scale(1.15, 1.15)
    line = _c(122, 146, 66) if not dark else _c(180, 210, 130)
    fill = _c(232, 240, 200, 220) if not dark else _c(92, 118, 64, 220)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(line, 1.9))
    stem = QPainterPath(QPointF(-2.6, 16.0))
    stem.cubicTo(-1.4, 9.0, -3.4, 4.0, 0.6, -1.6)
    p.drawPath(stem)
    for length, width, angle, at in (
        (13.0, 5.6, -146.0, QPointF(-1.2, 3.0)),  # the small leaf, up and left
        (17.0, 7.0, -42.0, QPointF(0.6, -1.6)),  # the big one, up and right
    ):
        leaf = _leaf(length, width, angle, at)
        p.setPen(_pen(line, 1.7))
        p.setBrush(fill)
        p.drawPath(leaf)
        a = math.radians(angle)
        p.setPen(_pen(line, 1.1))
        p.drawLine(
            QPointF(at.x() + 2.5 * math.cos(a), at.y() + 2.5 * math.sin(a)),
            QPointF(at.x() + length * 0.72 * math.cos(a), at.y() + length * 0.72 * math.sin(a)),
        )


def _teacup(p: QPainter, dark: bool) -> None:
    outline = _c(150, 92, 58) if not dark else _c(222, 170, 130)
    # Saucer.
    p.setPen(_pen(outline, 1.3))
    p.setBrush(_c(222, 146, 104))
    p.drawEllipse(QPointF(0.0, 12.0), 14.0, 3.6)
    # Handle.
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(outline, 1.7))
    p.drawEllipse(QPointF(9.6, 3.8), 3.6, 3.2)
    # Cup.
    cup = QPainterPath(QPointF(-10.0, -0.4))
    cup.lineTo(9.0, -0.4)
    cup.cubicTo(9.0, 7.6, 5.2, 11.6, -0.5, 11.6)
    cup.cubicTo(-6.2, 11.6, -10.0, 7.6, -10.0, -0.4)
    cup.closeSubpath()
    g = QLinearGradient(QPointF(-10.0, 0), QPointF(9.0, 0))
    g.setColorAt(0, _c(255, 254, 250))
    g.setColorAt(1, _c(244, 228, 212))
    p.setPen(_pen(outline, 1.4))
    p.setBrush(g)
    p.drawPath(cup)
    # Tea.
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(150, 86, 50))
    p.drawEllipse(QPointF(-0.5, 0.2), 8.4, 1.6)
    # Steam.
    p.setPen(_pen(_c(168, 118, 88) if not dark else _c(230, 206, 186), 1.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for dx, top in ((-4.2, -11.0), (0.0, -14.4), (4.2, -11.0)):
        s = QPainterPath(QPointF(dx, -3.4))
        s.cubicTo(dx - 2.4, -5.8, dx + 2.4, top + 3.8, dx, top)
        p.drawPath(s)


def _heart_path(x: float, y: float, s: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(x, y + s * 0.80)
    p.cubicTo(x - s * 1.30, y - s * 0.05, x - s * 0.80, y - s * 1.10, x, y - s * 0.42)
    p.cubicTo(x + s * 0.80, y - s * 1.10, x + s * 1.30, y - s * 0.05, x, y + s * 0.80)
    p.closeSubpath()
    return p


def _heart(p: QPainter, dark: bool) -> None:
    pink = _c(232, 112, 136) if not dark else _c(246, 150, 170)
    p.setPen(_pen(pink, 2.1))
    p.setBrush(_c(255, 214, 222, 110) if not dark else _c(246, 150, 170, 50))
    p.drawPath(_heart_path(0.0, 5.0, 12.0))
    # Three little tick marks above, as if it just popped up.
    p.setPen(_pen(_c(240, 132, 156) if not dark else _c(250, 170, 186), 2.2))
    for x0, y0, x1, y1 in (
        (-7.4, -9.6, -9.2, -14.6),
        (0.0, -10.4, 0.0, -16.0),
        (7.4, -9.6, 9.2, -14.6),
    ):
        p.drawLine(QPointF(x0, y0), QPointF(x1, y1))


_DECORATIONS: dict[Decoration, Callable[[QPainter, bool], None]] = {
    Decoration.SPARKLES: _sparkles,
    Decoration.SPROUT: _sprout,
    Decoration.TEACUP: _teacup,
    Decoration.HEART: _heart,
}


def paint_decoration(p: QPainter, kind: Decoration, centre: QPointF, dark: bool) -> None:
    """The bubble's illustration (about ``DECORATION`` px), centred on
    ``centre``, outline and soft fill: sparkles (greeting), a two-leaf sprout
    (check-in), a steaming teacup on a saucer (break offer) or an outline
    heart with three tick marks (acknowledgement)."""
    p.save()
    try:
        p.translate(centre)
        _DECORATIONS[kind](p, dark)
    finally:
        p.restore()
