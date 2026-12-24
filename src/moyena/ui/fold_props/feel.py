"""Things and marks for ``moyena.character.fold.scenes_feel``: feelings, ideas and tired moments.

The signs beside her are things, not effects: when a scene is cut short, things
fold away, effects are gone in one frame.
"""

from __future__ import annotations

import math

from moyena.character.fold.pose import Prop
from moyena.character.pose import clamp01, smoothstep
from moyena.ui.fold_paper import DARK, PAPER, SAGE, PaperPen
from moyena.ui.fold_props.table import Mark, PieceOf, Table, Thing

WINE = "#ad5f41"
RED, RED_EDGE = "#c65e48", "#843d32"

_BANG = "M-3.8 -13 Q0 -15.5 3.8 -13 L1.9 3.4 Q0 4.6 -1.9 3.4 Z"


def _bang(d: PaperPen) -> None:
    """An exclamation mark, with paper round it for dark desktops."""
    d.path(_BANG, PAPER, PAPER, 3.2)
    d.oval(0, 9.6, 4.6, 4.6, PAPER)
    d.path(_BANG, WINE, "#7c402b")
    d.oval(0, 9.6, 2.9, 2.9, WINE, edge="#7c402b", grain=True)


_ASK = "M-5.4 -6.5 Q-5 -12.6 0.6 -12.4 Q6.6 -12 5.9 -6.4 Q5.3 -2.8 0.6 -0.6 L0.4 3"


def _ask(d: PaperPen) -> None:
    d.line(_ASK, PAPER, 6.6)
    d.oval(0.4, 9.6, 4.4, 4.4, PAPER)
    d.line(_ASK, "#30443d", 4.4)
    d.line(_ASK, SAGE, 3.2)
    d.oval(0.4, 9.6, 2.6, 2.6, SAGE, edge="#30443d", grain=True)


def _bulb(d: PaperPen) -> None:
    glass = "M-4.5 9 Q-5 6 -8 3 Q-13 -4 -8 -10 Q0 -17 8 -10 Q13 -4 8 3 Q5 6 4.5 9 Z"
    d.path(glass, PAPER, PAPER, 3.0)
    d.path(glass, "#edb853", "#9f6738", 0.9)
    d.line("M-3 7 L-3.4 0 L0 -3 L3.4 0 L3 7", "#b5722f", 1.2)
    d.line("M-7.5 -3 Q-7.5 -8.5 -2.5 -10.5", "#fff0c2", 1.6)
    d.rect((-4.6, 8.5, 9.2, 7), 1.6, DARK)
    d.line("M-3.6 11.6 H3.6", "#94877c", 0.9)


def _heart(d: PaperPen) -> None:
    d.path("M0 -6 C-17 -28 -34 -5 0 19 C34 -5 17 -28 0 -6 Z", RED, RED_EDGE, 1.0)
    d.path("M0 -6 C10 -18 22 -17 23 -5 C22 4 13 11 0 19 Z", "#b45340", None)  # folded once
    d.line("M0 -6 V18", RED_EDGE, 0.8, 0.6)
    d.line("M-20 -8 Q-19 -16 -11 -16", "#e9a08c", 1.5)


def _dot(d: PaperPen) -> None:
    d.oval(0, 0, 4.2, 4.2, PAPER)
    d.oval(0, 0, 3.0, 3.0, SAGE, edge="#30443d", width=0.5, grain=True)


def _big_heart(t: Table, prop: Prop) -> None:
    """Between her two hands, wherever they are. ``turn``: it beats, and comes
    a little nearer when she offers it."""
    (ax, ay), (bx, by) = t.hand(-1), t.hand(1)
    size = smoothstep(prop.amount) * (1.0 + 0.09 * prop.turn)
    t.put(
        "paper_heart", 0.5 * (ax + bx) + prop.x, 0.5 * (ay + by) + prop.y, prop.angle, (size, size)
    )


def _thought(t: Table, prop: Prop) -> None:
    """Three dots, one after the other. ``turn``: seconds, for their drifting."""
    x, y = t.spot(prop)
    for j in range(3):
        size = smoothstep(clamp01(prop.amount * 2.0 - 0.5 * j)) * (0.7 + 0.22 * j)
        if size > 0.02:
            sway = 1.3 * math.sin(2.4 * prop.turn - 0.9 * j)
            t.put("thought_dot", x + 10.0 * j, y - 7.5 * j + sway, 0.0, (size, size))


PIECES: dict[str, PieceOf] = {
    "bang": (_bang, (-7, -18, 14, 34)),
    "ask": (_ask, (-10, -17, 21, 33)),
    "bulb": (_bulb, (-14, -18, 28, 36)),
    "paper_heart": (_heart, (-28, -24, 56, 46)),
    "thought_dot": (_dot, (-5, -5, 10, 10)),
}
PROPS: dict[str, Thing] = {"big_heart": _big_heart, "thought": _thought}
MARKS: dict[str, Mark] = {}
