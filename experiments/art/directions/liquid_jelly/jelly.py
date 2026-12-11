"""Direction 2, "Liquid jelly": the bubble is made of Moyena's own jelly.

Concept: the speech bubble is a soft slab of the same translucent mint jelly
as ``jelly_mochi`` that has oozed out of her. It is joined to her by a
stretched droplet bridge (a metaball neck that thins in the middle and
swells into a bead that touches her side, hanging a little under gravity),
not a stiff triangular tail. The answers are little jelly drops hanging
from the slab's underside, each still joined to it by a gooey fillet.

How it is drawn: every shape (the slab, the bridge, the drops, the splash
droplets) is a signed distance field on the pixel grid, joined with a
smooth minimum (``sdf.smin``), so the necks between them come out as real
metaball necks. A small per-pixel "material" pass (numpy, once, into the
cached backdrop) shades the jelly the way ``skin_painter`` shades Moyena:

* thickness: thin edges are deeper, more saturated mint and more see-through
  (the desktop shows through, tinted: the refraction-like tint), the core is
  pale and dense;
* an opaque-enough inner plate (the jelly's dense heart, 94 % opaque, with a
  soft 5 px edge, following the slab's own outline) under the text, so the
  text contrast never depends on the desktop;
* a rim light along the lower edge (light passing through, like the skin's
  off-centre rim ring), a broad specular band inside the upper-left edge and
  a crisp glossy reflection plus a dot (the skin's gloss shapes);
* subsurface glow: a soft tinted light inside the lower part, warm for a
  greeting, aqua for a check-in, honey for a break, rose for an
  acknowledgement;
* a 1 px chromatic fringe inside the edges (cyan on the left, pink on the
  right), the faint dispersion of a thick glassy body;
* a few tiny suspended air bubbles (the skin's gloss texture);
* a coloured, light contact shadow (mint, 14 % at most), never grey.

The outline is jelly_mochi's outline colour at about her line weight, so the
bubble reads as the same material as the character.

The four kinds differ in shape and gesture, not only in colour:

* greeting: a small, round, bouncy blob, two droplets splashing off its top
  (a happy splash); the lead "Hi again!" big on its own line;
* check-in: a wider, calmer slab that has settled (flatter bottom), a little
  trail of rising bubbles in its corner; "Psst…" whispered smaller; three
  answer drops;
* break offer: the most relaxed, melting slab: heavier sag, a slow drip
  hanging off its lower-left edge; honey glow;
* acknowledgement: a compact drop with a heart-shaped bead floating free
  beside it; "Hehe," in berry ink.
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
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTransform,
)

from .. import _harness_b as hb
from .. import _sdf_b as sdf

FONT = "fredoka"
RGB = tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class Material:
    edge: RGB  # thin jelly at the rim
    core: RGB  # thick jelly in the middle
    alpha_edge: float
    alpha_core: float
    plate: RGB
    plate_alpha: float
    outline: RGB
    outline_alpha: float
    rim: RGB
    rim_amount: float
    spec: RGB
    spec_amount: float
    shadow: RGB
    shadow_alpha: float
    ink: QColor
    gloss_alpha: int


LIGHT = Material(
    edge=(92, 196, 160),
    core=(206, 246, 228),
    alpha_edge=0.66,
    alpha_core=0.9,
    plate=(240, 253, 247),
    plate_alpha=0.94,
    outline=(46, 124, 102),
    outline_alpha=0.9,
    rim=(236, 255, 248),
    rim_amount=0.8,
    spec=(255, 255, 255),
    spec_amount=0.55,
    shadow=(30, 120, 96),
    shadow_alpha=0.14,
    ink=QColor(20, 56, 50),
    gloss_alpha=225,
)
DARK = Material(
    edge=(40, 132, 112),
    core=(22, 70, 64),
    alpha_edge=0.7,
    alpha_core=0.92,
    plate=(16, 44, 42),
    plate_alpha=0.94,
    outline=(126, 220, 186),
    outline_alpha=0.75,
    rim=(150, 240, 206),
    rim_amount=0.9,
    spec=(220, 255, 240),
    spec_amount=0.35,
    shadow=(0, 30, 24),
    shadow_alpha=0.22,
    ink=QColor(230, 252, 242),
    gloss_alpha=150,
)


@dataclass(frozen=True, slots=True)
class Gesture:
    """What makes one kind look and behave unlike the others."""

    glow: RGB  # subsurface glow tint
    glow_amount: float
    sag: float  # how much the bottom spreads (settled jelly)
    wobble: float  # outline wobble amplitude, px (low frequency, never scallops)
    corner: float  # corner radius as a fraction of the half height
    seed: int
    lead_px: float
    lead_weight: int
    lead_light: QColor
    lead_dark: QColor
    lead_own_line: bool
    max_text: float  # the text column's widest line, px
    dome: float = 0.03  # how far the top edge rises, as a fraction of the width


GESTURES = {
    "greeting": Gesture(
        (255, 190, 160),
        0.55,
        3.0,
        1.8,
        1.0,
        3,
        20,
        600,
        QColor(22, 96, 78),
        QColor(150, 240, 200),
        True,
        150,
        0.05,
    ),
    "check-in": Gesture(
        (120, 220, 255),
        0.45,
        4.0,
        1.6,
        0.9,
        7,
        13.5,
        500,
        QColor(30, 100, 84),
        QColor(150, 230, 200),
        False,
        300,
        0.035,
    ),
    "break-offer": Gesture(
        (255, 206, 130),
        0.55,
        7.0,
        2.0,
        1.0,
        11,
        18,
        600,
        QColor(140, 78, 8),
        QColor(255, 212, 140),
        True,
        300,
        0.022,
    ),
    "acknowledgement": Gesture(
        (255, 160, 190),
        0.5,
        3.0,
        1.6,
        1.0,
        5,
        16,
        600,
        QColor(168, 44, 92),
        QColor(255, 176, 206),
        False,
        150,
        0.045,
    ),
}

BODY_PX, BODY_W = 16.0, 600  # message size, weight
DROP_PX, DROP_W = 13.0, 500
DROP_H = 31.0
DROP_PAD = 13.0
DROP_GAP = 7.0
LEADING = 21.0
PAD_X, PAD_TOP, PAD_BOTTOM = 18.0, 15.0, 15.0
SPLASH = ((-30.0, -12.0, 6.0), (-13.0, -20.0, 3.8))
HEART = (-4.0, -10.0)  # acknowledgement: the heart bead's centre from the top-right
OVERHANG = 14.0  # how far the outer answer drops may hang past the slab's sides
DRIP_ROOM = 34.0  # break offer: room on the left for the drip  # greeting: droplets off the top
MARGIN = 12.0  # room for the shadow, all round
BRIDGE = 18.0  # from the slab's right edge to the bead's tip
BEAD = 7.0  # the bead's radius
OVERLAP = 2.5  # the bead presses this far onto her side (drawn over her outline)


@dataclass(slots=True)
class Drop:
    label: str
    rect: QRectF  # bubble coordinates
    primary: bool
    tilt: float  # a few tenths of a degree of droop, so no two drops match


@dataclass(slots=True)
class JellyBubble:
    case: hb.Case
    dark: bool
    size: QSizeF = field(default_factory=QSizeF)
    anchor: QPointF = field(default_factory=QPointF)
    runs: list[hb.TextRun] = field(default_factory=list)
    cost: hb.Cost = field(default_factory=hb.Cost)
    body: QRectF = field(default_factory=QRectF)
    drops: list[Drop] = field(default_factory=list)
    lines: list[hb.TextLine] = field(default_factory=list)
    text_origin: QPointF = field(default_factory=QPointF)
    text_w: float = 0.0
    _cache: dict[float, QImage] = field(default_factory=dict)
    _root_y: float = 0.0
    _gloss_elements: int = 0

    # -- layout -------------------------------------------------------------------

    def __post_init__(self) -> None:
        g = GESTURES[self.case.name]
        m = DARK if self.dark else LIGHT
        body_font = hb.font(FONT, BODY_PX, BODY_W, 0.1)
        lead_font = hb.font(FONT, g.lead_px, g.lead_weight, 0.2)
        lead_c = g.lead_dark if self.dark else g.lead_light
        text = self.case.text
        lead = self.case.lead
        if g.lead_own_line and lead:
            lead_lines = hb.balanced_wrap(lead, lead, body_font, lead_font, 400, m.ink, lead_c)
            rest = text[len(lead) :].strip()
            rest_lines = hb.balanced_wrap(rest, "", body_font, lead_font, g.max_text, m.ink, lead_c)
            self.lines = lead_lines + rest_lines
        else:
            self.lines = hb.balanced_wrap(
                text, lead, body_font, lead_font, g.max_text, m.ink, lead_c
            )
        self.text_w = max(line.width for line in self.lines)
        _, text_h = hb.draw_lines(None, self.lines, 0, 0, LEADING)

        # answer drops, laid out in a row
        fm = QFontMetricsF(hb.font(FONT, DROP_PX, DROP_W))
        widths = [fm.horizontalAdvance(r) + 2 * DROP_PAD for r in self.case.replies]
        row_w = sum(widths) + DROP_GAP * max(0, len(widths) - 1)
        # the slab need not be as wide as the drops: the outer ones may hang
        # off its rounded corners, like drips running off the edge
        bw = max(self.text_w + 2 * PAD_X, row_w - 2 * OVERHANG)
        bh = PAD_TOP + text_h + PAD_BOTTOM + (6.0 if widths else 0.0)
        top = MARGIN + (14.0 if self.case.name in ("greeting", "acknowledgement") else 0.0)
        left = MARGIN + (OVERHANG if widths else 0.0)

        self.body = QRectF(left, top, bw, bh)
        self.text_origin = QPointF(left + PAD_X, top + PAD_TOP)
        if self.case.name == "greeting":  # centred, a round blob
            self.text_origin = QPointF(left + (bw - self.text_w) / 2.0, top + PAD_TOP)

        rng = random.Random(g.seed)
        x = left + (bw - row_w) / 2.0
        if self.case.name == "break-offer":  # the drip has the left corner
            bw = max(self.text_w + 2 * PAD_X, DRIP_ROOM + row_w - OVERHANG * 0.6)
            self.body = QRectF(left - OVERHANG, top, bw, bh)
            self.text_origin = QPointF(self.body.left() + PAD_X, top + PAD_TOP)
            x = self.body.left() + DRIP_ROOM
        hang = (0.0, 2.5, 1.0)
        for i, (label, w) in enumerate(zip(self.case.replies, widths, strict=True)):
            y = self.body.bottom() - 11.0 + hang[i % 3]
            self.drops.append(Drop(label, QRectF(x, y, w, DROP_H), i == 0, rng.uniform(-1, 1)))
            x += w + DROP_GAP

        bottom = max([self.body.bottom()] + [d.rect.bottom() for d in self.drops])
        if self.case.name == "break-offer":
            bottom = max(bottom, self.body.bottom() + 22)
        # the bridge: from low on the right side, hanging a little
        root_y = self.body.bottom() - max(18.0, bh * 0.32)
        bead_y = root_y + 6.0
        tip_x = self.body.right() + BRIDGE
        # the anchor is where her side is: the bead reaches OVERLAP past it
        self.anchor = QPointF(tip_x - OVERLAP, bead_y)
        self.size = QSizeF(math.ceil(tip_x + 1.0), math.ceil(bottom + MARGIN + 2.0))
        self._root_y = root_y
        self._gloss_elements = 0
        self.runs = self._text(None)

    # -- the field -------------------------------------------------------------------

    def silhouette(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """The bubble without its bridge (for proportion checks)."""
        return self._fields(x, y, bridge=False)[0]

    def _fields(
        self, x: np.ndarray, y: np.ndarray, *, bridge: bool = True
    ) -> tuple[np.ndarray, np.ndarray, list[np.ndarray]]:
        """(union, slab only, drops) fields at the sample points."""
        g = GESTURES[self.case.name]
        b = self.body
        cx, cy = b.center().x(), b.center().y()
        hw, hh = b.width() / 2.0, b.height() / 2.0
        # settled jelly: the lower half spreads a little sideways
        # a pillow, not a box: the top domes up and the belly sags a little
        peak = cx - 0.25 * hw  # highest a little away from her: it leans back
        u = np.clip(
            np.where(x < peak, (x - peak) / (peak - b.left()), (x - peak) / (b.right() - peak)),
            -1.0,
            1.0,
        )
        arch = (1.0 - u * u) * g.dome * b.width()
        y = np.where(y < cy, y + arch, y - 0.45 * arch)
        down = np.clip((y - cy) / hh, 0.0, 1.0)
        rel = x - cx
        xs = cx + np.sign(rel) * np.maximum(np.abs(rel) - g.sag * down * down, 0.0)
        # the top bulges up a touch in the middle, like a meniscus
        big = min(hh * g.corner, 30.0)
        r = np.where(
            x < cx, np.where(y < cy, big, big * 0.8), np.where(y < cy, big * 0.7, big * 0.55)
        )
        slab = sdf.round_box(xs, y, cx, cy, hw, hh, r)
        # low-frequency wobble along the outline: three incommensurate waves
        rng = random.Random(g.seed)
        th = np.arctan2((y - cy) / hh, (x - cx) / hw)
        wob = (
            0.55 * np.sin(2 * th + rng.uniform(0, 6.3))
            + 0.35 * np.sin(3 * th + rng.uniform(0, 6.3))
            + 0.22 * np.sin(5 * th + rng.uniform(0, 6.3))
        )
        slab = slab - g.wobble * wob
        union = slab

        # the bridge: a thin neck from inside the slab to a bead at the tip
        rx = b.right()
        ry = self._root_y
        bead_x, bead_y = self.anchor.x() + OVERLAP - BEAD * 0.9, self.anchor.y()
        neck = sdf.capsule(x, y, rx - 6.0, ry, bead_x - 2.0, bead_y, 6.0, 3.0)
        bead = sdf.ellipse(x, y, bead_x, bead_y, BEAD * 0.9, BEAD * 1.15)
        if bridge:
            union = sdf.smin(union, neck, 8.0)
            union = sdf.smin(union, bead, 5.0)

        drops = []
        for d in self.drops:
            dr = d.rect
            drop = sdf.round_box(
                x,
                y,
                dr.center().x(),
                dr.center().y(),
                dr.width() / 2,
                dr.height() / 2,
                dr.height() / 2,
            )
            drops.append(drop)
            union = sdf.smin(union, drop, 7.0)

        name = self.case.name
        if name == "greeting":  # two droplets splashing off the top right
            for dx, dy, rr in SPLASH:
                union = np.minimum(union, sdf.circle(x, y, b.right() + dx, b.top() + dy, rr))
        elif name == "break-offer":  # a slow drip from the lower left
            dx = b.left() + DRIP_ROOM * 0.5
            drip = sdf.capsule(x, y, dx, b.bottom() - 4, dx + 1.5, b.bottom() + 12.0, 2.6, 4.4)
            union = sdf.smin(union, drip, 6.0)
        elif name == "acknowledgement":  # a heart bead floating free
            hx, hy = HEART
            union = np.minimum(union, sdf.heart(x, y, b.right() + hx, b.top() + hy, 15.0))
        return union, slab, drops

    # -- rendering -------------------------------------------------------------------

    def render_backdrop(self, dpr: float) -> QImage:
        cached = self._cache.get(dpr)
        if cached is not None:
            return cached
        g = GESTURES[self.case.name]
        m = DARK if self.dark else LIGHT
        w_px, h_px = round(self.size.width() * dpr), round(self.size.height() * dpr)
        grid = sdf.Grid(w_px, h_px, dpr)
        d_l, slab_l, drops_l = self._fields(grid.x, grid.y)
        # the shadow is the same shape 3 px lower: shift the field, do not redo it
        sh_l = np.vstack([np.repeat(d_l[:1], 3, axis=0), d_l[:-3]])
        d = grid.up(d_l).ravel()
        nx, ny = (a.ravel() for a in grid.normals(d_l))
        x, y = grid.dx.ravel(), grid.dy.ravel()
        cov = np.clip(0.5 - d * dpr, 0.0, 1.0)
        depth = np.maximum(-d, 0.0)
        edge = np.flatnonzero((cov > 0.0) & (depth < 9.0))  # where the light plays
        c = sdf.Canvas(h_px, w_px)

        # 1. a coloured, light contact shadow, only around the jelly
        sh = grid.up(sh_l).ravel()
        ring = np.flatnonzero((sh < 14.0) & (cov < 1.0))
        c.over(
            m.shadow,
            m.shadow_alpha * np.exp(-np.maximum(sh[ring], 0.0) / 3.5) * (1.0 - cov[ring]),
            ring,
        )
        # 2. the jelly: deep and see-through at the rim, pale and dense inside
        # (most of the image is jelly, so these layers run on all of it)
        dp, cv = depth, cov
        t = sdf.smoothstep(0.0, 16.0, dp)[:, None]
        col = np.asarray(m.edge, np.float32) * (1 - t) + np.asarray(m.core, np.float32) * t
        c.over(col, (m.alpha_edge + (m.alpha_core - m.alpha_edge) * t[:, 0]) * cv)
        # 3. subsurface glow, low inside the slab (under the plate)
        b = self.body
        gx, gy = b.center().x() + b.width() * 0.12, b.bottom() - 4.0
        rad = max(b.width(), b.height()) * 0.55
        glow = np.exp(-(((x - gx) / rad) ** 2 + ((y - gy) / (rad * 0.6)) ** 2) * 2.2)
        c.add_light(g.glow, g.glow_amount * glow * sdf.smoothstep(0.0, 2.0, dp) * cv)
        # 4. the dense heart: an opaque-enough plate under the text
        slab = grid.up(slab_l).ravel()
        plate = sdf.smoothstep(6.5, 12.0, -slab) * cv
        c.over(m.plate, m.plate_alpha * plate)
        # 5. light on the edge band only
        de, ce, ex, ey = depth[edge], cov[edge], nx[edge], ny[edge]
        facing = np.clip(ex * -0.5 + ey * -0.86, 0.0, 1.0)
        c.add_light(
            m.spec, m.spec_amount * facing**5 * np.exp(-(((de - 4.0) / 2.0) ** 2)) * ce, edge
        )
        rim = np.clip(ey, 0.0, 1.0) ** 2 * np.exp(-(((de - 1.9) / 1.3) ** 2))
        c.add_light(m.rim, m.rim_amount * rim * ce, edge)
        # 6. chromatic fringe: cyan inside the left edges, pink inside the right
        fringe = np.exp(-(((de - 2.4) / 0.8) ** 2)) * 0.28 * ce
        c.add_light((120, 230, 255), np.clip(-ex, 0, 1) * fringe, edge)
        c.add_light((255, 170, 214), np.clip(ex, 0, 1) * fringe, edge)
        # 7. the outline: Moyena's own outline colour and weight
        c.over(m.outline, m.outline_alpha * np.clip((1.35 - de) * dpr + 0.5, 0.0, 1.0) * ce, edge)

        # 8. the answer drops: their own jelly, on top, each in its own box
        for drop, dd_l in zip(self.drops, drops_l, strict=True):
            self._shade_drop(c, drop, grid, dd_l, dpr)

        data = c.bgra()
        img = QImage(
            data.data, w_px, h_px, w_px * 4, QImage.Format.Format_ARGB32_Premultiplied
        ).copy()
        img.setDevicePixelRatio(dpr)
        self._paint_gloss(img)
        self.cost.paths = self._gloss_elements
        self.cost.cached_images = 1
        self.cost.notes = [f"field samples {grid.lw * grid.lh} (logical), shaded px {w_px * h_px}"]
        self._cache[dpr] = img
        return img

    def _shade_drop(
        self, c: sdf.Canvas, drop: Drop, grid: sdf.Grid, dd_l: np.ndarray, dpr: float
    ) -> None:
        r = drop.rect.adjusted(-1.5, -1.5, 1.5, 1.5)
        x0, x1 = max(0, math.floor(r.left() * dpr)), min(c.w, math.ceil(r.right() * dpr))
        y0, y1 = max(0, math.floor(r.top() * dpr)), min(c.h, math.ceil(r.bottom() * dpr))
        box = (x0, y0, x1, y1)
        idx = (np.arange(y0, y1)[:, None] * c.w + np.arange(x0, x1)[None, :]).ravel()
        dd = grid.up(dd_l, box).ravel()
        cov = np.clip(0.5 - dd * dpr, 0.0, 1.0)
        keep = cov > 0.0
        idx, dd, cov = idx[keep], dd[keep], cov[keep]
        depth = np.maximum(-dd, 0.0)
        y = grid.dy.ravel()[idx]
        v = np.clip((y - drop.rect.top()) / drop.rect.height(), 0.0, 1.0)[:, None]
        if drop.primary:
            top = (36, 122, 98) if not self.dark else (120, 214, 178)
            bot = (18, 88, 70) if not self.dark else (86, 186, 150)
            edge = (20, 86, 70) if not self.dark else (60, 150, 120)
        else:
            top = (246, 255, 250) if not self.dark else (36, 86, 78)
            bot = (214, 244, 230) if not self.dark else (26, 66, 60)
            edge = (120, 196, 168) if not self.dark else (90, 170, 146)
        col = np.asarray(top, np.float32) * (1 - v) + np.asarray(bot, np.float32) * v
        c.over(col, 0.97 * cov, idx)
        _, ny = grid.normals(dd_l, box)
        ny = ny.ravel()[keep]
        rim = np.clip(ny, 0.0, 1.0) ** 2 * np.exp(-(((depth - 1.6) / 1.1) ** 2))
        c.add_light((240, 255, 248), 0.7 * rim * cov, idx)
        c.over(edge, 0.85 * np.clip((1.15 - depth) * dpr + 0.5, 0.0, 1.0) * cov, idx)

    def _paint_gloss(self, img: QImage) -> None:  # noqa: PLR0915
        """Crisp reflections (the skin's gloss shapes), splash beads' shine,
        suspended air bubbles and the kind's small marks, into the backdrop."""
        m = DARK if self.dark else LIGHT
        g = GESTURES[self.case.name]
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        b = self.body
        white = QColor(255, 255, 255, m.gloss_alpha)
        paths: list[QPainterPath] = []
        # a curved window reflection along the top-left
        refl = QPainterPath()
        w = min(64.0, b.width() * 0.3)
        x0, y0 = b.left() + 11.0, b.top() + 5.5
        refl.moveTo(x0, y0 + 6.0)
        refl.cubicTo(x0 + w * 0.2, y0 + 0.5, x0 + w * 0.7, y0 - 0.6, x0 + w, y0 + 0.6)
        refl.cubicTo(x0 + w * 0.7, y0 + 2.4, x0 + w * 0.25, y0 + 3.4, x0 + 1.5, y0 + 8.0)
        refl.closeSubpath()
        p.setBrush(white)
        p.drawPath(refl)
        dot = QPainterPath()
        dot.addEllipse(QPointF(x0 + w + 6.0, y0 + 0.6), 1.7, 1.7)
        p.drawPath(dot)
        paths += [refl, dot]
        # the bead's shine
        bead = QPainterPath()
        bead.addEllipse(
            QPointF(self.anchor.x() + OVERLAP - BEAD - 1.8, self.anchor.y() - 3.2), 2.0, 1.4
        )
        p.drawPath(bead)
        paths.append(bead)
        # drop gloss: a small tilted sliver at each drop's top-left
        for d in self.drops:
            r = d.rect
            s = QPainterPath()
            s.addEllipse(QPointF(0, 0), 5.5, 1.8)
            s = QTransform().translate(r.left() + 10.0, r.top() + 5.6).rotate(-12 + d.tilt).map(s)
            p.setBrush(QColor(255, 255, 255, 200 if not d.primary else 150))
            p.drawPath(s)
            paths.append(s)
        # suspended air bubbles in the thin jelly along the edges
        rng = random.Random(g.seed * 31)
        bubble_pen = QPen(QColor(255, 255, 255, 150 if not self.dark else 110), 0.8)
        spots = [
            (b.right() - 7.0, b.top() + b.height() * 0.38, 1.6),
            (b.left() + 6.5, b.bottom() - 10.0, 1.2),
            (b.left() + b.width() * 0.55, b.bottom() - 4.2, 1.0),
        ]
        if self.case.name == "check-in":  # a rising trail, like a slow timer
            for k in range(4):
                # in the thin jelly along the upper-right rim, clear of the text
                spots.append((b.right() - 5.0 - k * 0.6, b.top() + 26.0 - k * 5.2, 1.9 - k * 0.3))
        for sx, sy, r0 in spots:
            sr = r0 * rng.uniform(0.85, 1.15)
            ring = QPainterPath()
            ring.addEllipse(QPointF(sx, sy), sr, sr)
            p.setPen(bubble_pen)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawPath(ring)
            paths.append(ring)
        p.setPen(Qt.PenStyle.NoPen)
        # splash beads (greeting) and the heart (acknowledgement) get a shine
        if self.case.name == "greeting":
            for dx, dy, rr in SPLASH:
                s = QPainterPath()
                s.addEllipse(
                    QPointF(b.right() + dx - rr * 0.35, b.top() + dy - rr * 0.35),
                    rr * 0.35,
                    rr * 0.3,
                )
                p.setBrush(white)
                p.drawPath(s)
                paths.append(s)
        if self.case.name == "acknowledgement":
            s = QPainterPath()
            s.addEllipse(QPointF(b.right() + HEART[0] - 4.0, b.top() + HEART[1] - 4.0), 2.0, 1.3)
            p.setBrush(white)
            p.drawPath(s)
            paths.append(s)
        p.end()
        self._gloss_elements = hb.path_elements(*paths)

    # -- a paint event -------------------------------------------------------------------

    def paint(
        self, p: QPainter, dpr: float, *, hover: int | None = None, text: bool = True
    ) -> None:
        p.drawImage(QRectF(0, 0, self.size.width(), self.size.height()), self.render_backdrop(dpr))
        if hover is not None and 0 <= hover < len(self.drops):
            self._paint_hover(p, self.drops[hover])
        if text:
            self._text(p, hover)

    def _text(self, p: QPainter | None, hover: int | None = None) -> list[hb.TextRun]:
        """Draw (or, with ``p`` None, only lay out) the message and labels."""
        m = DARK if self.dark else LIGHT
        runs, _ = hb.draw_lines(
            p,
            self.lines,
            self.text_origin.x(),
            self.text_origin.y(),
            LEADING,
            "center" if self.case.name == "greeting" else "left",
            self.text_w,
        )
        f = hb.font(FONT, DROP_PX, DROP_W)
        fm = QFontMetricsF(f)
        for i, d in enumerate(self.drops):
            if d.primary:
                colour = QColor(255, 255, 255) if not self.dark else QColor(8, 38, 32)
            else:
                colour = m.ink
            if hover == i and not d.primary:
                colour = QColor(14, 70, 58) if not self.dark else QColor(255, 255, 255)
            r = d.rect
            base = r.center().y() + (fm.ascent() - fm.descent()) / 2.0 - 0.5
            adv = fm.horizontalAdvance(d.label)
            x0 = r.center().x() - adv / 2.0
            if p is not None:
                p.setFont(f)
                p.setPen(colour)
                p.drawText(QPointF(x0, base), d.label)
            tight = fm.tightBoundingRect(d.label).translated(x0, base)
            runs.append(hb.TextRun(tight, colour, d.label))
        return runs

    def _paint_hover(self, p: QPainter, d: Drop) -> None:
        """The drop under the pointer swells with light (a few fills)."""
        r = d.rect.adjusted(-1.0, -1.0, 1.0, 1.5)
        path = QPainterPath()
        path.addRoundedRect(r, r.height() / 2, r.height() / 2)
        glow = QRadialGradient(QPointF(r.center().x(), r.top() + 4), r.width() * 0.6)
        glow.setColorAt(0.0, QColor(255, 255, 255, 120 if not self.dark else 60))
        glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(QColor(46, 124, 102) if not self.dark else QColor(150, 240, 206), 1.6))
        p.setBrush(glow)
        p.drawPath(path)


class LiquidJelly:
    name = "liquid_jelly"
    title = "Direction 2, Liquid jelly"

    def build(self, case: hb.Case, dark: bool) -> JellyBubble:
        return JellyBubble(case, dark)
