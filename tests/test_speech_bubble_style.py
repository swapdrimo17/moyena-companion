"""The speech bubble's "Liquid jelly" look and motion.

Offscreen Qt. Checks what can be checked without a Mac: every line stays
readable (WCAG AA) over light, dark and busy desktops in both themes, the
jelly is lit once and cached (the bridge only patched), every catalogue
line fits, the bubble stays in proportion to Moyena, its bridge ends just
short of her click area on every side, the window's mask covers the jelly
and its shadow (and the entrance's overshoot), the drops take clicks where
they are drawn (pressed too), Fredoka ships and loads, lead-ins come from
the catalogue's data, and every motion stops by itself within its limits
(normal, calm, Reduce Motion), interrupted or not. How it looks on Retina
and that the window never activates are Mac checks.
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
    QImage,
    QMouseEvent,
    QPainter,
    QRegion,
)
from PySide6.QtWidgets import QApplication, QWidget

from moyena.app import create_qt_app
from moyena.character.movement import Rect
from moyena.dialogue.catalogue import (
    ACKNOWLEDGEMENTS,
    CATALOGUE,
    REPLY_LABELS,
    Durations,
    lead_in,
    render,
)
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import GAP, Side
from moyena.state.schema import Topic
from moyena.ui import bubble_art, overlay
from moyena.ui import bubble_motion as bm
from moyena.ui import jelly_field as jf
from moyena.ui.bubble_art import drop_path
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech import Showing, tone_for
from moyena.ui.speech_bubble import (
    ENTER_MS,
    EXIT_MS,
    FONT_FILE,
    HANDOFF_MS,
    MASK_ALPHA,
    REACH,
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
NARROW = Rect(0, 24, 330, 720)
SIDES = (  # (anchor, screen): left, right, above, below
    (Rect(900, 500, 80, 70), AREA),
    (Rect(200, 500, 80, 70), AREA),
    (Rect(120, 500, 80, 70), NARROW),
    (Rect(120, 40, 80, 70), NARROW),
)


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
    timers = [t for t in bubble.findChildren(QTimer) if t.isActive() and t is not bubble._timer]
    animations = [
        a
        for a in bubble.findChildren(QAbstractAnimation)
        if a.state() is not QAbstractAnimation.State.Stopped
    ]
    return not timers and not animations and not bubble.animating


def render_bubble(bubble: SpeechBubble, scale: float, under: QImage | None = None) -> QImage:
    """The bubble as painted at ``scale``, over ``under`` (an opaque
    desktop, window-sized at 1x) or over nothing."""
    w, h = bubble.width(), bubble.height()
    img = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(scale)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        if under is not None:
            p.drawImage(QRectF(0, 0, w, h), under)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bubble.paint_into(p, scale)
    finally:
        p.end()
    return img


# -- readable on any desktop --------------------------------------------------------------


def _luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def desktop(kind: str, w: int, h: int) -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    if kind == "busy":  # stripes of the worst colours, under every part of the bubble
        p = QPainter(img)
        colours = (Qt.GlobalColor.white, Qt.GlobalColor.black, QColor(255, 0, 140))
        for i, x in enumerate(range(0, w, 7)):
            p.fillRect(QRect(x, 0, 7, h), colours[i % 3])
            p.fillRect(QRect(0, (i * 11) % max(h, 1), w, 3), QColor(0, 200, 255))
        p.end()
    else:
        img.fill(QColor(250, 250, 250) if kind == "light" else QColor(12, 14, 20))
    return img


def worst_contrast(bubble: SpeechBubble, kind: str) -> tuple[float, str]:
    """The lowest contrast between any text run's colour and any pixel of
    the bubble under it (drawn without the text) over a ``kind`` desktop."""
    bubble._paint_text = False
    try:
        img = render_bubble(bubble, 1.0, desktop(kind, bubble.width(), bubble.height()))
    finally:
        bubble._paint_text = True
    worst = (99.0, "")
    for run in bubble.text_runs():
        r = run.rect.toAlignedRect().intersected(img.rect())
        for y in range(r.top(), r.bottom() + 1):
            for x in range(r.left(), r.right() + 1):
                c = contrast(run.colour, img.pixelColor(x, y))
                if c < worst[0]:
                    worst = (c, run.text)
    return worst


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_every_kind_of_text_meets_wcag_aa_over_any_desktop(qt: QApplication, dark: bool) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(dark)
    cases: tuple[tuple[str, list[tuple[Reply, str]], BubbleTone, str], ...] = (
        ("Hi again! Nice to see you.", [], BubbleTone.GREETING, "Hi again!"),
        (LINE, CHECK_IN, BubbleTone.CHECK_IN, "Psst…"),
        ("A little breather? It's been an hour.", BREAK, BubbleTone.BREAK, "A little breather?"),
        ("Hehe, okay. I'll be right here.", [], BubbleTone.ACK, "Hehe,"),
    )
    for text, replies, tone, lead in cases:
        bubble.present(text, replies, anchor=ANCHOR, areas=[AREA], tone=tone, lead=lead)
        for kind in ("light", "dark", "busy"):
            ratio, where = worst_contrast(bubble, kind)
            assert ratio >= 4.5, (tone, dark, kind, where, round(ratio, 2))
        # A hovered drop keeps it too, and a pressed one (Reduce Motion's colour).
        for i in range(len(replies)):
            bubble._hover = i
            assert worst_contrast(bubble, "busy")[0] >= 4.5, (tone, dark, "hover", i)
            bubble._hover = None
            bubble._pressed, bubble._press = i, bm.press(20, bm.Motion.REDUCED)
            assert worst_contrast(bubble, "busy")[0] >= 4.5, (tone, dark, "pressed", i)
            bubble._pressed, bubble._press = None, bm.RELEASED
    bubble.close()


def test_the_plate_is_dense_and_the_shadow_light() -> None:
    for m in (bubble_art.LIGHT, bubble_art.DARK):
        assert m.plate_alpha >= 0.94
        assert m.shadow_alpha <= 0.14
        assert m.alpha_edge < m.alpha_core  # see-through at the rim
    # The dark jelly is a mid teal with a light mint rim, not a dark hole.
    assert sum(bubble_art.DARK.plate) / 3 >= 55
    assert sum(bubble_art.DARK.edge) / 3 >= 150


def test_each_kind_has_its_own_gesture_and_accent(qt: QApplication) -> None:
    gestures = set()
    for tone in BubbleTone:
        p = bubble_art.plan(tone, (180.0, 42.0), (110.0, 90.0) if tone is BubbleTone.BREAK else ())
        gestures.add(frozenset(bubble_art._gesture_points(p)))
    assert len(gestures) == len(BubbleTone)  # splash, heart, drip, none
    for dark in (False, True):
        leads = {palette_for(t, dark).lead.name() for t in BubbleTone}
        assert len(leads) >= 3
    g = bubble_art.GESTURES
    assert g[BubbleTone.CHECK_IN].sag < g[BubbleTone.BREAK].sag  # the break offer melts most
    assert g[BubbleTone.GREETING].lead_own_line and not g[BubbleTone.CHECK_IN].lead_own_line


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


# -- lead-ins come from the catalogue -----------------------------------------------------------


def test_the_lead_in_is_styled_from_data_never_guessed(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    pal = palette_for(BubbleTone.CHECK_IN, False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], lead="Psst…")
    runs = bubble.text_runs()
    assert runs[0].text == "Psst…" and runs[0].colour == pal.lead
    assert all(r.colour != pal.lead for r in runs[1:])
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])  # same words, no lead-in
    assert all(r.colour != pal.lead for r in bubble.text_runs())
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], lead="Hello")  # not how it starts
    assert bubble.lead == ""
    # The greeting's lead-in gets a line of its own, bigger.
    bubble.present(
        "Hi again! Nice to see you.",
        anchor=ANCHOR,
        areas=[AREA],
        tone=BubbleTone.GREETING,
        lead="Hi again!",
    )
    assert bubble.display_text == "Hi again!\nNice to see you."
    assert bubble.lines[0].height > bubble.lines[1].height
    # The controller passes the catalogue's own lead-in.
    line = next(x for x in CATALOGUE[Topic.CHECK_IN_ACTIVE] if x.lead)
    assert lead_in(line, render(line, Durations())) == line.lead
    bubble.close()


# -- the cached backdrop ---------------------------------------------------------------------


def test_the_jelly_is_lit_once_and_reused(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    bubble.grab()
    assert (bubble.backdrop_renders, bubble.bridge_renders) == (1, 1)
    for _ in range(3):
        bubble.grab()  # repaints: the cached pixmap, then drops and text
    bubble._hover = 1  # a hover repaint
    bubble.grab()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    bubble.grab()  # the same bubble again
    assert (bubble.backdrop_renders, bubble.bridge_renders) == (1, 1)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.BREAK)
    bubble.grab()
    assert bubble.backdrop_renders == 2  # another kind
    bubble.set_dark(True)
    bubble.grab()
    assert bubble.backdrop_renders == 3  # another theme
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA], tone=BubbleTone.BREAK)
    bubble.grab()
    assert bubble.backdrop_renders == 4  # another size
    bubble.close()


def test_a_bridge_sliding_along_the_side_relights_only_its_patch(qt: QApplication) -> None:
    # Held at the top of the screen while Moyena moves up and down, the
    # bubble stays put and only its bridge slides: the slab is not lit again
    # for that, only the bridge's patch.
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    bubble.present(LINE, CHECK_IN, anchor=Rect(200, 28, 80, 70), areas=[AREA])
    first = bubble.placement
    assert first is not None
    body = bubble._body_for(1.0)
    bridges = set()
    for y in range(28, 60, 4):  # held at the screen's top
        bubble.follow(Rect(200, y, 80, 70), [AREA])
        bubble.grab()
        p = bubble.placement
        assert p is not None and p.side is first.side and p.position == first.position
        bridges.add(bubble.bridge())
        # Outside the patch, the backdrop is the cached slab, pixel for pixel.
        patch = bubble.bridge_patch()
        assert patch.width() < bubble.width() / 3
        img = bubble._backdrop_for(1.0).toImage()
        o = bubble._origin().toPoint()
        for yy in range(0, img.height(), 3):
            for xx in range(0, img.width(), 3):
                if patch.contains(QPoint(xx, yy)):
                    continue
                at = QPoint(xx, yy) - o
                want = body.pixel(at) if body.rect().contains(at) else 0
                assert img.pixel(xx, yy) == want, (xx, yy)
    assert len(bridges) >= 4  # the bridge did slide
    assert bubble.backdrop_renders == 1
    assert bubble.bridge_renders == len(bridges)
    bubble.close()


def _settled_bubble(qt: QApplication, anchor: Rect) -> tuple[SpeechBubble, PaintCounter]:
    bubble = SpeechBubble(animate=False)
    bubble.set_dark(False)
    bubble.present(LINE, CHECK_IN, anchor=anchor, areas=[AREA], tone=BubbleTone.CHECK_IN)
    for _ in range(5):
        qt.processEvents()  # its first paint
    counter = PaintCounter()
    bubble.installEventFilter(counter)
    return bubble, counter


def test_following_the_character_only_moves_the_window(qt: QApplication) -> None:
    # The bubble follows Moyena on every move of hers: a window that only
    # moved (same size, side and bridge) is not repainted, and neither its
    # jelly, its bridge nor its mask is worked out again.
    bubble, counter = _settled_bubble(qt, Rect(300, 400, 80, 70))
    first = bubble.placement
    assert first is not None
    renders = (bubble.backdrop_renders, bubble.bridge_renders, bubble.mask_builds)
    mask, bridge = bubble.mask(), bubble.bridge()
    for i in range(1, 241):
        bubble.follow(Rect(300 + i, 400 + i % 7, 80, 70), [AREA])
        qt.processEvents()
        p = bubble.placement
        assert p is not None and p.side is first.side and p.size == first.size
        assert bubble.pos() == QPoint(first.position.x + i, first.position.y + i % 7)
        assert bubble.bridge() == bridge
    assert counter.paints == 0
    assert (bubble.backdrop_renders, bubble.bridge_renders, bubble.mask_builds) == renders
    assert bubble.mask() == mask
    bubble.close()


def test_a_bridge_sliding_along_the_edge_repaints_only_when_it_moves(qt: QApplication) -> None:
    # Held at the top of the screen while Moyena bobs up and down, the
    # window stays put and its bridge slides: a repaint (and a bridge patch
    # and mask patch) on each step where the bridge moved, none otherwise.
    bubble, counter = _settled_bubble(qt, Rect(200, 28, 80, 70))
    renders = (bubble.backdrop_renders, bubble.bridge_renders, bubble.mask_builds)
    moved = still = 0
    for i in range(1, 241):
        before, paints = bubble.bridge(), counter.paints
        bubble.follow(Rect(200, 28 + i % 40, 80, 70), [AREA])
        qt.processEvents()
        if bubble.bridge() != before:
            moved += 1
            assert counter.paints == paints + 1, i
        else:
            still += 1
            assert counter.paints == paints, i
    assert moved >= 40 and still >= 40  # both kinds of step happened
    assert counter.paints == moved
    assert bubble.backdrop_renders == renders[0]  # the slab is never lit again
    assert bubble.bridge_renders == renders[1] + moved
    assert bubble.mask_builds == renders[2] + moved
    bubble.close()


def test_a_cold_bubble_is_built_quickly(qt: QApplication) -> None:
    # The slow part (lighting the jelly at 2x) is done once per bubble. A
    # generous bound for a slow test machine; the previews report the real
    # cost (under 35 ms at 2x here).
    from moyena.ui import speech_bubble  # noqa: PLC0415

    bubble = SpeechBubble(animate=False)
    times = []
    for _ in range(3):
        speech_bubble._art_fields.cache_clear()
        bubble._body_img = None
        bubble._backdrop = None
        t0 = time.perf_counter()
        bubble.present("A little breather? It's been an hour.", BREAK, anchor=ANCHOR, areas=[AREA])
        render_bubble(bubble, 2.0)
        times.append(time.perf_counter() - t0)
    assert min(times) < 0.25
    bubble.close()


# -- motion -------------------------------------------------------------------------------


def test_the_entrance_stops_by_itself_and_nothing_repaints_once_settled(
    qt: QApplication,
) -> None:
    bubble = SpeechBubble()
    counter = PaintCounter()
    bubble.installEventFilter(counter)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    assert bubble.shown and bubble.animating
    assert bubble._anim.duration() <= ENTER_MS <= 400
    wait_until(qt, lambda: not bubble.animating)
    assert counter.paints >= 2  # the entrance repainted (the counter works)
    assert nothing_running(bubble) and bubble.look == bm.SETTLED
    run_events(qt, 0.05)
    settled = counter.paints
    run_events(qt, 1.0)  # an idle second: no frame timer, no repaint
    assert counter.paints == settled
    assert nothing_running(bubble)
    assert bubble.backdrop_renders == 1  # the whole entrance reused one backdrop
    # Content changes (a line replaced while showing) do not replay it.
    bubble.present("Okay!", anchor=ANCHOR, areas=[AREA], timeout=5, tone=BubbleTone.ACK)
    assert not bubble.animating
    bubble.dismiss()
    bubble.close()


def _frames(motion: bm.Motion) -> list[bm.Look]:
    total = bm.enter_ms(motion)
    return [bm.enter(total * i / 400, motion) for i in range(401)]


def test_the_entrance_springs_and_is_readable_early() -> None:
    frames = _frames(bm.Motion.NORMAL)
    sizes = [f.grow * max(f.squash, 1 / f.squash) for f in frames]
    assert 1.0 < max(sizes) <= 1.05  # a little overshoot, at most 5 %
    assert bm.peak_size() >= max(sizes) - 1e-6
    readable = bm.enter(265.0, bm.Motion.NORMAL)
    assert readable.opacity == pytest.approx(1.0) and readable.content >= 0.95
    assert abs(readable.grow - 1.0) <= 0.03
    assert frames[-1] == bm.SETTLED and bm.enter_ms(bm.Motion.NORMAL) <= 400


def test_calm_moves_less_and_never_overshoots() -> None:
    calm, normal = _frames(bm.Motion.CALM), _frames(bm.Motion.NORMAL)
    assert all(f.grow <= 1.0 + 1e-6 for f in calm)
    travel = 1.0 - min(f.grow for f in calm)
    assert travel == pytest.approx(0.4 * (1.0 - min(f.grow for f in normal)), abs=0.01)
    assert max(f.squash for f in calm) - 1.0 <= 0.4 * (max(f.squash for f in normal) - 1.0) + 1e-6
    assert calm[-1] == bm.SETTLED
    depths = [bm.press(t, bm.Motion.CALM).depth for t in range(0, 500, 2)]
    full = max(bm.press(t, bm.Motion.NORMAL).depth for t in range(0, 500, 2))
    assert max(depths) <= 0.4 * full + 1e-6 and min(depths) >= -1e-6  # no pop


def test_reduce_motion_only_fades_and_answers_only_change_colour() -> None:
    reduced = bm.Motion.REDUCED
    assert bm.motion_for(reduce_motion=True, calm=True) is reduced
    assert bm.enter_ms(reduced) <= 120 and bm.leave_ms(reduced) <= 100
    for t in range(0, 130, 5):
        for look in (bm.enter(t, reduced), bm.leave(t, reduced)):
            assert look.grow == 1.0 and look.squash == 1.0
    for t in range(0, 320, 5):
        p = bm.press(t, reduced)
        assert p.scale() == (1.0, 1.0) and p.offset() == 0.0 and p.glow == 0.0
    assert bm.press(0, reduced).tint == 1.0
    assert bm.press(bm.press_ms(reduced), reduced) == bm.RELEASED


def test_the_press_squashes_springs_back_and_glows() -> None:
    normal = bm.Motion.NORMAL
    assert bm.press(bm.PRESS_MS, normal).depth == pytest.approx(1.0)
    assert bm.press(bm.PRESS_MS, normal).glow > 0.5
    pop = min(bm.press(t, normal).depth for t in range(75, 330))
    assert -0.1 < pop < 0.0  # a small pop past rest, then still
    held = [t for t in range(0, 500) if bm.press(t, normal).glow >= 0.99]
    assert max(held) - min(held) >= 140  # the chosen drop's glow holds ~150 ms
    assert bm.press_ms(normal) <= 450 and bm.press(bm.press_ms(normal), normal) == bm.RELEASED
    assert bm.EXIT_MS == 170 and bm.leave(bm.EXIT_MS, normal) == bm.GONE


@pytest.mark.parametrize(
    ("calm", "reduce"),
    [(False, False), (True, False), (False, True)],
    ids=["normal", "calm", "reduced"],
)
def test_the_bubble_honours_its_motion_setting(qt: QApplication, calm: bool, reduce: bool) -> None:
    bubble = SpeechBubble(calm=calm, reduce_motion=reduce)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    looks = []
    for i in range(41):
        bubble._anim.setCurrentTime(round(bubble._anim.duration() * i / 40))
        looks.append(bubble.look)
    assert not bubble.animating and bubble.look == bm.SETTLED
    if reduce:
        assert bubble._anim.duration() <= 120
        assert all(x.grow == 1.0 and x.squash == 1.0 for x in looks)
    if calm:
        assert all(x.grow <= 1.0 + 1e-6 for x in looks)
    at = bubble.chip_center(Reply.JUST_BROWSING)
    assert at is not None
    click(bubble, at)
    if reduce:
        assert bubble.chip_rect(1) == bubble.chips[1].rect.translated(bubble._origin())
    bubble.dismiss()
    assert bubble._anim.duration() <= (100 if reduce else EXIT_MS)
    wait_until(qt, lambda: not bubble.isVisible())
    assert nothing_running(bubble)
    bubble.close()


def test_a_dismissal_is_immediate_and_only_the_picture_deflates(qt: QApplication) -> None:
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
    assert bubble.isVisible() and bubble.animating  # the deflating
    assert bubble._anim.duration() <= EXIT_MS
    click(bubble, at)  # a click during the exit is nobody's answer
    click(bubble, bubble.text_center())
    before = bubble.pos()
    bubble.follow(Rect(100, 500, 80, 70), [AREA])  # and it does not chase the character
    assert bubble.pos() == before
    wait_until(qt, lambda: not bubble.isVisible())
    assert got == []
    assert nothing_running(bubble)
    bubble.close()


def test_the_timeout_is_reported_when_it_fires_not_after_the_exit(qt: QApplication) -> None:
    bubble = SpeechBubble()
    seen: list[tuple[bool, bool]] = []
    bubble.timed_out.connect(lambda: seen.append((bubble.shown, bubble.isVisible())))
    bubble.present("Hello again!", anchor=ANCHOR, areas=[AREA], timeout=0.01)
    wait_until(qt, lambda: bool(seen))
    assert seen == [(False, True)]  # reported at once, while the picture deflates
    wait_until(qt, lambda: not bubble.isVisible())
    assert nothing_running(bubble)
    bubble.close()


def test_interruptions_leave_a_clean_state(qt: QApplication) -> None:
    bubble = SpeechBubble()
    # Dismissed halfway through the entrance: deflates from where it was.
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble._anim.setCurrentTime(120)
    mid = bubble.look
    bubble.dismiss()
    bubble._anim.setCurrentTime(1)
    assert bubble.look.grow == pytest.approx(mid.grow, abs=0.02)
    # A new line during the exit grows back from there, and settles.
    bubble.present("Hi!", anchor=ANCHOR, areas=[AREA], tone=BubbleTone.GREETING)
    assert bubble.shown
    wait_until(qt, lambda: not bubble.animating)
    assert bubble.isVisible() and bubble.look == bm.SETTLED and nothing_running(bubble)
    assert bubble.mask() == bubble.window_mask()  # the overshoot's room is given back
    # Pressed, then hidden at once: nothing left pressed or running.
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    at = bubble.chip_center(Reply.SKIP) or bubble.chip_center(Reply.DONT_DISTURB)
    assert at is not None
    click(bubble, at)
    bubble.hide()
    assert nothing_running(bubble) and bubble._pressed is None and bubble.look == bm.SETTLED
    # Closed mid-entrance.
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    assert bubble.animating
    bubble.close()
    assert nothing_running(bubble)


def test_an_answer_is_recorded_at_once_and_seen_before_the_handoff(qt: QApplication) -> None:
    # The press is the answer (replied, at once); the acknowledgement the
    # app puts up right away counts as shown at once (its text, kind and
    # timer), while the question stays on screen for the press to be seen,
    # deflating at most HANDOFF_MS later.
    bubble = SpeechBubble()
    got: list[Any] = []
    swapped: list[float] = []

    def answer(reply: Reply) -> None:
        got.append((reply, time.monotonic()))
        bubble.present(
            "Gotcha. I'll keep you company.",
            anchor=ANCHOR,
            areas=[AREA],
            timeout=4.0,
            tone=BubbleTone.ACK,
        )

    bubble.replied.connect(answer)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA], tone=BubbleTone.CHECK_IN)
    bubble.finish_motion()
    at = bubble.chip_center(Reply.STILL_WORKING)
    assert at is not None
    original = bubble._swap

    def swap() -> None:
        swapped.append(time.monotonic())
        original()

    bubble._handoff.timeout.disconnect()
    bubble._handoff.timeout.connect(swap)
    pressed = time.monotonic()
    click(bubble, at)
    assert got and got[0][0] is Reply.STILL_WORKING and got[0][1] - pressed < 0.05
    assert bubble.text.startswith("Gotcha") and bubble.tone is BubbleTone.ACK
    assert bubble.timer_active and bubble.shown
    assert len(bubble.chips) == 3  # the question still on screen, pressed
    assert bubble.palette_now() == palette_for(BubbleTone.CHECK_IN, bubble.dark)  # in its colours
    click(bubble, at)  # a second press is nobody's answer
    assert len(got) == 1
    wait_until(qt, lambda: bool(swapped), 1.0)
    assert swapped[0] - pressed <= (HANDOFF_MS + 40) / 1000.0
    wait_until(qt, lambda: not bubble.animating)
    assert bubble.chips == () and bubble.display_text.startswith("Gotcha")
    assert nothing_running(bubble)
    bubble.close()


def test_a_window_mode_change_does_not_bring_a_leaving_bubble_back(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "IS_MACOS", True)  # the flags differ only on macOS
    bubble = SpeechBubble()
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    bubble.finish_motion()
    bubble.dismiss()
    assert bubble.isVisible() and not bubble.shown  # on its way out
    bubble.set_window_mode("floating")
    qt.processEvents()
    assert not bubble.isVisible() and not bubble.shown
    assert nothing_running(bubble)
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


# -- the window's mask ----------------------------------------------------------------------


def alpha_outside_mask(bubble: SpeechBubble, scale: float) -> int:
    """The most opaque pixel the bubble paints outside its window's mask."""
    img = render_bubble(bubble, scale)
    p = QPainter(img)
    try:
        p.setClipRegion(bubble.mask())
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(QRectF(0, 0, bubble.width(), bubble.height()), Qt.GlobalColor.black)
    finally:
        p.end()
    alpha = img.convertToFormat(QImage.Format.Format_Alpha8)
    bits, pitch = bytes(alpha.constBits()), alpha.bytesPerLine()
    return max(max(bits[y * pitch : y * pitch + alpha.width()]) for y in range(alpha.height()))


def test_the_mask_cuts_off_nothing_visible_settled_or_moving(qt: QApplication) -> None:
    # Light and dark, 1x and 2x, every side; settled, through the entrance
    # (its overshoot included) and the exit.
    bubble = SpeechBubble()
    for dark in (False, True):
        bubble.set_dark(dark)
        for anchor, area in SIDES:
            for replies, tone in ((CHECK_IN, BubbleTone.CHECK_IN), ([], BubbleTone.ACK)):
                bubble.present(LINE, replies, anchor=anchor, areas=[area], tone=tone)
                side = bubble.placement.side if bubble.placement else None
                duration = bubble._anim.duration()
                for t in (40, 110, 150, 190, 240):  # the spring's overshoot is around 180 ms
                    bubble._anim.setCurrentTime(min(t, duration - 1))
                    worst = alpha_outside_mask(bubble, 2.0 if t == 190 else 1.0)
                    assert worst <= MASK_ALPHA, (dark, side, tone, t, worst)
                bubble.finish_motion()
                assert bubble.mask() == bubble.window_mask()
                for scale in (1.0, 2.0):
                    worst = alpha_outside_mask(bubble, scale)
                    assert worst <= MASK_ALPHA, (dark, side, tone, scale, worst)
                bubble.dismiss()
                bubble._anim.setCurrentTime(bubble._anim.duration() // 2)
                assert alpha_outside_mask(bubble, 1.0) <= MASK_ALPHA
                bubble.hide()
    bubble.close()


def test_the_shadow_fades_out_before_the_window_edge_at_moyena(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for dark in (False, True):
        bubble.set_dark(dark)
        for anchor, area in SIDES:
            bubble.present(LINE, CHECK_IN, anchor=anchor, areas=[area])
            p = bubble.placement
            assert p is not None
            img = render_bubble(bubble, 1.0)
            w, h = img.width(), img.height()
            edge = {
                Side.RIGHT: [(0, y) for y in range(h)],
                Side.LEFT: [(w - 1, y) for y in range(h)],
                Side.ABOVE: [(x, h - 1) for x in range(w)],
                Side.BELOW: [(x, 0) for x in range(w)],
            }[p.side]
            # The bead nearly touches the edge; only its anti-aliasing and
            # the faintest shadow reach it, never a cut-off line.
            assert max(img.pixelColor(x, y).alpha() for x, y in edge) <= 40, (dark, p.side)
    bubble.close()


# -- the bridge to Moyena --------------------------------------------------------------------


def test_the_bridge_ends_just_short_of_her_click_area_on_every_side(qt: QApplication) -> None:
    renderer = CharacterRenderer()
    bubble = SpeechBubble(animate=False)
    seen = set()
    for x, y, area in (  # Moyena's window's top left, and the screen
        (1000, 500, AREA),
        (200, 500, AREA),
        (110, 400, NARROW),
        (110, 40, NARROW),
    ):
        body = renderer.body_rect(102, 120).toAlignedRect().translated(x, y)
        hit = renderer.hit_rect(102, 120).toAlignedRect().translated(x, y)
        anchor = Rect(body.x(), body.y(), body.width(), body.height())
        clear = Rect(hit.x(), hit.y(), hit.width(), hit.height())
        for text, replies in (("Hi again! Nice to see you.", []), (LINE, CHECK_IN)):
            bubble.present(text, replies, anchor=anchor, areas=[area], clear=clear)
            p = bubble.placement
            assert p is not None
            seen.add(p.side)
            outline = bubble.outline_region().translated(bubble.pos())
            assert not outline.intersects(hit) and not bubble.geometry().intersects(hit)
            # The bead's outer edge: GAP + REACH from her click area.
            bx, by = bubble.bridge().bead
            rx, ry = bubble.bridge().radii
            g = bubble.pos()
            gap = {
                Side.LEFT: hit.left() - (g.x() + bx + rx),
                Side.RIGHT: (g.x() + bx - rx) - (hit.right() + 1),
                Side.ABOVE: hit.top() - (g.y() + by + ry),
                Side.BELOW: (g.y() + by - ry) - (hit.bottom() + 1),
            }[p.side]
            assert 0 < gap <= GAP + REACH + 0.5, (p.side, gap)
            if p.side.beside:
                # Level with the widest part of her body, not her shoulder.
                assert body.top() + 0.3 * body.height() <= g.y() + by <= body.bottom()
            # The bead joins the jelly: the field is negative all along the bridge.
            root = QPointF(*bubble.bridge().root)
            bead = QPointF(bx, by)
            for i in range(11):
                at = root + (bead - root) * (i / 10)
                assert bubble.contains(at), (p.side, i)
    assert seen == set(Side)
    bubble.close()


# -- fitting, proportions, answers -------------------------------------------------------------


def _all_lines() -> list[tuple[Any, tuple[Reply, ...], BubbleTone]]:
    out: list[tuple[Any, tuple[Reply, ...], BubbleTone]] = []
    for topic, lines in CATALOGUE.items():
        greet = topic in (Topic.GREET_RETURN, Topic.GREET_RESUMED)
        showing = Showing.GREETING if greet else Showing.OFFER
        out += [(x, x.replies, tone_for(showing, topic)) for x in lines]
    out += [(x, (), BubbleTone.ACK) for lines in ACKNOWLEDGEMENTS.values() for x in lines]
    return out


def test_every_catalogue_line_fits_and_stays_in_proportion(qt: QApplication) -> None:
    # Two lines beside the answers; without answers up to three. The text
    # sits on the dense plate (well inside the jelly), the answers in one
    # row, and the jelly is never taller than 1.5x Moyena's body.
    body_h = CharacterRenderer().body_rect(102, 120).height()
    bubble = SpeechBubble(animate=False)
    longest = Durations(check_in=117, session=173, snooze=59, quiet=479)
    for durations in (Durations(), longest):
        for line, replies, tone in _all_lines():
            text = render(line, durations)
            bubble.present(
                text,
                [(r, REPLY_LABELS[r]) for r in replies],
                anchor=ANCHOR,
                areas=[AREA],
                tone=tone,
                lead=lead_in(line, text),
            )
            assert len(bubble.lines) <= (2 if replies else 3), text
            assert bubble.display_text.replace("\n", " ") == bubble.text
            for run in bubble.text_runs()[: len(bubble.text_runs()) - len(bubble.chips)]:
                r = run.rect
                for corner in (r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()):
                    assert bubble.field_at(corner) < -jf.PLATE[0], (text, run.text)
            tops = [c.rect.top() for c in bubble.chips]
            assert max(tops, default=0) - min(tops, default=0) <= 4  # one row, hanging unevenly
            for a, b in zip(bubble.chips, bubble.chips[1:], strict=False):
                assert a.rect.right() < b.rect.left()
            jelly = bubble._fields().inside.boundingRect()
            assert jelly.height() <= 1.5 * body_h, (text, jelly.height(), body_h)
            assert bubble.width() <= 440, text
    bubble.close()


def test_answers_keep_their_order_and_the_first_is_the_primary(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for anchor in (Rect(900, 500, 80, 70), Rect(200, 500, 80, 70)):  # mirrored too
        for replies in (CHECK_IN, BREAK):
            bubble.present(LINE, replies, anchor=anchor, areas=[AREA])
            assert [c.reply for c in bubble.chips] == [r for r, _ in replies]
            assert [c.primary for c in bubble.chips] == [True, False, False]
            lefts = [c.rect.left() for c in bubble.chips]
            assert lefts == sorted(lefts)
    assert REPLY_LABELS[Reply.DONT_DISTURB] == "Quiet time"
    bubble.close()


def test_drops_take_clicks_where_they_are_drawn_pressed_too(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present(LINE, CHECK_IN, anchor=ANCHOR, areas=[AREA])
    for i in range(len(bubble.chips)):
        r = bubble.chip_rect(i)
        path = drop_path(r)
        for dx in range(-3, round(r.width()) + 4, 3):
            for dy in (-2, 1, r.height() / 2, r.height() - 1, r.height() + 2):
                at = QPointF(r.left() + dx, r.top() + dy)
                assert (bubble._chip_at(at) == i) == path.contains(at), (i, at)
    # Squashed at the bottom of a press: the hit area is the squashed drop.
    bubble._pressed, bubble._press = 1, bm.press(bm.PRESS_MS, bm.Motion.NORMAL)
    rest = bubble.chips[1].rect.translated(bubble._origin())
    squashed = bubble.chip_rect(1)
    assert squashed.height() < rest.height() and squashed.width() > rest.width()
    top = QPointF(rest.center().x(), rest.top() + 0.6)
    assert drop_path(rest).contains(top) and bubble._chip_at(top) is None
    wide = QPointF(squashed.left() + 0.8, squashed.center().y())
    assert not drop_path(rest).contains(wide) or bubble._chip_at(wide) == 1
    assert bubble._chip_at(squashed.center()) == 1
    bubble.close()


# -- type ---------------------------------------------------------------------------------------


def test_fredoka_ships_with_its_licence_and_loads(qt: QApplication) -> None:
    data = font_data()
    assert data is not None and len(data) > 50_000
    assert data[:4] in (b"\x00\x01\x00\x00", b"true")  # a TrueType font
    fonts = Path(__file__).parents[1] / "src" / "moyena" / "assets" / "fonts"
    assert (fonts / FONT_FILE).is_file()
    licence = (fonts / FONT_FILE).parent / "OFL.txt"
    assert "SIL Open Font License" in licence.read_text(encoding="utf-8")
    assert "Fredoka" in licence.read_text(encoding="utf-8")
    # Nunito stays bundled as the fallback, with its own licence.
    assert (fonts / "Nunito-Variable.ttf").is_file()
    assert "SIL Open Font License" in (fonts / "OFL.txt").read_text(encoding="utf-8")
    family = bundled_family()
    assert family == "Fredoka"
    assert bundled_family() == family  # registered once per process
    assert family in QFontDatabase.families()
    bubble = SpeechBubble(animate=False)
    assert bubble.font_family == "Fredoka"
    assert QFontInfo(bubble.answer_font).family() == "Fredoka"
    # Weights go through the variable axis on a DemiBold request, never Bold.
    assert bubble.message_font.weight() == QFont.Weight.DemiBold
    assert bubble.message_font.pixelSize() >= 15
    assert bubble.message_font.pixelSize() >= bubble.answer_font.pixelSize() + 2
    bubble.close()


def test_the_package_build_includes_the_fonts() -> None:
    # Hatch builds the wheel from src/moyena with every file in it, unless
    # excluded or ignored by git; the macOS app spec collects it as data.
    root = Path(__file__).parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'packages = ["src/moyena"]' in pyproject
    assert "exclude" not in pyproject.split("[tool.hatch.build.targets.wheel]")[1].split("[")[0]
    spec = (root / "packaging" / "macos" / "Moyena.spec").read_text(encoding="utf-8")
    assert '"assets", "fonts"' in spec
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "Fredoka" in readme and "Nunito" in readme


# -- the controller picks the kind ------------------------------------------------------------


def test_each_kind_of_line_has_its_tone() -> None:
    assert tone_for(Showing.GREETING, Topic.GREET_RETURN) is BubbleTone.GREETING
    assert tone_for(Showing.GREETING, None) is BubbleTone.GREETING
    assert tone_for(Showing.ACK, Topic.BREAK_SESSION) is BubbleTone.ACK
    for topic in (Topic.CHECK_IN_ACTIVE, Topic.CHECK_IN_RESUMED, None):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.CHECK_IN
    for topic in (Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER):
        assert tone_for(Showing.OFFER, topic) is BubbleTone.BREAK


def test_the_mask_is_smaller_than_the_window(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    for anchor, area in SIDES:
        bubble.present(LINE, CHECK_IN, anchor=anchor, areas=[area])
        mask = bubble.mask()
        area_px = sum(r.width() * r.height() for r in mask)  # type: ignore[attr-defined]
        assert area_px < 0.9 * bubble.width() * bubble.height()
        assert QRegion(bubble.rect()).contains(mask.boundingRect())
    bubble.close()
