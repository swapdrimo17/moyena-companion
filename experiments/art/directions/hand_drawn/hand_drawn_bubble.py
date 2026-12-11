"""Direction 1, "Hand-drawn dialogue": an exploration, not the app's bubble.

The bubble is drawn the way a person sketches a speech balloon with a felt
pen on good paper:

* One continuous ink line, from the tail's root around the body, out to the
  tail's tip and back, overshooting its own start a little, as a hand does.
  The line is a filled outline (``ink_stroke``), so its width follows a
  seeded pressure curve and tapers where the pen lands and lifts; nothing is
  stroked with a constant ``QPen``.
* The outline wobbles by a few low sine harmonics with seeded phases: every
  bubble is a little different, but the same message always gives the same
  shape, so a repaint never jitters.
* Warm paper (white gel pen on black paper in the dark theme) with a light
  grain, a flat pale offset instead of a blurred shadow, and a highlighter
  swash under the line's key phrase.
* Answers are hand-boxed: the first coloured in with marker scribble, the
  others outlined. Doodled icons. Patrick Hand (SIL OFL 1.1, bundled under
  ``fonts/``) for all text.
* The kinds differ in shape and mark: the greeting is a round, tilted
  balloon with a doodled star and burst marks; the check-in is a squarer note
  with a clock "sticker" on its corner; the break offer is soft and wide with
  a steaming mug resting on its top edge; the acknowledgement is a small,
  quiet oval with a thinner line and a heart.

Run (from the repository root, offscreen):

    QT_QPA_PLATFORM=offscreen uv run python \\
        experiments/art/directions/hand_drawn/hand_drawn_bubble.py [--quick OUT_DIR]
"""

from __future__ import annotations

import math
import random
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _harness_a as h

from moyena.dialogue.feedback import Reply

FONT = Path(__file__).resolve().parent / "fonts" / "PatrickHand-Regular.ttf"
OUT = Path("/mnt/project-files/moyena-art/directions/hand_drawn/")

TEXT_PX = 20
LABEL_PX = 16
LINE = 1.16  # line pitch in TEXT_PX
MARGIN = 9.0  # around the body: ink overhang, the offset shadow
TAIL_LEN = 21.0  # how far the tail reaches out of the body
TAIL_HALF = 8.5  # half its root's width
BTN_H = 31.0
BTN_PAD = 11.0
BTN_GAP = 8.0
ICON_W = 15.0
ICON_GAP = 5.0
STEP = 4.0  # centre line sample spacing, px


@dataclass(frozen=True, slots=True)
class Style:
    radius: float | None  # None: a stadium (round ends)
    wobble: float  # outline displacement, px
    ink: float  # ink width at 1x
    tilt: float  # degrees, the outline only (text stays level)
    pad_x: float
    pad_y: float
    deco_top: float  # extra room above the body for a mark sitting on it
    key: str  # the phrase the highlighter goes under
    tail_lift: float  # the tip sits this much above (-) / below (+) the root


STYLES = {
    "greeting": Style(None, 2.0, 2.3, -1.6, 24.0, 13.0, 14.0, "Hi again!", -3.0),
    "check-in": Style(15.0, 1.9, 2.1, 0.0, 15.0, 11.0, 16.0, "25 minutes", 4.0),
    "break-offer": Style(22.0, 2.1, 2.1, 0.6, 16.0, 11.0, 21.0, "breather?", 5.0),
    "acknowledgement": Style(None, 1.0, 1.7, 1.2, 22.0, 11.0, 4.0, "", 2.0),
}

# Marker colours per kind: (light theme, dark theme).
MARKER = {
    "greeting": (QColor(255, 212, 84), QColor(255, 206, 84)),
    "check-in": (QColor(152, 224, 186), QColor(126, 214, 168)),
    "break-offer": (QColor(255, 184, 136), QColor(255, 170, 120)),
    "acknowledgement": (QColor(255, 176, 198), QColor(255, 156, 186)),
}


@dataclass(frozen=True, slots=True)
class Palette:
    paper: QColor
    ink: QColor
    grain: QColor
    shadow: QColor
    label_on_marker: QColor


LIGHT = Palette(
    QColor(255, 252, 243),
    QColor(43, 37, 32),
    QColor(120, 96, 60, 26),
    QColor(60, 40, 20, 30),
    QColor(43, 37, 32),
)
DARK = Palette(
    QColor(37, 38, 45),
    QColor(246, 240, 226),
    QColor(255, 255, 255, 16),
    QColor(0, 0, 0, 70),
    QColor(30, 28, 30),
)


def _seed(*parts: object) -> int:
    return zlib.crc32("|".join(str(p) for p in parts).encode())


def rounded_loop(rect: QRectF, radius: float, step: float = 1.0) -> list[QPointF]:
    """Points clockwise around a rounded rectangle, from the top-left end of
    the top edge, about ``step`` apart."""
    r = min(radius, rect.width() / 2, rect.height() / 2)
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    pts: list[QPointF] = []

    def line(ax: float, ay: float, bx: float, by: float) -> None:
        n = max(1, round(math.hypot(bx - ax, by - ay) / step))
        pts.extend(QPointF(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n))

    def arc(cx: float, cy: float, a0: float) -> None:
        n = max(2, round(r * math.pi / 2 / step))
        for i in range(n):
            a = math.radians(a0 + 90.0 * i / n)
            pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))

    line(x0 + r, y0, x1 - r, y0)
    arc(x1 - r, y0 + r, -90)
    line(x1, y0 + r, x1, y1 - r)
    arc(x1 - r, y1 - r, 0)
    line(x1 - r, y1, x0 + r, y1)
    arc(x0 + r, y1 - r, 90)
    line(x0, y1 - r, x0, y0 + r)
    arc(x0 + r, y0 + r, 180)
    return pts


def wobble(
    pts: list[QPointF], amp: float, seed: int, tilt: float, centre: QPointF
) -> list[QPointF]:
    """Displace a closed loop along its normals by a seeded smooth noise,
    then turn it by ``tilt`` degrees about ``centre``."""
    noise = h.smooth_noise(seed)
    ns = h.normals(pts, closed=True)
    n = len(pts)
    t = QTransform().translate(centre.x(), centre.y()).rotate(tilt)
    t.translate(-centre.x(), -centre.y())
    return [
        t.map(p + nn * (amp * noise(i / n))) for i, (p, nn) in enumerate(zip(pts, ns, strict=True))
    ]


def loop_ink(loop: list[QPointF], width: float, seed: int, overshoot: float = 14.0) -> QPainterPath:
    """A closed loop drawn as one pen line: it starts a touch outside the
    loop, goes round, and runs ``overshoot`` px past its start, drifting
    inside, so the two ends cross like a hand-drawn closure."""
    pts = h.resample([*loop, loop[0]], STEP)
    extra = max(2, round(overshoot / STEP))
    return h.ink_stroke(*_crossed(pts[:-1], extra, 1.4, width, seed))


def _crossed(
    ring: list[QPointF], extra: int, drift: float, width: float, seed: int
) -> tuple[list[QPointF], list[float]]:
    """A closed ring as an open pen line whose ends cross: the first few
    samples ease in from ``drift`` px outside, the line goes round and on
    ``extra`` samples past its start, easing to ``drift`` px inside."""
    ns = h.normals(ring, closed=True)
    lead = 5
    head = [
        ring[i] + ns[i] * (drift * (1.0 - i / lead) ** 2) if i < lead else ring[i]
        for i in range(len(ring))
    ]
    over = [ring[i] - ns[i] * (drift * (i / extra) ** 1.5) for i in range(1, extra + 1)]
    line = [*head, ring[0], *over]
    return line, pressure(len(line), width, seed, extra)


def pressure(
    n: int, width: float, seed: int, tail_taper: int, dips: tuple[int, ...] = ()
) -> list[float]:
    """Pen widths along ``n`` samples: seeded swell and thinning, a landing
    taper at the start and a lift taper over the last ``tail_taper``."""
    noise = h.smooth_noise(seed ^ 0x5EED, harmonics=5)
    out = []
    land = 3
    for i in range(n):
        w = width * (1.0 + 0.32 * noise(i / max(n, 1)))
        if i < land:
            w *= 0.45 + 0.55 * i / land
        k = n - 1 - i
        if k < tail_taper:
            w *= 0.25 + 0.75 * k / tail_taper
        for d in dips:
            w *= 1.0 - 0.45 * math.exp(-(((i - d) / 2.2) ** 2))
        out.append(max(w, 0.35))
    return out


@dataclass(frozen=True, slots=True)
class Button:
    rect: QRectF
    label: str
    reply: Reply
    fill: QPainterPath
    ink: QPainterPath


class HandDrawnBubble:
    """One hand-drawn bubble. Logical px; see ``_harness_a.BubbleArt``."""

    def __init__(self, case: h.Case, dark: bool, side: str, tip_y: float | None) -> None:
        self.case, self.dark, self.side = case, dark, side
        self.style = STYLES[case.kind]
        self.pal = DARK if dark else LIGHT
        self.marker = MARKER[case.kind][1 if dark else 0]
        fam = h.load_family(FONT)
        self.font = h.make_font(fam, TEXT_PX)
        self.label_font = h.make_font(fam, LABEL_PX)
        self.seed = _seed(case.kind, case.text)
        self.path_elements = 0
        self._cache: dict[float, QImage] = {}
        self._layout(tip_y)

    # -- layout -------------------------------------------------------------------

    def _layout(self, tip_y: float | None) -> None:
        st = self.style
        fm, lfm = QFontMetricsF(self.font), QFontMetricsF(self.label_font)
        widths = [
            BTN_PAD * 2 + ICON_W + ICON_GAP + lfm.horizontalAdvance(lab) for lab in self.case.labels
        ]
        row_w = sum(widths) + BTN_GAP * max(0, len(widths) - 1)
        if self.case.replies:
            max_w, max_lines = max(row_w - 8, 230.0), 2
        else:
            max_w, max_lines = 178.0, 3
        self.lines = h.wrap(self.case.text, fm.horizontalAdvance, max_w, max_lines)
        text_w = max(fm.horizontalAdvance(s) for s in self.lines)
        heart = 26.0 if self.case.kind == "acknowledgement" else 0.0
        content_w = max(text_w + heart, row_w)
        pitch = TEXT_PX * LINE
        # On black paper the key phrase gets a gel-pen underline below its
        # descenders: the next line moves down to make room for it.
        key_line = next((i for i, s in enumerate(self.lines) if st.key and st.key in s), -1)
        under = 6.0 if self.dark and 0 <= key_line < len(self.lines) - 1 else 0.0
        text_h = pitch * (len(self.lines) - 1) + under + fm.ascent() + fm.descent()
        content_h = text_h + (10.0 + BTN_H if self.case.replies else 0.0)
        pad_x = st.pad_x if st.radius is not None else max(st.pad_x, content_h * 0.34)
        body_w = content_w + 2 * pad_x
        body_h = content_h + 2 * st.pad_y + (2.0 if st.radius is None else 0.0)
        left = MARGIN + (TAIL_LEN if self.side == "left" else 0.0)
        top = MARGIN + st.deco_top
        self.body = QRectF(left, top, body_w, body_h)
        self.size = QRectF(0, 0, body_w + 2 * MARGIN + TAIL_LEN, body_h + top + MARGIN)
        # Text, centred on the body for round balloons, left for the notes.
        x0 = self.body.left() + pad_x
        y0 = self.body.top() + st.pad_y + fm.ascent() + (1.0 if st.radius is None else 0.0)
        self.baselines = []
        for i, s in enumerate(self.lines):
            w = fm.horizontalAdvance(s)
            x = x0 + (content_w - heart - w) / 2 if not self.case.replies else x0
            self.baselines.append(
                (QPointF(x, y0 + i * pitch + (under if i > key_line else 0.0)), s)
            )
        # Buttons.
        self.buttons: list[Button] = []
        x = x0
        by = self.body.top() + st.pad_y + text_h + 10.0
        for i, (w, lab, rep) in enumerate(
            zip(widths, self.case.labels, self.case.replies, strict=True)
        ):
            r = QRectF(x, by, w, BTN_H)
            loop = wobble(rounded_loop(r, 12.0, 1.5), 0.9, self.seed + 31 * i, 0.0, r.center())
            fill = QPainterPath()
            h.catmull_rom(fill, h.resample([*loop, loop[0]], 6.0)[:-1], closed=True, start=True)
            ink = loop_ink(loop, 1.55 if i else 1.75, self.seed + 77 * i, overshoot=9.0)
            self.buttons.append(Button(r, lab, rep, fill, ink))
            x += w + BTN_GAP
        # The tail's tip.
        default = self.body.top() + self.body.height() * 0.6 + st.tail_lift
        ty = default if tip_y is None else tip_y
        tx = (
            self.body.right() + TAIL_LEN - 1
            if self.side == "right"
            else self.body.left() - TAIL_LEN + 1
        )
        self.tail_tip = QPointF(tx, ty)

    # -- the outline --------------------------------------------------------------

    def _outline(self) -> tuple[QPainterPath, QPainterPath]:
        """The fill (body and tail) and the ink line, as paths."""
        st = self.style
        b = self.body
        radius = b.height() / 2 if st.radius is None else st.radius
        loop = rounded_loop(b, radius, 1.0)
        loop = wobble(loop, st.wobble, self.seed, st.tilt, b.center())
        # Where the tail leaves: a gap on the side edge, its root level with
        # the tip but kept on the straight part (or the round end's middle).
        tip = self.tail_tip
        lo = b.top() + b.height() * 0.32
        hi = b.bottom() - b.height() * 0.22
        root = min(max(tip.y() - st.tail_lift, lo), hi)
        right = self.side == "right"
        edge_x = b.right() if right else b.left()

        def nearest(y: float) -> int:
            return min(
                (i for i, p in enumerate(loop) if (p.x() > b.center().x()) == right),
                key=lambda i: (loop[i].x() - edge_x) ** 2 * 0.2 + (loop[i].y() - y) ** 2,
            )

        ia, ib = nearest(root - TAIL_HALF), nearest(root + TAIL_HALF)
        if not right:
            ia, ib = ib, ia  # clockwise, the left edge goes upwards
        n = len(loop)
        body_run = [loop[(ib + k) % n] for k in range((ia - ib) % n + 1)]
        a, c = loop[ia], loop[ib]
        out = 1.0 if right else -1.0
        tail: list[QPointF] = []
        for k in range(1, 9):  # root (upper on the right) to the tip
            t = k / 8
            ctrl = QPointF(a.x() + out * TAIL_LEN * 0.55, a.y() + (tip.y() - a.y()) * 0.10)
            tail.append(_quad(a, ctrl, tip, t))
        for k in range(1, 9):  # the tip back to the other root
            t = k / 8
            ctrl = QPointF(c.x() + out * TAIL_LEN * 0.22, c.y() - (c.y() - tip.y()) * 0.55)
            tail.append(_quad(tip, ctrl, c, t))
        centre = h.resample([*body_run, *tail], STEP)
        fill = QPainterPath()
        h.catmull_rom(fill, centre[:-1], closed=True, start=True)
        # The pen: start just outside the root, go round, out along the
        # tail, back and on past the start.
        # It starts on the top edge, a fifth of the way along, so the
        # crossing of its two ends shows.
        ring = centre[:-1]
        start = min(
            range(len(ring)),
            key=lambda i: _d2(ring[i], QPointF(b.left() + b.width() * 0.2, b.top())),
        )
        ring = ring[start:] + ring[:start]
        line, _ = _crossed(ring, 5, 2.4, st.ink, self.seed)
        tip_i = min(range(len(line)), key=lambda i: _d2(line[i], tip))
        ink = h.ink_stroke(line, pressure(len(line), st.ink, self.seed, 5, (tip_i,)))
        # A second, lighter pass over part of the top and the far side, a
        # little off the first: the sketch line an artist leaves in.
        n = len(ring)
        noise = h.smooth_noise(self.seed ^ 0x2D, harmonics=3)
        ns2 = h.normals(ring, closed=True)
        a0, a1 = round(n * 0.08), round(n * 0.36)
        ghost_pts = [ring[i] + ns2[i] * (1.6 + 1.3 * noise(i / n)) for i in range(a0, a1)]
        m = len(ghost_pts)
        widths = [0.9 * math.sin(math.pi * (i + 0.5) / m) ** 0.6 + 0.15 for i in range(m)]
        self.ghost = h.ink_stroke(ghost_pts, widths) if m > 3 else QPainterPath()
        return fill, ink

    # -- painting -----------------------------------------------------------------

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
        pal = self.pal
        fill, ink = self._outline()
        count = fill.elementCount() + ink.elementCount()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.shadow)  # a flat, pale offset: no blur
        p.drawPath(fill.translated(2.0, 3.0))
        p.setBrush(pal.paper)
        p.drawPath(fill)
        count += self._grain(p, fill)
        count += self._highlight(p)
        for i, bt in enumerate(self.buttons):
            if i == 0:
                count += self._scribble(p, bt)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal.ink)
            p.drawPath(bt.ink)
            count += bt.ink.elementCount() + bt.fill.elementCount()
            _icon(
                p,
                bt.reply,
                QPointF(bt.rect.left() + BTN_PAD + ICON_W / 2, bt.rect.center().y()),
                pal.ink if i else pal.label_on_marker,
                self.seed + i,
            )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.ink)
        p.drawPath(ink)
        ghost = QColor(pal.ink)
        ghost.setAlpha(110)
        p.setBrush(ghost)
        p.drawPath(self.ghost)
        count += self.ghost.elementCount()
        count += _MARKS[self.case.kind](self, p)
        return count

    def _grain(self, p: QPainter, fill: QPainterPath) -> int:
        rng = random.Random(self.seed ^ 0x6A1)
        b = self.body
        p.save()
        p.setClipPath(fill)
        p.setBrush(self.pal.grain)
        n = int(b.width() * b.height() / 70)
        for _ in range(n):
            r = rng.uniform(0.3, 0.75)
            p.drawEllipse(
                QPointF(rng.uniform(b.left(), b.right()), rng.uniform(b.top(), b.bottom())), r, r
            )
        p.restore()
        return n * 5

    def _highlight(self, p: QPainter) -> int:
        """A highlighter swash under the key phrase: one broad, slightly
        tilted marker stroke with ragged ends, behind the text."""
        key = self.style.key
        if not key:
            return 0
        fm = QFontMetricsF(self.font)
        for base, s in self.baselines:
            at = s.find(key)
            if at < 0:
                continue
            x0 = base.x() + fm.horizontalAdvance(s[:at]) - 3
            x1 = x0 + fm.horizontalAdvance(key) + 6
            y = base.y() - fm.xHeight() * 0.18
            rng = random.Random(self.seed ^ 0x41)
            pts = h.resample(
                [
                    QPointF(x0, y + rng.uniform(0.5, 1.5)),
                    QPointF((x0 + x1) / 2, y - 0.8),
                    QPointF(x1, y - rng.uniform(1.0, 2.2)),
                ],
                3.0,
            )
            widths = [
                fm.xHeight() * 0.78 * (0.86 + 0.14 * math.sin(i * 0.7 + 1)) for i in range(len(pts))
            ]
            if self.dark:  # gel pen on black paper: an underline swoosh
                # Below the descenders, so it never crosses a letter.
                uy = base.y() + fm.tightBoundingRect(s).bottom() + 3.6
                pts = h.resample([QPointF(x0 + 2, uy + 0.6), QPointF(x1, uy - 0.6)], 3.0)
                pts = [q + QPointF(0, 0.7 * math.sin(i * 0.6)) for i, q in enumerate(pts)]
                widths = [
                    2.2 * (1.0 - 0.6 * abs(2 * i / (len(pts) - 1) - 1) ** 2)
                    for i in range(len(pts))
                ]
            path = h.ink_stroke(pts, widths)
            c = QColor(self.marker)
            c.setAlpha(255 if self.dark else 200)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawPath(path)
            return path.elementCount()
        return 0

    def _scribble(self, p: QPainter, bt: Button) -> int:
        """Colour the first answer in with marker: a dense zigzag of round
        strokes inside its box, leaving the paper showing at the edges."""
        r = bt.rect.adjusted(3.5, 3.5, -3.5, -3.5)
        rng = random.Random(self.seed ^ 0x5C)
        zig = QPainterPath()
        x = r.left()
        zig.moveTo(x, r.bottom() - rng.uniform(0, 2))
        up = True
        slant = r.height() * 0.45
        while x < r.right() + slant:
            x += 2.6
            jitter = rng.uniform(-1.0, 1.0)
            zig.lineTo(
                x - (slant if up else 0.0) + jitter * 0.5, (r.top() if up else r.bottom()) + jitter
            )
            up = not up
        c = QColor(self.marker)
        pen = QPen(c, 4.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.save()
        p.setClipPath(bt.fill)
        # A first, lighter coat, so no paper shows behind the label, then
        # the scribble on top for the marker's streaks.
        under = QColor(c)
        under.setAlpha(205)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(under)
        p.drawRoundedRect(bt.rect.adjusted(2.2, 2.4, -2.2, -2.4), 9.0, 9.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawPath(zig)
        p.restore()
        return zig.elementCount()

    def paint(self, p: QPainter, hover: int | None = None, text: bool = True) -> None:
        dpr = p.device().devicePixelRatioF() if p.device() else 1.0
        p.drawImage(QPointF(0, 0), self.backdrop(dpr))
        if hover is not None and 0 <= hover < len(self.buttons):
            bt = self.buttons[hover]
            c = QColor(self.marker)
            c.setAlpha(70 if self.dark else 120)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawPath(bt.fill.translated(0.0, 0.0))
            p.setBrush(self.pal.ink)
            p.drawPath(bt.ink.translated(0.6, 0.6))
        if not text:
            return
        p.setFont(self.font)
        p.setPen(self.pal.ink)
        for base, s in self.baselines:
            p.drawText(base, s)
        p.setFont(self.label_font)
        lfm = QFontMetricsF(self.label_font)
        for i, bt in enumerate(self.buttons):
            p.setPen(self.pal.label_on_marker if i == 0 else self.pal.ink)
            x = bt.rect.left() + BTN_PAD + ICON_W + ICON_GAP
            y = bt.rect.center().y() + lfm.capHeight() / 2  # optical centre
            p.drawText(QPointF(x, y), bt.label)

    def text_runs(self) -> list[h.TextRun]:
        lfm = QFontMetricsF(self.label_font)
        runs = [
            h.TextRun(h.ink_box(self.font, s, b), self.pal.ink, "message")
            for b, s in self.baselines
        ]
        for i, bt in enumerate(self.buttons):
            x = bt.rect.left() + BTN_PAD + ICON_W + ICON_GAP
            y = bt.rect.center().y() + lfm.capHeight() / 2  # optical centre
            runs.append(
                h.TextRun(
                    h.ink_box(self.label_font, bt.label, QPointF(x, y)),
                    self.pal.label_on_marker if i == 0 else self.pal.ink,
                    "primary answer" if i == 0 else "answer",
                )
            )
        return runs


def _quad(a: QPointF, c: QPointF, b: QPointF, t: float) -> QPointF:
    u = 1 - t
    return a * (u * u) + c * (2 * u * t) + b * (t * t)


def _d2(a: QPointF, b: QPointF) -> float:
    return (a.x() - b.x()) ** 2 + (a.y() - b.y()) ** 2


# -- doodles ---------------------------------------------------------------------------


def _pen(c: QColor, w: float) -> QPen:
    pen = QPen(c, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _icon(p: QPainter, reply: Reply, c: QPointF, ink: QColor, seed: int) -> None:
    """A small doodled icon (about 16 px): drawn quickly, not ruled."""
    p.save()
    p.translate(c)
    p.setPen(_pen(ink, 1.55))
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    if reply is Reply.STILL_WORKING:  # a laptop
        path.moveTo(-5.2, 2.6)
        path.lineTo(-5.0, -5.0)
        path.lineTo(5.3, -5.3)
        path.lineTo(5.0, 2.4)
        path.moveTo(-7.6, 4.8)
        path.quadTo(0, 4.2, 7.4, 5.0)
    elif reply is Reply.JUST_BROWSING:  # a magnifier
        path.addEllipse(QPointF(-1.5, -1.6), 4.4, 4.6)
        path.moveTo(1.9, 2.0)
        path.lineTo(6.4, 6.6)
    elif reply is Reply.DONT_DISTURB:  # a crescent moon and a dot
        path.moveTo(2.4, -6.2)
        path.cubicTo(-6.0, -6.4, -6.4, 6.6, 2.8, 5.6)
        path.cubicTo(-2.4, 3.6, -2.6, -3.6, 2.4, -6.2)
        p.drawPoint(QPointF(5.6, -2.4))
    elif reply is Reply.TAKE_BREAK:  # a mug with steam
        path.moveTo(-5.6, -1.2)
        path.lineTo(-4.8, 6.0)
        path.lineTo(3.2, 6.2)
        path.lineTo(3.8, -1.4)
        path.moveTo(3.6, 0.6)
        path.cubicTo(7.2, 0.4, 7.0, 4.6, 3.4, 4.2)
        path.moveTo(-2.4, -3.2)
        path.cubicTo(-3.8, -4.8, -1.0, -5.6, -2.2, -7.4)
        path.moveTo(1.0, -3.2)
        path.cubicTo(-0.4, -4.8, 2.4, -5.6, 1.2, -7.4)
    elif reply is Reply.REMIND_LATER:  # a bell
        path.moveTo(-6.0, 3.6)
        path.cubicTo(-4.0, 2.6, -4.8, -5.8, 0.0, -5.8)
        path.cubicTo(4.8, -5.8, 4.2, 2.6, 6.2, 3.4)
        path.closeSubpath()
        path.moveTo(-1.6, 5.8)
        path.quadTo(0.2, 7.4, 1.8, 5.6)
    elif reply is Reply.SKIP:  # a hopping arrow
        path.moveTo(-7.0, 3.6)
        path.cubicTo(-4.6, -5.4, 2.6, -5.4, 5.2, 1.4)
        path.moveTo(1.6, 1.2)
        path.lineTo(5.4, 2.0)
        path.lineTo(6.4, -1.8)
    p.drawPath(path)
    p.restore()


def _star(cx: float, cy: float, r: float, seed: int) -> QPainterPath:
    rng = random.Random(seed)
    pts = []
    for i in range(10):
        a = -math.pi / 2 + i * math.pi / 5 + rng.uniform(-0.08, 0.08)
        rr = r * (1.0 if i % 2 == 0 else 0.48) * rng.uniform(0.9, 1.08)
        pts.append(QPointF(cx + rr * math.cos(a), cy + rr * math.sin(a)))
    path = QPainterPath()
    path.moveTo(pts[0])
    for q in pts[1:]:
        path.lineTo(q)
    path.closeSubpath()
    return path


def _greeting_marks(b: HandDrawnBubble, p: QPainter) -> int:
    """A doodled star sitting on the top edge and three burst ticks off the
    far top corner: a wave hello."""
    body = b.body
    sx = body.right() - 34 if b.side == "right" else body.left() + 34
    star = _star(sx, body.top() + 1, 10.5, b.seed)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(b.marker)
    p.drawPath(star.translated(1.2, 1.2))
    p.setPen(_pen(b.pal.ink, 1.6))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(star)
    cx = body.left() + 10 if b.side == "right" else body.right() - 10
    sgn = -1 if b.side == "right" else 1
    ticks = QPainterPath()
    for ang, l0, l1 in ((200, 4, 11), (235, 5, 13), (268, 4, 10)):
        a = math.radians(ang if sgn < 0 else 180 - ang)
        ticks.moveTo(cx + l0 * math.cos(a), body.top() + 6 + l0 * math.sin(a))
        ticks.lineTo(cx + l1 * math.cos(a), body.top() + 6 + l1 * math.sin(a))
    p.setPen(_pen(b.pal.ink, 1.8))
    p.drawPath(ticks)
    return star.elementCount() + ticks.elementCount()


def _check_marks(b: HandDrawnBubble, p: QPainter) -> int:
    """A doodled clock stuck on the far top corner, hands at twenty-five
    past, with two little 'tick tock' lines."""
    body = b.body
    r = 13.0
    cx = body.right() - 24 if b.side == "right" else body.left() + 24
    cy = body.top() + 0.5
    loop = wobble(
        rounded_loop(QRectF(cx - r, cy - r, 2 * r, 2 * r), r, 1.0),
        0.6,
        b.seed ^ 3,
        0,
        QPointF(cx, cy),
    )
    face = QPainterPath()
    h.catmull_rom(face, h.resample([*loop, loop[0]], 4.0)[:-1], closed=True, start=True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(b.marker)
    p.drawPath(face)
    p.setBrush(b.pal.paper)
    p.drawPath(face.intersected(QPainterPath(face).translated(-2.2, -2.2)))
    p.setBrush(b.pal.ink)
    ink = loop_ink(loop, 1.7, b.seed ^ 9, overshoot=8)
    p.drawPath(ink)
    hour = math.radians(-35)  # a little after two
    hands = QPainterPath(QPointF(cx + 5.2 * math.cos(hour), cy + 5.2 * math.sin(hour)))
    hands.lineTo(cx, cy)
    a = math.radians(60)  # the minute hand on the five: twenty-five past
    hands.lineTo(cx + 8.4 * math.cos(a), cy + 8.4 * math.sin(a))
    p.setPen(_pen(b.pal.ink, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(hands)
    p.setPen(_pen(b.pal.ink, 2.2))
    for ang in (0, 90, 180, 270):
        t = math.radians(ang)
        p.drawPoint(QPointF(cx + (r - 4.2) * math.cos(t), cy + (r - 4.2) * math.sin(t)))
    tt = QPainterPath()
    tt.moveTo(cx + 16, cy - 10)
    tt.lineTo(cx + 20, cy - 14)
    tt.moveTo(cx + 18, cy - 4)
    tt.lineTo(cx + 23, cy - 5)
    p.setPen(_pen(b.pal.ink, 1.5))
    p.drawPath(tt if b.side == "right" else QTransform(-1, 0, 0, 1, 2 * cx, 0).map(tt))
    return (
        face.elementCount() * 2 + ink.elementCount() + hands.elementCount() + tt.elementCount() + 4
    )


def _break_marks(b: HandDrawnBubble, p: QPainter) -> int:
    """A steaming mug resting on the top edge, away from the tail."""
    body = b.body
    cx = body.right() - 40 if b.side == "right" else body.left() + 40
    base = body.top() + 1.5
    mug = QPainterPath(QPointF(cx - 9, base - 15))
    mug.lineTo(cx - 8, base - 1)
    mug.quadTo(cx, base + 0.8, cx + 8.2, base - 1.2)
    mug.lineTo(cx + 9, base - 15.4)
    mug.quadTo(cx, base - 13.6, cx - 9, base - 15)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(b.pal.paper)
    p.drawPath(mug)
    p.setBrush(b.marker)
    p.drawPath(mug.translated(1.5, 1.0).intersected(mug))
    p.setPen(_pen(b.pal.ink, 1.75))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(mug)
    handle = QPainterPath(QPointF(cx + 8.8, base - 12))
    handle.cubicTo(cx + 15.5, base - 12.5, cx + 15, base - 4, cx + 8.4, base - 5)
    p.drawPath(handle)
    steam = QPainterPath()
    for dx, top in ((-4.0, -26.0), (1.5, -29.0), (6.5, -25.0)):
        steam.moveTo(cx + dx, base - 17)
        steam.cubicTo(cx + dx - 3, base - 20, cx + dx + 3, base + top + 4, cx + dx, base + top)
    p.setPen(_pen(b.pal.ink, 1.3))
    p.drawPath(steam)
    return mug.elementCount() * 3 + handle.elementCount() + steam.elementCount()


def _ack_marks(b: HandDrawnBubble, p: QPainter) -> int:
    """A small marker heart after the last line."""
    fm = QFontMetricsF(b.font)
    base, s = b.baselines[-1]
    x = base.x() + fm.horizontalAdvance(s) + 14
    y = base.y() - fm.xHeight() * 0.7
    heart = QPainterPath(QPointF(x, y + 6.5))
    heart.cubicTo(x - 10.5, y - 0.5, x - 5.5, y - 9.5, x + 0.2, y - 3.2)
    heart.cubicTo(x + 5.8, y - 9.8, x + 10.8, y - 0.8, x, y + 6.5)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(b.marker)
    p.drawPath(heart.translated(1.3, 1.3))
    p.setPen(_pen(b.pal.ink, 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(heart)
    return heart.elementCount() * 2


_MARKS = {
    "greeting": _greeting_marks,
    "check-in": _check_marks,
    "break-offer": _break_marks,
    "acknowledgement": _ack_marks,
}


def factory(case: h.Case, dark: bool, side: str, tip_y: float | None) -> HandDrawnBubble:
    return HandDrawnBubble(case, dark, side, tip_y)


def main() -> int:
    quick = sys.argv[1:2] == ["--quick"]
    out = Path(sys.argv[2]) if quick and len(sys.argv) > 2 else OUT
    h.render_direction("hand_drawn", "Hand-drawn dialogue", factory, out, quick=quick)
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["HandDrawnBubble", "QFont", "factory"]
