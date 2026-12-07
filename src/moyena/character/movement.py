"""Pure screen geometry for placing the character. No Qt imports.

All values are in Qt logical (device-independent) pixels, so the same maths
works on Retina and non-Retina screens.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Point:
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class Size:
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def contains(self, p: Point) -> bool:
        return self.x <= p.x < self.right and self.y <= p.y < self.bottom

    def distance_sq(self, p: Point) -> int:
        """Squared distance from ``p`` to the nearest point of this rect."""
        dx = max(self.x - p.x, 0, p.x - (self.right - 1))
        dy = max(self.y - p.y, 0, p.y - (self.bottom - 1))
        return dx * dx + dy * dy


def clamp_to_area(pos: Point, size: Size, area: Rect) -> Point:
    """Keep a window of ``size`` at ``pos`` fully inside ``area``.

    If the window is larger than the area it is pinned to the area's top-left.
    """
    max_x = max(area.x, area.right - size.width)
    max_y = max(area.y, area.bottom - size.height)
    return Point(min(max(pos.x, area.x), max_x), min(max(pos.y, area.y), max_y))


def area_for(pos: Point, size: Size, areas: Sequence[Rect]) -> Rect:
    """Pick the screen area that holds the window's centre, else the nearest."""
    if not areas:
        raise ValueError("at least one screen area is required")
    centre = Point(pos.x + size.width // 2, pos.y + size.height // 2)
    for area in areas:
        if area.contains(centre):
            return area
    return min(areas, key=lambda a: a.distance_sq(centre))


def constrain(pos: Point, size: Size, areas: Sequence[Rect]) -> Point:
    """Clamp ``pos`` into whichever available screen area suits it best."""
    return clamp_to_area(pos, size, area_for(pos, size, areas))


def default_position(size: Size, primary: Rect, margin: int = 24) -> Point:
    """Bottom-right corner of the primary screen's available area."""
    return clamp_to_area(
        Point(primary.right - size.width - margin, primary.bottom - size.height - margin),
        size,
        primary,
    )


def restore_position(
    saved: Point | None, size: Size, areas: Sequence[Rect], primary: Rect
) -> Point:
    """Return a valid on-screen position for a saved one, or the default."""
    if saved is None:
        return default_position(size, primary)
    return constrain(saved, size, areas)
