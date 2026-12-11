"""Direction 3, "Illustrated storybook": an exploration, not the app's bubble.

The bubble is a page from a small picture book that Moyena holds up:

* A warm paper page (a deep-indigo night page in the dark theme), slightly
  pillowed sides, an inked edge and a stitched line just inside it, like a
  cloth-bound book. A second page peeks out below it instead of a blurred
  shadow; the only shadow is one flat, pale offset.
* With answers, the page becomes an open book: the vignette as a chapter
  head and the message centred on the left page, the answers listed on the
  right page, a soft shade into the spine and a ribbon bookmark hanging out
  of it. That keeps the bubble narrow (no three-pill row) and the labels on
  one line each.
* A curled, tapering tail, like the speech tails in illustrated books.
* Fraunces (a soft, "wonky" old-style serif, SIL OFL 1.1, bundled under
  ``fonts/``) for the message, its first sentence set heavier in the kind's
  ink as a lead-in, with typographer's apostrophes; Nunito (the app's own,
  SIL OFL 1.1) for the answers.
* Each kind has its own vignette, a small inked roundel with a watercolour
  scene: a sunrise with a bird (greeting), an hourglass (check-in), a
  steaming teacup (break offer), a crescent moon (acknowledgement); and its
  own ink colour (the check-in's is the character's own jade). Offers carry
  the ribbon bookmark; greetings and acknowledgements a pen flourish in the
  corner. One top corner (away from the tail) is dog-eared.
* Answers are bookplate labels: the first filled with the kind's ink and a
  hairline inner rule, the others paper with a fine coloured edge.

Run (from the repository root, offscreen):

    QT_QPA_PLATFORM=offscreen uv run python \\
        experiments/art/directions/storybook/storybook_bubble.py [--quick OUT_DIR]
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QRadialGradient,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _harness_a as h

from moyena.dialogue.feedback import Reply
from moyena.ui.bubble_art import paint_icon

FONT = Path(__file__).resolve().parent / "fonts" / "Fraunces-Variable.ttf"
OUT = Path("/mnt/project-files/moyena-art/directions/storybook/")

TEXT_PX = 18
TEXT_AXES = {"wght": 540.0, "opsz": 24.0, "SOFT": 100.0, "WONK": 1.0}
LEAD_AXES = {"wght": 680.0, "opsz": 24.0, "SOFT": 100.0, "WONK": 1.0}
LABEL_PX = 13.5
LABEL_WEIGHT = 720
LINE = 1.18
MARGIN = 9.0
TAIL_LEN = 23.0
BTN_H = 32.0
BTN_PAD = 11.0
BTN_GAP = 7.0
ICON_W = 15.0
ICON_GAP = 5.0
VIGNETTE_R = 19.0
HEAD_R = 14.0  # the chapter-head vignette on a spread
RIBBON = 17.0  # how far the bookmark hangs below the page
PAGE_TEXT = 194.0  # the message's measure on a spread's left page
LIST_H = 27.0  # an answer on the right page
LIST_GAP = 5.0


@dataclass(frozen=True, slots=True)
class Kind:
    radius: float
    accent: tuple[QColor, QColor]  # light theme, dark theme
    wash: tuple[QColor, QColor]  # the vignette's sky / ground
    ribbon: bool


KINDS = {
    "greeting": Kind(
        20.0,
        (QColor(160, 92, 22), QColor(244, 198, 110)),
        (QColor(255, 214, 160), QColor(255, 236, 196)),
        False,
    ),
    # Jade, from the character's own outline, so the greens agree.
    "check-in": Kind(
        13.0,
        (QColor(36, 108, 90), QColor(146, 220, 194)),
        (QColor(214, 228, 246), QColor(236, 226, 248)),
        True,
    ),
    "break-offer": Kind(
        16.0,
        (QColor(108, 70, 134), QColor(208, 180, 236)),
        (QColor(206, 236, 214), QColor(240, 232, 214)),
        True,
    ),
    "acknowledgement": Kind(
        22.0,
        (QColor(160, 60, 92), QColor(244, 168, 190)),
        (QColor(70, 74, 128), QColor(40, 42, 84)),
        False,
    ),
}


@dataclass(frozen=True, slots=True)
class Palette:
    page: QColor
    page_edge: QColor
    back_page: QColor
    ink: QColor  # text
    rule: QColor  # the page's inked edge
    shadow: QColor
    on_accent: QColor
    button: QColor


LIGHT = Palette(
    QColor(255, 249, 234),
    QColor(246, 232, 204),
    QColor(236, 220, 190),
    QColor(52, 38, 50),
    QColor(92, 66, 82),
    QColor(70, 40, 30, 26),
    QColor(255, 250, 238),
    QColor(255, 253, 246),
)
DARK = Palette(
    QColor(46, 40, 70),
    QColor(34, 30, 54),
    QColor(28, 25, 44),
    QColor(248, 238, 216),
    QColor(216, 180, 106),
    QColor(0, 0, 0, 60),
    QColor(32, 28, 50),
    QColor(56, 50, 84),
)


@dataclass(frozen=True, slots=True)
class Button:
    rect: QRectF
    label: str
    reply: Reply


class StorybookBubble:
    """One storybook page. Logical px; see ``_harness_a.BubbleArt``."""

    def __init__(self, case: h.Case, dark: bool, side: str, tip_y: float | None) -> None:
        self.case, self.dark, self.side = case, dark, side
        self.kind = KINDS[case.kind]
        self.pal = DARK if dark else LIGHT
        self.accent = self.kind.accent[1 if dark else 0]
        fam = h.load_family(FONT)
        self.font = h.make_font(fam, TEXT_PX, TEXT_AXES)
        self.label_font = h.nunito(LABEL_PX, LABEL_WEIGHT)
        self.path_elements = 0
        self._cache: dict[float, QImage] = {}
        self._layout(tip_y)

    # -- layout -------------------------------------------------------------------

    def _layout(self, tip_y: float | None) -> None:
        fm, lfm = QFontMetricsF(self.font), QFontMetricsF(self.label_font)
        pitch = TEXT_PX * LINE
        text = _curly(self.case.text)
        # The lead-in: the first sentence, set heavier in the kind's ink, as
        # a picture book sets the first words of a page.
        self.lead_font = h.make_font(h.load_family(FONT), TEXT_PX, LEAD_AXES)
        lead = _lead_in(text)
        self.lead = lead
        lfm_lead = QFontMetricsF(self.lead_font)

        def measure(line: str) -> float:
            if lead and line.startswith(lead):
                return lfm_lead.horizontalAdvance(lead) + fm.horizontalAdvance(line[len(lead) :])
            if lead and lead.startswith(line):
                return lfm_lead.horizontalAdvance(line)
            return fm.horizontalAdvance(line)

        self.gutter: float | None = None
        self.vig_r = VIGNETTE_R
        if self.case.replies:
            self._spread(fm, lfm, text, measure, pitch)
        else:
            self._single(fm, text, measure, pitch)
        ty = self.body.top() + self.body.height() * 0.62 if tip_y is None else tip_y
        tx = self.body.right() + TAIL_LEN if self.side == "right" else self.body.left() - TAIL_LEN
        self.tail_tip = QPointF(tx, ty)

    def _single(
        self, fm: QFontMetricsF, text: str, measure: Callable[[str], float], pitch: float
    ) -> None:
        """One page: the message, the vignette to its right."""
        lines = h.wrap(text, measure, 176.0, 3)
        self.lines = lines
        text_w = max(measure(s) for s in lines)
        vig = 2 * VIGNETTE_R + 14.0
        text_h = pitch * (len(lines) - 1) + fm.ascent() + fm.descent()
        content_h = max(text_h, 2 * VIGNETTE_R + 2)
        pad_x, pad_y = 21.0, 15.0
        body_w = text_w + vig + 2 * pad_x
        body_h = content_h + 2 * pad_y
        self._frame(body_w, body_h)
        x0 = self.body.left() + pad_x
        y0 = self.body.top() + pad_y + (content_h - text_h) / 2 + fm.ascent()
        self.baselines = [(QPointF(x0, y0 + i * pitch), s) for i, s in enumerate(lines)]
        self.vignette = QPointF(self.body.right() - pad_x - VIGNETTE_R + 2, self.body.center().y())
        self.buttons: list[Button] = []

    def _spread(
        self,
        fm: QFontMetricsF,
        lfm: QFontMetricsF,
        text: str,
        measure: Callable[[str], float],
        pitch: float,
    ) -> None:
        """An open book: the vignette as a chapter head and the message on
        the left page, the answers listed on the right one."""
        lines = h.wrap(text, measure, PAGE_TEXT, 3)
        self.lines = lines
        text_w = max(measure(s) for s in lines)
        self.vig_r = HEAD_R
        left_w = max(text_w, 2 * HEAD_R + 30)
        text_h = pitch * (len(lines) - 1) + fm.ascent() + fm.descent()
        left_h = 2 * HEAD_R + 7.0 + text_h
        col_w = max(
            BTN_PAD * 2 + ICON_W + ICON_GAP + lfm.horizontalAdvance(lab) for lab in self.case.labels
        )
        n = len(self.case.labels)
        col_h = n * LIST_H + (n - 1) * LIST_GAP
        pad_x, pad_y, inner = 17.0, 12.0, 15.0
        content_h = max(left_h, col_h)
        body_w = pad_x + left_w + 2 * inner + col_w + pad_x
        body_h = content_h + 2 * pad_y
        self._frame(body_w, body_h)
        b = self.body
        # The tail's page is the answers' page, so the message is read first.
        lx = b.left() + pad_x
        self.gutter = lx + left_w + inner
        rx = self.gutter + inner
        top = b.top() + pad_y + (content_h - left_h) / 2
        cx = lx + left_w / 2
        self.vignette = QPointF(cx, top + HEAD_R + 1)
        y0 = top + 2 * HEAD_R + 7.0 + fm.ascent()
        self.baselines = [
            (QPointF(cx - measure(s) / 2, y0 + i * pitch), s) for i, s in enumerate(lines)
        ]
        by = b.top() + pad_y + (content_h - col_h) / 2
        self.buttons = []
        for i, (lab, rep) in enumerate(zip(self.case.labels, self.case.replies, strict=True)):
            r = QRectF(rx, by + i * (LIST_H + LIST_GAP), col_w, LIST_H)
            self.buttons.append(Button(r, lab, rep))

    def _frame(self, body_w: float, body_h: float) -> None:
        left = MARGIN + (TAIL_LEN if self.side == "left" else 0.0)
        self.body = QRectF(left, MARGIN, body_w, body_h)
        below = RIBBON if self.kind.ribbon else 0.0
        self.size = QRectF(0, 0, body_w + 2 * MARGIN + TAIL_LEN, body_h + 2 * MARGIN + below)

    # -- the page -----------------------------------------------------------------

    def _page(self) -> tuple[QPainterPath, QPainterPath]:
        """A rounded page with gently pillowed sides and one dog-eared top
        corner (away from the tail), and the folded flap."""
        b, r = self.body, self.kind.radius
        bow = 1.6
        x0, y0, x1, y1 = b.left(), b.top(), b.right(), b.bottom()
        k = 0.5523 * r
        p = QPainterPath(QPointF(x0 + r, y0))
        g = self.gutter
        if g is None:
            p.cubicTo(x0 + b.width() * 0.35, y0 - bow, x1 - b.width() * 0.35, y0 - bow, x1 - r, y0)
        else:  # an open book: each page's top edge curls down into the spine
            p.cubicTo(x0 + r + 30, y0 - 2.4, g - 26, y0 - 2.0, g, y0 + 3.2)
            p.cubicTo(g + 26, y0 - 2.0, x1 - r - 30, y0 - 2.4, x1 - r, y0)
        p.cubicTo(x1 - r + k, y0, x1, y0 + r - k, x1, y0 + r)
        p.cubicTo(x1 + bow, y0 + b.height() * 0.35, x1 + bow, y1 - b.height() * 0.35, x1, y1 - r)
        p.cubicTo(x1, y1 - r + k, x1 - r + k, y1, x1 - r, y1)
        if g is None:
            p.cubicTo(x1 - b.width() * 0.35, y1 + bow, x0 + b.width() * 0.35, y1 + bow, x0 + r, y1)
        else:
            p.cubicTo(x1 - r - 30, y1 + 1.8, g + 26, y1 + 1.6, g, y1 - 1.6)
            p.cubicTo(g - 26, y1 + 1.6, x0 + r + 30, y1 + 1.8, x0 + r, y1)
        p.cubicTo(x0 + r - k, y1, x0, y1 - r + k, x0, y1 - r)
        p.cubicTo(x0 - bow, y1 - b.height() * 0.35, x0 - bow, y0 + b.height() * 0.35, x0, y0 + r)
        p.cubicTo(x0, y0 + r - k, x0 + r - k, y0, x0 + r, y0)
        p.closeSubpath()
        d = 15.0
        right = self.side == "right"
        cx = x0 if right else x1
        s = 1.0 if right else -1.0
        cut = QPainterPath(QPointF(cx + s * d, y0 - 4))
        cut.lineTo(cx - s * 4, y0 - 4)
        cut.lineTo(cx - s * 4, y0 + d)
        cut.lineTo(cx, y0 + d)
        cut.closeSubpath()
        cut = QPainterPath(QPointF(cx + s * d, y0 - 4))
        cut.lineTo(cx - s * 4, y0 - 4)
        cut.lineTo(cx - s * 4, y0 + d + 4)
        cut.lineTo(cx, y0 + d)
        cut.lineTo(cx + s * d, y0)
        cut.closeSubpath()
        page = p.subtracted(cut).simplified()
        flap = QPainterPath(QPointF(cx + s * d, y0))
        flap.lineTo(cx, y0 + d)
        flap.quadTo(
            QPointF(cx + s * d * 0.78, y0 + d * 0.95), QPointF(cx + s * d * 0.92, y0 + d * 0.92)
        )
        flap.quadTo(QPointF(cx + s * d * 0.98, y0 + d * 0.5), QPointF(cx + s * d, y0))
        flap.closeSubpath()
        return page, flap

    def _tail(self) -> QPainterPath:
        """A tapering tail that leaves the side and curls down to its tip."""
        b, tip = self.body, self.tail_tip
        s = 1.0 if self.side == "right" else -1.0
        edge = b.right() if s > 0 else b.left()
        root = min(max(tip.y() - 6.0, b.top() + b.height() * 0.30), b.bottom() - b.height() * 0.30)
        top = QPointF(edge - s * 6.0, root - 13.0)
        bottom = QPointF(edge - s * 6.0, root + 10.0)
        p = QPainterPath(top)
        p.cubicTo(
            QPointF(edge + s * TAIL_LEN * 0.62, root - 12.0),
            QPointF(tip.x() + s * 1.0, tip.y() - 10.0),
            tip,
        )
        p.cubicTo(
            QPointF(tip.x() - s * 10.0, tip.y() - 1.5),
            QPointF(edge + s * TAIL_LEN * 0.18, root + 11.0),
            bottom,
        )
        p.closeSubpath()
        return p

    def backdrop(self, dpr: float) -> QImage:
        if dpr not in self._cache:
            img = h.new_image(self.size.width(), self.size.height(), dpr)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.path_elements = self._paint_backdrop(p)
            p.end()
            self._cache[dpr] = img
        return self._cache[dpr]

    def _paint_backdrop(self, p: QPainter) -> int:
        pal, b = self.pal, self.body
        page, flap = self._page()
        shape = page.united(self._tail()).simplified()
        count = page.elementCount() + shape.elementCount()
        p.setPen(Qt.PenStyle.NoPen)
        if self.kind.ribbon:
            count += self._ribbon(p)
        p.setBrush(pal.shadow)
        p.drawPath(shape.translated(1.5, 4.0))
        # The page underneath, peeking out along the bottom.
        p.setBrush(pal.back_page)
        p.setPen(QPen(_alpha(pal.rule, 110), 1.0))
        p.drawPath(page.translated(1.5, 3.2))
        grad = QRadialGradient(
            b.center() + QPointF(-b.width() * 0.1, -b.height() * 0.2),
            max(b.width(), b.height()) * 0.75,
        )
        grad.setColorAt(0.0, pal.page)
        grad.setColorAt(0.7, pal.page)
        grad.setColorAt(1.0, pal.page_edge)
        p.setBrush(grad)
        p.setPen(QPen(pal.rule, 1.3))
        p.drawPath(shape)
        # A nib's weight: the line is heavier on the shadow side.
        weight = shape.translated(0.6, 1.0).subtracted(shape)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.rule)
        p.drawPath(weight)
        count += weight.elementCount()
        # The dog-eared corner, folded over.
        fold = QLinearGradient(flap.boundingRect().topLeft(), flap.boundingRect().bottomRight())
        fold.setColorAt(0, pal.back_page.darker(104))
        fold.setColorAt(1, pal.page_edge)
        p.setBrush(fold)
        p.setPen(QPen(_alpha(pal.rule, 200), 1.0))
        p.drawPath(flap)
        count += flap.elementCount()
        if self.gutter is not None:
            count += self._spine(p, page)
        # The stitched line, just inside the edge (not round the tail).
        inner = _inset(page, 5.0)
        pen = QPen(_alpha(self.accent, 150 if not self.dark else 130), 1.1)
        pen.setDashPattern([3.6, 3.0])
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(inner)
        count += inner.elementCount()
        count += self._vignette(p)
        if not self.kind.ribbon:
            count += self._flourish(p)
        for i, bt in enumerate(self.buttons):
            count += self._button(p, bt, primary=i == 0)
        return count

    def _spine(self, p: QPainter, page: QPainterPath) -> int:
        """The fold between the two pages: a soft shade either side of a
        fine line, as the paper curves into the binding."""
        g = self.gutter
        assert g is not None
        b = self.body
        shade = QLinearGradient(g - 22, 0, g + 22, 0)
        dark = QColor(0, 0, 0) if self.dark else QColor(self.pal.rule)
        for at, a in ((0.0, 0), (0.42, 26), (0.5, 46), (0.58, 26), (1.0, 0)):
            shade.setColorAt(at, _alpha(dark, round(a * (1.6 if self.dark else 1.0))))
        p.save()
        p.setClipPath(page)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shade)
        p.drawRect(QRectF(g - 22, b.top() - 4, 44, b.height() + 8))
        p.setPen(QPen(_alpha(self.pal.rule, 120), 0.9))
        p.drawLine(QPointF(g, b.top() + 3), QPointF(g, b.bottom() - 2))
        p.restore()
        return 8

    def _ribbon(self, p: QPainter) -> int:
        """A ribbon bookmark hanging out of the book: from the spine on a
        spread, else below the page's far end."""
        b = self.body
        w = 11.0
        if self.gutter is not None:
            x = self.gutter - w / 2 + 6.0
        else:
            x = b.left() + 30 if self.side == "right" else b.right() - 41
        top, bottom = b.bottom() - 12.0, b.bottom() + RIBBON
        path = QPainterPath(QPointF(x, top))
        path.lineTo(x + w, top)
        path.lineTo(x + w, bottom)
        path.lineTo(x + w / 2, bottom - 4.5)
        path.lineTo(x, bottom)
        path.closeSubpath()
        g = QLinearGradient(x, 0, x + w, 0)
        g.setColorAt(0.0, self.accent.darker(108))
        g.setColorAt(0.5, self.accent.lighter(118))
        g.setColorAt(1.0, self.accent.darker(112))
        p.setPen(QPen(_alpha(self.pal.rule, 160), 0.9))
        p.setBrush(g)
        p.drawPath(path)
        return path.elementCount()

    def _flourish(self, p: QPainter) -> int:
        """A pen flourish curling out of the corner away from the tail."""
        b = self.body
        s = 1.0 if self.side == "right" else -1.0
        cx = b.left() + 7.5 if s > 0 else b.right() - 7.5
        cy = b.bottom() - 7.5
        path = QPainterPath(QPointF(cx, cy - 16.0))
        path.cubicTo(QPointF(cx, cy - 4), QPointF(cx + s * 4, cy), QPointF(cx + s * 16, cy))
        path.moveTo(QPointF(cx + s * 2.5, cy - 9.0))
        path.cubicTo(
            QPointF(cx + s * 9, cy - 11),
            QPointF(cx + s * 10, cy - 4),
            QPointF(cx + s * 5.5, cy - 3.6),
        )
        p.setPen(_round_pen(_alpha(self.accent, 210), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        leaf = QPainterPath(QPointF(cx + s * 16, cy))
        leaf.quadTo(QPointF(cx + s * 21, cy - 5), QPointF(cx + s * 25, cy - 1))
        leaf.quadTo(QPointF(cx + s * 20, cy + 3), QPointF(cx + s * 16, cy))
        p.setBrush(_alpha(self.accent, 200))
        p.drawPath(leaf)
        dot = QPointF(cx, cy - 18.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(dot, 1.6, 1.6)
        return path.elementCount() + leaf.elementCount() + 5

    def _button(self, p: QPainter, bt: Button, primary: bool) -> int:
        r = bt.rect
        path = QPainterPath()
        path.addRoundedRect(r, 8.0, 8.0)
        if primary:
            g = QLinearGradient(0, r.top(), 0, r.bottom())
            g.setColorAt(0, self.accent.lighter(106))
            g.setColorAt(1, self.accent)
            p.setBrush(g)
            p.setPen(QPen(self.accent.darker(125), 1.0))
            p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_alpha(self.pal.on_accent, 120), 0.9))
            p.drawRoundedRect(r.adjusted(2.6, 2.6, -2.6, -2.6), 6.6, 6.6)
        else:
            p.setBrush(self.pal.button)
            p.setPen(QPen(_alpha(self.accent, 190), 1.15))
            p.drawPath(path)
        ink = self.pal.on_accent if primary else self.accent
        centre = QPointF(r.left() + BTN_PAD + ICON_W / 2, r.center().y())
        p.save()
        p.translate(centre)
        p.scale(0.92, 0.92)
        paint_icon(p, bt.reply, QPointF(0, 0), ink)
        p.restore()
        return path.elementCount() * 2 + 12

    # -- the vignettes ------------------------------------------------------------

    def _vignette(self, p: QPainter) -> int:
        c, r = self.vignette, self.vig_r
        disc = QPainterPath()
        disc.addEllipse(c, r, r)
        p.save()
        p.setClipPath(disc)
        p.translate(c)
        p.scale(r / VIGNETTE_R, r / VIGNETTE_R)  # the scenes are drawn for VIGNETTE_R
        count = _SCENES[self.case.kind](self, p, QPointF(0, 0), VIGNETTE_R)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self.pal.rule, 1.4))
        p.drawEllipse(c, r, r)
        p.setPen(QPen(_alpha(self.accent, 140), 0.9))
        p.drawEllipse(c, r + 2.6, r + 2.6)
        return count + 3 * disc.elementCount()

    # -- painting -----------------------------------------------------------------

    def paint(self, p: QPainter, hover: int | None = None, text: bool = True) -> None:
        dpr = p.device().devicePixelRatioF() if p.device() else 1.0
        p.drawImage(QPointF(0, 0), self.backdrop(dpr))
        if hover is not None and 0 <= hover < len(self.buttons):
            r = self.buttons[hover].rect
            p.setBrush(_alpha(self.accent, 40 if hover else 0))
            p.setPen(QPen(self.accent, 1.8))
            p.drawRoundedRect(r.adjusted(-1.2, -1.2, 1.2, 1.2), 10.0, 10.0)
        if not text:
            return
        for base, lead, rest in self._runs():
            x = base.x()
            if lead:
                p.setFont(self.lead_font)
                p.setPen(self.accent)
                p.drawText(QPointF(x, base.y()), lead)
                x += QFontMetricsF(self.lead_font).horizontalAdvance(lead)
            p.setFont(self.font)
            p.setPen(self.pal.ink)
            p.drawText(QPointF(x, base.y()), rest)
        p.setFont(self.label_font)
        for i, (x, y, bt) in enumerate(self._label_spots()):
            p.setPen(self.pal.on_accent if i == 0 else self.pal.ink)
            p.drawText(QPointF(x, y), bt.label)

    def _runs(self) -> list[tuple[QPointF, str, str]]:
        """Each line as (baseline, lead-in part, the rest)."""
        out = []
        left = self.lead
        for base, s in self.baselines:
            if left and s.startswith(left):
                out.append((base, left, s[len(left) :]))
                left = ""
            elif left and left.startswith(s):
                out.append((base, s, ""))
                left = left[len(s) :].lstrip()
            else:
                out.append((base, "", s))
        return out

    def _label_spots(self) -> list[tuple[float, float, Button]]:
        lfm = QFontMetricsF(self.label_font)
        return [
            (
                bt.rect.left() + BTN_PAD + ICON_W + ICON_GAP,
                bt.rect.center().y() + (lfm.ascent() - lfm.descent()) / 2,
                bt,
            )
            for bt in self.buttons
        ]

    def text_runs(self) -> list[h.TextRun]:
        lf = QFontMetricsF(self.lead_font)
        runs: list[h.TextRun] = []
        for base, lead, rest in self._runs():
            x = base.x()
            if lead:
                w = lf.horizontalAdvance(lead)
                runs.append(
                    h.TextRun(
                        h.ink_box(self.lead_font, lead, QPointF(x, base.y())),
                        self.accent,
                        "lead-in",
                    )
                )
                x += w
            if rest.strip():
                runs.append(
                    h.TextRun(
                        h.ink_box(self.font, rest, QPointF(x, base.y())), self.pal.ink, "message"
                    )
                )
        for i, (x, y, bt) in enumerate(self._label_spots()):
            runs.append(
                h.TextRun(
                    h.ink_box(self.label_font, bt.label, QPointF(x, y)),
                    self.pal.on_accent if i == 0 else self.pal.ink,
                    "primary answer" if i == 0 else "answer",
                )
            )
        return runs


def _curly(text: str) -> str:
    """Typographer's apostrophes: a serif shows a straight one as a tick."""
    return text.replace("'", "\u2019")


def _lead_in(text: str) -> str:
    """The first sentence (to its . ? ! or …), if more follows it."""
    for i, ch in enumerate(text):
        if ch in ".?!\u2026" and i + 1 < len(text) and text[i + 1] == " ":
            return text[: i + 1]
    return ""


def _alpha(c: QColor, a: int) -> QColor:
    out = QColor(c)
    out.setAlpha(a)
    return out


def _round_pen(c: QColor, w: float) -> QPen:
    pen = QPen(c, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _inset(path: QPainterPath, by: float) -> QPainterPath:
    """``path`` shrunk by ``by`` px (its outline stroked and taken away)."""
    stroker = QPainterPathStroker()
    stroker.setWidth(2 * by)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    inner = path.subtracted(stroker.createStroke(path)).simplified()
    return inner


def _sky(p: QPainter, c: QPointF, r: float, top: QColor, bottom: QColor) -> None:
    g = QLinearGradient(0, c.y() - r, 0, c.y() + r)
    g.setColorAt(0, top)
    g.setColorAt(1, bottom)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawRect(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))


def _sunrise(b: StorybookBubble, p: QPainter, c: QPointF, r: float) -> int:
    night = b.dark
    _sky(
        p,
        c,
        r,
        QColor(255, 226, 178) if not night else QColor(250, 196, 150),
        QColor(255, 244, 222) if not night else QColor(255, 226, 190),
    )
    sun = QRadialGradient(QPointF(c.x() + 3, c.y() + 4), 11)
    sun.setColorAt(0, QColor(255, 196, 84))
    sun.setColorAt(1, QColor(246, 150, 60))
    p.setBrush(sun)
    p.drawEllipse(QPointF(c.x() + 3, c.y() + 5), 9.5, 9.5)
    p.setPen(_round_pen(QColor(236, 150, 60, 200), 1.2))
    for a in (-150, -120, -90, -60, -30):
        t = math.radians(a)
        p.drawLine(
            QPointF(c.x() + 3 + 12.5 * math.cos(t), c.y() + 5 + 12.5 * math.sin(t)),
            QPointF(c.x() + 3 + 15.5 * math.cos(t), c.y() + 5 + 15.5 * math.sin(t)),
        )
    hill = QPainterPath(QPointF(c.x() - r, c.y() + 8))
    hill.cubicTo(
        QPointF(c.x() - 8, c.y() + 1), QPointF(c.x() + 6, c.y() + 14), QPointF(c.x() + r, c.y() + 6)
    )
    hill.lineTo(c.x() + r, c.y() + r)
    hill.lineTo(c.x() - r, c.y() + r)
    hill.closeSubpath()
    p.setPen(QPen(QColor(70, 110, 60), 1.0))
    p.setBrush(QColor(140, 190, 110))
    p.drawPath(hill)
    bird = QPainterPath(QPointF(c.x() - 11, c.y() - 9))
    bird.quadTo(QPointF(c.x() - 8.5, c.y() - 11.5), QPointF(c.x() - 6.5, c.y() - 8.5))
    bird.quadTo(QPointF(c.x() - 4.5, c.y() - 11.5), QPointF(c.x() - 2, c.y() - 9.5))
    p.setPen(_round_pen(QColor(70, 50, 60), 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(bird)
    return hill.elementCount() + bird.elementCount() + 20


def _hourglass(b: StorybookBubble, p: QPainter, c: QPointF, r: float) -> int:
    _sky(
        p,
        c,
        r,
        QColor(222, 232, 248) if not b.dark else QColor(70, 70, 120),
        QColor(246, 238, 250) if not b.dark else QColor(96, 84, 140),
    )
    wood = QColor(132, 84, 52)
    glass = QPainterPath(QPointF(c.x() - 7, c.y() - 11))
    glass.lineTo(c.x() + 7, c.y() - 11)
    glass.cubicTo(
        QPointF(c.x() + 7, c.y() - 3), QPointF(c.x() + 1.5, c.y() - 2), QPointF(c.x() + 1.5, c.y())
    )
    glass.cubicTo(
        QPointF(c.x() + 1.5, c.y() + 2),
        QPointF(c.x() + 7, c.y() + 3),
        QPointF(c.x() + 7, c.y() + 11),
    )
    glass.lineTo(c.x() - 7, c.y() + 11)
    glass.cubicTo(
        QPointF(c.x() - 7, c.y() + 3), QPointF(c.x() - 1.5, c.y() + 2), QPointF(c.x() - 1.5, c.y())
    )
    glass.cubicTo(
        QPointF(c.x() - 1.5, c.y() - 2),
        QPointF(c.x() - 7, c.y() - 3),
        QPointF(c.x() - 7, c.y() - 11),
    )
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 150))
    p.drawPath(glass)
    sand = QColor(230, 176, 90)
    p.setBrush(sand)
    top = QPainterPath(QPointF(c.x() - 4.6, c.y() - 5))
    top.lineTo(c.x() + 4.6, c.y() - 5)
    top.quadTo(QPointF(c.x() + 1, c.y() - 1), QPointF(c.x(), c.y()))
    top.quadTo(QPointF(c.x() - 1, c.y() - 1), QPointF(c.x() - 4.6, c.y() - 5))
    p.drawPath(top)
    pile = QPainterPath(QPointF(c.x() - 6.6, c.y() + 10.5))
    pile.quadTo(QPointF(c.x(), c.y() + 2.5), QPointF(c.x() + 6.6, c.y() + 10.5))
    pile.closeSubpath()
    p.drawPath(pile)
    p.setPen(_round_pen(sand.darker(120), 0.9))
    p.drawLine(QPointF(c.x(), c.y()), QPointF(c.x(), c.y() + 7))
    p.setPen(QPen(QColor(90, 70, 80), 1.1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(glass)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(wood)
    p.drawRoundedRect(QRectF(c.x() - 10, c.y() - 14, 20, 3.4), 1.5, 1.5)
    p.drawRoundedRect(QRectF(c.x() - 10, c.y() + 10.6, 20, 3.4), 1.5, 1.5)
    return glass.elementCount() * 2 + top.elementCount() + pile.elementCount() + 12


def _teacup(b: StorybookBubble, p: QPainter, c: QPointF, r: float) -> int:
    _sky(
        p,
        c,
        r,
        QColor(214, 238, 220) if not b.dark else QColor(64, 96, 92),
        QColor(244, 238, 222) if not b.dark else QColor(90, 110, 100),
    )
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(196, 150, 120, 110))
    p.drawEllipse(QPointF(c.x(), c.y() + 10.5), 13, 3.4)
    cup = QPainterPath(QPointF(c.x() - 9, c.y() - 2))
    cup.lineTo(c.x() + 8, c.y() - 2)
    cup.cubicTo(
        QPointF(c.x() + 8, c.y() + 6),
        QPointF(c.x() + 4, c.y() + 9.5),
        QPointF(c.x() - 0.5, c.y() + 9.5),
    )
    cup.cubicTo(
        QPointF(c.x() - 5, c.y() + 9.5),
        QPointF(c.x() - 9, c.y() + 6),
        QPointF(c.x() - 9, c.y() - 2),
    )
    g = QLinearGradient(c.x() - 9, 0, c.x() + 8, 0)
    g.setColorAt(0, QColor(255, 255, 252))
    g.setColorAt(1, QColor(232, 220, 240))
    ink = QColor(90, 66, 90)
    p.setPen(QPen(ink, 1.1))
    p.setBrush(g)
    p.drawPath(cup)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(c.x() + 9.4, c.y() + 2.4), 3.0, 2.8)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(168, 104, 62))
    p.drawEllipse(QPointF(c.x() - 0.5, c.y() - 1.6), 7.8, 1.4)
    p.setBrush(b.accent if not b.dark else QColor(150, 110, 180))
    p.drawEllipse(QPointF(c.x() - 0.5, c.y() + 4.2), 2.2, 2.2)
    p.setPen(_round_pen(QColor(140, 120, 130, 200), 1.1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    steam = QPainterPath()
    for dx in (-3.5, 1.5):
        steam.moveTo(c.x() + dx, c.y() - 4.5)
        steam.cubicTo(
            QPointF(c.x() + dx - 2.5, c.y() - 7.5),
            QPointF(c.x() + dx + 2.5, c.y() - 10),
            QPointF(c.x() + dx, c.y() - 13.5),
        )
    p.drawPath(steam)
    leaf = QPainterPath(QPointF(c.x() + 8, c.y() - 9))
    leaf.quadTo(QPointF(c.x() + 13, c.y() - 15), QPointF(c.x() + 15.5, c.y() - 10))
    leaf.quadTo(QPointF(c.x() + 11.5, c.y() - 6), QPointF(c.x() + 8, c.y() - 9))
    p.setPen(QPen(QColor(60, 110, 70), 0.9))
    p.setBrush(QColor(120, 180, 110))
    p.drawPath(leaf)
    return cup.elementCount() + steam.elementCount() + leaf.elementCount() + 15


def _moon(b: StorybookBubble, p: QPainter, c: QPointF, r: float) -> int:
    _sky(p, c, r, QColor(58, 62, 118), QColor(110, 96, 160))
    moon = QPainterPath()
    moon.addEllipse(QPointF(c.x() - 2, c.y() + 1), 9.5, 9.5)
    bite = QPainterPath()
    bite.addEllipse(QPointF(c.x() + 3.5, c.y() - 3), 8.5, 8.5)
    crescent = moon.subtracted(bite)
    p.setPen(QPen(QColor(214, 170, 90), 0.9))
    p.setBrush(QColor(255, 226, 150))
    p.drawPath(crescent)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 240, 200))
    for x, y, s in ((7.5, -8.5, 2.6), (10.5, 5.5, 1.6), (-10, -10, 1.3), (2, 12, 1.1)):
        star = QPainterPath(QPointF(c.x() + x, c.y() + y - s))
        star.quadTo(QPointF(c.x() + x, c.y() + y), QPointF(c.x() + x + s, c.y() + y))
        star.quadTo(QPointF(c.x() + x, c.y() + y), QPointF(c.x() + x, c.y() + y + s))
        star.quadTo(QPointF(c.x() + x, c.y() + y), QPointF(c.x() + x - s, c.y() + y))
        star.quadTo(QPointF(c.x() + x, c.y() + y), QPointF(c.x() + x, c.y() + y - s))
        p.drawPath(star)
    hill = QPainterPath(QPointF(c.x() - r, c.y() + 13))
    hill.quadTo(QPointF(c.x(), c.y() + 7), QPointF(c.x() + r, c.y() + 14))
    hill.lineTo(c.x() + r, c.y() + r)
    hill.lineTo(c.x() - r, c.y() + r)
    p.setBrush(QColor(52, 70, 90))
    p.drawPath(hill)
    return crescent.elementCount() + 4 * 9 + hill.elementCount()


_SCENES = {
    "greeting": _sunrise,
    "check-in": _hourglass,
    "break-offer": _teacup,
    "acknowledgement": _moon,
}


def factory(case: h.Case, dark: bool, side: str, tip_y: float | None) -> StorybookBubble:
    return StorybookBubble(case, dark, side, tip_y)


def main() -> int:
    quick = sys.argv[1:2] == ["--quick"]
    out = Path(sys.argv[2]) if quick and len(sys.argv) > 2 else OUT
    h.render_direction("storybook", "Illustrated storybook", factory, out, quick=quick)
    return 0


if __name__ == "__main__":
    sys.exit(main())
