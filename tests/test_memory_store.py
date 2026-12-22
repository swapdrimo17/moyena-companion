"""The memory file itself: its schema, its settings, what it refuses, and
that deleting an app takes every second of it out of every total.

Every test here works on a real SQLite file in ``tmp_path``.
"""

from __future__ import annotations

import sqlite3
import stat
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from moyena.memory import durability
from moyena.memory import forgetting as fg
from moyena.memory import store as st
from moyena.memory.contract import (
    Category,
    HourDelta,
    MemorySettings,
    PreferenceKey,
    SittingUpdate,
    StintFinished,
)
from tests.memory_rig import (
    DAY,
    DAY_S,
    HOUR_S,
    NOON,
    OFFSET,
    TABLES,
    X,
    Y,
    answer,
    at,
    count,
    everything,
    hours_of,
    preference,
    rows,
    setting,
    sitting,
    stint,
    table,
)

# Every column the file may have. A column that is not here fails the test:
# adding one is a decision, not a side effect.
APPROVED: dict[str, tuple[str, ...]] = {
    "meta": ("key", "value"),
    "app": ("app_id", "bundle_id", "category", "first_day", "last_day"),
    "sitting": (
        "sitting_id",
        "day",
        "started_at",
        "ended_at",
        "utc_offset_min",
        "active_s",
        "start_kind",
        "end_reason",
    ),
    "app_stint": (
        "stint_id",
        "app_id",
        "sitting_id",
        "day",
        "started_at",
        "ended_at",
        "utc_offset_min",
        "active_s",
    ),
    "interaction": (
        "interaction_id",
        "day",
        "at",
        "utc_offset_min",
        "thread_id",
        "kind",
        "topic",
        "started_by",
        "reply",
        "moment",
        "line_id",
        "mode",
        "sitting_id",
        "sitting_min",
        "app_id",
        "policy_version",
    ),
    "preference": (
        "pref_id",
        "subject_kind",
        "topic",
        "app_id",
        "attribute",
        "value",
        "stated_at",
        "utc_offset_min",
        "source",
    ),
    "preference_event": (
        "event_id",
        "day",
        "at",
        "utc_offset_min",
        "setting",
        "topic",
        "app_id",
        "old_value",
        "new_value",
        "source",
    ),
    "day_summary": (
        "day",
        "utc_offset_min",
        "first_activity_q",
        "last_activity_q",
        "active_s",
        "observed_s",
        "sittings",
        "longest_sitting_s",
        "answered",
        "dirty",
        "capped",
        "summary_version",
        "computed_at",
    ),
    "day_hour": ("day", "hour", "active_s", "observed_s"),
    "day_app": ("day", "app_id", "active_s", "stints"),
    "sitting_app": ("sitting_id", "app_id", "active_s", "stints"),
    "hour_app": ("day", "hour", "app_id", "active_s"),
    "legacy_reply_count": ("topic", "outcome", "count", "imported_at"),
}
# What a column's name must never say it holds.
FORBIDDEN = (
    "title",
    "name",
    "url",
    "text",
    "words",
    "note",
    "content",
    "window",
    "document",
    "path",
    "clipboard",
    "keys",
    "typing",
    "frame",
    "landmark",
    "face",
    "presen",
    "tired",
    "fatigue",
    "camera",
    "blob",
    "message",
    "shown",
    "ignored",
    "dismissed",
)
FREE_TEXT = (
    "Quarterly report - final (2).docx",
    "https://example.com/private?q=1",
    "Hello there, how are you?",
    "UPPER",
    "with space",
    "x" * 41,
    "",
)


# An app is held as its bundle identifier, which is longer than a word.
NOT_AN_APP = (*FREE_TEXT[:5], "y" * 256, "", "com.example/with/a/path", "a:b", "caf\u00e9.app")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[st.Store]:
    opened = st.Store.open(tmp_path / "memory", now=NOON)
    yield opened
    opened.close()


def file_of(store: st.Store) -> Path:
    return store._folder / st.FILENAME


def put(store: st.Store, *events: object, now: int = NOON) -> None:
    with store.write(now, flushed=True):
        for event in events:
            store.put(event)  # type: ignore[arg-type]


# -- The schema ---------------------------------------------------------------------


def test_the_file_has_the_tables_of_version_one_and_the_two_accumulators(
    store: st.Store,
) -> None:
    found = {
        str(name)
        for (name,) in rows(
            file_of(store),
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'",
        )
    }
    assert found == set(APPROVED) == set(st.TABLES) == set(TABLES)
    assert {"sitting_app", "hour_app"} <= found
    assert rows(file_of(store), "PRAGMA user_version") == [(1,)]
    assert rows(file_of(store), "PRAGMA application_id") == [(st.APPLICATION_ID,)]


def test_every_column_is_on_the_approved_list_and_none_can_hold_a_name_or_text(
    store: st.Store,
) -> None:
    for name in st.TABLES:
        columns = rows(file_of(store), f"PRAGMA table_info({name})")
        assert tuple(str(c[1]) for c in columns) == APPROVED[name], name
        for _cid, column, kind, *_rest in columns:
            assert kind in ("INTEGER", "TEXT"), (name, column)  # no BLOB, no REAL, no ANY
            if (name, column) != ("app", "bundle_id"):
                assert not any(word in str(column) for word in FORBIDDEN), (name, column)


def test_every_table_is_strict(store: st.Store) -> None:
    listed = rows(file_of(store), "PRAGMA table_list")
    strict = {str(row[1]): row[5] for row in listed if str(row[1]) in APPROVED}
    assert strict == dict.fromkeys(APPROVED, 1)


def test_the_memory_window_shows_every_column_the_file_has(store: st.Store) -> None:
    from moyena.ui.memory_window import COLUMNS, ROW_ID  # noqa: PLC0415 (needs Qt)

    assert {name: tuple(columns) for name, columns in COLUMNS.items()} == APPROVED
    assert {name: st._KEYS[name] for name in ROW_ID} == {n: (k,) for n, k in ROW_ID.items()}
    assert set(ROW_ID) == set(fg.RECORD_TABLES)


def _text_columns(store: st.Store) -> list[tuple[str, str]]:
    out = []
    for name in st.TABLES:
        for _cid, column, kind, *_rest in rows(file_of(store), f"PRAGMA table_info({name})"):
            if kind == "TEXT":
                out.append((name, str(column)))
    return out


def test_no_text_column_takes_free_text(store: st.Store) -> None:
    """One row is written to every table, then every TEXT column of it is
    offered a title, an address, a sentence: the file itself refuses each."""
    put(
        store,
        sitting(1, NOON, 600),
        stint(Y, NOON, 300, sitting_key=1),
        answer(NOON, bundle_id=Y, app_category="code", sitting_key=1, moment="long_stretch"),
        preference(NOON),
        setting(NOON, old_value="balanced"),
    )
    with store.write(NOON):
        store.import_legacy_counts([("break", "accepted", 2)], NOON)
    columns = _text_columns(store)
    assert len(columns) > 25
    conn = sqlite3.connect(file_of(store))
    try:
        for name, column in columns:
            assert conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] >= 1, name
            for text in NOT_AN_APP if column == "bundle_id" else FREE_TEXT:
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(f"UPDATE {name} SET {column} = ?", (text,))
                conn.rollback()
    finally:
        conn.close()


def test_a_strict_table_refuses_a_number_where_text_belongs_and_bytes_anywhere(
    store: st.Store,
) -> None:
    conn = sqlite3.connect(file_of(store))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO meta(key, value) VALUES ('a_key', ?)", (b"\x00\x01",))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE meta SET value = ? WHERE key = 'revision'", (b"bytes",))
    finally:
        conn.close()


def test_the_folder_is_the_users_alone_and_so_is_the_file(store: st.Store) -> None:
    folder = store._folder
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(file_of(store).stat().st_mode) == 0o600


@pytest.mark.real_sync
def test_the_settings_of_every_open_are_the_designed_ones(store: st.Store) -> None:
    def pragma(name: str) -> object:
        return store._x(f"PRAGMA {name}").fetchone()[0]

    assert pragma("journal_mode") == "delete"
    assert pragma("synchronous") == 3  # EXTRA
    assert pragma("fullfsync") == 1
    assert pragma("secure_delete") == 1
    assert pragma("foreign_keys") == 1
    assert pragma("auto_vacuum") == 2  # INCREMENTAL
    assert pragma("trusted_schema") == 0
    assert pragma("locking_mode") == "normal"
    assert pragma("busy_timeout") == 2000
    assert pragma("hard_heap_limit") == 8 * 1024 * 1024
    assert not store._conn.in_transaction  # explicit transactions only


@pytest.mark.real_sync
def test_the_shipped_durability_is_a_confirmed_and_flushed_commit() -> None:
    assert durability.SYNCHRONOUS == "EXTRA" and durability.FULLFSYNC is True


def test_the_other_tests_run_without_the_disk_flush(store: st.Store) -> None:
    # Only the speed of the suite: see ``conftest``. The shipped values are
    # checked by the two tests above.
    assert store._x("PRAGMA synchronous").fetchone()[0] == 0
    assert store._x("PRAGMA fullfsync").fetchone()[0] == 0


def test_the_settings_hold_again_after_the_file_is_opened_a_second_time(tmp_path: Path) -> None:
    st.Store.open(tmp_path / "m", now=NOON).close()
    again = st.Store.open(tmp_path / "m", now=NOON)
    try:
        assert again._x("PRAGMA secure_delete").fetchone()[0] == 1
        assert again._x("PRAGMA foreign_keys").fetchone()[0] == 1
        assert again._x("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert not (tmp_path / "m" / "memory.sqlite3-journal").exists()
    finally:
        again.close()


def test_row_ids_are_never_used_twice(store: st.Store) -> None:
    put(store, answer(NOON), answer(NOON + 1))
    with store.write(NOON):
        store.delete_record("interaction", 2)
    put(store, answer(NOON + 2))
    assert [row[0] for row in table(file_of(store), "interaction")] == [1, 3]


def test_the_store_refuses_every_thread_but_its_own(store: st.Store) -> None:
    raised: list[BaseException] = []

    def elsewhere() -> None:
        try:
            store.meta()
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=elsewhere)
    thread.start()
    thread.join()
    assert [type(e) for e in raised] == [st.WrongThreadError]


# -- Writing and reading back ---------------------------------------------------------


def test_every_kind_of_event_is_written_and_read_back(store: st.Store) -> None:
    put(
        store,
        sitting(1, NOON, 1800, end_reason="open"),
        stint(Y, NOON, 300, sitting_key=1),
        stint(Y, NOON + 300, 20, sitting_key=1),  # too short for a row of its own
        answer(NOON + 60, bundle_id=Y, app_category="code", sitting_key=1, sitting_min=1),
        preference(NOON + 61),
        setting(NOON + 62, old_value="balanced"),
    )
    file = file_of(store)
    assert table(file, "sitting") == [(1, DAY, NOON, NOON + 1800, OFFSET, 1800, "return", "open")]
    assert table(file, "app") == [(1, Y, "code", DAY, DAY)]
    assert table(file, "app_stint") == [(1, 1, 1, DAY, NOON, NOON + 300, OFFSET, 300)]
    assert table(file, "day_app") == [(DAY, 1, 320, 2)]
    assert table(file, "sitting_app") == [(1, 1, 320, 2)]
    assert table(file, "hour_app") == [(DAY, 12, 1, 320)]
    assert table(file, "day_hour") == [(DAY, 12, 1800, 1800)]
    (reply,) = table(file, "interaction")
    assert reply[1:9] == (
        DAY,
        NOON + 60,
        OFFSET,
        7,
        "suggest_break",
        "break",
        "moyena",
        "take_break",
    )
    assert reply[12:15] == (1, 1, 1)  # the sitting, the minute into it, the app
    assert table(file, "preference") == [
        (1, "topic", "break", None, "frequency", "never", NOON + 61, OFFSET, "reply")
    ]
    history = [row[4:9] for row in table(file, "preference_event")]
    assert history == [
        ("frequency", "break", None, None, "never"),
        ("interaction_mode", None, None, "balanced", "quiet"),
    ]
    assert store.stated_preferences() == [
        st.StoredPreference(PreferenceKey("topic", "frequency", "break"), "never", NOON + 61)
    ]


def test_a_sitting_is_one_row_however_often_it_is_updated(store: st.Store) -> None:
    put(store, sitting(4, NOON, 300, end_reason="open"))
    put(store, sitting(4, NOON, 900, end_reason="open", hours=fg_hours(NOON + 300, 600)))
    put(store, sitting(4, NOON, 1200, end_reason="idle", hours=fg_hours(NOON + 900, 300)))
    assert table(file_of(store), "sitting") == [
        (1, DAY, NOON, NOON + 1200, OFFSET, 1200, "return", "idle")
    ]
    assert table(file_of(store), "day_hour") == [(DAY, 12, 1200, 1200)]


def fg_hours(start: int, length: int) -> tuple[HourDelta, ...]:
    return hours_of(start, length, length)


def test_a_stint_written_before_its_sittings_first_update_still_belongs_to_it(
    store: st.Store,
) -> None:
    """The recorder sends a sitting's first update at its next flush; a
    stint or an answer of that sitting can be written before it."""
    put(store, stint(X, NOON, 120, sitting_key=3), answer(NOON + 5, sitting_key=3))
    assert table(file_of(store), "sitting_app") == []
    put(store, sitting(3, NOON, 600, end_reason="open"))
    file = file_of(store)
    assert table(file, "sitting_app") == [(1, 1, 120, 1)]
    assert rows(file, "SELECT sitting_id FROM app_stint") == [(1,)]
    assert rows(file, "SELECT sitting_id FROM interaction") == [(1,)]
    with store.write(NOON):
        store.delete_app(X)
    assert rows(file, "SELECT active_s FROM sitting") == [(480,)]


def test_an_app_forgotten_before_its_sitting_was_written_is_not_in_that_sitting(
    store: st.Store,
) -> None:
    put(store, stint(X, NOON, 120, sitting_key=3))
    with store.write(NOON):
        store.delete_app(X)
    put(store, sitting(3, NOON, 600, end_reason="open"))
    assert rows(file_of(store), "SELECT active_s FROM sitting") == [(480,)]
    assert table(file_of(store), "sitting_app") == []


def test_changes_to_one_setting_within_a_second_become_one_row_of_history(
    store: st.Store,
) -> None:
    put(store, setting(NOON, "quiet", old_value="balanced"), setting(NOON + 1, "companion"))
    put(store, setting(NOON + 5, "balanced", old_value="companion"))
    history = [row[7:9] for row in table(file_of(store), "preference_event")]
    assert history == [("balanced", "companion"), ("companion", "balanced")]


def test_a_stint_across_an_hour_is_split_by_elapsed_time_to_the_second(
    store: st.Store,
) -> None:
    start = NOON + 3000  # 12:50
    put(store, stint(Y, start, 1800, active=1700))  # 10 minutes in hour 12, 20 in hour 13
    shares = table(file_of(store), "hour_app")
    assert shares == [(DAY, 12, 1, 567), (DAY, 13, 1, 1133)]
    assert sum(int(row[3]) for row in shares) == 1700  # type: ignore[call-overload]


def test_a_stint_across_four_in_the_morning_is_counted_in_both_days(store: st.Store) -> None:
    four = NOON + 16 * HOUR_S  # 04:00 local on the 17th: the 17th starts here
    put(store, stint(Y, four - 600, 1800))
    assert table(file_of(store), "day_app") == [(DAY, 1, 600, 1), ("2026-12-17", 1, 1200, 0)]
    assert table(file_of(store), "hour_app") == [(DAY, 3, 1, 600), ("2026-12-17", 4, 1, 1200)]


def test_at_most_five_hundred_stints_a_day_get_a_row_and_the_rest_still_count(
    store: st.Store,
) -> None:
    with store.write(NOON):
        for n in range(st.STINT_ROWS_PER_DAY + 7):
            store.put(stint(Y, NOON + n * 60, 60))
    file = file_of(store)
    assert count(file, "app_stint") == 500
    assert table(file, "day_app") == [(DAY, 1, 507 * 60, 507)]
    assert rows(file, "SELECT capped FROM day_summary") == [(1,)]


# -- A1: deleting an app is exact -------------------------------------------------------

# Three days, four sittings. Each sitting is a row of stints, one after the
# other: (app, seconds long, seconds active). Long and short ones of both apps.
Plan = list[tuple[int, list[tuple[str, int, int]]]]
EARLY = NOON - 2 * DAY_S
PLAN: Plan = [
    (EARLY + 3000, [(X, 600, 590), (Y, 45, 45), (X, 30, 30), (Y, 1500, 1400), (X, 59, 59)]),
    (EARLY + DAY_S - 7 * HOUR_S, [(Y, 20, 20), (X, 3000, 2900), (Y, 900, 880)]),
    # From 03:40 to 04:30 local: across the day boundary.
    (
        NOON - DAY_S + 16 * HOUR_S - 1200,
        [(X, 900, 900), (Y, 1200, 1100), (X, 40, 12), (Y, 860, 860)],
    ),
    (NOON - 1800, [(Y, 100, 100), (X, 61, 61), (X, 10, 10), (Y, 59, 50), (X, 1500, 1499)]),
]


def events_of(plan: Plan, only: str | None = None) -> list[SittingUpdate | StintFinished]:
    """The plan as events: each sitting's update, then its stints. With
    ``only``, the world in which the other app was never there: its stints
    are missing, and its seconds were never part of the sitting or its hours."""
    out: list[SittingUpdate | StintFinished] = []
    for key, (start, stints) in enumerate(plan, start=1):
        length = sum(seconds for _, seconds, _ in stints)
        whole = at(start, length)
        hours: dict[tuple[str, int], list[int]] = {
            (day, hour): [0, seen] for day, hour, seen in fg.hour_shares(whole, length)
        }
        active, cursor, kept = 0, start, []
        for app, seconds, busy in stints:
            if only is None or app == only:
                event = stint(app, cursor, seconds, active=busy, sitting_key=key)
                kept.append(event)
                active += busy
                for day, hour, part in fg.hour_shares(event.span, busy):
                    hours[(day, hour)][0] += part
            cursor += seconds
        update = sitting(key, start, length, active=active, hours=())
        deltas = tuple(
            HourDelta(day, hour, busy, seen) for (day, hour), (busy, seen) in hours.items()
        )
        out.append(replace(update, hours=deltas))
        out.extend(kept)
    return out


def comparable(file: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every stored figure, with each app under its identifier (two files
    number their apps differently) and without the row numbers of stints."""
    names = {row[0]: row[1] for row in rows(file, "SELECT app_id, bundle_id FROM app")}
    out: dict[str, list[tuple[object, ...]]] = {
        name: list(found)
        for name, found in everything(
            file, without=("meta", "app", "app_stint", "day_summary")
        ).items()
    }
    for name in ("day_app", "sitting_app", "hour_app"):
        key = st._KEYS[name].index("app_id")
        out[name] = sorted(
            ((*row[:key], names[row[key]], *row[key + 1 :]) for row in out[name]), key=repr
        )
    out["app"] = sorted((row[1:] for row in table(file, "app")), key=repr)
    out["app_stint"] = sorted(
        ((names[row[1]], *row[2:]) for row in table(file, "app_stint")), key=repr
    )
    # Everything of a summary but when it was computed and whether it is final.
    out["day_summary"] = [(*row[:9], row[10]) for row in table(file, "day_summary")]
    return out


def test_after_deleting_an_app_every_total_is_what_storing_the_other_alone_gives(
    tmp_path: Path,
) -> None:
    today = "2026-12-18"
    both = st.Store.open(tmp_path / "both", now=NOON)
    alone = st.Store.open(tmp_path / "alone", now=NOON)
    try:
        put(both, *events_of(PLAN))
        put(alone, *events_of(PLAN, only=Y))
        for store in (both, alone):
            with store.write(NOON):
                store.summarise_closed_days(today, NOON)
        assert count(file_of(both), "hour_app") > count(file_of(alone), "hour_app")
        assert comparable(file_of(both)) != comparable(file_of(alone))

        with both.write(NOON):
            assert both.delete_app(X)

        assert comparable(file_of(both)) == comparable(file_of(alone))
        # And once the days are summarised again, the summaries are equal
        # in every column, final and all.
        for store in (both, alone):
            with store.write(NOON):
                store.summarise_closed_days(today, NOON)
        assert [r[:12] for r in table(file_of(both), "day_summary")] == [
            r[:12] for r in table(file_of(alone), "day_summary")
        ]
        assert rows(file_of(both), "SELECT bundle_id FROM app") == [(Y,)]
    finally:
        both.close()
        alone.close()


def test_the_totals_checked_are_really_there_and_really_differ_before(tmp_path: Path) -> None:
    """The proof above is only worth something if the plan fills every
    table it compares: sittings, hours, days, and both accumulators."""
    store = st.Store.open(tmp_path / "m", now=NOON)
    try:
        put(store, *events_of(PLAN))
        file = file_of(store)
        short = sum(1 for _, stints in PLAN for _, _, busy in stints if busy < st.STINT_ROW_MIN_S)
        long = sum(1 for _, stints in PLAN for _, _, busy in stints if busy >= st.STINT_ROW_MIN_S)
        assert short >= 7 and count(file, "app_stint") == long
        assert count(file, "sitting") == 4 and count(file, "day_summary") == 3
        assert count(file, "day_hour") >= 6 and count(file, "hour_app") >= 10
        assert count(file, "sitting_app") == 8 and count(file, "day_app") == 6
        total = sum(busy for _, stints in PLAN for _, _, busy in stints)
        assert rows(file, "SELECT SUM(active_s) FROM sitting") == [(total,)]
        assert rows(file, "SELECT SUM(active_s) FROM day_hour") == [(total,)]
        assert rows(file, "SELECT SUM(active_s) FROM day_app") == [(total,)]
        assert rows(file, "SELECT SUM(active_s) FROM hour_app") == [(total,)]
        assert rows(file, "SELECT SUM(active_s) FROM sitting_app") == [(total,)]
    finally:
        store.close()


def test_a_deleted_apps_identifier_is_in_no_byte_of_the_file(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    store = st.Store.open(folder, now=NOON)
    try:
        put(store, *events_of(PLAN), preference(NOON, bundle_id=X, topic=None))
        assert X.encode() in file_of(store).read_bytes()
        with store.write(NOON):
            store.delete_app(X)
        while store.vacuum_step():
            pass
    finally:
        store.close()
    for path in folder.iterdir():
        data = path.read_bytes()
        assert X.encode() not in data and X.upper().encode() not in data, path.name
    assert Y.encode() in (folder / st.FILENAME).read_bytes()


def test_the_sweep_takes_every_private_app_out_with_its_time(tmp_path: Path) -> None:
    both = st.Store.open(tmp_path / "both", now=NOON)
    alone = st.Store.open(tmp_path / "alone", now=NOON)
    try:
        put(both, *events_of(PLAN))
        put(alone, *events_of(PLAN, only=Y))
        assert both.has_private({X}) and not alone.has_private({X})
        with both.write(NOON):
            assert both.delete_private({X, "com.example.never.seen"}) == 1
        assert comparable(file_of(both)) == comparable(file_of(alone))
        assert not both.has_private({X})
    finally:
        both.close()
        alone.close()


def test_deleting_one_stint_takes_exactly_its_seconds_out_of_the_totals(
    store: st.Store,
) -> None:
    put(
        store,
        sitting(1, NOON, 1800),
        stint(Y, NOON, 600, active=500, sitting_key=1),
        stint(Y, NOON + 600, 300, sitting_key=1),
    )
    with store.write(NOON):
        assert store.delete_record("app_stint", 1).done
    file = file_of(store)
    assert table(file, "app_stint") == [(2, 1, 1, DAY, NOON + 600, NOON + 900, OFFSET, 300)]
    assert table(file, "day_app") == [(DAY, 1, 300, 1)]
    assert table(file, "hour_app") == [(DAY, 12, 1, 300)]
    assert table(file, "sitting_app") == [(1, 1, 300, 1)]
    assert rows(file, "SELECT active_s FROM sitting") == [(1300,)]
    assert rows(file, "SELECT active_s FROM day_hour") == [(1300,)]


# -- Summaries --------------------------------------------------------------------------


def test_a_closed_day_is_summarised_and_today_is_only_computed_when_asked(
    store: st.Store,
) -> None:
    yesterday = NOON - DAY_S
    put(
        store,
        sitting(1, yesterday - 3 * HOUR_S, 1800),  # 09:00 to 09:30
        sitting(2, yesterday + 5 * HOUR_S + 420, 3600, active=3000),  # 17:07 to 18:07
        answer(yesterday),
        sitting(3, NOON, 600),
    )
    with store.write(NOON):
        assert store.summarise_closed_days(DAY, NOON) == 1
    stored = dict(
        zip(APPROVED["day_summary"], table(file_of(store), "day_summary")[0], strict=True)
    )
    assert stored == {
        "day": "2026-12-15",
        "utc_offset_min": OFFSET,
        "first_activity_q": 9 * 60,
        "last_activity_q": 18 * 60,  # 18:07, to the quarter hour
        "active_s": 4800,
        "observed_s": 5400,
        "sittings": 2,
        "longest_sitting_s": 3000,
        "answered": 1,
        "dirty": 0,
        "capped": 0,
        "summary_version": 1,
        "computed_at": NOON,
    }
    (today,) = store.day_summary(DAY, NOON + 5)
    assert (today["active_s"], today["sittings"], today["dirty"]) == (600, 1, 1)
    assert rows(
        file_of(store), "SELECT active_s, dirty FROM day_summary WHERE day = ?", (DAY,)
    ) == [(0, 1)]
    assert store.day_summary("2020-01-01", NOON) == ()


def test_a_row_added_to_a_closed_day_makes_its_summary_be_computed_again(
    store: st.Store,
) -> None:
    yesterday = NOON - DAY_S
    put(store, sitting(1, yesterday, 600))
    with store.write(NOON):
        store.summarise_closed_days(DAY, NOON)
    put(store, sitting(2, yesterday + 3600, 300))  # after travel westward, say
    assert rows(file_of(store), "SELECT dirty FROM day_summary") == [(1,)]
    with store.write(NOON):
        store.summarise_closed_days(DAY, NOON)
    assert rows(file_of(store), "SELECT active_s, sittings, dirty FROM day_summary") == [
        (900, 2, 0)
    ]


# -- Retention, size, the clock ---------------------------------------------------------


def _old_and_new(store: st.Store, days_old: int) -> None:
    old = NOON - days_old * DAY_S
    put(
        store,
        sitting(1, old, 600),
        stint(Y, old, 300, sitting_key=1),
        answer(old),
        setting(old),
        sitting(2, NOON, 600),
        stint(Y, NOON, 300, sitting_key=2),
        answer(NOON),
        setting(NOON),
        preference(old),
    )


def purge(store: st.Store, settings: MemorySettings, today: str = DAY) -> int:
    gone = total = 0
    with store.write(NOON):
        store.summarise_closed_days(today, NOON)
    while True:
        with store.write(NOON):
            gone = store.purge_step(today, settings)
        if not gone:
            return total
        total += gone


def test_rows_past_their_limit_are_gone_after_the_purge_and_newer_ones_stay(
    store: st.Store,
) -> None:
    _old_and_new(store, 100)
    purge(store, MemorySettings(enabled=True))  # 90, 180, 365, 365
    file = file_of(store)
    assert [row[1] for row in table(file, "sitting")] == [DAY]
    assert [row[3] for row in table(file, "app_stint")] == [DAY]
    assert [row[0] for row in table(file, "day_hour")] == [DAY]
    assert [row[0] for row in table(file, "hour_app")] == [DAY]
    assert count(file, "interaction") == 2 and count(file, "preference_event") == 3
    assert count(file, "day_summary") == 2 and count(file, "day_app") == 2  # kept a year
    assert count(file, "preference") == 1  # kept until changed or deleted
    # The day's summary outlives its sittings with the figures it had.
    assert rows(file, "SELECT active_s, sittings FROM day_summary ORDER BY day LIMIT 1") == [
        (600, 1)
    ]


def test_a_lower_limit_purges_what_the_higher_one_kept(store: st.Store) -> None:
    _old_and_new(store, 100)
    kept = MemorySettings(enabled=True, retain_answers_days=180, retain_history_days=365)
    purge(store, kept)
    assert count(file_of(store), "interaction") == 2
    lower = replace(kept, retain_answers_days=30, retain_history_days=30, retain_summaries_days=30)
    assert purge(store, lower) > 0
    file = file_of(store)
    assert count(file, "interaction") == 1 and count(file, "preference_event") == 1
    assert [row[0] for row in table(file, "day_summary")] == [DAY]
    assert [row[0] for row in table(file, "day_app")] == [DAY]
    assert count(file, "preference") == 1


def test_the_purge_works_in_chunks(store: st.Store) -> None:
    old = NOON - 200 * DAY_S
    with store.write(NOON):
        for n in range(120):
            store.put(answer(old + n))
    with store.write(NOON):
        assert store.purge_step(DAY, MemorySettings(enabled=True), limit=50) == 50
    assert count(file_of(store), "interaction") == 70


def test_a_clock_more_than_seven_days_from_the_last_flush_is_not_trusted(
    store: st.Store,
) -> None:
    assert store.clock_ok(NOON + 400 * DAY_S)  # nothing was ever flushed
    put(store, answer(NOON), now=NOON)
    assert store.clock_ok(NOON + 7 * DAY_S)
    assert not store.clock_ok(NOON + 7 * DAY_S + 1)
    assert not store.clock_ok(NOON + 365 * DAY_S)
    assert not store.clock_ok(NOON - 8 * DAY_S)


def test_when_the_file_is_too_large_the_oldest_sittings_and_stints_go_first(
    store: st.Store,
) -> None:
    with store.write(NOON):
        for n in range(40):
            start = NOON - (41 - n) * DAY_S
            store.put(sitting(n + 1, start, 600))
            store.put(stint(Y, start, 300, sitting_key=n + 1))
        store.put(answer(NOON - 40 * DAY_S))
    with store.write(NOON):
        assert store.trim_oldest(DAY, limit=10) == 20
    file = file_of(store)
    assert [row[0] for row in table(file, "sitting")] == list(range(11, 41))
    assert [row[0] for row in table(file, "app_stint")] == list(range(11, 41))
    assert count(file, "interaction") == 1  # answers are not what is trimmed
    assert count(file, "day_app") == 40  # and the daily totals stay


def test_free_pages_are_given_back_and_the_used_size_shrinks(store: st.Store) -> None:
    with store.write(NOON):
        for n in range(3000):
            store.put(answer(NOON + n))
    before, on_disk = store.used_bytes(), store.file_bytes()
    with store.write(NOON):
        store.delete_category(Category.ANSWERS)
    assert store.used_bytes() < before
    while store.vacuum_step(pages=64):
        pass
    assert store.file_bytes() < on_disk


# -- A damaged file, a newer file, a migration ---------------------------------------------


def test_a_damaged_file_is_replaced_by_an_empty_one_and_no_copy_is_kept(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    store = st.Store.open(folder, now=NOON)
    put(store, answer(NOON, bundle_id=X, app_category="code"))
    store.close()
    data = bytearray((folder / st.FILENAME).read_bytes())
    data[4096 : 4096 * 12] = b"\xff" * (4096 * 11)  # the schema pages are gone
    (folder / st.FILENAME).write_bytes(bytes(data))

    again = st.Store.open(folder, now=NOON)
    try:
        assert again.replaced_damaged
        assert count(file_of(again), "interaction") == 0 and again.consent_version() == 0
    finally:
        again.close()
    assert sorted(p.name for p in folder.iterdir()) == [st.FILENAME]
    assert X.encode() not in (folder / st.FILENAME).read_bytes()


def test_a_file_that_is_not_a_database_at_all_is_replaced_too(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    folder.mkdir()
    (folder / st.FILENAME).write_bytes(b"this is not a memory file" * 100)
    store = st.Store.open(folder, now=NOON)
    try:
        assert store.replaced_damaged and store.meta()["schema_version"] == "1"
    finally:
        store.close()


def test_a_file_from_a_newer_moyena_is_neither_opened_nor_deleted(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    store = st.Store.open(folder, now=NOON)
    put(store, answer(NOON))
    store.close()
    conn = sqlite3.connect(folder / st.FILENAME)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    before = (folder / st.FILENAME).read_bytes()

    with pytest.raises(st.NewerSchemaError):
        st.Store.open(folder, now=NOON)
    assert (folder / st.FILENAME).read_bytes() == before
    assert sorted(p.name for p in folder.iterdir()) == [st.FILENAME]


def test_a_busy_file_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "m"
    store = st.Store.open(folder, now=NOON)
    put(store, answer(NOON))
    store.close()
    monkeypatch.setattr(st, "BUSY_TIMEOUT_MS", 50)
    holder = sqlite3.connect(folder / st.FILENAME)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(st.StoreUnavailableError):
            st.Store.open(folder, now=NOON)
    finally:
        holder.rollback()
        holder.close()
    assert count(folder / st.FILENAME, "interaction") == 1  # nothing was deleted


def test_a_migration_leaves_no_backup_behind_and_a_failed_one_leaves_the_file_as_it_was(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "m"
    store = st.Store.open(folder, now=NOON)
    put(store, answer(NOON))
    store.close()

    def add_a_table(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE later (n INTEGER PRIMARY KEY) STRICT")

    def fails(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE half (n INTEGER PRIMARY KEY) STRICT")
        raise RuntimeError("no")

    with pytest.raises(st.MigrationError):
        st.Store.open(folder, now=NOON, migrations={1: fails}, target=2)
    assert sorted(p.name for p in folder.iterdir()) == [st.FILENAME]
    assert rows(folder / st.FILENAME, "PRAGMA user_version") == [(1,)]

    moved = st.Store.open(folder, now=NOON, migrations={1: add_a_table}, target=2)
    try:
        assert moved.meta()["schema_version"] == "2"
        assert count(file_of(moved), "interaction") == 1
    finally:
        moved.close()
    assert sorted(p.name for p in folder.iterdir()) == [st.FILENAME]


def test_an_error_says_what_kind_it_was_and_nothing_of_the_value(store: st.Store) -> None:
    bad = replace(answer(NOON), reply="Something The User Typed")
    with pytest.raises(sqlite3.IntegrityError) as caught, store.write(NOON):
        store.put(bad)
    assert st.classify(caught.value) == st.CONSTRAINT
    assert "Something" not in str(caught.value)
    assert count(file_of(store), "interaction") == 0  # rolled back whole
    assert st.classify(OSError("disk")) == st.IO
    assert st.classify(st._DamagedError("x")) == st.CORRUPT
