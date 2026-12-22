"""The screen shown when the user turns memory on.

One screen in plain words: what is recorded, what never is, where the file
is, how long things are kept, how to look, export and delete, and the two
limits that remain. Every sentence is a fixed text of this module; the only
things filled in are the file's path and the retention days in force. The
dialog reads no stored data and records nothing: it returns a small frozen
``ConsentResult`` and the caller acts on it.

Three choices, each a checkbox. "Preferences and answers" and "Activity"
start ticked; "Apps" starts unticked every time the screen is shown, with
its own explanation, because it changes what Moyena promised before.
"Activity" and "Apps" need App Awareness: with it off they are unticked and
cannot be ticked, and the screen says why. "Not now", Escape and closing the
window all mean no, and Return does not turn memory on.

Every label is plain text (``Qt.PlainText``). Nothing here is logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from moyena.memory.contract import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS, MemorySettings

TITLE = "Memory"
INTRO = (
    "Memory is off. If you turn it on, Moyena keeps what you choose here in one "
    "file on this Mac, so she still knows it after a restart. Nothing is recorded "
    "until you press Turn memory on, and Moyena sends none of it anywhere."
)
RECORDED_HEADING = "What is recorded"
ANSWERS_TITLE = "Preferences and answers"
ANSWERS_TEXT = (
    "What you tell Moyena you want, how that changed over time, and which answer "
    "you clicked on a bubble. A bubble you ignore or close leaves no record."
)
ACTIVITY_TITLE = "Activity"
ACTIVITY_TEXT = (
    "When you were using the Mac: each sitting, active time by hour and a summary "
    "of each day. Not which apps."
)
ACTIVITY_NEEDS_AWARENESS = (
    "Needs App Awareness, which is off. Without it Moyena cannot see that a "
    "private app is in front, so she could not leave that time out. Turn App "
    "Awareness on first, then turn Activity on in the Memory window."
)
APPS_TITLE = "Apps"
APPS_TEXT = (
    "Which apps you used and for how long, kept under each app's identifier and "
    "kind. Private apps are never kept, and an app you make private later is "
    "removed. Without this choice Moyena forgets which apps you used when you "
    "quit; with it she no longer does. Off unless you tick it."
)
APPS_NEEDS_AWARENESS = (
    "Needs App Awareness, which is off. Turn App Awareness on first, then turn "
    "Apps on in the Memory window."
)
COUNTS_TITLE = "Bring my reply counts along"
COUNTS_TEXT = (
    "Copies the counts in feedback.json (accepted, declined and snoozed, by kind "
    "of message, without dates) into memory, once. feedback.json is removed only "
    "after the copy has been checked. Left unticked, the file stays as it is."
)

NEVER_HEADING = "What is never recorded"
NEVER_COLLECTED: tuple[str, ...] = (
    "screen contents",
    "window titles",
    "document names",
    "web addresses (URLs)",
    "browser history",
    "the clipboard",
    "keystrokes",
    "typing rate",
    "camera frames",
    "face landmarks",
    "presence or tiredness seen by the camera",
    "any other biometric value",
    "the words of a bubble",
    "generated text",
    "free text of any kind",
)
NEVER_TEXT = (
    "Never, whatever you choose: "
    + ", ".join(NEVER_COLLECTED[:-1])
    + f" and {NEVER_COLLECTED[-1]}."
)

WHERE_HEADING = "Where it is kept"
WHERE_TEXT = "In one file on this Mac, readable only by your user account: {path}"

RETENTION_HEADING = "How long it is kept"

LOOK_HEADING = "Looking, exporting and deleting"
LOOK_TEXT = (
    "Memory… in Moyena's menu opens the Memory window. It shows every record, "
    "exports everything to one file, and deletes one record, a day, an app, a "
    "kind of record, your recent choices or everything. Turning memory off there "
    "asks whether to keep or delete what is stored."
)

LIMITS_HEADING = "Two limits"
DELETION_LIMIT = (
    "Deleting removes a record from Moyena's file but is not secure erasure: the "
    "disk and its snapshots can hold old data for a while, and a file you "
    "exported is yours to delete."
)
GAP_LIMIT = (
    "Time with a private app in front is left out, so the record shows a gap, "
    "which cannot be told apart from a pause or from Moyena being hidden. If you "
    "make an app private later with Apps off, its earlier time stays in the day's "
    "total, which names no app."
)

WIDTH = 820
HEIGHT = 740

TURN_ON = "Turn memory on"
NOT_NOW = "Not now"


def retention_text(settings: MemorySettings) -> str:
    """How long each kind of record is kept, with the days in force."""
    return (
        f"Sittings, app use and activity by hour: {settings.retain_activity_days} days. "
        f"Answers: {settings.retain_answers_days} days. "
        f"Daily summaries: {settings.retain_summaries_days} days. "
        f"The history of your preferences: {settings.retain_history_days} days. "
        "What you told Moyena you want is kept until you change or delete it. "
        f"Each can be set from {RETENTION_MIN_DAYS} to {RETENTION_MAX_DAYS} days in the "
        "Memory window, and older records are removed by themselves."
    )


@dataclass(frozen=True, slots=True)
class ConsentResult:
    """What the user chose on the consent screen. With ``accepted`` False
    every other field is False too: nothing was agreed to."""

    accepted: bool = False
    answers: bool = False
    activity: bool = False
    apps: bool = False
    import_counts: bool = False


DECLINED = ConsentResult()


def _plain_label(text: str = "", *, bold: bool = False, indent: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    if bold:
        font = label.font()
        font.setBold(True)
        label.setFont(font)
    if indent:
        label.setIndent(22)  # under the checkbox's text, not under its box
    return label


class MemoryConsentDialog(QDialog):
    """See the module docstring. ``file_path``: where the memory file is or
    will be. ``awareness_on``: whether App Awareness is on now.
    ``reply_counts_exist``: whether there are reply counts to bring along.
    ``settings``: only its retention days are shown."""

    def __init__(
        self,
        *,
        file_path: Path,
        awareness_on: bool,
        reply_counts_exist: bool = False,
        settings: MemorySettings | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._accepted = False
        self.setWindowTitle(TITLE)
        self._labels: list[QLabel] = []
        # The words scroll if the screen is small; the two buttons never do.
        outer = QVBoxLayout(self)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setSpacing(4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self._add(layout, INTRO)
        self._add(layout, RECORDED_HEADING, bold=True)
        self.answers_box = self._choice(layout, ANSWERS_TITLE, ANSWERS_TEXT, checked=True)
        self.activity_box = self._choice(
            layout,
            ACTIVITY_TITLE,
            ACTIVITY_TEXT,
            checked=awareness_on,
            blocked=None if awareness_on else ACTIVITY_NEEDS_AWARENESS,
        )
        self.apps_box = self._choice(
            layout,
            APPS_TITLE,
            APPS_TEXT,
            checked=False,
            blocked=None if awareness_on else APPS_NEEDS_AWARENESS,
        )
        self.counts_box: QCheckBox | None = None
        if reply_counts_exist:
            self.counts_box = self._choice(layout, COUNTS_TITLE, COUNTS_TEXT, checked=False)

        self._add(layout, NEVER_HEADING, bold=True)
        self._add(layout, NEVER_TEXT)
        self._add(layout, WHERE_HEADING, bold=True)
        # Filled in with replace, not format: a path may hold braces.
        self.path_label = self._add(layout, WHERE_TEXT.replace("{path}", str(file_path)))
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._add(layout, RETENTION_HEADING, bold=True)
        self._add(layout, retention_text(settings or MemorySettings()))
        self._add(layout, LOOK_HEADING, bold=True)
        self._add(layout, LOOK_TEXT)
        self._add(layout, LIMITS_HEADING, bold=True)
        self._add(layout, DELETION_LIMIT)
        self._add(layout, GAP_LIMIT)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.not_now_button = QPushButton(NOT_NOW)
        self.turn_on_button = QPushButton(TURN_ON)
        # Return must not give consent by accident: "Not now" is the default.
        self.turn_on_button.setAutoDefault(False)
        self.not_now_button.setDefault(True)
        self.not_now_button.clicked.connect(self.reject)
        self.turn_on_button.clicked.connect(self.accept)
        buttons.addWidget(self.not_now_button)
        buttons.addWidget(self.turn_on_button)
        outer.addLayout(buttons)
        layout.addStretch(1)
        self.resize(WIDTH, HEIGHT)

    # -- building --------------------------------------------------------------

    def _add(self, layout: QVBoxLayout, text: str, *, bold: bool = False) -> QLabel:
        label = _plain_label(text, bold=bold)
        self._labels.append(label)
        layout.addWidget(label)
        return label

    def _choice(
        self,
        layout: QVBoxLayout,
        title: str,
        text: str,
        *,
        checked: bool,
        blocked: str | None = None,
    ) -> QCheckBox:
        """A checkbox with its explanation under it. ``blocked``: why it
        cannot be ticked now; it is then unticked and disabled."""
        box = QCheckBox(title)
        box.setChecked(checked and blocked is None)
        box.setEnabled(blocked is None)
        layout.addWidget(box)
        for line in (text, blocked):
            if line is not None:
                label = _plain_label(line, indent=True)
                self._labels.append(label)
                layout.addWidget(label)
        return box

    # -- the answer --------------------------------------------------------------

    def accept(self) -> None:
        self._accepted = True
        super().accept()

    def reject(self) -> None:
        self._accepted = False
        super().reject()

    @property
    def outcome(self) -> ConsentResult:
        """What was chosen. ``DECLINED`` until "Turn memory on" is pressed,
        and after "Not now", Escape or closing the window."""
        if not self._accepted:
            return DECLINED
        return ConsentResult(
            accepted=True,
            answers=self.answers_box.isChecked(),
            activity=self.activity_box.isEnabled() and self.activity_box.isChecked(),
            apps=self.apps_box.isEnabled() and self.apps_box.isChecked(),
            import_counts=self.counts_box is not None and self.counts_box.isChecked(),
        )

    def ask(self) -> ConsentResult:
        """Show the screen and wait for the answer."""
        self.exec()
        return self.outcome

    def text(self) -> str:
        """Everything the screen says, for checks."""
        boxes = [self.answers_box, self.activity_box, self.apps_box]
        if self.counts_box is not None:
            boxes.append(self.counts_box)
        return "\n".join([*(label.text() for label in self._labels), *(b.text() for b in boxes)])

    def labels(self) -> tuple[QLabel, ...]:
        """Every label on the screen, for checks."""
        return tuple(self._labels)
