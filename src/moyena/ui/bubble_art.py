"""The speech bubble's drawn parts: the cloud outline, the tail, the small
icons on the reply pills and the decoration in the bubble's top-right corner.

Everything is a vector ``QPainterPath`` built from numbers here: no image
files, no emoji, no fonts. The outline and the decoration are painted once
into the bubble's cached backdrop (``moyena.ui.speech_bubble``); the pill
icons are a handful of paths per paint.

The cloud ("Mochi Cloud" v2) is a ring of overlapping circles around a
rounded rectangle, the way a marshmallow cloud is drawn: soft bumps along
the top and the bottom, big round ends, and small round dips between the
bumps (each dip is a little circle touching its two neighbours, so there are
no sharp creases). The number of bumps follows the bubble's width; the same
size always gives the same outline.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTransform,
)

from moyena.dialogue.feedback import Reply

# -- the cloud -------------------------------------------------------------------------

BUMP_MIN, BUMP_MAX = 16.0, 42.0  # bump radius, logical px at 1x
BUMP_SPACING = 2.5  # distance between bump centres along the top, in bump radii
BOTTOM_SPACING = 2.5  # the same along the bottom: fewer, softer bumps
DIP = 1.2  # radius of the rounded dip between two bumps, in bump radii
# A fixed, slightly uneven rhythm for the bump sizes (no randomness).
_RHYTHM = (0.12, -0.10, 0.18, -0.04, 0.08, -0.14, 0.14, -0.06)


@dataclass(frozen=True, slots=True)
class _Circle:
    x: float
    y: float
    r: float


def bump_radius(height: float) -> float:
    return min(max(height * 0.33, BUMP_MIN), BUMP_MAX)


def _row(x0: float, x1: float, spacing: float, *, half_step: bool) -> list[float]:
    """Bump centres from ``x0`` to ``x1``, at most about ``spacing`` apart."""
    n = max(1, math.ceil((x1 - x0) / spacing - 0.2))
    step = (x1 - x0) / n
    if half_step:  # between the other row's bumps: less regular, more cloud
        return [x0 + (i + 0.5) * step for i in range(n)]
    return [x0 + i * step for i in range(n + 1)]


def _ring(width: float, height: float) -> list[_Circle]:
    """The cloud's circles, clockwise from the top-left: a row of bumps
    along the top, a round end of two lobes on the right, a row of softer
    bumps along the bottom (in between the top ones) and two lobes on the
    left. Each touches the box (0, 0, width, height) from inside."""
    r = bump_radius(height)
    # Each round end is two overlapping lobes, one a little fuller.
    big, small = min(height * 0.39, width / 4), min(height * 0.34, width / 4)
    x0, x1 = height * 0.40, width - height * 0.40
    out: list[_Circle] = []

    def rhythm(i: int) -> float:
        return 1.0 + _RHYTHM[i % len(_RHYTHM)]

    for i, x in enumerate(_row(x0, x1, BUMP_SPACING * r, half_step=False)):
        ri = r * rhythm(i)
        out.append(_Circle(x, ri, ri))
    out.append(_Circle(width - small, height * 0.38, small))
    out.append(_Circle(width - big, height * 0.60, big))
    bottom = _row(x0, x1, BOTTOM_SPACING * r, half_step=True)
    for i, x in enumerate(reversed(bottom)):
        # Softer, shallower bumps underneath.
        ri = r * (rhythm(i + 3) + 0.15)
        out.append(_Circle(x, height - ri, ri))
    out.append(_Circle(small, height * 0.64, small))
    out.append(_Circle(big, height * 0.40, big))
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


def tail_path(tip: QPointF, direction: QPointF, depth: float) -> QPainterPath:
    """A small curved tail whose tip is at ``tip``, pointing along
    ``direction`` (towards the character), its base ``depth`` back inside
    the body. Its sides are gently concave, its tip softly rounded, and it
    curls a little, like a drawn speech bubble's."""
    ux, uy = direction.x(), direction.y()
    d = math.hypot(ux, uy) or 1.0
    ux, uy = ux / d, uy / d
    length = depth
    half = 12.0  # half the width of its base
    bend = 2.6  # the tip curls this far to one side
    # Local frame: x along the tail (0 at the base, ``length`` at the tip).
    p = QPainterPath()
    p.moveTo(0.0, -half)
    p.cubicTo(length * 0.50, -half * 1.0, length * 0.80, bend - 3.6, length - 1.0, bend - 0.8)
    p.quadTo(length + 0.5, bend + 0.2, length - 1.3, bend + 1.3)
    p.cubicTo(length * 0.70, bend + 4.6, length * 0.45, half * 0.95, 0.0, half)
    p.closeSubpath()
    t = QTransform(ux, uy, -uy, ux, 0.0, 0.0)  # rotate x onto the direction
    t *= QTransform.fromTranslate(
        tip.x() - ux * length + uy * bend, tip.y() - uy * length - ux * bend
    )
    return t.map(p)


# -- pill icons ------------------------------------------------------------------------------

ICON = 12.0  # the icons' box, logical px


def _laptop(p: QPainter, ink: QColor) -> None:
    pen = QPen(ink, 1.45)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(-4.4, -4.6, 8.8, 6.6), 1.3, 1.3)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    base = QPainterPath()
    base.moveTo(-6.2, 3.1)
    base.lineTo(6.2, 3.1)
    base.quadTo(6.0, 4.9, 4.6, 4.9)
    base.lineTo(-4.6, 4.9)
    base.quadTo(-6.0, 4.9, -6.2, 3.1)
    p.drawPath(base)


def _pointer(p: QPainter, ink: QColor) -> None:
    arrow = QPainterPath()
    arrow.moveTo(-2.6, -3.6)
    arrow.lineTo(-2.6, 5.6)
    arrow.lineTo(-0.3, 3.5)
    arrow.lineTo(1.3, 6.6)
    arrow.lineTo(3.0, 5.8)
    arrow.lineTo(1.5, 2.8)
    arrow.lineTo(4.6, 2.6)
    arrow.closeSubpath()
    pen = QPen(ink, 0.9)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(ink)
    p.drawPath(arrow)
    # Three short "click" rays above and to the left.
    ray = QPen(ink, 1.2)
    ray.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(ray)
    p.drawLine(QPointF(-5.6, -3.4), QPointF(-4.4, -2.6))
    p.drawLine(QPointF(-3.4, -6.4), QPointF(-3.1, -5.1))
    p.drawLine(QPointF(-0.4, -6.0), QPointF(-0.9, -4.9))


def _moon(p: QPainter, ink: QColor) -> None:
    disc = QPainterPath()
    disc.addEllipse(QPointF(-0.4, 0.3), 5.6, 5.6)
    bite = QPainterPath()
    bite.addEllipse(QPointF(2.6, -2.3), 4.7, 4.7)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    p.drawPath(disc.subtracted(bite))


def _cup(p: QPainter, ink: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    cup = QPainterPath()
    cup.moveTo(-5.2, -1.2)
    cup.lineTo(3.4, -1.2)
    cup.cubicTo(3.4, 3.2, 1.6, 4.6, -0.9, 4.6)
    cup.cubicTo(-3.4, 4.6, -5.2, 3.2, -5.2, -1.2)
    p.drawPath(cup)
    p.drawRoundedRect(QRectF(-6.2, 5.0, 10.6, 1.5), 0.75, 0.75)
    pen = QPen(ink, 1.3)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(4.3, 0.9), 1.6, 1.5)
    steam = QPen(ink, 1.1)
    steam.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(steam)
    for dx in (-2.6, 0.6):
        s = QPainterPath(QPointF(dx, -2.6))
        s.cubicTo(dx - 1.2, -3.8, dx + 1.2, -4.8, dx, -6.2)
        p.drawPath(s)


def _bell(p: QPainter, ink: QColor) -> None:
    bell = QPainterPath()
    bell.moveTo(-5.6, 3.4)
    bell.quadTo(-4.0, 2.2, -4.0, -0.4)
    bell.cubicTo(-4.0, -3.8, -2.2, -5.2, 0.0, -5.2)
    bell.cubicTo(2.2, -5.2, 4.0, -3.8, 4.0, -0.4)
    bell.quadTo(4.0, 2.2, 5.6, 3.4)
    bell.closeSubpath()
    p.setPen(QPen(ink, 0.8))
    p.setBrush(ink)
    p.drawPath(bell)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(0.0, 4.9), 1.6, 1.4)
    p.drawEllipse(QPointF(0.0, -5.6), 1.0, 1.0)


def _skip(p: QPainter, ink: QColor) -> None:
    pen = QPen(ink, 1.1)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(ink)
    for x in (-5.6, 0.2):
        t = QPainterPath()
        t.moveTo(x, -4.2)
        t.lineTo(x + 5.2, 0.0)
        t.lineTo(x, 4.2)
        t.closeSubpath()
        p.drawPath(t)


_ICONS: dict[Reply, Callable[[QPainter, QColor], None]] = {
    Reply.STILL_WORKING: _laptop,
    Reply.JUST_BROWSING: _pointer,
    Reply.DONT_DISTURB: _moon,
    Reply.TAKE_BREAK: _cup,
    Reply.REMIND_LATER: _bell,
    Reply.SKIP: _skip,
}


def has_icon(reply: Reply) -> bool:
    return reply in _ICONS


def paint_icon(p: QPainter, reply: Reply, centre: QPointF, ink: QColor) -> None:
    """The reply's small icon (about ``ICON`` px), centred on ``centre``: a
    laptop, a pointer, a crescent moon, a teacup, a bell or a double chevron."""
    draw = _ICONS.get(reply)
    if draw is None:
        return
    p.save()
    try:
        p.translate(centre)
        draw(p, ink)
    finally:
        p.restore()


# -- decorations ---------------------------------------------------------------------------

DECORATION = 28.0  # the decoration's box, logical px
DECO_SCALE = 1.12  # the drawings below are made for a 25 px box


class Decoration(Enum):
    SPARKLES = "sparkles"  # greeting
    SPROUT = "sprout"  # check-in
    TEACUP = "teacup"  # break offer
    HEART = "heart"  # acknowledgement


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


def _star(x: float, y: float, s: float, waist: float = 0.24) -> QPainterPath:
    p = QPainterPath()
    k = s * waist
    p.moveTo(x, y - s)
    p.quadTo(x + k, y - k, x + s, y)
    p.quadTo(x + k, y + k, x, y + s)
    p.quadTo(x - k, y + k, x - s, y)
    p.quadTo(x - k, y - k, x, y - s)
    return p


def _sparkles(p: QPainter, dark: bool) -> None:
    gold, gold_edge = _c(248, 202, 92), _c(226, 168, 54)
    p.setPen(QPen(gold_edge, 0.9))
    p.setBrush(gold)
    p.drawPath(_star(2.0, -1.0, 9.6))
    p.setPen(QPen(_c(104, 186, 154), 0.7))
    p.setBrush(_c(150, 216, 188))
    p.drawPath(_star(-7.8, 6.6, 4.4))
    p.setPen(QPen(_c(232, 140, 160), 0.7))
    p.setBrush(_c(248, 178, 196))
    p.drawPath(_star(9.6, 8.4, 3.2))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(248, 202, 92, 220))
    p.drawEllipse(QPointF(-7.4, -6.4), 1.5, 1.5)
    p.setBrush(_c(255, 255, 255, 200 if not dark else 150))
    p.drawEllipse(QPointF(0.4, -3.0), 1.6, 1.6)


def _leaf(length: float, width: float, angle: float, at: QPointF) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(0, 0)
    p.cubicTo(length * 0.25, -width, length * 0.75, -width * 0.9, length, 0)
    p.cubicTo(length * 0.7, width * 0.75, length * 0.3, width * 0.8, 0, 0)
    t = QTransform()
    t.translate(at.x(), at.y())
    t.rotate(angle)
    return t.map(p)


def _sprout(p: QPainter, dark: bool) -> None:
    stem_c, edge = _c(96, 160, 88), _c(84, 146, 78)
    stem = QPen(stem_c, 1.7)
    stem.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(stem)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = QPainterPath(QPointF(-1.0, 11.0))
    s.cubicTo(-0.4, 6.0, -1.8, 2.0, 0.2, -2.0)
    p.drawPath(s)
    base = QPointF(0.2, -1.6)
    big = _leaf(15.5, 6.6, -38.0, base)
    small = _leaf(11.0, 5.0, -150.0, QPointF(-0.2, 0.4))
    for leaf, top, bottom in (
        (small, _c(170, 220, 140), _c(118, 186, 104)),
        (big, _c(182, 228, 150), _c(112, 182, 98)),
    ):
        g = QLinearGradient(leaf.boundingRect().topLeft(), leaf.boundingRect().bottomRight())
        g.setColorAt(0, top)
        g.setColorAt(1, bottom)
        p.setPen(QPen(edge, 0.9))
        p.setBrush(g)
        p.drawPath(leaf)
    vein = QPen(_c(240, 255, 228, 200 if not dark else 150), 0.9)
    vein.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(vein)
    a = math.radians(-38.0)
    p.drawLine(
        QPointF(base.x() + 2.5 * math.cos(a), base.y() + 2.5 * math.sin(a)),
        QPointF(base.x() + 11.0 * math.cos(a), base.y() + 11.0 * math.sin(a)),
    )


def _teacup(p: QPainter, dark: bool) -> None:
    outline = _c(206, 140, 100)
    # Saucer.
    p.setPen(QPen(outline, 0.9))
    p.setBrush(_c(246, 196, 162))
    p.drawEllipse(QPointF(0.0, 9.4), 11.6, 2.9)
    # Handle.
    handle = QPen(outline, 2.0)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(handle)
    p.drawEllipse(QPointF(8.2, 2.6), 3.0, 2.8)
    p.setPen(QPen(_c(255, 250, 242), 0.9))
    p.drawEllipse(QPointF(8.2, 2.6), 3.0, 2.8)
    # Cup.
    cup = QPainterPath()
    cup.moveTo(-8.4, -1.4)
    cup.lineTo(7.4, -1.4)
    cup.cubicTo(7.4, 5.6, 4.2, 9.0, -0.5, 9.0)
    cup.cubicTo(-5.2, 9.0, -8.4, 5.6, -8.4, -1.4)
    g = QLinearGradient(QPointF(-8.4, 0), QPointF(7.4, 0))
    g.setColorAt(0, _c(255, 253, 248))
    g.setColorAt(1, _c(246, 226, 208))
    p.setPen(QPen(outline, 1.0))
    p.setBrush(g)
    p.drawPath(cup)
    # Tea.
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(186, 112, 72))
    p.drawEllipse(QPointF(-0.5, -1.1), 7.2, 1.5)
    # Steam.
    steam = QPen(_c(196, 170, 150, 200) if not dark else _c(230, 214, 200, 190), 1.3)
    steam.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(steam)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for dx, top in ((-3.6, -10.0), (0.0, -12.4), (3.6, -10.0)):
        s = QPainterPath(QPointF(dx, -3.6))
        s.cubicTo(dx - 2.0, -5.6, dx + 2.0, top + 3.4, dx, top)
        p.drawPath(s)


def _heart_path(x: float, y: float, s: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(x, y + s * 0.78)
    p.cubicTo(x - s * 1.25, y, x - s * 0.75, y - s * 1.05, x, y - s * 0.42)
    p.cubicTo(x + s * 0.75, y - s * 1.05, x + s * 1.25, y, x, y + s * 0.78)
    return p


def _heart(p: QPainter, dark: bool) -> None:
    heart = _heart_path(-1.0, 3.0, 9.4)
    g = QRadialGradient(QPointF(-4.0, -0.5), 12.0)
    g.setColorAt(0, _c(252, 170, 186))
    g.setColorAt(1, _c(238, 112, 140))
    p.setPen(QPen(_c(222, 98, 126), 0.9))
    p.setBrush(QBrush(g))
    p.drawPath(heart)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(255, 255, 255, 190 if not dark else 140))
    p.drawEllipse(QPointF(-5.0, -0.6), 1.9, 1.3)
    # A couple of tiny tick marks, as if it just popped up.
    tick = QPen(_c(240, 130, 156), 1.6)
    tick.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(tick)
    p.drawLine(QPointF(7.4, -6.6), QPointF(9.6, -8.8))
    p.drawLine(QPointF(9.4, -2.2), QPointF(12.0, -2.8))
    p.drawLine(QPointF(3.4, -9.4), QPointF(4.0, -12.0))


_DECORATIONS: dict[Decoration, Callable[[QPainter, bool], None]] = {
    Decoration.SPARKLES: _sparkles,
    Decoration.SPROUT: _sprout,
    Decoration.TEACUP: _teacup,
    Decoration.HEART: _heart,
}


def paint_decoration(p: QPainter, kind: Decoration, centre: QPointF, dark: bool) -> None:
    """The bubble's illustration (about ``DECORATION`` px), centred on
    ``centre``: sparkles (greeting), a two-leaf sprout (check-in), a steaming
    teacup on a saucer (break offer) or a heart (acknowledgement)."""
    p.save()
    try:
        p.translate(centre)
        p.scale(DECO_SCALE, DECO_SCALE)
        _DECORATIONS[kind](p, dark)
    finally:
        p.restore()
