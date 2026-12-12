"""The bubble's lettering asks Qt for each word's advance once.

Breaking a short message tries every way of splitting it into lines, so the
same words are measured many times over; ``Lettering.advance`` remembers
them (a bounded table) and the widths come out bit for bit as before.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QApplication

from moyena.app import create_qt_app
from moyena.ui import bubble_text
from moyena.ui.bubble_text import Lettering, message_font


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


def _width_asked_each_time(lettering: Lettering, line: list[tuple[str, bool]]) -> float:
    total = 0.0
    for i, (word, lead) in enumerate(line):
        fm = lettering.fm(lead)
        total += fm.horizontalAdvance(word) + (fm.horizontalAdvance(" ") if i else 0.0)
    return total


def test_remembered_advances_measure_exactly_as_qt(qt: QApplication) -> None:
    lettering = Lettering(message_font(17.0, 480), message_font(17.0, 680), 20.0)
    text, lead = "Psst… you\u2019ve been at it for 50 minutes. Fancy a break?", "Psst…"
    tokens = lettering.tokens(text, lead)
    for i in range(len(tokens)):
        for j in range(i + 1, len(tokens) + 1):
            line = tokens[i:j]
            # Bit for bit: the same numbers, added in the same order.
            assert lettering.width(line) == _width_asked_each_time(lettering, line)
    assert lettering.advance("Fancy", False) == QFontMetricsF(lettering.body).horizontalAdvance(
        "Fancy"
    )
    assert lettering.advance("Psst…", True) == QFontMetricsF(lettering.lead_font).horizontalAdvance(
        "Psst…"
    )


def test_remembered_advances_are_bounded(qt: QApplication, monkeypatch: Any) -> None:
    monkeypatch.setattr(bubble_text, "ADVANCES_KEPT", 8)
    lettering = Lettering(message_font(17.0, 480), message_font(17.0, 680), 20.0)
    for i in range(50):
        lettering.advance(f"word{i}", False)
        assert len(lettering._advances) <= 8
    assert lettering.advance("word49", False) > 0.0
