"""Things and marks for ``moyena.character.fold.scenes_talk``: attention and reminders."""

from __future__ import annotations

import math

from moyena.character.fold.pose import Effect, Prop
from moyena.character.pose import clamp01, smoothstep
from moyena.ui.fold_paper import DARK, EDGE, GOLD, INK, PAPER, SAGE, PaperPen
from moyena.ui.fold_props.table import Mark, PieceOf, Table, Thing

WINE = "#ad5f41"

# -- the folding screen she hides behind -----------------------------------------------

SCREEN_LEFT = -92.5  # inside the window, whatever is drawn
PANEL_WIDE, PANEL_HIGH = 34.5, 164.0
PANELS = 3


def _panel(d: PaperPen) -> None:
    """A sage frame, a paper window with two bars, and a plain board below."""
    d.rect((0.4, -PANEL_HIGH, PANEL_WIDE - 0.8, PANEL_HIGH), 2.5, SAGE)
    d.line(f"M2.6 {5 - PANEL_HIGH} V-5", "#92aea2", 1.2)
    left, wide, top = 6.5, PANEL_WIDE - 13.0, 9.0 - PANEL_HIGH
    d.rect((left, top, wide, 92), 1.5, PAPER, "#38554f")
    for y in (top + 31, top + 61):
        d.line(f"M{left} {y} H{left + wide}", SAGE, 2.6)
    d.rect((left, -50, wide, 40), 1.5, "#648277", "#38554f")


def _panel_shade(d: PaperPen) -> None:
    d.rect((0.4, -PANEL_HIGH, PANEL_WIDE - 0.8, PANEL_HIGH), 2.5, "#243a34", None, grain=False)


def _lath(d: PaperPen) -> None:
    """The free edge: a thicker strip, to hold on to."""
    d.rect((-7, -PANEL_HIGH - 1, 7, PANEL_HIGH + 1.5), 2, "#38554f")
    d.line(f"M-5 {4 - PANEL_HIGH} V-4", "#7d978a", 1.0)


def _fingers(d: PaperPen) -> None:
    """What shows of a mitten that has hold of an edge from behind."""
    d.path("M2 -7 L-5 -7 Q-9 -6.5 -9 -3.6 Q-9 -1.4 -6 -0.8 Q-9 0 -9 3 Q-9 6.6 -5 7 L2 7 Z", DARK)
    d.line("M-7 -4.5 Q-6 -5.8 -3 -5.8", "#94877c", 0.8)


def _screen(t: Table, prop: Prop) -> None:
    """Three panels, folded zigzag against the left edge and drawn out."""
    out = clamp01(prop.amount)
    edge = SCREEN_LEFT + (prop.x - SCREEN_LEFT) * (0.07 + 0.93 * out)
    # It rises as a thin packet of paper before it opens.
    high = smoothstep(out / 0.16)
    wide = (edge - SCREEN_LEFT) / PANELS
    for i in range(PANELS):
        x = SCREEN_LEFT + wide * i
        t.put("screen_panel", x, prop.y, 0.0, (wide / PANEL_WIDE, high))
        if i % 2:
            with t.pen(x, prop.y, 0.0, (wide / PANEL_WIDE, high), 0.1 + 0.35 * (1.0 - out)) as d:
                _panel_shade(d)
    t.put("screen_edge", edge, prop.y, 0.0, (1.0, high))
    held = prop.turn * clamp01(4.0 * out - 3.0)  # a screen that folds is let go
    for side in (-1, 1):
        x, y = t.hand(side)
        grip = held * clamp01(1.6 - abs(x - edge - 2.0) / 7.0)
        if grip > 0.02:
            t.put("screen_fingers", edge, y, 0.0, (grip, 1.0))


# -- the pocket watch ------------------------------------------------------------------

DROP = 19.0  # from her hand to the middle of the watch


def _watch_case(d: PaperPen) -> None:
    d.line("M0 -19 V-14", "#76462b", 3.0)
    d.oval(0, -15, 3.2, 2.6, GOLD, edge=EDGE, width=0.8)
    d.oval(0, 0, 13.5, 13.5, GOLD, edge=EDGE, width=0.9, grain=True)
    d.oval(0, 0, 10.4, 10.4, PAPER, edge=EDGE, width=0.8, grain=True)
    d.line("M-9.6 -7 Q-6 -11.4 -1 -12", "#f0c08a", 1.2)
    for x1, y1, x2, y2 in (
        (0, -8.6, 0, -7.6),
        (8.6, 0, 7.6, 0),
        (0, 8.6, 0, 7.6),
        (-8.6, 0, -7.6, 0),
    ):
        d.line(f"M{x1} {y1} L{x2} {y2}", "#76462b", 1.3)


def _hung(t: Table, prop: Prop) -> tuple[float, float, tuple[float, float]]:
    """Middle and size of the watch under the hand that holds it. The whole part
    of ``turn`` counts the ticks, the rest is how far it faces away."""
    x, y = t.spot(prop)
    a = math.radians(prop.angle)
    drop = DROP * prop.amount
    wide = math.cos(math.pi * 0.5 * (prop.turn % 1.0))
    return x - drop * math.sin(a), y + drop * math.cos(a), (prop.amount * wide, prop.amount)


def _watch(t: Table, prop: Prop) -> None:
    x, y, size = _hung(t, prop)
    t.put("watch_case", x, y, prop.angle, size)


def _watch_hands(t: Table, prop: Prop) -> None:
    x, y, size = _hung(t, prop)
    tick = math.floor(prop.turn)
    with t.pen(x, y, prop.angle, size) as d:
        d.line("M0 0 L4.6 2.4", INK, 2.2)
        d.line("M0 0 V-7.2", INK, 1.9)
    with t.pen(x, y, prop.angle + 40.0 + 30.0 * tick, size) as d:
        d.line("M0 2 V-7.6", WINE, 1.1)


# -- the glass between you and her -----------------------------------------------------


def _pane(d: PaperPen) -> None:
    d.rect((-2.2, -54, 4.4, 108), 1.8, SAGE)
    d.line("M-0.9 -50 V48", "#b2c8bd", 1.1)


def _glass(t: Table, prop: Prop) -> None:
    """Seen from its edge. It grows from the middle and shivers when tapped."""
    tall = smoothstep(prop.amount)
    t.put("glass_pane", prop.x + prop.turn, prop.y, 0.3 * prop.turn, (0.5 + 0.5 * tall, tall))


# -- a finger, for hush ----------------------------------------------------------------


def _finger_up(d: PaperPen) -> None:
    d.path("M-3.4 3 L-3.4 -13 Q-3.2 -16.4 0 -16.4 Q3.2 -16.4 3.4 -13 L3.4 3 Z", DARK)
    d.line("M-1.8 -4 V-12.6", "#94877c", 0.8)


def _finger(t: Table, prop: Prop) -> None:
    x, y = t.spot(prop)
    t.put("finger_up", x, y, prop.angle, (1.0, clamp01(prop.amount)))


# -- marks -----------------------------------------------------------------------------


def _start_mark(d: PaperPen, e: Effect) -> None:
    """An exclamation mark cut from red paper."""
    size = 0.4 + 0.6 * clamp01(e.amount)
    d.p.scale(size, size)
    for colour, more, alpha in ((PAPER, 2.6, 0.6), (WINE, 0.0, 1.0)):
        shown = alpha * clamp01(e.amount * 1.5)
        d.line("M0 -10 L0 3", colour, 5.2 + more, shown)
        d.line("M0 11 L0 11.2", colour, 5.4 + more, shown)


PIECES: dict[str, PieceOf] = {
    "screen_panel": (_panel, (-1, -PANEL_HIGH - 1, PANEL_WIDE + 2, PANEL_HIGH + 3)),
    "screen_edge": (_lath, (-8, -PANEL_HIGH - 2, 9, PANEL_HIGH + 4)),
    "screen_fingers": (_fingers, (-10, -8, 13, 16)),
    "watch_case": (_watch_case, (-15, -21, 30, 36)),
    "glass_pane": (_pane, (-3.5, -55.5, 7, 111)),
    "finger_up": (_finger_up, (-5, -18, 10, 22)),
}
PROPS: dict[str, Thing] = {
    "paper_screen": _screen,
    "watch": _watch,
    "watch_hands": _watch_hands,
    "tap_pane": _glass,
    "finger": _finger,
}
MARKS: dict[str, Mark] = {"start_mark": _start_mark}
