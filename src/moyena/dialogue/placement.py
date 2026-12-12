"""Where a speech bubble goes, as pure geometry. No Qt.

The bubble sits beside the character, level with its upper half, and its
tail comes out of the bubble's side and points sideways at the character's
body (Phase 5C.1 review, "Mochi Cloud" v2):

* It prefers the side that faces the middle of the screen: a character on
  the right half gets its bubble on its left (tail on the bubble's right
  edge), one on the left half gets it on its right (tail on the left edge).
* Without room there it takes the other side, then above the character
  (tail on the bottom edge), then below (tail on the top edge). If nothing
  fits, it goes beside the character with its tail as near to level with
  the body as it gets, else above or below, wherever there is more room,
  pushed inside the screen sideways. (The side facing the middle always
  has at least as much room as the other, so the other side is mostly the
  way out for a bubble that kept its side, see ``current``, and reached a
  screen edge.)
* A bubble that is already beside the character keeps its side while that
  still works (``current``), so a character rolling past the middle of the
  screen does not make it jump across. Above and below are only a way out:
  a bubble there goes back beside the character once there is room. It
  only moves to another side beside the character with some room to spare
  there (``HYSTERESIS``), so a character jittering a few pixels at the edge
  of that room does not make it flip back and forth (it goes above or below
  meanwhile). Between above and below it keeps the one it has while that
  fits.

It always stays inside the available area of the screen the character is on
(never under the menu bar or the Dock), and after it has been pushed inside,
the tail still points at the character's body: a side is only taken if the
tail can stay on the bubble's round end and level with the body.

The bubble's window never covers where the character takes clicks
(``clear``: its body and, above it, the room it hops into; by default the
body, ``anchor``, alone): the character is a window of its own, and macOS
gives a click on a pixel of it under the bubble's window to the bubble,
even where the bubble draws nothing. The window's edge on the tail's side
stays ``GAP`` from that area on every side, and when nothing fits on the
screen the bubble rather reaches past the screen's edge than over it. The
tail still aims at the body: above the character its tip sits ``GAP +
reach`` above the hop room, so a little higher over a resting body.

The size given is the bubble's body with its glow; the tail adds ``tail``
pixels on the side it comes out of, so the window's size depends on the
side (``Placement.size``). The last ``reach`` pixels of those are room past
the tail's tip, for the glow around it to fade out in, so the tip ends
``GAP + reach`` from the character's body.
All values are Qt logical pixels, as in ``moyena.character.movement``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from moyena.character.movement import Point, Rect, Size, area_for, clamp_to_area

GAP = 2  # between the bubble's window (on the tail's side) and the character
MARGIN = 4  # between the bubble and the edge of the available area
TAIL = 6  # default: extra room the tail takes beyond the body's glow
# Where the tail may leave a side: a band of the bubble's height, so it
# comes out of the round end, never a corner. AIM is where it would like to
# be (a little below the middle, as in the reference art).
SIDE_BAND = (0.34, 0.70)
SIDE_AIM = 0.58
LOOK_AT = 0.36  # the tail aims at this height of the character's body
END_INSET = 40  # above or below: the tail keeps this far from either end
# Back beside the character from above or below only with this much room
# to spare, so a character jittering at the edge of the room does not make
# the bubble flip back and forth.
HYSTERESIS = 14


class Side(Enum):
    """Where the bubble is, seen from the character."""

    RIGHT = "right"  # bubble right of the character, tail on its left edge
    LEFT = "left"  # bubble left of the character, tail on its right edge
    ABOVE = "above"  # bubble above the character, tail on its bottom edge
    BELOW = "below"  # bubble below the character, tail on its top edge

    @property
    def beside(self) -> bool:
        return self in (Side.LEFT, Side.RIGHT)


@dataclass(frozen=True, slots=True)
class Placement:
    position: Point  # top-left of the bubble window
    side: Side
    size: Size  # the window, tail included
    # Where the tail's tip sits along the edge it comes out of, in window
    # coordinates: y for LEFT and RIGHT, x for ABOVE and BELOW.
    tail: int
    reach: int = 0  # room past the tip, to the window's edge (for the glow)

    @property
    def tail_x(self) -> int:
        """The tail tip's x in window coordinates (``reach`` in from its
        edge for LEFT/RIGHT)."""
        if self.side is Side.RIGHT:
            return self.reach
        if self.side is Side.LEFT:
            return self.size.width - self.reach
        return self.tail

    @property
    def tail_y(self) -> int:
        """The tail tip's y in window coordinates (``reach`` in from its
        edge for ABOVE/BELOW)."""
        if self.side is Side.ABOVE:
            return self.size.height - self.reach
        if self.side is Side.BELOW:
            return self.reach
        return self.tail

    @property
    def tip(self) -> Point:
        """Where the tail points, in global coordinates."""
        return Point(self.position.x + self.tail_x, self.position.y + self.tail_y)

    @property
    def extends_left(self) -> bool:
        """True when the bubble lies (mostly) left of the character."""
        if self.side.beside:
            return self.side is Side.LEFT
        return self.tail > self.size.width // 2


def window_size(body: Size, side: Side, tail: int = TAIL, room: int = 0) -> Size:
    """The bubble window for a body of ``body`` (shadow included) on
    ``side``: ``tail`` more on the side facing the character, ``room`` more
    on the far side (for the entrance's overshoot)."""
    if side.beside:
        return Size(body.width + tail + room, body.height)
    return Size(body.width, body.height + tail + room)


def _inner(area: Rect) -> Rect:
    return Rect(
        area.x + MARGIN,
        area.y + MARGIN,
        max(1, area.width - 2 * MARGIN),
        max(1, area.height - 2 * MARGIN),
    )


def _union(a: Rect, b: Rect) -> Rect:
    x, y = min(a.x, b.x), min(a.y, b.y)
    return Rect(x, y, max(a.right, b.right) - x, max(a.bottom, b.bottom) - y)


def _beside(
    anchor: Rect,
    clear: Rect,
    body: Size,
    inner: Rect,
    side: Side,
    *,
    tail: int,
    reach: int,
    slack: int = 0,
    level: bool = True,
    room: int = 0,
    band: tuple[float, float] = SIDE_BAND,
    aim: float = SIDE_AIM,
    look: float = LOOK_AT,
) -> Placement | None:
    """The bubble left or right of the character (``clear`` of it), or None
    without room (``slack`` more pixels of it, if asked). With ``level`` it
    is also None when, pushed inside the screen, the tail can no longer
    point at the body (``anchor``; with ``slack``, not even near either end
    of it)."""
    size = window_size(body, side, tail, room)
    if side is Side.RIGHT:
        x = clear.right + GAP
        if x + size.width + slack > inner.right:
            return None
    else:
        x = clear.x - GAP - size.width
        if x - slack < inner.x:
            return None
    if size.height > inner.height:
        return None
    target = anchor.y + round(anchor.height * look)
    y = target - round(size.height * aim)
    y = min(max(y, inner.y), inner.bottom - size.height)
    lo = round(size.height * band[0])
    hi = round(size.height * band[1])
    tail_y = min(max(target - y, lo), hi)
    # Pushed inside the screen, the tail must still point at the body.
    margin = min(slack, anchor.height // 4)
    if level and not anchor.y + margin <= y + tail_y <= anchor.bottom - margin:
        return None
    return Placement(Point(x, y), side, size, tail_y, reach)


def _vertical_y(clear: Rect, size: Size, side: Side) -> int:
    if side is Side.ABOVE:
        return clear.y - GAP - size.height
    return clear.bottom + GAP


def _vertical_fits(clear: Rect, size: Size, inner: Rect, side: Side) -> bool:
    y = _vertical_y(clear, size, side)
    return inner.y <= y and y + size.height <= inner.bottom


def _vertical(
    anchor: Rect,
    clear: Rect,
    body: Size,
    inner: Rect,
    side: Side,
    *,
    tail: int,
    reach: int,
    room: int = 0,
) -> Placement:
    """The bubble above or below the character (``clear`` of it), pushed
    inside the screen sideways, its tail over or under the body
    (``anchor``). Where it does not fit above (below), it reaches past the
    screen's top (bottom) edge rather than over the character."""
    size = window_size(body, side, tail, room)
    y = _vertical_y(clear, size, side)
    cx = anchor.x + anchor.width // 2
    # It grows towards the middle of the screen.
    share = 0.72 if cx > inner.x + inner.width // 2 else 0.28
    x = round(cx - size.width * share)
    pos = Point(clamp_to_area(Point(x, y), size, inner).x, y)
    lo = min(END_INSET, size.width // 2)
    hi = max(lo, size.width - END_INSET)
    return Placement(pos, side, size, min(max(cx - pos.x, lo), hi), reach)


def place_bubble(
    anchor: Rect,
    body: Size,
    areas: Sequence[Rect],
    *,
    tail: int = TAIL,
    reach: int = 0,
    current: Side | None = None,
    clear: Rect | None = None,
    tail_vertical: int | None = None,
    room: int = 0,
    band: tuple[float, float] = SIDE_BAND,
    aim: float = SIDE_AIM,
    look: float = LOOK_AT,
) -> Placement:
    """Place a bubble whose body (glow included) is ``body`` for a character
    whose body is ``anchor`` (global coordinates). ``areas`` are the screens'
    available areas; the one the character is on is used. ``current`` is the
    side the bubble is on now: left or right is kept while it still works;
    above or below goes back beside the character once there is room, and
    another side beside it is only taken with room to spare (``HYSTERESIS``).
    ``reach`` (part of ``tail``) is the room past the tail's tip for its
    glow. ``clear`` is where the character takes clicks (its body and the
    room it hops into; ``anchor`` and ``clear`` together are used): the
    window never covers it. The tail aims at ``anchor``. ``tail_vertical``
    is the tail's room above or below (by default ``tail``), ``room`` the
    extra room on the far side, ``band`` and ``aim`` where along its side
    the tail may leave a bubble beside the character (fractions of its
    height), ``look`` the height of the body it aims at (a fraction of
    ``anchor``'s height)."""
    clear = anchor if clear is None else _union(anchor, clear)
    vtail = tail if tail_vertical is None else tail_vertical
    if not areas:
        areas = [Rect(anchor.x - 1000, anchor.y - 1000, 2000 + anchor.width, 2000)]
    area = area_for(Point(anchor.x, anchor.y), Size(anchor.width, anchor.height), areas)
    inner = _inner(area)
    cx = anchor.x + anchor.width // 2
    facing = Side.LEFT if cx > area.x + area.width // 2 else Side.RIGHT
    other = Side.RIGHT if facing is Side.LEFT else Side.LEFT
    besides = [facing, other]
    verticals = [Side.ABOVE, Side.BELOW]
    if current is not None:
        order = besides if current.beside else verticals
        order.remove(current)
        order.insert(0, current)

    def beside(spare: bool, level: bool = True) -> Placement | None:
        for side in besides:
            # Kept as it is; moved to only with room to spare.
            slack = HYSTERESIS if spare and current not in (None, side) else 0
            found = _beside(
                anchor,
                clear,
                body,
                inner,
                side,
                tail=tail,
                reach=reach,
                slack=slack,
                level=level,
                room=room,
                band=band,
                aim=aim,
                look=look,
            )
            if found is not None:
                return found
        return None

    found = beside(spare=True)
    if found is not None:
        return found
    for side in verticals:
        if _vertical_fits(clear, window_size(body, side, vtail, room), inner, side):
            return _vertical(anchor, clear, body, inner, side, tail=vtail, reach=reach, room=room)
    # Nothing fits as it should: beside without the room to spare, then
    # beside with the tail not quite level with the body (both still clear
    # of the character and inside the screen), then above or below,
    # wherever there is more room, reaching past the screen's edge.
    found = beside(spare=False) or beside(spare=False, level=False)
    if found is not None:
        return found
    room_above = clear.y - inner.y
    room_below = inner.bottom - clear.bottom
    side = Side.ABOVE if room_above >= room_below else Side.BELOW
    return _vertical(anchor, clear, body, inner, side, tail=vtail, reach=reach, room=room)
