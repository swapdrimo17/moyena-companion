"""Where a speech bubble goes, as pure geometry. No Qt.

The bubble sits above the character's head, its tail pointing at it. It
grows towards the middle of the screen: near the right edge it extends to
the left, near the left edge to the right. Without room above (the
character at the top of the screen) it flips below. It always stays inside
the available area of the screen the character is on (never under the menu
bar or the Dock), and the tail stays on the bubble's straight edge.

All values are Qt logical pixels, as in ``moyena.character.movement``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from moyena.character.movement import Point, Rect, Size, area_for, clamp_to_area

GAP = 2  # between the tail's tip and the character
MARGIN = 4  # between the bubble and the edge of the available area
TAIL_INSET = 18  # the tail never comes closer than this to a corner


class Side(Enum):
    ABOVE = "above"  # bubble above the character, tail pointing down
    BELOW = "below"  # flipped: bubble below, tail pointing up


@dataclass(frozen=True, slots=True)
class Placement:
    position: Point  # top-left of the bubble window
    side: Side
    tail_x: int  # where the tail meets the bubble, in bubble coordinates
    extends_left: bool  # True when it grows to the left of the character


def place_bubble(anchor: Rect, size: Size, areas: Sequence[Rect]) -> Placement:
    """Place a bubble of ``size`` (tail included) for a character whose body
    is ``anchor`` (global coordinates). ``areas`` are the screens' available
    areas; the one the character is on is used."""
    if not areas:
        areas = [Rect(anchor.x - 1000, anchor.y - 1000, 2000 + anchor.width, 2000)]
    area = area_for(Point(anchor.x, anchor.y), Size(anchor.width, anchor.height), areas)
    cx = anchor.x + anchor.width // 2
    extends_left = cx > area.x + area.width // 2
    share = 0.75 if extends_left else 0.25  # where the character sits along the bubble
    x = round(cx - size.width * share)
    above = anchor.y - GAP - size.height
    if above >= area.y + MARGIN:
        side, y = Side.ABOVE, above
    else:
        side, y = Side.BELOW, anchor.bottom + GAP
    inner = Rect(
        area.x + MARGIN,
        area.y + MARGIN,
        max(1, area.width - 2 * MARGIN),
        max(1, area.height - 2 * MARGIN),
    )
    pos = clamp_to_area(Point(x, y), size, inner)
    lo = min(TAIL_INSET, size.width // 2)
    hi = max(lo, size.width - TAIL_INSET)
    tail_x = min(max(cx - pos.x, lo), hi)
    return Placement(pos, side, tail_x, extends_left)
