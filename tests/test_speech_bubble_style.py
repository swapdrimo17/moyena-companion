"""Phase 5C.1 review: the speech bubble's "Mochi Cloud" look (v2).

Offscreen Qt. Checks what can be checked without a Mac: each tone and theme
keeps its message readable (WCAG contrast), the bundled Nunito ships and
loads, the cloud is really puffy and holds its text and pills, every reply
has its icon and all pills sit on one row, the glow is drawn once and
cached, the entrance and exit stop by themselves and leave nothing running,
dismissal is reported at once (the fade is visual only), and the size stays
within the agreed range. How crisp it is on Retina is a Mac check.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontInfo,
    QFontMetricsF,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QRegion,
)
from PySide6.QtWidgets import QApplication, QWidget

from moyena.app import create_qt_app
from moyena.character.movement import Point, Rect
from moyena.dialogue.catalogue import (
    ACKNOWLEDGEMENTS,
    CATALOGUE,
    REPLY_LABELS,
    Durations,
    render,
)
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import END_INSET, GAP, SIDE_BAND, Placement, Side, window_size
from moyena.state.schema import Topic
from moyena.ui import bubble_art, overlay
from moyena.ui.speech import Showing, tone_for
from moyena.ui.speech_bubble import (
    CHIP_HEIGHT,
    DECORATIONS,
    ENTER_MS,
    EXIT_MS,
    FONT_FILE,
    MASK_ALPHA,
    PILL_SHINE,
    TAIL_OUT,
    TAIL_REACH,
    BubbleTone,
    SpeechBubble,
    bundled_family,
    font_data,
    palette_for,
    system_is_dark,
)

AREA = Rect(0, 24, 1280, 720)
ANCHOR = Rect(400, 500, 80, 70)
CHECK_IN = [
    (r, REPLY_LABELS[r]) for r in (Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB)
]
BREAK = [(r, REPLY_LABELS[r]) for r in (Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP)]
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
    # The pills are a touch lighter at the top: the label keeps AA there too.
    first, others = PILL_SHINE
    pairs["primary top"] = (pal.primary_ink, pal.primary_fill.lighter(first))
    pairs["primary hover top"] = (pal.primary_ink, pal.primary_hover.lighter(first))
    pairs["chip top"] = (pal.chip_ink, pal.chip_fill.lighter(others))
    pairs["chip hover top"] = (pal.chip_ink, pal.chip_hover.lighter(others))
    for name, (ink, fill) in pairs.items():
        assert contrast(ink, fill) >= 4.5, (tone, dark, name, round(contrast(ink, fill), 2))
    # The hover is a visible change, not a tint nobody sees.
    assert contrast(pal.chip_fill, pal.chip_hover) > 1.08
    assert contrast(pal.primary_fill, pal.primary_hover) > 1.15


def test_tones_differ_in_illustration_and_pill_tint_but_not_in_layout(
    qt: QApplication,
) -> None:
    assert len(set(DECORATIONS.values())) == len(BubbleTone)
    for dark in (False, True):
        check, rest = palette_for(BubbleTone.CHECK_IN, dark), palette_for(BubbleTone.BREAK, dark)
        assert check.chip_fill != rest.chip_fill
        assert check.primary_fill == rest.primary_fill  # the first reply always sage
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


def test_a_tail_sliding_along_the_edge_redraws_only_the_tail(qt: QApplication) -> None:
    # Held at the top of the screen while the character moves up and down,
    # the bubble stays put and only its tail slides: the cloud's slow
    # backdrop (glow, shading) is not redrawn for that, only the tail's patch.
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    bubble.present(LINE, CHECK_IN, anchor=Rect(200, 30, 80, 70), areas=[AREA])
    bubble.grab()
    assert (bubble.backdrop_renders, bubble.tail_renders) == (1, 1)
    first = bubble.placement
    assert first is not None
    tails = {first.tail}
    for y in range(32, 80, 4):
        bubble.follow(Rect(200, y, 80, 70), [AREA])
        bubble.grab()
        p = bubble.placement
        assert p is not None and p.side is first.side and p.position == first.position
        tails.add(p.tail)
    assert len(tails) >= 5  # the tail did slide
    assert bubble.backdrop_renders == 1
    assert bubble.tail_renders == len(tails)
    # The patch is all that changes: the backdrop with the tail added looks
    # like one drawn in one go from the outline of cloud and tail, but for
    # the faintest rounding (the cloud alone is drawn from its curves).
    patch = bubble.tail_patch()
    assert patch.width() < bubble.width() / 2
    added = bubble._backdrop_for(1.0).toImage()
    whole = bubble._blank(1.0)
    painter = QPainter(whole)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    bubble._paint_backdrop(painter, bubble.outline(), QRectF(bubble.rect()))
    painter.end()
    one_go = whole.toImage()

    def premultiplied(c: QColor) -> tuple[float, ...]:
        a = c.alphaF()
        return (c.red() * a, c.green() * a, c.blue() * a, c.alpha())

    diffs = [
        max(
            abs(u - v)
            for u, v in zip(
                premultiplied(added.pixelColor(x, y)),
                premultiplied(one_go.pixelColor(x, y)),
                strict=True,
            )
        )
        for y in range(added.height())
        for x in range(added.width())
    ]
    assert max(diffs) <= 32
    assert sum(diffs) / len(diffs) < 0.5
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
    click(bubble, bubble.text_center())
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


def test_a_window_mode_change_does_not_bring_a_fading_bubble_back(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "IS_MACOS", True)  # the flags differ only on macOS
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    bubble.dismiss()
    assert bubble.isVisible() and not bubble.shown  # fading out
    bubble.set_window_mode("floating")
    qt.processEvents()
    assert not bubble.isVisible() and not bubble.shown
    assert nothing_running(bubble)
    # A bubble that is showing is shown again with the new flags.
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    bubble.set_window_mode("always_visible")
    qt.processEvents()
    assert bubble.isVisible() and bubble.shown
    bubble.close()


def test_without_animation_it_hides_at_once(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert not bubble.animating
    bubble.dismiss()
    assert not bubble.isVisible() and nothing_running(bubble)
    bubble.close()


# -- shape and size ------------------------------------------------------------------------


def _top_edge(path: QPainterPath, width: float, height: float) -> list[float]:
    """The cloud's top edge: for each x, the first y inside it (0.25 px steps)."""
    edge = []
    for x in range(2, int(width) - 2):
        y = 0.0
        while y < height and not path.contains(QPointF(x, y)):
            y += 0.25
        edge.append(y)
    return edge


def _bumps(edge: list[float], depth: float) -> int:
    """Bumps along an edge: dips at least ``depth`` deep between two peaks."""
    count, low, high = 0, edge[0], edge[0]
    going_down = True  # towards a dip (y growing)
    for y in edge:
        if going_down:
            low = max(low, y)
            if y < low - depth:  # rose again after a deep enough dip
                count += 1
                going_down, high = False, y
        else:
            high = min(high, y)
            if y > high + depth:
                going_down, low = True, y
    return count


def test_the_cloud_is_puffy_and_its_bumps_follow_the_width(qt: QApplication) -> None:
    narrow = bubble_art.cloud_body(220, 90)
    wide = bubble_art.cloud_body(400, 120)
    narrow_bumps = _bumps(_top_edge(narrow, 220, 90), 3.0)
    wide_bumps = _bumps(_top_edge(wide, 400, 120), 3.0)
    # Clearly visible scallops (dips of 3 px and more at 1x) along the top,
    # more of them on a wider bubble; not a rounded rectangle.
    assert narrow_bumps >= 2
    assert wide_bumps > narrow_bumps
    # The bumps touch the box and stay inside it; the middle is solid.
    box = wide.boundingRect()
    assert box.left() >= -0.5 and box.top() >= -0.5
    assert box.right() <= 400.5 and box.bottom() <= 120.5
    assert box.width() > 396 and box.height() > 116
    assert wide.contains(QRectF(60, 30, 280, 60))
    # The same size always gives the same outline.
    assert bubble_art.cloud_body(400, 120) == wide


def _inside(outline: QPainterPath, rect: QRectF, radius: float) -> bool:
    pill = QPainterPath()
    pill.addRoundedRect(rect, radius, radius)
    return outline.contains(pill)


def test_the_tail_points_sideways_at_the_character(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    narrow = Rect(0, 24, 470, 720)  # no room beside: above or below
    cases = (
        (Rect(900, 500, 80, 70), [AREA], Side.LEFT),  # right half: bubble on its left
        (Rect(200, 500, 80, 70), [AREA], Side.RIGHT),  # left half: bubble on its right
        (Rect(10, 30, 80, 70), [AREA], Side.RIGHT),  # top-left corner
        (Rect(1190, 640, 80, 70), [AREA], Side.LEFT),  # bottom-right corner
        (Rect(200, 500, 80, 70), [narrow], Side.ABOVE),
        (Rect(200, 40, 80, 70), [narrow], Side.BELOW),
    )
    for anchor, areas, side in cases:
        for replies in (CHECK_IN, []):
            bubble.present(LINE, replies, anchor=anchor, areas=areas)
            p = bubble.placement
            assert p is not None and p.side is side, (anchor, p)
            assert (bubble.width(), bubble.height()) == (p.size.width, p.size.height)
            tip = bubble.tail_tip()
            # TAIL_REACH in from the window's edge facing the character,
            # where placement chose.
            assert abs(tip.x() - p.tail_x) <= 1 and abs(tip.y() - p.tail_y) <= 1
            outline = bubble.outline()
            glob = bubble.pos() + tip.toPoint()
            if side.beside:
                assert anchor.y <= glob.y() <= anchor.bottom  # level with the body
                gap = anchor.x - glob.x() if side is Side.LEFT else glob.x() - anchor.right
                assert abs(gap - (GAP + TAIL_REACH)) <= 1
            else:
                assert anchor.x <= glob.x() <= anchor.right
            # The tail is part of the outline, right up to its tip.
            inward = QPointF(
                {Side.LEFT: -2.5, Side.RIGHT: 2.5}.get(side, 0.0),
                {Side.ABOVE: -2.5, Side.BELOW: 2.5}.get(side, 0.0),
            )
            assert outline.contains(tip + inward)
            body = bubble._body_rect()
            for chip in bubble.chips:
                r = chip.rect.translated(body.topLeft())
                assert _inside(outline, r, CHIP_HEIGHT / 2), chip.label
            text = bubble._text_rect.translated(body.topLeft())
            assert outline.contains(text)
            assert QRectF(bubble.rect()).contains(outline.boundingRect())
    bubble.close()


def alpha_outside_mask(bubble: SpeechBubble, scale: float) -> int:
    """The most opaque pixel the bubble paints outside its window's mask,
    rendered at ``scale`` (the device pixel ratio) without the mask."""
    w, h = bubble.width(), bubble.height()
    img = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(scale)
    img.fill(Qt.GlobalColor.transparent)
    flags = QWidget.RenderFlag.DrawChildren | QWidget.RenderFlag.IgnoreMask
    bubble.render(img, QPoint(), QRegion(), flags)
    p = QPainter(img)
    try:
        p.setClipRegion(bubble.mask())
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(QRectF(0, 0, w, h), Qt.GlobalColor.black)
    finally:
        p.end()
    alpha = img.convertToFormat(QImage.Format.Format_Alpha8)
    bits, pitch = bytes(alpha.constBits()), alpha.bytesPerLine()
    return max(max(bits[y * pitch : y * pitch + alpha.width()]) for y in range(alpha.height()))


def test_the_window_mask_cuts_off_no_visible_glow(qt: QApplication) -> None:
    # The mask is the outline grown by as far as the glow and the drop
    # shadow show: outside it they are fainter than MASK_ALPHA (8 of 255),
    # light and dark, at 1x and 2x, on every side, settled and on every
    # frame of the entrance and exit (which shrink towards the tail's root,
    # inside the mask).
    bubble = SpeechBubble(animate=False)
    narrow = Rect(0, 24, 470, 720)
    cases = (
        (Rect(900, 500, 80, 70), AREA),
        (Rect(200, 500, 80, 70), AREA),
        (Rect(200, 500, 80, 70), narrow),
        (Rect(200, 40, 80, 70), narrow),
    )
    for dark in (False, True):
        bubble.set_dark(dark)
        for anchor, area in cases:
            for replies, tone in ((CHECK_IN, BubbleTone.CHECK_IN), ([], BubbleTone.ACK)):
                bubble.present(LINE, replies, anchor=anchor, areas=[area], tone=tone)
                side = bubble.placement.side if bubble.placement else None
                for scale in (1.0, 2.0):
                    for progress in (1.0, 0.2, 0.5, 0.8):
                        bubble._progress = progress
                        worst = alpha_outside_mask(bubble, scale)
                        assert worst <= MASK_ALPHA, (dark, side, tone, scale, progress, worst)
                bubble._progress = 1.0
    bubble.close()


def test_the_glow_fades_out_past_the_tail_tip_not_at_the_window_edge(qt: QApplication) -> None:
    # The window stops GAP short of the character's body, TAIL_REACH past
    # the tail's tip: the glow around the tip fades out before the window's
    # edge there, so it is neither cut off in a straight line nor over the
    # character (whose clicks the window must not take).
    bubble = SpeechBubble(animate=False)
    narrow = Rect(0, 24, 470, 720)
    cases = (
        (Rect(900, 500, 80, 70), AREA),
        (Rect(200, 500, 80, 70), AREA),
        (Rect(200, 500, 80, 70), narrow),
        (Rect(200, 40, 80, 70), narrow),
    )
    for dark in (False, True):
        bubble.set_dark(dark)
        for anchor, area in cases:
            bubble.present(LINE, CHECK_IN, anchor=anchor, areas=[area])
            p = bubble.placement
            assert p is not None
            window = QRect(bubble.x(), bubble.y(), bubble.width(), bubble.height())
            body = QRect(anchor.x, anchor.y, anchor.width, anchor.height)
            assert not window.intersects(body), (anchor, window)
            img = bubble.grab().toImage()
            w, h = img.width(), img.height()
            edge = {
                Side.RIGHT: [(0, y) for y in range(h)],
                Side.LEFT: [(w - 1, y) for y in range(h)],
                Side.ABOVE: [(x, h - 1) for x in range(w)],
                Side.BELOW: [(x, 0) for x in range(w)],
            }[p.side]
            # At most the faintest trace of the glow and the drop shadow
            # reaches the window's edge (cut off there, it was over 100).
            assert max(img.pixelColor(x, y).alpha() for x, y in edge) <= 10, p.side
            # The glow is there just past the tip.
            tip = bubble.tail_tip()
            out = {
                Side.RIGHT: QPointF(-3, 0),
                Side.LEFT: QPointF(3, 0),
                Side.ABOVE: QPointF(0, 3),
                Side.BELOW: QPointF(0, -3),
            }[p.side]
            at = (tip + out).toPoint()
            assert img.pixelColor(at.x(), at.y()).alpha() > 0, p.side
    bubble.close()


def test_the_tail_base_is_always_inside_the_cloud(qt: QApplication) -> None:
    # Wherever placement may put the tail, on a small round cloud and a wide
    # one, both corners of its base are inside the cloud: no notch between
    # two lobes where the tail meets the body.
    bubble = SpeechBubble(animate=False)
    for text, replies in (("Hi!", []), ("Hi again! Nice to see you.", []), (LINE, CHECK_IN)):
        bubble.present(text, replies, anchor=ANCHOR, areas=[AREA])
        body_size = bubble.body_size()
        for side in Side:
            size = window_size(body_size, side, TAIL_OUT)
            if side.beside:
                lo, hi = (round(size.height * f) for f in SIDE_BAND)
            else:
                lo = min(END_INSET, size.width // 2)
                hi = max(lo, size.width - END_INSET)
            for tail in range(lo, hi + 1, 2):
                bubble.placement = Placement(Point(0, 0), side, size, tail, TAIL_REACH)
                bubble._set_geometry(QRect(0, 0, size.width, size.height))
                body = bubble._body_rect()
                cloud = bubble_art.cloud_body(body.width(), body.height())
                cloud.translate(body.topLeft())
                tip, direction, depth = bubble._tail_geometry(cloud)
                assert tip == bubble.tail_tip()
                for corner in bubble_art.tail_base(tip, direction, depth):
                    assert cloud.contains(corner), (text, side, tail, corner)
    bubble.close()


def test_every_catalogue_line_fits_its_cloud_in_at_most_two_lines(qt: QApplication) -> None:
    # Two lines beside the pills; without pills (greetings, acknowledgements)
    # up to three short ones, for a compact round cloud.
    bubble = SpeechBubble(animate=False)
    lines = [(x, x.replies) for topic in CATALOGUE.values() for x in topic]
    lines += [(x, ()) for answer in ACKNOWLEDGEMENTS.values() for x in answer]
    longest = Durations(check_in=117, session=173, snooze=59, quiet=479)
    for durations in (Durations(), longest):
        for line, replies in lines:
            text = render(line, durations)
            bubble.present(
                text, [(r, REPLY_LABELS[r]) for r in replies], anchor=ANCHOR, areas=[AREA]
            )
            outline = bubble.outline()
            body = bubble._body_rect()
            assert outline.contains(bubble._text_rect.translated(body.topLeft())), text
            for chip in bubble.chips:
                r = chip.rect.translated(body.topLeft())
                assert _inside(outline, r, CHIP_HEIGHT / 2), (text, chip.label)
            assert len(bubble.lines) <= (2 if replies else 3), text
            assert bubble.display_text.replace("\n", " ") == bubble.text
            # The illustration's middle is well inside the cloud too.
            assert outline.contains(bubble._deco + body.topLeft()), text
            # Never wider than a long line beside three pills needs (the
            # window, less the transparent room past the tail's tip).
            assert bubble.width() - TAIL_REACH <= 420, text
    bubble.close()


def test_all_options_sit_on_one_row_each_with_its_icon(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for replies in (CHECK_IN, BREAK):
        bubble.present(LINE, replies, anchor=ANCHOR, areas=[AREA])
        rows = {round(c.rect.top()) for c in bubble.chips}
        assert len(rows) == 1
        assert [c.primary for c in bubble.chips] == [True, False, False]
        lefts = [c.rect.left() for c in bubble.chips]
        assert lefts == sorted(lefts)
        for a, b in zip(bubble.chips, bubble.chips[1:], strict=False):
            assert a.rect.right() < b.rect.left()  # no overlap
        for chip in bubble.chips:
            assert " ".join(chip.lines) == chip.label
            assert 1 <= len(chip.lines) <= 2
            assert chip.rect.height() == CHIP_HEIGHT
    for reply in Reply:
        assert bubble_art.has_icon(reply), reply
    assert REPLY_LABELS[Reply.DONT_DISTURB] == "Quiet time"
    bubble.close()


def test_long_labels_go_on_two_short_lines_inside_their_pills(qt: QApplication) -> None:
    # As in the reference art: "Just / browsing", "Quiet / time", "Take a /
    # break", "Remind / me later" keep the row narrow; a lopsided split
    # ("Still / working") and a single word ("Skip") stay on one line.
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert [c.lines for c in bubble.chips] == [
        ("Still working",),
        ("Just", "browsing"),
        ("Quiet", "time"),
    ]
    bubble.present(LINE, BREAK, anchor=ANCHOR, areas=[AREA])
    assert [c.lines for c in bubble.chips] == [
        ("Take a", "break"),
        ("Remind", "me later"),
        ("Skip",),
    ]
    # A two-line pill is as tall as the others and takes clicks anywhere on it.
    hits: list[Reply] = []
    bubble.replied.connect(hits.append)
    origin = bubble._body_rect().topLeft()
    for chip in bubble.chips:
        r = chip.rect.translated(origin)
        for at in (
            r.center(),
            QPointF(r.left() + 6, r.top() + 4),
            QPointF(r.right() - 6, r.bottom() - 4),
        ):
            click(bubble, at)
    assert hits == [c.reply for c in bubble.chips for _ in range(3)]
    bubble.close()


def test_the_illustration_keeps_clear_of_the_text(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for text, replies in (
        (LINE, CHECK_IN),
        ("Hehe, okay. I'll be right here.", []),
        ("Hi!", []),
        ("It's been a while. Still working, or just browsing?", CHECK_IN),
        ("No worries. I'll stay quiet.", []),
    ):
        bubble.present(text, replies, anchor=ANCHOR, areas=[AREA])
        deco = bubble._deco
        half = bubble_art.DECORATION / 2
        box = QRectF(deco.x() - half, deco.y() - half, 2 * half, 2 * half)
        for line in bubble.line_rects():
            assert not box.intersects(line), text
        for chip in bubble.chips:
            assert not box.intersects(chip.rect)
        if not replies:  # below right, beside the last line
            last = bubble.line_rects()[-1]
            assert box.left() >= last.right() and box.top() >= last.top() - 0.5
    bubble.close()


def test_two_lines_break_where_the_sentence_ends(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present("A little breather? It's been an hour.", BREAK, anchor=ANCHOR, areas=[AREA])
    assert bubble.display_text == "A little breather?\nIt's been an hour."
    # ... unless that leaves one line much shorter: then as evenly as it goes.
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.text == LINE  # the text itself is untouched
    assert bubble.display_text == "Psst… 25 minutes\nalready. Still at it?"
    # Without pills: short lines, as in the reference art.
    bubble.present("Hehe, okay. I'll be right here.", anchor=ANCHOR, areas=[AREA])
    assert bubble.display_text == "Hehe, okay.\nI'll be right\nhere."
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA])
    assert bubble.display_text == "Hi!"
    long = ("word " * 60).strip()
    bubble.present(long, anchor=ANCHOR, areas=[AREA])
    assert len(bubble.lines) > 3  # far too long for a bubble: it just wraps
    assert all(QFontMetricsF(bubble._font).horizontalAdvance(x) <= 300 for x in bubble.lines)
    bubble.close()


def test_the_message_is_big_and_bold(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    assert bubble._font.pixelSize() >= 19
    assert bubble._font.pixelSize() >= bubble._chip_font.pixelSize() + 5
    # Weights go through the variable axis on a DemiBold request, never Bold
    # (Qt would embolden the variable font on top).
    if bundled_family() is not None:
        assert bubble._font.variableAxisValue(QFont.Tag("wght")) >= 780
    assert bubble._font.weight() == QFont.Weight.DemiBold
    bubble.close()


def test_its_size_at_1x(qt: QApplication) -> None:
    # Three pills, some on two short lines, keep the check-in under 400 px
    # with its glow and tail; greetings and acknowledgements stay compact
    # and round.
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    body = bubble._body_rect()
    assert 300 <= body.width() <= 365 and 125 <= body.height() <= 150
    assert bubble.width() <= 400 and bubble.height() <= 175
    bubble.present("A little breather? It's been an hour.", BREAK, anchor=ANCHOR, areas=[AREA])
    assert 270 <= bubble._body_rect().width() <= 330
    for text in ("Hi again! Nice to see you.", "Hehe, okay. I'll be right here."):
        bubble.present(text, anchor=ANCHOR, areas=[AREA])
        body = bubble._body_rect()
        assert body.width() <= 180 and body.height() <= 135
        assert body.width() / body.height() < 1.5  # rounder than a check-in
    bubble.close()


# -- the font ----------------------------------------------------------------------------------


def test_nunito_ships_with_its_licence_and_loads(qt: QApplication) -> None:
    data = font_data()
    assert data is not None and len(data) > 100_000
    assert data[:4] in (b"\x00\x01\x00\x00", b"true")  # a TrueType font
    fonts = Path(__file__).parents[1] / "src" / "moyena" / "assets" / "fonts"
    assert (fonts / FONT_FILE).is_file()
    assert "SIL Open Font License" in (fonts / "OFL.txt").read_text(encoding="utf-8")
    family = bundled_family()
    assert family == "Nunito"
    assert bundled_family() == family  # registered once per process
    assert family in QFontDatabase.families()
    bubble = SpeechBubble(animate=False)
    assert bubble.font_family == "Nunito"
    assert QFontInfo(bubble._chip_font).family() == "Nunito"
    bubble.close()


def test_the_package_build_includes_the_font() -> None:
    # Hatch builds the wheel from src/moyena with every file in it, unless
    # excluded or ignored by git; the macOS app spec collects it as data.
    root = Path(__file__).parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'packages = ["src/moyena"]' in pyproject
    assert "exclude" not in pyproject.split("[tool.hatch.build.targets.wheel]")[1].split("[")[0]
    spec = (root / "packaging" / "macos" / "Moyena.spec").read_text(encoding="utf-8")
    assert '"assets", "fonts"' in spec


# -- the controller picks the tone -----------------------------------------------------------


def test_each_kind_of_line_has_its_tone() -> None:
    assert tone_for(Showing.GREETING, Topic.GREET_RETURN) is BubbleTone.GREETING
    assert tone_for(Showing.GREETING, None) is BubbleTone.GREETING
    assert tone_for(Showing.ACK, Topic.BREAK_SESSION) is BubbleTone.ACK
    for topic in (Topic.CHECK_IN_ACTIVE, Topic.CHECK_IN_RESUMED, None):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.CHECK_IN
    for topic in (Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.BREAK
