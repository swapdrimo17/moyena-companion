"""Cheap checks for directions B (not part of the app's suite).

Run: QT_QPA_PLATFORM=offscreen uv run pytest -q experiments/art/directions
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QFont

from . import _harness_b as hb
from .animated_fantasy.fantasy import AnimatedFantasy
from .liquid_jelly.jelly import LiquidJelly

DESIGNS = (LiquidJelly(), AnimatedFantasy())


@pytest.fixture(scope="module", autouse=True)
def _app() -> None:
    hb.app()


def test_sentence_breaks_win_over_balanced_breaks() -> None:
    f = hb.font("nunito", 16, 600)
    ink = QColor(0, 0, 0)
    lines = hb.balanced_wrap("Hehe, okay. I'll be right here.", "", f, f, 150, ink, ink)
    assert ["".join(r.text for r in line.runs).strip() for line in lines] == [
        "Hehe, okay.",
        "I'll be right here.",
    ]


def test_an_ellipsis_does_not_end_a_line() -> None:
    f = hb.font("nunito", 16, 600)
    ink = QColor(0, 0, 0)
    lines = hb.balanced_wrap("Psst… 25 minutes already. Still at it?", "", f, f, 230, ink, ink)
    assert "".join(r.text for r in lines[0].runs).startswith("Psst… 25")


@pytest.mark.parametrize("design", DESIGNS, ids=lambda d: d.name)
def test_every_kind_lays_out_inside_its_window(design: hb.Design) -> None:
    for case in hb.CASES:
        for dark in (False, True):
            art = design.build(case, dark)
            img = art.render_backdrop(1.0)
            assert img.width() == round(art.size.width())
            for run in art.runs:
                assert run.rect.left() >= 0 and run.rect.right() <= art.size.width()
                assert run.rect.top() >= 0 and run.rect.bottom() <= art.size.height()


@pytest.mark.parametrize("design", DESIGNS, ids=lambda d: d.name)
def test_text_contrast_meets_wcag_aa_on_every_desktop(design: hb.Design) -> None:
    worst = min(hb.measure_contrast(design, 1.0), key=lambda r: r.minimum)
    assert worst.minimum >= 4.5, worst


def test_fonts_in_use_ship_their_licence() -> None:
    fams = hb.load_fonts()
    assert {"nunito", "fredoka", "grandstander"} <= set(fams)
    assert QFont(fams["fredoka"]).family() == fams["fredoka"]
