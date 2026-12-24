"""Things and marks for ``moyena.character.fold.scenes_play``: moving about and playing."""

from __future__ import annotations

import math

from moyena.character.fold.pose import GROUND, Effect, Prop
from moyena.character.pose import clamp01, smoothstep
from moyena.ui.fold_paper import EDGE, GOLD, LIMB, PAPER, SAGE, SHADOW, PaperPen
from moyena.ui.fold_props.table import Mark, PieceOf, Table, Thing

WINE, CLAY, LEAF, WATER = "#ad5f41", "#c78c67", "#799472", "#6a9baa"


# -- 21 the ball --------------------------------------------------------------------


def _ball_piece(d: PaperPen) -> None:
    d.oval(0, 0, 12, 12, GOLD, edge="#78482b", width=0.9, grain=True)
    d.line("M-8 -8 Q3 -3 -2 11 M-11 2 Q-5 6 10 -4", "#f7d6a2", 1.7)


def _ball(t: Table, prop: Prop) -> None:
    """``angle`` is its spin, ``turn`` how flat the floor presses it."""
    x, y = t.spot(prop)
    size = smoothstep(prop.amount)
    near = clamp01((y - 150.0) / 42.0) * clamp01(4.0 * prop.amount - 3.0)
    if near > 0.0:
        with t.pen(x, GROUND, 0.0, (1.0, 1.0), 0.3 * near) as d:
            d.oval(0, 0, 17.0 - 5.0 * near, 2.4, SHADOW)
    if prop.turn > 0.01:
        # Flat along the floor, whichever way it has spun: too short to turn.
        t.put("play_ball", x, y + 12.0 * prop.turn, 0.0, (1.0 + 0.8 * prop.turn, 1.0 - prop.turn))
    else:
        t.put("play_ball", x, y, prop.angle, (size, size))


# -- 32 the paper plane ---------------------------------------------------------------


def _plane_side(d: PaperPen) -> None:
    """Nose to the right."""
    d.path("M-18 -8 L21 -3 L-12 9 L-5 1 Z", PAPER)
    d.path("M-5 1 L21 -3 L-8 5.5 Z", LIMB)
    d.line("M-16 -7.2 L18 -3", "#fff7e7", 0.9)


def _plane_end(d: PaperPen) -> None:
    """Seen along its flight: two wings and the fold between them."""
    d.path("M-13 -5 L0 -2 L0 8 Z", PAPER)
    d.path("M13 -5 L0 -2 L0 8 Z", LIMB)


def _plane(t: Table, prop: Prop) -> None:
    """``turn`` is its heading: 0 to the right, 90 away from us, 180 to the left.
    With ``side`` 0 it is her head that holds it, not a hand."""
    x, y = t.spot(prop)
    tilt = prop.angle
    if prop.side == 0:
        fx, fy, lean, _wide = t.on_head()
        a, w = math.radians(lean), prop.grip
        hx, hy = t.hand(1)
        hx, hy = hx + 4.0, hy - 5.0  # it slides off into her hand as ``grip`` lets go
        x = hx + (fx + prop.x * math.cos(a) - prop.y * math.sin(a) - hx) * w
        y = hy + (fy + prop.x * math.sin(a) + prop.y * math.cos(a) - hy) * w
        tilt += lean * w
    size = smoothstep(prop.amount)
    a = math.radians(prop.turn)
    along, across = math.cos(a), abs(math.sin(a))
    if across > 0.05:
        t.put("play_plane_end", x, y, 0.0, (across * size, size))
    if abs(along) > 0.05:
        # Nearly end on, the side is a sliver: it goes flat before it goes.
        flat = min(1.0, (abs(along) - 0.05) / 0.3)
        t.put("play_plane", x, y, math.copysign(tilt, tilt * along), (along * size, flat * size))


# -- 33 the plant and the can ------------------------------------------------------------


def _pot(d: PaperPen) -> None:
    d.path("M-13 -23 H13 L10 0 H-10 Z", WINE)
    d.line("M-9.5 -16 L-8 -3", "#cc8262", 1.1)
    d.rect((-15.5, -25, 31, 6), 1.2, CLAY)
    d.line("M-13.5 -24 H13", "#e6b794", 0.9)


def _leaf(d: PaperPen, colour: str, light: str) -> None:
    d.path("M0 0 Q9 -8.5 22 -1 Q12 7 0 0 Z", colour)
    d.line("M2 -0.2 Q10 -2 18 -0.8", light, 0.9)


def _leaf_dark(d: PaperPen) -> None:
    _leaf(d, SAGE, "#91a89b")


def _leaf_light(d: PaperPen) -> None:
    _leaf(d, LEAF, "#a9bd9c")


def _plant(t: Table, prop: Prop) -> None:
    """It stands on its spot. ``turn`` 0: thirsty, 1: well again."""
    x, y = t.spot(prop)
    size, well = smoothstep(prop.amount), prop.turn
    a = math.radians(prop.angle)

    def on(px: float, py: float) -> tuple[float, float]:
        px, py = px * size, py * size
        return x + px * math.cos(a) - py * math.sin(a), y + px * math.sin(a) + py * math.cos(a)

    top = (14.0 - 13.0 * well, -33.0 - 16.0 * well)
    with t.pen(x, y, prop.angle, (size, size)) as d:
        stem = f"M0 -23 Q{2 - 5 * well:.1f} {-41 + 4 * well:.1f} {top[0]:.1f} {top[1]:.1f}"
        d.line(stem, EDGE, 3.2)
        d.line(stem, SAGE, 2.0)
    t.put("play_pot", x, y, prop.angle, (size, size))
    # Limp, the stem bows to one side and the tips hang free: one over the rim,
    # one down the front of the pot.
    low = (4.0 - 4.0 * well, -30.0 - 7.0 * well)
    t.put("play_leaf_light", *on(*low), prop.angle + 96.0 + 104.0 * well, (size, size))
    t.put("play_leaf_dark", *on(*top), prop.angle + 74.0 - 106.0 * well, (size, size))


def _can(d: PaperPen) -> None:
    """Its handle is at the left, where her hand is; the rose at 29, -12."""
    d.line("M-11 -7 C-25 -10 -23 9 -11 7", EDGE, 4.4)
    d.line("M-11 -7 C-25 -10 -23 9 -11 7", SAGE, 3.0)
    d.path("M8 2 L23 -14 L31 -11 L9 9 Z", SAGE)
    d.path("M-12 -10 H10 L11 10 H-13 Z", SAGE)
    d.line("M-10.5 -8.8 H8.5", "#91a89b", 1.1)
    d.line("M-12 5.5 H10", "#36504a", 1.0)
    d.path("M21 -16 L33 -11.5 L31.5 -8.5 L20.5 -13 Z", GOLD)


def _drop(d: PaperPen, e: Effect) -> None:
    s = e.amount
    d.oval(0, 0, 1.7 * s, 2.9 * s, WATER, edge="#4d7885", width=0.5)


PIECES: dict[str, PieceOf] = {
    "play_ball": (_ball_piece, (-14, -14, 28, 28)),
    "play_plane": (_plane_side, (-20, -10, 43, 21)),
    "play_plane_end": (_plane_end, (-15, -7, 30, 17)),
    "play_pot": (_pot, (-17, -27, 34, 29)),
    "play_leaf_dark": (_leaf_dark, (-2, -8, 26, 14)),
    "play_leaf_light": (_leaf_light, (-2, -8, 26, 14)),
    "play_can": (_can, (-26, -19, 62, 32)),
}
PROPS: dict[str, Thing] = {"play_ball_game": _ball, "play_glider": _plane, "play_plant": _plant}
MARKS: dict[str, Mark] = {"play_drop": _drop}
