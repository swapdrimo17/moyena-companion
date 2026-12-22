"""The Memory window: look at, export and delete what is stored.

A small fake port stands in for the memory service. It records every call
and answers nothing by itself: a test delivers each result when it wants
to, so "Loading…", late answers and unconfirmed deletes can all be seen.
The canaries "ZZCANARY App" and com.zzcanary.app must never reach a log.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from moyena.app import create_qt_app
from moyena.memory.contract import (
    Category,
    CountsQuery,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryEvent,
    MemoryPort,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    NullMemory,
    OnDone,
    OnResult,
    PreferenceKey,
    QueryResult,
    TablePageQuery,
)
from moyena.ui import memory_window
from moyena.ui.memory_window import (
    COLUMNS,
    DELETED,
    DELETING,
    EMPTY,
    EXPORT_FAILED,
    EXPORTED,
    EXPORTING,
    INCOMPLETE,
    KNOWS_FOOTNOTE_ACTIVITY,
    KNOWS_FOOTNOTE_APPS,
    LOADING,
    MEMORY_OFF,
    MISSING,
    NOT_CONFIRMED,
    PREF_NOT_SAVED,
    PREF_SAVED,
    PREFERENCES_LOADING,
    Q_TURN_OFF,
    ROW_ID,
    SYNCED_WARNING,
    TABLES,
    UNAVAILABLE,
    MemoryWindow,
    RecordGrid,
    columns_of,
    group_of,
    knows_footnote,
    synced_folder,
)

CANARY_ID = "com.zzcanary.app"
CANARY_NAME = "ZZCANARY App"
OTHER_ID = "org.example.editor"
NOON_UTC = 1_797_422_400  # 2026-12-16 12:00:00 UTC
TODAY = "2026-12-17"

# Schema version 1: the design's tables, and the two the addendum adds.
SCHEMA: dict[str, tuple[str, ...]] = {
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
    "sitting_app": ("sitting_id", "app_id", "active_s", "stints"),
    "hour_app": ("day", "hour", "app_id", "active_s"),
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
    "legacy_reply_count": ("topic", "outcome", "count", "imported_at"),
    "meta": ("key", "value"),
}
WORDS = {"day": "2026-12-16", "first_day": "2026-12-01", "last_day": "2026-12-16"}


def synthetic_row(table: str, n: int = 1) -> dict[str, object]:
    """One row of ``table`` with a value in every column of the schema."""
    row: dict[str, object] = {}
    for column in SCHEMA[table]:
        if column == "bundle_id":
            row[column] = CANARY_ID
        elif column in WORDS:
            row[column] = WORDS[column]
        elif column.endswith(("_at", "_id")) or column == "at":
            row[column] = NOON_UTC + n if column.endswith("at") else n
        elif column.endswith(("_s", "_q", "_min", "_version")) or column in (
            "hour",
            "stints",
            "sittings",
            "answered",
            "count",
            "dirty",
            "capped",
        ):
            row[column] = 1 if column in ("dirty", "capped") else 15 * n
        else:
            row[column] = f"{column}_{n}"
    return row


class FakePort:
    """A ``MemoryPort`` that records every call and answers when told to."""

    def __init__(self) -> None:
        self.state = MemoryState.ON
        self.generation = 1
        self.preferences_loaded = True
        self.stated: dict[PreferenceKey, str] = {}
        self.asked: list[MemoryQuery] = []  # every query, in order
        self.waiting: list[tuple[MemoryQuery, OnResult]] = []
        self.forgets: list[ForgetScope] = []
        self.forget_done: list[OnDone | None] = []
        self.exports: list[tuple[Path, OnDone]] = []
        self.listeners: list[Callable[[ForgetScope], None]] = []

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return self.stated

    def submit(self, event: MemoryEvent) -> None:
        raise AssertionError("the Memory window records nothing")

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        for listener in self.listeners:
            listener(scope)
        self.forgets.append(scope)
        self.forget_done.append(on_done)

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        raise AssertionError("not the window's business")

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        self.listeners.append(listener)

    def tick(self, wall: float, monotonic: float) -> None:
        raise AssertionError("not the window's business")

    def flush(self) -> None:
        raise AssertionError("not the window's business")

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        self.asked.append(query)
        self.waiting.append((query, on_result))

    def export(self, path: Path, on_done: OnDone) -> None:
        self.exports.append((path, on_done))

    def close(self, timeout_s: float = 2.0) -> None:
        raise AssertionError("not the window's business")

    # -- for the tests ---------------------------------------------------------

    def answer(
        self,
        query: MemoryQuery,
        *rows: Mapping[str, object],
        ok: bool = True,
        generation: int | None = None,
        complete: bool = True,
    ) -> None:
        """Deliver the result of the newest waiting ``query``."""
        at = max(i for i, (q, _cb) in enumerate(self.waiting) if q == query)
        _query, on_result = self.waiting.pop(at)
        on_result(
            QueryResult(
                generation=self.generation if generation is None else generation,
                rows=tuple(rows) if ok else (),
                ok=ok,
                complete=complete,
            )
        )

    def is_waiting(self, query: MemoryQuery) -> bool:
        return any(q == query for q, _cb in self.waiting)

    def confirm_forget(self, ok: bool, at: int = -1) -> None:
        on_done = self.forget_done[at]
        assert on_done is not None  # the window always wants to know
        on_done(ok)


class Rig:
    """A window with everything it is given, and a record of what it did."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        settings: MemorySettings | None = None,
        awareness: bool = True,
        port: MemoryPort | None = None,
    ) -> None:
        create_qt_app([])
        self.fake = FakePort()
        self.settings = settings or MemorySettings(enabled=True)
        self.awareness = awareness
        self.saved: list[MemorySettings] = []
        self.turned_off: list[bool] = []
        self.questions: list[str] = []
        self.says_yes = True  # the answer to "are you sure?"
        self.keep_or_delete: bool | None = None  # the answer to "keep or delete?"
        self.turn_off_asked = 0
        self.export_path: Path | None = None
        self.notices: list[str] = []
        self.names = {CANARY_ID: CANARY_NAME}
        self.name_lookups = 0
        self.home = tmp_path / "home"
        self.window = MemoryWindow(
            port=port or self.fake,
            settings=lambda: self.settings,
            on_settings=self._save,
            on_turn_off=self.turned_off.append,
            app_name=self._name,
            awareness_on=lambda: self.awareness,
            choose_export_path=lambda: self.export_path,
            notices=lambda: self.notices,
            confirm=self._confirm,
            ask_turn_off=self._ask_turn_off,
            home=self.home,
            today=lambda: TODAY,
        )

    def _save(self, settings: MemorySettings) -> None:
        self.saved.append(settings)
        self.settings = settings

    def _name(self, bundle_id: str) -> str:
        self.name_lookups += 1
        return self.names.get(bundle_id, "")

    def _confirm(self, text: str) -> bool:
        self.questions.append(text)
        return self.says_yes

    def _ask_turn_off(self) -> bool | None:
        self.turn_off_asked += 1
        return self.keep_or_delete

    def open(self, tab: str = "Overview") -> MemoryWindow:
        self.window.show()
        self.go_to(tab)
        return self.window

    def go_to(self, tab: str) -> None:
        tabs = self.window.tabs
        names = [tabs.tabText(i) for i in range(tabs.count())]
        tabs.setCurrentIndex(names.index(tab))

    def records(self, table: str, *rows: Mapping[str, object]) -> RecordGrid:
        """Open the Records tab on ``table`` and deliver ``rows`` for it."""
        window = self.open("Records")
        window.table_box.setCurrentIndex(TABLES.index(table))
        self.fake.answer(TablePageQuery(table, 0, 200), *rows)
        return window.records_grid

    def apps(self, *rows: Mapping[str, object]) -> None:
        """Deliver the app records the window reads for names."""
        self.fake.answer(TablePageQuery("app", 0, 200), *rows)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    yield r
    r.window.close()


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


APP_ROW: dict[str, object] = {
    "app_id": 7,
    "bundle_id": CANARY_ID,
    "category": "other",
    "first_day": "2026-12-01",
    "last_day": "2026-12-16",
}


# -- nothing happens while it is hidden ------------------------------------------------


def test_nothing_is_queried_while_the_window_is_hidden(rig: Rig) -> None:
    window = rig.window
    assert rig.fake.asked == []  # built, never shown
    window.refresh()
    window.table_box.setCurrentIndex(3)
    rig.go_to("Days")
    rig.go_to("Preferences")
    assert rig.fake.asked == [] and not window.refreshing
    assert rig.name_lookups == 0
    window.show()
    assert rig.fake.asked != [] and window.refreshing
    window.hide()
    asked = len(rig.fake.asked)
    window.refresh()
    rig.go_to("Records")
    window.table_box.setCurrentIndex(5)
    assert len(rig.fake.asked) == asked and not window.refreshing


def test_a_hidden_window_holds_no_row_and_takes_no_late_answer(rig: Rig) -> None:
    grid = rig.records("app", APP_ROW)
    rig.apps(APP_ROW)
    window = rig.window
    assert CANARY_NAME in grid.cell(0, "bundle_id")
    assert window.app_box.itemData(0) == CANARY_ID
    rig.go_to("Days")
    window.hide()
    assert grid.row_count == 0 and CANARY_NAME not in grid.message.text()
    assert window.app_box.itemData(0) is None and CANARY_NAME not in window.app_box.itemText(0)
    # An answer to a question asked before it was hidden changes nothing.
    rig.fake.answer(TablePageQuery("day_summary", 0, 200), synthetic_row("day_summary"))
    assert window.days_grid.row_count == 0


# -- loading, rows, failures -----------------------------------------------------------


def test_a_tab_says_loading_until_its_rows_arrive(rig: Rig) -> None:
    window = rig.open("Days")
    grid = window.days_grid
    assert grid.message.text() == LOADING and grid.row_count == 0
    assert rig.fake.is_waiting(TablePageQuery("day_summary", 0, 200))
    rig.fake.answer(
        TablePageQuery("day_summary", 0, 200),
        synthetic_row("day_summary", 1),
        synthetic_row("day_summary", 2),
    )
    assert grid.row_count == 2 and grid.message.text() == ""
    assert grid.cell(0, "day") == "2026-12-16"


def test_an_empty_table_says_so(rig: Rig) -> None:
    grid = rig.records("sitting")
    assert grid.row_count == 0 and grid.message.text() == EMPTY


def test_a_result_read_before_everything_was_forgotten_is_ignored(rig: Rig) -> None:
    window = rig.open("Days")
    query = TablePageQuery("day_summary", 0, 200)
    rig.fake.generation = 5
    rig.fake.answer(query, synthetic_row("day_summary"), generation=4)
    grid = window.days_grid
    assert grid.row_count == 0 and grid.message.text() == LOADING
    assert rig.fake.is_waiting(query)  # asked once more
    rig.fake.answer(query, synthetic_row("day_summary"), generation=4)
    assert grid.row_count == 0 and grid.message.text() == UNAVAILABLE
    assert not rig.fake.is_waiting(query)  # and not for ever
    window.refresh_button.click()
    rig.fake.answer(query, synthetic_row("day_summary"), generation=5)
    assert grid.row_count == 1


def test_only_the_newest_question_of_a_tab_is_answered(rig: Rig) -> None:
    window = rig.open("Records")
    window.table_box.setCurrentIndex(TABLES.index("sitting"))
    window.table_box.setCurrentIndex(TABLES.index("meta"))
    older = next(cb for q, cb in rig.fake.waiting if q == TablePageQuery("sitting", 0, 200))
    older(QueryResult(generation=1, rows=(synthetic_row("sitting"),)))
    assert window.records_grid.row_count == 0  # the sitting rows came too late
    rig.fake.answer(TablePageQuery("meta", 0, 200), {"key": "schema_version", "value": "1"})
    assert window.records_grid.columns() == ["key", "value"]


def test_a_failed_read_shows_a_plain_message(rig: Rig) -> None:
    window = rig.open("Days")
    rig.fake.answer(TablePageQuery("day_summary", 0, 200), ok=False)
    assert window.days_grid.message.text() == UNAVAILABLE and window.days_grid.row_count == 0
    rig.go_to("Overview")
    rig.fake.answer(CountsQuery(), ok=False)
    assert window.counts_label.text() == UNAVAILABLE


def test_with_memory_off_the_window_says_so_and_still_opens(tmp_path: Path) -> None:
    rig = Rig(tmp_path, settings=MemorySettings(), port=NullMemory())
    window = rig.open("Overview")
    assert "Memory: off" in window.state_label.text()
    assert window.counts_label.text() == MEMORY_OFF
    assert "choose Memory" in window.hint_label.text()
    assert not any(box.isEnabled() for box in window.choice_boxes.values())
    assert not window.turn_off_button.isEnabled()
    rig.go_to("Days")
    assert window.days_grid.message.text() == MEMORY_OFF
    window.close()


def test_a_result_cut_short_says_that_not_everything_was_read(rig: Rig) -> None:
    window = rig.open("Days")
    rig.fake.answer(
        TablePageQuery("day_summary", 0, 200), synthetic_row("day_summary"), complete=False
    )
    assert window.days_grid.row_count == 1 and window.days_grid.message.text() == INCOMPLETE


# -- every table, every column ---------------------------------------------------------


def test_the_picker_lists_every_table_of_the_schema(rig: Rig) -> None:
    box = rig.window.table_box
    assert [box.itemData(i) for i in range(box.count())] == list(TABLES)
    assert set(TABLES) == set(SCHEMA) and len(TABLES) == 13


def test_every_column_of_the_schema_has_a_label() -> None:
    for table, columns in SCHEMA.items():
        assert tuple(COLUMNS[table]) == columns, table
        for column in columns:
            assert group_of(table, column) in ("Seen", "Estimated", "You told me", "Bookkeeping")


@pytest.mark.parametrize("table", TABLES)
def test_every_column_a_result_carries_is_shown(rig: Rig, table: str) -> None:
    """Also a column nobody has labelled yet: nothing stored may go unshown."""
    row = {**synthetic_row(table), "zz_new_column": "new"}
    grid = rig.records(table, row, synthetic_row(table, 2))
    assert grid.columns() == [*SCHEMA[table], "zz_new_column"]
    assert set(grid.columns()) == set(row)
    headers = grid.headers()
    assert len(headers) == len(row)
    for column, header in zip(grid.columns(), headers, strict=True):
        assert header.endswith(group_of(table, column)), column
        assert grid.cell(0, column) != ""
    assert headers[-1] == "zz_new_column\nNot labelled"
    assert grid.cell(0, "zz_new_column") == "new"
    assert grid.cell(1, "zz_new_column") == MISSING  # the second row has no such value


def test_a_grid_that_dropped_a_column_would_be_caught() -> None:
    rows = [{"day": "2026-12-16", "hour": 9}, {"day": "2026-12-16", "surprise": 1}]
    assert columns_of("day_hour", rows) == ["day", "hour", "surprise"]
    assert columns_of("no_such_table", rows) == ["day", "hour", "surprise"]


def test_columns_are_labelled_by_how_moyena_knows_them() -> None:
    seen = [
        ("app", "bundle_id"),
        ("sitting", "started_at"),
        ("sitting", "ended_at"),
        ("app_stint", "started_at"),
        ("interaction", "reply"),
    ]
    for table, column in seen:
        assert group_of(table, column) == "Seen", (table, column)
    for table in TABLES:
        if "active_s" in COLUMNS[table]:
            assert group_of(table, "active_s") == "Estimated", table
    for table in ("day_summary", "day_hour", "day_app"):
        assert {group_of(table, c) for c in COLUMNS[table]} == {"Estimated"}, table
    for table in ("preference", "preference_event"):
        groups = {group_of(table, c) for c in COLUMNS[table] if c != ROW_ID[table]}
        assert groups == {"You told me"}, table
    assert group_of("sitting", "sitting_id") == "Bookkeeping"
    assert group_of("meta", "value") == "Bookkeeping"


def test_values_are_written_out_readably_with_the_stored_number_beside(rig: Rig) -> None:
    row = {
        "sitting_id": 3,
        "day": "2026-12-16",
        "started_at": NOON_UTC,
        "ended_at": NOON_UTC + 5400,
        "utc_offset_min": -300,
        "active_s": 5400,
        "start_kind": "unlock",
        "end_reason": None,
    }
    grid = rig.records("sitting", row)
    assert grid.cell(0, "started_at") == f"2026-12-16 07:00:00 ({NOON_UTC})"
    assert grid.cell(0, "active_s") == "1 h 30 min (5400 s)"
    assert grid.cell(0, "utc_offset_min") == "-300 min"
    assert grid.cell(0, "end_reason") == MISSING  # missing stays missing, never a guess
    summary = {**synthetic_row("day_summary"), "first_activity_q": 555, "dirty": 0}
    grid = rig.records("day_summary", summary)
    assert grid.cell(0, "first_activity_q") == "09:15 (555)"
    assert grid.cell(0, "dirty") == "no" and grid.cell(0, "capped") == "yes"


def test_an_app_is_shown_by_name_with_its_identifier_beside(rig: Rig) -> None:
    other = {**APP_ROW, "app_id": 8, "bundle_id": OTHER_ID}
    grid = rig.records("app", APP_ROW, other)
    assert grid.cell(0, "bundle_id") == f"{CANARY_NAME} ({CANARY_ID})"
    assert grid.cell(1, "bundle_id") == OTHER_ID  # no name known: the identifier alone
    # A table that holds the app's record number shows the app once its record is read.
    grid = rig.records("day_app", {"day": "2026-12-16", "app_id": 7, "active_s": 60, "stints": 2})
    assert grid.cell(0, "app_id") == "record 7"
    rig.apps(APP_ROW, other)
    assert grid.cell(0, "app_id") == f"{CANARY_NAME} ({CANARY_ID})"


def test_a_name_is_shown_as_plain_text_on_one_line(rig: Rig) -> None:
    rig.names[CANARY_ID] = "<b>Bold</b>\n&amp;" + "x" * 300
    grid = rig.records("app", APP_ROW)
    text = grid.cell(0, "bundle_id")
    assert text.startswith("<b>Bold</b> &amp;") and "\n" not in text and len(text) < 300
    window = rig.window
    for label in window.findChildren(QLabel):
        assert label.textFormat() is Qt.TextFormat.PlainText


def test_a_name_lookup_that_fails_leaves_the_identifier(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    def broken(_bundle_id: str) -> str:
        raise RuntimeError("no such app")

    rig.window._app_name = broken
    grid = rig.records("app", APP_ROW)
    assert grid.cell(0, "bundle_id") == CANARY_ID
    rig.window.close()


def test_records_are_read_a_page_of_two_hundred_at_a_time(rig: Rig) -> None:
    window = rig.open("Records")
    window.table_box.setCurrentIndex(TABLES.index("interaction"))
    pager = window.records_pager
    assert not pager.next_button.isEnabled() and not pager.previous_button.isEnabled()
    page = [synthetic_row("interaction", n) for n in range(1, 201)]
    rig.fake.answer(TablePageQuery("interaction", 0, 200), *page)
    assert window.records_grid.row_count == 200
    assert pager.next_button.isEnabled() and not pager.previous_button.isEnabled()
    assert pager.label.text() == "Records 1 to 200"
    pager.next_button.click()
    assert window.records_grid.message.text() == LOADING
    rig.fake.answer(TablePageQuery("interaction", 200, 200), synthetic_row("interaction", 201))
    assert window.records_grid.row_count == 1
    assert pager.previous_button.isEnabled() and not pager.next_button.isEnabled()
    assert pager.label.text() == "Records 201 to 201"
    window.table_box.setCurrentIndex(TABLES.index("meta"))  # another table starts at its first page
    assert rig.fake.is_waiting(TablePageQuery("meta", 0, 200))


# -- the overview ----------------------------------------------------------------------


def test_the_overview_shows_the_state_the_file_and_the_notices(rig: Rig) -> None:
    rig.notices = ["Memory stopped itself: the writer did not answer.", "second\nnotice"]
    window = rig.open("Overview")
    assert window.state_label.text() == "Memory: on."
    assert window.counts_label.text() == LOADING
    rig.fake.answer(
        CountsQuery(),
        {"size_bytes": 20480, "oldest_day": "2026-09-01", "newest_day": "2026-12-16"},
        {"table": "sitting", "rows": 12},
        {"table": "interaction", "rows": 40},
        {"table": "meta", "rows": 9},
    )
    text = window.counts_label.text()
    for line in (
        "File size: 20.0 KB",
        "Oldest day: 2026-09-01",
        "Newest day: 2026-12-16",
        "Sittings: 12",
        "Answers you clicked: 40",
        "Bookkeeping: 9",
    ):
        assert line in text.splitlines(), line
    notices = window.notices_label.text().splitlines()
    assert notices == ["• Memory stopped itself: the writer did not answer.", "• second notice"]
    rig.fake.state = MemoryState.PAUSED
    rig.notices = ["x" * 5000, *(f"notice {n}" for n in range(50))]
    window._sync()
    shown = window.notices_label.text().splitlines()
    assert len(shown) == 10 and len(shown[0]) <= 302  # bounded, however much is passed in
    rig.notices = []
    window._sync()
    assert "paused" in window.state_label.text() and window.notices_label.text() == "None."


def test_the_overview_shows_whatever_the_counts_carry(rig: Rig) -> None:
    window = rig.open("Overview")
    rig.fake.answer(CountsQuery(), {"app": 2, "day_summary": 30, "size_bytes": 512, "pages": 4})
    lines = window.counts_label.text().splitlines()
    assert lines == ["File size: 512 bytes", "pages: 4", "Apps: 2", "Daily summaries: 30"]


def test_the_three_choices_are_switches_that_save_the_setting(rig: Rig) -> None:
    window = rig.open("Overview")
    boxes = window.choice_boxes
    assert boxes[Category.ANSWERS].isChecked() and boxes[Category.ACTIVITY].isChecked()
    assert not boxes[Category.APPS].isChecked()
    boxes[Category.ACTIVITY].click()
    assert rig.saved == [MemorySettings(enabled=True, activity=False)]
    assert rig.questions == []  # turning a choice off needs no question
    boxes[Category.ANSWERS].click()
    assert rig.saved[-1] == MemorySettings(enabled=True, activity=False, answers=False)
    assert rig.fake.forgets == []  # what is stored stays until it is deleted


def test_turning_apps_on_shows_its_explanation_and_can_be_refused(rig: Rig) -> None:
    window = rig.open("Overview")
    box = window.choice_boxes[Category.APPS]
    rig.says_yes = False
    box.click()
    assert len(rig.questions) == 1 and "Private apps are never kept" in rig.questions[0]
    assert rig.saved == [] and not box.isChecked()
    rig.says_yes = True
    box.click()
    assert rig.saved == [MemorySettings(enabled=True, apps=True)] and box.isChecked()
    box.click()  # off again: no question
    assert len(rig.questions) == 2 and not rig.saved[-1].apps


def test_activity_and_apps_cannot_be_turned_on_while_app_awareness_is_off(tmp_path: Path) -> None:
    rig = Rig(tmp_path, settings=MemorySettings(enabled=True, activity=False), awareness=False)
    window = rig.open("Overview")
    boxes = window.choice_boxes
    assert boxes[Category.ANSWERS].isEnabled()
    for category in (Category.ACTIVITY, Category.APPS):
        assert not boxes[category].isEnabled()
        assert "Needs App Awareness" in window.choice_notes[category].text()
    window._choose(Category.APPS, True)  # not possible by hand; still refused
    assert rig.saved == [] and rig.questions == []
    window.close()


def test_a_choice_left_on_can_still_be_turned_off_without_app_awareness(tmp_path: Path) -> None:
    rig = Rig(tmp_path, settings=MemorySettings(enabled=True, apps=True), awareness=False)
    window = rig.open("Overview")
    box = window.choice_boxes[Category.APPS]
    assert box.isChecked() and box.isEnabled()
    assert "Not recording now" in window.choice_notes[Category.APPS].text()
    box.click()
    assert rig.saved == [MemorySettings(enabled=True, apps=False)]
    assert not box.isEnabled()  # and not back on until App Awareness is on
    window.close()


# -- deleting --------------------------------------------------------------------------


def test_delete_this_day_forgets_that_day_and_says_deleted_only_when_confirmed(rig: Rig) -> None:
    window = rig.open("Days")
    rig.fake.answer(TablePageQuery("day_summary", 0, 200), synthetic_row("day_summary"))
    button = window.days_grid.action_buttons[0]
    assert button is not None and button.text() == "Delete this day"
    button.click()
    assert rig.fake.forgets == [ForgetDay("2026-12-16")]
    assert len(rig.questions) == 1 and "2026-12-16" in rig.questions[0]
    assert window.status.text() == DELETING and window.deleting
    assert window.days_grid.row_count == 0  # what is being forgotten is no longer shown
    pump(lambda: rig.fake.is_waiting(TablePageQuery("day_summary", 0, 200)))
    assert window.status.text() == DELETING  # reading again is not a confirmation
    rig.fake.confirm_forget(True)
    assert window.status.text() == DELETED and not window.deleting
    assert "Deleted" in DELETED


def test_a_delete_that_is_not_confirmed_never_says_deleted(rig: Rig) -> None:
    window = rig.open("Data")
    window.recent_button.click()
    assert window.status.text() == DELETING
    rig.fake.confirm_forget(False)
    assert window.status.text() == NOT_CONFIRMED and "Deleted" not in window.status.text()


def test_a_delete_that_is_never_answered_stays_deleting(rig: Rig) -> None:
    window = rig.open("Data")
    window.everything_button.click()
    window.hide()
    window.show()
    assert window.status.text() == DELETING and window.deleting


def test_two_deletes_say_deleted_only_when_both_are_confirmed(rig: Rig) -> None:
    window = rig.open("Data")
    window.recent_button.click()
    window.everything_button.click()
    rig.fake.confirm_forget(True, at=0)
    assert window.status.text() == DELETING
    rig.fake.confirm_forget(False, at=1)
    assert window.status.text() == NOT_CONFIRMED
    window.recent_button.click()
    rig.fake.confirm_forget(True)
    assert window.status.text() == DELETED  # a later delete is judged by itself


def test_saying_no_to_the_question_deletes_nothing(rig: Rig) -> None:
    window = rig.open("Data")
    rig.says_yes = False
    window.everything_button.click()
    window.recent_button.click()
    window.category_button.click()
    window.delete_today()
    assert len(rig.questions) == 4
    assert rig.fake.forgets == [] and window.status.text() == "" and not window.deleting


def test_each_button_on_the_data_tab_forgets_exactly_its_scope(rig: Rig) -> None:
    window = rig.open("Data")
    rig.apps(APP_ROW, {**APP_ROW, "app_id": 8, "bundle_id": OTHER_ID})
    window.recent_button.click()
    assert rig.fake.forgets == [ForgetRecentChoices(7)]
    assert window.recent_button.text() == "Forget my recent choices (7 days)"
    window.everything_button.click()
    assert rig.fake.forgets[1:] == [ForgetEverything()]
    assert "memory turns off until you turn it on again" in rig.questions[1]
    for at, category in enumerate(Category):
        window.category_box.setCurrentIndex(at)
        window.category_button.click()
        assert rig.fake.forgets[-1] == ForgetCategory(category)
    assert len(rig.fake.forgets) == 5 and len(rig.questions) == 5  # one question each
    assert all("cannot be undone" in q for q in rig.questions)


def test_delete_an_app_forgets_that_app(rig: Rig) -> None:
    window = rig.open("Data")
    assert not window.app_button.isEnabled()  # no app record read yet
    rig.apps(APP_ROW, {**APP_ROW, "app_id": 8, "bundle_id": OTHER_ID})
    box = window.app_box
    assert [box.itemData(i) for i in range(box.count())] == [CANARY_ID, OTHER_ID]
    assert box.itemText(0) == f"{CANARY_NAME} ({CANARY_ID})"
    box.setCurrentIndex(1)
    window.app_button.click()
    assert rig.fake.forgets == [ForgetApp(OTHER_ID)]
    assert OTHER_ID in rig.questions[0]


def test_a_long_list_of_apps_is_read_page_by_page(rig: Rig) -> None:
    window = rig.open("Data")
    first = [{**APP_ROW, "app_id": n, "bundle_id": f"org.example.app{n:03d}"} for n in range(200)]
    rig.apps(*first)
    rig.fake.answer(
        TablePageQuery("app", 200, 200), {**APP_ROW, "app_id": 200, "bundle_id": OTHER_ID}
    )
    assert window.app_box.count() == 201
    assert not rig.fake.is_waiting(TablePageQuery("app", 400, 200))


@pytest.mark.parametrize("table", sorted(set(ROW_ID) - {"app"}))
def test_delete_this_record_forgets_that_record(rig: Rig, table: str) -> None:
    grid = rig.records(table, synthetic_row(table, 4), synthetic_row(table, 5))
    button = grid.action_buttons[1]
    assert button is not None and button.text() == "Delete this record"
    button.click()
    assert rig.fake.forgets == [ForgetRecord(table, 5)]
    assert rig.window.status.text() == DELETING
    rig.fake.confirm_forget(True)
    assert rig.window.status.text() == DELETED
    assert rig.fake.is_waiting(TablePageQuery(table, 0, 200))  # and reads the table again


def test_an_app_record_is_deleted_as_the_app(rig: Rig) -> None:
    """By identifier, so that whatever is held about it while it runs goes too."""
    grid = rig.records("app", APP_ROW)
    button = grid.action_buttons[0]
    assert button is not None
    button.click()
    assert rig.fake.forgets == [ForgetApp(CANARY_ID)]


@pytest.mark.parametrize("table", sorted(set(TABLES) - set(ROW_ID)))
def test_a_table_without_record_numbers_offers_no_row_delete(rig: Rig, table: str) -> None:
    grid = rig.records(table, synthetic_row(table))
    assert grid.action_buttons == [None]


def test_a_row_without_its_record_number_cannot_be_deleted(rig: Rig) -> None:
    row = synthetic_row("sitting")
    del row["sitting_id"]
    grid = rig.records("sitting", row, {**row, "sitting_id": True})
    assert grid.action_buttons == [None, None]


def test_delete_today_forgets_the_day_that_has_no_row_yet(rig: Rig) -> None:
    window = rig.open("Days")
    window.today_button.click()
    assert rig.fake.forgets == [ForgetDay(TODAY)]
    assert "today" in rig.questions[0]


def test_a_forget_from_elsewhere_empties_the_window_and_reads_again(rig: Rig) -> None:
    grid = rig.records("app", APP_ROW)
    rig.apps(APP_ROW)
    assert grid.row_count == 1
    asked = len(rig.fake.asked)
    for listener in rig.fake.listeners:  # "Clear what Moyena knows", an app made private
        listener(ForgetApp(CANARY_ID))
    assert grid.row_count == 0 and grid.message.text() == LOADING
    assert rig.window.app_box.itemData(0) is None
    assert len(rig.fake.asked) == asked  # not inside the forget: it is not handed over yet
    pump(lambda: len(rig.fake.asked) > asked)
    assert rig.fake.is_waiting(TablePageQuery("app", 0, 200))
    assert rig.window.status.text() == ""  # not this window's delete: it claims nothing


def test_rows_read_before_a_delete_do_not_stay_on_another_tab(rig: Rig) -> None:
    grid = rig.records("interaction", synthetic_row("interaction"))
    rig.go_to("Data")
    rig.fake.listeners.clear()  # a port that tells nobody
    rig.window.everything_button.click()
    assert grid.row_count == 1  # still what was read; nothing confirmed yet
    rig.fake.confirm_forget(True)
    assert grid.row_count == 0
    rig.go_to("Records")
    assert rig.fake.is_waiting(TablePageQuery("interaction", 0, 200))


# -- turning memory off ----------------------------------------------------------------


def test_turning_memory_off_asks_keep_or_delete_and_can_be_cancelled(rig: Rig) -> None:
    window = rig.open("Data")
    assert window.turn_off_button.text() == "Turn memory off…"
    rig.keep_or_delete = None
    window.turn_off_button.click()
    assert rig.turn_off_asked == 1 and rig.turned_off == []
    assert window.status.text() == ""


def test_turning_memory_off_and_keeping_what_is_stored(rig: Rig) -> None:
    window = rig.open("Data")
    rig.keep_or_delete = False
    window.turn_off_button.click()
    assert rig.turned_off == [False] and rig.fake.forgets == []
    assert "kept" in window.status.text() and "Deleted" not in window.status.text()


def test_turning_memory_off_and_deleting_says_deleted_only_when_told(rig: Rig) -> None:
    window = rig.open("Data")
    rig.keep_or_delete = True
    window.turn_off_button.click()
    assert rig.turned_off == [True]
    assert rig.fake.forgets == []  # the caller deletes: it knows memory is going off
    assert window.status.text() == DELETING
    window.turn_off_done(True)
    assert window.status.text() == DELETED
    window.turn_off_button.click()
    window.turn_off_done(False)
    assert window.status.text() == NOT_CONFIRMED


def press(text: str, seen: list[str]) -> None:
    """Press the button called ``text`` in the question that opens next, and
    note what the question said and which button Return would have pressed."""

    def go() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        try:
            assert box.textFormat() is Qt.TextFormat.PlainText
            seen.append(box.text())
            seen.append(box.defaultButton().text().replace("&", ""))
            wanted = [b for b in box.buttons() if b.text().replace("&", "") == text]
            wanted[0].click()
        finally:
            box.close()  # never leave a test waiting on an open question

    QTimer.singleShot(0, go)


def test_the_question_before_a_delete_defaults_to_cancel() -> None:
    create_qt_app([])
    seen: list[str] = []
    press("Cancel", seen)
    assert memory_window._ask_to_go_on("Delete <b>this</b>?") is False
    assert seen == ["Delete <b>this</b>?", "Cancel"]
    press("Continue", seen)
    assert memory_window._ask_to_go_on("Delete this?") is True


def test_the_question_when_turning_memory_off_offers_keep_delete_and_cancel() -> None:
    create_qt_app([])
    seen: list[str] = []
    press("Keep what is stored", seen)
    assert memory_window._ask_keep_or_delete() is False
    assert seen == [Q_TURN_OFF, "Cancel"]
    press("Delete everything", seen)
    assert memory_window._ask_keep_or_delete() is True
    press("Cancel", seen)
    assert memory_window._ask_keep_or_delete() is None


# -- retention -------------------------------------------------------------------------


def test_retention_is_four_limits_between_thirty_and_a_year(rig: Rig) -> None:
    window = rig.open("Data")
    boxes = window.retention_boxes
    assert list(boxes) == [
        "retain_activity_days",
        "retain_answers_days",
        "retain_summaries_days",
        "retain_history_days",
    ]
    assert [box.value() for box in boxes.values()] == [90, 180, 365, 365]
    for box in boxes.values():
        assert (box.minimum(), box.maximum()) == (30, 365)
        box.setValue(5)
        assert box.value() == 30
        box.setValue(4000)
        assert box.value() == 365
        assert not box.keyboardTracking()  # typing "300" must not pass through "30"


def test_a_longer_limit_is_saved_without_a_question(rig: Rig) -> None:
    window = rig.open("Data")
    assert not window.retention_button.isEnabled()
    window.retention_boxes["retain_activity_days"].setValue(120)
    assert rig.saved == []  # nothing until Apply
    assert window.retention_button.isEnabled()
    window.retention_button.click()
    assert rig.saved == [MemorySettings(enabled=True, retain_activity_days=120)]
    assert rig.questions == [] and not window.retention_button.isEnabled()


def test_a_shorter_limit_deletes_at_once_so_it_asks_first(rig: Rig) -> None:
    window = rig.open("Data")
    window.retention_boxes["retain_answers_days"].setValue(30)
    rig.says_yes = False
    window.retention_button.click()
    assert len(rig.questions) == 1 and "deletes what is older" in rig.questions[0]
    assert rig.saved == []
    rig.says_yes = True
    window.retention_button.click()
    assert rig.saved == [MemorySettings(enabled=True, retain_answers_days=30)]


def test_the_limits_follow_the_settings_unless_they_are_being_edited(rig: Rig) -> None:
    window = rig.open("Data")
    rig.settings = replace(rig.settings, retain_history_days=200)
    window._sync()
    assert window.retention_boxes["retain_history_days"].value() == 200
    window.retention_boxes["retain_history_days"].setValue(100)  # the user is editing
    rig.settings = replace(rig.settings, retain_history_days=300)
    window._sync()
    assert window.retention_boxes["retain_history_days"].value() == 100
    window.hide()  # a limit typed but never applied is not kept for next time
    window.show()
    assert window.retention_boxes["retain_history_days"].value() == 300
    assert rig.saved == []


# -- export ----------------------------------------------------------------------------


def test_export_writes_where_the_user_chose_and_says_when_it_is_done(
    rig: Rig, tmp_path: Path
) -> None:
    window = rig.open("Data")
    window.export_button.click()  # the user cancelled the file dialog
    assert rig.fake.exports == []
    rig.export_path = tmp_path / "out" / "moyena-memory.json"
    window.export_button.click()
    assert [path for path, _done in rig.fake.exports] == [rig.export_path]
    assert window.export_status.text() == EXPORTING and window.export_warning.text() == ""
    assert rig.questions == []
    rig.fake.exports[0][1](True)
    assert window.export_status.text() == EXPORTED
    window.export_button.click()
    rig.fake.exports[1][1](False)
    assert window.export_status.text() == EXPORT_FAILED
    assert list(tmp_path.iterdir()) == []  # the window writes nothing itself


def test_exporting_into_icloud_drive_warns_and_asks_first(rig: Rig) -> None:
    window = rig.open("Data")
    icloud = rig.home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    rig.export_path = icloud / "Notes" / "moyena-memory.json"
    rig.says_yes = False
    window.export_button.click()
    assert window.export_warning.text() == SYNCED_WARNING and "iCloud" in SYNCED_WARNING
    assert len(rig.questions) == 1 and "iCloud" in rig.questions[0]
    assert rig.fake.exports == []  # refused: nothing is written there
    rig.says_yes = True
    window.export_button.click()
    assert len(rig.fake.exports) == 1 and window.export_warning.text() == SYNCED_WARNING
    rig.export_path = rig.home / "Desktop" / "moyena-memory.json"
    window.export_button.click()
    assert window.export_warning.text() == "" and len(rig.questions) == 2


def test_a_folder_is_synced_when_it_is_in_icloud_drive_or_reached_through_a_link(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    icloud = home / "Library" / "Mobile Documents"
    (icloud / "com~apple~CloudDocs" / "Desktop").mkdir(parents=True)
    assert synced_folder(icloud / "com~apple~CloudDocs" / "out.json", home)
    assert synced_folder(home / "Library" / "CloudStorage" / "Other" / "out.json", home)
    assert not synced_folder(home / "Documents" / "out.json", home)
    assert not synced_folder(home / "Library" / "Mobile Documents.json", home)
    (home / "Desktop").symlink_to(icloud / "com~apple~CloudDocs" / "Desktop")
    assert synced_folder(home / "Desktop" / "out.json", home)


# -- preferences -----------------------------------------------------------------------

LESS_BREAKS = PreferenceKey("topic", "frequency", topic="break_session")
QUIET_APP = PreferenceKey("app", "frequency", bundle_id=CANARY_ID)
PREF_QUERY = TablePageQuery("preference", 0, 200)
HISTORY_QUERY = TablePageQuery("preference_event", 0, 200)


def preference_row(
    pref_id: int, key: PreferenceKey, app_id: int | None = None
) -> dict[str, object]:
    return {
        "pref_id": pref_id,
        "subject_kind": key.subject_kind,
        "topic": key.topic,
        "app_id": app_id,
        "attribute": key.attribute,
        "value": "less",
        "stated_at": NOON_UTC,
        "utc_offset_min": 0,
        "source": "reply",
    }


def test_preferences_in_force_are_shown_at_once_without_a_query(rig: Rig) -> None:
    rig.fake.stated = {LESS_BREAKS: "less", PreferenceKey("global", "frequency"): "more"}
    window = rig.open("Preferences")
    assert window.preference_rows() == [
        ("Everything", "frequency", "more", "In force"),
        ("Topic: break_session", "frequency", "less", "In force"),
    ]
    assert rig.fake.is_waiting(PREF_QUERY) and rig.fake.is_waiting(HISTORY_QUERY)


def test_preferences_stay_shown_when_the_file_cannot_be_read(rig: Rig) -> None:
    rig.fake.stated = {LESS_BREAKS: "less"}
    window = rig.open("Preferences")
    rig.fake.answer(PREF_QUERY, ok=False)
    rig.fake.answer(HISTORY_QUERY, ok=False)
    assert window.preference_rows() == [("Topic: break_session", "frequency", "less", "In force")]
    assert window.prefs_note.text() == UNAVAILABLE
    assert window.history_grid.message.text() == UNAVAILABLE
    assert not window.pref_buttons[0].isEnabled()  # no record to name


def test_a_preference_is_deleted_by_its_record_once_that_is_known(rig: Rig) -> None:
    rig.fake.stated = {LESS_BREAKS: "less", QUIET_APP: "never"}
    window = rig.open("Preferences")
    assert not any(button.isEnabled() for button in window.pref_buttons)
    rig.apps(APP_ROW)
    rig.fake.answer(PREF_QUERY, preference_row(11, LESS_BREAKS), preference_row(12, QUIET_APP, 7))
    assert window.preference_rows() == [
        (f"App: {CANARY_NAME} ({CANARY_ID})", "frequency", "never", PREF_SAVED),
        ("Topic: break_session", "frequency", "less", PREF_SAVED),
    ]
    window.pref_buttons[0].click()
    assert rig.fake.forgets == [ForgetRecord("preference", 12)]
    assert window.status.text() == DELETING
    del rig.fake.stated[QUIET_APP]  # the service drops it from RAM
    rig.fake.confirm_forget(True)
    assert window.status.text() == DELETED
    assert [row[0] for row in window.preference_rows()] == ["Topic: break_session"]


def test_a_preference_not_yet_in_the_file_says_so(rig: Rig) -> None:
    rig.fake.stated = {LESS_BREAKS: "less"}
    window = rig.open("Preferences")
    rig.fake.answer(PREF_QUERY)  # the file holds none
    assert window.preference_rows() == [
        ("Topic: break_session", "frequency", "less", PREF_NOT_SAVED)
    ]
    assert not window.pref_buttons[0].isEnabled()


def test_the_window_says_while_preferences_are_still_being_loaded(rig: Rig) -> None:
    rig.fake.preferences_loaded = False
    window = rig.open("Preferences")
    assert window.prefs_note.text() == PREFERENCES_LOADING
    rig.fake.preferences_loaded = True
    rig.fake.stated = {LESS_BREAKS: "less"}
    window._sync()  # the once-a-second look at what needs no query
    assert window.prefs_note.text() == ""
    assert len(window.preference_rows()) == 1


def test_the_history_of_preferences_is_shown_and_each_entry_can_be_deleted(rig: Rig) -> None:
    window = rig.open("Preferences")
    rig.fake.answer(HISTORY_QUERY, synthetic_row("preference_event", 3))
    grid = window.history_grid
    assert grid.columns() == list(SCHEMA["preference_event"])
    button = grid.action_buttons[0]
    assert button is not None
    button.click()
    assert rig.fake.forgets == [ForgetRecord("preference_event", 3)]


# -- nothing is logged; wording for the rest of the app ---------------------------------


def test_nothing_the_window_shows_reaches_a_log(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        grid = rig.records("app", APP_ROW)
        rig.apps(APP_ROW)
        button = grid.action_buttons[0]
        assert button is not None
        button.click()
        rig.fake.confirm_forget(False)
        rig.go_to("Data")
        rig.fake.stated = {QUIET_APP: "never"}
        rig.go_to("Preferences")
        rig.window.close()
    assert caplog.records == []
    source = Path(memory_window.__file__).read_text(encoding="utf-8")
    assert "import logging" not in source and "print(" not in source


def test_the_memory_ui_brings_in_the_contract_only_never_the_service_or_sqlite() -> None:
    code = (
        "import sys; "
        "import moyena.ui.memory_window, moyena.ui.memory_consent, moyena.ui.memory_bridge; "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('sqlite3', '_sqlite3') "
        "or m.startswith('moyena.memory')))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == str(
        ["moyena.memory", "moyena.memory.clock", "moyena.memory.contract"]
    )


def test_the_knows_panel_wording_follows_what_memory_keeps() -> None:
    assert knows_footnote(MemorySettings()) is None  # off: the panel's own words are still true
    assert knows_footnote(MemorySettings(enabled=True, apps=True)) == KNOWS_FOOTNOTE_APPS
    assert knows_footnote(MemorySettings(enabled=True)) == KNOWS_FOOTNOTE_ACTIVITY
    answers_only = knows_footnote(MemorySettings(enabled=True, activity=False))
    assert answers_only is not None and "forgotten" in answers_only
    for text in (KNOWS_FOOTNOTE_APPS, KNOWS_FOOTNOTE_ACTIVITY):
        assert "after you quit" in text and "forgotten" not in text
    assert "Private apps are never kept" in KNOWS_FOOTNOTE_APPS
