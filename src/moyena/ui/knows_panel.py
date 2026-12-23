"""The "What Moyena knows" panel: everything she knows, in one place.

Three sections, in her own plain sentences (``knows_words``):

* "Right now": what she can observe this moment.
* "Today": what she holds only while she runs, her own bubbles and promises
  included.
* "I remember": what outlives a quit. With memory on, sentences made from the
  memory file (``knows_memory``), newest first, each with its date, and a
  button to the Memory window, where every record can be seen and deleted.
  With memory off it says so, with one button that opens the consent screen;
  nothing here turns memory on by itself.

Beside each sentence one small word says how it is known (``MARKS``). Every
label is plain text (``Qt.PlainText``), so an app name can never be read as
markup, and each sentence is one bounded line of text. A private app is never
shown, and nothing says that there is one. The panel refreshes about once a
second while it is open; closed, it stops and holds no sentence. Nothing here
is logged.

"Clear what Moyena knows" empties the first two sections' records; with
memory on it also deletes today's stored activity, or the next launch would
recall what was just cleared, and says so only once memory confirms that it
is on disk. The opt-in reply counts, which are kept in a file even with
memory off, are listed under "I remember" with a button to delete them.

What memory recalls is asked for when the panel opens and at most once a
minute while it is open. The lines arrive later, never inside the call that
asks, and go at once when anything is forgotten.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QHideEvent, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from moyena.awareness.model import Knowledge
from moyena.dialogue.feedback import Outcome
from moyena.dialogue.feedback_store import FeedbackRow
from moyena.memory.contract import MemorySettings
from moyena.state.schema import Topic
from moyena.ui.knows_words import (
    COUNTS_STOPPED,
    MARKS,
    MEMORY_OFF,
    MEMORY_OFF_COUNTS,
    MEMORY_OFF_KEPT,
    Now,
    Sentence,
    Today,
    counts_sentence,
    right_now,
    today,
)

REFRESH_MS = 1000
RECALL_ASK_MS = 60_000  # while open, memory is asked again this often and no oftener
WIDTH = 500
MAX_LINE = 160

TITLE = "What Moyena knows"
NOW_TITLE = "Right now"
TODAY_TITLE = "Today"
REMEMBER_TITLE = "I remember"
FORGOTTEN_ON_QUIT = "forgotten when you quit me"
NEVER_SEEN = "I never see window titles, web pages, documents or what you type."
FOOTNOTE = f"{NEVER_SEEN} Everything here stays on this Mac."
RECALL_NONE = "Nothing to show yet. My memory is on, and this fills up as the days go by."
RECALL_FAILED = "I could not read my memory just now."
REMEMBER = "Let her remember…"
OPEN_MEMORY = "See, export or delete…"
CLEAR = "Clear what Moyena knows"
CLEARED = "Cleared. I only keep how long this stretch is, for your break reminders."
DELETE_COUNTS = "Delete reply counts"
DELETED = "Reply counts deleted."
DELETE_FAILED = "Could not delete the reply counts. Try again, or delete feedback.json by hand."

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
    """What memory gives "I remember" now. ``lines``: sentences, each with how
    it is known, newest first. ``answered``: memory has answered since the
    lines were last emptied, so no lines means there is nothing; until then
    nothing is said. ``failed``: the answer was that memory could not be read."""

    lines: tuple[tuple[Knowledge, str], ...] = ()
    answered: bool = False
    failed: bool = False


def recalled_sentences(recalled: Recalled) -> list[Sentence]:
    """The lines, or the one line that says why there are none. Empty while
    memory has not answered."""
    if recalled.failed:
        return [(None, RECALL_FAILED)]
    # Unknown is never worded as a fact.
    lines: list[Sentence] = [
        (knowledge, text)
        for knowledge, text in recalled.lines
        if knowledge in MARKS and plain_line(text)
    ]
    return lines or ([(None, RECALL_NONE)] if recalled.answered else [])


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


def counts_detail(rows: Sequence[FeedbackRow]) -> str:
    """The reply counts by kind of message, one line each (the tooltip)."""
    by_topic: dict[Topic, dict[Outcome, int]] = {}
    for row in rows:
        by_topic.setdefault(row.topic, {})[row.outcome] = row.count
    lines = []
    for topic, counts in by_topic.items():
        name = TOPIC_NAMES.get(topic, topic.value.replace("_", " ").capitalize())
        parts = [f"{o.value} {counts[o]}" for o in Outcome if counts.get(o)]
        lines.append(f"{name}: {', '.join(parts)}")
    return "\n".join(lines)


def _plain_label(text: str = "", *, dim: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    if dim:  # a palette role, so it follows light and dark by itself
        label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return label


class _Status(QLabel):
    """The line that answers a button: takes no room while it is empty."""

    def setText(self, text: str) -> None:  # noqa: N802 (Qt override)
        super().setText(text)
        self.setVisible(bool(text))


class Section(QWidget):
    """A title, a small hint beside it, and one row per sentence with its
    mark on the right. Rows are reused, so a refresh that changes nothing
    draws nothing."""

    def __init__(self, title: str, hint: str = "") -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        head = QHBoxLayout()
        self.title = _plain_label(title)
        self.title.setWordWrap(False)
        font = self.title.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.15)
        self.title.setFont(font)
        self.hint = _plain_label(hint, dim=True)
        self.hint.setWordWrap(False)
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.hint)
        outer.addLayout(head)
        self._grid = QGridLayout()
        self._grid.setColumnStretch(0, 1)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(5)
        outer.addLayout(self._grid)
        self._rows: list[tuple[QLabel, QLabel]] = []
        self._shown: tuple[Sentence, ...] = ()

    def labels(self) -> list[QLabel]:
        return [self.title, self.hint, *(label for row in self._rows for label in row)]

    def set_sentences(self, sentences: Sequence[Sentence]) -> bool:
        """Show these. True if anything changed."""
        shown = tuple((how, plain_line(text)) for how, text in sentences)
        if shown == self._shown:
            return False
        self._shown = shown
        while len(self._rows) < len(shown):
            row = (_plain_label(), _plain_label(dim=True))
            row[1].setWordWrap(False)
            for column, label in enumerate(row):
                align = Qt.AlignmentFlag.AlignTop
                if column:
                    align |= Qt.AlignmentFlag.AlignRight
                    self._grid.addWidget(label, len(self._rows), column, align)
                else:
                    self._grid.addWidget(label, len(self._rows), column)
            self._rows.append(row)
        for index, (text, mark) in enumerate(self._rows):
            how, words = shown[index] if index < len(shown) else (None, "")
            text.setText(words)
            mark.setText(MARKS.get(how, ""))
            text.setVisible(bool(words))
            mark.setVisible(bool(words))
        return True

    def text(self) -> str:
        """The sentences as they are on screen, each with its mark."""
        return "\n".join(
            f"{text} ({MARKS[how]})" if how in MARKS else text for how, text in self._shown
        )


def _rule() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setForegroundRole(QPalette.ColorRole.Mid)
    line.setFrameShadow(QFrame.Shadow.Plain)
    return line


class KnowsPanel(QWidget):
    """See the module docstring. ``now`` and ``today``: what she knows this
    moment and what she holds while she runs. ``clock``: the time of day so
    many seconds from now, in words. ``reply_counts``: the store's rows, or
    None when the store is off. ``counts_saved``: with the store off, whether
    counts saved before are still on disk. ``on_clear``: clear what Moyena
    knows. ``on_delete_counts``: delete the counts; False if the file could
    not be deleted, None when the answer follows later (the caller then writes
    the status line itself). ``on_remember``: open the consent screen.
    ``on_open_memory``: open the Memory window. ``memory_settings``: the
    ``[memory]`` settings memory runs with now (``enabled`` False while memory
    is off). ``memory_kept``: memory is off and its file is kept.
    ``forget_today``: delete today's stored activity and report, later,
    whether that is on disk. ``recalled``: what memory gives now, or None
    (memory is off). ``ask_recalled``: ask memory again; it returns at once.
    ``recall_closed``: the panel no longer shows the lines."""

    def __init__(
        self,
        *,
        now: Callable[[], Now],
        today: Callable[[], Today],
        clock: Callable[[float], str],
        reply_counts: Callable[[], tuple[FeedbackRow, ...] | None],
        on_clear: Callable[[], None],
        on_delete_counts: Callable[[], bool | None],
        on_remember: Callable[[], None],
        on_open_memory: Callable[[], None],
        memory_settings: Callable[[], MemorySettings],
        forget_today: Callable[[Callable[[bool], None]], None],
        recalled: Callable[[], Recalled | None],
        ask_recalled: Callable[[], None],
        recall_closed: Callable[[], None],
        counts_saved: Callable[[], bool] = lambda: False,
        memory_kept: Callable[[], bool] = lambda: False,
        interval_ms: int = REFRESH_MS,
        recall_interval_ms: int = RECALL_ASK_MS,
    ) -> None:
        super().__init__(None)
        self._now = now
        self._today = today
        self._clock = clock
        self._reply_counts = reply_counts
        self._counts_saved = counts_saved
        self._on_clear = on_clear
        self._on_delete_counts = on_delete_counts
        self._memory_settings = memory_settings
        self._memory_kept = memory_kept
        self._forget_today = forget_today
        self._recalled = recalled
        self._ask_recalled = ask_recalled
        self._recall_closed = recall_closed
        self._deletes_waiting = 0  # deletes of today asked for and not yet answered
        self._delete_failed = False
        self.setWindowTitle(TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setFixedWidth(WIDTH)

        self.now_section = Section(NOW_TITLE)
        self.today_section = Section(TODAY_TITLE, FORGOTTEN_ON_QUIT)
        self.memory_section = Section(REMEMBER_TITLE)
        # The reply counts have a row of their own: their file is not memory's.
        self.counts_label = _plain_label()
        self.remember_button = QPushButton(REMEMBER)
        self.remember_button.clicked.connect(on_remember)
        self.memory_button = QPushButton(OPEN_MEMORY)
        self.memory_button.clicked.connect(on_open_memory)
        self.delete_button = QPushButton(DELETE_COUNTS)
        self.delete_button.clicked.connect(self.delete_counts)
        self.clear_button = QPushButton(CLEAR)
        self.clear_button.clicked.connect(self.clear)
        self.footnote = _plain_label(FOOTNOTE, dim=True)
        self.status = _Status()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        self._build()

        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.refresh)
        self._recall_timer = QTimer(self)
        self._recall_timer.setInterval(recall_interval_ms)
        self._recall_timer.timeout.connect(self._ask_recalled)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(self.now_section)
        layout.addWidget(_rule())
        layout.addWidget(self.today_section)
        layout.addWidget(_rule())
        layout.addWidget(self.memory_section)
        layout.addWidget(self.counts_label)
        self._memory_buttons = QHBoxLayout()
        for button in (self.remember_button, self.memory_button, self.delete_button):
            button.setVisible(False)
            self._memory_buttons.addWidget(button)
        self._memory_buttons.addStretch(1)
        layout.addLayout(self._memory_buttons)
        layout.addWidget(_rule())
        layout.addWidget(self.footnote)
        bottom = QHBoxLayout()
        bottom.addWidget(self.clear_button)
        bottom.addStretch(1)
        layout.addLayout(bottom)
        layout.addWidget(self.status)
        layout.addStretch(1)  # a section that got shorter leaves its room at the end

    # -- contents --------------------------------------------------------------

    def refresh(self) -> None:
        self.now_section.set_sentences(right_now(self._now()))
        self.today_section.set_sentences(today(self._today(), self._clock))
        self._show_counts()
        self._show_memory_words()
        self.show_recalled()
        self._fit()

    def _show_memory_words(self) -> None:
        """The hint, the footnote and the buttons say what is true now."""
        settings = self._memory_settings()
        on = settings.enabled
        hint, footnote, clear = FORGOTTEN_ON_QUIT, FOOTNOTE, CLEAR
        if on:
            from moyena.ui import memory_window as words  # noqa: PLC0415 (only with memory on)

            hint = words.knows_today_hint(settings) or hint
            footnote = words.knows_footnote(settings) or footnote
            clear = words.KNOWS_CLEAR_WITH_MEMORY
        for label, text in (
            (self.today_section.hint, hint),
            (self.footnote, footnote),
            (self.clear_button, clear),
        ):
            if label.text() != text:
                label.setText(text)
        self.remember_button.setVisible(not on)
        self.memory_button.setVisible(on or self._memory_kept())

    def show_recalled(self) -> None:
        """What outlives a quit, as it stands now. Also called when memory's
        answer arrives, without waiting for a refresh."""
        recalled = self._recalled()
        if recalled is not None:
            sentences = recalled_sentences(recalled)
        elif self._memory_kept():
            sentences = [(None, MEMORY_OFF_KEPT)]
        else:
            counted = bool(self.counts_label.text())
            sentences = [(None, MEMORY_OFF_COUNTS if counted else MEMORY_OFF)]
        if self.memory_section.set_sentences(sentences) and self.isVisible():
            self._fit()

    def empty_recalled(self) -> None:
        """Something is being forgotten: the lines go now, before anything
        else happens. Nothing is asked of anyone here."""
        if self.recall_shown:
            self.memory_section.set_sentences(())

    @property
    def recall_shown(self) -> bool:
        """Memory is on, so its lines are part of the panel."""
        return self._memory_settings().enabled

    def _show_counts(self) -> None:
        rows = self._reply_counts()
        saved = self._counts_saved()
        text, detail = "", ""
        if rows is not None:
            counted = counts_sentence(rows)
            text = "" if counted is None else counted[1]
            detail = counts_detail(rows)
        elif saved:
            text = COUNTS_STOPPED
        self.counts_label.setText(text)
        self.counts_label.setToolTip(detail)
        self.counts_label.setVisible(bool(text))
        self.delete_button.setVisible(bool(text) or saved)

    def _fit(self) -> None:
        """As tall as its words need. It only grows while it is open, so a
        line that comes and goes does not make the window jump."""
        layout = self.layout()
        if layout is None:
            return
        layout.activate()
        needed = layout.totalHeightForWidth(WIDTH)
        self.setMinimumHeight(needed)
        if needed > self.height():
            self.resize(WIDTH, needed)

    def text(self) -> str:
        """Everything the panel shows, for checks."""
        parts = []
        for section in (self.now_section, self.today_section, self.memory_section):
            parts += [section.title.text(), section.hint.text(), section.text()]
        parts += [self.counts_label.text(), self.counts_label.toolTip()]
        parts += [self.footnote.text(), self.status.text()]
        return "\n".join(part for part in parts if part)

    # -- buttons -----------------------------------------------------------------

    def clear(self) -> None:
        """Clear what is held while Moyena runs. With memory on, today's
        stored activity is deleted too, and only memory's own confirmation
        makes the panel say so."""
        self._on_clear()
        if not self._memory_settings().enabled:
            self.status.setText(CLEARED)
            self.refresh()
            return
        from moyena.ui.memory_window import KNOWS_CLEARING  # noqa: PLC0415

        if not self._deletes_waiting:
            self._delete_failed = False
        self._deletes_waiting += 1
        self.status.setText(KNOWS_CLEARING)
        self.refresh()
        self._forget_today(self._today_forgotten)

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
            self._fit()

    def delete_counts(self) -> None:
        ok = self._on_delete_counts()
        if ok is not None:  # None: the answer follows, and its line with it
            self.status.setText(DELETED if ok else DELETE_FAILED)
        self.refresh()

    # -- open and closed -----------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        if not self._deletes_waiting:
            self.status.setText("")
        self.setMinimumHeight(0)
        self.resize(WIDTH, 1)
        self.refresh()
        self._timer.start()
        self._recall_timer.start()
        self._ask_recalled()  # the lines follow; nothing waits for them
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
        for section in (self.now_section, self.today_section, self.memory_section):
            section.set_sentences(())
        self.counts_label.setText("")
        self.counts_label.setToolTip("")
        self._recall_closed()

    @property
    def refreshing(self) -> bool:
        return self._timer.isActive()
