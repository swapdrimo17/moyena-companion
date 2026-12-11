"""Direction 4, "Animated fantasy": a little dream cloud with star motes.

Concept: Moyena talks in a soft, parchment-cream dream cloud that drifts
beside her, lit from above by moonlight and fading to a lavender twilight
underneath. Its edge is a single delicate violet line. A faint aura (gold
above, lavender below) surrounds it instead of a drop shadow. A curling
comet wisp, not a tail, trails from the cloud towards her and ends in a tiny
gold star just short of her cheek. Gold sparkle motes hang in the aura.

Colour: a triad around Moyena's mint (hue ~157°): twilight violet (~265°)
for the outline, aura and secondary answers; star gold (~40°) for stars,
the moon and the lead-in words; mint for the main answer. Cream body,
violet-ink text. The dark theme is a night cloud: indigo, moonlit along the
top, faint stars inside it, cream text and gold lead-ins.

Shape: billows of clearly different sizes placed by hand for each kind (no
repeated scallop), melted together with a smooth minimum (``_sdf_b.smin``),
so the valleys between them are soft, never creased.

The four kinds:

* greeting: a round puff with one big crown billow, a crescent moon peeking
  over its shoulder, "Hi again!" big in gold-brown on its own line;
* check-in: a wider cloud rising to the left, a small gold hourglass with
  falling stardust at its right shoulder; "Psst…" whispered in violet;
  three answer charms;
* break offer: a long, low, lazy cloud with a drowsy crescent moon (a
  closed eye) and two small stars; "A little breather?" in gold-brown;
* acknowledgement: a small two-billow puff with a gold heart-star.

What could animate later, cheaply (none of it animates in these previews):
the motes and the decoration's sparkles twinkle (scale and alpha of 3 to 7
tiny paths drawn on top of the cached backdrop, about 30 path fills per
frame, for ~1.6 s after the bubble appears, then they stop; never in calm,
quiet or reduced-motion mode); the comet star could slide along the wisp
once on entrance (one path). The cloud and aura stay one cached image.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from .. import _harness_b as hb
from .. import _sdf_b as sdf

MSG_FONT = "grandstander"
BTN_FONT = "nunito"
RGB = tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class Palette:
    top: RGB  # moonlit top of the cloud
    core: RGB
    under: RGB  # twilight underside
    alpha: float
    outline: RGB
    outline_alpha: float
    aura_top: RGB
    aura_bottom: RGB
    aura_alpha: float
    ink: QColor
    lead: QColor
    whisper: QColor
    gold: QColor
    gold_deep: QColor
    star_alpha: int
    primary: tuple[QColor, QColor, QColor]  # fill top, fill bottom, text
    secondary: tuple[QColor, QColor, QColor, QColor]  # top, bottom, edge, text


DAY = Palette(
    top=(255, 252, 244),
    core=(255, 247, 232),
    under=(226, 214, 246),
    alpha=1.0,
    outline=(132, 104, 196),
    outline_alpha=0.62,
    aura_top=(255, 214, 140),
    aura_bottom=(186, 160, 240),
    aura_alpha=0.34,
    ink=QColor(58, 40, 92),
    lead=QColor(146, 84, 14),
    whisper=QColor(110, 80, 170),
    gold=QColor(246, 190, 74),
    gold_deep=QColor(196, 132, 30),
    star_alpha=255,
    primary=(QColor(44, 128, 104), QColor(26, 98, 80), QColor(255, 250, 236)),
    secondary=(
        QColor(250, 246, 255),
        QColor(234, 226, 252),
        QColor(170, 150, 222),
        QColor(58, 40, 100),
    ),
)
NIGHT = Palette(
    top=(78, 72, 140),
    core=(46, 42, 94),
    under=(30, 26, 64),
    alpha=1.0,
    outline=(176, 160, 255),
    outline_alpha=0.55,
    aura_top=(150, 140, 255),
    aura_bottom=(120, 90, 220),
    aura_alpha=0.30,
    ink=QColor(250, 244, 228),
    lead=QColor(255, 210, 120),
    whisper=QColor(196, 184, 255),
    gold=QColor(255, 206, 100),
    gold_deep=QColor(230, 160, 50),
    star_alpha=255,
    primary=(QColor(140, 226, 192), QColor(104, 200, 164), QColor(14, 44, 38)),
    secondary=(
        QColor(78, 70, 140),
        QColor(62, 56, 118),
        QColor(140, 128, 220),
        QColor(250, 244, 228),
    ),
)


@dataclass(frozen=True, slots=True)
class Shape:
    """The billows of one kind: (u along the top 0..1, radius px, lift px),
    side puffs (v down the left side 0..1, radius), and the decoration."""

    top: tuple[tuple[float, float, float], ...]
    left: tuple[tuple[float, float], ...]
    bottom: tuple[tuple[float, float], ...]  # (u, radius) broad, low lobes
    deco: str
    lead_px: float
    lead_own_line: bool
    max_text: float
    whisper: bool = False


SHAPES = {
    "greeting": Shape(
        top=((0.32, 30.0, 4.0), (0.76, 21.0, 0.0)),
        left=((0.6, 20.0),),
        bottom=((0.35, 24.0), (0.75, 18.0)),
        deco="moon",
        lead_px=21.0,
        lead_own_line=True,
        max_text=160.0,
    ),
    "check-in": Shape(
        top=((0.1, 20.0, 0.0), (0.34, 28.0, 4.0), (0.62, 19.0, 0.0), (0.86, 15.0, -3.0)),
        left=((0.5, 20.0),),
        bottom=((0.2, 30.0), (0.62, 40.0)),
        deco="hourglass",
        lead_px=14.5,
        lead_own_line=False,
        max_text=300.0,
        whisper=True,
    ),
    "break-offer": Shape(
        top=((0.15, 22.0, 0.0), (0.42, 17.0, -3.0), (0.68, 26.0, 3.0)),
        left=((0.62, 19.0),),
        bottom=((0.3, 44.0), (0.8, 30.0)),
        deco="sleepy-moon",
        lead_px=18.0,
        lead_own_line=True,
        max_text=300.0,
    ),
    "acknowledgement": Shape(
        top=((0.36, 26.0, 3.0), (0.8, 17.0, 0.0)),
        left=((0.55, 17.0),),
        bottom=((0.5, 30.0),),
        deco="heart",
        lead_px=17.0,
        lead_own_line=False,
        max_text=170.0,
    ),
}

BODY_PX, BODY_W = 16.0, 600
BTN_PX, BTN_W = 13.0, 700
BTN_H = 30.0
BTN_PAD = 12.5
BTN_GAP = 7.0
LEADING = 20.5
PAD_X, PAD_TOP, PAD_BOTTOM = 16.0, 12.0, 14.0
AURA = 12.0  # room for the aura, all round
WISP_GAP = 3.0
CHARM_OVERHANG = 10.0  # charms may reach this far past the text column


@dataclass(slots=True)
class Charm:
    label: str
    rect: QRectF
    primary: bool


@dataclass(slots=True)
class FantasyBubble:
    case: hb.Case
    dark: bool
    size: QSizeF = field(default_factory=QSizeF)
    anchor: QPointF = field(default_factory=QPointF)
    runs: list[hb.TextRun] = field(default_factory=list)
    cost: hb.Cost = field(default_factory=hb.Cost)
    content: QRectF = field(default_factory=QRectF)  # text + charms
    charms: list[Charm] = field(default_factory=list)
    lines: list[hb.TextLine] = field(default_factory=list)
    text_origin: QPointF = field(default_factory=QPointF)
    text_w: float = 0.0
    motes: list[tuple[float, float, float, int]] = field(default_factory=list)
    _cache: dict[float, QImage] = field(default_factory=dict)
    _wisp: list[tuple[float, float, float]] = field(default_factory=list)
    _paths: int = 0

    def __post_init__(self) -> None:  # noqa: PLR0915 (one layout, read top to bottom)
        sh = SHAPES[self.case.name]
        pal = NIGHT if self.dark else DAY
        body_font = hb.font(MSG_FONT, BODY_PX, BODY_W, 0.15)
        lead_w = 500 if sh.whisper else 700
        lead_font = hb.font(MSG_FONT, sh.lead_px, lead_w, 0.3)
        lead_c = pal.whisper if sh.whisper else pal.lead
        text, lead = self.case.text, self.case.lead
        if sh.lead_own_line and lead:
            first = hb.balanced_wrap(lead, lead, body_font, lead_font, 400, pal.ink, lead_c)
            rest = text[len(lead) :].strip()
            self.lines = first + hb.balanced_wrap(
                rest, "", body_font, lead_font, sh.max_text, pal.ink, lead_c
            )
        else:
            self.lines = hb.balanced_wrap(
                text, lead, body_font, lead_font, sh.max_text, pal.ink, lead_c
            )
        self.text_w = max(line.width for line in self.lines)
        _, text_h = hb.draw_lines(None, self.lines, 0, 0, LEADING)

        fm = QFontMetricsF(hb.font(BTN_FONT, BTN_PX, BTN_W))
        widths = []
        for i, r in enumerate(self.case.replies):
            star = 14.0 if i == 0 else 0.0  # the main answer carries a small star
            widths.append(fm.horizontalAdvance(r) + 2 * BTN_PAD + star)
        row_w = sum(widths) + BTN_GAP * max(0, len(widths) - 1)
        deco_w = 30.0  # room at the top right for the decoration
        inner_w = max(self.text_w + deco_w, row_w - 2 * CHARM_OVERHANG)
        inner_h = text_h + (BTN_H + 9.0 if widths else 0.0)
        top_room = max(r * 0.5 + lift for _, r, lift in sh.top) + 3.0
        left = AURA + max(r for _, r in sh.left) * 0.45 + 2.0
        self.content = QRectF(left + PAD_X, AURA + top_room + PAD_TOP, inner_w, inner_h)
        self.text_origin = QPointF(self.content.left(), self.content.top())
        if self.case.name in ("greeting", "acknowledgement") and not widths:
            self.text_origin = QPointF(self.content.left() + 2.0, self.content.top())
        x = self.content.left() + (inner_w - row_w) / 2.0 if widths else 0.0
        y = self.content.bottom() - BTN_H
        for i, (label, w) in enumerate(zip(self.case.replies, widths, strict=True)):
            self.charms.append(Charm(label, QRectF(x, y, w, BTN_H), i == 0))
            x += w + BTN_GAP

        body = self.box()
        # the comet wisp: from low on the right side, curling down to her
        bottom_room = max(r for _, r in sh.bottom) * 0.35
        p0 = QPointF(body.right() - 10.0, body.bottom() - min(22.0, body.height() * 0.3))
        p3 = QPointF(body.right() + 30.0, p0.y() + 10.0)
        self.anchor = QPointF(p3.x() + WISP_GAP + 4.0, p3.y())
        p1 = QPointF(p0.x() + 16.0, p0.y() + 16.0)
        p2 = QPointF(p3.x() - 18.0, p3.y() + 14.0)
        n = 18
        for k in range(n + 1):
            t = k / n
            mt = 1 - t
            px = mt**3 * p0.x() + 3 * mt * mt * t * p1.x() + 3 * mt * t * t * p2.x() + t**3 * p3.x()
            py = mt**3 * p0.y() + 3 * mt * mt * t * p1.y() + 3 * mt * t * t * p2.y() + t**3 * p3.y()
            r = 7.5 * (1 - t) ** 1.5 + 0.9
            self._wisp.append((px, py, r))
        low = max([body.bottom() + bottom_room] + [c.rect.bottom() for c in self.charms])
        self.size = QSizeF(math.ceil(self.anchor.x() + 1.0), math.ceil(low + AURA + 4.0))
        self._place_motes()
        self.runs = self._text(None)

    def box(self) -> QRectF:
        """The cloud's base: the content with its padding. Answer charms sit
        on the cloud's lower rim, half hanging out, so the cloud need not
        grow to hold them."""
        bottom = -BTN_H * 0.45 if self.case.replies else PAD_BOTTOM
        return self.content.adjusted(-PAD_X, -PAD_TOP, PAD_X, bottom)

    def _place_motes(self) -> None:
        """Sparkle motes in the aura: a few, of clearly different sizes,
        none on the text. (x, y, size, kind: 0 dot, 1 star)."""
        rng = random.Random(len(self.case.text) * 7 + (3 if self.dark else 0))
        b = self.box()
        spots = [
            (b.left() - 8.0, b.top() + 2.0, 5.2, 1),
            (b.left() + b.width() * 0.5, b.top() - 20.0, 2.2, 0),
            (b.right() + 6.0, b.top() - 2.0, 3.8, 1),
            (b.left() + 4.0, b.bottom() + 9.0, 1.7, 0),
            (b.right() - b.width() * 0.32, b.bottom() + 12.0, 2.8, 1),
        ]
        for x, y, s, k in spots:
            self.motes.append((x + rng.uniform(-3, 3), y + rng.uniform(-2, 2), s, k))

    def silhouette(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """The cloud and its charms without the wisp (for proportion checks)."""
        d = self._field(x, y)[1]
        for c in self.charms:
            r = c.rect
            box = sdf.round_box(
                x, y, r.center().x(), r.center().y(), r.width() / 2, r.height() / 2, r.height() / 2
            )
            d = np.minimum(d, box)
        return d

    # -- the field -------------------------------------------------------------------

    def _field(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(cloud with wisp, cloud only)."""
        sh = SHAPES[self.case.name]
        b = self.box()
        cx, cy = b.center().x(), b.center().y()
        d = sdf.round_box(x, y, cx, cy, b.width() / 2, b.height() / 2, min(30.0, b.height() / 2))
        for u, r, lift in sh.top:
            bx = b.left() + u * b.width()
            d = sdf.smin(d, sdf.circle(x, y, bx, b.top() + r * 0.5 - lift, r), 8.0)
        for v, r in sh.left:
            d = sdf.smin(d, sdf.circle(x, y, b.left() + r * 0.55, b.top() + v * b.height(), r), 9.0)
        for u, r in sh.bottom if not self.charms else ():
            # broad, flat lobes: wide ellipses just under the base
            bx = b.left() + u * b.width()
            d = sdf.smin(d, sdf.ellipse(x, y, bx, b.bottom() - r * 0.2, r * 1.6, r * 0.45), 10.0)
        cloud = d
        # the wisp: tapered capsules between successive points of its curve,
        # evaluated only inside its own bounding box
        w = np.full_like(x, 1e3)
        xs_, ys_ = [q[0] for q in self._wisp], [q[1] for q in self._wisp]
        box = (x > min(xs_) - 14) & (x < max(xs_) + 14) & (y > min(ys_) - 14) & (y < max(ys_) + 14)
        rows = np.where(box.any(axis=1))[0]
        cols = np.where(box.any(axis=0))[0]
        if rows.size and cols.size:
            sl = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
            sx, sy = x[sl], y[sl]
            sw = np.full_like(sx, 1e3)
            for (ax, ay, ra), (bx, by, rb) in zip(self._wisp, self._wisp[1:], strict=False):
                sw = np.minimum(sw, sdf.capsule(sx, sy, ax, ay, bx, by, ra, rb))
            w[sl] = sw
        return sdf.smin(cloud, w, 6.0), cloud

    # -- the cached backdrop ------------------------------------------------------------

    def render_backdrop(self, dpr: float) -> QImage:
        cached = self._cache.get(dpr)
        if cached is not None:
            return cached
        pal = NIGHT if self.dark else DAY
        w_px, h_px = round(self.size.width() * dpr), round(self.size.height() * dpr)
        grid = sdf.Grid(w_px, h_px, dpr)
        d_l, _ = self._field(grid.x, grid.y)
        d = grid.up(d_l).ravel()
        nx, ny = (a.ravel() for a in grid.normals(d_l))
        y = grid.dy.ravel()
        cov = np.clip(0.5 - d * dpr, 0.0, 1.0)
        depth = np.maximum(-d, 0.0)
        c = sdf.Canvas(h_px, w_px)
        # 1. the aura: gold above, lavender below; very light, no drop shadow
        ring = np.flatnonzero((d < 26.0) & (cov < 1.0))
        vy = np.clip(y[ring] / max(1.0, self.size.height()), 0.0, 1.0)[:, None]
        aura_c = (
            np.asarray(pal.aura_top, np.float32) * (1 - vy)
            + np.asarray(pal.aura_bottom, np.float32) * vy
        )
        out = np.maximum(d[ring], 0.0)
        c.over(aura_c, pal.aura_alpha * np.exp(-out / 5.5) * (1.0 - cov[ring]), ring)
        behind = self._behind(w_px, h_px, dpr)
        if behind is not None:  # the greeting's moon, peeking from behind the cloud
            rgb, a = behind
            c.rgb *= (1 - a)[:, None]
            c.rgb += rgb
            c.a *= 1 - a
            c.a += a
        # 2. the cloud: moonlit top, cream core, twilight underside
        b = self.box()
        v = np.clip((y - (b.top() - 20.0)) / (b.height() + 30.0), 0.0, 1.0)[:, None]
        top = np.asarray(pal.top, np.float32)
        core = np.asarray(pal.core, np.float32)
        under = np.asarray(pal.under, np.float32)
        col = np.where(v < 0.5, top + (core - top) * (v / 0.5), core)
        # the underside: where the edge faces down, within ~12 px of it
        dusk = np.clip(ny, 0.0, 1.0) ** 1.5 * np.exp(-depth / 9.0)
        col = col + (under - col) * dusk[:, None] * 0.85
        c.over(col, pal.alpha * cov)
        # 3. moonlight: a soft glow inside the upper edges (edge band only)
        edge = np.flatnonzero((cov > 0.0) & (depth < 9.0))
        de, ce = depth[edge], cov[edge]
        facing = np.clip(-ny[edge] * 0.9 - nx[edge] * 0.3, 0.0, 1.0)
        c.add_light(
            (255, 255, 255), 0.55 * facing**2 * np.exp(-(((de - 3.0) / 2.5) ** 2)) * ce, edge
        )
        if self.dark:
            self._night_stars(c, grid, depth)
        # 4. the line: one delicate violet contour
        c.over(
            pal.outline, pal.outline_alpha * np.clip((1.1 - de) * dpr + 0.5, 0.0, 1.0) * ce, edge
        )
        data = c.bgra()
        img = QImage(
            data.data, w_px, h_px, w_px * 4, QImage.Format.Format_ARGB32_Premultiplied
        ).copy()
        img.setDevicePixelRatio(dpr)
        self._paint_static(img)
        self.cost.cached_images = 1
        self.cost.paths = self._paths
        self.cost.notes = [f"field samples {grid.lw * grid.lh} (logical), shaded px {w_px * h_px}"]
        self._cache[dpr] = img
        return img

    def _behind(self, w: int, h: int, dpr: float) -> tuple[np.ndarray, np.ndarray] | None:
        """Decoration that sits behind the cloud (premultiplied rgb, alpha)."""
        if SHAPES[self.case.name].deco != "moon":
            return None
        pal = NIGHT if self.dark else DAY
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        img.setDevicePixelRatio(dpr)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        b = self.box()
        r = 11.0
        mx, my = b.left() + b.width() * 0.62, b.top() - 12.0
        moon = _crescent(mx, my, r, -1.0)
        grad = QLinearGradient(mx - r, my - r, mx + r, my + r)
        grad.setColorAt(0, pal.gold.lighter(118))
        grad.setColorAt(1, pal.gold)
        pen = QPen(pal.gold_deep, 1.1)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(grad)
        p.drawPath(moon)
        p.end()
        self._paths += moon.elementCount()
        arr = (
            np.frombuffer(img.constBits(), np.uint8, h * w * 4).reshape(h, w, 4).astype(np.float32)
        )
        rgb = arr[..., 2::-1][..., :3].reshape(-1, 3) / 255.0
        return rgb, arr[..., 3].ravel() / 255.0

    def _night_stars(self, c: sdf.Canvas, grid: sdf.Grid, depth: np.ndarray) -> None:
        """A few faint pin-prick stars inside the night cloud, kept to its
        edge band so none sits behind a letter (each in a small window)."""
        rng = random.Random(42)
        b = self.box()
        dpr = grid.dpr
        for _ in range(16):
            sx = rng.uniform(b.left() - 10, b.right() + 10)
            sy = rng.uniform(b.top() - 20, b.bottom() + 6)
            x0, x1 = max(0, int((sx - 2) * dpr)), min(c.w, int((sx + 2) * dpr) + 1)
            y0, y1 = max(0, int((sy - 2) * dpr)), min(c.h, int((sy + 2) * dpr) + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            idx = (np.arange(y0, y1)[:, None] * c.w + np.arange(x0, x1)[None, :]).ravel()
            px, py = grid.dx.ravel()[idx], grid.dy.ravel()[idx]
            spot = np.exp(-((px - sx) ** 2 + (py - sy) ** 2) / 0.5)
            keep = np.exp(-(((depth[idx] - 7.0) / 4.0) ** 2)) * (c.a[idx] > 0.5)
            c.add_light((230, 224, 255), 0.85 * spot * keep, idx)

    def _paint_static(self, img: QImage) -> None:  # noqa: PLR0915
        """Gold decoration (static parts) into the backdrop."""
        pal = NIGHT if self.dark else DAY
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paths: list[QPainterPath] = []
        deco = SHAPES[self.case.name].deco
        # the decoration sits at the top right of the content, clear of text
        dx, dy = self.content.right() - 12.0, self.content.top() + 6.0
        gold = pal.gold
        ink = pal.gold_deep
        pen = QPen(ink, 1.1)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        if deco == "sleepy-moon":
            r = 11.0
            mx, my = dx, dy + 2.0
            moon = _crescent(mx, my, r, 0.5)
            grad = QLinearGradient(mx - r, my - r, mx + r, my + r)
            grad.setColorAt(0, gold.lighter(118))
            grad.setColorAt(1, gold)
            p.setBrush(grad)
            p.setPen(pen)
            p.drawPath(moon)
            paths.append(moon)
            if deco == "sleepy-moon":  # a closed, content eye and a tiny smile
                eye = QPainterPath()
                ex, ey = mx - r * 0.42, my - r * 0.12
                eye.moveTo(ex - 2.6, ey)
                eye.quadTo(ex, ey + 2.4, ex + 2.6, ey)
                p.setBrush(Qt.BrushStyle.NoBrush)
                eye_pen = QPen(ink.darker(130), 1.1)
                eye_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(eye_pen)
                p.drawPath(eye)
                paths.append(eye)
        elif deco == "hourglass":
            hg = _hourglass(dx, dy + 4.0, 9.0)
            p.setPen(pen)
            p.setBrush(QColor(255, 255, 255, 90) if not self.dark else QColor(255, 255, 255, 40))
            p.drawPath(hg[0])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(gold)
            p.drawPath(hg[1])
            paths += hg
        elif deco == "heart":
            h = _heart(dx, dy + 3.0, 8.5)
            p.setPen(pen)
            p.setBrush(gold)
            p.drawPath(h)
            paths.append(h)
        p.end()
        self._paths += hb.path_elements(*paths)

    # -- a paint event -------------------------------------------------------------------

    def paint(
        self,
        p: QPainter,
        dpr: float,
        *,
        hover: int | None = None,
        text: bool = True,
        twinkle: float = 0.0,
    ) -> None:
        """Backdrop, the twinkling layer (motes, the comet star, the
        decoration's sparkles), the charms, the text. ``twinkle`` is the
        animation phase, 0 at rest (as previewed)."""
        p.drawImage(QRectF(0, 0, self.size.width(), self.size.height()), self.render_backdrop(dpr))
        self._paint_twinkles(p, twinkle)
        self._paint_charms(p, hover)
        if text:
            self._text(p, hover)

    def twinkle_paths(self) -> list[tuple[QPainterPath, QColor]]:
        """The small shapes that would twinkle (built per call: 3-8 paths)."""
        pal = NIGHT if self.dark else DAY
        out: list[tuple[QPainterPath, QColor]] = []
        for x, y, s, k in self.motes:
            path = QPainterPath()
            if k == 1:
                _sparkle(path, x, y, s)
            else:
                path.addEllipse(QPointF(x, y), s * 0.6, s * 0.6)
            out.append((path, pal.gold if k == 1 else QColor(pal.gold.lighter(125))))
        # the comet's star, at the wisp's end
        tx, ty, _ = self._wisp[-1]
        star = QPainterPath()
        _sparkle(star, tx + 2.5, ty, 5.0, waist=0.3)
        out.append((star, pal.gold))
        # sparkles belonging to the decoration
        dx, dy = self.content.right() - 12.0, self.content.top() + 6.0
        deco = SHAPES[self.case.name].deco
        extra = {
            "moon": (
                (
                    self.box().left() + self.box().width() * 0.62 + 16.0,
                    self.box().top() - 22.0,
                    3.0,
                ),
            ),
            "hourglass": ((dx + 12.0, dy - 4.0, 2.6),),
            "sleepy-moon": ((dx + 13.0, dy - 9.0, 2.4), (dx + 8.0, dy + 17.0, 1.8)),
            "heart": ((dx + 11.0, dy - 3.0, 2.8), (dx - 11.0, dy + 9.0, 2.0)),
        }[deco]
        for x, y, s in extra:
            path = QPainterPath()
            _sparkle(path, x, y, s)
            out.append((path, pal.gold))
        return out

    def _paint_twinkles(self, p: QPainter, phase: float) -> None:
        pal = NIGHT if self.dark else DAY
        p.save()
        p.setPen(QPen(pal.gold_deep, 0.6))
        for i, (path, colour) in enumerate(self.twinkle_paths()):
            a = 1.0 if phase == 0.0 else 0.55 + 0.45 * math.sin(phase * 6.283 + i * 1.7)
            col = QColor(colour)
            col.setAlphaF(a * pal.star_alpha / 255.0)
            p.setBrush(col)
            p.setPen(QPen(pal.gold_deep, 0.6) if path.elementCount() > 8 else Qt.PenStyle.NoPen)
            p.drawPath(path)
        p.restore()

    def _paint_charms(self, p: QPainter, hover: int | None) -> None:
        pal = NIGHT if self.dark else DAY
        p.save()
        for i, c in enumerate(self.charms):
            r = c.rect
            hovered = hover == i
            path = QPainterPath()
            path.addRoundedRect(r, r.height() / 2, r.height() / 2)
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            if c.primary:
                t, btm, _ = pal.primary
                g.setColorAt(0, t.lighter(108) if hovered else t)
                g.setColorAt(1, btm)
                p.setPen(QPen(btm.darker(115), 1.0))
            else:
                t, btm, edge, _ = pal.secondary
                g.setColorAt(0, t)
                g.setColorAt(1, btm.lighter(104) if hovered else btm)
                p.setPen(QPen(pal.gold_deep if hovered else edge, 1.4 if hovered else 1.0))
            p.setBrush(g)
            p.drawPath(path)
            # a soft top sheen
            sheen = QPainterPath()
            sheen.addRoundedRect(r.adjusted(7, 2.0, -7, -r.height() * 0.74), 3, 3)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, (40 if c.primary else 80) if not self.dark else 22))
            p.drawPath(sheen)
            if c.primary:
                star = QPainterPath()
                _sparkle(star, r.left() + BTN_PAD + 3.0, r.center().y(), 5.0, waist=0.32)
                p.setBrush(pal.gold if not self.dark else QColor(36, 110, 88))
                p.drawPath(star)
        p.restore()

    def _text(self, p: QPainter | None, hover: int | None = None) -> list[hb.TextRun]:
        runs, _ = hb.draw_lines(p, self.lines, self.text_origin.x(), self.text_origin.y(), LEADING)
        pal = NIGHT if self.dark else DAY
        f = hb.font(BTN_FONT, BTN_PX, BTN_W)
        fm = QFontMetricsF(f)
        for c in self.charms:
            colour = pal.primary[2] if c.primary else pal.secondary[3]
            r = c.rect
            star = 14.0 if c.primary else 0.0
            adv = fm.horizontalAdvance(c.label)
            x0 = r.left() + BTN_PAD + star + (r.width() - 2 * BTN_PAD - star - adv) / 2.0
            base = r.center().y() + (fm.ascent() - fm.descent()) / 2.0
            if p is not None:
                p.setFont(f)
                p.setPen(colour)
                p.drawText(QPointF(x0, base), c.label)
            runs.append(
                hb.TextRun(fm.tightBoundingRect(c.label).translated(x0, base), colour, c.label)
            )
        return runs


# -- small drawn things -----------------------------------------------------------------


def _sparkle(path: QPainterPath, x: float, y: float, size: float, waist: float = 0.22) -> None:
    """A four-point sparkle with curved (concave) sides, like a drawn twinkle."""
    pts = [(0.0, -size), (size, 0.0), (0.0, size), (-size, 0.0)]
    path.moveTo(x + pts[0][0], y + pts[0][1])
    for i in range(4):
        nx_, ny_ = pts[(i + 1) % 4]
        cx_, cy_ = (pts[i][0] + nx_) * waist, (pts[i][1] + ny_) * waist
        path.quadTo(x + cx_, y + cy_, x + nx_, y + ny_)
    path.closeSubpath()


def _crescent(x: float, y: float, r: float, turn: float) -> QPainterPath:
    """A crescent moon: a disc minus an offset disc. ``turn`` sets the side."""
    disc = QPainterPath()
    disc.addEllipse(QPointF(x, y), r, r)
    bite = QPainterPath()
    bite.addEllipse(
        QPointF(x + r * 0.55 * math.copysign(1, turn), y - r * 0.35), r * 0.86, r * 0.86
    )
    return disc.subtracted(bite)


def _hourglass(x: float, y: float, h: float) -> list[QPainterPath]:
    w = h * 0.62
    glass = QPainterPath()
    glass.moveTo(x - w, y - h)
    glass.lineTo(x + w, y - h)
    glass.cubicTo(x + w, y - h * 0.35, x + 1.4, y - 1.6, x + 1.2, y)
    glass.cubicTo(x + 1.4, y + 1.6, x + w, y + h * 0.35, x + w, y + h)
    glass.lineTo(x - w, y + h)
    glass.cubicTo(x - w, y + h * 0.35, x - 1.4, y + 1.6, x - 1.2, y)
    glass.cubicTo(x - 1.4, y - 1.6, x - w, y - h * 0.35, x - w, y - h)
    glass.closeSubpath()
    sand = QPainterPath()
    sand.moveTo(x - w * 0.55, y - h * 0.55)
    sand.lineTo(x + w * 0.55, y - h * 0.55)
    sand.lineTo(x, y)
    sand.closeSubpath()
    sand.moveTo(x - w * 0.85, y + h - 0.8)
    sand.quadTo(x, y + h * 0.3, x + w * 0.85, y + h - 0.8)
    sand.closeSubpath()
    sand.addEllipse(QPointF(x, y + h * 0.35), 0.6, 0.6)
    return [glass, sand]


def _heart(x: float, y: float, s: float) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(x, y + s * 0.85)
    path.cubicTo(x - s * 1.3, y, x - s * 0.7, y - s * 1.0, x, y - s * 0.35)
    path.cubicTo(x + s * 0.7, y - s * 1.0, x + s * 1.3, y, x, y + s * 0.85)
    path.closeSubpath()
    return path


class AnimatedFantasy:
    name = "animated_fantasy"
    title = "Direction 4, Animated fantasy"

    def build(self, case: hb.Case, dark: bool) -> FantasyBubble:
        return FantasyBubble(case, dark)
