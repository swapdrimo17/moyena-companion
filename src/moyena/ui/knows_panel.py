"""The "What Moyena knows" panel: App Awareness made visible.

It shows the working memory's snapshot (``WorkingMemory.snapshot``), grouped
by how each item is known: Seen (observed), Estimated, Possible (inferred,
never stated as fact) and Unknown. When the opt-in reply counts are kept it
shows them too (``FeedbackStore.summary``); when they are no longer kept but
a file of them is still on disk, it says so. Two buttons: "Clear what Moyena
knows" (every app record in RAM goes at once) and "Delete reply counts" (the
file on disk goes; an error is shown if it cannot be deleted).

Every label is plain text (``Qt.PlainText``), so an app name can never be
read as markup, and each line is cut to one bounded line. A private app is
never shown: the working memory never names one. The panel refreshes about
once a second while it is open and stops when it is closed. Nothing here is
logged.

Milestone 2. With memory on, what is shown here is no longer everything
Moyena keeps, so the footnote says what memory keeps and where to look, and
"Clear what Moyena knows" also deletes today's stored activity: otherwise the
next launch would recall what was just cleared. The panel says that delete
happened only once memory confirms it is on disk. The words for this are the
Memory window's and are read only while memory is on.

With memory on there is one more group, "From earlier days": what memory
recalls, as at most six lines that memory's retriever worded (``Recalled``).
Each line keeps its wording and is marked with how it is known, in the words
of the groups above; a preference the user stated is marked "You said". No
app is named or counted in it. The panel asks for the lines when it opens and
at most once a minute while it is open; they arrive later, never inside the
call that asks. The group is emptied at once when anything is forgotten, and
it is not there at all while memory is off.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from moyena.awareness.model import ContextSnapshot, Knowledge
from moyena.dialogue.feedback import Outcome
from moyena.dialogue.feedback_store import FeedbackRow
from moyena.memory.contract import MemorySettings
from moyena.state.schema import Topic

REFRESH_MS = 1000
RECALL_ASK_MS = 60_000  # while open, memory is asked again this often and no oftener
MAX_LINE = 120
MAX_RECALLED = 6  # lines from earlier days

SECTIONS: dict[Knowledge, str] = {
    Knowledge.OBSERVED: "Seen",
    Knowledge.ESTIMATED: "Estimated",
    Knowledge.INFERRED: "Possible",
    Knowledge.UNKNOWN: "Unknown",
}
NOTHING = "Nothing right now"
FOOTNOTE = (
    "Kept in memory on this Mac only. It is forgotten when you turn App Awareness "
    "off, clear it here, or quit Moyena."
)
COUNTS_OFF = "Not kept. Turn on Keep Reply Counts in the App Awareness menu to keep them."
COUNTS_STOPPED = (
    "No longer being added: Keep Reply Counts is off. The counts saved before stay "
    "in feedback.json on this Mac until you delete them with Delete reply counts."
)
COUNTS_NONE = "None yet."
DELETE_FAILED = "Could not delete the reply counts. Try again, or delete feedback.json by hand."
RECALL_TITLE = "From earlier days"
RECALL_NONE = "Nothing from earlier days yet."
RECALL_FAILED = "Could not read memory just now."
RECALL_NOTE = (
    "These come from the memory file on this Mac. Open Memory… in the menu to see, "
    "export or delete them."
)
# How a recalled line is known, in this panel's words. Unknown has no line:
# memory keeps a missing value as missing and says nothing about it.
RECALL_HOW: dict[Knowledge, str] = {
    Knowledge.STATED: "You said",
    Knowledge.OBSERVED: SECTIONS[Knowledge.OBSERVED],
    Knowledge.ESTIMATED: SECTIONS[Knowledge.ESTIMATED],
    Knowledge.INFERRED: SECTIONS[Knowledge.INFERRED],
}
CLEAR = "Clear what Moyena knows"
CLEARED = "Cleared."
DELETED = "Reply counts deleted."

TOPIC_NAMES: dict[Topic, str] = {
    Topic.CHECK_IN_ACTIVE: "Check-ins after activity",
    Topic.CHECK_IN_RESUMED: "Check-ins after a quiet spell",
    Topic.BREAK_SESSION: "Break offers after a long stretch",
    Topic.BREAK_FATIGUE: "Break offers (camera)",
    Topic.BREAK_REMINDER: "Break reminders you asked for",
    Topic.MOMENT_PAUSE: "A pause after a long stretch",
    Topic.MOMENT_BACK: "Back from a pause",
    Topic.MOMENT_LONG_STRETCH: "A long stretch in one app",
    Topic.MOMENT_SWITCHING: "Moving between apps",
    Topic.MOMENT_FIRST: "The start of the day",
    Topic.MOMENT_RETURN: "Back to an app from earlier",
    Topic.MOMENT_SETTLED: "Settling into a new app",
    Topic.MOMENT_LONG_DAY: "A long day",
    Topic.FOLLOW_UP: "Follow-ups you asked for",
}


@dataclass(frozen=True, slots=True)
class Recalled:
    """What the "From earlier days" group shows now. ``lines``: memory's own
    lines, each with how it is known, in memory's order. ``answered``: memory
    has answered since the group was last emptied, so no lines means there is
    nothing; until then it means nothing is known yet, and nothing is said.
    ``failed``: the answer was that memory could not be read."""

    lines: tuple[tuple[Knowledge, str], ...] = ()
    answered: bool = False
    failed: bool = False


def recalled_text(recalled: Recalled) -> str:
    """The body of the group: the lines, or the one line that says why there
    are none. Empty while memory has not answered."""
    if recalled.failed:
        return RECALL_FAILED
    lines = []
    for knowledge, text in recalled.lines[:MAX_RECALLED]:
        line, how = plain_line(text), RECALL_HOW.get(knowledge)
        if line and how is not None:  # unknown is never worded as a fact
            lines.append(f"• {line} ({how})")
    if lines:
        return "\n".join(lines)
    return RECALL_NONE if recalled.answered else ""


def plain_line(text: str) -> str:
    """One bounded line: control and format characters gone, whitespace
    collapsed, at most ``MAX_LINE`` characters."""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in text
        if unicodedata.category(ch) not in {"Cc", "Cf", "Co", "Cs"} or ch in "\t\n\r"
    )
    line = " ".join(kept.split())
    if len(line) > MAX_LINE:
        line = line[: MAX_LINE - 1].rstrip() + "…"
    return line


def _plain_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    return label


def _counts_line(topic: Topic, counts: dict[Outcome, int]) -> str:
    name = TOPIC_NAMES.get(topic, topic.value.replace("_", " ").capitalize())
    parts = [f"{o.value} {counts[o]}" for o in Outcome if counts.get(o)]
    return f"{name}: {', '.join(parts)}"


class KnowsPanel(QWidget):
    """See the module docstring. ``snapshot``: the working memory's snapshot
    now. ``reply_counts``: the store's rows, or None when the store is off.
    ``on_clear``: clear what Moyena knows. ``on_delete_counts``: delete the
    counts; False if the file could not be deleted, None when the answer
    follows later (the caller then writes the status line itself). ``counts_saved``: with
    the store off, whether counts saved before are still on disk.
    ``memory_settings``: the ``[memory]`` settings memory runs with now
    (``enabled`` False while memory is off); None when there is no memory.
    ``forget_today``: delete today's stored activity and report, later, whether
    that is on disk. ``recalled``: what the "From earlier days" group shows
    now, or None for no group (memory is off). ``ask_recalled``: ask memory
    for those lines again; it returns at once. ``recall_closed``: the panel
    no longer shows them."""

    def __init__(
        self,
        *,
        snapshot: Callable[[], ContextSnapshot],
        reply_counts: Callable[[], tuple[FeedbackRow, ...] | None],
        on_clear: Callable[[], None],
        on_delete_counts: Callable[[], bool | None],
        counts_saved: Callable[[], bool] = lambda: False,
        memory_settings: Callable[[], MemorySettings] | None = None,
        forget_today: Callable[[Callable[[bool], None]], None] | None = None,
        recalled: Callable[[], Recalled | None] | None = None,
        ask_recalled: Callable[[], None] | None = None,
        recall_closed: Callable[[], None] | None = None,
        interval_ms: int = REFRESH_MS,
        recall_interval_ms: int = RECALL_ASK_MS,
    ) -> None:
        super().__init__(None)
        self._recalled = recalled
        self._ask_recalled = ask_recalled
        self._recall_closed = recall_closed
        self._counts_saved = counts_saved
        self._memory_settings = memory_settings
        self._forget_today = forget_today
        self._deletes_waiting = 0  # deletes of today asked for and not yet answered
        self._delete_failed = False
        self._snapshot = snapshot
        self._reply_counts = reply_counts
        self._on_clear = on_clear
        self._on_delete_counts = on_delete_counts
        self.setWindowTitle("What Moyena knows")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        self.titles: dict[str, QLabel] = {}
        self.labels: dict[str, QLabel] = {}
        for key, title in [*((k.value, t) for k, t in SECTIONS.items()), ("counts", "Replies")]:
            heading = _plain_label(title)
            font = heading.font()
            font.setBold(True)
            heading.setFont(font)
            self.titles[key] = heading
            self.labels[key] = _plain_label(NOTHING)
            layout.addWidget(heading)
            layout.addWidget(self.labels[key])
        self._build_recall_group(layout)
        self.footnote = _plain_label(FOOTNOTE)
        layout.addWidget(self.footnote)
        self.status = _plain_label("")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.clear_button = QPushButton(CLEAR)
        self.clear_button.clicked.connect(self.clear)
        self.delete_button = QPushButton("Delete reply counts")
        self.delete_button.clicked.connect(self.delete_counts)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.delete_button)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.refresh)
        self._recall_timer = QTimer(self)
        self._recall_timer.setInterval(recall_interval_ms)
        self._recall_timer.timeout.connect(self._ask_for_recalled)

    def _build_recall_group(self, layout: QVBoxLayout) -> None:
        """From earlier days: a title, the lines and one sentence about where
        they come from. Part of the panel only while memory is on."""
        self.recall_title = _plain_label(RECALL_TITLE)
        bold = self.recall_title.font()
        bold.setBold(True)
        self.recall_title.setFont(bold)
        self.recall_label = _plain_label("")
        self.recall_note = _plain_label(RECALL_NOTE)
        self._recall_group = (self.recall_title, self.recall_label, self.recall_note)
        for part in self._recall_group:
            part.setVisible(False)
            layout.addWidget(part)

    # -- contents --------------------------------------------------------------

    def refresh(self) -> None:
        snap = self._snapshot()
        grouped: dict[Knowledge, list[str]] = {k: [] for k in SECTIONS}
        for item in snap.items:
            line = plain_line(item.label)
            if line:
                grouped[item.knowledge].append(f"• {line}")
        for knowledge, lines in grouped.items():
            self.labels[knowledge.value].setText("\n".join(lines) or NOTHING)
        self.labels["counts"].setText(self._counts_text())
        self._show_memory_words()
        self.show_recalled()

    def _memory(self) -> MemorySettings | None:
        """The memory settings while memory is on and can be told to forget;
        None otherwise, and then the panel is exactly the Milestone 1 panel."""
        if self._memory_settings is None or self._forget_today is None:
            return None
        settings = self._memory_settings()
        return settings if settings.enabled else None

    def _show_memory_words(self) -> None:
        """The footnote and the clear button say what is true now."""
        settings = self._memory()
        if settings is None:
            footnote, button = FOOTNOTE, CLEAR
        else:
            from moyena.ui import memory_window as words  # noqa: PLC0415 (only with memory on)

            footnote = words.knows_footnote(settings) or FOOTNOTE
            button = words.KNOWS_CLEAR_WITH_MEMORY
        if self.footnote.text() != footnote:
            self.footnote.setText(footnote)
        if self.clear_button.text() != button:
            self.clear_button.setText(button)

    def show_recalled(self) -> None:
        """The group from earlier days as it stands now, or no group. Also
        called when memory's answer arrives, without waiting for a refresh."""
        recalled = None if self._recalled is None else self._recalled()
        for part in self._recall_group:
            part.setVisible(recalled is not None)
        text = "" if recalled is None else recalled_text(recalled)
        if self.recall_label.text() != text:
            self.recall_label.setText(text)

    def empty_recalled(self) -> None:
        """Something is being forgotten: the lines from earlier days go now,
        before anything else happens. Nothing is asked of anyone here."""
        self.recall_label.setText("")

    @property
    def recall_shown(self) -> bool:
        """The group from earlier days is part of the panel now."""
        return not self.recall_title.isHidden()

    def _ask_for_recalled(self) -> None:
        if self._ask_recalled is not None:
            self._ask_recalled()

    def _counts_text(self) -> str:
        rows = self._reply_counts()
        if rows is None:
            return COUNTS_STOPPED if self._counts_saved() else COUNTS_OFF
        by_topic: dict[Topic, dict[Outcome, int]] = {}
        for row in rows:
            by_topic.setdefault(row.topic, {})[row.outcome] = row.count
        if not by_topic:
            return COUNTS_NONE
        return "\n".join(f"• {_counts_line(t, c)}" for t, c in by_topic.items())

    def text(self) -> str:
        """Everything the panel shows, for checks."""
        parts = []
        for key, title in self.titles.items():
            parts += [title.text(), self.labels[key].text()]
        if self.recall_shown:
            parts += [part.text() for part in self._recall_group]
        parts += [self.footnote.text(), self.status.text()]
        return "\n".join(parts)

    # -- buttons -----------------------------------------------------------------

    def clear(self) -> None:
        """Clear what is held while Moyena runs. With memory on, today's
        stored activity is deleted too, and only memory's own confirmation
        makes the panel say so."""
        self._on_clear()
        forget_today = self._forget_today
        if self._memory() is None or forget_today is None:
            self.status.setText(CLEARED)
            self.refresh()
            return
        from moyena.ui.memory_window import KNOWS_CLEARING  # noqa: PLC0415

        if not self._deletes_waiting:
            self._delete_failed = False
        self._deletes_waiting += 1
        self.status.setText(KNOWS_CLEARING)
        self.refresh()
        forget_today(self._today_forgotten)

    def _today_forgotten(self, ok: bool) -> None:
        from moyena.ui.memory_window import (  # noqa: PLC0415
            KNOWS_CLEAR_NOT_CONFIRMED,
            KNOWS_CLEARED_WITH_MEMORY,
        )

        self._deletes_waiting = max(0, self._deletes_waiting - 1)
        self._delete_failed = self._delete_failed or ok is not True
        if not self._deletes_waiting:
            self.status.setText(
                KNOWS_CLEAR_NOT_CONFIRMED if self._delete_failed else KNOWS_CLEARED_WITH_MEMORY
            )

    def delete_counts(self) -> None:
        ok = self._on_delete_counts()
        if ok is not None:  # None: the answer follows, and its line with it
            self.status.setText(DELETED if ok else DELETE_FAILED)
        self.refresh()

    # -- open and closed -----------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        if not self._deletes_waiting:
            self.status.setText("")
        self.refresh()
        self._timer.start()
        self._recall_timer.start()
        self._ask_for_recalled()  # the lines follow; nothing waits for them
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 (Qt override)
        self._stop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        self._stop()
        super().closeEvent(event)

    def _stop(self) -> None:
        """Closed: stop refreshing and keep no app name in a hidden label."""
        self._timer.stop()
        self._recall_timer.stop()
        for label in self.labels.values():
            label.setText(NOTHING)
        self.recall_label.setText("")
        if self._recall_closed is not None:
            self._recall_closed()

    @property
    def refreshing(self) -> bool:
        return self._timer.isActive()
