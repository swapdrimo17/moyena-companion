"""The memory contract: the port while memory is off, the settings, the clock."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from moyena.memory.clock import WallAnchor, local_hour, memory_day, span
from moyena.memory.contract import (
    Category,
    CountsQuery,
    ForgetEverything,
    MemoryPort,
    MemorySettings,
    MemoryState,
    NullMemory,
    QueryResult,
    SittingUpdate,
    StintFinished,
    category_of,
)

NOON_UTC = 1_797_422_400  # 2026-12-16 12:00:00 UTC


def test_memory_is_off_by_default_and_app_memory_is_a_choice_of_its_own() -> None:
    settings = MemorySettings()
    assert not settings.enabled
    assert not any(settings.allows(c) for c in Category)
    on = MemorySettings(enabled=True)
    assert on.allows(Category.ANSWERS)
    assert on.allows(Category.ACTIVITY)
    assert not on.allows(Category.APPS)


@pytest.mark.parametrize("days", [0, 14, 29, 366])
def test_retention_is_thirty_to_three_hundred_and_sixty_five_days(days: int) -> None:
    with pytest.raises(ValueError):
        MemorySettings(retain_answers_days=days)


def test_the_port_while_memory_is_off_does_nothing_and_says_so(tmp_path: Path) -> None:
    port: MemoryPort = NullMemory()
    assert port.state is MemoryState.OFF
    assert port.preferences_loaded
    assert port.stated_preferences == {}
    got: list[QueryResult] = []
    port.query(CountsQuery(), got.append)
    assert [r.ok for r in got] == [False]
    done: list[bool] = []
    port.forget(ForgetEverything(), done.append)
    port.export(tmp_path / "out.json", done.append)
    assert done == [True, False]
    assert list(tmp_path.iterdir()) == []


def test_the_contract_does_not_bring_in_sqlite_or_qt() -> None:
    code = (
        "import sys; import moyena.memory.contract, moyena.memory.clock; "
        "heavy = ('sqlite3', '_sqlite3', 'PySide6'); "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in heavy))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_the_memory_day_starts_at_four_in_the_morning() -> None:
    eastern = -300
    assert memory_day(NOON_UTC, eastern) == "2026-12-16"
    three_am = NOON_UTC - 12 * 3600 + 3 * 3600 + 5 * 3600  # 03:00 local on the 16th
    assert local_hour(three_am, eastern) == 3
    assert memory_day(three_am, eastern) == "2026-12-15"
    assert memory_day(three_am + 3600, eastern) == "2026-12-16"


def test_a_span_is_whole_seconds_and_never_ends_before_it_starts() -> None:
    got = span(NOON_UTC + 0.4, NOON_UTC + 0.2, -300)
    assert (got.from_at, got.to_at, got.day) == (NOON_UTC, NOON_UTC, "2026-12-16")


def test_a_time_before_a_sleep_is_dated_before_the_sleep() -> None:
    """Monotonic time stops in sleep. A stint that ended at monotonic 100,
    emitted after an eight-hour sleep, is dated by the pair taken before it."""
    anchor = WallAnchor()
    assert anchor.wall(5.0) is None
    for second in range(0, 101):
        anchor.note(float(second), 1000.0 + second)
    anchor.note(101.0, 1000.0 + 101 + 8 * 3600)  # the first sample after the wake
    assert anchor.wall(100.0) == pytest.approx(1100.0)
    assert anchor.wall(101.5) == pytest.approx(1000.0 + 101.5 + 8 * 3600)


def test_events_fall_under_the_users_choices() -> None:
    at = span(NOON_UTC, NOON_UTC + 90, -300)
    assert category_of(StintFinished(at, "com.example.editor", "coding", 90)) is Category.APPS
    assert category_of(SittingUpdate(at, 1, 90, "return", "open")) is Category.ACTIVITY
