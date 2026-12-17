"""The screen shown when memory is turned on.

It must say what is recorded and what never is before anything is recorded,
start with the Apps choice unticked, and take every way of leaving it other
than "Turn memory on" as a no.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from moyena.app import create_qt_app
from moyena.memory.contract import MemorySettings
from moyena.ui.memory_consent import (
    ACTIVITY_NEEDS_AWARENESS,
    APPS_NEEDS_AWARENESS,
    APPS_TEXT,
    DECLINED,
    DELETION_LIMIT,
    GAP_LIMIT,
    NEVER_COLLECTED,
    ConsentResult,
    MemoryConsentDialog,
)

# Every item of "Never collected" in the design, by a word that must appear.
NEVER_WORDS = (
    "screen contents",
    "window titles",
    "document names",
    "URLs",
    "browser history",
    "clipboard",
    "keystrokes",
    "typing rate",
    "camera frames",
    "landmarks",
    "presence or tiredness seen by the camera",
    "biometric",
    "the words of a bubble",
    "generated text",
    "free text",
)


def dialog(
    tmp_path: Path, *, awareness_on: bool = True, reply_counts_exist: bool = False
) -> MemoryConsentDialog:
    create_qt_app([])
    return MemoryConsentDialog(
        file_path=tmp_path / "memory" / "memory.sqlite3",
        awareness_on=awareness_on,
        reply_counts_exist=reply_counts_exist,
    )


def test_apps_is_unticked_and_the_other_two_choices_are_ticked(tmp_path: Path) -> None:
    d = dialog(tmp_path)
    assert d.answers_box.isChecked() and d.activity_box.isChecked()
    assert not d.apps_box.isChecked()
    assert d.apps_box.isEnabled() and d.activity_box.isEnabled()
    assert d.counts_box is None  # no reply counts: nothing to bring along
    d.turn_on_button.click()
    assert d.result() == QDialog.DialogCode.Accepted
    assert d.outcome == ConsentResult(
        accepted=True, answers=True, activity=True, apps=False, import_counts=False
    )


def test_what_the_user_ticks_is_what_comes_back(tmp_path: Path) -> None:
    d = dialog(tmp_path, reply_counts_exist=True)
    d.answers_box.setChecked(False)
    d.apps_box.setChecked(True)
    assert d.counts_box is not None
    d.counts_box.setChecked(True)
    d.turn_on_button.click()
    assert d.outcome == ConsentResult(
        accepted=True, answers=False, activity=True, apps=True, import_counts=True
    )


def test_reply_counts_are_offered_only_when_there_are_some_and_start_unticked(
    tmp_path: Path,
) -> None:
    d = dialog(tmp_path, reply_counts_exist=True)
    assert d.counts_box is not None
    assert d.counts_box.text() == "Bring my reply counts along"
    assert not d.counts_box.isChecked()
    assert "feedback.json" in d.text()
    d.turn_on_button.click()
    assert not d.outcome.import_counts
    assert "feedback.json" not in dialog(tmp_path).text()


def test_activity_and_apps_cannot_be_chosen_while_app_awareness_is_off(tmp_path: Path) -> None:
    d = dialog(tmp_path, awareness_on=False)
    for box in (d.activity_box, d.apps_box):
        assert not box.isEnabled() and not box.isChecked()
    assert d.answers_box.isEnabled() and d.answers_box.isChecked()
    assert ACTIVITY_NEEDS_AWARENESS in d.text() and APPS_NEEDS_AWARENESS in d.text()
    d.turn_on_button.click()
    assert d.outcome == ConsentResult(
        accepted=True, answers=True, activity=False, apps=False, import_counts=False
    )
    assert "Needs App Awareness" not in dialog(tmp_path).text()  # on: no such line


def test_a_disabled_choice_is_never_reported_as_chosen(tmp_path: Path) -> None:
    d = dialog(tmp_path, awareness_on=False)
    d.apps_box.setChecked(True)  # not possible by hand; the answer must not trust the box
    d.activity_box.setChecked(True)
    d.turn_on_button.click()
    assert not d.outcome.apps and not d.outcome.activity


def test_not_now_means_no_whatever_is_ticked(tmp_path: Path) -> None:
    d = dialog(tmp_path, reply_counts_exist=True)
    d.apps_box.setChecked(True)
    assert d.outcome == DECLINED  # before any button: nothing agreed
    d.not_now_button.click()
    assert d.result() == QDialog.DialogCode.Rejected
    assert d.outcome == DECLINED
    nothing = (d.outcome.answers, d.outcome.activity, d.outcome.apps, d.outcome.import_counts)
    assert not d.outcome.accepted and not any(nothing)


def test_closing_the_window_means_no(tmp_path: Path) -> None:
    d = dialog(tmp_path)
    d.show()
    d.close()
    assert d.outcome == DECLINED
    d = dialog(tmp_path)
    d.reject()  # Escape
    assert not d.outcome.accepted


def test_return_does_not_turn_memory_on(tmp_path: Path) -> None:
    d = dialog(tmp_path)
    assert d.not_now_button.isDefault()
    assert not d.turn_on_button.isDefault() and not d.turn_on_button.autoDefault()
    assert d.turn_on_button.text() == "Turn memory on"
    assert d.not_now_button.text() == "Not now"


def test_the_screen_says_what_is_recorded_what_never_is_and_where(tmp_path: Path) -> None:
    d = dialog(tmp_path)
    text = d.text()
    for title in ("Preferences and answers", "Activity", "Apps"):
        assert title in text
    assert len(NEVER_COLLECTED) == len(NEVER_WORDS)
    for word in NEVER_WORDS:
        assert word in text, word
    assert str(tmp_path / "memory" / "memory.sqlite3") in text
    assert d.path_label.text().endswith(str(tmp_path / "memory" / "memory.sqlite3"))
    # Apps has its own explanation: which apps are kept, and never a private one.
    assert APPS_TEXT in text
    assert "Which apps you used" in APPS_TEXT and "Private apps are never kept" in APPS_TEXT
    # How to look, export and delete.
    for word in ("Memory window", "exports", "deletes"):
        assert word in text


def test_the_screen_states_both_limits_and_does_not_promise_secure_erasure(
    tmp_path: Path,
) -> None:
    text = dialog(tmp_path).text()
    assert DELETION_LIMIT in text and GAP_LIMIT in text
    assert "not secure erasure" in DELETION_LIMIT
    assert DELETION_LIMIT.count(".") == 1  # one sentence
    assert "the record shows a gap, which cannot be told apart from a pause" in GAP_LIMIT


def test_the_screen_shows_the_retention_in_force(tmp_path: Path) -> None:
    text = dialog(tmp_path).text()
    for days in ("90 days", "180 days", "365 days", "30 to 365 days"):
        assert days in text
    create_qt_app([])
    shorter = MemoryConsentDialog(
        file_path=tmp_path / "memory.sqlite3",
        awareness_on=True,
        settings=MemorySettings(retain_activity_days=30, retain_answers_days=45),
    )
    assert "by hour: 30 days" in shorter.text() and "Answers: 45 days" in shorter.text()


def test_every_label_is_plain_text(tmp_path: Path) -> None:
    create_qt_app([])
    d = MemoryConsentDialog(
        file_path=tmp_path / "<b>bold</b> {path} {0}.sqlite3", awareness_on=False
    )
    assert d.labels()
    for label in d.labels():
        assert label.textFormat() is Qt.TextFormat.PlainText
    # Shown as typed: never as markup, and never as a placeholder to fill in.
    assert d.path_label.text().endswith("<b>bold</b> {path} {0}.sqlite3")


def test_the_screen_holds_no_data_and_touches_no_file(tmp_path: Path) -> None:
    d = dialog(tmp_path, reply_counts_exist=True)
    d.turn_on_button.click()
    assert list(tmp_path.iterdir()) == []  # the dialog made nothing; the caller acts on the answer
