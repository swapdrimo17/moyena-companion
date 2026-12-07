from __future__ import annotations

import pytest

from moyena.character.movement import (
    Point,
    Rect,
    Size,
    area_for,
    clamp_to_area,
    constrain,
    default_position,
    restore_position,
)

SIZE = Size(102, 120)
# Primary 1440x900 with a 25 px menu bar; second screen to the right, offset down.
PRIMARY = Rect(0, 25, 1440, 875)
SECOND = Rect(1440, 200, 1920, 1080)
AREAS = [PRIMARY, SECOND]


@pytest.mark.parametrize(
    ("pos", "expected"),
    [
        (Point(100, 100), Point(100, 100)),
        (Point(-50, 100), Point(0, 100)),
        (Point(100, 0), Point(100, 25)),  # under the menu bar
        (Point(1400, 100), Point(1338, 100)),
        (Point(100, 890), Point(100, 780)),
        (Point(5000, 5000), Point(1338, 780)),
    ],
)
def test_clamp_to_area(pos: Point, expected: Point) -> None:
    assert clamp_to_area(pos, SIZE, PRIMARY) == expected


def test_window_larger_than_area_pins_top_left() -> None:
    assert clamp_to_area(Point(50, 50), Size(500, 500), Rect(0, 0, 100, 100)) == Point(0, 0)


def test_area_for_uses_centre() -> None:
    assert area_for(Point(1400, 300), SIZE, AREAS) is SECOND  # centre at x=1451
    assert area_for(Point(1300, 300), SIZE, AREAS) is PRIMARY


def test_area_for_off_screen_picks_nearest() -> None:
    assert area_for(Point(4000, 500), SIZE, AREAS) is SECOND
    assert area_for(Point(-900, -900), SIZE, AREAS) is PRIMARY


def test_area_for_requires_areas() -> None:
    with pytest.raises(ValueError):
        area_for(Point(0, 0), SIZE, [])


def test_constrain_into_second_screen_gap() -> None:
    # Centre is right of the primary but above the second screen's top edge.
    assert constrain(Point(1500, 50), SIZE, AREAS) == Point(1500, 200)


def test_default_position_bottom_right_with_margin() -> None:
    assert default_position(SIZE, PRIMARY) == Point(1440 - 102 - 24, 900 - 120 - 24)


def test_restore_position() -> None:
    assert restore_position(None, SIZE, AREAS, PRIMARY) == default_position(SIZE, PRIMARY)
    assert restore_position(Point(2000, 400), SIZE, AREAS, PRIMARY) == Point(2000, 400)
    # Saved on a monitor that is now disconnected: pulled back onto the nearest screen.
    assert restore_position(Point(2000, 400), SIZE, [PRIMARY], PRIMARY) == Point(1338, 400)
