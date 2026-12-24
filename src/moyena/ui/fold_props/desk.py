"""Things and marks for ``moyena.character.fold.scenes_desk``: work, films, tea and music."""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPainterPath, QRadialGradient

from moyena.character.fold.pose import Effect, Prop
from moyena.character.pose import clamp01, smoothstep
from moyena.ui.fold_paper import (
    DARK,
    EDGE,
    GOLD,
    INK,
    PAPER,
    PaperPen,
    colour_of,
    ink,
    svg,
)
from moyena.ui.fold_props.table import Mark, PieceOf, Table, Thing

WINE, TAN = "#ad5f41", "#dec4a2"
_Pt = tuple[float, float]


def _mix(a: _Pt, b: _Pt, w: float) -> _Pt:
    return a[0] + (b[0] - a[0]) * w, a[1] + (b[1] - a[1]) * w


# -- the light of a screen on her face ---------------------------------------------------


def _light(d: PaperPen, colour: str) -> None:
    """It comes from below and does not reach her forehead."""
    grad = QLinearGradient(0.0, 23.0, 0.0, -20.0)
    grad.setColorAt(0.0, colour_of(colour, 0.85))
    grad.setColorAt(0.55, colour_of(colour, 0.35))
    grad.setColorAt(1.0, colour_of(colour, 0.0))
    face = "M-43 -17 Q-42 -24 -35 -24 L19 -25 Q30 -25 30 -16 L29 14 Q29 22 20 22 L-35 23 "
    d.p.fillPath(svg(face + "Q-44 22 -44 15 Z"), grad)


def _cool_light(d: PaperPen) -> None:
    _light(d, "#c2dcfa")


def _warm_light(d: PaperPen) -> None:
    _light(d, "#f0b877")


def _chest_light(d: PaperPen) -> None:
    """The same light on her body: her dark hands stand out against it."""
    grad = QRadialGradient(0.0, 30.0, 40.0)
    grad.setColorAt(0.0, colour_of("#cfe0de", 0.8))
    grad.setColorAt(0.55, colour_of("#cfe0de", 0.45))
    grad.setColorAt(1.0, colour_of("#cfe0de", 0.0))
    d.p.fillPath(svg("M-18 -26 L17 -26 L26 21 L-29 20 Z"), grad)


def _glow(t: Table, prop: Prop) -> None:
    """``turn``: 0 a cool picture, 1 a warm one. ``x``, ``y`` is the middle of
    her body. On her face it is a tint, so that her eyes stay as dark as ink."""
    with t.pen(0.0, 0.0, alpha=prop.amount):
        t.put("chest_light", *t.spot(prop), prop.angle)
    x, y, tilt, wide = t.on_head()
    if wide <= 0.12:
        return
    warm = clamp01(prop.turn)
    for name, share in (("cool_light", 1.0 - warm), ("warm_light", warm)):
        if share * prop.amount > 0.02:
            with t.pen(0.0, 0.0, alpha=share * prop.amount) as d:
                d.p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
                t.put(name, x, y, tilt, (wide, 1.0))


# -- laptop and tablet -------------------------------------------------------------------


def _lid(d: PaperPen) -> None:
    """The laptop from behind, about its hinge."""
    d.path("M-30 0 L-33 -28 Q-33 -31 -30 -31 L30 -31 Q33 -31 33 -28 L30 0 Z", "#648277")
    d.line("M-30.5 -29.4 H30.5", "#b2c2b2", 1.3)
    d.oval(0, -15, 4.4, 4.4, PAPER, edge="#4c665c", width=0.8, grain=True)
    d.line("M-1.3 -16.3 L1.3 -13.7 M1.3 -16.3 L-1.3 -13.7", "#a08c70", 0.9)


def _deck(d: PaperPen) -> None:
    d.rect((-34, -1.5, 68, 5.5), 2, "#403c37")
    d.line("M-31 -0.2 H31", "#776b61", 0.8)


SHUT = 0.3  # how high the closed lid looks, lying on the floor


def _laptop(t: Table, prop: Prop) -> None:
    """``turn``: 0 lies closed, 1 open; -1 is closed too, held up to us."""
    x, y = t.spot(prop)
    size = smoothstep(prop.amount)
    high = SHUT + (1.0 - SHUT) * min(abs(prop.turn), 1.0)
    t.put("laptop_deck", x, y, prop.angle, (size, size))
    t.put("laptop_lid", x, y, prop.angle, (size, size * high))


def _tablet_back(d: PaperPen) -> None:
    d.rect((-24, -16, 48, 33), 5, "#8c4b33")
    d.rect((-24, -17, 48, 32), 5, WINE)
    d.line("M-20 -15.4 H19", "#dd9a78", 1.2)
    d.oval(18.5, -11.5, 2.0, 2.0, INK)
    d.oval(0, -1, 4.0, 4.0, PAPER, edge="#7a4029", width=0.8, grain=True)
    d.line("M-1.2 -2.2 L1.2 0.2 M1.2 -2.2 L-1.2 0.2", "#a08c70", 0.9)


def _tablet(t: Table, prop: Prop) -> None:
    """``turn``: how far it leans back, away from us."""
    x, y = t.spot(prop)
    size = smoothstep(prop.amount)
    t.put("tablet_back", x, y, prop.angle, (size, size * (1.0 - 0.3 * clamp01(prop.turn))))


# -- notebook and pencil -----------------------------------------------------------------


def _sheet(d: PaperPen) -> None:
    d.rect((-23, -15, 47, 34), 2, WINE)
    d.rect((-23, -17, 46, 34), 2, PAPER)
    for y in (-8, -1, 6, 13):
        d.line(f"M-15 {y} H19", "#dcc6a4", 0.7)
    d.line("M-18.5 -16 V16", WINE, 1.2)
    for y in (-12, -4, 4, 12):
        d.oval(-21, y, 1.1, 1.1, "#8a6a4d")


# What she writes, in the order she writes it: where it begins and ends on the
# page, and its height. The third is the word she crosses out.
WRITTEN: tuple[tuple[float, float, float], ...] = (
    (-14.0, 16.0, -9.0),
    (-14.0, 8.0, -2.0),
    (-3.0, 8.0, -2.0),
    (-14.0, 14.0, 5.0),
    (-14.0, 3.0, 12.0),
    (5.0, 5.5, 12.0),
)


def _scrawl(a: float, b: float, y: float) -> str:
    """A line of writing: small bumps, none like the next, and gaps."""
    out, x, i = [f"M{a:.1f} {y:.1f}"], a, 0
    while x < b - 1.0:
        step = 2.0 + 0.7 * math.sin(i * 2.3 + y)
        up = y - 2.6 - 1.1 * math.sin(i * 1.7 + a)
        out.append(f"Q{x + step * 0.5:.1f} {up:.1f} {x + step:.1f} {y:.1f}")
        x, i = x + step, i + 1
        if i % 4 == 0:
            x += 2.0
            out.append(f"M{x:.1f} {y:.1f}")
    return " ".join(out)


_CROSSED = "M-4 -4 L8.5 -1.4 M8 -4.6 L-3.5 -1.2 M-4 -2.6 L9 -3.2"
_WRITING = (
    _scrawl(*WRITTEN[0]),
    _scrawl(*WRITTEN[1]),
    _CROSSED,
    _scrawl(*WRITTEN[3]),
    _scrawl(*WRITTEN[4]),
    "M5 11.7 L5.5 11.7",
)


def _notebook(t: Table, prop: Prop) -> None:
    """``turn`` counts what stands on the page: 1.5 is a line and a half."""
    x, y = t.spot(prop)
    size = smoothstep(prop.amount)
    t.put("sheet", x, y, prop.angle, (size, size))
    if prop.turn <= 0.0:
        return
    with t.pen(x, y, prop.angle, (size, size)) as d:
        for i, (a, b, _y) in enumerate(WRITTEN):
            share = prop.turn - i
            if share <= 0.0:
                break
            d.p.save()
            if share < 1.0:
                d.p.setClipRect(
                    QRectF(-20.0, -17.0, a + 20.0 + (b - a + 1.0) * share, 34.0),
                    Qt.ClipOperation.IntersectClip,
                )
            d.line(_WRITING[i], WINE if i == 2 else "#7d6e62", 1.05)
            d.p.restore()


def _pencil(d: PaperPen) -> None:
    """Held at 0, 0. The point is ``POINT`` below."""
    d.path("M-2.6 9 L0 15 L2.6 9 Z", TAN)
    d.path("M-0.9 13 L0 15 L0.9 13 Z", INK, INK, 0.4)
    d.rect((-2.6, -16, 5.2, 25), 1, GOLD)
    d.rect((-2.6, -19, 5.2, 4.5), 1.2, "#c98a78")
    d.line("M-1.1 -13 V8", "#f0b877", 0.9)


# -- mug and glass -----------------------------------------------------------------------


def _mug_paper(d: PaperPen) -> None:
    """Its handle on the right."""
    d.line("M10 -4 C23 -8 20 9 10 6", EDGE, 5.0)
    d.line("M10 -4 C23 -8 20 9 10 6", WINE, 3.4)
    d.path("M-12 -9 L12 -9 L11 8 Q10 13 0 13 Q-10 13 -11 8 Z", WINE)
    d.oval(0, -9, 12, 3.4, TAN, edge=EDGE)
    d.oval(0, -8.8, 9.8, 2.2, "#533e30")
    d.line("M-9 -2.5 Q0 0 9.5 -2.5", "#f2d7a9", 1.8)


def _mug(t: Table, prop: Prop) -> None:
    """``turn`` is the clock of the steam."""
    x, y = t.spot(prop)
    size, flip = smoothstep(prop.amount), float(prop.side)
    t.put("mug_paper", x, y, prop.angle, (size * flip, size))
    warm = clamp01(4.0 * prop.amount - 3.0)
    if warm <= 0.0:
        return
    a = math.radians(prop.angle)
    x, y = x + 10.0 * math.sin(a), y - 10.0 * math.cos(a)
    for i in range(2):
        u = (prop.turn / 2.6 + 0.5 * i) % 1.0
        sway = 2.6 * math.sin(5.0 * u + 2.0 * i)
        path = QPainterPath()
        path.moveTo(0.0, 0.0)
        path.cubicTo(4.0 + sway, -4.0, -4.0 - sway, -7.0, sway, -11.0)
        with t.pen(x - 4.0 + 8.0 * i, y - 1.0 - 12.0 * u) as d:
            strength = 0.75 * warm * math.sin(math.pi * u)
            d.p.strokePath(path, ink("#a8937f", 1.9, strength))


_GLASS = "M-10.5 -14 L10.5 -14 L8 13 Q8 14 7 14 L-7 14 Q-8 14 -8 13 Z"


def _glass(t: Table, prop: Prop) -> None:
    """``turn`` is how full it is. The water stays level however it is held."""
    x, y = t.spot(prop)
    size = smoothstep(prop.amount)
    with t.pen(x, y, prop.angle, (size, size)) as d:
        d.p.fillPath(svg(_GLASS), colour_of("#e3eeea", 0.8))
        if prop.turn > 0.01:
            top = 12.0 - 22.0 * clamp01(prop.turn)
            d.p.save()
            d.p.setClipPath(svg(_GLASS), Qt.ClipOperation.IntersectClip)
            d.p.translate(0.0, top)
            d.p.rotate(-prop.angle)
            d.p.fillRect(QRectF(-40.0, 0.0, 80.0, 60.0), colour_of("#7da9ad", 0.95))
            d.p.fillRect(QRectF(-40.0, 0.0, 80.0, 1.8), colour_of("#b5d3d4", 1.0))
            d.p.restore()
        d.p.strokePath(svg(_GLASS), ink("#5c7f82", 1.2))
        d.line("M-7.2 -10 L-5.6 7", "#ffffff", 1.6, 0.9)


# -- headphones --------------------------------------------------------------------------


def _ear_cup(d: PaperPen) -> None:
    """The one on the viewer's right; the pad faces her."""
    d.rect((-7, -12, 8, 25), 3, DARK)
    d.rect((-3.5, -14.5, 12, 30), 5, WINE)
    d.line("M5.8 -9 V9", "#dd9a78", 1.2)


EARS = 51.0  # from the middle of her head to either cup


def _headphones(t: Table, prop: Prop) -> None:
    """``turn``: 0 between her hands (or, with ``grip``, hanging from one), 1 on
    her head, up to 2 with the cup on ``side`` lifted off."""
    fx, fy, tilt, wide = t.on_head()
    on, off = clamp01(prop.turn), clamp01(prop.turn - 1.0)
    size = smoothstep(prop.amount)
    a = math.radians(tilt)
    cups: list[_Pt] = []
    hung = t.hand(prop.side)
    for side in (-1, 1):
        hand = t.hand(side)
        # Hanging from one hand, the band is in the fist and the cups below it.
        below = (hung[0] + prop.x + side * 15.0 * size, hung[1] + prop.y + 26.0 * size)
        held = _mix((hand[0] - side * 3.0, hand[1]), below, prop.grip)
        out = side * (EARS * (0.35 + 0.65 * wide) + (13.0 * off if side == prop.side else 0.0))
        down = 1.0 + (3.0 * off if side == prop.side else 0.0)
        x = fx - 2.0 + out
        head = (x - down * math.sin(a), fy + out * math.sin(a) + down * math.cos(a))
        cups.append(_mix(held, head, on))
    (lx, ly), (rx, ry) = cups
    lean = math.degrees(math.atan2(ry - ly, max(rx - lx, 1.0)))
    span = math.hypot(rx - lx, ry - ly)
    rise = (30.0 + 13.0 * on) * (0.55 + 0.45 * size)
    if prop.grip > 0.0:
        rise += (28.0 * size - rise) * prop.grip
    with t.pen((lx + rx) / 2.0, (ly + ry) / 2.0, lean) as d:
        half = span / 2.0 + 1.0
        bend = min(26.0, half)
        path = QPainterPath()
        path.moveTo(-half, -4.0)
        path.cubicTo(-half - 2.0, -rise, -half + 0.3 * bend, -rise, -half + bend, -rise)
        path.lineTo(half - bend, -rise)
        path.cubicTo(half - 0.3 * bend, -rise, half + 2.0, -rise, half, -4.0)
        d.p.strokePath(path, ink(EDGE, 6.4 * size))
        d.p.strokePath(path, ink("#5a504a", 4.6 * size))
        d.p.translate(0.0, -1.0)
        d.p.strokePath(path, ink("#87766a", 0.9 * size))
    t.put("ear_cup", lx, ly, lean, (-size, size))
    t.put("ear_cup", rx, ry, lean, (size, size))


def _note(d: PaperPen, effect: Effect) -> None:
    """A note of music. ``phase`` above 0.5: two of them tied together."""
    a = clamp01(effect.amount)
    colour = "#537970" if effect.phase > 0.5 else WINE
    d.oval(0, 0, 3.7, 2.8, colour, alpha=a)
    d.line("M3 0 V-13", colour, 1.7, a)
    if effect.phase > 0.5:
        d.oval(10, -2, 3.7, 2.8, colour, alpha=a)
        d.line("M13 -2 V-15 M3 -13 L13 -15", colour, 1.9, a)
    else:
        d.line("M3 -13 Q4 -9 8 -8", colour, 1.9, a)


PIECES: dict[str, PieceOf] = {
    "cool_light": (_cool_light, (-46, -27, 78, 52)),
    "chest_light": (_chest_light, (-31, -28, 60, 51)),
    "warm_light": (_warm_light, (-46, -27, 78, 52)),
    "laptop_lid": (_lid, (-35, -33, 70, 35)),
    "laptop_deck": (_deck, (-36, -3, 72, 9)),
    "tablet_back": (_tablet_back, (-26, -19, 52, 38)),
    "sheet": (_sheet, (-25, -19, 51, 40)),
    "pencil": (_pencil, (-5, -21, 10, 38)),
    "mug_paper": (_mug_paper, (-14, -14, 38, 29)),
    "ear_cup": (_ear_cup, (-9, -16, 20, 33)),
}
PROPS: dict[str, Thing] = {
    "glow": _glow,
    "laptop": _laptop,
    "tablet": _tablet,
    "notebook": _notebook,
    "mug": _mug,
    "glass": _glass,
    "headphones": _headphones,
}
MARKS: dict[str, Mark] = {"note": _note}
