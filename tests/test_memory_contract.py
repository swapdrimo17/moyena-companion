"""The memory contract: the port while memory is off, the settings, the clock."""

from __future__ import annotations

import dataclasses
import subprocess
import sys
import typing
from pathlib import Path

import pytest

from moyena.memory import contract
from moyena.memory.clock import WallAnchor, local_hour, memory_day, span
from moyena.memory.contract import (
    Category,
    CountsQuery,
    ForgetEverything,
    MemoryPort,
    MemorySettings,
    MemoryState,
    NullMemory,
    PreferenceKey,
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


# -- No value of the contract prints an app, a stated value or a row --------------------------

# The string fields that may be printed: each holds a word from a closed list,
# a day or a table's name. A string field that is not here must be left out
# of the repr; a new one fails this test until it is put on one side.
PRINTED_WORDS = {
    "subject_kind",
    "attribute",
    "source",
    "topic",
    "setting",
    "kind",
    "started_by",
    "reply",
    "mode",
    "moment",
    "line_id",
    "app_category",
    "start_kind",
    "end_reason",
    "day",
    "since_day",
    "table",
}
CANARY = "com.example.zzcanary"


def _contract_dataclasses() -> list[type]:
    return [
        value
        for value in vars(contract).values()
        if isinstance(value, type)
        and dataclasses.is_dataclass(value)
        and value.__module__ == contract.__name__
    ]


def _filled(cls: type) -> object:
    """An instance with the canary in every field that could hold an app, a
    value or a row, and a plain word or number in the others."""
    hints = typing.get_type_hints(cls)
    values: dict[str, object] = {}
    for item in dataclasses.fields(cls):
        hint = hints[item.name]
        if item.name == "rows":
            values[item.name] = ({"bundle_id": CANARY, "value": "zzcanary"},)
        elif str in typing.get_args(hint) or hint is str:
            values[item.name] = "word" if item.name in PRINTED_WORDS else CANARY
        else:
            values[item.name] = 60  # a number that every field of a number takes
    return cls(**values)


def test_no_value_of_the_contract_prints_an_app_a_stated_value_or_a_row() -> None:
    classes = _contract_dataclasses()
    names = {cls.__name__ for cls in classes}
    assert {
        "StintFinished",
        "PreferenceStated",
        "SettingChanged",
        "AnswerRecorded",
        "PreferenceKey",
        "QueryResult",
        "ForgetApp",
        "PrivateTime",
        "MemorySettings",
    } <= names and len(classes) >= 25
    hidden: dict[str, set[str]] = {}
    for cls in classes:
        value = _filled(cls)
        text = repr(value) + str(value) + f"{value}" + repr([value]) + repr({"held": value})
        assert "zzcanary" not in text.lower(), cls.__name__
        assert cls.__name__ in text  # still says what it is
        for item in dataclasses.fields(cls):
            if not item.repr:
                hidden.setdefault(cls.__name__, set()).add(item.name)
    assert hidden == {
        "PreferenceStated": {"value", "bundle_id"},
        "SettingChanged": {"new_value", "old_value", "bundle_id"},
        "AnswerRecorded": {"bundle_id"},
        "StintFinished": {"bundle_id"},
        "PreferenceKey": {"bundle_id"},
        "ForgetApp": {"bundle_id"},
        "QueryResult": {"rows"},
    }


def test_hiding_a_field_from_the_repr_changes_nothing_else() -> None:
    one = StintFinished(span(NOON_UTC, NOON_UTC + 60, -300), CANARY, "code", 60)
    other = StintFinished(span(NOON_UTC, NOON_UTC + 60, -300), "com.example.other", "code", 60)
    assert one != other and one.bundle_id == CANARY and hash(one) != hash(other)
    key = PreferenceKey("app", "frequency", bundle_id=CANARY)
    assert key != PreferenceKey("app", "frequency", bundle_id="com.example.other")
    assert {key: "less"}[PreferenceKey("app", "frequency", None, CANARY)] == "less"
    result = QueryResult(3, ({"bundle_id": CANARY},))
    assert result != QueryResult(3) and result.rows[0]["bundle_id"] == CANARY
    assert repr(result) == "QueryResult(generation=3, ok=True, complete=True)"
