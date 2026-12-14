"""The speech bubble's entrance does little in the moment it appears.

Offscreen Qt. The first bubble's one-off set-up is done ahead of time, once,
in small steps after start-up (``SpeechBubble.prewarm_soon``) and never
again; the settled mask is worked out at the end of the entrance (the window
is whole while the page moves); the entrance's first frame (nothing visible
yet) paints no page, which is painted on its own turn of the event loop.
None of it changes a pixel: the frames, masks and hit areas are those of a
bubble without any of it.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QRegion
from PySide6.QtWidgets import QApplication

from moyena.app import MoyenaApp, create_qt_app
from moyena.character.movement import Rect
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.ui import bubble_motion as bm
from moyena.ui import speech_bubble as sb
from moyena.ui.speech_bubble import WARM_STEPS, BubbleTone, SpeechBubble

AREA = Rect(0, 24, 1280, 720)
ANCHOR = Rect(400, 500, 80, 70)
LINE = "Psst… 25 minutes already. Still at it?"
CHECK_IN = [
    (r, REPLY_LABELS[r]) for r in (Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB)
]


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


def wait_until(qt: QApplication, done: Any, seconds: float = 3.0) -> None:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.002)
    assert done()


def frame(bubble: SpeechBubble, dpr: float = 2.0) -> QImage:
    """One frame as ``paintEvent`` paints it, into an image."""
    img = QImage(
        round(bubble.width() * dpr),
        round(bubble.height() * dpr),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        bubble.paint_into(p, dpr)
    finally:
        p.end()
    return img


def warm_up(qt: QApplication, bubble: SpeechBubble) -> None:
    bubble.prewarm_soon(0)
    wait_until(qt, lambda: not bubble.warming)


# -- the entrance's own work -----------------------------------------------------------------


def test_the_settled_mask_is_worked_out_when_the_entrance_ends(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    assert bubble.animating
    # While the page grows out of the tail the window is whole, and the
    # settled mask has not been worked out yet ...
    assert bubble.mask() == QRegion(bubble.rect())
    assert bubble.mask_builds == 0
    # ... not even as it follows the character.
    for i in range(1, 6):
        bubble.follow(Rect(ANCHOR.x + 3 * i, ANCHOR.y, ANCHOR.width, ANCHOR.height), [AREA])
    assert bubble.mask_builds == 0
    wait_until(qt, lambda: not bubble.animating)
    # Settled: once, and exactly the window's mask.
    assert bubble.mask_builds == 1
    assert bubble.mask() == bubble.window_mask()
    bubble.close()


def test_hidden_during_the_entrance_it_keeps_a_true_mask(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.hide()  # mid-entrance
    assert bubble.mask() == bubble.window_mask()
    # Shown again without motion, in the same place: the settled mask.
    bubble.animate = False
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.mask() == bubble.window_mask()
    bubble.close()


def test_without_motion_the_mask_is_set_at_once(qt: QApplication) -> None:
    for animate, reduced in ((False, False), (True, True)):
        bubble = SpeechBubble(animate=animate, reduce_motion=reduced)
        bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
        assert bubble.mask_builds == 1
        assert bubble.mask() == bubble.window_mask()
        bubble.close()


def test_the_page_is_painted_on_its_own_turn_before_it_shows(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.look.opacity == 0.0  # the entrance's first frame: nothing visible
    blank = frame(bubble)
    assert bubble.backdrop_renders == 0 and bubble.tail_renders == 0
    assert all(
        blank.pixel(x, y) == 0
        for y in range(0, blank.height(), 4)
        for x in range(0, blank.width(), 4)
    )
    # The next turn of the event loop paints the page (without its tail).
    timer = bubble._prep_timer
    assert isinstance(timer, QTimer) and timer.isActive()
    wait_until(qt, lambda: bubble.backdrop_renders == 1)
    assert not timer.isActive()
    bubble.finish_motion()
    frame(bubble, bubble.devicePixelRatioF())  # at the window's own pixel ratio
    assert bubble.backdrop_renders == 1  # reused by every frame after
    bubble.close()


# -- the warm-up after start-up ---------------------------------------------------------------


def test_the_warm_up_runs_once_in_small_steps_and_shows_nothing(qt: QApplication) -> None:
    bubble = SpeechBubble()
    shown: list[bool] = []
    bubble.prewarm_soon(0)
    assert bubble.warming
    while bubble.warming:
        qt.processEvents()
        shown.append(bubble.isVisible())
    assert list(bubble.warmed) == list(WARM_STEPS)  # every step, once, in order
    assert not any(shown) and not bubble.isVisible()
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_WState_Created)  # its window, unshown
    # It keeps nothing of its own: no page, no backdrop, no sample.
    assert bubble._body_img is None and bubble._backdrop is None
    assert bubble._warm_content is None
    assert bubble.backdrop_renders == bubble.tail_renders == bubble.mask_builds == 0
    # Never again, however often it is asked.
    before = dict(bubble.warmed)
    bubble.prewarm_soon(0)
    for _ in range(20):
        qt.processEvents()
    assert not bubble.warming and bubble.warmed == before
    bubble.close()


def test_a_bubble_shown_first_ends_the_warm_up(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.prewarm_soon(0)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    for _ in range(20):
        qt.processEvents()
    assert not bubble.warming and bubble.warmed == {}
    bubble.close()


def test_closing_ends_the_warm_up(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.prewarm_soon(10_000)
    assert bubble.warming
    bubble.close()
    assert not bubble.warming


def test_the_warm_up_stops_at_its_budget(qt: QApplication, monkeypatch: Any) -> None:
    monkeypatch.setattr(sb, "WARM_BUDGET_MS", 0.0)
    bubble = SpeechBubble()
    warm_up(qt, bubble)
    assert list(bubble.warmed) == [WARM_STEPS[0]]  # the step that spends the budget is the last
    bubble.close()


def test_the_warm_up_changes_no_pixel_mask_or_hit_area(qt: QApplication) -> None:
    def build(warm: bool) -> SpeechBubble:
        bubble = SpeechBubble(animate=False)
        bubble.set_dark(False)
        if warm:
            warm_up(qt, bubble)
        return bubble

    cold, warm = build(False), build(True)
    cases = [
        (LINE, CHECK_IN, BubbleTone.CHECK_IN, "Psst…"),
        ("Hi again! Good to have company.", [], BubbleTone.GREETING, "Hi again!"),
        ("Okay, I\u2019ll leave you to it.", [], BubbleTone.ACK, ""),
    ]
    looks = [bm.SETTLED, bm.enter(60.0, bm.Motion.NORMAL), bm.enter(150.0, bm.Motion.NORMAL)]
    for text, replies, tone, lead in cases:
        for anchor in (ANCHOR, Rect(1100, 500, 80, 70)):
            for b in (cold, warm):
                b.present(text, replies, anchor=anchor, areas=[AREA], tone=tone, lead=lead)
            assert cold.geometry() == warm.geometry()
            assert cold.mask() == warm.mask()
            assert [cold.chip_rect(i) for i in range(len(cold.chips))] == [
                warm.chip_rect(i) for i in range(len(warm.chips))
            ]
            for look in looks:
                cold._look = warm._look = look
                for dpr in (1.0, 2.0):
                    assert frame(cold, dpr) == frame(warm, dpr)
            cold._look = warm._look = bm.SETTLED
    cold.close()
    warm.close()


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_the_app_warms_the_bubble_once_after_start_up(qt: QApplication, app: MoyenaApp) -> None:
    bubble = app.speech.bubble
    assert not bubble.warming
    app.start()
    assert bubble.warming  # scheduled, not done: start-up is not held up
    assert bubble._warm_timer.remainingTime() > 1000
    assert bubble.warmed == {}
    bubble._warm_timer.setInterval(0)
    bubble._warm_timer.start()
    wait_until(qt, lambda: not bubble.warming)
    assert list(bubble.warmed) == list(WARM_STEPS)
    assert not bubble.isVisible()
