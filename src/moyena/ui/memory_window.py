"""The Memory window: look at, export and delete what Moyena has stored.

Five tabs. Overview: whether memory is on, the three choices as switches,
the file's size and how many records each table holds, and any notice.
Days: one row per stored day, each with "Delete this day". Records: every
table of the file, a page of 200 rows at a time, every column the page
carries. Preferences: what the user told Moyena, and the history of it.
Data: how long things are kept, export, the bigger deletes and turning
memory off.

How it behaves:

* Nothing is read on this thread. Every row comes later through
  ``port.query``; until then a tab says "Loading…". A result that says
  ``ok=False`` shows a plain message; a result older than the port's
  generation was read before a "delete everything" and is thrown away.
* Nothing is asked for while the window is hidden, and a hidden window
  holds no row and no app name: closing it empties every table.
* A delete shows "Deleting…" and says "Deleted." only when the port
  confirms that it is on disk. If the port says it could not, or never
  answers, the window never says it happened.
* A forget issued anywhere (here, "Clear what Moyena knows", an app made
  private) empties the tables at once and reads them again afterwards.
* The current preferences come from ``port.stated_preferences``, never from
  a query, so they are shown also when the file cannot be read.
* App names are looked up when a row is shown (``app_name``) and are never
  stored; the identifier is shown beside the name.
* Every label and cell is plain text. Nothing here is logged.

Each column has one fixed label (``COLUMNS``) saying how Moyena knows it:
Seen, Estimated, You told me, or Bookkeeping for her own record numbers. A
column this module has no label for is still shown, under its own name.
"""

from __future__ import annotations

import datetime as dt
import os.path
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TypeGuard

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from moyena.awareness.model import Knowledge
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    RETENTION_MAX_DAYS,
    RETENTION_MIN_DAYS,
    Category,
    CountsQuery,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryPort,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    PreferenceKey,
    QueryResult,
    TablePageQuery,
)
from moyena.ui.knows_panel import plain_line
from moyena.ui.memory_consent import (
    ACTIVITY_TEXT,
    ACTIVITY_TITLE,
    ANSWERS_TEXT,
    ANSWERS_TITLE,
    APPS_TEXT,
    APPS_TITLE,
    DELETION_LIMIT,
)

REFRESH_MS = 1000
PAGE = 200
MAX_APPS = 1000  # app records read for names and for "Delete an app…"
MAX_NOTICES = 10
MAX_NOTICE = 300  # characters of one notice
RECENT_DAYS = 7

# -- what the window says --------------------------------------------------------

TITLE = "Memory"
LOADING = "Loading…"
EMPTY = "Nothing stored here."
UNAVAILABLE = "Memory could not be read just now. Press Refresh to try again."
MEMORY_OFF = "Memory is off. Nothing is stored."
INCOMPLETE = "Not everything could be read in time. Press Refresh to try again."
MISSING = "Not recorded"

DELETING = "Deleting…"
DELETED = "Deleted."
NOT_CONFIRMED = (
    "The delete could not be confirmed. It may not have happened: look again, then try once more."
)
EXPORTING = "Exporting…"
EXPORTED = "Exported."
EXPORT_FAILED = "The export could not be written. Nothing was exported."
EXPORT_CANCELLED = "Not exported."
TURNED_OFF_KEPT = "Memory is off. What was stored is kept."
SAVED = "Saved."
NOT_SAVED = "The new limits could not be saved."

STATE_TEXT: dict[MemoryState, str] = {
    MemoryState.OFF: "Memory: off. Nothing is recorded and no file is kept.",
    MemoryState.ON: "Memory: on.",
    MemoryState.PAUSED: "Memory: paused. What was stored is kept; nothing is recorded.",
}
TURN_ON_HINT = "To turn memory on, choose Memory in Moyena's menu."
CHOICES_NOTE = (
    "Turning a choice off stops recording it at once. To remove what is already "
    "stored, use Delete a category under Data."
)
NOT_RECORDING = "Not recording now: App Awareness is off."
NEEDS_AWARENESS = "Needs App Awareness, which is off."
PREFERENCES_LOADING = (
    "Your preferences are still being read from the file. Until they are, Moyena "
    "holds back every message a preference could forbid."
)
NO_PREFERENCES = "You have not told Moyena any preference yet."
PREFERENCE_HEADERS = ["About", "Setting", "Value", "In the file", ""]
PREF_SAVED = "Saved"
PREF_IN_FORCE = "In force"
PREF_NOT_SAVED = "In force, not saved to the file yet"
NO_NOTICES = "None."
# The notice memory gives when this Mac's clock is far from the last time it
# wrote (``moyena.memory.service.NOTICE_CLOCK``). Repeated here because this
# window knows only the contract; a test holds the two together.
CLOCK_NOTICE = (
    "This Mac's clock is more than seven days away from the last time memory was written. "
    "Nothing is removed for being old until the clock is confirmed."
)
CONFIRM_CLOCK = "The date on this Mac is right"
DAYS_NOTE = (
    "A day runs from 04:00 to 04:00 and gets its row when it closes. Today can be "
    "deleted with Delete today."
)
RETENTION_NOTE = (
    f"Each from {RETENTION_MIN_DAYS} to {RETENTION_MAX_DAYS} days. Older records are "
    "removed by themselves. What you told Moyena you want is kept until you change or "
    "delete it."
)
SYNCED_WARNING = (
    "This folder is synced to iCloud or another cloud service, so the exported file "
    "would leave this Mac."
)
EXPORT_NOTE = (
    "One file with everything in memory, readable only by your user account. An "
    "exported file is yours to delete."
)

Q_UNDONE = " This cannot be undone."
Q_RECORD = "Delete this record?" + Q_UNDONE
Q_DAY = (
    "Delete everything stored for {day}: its sittings, app use, answers, preference "
    "history and summaries?" + Q_UNDONE
)
Q_APP = (
    "Delete everything stored about {app}: its record, its time and the preferences "
    "you set for it? Answers stay, without the app." + Q_UNDONE
)
Q_CATEGORY = "Delete everything stored under “{title}”, and what was worked out from it?" + Q_UNDONE
Q_RECENT = (
    f"Forget your answers and the changes to your preferences from the last {RECENT_DAYS} days?"
    + Q_UNDONE
)
Q_EVERYTHING = (
    "Delete everything Moyena has stored, the whole memory file? Your agreement is in "
    "it, so memory turns off until you turn it on again." + Q_UNDONE
)
Q_RETENTION = (
    "Keeping records for fewer days deletes what is older than the new limit, now." + Q_UNDONE
)
Q_APPS_ON = APPS_TEXT + "\n\nTurn Apps on?"
Q_SYNCED = SYNCED_WARNING + " Export there anyway?"
Q_TURN_OFF = (
    "Turn memory off? Recording stops at once either way. You can keep what is "
    "stored, or delete everything."
)

# -- wording for the rest of the app when memory is on ---------------------------
# The "What Moyena knows" panel and the App Awareness explanation say that app
# history is forgotten on quit. With memory on that is no longer the whole
# truth; whoever wires memory in shows these instead.

KNOWS_FOOTNOTE_ANSWERS = (
    "What is shown here is held only while Moyena runs, on this Mac. It is forgotten "
    "when you turn App Awareness off, clear it here, or quit Moyena. Memory is on "
    "and keeps your preferences and answers; see Memory… in the menu."
)
KNOWS_FOOTNOTE_ACTIVITY = (
    "What is shown here is held while Moyena runs. Memory is on with Activity, so "
    "when you were active (not in which apps) is also kept in the memory file on "
    "this Mac and is still there after you quit. Open Memory… in the menu to look "
    "at it, export it or delete it."
)
KNOWS_FOOTNOTE_APPS = (
    "What is shown here is held while Moyena runs. Memory is on with Apps, so which "
    "apps you used and for how long is also kept in the memory file on this Mac "
    "and is still there after you quit. Private apps are never kept. Open Memory… "
    "in the menu to look at it, export it or delete it."
)
KNOWS_CLEAR_WITH_MEMORY = "Clear what Moyena knows and delete today's stored activity"
KNOWS_CLEARING = "Cleared here. Deleting today's stored activity…"
KNOWS_CLEARED_WITH_MEMORY = "Cleared. Today's stored activity is deleted."
KNOWS_CLEAR_NOT_CONFIRMED = (
    "Cleared here. Deleting today's stored activity could not be confirmed; look in "
    "the Memory window."
)
AWARENESS_EXPLANATION_MEMORY = (
    "What she notices is held while Moyena runs and is forgotten when you turn App "
    "Awareness off or quit, unless you turn Memory on: then what you chose there is "
    "kept in a file on this Mac. Apps you mark private are never named, timed or "
    "kept."
)


def knows_footnote(settings: MemorySettings) -> str | None:
    """The footnote of the "What Moyena knows" panel while memory is on; None
    while it is off (the panel's own footnote is then still true)."""
    if settings.allows(Category.APPS):
        return KNOWS_FOOTNOTE_APPS
    if settings.allows(Category.ACTIVITY):
        return KNOWS_FOOTNOTE_ACTIVITY
    if settings.enabled:
        return KNOWS_FOOTNOTE_ANSWERS
    return None


# -- the tables and their columns -------------------------------------------------

TABLES: tuple[str, ...] = (
    "app",
    "sitting",
    "app_stint",
    "sitting_app",
    "hour_app",
    "interaction",
    "preference",
    "preference_event",
    "day_summary",
    "day_hour",
    "day_app",
    "legacy_reply_count",
    "meta",
)
TABLE_NAMES: dict[str, str] = {
    "app": "Apps",
    "sitting": "Sittings",
    "app_stint": "Stretches in one app",
    "sitting_app": "App time in each sitting",
    "hour_app": "App time in each hour",
    "interaction": "Answers you clicked",
    "preference": "What you told Moyena",
    "preference_event": "History of your preferences and settings",
    "day_summary": "Daily summaries",
    "day_hour": "Activity in each hour",
    "day_app": "App time in each day",
    "legacy_reply_count": "Older reply counts (no dates)",
    "meta": "Bookkeeping",
}
# The column holding a table's record number. A table without one is deleted
# by day, by app or by category, not row by row.
ROW_ID: dict[str, str] = {
    "app": "app_id",
    "sitting": "sitting_id",
    "app_stint": "stint_id",
    "interaction": "interaction_id",
    "preference": "pref_id",
    "preference_event": "event_id",
}

CATEGORY_TITLES: dict[Category, str] = {
    Category.ANSWERS: ANSWERS_TITLE,
    Category.ACTIVITY: ACTIVITY_TITLE,
    Category.APPS: APPS_TITLE,
}
CATEGORY_TEXTS: dict[Category, str] = {
    Category.ANSWERS: ANSWERS_TEXT,
    Category.ACTIVITY: ACTIVITY_TEXT,
    Category.APPS: APPS_TEXT,
}

BOOKKEEPING = "Bookkeeping"
UNLABELLED = "Not labelled"
GROUPS: dict[Knowledge | None, str] = {
    Knowledge.OBSERVED: "Seen",
    Knowledge.ESTIMATED: "Estimated",
    Knowledge.STATED: "You told me",
    None: BOOKKEEPING,
}


class Show(Enum):
    """How a stored value is written out in a cell."""

    PLAIN = "plain"
    TIME = "time"  # UTC seconds: shown as local date and time, with the number
    SECONDS = "seconds"
    MINUTE_OF_DAY = "minute_of_day"
    OFFSET = "offset"  # minutes ahead of UTC
    FLAG = "flag"  # 0 or 1
    APP = "app"  # an app's record number: shown with its name and identifier
    BUNDLE = "bundle"  # an app's identifier: shown with its name


@dataclass(frozen=True, slots=True)
class ColumnLabel:
    """A column's title, how Moyena knows it (None: her own bookkeeping) and
    how its values are written out."""

    title: str
    knowledge: Knowledge | None
    show: Show = Show.PLAIN


_SEEN = Knowledge.OBSERVED
_EST = Knowledge.ESTIMATED
_TOLD = Knowledge.STATED

COLUMNS: dict[str, dict[str, ColumnLabel]] = {
    "app": {
        "app_id": ColumnLabel("Record", None),
        "bundle_id": ColumnLabel("App", _SEEN, Show.BUNDLE),
        "category": ColumnLabel("Kind of app", _SEEN),
        "first_day": ColumnLabel("First day", _SEEN),
        "last_day": ColumnLabel("Last day", _SEEN),
    },
    "sitting": {
        "sitting_id": ColumnLabel("Record", None),
        "day": ColumnLabel("Day", _SEEN),
        "started_at": ColumnLabel("Started", _SEEN, Show.TIME),
        "ended_at": ColumnLabel("Ended", _SEEN, Show.TIME),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _SEEN, Show.OFFSET),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
        "start_kind": ColumnLabel("How it started", _SEEN),
        "end_reason": ColumnLabel("How it ended", _SEEN),
    },
    "app_stint": {
        "stint_id": ColumnLabel("Record", None),
        "app_id": ColumnLabel("App", _SEEN, Show.APP),
        "sitting_id": ColumnLabel("Sitting record", None),
        "day": ColumnLabel("Day", _SEEN),
        "started_at": ColumnLabel("Started", _SEEN, Show.TIME),
        "ended_at": ColumnLabel("Ended", _SEEN, Show.TIME),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _SEEN, Show.OFFSET),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
    },
    "sitting_app": {
        "sitting_id": ColumnLabel("Sitting record", None),
        "app_id": ColumnLabel("App", _SEEN, Show.APP),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
        "stints": ColumnLabel("Stretches", _EST),
    },
    "hour_app": {
        "day": ColumnLabel("Day", _EST),
        "hour": ColumnLabel("Hour", _EST),
        "app_id": ColumnLabel("App", _SEEN, Show.APP),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
    },
    "interaction": {
        "interaction_id": ColumnLabel("Record", None),
        "day": ColumnLabel("Day", _SEEN),
        "at": ColumnLabel("When", _SEEN, Show.TIME),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _SEEN, Show.OFFSET),
        "thread_id": ColumnLabel("Conversation number", _SEEN),
        "kind": ColumnLabel("Kind of message", _SEEN),
        "topic": ColumnLabel("Topic", _SEEN),
        "started_by": ColumnLabel("Started by", _SEEN),
        "reply": ColumnLabel("Answer clicked", _SEEN),
        "moment": ColumnLabel("What prompted it", _SEEN),
        "line_id": ColumnLabel("Which line", _SEEN),
        "mode": ColumnLabel("Interaction mode", _SEEN),
        "sitting_id": ColumnLabel("Sitting record", None),
        "sitting_min": ColumnLabel("Minutes into the sitting", _EST),
        "app_id": ColumnLabel("App in front", _SEEN, Show.APP),
        "policy_version": ColumnLabel("Rules version", None),
    },
    "preference": {
        "pref_id": ColumnLabel("Record", None),
        "subject_kind": ColumnLabel("About", _TOLD),
        "topic": ColumnLabel("Topic", _TOLD),
        "app_id": ColumnLabel("App", _TOLD, Show.APP),
        "attribute": ColumnLabel("Setting", _TOLD),
        "value": ColumnLabel("Value", _TOLD),
        "stated_at": ColumnLabel("Said", _TOLD, Show.TIME),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _TOLD, Show.OFFSET),
        "source": ColumnLabel("Where you said it", _TOLD),
    },
    "preference_event": {
        "event_id": ColumnLabel("Record", None),
        "day": ColumnLabel("Day", _TOLD),
        "at": ColumnLabel("When", _TOLD, Show.TIME),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _TOLD, Show.OFFSET),
        "setting": ColumnLabel("Setting", _TOLD),
        "topic": ColumnLabel("Topic", _TOLD),
        "app_id": ColumnLabel("App", _TOLD, Show.APP),
        "old_value": ColumnLabel("Before", _TOLD),
        "new_value": ColumnLabel("After", _TOLD),
        "source": ColumnLabel("Where you said it", _TOLD),
    },
    "day_summary": {
        "day": ColumnLabel("Day", _EST),
        "utc_offset_min": ColumnLabel("Clock ahead of UTC", _EST, Show.OFFSET),
        "first_activity_q": ColumnLabel("First activity, to 15 min", _EST, Show.MINUTE_OF_DAY),
        "last_activity_q": ColumnLabel("Last activity, to 15 min", _EST, Show.MINUTE_OF_DAY),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
        "observed_s": ColumnLabel("Time memory was recording", _EST, Show.SECONDS),
        "sittings": ColumnLabel("Sittings", _EST),
        "longest_sitting_s": ColumnLabel("Longest sitting", _EST, Show.SECONDS),
        "answered": ColumnLabel("Answers clicked", _EST),
        "dirty": ColumnLabel("To be worked out again", _EST, Show.FLAG),
        "capped": ColumnLabel("More stretches than are kept", _EST, Show.FLAG),
        "summary_version": ColumnLabel("Summary version", _EST),
        "computed_at": ColumnLabel("Worked out", _EST, Show.TIME),
    },
    "day_hour": {
        "day": ColumnLabel("Day", _EST),
        "hour": ColumnLabel("Hour", _EST),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
        "observed_s": ColumnLabel("Time memory was recording", _EST, Show.SECONDS),
    },
    "day_app": {
        "day": ColumnLabel("Day", _EST),
        "app_id": ColumnLabel("App", _EST, Show.APP),
        "active_s": ColumnLabel("Active time", _EST, Show.SECONDS),
        "stints": ColumnLabel("Stretches", _EST),
    },
    "legacy_reply_count": {
        "topic": ColumnLabel("Topic", _SEEN),
        "outcome": ColumnLabel("Outcome", _SEEN),
        "count": ColumnLabel("Count", _SEEN),
        "imported_at": ColumnLabel("Brought along", None, Show.TIME),
    },
    "meta": {
        "key": ColumnLabel("Entry", None),
        "value": ColumnLabel("Value", None),
    },
}
# A column the service adds beside a record number, wherever it appears.
_ANYWHERE: dict[str, ColumnLabel] = {
    "bundle_id": ColumnLabel("App", _SEEN, Show.BUNDLE),
}

Row = Mapping[str, object]


def column_label(table: str, column: str) -> ColumnLabel | None:
    """The label of ``column`` in ``table``; None when there is none yet."""
    return COLUMNS.get(table, {}).get(column) or _ANYWHERE.get(column)


def group_of(table: str, column: str) -> str:
    """Seen, Estimated, You told me, Bookkeeping, or Not labelled."""
    label = column_label(table, column)
    return UNLABELLED if label is None else GROUPS[label.knowledge]


def columns_of(table: str, rows: Sequence[Row]) -> list[str]:
    """Every column the rows carry: the known ones in the table's order,
    then any other, so that nothing a result holds goes unshown."""
    present: dict[str, None] = {}
    for row in rows:
        for name in row:
            present[str(name)] = None
    known = [name for name in COLUMNS.get(table, {}) if name in present]
    return known + [name for name in present if name not in known]


def synced_folder(path: Path, home: Path | None = None) -> bool:
    """Whether ``path`` lies in a folder a cloud service syncs: iCloud Drive
    (``~/Library/Mobile Documents``) or another provider's folder
    (``~/Library/CloudStorage``). Also when it gets there through a link."""
    base = Path.home() if home is None else home
    roots = [base / "Library" / "Mobile Documents", base / "Library" / "CloudStorage"]
    roots += [Path(os.path.realpath(root)) for root in roots]
    for candidate in (path, Path(os.path.realpath(path))):
        for root in roots:
            if candidate == root or root in candidate.parents:
                return True
    return False


def _today() -> str:
    """The memory day it is now, by this Mac's clock."""
    offset = dt.datetime.now().astimezone().utcoffset() or dt.timedelta()
    return memory_day(round(time.time()), round(offset.total_seconds() / 60))


# -- writing values out -----------------------------------------------------------


def _is_int(value: object) -> TypeGuard[int]:
    """A whole number, and not True or False."""
    return isinstance(value, int) and not isinstance(value, bool)


def _notice_line(text: str) -> str:
    """A notice as one clean line. A notice is a sentence or two, so it may
    be longer than a cell (``plain_line``)."""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in text[: 4 * MAX_NOTICE]
        if ch.isspace() or unicodedata.category(ch) not in {"Cc", "Cf", "Co", "Cs"}
    )
    line = " ".join(kept.split())
    return line if len(line) <= MAX_NOTICE else line[: MAX_NOTICE - 1].rstrip() + "…"


def _plain(value: object) -> str:
    if value is None:
        return MISSING
    return plain_line(str(value))


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(seconds // 60, 60)
    text = f"{hours} h {minutes} min" if hours else f"{minutes} min"
    return f"{text} ({seconds} s)"


def _when(at: int, offset: object) -> str:
    """UTC second ``at`` as a date and time: local when the row says how far
    its clock was ahead of UTC, otherwise UTC. The stored number follows."""
    try:
        moment = dt.datetime.fromtimestamp(at, dt.UTC)
        if _is_int(offset):
            moment += dt.timedelta(minutes=offset)
    except (OverflowError, OSError, ValueError):
        return _plain(at)
    return f"{moment:%Y-%m-%d %H:%M:%S}{'' if _is_int(offset) else ' UTC'} ({at})"


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _plain_label(text: str = "", *, bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    if bold:
        font = label.font()
        font.setBold(True)
        label.setFont(font)
    return label


def _ask_to_go_on(text: str) -> bool:
    """The question before a destructive step. Cancel is the default."""
    box = QMessageBox()
    box.setWindowTitle(TITLE)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    go_on = box.addButton("Continue", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.exec()
    return box.clickedButton() is go_on


def _ask_keep_or_delete() -> bool | None:
    """Turning memory off: True to delete everything, False to keep what is
    stored, None to leave memory on."""
    box = QMessageBox()
    box.setWindowTitle(TITLE)
    box.setIcon(QMessageBox.Icon.Question)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(Q_TURN_OFF)
    keep = box.addButton("Keep what is stored", QMessageBox.ButtonRole.AcceptRole)
    delete = box.addButton("Delete everything", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    if clicked is delete:
        return True
    return False if clicked is keep else None


# -- one page of one table ---------------------------------------------------------


class RecordGrid(QWidget):
    """A line saying what is going on, and one page of rows under it with
    every column the page carries. ``app_text`` writes out an app from its
    identifier. With ``on_action`` each row that ``can_act`` allows gets a
    button with ``action_text``; it is called with the table and the row."""

    def __init__(
        self,
        *,
        app_text: Callable[[str], str],
        action_text: str = "",
        on_action: Callable[[str, Row], None] | None = None,
        can_act: Callable[[str, Row], bool] = lambda _table, _row: True,
    ) -> None:
        super().__init__(None)
        self._app_text = app_text
        self._action_text = action_text
        self._on_action = on_action
        self._can_act = can_act
        self._table_name = ""
        self._rows: tuple[Row, ...] = ()
        self._columns: list[str] = []
        self._first = 0  # the table column of the first stored column
        self._apps: Mapping[int, str] = {}
        self.action_buttons: list[QPushButton | None] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.message = _plain_label(LOADING)
        self.table = QTableWidget(0, 0)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.message)
        layout.addWidget(self.table, 1)

    def show_message(self, text: str) -> None:
        """Say ``text`` and hold no row."""
        self._rows = ()
        self._columns = []
        self.action_buttons = []
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self._say(text)

    def _say(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def show_rows(
        self, table: str, rows: Sequence[Row], apps: Mapping[int, str], *, note: str = ""
    ) -> None:
        if not rows:
            self.show_message(note or EMPTY)
            return
        self._table_name = table
        self._rows = tuple(rows)
        self._apps = apps
        self._say(note)
        self._render()

    def set_apps(self, apps: Mapping[int, str]) -> None:
        """The app records arrived or went: write the app cells out again."""
        self._apps = apps
        if self._rows:
            self._render()

    def _render(self) -> None:
        table, rows = self._table_name, self._rows
        self._columns = columns_of(table, rows)
        acting = self._on_action is not None
        # The button comes first: with many columns the last one is out of sight.
        self._first = 1 if acting else 0
        self.table.clear()
        self.table.setColumnCount(len(self._columns) + self._first)
        self.table.setRowCount(len(rows))
        if acting:
            self.table.setHorizontalHeaderItem(0, QTableWidgetItem(""))
        for at, name in enumerate(self._columns, start=self._first):
            label = column_label(table, name)
            title = name if label is None else label.title
            header = QTableWidgetItem(f"{plain_line(title)}\n{group_of(table, name)}")
            if label is not None:
                # Its stored name. Only for a name from this module's own
                # list: a tooltip would read anything else as markup.
                header.setToolTip(name)
            self.table.setHorizontalHeaderItem(at, header)
        self.action_buttons = []
        for r, row in enumerate(rows):
            for c, name in enumerate(self._columns, start=self._first):
                item = QTableWidgetItem(self._cell_text(table, name, row))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(r, c, item)
            self.action_buttons.append(self._action_button(r, table, row) if acting else None)
        self.table.resizeColumnsToContents()

    def _action_button(self, r: int, table: str, row: Row) -> QPushButton | None:
        on_action = self._on_action
        if on_action is None or not self._can_act(table, row):
            return None
        button = QPushButton(self._action_text)
        button.clicked.connect(lambda _c=False: on_action(table, row))
        self.table.setCellWidget(r, 0, button)
        return button

    def _cell_text(self, table: str, name: str, row: Row) -> str:  # noqa: PLR0911 (one per kind)
        if name not in row or row[name] is None:
            return MISSING
        value = row[name]
        label = column_label(table, name)
        show = Show.PLAIN if label is None else label.show
        if show is Show.BUNDLE and isinstance(value, str):
            return self._app_text(value)
        if not _is_int(value):
            return _plain(value)
        if show is Show.APP:
            bundle_id = self._apps.get(value)
            return f"record {value}" if bundle_id is None else self._app_text(bundle_id)
        if show is Show.TIME:
            return _when(value, row.get("utc_offset_min"))
        if show is Show.SECONDS and value >= 0:
            return _duration(value)
        if show is Show.MINUTE_OF_DAY and 0 <= value < 48 * 60:
            return f"{value // 60:02d}:{value % 60:02d} ({value})"
        if show is Show.OFFSET:
            return f"{value} min"
        if show is Show.FLAG and value in (0, 1):
            return "yes" if value else "no"
        return _plain(value)

    # -- for checks ----------------------------------------------------------------

    @property
    def row_count(self) -> int:
        return self.table.rowCount()

    def columns(self) -> list[str]:
        """The stored names of the columns shown, in order."""
        return list(self._columns)

    def headers(self) -> list[str]:
        out = []
        for at in range(len(self._columns)):
            item = self.table.horizontalHeaderItem(at + self._first)
            out.append("" if item is None else item.text())
        return out

    def cell(self, row: int, column: str) -> str:
        item = self.table.item(row, self._columns.index(column) + self._first)
        return "" if item is None else item.text()


class Pager(QWidget):
    """Previous and Next for a table read ``PAGE`` rows at a time."""

    def __init__(self, on_move: Callable[[], None]) -> None:
        super().__init__(None)
        self._on_move = on_move
        self.offset = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.previous_button = QPushButton("Previous")
        self.next_button = QPushButton("Next")
        self.label = _plain_label("")
        self.previous_button.clicked.connect(lambda: self._move(-PAGE))
        self.next_button.clicked.connect(lambda: self._move(PAGE))
        layout.addWidget(self.previous_button)
        layout.addWidget(self.next_button)
        layout.addWidget(self.label, 1)
        self.waiting()

    def _move(self, by: int) -> None:
        self.offset = max(0, self.offset + by)
        self._on_move()

    def waiting(self) -> None:
        """Nothing to page through until the rows arrive."""
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.label.setText("")

    def shown(self, count: int) -> None:
        self.previous_button.setEnabled(self.offset > 0)
        self.next_button.setEnabled(count >= PAGE)
        last = self.offset + count
        self.label.setText(f"Records {self.offset + 1} to {last}" if count else "")


# -- the window --------------------------------------------------------------------


class MemoryWindow(QWidget):
    """See the module docstring.

    ``port``: memory. ``settings``: the ``[memory]`` settings now.
    ``on_settings``: save changed settings (a choice, the retention).
    ``on_turn_off``: turn memory off; True deletes everything, False keeps
    what is stored. Whoever does that delete reports it to ``turn_off_done``.
    ``app_name``: an app's display name from its identifier, "" if unknown.
    ``awareness_on``: whether App Awareness is on. ``choose_export_path``:
    ask where to export; None if the user cancelled. ``notices``: lines to
    show on the Overview (memory stopped itself, a preference not yet saved).
    ``on_confirm_clock``: the user says the date is right, after the notice
    that the clock looks wrong; the button is shown only beside that notice.
    ``confirm``: the question before a destructive step. ``ask_turn_off``:
    True to delete everything, False to keep, None to cancel. ``home`` and
    ``today`` exist for tests."""

    def __init__(
        self,
        *,
        port: MemoryPort,
        settings: Callable[[], MemorySettings],
        on_settings: Callable[[MemorySettings], None],
        on_turn_off: Callable[[bool], None],
        app_name: Callable[[str], str],
        awareness_on: Callable[[], bool],
        choose_export_path: Callable[[], Path | None],
        notices: Callable[[], Sequence[str]],
        on_confirm_clock: Callable[[], None] | None = None,
        confirm: Callable[[str], bool] = _ask_to_go_on,
        ask_turn_off: Callable[[], bool | None] = _ask_keep_or_delete,
        home: Path | None = None,
        today: Callable[[], str] = _today,
        interval_ms: int = REFRESH_MS,
    ) -> None:
        super().__init__(None)
        self._port = port
        self._settings = settings
        self._on_settings = on_settings
        self._on_turn_off = on_turn_off
        self._app_name = app_name
        self._awareness_on = awareness_on
        self._choose_export_path = choose_export_path
        self._notices, self._on_confirm_clock = notices, on_confirm_clock
        self._confirm = confirm
        self._ask_turn_off = ask_turn_off
        self._home = home
        self._today = today

        self._open = False
        self._serial = 0
        self._asked: dict[str, int] = {}  # what each part of the window is waiting for
        self._apps: dict[int, str] = {}  # app record number -> identifier, while open
        self._pref_ids: dict[PreferenceKey, int] = {}
        self._pref_rows: tuple[Row, ...] = ()
        self._prefs_known = False  # the whole preference table has been read
        self._prefs_failed = ""  # why the preference table could not be read
        self._prefs_shown: tuple[tuple[PreferenceKey, str, int | None, bool], ...] | None = None
        self._deletes_waiting = 0
        self._delete_failed = False
        self._exports_waiting = 0
        self._reload_due = False
        self._retention_shown: tuple[int, int, int, int] | None = None

        self.setWindowTitle(TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setMinimumSize(640, 480)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_overview(), "Overview")
        self.tabs.addTab(self._build_days(), "Days")
        self.tabs.addTab(self._build_records(), "Records")
        self.tabs.addTab(self._build_preferences(), "Preferences")
        self.tabs.addTab(self._build_data(), "Data")
        self.tabs.currentChanged.connect(lambda _index: self._load_tab())
        layout.addWidget(self.tabs, 1)
        foot = QHBoxLayout()
        self.status = _plain_label("")
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        foot.addWidget(self.status, 1)
        foot.addWidget(self.refresh_button)
        layout.addLayout(foot)

        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._sync)
        port.add_forget_listener(self._on_forget_issued)

    # -- building the tabs ---------------------------------------------------------

    def _build_overview(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.state_label = _plain_label("", bold=True)
        layout.addWidget(self.state_label)
        self.hint_label = _plain_label("")
        layout.addWidget(self.hint_label)
        self.choice_boxes: dict[Category, QCheckBox] = {}
        self.choice_notes: dict[Category, QLabel] = {}
        for category in Category:
            box = QCheckBox(CATEGORY_TITLES[category])
            box.clicked.connect(lambda checked=False, c=category: self._choose(c, checked))
            note = _plain_label(CATEGORY_TEXTS[category])
            note.setIndent(22)
            self.choice_boxes[category] = box
            self.choice_notes[category] = note
            layout.addWidget(box)
            layout.addWidget(note)
        layout.addWidget(_plain_label(CHOICES_NOTE))
        layout.addWidget(_plain_label("In the file", bold=True))
        self.counts_label = _plain_label(LOADING)
        self.counts_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.counts_label)
        layout.addWidget(_plain_label("Notices", bold=True))
        self.notices_label = _plain_label(NO_NOTICES)
        layout.addWidget(self.notices_label)
        self.confirm_clock_button = QPushButton(CONFIRM_CLOCK)
        self.confirm_clock_button.clicked.connect(self.confirm_clock)
        self.confirm_clock_button.setVisible(False)  # only beside the clock notice
        layout.addWidget(self.confirm_clock_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return page

    def _build_days(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_plain_label(DAYS_NOTE))
        self.days_grid = RecordGrid(
            app_text=self._app_text,
            action_text="Delete this day",
            on_action=self._delete_day_of,
            can_act=lambda _table, row: isinstance(row.get("day"), str),
        )
        self.days_pager = Pager(self._load_days)
        self.today_button = QPushButton("Delete today")
        self.today_button.clicked.connect(self.delete_today)
        layout.addWidget(self.days_grid, 1)
        foot = QHBoxLayout()
        foot.addWidget(self.days_pager, 1)
        foot.addWidget(self.today_button)
        layout.addLayout(foot)
        return page

    def _build_records(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.table_box = QComboBox()
        for table in TABLES:
            self.table_box.addItem(f"{TABLE_NAMES[table]} ({table})", table)
        self.table_box.currentIndexChanged.connect(lambda _index: self._table_chosen())
        layout.addWidget(self.table_box)
        self.records_grid = RecordGrid(
            app_text=self._app_text,
            action_text="Delete this record",
            on_action=self._delete_record,
            can_act=self._record_can_go,
        )
        self.records_pager = Pager(self._load_records)
        layout.addWidget(self.records_grid, 1)
        layout.addWidget(self.records_pager)
        return page

    def _build_preferences(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_plain_label(TABLE_NAMES["preference"], bold=True))
        self.prefs_note = _plain_label("")
        layout.addWidget(self.prefs_note)
        self.prefs_table = QTableWidget(0, 5)
        self.prefs_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.prefs_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.prefs_table.verticalHeader().setVisible(False)
        self.pref_buttons: list[QPushButton] = []
        layout.addWidget(self.prefs_table, 1)
        layout.addWidget(_plain_label(TABLE_NAMES["preference_event"], bold=True))
        self.history_grid = RecordGrid(
            app_text=self._app_text,
            action_text="Delete this record",
            on_action=self._delete_record,
            can_act=self._record_can_go,
        )
        self.history_pager = Pager(self._load_history)
        layout.addWidget(self.history_grid, 1)
        layout.addWidget(self.history_pager)
        return page

    def _build_data(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self._build_retention(layout)
        self._build_export(layout)
        self._build_deletes(layout)
        layout.addWidget(_plain_label(DELETION_LIMIT))
        layout.addStretch(1)
        self._fill_app_box()
        return page

    def _build_retention(self, layout: QVBoxLayout) -> None:
        layout.addWidget(_plain_label("How long things are kept", bold=True))
        form = QFormLayout()
        self.retention_boxes: dict[str, QSpinBox] = {}
        for field, title in (
            ("retain_activity_days", "Sittings, app use and activity by hour"),
            ("retain_answers_days", "Answers"),
            ("retain_summaries_days", "Daily summaries and daily app totals"),
            ("retain_history_days", "History of your preferences"),
        ):
            box = QSpinBox()
            box.setRange(RETENTION_MIN_DAYS, RETENTION_MAX_DAYS)
            box.setSuffix(" days")
            # A limit is applied with the button, never while it is typed:
            # "300" passes through "30", and a lower limit deletes at once.
            box.setKeyboardTracking(False)
            box.valueChanged.connect(lambda _value: self._retention_edited())
            self.retention_boxes[field] = box
            form.addRow(_plain_label(title), box)
        layout.addLayout(form)
        self.retention_button = QPushButton("Apply")
        self.retention_button.clicked.connect(self.apply_retention)
        self.retention_status = _plain_label(RETENTION_NOTE)
        row = QHBoxLayout()
        row.addWidget(self.retention_button)
        row.addWidget(self.retention_status, 1)
        layout.addLayout(row)

    def _build_export(self, layout: QVBoxLayout) -> None:
        layout.addWidget(_plain_label("Export", bold=True))
        self.export_button = QPushButton("Export…")
        self.export_button.clicked.connect(self.export)
        self.export_status = _plain_label(EXPORT_NOTE)
        row = QHBoxLayout()
        row.addWidget(self.export_button)
        row.addWidget(self.export_status, 1)
        layout.addLayout(row)
        self.export_warning = _plain_label("")
        layout.addWidget(self.export_warning)

    def _build_deletes(self, layout: QVBoxLayout) -> None:
        layout.addWidget(_plain_label("Delete", bold=True))
        self.recent_button = QPushButton(f"Forget my recent choices ({RECENT_DAYS} days)")
        self.recent_button.clicked.connect(self.forget_recent_choices)
        layout.addWidget(self.recent_button)
        self.category_box = QComboBox()
        for category in Category:
            self.category_box.addItem(CATEGORY_TITLES[category], category.value)
        self.category_button = QPushButton("Delete a category…")
        self.category_button.clicked.connect(self.delete_category)
        row = QHBoxLayout()
        row.addWidget(self.category_box, 1)
        row.addWidget(self.category_button)
        layout.addLayout(row)
        self.app_box = QComboBox()
        self.app_button = QPushButton("Delete an app…")
        self.app_button.clicked.connect(self.delete_app)
        row = QHBoxLayout()
        row.addWidget(self.app_box, 1)
        row.addWidget(self.app_button)
        layout.addLayout(row)
        self.everything_button = QPushButton("Delete everything")
        self.everything_button.clicked.connect(self.delete_everything)
        layout.addWidget(self.everything_button)
        self.turn_off_button = QPushButton("Turn memory off…")
        self.turn_off_button.clicked.connect(self.turn_off)
        layout.addWidget(self.turn_off_button)

    # -- asking memory ---------------------------------------------------------------

    def _ask(
        self,
        part: str,
        query: MemoryQuery,
        on_rows: Callable[[QueryResult], None],
        on_fail: Callable[[str], None],
        *,
        again: bool = True,
    ) -> None:
        """Ask memory for ``part`` of the window. Only the newest question
        of a part is answered, and only while the window is open."""
        if not self._open:
            return
        self._serial += 1
        asked = self._asked[part] = self._serial

        def arrived(result: QueryResult) -> None:
            if not self._open or self._asked.get(part) != asked:
                return  # closed since, or asked again: this answer is old
            if not result.ok:
                on_fail(MEMORY_OFF if self._port.state is MemoryState.OFF else UNAVAILABLE)
            elif result.generation < self._port.generation:
                # Read before everything was forgotten: never shown. Ask once
                # more; a second old answer is treated as no answer.
                if again:
                    self._ask(part, query, on_rows, on_fail, again=False)
                else:
                    on_fail(UNAVAILABLE)
            else:
                on_rows(result)

        self._port.query(query, arrived)

    def refresh(self) -> None:
        """Read again what the open tab shows. Does nothing while hidden."""
        if not self._open:
            return
        self._sync()
        self._load_apps()
        self._load_tab()

    def _load_tab(self) -> None:
        if not self._open:
            return
        index = self.tabs.currentIndex()
        if index == 0:
            self._load_counts()
        elif index == 1:
            self._load_days()
        elif index == 2:
            self._load_records()
        elif index == 3:
            self._load_preferences()
            self._load_history()

    def _load_counts(self) -> None:
        if not self._open:
            return
        self.counts_label.setText(LOADING)
        self._ask(
            "counts",
            CountsQuery(),
            lambda result: self.counts_label.setText(self._counts_text(result.rows)),
            self.counts_label.setText,
        )

    def _load_apps(self, offset: int = 0) -> None:
        if not self._open:
            return
        if offset == 0:
            self._set_apps({})

        def arrived(result: QueryResult) -> None:
            found = dict(self._apps)
            for row in result.rows:
                app_id, bundle_id = row.get("app_id"), row.get("bundle_id")
                if _is_int(app_id) and isinstance(bundle_id, str) and len(found) < MAX_APPS:
                    found[app_id] = bundle_id
            self._set_apps(found)
            if len(result.rows) >= PAGE and len(found) < MAX_APPS:
                self._load_apps(offset + PAGE)

        self._ask("apps", TablePageQuery("app", offset, PAGE), arrived, lambda _text: None)

    def _load_page(self, part: str, table: str, grid: RecordGrid, pager: Pager) -> None:
        if not self._open:
            return
        grid.show_message(LOADING)
        pager.waiting()

        def arrived(result: QueryResult) -> None:
            grid.show_rows(
                table, result.rows, self._apps, note="" if result.complete else INCOMPLETE
            )
            pager.shown(len(result.rows))

        self._ask(part, TablePageQuery(table, pager.offset, PAGE), arrived, grid.show_message)

    def _load_days(self) -> None:
        self._load_page("days", "day_summary", self.days_grid, self.days_pager)

    def _load_records(self) -> None:
        self._load_page("records", self.current_table, self.records_grid, self.records_pager)

    def _load_history(self) -> None:
        self._load_page("history", "preference_event", self.history_grid, self.history_pager)

    def _load_preferences(self) -> None:
        if not self._open:
            return
        self._pref_rows, self._prefs_known, self._prefs_failed = (), False, ""
        self._match_preferences()

        def arrived(result: QueryResult) -> None:
            self._pref_rows = result.rows
            self._prefs_known = result.complete and len(result.rows) < PAGE
            self._match_preferences()

        def failed(text: str) -> None:
            self._prefs_failed = text
            self._show_preferences()

        self._ask("preferences", TablePageQuery("preference", 0, PAGE), arrived, failed)

    @property
    def current_table(self) -> str:
        """The table chosen on the Records tab."""
        return str(self.table_box.currentData())

    def _table_chosen(self) -> None:
        self.records_pager.offset = 0
        self._load_records()

    # -- what is shown without asking --------------------------------------------------

    def _sync(self) -> None:
        """Everything that needs no query: the state, the choices, the
        notices, the preferences in force and the retention."""
        settings = self._settings()
        state = self._port.state
        self.state_label.setText(STATE_TEXT[state])
        self.hint_label.setText("" if settings.enabled else TURN_ON_HINT)
        aware = self._awareness_on()
        chosen = {
            Category.ANSWERS: settings.answers,
            Category.ACTIVITY: settings.activity,
            Category.APPS: settings.apps,
        }
        for category, box in self.choice_boxes.items():
            needs_awareness = category is not Category.ANSWERS and not aware
            box.setChecked(chosen[category])
            # A choice that needs App Awareness can still be turned off without it.
            box.setEnabled(settings.enabled and (not needs_awareness or chosen[category]))
            text = CATEGORY_TEXTS[category]
            if needs_awareness:
                text += " " + (NOT_RECORDING if chosen[category] else NEEDS_AWARENESS)
            self.choice_notes[category].setText(text)
        lines = [_notice_line(line) for line in list(self._notices())[:MAX_NOTICES]]
        self.notices_label.setText("\n".join(f"• {line}" for line in lines if line) or NO_NOTICES)
        self.confirm_clock_button.setVisible(
            self._on_confirm_clock is not None and _notice_line(CLOCK_NOTICE) in lines
        )
        self.turn_off_button.setEnabled(settings.enabled)
        self._sync_retention(settings)
        self._show_preferences()

    def _sync_retention(self, settings: MemorySettings) -> None:
        current = (
            settings.retain_activity_days,
            settings.retain_answers_days,
            settings.retain_summaries_days,
            settings.retain_history_days,
        )
        if self._retention_shown == current:
            return
        # Follow the settings only where the user has not started editing.
        if self._retention_shown is None or self._retention_values() == self._retention_shown:
            for box, days in zip(self.retention_boxes.values(), current, strict=True):
                box.blockSignals(True)
                box.setValue(days)
                box.blockSignals(False)
        self._retention_shown = current
        self._retention_edited()

    def _retention_values(self) -> tuple[int, int, int, int]:
        a, b, c, d = (box.value() for box in self.retention_boxes.values())
        return (a, b, c, d)

    def _retention_edited(self) -> None:
        self.retention_button.setEnabled(
            self._retention_shown is not None and self._retention_values() != self._retention_shown
        )

    def _counts_text(self, rows: Sequence[Row]) -> str:
        """Everything the counts result carries: the file's size, the oldest
        and newest day, and how many records each table holds."""
        counts: dict[str, object] = {}
        facts: dict[str, object] = {}
        for row in rows:
            table = row.get("table")
            if isinstance(table, str):
                counts[table] = row.get("rows", row.get("count"))
                continue
            for key, value in row.items():
                (counts if key in TABLES else facts)[str(key)] = value
        lines = []
        size = facts.pop("size_bytes", None)
        if _is_int(size):
            lines.append(f"File size: {_size(size)}")
        for key, title in (("oldest_day", "Oldest day"), ("newest_day", "Newest day")):
            if key in facts:
                value = facts.pop(key)
                lines.append(f"{title}: {'none yet' if value is None else _plain(value)}")
        lines += [f"{plain_line(key)}: {_plain(value)}" for key, value in facts.items()]
        for table in [*TABLES, *(t for t in counts if t not in TABLES)]:
            if table in counts:
                name = TABLE_NAMES.get(table, plain_line(table))
                lines.append(f"{name}: {_plain(counts[table])}")
        return "\n".join(lines) or EMPTY

    def _app_text(self, bundle_id: str) -> str:
        """An app as it is shown: its name, with the identifier beside it."""
        try:
            name = plain_line(self._app_name(bundle_id))
        except Exception:
            name = ""  # the name could not be looked up: the identifier alone
        shown = plain_line(bundle_id)
        return f"{name} ({shown})" if name and name != shown else shown

    def _set_apps(self, apps: dict[int, str]) -> None:
        self._apps = apps
        for grid in (self.days_grid, self.records_grid, self.history_grid):
            grid.set_apps(apps)
        self._fill_app_box()
        if self._pref_rows:
            self._match_preferences()

    def _fill_app_box(self) -> None:
        self.app_box.clear()
        for bundle_id in sorted(set(self._apps.values())):
            self.app_box.addItem(self._app_text(bundle_id), bundle_id)
        self.app_box.setEnabled(self.app_box.count() > 0)
        self.app_button.setEnabled(self.app_box.count() > 0)
        if not self.app_box.count():
            self.app_box.addItem("No app is stored")

    # -- preferences ---------------------------------------------------------------------

    @staticmethod
    def _same(key: PreferenceKey) -> PreferenceKey:
        """Identifiers are stored in lower case; compare them that way."""
        if key.bundle_id is None:
            return key
        return replace(key, bundle_id=key.bundle_id.lower())

    def _match_preferences(self) -> None:
        """Which record in the file holds each preference in force."""
        ids: dict[PreferenceKey, int] = {}
        for row in self._pref_rows:
            kind, attribute, pref_id = (
                row.get("subject_kind"),
                row.get("attribute"),
                row.get("pref_id"),
            )
            if not (isinstance(kind, str) and isinstance(attribute, str) and _is_int(pref_id)):
                continue
            topic, bundle_id, app_id = row.get("topic"), row.get("bundle_id"), row.get("app_id")
            if not isinstance(bundle_id, str):
                bundle_id = self._apps.get(app_id) if _is_int(app_id) else None
            key = PreferenceKey(
                kind, attribute, topic if isinstance(topic, str) else None, bundle_id
            )
            ids[self._same(key)] = pref_id
        self._pref_ids = ids
        self._show_preferences()

    def _show_preferences(self) -> None:
        """The preferences in force, from RAM, never from a query. The rows
        are written out again only when something changed, so that a button
        is not replaced under the pointer."""
        if not self._open:
            return
        stated = sorted(
            self._port.stated_preferences.items(),
            key=lambda kv: (
                kv[0].subject_kind,
                kv[0].topic or "",
                kv[0].bundle_id or "",
                kv[0].attribute,
            ),
        )[:PAGE]
        notes = []
        if not self._port.preferences_loaded:
            notes.append(PREFERENCES_LOADING)
        elif not stated:
            notes.append(NO_PREFERENCES)
        if self._prefs_failed:
            notes.append(self._prefs_failed)
        self.prefs_note.setText("\n".join(notes))
        shown = tuple(
            (key, value, self._pref_ids.get(self._same(key)), self._prefs_known)
            for key, value in stated
        )
        if shown == self._prefs_shown:
            return
        self._prefs_shown = shown
        table = self.prefs_table
        table.clear()
        table.setHorizontalHeaderLabels(PREFERENCE_HEADERS)
        table.setRowCount(len(shown))
        self.pref_buttons = []
        for r, (key, value, pref_id, known) in enumerate(shown):
            if pref_id is not None:
                saved = PREF_SAVED
            else:
                saved = PREF_NOT_SAVED if known else PREF_IN_FORCE
            for c, text in enumerate((self._about(key), key.attribute, value, saved)):
                item = QTableWidgetItem(plain_line(text))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                table.setItem(r, c, item)
            button = QPushButton("Delete")
            # Deleted by its record in the file; until that is known, or
            # while it is not in the file yet, there is nothing to name.
            button.setEnabled(pref_id is not None)
            if pref_id is not None:
                scope = ForgetRecord("preference", pref_id)
                button.clicked.connect(lambda _c=False, s=scope: self._forget(s, Q_RECORD))
            table.setCellWidget(r, 4, button)
            self.pref_buttons.append(button)
        table.resizeColumnsToContents()

    def _about(self, key: PreferenceKey) -> str:
        if key.subject_kind == "app" and key.bundle_id is not None:
            return f"App: {self._app_text(key.bundle_id)}"
        if key.subject_kind == "topic" and key.topic is not None:
            return f"Topic: {key.topic}"
        return "Everything"

    def preference_rows(self) -> list[tuple[str, str, str, str]]:
        """The preferences shown: about, setting, value, in the file."""
        out = []
        for r in range(self.prefs_table.rowCount()):
            cells = [self.prefs_table.item(r, c) for c in range(4)]
            a, b, c, d = ("" if item is None else item.text() for item in cells)
            out.append((a, b, c, d))
        return out

    # -- choices and retention -----------------------------------------------------------

    def _choose(self, category: Category, checked: bool) -> None:
        settings = self._settings()
        blocked = checked and category is not Category.ANSWERS and not self._awareness_on()
        if blocked or (category is Category.APPS and checked and not self._confirm(Q_APPS_ON)):
            self._sync()  # the box unticks again
            return
        self._on_settings(replace(settings, **{category.value: checked}))
        self._sync()

    def confirm_clock(self) -> None:
        """ "The date on this Mac is right": memory may remove what is old
        again. The notice goes when memory takes it back, not before."""
        if self._on_confirm_clock is None:
            return
        self._on_confirm_clock()
        self._sync()

    def apply_retention(self) -> None:
        """Save the four limits. A lower limit deletes at once, so it asks."""
        settings = self._settings()
        activity, answers, summaries, history = self._retention_values()
        wanted = replace(
            settings,
            retain_activity_days=activity,
            retain_answers_days=answers,
            retain_summaries_days=summaries,
            retain_history_days=history,
        )
        if wanted == settings:
            return
        lowered = (
            activity < settings.retain_activity_days
            or answers < settings.retain_answers_days
            or summaries < settings.retain_summaries_days
            or history < settings.retain_history_days
        )
        if lowered and not self._confirm(Q_RETENTION):
            return
        self._on_settings(wanted)
        self.retention_status.setText(SAVED if self._settings() == wanted else NOT_SAVED)
        self._sync()

    # -- deleting ------------------------------------------------------------------------

    def _forget(self, scope: ForgetScope, question: str) -> None:
        """Ask once, then delete. "Deleted." is said by ``_forgotten`` alone."""
        if not self._confirm(question):
            return
        self._delete_started()
        self._port.forget(scope, self._forgotten)

    def _delete_started(self) -> None:
        if not self._deletes_waiting:
            self._delete_failed = False
        self._deletes_waiting += 1
        self.status.setText(DELETING)

    def _forgotten(self, ok: bool) -> None:
        self._deletes_waiting = max(0, self._deletes_waiting - 1)
        self._delete_failed = self._delete_failed or ok is not True
        if not self._deletes_waiting:
            self.status.setText(NOT_CONFIRMED if self._delete_failed else DELETED)
        if self._open:
            self._drop_rows(LOADING)  # nothing read before the delete stays on any tab
            self.refresh()

    def turn_off_done(self, ok: bool) -> None:
        """Called by whoever carried out ``on_turn_off(True)``: whether the
        delete of everything is on disk."""
        self._forgotten(ok)

    def _on_forget_issued(self, _scope: ForgetScope) -> None:
        """Something is being forgotten, here or elsewhere: hold none of it.
        Reading again waits until the forget has been handed over."""
        if not self._open:
            return
        self._drop_rows(LOADING)
        if not self._reload_due:
            self._reload_due = True
            QTimer.singleShot(0, self._reload)

    def _reload(self) -> None:
        self._reload_due = False
        self.refresh()

    def _record_can_go(self, table: str, row: Row) -> bool:
        if table == "app":
            return isinstance(row.get("bundle_id"), str)
        return table in ROW_ID and _is_int(row.get(ROW_ID[table]))

    def _delete_record(self, table: str, row: Row) -> None:
        if not self._record_can_go(table, row):
            return
        if table == "app":
            # By identifier, not by record number, so that whatever is held
            # about the app while it runs is dropped as well.
            bundle_id = str(row["bundle_id"])
            self._forget(ForgetApp(bundle_id), Q_APP.format(app=self._app_text(bundle_id)))
            return
        row_id = row[ROW_ID[table]]
        if _is_int(row_id):
            self._forget(ForgetRecord(table, row_id), Q_RECORD)

    def _delete_day_of(self, _table: str, row: Row) -> None:
        day = row.get("day")
        if isinstance(day, str):
            self._forget(ForgetDay(day), Q_DAY.format(day=plain_line(day)))

    def delete_today(self) -> None:
        day = self._today()
        self._forget(ForgetDay(day), Q_DAY.format(day=f"today ({day})"))

    def forget_recent_choices(self) -> None:
        self._forget(ForgetRecentChoices(RECENT_DAYS), Q_RECENT)

    def delete_category(self) -> None:
        category = Category(self.category_box.currentData())
        self._forget(ForgetCategory(category), Q_CATEGORY.format(title=CATEGORY_TITLES[category]))

    def delete_app(self) -> None:
        bundle_id = self.app_box.currentData()
        if isinstance(bundle_id, str):
            self._forget(ForgetApp(bundle_id), Q_APP.format(app=self._app_text(bundle_id)))

    def delete_everything(self) -> None:
        self._forget(ForgetEverything(), Q_EVERYTHING)

    def turn_off(self) -> None:
        """Ask keep or delete, then hand over to ``on_turn_off``."""
        delete = self._ask_turn_off()
        if delete is None:
            return
        if delete:
            self._delete_started()  # "Deleted." only once ``turn_off_done(True)`` arrives
        else:
            self.status.setText(TURNED_OFF_KEPT)
        self._on_turn_off(delete)
        self.refresh()

    # -- export --------------------------------------------------------------------------

    def export(self) -> None:
        path = self._choose_export_path()
        if path is None:
            return
        synced = synced_folder(path, self._home)
        self.export_warning.setText(SYNCED_WARNING if synced else "")
        if synced and not self._confirm(Q_SYNCED):
            self.export_status.setText(EXPORT_CANCELLED)
            return
        self._exports_waiting += 1
        self.export_status.setText(EXPORTING)
        self._port.export(path, self._exported)

    def _exported(self, ok: bool) -> None:
        self._exports_waiting = max(0, self._exports_waiting - 1)
        if not self._exports_waiting:
            self.export_status.setText(EXPORTED if ok is True else EXPORT_FAILED)

    # -- open and closed -----------------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        self._open = True
        if not self._deletes_waiting:
            self.status.setText("")
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 (Qt override)
        self._stop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        self._stop()
        super().closeEvent(event)

    def _stop(self) -> None:
        """Closed: ask for nothing more, take no late answer, and keep no
        row and no app name in a hidden window."""
        self._open = False
        self._timer.stop()
        self._drop_rows("")
        self.export_warning.setText("")
        self._retention_shown = None  # limits typed but not applied are not kept

    def _drop_rows(self, message: str) -> None:
        self._asked.clear()
        for grid in (self.days_grid, self.records_grid, self.history_grid):
            grid.show_message(message)
        for pager in (self.days_pager, self.records_pager, self.history_pager):
            pager.waiting()
        self.counts_label.setText(message)
        self._pref_rows, self._pref_ids, self._prefs_known = (), {}, False
        self._prefs_failed = ""
        self._prefs_shown = None
        self.pref_buttons = []
        self.prefs_table.clear()
        self.prefs_table.setRowCount(0)
        self._apps = {}
        self._fill_app_box()

    @property
    def refreshing(self) -> bool:
        return self._timer.isActive()

    @property
    def deleting(self) -> bool:
        """A delete has been asked for and not yet confirmed or refused."""
        return self._deletes_waiting > 0
