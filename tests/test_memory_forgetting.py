"""Forgetting: every scope deletes exactly its scope, a delete survives a
kill, and nothing that was forgotten comes back from the queue, from a batch
the writer already holds, or after the file is opened again.

Every test runs the real service and the real memory thread on a real
SQLite file in ``tmp_path``.
"""

from __future__ import annotations

import os
import random
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from moyena.memory import forgetting as fg
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryEvent,
    MemorySettings,
    MemoryState,
    PreferenceKey,
    StintFinished,
)
from tests.memory_rig import (
    ALL_ON,
    DAY,
    DAY_S,
    HOUR_S,
    NOON,
    OFFSET,
    Clock,
    Hook,
    Rig,
    X,
    Y,
    answer,
    at,
    count,
    everything,
    preference,
    rows,
    running,
    setting,
    sitting,
    stint,
    table,
)

YESTERDAY = "2026-12-15"
MEMORY_OFF = MemorySettings(enabled=False)
BEFORE = "2026-12-14"
LATER = NOON + 6 * HOUR_S  # the clock while the tests run: 18:00 on the 16th
Tables = dict[str, list[tuple[object, ...]]]


def fill(rig: Rig) -> None:
    """Three days of everything: sittings with stints of two apps, answers,
    stated preferences, changed settings and the older reply counts."""
    submit = rig.service.submit
    for n, start in enumerate((NOON - 2 * DAY_S, NOON - DAY_S, NOON), start=1):
        submit(sitting(n, start, 3000, active=2800))
        submit(stint(Y, start, 1200, active=1100, sitting_key=n))
        submit(stint(X, start + 1200, 900, active=880, sitting_key=n))
        submit(stint(Y, start + 2100, 40, sitting_key=n))
        submit(stint(X, start + 2140, 30, sitting_key=n))
        rig.flush()
        submit(answer(start + 600, thread_id=n, sitting_key=n, bundle_id=Y, app_category="code"))
        submit(
            answer(start + 1500, thread_id=10 + n, sitting_key=n, bundle_id=X, app_category="code")
        )
        submit(setting(start + 700, f"mode_{n}"))
        rig.settle()
    submit(preference(NOON - 2 * DAY_S + 5, "never", topic="break"))
    submit(preference(NOON - DAY_S + 5, "less", topic=None))
    submit(preference(NOON + 5, "never", topic=None, bundle_id=X))
    submit(preference(NOON + 6, "more", topic=None, bundle_id=Y))
    done: list[bool] = []
    rig.service.import_legacy_counts(
        [("break", "accepted", 3), ("chat", "declined", 1)], done.append
    )
    rig.poster.until(lambda: bool(done))
    rig.settle()


@pytest.fixture
def full(tmp_path: Path) -> Iterator[Rig]:
    with running(tmp_path / "memory", ALL_ON, clock=Clock(LATER)) as rig:
        fill(rig)
        yield rig


Row = tuple[object, ...]


def kept(before: Tables, name: str, keep: Callable[[Row], bool]) -> list[Row]:
    return [row for row in before[name] if keep(row)]


def not_on(day: str, column: int) -> Callable[[Row], bool]:
    return lambda row: row[column] != day


def test_the_file_under_test_holds_rows_in_every_table(full: Rig) -> None:
    before = everything(full.file, without=())
    assert all(before[name] for name in before), [n for n in before if not before[n]]
    assert len(before["sitting"]) == 3 and len(before["app_stint"]) == 6
    assert len(before["interaction"]) == 6 and len(before["preference"]) == 4
    assert len(before["sitting_app"]) == 6 and len(before["day_app"]) == 6


def test_forgetting_a_day_deletes_that_day_and_nothing_else(full: Rig) -> None:
    before = everything(full.file)
    assert full.forget(ForgetDay(YESTERDAY))
    after = everything(full.file)
    for name, day_at in (
        ("app_stint", 3),
        ("interaction", 1),
        ("preference_event", 1),
        ("day_summary", 0),
        ("day_hour", 0),
        ("day_app", 0),
        ("hour_app", 0),
    ):
        assert after[name] == kept(before, name, not_on(YESTERDAY, day_at)), name
    assert after["sitting"] == kept(before, "sitting", not_on(YESTERDAY, 1))
    assert after["sitting_app"] == kept(before, "sitting_app", lambda row: row[0] != 2)
    for name in ("app", "preference", "legacy_reply_count"):
        assert after[name] == before[name], name
    assert len(full.service.stated_preferences) == 4  # what was stated stays in force


def test_forgetting_a_range_deletes_what_was_observed_in_it(full: Rig) -> None:
    start = NOON - DAY_S
    before = everything(full.file)
    # From 12:05 to 12:30 yesterday: one answer, one setting change and the
    # second stint lie in it; the sitting and the first stint reach out of it.
    assert full.forget(ForgetRange(start + 300, start + 1800))
    after = everything(full.file)

    def outside(row: Row) -> bool:
        moment = row[2]
        assert isinstance(moment, int)
        return not start + 300 <= moment <= start + 1800

    assert after["interaction"] == kept(before, "interaction", outside)
    assert len(after["interaction"]) == len(before["interaction"]) - 2
    assert after["preference_event"] == kept(before, "preference_event", outside)
    # No sitting and no stint overlaps the range any more: each kept the
    # longer part outside it, and its seconds in proportion.
    for name, first in (("sitting", 2), ("app_stint", 4)):
        for row in after[name]:
            begins, ends = row[first], row[first + 1]
            assert isinstance(begins, int) and isinstance(ends, int)
            assert ends <= start + 300 or begins >= start + 1801, name
    cut = [row for row in after["sitting"] if row[0] == 2]
    assert cut == [
        (2, YESTERDAY, start + 1801, start + 3000, OFFSET, 2800 * 1199 // 3000, "return", "idle")
    ]
    # The hourly figures of the hour it touched are gone; other days are whole.
    assert [row for row in after["day_hour"] if row[0] == YESTERDAY] == []
    assert [row for row in after["hour_app"] if row[0] == YESTERDAY] == []
    for name, day_at in (
        ("day_hour", 0),
        ("hour_app", 0),
        ("day_app", 0),
        ("sitting", 1),
        ("app_stint", 3),
    ):
        other = not_on(YESTERDAY, day_at)
        assert kept(after, name, other) == kept(before, name, other), name
    assert after["preference"] == before["preference"]


def test_a_sitting_that_starts_before_a_deleted_range_and_ends_after_it_is_clipped(
    tmp_path: Path,
) -> None:
    """Also when it is still in the queue when the delete arrives."""
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER)) as rig:
        rig.service.submit(sitting(1, NOON, 4 * HOUR_S, active=4 * HOUR_S))  # 12:00 to 16:00
        rig.service.submit(sitting(2, NOON - DAY_S, 600))
        assert rig.forget(ForgetRange(NOON + HOUR_S, NOON + 2 * HOUR_S - 1))  # 13:00 to 14:00
        rig.flush()
        assert table(rig.file, "sitting") == [
            (1, DAY, NOON + 2 * HOUR_S, NOON + 4 * HOUR_S, OFFSET, 2 * HOUR_S, "return", "idle"),
            (2, YESTERDAY, NOON - DAY_S, NOON - DAY_S + 600, OFFSET, 600, "return", "idle"),
        ]
        # The hour inside the range is gone. The hour before it was not
        # asked to be forgotten: its figures stay, though the sitting's row
        # can only keep one of its two parts.
        assert [row[:3] for row in table(rig.file, "day_hour")] == [
            (YESTERDAY, 12, 600),
            (DAY, 12, 3600),
            (DAY, 14, 3600),
            (DAY, 15, 3600),
        ]


def test_forgetting_the_answers_category_deletes_answers_preferences_and_history(
    full: Rig,
) -> None:
    before = everything(full.file)
    assert full.forget(ForgetCategory(Category.ANSWERS))
    after = everything(full.file)
    for name in ("interaction", "preference", "preference_event", "legacy_reply_count"):
        assert after[name] == [], name
    assert [row[8] for row in after["day_summary"]] == [0, 0, 0]  # answered
    for name in ("app", "sitting", "app_stint", "day_hour", "day_app", "sitting_app", "hour_app"):
        assert after[name] == before[name], name
    assert dict(full.service.stated_preferences) == {}


def test_forgetting_the_activity_category_deletes_sittings_and_hours_and_keeps_the_rest(
    full: Rig,
) -> None:
    before = everything(full.file)
    assert full.forget(ForgetCategory(Category.ACTIVITY))
    after = everything(full.file)
    for name in ("sitting", "day_hour", "sitting_app"):
        assert after[name] == [], name
    for name in ("app", "day_app", "hour_app", "preference", "preference_event"):
        assert after[name] == before[name], name
    assert [row[:2] + row[3:] for row in after["app_stint"]] == [
        row[:2] + row[3:] for row in before["app_stint"]
    ]
    assert {row[2] for row in after["app_stint"]} == {None}  # the link to a sitting is gone
    assert [row[:12] for row in after["interaction"]] == [row[:12] for row in before["interaction"]]
    # A day that still holds answers has a summary again, with no activity in it.
    assert [(row[0], row[4], row[5], row[6]) for row in after["day_summary"]] == [
        (BEFORE, 0, 0, 0),
        (YESTERDAY, 0, 0, 0),
        (DAY, 0, 0, 0),
    ]
    assert len(full.service.stated_preferences) == 4


def test_forgetting_the_apps_category_deletes_every_app_and_leaves_the_activity(
    full: Rig,
) -> None:
    before = everything(full.file)
    assert full.forget(ForgetCategory(Category.APPS))
    after = everything(full.file)
    for name in ("app", "app_stint", "day_app", "hour_app", "sitting_app"):
        assert after[name] == [], name
    for name in ("sitting", "day_hour", "day_summary", "legacy_reply_count"):
        assert after[name] == before[name], name
    assert [row[:14] + row[15:] for row in after["interaction"]] == [
        row[:14] + row[15:] for row in before["interaction"]
    ]
    assert {row[14] for row in after["interaction"]} == {None}
    assert [row[1] for row in after["preference"]] == ["topic", "global"]
    assert {key.subject_kind for key in full.service.stated_preferences} == {"topic", "global"}
    assert all(row[6] is None for row in after["preference_event"])


def test_forgetting_one_app_deletes_it_everywhere_and_takes_its_time_out(full: Rig) -> None:
    before = everything(full.file)
    assert full.forget(ForgetApp(X.upper()))  # however it is written
    after = everything(full.file)
    x_id = next(row[0] for row in before["app"] if row[1] == X)
    assert [row[1] for row in after["app"]] == [Y]
    assert after["app_stint"] == kept(before, "app_stint", lambda row: row[1] != x_id)
    assert after["day_app"] == kept(before, "day_app", lambda row: row[1] != x_id)
    assert after["hour_app"] == kept(before, "hour_app", lambda row: row[2] != x_id)
    assert after["sitting_app"] == kept(before, "sitting_app", lambda row: row[1] != x_id)
    assert [row[5] for row in after["sitting"]] == [2800 - 910] * 3
    assert [row[2] for row in after["day_hour"]] == [2800 - 910] * 3
    assert [row[3] for row in after["day_hour"]] == [row[3] for row in before["day_hour"]]
    assert len(after["interaction"]) == 6
    assert [row[14] for row in after["interaction"]].count(None) == 3
    assert after["preference"] == kept(before, "preference", lambda row: row[3] != x_id)
    assert PreferenceKey("app", "frequency", bundle_id=X) not in full.service.stated_preferences
    assert PreferenceKey("app", "frequency", bundle_id=Y) in full.service.stated_preferences
    assert after["legacy_reply_count"] == before["legacy_reply_count"]


@pytest.mark.parametrize(
    ("name", "row_id"),
    [
        ("sitting", 2),
        ("app_stint", 3),
        ("interaction", 4),
        ("preference_event", 2),
        ("preference", 1),
    ],
)
def test_forgetting_one_record_deletes_that_row_and_no_other(
    full: Rig, name: str, row_id: int
) -> None:
    before = everything(full.file)
    assert full.forget(ForgetRecord(name, row_id))
    after = everything(full.file)
    assert after[name] == kept(before, name, lambda row: row[0] != row_id)
    untouched = {"app", "legacy_reply_count", "preference", "preference_event", "interaction"}
    for other in untouched - {name} - ({"interaction"} if name == "sitting" else set()):
        assert after[other] == before[other], other
    if name == "preference":
        assert PreferenceKey("topic", "frequency", "break") not in full.service.stated_preferences
        assert len(full.service.stated_preferences) == 3
    if name == "sitting":
        assert [row[2] for row in after["day_hour"]] == [2800, 0, 2800]
        assert [row[3] for row in after["day_hour"]] == [3000, 0, 3000]
        assert len(after["app_stint"]) == 6  # the stints stay; they lose their sitting
    if name == "app_stint":  # yesterday's first stint: 1,100 seconds of Y
        assert [row[2] for row in after["day_hour"]] == [2800, 1700, 2800]
        assert [row[5] for row in after["sitting"]] == [2800, 1700, 2800]
        assert (YESTERDAY, 1, 40, 1) in after["day_app"]
    if name == "interaction":
        assert len(after["interaction"]) == 5


def test_forgetting_an_app_by_its_record_is_as_exact_as_by_its_name(full: Rig) -> None:
    x_id = rows(full.file, "SELECT app_id FROM app WHERE bundle_id = ?", (X,))[0][0]
    assert isinstance(x_id, int)
    assert full.forget(ForgetRecord("app", x_id))
    assert [row[5] for row in table(full.file, "sitting")] == [2800 - 910] * 3
    assert rows(full.file, "SELECT bundle_id FROM app") == [(Y,)]
    assert PreferenceKey("app", "frequency", bundle_id=X) not in full.service.stated_preferences


def test_a_record_of_a_table_that_has_none_is_refused(full: Rig) -> None:
    before = everything(full.file, without=())
    for name in ("meta", "day_summary", "sqlite_schema", "app; DROP TABLE app"):
        assert not full.forget(ForgetRecord(name, 1))
    assert everything(full.file, without=("meta",)) == {
        name: found for name, found in before.items() if name != "meta"
    }


def test_forgetting_the_recent_choices_deletes_answers_and_changes_of_the_last_days(
    tmp_path: Path,
) -> None:
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER)) as rig:
        old = LATER - 8 * DAY_S
        for moment in (old, LATER - 6 * DAY_S, NOON):
            rig.service.submit(answer(moment))
            rig.service.submit(setting(moment + 1, "quiet"))
        rig.service.submit(preference(NOON + 2))
        rig.service.submit(sitting(1, NOON, 600))
        rig.flush()
        assert rig.forget(ForgetRecentChoices(days=7))
        assert rows(rig.file, "SELECT at FROM interaction") == [(old,)]
        assert rows(rig.file, "SELECT at FROM preference_event") == [(old + 1,)]
        # A preference stated inside the range is one of the recent choices: it goes
        # with its history, from the file and from what is in force.
        assert count(rig.file, "preference") == 0 and count(rig.file, "sitting") == 1
        assert len(rig.service.stated_preferences) == 0


def test_forgetting_everything_leaves_no_file_no_journal_no_marker_and_no_consent(
    full: Rig,
) -> None:
    folder = full.folder
    generation = full.service.generation
    heard: list[ForgetScope] = []
    full.service.add_forget_listener(heard.append)
    assert full.forget(ForgetEverything())
    assert not folder.exists()
    assert full.service.state is MemoryState.OFF and full.service.needs_consent
    assert full.service.generation == generation + 1
    assert dict(full.service.stated_preferences) == {} and full.service.preferences_loaded
    assert heard == [ForgetEverything()]
    assert not any(t.name == "moyena-memory" for t in threading.enumerate())
    full.service.submit(answer(NOON))  # no consent any more: nothing is made
    full.settle()
    assert not folder.exists()


def test_turning_memory_off_and_deleting_leaves_nothing(full: Rig) -> None:
    full.service.set_settings(MEMORY_OFF)
    assert full.service.state is MemoryState.PAUSED
    assert full.forget(ForgetEverything())
    assert not full.folder.exists()
    assert full.service.state is MemoryState.OFF and not full.service.needs_consent


def test_a_forget_with_no_file_is_done_at_once_and_makes_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "m", MEMORY_OFF).start()
    for scope in (ForgetEverything(), ForgetDay(DAY), ForgetApp(X), ForgetRecord("app", 1)):
        assert rig.forget(scope)
    assert not (tmp_path / "m").exists()
    rig.close()


def test_the_listeners_hear_of_a_forget_before_it_is_queued(tmp_path: Path) -> None:
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER)) as rig:
        heard: list[tuple[ForgetScope, int]] = []

        def listener(scope: ForgetScope) -> None:
            writer = rig.service._writer
            assert writer is not None
            heard.append((scope, len(writer.lanes._control)))
            raise RuntimeError("a listener that fails breaks nothing")

        rig.service.add_forget_listener(listener)
        rig.service.add_forget_listener(listener)  # registered once
        assert rig.forget(ForgetDay(DAY))
        assert heard == [(ForgetDay(DAY), 0)]


# -- Pending events never restore what was deleted ------------------------------------------


def held_batch(tmp_path: Path, scope: ForgetScope) -> Tables:
    """500 events are queued and the writer holds a batch of them in RAM
    when the forget arrives. What does the file hold in the end?"""
    hook = Hook()
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER), step=hook) as rig:
        submit = rig.service.submit
        submit(sitting(1, NOON - DAY_S, 3000))
        submit(sitting(2, NOON, 3000))
        for n in range(248):
            submit(stint(X, NOON - DAY_S + n * 10, 10, sitting_key=1))
            submit(stint(Y, NOON + n * 10, 10, sitting_key=2))
        for n in range(4):
            submit(answer(NOON + n, thread_id=n, bundle_id=X, app_category="code"))
        hook.hold("batch_held")
        rig.service.flush()
        assert hook.held.wait(10)  # the writer has taken a batch and waits
        submit(answer(NOON + 50, thread_id=50))
        submit(stint(X, NOON + 2600, 100, sitting_key=2))
        done: list[bool] = []
        rig.service.forget(scope, done.append)
        hook.release()
        rig.poster.until(lambda: bool(done))
        assert done == [True]
        if not isinstance(scope, ForgetEverything):
            rig.flush()
            rig.settle()
            return everything(rig.file)
    return {}


def test_a_held_batch_and_a_full_queue_do_not_bring_a_forgotten_app_back(tmp_path: Path) -> None:
    after = held_batch(tmp_path, ForgetApp(X))
    assert [row[1] for row in after["app"]] == [Y]
    assert {row[2] for row in after["day_app"]} == {2480}
    # X's time is out of both sittings: 2,480 seconds that were in the held
    # batch, and the 100 of the stint that was queued behind it.
    assert [row[5] for row in after["sitting"]] == [3000 - 2480, 3000 - 100]
    assert {row[2] for row in after["day_hour"]} == {3000 - 2480, 3000 - 100}
    assert len(after["interaction"]) == 5 and {row[14] for row in after["interaction"]} == {None}


def test_a_held_batch_and_a_full_queue_do_not_bring_a_forgotten_day_back(tmp_path: Path) -> None:
    after = held_batch(tmp_path, ForgetDay(DAY))
    assert [row[1] for row in after["sitting"]] == [YESTERDAY]
    for name, day_at in (("day_app", 0), ("hour_app", 0), ("day_hour", 0), ("interaction", 1)):
        assert {row[day_at] for row in after[name]} <= {YESTERDAY}, name
    assert sum(int(str(row[2])) for row in after["day_app"]) == 2480


def test_a_held_batch_and_a_full_queue_do_not_bring_a_forgotten_category_back(
    tmp_path: Path,
) -> None:
    after = held_batch(tmp_path, ForgetCategory(Category.APPS))
    for name in ("app", "app_stint", "day_app", "hour_app", "sitting_app"):
        assert after[name] == [], name
    assert len(after["sitting"]) == 2 and len(after["interaction"]) == 5


def test_a_held_batch_and_a_full_queue_do_not_survive_forgetting_everything(
    tmp_path: Path,
) -> None:
    held_batch(tmp_path, ForgetEverything())
    assert not (tmp_path / "m").exists()


def test_turning_memory_off_empties_the_queue(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER), step=hook) as rig:
        rig.service.submit(answer(NOON, thread_id=1))
        rig.flush()
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON + 1, thread_id=2))
        assert hook.held.wait(10)
        for n in range(20):
            rig.service.submit(answer(NOON + 2 + n, thread_id=3 + n))
            rig.service.submit(stint(Y, NOON + n * 100, 90))
        rig.service.submit(sitting(1, NOON, 600))
        generation = rig.service.generation
        rig.service.set_settings(MEMORY_OFF)
        assert rig.service.state is MemoryState.PAUSED
        assert rig.service.generation == generation + 1
        rig.service.submit(answer(NOON + 99, thread_id=99))  # off: refused at the gate
        hook.release()
        rig.settle()
        # Only what the writer was already committing when memory went off.
        assert [row[4] for row in table(rig.file, "interaction")] in ([1], [1, 2])
        assert count(rig.file, "app_stint") == 0 and count(rig.file, "sitting") == 0
        assert not any(t.name == "moyena-memory" for t in threading.enumerate())


@pytest.mark.parametrize("category", list(Category))
def test_turning_a_category_off_stops_what_is_still_on_its_way(
    tmp_path: Path, category: Category
) -> None:
    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER)) as rig:
        submit = rig.service.submit
        submit(sitting(1, NOON, 600))
        submit(stint(Y, NOON, 300, sitting_key=1))
        rig.service.set_settings(_without(category))
        submit(sitting(2, NOON + 1000, 600))
        submit(stint(Y, NOON + 1000, 300, sitting_key=2))
        submit(answer(NOON + 1, bundle_id=Y, app_category="code"))
        rig.flush()
        rig.settle()
        found = {name: count(rig.file, name) for name in ("sitting", "app_stint", "interaction")}
        assert found == {
            "sitting": 0 if category is Category.ACTIVITY else 2,
            "app_stint": 0 if category is Category.APPS else 2,
            "interaction": 0 if category is Category.ANSWERS else 1,
        }
        if category is Category.APPS:
            assert count(rig.file, "app") == 0  # not even through the answer


def _without(category: Category) -> MemorySettings:
    return replace(ALL_ON, **{category.value: False})


# -- The durable marker ---------------------------------------------------------------------

DELETE_STEPS = ("marker_written", "delete_executed", "delete_committed")
WIPE_STEPS = ("marker_written", "closed", "backup_unlinked", "journal_unlinked", "main_unlinked")


@pytest.mark.parametrize("step", DELETE_STEPS)
@pytest.mark.parametrize("scope", [ForgetApp(X), ForgetDay(DAY), ForgetCategory(Category.ANSWERS)])
def test_a_delete_killed_after_its_marker_is_finished_when_the_file_is_next_opened(
    tmp_path: Path, step: str, scope: ForgetScope
) -> None:
    hook = Hook()
    rig = Rig(tmp_path / "m", ALL_ON, clock=Clock(LATER), step=hook).start().consent()
    fill(rig)
    hook.kill_at = step
    done: list[bool] = []
    rig.service.forget(scope, done.append)
    rig.poster.until(lambda: bool(done))
    assert done == [False]  # never confirmed
    assert rig.service.state is MemoryState.PAUSED and rig.service.notices()
    rig.close()
    assert (tmp_path / "m" / fg.MARKER_NAME).exists()  # the delete is still named

    with running(tmp_path / "m", ALL_ON, clock=Clock(LATER)) as again:
        again.settle()
        assert not (tmp_path / "m" / fg.MARKER_NAME).exists()
        if isinstance(scope, ForgetApp):
            assert rows(again.file, "SELECT bundle_id FROM app") == [(Y,)]
            assert X.encode() not in again.file.read_bytes()
        elif isinstance(scope, ForgetDay):
            assert count(again.file, "sitting", "day = ?", (DAY,)) == 0
            assert count(again.file, "day_app", "day = ?", (DAY,)) == 0
            assert count(again.file, "sitting") == 2
        else:
            assert count(again.file, "interaction") == 0 and count(again.file, "preference") == 0
            assert dict(again.service.stated_preferences) == {}


@pytest.mark.parametrize("step", WIPE_STEPS)
def test_deleting_everything_survives_a_kill_at_any_point(tmp_path: Path, step: str) -> None:
    hook = Hook()
    folder = tmp_path / "m"
    rig = Rig(folder, ALL_ON, clock=Clock(LATER), step=hook).start().consent()
    fill(rig)
    hook.kill_at = step
    done: list[bool] = []
    rig.service.forget(ForgetEverything(), done.append)
    rig.poster.until(lambda: bool(done))
    assert done == [False]
    rig.close()

    again = Rig(folder, ALL_ON, clock=Clock(LATER)).start()
    again.settle()
    assert not folder.exists()  # finished before anything was read
    assert again.service.state is MemoryState.OFF and again.service.needs_consent
    assert dict(again.service.stated_preferences) == {}
    again.close()


def test_a_marker_that_cannot_be_read_means_everything(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    with running(folder, ALL_ON, clock=Clock(LATER)) as rig:
        fill(rig)
    (folder / fg.MARKER_NAME).write_bytes(b"{ not json")
    again = Rig(folder, ALL_ON, clock=Clock(LATER)).start()
    again.settle()
    assert not folder.exists()
    again.close()


def test_the_marker_names_the_sweep_of_private_apps_but_never_an_app(tmp_path: Path) -> None:
    seen: list[bytes] = []
    folder = tmp_path / "m"

    def look(name: str) -> None:
        if name == "marker_written":
            seen.append((folder / fg.MARKER_NAME).read_bytes())

    with running(folder, ALL_ON, clock=Clock(LATER), step=look) as rig:
        fill(rig)
        rig.service.sync_private_apps([X])
        rig.settle()
    assert len(seen) == 1 and b"private" in seen[0]
    assert X.encode() not in seen[0]
    assert not (folder / fg.MARKER_NAME).exists()


def test_a_marker_round_trips_every_kind_of_order(tmp_path: Path) -> None:
    marker = fg.Marker(tmp_path)
    orders = [
        fg.order_for(ForgetDay(DAY), LATER, OFFSET),
        fg.order_for(ForgetRange(NOON, NOON + 5), LATER, OFFSET),
        fg.order_for(ForgetCategory(Category.APPS), LATER, OFFSET),
        fg.order_for(ForgetApp(X), LATER, OFFSET),
        fg.order_for(ForgetRecord("sitting", 4), LATER, OFFSET),
        fg.order_for(ForgetRecentChoices(3), LATER, OFFSET),
        fg.Order(fg.PRIVATE),
        fg.Order(fg.LEGACY),
    ]
    for order in orders:
        marker.add(order)
        marker.add(order)  # named once
    assert list(fg.Marker(tmp_path).pending()) == orders
    assert (tmp_path / fg.MARKER_NAME).stat().st_mode & 0o777 == 0o600
    for order in orders:
        marker.remove(order)
    assert not (tmp_path / fg.MARKER_NAME).exists()
    assert X not in repr(orders[3])


# -- Hours: what goes in comes out to the second -----------------------------------------------


def test_the_hours_of_a_stretch_add_up_to_its_seconds_whatever_they_are() -> None:
    rng = random.Random(7)
    for _ in range(2000):
        start = NOON + rng.randrange(-3 * DAY_S, 3 * DAY_S)
        length = rng.choice((0, 1, 59, 60, 3599, 3600, 3601, rng.randrange(1, 30 * HOUR_S)))
        seconds = rng.randrange(0, length + 2)
        span = Span(start, start + length, OFFSET, memory_day(start, OFFSET))
        shares = fg.hour_shares(span, seconds)
        assert sum(part for _, _, part in shares) == seconds
        assert all(part >= 0 and 0 <= hour <= 23 for _, hour, part in shares)
        assert shares[0][0] == span.day
        assert len({(day, hour) for day, hour, _ in shares}) == len(shares)


# -- Races --------------------------------------------------------------------------------------

RACES = max(1, min(int(os.environ.get("MOYENA_MEMORY_RACES", "200")), 1000))
RACE_DAYS = [memory_day(NOON - n * DAY_S, OFFSET) for n in range(4)]
RACE_APPS = [f"com.example.app{n}" for n in range(4)]
RACE_NOW = NOON + DAY_S  # after every event of a race


@dataclass
class Sent:
    """One event of a race: what it would leave in the file, and its fate."""

    moment: int  # its own second: no two events of a race share one
    day: str
    table: str
    app: str | None
    run: int
    forgotten: bool = False
    unsure: bool = False  # it may or may not be stored: no claim is made


def covers(scope: ForgetScope, sent: Sent) -> bool:
    """Whether a forget takes what this event would leave in the file."""
    if isinstance(scope, ForgetEverything):
        return True
    if isinstance(scope, ForgetDay):
        return sent.day == scope.day
    if isinstance(scope, ForgetApp):
        return sent.app == scope.bundle_id
    if isinstance(scope, ForgetCategory):
        return sent.table in CATEGORY_TABLES[scope.category]
    if isinstance(scope, ForgetRecentChoices):
        return sent.table in ("interaction", "preference_event")
    return False  # one record: no event on its way can be that row


@dataclass
class Race:
    folder: Path
    rng: random.Random
    hook: Hook = field(default_factory=Hook)
    sent: list[Sent] = field(default_factory=list)
    run: int = 0
    clock: int = 0
    key: int = 0
    rig: Rig | None = None
    # Forgets of this run of the app: they also stop what is submitted after
    # them and dated before them (every event of a race is).
    live: list[ForgetScope] = field(default_factory=list)
    empty_days: set[str] = field(default_factory=set)
    gone_apps: set[str] = field(default_factory=set)
    cleared: set[Category] = field(default_factory=set)

    def open(self) -> None:
        self.run += 1
        self.live = []
        self.hook = Hook()
        rng = random.Random(self.rng.random())
        self.hook.jitter = lambda: rng.choice((0.0, 0.0, 0.0, 0.0005, 0.002))
        self.rig = Rig(self.folder, ALL_ON, clock=Clock(RACE_NOW), step=self.hook).start()
        if self.rig.service.needs_consent:
            self.rig.consent()

    def moment(self, day: str) -> int:
        """A second of ``day`` that no other event of this race has."""
        self.clock += 1
        return fg.day_start(day, OFFSET) + 2 * HOUR_S + self.clock * 30

    def submit(self) -> None:
        assert self.rig is not None
        rng = self.rng
        day = rng.choice(RACE_DAYS)
        app = rng.choice(RACE_APPS)
        moment = self.moment(day)
        kind = rng.choice(("answer", "answer", "setting", "sitting", "stint", "stint", "short"))
        event: MemoryEvent
        if kind == "answer":
            event = answer(moment, thread_id=moment, bundle_id=app, app_category="code")
            sent = Sent(moment, day, "interaction", None, self.run)
        elif kind == "setting":
            event = setting(moment, rng.choice(("quiet", "balanced", "companion")))
            sent = Sent(moment, day, "preference_event", None, self.run)
        elif kind == "sitting":
            self.key += 1
            event = sitting(self.key, moment, 20)
            sent = Sent(moment, day, "sitting", None, self.run)
        else:
            seconds = 80 if kind == "stint" else 5
            event = StintFinished(at(moment, 20), app, "code", seconds, self.key or None)
            sent = Sent(moment, day, "app_stint" if kind == "stint" else "day_app", app, self.run)
        self.sent.append(sent)
        self.rig.service.submit(event)
        if any(covers(scope, sent) for scope in self.live):
            sent.forgotten = True  # stopped by a forget of this run
            return
        if sent.app is not None and any(
            isinstance(s, ForgetRecord) and s.table == "app" for s in self.live
        ):
            # An app forgotten by its record is forgotten like one forgotten
            # by its name: what is dated before the forget is stopped too.
            # Which app that record was, only the file knew: no claim is made.
            sent.unsure = True
        self.empty_days.discard(day)
        for category, names in CATEGORY_TABLES.items():
            if sent.table in names:
                self.cleared.discard(category)
        if kind not in {"setting", "sitting"}:
            by_app = any(isinstance(s, ForgetApp) and s.bundle_id == app for s in self.live)
            by_apps = any(
                isinstance(s, ForgetCategory) and s.category is Category.APPS for s in self.live
            )
            if not (kind == "answer" and (by_app or by_apps)):
                self.gone_apps.discard(app)  # an answer names its app again
                self.cleared.discard(Category.APPS)

    def mark(self, scope: ForgetScope) -> None:
        for sent in self.sent:
            sent.forgotten = sent.forgotten or covers(scope, sent)
        if isinstance(scope, ForgetDay):
            self.empty_days.add(scope.day)
        elif isinstance(scope, ForgetApp):
            self.gone_apps.add(scope.bundle_id)
        elif isinstance(scope, ForgetCategory):
            self.cleared.add(scope.category)
        elif isinstance(scope, ForgetEverything):
            self.empty_days, self.gone_apps, self.cleared = set(), set(), set()
        elif isinstance(scope, ForgetRecord):
            # One stored row, whichever event it came from: no claim is made
            # about the rows of its table (an app's row takes its stints).
            names = {"app_stint", "day_app"} if scope.table == "app" else {scope.table}
            for sent in self.sent:
                sent.unsure = sent.unsure or sent.table in names

    def forget(self, scope: ForgetScope, *, wait: bool) -> None:
        assert self.rig is not None
        self.mark(scope)
        self.live.append(scope)
        done: list[bool] = []
        self.rig.service.forget(scope, done.append)
        if wait or isinstance(scope, ForgetEverything):
            self.rig.poster.until(lambda: bool(done))
        if isinstance(scope, ForgetEverything):
            assert done == [True] and not self.folder.exists()
            self.rig.consent()
            self.live = []  # a new file, and a new memory thread for it

    def kill(self, scope: ForgetScope) -> None:
        """The app is killed in the middle of a delete, after its marker
        was written, and started again."""
        assert self.rig is not None
        wipe = isinstance(scope, ForgetEverything)
        self.rig.settle()  # so that the kill meets this delete and not an earlier one
        self.hook.kill_at = self.rng.choice(WIPE_STEPS if wipe else DELETE_STEPS)
        for sent in self.sent:  # whatever was still queued dies with the app
            sent.unsure = sent.unsure or sent.run == self.run
        self.mark(scope)
        done: list[bool] = []
        self.rig.service.forget(scope, done.append)
        self.rig.poster.until(lambda: bool(done))
        assert done == [False]  # never confirmed
        self.rig.close()
        self.open()

    def reopen(self) -> None:
        assert self.rig is not None
        self.rig.flush()
        self.rig.close()
        self.open()

    def step(self) -> None:
        assert self.rig is not None
        rng = self.rng
        roll = rng.random()
        if roll < 0.62:
            self.submit()
        elif roll < 0.72:
            self.rig.service.flush()
        elif roll < 0.76:
            self.rig.service.tick(float(RACE_NOW), 1000.0 + self.clock)
        elif roll < 0.80:
            self.reopen()
        elif roll < 0.83:
            self.kill(
                rng.choice((ForgetDay(rng.choice(RACE_DAYS)), ForgetApp(rng.choice(RACE_APPS))))
            )
        elif roll < 0.84:
            self.kill(ForgetEverything())
        elif roll < 0.86:
            self.forget(ForgetEverything(), wait=True)
        else:
            scope: ForgetScope = rng.choice(
                (
                    ForgetDay(rng.choice(RACE_DAYS)),
                    ForgetDay(rng.choice(RACE_DAYS)),
                    ForgetApp(rng.choice(RACE_APPS)),
                    ForgetApp(rng.choice(RACE_APPS)),
                    ForgetCategory(rng.choice(list(Category))),
                    ForgetRecentChoices(7),
                    ForgetRecord(rng.choice(sorted(fg.RECORD_TABLES)), rng.randrange(1, 6)),
                )
            )
            self.forget(scope, wait=rng.random() < 0.3)

    def check(self) -> None:
        """Nothing forgotten is in the file; nothing unrelated is missing."""
        assert self.rig is not None
        self.rig.flush()
        self.rig.settle()
        file = self.rig.file
        if not file.exists():
            assert all(s.forgotten or s.unsure for s in self.sent)
            return
        there = {
            "interaction": {r[0] for r in rows(file, "SELECT at FROM interaction")},
            "preference_event": {r[0] for r in rows(file, "SELECT at FROM preference_event")},
            "sitting": {r[0] for r in rows(file, "SELECT started_at FROM sitting")},
            "app_stint": {r[0] for r in rows(file, "SELECT started_at FROM app_stint")},
        }
        for sent in self.sent:
            if sent.table not in there:
                continue
            if sent.forgotten:
                assert sent.moment not in there[sent.table], f"a forgotten {sent.table} is back"
            elif not sent.unsure:
                assert sent.moment in there[sent.table], f"an unrelated {sent.table} is gone"
        apps = {str(r[0]) for r in rows(file, "SELECT bundle_id FROM app")}
        assert not apps & self.gone_apps, "a forgotten app is in the file"
        for day in self.empty_days:
            for name in ("sitting", "app_stint", "interaction", "preference_event", "day_summary",
                         "day_hour", "day_app", "hour_app"):  # fmt: skip
                assert count(file, name, "day = ?", (day,)) == 0, f"{name} holds a forgotten day"
        for category in self.cleared:
            for name in CATEGORY_TABLES[category] | CATEGORY_DERIVED[category]:
                assert count(file, name) == 0, f"{name} holds a forgotten category"
        # The totals agree with each other: an app's hours add up to its days.
        assert rows(
            file,
            "SELECT COUNT(*) FROM day_app d WHERE d.active_s != "
            "(SELECT COALESCE(SUM(h.active_s), 0) FROM hour_app h "
            "WHERE h.day = d.day AND h.app_id = d.app_id)",
        ) == [(0,)]
        assert rows(file, "PRAGMA foreign_key_check") == []
        assert rows(file, "PRAGMA integrity_check") == [("ok",)]
        assert not (self.folder / fg.MARKER_NAME).exists()
        on_disk = {r[0] for r in rows(file, "SELECT topic FROM preference")}
        assert on_disk == {k.topic for k in self.rig.service.stated_preferences}


CATEGORY_TABLES: dict[Category, set[str]] = {
    Category.ANSWERS: {"interaction", "preference_event"},
    Category.ACTIVITY: {"sitting"},
    Category.APPS: {"app_stint", "day_app"},
}
CATEGORY_DERIVED: dict[Category, set[str]] = {
    Category.ANSWERS: {"preference"},
    Category.ACTIVITY: {"day_hour", "sitting_app"},
    Category.APPS: {"app", "hour_app", "sitting_app"},
}


@pytest.mark.parametrize("block", range(10))
def test_no_interleaving_of_submit_flush_forget_close_and_reopen_brings_anything_back(
    tmp_path: Path, block: int
) -> None:
    """Seeded and random: by default 200 interleavings in ten blocks; set
    MOYENA_MEMORY_RACES (up to 1,000) for more."""
    per_block = -(-RACES // 10)
    for n in range(per_block):
        seed = block * 1000 + n
        race = Race(tmp_path / f"race{seed}", random.Random(seed))
        race.open()
        try:
            for _ in range(race.rng.randrange(8, 28)):
                race.step()
            race.check()
        except AssertionError as error:
            raise AssertionError(f"seed {seed}: {error}") from error
        finally:
            assert race.rig is not None
            race.rig.close()


def test_the_races_do_reach_every_kind_of_step(tmp_path: Path) -> None:
    """A race that never forgot or never killed would prove nothing."""
    counts = {"forgotten": 0, "kept": 0, "runs": 0}
    for seed in range(30):
        race = Race(tmp_path / f"r{seed}", random.Random(seed))
        race.open()
        for _ in range(20):
            race.step()
        race.check()
        assert race.rig is not None
        race.rig.close()
        counts["forgotten"] += sum(s.forgotten for s in race.sent)
        counts["kept"] += sum(not s.forgotten and not s.unsure for s in race.sent)
        counts["runs"] += race.run
    assert counts["forgotten"] > 50 and counts["kept"] > 50 and counts["runs"] > 40
