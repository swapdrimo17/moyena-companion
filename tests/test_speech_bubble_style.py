"""Phase 5C.1 review: the speech bubble's "Mochi Cloud" look.

Offscreen Qt. Checks what can be checked without a Mac: each tone and theme
keeps its message readable (WCAG contrast), the shadow is drawn once and
cached, the entrance and exit stop by themselves and leave nothing running,
dismissal is reported at once (the fade is visual only), and the size stays
close to the old bubble's. Whether "SF Pro Rounded" (or the system's rounded
face) is found, and how crisp it is on Retina, is a Mac check.
"""

from __future__ import annotations

import os
import time
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QAbstractAnimation, QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from moyena.app import create_qt_app
from moyena.character.movement import Rect
from moyena.dialogue.feedback import Reply
from moyena.state.schema import Topic
from moyena.ui.speech import Showing, tone_for
from moyena.ui.speech_bubble import (
    ENTER_MS,
    EXIT_MS,
    BubbleTone,
    SpeechBubble,
    palette_for,
    system_is_dark,
)

AREA = Rect(0, 24, 1280, 720)
ANCHOR = Rect(400, 500, 80, 70)
CHECK_IN = [
    (Reply.STILL_WORKING, "Still working"),
    (Reply.JUST_BROWSING, "Just browsing"),
    (Reply.DONT_DISTURB, "Don't disturb"),
]
LINE = "Psst… 25 minutes already. Still at it?"


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


def click(widget: QWidget, at: QPointF) -> None:
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        held = Qt.MouseButton.LeftButton
        buttons = held if kind is QMouseEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
        event = QMouseEvent(
            kind,
            at,
            QPointF(widget.mapToGlobal(at.toPoint())),
            held,
            buttons,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)


def run_events(qt: QApplication, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.005)


def wait_until(qt: QApplication, done: Any, seconds: float = 2.0) -> None:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.005)
    assert done()


class PaintCounter(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.paints = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() is QEvent.Type.Paint:
            self.paints += 1
        return False


def nothing_running(bubble: SpeechBubble) -> bool:
    timers = [t for t in bubble.findChildren(QTimer) if t.isActive()]
    animations = [
        a
        for a in bubble.findChildren(QAbstractAnimation)
        if a.state() is not QAbstractAnimation.State.Stopped
    ]
    return not timers and not animations and not bubble.animating


# -- contrast -------------------------------------------------------------------------


def _luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def over(top: QColor, under: QColor) -> QColor:
    """``top`` composited on an opaque ``under`` (the desktop showing through)."""
    a = top.alphaF()
    return QColor(
        round(top.red() * a + under.red() * (1 - a)),
        round(top.green() * a + under.green() * (1 - a)),
        round(top.blue() * a + under.blue() * (1 - a)),
    )


DESKTOPS = (QColor(255, 255, 255), QColor(0, 0, 0), QColor(255, 0, 140), QColor(0, 200, 255))


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("tone", list(BubbleTone), ids=lambda t: t.value)
def test_message_text_meets_wcag_aa_on_every_tone_and_theme(tone: BubbleTone, dark: bool) -> None:
    pal = palette_for(tone, dark)
    # The body is near-opaque: whatever desktop shows through, at the top
    # and the bottom of its gradient, the message keeps AA contrast (4.5:1).
    for desktop in DESKTOPS:
        for body in (pal.body_top, pal.body_bottom):
            assert body.alpha() >= 245
            ratio = contrast(pal.ink, over(body, desktop))
            assert ratio >= 4.5, (tone, dark, desktop.name(), round(ratio, 2))


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("tone", list(BubbleTone), ids=lambda t: t.value)
def test_reply_labels_meet_wcag_aa_normal_and_hovered(tone: BubbleTone, dark: bool) -> None:
    pal = palette_for(tone, dark)
    pairs = {
        "chip": (pal.chip_ink, pal.chip_fill),
        "chip hover": (pal.chip_ink, pal.chip_hover),
        "primary": (pal.primary_ink, pal.primary_fill),
        "primary hover": (pal.primary_ink, pal.primary_hover),
    }
    for name, (ink, fill) in pairs.items():
        assert contrast(ink, fill) >= 4.5, (tone, dark, name, round(contrast(ink, fill), 2))
    # The hover is a visible change, not a tint nobody sees.
    assert contrast(pal.chip_fill, pal.chip_hover) > 1.08
    assert contrast(pal.primary_fill, pal.primary_hover) > 1.15


def test_tones_differ_in_accent_and_mark_but_not_in_layout(qt: QApplication) -> None:
    borders = {palette_for(t, False).border.name() for t in BubbleTone}
    marks = {palette_for(t, False).mark.name() for t in BubbleTone}
    assert len(borders) == len(marks) == len(BubbleTone)
    bubble = SpeechBubble(animate=False)
    sizes = set()
    for tone in BubbleTone:
        bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=tone)
        sizes.add((bubble.width(), bubble.height(), bubble.chip_center(Reply.SKIP)))
    assert len(sizes) == 1  # same words, same layout, whatever the tone
    bubble.close()


def test_dark_follows_the_system_unless_forced(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    assert bubble.dark is system_is_dark()
    bubble.set_dark(True)
    assert bubble.dark and bubble.palette_now() == palette_for(bubble.tone, True)
    bubble.set_dark(False)
    assert not bubble.dark
    bubble.set_dark(None)
    assert bubble.dark is system_is_dark()
    bubble.close()


# -- the cached backdrop -----------------------------------------------------------------


def test_the_shadow_is_drawn_once_and_reused(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    bubble.grab()
    assert bubble.backdrop_renders == 1
    for _ in range(3):
        bubble.grab()  # repaints: the cached pixmap, then text and chips
    bubble._hover = 1  # a hover repaint
    bubble.grab()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    bubble.grab()  # the same bubble again
    assert bubble.backdrop_renders == 1
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.BREAK)
    bubble.grab()
    assert bubble.backdrop_renders == 2  # another tone
    bubble.set_dark(True)
    bubble.grab()
    assert bubble.backdrop_renders == 3  # another theme
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA], tone=BubbleTone.BREAK)
    bubble.grab()
    assert bubble.backdrop_renders == 4  # another size
    bubble.close()


# -- motion ----------------------------------------------------------------------------------


def test_the_entrance_stops_by_itself_and_nothing_repaints_once_settled(
    qt: QApplication,
) -> None:
    bubble = SpeechBubble()
    counter = PaintCounter()
    bubble.installEventFilter(counter)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    assert bubble.shown and bubble.animating
    assert bubble._anim.duration() <= ENTER_MS
    wait_until(qt, lambda: not bubble.animating)
    assert counter.paints >= 2  # the entrance repainted (the counter works)
    assert nothing_running(bubble)
    run_events(qt, 0.05)
    settled = counter.paints
    run_events(qt, 0.4)  # static: no frame timer, no repaint
    assert counter.paints == settled
    assert nothing_running(bubble)
    assert bubble.backdrop_renders == 1  # the whole entrance reused one backdrop
    # Content changes (an offer becoming its acknowledgement) do not replay it.
    bubble.present("Okay!", anchor=ANCHOR, areas=[AREA], timeout=5, tone=BubbleTone.ACK)
    assert not bubble.animating
    bubble.dismiss()
    bubble.close()


def test_a_dismissal_is_immediate_and_only_the_picture_fades(qt: QApplication) -> None:
    bubble = SpeechBubble()
    got: list[Any] = []
    bubble.replied.connect(got.append)
    bubble.closed.connect(lambda: got.append("closed"))
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    at = bubble.chip_center(Reply.STILL_WORKING)
    assert at is not None
    bubble.dismiss()
    assert not bubble.shown  # gone, as far as the app is concerned
    assert bubble.isVisible() and bubble.animating  # the fade
    assert bubble._anim.duration() <= EXIT_MS
    click(bubble, at)  # a click during the fade is nobody's answer
    click(bubble, QPointF(14, 14))
    before = bubble.pos()
    bubble.follow(Rect(100, 500, 80, 70), [AREA])  # and it does not chase the character
    assert bubble.pos() == before
    wait_until(qt, lambda: not bubble.isVisible())
    assert got == []
    assert nothing_running(bubble)
    bubble.close()


def test_the_timeout_is_reported_when_it_fires_not_after_the_fade(qt: QApplication) -> None:
    bubble = SpeechBubble()
    seen: list[tuple[bool, bool]] = []
    bubble.timed_out.connect(lambda: seen.append((bubble.shown, bubble.isVisible())))
    bubble.present("Hello again!", anchor=ANCHOR, areas=[AREA], timeout=0.01)
    wait_until(qt, lambda: bool(seen))
    assert seen == [(False, True)]  # reported at once, while the picture fades
    wait_until(qt, lambda: not bubble.isVisible())
    assert nothing_running(bubble)
    bubble.close()


def test_a_new_line_during_the_fade_brings_the_bubble_back(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    bubble.dismiss()
    assert not bubble.shown
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA], tone=BubbleTone.GREETING)
    assert bubble.shown
    wait_until(qt, lambda: not bubble.animating)
    assert bubble.isVisible() and bubble.shown and nothing_running(bubble)
    bubble.close()


def test_closing_mid_animation_leaves_nothing_running(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.animating
    bubble.close()
    assert nothing_running(bubble)


def test_without_animation_it_hides_at_once(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert not bubble.animating
    bubble.dismiss()
    assert not bubble.isVisible() and nothing_running(bubble)
    bubble.close()


# -- shape and size ------------------------------------------------------------------------


def test_the_tail_points_at_the_character_on_either_side(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for anchor in (ANCHOR, Rect(10, 30, 80, 70), Rect(1190, 640, 80, 70)):
        bubble.present(LINE, CHECK_IN, anchor=anchor, areas=[AREA])
        p = bubble.placement
        assert p is not None
        tip = bubble.tail_tip()
        assert abs(tip.x() - p.tail_x) <= 1  # over the spot placement chose
        if p.side.value == "above":
            assert bubble.height() - 1 <= tip.y() <= bubble.height()
        else:
            assert 0 <= tip.y() <= 1
        outline = bubble.outline()
        body = bubble._body_rect()
        for chip in bubble.chips:
            assert outline.contains(chip.rect.translated(body.topLeft()))
        text = bubble._text_rect.translated(body.topLeft())
        assert outline.contains(text)
        assert QRectF(bubble.rect()).contains(outline.boundingRect())
    bubble.close()


def test_two_lines_break_where_the_sentence_ends(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.text == LINE  # the text itself is untouched
    assert bubble.display_text == "Psst… 25 minutes already.\nStill at it?"
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA])
    assert bubble.display_text == "Hi!"
    long = "word " * 60
    bubble.present(long, anchor=ANCHOR, areas=[AREA])
    assert "\n" not in bubble.display_text  # more than two lines: Qt wraps it
    bubble.close()


def test_it_stays_about_as_small_as_before(qt: QApplication) -> None:
    # Before the redesign: 224 x 122 for this check-in, 177 x 46 for a greeting.
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.width() <= 250 and bubble.height() <= 136
    bubble.present("Hi again! Nice to see you.", anchor=ANCHOR, areas=[AREA])
    assert bubble.width() <= 215 and bubble.height() <= 60
    bubble.close()


# -- the controller picks the tone -----------------------------------------------------------


def test_each_kind_of_line_has_its_tone() -> None:
    assert tone_for(Showing.GREETING, Topic.GREET_RETURN) is BubbleTone.GREETING
    assert tone_for(Showing.GREETING, None) is BubbleTone.GREETING
    assert tone_for(Showing.ACK, Topic.BREAK_SESSION) is BubbleTone.ACK
    for topic in (Topic.CHECK_IN_ACTIVE, Topic.CHECK_IN_RESUMED, None):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.CHECK_IN
    for topic in (Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.BREAK
