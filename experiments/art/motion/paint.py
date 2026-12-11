"""Paints a ``BubbleFrame`` with the current Mochi Cloud v3 look, and Moyena
with a ``CharacterFrame``, through the production renderer (read-only).

The bubble's layout, placement, cached backdrop and palette all come from a
production ``SpeechBubble`` (``bubble``); only the motion is new here. The
painter reads the frame's numbers and nothing else, so another visual
direction can replace this module and keep the timelines.

While the cloud is still forming (``frame.detail < 1``) it is drawn as a
plain, cheap shape: the v3 lobe circles (``bubble_art._ring``) gathered
towards the tail's base by ``spread`` and shrunk per lobe by the inflation
wave, the polygon through their centres filling the middle, and the tail.
Its border is a wide stroke under the fill (so overlapping circles show one
outline). Once every lobe is in place the full cached artwork (glow,
shading, border, illustration) fades in over it; from then on a frame is the
production paint: one pixmap and the text, under a transform.
"""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
    QTransform,
)

from experiments.art.motion.timing import BubbleFrame, CharacterFrame, ChipFrame, lerp
from moyena.appearance.expressions import FACES, apply_pose_eyes
from moyena.appearance.schema import Face, blend_faces
from moyena.character.pose import Pose
from moyena.ui import bubble_art
from moyena.ui.bubble_art import ICON, has_icon, paint_icon, tail_path
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import (
    CHIP_HEIGHT,
    CHIP_LEADING,
    CHIP_PAD,
    ICON_GAP,
    PILL_SHINE,
    SpeechBubble,
    _Chip,
)

PRESS_SQUASH = 0.07  # a fully pressed pill: 7 % shorter, as much wider (volume kept)
PRESS_SINK = 1.0  # px down when fully pressed
GLOW_LAYERS = (7.0, 4.5, 2.0)  # halo pen widths around the chosen pill


def bubble_transform(bubble: SpeechBubble, f: BubbleFrame) -> QTransform:
    """Scale ``grow`` and the volume-keeping squash about the tail's tip,
    along the axis the bubble grows out on (horizontal beside Moyena,
    vertical above or below), then the offset."""
    tip = bubble.tail_tip()
    along, across = f.grow * f.squash, f.grow / f.squash
    sx, sy = (along, across) if bubble._side().beside else (across, along)
    t = QTransform.fromTranslate(-tip.x(), -tip.y())
    t *= QTransform.fromScale(sx, sy)
    t *= QTransform.fromTranslate(tip.x() + f.dx, tip.y() + f.dy)
    return t


class _TailCache:
    """``SpeechBubble._tail_geometry`` (a search) once per shape."""

    def __init__(self) -> None:
        self.key: object = None
        self.value: tuple[QPointF, QPointF, float] | None = None

    def get(self, bubble: SpeechBubble) -> tuple[QPointF, QPointF, float]:
        cloud = bubble._shapes()[0]
        key = bubble._shape_key
        if self.value is None or key != self.key:
            self.value = bubble._tail_geometry(cloud)
            self.key = key
        return self.value


_tails: dict[int, _TailCache] = {}


def gather_point(bubble: SpeechBubble) -> QPointF:
    """Where the lobes gather at the start: just inside the tail's base, so
    the droplet buds off the tail and the cloud grows away from Moyena."""
    body = bubble._body_rect()
    tip, direction, depth = _tails.setdefault(id(bubble), _TailCache()).get(bubble)
    d = math.hypot(direction.x(), direction.y()) or 1.0
    ux, uy = direction.x() / d, direction.y() / d
    inset = depth + min(body.height(), body.width()) * 0.12
    a = QPointF(tip.x() - ux * inset, tip.y() - uy * inset)
    return QPointF(
        min(max(a.x(), body.left()), body.right()), min(max(a.y(), body.top()), body.bottom())
    )


def forming_shape(bubble: SpeechBubble, f: BubbleFrame) -> QPainterPath:
    """The cloud while it forms (window coordinates, before the transform)."""
    body = bubble._body_rect()
    ring = bubble_art._ring(body.width(), body.height())
    tip = bubble.tail_tip()
    a = gather_point(bubble)
    centres = [QPointF(body.left() + c.x, body.top() + c.y) for c in ring]
    dist = [math.hypot(c.x() - tip.x(), c.y() - tip.y()) for c in centres]
    lo, hi = min(dist), max(dist)
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    moved = []
    for c, d, circle in zip(centres, dist, ring, strict=True):
        rank = (d - lo) / (hi - lo) if hi > lo else 0.0
        r = circle.r * (f.lobes.amount(rank) if f.lobes is not None else 1.0)
        m = QPointF(lerp(a.x(), c.x(), f.spread), lerp(a.y(), c.y(), f.spread))
        moved.append(m)
        path.addEllipse(m, r, r)
    path.addPolygon(QPolygonF(moved))
    path.closeSubpath()
    cache = _tails.setdefault(id(bubble), _TailCache())
    t_tip, direction, depth = cache.get(bubble)
    path.addPath(tail_path(t_tip, direction, depth * f.tail))
    return path


def _body_brush(bubble: SpeechBubble) -> QBrush:
    pal = bubble.palette_now()
    body = bubble._body_rect()
    centre = QPointF(body.center().x(), body.top() + body.height() * 0.42)
    g = QRadialGradient(QPointF(0, 0), 1.0)
    g.setColorAt(0.0, pal.body_top)
    g.setColorAt(0.55, pal.body_top)
    g.setColorAt(1.0, pal.body_bottom)
    brush = QBrush(g)
    brush.setTransform(
        QTransform.fromScale(body.width() * 0.62, body.height() * 0.70)
        * QTransform.fromTranslate(centre.x(), centre.y())
    )
    return brush


def paint_forming(p: QPainter, bubble: SpeechBubble, f: BubbleFrame) -> None:
    pal = bubble.palette_now()
    shape = forming_shape(bubble, f)
    edge = QColor(pal.border)
    edge.setAlpha(min(255, edge.alpha() + 60))
    pen = QPen(edge, 2.0)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if p.opacity() >= 0.999:
        # Each circle's edge; the fill covers the inner ones. Not while
        # translucent: the inner edges would show through the fill.
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_body_brush(bubble))
    p.drawPath(shape)


def paint_bubble(p: QPainter, bubble: SpeechBubble, f: BubbleFrame) -> None:
    """One frame of the bubble (the painter is on the bubble's window)."""
    if not f.visible or f.opacity <= 0.0:
        return
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        moving = f.grow != 1.0 or f.squash != 1.0
        if moving:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setTransform(bubble_transform(bubble, f), True)
        if f.detail < 1.0:
            p.setOpacity(f.opacity)
            paint_forming(p, bubble, f)
        if f.detail > 0.0:
            p.setOpacity(f.opacity * f.detail)
            dpr = p.device().devicePixelRatioF()
            p.drawPixmap(QPointF(0, 0), bubble._backdrop_for(dpr))
        if f.content > 0.0:
            p.setOpacity(f.opacity * f.content)
            paint_content(p, bubble, f)
    finally:
        p.restore()


def _alpha(c: QColor, k: float) -> QColor:
    out = QColor(c)
    out.setAlphaF(max(0.0, min(1.0, c.alphaF() * k)))
    return out


def paint_content(p: QPainter, bubble: SpeechBubble, f: BubbleFrame) -> None:
    """The message and the pills, as ``SpeechBubble._paint_content`` draws
    them, plus the frame's word alphas, text pulse and pill motion."""
    pal = bubble.palette_now()
    origin = bubble._body_rect().topLeft()
    text = bubble._text_rect.translated(origin)
    p.save()
    if f.text_scale != 1.0:
        c = text.center()
        p.translate(c)
        p.scale(f.text_scale, f.text_scale)
        p.translate(-c)
    p.setFont(bubble._font)
    if f.words is None:
        p.setPen(pal.ink)
        bubble._draw_lines(
            p,
            bubble._font,
            bubble.lines,
            left=text.left(),
            centre_y=text.center().y(),
            pitch=bubble.pitch,
        )
    else:
        fm = QFontMetricsF(bubble._font)
        cap = fm.capHeight()
        n = len(bubble.lines)
        first = text.center().y() - (cap + bubble.pitch * (n - 1)) / 2 + cap
        index = 0
        for i, line in enumerate(bubble.lines):
            pos = 0
            for word in line.split(" "):
                a = f.words.alpha(index)
                index += 1
                if a > 0.0:
                    p.setPen(_alpha(pal.ink, a))
                    x = text.left() + fm.horizontalAdvance(line[:pos])
                    p.drawText(QPointF(x, first + i * bubble.pitch), word)
                pos += len(word) + 1
    p.restore()
    p.setFont(bubble._chip_font)
    for i, chip in enumerate(bubble.chips):
        cf = f.chips[i] if i < len(f.chips) else ChipFrame()
        _paint_chip(p, bubble, chip.rect.translated(origin), chip, cf, i == bubble._hover)


def _paint_chip(  # noqa: PLR0915, PLR0917
    p: QPainter, bubble: SpeechBubble, r: QRectF, chip: _Chip, cf: ChipFrame, hovered: bool
) -> None:
    if cf.opacity <= 0.0:
        return
    pal = bubble.palette_now()
    p.save()
    p.setOpacity(p.opacity() * cf.opacity)
    radius = CHIP_HEIGHT / 2
    hover = hovered or cf.lift > 0.3 or cf.press > 0.05
    c = r.center()
    sy = 1.0 - PRESS_SQUASH * cf.press
    sx = 1.0 / sy
    if cf.glow > 0.0:
        base = pal.primary_fill if chip.primary else pal.chip_edge
        for i, w in enumerate(GLOW_LAYERS):
            g = QColor(base)
            g.setAlpha(round((26 + 18 * i) * cf.glow))
            pen = QPen(g, w)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            gr = _scaled(r, c, cf.scale, cf.scale)
            p.drawRoundedRect(
                gr.adjusted(-1, -1, 1, 1), radius * cf.scale + 1, radius * cf.scale + 1
            )
    if cf.lift > 0.0:
        shade = QColor(70, 50, 20, round(34 * min(cf.lift / 1.5, 1.0)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shade)
        p.drawRoundedRect(r.translated(0, 1.6).adjusted(1, 0, -1, 0), radius, radius)
    p.translate(c.x(), c.y() - cf.lift + PRESS_SINK * max(cf.press, 0.0))
    p.scale(sx * cf.scale, sy * cf.scale)
    p.translate(-c.x(), -c.y())
    fill = QLinearGradient(r.topLeft(), r.bottomLeft())
    if chip.primary:
        base = pal.primary_hover if hover else pal.primary_fill
        fill.setColorAt(0.0, base.lighter(PILL_SHINE[0]))
        fill.setColorAt(1.0, base)
        p.setPen(QPen(pal.primary_edge, 1.0))
        p.setBrush(fill)
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        ink = pal.primary_ink
    else:
        base = pal.chip_hover if hover else pal.chip_fill
        fill.setColorAt(0.0, base.lighter(PILL_SHINE[1]))
        fill.setColorAt(1.0, base)
        p.setPen(QPen(pal.primary_fill if hover else pal.chip_edge, 1.3))
        p.setBrush(fill)
        p.drawRoundedRect(r.adjusted(0.65, 0.65, -0.65, -0.65), radius, radius)
        ink = pal.chip_ink
    gloss = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + radius))
    gloss.setColorAt(0.0, pal.pill_gloss)
    gloss.setColorAt(1.0, Qt.GlobalColor.transparent)
    p.setPen(QPen(gloss, 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r.adjusted(1.6, 1.6, -1.6, -1.6), radius - 1.6, radius - 1.6)
    left = r.left() + CHIP_PAD
    if has_icon(chip.reply):
        paint_icon(p, chip.reply, QPointF(left + ICON / 2, c.y()), ink)
        left += ICON + ICON_GAP
    p.setPen(ink)
    bubble._draw_lines(
        p, bubble._chip_font, chip.lines, left=left, centre_y=c.y(), pitch=CHIP_LEADING
    )
    p.restore()


def _scaled(r: QRectF, c: QPointF, sx: float, sy: float) -> QRectF:
    w, h = r.width() * sx, r.height() * sy
    return QRectF(c.x() - w / 2, c.y() - h / 2, w, h)


# -- Moyena ----------------------------------------------------------------------------


def character_face_and_pose(cf: CharacterFrame) -> tuple[Pose, Face]:
    face = blend_faces(FACES[cf.from_expression], FACES[cf.expression], cf.mix)
    face = apply_pose_eyes(face, "open", cf.expression)
    changes: dict[str, float] = {}
    if cf.eye_widen:
        changes["eye_scale"] = min(1.6, face.eye_scale + cf.eye_widen)
    if cf.brow_raise:
        changes["brows"] = max(face.brows, min(1.0, cf.brow_raise * 1.4))
        changes["brow_raise"] = min(1.0, face.brow_raise + cf.brow_raise)
    if cf.gaze_y:
        changes["gaze_y"] = max(-1.0, min(1.0, face.gaze_y + cf.gaze_y))
    if cf.smile:
        changes["mouth_size"] = max(face.mouth_size, cf.smile)
        changes["mouth_curve"] = lerp(face.mouth_curve, 0.9, cf.smile)
        changes["mouth_width"] = lerp(face.mouth_width, 0.16, cf.smile)
        changes["mouth_open"] = lerp(face.mouth_open, 0.0, cf.smile)
    if changes:
        face = replace(face, **changes)  # type: ignore[arg-type]
    pose = Pose(lift=cf.lift, squash=cf.squash, eyes="open", stretch=cf.stretch, look=cf.look)
    return pose, face


def paint_character(
    p: QPainter, renderer: CharacterRenderer, rect: QRectF, cf: CharacterFrame
) -> None:
    """Moyena in ``rect`` (its window) with the frame's pose and face."""
    pose, face = character_face_and_pose(cf)
    p.save()
    try:
        p.translate(rect.topLeft())
        renderer.draw(p, rect.width(), rect.height(), pose, face, closure=0.0)
    finally:
        p.restore()
