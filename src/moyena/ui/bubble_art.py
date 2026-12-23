"""The speech bubble's art ("Illustrated storybook"): a page from Moyena's book.

Moyena holds up a page from a small picture book. It is warm paper (a plum
night page with gold ink in the dark theme) with an inked edge that is
heavier on the shadow side, one dog-eared top corner (away from Moyena) and
a second page peeking out below it instead of a drop shadow. There is no
glow and no blur. A curled, tapering tail grows out of the page's edge and
points at her (``Tail``, on whichever side she is).

When the line has answers, the page is an open book: a small chapter-head
picture over the message on the left page, the answers stacked on the right
page as bookplates (one line each, the first filled with the kind's ink),
a soft shade into the spine and a ribbon bookmark hanging out of it. A line
without answers is a single page with its picture beside the message.

Each kind (``BubbleTone``) has its own picture and ink: a sunrise in amber
for a greeting, an hourglass in jade (the character's own outline colour)
for a check-in, a teacup in plum for a break offer, a crescent moon in rose
for an acknowledgement. The pictures are drawn bold and simple (a few large
shapes, one ink line) so they still read at 1x.

Shapes are laid out in an art box (``Plan``); the tail is drawn on top of
it (``paint_page`` with a tail), so the page can be cached once and only the
tail's patch drawn again when the tail moves. Nothing here is random: the
same text, kind and side always give the same page.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from moyena.dialogue.feedback import Reply


class BubbleTone(Enum):
    """What the bubble is saying; picks its picture and its ink."""

    GREETING = "greeting"
    CHECK_IN = "check_in"
    BREAK = "break"
    ACK = "ack"


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


def alpha(c: QColor, a: int) -> QColor:
    out = QColor(c)
    out.setAlpha(a)
    return out


def mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


# -- paper and ink ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Paper:
    page: QColor
    page_edge: QColor  # the page darkens a little towards its edge
    back: QColor  # the page underneath
    rule: QColor  # the inked edge
    ink: QColor  # the message
    plate: QColor  # an answer's paper
    on_accent: QColor  # a label on the kind's ink


LIGHT = Paper(
    page=_c(255, 249, 234),
    page_edge=_c(247, 235, 210),
    back=_c(236, 221, 192),
    rule=_c(92, 64, 78),
    ink=_c(52, 38, 50),
    plate=_c(255, 253, 246),
    on_accent=_c(255, 250, 238),
)
DARK = Paper(
    page=_c(48, 41, 74),
    page_edge=_c(38, 32, 60),
    back=_c(30, 26, 47),
    rule=_c(218, 182, 108),
    ink=_c(248, 238, 216),
    plate=_c(60, 52, 90),
    on_accent=_c(34, 28, 52),
)

# The kind's ink: light theme, dark theme. The check-in's jade is taken from
# Moyena's own outline, so the greens agree.
INKS = {
    BubbleTone.GREETING: (_c(146, 80, 14), _c(244, 198, 110)),
    BubbleTone.CHECK_IN: (_c(34, 104, 86), _c(140, 218, 190)),
    BubbleTone.BREAK: (_c(108, 68, 136), _c(212, 184, 240)),
    BubbleTone.ACK: (_c(160, 56, 90), _c(246, 170, 194)),
}
RADIUS = {BubbleTone.GREETING: 15.0, BubbleTone.CHECK_IN: 9.0, BubbleTone.BREAK: 12.0}
RADIUS_ACK = 18.0


def paper_for(dark: bool) -> Paper:
    return DARK if dark else LIGHT


@dataclass(frozen=True, slots=True)
class Palette:
    """The colours drawn per paint (text and answers)."""

    ink: QColor  # the message
    lead: QColor  # the lead-in: the kind's ink
    accent: QColor  # the kind's ink: the primary answer, the hover wash, the glow
    on_accent: QColor  # the primary answer's label
    primary_hover: QColor
    primary_press: QColor  # Reduce Motion: a pressed answer only changes colour
    plate: QColor
    plate_hover: QColor
    plate_press: QColor
    plate_edge: QColor
    label: QColor
    rule: QColor  # the page's ink: an answer's paper edge


def palette_for(tone: BubbleTone, dark: bool) -> Palette:
    paper = paper_for(dark)
    accent = INKS[tone][1 if dark else 0]
    if dark:
        return Palette(
            ink=paper.ink,
            lead=accent,
            accent=accent,
            on_accent=paper.on_accent,
            primary_hover=accent.lighter(110),
            primary_press=mix(accent, paper.page, 0.25),
            plate=paper.plate,
            plate_hover=mix(paper.plate, accent, 0.16),
            plate_press=mix(paper.plate, accent, 0.3),
            plate_edge=alpha(accent, 210),
            label=paper.ink,
            rule=paper.rule,
        )
    return Palette(
        ink=paper.ink,
        lead=accent,
        accent=accent,
        on_accent=paper.on_accent,
        primary_hover=accent.lighter(112),
        primary_press=accent.darker(125),
        plate=paper.plate,
        plate_hover=mix(paper.plate, accent, 0.1),
        plate_press=mix(paper.plate, accent, 0.2),
        plate_edge=alpha(accent, 200),
        label=paper.ink,
        rule=paper.rule,
    )


# -- layout (logical px at 1x) ---------------------------------------------------------------

MARGIN_L, MARGIN_T, MARGIN_R, MARGIN_B = 3.0, 4.0, 5.0, 3.0
BACK = (1.6, 3.0)  # the page underneath peeks out this far
BOW = 1.4  # the page's sides are a little pillowed
DOG_EAR = 11.0
# A spread: the message on the left page, the answers on the right one.
SPREAD_PAD_X, SPREAD_PAD_Y, INNER = 13.0, 9.0, 12.0
HEAD_R, HEAD_GAP = 13.5, 3.0  # the chapter-head picture over the message
HEAD_R_LEAST = 11.0
PLATE_H, PLATE_GAP = 26.0, 4.0
PLATE_PAD, ICON, ICON_GAP = 10.0, 13.0, 6.0
RIBBON = 10.0  # how far the bookmark hangs below the page
# A single page: the message, its picture beside it.
SINGLE_PAD_X, SINGLE_PAD_Y = 17.0, 12.0
PIC_R, PIC_GAP = 16.0, 12.0

Box = tuple[float, float, float, float]  # x, y, width, height


@dataclass(frozen=True, slots=True)
class Plan:
    """A bubble's shapes in its art box (the window without the tail's and
    the motion's room). ``toward`` is where Moyena is: +1 to the right, -1
    to the left. Only the dog-eared corner turns away from her; the text,
    the picture and the answers never move."""

    tone: BubbleTone
    size: tuple[int, int]  # the art box, whole logical px
    page: Box
    gutter: float | None  # the spine of an open book
    text: Box  # the text block
    centred: bool
    picture: tuple[float, float, float]  # centre x, y and radius
    answers: tuple[Box, ...]
    toward: int = 1

    def oriented(self, toward: int) -> Plan:
        return self if toward == self.toward else replace(self, toward=toward)

    @property
    def spread(self) -> bool:
        return self.gutter is not None


def plate_width(label_width: float) -> float:
    return math.ceil(PLATE_PAD + ICON + ICON_GAP + label_width + PLATE_PAD + 2.0)


def plan(tone: BubbleTone, text_size: tuple[float, float], plate_w: float, answers: int) -> Plan:
    """Lay out a page (or, with answers, an open book) around the text."""
    text_w, text_h = text_size
    x0, y0 = MARGIN_L + BOW, MARGIN_T
    gutter: float | None = None
    boxes: list[Box] = []
    if answers:
        col_h = answers * PLATE_H + (answers - 1) * PLATE_GAP
        # The chapter head is smaller over a long (three-line) message, so
        # the left page is never taller than the answers' column.
        head = min(HEAD_R, max(HEAD_R_LEAST, (col_h - HEAD_GAP - text_h) / 2.0))
        left_w = max(text_w, 2 * head + 40.0)
        left_h = 2 * head + HEAD_GAP + text_h
        content_h = max(left_h, col_h)
        pw = SPREAD_PAD_X + left_w + 2 * INNER + plate_w + SPREAD_PAD_X
        ph = content_h + 2 * SPREAD_PAD_Y
        lx = x0 + SPREAD_PAD_X
        gutter = lx + left_w + INNER
        top = y0 + SPREAD_PAD_Y + (content_h - left_h) / 2.0
        picture = (lx + left_w / 2.0, top + head, head)
        text = (lx + (left_w - text_w) / 2.0, top + 2 * head + HEAD_GAP, text_w, text_h)
        by = y0 + SPREAD_PAD_Y + (content_h - col_h) / 2.0
        rx = gutter + INNER
        boxes = [(rx, by + i * (PLATE_H + PLATE_GAP), plate_w, PLATE_H) for i in range(answers)]
        bottom = y0 + ph + max(RIBBON, BACK[1] + 1.0)
        centred = True
    else:
        content_h = max(text_h, 2 * PIC_R)
        pw = SINGLE_PAD_X + text_w + PIC_GAP + 2 * PIC_R + SINGLE_PAD_X - 2.0
        ph = content_h + 2 * SINGLE_PAD_Y
        text = (x0 + SINGLE_PAD_X, y0 + SINGLE_PAD_Y + (content_h - text_h) / 2.0, text_w, text_h)
        picture = (x0 + pw - SINGLE_PAD_X - PIC_R + 2.0, y0 + ph / 2.0, PIC_R)
        bottom = y0 + ph + BACK[1] + 1.0
        centred = False
    width = math.ceil(x0 + pw + BOW + BACK[0] + MARGIN_R)
    height = math.ceil(bottom + MARGIN_B)
    return Plan(
        tone, (width, height), (x0, y0, pw, ph), gutter, text, centred, picture, tuple(boxes)
    )


def _radius(tone: BubbleTone) -> float:
    return RADIUS.get(tone, RADIUS_ACK)


# -- the page's shapes -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageShape:
    page: QPainterPath  # the front page, dog-ear cut off
    flap: QPainterPath  # the folded corner, lying on it
    ribbon: QPainterPath | None


@lru_cache(maxsize=32)
def page_shape(p: Plan) -> PageShape:
    """A rounded page with gently pillowed sides (an open book's top and
    bottom edges curl into the spine) and its top corner away from Moyena
    dog-eared. Built once per plan."""
    x, y, w, h = p.page
    r = min(_radius(p.tone), h / 2.0 - 1.0)
    s = 1.0 if p.toward > 0 else -1.0
    # The dog-eared corner is nearly square, so the fold has a corner to fold.
    tl, tr = (2.0, r) if s > 0 else (r, 2.0)
    br = bl = r
    x0, y0, x1, y1 = x, y, x + w, y + h
    k = 0.5523
    path = QPainterPath(QPointF(x0 + tl, y0))
    g = p.gutter
    if g is None:
        path.cubicTo(x0 + w * 0.35, y0 - BOW, x1 - w * 0.35, y0 - BOW, x1 - tr, y0)
    else:
        path.cubicTo(x0 + tl + 30, y0 - 2.2, g - 26, y0 - 1.8, g, y0 + 2.6)
        path.cubicTo(g + 26, y0 - 1.8, x1 - tr - 30, y0 - 2.2, x1 - tr, y0)
    path.cubicTo(x1 - tr + k * tr, y0, x1, y0 + tr - k * tr, x1, y0 + tr)
    path.cubicTo(x1 + BOW, y0 + h * 0.35, x1 + BOW, y1 - h * 0.35, x1, y1 - br)
    path.cubicTo(x1, y1 - br + k * br, x1 - br + k * br, y1, x1 - br, y1)
    if g is None:
        path.cubicTo(x1 - w * 0.35, y1 + BOW, x0 + w * 0.35, y1 + BOW, x0 + bl, y1)
    else:
        path.cubicTo(x1 - br - 30, y1 + 1.6, g + 26, y1 + 1.4, g, y1 - 1.4)
        path.cubicTo(g - 26, y1 + 1.4, x0 + bl + 30, y1 + 1.6, x0 + bl, y1)
    path.cubicTo(x0 + bl - k * bl, y1, x0, y1 - bl + k * bl, x0, y1 - bl)
    path.cubicTo(x0 - BOW, y1 - h * 0.35, x0 - BOW, y0 + h * 0.35, x0, y0 + tl)
    path.cubicTo(x0, y0 + tl - k * tl, x0 + tl - k * tl, y0, x0 + tl, y0)
    path.closeSubpath()
    page, flap = _dog_ear(path, x0 if s > 0 else x1, y0, s)
    ribbon = None if g is None else _ribbon(g, y1)
    return PageShape(page, flap, ribbon)


def _dog_ear(
    page: QPainterPath, cx: float, y0: float, s: float
) -> tuple[QPainterPath, QPainterPath]:
    """The page with its corner at (``cx``, ``y0``) folded over (``s``: +1
    the left corner, -1 the right one), and the folded flap lying on it."""
    d = DOG_EAR
    cut = QPainterPath(QPointF(cx + s * d, y0 - 4))
    cut.lineTo(cx - s * 4, y0 - 4)
    cut.lineTo(cx - s * 4, y0 + d + 4)
    cut.lineTo(cx, y0 + d)
    cut.lineTo(cx + s * d, y0)
    cut.closeSubpath()
    flap = QPainterPath(QPointF(cx + s * d, y0))
    flap.lineTo(cx, y0 + d)
    flap.quadTo(QPointF(cx + s * d * 0.8, y0 + d * 0.96), QPointF(cx + s * d * 0.93, y0 + d * 0.93))
    flap.quadTo(QPointF(cx + s * d * 0.98, y0 + d * 0.5), QPointF(cx + s * d, y0))
    flap.closeSubpath()
    return page.subtracted(cut).simplified(), flap


def _ribbon(gutter: float, bottom: float) -> QPainterPath:
    """A ribbon bookmark hanging out of the spine, its end cut in a V."""
    rw, rx = 9.0, gutter + 2.0
    top, end = bottom - 10.0, bottom + RIBBON
    ribbon = QPainterPath(QPointF(rx, top))
    ribbon.lineTo(rx + rw, top)
    ribbon.lineTo(rx + rw, end)
    ribbon.lineTo(rx + rw / 2.0, end - 3.6)
    ribbon.lineTo(rx, end)
    ribbon.closeSubpath()
    return ribbon


def silhouette(p: Plan, tail: QPainterPath | None = None) -> list[QPainterPath]:
    """Everything drawn in the art box (and the tail, if given): what the
    window's mask must keep."""
    shape = page_shape(p)
    out = [shape.page, shape.page.translated(*BACK)]
    if shape.ribbon is not None:
        out.append(shape.ribbon)
    if tail is not None:
        out.append(tail)
    return out


# -- the tail ---------------------------------------------------------------------------------

TAIL_LEN = 19.0  # beside: from the page's edge to the tip
TAIL_DOWN = 17.0  # above or below: from the page's edge to the tip
TAIL_BASE = 10.0  # the horn's half-width where it leaves the page
TIP_INK = 1.4  # the inked line's reach past the drawn point (pen and nib)


@dataclass(frozen=True, slots=True)
class Tail:
    """A curled, tapering horn from ``root`` (on the page's edge) to
    ``tip``; ``out`` is the unit direction out of that edge."""

    root: tuple[float, float]
    tip: tuple[float, float]
    out: tuple[float, float]

    def path(self) -> QPainterPath:
        rx, ry = self.root
        tx, ty = self.tip
        ox, oy = self.out
        ax, ay = -oy, ox  # across the edge, towards the side the tip curls to
        d = (tx - rx) * ax + (ty - ry) * ay
        if d < 0:
            ax, ay, d = -ax, -ay, -d
        # The drawn point stops short of the tip by the ink's own width, so
        # the inked line ends at the tip.
        length = (tx - rx) * ox + (ty - ry) * oy - TIP_INK

        def at(u: float, v: float) -> QPointF:
            return QPointF(rx + u * ox + v * ax, ry + u * oy + v * ay)

        b = TAIL_BASE
        path = QPainterPath(at(-7.0, -b - 4.0))
        # The upper edge leaves the page in a soft fillet, then sweeps out
        # and curls down onto the tip.
        path.cubicTo(at(-1.5, -b - 0.6), at(0.5, -b + 0.6), at(3.0, -b + 1.0))
        path.cubicTo(at(0.62 * length, -b + 1.6), at(length - 1.5, d - 7.0), at(length, d))
        # The lower edge, back from the tip into the page.
        path.cubicTo(at(length - 8.0, d - 1.8), at(0.3 * length, b - 0.4), at(2.0, b))
        path.cubicTo(at(0.2, b + 0.4), at(-1.5, b + 1.4), at(-7.0, b + 4.0))
        path.closeSubpath()
        return path

    def bounds(self) -> QRectF:
        return self.path().boundingRect()


# -- painting the page ------------------------------------------------------------------------


def paint_page(p: QPainter, plan_: Plan, dark: bool, tail: QPainterPath | None = None) -> None:
    """The page in art box coordinates: the bookmark, the page underneath,
    the front page (and its tail, if given) with its inked edge, the
    dog-ear, the spine and the picture. Painted once into the cache."""
    paper = paper_for(dark)
    accent = INKS[plan_.tone][1 if dark else 0]
    shape = page_shape(plan_)
    page = shape.page
    front = page if tail is None else page.united(tail).simplified()
    x, y, w, h = plan_.page
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if shape.ribbon is not None:
            r = shape.ribbon.boundingRect()
            satin = QLinearGradient(r.left(), 0, r.right(), 0)
            satin.setColorAt(0.0, accent.darker(112))
            satin.setColorAt(0.5, accent.lighter(115))
            satin.setColorAt(1.0, accent.darker(118))
            p.setPen(QPen(alpha(paper.rule, 170), 0.9))
            p.setBrush(satin)
            p.drawPath(shape.ribbon)
        # The page underneath, peeking out along the bottom and the side.
        p.setBrush(paper.back)
        p.setPen(QPen(alpha(paper.rule, 120), 1.0))
        p.drawPath(page.translated(*BACK))
        grad = QRadialGradient(
            QPointF(x + w * 0.4, y + h * 0.3), max(w * 0.7, h * 1.1), QPointF(x + w * 0.4, y)
        )
        grad.setColorAt(0.0, paper.page)
        grad.setColorAt(0.75, paper.page)
        grad.setColorAt(1.0, paper.page_edge)
        p.setBrush(grad)
        p.setPen(QPen(paper.rule, 1.25))
        p.drawPath(front)
        # A nib's weight: the line is heavier on the shadow side.
        weight = front.translated(0.55, 0.9).subtracted(front)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(paper.rule)
        p.drawPath(weight)
        # The dog-ear, folded over.
        fr = shape.flap.boundingRect()
        fold = QLinearGradient(fr.topLeft(), fr.bottomRight())
        fold.setColorAt(0.0, paper.back.darker(104) if not dark else paper.back.lighter(130))
        fold.setColorAt(1.0, paper.page_edge)
        p.setBrush(fold)
        p.setPen(QPen(alpha(paper.rule, 210), 1.0))
        p.drawPath(shape.flap)
        if plan_.gutter is not None:
            _paint_spine(p, plan_, page, dark)
        paint_picture(p, plan_.tone, plan_.picture, dark)
    finally:
        p.restore()


def _paint_spine(p: QPainter, plan_: Plan, page: QPainterPath, dark: bool) -> None:
    """The fold between the two pages: a soft shade either side of a fine
    line, as the paper curves into the binding."""
    g = plan_.gutter
    assert g is not None
    paper = paper_for(dark)
    _, y, _, h = plan_.page
    shade = QLinearGradient(g - 18, 0, g + 18, 0)
    base = QColor(0, 0, 0) if dark else QColor(paper.rule)
    for at, a in ((0.0, 0), (0.4, 20), (0.5, 40), (0.6, 20), (1.0, 0)):
        shade.setColorAt(at, alpha(base, round(a * (1.7 if dark else 1.0))))
    p.save()
    p.setClipPath(page, Qt.ClipOperation.IntersectClip)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(shade)
    p.drawRect(QRectF(g - 18, y - 4, 36, h + 8))
    p.setPen(QPen(alpha(paper.rule, 130), 0.9))
    p.drawLine(QPointF(g, y + 3), QPointF(g, y + h - 2))
    p.restore()


# -- the pictures -----------------------------------------------------------------------------


def _pen(c: QColor, w: float) -> QPen:
    pen = QPen(c, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def paint_picture(
    p: QPainter, tone: BubbleTone, at: tuple[float, float, float], dark: bool
) -> None:
    """The kind's picture in an inked ring: a few large flat shapes and one
    ink line, drawn for its size (``at``: centre and radius)."""
    cx, cy, r = at
    paper = paper_for(dark)
    disc = QPainterPath()
    disc.addEllipse(QPointF(cx, cy), r, r)
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setClipPath(disc, Qt.ClipOperation.IntersectClip)
        p.translate(cx, cy)
        p.scale(r / 16.0, r / 16.0)  # every scene is drawn for a radius of 16
        _SCENES[tone](p, dark)
    finally:
        p.restore()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(paper.rule, 1.3))
    p.drawEllipse(QPointF(cx, cy), r, r)
    p.restore()


DUSK = _c(70, 60, 104)  # on the night page, a pale sky is dimmed towards this


def _sky(p: QPainter, top: QColor, bottom: QColor, dark: bool) -> None:
    g = QLinearGradient(0, -16, 0, 16)
    dim = dark and top.lightness() > 150  # a night sky is already dark
    g.setColorAt(0.0, mix(top, DUSK, 0.22) if dim else top)
    g.setColorAt(1.0, mix(bottom, DUSK, 0.22) if dim else bottom)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawRect(QRectF(-17, -17, 34, 34))


INK_LINE = _c(84, 52, 56)


def _sunrise(p: QPainter, dark: bool) -> None:
    """A big sun coming up over a hill, three rays."""
    _sky(p, _c(255, 214, 160), _c(255, 238, 206), dark)
    p.setPen(_pen(_c(214, 120, 30), 2.0))
    for deg in (-150, -90, -30):
        t = math.radians(deg)
        p.drawLine(
            QPointF(11.0 * math.cos(t), 4.0 + 11.0 * math.sin(t)),
            QPointF(14.5 * math.cos(t), 4.0 + 14.5 * math.sin(t)),
        )
    p.setPen(QPen(INK_LINE, 1.4))
    p.setBrush(_c(250, 168, 56))
    p.drawEllipse(QPointF(0.0, 4.0), 8.0, 8.0)
    hill = QPainterPath(QPointF(-17, 6))
    hill.cubicTo(QPointF(-6, 1), QPointF(6, 10), QPointF(17, 5))
    hill.lineTo(17, 17)
    hill.lineTo(-17, 17)
    hill.closeSubpath()
    p.setBrush(_c(132, 178, 96))
    p.drawPath(hill)


def _hourglass(p: QPainter, dark: bool) -> None:
    """A tall hourglass, its sand running down."""
    _sky(p, _c(212, 236, 226), _c(238, 246, 238), dark)
    glass = QPainterPath(QPointF(-7.5, -10.5))
    glass.lineTo(7.5, -10.5)
    glass.cubicTo(QPointF(7.5, -3.0), QPointF(1.6, -2.0), QPointF(1.6, 0.0))
    glass.cubicTo(QPointF(1.6, 2.0), QPointF(7.5, 3.0), QPointF(7.5, 10.5))
    glass.lineTo(-7.5, 10.5)
    glass.cubicTo(QPointF(-7.5, 3.0), QPointF(-1.6, 2.0), QPointF(-1.6, 0.0))
    glass.cubicTo(QPointF(-1.6, -2.0), QPointF(-7.5, -3.0), QPointF(-7.5, -10.5))
    glass.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(255, 255, 255, 190))
    p.drawPath(glass)
    sand = _c(236, 168, 70)
    p.setBrush(sand)
    top = QPainterPath(QPointF(-5.2, -5.0))
    top.lineTo(5.2, -5.0)
    top.quadTo(QPointF(1.0, -1.0), QPointF(0.0, 0.0))
    top.quadTo(QPointF(-1.0, -1.0), QPointF(-5.2, -5.0))
    p.drawPath(top)
    pile = QPainterPath(QPointF(-7.2, 10.5))
    pile.quadTo(QPointF(0.0, 1.5), QPointF(7.2, 10.5))
    pile.closeSubpath()
    p.drawPath(pile)
    p.setPen(_pen(sand, 1.3))
    p.drawLine(QPointF(0.0, 0.0), QPointF(0.0, 6.0))
    p.setPen(QPen(INK_LINE, 1.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(glass)
    p.setPen(QPen(INK_LINE, 1.0))
    p.setBrush(_c(34, 104, 86))
    p.drawRoundedRect(QRectF(-10.5, -14.0, 21.0, 4.0), 1.6, 1.6)
    p.drawRoundedRect(QRectF(-10.5, 10.0, 21.0, 4.0), 1.6, 1.6)


def _teacup(p: QPainter, dark: bool) -> None:
    """A round teacup on its saucer, one curl of steam."""
    _sky(p, _c(234, 224, 244), _c(246, 240, 248), dark)
    p.setPen(QPen(INK_LINE, 1.4))
    p.setBrush(_c(222, 206, 236))
    p.drawEllipse(QPointF(0.0, 10.5), 13.5, 3.2)
    cup = QPainterPath(QPointF(-10.0, -1.0))
    cup.lineTo(9.0, -1.0)
    cup.cubicTo(QPointF(9.0, 6.5), QPointF(4.5, 10.0), QPointF(-0.5, 10.0))
    cup.cubicTo(QPointF(-5.5, 10.0), QPointF(-10.0, 6.5), QPointF(-10.0, -1.0))
    cup.closeSubpath()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(10.0, 3.0), 3.6, 3.4)
    p.setBrush(_c(255, 253, 248))
    p.drawPath(cup)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(108, 68, 136))
    p.drawRect(QRectF(-9.6, 2.0, 18.2, 3.2))
    p.setPen(_pen(INK_LINE, 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    steam = QPainterPath(QPointF(-1.0, -4.0))
    steam.cubicTo(QPointF(-4.5, -7.0), QPointF(3.0, -9.5), QPointF(-0.5, -13.5))
    p.drawPath(steam)


def _moon(p: QPainter, dark: bool) -> None:
    """A big crescent moon and one star in a night sky."""
    _sky(p, _c(62, 58, 118), _c(118, 86, 150), dark)
    moon = QPainterPath()
    moon.addEllipse(QPointF(-2.0, 1.0), 10.0, 10.0)
    bite = QPainterPath()
    bite.addEllipse(QPointF(4.0, -3.5), 8.6, 8.6)
    p.setPen(QPen(_c(196, 146, 70), 1.3))
    p.setBrush(_c(255, 222, 140))
    p.drawPath(moon.subtracted(bite))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(255, 244, 210))
    p.drawPath(_star(QPointF(7.5, 6.0), 3.8))
    p.drawPath(_star(QPointF(-9.0, -9.0), 2.0))


def _star(c: QPointF, s: float) -> QPainterPath:
    path = QPainterPath(QPointF(c.x(), c.y() - s))
    for dx, dy in ((s, 0.0), (0.0, s), (-s, 0.0), (0.0, -s)):
        path.quadTo(c, QPointF(c.x() + dx, c.y() + dy))
    path.closeSubpath()
    return path


_SCENES = {
    BubbleTone.GREETING: _sunrise,
    BubbleTone.CHECK_IN: _hourglass,
    BubbleTone.BREAK: _teacup,
    BubbleTone.ACK: _moon,
}


# -- the answers: bookplates, painted per paint so they can be pressed ---------------------------

NOTCH = 4.0  # the bookplate's concave corners


def plate_path(rect: QRectF) -> QPainterPath:
    """A bookplate: a label with its corners notched in."""
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    n = min(NOTCH, rect.height() / 4.0)
    path = QPainterPath(QPointF(x0 + n, y0))
    path.lineTo(x1 - n, y0)
    path.quadTo(QPointF(x1 - n, y0 + n), QPointF(x1, y0 + n))
    path.lineTo(x1, y1 - n)
    path.quadTo(QPointF(x1 - n, y1 - n), QPointF(x1 - n, y1))
    path.lineTo(x0 + n, y1)
    path.quadTo(QPointF(x0 + n, y1 - n), QPointF(x0, y1 - n))
    path.lineTo(x0, y0 + n)
    path.quadTo(QPointF(x0 + n, y0 + n), QPointF(x0 + n, y0))
    path.closeSubpath()
    return path


def paint_plate(
    p: QPainter,
    rect: QRectF,
    pal: Palette,
    *,
    primary: bool,
    hover: bool,
    tint: float,
    glow: float,
    depth: float,
) -> None:
    """One answer: a bookplate stuck on the right page, the first filled
    with the kind's ink and ruled inside, the others paper with an inked
    edge. It stands a hair proud of the page (a thin edge below it) until
    it is pressed into it (``depth`` 1). ``hover`` tints it, ``tint`` is the
    pressed colour (Reduce Motion), ``glow`` the chosen answer's ink ring."""
    path = plate_path(rect)
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if glow > 0.0:
            p.setBrush(Qt.BrushStyle.NoBrush)
            for grow, width, a in ((3.2, 3.0, 60), (1.6, 1.6, 150)):
                p.setPen(QPen(alpha(pal.accent, round(a * glow)), width))
                p.drawPath(plate_path(rect.adjusted(-grow, -grow, grow, grow)))
        lift = 1.3 * (1.0 - min(max(depth, 0.0), 1.0))
        if lift > 0.05:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(alpha(pal.rule, 90))
            p.drawPath(path.translated(0.0, lift))
        if primary:
            fill = pal.primary_hover if hover else pal.accent
            if tint > 0.0:
                fill = mix(fill, pal.primary_press, tint)
            p.setBrush(fill)
            p.setPen(QPen(pal.accent.darker(130), 1.0))
            p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(alpha(pal.on_accent, 130), 0.8))
            p.drawPath(plate_path(rect.adjusted(2.4, 2.4, -2.4, -2.4)))
        else:
            fill = pal.plate_hover if hover else pal.plate
            if tint > 0.0:
                fill = mix(fill, pal.plate_press, tint)
            p.setBrush(fill)
            p.setPen(QPen(pal.accent if hover else pal.plate_edge, 1.7 if hover else 1.15))
            p.drawPath(path)
    finally:
        p.restore()


# -- the answers' hand-inked icons --------------------------------------------------------------


@lru_cache(maxsize=32)
def icon_path(reply: Reply) -> QPainterPath:
    """A small ink drawing for an answer, centred on (0, 0), about 13 px.
    Every answer has its own, except where two say the same thing ("Take a
    break" and "Taking a break", a teacup; "Just browsing" and "Looking for
    it", a looking glass)."""
    path = QPainterPath()
    draw = _ICONS.get(reply, _ink_page_turning)
    draw(path)
    return path


def _ink_pencil(path: QPainterPath) -> None:  # still working: a pencil, writing
    pts = [(-5.6, 3.0), (2.6, -5.2), (5.2, -2.6), (-3.0, 5.6)]
    path.moveTo(*pts[0])
    for q in pts[1:]:
        path.lineTo(*q)
    path.closeSubpath()
    path.moveTo(-5.6, 3.0)
    path.lineTo(-6.6, 6.6)
    path.lineTo(-3.0, 5.6)
    path.moveTo(0.9, -3.5)
    path.lineTo(3.5, -0.9)


def _ink_looking_glass(path: QPainterPath) -> None:  # just browsing, looking for it
    path.addEllipse(QPointF(-1.2, -1.2), 4.0, 4.0)
    path.moveTo(1.8, 1.8)
    path.lineTo(5.6, 5.6)


def _ink_crescent(path: QPainterPath) -> None:  # quiet time: a sleepy crescent
    path.moveTo(1.0, -6.0)
    path.cubicTo(-5.5, -5.0, -6.5, 4.5, 0.5, 6.0)
    path.cubicTo(3.5, 6.6, 5.6, 4.6, 6.0, 3.0)
    path.cubicTo(1.0, 4.4, -2.8, -1.4, 1.0, -6.0)
    path.closeSubpath()


def _ink_teacup(path: QPainterPath) -> None:  # take a break, taking a break
    path.moveTo(-6.0, -1.0)
    path.lineTo(4.0, -1.0)
    path.cubicTo(4.0, 4.0, 1.5, 5.6, -1.0, 5.6)
    path.cubicTo(-3.5, 5.6, -6.0, 4.0, -6.0, -1.0)
    path.moveTo(4.0, 0.6)
    path.cubicTo(7.4, 0.2, 7.0, 4.2, 3.2, 3.6)
    path.moveTo(-1.6, -3.4)
    path.cubicTo(-3.4, -4.8, 0.2, -5.6, -1.4, -7.0)


def _ink_bell(path: QPainterPath) -> None:  # remind me later: a little bell
    path.moveTo(-5.0, 3.6)
    path.cubicTo(-3.6, 2.4, -4.4, -5.2, 0.0, -5.2)
    path.cubicTo(4.4, -5.2, 3.6, 2.4, 5.0, 3.6)
    path.closeSubpath()
    path.moveTo(0.0, -5.2)
    path.lineTo(0.0, -6.6)
    path.moveTo(-1.6, 5.4)
    path.quadTo(0.0, 7.0, 1.6, 5.4)


def _ink_page_turning(path: QPainterPath) -> None:  # skip: a page turning onwards
    path.moveTo(-6.0, 3.0)
    path.cubicTo(-4.0, -3.4, 2.0, -3.8, 5.4, -0.4)
    path.moveTo(5.6, -4.4)
    path.lineTo(5.6, -0.2)
    path.lineTo(1.6, -0.2)


def _ink_tick(path: QPainterPath) -> None:  # sure: an inked tick
    path.moveTo(-5.8, 0.4)
    path.cubicTo(-4.2, 1.4, -2.8, 3.0, -1.8, 5.2)
    path.cubicTo(0.0, 0.2, 2.6, -3.6, 6.2, -5.6)


def _ink_open_hand(path: QPainterPath) -> None:  # not now: a gentle wave of a hand
    path.moveTo(-4.0, 6.4)
    path.cubicTo(-5.6, 3.6, -6.0, 0.6, -4.2, -0.6)
    path.lineTo(-4.2, -4.6)
    path.moveTo(-4.2, -0.6)
    path.lineTo(-1.6, -0.6)
    path.lineTo(-1.6, -6.2)
    path.moveTo(-1.6, -0.6)
    path.lineTo(1.0, -0.6)
    path.lineTo(1.0, -5.6)
    path.moveTo(1.0, -0.6)
    path.lineTo(3.4, -0.4)
    path.lineTo(3.4, -4.4)
    path.moveTo(3.4, -0.4)
    path.cubicTo(5.6, 0.0, 5.8, 3.8, 3.0, 6.4)


def _ink_clock(path: QPainterPath) -> None:  # ask me in a bit: a small clock
    path.addEllipse(QPointF(0.0, 0.0), 5.8, 5.8)
    path.moveTo(0.0, -3.4)
    path.lineTo(0.0, 0.0)
    path.lineTo(2.6, 1.6)


def _ink_heart(path: QPainterPath) -> None:  # just saying hi: a little heart
    path.moveTo(0.0, 5.6)
    path.cubicTo(-3.0, 3.2, -6.4, 0.6, -6.0, -2.4)
    path.cubicTo(-5.6, -5.6, -1.6, -6.0, 0.0, -2.8)
    path.cubicTo(1.6, -6.0, 5.6, -5.6, 6.0, -2.4)
    path.cubicTo(6.4, 0.6, 3.0, 3.2, 0.0, 5.6)
    path.closeSubpath()


def _ink_hushed_bubble(path: QPainterPath) -> None:  # not in this app: a hushed bubble
    path.addRoundedRect(QRectF(-6.0, -5.4, 12.0, 8.6), 3.0, 3.0)
    path.moveTo(-2.6, 3.2)
    path.lineTo(-4.2, 6.4)
    path.lineTo(0.0, 3.2)
    path.moveTo(-2.8, -1.0)
    path.lineTo(2.8, -1.0)


def _ink_book(path: QPainterPath) -> None:  # what's known: an open book
    path.moveTo(0.0, -3.6)
    path.cubicTo(-2.0, -5.2, -4.6, -5.2, -6.2, -4.2)
    path.lineTo(-6.2, 4.8)
    path.cubicTo(-4.6, 3.8, -2.0, 3.8, 0.0, 5.4)
    path.cubicTo(2.0, 3.8, 4.6, 3.8, 6.2, 4.8)
    path.lineTo(6.2, -4.2)
    path.cubicTo(4.6, -5.2, 2.0, -5.2, 0.0, -3.6)
    path.lineTo(0.0, 5.4)


def _ink_thought(path: QPainterPath) -> None:  # just thinking: a thought cloud rising
    path.addEllipse(QPointF(-4.8, 5.0), 1.2, 1.2)
    path.addEllipse(QPointF(-2.2, 1.6), 1.8, 1.8)
    path.addEllipse(QPointF(2.4, -2.6), 4.0, 3.4)


def _ink_sun(path: QPainterPath) -> None:  # going well: a little sun
    path.addEllipse(QPointF(0.0, 0.0), 2.8, 2.8)
    for i in range(8):
        a = i * math.pi / 4.0
        path.moveTo(4.4 * math.cos(a), 4.4 * math.sin(a))
        path.lineTo(6.4 * math.cos(a), 6.4 * math.sin(a))


def _ink_wave(path: QPainterPath) -> None:  # so-so: a wobbly line
    path.moveTo(-6.4, 0.6)
    path.cubicTo(-4.4, -3.4, -2.2, -3.4, 0.0, 0.0)
    path.cubicTo(2.2, 3.4, 4.4, 3.4, 6.4, -0.6)


def _ink_cloud(path: QPainterPath) -> None:  # a bit tiring: a soft cloud
    path.moveTo(-5.0, 3.8)
    path.cubicTo(-7.4, 3.8, -7.4, -0.4, -4.6, -0.6)
    path.cubicTo(-4.4, -4.4, 1.0, -5.4, 2.2, -2.0)
    path.cubicTo(5.6, -2.8, 7.6, 1.0, 5.4, 3.8)
    path.closeSubpath()


def _ink_sparkle(path: QPainterPath) -> None:  # tell me a joke: a twinkle
    path.addPath(_star(QPointF(-1.0, 0.6), 5.4))
    path.addEllipse(QPointF(5.0, -5.0), 0.9, 0.9)


def _ink_leaf(path: QPainterPath) -> None:  # easing in: a drifting leaf
    path.moveTo(-5.6, 5.6)
    path.cubicTo(-6.0, -2.0, -1.0, -6.0, 6.0, -6.0)
    path.cubicTo(6.0, 1.0, 2.0, 6.0, -5.6, 5.6)
    path.closeSubpath()
    path.moveTo(-5.6, 5.6)
    path.lineTo(2.0, -2.0)


def _ink_chevrons(path: QPainterPath) -> None:  # diving right in: full speed ahead
    for x in (-4.8, 0.6):
        path.moveTo(x, -5.0)
        path.lineTo(x + 4.6, 0.0)
        path.lineTo(x, 5.0)


def _ink_broom(path: QPainterPath) -> None:  # tidying up: a little broom
    path.moveTo(5.8, -6.4)
    path.lineTo(-0.6, 0.0)
    path.moveTo(-0.6, 0.0)
    path.lineTo(1.6, 2.2)
    path.lineTo(-2.6, 6.6)
    path.lineTo(-6.6, 2.6)
    path.lineTo(-2.2, -1.6)
    path.closeSubpath()
    path.moveTo(-4.6, 4.6)
    path.lineTo(-2.4, 2.4)


def _ink_onwards(path: QPainterPath) -> None:  # keep going: an arrow onwards
    path.moveTo(-6.2, 0.0)
    path.lineTo(5.6, 0.0)
    path.moveTo(1.6, -4.0)
    path.lineTo(5.8, 0.0)
    path.lineTo(1.6, 4.0)


_ICONS: dict[Reply, Callable[[QPainterPath], None]] = {
    Reply.STILL_WORKING: _ink_pencil,
    Reply.JUST_BROWSING: _ink_looking_glass,
    Reply.DONT_DISTURB: _ink_crescent,
    Reply.TAKE_BREAK: _ink_teacup,
    Reply.REMIND_LATER: _ink_bell,
    Reply.SKIP: _ink_page_turning,
    Reply.SURE: _ink_tick,
    Reply.NOT_NOW: _ink_open_hand,
    Reply.REMIND_IN_A_BIT: _ink_clock,
    Reply.JUST_SAYING_HI: _ink_heart,
    Reply.QUIET_HERE: _ink_hushed_bubble,
    Reply.WHAT_DO_YOU_KNOW: _ink_book,
    Reply.JUST_THINKING: _ink_thought,
    Reply.ON_A_BREAK: _ink_teacup,
    Reply.GOING_WELL: _ink_sun,
    Reply.SO_SO: _ink_wave,
    Reply.BIT_TIRING: _ink_cloud,
    Reply.TELL_JOKE: _ink_sparkle,
    Reply.EASING_IN: _ink_leaf,
    Reply.DIVING_IN: _ink_chevrons,
    Reply.LOOKING_FOR: _ink_looking_glass,
    Reply.TIDYING_UP: _ink_broom,
    Reply.KEEP_GOING: _ink_onwards,
    # Milestone 1.1: the companionship answers share the drawings that say
    # the same thing.
    Reply.SOMETHING_NEW: _ink_sparkle,
    Reply.FIXING_UP: _ink_pencil,
    Reply.EXPLORING: _ink_looking_glass,
    Reply.YES: _ink_tick,
    Reply.NOT_YET: _ink_clock,
    Reply.SUNNY: _ink_sun,
    Reply.CLOUDY: _ink_cloud,
    Reply.STORMY: _ink_wave,
    Reply.TORTOISE: _ink_leaf,
    Reply.HARE: _ink_chevrons,
    Reply.GOOD_IDEA: _ink_tick,
    Reply.JUST_DID: _ink_tick,
    Reply.KIND_WORD: _ink_heart,
    # Milestone 3A: a recollection's answers, in drawings that are there.
    Reply.SAME_AGAIN: _ink_tick,
    Reply.DIFFERENT: _ink_leaf,
    Reply.SOUNDS_RIGHT: _ink_tick,
    Reply.NOT_QUITE: _ink_wave,
    Reply.NO_RECALL: _ink_hushed_bubble,
    Reply.SHOW_ME_HOW: _ink_book,
    Reply.NEVER_MIND: _ink_page_turning,
}
"""Each answer's drawing. Kept to one ink line like the chapter-head pictures."""


def paint_icon(p: QPainter, reply: Reply, centre: QPointF, colour: QColor) -> None:
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(centre)
        p.setPen(_pen(colour, 1.45))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(icon_path(reply))
    finally:
        p.restore()
