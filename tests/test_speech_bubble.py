"""Phase 5C.1: the speech bubble window and the app's proactive dialogue.

Offscreen Qt. What only a Mac can confirm (that a click on the bubble leaves
the frontmost app active and its keyboard focus alone) is checked here only
as far as Qt goes: the flags and attributes, that showing never makes a
window active, and that the macOS helper sets only window properties.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

import random

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from moyena.app import MoyenaApp, create_qt_app
from moyena.appearance.expressions import Expression
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.movement import Rect
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import ACKNOWLEDGEMENTS, CATALOGUE, Durations, placeholders, render
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import GAP
from moyena.state.events import BehaviourDecided
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui import macos, renderer
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech import ACK_SECONDS, Showing
from moyena.ui.speech_bubble import REACH, BubbleTone, SpeechBubble

OC = InteractionOutcome
AREA = Rect(0, 24, 1280, 720)


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    a.lifecycle.start()  # pause and hide need a running lifecycle
    a.overlay.place(None)
    a.overlay.show()
    yield a
    a.lifecycle.stop()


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


def assert_gone_once_faded(bubble: SpeechBubble) -> None:
    """Dismissed: only the fade is left, then the window is hidden and
    nothing keeps running."""
    bubble.finish_motion()
    assert not bubble.isVisible()
    assert not bubble.animating and not bubble.timer_active


# -- the window itself ----------------------------------------------------------------


def test_the_bubble_never_takes_focus(qt: QApplication) -> None:
    bubble = SpeechBubble()
    flags = bubble.windowFlags()
    for flag in (
        Qt.WindowType.WindowDoesNotAcceptFocus,
        Qt.WindowType.Tool,
        Qt.WindowType.FramelessWindowHint,
    ):
        assert flags & flag, flag
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert bubble.focusPolicy() is Qt.FocusPolicy.NoFocus
    # The offscreen platform activates every window it shows, whatever its
    # flags (the overlay too), so activation itself is a Mac check. Here:
    # nothing in Moyena ever asks for it, on show, move, click or timeout.
    asked: list[str] = []
    for name in ("activateWindow", "raise_", "setFocus", "grabKeyboard", "grabMouse"):
        setattr(bubble, name, lambda *_a, n=name: asked.append(n))
    bubble.present("Hi!", [(Reply.SKIP, "Skip")], anchor=Rect(400, 500, 80, 70), areas=[AREA])
    qt.processEvents()
    assert bubble.isVisible()
    click(bubble, QPointF(5, 5))
    at = bubble.chip_center(Reply.SKIP)
    assert at is not None
    click(bubble, at)
    bubble.follow(Rect(100, 500, 80, 70), [AREA])
    bubble.dismiss()
    assert asked == []
    bubble.close()


def test_no_dialogue_code_asks_for_focus_or_activation() -> None:
    src = Path(__file__).parents[1] / "src" / "moyena"
    for path in (
        src / "ui" / "speech.py",
        src / "ui" / "speech_bubble.py",
        *src.glob("dialogue/*.py"),
    ):
        text = path.read_text(encoding="utf-8")
        for word in ("activateWindow", "raise_(", "setFocus(", "requestActivate", "grabKeyboard"):
            assert word not in text, (path.name, word)


def test_text_is_plain_and_markup_is_shown_literally(qt: QApplication) -> None:
    bubble = SpeechBubble()
    anchor = Rect(400, 500, 80, 70)
    bubble.present("hi", anchor=anchor, areas=[AREA])
    plain_width = bubble.width()
    markup = "<b>hi</b> <a href='https://example.com'>x</a> &amp;"
    bubble.present(markup, anchor=anchor, areas=[AREA])
    assert bubble.text == markup  # nothing interpreted, nothing stripped
    assert bubble.width() > plain_width  # the tags take up room: drawn as text
    assert bubble.findChildren(QWidget) == []  # no QLabel, no QPushButton: no rich text
    bubble.present("A & B", [(Reply.SKIP, "&Skip")], anchor=anchor, areas=[AREA])
    assert bubble.chips[0].label == "&Skip"  # no mnemonic
    bubble.close()


def test_chips_and_text_clicks_and_the_timeout(qt: QApplication) -> None:
    bubble = SpeechBubble()
    got: list[Any] = []
    bubble.replied.connect(got.append)
    bubble.closed.connect(lambda: got.append("closed"))
    bubble.timed_out.connect(lambda: got.append("timeout"))
    replies = [(Reply.TAKE_BREAK, "Take a break"), (Reply.SKIP, "Skip")]
    bubble.present("Break?", replies, anchor=Rect(400, 500, 80, 70), areas=[AREA])
    assert not bubble.timer_active  # an offer waits for its state's deadline
    at = bubble.chip_center(Reply.SKIP)
    assert at is not None
    click(bubble, at)
    click(bubble, bubble.text_center())
    assert got == [Reply.SKIP, "closed"]
    bubble.present("Hello again!", anchor=Rect(400, 500, 80, 70), areas=[AREA], timeout=0.01)
    assert bubble.timer_active
    deadline = time.monotonic() + 2
    while bubble.isVisible() and time.monotonic() < deadline:
        qt.processEvents()
        time.sleep(0.005)
    assert not bubble.isVisible() and got[-1] == "timeout"
    assert not bubble.timer_active  # nothing runs while nothing shows
    bubble.close()


def press(widget: QWidget, at: QPointF) -> bool:
    """A left press at ``at``; whether the widget took it."""
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        at,
        QPointF(widget.mapToGlobal(at.toPoint())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)
    return event.isAccepted()


def test_only_a_click_on_the_drawn_page_closes_it(qt: QApplication) -> None:
    # For a break offer, "closed" is the user's "not now": a near miss in the
    # transparent part of the window, right beside the character, or on the
    # page peeking out beneath, must not count as one.
    bubble = SpeechBubble(animate=False)
    got: list[Any] = []
    bubble.replied.connect(got.append)
    bubble.closed.connect(lambda: got.append("closed"))
    replies = [(Reply.TAKE_BREAK, "Take a break"), (Reply.REMIND_LATER, "Remind me later")]
    bubble.present("A little breather?", replies, anchor=Rect(300, 500, 80, 70), areas=[AREA])
    p = bubble.placement
    assert p is not None and p.side.value == "right"
    page = bubble.page_rect()
    tip = bubble.tail_tip()
    root = QPointF(*bubble.tail().root)
    in_tail = root + (tip - root) * 0.5
    # The window's corners; the dog-eared corner (folded away, so off the
    # page) and the far upper corner; beside the tail, above and below it;
    # the page beneath, peeking out under the front page.
    misses = [
        QPointF(1, 1),
        QPointF(bubble.width() - 1, bubble.height() - 1),
        QPointF(page.right() - 1.5, page.top() + 1.5),
        QPointF(page.left() + 1.5, page.top() + 1.5),
        QPointF(tip.x() + 1, tip.y() - 20),
        QPointF(tip.x() + 1, tip.y() + 20),
        QPointF(page.center().x() - 40, page.bottom() + 2.5),
    ]
    for at in misses:
        assert not bubble.contains(at), at
        assert not press(bubble, at), at  # ignored, not swallowed
    assert got == []
    # The window's corners and beside the tail are not even part of the
    # window (its mask): there a click goes to whatever is below it.
    mask = bubble.mask()
    for at in misses[:2] + misses[4:6]:
        assert not mask.contains(at.toPoint()), at
    for at in (bubble.text_center(), in_tail):
        assert mask.contains(at.toPoint())
    assert press(bubble, bubble.text_center())
    assert got == ["closed"]
    # The tail and the page's edge are part of the bubble.
    assert press(bubble, in_tail)
    assert press(bubble, QPointF(page.center().x() - 40, page.top() + 2))
    assert got == ["closed"] * 3
    bubble.close()


def outline_region(bubble: SpeechBubble) -> QRegion:
    """The bubble's drawn page and tail, as whole pixels."""
    return bubble.outline_region()


def test_the_window_is_only_the_page_and_its_tail(qt: QApplication) -> None:
    # macOS gives a click on any pixel of a window to it, drawn or not. The
    # bubble's window is masked to what it draws (the page, the page beneath,
    # the bookmark and the tail): all of the outline is in it, the window's
    # clear corners are not.
    bubble = SpeechBubble(animate=False)
    narrow = Rect(0, 24, 470, 720)
    cases = (
        (Rect(900, 500, 80, 70), AREA, "left"),
        (Rect(200, 500, 80, 70), AREA, "right"),
        (Rect(200, 500, 80, 70), narrow, "above"),
        (Rect(200, 40, 80, 70), narrow, "below"),
    )
    replies = [(Reply.TAKE_BREAK, "Take a break"), (Reply.SKIP, "Skip")]
    for anchor, area, side in cases:
        for chips in (replies, []):
            bubble.present("A little breather?", chips, anchor=anchor, areas=[area])
            assert bubble.placement is not None and bubble.placement.side.value == side
            mask = bubble.mask()
            assert mask == bubble.window_mask()
            assert outline_region(bubble).subtracted(mask).isEmpty()
            assert QRegion(bubble.rect()).contains(mask.boundingRect())
            w, h = bubble.width(), bubble.height()
            for corner in (QPoint(0, 0), QPoint(w - 1, 0), QPoint(0, h - 1), QPoint(w - 1, h - 1)):
                assert not mask.contains(corner), (side, corner)
            # Clearly smaller than the window: the corners and the room beside
            # the tail are left out.
            rects = cast(Iterable[QRect], mask)  # a QRegion iterates its rects
            area_px = sum(r.width() * r.height() for r in rects)
            assert area_px < 0.93 * w * h, (side, area_px, w * h)
            for chip in bubble.chips:
                at = bubble.chip_center(chip.reply)
                assert at is not None and mask.contains(at.toPoint())
    bubble.close()


def test_the_mask_follows_the_side_and_the_tail(qt: QApplication) -> None:
    bubble = SpeechBubble(animate=False)
    bubble.present("Hi there!", anchor=Rect(200, 500, 80, 70), areas=[AREA])
    assert bubble.placement is not None and bubble.placement.side.value == "right"
    right = bubble.mask()
    builds = bubble.mask_builds
    # Moved without changing anything else: the same mask, not worked out again.
    bubble.follow(Rect(230, 520, 80, 70), [AREA])
    assert bubble.mask() == right and bubble.mask_builds == builds
    # The other side: the tail, and so the mask, on the other edge.
    bubble.follow(Rect(1190, 500, 80, 70), [AREA])  # no room right of it any more
    assert bubble.placement is not None and bubble.placement.side.value == "left"
    left = bubble.mask()
    assert left != right and bubble.mask_builds == builds + 1
    assert left == bubble.window_mask()
    assert outline_region(bubble).subtracted(left).isEmpty()
    assert not outline_region(bubble).subtracted(right).isEmpty()  # the old one would cut it
    # Held at the screen's top while the character goes higher: the tail
    # slides along the edge, and the mask with it.
    bubble.follow(Rect(1190, 34, 80, 70), [AREA])
    first = (bubble.placement, bubble.mask())
    bubble.follow(Rect(1190, 26, 80, 70), [AREA])
    assert bubble.placement is not None and first[0] is not None
    assert bubble.placement.side is first[0].side
    assert bubble.placement.tail != first[0].tail
    assert bubble.mask() != first[1] and bubble.mask() == bubble.window_mask()
    # A new line, a new size: a new mask.
    bubble.present(
        "A much longer line, to make the cloud wider.", anchor=Rect(900, 30, 80, 70), areas=[AREA]
    )
    assert bubble.mask() == bubble.window_mask()
    assert outline_region(bubble).subtracted(bubble.mask()).isEmpty()
    bubble.close()


def character_hit_rect(window: QRect) -> QRect:
    """Where the character takes clicks, for its window: the renderer's own
    hit area (body and hop room), in global coordinates."""
    r = CharacterRenderer().hit_rect(window.width(), window.height()).toAlignedRect()
    return r.translated(window.topLeft())


def test_the_bubble_never_covers_where_the_character_takes_clicks(qt: QApplication) -> None:
    # On a Mac, the bubble above the character took the clicks on the band
    # above its body that it hops into (1286 px of its click area). In
    # every placement, neither the window nor its mask shares a pixel with
    # the character's click area.
    bubble = SpeechBubble(animate=False)
    rng = random.Random(7)
    screens = (AREA, Rect(0, 24, 470, 720), Rect(0, 0, 800, 600), Rect(0, 0, 420, 260))
    lines = ("Hi again!", "Psst… 25 minutes already. Still at it?")
    replies = [(Reply.TAKE_BREAK, "Take a break"), (Reply.REMIND_LATER, "Remind me later")]
    sides = set()
    for _ in range(300):
        area = rng.choice(screens)
        x = rng.randint(area.x, area.right - 140)
        y = rng.randint(area.y, area.bottom - 120)
        window = QRect(x, y, 140, 120)  # the character's window
        hit = character_hit_rect(window)
        body = CharacterRenderer().body_rect(140, 120).toAlignedRect().translated(x, y)
        anchor = Rect(body.x(), body.y(), body.width(), body.height())
        clear = Rect(hit.x(), hit.y(), hit.width(), hit.height())
        bubble.present(
            rng.choice(lines),
            rng.choice([replies, []]),
            anchor=anchor,
            areas=[area],
            clear=clear,
        )
        p = bubble.placement
        assert p is not None
        sides.add(p.side)
        assert not bubble.geometry().intersects(hit), (area, hit, p)
        assert not bubble.mask().translated(bubble.pos()).intersects(hit), (area, hit, p)
    assert len(sides) == 4  # every side was tried
    bubble.close()


def test_it_sits_beside_the_character_stays_on_screen_and_follows(qt: QApplication) -> None:
    bubble = SpeechBubble()
    bubble.present("Hi there!", anchor=Rect(1190, 640, 80, 70), areas=[AREA])
    assert bubble.placement is not None and bubble.placement.extends_left
    assert bubble.placement.side.value == "left"  # facing the middle of the screen
    # The window stops GAP short of the character's body (a separate window,
    # whose clicks it must not take); the tail's tip ends REACH further
    # in, so the glow around it has room to fade out.
    assert bubble.x() + bubble.width() == 1190 - GAP and bubble.y() >= AREA.y
    assert bubble.placement.tip.x == 1190 - GAP - REACH
    assert bubble.y() + bubble.height() <= AREA.bottom
    bubble.follow(Rect(10, 30, 80, 70), [AREA])  # dragged to the top-left corner
    assert bubble.placement is not None
    assert bubble.placement.side.value == "right" and not bubble.placement.extends_left
    assert bubble.x() == 10 + 80 + GAP and bubble.y() >= AREA.y
    assert bubble.placement.tip.x == 10 + 80 + GAP + REACH
    narrow = Rect(0, 24, 330, 720)  # no room beside it: above, then below
    bubble.follow(Rect(150, 500, 80, 70), [narrow])
    assert bubble.placement is not None and bubble.placement.side.value == "above"
    assert bubble.y() + bubble.height() == 500 - GAP
    assert bubble.placement.tip.y == 500 - GAP - REACH
    bubble.follow(Rect(150, 40, 80, 70), [narrow])
    assert bubble.placement is not None and bubble.placement.side.value == "below"
    assert bubble.y() == 40 + 70 + GAP
    assert bubble.placement.tip.y == 40 + 70 + GAP + REACH
    bubble.close()


class GeometryLog(QObject):
    """Where the window is, and how big, at each move and resize it gets."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[QRect] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize) and isinstance(watched, QWidget):
            self.seen.append(watched.geometry())
        return False


def test_size_and_position_change_in_one_step(qt: QApplication) -> None:
    # Resizing and then moving (or the other way round) would show the
    # bubble for a moment at its new size in the old place: on the left of
    # the character, a longer line would first grow over the character.
    bubble = SpeechBubble(animate=False)
    log = GeometryLog()
    bubble.installEventFilter(log)
    anchor = Rect(1000, 500, 80, 70)
    bubble.present("Hi!", anchor=anchor, areas=[AREA])
    qt.processEvents()
    assert bubble.placement is not None and bubble.placement.side.value == "left"
    narrow = Rect(0, 24, 470, 720)
    steps: list[Callable[[], None]] = [
        lambda: bubble.present(
            "Psst… 25 minutes already. Still at it?",
            [(Reply.STILL_WORKING, "Still working"), (Reply.SKIP, "Skip")],
            anchor=anchor,
            areas=[AREA],
        ),
        lambda: bubble.follow(Rect(200, 500, 80, 70), [narrow]),  # no room beside: above
        lambda: bubble.follow(Rect(100, 500, 80, 70), [AREA]),  # beside again
    ]
    for step in steps:
        before = bubble.geometry()
        log.seen.clear()
        step()
        qt.processEvents()
        after = bubble.geometry()
        assert after.size() != before.size() and after.topLeft() != before.topLeft()
        assert log.seen and all(g == after for g in log.seen), (before, log.seen, after)
    bubble.close()


def test_the_macos_helper_sets_window_properties_only(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[int, bytes, object]] = []

    class Fake:
        def cls(self, name: bytes) -> int:
            return 0x9000

        def sel(self, name: bytes) -> bytes:
            return name

        def send0(self, receiver: int, sel: bytes) -> int:
            sent.append((receiver, sel, None))
            return 0x2000

        def send_bool_ptr(self, receiver: int, sel: bytes, arg: int) -> bool:
            sent.append((receiver, sel, arg))
            return True

        def get_ulong(self, receiver: int, sel: bytes) -> int:
            sent.append((receiver, sel, None))
            return 0  # borderless

        def set_ulong(self, receiver: int, sel: bytes, value: int) -> None:
            sent.append((receiver, sel, value))

        def set_bool(self, receiver: int, sel: bytes, value: bool) -> None:
            sent.append((receiver, sel, value))

    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setattr(macos, "_objc", Fake)
    assert macos.make_non_activating(0x1000)
    assert (0x2000, b"setStyleMask:", 1 << 7) in sent
    assert (0x2000, b"setBecomesKeyOnlyIfNeeded:", True) in sent
    selectors = {s for _r, s, _a in sent}
    assert not selectors & {b"makeKeyAndOrderFront:", b"orderFront:", b"activateIgnoringOtherApps:"}
    monkeypatch.setattr(macos, "IS_MACOS", False)
    assert not macos.make_non_activating(0x1000)


def test_the_renderer_no_longer_draws_words() -> None:
    assert not hasattr(renderer.CharacterRenderer, "_bubble")
    assert "break?" not in Path(renderer.__file__).read_text(encoding="utf-8")


# -- the app ------------------------------------------------------------------------------


def offer(app: MoyenaApp, kind: DecisionKind, topic: Topic) -> int:
    """Issue a request through the real policy and publish its decision."""
    policy = app.state.engine.policy
    now = time.monotonic()
    ikind = {
        DecisionKind.CHECK_IN: InteractionKind.CHECK_IN,
        DecisionKind.SUGGEST_BREAK: InteractionKind.SUGGEST_BREAK,
        DecisionKind.GREET: InteractionKind.GREET,
    }[kind]
    episode = ("session", now) if kind is DecisionKind.SUGGEST_BREAK else ("check_in", now)
    req = policy.interactions.issue(ikind, "test", episode, now, 600.0, topic=topic.value)
    policy._last_state = None  # no human state yet: revalidation checks the switches only
    decision = BehaviourDecision(kind, "test", now, request_id=req.id, attempt=1, topic=topic)
    app.bus.publish(BehaviourDecided(decision))
    return req.id


def status(app: MoyenaApp, rid: int) -> InteractionOutcome:
    req = app.state.engine.policy.interactions.get(rid)
    assert req is not None
    return req.status


def test_a_check_in_shows_words_options_and_its_expression(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    assert app.model.state is CharacterState.CHECKING_IN
    assert status(app, rid) is OC.DISPLAYED
    spoken = app.speech.spoken
    assert spoken is not None and spoken.showing is Showing.OFFER
    # One of the topic's lines. No activity was measured here, so the time is
    # uncertain and the line names none (never the 25 minutes of the setting).
    lines = [x for x in CATALOGUE[Topic.CHECK_IN_ACTIVE] if not placeholders(x.text)]
    assert spoken.text in {render(x, Durations(check_in=None)) for x in lines}
    assert [c.label for c in app.speech.bubble.chips] == [
        "Still at it",
        "Just wandering",
        "Not now",
    ]
    assert app.speech.bubble.isVisible()
    assert app.speech.bubble.tone is BubbleTone.CHECK_IN
    assert app.renderer.speech_expression is spoken.expression


def test_clicking_an_option_answers_acknowledges_and_applies_feedback(app: MoyenaApp) -> None:
    # Turned down before: "Quiet for an hour" is where "Not now" was.
    app.state.engine.policy._turned_down.add(Topic.CHECK_IN_ACTIVE)
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    bubble = app.speech.bubble
    assert [c.reply for c in bubble.chips] == [
        Reply.STILL_WORKING,
        Reply.JUST_BROWSING,
        Reply.DONT_DISTURB,
    ]
    at = bubble.chip_center(Reply.DONT_DISTURB)
    assert at is not None
    click(bubble, at)
    assert status(app, rid) is OC.ANSWERED
    assert app.model.state is CharacterState.REACTING  # the acknowledgement
    spoken = app.speech.spoken
    assert spoken is not None and spoken.showing is Showing.ACK and spoken.replies == ()
    assert bubble.tone is BubbleTone.ACK
    # A don't-disturb answer, with the configured hour filled in.
    quiet = {render(x, Durations(quiet=60)) for x in ACKNOWLEDGEMENTS[Reply.DONT_DISTURB]}
    assert spoken.text in quiet
    assert bubble.timer_active and abs(bubble._timer.interval() - ACK_SECONDS * 1000) < 2
    policy = app.state.engine.policy
    assert policy.do_not_disturb_left(time.monotonic()) > 59 * 60
    assert not app.config.companion.quiet_mode  # nothing permanent
    assert app.check_in_status() == "Quiet time: 60 min left"
    app.end_do_not_disturb()
    assert policy.do_not_disturb_left(time.monotonic()) == 0


def test_a_click_the_policy_refuses_is_not_answered_or_acknowledged(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    policy = app.state.engine.policy
    policy._answered.append(rid)  # the policy already took an answer for this request
    assert not policy.accepts(rid, Reply.STILL_WORKING)
    bubble = app.speech.bubble
    at = bubble.chip_center(Reply.STILL_WORKING)
    assert at is not None
    click(bubble, at)
    assert status(app, rid) is not OC.ANSWERED
    assert app.model.state is not CharacterState.REACTING
    assert app.speech.spoken is None or app.speech.spoken.showing is not Showing.ACK


def test_moyena_winds_up_for_an_offer_and_reacts_to_the_answer(app: MoyenaApp) -> None:
    reactions = app.renderer.reactions
    reactions.set_preferences(calm=False, reduced=False, quiet=False)
    offer(app, DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION)
    assert reactions.active()  # the wind-up, as the words appear
    reactions.clear()
    at = app.speech.bubble.chip_center(Reply.TAKE_BREAK)
    assert at is not None
    click(app.speech.bubble, at)
    assert reactions.active()  # her happy hop for the answer


def test_remind_me_later_on_a_break_offer(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION)
    assert app.model.state is CharacterState.SUGGESTING_BREAK
    labels = [c.label for c in app.speech.bubble.chips]
    assert labels == ["Break time", "Ask me in 10 min", "Not now"]
    assert app.speech.bubble.tone is BubbleTone.BREAK
    at = app.speech.bubble.chip_center(Reply.REMIND_LATER)
    assert at is not None
    click(app.speech.bubble, at)
    assert status(app, rid) is OC.ANSWERED
    assert "reminder" in app.state.engine.policy.cooldowns(time.monotonic())
    assert "dismissed" not in app.state.engine.policy.cooldowns(time.monotonic())


def test_clicking_the_text_closes_a_check_in_without_a_break_snooze(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    click(app.speech.bubble, app.speech.bubble.text_center())
    assert status(app, rid) is OC.DISMISSED
    assert not app.speech.bubble.shown and app.speech.spoken is None  # gone at once
    assert_gone_once_faded(app.speech.bubble)
    assert app.renderer.speech_expression is None
    assert "dismissed" not in app.state.engine.policy.cooldowns(time.monotonic())


def test_clicking_the_text_of_a_break_offer_is_still_not_now(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION)
    click(app.speech.bubble, app.speech.bubble.text_center())
    assert status(app, rid) is OC.DISMISSED
    assert "dismissed" in app.state.engine.policy.cooldowns(time.monotonic())


def test_an_ignored_offer_times_out_as_completed_not_as_a_no(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    deadline = app.model.next_deadline()
    assert deadline is not None
    app.model._reaction_started = (app.model._reaction_started or 0) - 31.0  # 30 s pass
    app.overlay.sync()
    assert app.model.state is CharacterState.IDLE
    assert status(app, rid) is OC.COMPLETED
    assert not app.speech.bubble.shown
    assert_gone_once_faded(app.speech.bubble)
    cd = app.state.engine.policy.cooldowns(time.monotonic())
    assert "dismissed" not in cd and "do_not_disturb" not in cd


@pytest.mark.parametrize("what", ["drag", "pause", "hide", "quiet", "off"])
def test_drag_pause_hide_quiet_and_off_take_the_bubble_down(app: MoyenaApp, what: str) -> None:
    app.tray.available = True  # offscreen has no tray; hiding needs one
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    assert app.speech.bubble.isVisible()
    if what == "drag":
        app.model.begin_drag()
    elif what == "pause":
        app.toggle_paused()
    elif what == "hide":
        app.toggle_visible()
    elif what == "quiet":
        app.toggle_quiet()
    else:
        app.set_check_ins("off")
    assert not app.speech.bubble.shown
    assert_gone_once_faded(app.speech.bubble)
    assert app.renderer.speech_expression is None
    expected = OC.INTERRUPTED if what in ("drag", "pause") else OC.CANCELLED
    assert status(app, rid) is expected
    if what == "off":
        assert app.config.companion.check_ins == "off"
        assert app.menu.check_in_actions["off"].isChecked()


def test_a_greeting_bubble_lingers_and_has_no_options(app: MoyenaApp) -> None:
    offer(app, DecisionKind.GREET, Topic.GREET_RESUMED)
    spoken = app.speech.spoken
    assert spoken is not None and spoken.showing is Showing.GREETING and spoken.replies == ()
    assert app.speech.bubble.tone is BubbleTone.GREETING
    assert "welcome back" not in spoken.text.lower()
    assert app.speech.bubble.timer_active
    assert spoken.expression not in (Expression.SAD, Expression.ANNOYED, Expression.CONCERNED)


def test_the_bubble_follows_the_character(app: MoyenaApp) -> None:
    offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    before = app.speech.bubble.pos()
    app.overlay.move(app.overlay.pos() - QPoint(200, 0))
    after = app.speech.bubble.pos()
    assert after != before


def test_above_the_character_the_bubble_leaves_its_hop_room_free(app: MoyenaApp) -> None:
    # The app passes the character's whole click area (the renderer's hit
    # area: body and the room above it that it hops into) as the area to
    # keep clear; placed above, the bubble's window ends above that room,
    # and its tail still points down at the body.
    narrow = Rect(0, 24, 400, 720)  # no room beside it
    app.speech._areas = lambda: [narrow]
    o = app.overlay
    o.move(QPoint(150, 500))
    hit = app.renderer.hit_rect(o.width(), o.height()).toAlignedRect().translated(o.pos())
    click = app.speech.click_area()
    assert (click.x, click.y, click.width, click.height) == (
        hit.x(),
        hit.y(),
        hit.width(),
        hit.height(),
    )
    body = app.speech.anchor()
    assert click.y < body.y - 10  # the hop room, above the body
    offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE)
    bubble = app.speech.bubble
    p = bubble.placement
    assert p is not None and p.side.value == "above"
    assert bubble.y() + bubble.height() == click.y - GAP
    assert not bubble.geometry().intersects(hit)
    assert body.x <= p.tip.x <= body.right and p.tip.y < body.y
    assert not bubble.mask().translated(bubble.pos()).intersects(hit)


def test_the_menu_shows_check_ins(app: MoyenaApp) -> None:
    app._refresh_menu()
    menu = app.menu
    assert set(menu.check_in_actions) == {"off", "fewer", "normal"}
    assert menu.check_in_actions["normal"].isChecked()
    assert menu.check_in_status_action is not None
    assert menu.check_in_status_action.text() == "Check-ins: after 25 min of activity"
    app.set_check_ins("fewer")
    assert app.state.engine.policy.config.frequency == "fewer"
    assert menu.check_in_status_action.text().endswith("(fewer)")
    assert menu.end_dnd_action is not None and not menu.end_dnd_action.isEnabled()
    assert menu.end_dnd_action.text() == "End Quiet Time"


def test_a_hello_after_a_quiet_stretch_ends_completed_once_read(app: MoyenaApp) -> None:
    rid = offer(app, DecisionKind.CHECK_IN, Topic.CHECK_IN_RESUMED)
    spoken = app.speech.spoken
    assert spoken is not None and spoken.replies == () and app.speech.bubble.timer_active
    app.speech.bubble._on_timeout()  # the reading time is over
    assert app.model.state is CharacterState.IDLE
    assert status(app, rid) is OC.COMPLETED
    assert "dismissed" not in app.state.engine.policy.cooldowns(time.monotonic())
