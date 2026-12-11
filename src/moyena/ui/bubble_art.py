"""The speech bubble's art ("Liquid jelly"): Moyena's own jelly, speaking.

The bubble is a slab of the same translucent mint jelly as Moyena, as if it
had oozed out of her. A droplet bridge joins it to her (a metaball neck
that thins and swells into a bead resting against her side); the answers
are jelly drops hanging from the slab's underside, each still joined to it
by a gooey fillet. Every shape is a signed distance field
(``moyena.ui.jelly_field``) melted together with a smooth minimum, then lit
once into the bubble's cached backdrop the way her skin is lit: deep,
see-through mint at the thin rim, a pale dense core, an opaque-enough plate
under the text (94 %), a rim light along the lower edge, a specular band
inside the upper left, a faint chromatic fringe, Moyena's own outline
colour and line weight, a light mint contact shadow (14 % at most) and no
glow.

Each kind of bubble (``BubbleTone``) has its own gesture, not only a tint:

* greeting: a small, round, bouncy blob with two droplets splashing off it;
  its lead-in ("Hi again!") big on a line of its own; peach light inside;
* check-in: a low, settled slab with one swelling mass away from Moyena and
  a calm underside, a little trail of rising air bubbles; a whispered
  lead-in ("Psst…"); aqua light;
* break offer: the most relaxed, melting slab, a slow drip off its far
  lower corner; honey light and lead-in;
* acknowledgement: a compact drop with a heart-shaped bead floating free
  beside it; a berry lead-in ("Hehe,"); rose light.

Shapes are laid out for Moyena on the bubble's right (``Plan``); with her
on the left the slab's lean, its gesture and the answers' overhang are
mirrored (``Plan.oriented``), never the text or the answers' order. Nothing
here is random: the same text, kind and side always give the same jelly.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from enum import Enum

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)

from moyena.ui import jelly_field as jf
from moyena.ui.jelly_field import Arr, Material

RGB = tuple[float, float, float]


class BubbleTone(Enum):
    """What the bubble is saying; picks its gesture and its accents."""

    GREETING = "greeting"
    CHECK_IN = "check_in"
    BREAK = "break"
    ACK = "ack"


# -- the material, light and dark --------------------------------------------------------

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
)
# Night jelly: a luminous teal glass with a light mint edge, not a dark hole
# in a light desktop; its shadow is mint and faint, never black.
DARK = Material(
    edge=(112, 208, 176),
    core=(62, 140, 124),
    alpha_edge=0.78,
    alpha_core=0.92,
    plate=(34, 82, 78),
    plate_alpha=0.94,
    outline=(34, 110, 92),
    outline_alpha=0.9,
    rim=(196, 252, 230),
    rim_amount=0.9,
    spec=(236, 255, 248),
    spec_amount=0.5,
    shadow=(24, 104, 84),
    shadow_alpha=0.12,
)


@dataclass(frozen=True, slots=True)
class Palette:
    """The colours drawn per paint (text and answer drops)."""

    ink: QColor
    lead: QColor  # the lead-in, per kind
    primary_top: QColor
    primary_bottom: QColor
    primary_edge: QColor
    primary_ink: QColor
    primary_press: QColor  # Reduce Motion: a pressed drop only changes colour
    drop_top: QColor
    drop_bottom: QColor
    drop_edge: QColor
    drop_ink: QColor
    drop_hover_ink: QColor
    drop_press: QColor
    hover_edge: QColor
    hover_light: QColor
    glow: QColor  # the chosen drop's halo
    gloss: QColor  # the window reflection and the beads' shine
    rim: QColor  # the drops' rim light


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


_LEADS_LIGHT = {
    BubbleTone.GREETING: _c(22, 96, 78),
    BubbleTone.CHECK_IN: _c(30, 100, 84),
    BubbleTone.BREAK: _c(140, 78, 8),
    BubbleTone.ACK: _c(168, 44, 92),
}
_LEADS_DARK = {
    BubbleTone.GREETING: _c(170, 246, 214),
    BubbleTone.CHECK_IN: _c(168, 240, 212),
    BubbleTone.BREAK: _c(255, 222, 160),
    BubbleTone.ACK: _c(255, 204, 224),
}


def palette_for(tone: BubbleTone, dark: bool) -> Palette:
    if not dark:
        return Palette(
            ink=_c(20, 56, 50),
            lead=_LEADS_LIGHT[tone],
            primary_top=_c(36, 122, 98),
            primary_bottom=_c(18, 88, 70),
            primary_edge=_c(20, 86, 70),
            primary_ink=_c(255, 255, 255),
            primary_press=_c(14, 70, 56),
            drop_top=_c(246, 255, 250),
            drop_bottom=_c(214, 244, 230),
            drop_edge=_c(120, 196, 168),
            drop_ink=_c(20, 56, 50),
            drop_hover_ink=_c(14, 70, 58),
            drop_press=_c(190, 232, 214),
            hover_edge=_c(46, 124, 102),
            hover_light=_c(255, 255, 255, 120),
            glow=_c(120, 230, 190),
            gloss=_c(255, 255, 255, 225),
            rim=_c(240, 255, 248, 180),
        )
    return Palette(
        ink=_c(232, 252, 243),
        lead=_LEADS_DARK[tone],
        primary_top=_c(132, 222, 188),
        primary_bottom=_c(96, 194, 158),
        primary_edge=_c(70, 160, 130),
        primary_ink=_c(8, 38, 32),
        primary_press=_c(160, 236, 206),
        drop_top=_c(50, 108, 100),
        drop_bottom=_c(36, 86, 80),
        drop_edge=_c(120, 206, 176),
        drop_ink=_c(232, 252, 243),
        drop_hover_ink=_c(255, 255, 255),
        drop_press=_c(56, 118, 108),
        hover_edge=_c(170, 246, 216),
        hover_light=_c(255, 255, 255, 60),
        glow=_c(150, 246, 210),
        gloss=_c(255, 255, 255, 160),
        rim=_c(190, 250, 226, 150),
    )


# -- gestures --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Gesture:
    """What makes one kind look unlike the others."""

    glow: RGB  # its subsurface light
    glow_amount: float
    sag: float  # how much the lower half spreads sideways (settled jelly), px
    belly: float  # how far the underside sinks in the middle, px
    wobble: float  # low-frequency outline wobble, px (never scallops)
    dome: float  # how far the top rises, as a fraction of the width
    hero: float  # the one swelling mass on the top, away from Moyena: its rise, px
    hero_at: float  # its middle, as a fraction of the width from the far side
    hero_width: float  # its spread, as a fraction of the width
    seed: int  # the wobble's fixed phases
    lead_px: float
    lead_weight: int
    lead_own_line: bool
    centred: bool  # the text centred (round blobs)
    text_max: float  # widest line with answers
    text_alone: float  # preferred line width without answers
    min_size: tuple[float, float]  # the slab's smallest width and height


GESTURES = {
    BubbleTone.GREETING: Gesture(
        glow=(255, 190, 160),
        glow_amount=0.55,
        sag=3.0,
        belly=1.5,
        wobble=1.6,
        dome=0.05,
        hero=3.0,
        hero_at=0.35,
        hero_width=0.28,
        seed=3,
        lead_px=20.0,
        lead_weight=600,
        lead_own_line=True,
        centred=True,
        text_max=300.0,
        text_alone=150.0,
        min_size=(118.0, 64.0),
    ),
    BubbleTone.CHECK_IN: Gesture(
        glow=(120, 220, 255),
        glow_amount=0.45,
        sag=4.0,
        belly=1.2,
        wobble=1.1,
        dome=0.03,
        hero=5.0,
        hero_at=0.2,
        hero_width=0.24,
        seed=7,
        lead_px=13.5,
        lead_weight=500,
        lead_own_line=False,
        centred=False,
        text_max=300.0,
        text_alone=170.0,
        min_size=(118.0, 58.0),
    ),
    BubbleTone.BREAK: Gesture(
        glow=(255, 206, 130),
        glow_amount=0.55,
        sag=7.0,
        belly=2.5,
        wobble=1.6,
        dome=0.024,
        hero=5.0,
        hero_at=0.42,
        hero_width=0.3,
        seed=11,
        lead_px=18.0,
        lead_weight=600,
        lead_own_line=True,
        centred=False,
        text_max=300.0,
        text_alone=170.0,
        min_size=(118.0, 58.0),
    ),
    BubbleTone.ACK: Gesture(
        glow=(255, 160, 190),
        glow_amount=0.5,
        sag=3.0,
        belly=1.5,
        wobble=1.4,
        dome=0.04,
        hero=2.5,
        hero_at=0.3,
        hero_width=0.3,
        seed=5,
        lead_px=16.0,
        lead_weight=600,
        lead_own_line=False,
        centred=False,
        text_max=300.0,
        text_alone=160.0,
        min_size=(110.0, 56.0),
    ),
}

# -- layout (logical px at 1x) ---------------------------------------------------------

PAD_X, PAD_TOP, PAD_BOTTOM = 18.0, 15.0, 15.0
DROP_ROOM = 6.0  # more slab under the text when answers hang below it
DROP_H = 30.0
DROP_PAD = 14.0  # inside a drop, left and right
DROP_GAP = 8.0
DROP_SINK = 11.0  # a drop's top is this far up inside the slab
HANG = (0.0, 2.5, 1.0)  # each drop hangs a little lower or higher
FAR_OVER = 14.0  # the outer drop may run off the far corner this far
NEAR_OVER = 2.0  # ... and off the corner nearest Moyena only this far
DRIP_ROOM = 34.0  # break offer: the far corner's room for the drip
MARGIN = 10.0  # around everything, for the contact shadow
SPLASH = ((-30.0, -12.0, 6.0), (-13.0, -20.0, 3.8))  # greeting: (dx, dy, r) from top-right
HEART = (-6.0, -9.0, 15.0)  # acknowledgement: the heart bead from the top-right, its size
DRIP = (2.6, 4.4, 12.0)  # break offer: radii at its root and tip, its length
TOP_ROOM = {BubbleTone.GREETING: 26.0, BubbleTone.ACK: 19.0}
BOTTOM_ROOM = {BubbleTone.BREAK: DRIP[2] + DRIP[1] + 1.0}

Box = tuple[float, float, float, float]  # x, y, width, height


@dataclass(frozen=True, slots=True)
class Plan:
    """A bubble's shapes in its art box (the window without the bridge's
    and the motion's room). ``toward`` is where Moyena is: +1 to the right
    (the layout as planned), -1 to the left (``oriented``)."""

    tone: BubbleTone
    size: tuple[int, int]  # the art box, whole logical px
    slab: Box
    drops: tuple[Box, ...]
    text: Box  # the text block
    toward: int = 1

    def oriented(self, toward: int) -> Plan:
        """Mirrored for Moyena on the other side: the slab's lean, its
        gesture and the answers' overhang, never the text or the answers'
        order."""
        if toward == self.toward:
            return self
        w = self.size[0]
        x, y, sw, sh = self.slab
        slab = (w - x - sw, y, sw, sh)
        drops = self.drops
        if drops:
            left = drops[0][0]
            right = drops[-1][0] + drops[-1][2]
            shift = (w - right) - left
            drops = tuple((dx + shift, dy, dw, dh) for dx, dy, dw, dh in drops)
        tx, ty, tw, th = self.text
        text = (slab[0] + (tx - x), ty, tw, th)
        return replace(self, slab=slab, drops=drops, text=text, toward=toward)


def plan(tone: BubbleTone, text_size: tuple[float, float], drop_widths: tuple[float, ...]) -> Plan:
    """Lay out a bubble (Moyena to its right): the slab around the text, the
    answer drops in a row hanging from its underside (the outer one may run
    off the far corner), the kind's gesture, and room for the shadow."""
    g = GESTURES[tone]
    text_w, text_h = text_size
    n = len(drop_widths)
    row_w = sum(drop_widths) + DROP_GAP * max(0, n - 1)
    drip = tone is BubbleTone.BREAK and n > 0
    lo = DRIP_ROOM if drip else -FAR_OVER  # the row's far end, from the slab's far edge
    sw = max(text_w + 2 * PAD_X, g.min_size[0], row_w + lo - NEAR_OVER if n else 0.0)
    sh = max(PAD_TOP + text_h + PAD_BOTTOM + (DROP_ROOM if n else 0.0), g.min_size[1])
    # In slab coordinates (its top-left is 0, 0): everything's extent.
    rise = g.dome * sw + g.hero + g.wobble
    top = -max(rise, TOP_ROOM.get(tone, 0.0))
    left = -(g.sag + g.wobble)
    right = sw + g.sag + g.wobble
    bottom = sh + g.belly + g.wobble + (BOTTOM_ROOM.get(tone, 0.0) if drip else 0.0)
    drops: list[Box] = []
    if n:
        span = (lo, sw + NEAR_OVER)
        x = span[0] + (span[1] - span[0] - row_w) / 2.0
        for i, w in enumerate(drop_widths):
            drops.append((x, sh - DROP_SINK + HANG[i % len(HANG)], w, DROP_H))
            x += w + DROP_GAP
        left = min(left, drops[0][0])
        right = max(right, drops[-1][0] + drops[-1][2])
        bottom = max(bottom, *(d[1] + d[3] for d in drops))
    ox, oy = MARGIN - left, MARGIN - top
    width = math.ceil(right - left + 2 * MARGIN)
    height = math.ceil(bottom - top + 2 * MARGIN + jf.SHADOW_DROP)
    tx = (sw - text_w) / 2.0 if g.centred else PAD_X
    return Plan(
        tone,
        (width, height),
        (ox, oy, sw, sh),
        tuple((x + ox, y + oy, w, h) for x, y, w, h in drops),
        (ox + tx, oy + PAD_TOP, text_w, text_h),
    )


# -- the jelly's fields --------------------------------------------------------------------


def _wobble_phases(seed: int) -> tuple[float, float, float]:
    rng = random.Random(seed)
    return rng.uniform(0, 6.3), rng.uniform(0, 6.3), rng.uniform(0, 6.3)


def top_lift(p: Plan, x: Arr) -> Arr:
    """How far the slab's top edge rises above the slab's box at ``x`` (the
    dome, and the one swelling mass away from Moyena), in the plan's own
    coordinates (already mirrored for ``toward``)."""
    g = GESTURES[p.tone]
    sx, _, sw, _ = p.slab
    xc = x if p.toward > 0 else 2 * sx + sw - x  # the planned side
    hw = sw / 2.0
    peak = sx + hw - 0.25 * hw  # the dome is highest a little away from her
    u = np.clip(
        np.where(xc < peak, (xc - peak) / (peak - sx), (xc - peak) / (sx + sw - peak)), -1.0, 1.0
    )
    arch = (1.0 - u * u) * g.dome * sw
    hx = sx + g.hero_at * sw
    hero = g.hero * np.exp(-(((xc - hx) / (g.hero_width * sw)) ** 2))
    return np.asarray(arch + hero, dtype=np.float32)


def slab_field(p: Plan, x: Arr, y: Arr) -> Arr:
    """The slab alone: a soft pillow, not a box. Its top domes and swells
    away from Moyena, its underside sinks a little and spreads sideways
    (settled jelly), each corner has its own roundness (the far upper
    one fully round, the others each a little tighter, so no two ends
    match and it never reads as a capsule), and its outline
    wobbles slowly (three long waves)."""
    g = GESTURES[p.tone]
    sx, sy, sw, sh = p.slab
    cx, cy, hw, hh = sx + sw / 2.0, sy + sh / 2.0, sw / 2.0, sh / 2.0
    xc = x if p.toward > 0 else 2 * cx - x
    lift = top_lift(p, x)
    u = np.clip((xc - cx) / hw, -1.0, 1.0)
    upper = jf.smoothstep(0.0, 1.0, (cy - y) / (0.6 * hh))
    lower = jf.smoothstep(0.0, 1.0, (y - cy) / (0.6 * hh))
    yy = y + lift * upper - g.belly * (1.0 - u * u) * lower
    down = np.clip((yy - cy) / hh, 0.0, 1.0)
    rel = xc - cx
    xs = cx + np.sign(rel) * np.maximum(np.abs(rel) - g.sag * down * down, 0.0)
    big = min(hh, 30.0)
    r = np.where(
        xc < cx, np.where(yy < cy, big, big * 0.64), np.where(yy < cy, big * 0.8, big * 0.52)
    ).astype(np.float32)
    field = jf.round_box(xs, yy, (cx, cy, hw, hh), r)
    a, b, c = _wobble_phases(g.seed)
    th = np.arctan2((yy - cy) / hh, (xs - cx) / hw)
    wob = 0.55 * np.sin(2 * th + a) + 0.35 * np.sin(3 * th + b) + 0.22 * np.sin(5 * th + c)
    return np.asarray(field - g.wobble * wob, dtype=np.float32)


def drop_field(box: Box, x: Arr, y: Arr) -> Arr:
    bx, by, bw, bh = box
    return jf.round_box(x, y, (bx + bw / 2.0, by + bh / 2.0, bw / 2.0, bh / 2.0), bh / 2.0)


def _gesture_points(p: Plan) -> dict[str, tuple[float, float, float]]:
    """The gesture's shapes: (x, y, size) in the plan's coordinates."""
    sx, sy, sw, sh = p.slab
    near = sx + sw if p.toward > 0 else sx
    out: dict[str, tuple[float, float, float]] = {}
    if p.tone is BubbleTone.GREETING:
        for i, (dx, dy, r) in enumerate(SPLASH):
            out[f"splash{i}"] = (near + dx * p.toward, sy + dy, r)
    elif p.tone is BubbleTone.ACK:
        dx, dy, s = HEART
        out["heart"] = (near + dx * p.toward, sy + dy, s)
    elif p.tone is BubbleTone.BREAK and p.drops:
        far = sx if p.toward > 0 else sx + sw
        out["drip"] = (far + DRIP_ROOM * 0.5 * p.toward, sy + sh, DRIP[2])
    return out


def jelly_fields(p: Plan, x: Arr, y: Arr) -> tuple[Arr, Arr]:
    """(the whole jelly, the slab alone) at the sample points."""
    slab = slab_field(p, x, y)
    d = slab
    for box in p.drops:
        d = jf.smin(d, drop_field(box, x, y), 7.0)
    for name, (gx, gy, s) in _gesture_points(p).items():
        if name.startswith("splash"):
            d = np.minimum(d, jf.circle(x, y, gx, gy, s))
        elif name == "heart":
            d = np.minimum(d, jf.heart(x, y, gx, gy, s))
        elif name == "drip":
            r0, r1, length = DRIP
            drip = jf.capsule(x, y, (gx, gy - 4.0), (gx + 1.5 * p.toward, gy + length), r0, r1)
            d = jf.smin(d, drip, 6.0)
    return np.asarray(d, dtype=np.float32), slab


def light_for(p: Plan, dark: bool) -> jf.Light:
    """The kind's subsurface light, low in the slab and a little towards
    Moyena; a touch less of it at night."""
    g = GESTURES[p.tone]
    sx, sy, sw, sh = p.slab
    cx = sx + sw / 2.0 + 0.12 * sw * p.toward
    rad = max(sw, sh) * 0.55
    amount = g.glow_amount * (0.7 if dark else 1.0)
    return jf.Light(g.glow, amount, (cx, sy + sh - 4.0), rad, rad * 0.6)


# -- the bridge --------------------------------------------------------------------------

BRIDGE = 18.0  # beside: from the slab's edge to the bead's tip
BRIDGE_DOWN = 14.0  # above or below: from the lowest (highest) jelly to the bead's tip
BEAD = (6.2, 7.8)  # the bead's radii: taller than wide, as if pressed against her side
NECK = (6.0, 3.0)  # the neck's radius at its root and at the bead
NECK_MELT, BEAD_MELT = 8.0, 5.0  # how softly they melt into the slab and the neck


@dataclass(frozen=True, slots=True)
class Bridge:
    """The droplet bridge, in the coordinates it is drawn in: from ``root``
    (inside the jelly) to a bead centred on ``bead`` with radii ``radii``."""

    root: tuple[float, float]
    bead: tuple[float, float]
    radii: tuple[float, float]

    def field(self, x: Arr, y: Arr) -> tuple[Arr, Arr]:
        """(the neck, the bead)."""
        bx, by = self.bead
        rx, ry = self.radii
        dx, dy = bx - self.root[0], by - self.root[1]
        length = math.hypot(dx, dy) or 1.0
        # The neck ends a little inside the bead.
        end = (bx - dx / length * min(rx, ry) * 0.4, by - dy / length * min(rx, ry) * 0.4)
        neck = jf.capsule(x, y, self.root, end, NECK[0], NECK[1])
        return neck, jf.ellipse(x, y, bx, by, rx, ry)

    def bounds(self) -> QRectF:
        xs = (self.root[0], self.bead[0])
        ys = (self.root[1], self.bead[1])
        r = max(*self.radii, NECK[0])
        return QRectF(
            min(xs) - r, min(ys) - r, max(xs) - min(xs) + 2 * r, max(ys) - min(ys) + 2 * r
        )


def with_bridge(d: Arr, bridge: Bridge, x: Arr, y: Arr) -> Arr:
    neck, bead = bridge.field(x, y)
    return jf.smin(jf.smin(d, neck, NECK_MELT), bead, BEAD_MELT)


# -- gloss: the crisp reflections, painted on top of the lit jelly ---------------------------


def paint_gloss(p: QPainter, plan_: Plan, dark: bool, origin: QPointF) -> None:
    """Crisp reflections (the skin's gloss shapes), the beads' shine and a
    few suspended air bubbles, into the backdrop (``origin``: the art box's
    top-left). The light always comes from the upper left."""
    pal = palette_for(plan_.tone, dark)
    p.save()
    try:
        p.translate(origin)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        sx, sy, sw, sh = plan_.slab
        # A curved window reflection along the top-left, following the edge.
        w = min(64.0, sw * 0.3)
        x0 = sx + 11.0
        edge = float(top_lift(plan_, np.asarray([x0 + w * 0.5], dtype=np.float32))[0])
        y0 = sy - edge + 5.5
        refl = QPainterPath(QPointF(x0, y0 + 6.0))
        refl.cubicTo(x0 + w * 0.2, y0 + 0.5, x0 + w * 0.7, y0 - 0.6, x0 + w, y0 + 0.6)
        refl.cubicTo(x0 + w * 0.7, y0 + 2.4, x0 + w * 0.25, y0 + 3.4, x0 + 1.5, y0 + 8.0)
        refl.closeSubpath()
        p.setBrush(pal.gloss)
        p.drawPath(refl)
        p.drawEllipse(QPointF(x0 + w + 6.0, y0 + 0.6), 1.7, 1.7)
        # Suspended air bubbles in the thin jelly along the edges.
        rng = random.Random(GESTURES[plan_.tone].seed * 31)
        ring = QPen(QColor(255, 255, 255, 110 if dark else 150), 0.8)
        spots = [
            (sx + sw - 7.0, sy + sh * 0.38, 1.6),
            (sx + 6.5, sy + sh - 10.0, 1.2),
            (sx + sw * 0.55, sy + sh - 4.2, 1.0),
        ]
        if plan_.tone is BubbleTone.CHECK_IN:  # a rising trail, like a slow timer
            far = sx + 5.0 if plan_.toward < 0 else sx + sw - 5.0
            for k in range(4):
                spots.append((far - k * 0.6 * plan_.toward, sy + 26.0 - k * 5.2, 1.9 - k * 0.3))
        for x, y, r0 in spots:
            r = r0 * rng.uniform(0.85, 1.15)
            p.setPen(ring)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawEllipse(QPointF(x, y), r, r)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.gloss)
        for name, (gx, gy, s) in _gesture_points(plan_).items():
            if name.startswith("splash"):
                p.drawEllipse(QPointF(gx - s * 0.35, gy - s * 0.35), s * 0.35, s * 0.3)
            elif name == "heart":
                p.drawEllipse(QPointF(gx - s * 0.27, gy - s * 0.27), 2.0, 1.3)
    finally:
        p.restore()


def paint_bead_shine(p: QPainter, bridge: Bridge, dark: bool) -> None:
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 160 if dark else 225))
        bx, by = bridge.bead
        rx, ry = bridge.radii
        p.drawEllipse(QPointF(bx - rx * 0.35, by - ry * 0.42), 2.0, 1.4)
    finally:
        p.restore()


# -- the answer drops: painted per paint, so they can be pressed ---------------------------


def drop_path(rect: QRectF) -> QPainterPath:
    path = QPainterPath()
    r = rect.height() / 2.0
    path.addRoundedRect(rect, r, r)
    return path


def paint_drop(
    p: QPainter,
    rect: QRectF,
    pal: Palette,
    *,
    primary: bool,
    hover: bool,
    tint: float,
    glow: float,
    tilt: float,
) -> None:
    """One answer drop: its own jelly (deep jade for the first answer, pale
    for the others), a rim light along its underside, a gloss sliver and its
    outline. ``hover`` swells it with light; ``tint`` is the pressed colour
    (Reduce Motion), ``glow`` the chosen drop's halo."""
    path = drop_path(rect)
    if glow > 0.0:
        p.setBrush(Qt.BrushStyle.NoBrush)
        for width, alpha in ((7.0, 40), (4.5, 70), (2.2, 120)):
            c = QColor(pal.glow)
            c.setAlpha(round(alpha * glow))
            p.setPen(QPen(c, width))
            p.drawPath(path)
    top = pal.primary_top if primary else pal.drop_top
    bottom = pal.primary_bottom if primary else pal.drop_bottom
    if tint > 0.0:
        pressed = pal.primary_press if primary else pal.drop_press
        top = _mix(top, pressed, tint)
        bottom = _mix(bottom, pressed, tint)
    fill = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    fill.setColorAt(0.0, top)
    fill.setColorAt(1.0, bottom)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(fill)
    p.drawPath(path)
    # Light passing through its lower edge.
    rim = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    clear = QColor(pal.rim)
    clear.setAlpha(0)
    rim.setColorAt(0.55, clear)
    rim.setColorAt(1.0, pal.rim)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(rim, 1.6))
    inner = rect.adjusted(1.6, 1.4, -1.6, -1.6)
    p.drawRoundedRect(inner, inner.height() / 2.0, inner.height() / 2.0)
    if hover:
        # Light pooling in its upper rim, above the label (never under it).
        light = QLinearGradient(
            rect.topLeft(), QPointF(rect.left(), rect.top() + 0.3 * rect.height())
        )
        light.setColorAt(0.0, pal.hover_light)
        light.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(light)
        p.drawPath(path)
    # A small tilted gloss sliver at its top left.
    sliver = QPainterPath()
    sliver.addEllipse(QPointF(0.0, 0.0), 5.5, 1.8)
    t = QTransform().translate(rect.left() + 10.0, rect.top() + 5.4).rotate(-12.0 + tilt)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 150 if primary else 200))
    p.drawPath(t.map(sliver))
    edge = pal.primary_edge if primary else pal.drop_edge
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(pal.hover_edge if hover else edge, 1.6 if hover else 1.15))
    half = 0.6
    p.drawPath(drop_path(rect.adjusted(half, half, -half, -half)))


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


DROP_TILT = (0.6, -0.8, 0.3)  # a few tenths of a degree, so no two slivers match
