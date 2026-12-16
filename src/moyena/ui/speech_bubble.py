"""The speech bubble: a small window beside the character that never takes focus.

A separate frameless, translucent top-level window, so its size does not
depend on the character's window and it can sit wherever there is room
(``moyena.dialogue.placement``: beside the character, level with its upper
half, on the side facing the middle of the screen). Like the overlay it is a
tool window that does not accept focus and is shown without activating
(``WindowDoesNotAcceptFocus``, ``WA_ShowWithoutActivating``, ``NoFocus``):
showing it, moving it or clicking it never makes Moyena the active app or
takes the keyboard from the user's app. On macOS its NSWindow is also made a
non-activating panel (``moyena.ui.macos.make_non_activating``); that, and
whether a click really leaves the frontmost app alone, can only be confirmed
on a Mac.

Everything is painted here with ``QPainter.drawText``: there is no QLabel,
no rich text, no link activation and no mnemonic, so ``<b>``, ``&`` or a URL
are drawn as the characters they are (an apostrophe inside a word is drawn
as a typographer's one, nothing else changes). The answers are painted
bookplates, hit-tested on press against the plate as it is drawn (pressed
or not). A press elsewhere on the drawn page or its tail closes the bubble;
a press on the page peeking out beneath it is ignored, so a near miss
beside the character is nobody's answer.

The window is only where something shows: its mask (``window_mask``) is
the page, the page beneath it, the bookmark and the tail. Its clear corners
and the room beside the tail are not part of it, so a click there goes to
the window below (macOS would otherwise give the bubble a click on any
pixel of its window, drawn or not). Whether it really does is a Mac check.
The window also never covers where the character takes clicks: its body
and the room above it that it hops into (``moyena.dialogue.placement``);
the tail's tip ends ``GAP`` short of it, nearly touching her outline.

Look ("Illustrated storybook", ``moyena.ui.bubble_art``): a page from a
small picture book, or an open book when the line has answers, with a
curled tail pointing at Moyena; a picture and an ink of its own per kind
(``BubbleTone``). The message is set in Fraunces (``moyena.ui.bubble_text``),
with the catalogue's lead-in ("Psst…", "Hi again!") heavier, in the kind's
ink; the answers in Nunito.

Cheap: no frame timer. The page is painted once into a cached image per
plan (size, kind, side), theme and pixel ratio; the tail is added to a copy
of it by painting again only the patch around the tail, so a tail sliding
along the edge (the bubble held at a screen edge while the character moves)
is cheap. The mask is split the same way. A paint is that pixmap, the
answers and the text. It repaints only when its content changes (following
the character, only when its size, side or tail changed: a window that only
moved is not repainted), the pointer moves onto another answer, or while a
short motion runs (``moyena.ui.bubble_motion``): a spring entrance out of
the tail's tip that unfolds like paper, an answer pressed into the page and
springing back, a quick exit folding back into the tail. Each runs on one
``QVariantAnimation`` that stops itself; once settled nothing runs. One
single-shot timer dismisses it after its timeout, if it has one. The exit is
visual only: ``timed_out`` is emitted, and ``shown`` turns False, at the
moment the bubble is dismissed, and it takes no clicks while it folds away.
An answer is recorded on the press (``replied``); the acknowledgement that
the app shows next replaces the question visually ``HANDOFF_MS`` later, so
the press can be seen.

Its entrance does little in the moment it appears, so the character's
frames are not held up: the entrance's first frame (nothing visible yet)
paints no page; the page is painted on the next turn of the event loop and
its tail on the first visible frame; the settled mask is worked out when the
page stops moving (the window is whole until then). What only the first
bubble would pay (the native window, the fonts' metrics, the first page and
mask painted) is done once, a moment after start-up, in small steps on idle
turns of the event loop (``prewarm_soon``).
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache

import numpy as np
from PySide6.QtCore import (
    QAbstractAnimation,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBitmap,
    QCloseEvent,
    QColor,
    QFont,
    QFontInfo,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QRegion,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from moyena.character.movement import Rect, Size
from moyena.dialogue.catalogue import REPLY_LABELS, plain_text
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Placement, Side, place_bubble
from moyena.ui import bubble_motion as bm
from moyena.ui.bubble_art import (
    ICON,
    ICON_GAP,
    PLATE_PAD,
    TAIL_DOWN,
    TAIL_LEN,
    BubbleTone,
    Palette,
    Plan,
    Tail,
    page_shape,
    paint_icon,
    paint_page,
    paint_plate,
    palette_for,
    plan,
    plate_path,
    plate_width,
    silhouette,
)
from moyena.ui.bubble_text import (
    FONT_FILE,
    Drawn,
    Lettering,
    TextLine,
    bundled_family,
    curly,
    draw_lines,
    font_data,
    label_font,
    message_font,
)
from moyena.ui.macos import float_above_all_spaces, make_non_activating
from moyena.ui.overlay import _native_macos_window, window_flags

__all__ = [
    "FONT_FILE",
    "BubbleTone",
    "SpeechBubble",
    "bubble_flags",
    "bundled_family",
    "font_data",
    "palette_for",
    "system_is_dark",
]

log = logging.getLogger(__name__)

# Text, logical px at 1x.
TEXT_PX, TEXT_WEIGHT, LEAD_WEIGHT = 17.0, 480, 680
LEADING = 20.0  # the message's line pitch
LABEL_PX, LABEL_WEIGHT = 13.0, 700
SPREAD_TEXT = 206.0  # the message's measure on an open book's left page
SINGLE_TEXT = 190.0  # ... on a single page
MAX_LINES = 2  # with answers, if they fit; else up to MAX_LINES_ALONE
MAX_LINES_ALONE = 3
WIDER_COST = 4.0  # per px a spread's text runs past SPREAD_TEXT
TEXT_WIDEST = 420.0  # the widest a line may get (only for text far too long)

# Geometry, logical px.
REACH = 1  # the tail's tip, in from the window's edge
# The tail points at her where her outline is widest, about level with her
# mouth.
LOOK = 0.52
DROOP = 16.0  # how far below its root the tail's tip may curl
CURL = 9.0  # the tip sits this far below the root when it can
PATCH = 6  # around the tail: the part of the backdrop it changes
MASK_ALPHA = 8  # of 255: the mask keeps everything at least this opaque
MASK_GROW = 1.6  # px around the drawn shapes: their ink and antialiasing
QWIDGETSIZE_MAX = (1 << 24) - 1  # Qt's limit for a widget's size
PEAK = bm.peak_size()  # the entrance's largest size (the spring's overshoot)

# The warm-up after start-up (``SpeechBubble.prewarm_soon``): a sample line
# with a lead-in and answers, measured in every printable character.
WARM_DELAY_MS = 1500  # after start-up: its first frames and the launch are done
WARM_BUDGET_MS = 200.0  # stop there, even on a slow machine
WARM_STEPS = (
    "window",
    "metrics:message",
    "metrics:lead",
    "metrics:label",
    "lettering",
    "page",
    "mask",
)
WARM_TEXT, WARM_LEAD = "Psst\u2026 still with me? It\u2019s been 25 minutes.", "Psst\u2026"
WARM_REPLIES = tuple(
    (r, REPLY_LABELS[r]) for r in (Reply.STILL_WORKING, Reply.TAKE_BREAK, Reply.REMIND_LATER)
)
WARM_GLYPHS = "".join(chr(c) for c in range(32, 127)) + "\u2019\u2026\u201c\u201d"

# Motion (``moyena.ui.bubble_motion``).
ENTER_MS = bm.enter_ms(bm.Motion.NORMAL)
EXIT_MS = bm.EXIT_MS
HANDOFF_MS = bm.HANDOFF_MS


def bubble_flags(mode: str = "always_visible") -> Qt.WindowType:
    """The overlay's window flags (tool window, frameless, no focus, on top)."""
    return window_flags(mode)


def system_is_dark() -> bool:
    """The system's colour scheme: Qt's style hints where known, else the
    palette's window colour. False without an application."""
    if QGuiApplication.instance() is None:
        return False
    scheme = QGuiApplication.styleHints().colorScheme()
    if scheme is Qt.ColorScheme.Dark:
        return True
    if scheme is Qt.ColorScheme.Light:
        return False
    return QGuiApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


@dataclass(frozen=True, slots=True)
class _Chip:
    reply: Reply
    label: str
    rect: QRectF  # in the art box's coordinates (window: add ``_origin()``)
    primary: bool = False


@dataclass(frozen=True, slots=True)
class _Content:
    """One laid-out message: the plan, its lines and answers, and the room
    its window needs around it. ``repr`` leaves the words out (a line may
    name an app)."""

    tone: BubbleTone
    plan: Plan
    lines: tuple[TextLine, ...] = field(repr=False)
    replies: tuple[tuple[Reply, str], ...]
    tail: int  # beside: room past the art box for the tail
    tail_vertical: int  # above or below
    room: int  # on the far side, for the entrance's overshoot
    band: tuple[float, float]  # where the tail's tip may sit along a side, of its height
    aim: float


@dataclass(slots=True)
class _Pending:
    """The acknowledgement waiting for the press to be seen."""

    content: _Content = field(repr=False)
    anchor: Rect
    areas: Sequence[Rect]
    clear: Rect | None


def _raster(paths: Sequence[QPainterPath], rect: QRect, *, grow: float) -> np.ndarray:
    """Which logical pixels of ``rect`` the filled ``paths`` cover: grown by
    ``grow`` px and antialiased (every pixel they touch), or, with ``grow``
    0, those whose centre is inside."""
    w, h = max(rect.width(), 1), max(rect.height(), 1)
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, grow > 0.0)
        p.translate(-rect.x(), -rect.y())
        p.setBrush(QColor(255, 255, 255))
        if grow > 0.0:
            pen = QPen(QColor(255, 255, 255), 2.0 * grow)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
        else:
            p.setPen(Qt.PenStyle.NoPen)
        for path in paths:
            p.drawPath(path)
    finally:
        p.end()
    bpl = img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return np.asarray(buf[:, : w * 4].reshape(h, w, 4)[..., 3] > 0)


def _region(keep: np.ndarray) -> QRegion:
    """A boolean array (rows x columns of logical pixels) as a region."""
    h, w = keep.shape
    if not keep.any():
        return QRegion()
    data = np.ascontiguousarray(np.where(keep, 255, 0).astype(np.uint8))
    img = QImage(data.data, w, h, w, QImage.Format.Format_Alpha8).copy()
    return QRegion(QBitmap.fromImage(img.createAlphaMask()))


@lru_cache(maxsize=16)
def _art_mask(p: Plan) -> QRegion:
    """The art box's part of the window mask (art box coordinates): every
    logical pixel the page, the page beneath it and the bookmark touch."""
    return _region(_raster(silhouette(p), QRect(0, 0, *p.size), grow=MASK_GROW))


def _root_band(p: Plan) -> tuple[float, float]:
    """Where the tail may leave the page's side (art box y): its lower
    middle, clear of the corners."""
    _, y, _, ph = p.page
    return y + ph * 0.36, y + ph - max(15.0, ph * 0.26)


class SpeechBubble(QWidget):
    """Shows one plain-text line and, optionally, answers.

    Signals:
        replied(Reply): an answer was pressed
        closed(): the bubble itself was clicked (close it)
        timed_out(): it was dismissed by its own timeout (ignored, not a "no")
    """

    replied = Signal(object)
    closed = Signal()
    timed_out = Signal()

    def __init__(  # noqa: PLR0915 (one flat list of state)
        self,
        window_mode: str = "always_visible",
        *,
        animate: bool = True,
        calm: bool = False,
        reduce_motion: bool = False,
    ) -> None:
        super().__init__(None)
        self._mode = window_mode
        self.setWindowTitle("Moyena")
        self.setWindowFlags(bubble_flags(window_mode))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)  # hover on answers; repaints only on change
        self._font = message_font(TEXT_PX, TEXT_WEIGHT)
        self._lead_font = message_font(TEXT_PX, LEAD_WEIGHT)
        self._chip_font = label_font(LABEL_PX, LABEL_WEIGHT, 0.1)
        self._lettering = Lettering(self._font, self._lead_font, LEADING)
        self.animate = animate
        self.calm = calm  # config.character.calm_mode (set by the speech controller)
        self.reduce_motion = reduce_motion  # the system's Reduce Motion (likewise)
        self.text = ""
        self.lead = ""
        self.tone = BubbleTone.CHECK_IN
        self._content = self._compose("", "", (), BubbleTone.CHECK_IN)
        self._plan = self._content.plan
        self.lines: tuple[TextLine, ...] = ()
        self.display_text = ""
        self.chips: tuple[_Chip, ...] = ()
        self.placement: Placement | None = None
        self._hover: int | None = None
        self._dark: bool | None = None  # None: follow the system
        self._body_img: QImage | None = None  # the page without its tail
        self._body_key: tuple[object, ...] | None = None
        self._backdrop: QPixmap | None = None  # that, with the tail added
        self._backdrop_key: tuple[object, ...] | None = None
        self.backdrop_renders = 0  # how often the page was painted
        self.tail_renders = 0  # how often the tail was added to it
        self.mask_builds = 0
        self._mask_key: tuple[object, ...] | None = None
        self._settled_mask = QRegion()
        self._mask_stale = False  # _settled_mask is out of date (see _settled)
        self._timer = QTimer(self)  # the bubble's own timeout
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        # Motion: the bubble (entrance, exit) and one pressed answer.
        self._motion = bm.Motion.NORMAL
        self._look = bm.SETTLED
        self._exiting = False  # on its way out (to hide)
        self._swapping = False  # folding away to show the waiting acknowledgement
        self._entering = False
        self._leave_from = bm.SETTLED
        self._enter_from: bm.Look | None = None
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_tick)
        self._anim.finished.connect(self._on_anim_finished)
        self._pressed: int | None = None
        self._press = bm.RELEASED
        self._pressed_at = 0.0
        self._press_anim = QVariantAnimation(self)
        self._press_anim.setStartValue(0.0)
        self._press_anim.setEndValue(1.0)
        self._press_anim.valueChanged.connect(self._on_press_tick)
        self._press_anim.finished.connect(self._on_press_finished)
        self._pending: _Pending | None = None
        self._handoff = QTimer(self)
        self._handoff.setSingleShot(True)
        self._handoff.timeout.connect(self._swap)
        self._paint_text = True  # previews and checks may leave the text out
        self.paints = 0
        # An entrance's page, painted on its own turn of the event loop
        # (``_prepare_page``).
        self._prep_timer = QTimer(self)
        self._prep_timer.setSingleShot(True)
        self._prep_timer.setInterval(0)
        self._prep_timer.timeout.connect(self._prepare_page)
        # The one-off warm-up after start-up (``prewarm_soon``).
        self._warm_timer = QTimer(self)
        self._warm_timer.setSingleShot(True)
        self._warm_timer.timeout.connect(self._warm_step)
        self._warm_steps: list[str] = []  # still to do
        self.warmed: dict[str, float] = {}  # step -> ms it took
        self._warm_started = False
        self._warm_content: _Content | None = None
        if QGuiApplication.instance() is not None:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_scheme)

    # -- content -----------------------------------------------------------------------

    def present(
        self,
        text: str,
        replies: Sequence[tuple[Reply, str]] = (),
        *,
        anchor: Rect,
        areas: Sequence[Rect],
        clear: Rect | None = None,
        timeout: float | None = None,
        tone: BubbleTone = BubbleTone.CHECK_IN,
        lead: str = "",
    ) -> None:
        """Show ``text`` (plain; its first ``lead`` characters are the
        catalogue's lead-in) with answers beside ``anchor`` (the
        character's body, global coordinates), in the look of ``tone``, its
        window clear of ``clear`` (where the character takes clicks; by
        default its body). ``timeout`` seconds later it hides by itself
        (None: it stays until told to hide). Right after an answer was
        pressed, the new line replaces the old one ``HANDOFF_MS`` after the
        press (it counts as shown at once)."""
        self.text = plain_text(text)
        lead = plain_text(lead)
        self.lead = lead if lead and self.text.startswith(lead) else ""
        self.tone = tone
        content = self._compose(
            self.text, self.lead, [(r, plain_text(label, 24)) for r, label in replies], tone
        )
        if timeout is None:
            self._timer.stop()
        else:
            self._timer.start(max(1, round(timeout * 1000)))
        if self._pending is not None or self._just_pressed():
            self._pending = _Pending(content, anchor, areas, clear)
            if not self._swapping and not self._handoff.isActive():
                elapsed = (time.monotonic() - self._pressed_at) * 1000.0
                self._handoff.start(max(1, round(HANDOFF_MS - elapsed)))
            return
        self._show_content(content, anchor, areas, clear)

    def _just_pressed(self) -> bool:
        """An answer was pressed a moment ago, on a bubble still showing."""
        if self._pressed is None or not self.animate or not self.shown:
            return False
        return (time.monotonic() - self._pressed_at) * 1000.0 < HANDOFF_MS + 100.0

    def _show_content(
        self, content: _Content, anchor: Rect, areas: Sequence[Rect], clear: Rect | None
    ) -> None:
        entering = not self.isVisible() or self._exiting
        resume = self._look if self._exiting and self.isVisible() else None
        self._exiting = False
        self._set_content(content)
        if entering:
            self._about_to_enter()
        self.follow(anchor, areas, clear)
        self.update()
        if entering:
            self._enter(resume)
        if not self.isVisible():
            self.show()  # WA_ShowWithoutActivating: never activates

    def _set_content(self, content: _Content) -> None:
        self._content = content
        self.lines = content.lines
        self.display_text = "\n".join(line.text for line in content.lines)
        self._hover = None
        self._pressed = None
        self._press = bm.RELEASED
        self._press_anim.stop()
        self._orient(1 if self.placement is None else self._toward(self.placement))

    def _orient(self, toward: int) -> None:
        self._plan = self._content.plan.oriented(toward)
        self.chips = tuple(
            _Chip(reply, label, QRectF(*box), i == 0)
            for i, ((reply, label), box) in enumerate(
                zip(self._content.replies, self._plan.answers, strict=True)
            )
        )

    def lettering(self) -> Lettering:
        return self._lettering

    def _compose(
        self,
        text: str,
        lead: str,
        replies: Sequence[tuple[Reply, str]],
        tone: BubbleTone,
    ) -> _Content:
        lettering = self._lettering
        text, lead = curly(text), curly(lead)
        cm = QFontMetricsF(self._chip_font)
        plate_w = max((plate_width(cm.horizontalAdvance(x)) for _, x in replies), default=0.0)
        # Beside answers, two lines, a few px wider when that buys a break
        # at a clause; else a little wider still if that is all it takes;
        # else three. Alone, up to three. A text too long for any of those
        # (never one from the catalogue) gets wider lines.
        if replies:
            tries = [
                [(SPREAD_TEXT, MAX_LINES), (SPREAD_TEXT + 8.0, MAX_LINES)],
                [(SPREAD_TEXT + 12.0, MAX_LINES)],
                [(SPREAD_TEXT, MAX_LINES_ALONE)],
            ]
        else:
            tries = [[(SINGLE_TEXT, MAX_LINES_ALONE)]]
        limit, most = tries[-1][-1]
        lines: list[TextLine] = []
        for group in tries:
            scored: list[tuple[float, float, int, list[TextLine]]] = []
            for limit, most in group:
                cost, lines = lettering.wrap_scored(text, lead, limit, most)
                if len(lines) <= most and max(x.width for x in lines) <= limit:
                    wider = max(0.0, max(x.width for x in lines) - SPREAD_TEXT)
                    scored.append((cost + WIDER_COST * wider, limit, most, lines))
            if scored:
                _, limit, most, lines = min(scored, key=lambda s: s[0])
                break
        while len(lines) > most or max(x.width for x in lines) > limit:
            if limit >= TEXT_WIDEST:
                break
            limit += 8.0
            lines = lettering.wrap(text, lead, limit, most)
        text_w = max(math.ceil(max(line.width for line in lines)) + 1.0, 24.0)
        text_h = sum(line.height for line in lines)
        p = plan(tone, (text_w, text_h), plate_w, len(replies))
        aw, ah = p.size
        x, y, pw, ph = p.page
        tail = max(0, math.ceil(x + pw + TAIL_LEN + REACH - aw))
        tail_vertical = max(
            0,
            math.ceil(y + ph + TAIL_DOWN + REACH - ah),
            math.ceil(TAIL_DOWN + REACH - y),
        )
        room = math.ceil((PEAK - 1.0) * (max(aw, ah) + max(tail, tail_vertical))) + 1
        # Beside: the tail leaves the page's side in its lower middle (never
        # at a corner, never by the dog-ear) and its tip curls a little
        # lower; pushed up by the screen's edge, it may curl further down
        # to reach her.
        lo, hi = _root_band(p)
        aim = min(max(y + ph * 0.56, lo), hi) + CURL
        band = ((lo - 4.0) / ah, (hi + DROOP) / ah)
        return _Content(
            tone, p, tuple(lines), tuple(replies), tail, tail_vertical, room, band, aim / ah
        )

    def dismiss(self) -> None:
        """Hide now (no signal). With animation on, it folds away first, but
        takes no clicks and counts as gone (``shown`` is False) at once."""
        self._timer.stop()
        self._leave()

    @property
    def shown(self) -> bool:
        """Showing, and not on its way out."""
        return self.isVisible() and not self._exiting

    @property
    def timer_active(self) -> bool:
        return self._timer.isActive()

    @property
    def animating(self) -> bool:
        return (
            self._anim.state() is QAbstractAnimation.State.Running
            or self._press_anim.state() is QAbstractAnimation.State.Running
            or self._handoff.isActive()
        )

    @property
    def motion(self) -> bm.Motion:
        return bm.motion_for(reduce_motion=self.reduce_motion, calm=self.calm)

    @property
    def look(self) -> bm.Look:
        return self._look

    @property
    def font_family(self) -> str:
        """The face really used for the message (for diagnostics)."""
        return QFontInfo(self._font).family()

    def _on_timeout(self) -> None:
        if self.shown:
            self._leave()
            self.timed_out.emit()

    def body_size(self) -> Size:
        """The art box: the page, the page beneath and the bookmark, without
        the tail's and the motion's room."""
        w, h = self._content.plan.size
        return Size(w, h)

    def _set_geometry(self, rect: QRect) -> None:
        """Size and place the window in one step. Resizing and moving one
        after the other would show it, for a moment, at its new size in its
        old place (a longer line on a bubble left of the character growing
        over the character first)."""
        if rect == self.geometry():
            return
        if rect.size() != self.size():
            # Lift the fixed size first (that alone resizes nothing), so the
            # new geometry is not clamped to the old size.
            self.setMinimumSize(0, 0)
            self.setMaximumSize(QWIDGETSIZE_MAX, QWIDGETSIZE_MAX)
        self.setGeometry(rect)
        self.setFixedSize(rect.size())  # its size already: only the limits

    # -- placement ---------------------------------------------------------------------

    def follow(self, anchor: Rect, areas: Sequence[Rect], clear: Rect | None = None) -> None:
        """Re-place beside the character (it moved, rolled or was dropped),
        clear of ``clear`` (where it takes clicks; by default its body,
        ``anchor``). It keeps its side while that still works. A bubble on
        its way out stays where it is; one about to show its next line
        places that one."""
        if self._exiting:
            return
        if self._pending is not None:
            self._pending.anchor, self._pending.areas, self._pending.clear = anchor, areas, clear
            return
        c = self._content
        current = self.placement.side if self.placement is not None and self.isVisible() else None
        placement = place_bubble(
            anchor,
            self.body_size(),
            areas,
            tail=c.tail,
            reach=REACH,
            current=current,
            clear=clear,
            tail_vertical=c.tail_vertical,
            room=c.room,
            band=c.band,
            aim=c.aim,
            look=LOOK,
        )
        self.placement = placement
        self._orient(self._toward(placement))
        pos, size = placement.position, placement.size
        self._set_geometry(QRect(pos.x, pos.y, size.width, size.height))
        if self._update_mask():
            # Only when what is drawn changed (its size, side or tail): a
            # window that only moved shows the same pixels, and the window
            # system moves them without a paint.
            self.update()

    @staticmethod
    def _toward(p: Placement) -> int:
        """Where Moyena is, seen from the bubble: +1 right, -1 left."""
        if p.side.beside:
            return 1 if p.side is Side.LEFT else -1
        return 1 if p.tail >= p.size.width / 2 else -1

    def _side(self) -> Side:
        return self.placement.side if self.placement is not None else Side.LEFT

    def _origin(self) -> QPointF:
        """The art box's top-left, in window coordinates."""
        c = self._content
        side = self._side()
        x = {Side.LEFT: c.room, Side.RIGHT: c.tail}.get(side, 0)
        y = {Side.ABOVE: c.room, Side.BELOW: c.tail_vertical}.get(side, 0)
        return QPointF(x, y)

    def tail_tip(self) -> QPointF:
        """The tail's tip (towards Moyena), in window coordinates."""
        p = self.placement
        if p is None:
            return QPointF(self.width() - REACH, self.height() * 0.6)
        return QPointF(p.tail_x, p.tail_y)

    def tail(self) -> Tail:
        """The tail, in window coordinates: from the page's edge to its tip,
        curling a little on the way."""
        tip = self.tail_tip()
        side = self._side()
        o = self._origin()
        x, y, pw, ph = self._plan.page
        x, y = x + o.x(), y + o.y()
        if side.beside:
            lo, hi = _root_band(self._plan)
            root_y = min(max(tip.y() - CURL, lo + o.y()), hi + o.y())
            if side is Side.LEFT:
                return Tail((x + pw, root_y), (tip.x(), tip.y()), (1.0, 0.0))
            return Tail((x, root_y), (tip.x(), tip.y()), (-1.0, 0.0))
        down = side is Side.ABOVE
        # The root sits a little towards the page's middle, so the horn
        # curls out to the tip; never at a corner, never on the bookmark.
        toward_middle = 1.0 if tip.x() < x + pw / 2.0 else -1.0
        lo, hi = x + 26.0, x + pw - 26.0
        root_x = min(max(tip.x() + toward_middle * 8.0, lo), hi)
        g = self._plan.gutter
        if down and g is not None:
            a, b = g + o.x() - 16.0, g + o.x() + 27.0
            if a < root_x < b:
                root_x = a if root_x - a < b - root_x and a >= lo else b
        if down:
            return Tail((root_x, y + ph), (tip.x(), tip.y()), (0.0, 1.0))
        return Tail((root_x, y), (tip.x(), tip.y()), (0.0, -1.0))

    def grow_from(self) -> QPointF:
        """Where the entrance grows from and the exit folds back to: the
        tail's tip."""
        return self.tail_tip()

    # -- the page's shape ----------------------------------------------------------------

    def _tail_in_art(self) -> QPainterPath:
        """The tail's path in the art box's coordinates."""
        o = self._origin()
        return self.tail().path().translated(-o.x(), -o.y())

    def tail_patch(self) -> QRect:
        """The part of the backdrop the tail changes (whole logical px)."""
        b = self.tail().bounds().adjusted(-PATCH, -PATCH, PATCH, PATCH)
        return b.toAlignedRect().intersected(self.rect())

    def contains(self, at: QPointF) -> bool:
        """Whether ``at`` (window coordinates) is on the drawn page or its tail."""
        o = self._origin()
        page = page_shape(self._plan).page
        return page.contains(at - o) or self.tail().path().contains(at)

    def outline_region(self) -> QRegion:
        """The logical pixels inside the page and its tail (window coordinates)."""
        page = page_shape(self._plan).page.translated(self._origin())
        return _region(_raster([page, self.tail().path()], self.rect(), grow=0.0))

    def _update_mask(self) -> bool:
        """Make the window only as big as what it shows (``window_mask``),
        whenever its size, side or tail changes. All in window coordinates,
        so a window that only moved keeps its mask. Returns whether any of
        them changed (and so what is drawn)."""
        key = (self.size(), self._plan, self._origin().toTuple(), self.tail())
        if key == self._mask_key:
            return False
        self._mask_key = key
        self._mask_stale = True
        if self._moving():
            # The whole window while the page moves: the settled mask is
            # worked out when it is next needed (the motion's end), not in
            # the same moment as the window appearing and its first paint.
            self.setMask(self._motion_mask())
        else:
            self.setMask(self._settled())
        return True

    def _settled(self) -> QRegion:
        """The settled mask (``window_mask``), worked out again only if what
        it covers changed since."""
        if self._mask_stale:
            self._settled_mask = self.window_mask()
            self._mask_stale = False
        return self._settled_mask

    def window_mask(self) -> QRegion:
        """Where the window is, in window coordinates: every logical pixel
        the page, the page beneath it, the bookmark and the tail touch. The
        art box's part is kept per plan; only the tail's patch is worked out
        again when it moves. Whole logical pixels: Qt scales the mask to the
        screen's pixels."""
        o = self._origin()
        mask = _art_mask(self._plan).translated(o.toPoint())
        patch = self.tail_patch()
        paths = [x.translated(o) for x in silhouette(self._plan, self._tail_in_art())]
        keep = _raster(paths, patch, grow=MASK_GROW)
        self.mask_builds += 1
        mask = mask.united(_region(keep).translated(patch.topLeft()))
        return mask.intersected(QRegion(self.rect()))

    def _motion_mask(self) -> QRegion:
        """While the page grows out of the tail or folds back into it (at
        most ``ENTER_MS``), the whole window: the shrunken and overshooting
        frames cross the room beside the tail and the far side's room,
        which the settled mask leaves out. The window itself never covers
        Moyena's click area."""
        return QRegion(self.rect())

    def _moving(self) -> bool:
        """The page changes shape (not only its opacity) right now."""
        busy = self._entering or self._exiting or self._swapping
        return busy and self._motion is not bm.Motion.REDUCED

    def set_window_mode(self, mode: str) -> None:
        self._mode = mode
        flags = bubble_flags(mode)
        if flags != self.windowFlags():
            # New flags hide the window (and hideEvent ends a running motion).
            # Only a bubble that is really showing comes back; one on its way
            # out stays gone.
            shown = self.shown
            self.setWindowFlags(flags)
            if shown:
                self.show()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if _native_macos_window():
            # Window properties only: never ordered front or made key. The
            # style mask first, as changing it may reset other properties.
            win = int(self.winId())
            make_non_activating(win)
            float_above_all_spaces(win, self._mode)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._warm_timer.stop()  # the app is quitting: no warm-up after that
        self._warm_steps = []
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        # However it was hidden (dismissed, closed, the app quitting), nothing
        # keeps running for it.
        self._anim.stop()
        self._press_anim.stop()
        self._handoff.stop()
        self._prep_timer.stop()
        self._pending = None
        self._exiting = self._swapping = self._entering = False
        self._look = bm.SETTLED
        self._pressed = None
        self._press = bm.RELEASED
        if self._mask_stale or not self._settled_mask.isEmpty():
            self.setMask(self._settled())
        self._forget_words()
        super().hideEvent(event)

    def _forget_words(self) -> None:
        """Hidden: nothing it said stays in memory (a line may name an app).
        The layout (sizes only) stays, so the next line still places
        quickly."""
        self.text = ""
        self.lead = ""
        self.display_text = ""
        self.lines = ()
        self._content = replace(self._content, lines=())
        self._hover = None
        # The page's images (window size x pixel ratio squared, ~2 MB on a
        # Retina screen): the next line almost always has another plan or
        # tail, so they would be painted again anyway.
        self._body_img = self._body_key = None
        self._backdrop = self._backdrop_key = None

    # -- theme --------------------------------------------------------------------------

    @property
    def dark(self) -> bool:
        return system_is_dark() if self._dark is None else self._dark

    def set_dark(self, dark: bool | None) -> None:
        """Force the dark (True) or light (False) look; None follows the system."""
        self._dark = dark
        self.update()

    def palette_now(self) -> Palette:
        return palette_for(self._content.tone, self.dark)  # as drawn (a waiting line: later)

    def _on_scheme(self, _scheme: object = None) -> None:
        if self._dark is None and self.isVisible():
            self.update()  # the cache key includes the theme

    # -- motion -------------------------------------------------------------------------

    def _play(self, ms: float) -> None:
        self._anim.stop()
        self._anim.setDuration(max(1, round(ms)))
        self._anim.start()

    def _about_to_enter(self) -> None:
        """The entrance starts right after this placement: the page will
        move, so placing it sets the motion's mask (``_update_mask``)."""
        self._motion = self.motion
        self._entering = self.animate

    def _enter(self, resume: bm.Look | None) -> None:
        self._motion = self.motion
        if not self.animate:
            self._look = bm.SETTLED
            return
        self._entering = True
        self._enter_from = resume
        self._look = bm.enter(0.0, self._motion, resume)
        if self._moving():
            self.setMask(self._motion_mask())
        self._play(bm.enter_ms(self._motion, resume))
        self._prep_timer.start()

    def _prepare_page(self) -> None:
        """The page without its tail (``_body_for``), painted between the
        window appearing and the entrance's first visible frame (which adds
        the tail), so neither moment does all of the painting."""
        if self.isVisible() and self._entering:
            self._body_for(self.devicePixelRatioF())

    def _leave(self) -> None:
        self._pending = None
        self._handoff.stop()
        self._swapping = False
        if not self.isVisible() or self._exiting:
            return
        self._hover = None
        if not self.animate:
            self.hide()
            return
        self._exiting = True
        self._fold()

    def _fold(self) -> None:
        self._entering = False
        self.setMask(self._motion_mask() if self._moving() else self._settled())
        self._leave_from = self._look
        self._play(bm.leave_ms(self._motion, self._look))

    def _swap(self) -> None:
        """The press has been seen: the question folds away, then the
        waiting line comes out of the tail."""
        if self._pending is None or not self.isVisible():
            return
        self._swapping = True
        self._hover = None
        self._fold()

    def _on_tick(self, value: object) -> None:
        u = float(value) if isinstance(value, (int, float)) else 1.0
        t = u * self._anim.duration()
        if self._exiting or self._swapping:
            self._look = bm.leave(t, self._motion, self._leave_from)
        elif self._entering:
            self._look = bm.enter(t, self._motion, self._enter_from)
        self.update()

    def _on_anim_finished(self) -> None:
        if self._exiting:
            self.hide()  # hideEvent resets the rest
            return
        if self._swapping:
            self._swapping = False
            pending, self._pending = self._pending, None
            if pending is not None:
                self._set_content(pending.content)
                self._about_to_enter()
                self.follow(pending.anchor, pending.areas, pending.clear)
                self._enter(None)
            return
        self._entering = False
        self._look = bm.SETTLED
        self.setMask(self._settled())
        self.update()

    def _on_press_tick(self, value: object) -> None:
        u = float(value) if isinstance(value, (int, float)) else 1.0
        self._press = bm.press(u * self._press_anim.duration(), self._motion_now())
        self.update()

    def _on_press_finished(self) -> None:
        self._press = bm.RELEASED
        self.update()

    def _motion_now(self) -> bm.Motion:
        return self.motion if self.animate else bm.Motion.REDUCED

    def finish_motion(self) -> None:
        """Jump to the end of whatever is running (tests, demo): a waiting
        line is shown and its entrance finished too."""
        for _ in range(6):
            if self._handoff.isActive():
                self._handoff.stop()
                self._swap()
            if self._press_anim.state() is QAbstractAnimation.State.Running:
                self._press_anim.setCurrentTime(self._press_anim.duration())
            if self._anim.state() is QAbstractAnimation.State.Running:
                self._anim.setCurrentTime(self._anim.duration())
            if not self.animating:
                return

    # -- warm-up ------------------------------------------------------------------------

    def prewarm_soon(self, delay_ms: int = WARM_DELAY_MS) -> None:
        """Once per bubble, ``delay_ms`` after start-up: do ahead of time the
        work a first bubble would otherwise do in the moment it appears
        (the native window, the fonts' metrics, the first page and mask
        painted), so that moment does not hold up the
        character's frames. Small steps, one per turn of the event loop,
        within ``WARM_BUDGET_MS`` in all; nothing is kept but what Qt and
        the window system cache themselves, and nothing is shown. Skipped
        if a bubble shows first (it does the work itself then)."""
        if self._warm_started:
            return
        self._warm_started = True
        self._warm_steps = list(WARM_STEPS)
        self._warm_timer.start(max(0, delay_ms))

    @property
    def warming(self) -> bool:
        return self._warm_timer.isActive()

    def _warm_step(self) -> None:
        if not self._warm_steps:
            return
        if self.isVisible():
            self._warm_steps = []  # too late: a bubble is doing the work itself
            self._warm_content = None
            return
        step = self._warm_steps.pop(0)
        t0 = time.perf_counter()
        try:
            self._warm(step)
        except Exception:  # never let a warm-up break the app
            log.exception("Bubble warm-up step %s failed", step)
            self._warm_steps = []
        self.warmed[step] = (time.perf_counter() - t0) * 1000.0
        if sum(self.warmed.values()) >= WARM_BUDGET_MS:
            self._warm_steps = []  # time is up (a slow machine): never retried
        if self._warm_steps:
            self._warm_timer.start(0)  # the next step, on the next turn of the loop
        else:
            self._warm_content = None
            log.debug("Bubble warmed up: %s", self.warmed)

    def _warm(self, step: str) -> None:
        """One step of the warm-up (``WARM_STEPS``)."""
        fonts = {"message": self._font, "lead": self._lead_font, "label": self._chip_font}
        kind, _, which = step.partition(":")
        if kind == "window":
            # The native window, created but not shown: never ordered front,
            # made key or activating (only showing it could do that).
            self.winId()
        elif kind == "metrics":
            QFontMetricsF(fonts[which]).horizontalAdvance(WARM_GLYPHS)
        elif kind == "lettering":
            self._warm_content = self._compose(
                WARM_TEXT, WARM_LEAD, WARM_REPLIES, BubbleTone.CHECK_IN
            )
        elif kind == "page":
            self._warm_paint()
        elif kind == "mask" and self._warm_content is not None:
            p = self._warm_content.plan
            _region(_raster(silhouette(p), QRect(0, 0, *p.size), grow=MASK_GROW))

    def _warm_paint(self) -> None:
        """Paint the sample page with its tail, and its answers' plates and
        icons, into a throwaway image at the screen's pixel ratio: what Qt
        sets up the first time it paints these (paths, gradients). No text:
        how Core Text renders a glyph can depend on what it rendered before,
        so the bubble's text is first drawn where it always was."""
        content = self._warm_content
        if content is None:
            return
        screen = self.screen() or QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen is not None else 1.0
        p_ = content.plan
        w, h = p_.size
        img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        pal = palette_for(content.tone, self.dark)
        x, y, pw, ph = p_.page
        root = (x + pw, y + ph * 0.6)
        tail = Tail(root, (w - 1.0, root[1] + CURL), (1.0, 0.0)).path()
        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            paint_page(painter, p_, self.dark, tail)
            for i, ((reply, _), box) in enumerate(zip(content.replies, p_.answers, strict=True)):
                r = QRectF(*box)
                paint_plate(painter, r, pal, primary=i == 0, hover=False, tint=0, glow=0, depth=0)
                paint_icon(painter, reply, r.center(), pal.accent)
        finally:
            painter.end()

    # -- painting -------------------------------------------------------------------------

    def _body_for(self, dpr: float) -> QImage:
        """The page without its tail, for the art box, at ``dpr``: painted
        once per plan (size, kind, side), theme and pixel ratio."""
        key = (self._plan, self.dark, dpr)
        if self._body_img is not None and key == self._body_key:
            return self._body_img
        w, h = self._plan.size
        img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        try:
            paint_page(p, self._plan, self.dark)
        finally:
            p.end()
        self._body_img, self._body_key = img, key
        self.backdrop_renders += 1
        return img

    def _backdrop_for(self, dpr: float) -> QPixmap:
        """The page and its tail, reused for every paint: the art box's
        cached image, and the tail added by painting again only the patch
        of the page around it."""
        body = self._body_for(dpr)
        tail = self.tail()
        o = self._origin()
        key = (self._body_key, self.size(), o.toTuple(), tail, self._side())
        if self._backdrop is not None and key == self._backdrop_key:
            return self._backdrop
        pix = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        patch = self.tail_patch()
        p = QPainter(pix)
        try:
            p.drawImage(o, body)
            p.setClipRect(patch)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            p.fillRect(patch, Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.translate(o)
            paint_page(p, self._plan, self.dark, self._tail_in_art())
        finally:
            p.end()
        self._backdrop, self._backdrop_key = pix, key
        self.tail_renders += 1
        return pix

    def chip_rect(self, index: int) -> QRectF:
        """An answer as drawn now (pressed or not), in window coordinates."""
        r = self.chips[index].rect.translated(self._origin())
        if index != self._pressed or self._press == bm.RELEASED:
            return r
        sx, sy = self._press.scale()
        c = r.center() + QPointF(0.0, self._press.offset())
        w, h = r.width() * sx, r.height() * sy
        return QRectF(c.x() - w / 2.0, c.y() - h / 2.0, w, h)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        self.paints += 1
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            self.paint_into(painter, painter.device().devicePixelRatioF())
        finally:
            painter.end()

    def paint_into(self, painter: QPainter, dpr: float) -> None:
        """One frame: the backdrop, the answers and the text, under the
        motion's look (scaled about the tail's tip, the width ahead of the
        height while it unfolds)."""
        look = self._look
        if look.opacity <= 0.0:
            # Nothing shows (an entrance's very first frame): the page is
            # painted for the next one, not in the moment the window appears.
            return
        backdrop = self._backdrop_for(dpr)
        if look != bm.SETTLED:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.setOpacity(look.opacity)
            o = self.grow_from()
            painter.translate(o)
            painter.scale(look.grow * look.squash, look.grow / look.squash)
            painter.translate(-o)
        painter.drawPixmap(QPointF(0, 0), backdrop)
        self._paint_content(painter, look)

    def _paint_content(self, painter: QPainter, look: bm.Look) -> None:
        pal = self.palette_now()
        for i, chip in enumerate(self.chips):
            pressed = i == self._pressed
            press = self._press if pressed else bm.RELEASED
            paint_plate(
                painter,
                self.chip_rect(i),
                pal,
                primary=chip.primary,
                hover=i == self._hover and not pressed,
                tint=press.tint,
                glow=press.glow,
                depth=press.depth,
            )
        if not self._paint_text:
            return
        base = painter.opacity()
        painter.setOpacity(base * look.content)
        tx, ty, tw, _ = self._plan.text
        draw_lines(
            painter,
            self._lettering,
            self.lines,
            QPointF(tx, ty) + self._origin(),
            tw,
            centred=self._plan.centred,
            ink=pal.ink,
            lead_ink=pal.lead,
        )
        for i, chip in enumerate(self.chips):
            at, icon = self._label_at(i)
            ink = self._label_ink(pal, chip)
            paint_icon(painter, chip.reply, icon, ink if chip.primary else pal.accent)
            painter.setFont(self._chip_font)
            painter.setPen(ink)
            painter.drawText(at, chip.label)
        painter.setOpacity(base)

    def _label_at(self, index: int) -> tuple[QPointF, QPointF]:
        """Where an answer's label starts (its baseline) and its icon's centre."""
        r = self.chip_rect(index)
        fm = QFontMetricsF(self._chip_font)
        base_y = r.center().y() + (fm.ascent() - fm.descent()) / 2.0 - 0.5
        icon = QPointF(r.left() + PLATE_PAD + ICON / 2.0, r.center().y())
        return QPointF(r.left() + PLATE_PAD + ICON + ICON_GAP, base_y), icon

    @staticmethod
    def _label_ink(pal: Palette, chip: _Chip) -> QColor:
        return pal.on_accent if chip.primary else pal.label

    def text_runs(self) -> list[Drawn]:
        """Every run of text as drawn when settled (tight boxes, window
        coordinates) with its colour: for contrast checks."""
        pal = self.palette_now()
        tx, ty, tw, _ = self._plan.text
        runs = draw_lines(
            None,
            self._lettering,
            self.lines,
            QPointF(tx, ty) + self._origin(),
            tw,
            centred=self._plan.centred,
            ink=pal.ink,
            lead_ink=pal.lead,
        )
        fm = QFontMetricsF(self._chip_font)
        for i, chip in enumerate(self.chips):
            at, _ = self._label_at(i)
            tight = fm.tightBoundingRect(chip.label).translated(at)
            runs.append(Drawn(tight, self._label_ink(pal, chip), chip.label))
        return runs

    # -- input ---------------------------------------------------------------------------

    def _chip_at(self, at: QPointF) -> int | None:
        for i in range(len(self.chips)):
            if plate_path(self.chip_rect(i)).contains(at):
                return i
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._exiting or self._pending is not None or self._swapping:
            return
        hover = self._chip_at(event.position())
        if hover != self._hover:
            self._hover = hover
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if hover is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() is not Qt.MouseButton.LeftButton:
            event.ignore()
            return
        if self._exiting or self._pending is not None or self._swapping:
            event.accept()
            return  # already gone or already answered, as far as anyone is concerned
        at = event.position()
        index = self._chip_at(at)
        if index is not None:
            event.accept()
            self._press_chip(index)
            self.replied.emit(self.chips[index].reply)
        elif self.contains(at):
            event.accept()
            self.closed.emit()
        else:
            # The page peeking out beneath, or the clear room around it
            # (inside the window's mask): not a click on the bubble.
            event.ignore()

    def _press_chip(self, index: int) -> None:
        """The pressed answer goes into the page and springs back, ringed in
        ink (or, with Reduce Motion, only changes colour). The answer is
        the press."""
        self._pressed = index
        self._pressed_at = time.monotonic()
        self._hover = None
        motion = self._motion_now()
        self._press = bm.press(0.0, motion)
        if self.animate:
            self._press_anim.stop()
            self._press_anim.setDuration(round(bm.press_ms(motion)))
            self._press_anim.start()
        self.update()

    def text_center(self) -> QPointF:
        """The middle of the message, in window coordinates (tests, demo)."""
        tx, ty, tw, th = self._plan.text
        return QPointF(tx + tw / 2.0, ty + th / 2.0) + self._origin()

    def text_rect(self) -> QRectF:
        tx, ty, tw, th = self._plan.text
        return QRectF(tx, ty, tw, th).translated(self._origin())

    def chip_center(self, reply: Reply) -> QPointF | None:
        """Where the answer for ``reply`` is, in window coordinates (tests, demo)."""
        for i, chip in enumerate(self.chips):
            if chip.reply is reply:
                return self.chip_rect(i).center()
        return None

    def page_rect(self) -> QRectF:
        """The front page's box (without the tail), window coordinates."""
        return QRectF(*self._plan.page).translated(self._origin())

    @property
    def message_font(self) -> QFont:
        return self._font

    @property
    def answer_font(self) -> QFont:
        return self._chip_font
