"""Phase 5C.1 (Mochi Cloud v2): the speech bubble goes beside the character,
on the side facing the middle of the screen, with its tail pointing sideways
at the body; it falls back to the other side, then above, then below, and
always stays on the character's screen."""

from __future__ import annotations

import random

from moyena.character.movement import Point, Rect, Size
from moyena.dialogue.placement import (
    END_INSET,
    GAP,
    HYSTERESIS,
    LOOK_AT,
    MARGIN,
    SIDE_BAND,
    Placement,
    Side,
    place_bubble,
    window_size,
)

AREA = Rect(0, 24, 1440, 820)  # below a menu bar, above a Dock
BUBBLE = Size(400, 130)  # the cloud with its glow, without the tail
BODY = Size(80, 70)
TAIL = 6


def body_at(x: int, y: int) -> Rect:
    return Rect(x, y, BODY.width, BODY.height)


def inside(pl: Placement, area: Rect) -> bool:
    p, size = pl.position, pl.size
    return (
        area.x + MARGIN <= p.x
        and p.x + size.width <= area.right - MARGIN
        and area.y + MARGIN <= p.y
        and p.y + size.height <= area.bottom - MARGIN
    )


def overlaps(pl: Placement, anchor: Rect) -> bool:
    p, size = pl.position, pl.size
    return (
        p.x < anchor.right
        and anchor.x < p.x + size.width
        and p.y < anchor.bottom
        and anchor.y < p.y + size.height
    )


def points_at_the_body(pl: Placement, anchor: Rect) -> bool:
    tip = pl.tip
    if pl.side.beside:
        return anchor.y <= tip.y <= anchor.bottom
    return anchor.x <= tip.x <= anchor.right


def test_on_the_right_half_it_sits_left_of_the_character() -> None:
    anchor = body_at(1000, 600)
    pl = place_bubble(anchor, BUBBLE, [AREA], tail=TAIL)
    assert pl.side is Side.LEFT and pl.extends_left
    assert pl.size == Size(BUBBLE.width + TAIL, BUBBLE.height)
    assert pl.position.x + pl.size.width == anchor.x - GAP  # the tail's edge beside it
    assert pl.tail_x == pl.size.width  # the tail on the bubble's right edge
    # Level with the upper half of the body, aimed where it looks.
    assert pl.tip.y == anchor.y + round(anchor.height * LOOK_AT)
    assert points_at_the_body(pl, anchor)


def test_on_the_left_half_it_sits_right_of_the_character() -> None:
    anchor = body_at(200, 600)
    pl = place_bubble(anchor, BUBBLE, [AREA], tail=TAIL)
    assert pl.side is Side.RIGHT and not pl.extends_left
    assert pl.position.x == anchor.right + GAP
    assert pl.tail_x == 0  # the tail on the bubble's left edge
    assert pl.tip.y == anchor.y + round(anchor.height * LOOK_AT)
    assert points_at_the_body(pl, anchor)


def test_without_room_on_its_side_it_takes_the_other_one() -> None:
    # The side facing the middle always has the most room, so the other side
    # is needed when the bubble keeps the side it had (``current``) and that
    # one runs out: at the right edge there is no room right of the character.
    anchor = body_at(AREA.right - BODY.width - 10, 600)
    pl = place_bubble(anchor, BUBBLE, [AREA], tail=TAIL, current=Side.RIGHT)
    assert pl.side is Side.LEFT
    assert inside(pl, AREA) and points_at_the_body(pl, anchor)
    anchor = body_at(AREA.x + 10, 600)
    pl = place_bubble(anchor, BUBBLE, [AREA], tail=TAIL, current=Side.LEFT)
    assert pl.side is Side.RIGHT
    assert inside(pl, AREA) and points_at_the_body(pl, anchor)


def test_without_room_either_side_it_goes_above_then_below() -> None:
    area = Rect(0, 24, 560, 820)  # too narrow for the bubble beside the character
    anchor = body_at(240, 600)
    pl = place_bubble(anchor, BUBBLE, [area], tail=TAIL)
    assert pl.side is Side.ABOVE
    assert pl.size == Size(BUBBLE.width, BUBBLE.height + TAIL)
    assert pl.position.y + pl.size.height == anchor.y - GAP
    assert pl.tail_y == pl.size.height and points_at_the_body(pl, anchor)
    top = body_at(240, area.y + 20)  # and no room above either
    pl = place_bubble(top, BUBBLE, [area], tail=TAIL)
    assert pl.side is Side.BELOW
    assert pl.position.y == top.bottom + GAP
    assert pl.tail_y == 0 and points_at_the_body(pl, top)


def test_when_nothing_fits_it_keeps_clear_of_the_character() -> None:
    # A tiny screen: no room beside, above or below. It goes where there is
    # more room, inside the screen sideways, and would rather reach a little
    # past the screen's edge than over the character.
    area = Rect(0, 0, 420, 220)
    for y, side in ((140, Side.ABOVE), (10, Side.BELOW)):
        anchor = body_at(170, y)
        pl = place_bubble(anchor, BUBBLE, [area], tail=TAIL)
        assert pl.side is side
        assert area.x + MARGIN <= pl.position.x
        assert pl.position.x + pl.size.width <= area.right - MARGIN
        assert not overlaps(pl, anchor)
        if side is Side.ABOVE:
            assert pl.position.y + pl.size.height == anchor.y - GAP
        else:
            assert pl.position.y == anchor.bottom + GAP
        assert points_at_the_body(pl, anchor)


def test_when_nothing_fits_beside_with_the_tail_off_level_beats_covering_it() -> None:
    # Room beside, but the screen is so low the tail cannot be level with
    # the body: it still goes beside (clear of the character, inside the
    # screen), not above or below over the character.
    area = Rect(0, 0, 1000, 150)
    anchor = Rect(100, 0, 80, 40)
    pl = place_bubble(anchor, BUBBLE, [area], tail=TAIL)
    assert pl.side is Side.RIGHT
    assert inside(pl, area) and not overlaps(pl, anchor)


def test_near_the_top_or_bottom_it_slides_but_the_tail_still_points_at_the_body() -> None:
    for y in (AREA.y, AREA.y + 5, AREA.bottom - BODY.height, AREA.bottom - BODY.height - 3):
        anchor = body_at(1100, y)
        pl = place_bubble(anchor, BUBBLE, [AREA], tail=TAIL)
        assert pl.side is Side.LEFT
        assert inside(pl, AREA)
        assert points_at_the_body(pl, anchor)
        lo, hi = (round(BUBBLE.height * f) for f in SIDE_BAND)
        assert lo <= pl.tail <= hi  # out of the round end, never a corner


def test_above_and_below_the_tail_keeps_off_the_ends() -> None:
    area = Rect(0, 24, 470, 820)  # too narrow for the bubble beside the character
    for x in (area.x, area.right - BODY.width, 200):
        pl = place_bubble(body_at(x, 600), BUBBLE, [area], tail=TAIL)
        assert not pl.side.beside
        assert END_INSET <= pl.tail <= pl.size.width - END_INSET
        assert inside(pl, area)


def test_it_keeps_its_side_while_that_still_works() -> None:
    # The character rolls from the right half to the left half: the bubble
    # stays on the left of it while there is room, then gives way.
    first = place_bubble(body_at(900, 600), BUBBLE, [AREA], tail=TAIL)
    assert first.side is Side.LEFT
    moved = place_bubble(body_at(600, 600), BUBBLE, [AREA], tail=TAIL, current=first.side)
    assert moved.side is Side.LEFT
    fresh = place_bubble(body_at(600, 600), BUBBLE, [AREA], tail=TAIL)
    assert fresh.side is Side.RIGHT  # facing the middle, without a current side
    edge = place_bubble(body_at(200, 600), BUBBLE, [AREA], tail=TAIL, current=Side.LEFT)
    assert edge.side is Side.RIGHT  # no room left any more


def test_above_or_below_goes_back_beside_once_there_is_room() -> None:
    # Above and below are only a way out: unlike left and right, they are
    # not kept once the character has room beside it again.
    area = Rect(0, 24, 900, 820)
    bubble = Size(420, 130)  # too wide beside a character in the middle
    pl = place_bubble(body_at(400, 600), bubble, [area], tail=TAIL)
    assert pl.side is Side.ABOVE
    pl = place_bubble(body_at(400, 60), bubble, [area], tail=TAIL, current=pl.side)
    assert pl.side is Side.BELOW  # no room above any more
    pl = place_bubble(body_at(60, 60), bubble, [area], tail=TAIL, current=pl.side)
    assert pl.side is Side.RIGHT
    pl = place_bubble(body_at(60, 600), bubble, [area], tail=TAIL, current=Side.ABOVE)
    assert pl.side is Side.RIGHT


def test_room_past_the_tip_keeps_the_window_off_the_character() -> None:
    # ``reach`` is room for the glow past the tail's tip, inside the window:
    # the window still stops GAP short of the character's body (a window of
    # its own, whose clicks it must not take), the tip ends ``reach``
    # further from it.
    reach = 5
    narrow = Rect(0, 24, 470, 820)
    cases = (
        (body_at(1000, 600), AREA, Side.LEFT),
        (body_at(300, 600), AREA, Side.RIGHT),
        (body_at(200, 600), narrow, Side.ABOVE),
        (body_at(200, 40), narrow, Side.BELOW),
    )
    for anchor, area, side in cases:
        plain = place_bubble(anchor, BUBBLE, [area], tail=TAIL)
        pl = place_bubble(anchor, BUBBLE, [area], tail=TAIL + reach, reach=reach)
        assert plain.side is pl.side is side
        assert pl.size == window_size(BUBBLE, side, TAIL + reach)
        if side is Side.LEFT:
            assert pl.position.x + pl.size.width == anchor.x - GAP
            assert pl.tip.x == anchor.x - GAP - reach
        elif side is Side.RIGHT:
            assert pl.position.x == anchor.right + GAP
            assert pl.tip.x == anchor.right + GAP + reach
        elif side is Side.ABOVE:
            assert pl.position.y + pl.size.height == anchor.y - GAP
            assert pl.tip.y == anchor.y - GAP - reach
        else:
            assert pl.position.y == anchor.bottom + GAP
            assert pl.tip.y == anchor.bottom + GAP + reach
        assert not overlaps(pl, anchor)
        assert points_at_the_body(pl, anchor)
        assert inside(pl, area)


def test_the_window_never_covers_the_characters_body() -> None:
    # Many characters, screens and bubbles, from every side the bubble may
    # be on now: the bubble's window and the character's body never share a
    # pixel, after being pushed inside the screen too.
    rng = random.Random(11)
    screens = (
        Rect(0, 24, 1440, 820),
        Rect(0, 25, 1280, 775),
        Rect(0, 0, 800, 600),
        Rect(0, 24, 470, 820),
        Rect(0, 0, 420, 220),
        Rect(0, 0, 1000, 150),
        Rect(-1920, -200, 1920, 1080),
    )
    for _ in range(6000):
        area = rng.choice(screens)
        body = Size(rng.randint(120, 460), rng.randint(60, 200))
        size = Size(rng.randint(30, 140), rng.randint(30, 140))
        x = rng.randint(area.x - size.width // 2, area.right - size.width // 2)
        y = rng.randint(area.y - size.height // 2, area.bottom - size.height // 2)
        anchor = Rect(x, y, size.width, size.height)
        reach = rng.choice([0, 3, 5, 12])
        current = rng.choice([None, *Side])
        pl = place_bubble(anchor, body, [area], tail=TAIL + reach, reach=reach, current=current)
        assert not overlaps(pl, anchor), (area, anchor, body, current, pl)
        assert pl.size == window_size(body, pl.side, TAIL + reach)


JITTER = (-3, 0, 3, 1, -2, 2, -1)  # the character shaking by up to 3 px


def jitter_changes(start: Point, bubble: Size, area: Rect, *, along: str) -> list[Side]:
    """The sides the bubble takes as the character shakes around ``start``,
    each one placed knowing the last."""
    side: Side | None = None
    sides: list[Side] = []
    for step in range(70):
        d = JITTER[step % len(JITTER)] if step else 0
        x, y = (start.x + d, start.y) if along == "x" else (start.x, max(area.y, start.y + d))
        side = place_bubble(body_at(x, y), bubble, [area], tail=12, reach=5, current=side).side
        if not sides or sides[-1] is not side:
            sides.append(side)
    return sides


def test_jitter_at_the_edge_of_the_room_beside_does_not_flip_it() -> None:
    # A check-in on an 800 x 600 screen, the character near the middle where
    # the room beside it runs out: shaking by 3 px makes the bubble change
    # side at most once, never back and forth between beside and above.
    area = Rect(0, 0, 800, 600)
    for width in (330, 340, 352, 360, 380):
        bubble = Size(width, 169)
        lone = [
            place_bubble(body_at(x, 300), bubble, [area], tail=12, reach=5).side
            for x in range(200, 600)
        ]
        edges = [200 + i for i in range(1, len(lone)) if lone[i] is not lone[i - 1]]
        assert edges, width
        for edge in edges:
            for start in range(edge - 4, edge + 5):
                sides = jitter_changes(Point(start, 300), bubble, area, along="x")
                assert len(sides) <= 2, (width, start, sides)


def test_jitter_at_the_top_of_the_screen_does_not_flip_it() -> None:
    # Near the top the bubble beside the character is pushed down until its
    # tail no longer reaches the body; shaking there does not flip it either.
    area = Rect(0, 0, 800, 600)
    for y0 in range(0, 60):
        sides = jitter_changes(Point(380, y0), Size(340, 240), area, along="y")
        assert len(sides) <= 2, (y0, sides)


def test_from_above_or_below_it_goes_back_beside_once_there_is_clearly_room() -> None:
    area = Rect(0, 0, 800, 600)
    bubble = Size(360, 169)
    x = next(
        x
        for x in range(200, 600)
        if place_bubble(body_at(x, 300), bubble, [area], tail=12, reach=5).side is Side.ABOVE
    )
    above = place_bubble(body_at(x, 300), bubble, [area], tail=12, reach=5)
    assert above.side is Side.ABOVE
    # Just back inside the room beside it: not yet (no room to spare).
    pl = place_bubble(body_at(x - 3, 300), bubble, [area], tail=12, reach=5, current=Side.ABOVE)
    assert pl.side is Side.ABOVE
    # Clearly in a roomy spot: beside again, never stuck above or below.
    pl = place_bubble(
        body_at(x - HYSTERESIS - 1, 300), bubble, [area], tail=12, reach=5, current=Side.ABOVE
    )
    assert pl.side is Side.RIGHT
    for current in (Side.ABOVE, Side.BELOW):
        pl = place_bubble(body_at(60, 300), bubble, [area], tail=12, reach=5, current=current)
        assert pl.side is Side.RIGHT
        pl = place_bubble(body_at(660, 300), bubble, [area], tail=12, reach=5, current=current)
        assert pl.side is Side.LEFT


def test_on_a_second_screen_it_uses_that_screen() -> None:
    second = Rect(1440, 0, 1920, 1080)
    near_left = body_at(1450, 500)  # the second screen's left edge
    pl = place_bubble(near_left, BUBBLE, [AREA, second], tail=TAIL)
    assert pl.side is Side.RIGHT and inside(pl, second)
    near_right = body_at(second.right - 90, 500)
    pl = place_bubble(near_right, BUBBLE, [AREA, second], tail=TAIL)
    assert pl.side is Side.LEFT and inside(pl, second)


def test_anywhere_on_any_screen_it_stays_inside_and_points_at_the_body() -> None:
    second = Rect(1440, 0, 1920, 1080)
    rng = random.Random(4)
    for _ in range(3000):
        area = rng.choice([AREA, second])
        x = rng.randint(area.x, area.right - BODY.width)
        y = rng.randint(area.y, area.bottom - BODY.height)
        body = Size(rng.randint(120, 460), rng.randint(60, 170))
        anchor = body_at(x, y)
        current = rng.choice([None, *Side])
        reach = rng.choice([0, 12])
        tail = TAIL + reach
        pl = place_bubble(anchor, body, [AREA, second], tail=tail, reach=reach, current=current)
        assert pl.size == window_size(body, pl.side, tail)
        assert inside(pl, area), (x, y, body, pl)
        assert 0 <= pl.tail_x <= pl.size.width and 0 <= pl.tail_y <= pl.size.height
        if pl.side.beside:
            assert points_at_the_body(pl, anchor), (x, y, body, pl)


def test_without_screen_information_it_still_places_the_bubble() -> None:
    pl = place_bubble(body_at(50, 400), BUBBLE, [])
    assert pl.side.beside
    assert pl.tip == Point(pl.position.x + pl.tail_x, pl.position.y + pl.tail_y)


# -- clear of where the character takes clicks (its body and its hop room) ----------------

HOP = 18  # the room above the body the character hops into (0.15 x a 120 px window)


def hop_area(anchor: Rect) -> Rect:
    """The body and the hop room above it, as ``CharacterRenderer.hit_rect``."""
    return Rect(anchor.x, anchor.y - HOP, anchor.width, anchor.height + HOP)


def test_above_it_leaves_the_hop_room_free() -> None:
    # On a Mac the bubble's window took the clicks on the band above the
    # body that the character hops into: placed above, the window now ends
    # GAP above that band, and the tail still points down at the body.
    area = Rect(0, 24, 560, 820)  # too narrow beside: above
    reach = 5
    anchor = body_at(240, 600)
    clear = hop_area(anchor)
    pl = place_bubble(anchor, BUBBLE, [area], tail=TAIL + reach, reach=reach, clear=clear)
    assert pl.side is Side.ABOVE
    assert pl.position.y + pl.size.height == clear.y - GAP
    assert pl.tip.y == anchor.y - HOP - GAP - reach  # a little higher over the body
    assert not overlaps(pl, clear)
    assert points_at_the_body(pl, anchor)
    # Without the hop room it would have covered the band (the Mac's finding).
    old = place_bubble(anchor, BUBBLE, [area], tail=TAIL + reach, reach=reach)
    assert overlaps(old, clear)


def test_beside_and_below_the_hop_room_changes_nothing_but_the_room() -> None:
    # The hop room is above the body, as wide as it: beside the character
    # the bubble is where it was, aimed at the body; below too. Room above
    # counts from the top of the hop room.
    reach = 5
    narrow = Rect(0, 24, 470, 820)
    for anchor, area in ((body_at(1000, 600), AREA), (body_at(300, 600), AREA)):
        plain = place_bubble(anchor, BUBBLE, [area], tail=TAIL + reach, reach=reach)
        clear = place_bubble(
            anchor, BUBBLE, [area], tail=TAIL + reach, reach=reach, clear=hop_area(anchor)
        )
        assert plain == clear and clear.side.beside
    top = body_at(200, 40)
    pl = place_bubble(top, BUBBLE, [narrow], tail=TAIL + reach, reach=reach, clear=hop_area(top))
    assert pl.side is Side.BELOW and pl.position.y == top.bottom + GAP
    # Room above for the body, but not for the body and its hop room: below.
    size = window_size(BUBBLE, Side.ABOVE, TAIL + reach)
    y = narrow.y + MARGIN + size.height + GAP + HOP // 2
    anchor = body_at(200, y)
    assert place_bubble(anchor, BUBBLE, [narrow], tail=TAIL + reach, reach=reach).side is Side.ABOVE
    pl = place_bubble(
        anchor, BUBBLE, [narrow], tail=TAIL + reach, reach=reach, clear=hop_area(anchor)
    )
    assert pl.side is Side.BELOW and not overlaps(pl, hop_area(anchor))


def test_the_window_never_covers_where_the_character_takes_clicks() -> None:
    # As the sweep above, with the hop room: the window and the character's
    # whole click area never share a pixel.
    rng = random.Random(23)
    screens = (
        Rect(0, 24, 1440, 820),
        Rect(0, 0, 800, 600),
        Rect(0, 24, 470, 820),
        Rect(0, 0, 420, 220),
        Rect(0, 0, 1000, 150),
    )
    for _ in range(6000):
        area = rng.choice(screens)
        body = Size(rng.randint(120, 460), rng.randint(60, 200))
        size = Size(rng.randint(30, 140), rng.randint(30, 140))
        x = rng.randint(area.x - size.width // 2, area.right - size.width // 2)
        y = rng.randint(area.y - size.height // 2, area.bottom - size.height // 2)
        anchor = Rect(x, y, size.width, size.height)
        clear = Rect(x, y - rng.randint(0, 30), size.width, size.height + 30)
        reach = rng.choice([0, 5, 12])
        current = rng.choice([None, *Side])
        pl = place_bubble(
            anchor, body, [area], tail=TAIL + reach, reach=reach, current=current, clear=clear
        )
        hit = Rect(x, clear.y, size.width, max(clear.bottom, anchor.bottom) - clear.y)
        assert not overlaps(pl, hit), (area, anchor, clear, body, current, pl)
        assert pl.size == window_size(body, pl.side, TAIL + reach)
