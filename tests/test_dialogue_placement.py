"""Phase 5C.1: the speech bubble's placement stays on screen and flips at edges."""

from __future__ import annotations

import random

from moyena.character.movement import Point, Rect, Size
from moyena.dialogue.placement import GAP, MARGIN, TAIL_INSET, Side, place_bubble

AREA = Rect(0, 24, 1440, 820)  # below a menu bar, above a Dock
BUBBLE = Size(240, 90)
BODY = Size(80, 70)


def body_at(x: int, y: int) -> Rect:
    return Rect(x, y, BODY.width, BODY.height)


def inside(p: Point, size: Size, area: Rect) -> bool:
    return (
        area.x + MARGIN <= p.x
        and p.x + size.width <= area.right - MARGIN
        and area.y + MARGIN <= p.y
        and p.y + size.height <= area.bottom - MARGIN
    )


def test_above_the_head_with_the_tail_on_the_character() -> None:
    anchor = body_at(300, 600)
    pl = place_bubble(anchor, BUBBLE, [AREA])
    assert pl.side is Side.ABOVE
    assert pl.position.y + BUBBLE.height == anchor.y - GAP
    assert pl.position.x + pl.tail_x == anchor.x + anchor.width // 2


def test_it_grows_towards_the_middle_of_the_screen() -> None:
    left = place_bubble(body_at(100, 600), BUBBLE, [AREA])
    right = place_bubble(body_at(1250, 600), BUBBLE, [AREA])
    assert not left.extends_left and left.tail_x < BUBBLE.width / 2
    assert right.extends_left and right.tail_x > BUBBLE.width / 2


def test_it_flips_below_without_room_above() -> None:
    anchor = body_at(600, AREA.y + 10)
    pl = place_bubble(anchor, BUBBLE, [AREA])
    assert pl.side is Side.BELOW
    assert pl.position.y == anchor.bottom + GAP


def test_at_the_very_edges_it_stays_inside_and_the_tail_on_its_edge() -> None:
    for x in (AREA.x, AREA.right - BODY.width):
        anchor = body_at(x, AREA.bottom - BODY.height)
        pl = place_bubble(anchor, BUBBLE, [AREA])
        assert inside(pl.position, BUBBLE, AREA)
        assert TAIL_INSET <= pl.tail_x <= BUBBLE.width - TAIL_INSET


def test_anywhere_on_any_screen_it_stays_inside_that_screen() -> None:
    second = Rect(1440, 0, 1920, 1080)
    rng = random.Random(4)
    for _ in range(2000):
        area = rng.choice([AREA, second])
        x = rng.randint(area.x, area.right - BODY.width)
        y = rng.randint(area.y, area.bottom - BODY.height)
        size = Size(rng.randint(60, 300), rng.randint(40, 160))
        pl = place_bubble(body_at(x, y), size, [AREA, second])
        assert inside(pl.position, size, area), (x, y, size, pl)
        assert 0 <= pl.tail_x <= size.width


def test_without_screen_information_it_still_places_the_bubble() -> None:
    pl = place_bubble(body_at(50, 400), BUBBLE, [])
    assert pl.side is Side.ABOVE
