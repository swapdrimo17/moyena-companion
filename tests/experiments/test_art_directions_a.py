"""Cheap checks for the art-direction experiments A (hand-drawn, storybook)
under ``experiments/art/directions``. They are explorations, not app code:
these only guard the properties the previews rely on (stable shapes, sane
wrapping, bubbles that fit beside the character)."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

DIRECTIONS = Path(__file__).resolve().parents[2] / "experiments" / "art" / "directions"


def _load(name: str, path: Path) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mods() -> dict[str, Any]:
    QApplication.instance() or QApplication([])
    sys.path.insert(0, str(DIRECTIONS))
    harness = _load("_harness_a", DIRECTIONS / "_harness_a.py")
    return {
        "h": harness,
        "hand_drawn": _load(
            "hand_drawn_bubble", DIRECTIONS / "hand_drawn" / "hand_drawn_bubble.py"
        ),
        "storybook": _load("storybook_bubble", DIRECTIONS / "storybook" / "storybook_bubble.py"),
    }


def test_wrap_breaks_at_the_sentence_and_leaves_no_widow(mods: dict[str, Any]) -> None:
    wrap = mods["h"].wrap

    def measure(s: str) -> float:
        return 8.0 * len(s)

    assert wrap("Hi again! Nice to see you.", measure, 180.0, 3) == [
        "Hi again!",
        "Nice to see you.",
    ]
    lines = wrap("It's been 25 minutes. Still working, or just browsing?", measure, 200.0, 3)
    assert all(len(line.split()) > 1 for line in lines)
    assert not any(line.endswith("25") for line in lines)


@pytest.mark.parametrize("direction", ["hand_drawn", "storybook"])
def test_same_message_same_drawing(mods: dict[str, Any], direction: str) -> None:
    """Seeded, not random: two bubbles for one message are pixel-identical."""
    case = mods["h"].CASES[1]
    a = mods[direction].factory(case, False, "right", None).backdrop(1.0)
    b = mods[direction].factory(case, False, "right", None).backdrop(1.0)
    assert a == b


def test_hand_drawn_outline_differs_per_message(mods: dict[str, Any]) -> None:
    h = mods["h"]
    other = h.Case(
        "check-in", "Knock knock. Still busy?", h.CASES[1].replies, h.CASES[1].expression
    )
    a = mods["hand_drawn"].factory(h.CASES[1], False, "right", None)
    b = mods["hand_drawn"].factory(other, False, "right", None)
    assert a.seed != b.seed


@pytest.mark.parametrize("direction", ["hand_drawn", "storybook"])
def test_bubbles_fit_beside_the_character(mods: dict[str, Any], direction: str) -> None:
    """Every kind fits left of the character in the 600 px preview panel."""
    h = mods["h"]
    room = h.CHAR_AT.x() + h.Character().body(h.CHAR_AT).left() - h.CHAR_AT.x() - h.GAP
    for case in (*h.CASES, h.STRESS):
        for dark in (False, True):
            art = mods[direction].factory(case, dark, "right", None)
            assert art.size.width() <= room, (case.kind, dark, art.size.width())
