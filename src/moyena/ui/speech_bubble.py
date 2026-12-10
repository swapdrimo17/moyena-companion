"""The speech bubble: a small window beside the character that never takes focus.

A separate frameless, translucent top-level window, so its size does not
depend on the character's window and it can sit wherever there is room
(``moyena.dialogue.placement``). Like the overlay it is a tool window that
does not accept focus and is shown without activating
(``WindowDoesNotAcceptFocus``, ``WA_ShowWithoutActivating``, ``NoFocus``):
showing it, moving it or clicking it never makes Moyena the active app or
takes the keyboard from the user's app. On macOS its NSWindow is also made a
non-activating panel (``moyena.ui.macos.make_non_activating``); that, and
whether a click really leaves the frontmost app alone, can only be confirmed
on a Mac.

Everything is painted here with ``QPainter.drawText``: there is no QLabel,
no rich text, no link activation and no mnemonic, so ``<b>``, ``&`` or a URL
are drawn as the characters they are. The replies are painted buttons
("chips"), hit-tested on press.

Look ("Mochi Cloud", Phase 5C.1 review): a warm ivory body with a soft,
slightly irregular cloud outline, a thin tinted border, a small curved tail
towards Moyena, rounded medium-weight type and compact pastel pills. Each
``BubbleTone`` (greeting, check-in, break offer, acknowledgement) has its own
accent and one tiny decorative mark; the layout is the same for all. A dark
variant follows the system's colour scheme. The body is near-opaque, so the
text keeps its contrast over any desktop.

Cheap: no frame timer. The shadow, body, border and mark are painted once
into a cached pixmap, redrawn only when the size, tail, tone, theme or pixel
ratio changes; a paint is that pixmap plus the text and chips. It repaints
only when its content changes or the pointer moves onto another chip. A
short entrance (fade and a small scale from the tail, ``ENTER_MS``) and exit
(``EXIT_MS``) run on one ``QVariantAnimation`` that stops itself; once
settled nothing runs. One single-shot timer dismisses it after its timeout,
if it has one. The exit is visual only: ``timed_out`` is emitted, and
``shown`` turns False, at the moment the bubble is dismissed, and it takes
no clicks while it fades.
"""

from __future__ import annotations

import logging
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontInfo,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QShowEvent,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from moyena.character.movement import Rect, Size
from moyena.dialogue.catalogue import plain_text
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Placement, Side, place_bubble
from moyena.ui.macos import float_above_all_spaces, make_non_activating
from moyena.ui.overlay import _native_macos_window, window_flags

log = logging.getLogger(__name__)

# Geometry, in logical pixels.
TAIL = 11  # tail height; also the room for the shadow on the tail's side
SIDE = 7  # room for the shadow left and right of the body
EDGE = 8  # room for the shadow (and the mark) on the side away from the tail
RADIUS = 15.0
PAD_X = 13.0
PAD_TOP = 11.0
PAD_BOTTOM = 11.0
TEXT_WIDTH = 204.0  # wrap width for the line
TEXT_PX = 13
CHIP_PX = 12
CHIP_HEIGHT = 22.0
CHIP_PAD = 9.0
CHIP_GAP = 5.0
CHIP_TOP = 8.0  # between the text and the first row of chips
WAVE = 60.0  # length of one puff of the cloud outline
BUMP = 1.7  # how far a puff bulges out
SHADOW_LAYERS = 6
MARK_SCALE = 1.25
SENTENCE_ENDS = frozenset(".?!\u2026")

# Motion: short, and only around a change. Nothing runs once settled.
ENTER_MS = 190
EXIT_MS = 150
ENTER_SCALE = 0.92  # the bubble grows from the tail's tip

# The system's rounded design first; none is bundled. On a Mac without "SF
# Pro Rounded" installed, ".SF NS Rounded" is the system's own rounded face
# (only reachable by that hidden name, if Qt resolves it); otherwise the
# system font is used, at medium weight.
ROUNDED_FAMILIES: tuple[str, ...] = ("SF Pro Rounded", "Nunito", "Varela Round", "Quicksand")
_HIDDEN_MAC_FAMILIES: tuple[str, ...] = (".SF NS Rounded",)


class BubbleTone(Enum):
    """What the bubble is saying; picks the accent and the mark."""

    GREETING = "greeting"
    CHECK_IN = "check_in"
    BREAK = "break"
    ACK = "ack"


@dataclass(frozen=True, slots=True)
class BubblePalette:
    body_top: QColor
    body_bottom: QColor
    border: QColor
    ink: QColor  # the message
    shadow: QColor  # one layer of the stacked shadow
    sheen: QColor  # the soft highlight inside the top edge
    chip_fill: QColor
    chip_hover: QColor
    chip_edge: QColor
    chip_ink: QColor
    primary_fill: QColor  # the first reply
    primary_hover: QColor
    primary_ink: QColor
    mark: QColor
    mark_soft: QColor


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


IVORY = _c(255, 251, 242, 250)
MOCHI_NIGHT = _c(39, 44, 42, 248)
_ACCENT = {  # pastel accent per tone (border, body tint, marks)
    BubbleTone.GREETING: _c(236, 204, 110),
    BubbleTone.CHECK_IN: _c(140, 208, 178),
    BubbleTone.BREAK: _c(242, 176, 132),
    BubbleTone.ACK: _c(238, 150, 168),
}
_MARK = {
    BubbleTone.GREETING: (_c(240, 186, 64), _c(126, 204, 172)),  # sparkle
    BubbleTone.CHECK_IN: (_c(104, 180, 124), _c(146, 206, 150)),  # leaf sprout
    BubbleTone.BREAK: (_c(234, 150, 104), _c(196, 170, 150)),  # teacup, steam
    BubbleTone.ACK: (_c(234, 112, 138), _c(246, 178, 192)),  # heart
}


def palette_for(tone: BubbleTone, dark: bool) -> BubblePalette:
    """The colours of one tone, light or dark. The layout never changes."""
    accent = _ACCENT[tone]
    mark, mark_soft = _MARK[tone]
    warm = tone is BubbleTone.BREAK
    if not dark:
        return BubblePalette(
            body_top=IVORY,
            body_bottom=_mix(IVORY, _c(accent.red(), accent.green(), accent.blue(), 250), 0.11),
            border=_mix(_c(226, 214, 196), accent, 0.45),
            ink=_c(54, 46, 40),
            shadow=_c(70, 54, 36, 12),
            sheen=_c(255, 255, 255, 170),
            chip_fill=_c(253, 236, 222) if warm else _c(226, 244, 235),
            chip_hover=_c(248, 214, 190) if warm else _c(198, 233, 216),
            chip_edge=_c(236, 200, 172) if warm else _c(178, 218, 198),
            chip_ink=_c(66, 50, 40) if warm else _c(36, 70, 56),
            primary_fill=_c(46, 117, 86),
            primary_hover=_c(34, 97, 70),
            primary_ink=_c(255, 255, 250),
            mark=mark,
            mark_soft=mark_soft,
        )
    return BubblePalette(
        body_top=MOCHI_NIGHT,
        body_bottom=_mix(MOCHI_NIGHT, _c(accent.red(), accent.green(), accent.blue(), 248), 0.10),
        border=_c(accent.red(), accent.green(), accent.blue(), 120),
        ink=_c(247, 242, 232),
        shadow=_c(0, 0, 0, 13),
        sheen=_c(255, 255, 255, 26),
        chip_fill=_c(78, 64, 56) if warm else _c(56, 72, 66),
        chip_hover=_c(100, 80, 68) if warm else _c(72, 96, 86),
        chip_edge=_c(accent.red(), accent.green(), accent.blue(), 90),
        chip_ink=_c(250, 238, 226) if warm else _c(232, 244, 236),
        primary_fill=_c(150, 214, 186),
        primary_hover=_c(176, 230, 206),
        primary_ink=_c(18, 46, 34),
        mark=mark,
        mark_soft=mark_soft,
    )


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


def rounded_font(px: int, weight: QFont.Weight) -> QFont:
    """A rounded system face if there is one, else the default; never bundled."""
    font = QFont()
    default = font.family()
    installed = set(QFontDatabase.families())
    families = [f for f in ROUNDED_FAMILIES if f in installed]
    if sys.platform == "darwin":
        families[1:1] = _HIDDEN_MAC_FAMILIES
    font.setFamilies([*families, default])
    font.setPixelSize(px)
    font.setWeight(weight)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


def bubble_flags(mode: str = "always_visible") -> Qt.WindowType:
    """The overlay's window flags (tool window, frameless, no focus, on top)."""
    return window_flags(mode)


@dataclass(frozen=True, slots=True)
class _Chip:
    reply: Reply
    label: str
    rect: QRectF  # in body coordinates (the body's top-left is 0, 0)
    primary: bool = False


# -- the outline ------------------------------------------------------------------------

# Bump lengths, relative: a fixed, slightly uneven rhythm (no randomness, so
# the same bubble always has the same outline).
_RHYTHM = (1.0, 0.84, 1.12, 0.93, 1.06, 0.88)


def _bumps(path: QPainterPath, a: QPointF, b: QPointF, out: QPointF, phase: int) -> None:
    """Gentle outward bumps along the straight edge from ``a`` to ``b``."""
    length = math.hypot(b.x() - a.x(), b.y() - a.y())
    if length < 1:
        path.lineTo(b)
        return
    n = max(1, round(length / WAVE))
    weights = [_RHYTHM[(phase + i) % len(_RHYTHM)] for i in range(n)]
    dx, dy = b.x() - a.x(), b.y() - a.y()
    total = sum(weights)
    t = 0.0
    for w in weights:
        t0, t = t, t + w / total
        # A cubic puff: its peak is BUMP out, its ends meet the next puff in
        # a soft, shallow dip.
        k, lift = (t - t0) * 0.22, BUMP * 4 / 3
        c1, c2 = t0 + k, t - k
        path.cubicTo(
            QPointF(a.x() + dx * c1 + out.x() * lift, a.y() + dy * c1 + out.y() * lift),
            QPointF(a.x() + dx * c2 + out.x() * lift, a.y() + dy * c2 + out.y() * lift),
            QPointF(a.x() + dx * t, a.y() + dy * t),
        )


def cloud_path(width: float, height: float, tail_x: float | None, tip_x: float) -> QPainterPath:
    """The body's outline with the tail on its bottom edge, body at (0, 0).
    ``tail_x``: where the tail's base is centred (None: no tail); ``tip_x``:
    where its tip points (towards the character)."""
    w, h = width, height
    r = min(RADIUS, h / 2 - 1, w / 2 - 1)
    # Slightly different corners: soft, a little uneven, like a mochi.
    rtl, rtr, rbr, rbl = r, r * 0.88, r, r * 0.82
    path = QPainterPath()
    path.moveTo(QPointF(rtl, 0))
    _bumps(path, QPointF(rtl, 0), QPointF(w - rtr, 0), QPointF(0, -1), 0)
    path.arcTo(QRectF(w - 2 * rtr, 0, 2 * rtr, 2 * rtr), 90, -90)
    _bumps(path, QPointF(w, rtr), QPointF(w, h - rbr), QPointF(1, 0), 2)
    path.arcTo(QRectF(w - 2 * rbr, h - 2 * rbr, 2 * rbr, 2 * rbr), 0, -90)
    if tail_x is None:
        _bumps(path, QPointF(w - rbr, h), QPointF(rbl, h), QPointF(0, 1), 3)
    else:
        half = 7.5
        right, left = QPointF(tail_x + half, h), QPointF(tail_x - half, h)
        tip = QPointF(tip_x, h + TAIL - 0.5)
        _bumps(path, QPointF(w - rbr, h), right, QPointF(0, 1), 3)
        # A small curved tail: concave sides, a softly rounded tip.
        path.cubicTo(
            QPointF(right.x() - 1.0, h + TAIL * 0.45),
            QPointF(tip.x() + (tip.x() - tail_x) * 0.1 + 2.2, tip.y() - 2.6),
            QPointF(tip.x() + 0.6, tip.y() - 0.2),
        )
        path.quadTo(QPointF(tip.x() - 0.2, tip.y() + 0.5), QPointF(tip.x() - 1.0, tip.y() - 0.6))
        path.cubicTo(
            QPointF(tip.x() - 2.8, tip.y() - 3.4),
            QPointF(left.x() + 1.6, h + TAIL * 0.35),
            left,
        )
        _bumps(path, left, QPointF(rbl, h), QPointF(0, 1), 1)
    path.arcTo(QRectF(0, h - 2 * rbl, 2 * rbl, 2 * rbl), 270, -90)
    _bumps(path, QPointF(0, h - rbl), QPointF(0, rtl), QPointF(-1, 0), 4)
    path.arcTo(QRectF(0, 0, 2 * rtl, 2 * rtl), 180, -90)
    path.closeSubpath()
    return path


# -- the marks --------------------------------------------------------------------------


def _star(c: QPointF, s: float) -> QPainterPath:
    p = QPainterPath()
    k = s * 0.22
    p.moveTo(c.x(), c.y() - s)
    p.quadTo(c.x() + k, c.y() - k, c.x() + s, c.y())
    p.quadTo(c.x() + k, c.y() + k, c.x(), c.y() + s)
    p.quadTo(c.x() - k, c.y() + k, c.x() - s, c.y())
    p.quadTo(c.x() - k, c.y() - k, c.x(), c.y() - s)
    return p


def _leaf(base: QPointF, angle: float, length: float, width: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(0, 0)
    p.quadTo(length * 0.45, -width, length, 0)
    p.quadTo(length * 0.55, width * 0.8, 0, 0)
    t = QTransform()
    t.translate(base.x(), base.y())
    t.rotate(angle)
    return t.map(p)


def _heart(c: QPointF, s: float) -> QPainterPath:
    p = QPainterPath()
    x, y = c.x(), c.y()
    p.moveTo(x, y + s * 0.62)
    p.cubicTo(x - s * 1.15, y - s * 0.05, x - s * 0.62, y - s * 0.98, x, y - s * 0.42)
    p.cubicTo(x + s * 0.62, y - s * 0.98, x + s * 1.15, y - s * 0.05, x, y + s * 0.62)
    return p


def _sparkle(p: QPainter, at: QPointF, pal: BubblePalette) -> None:
    p.setBrush(pal.mark)
    p.drawPath(_star(at, 5.2))
    p.setBrush(pal.mark_soft)
    p.drawPath(_star(QPointF(at.x() - 7.5, at.y() + 3.5), 2.4))
    p.drawEllipse(QPointF(at.x() + 5.5, at.y() + 5.0), 1.1, 1.1)


def _sprout(p: QPainter, at: QPointF, pal: BubblePalette) -> None:
    stem = QPen(pal.mark, 1.2)
    stem.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(stem)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = QPainterPath(QPointF(at.x(), at.y() + 5.5))
    s.quadTo(at.x() - 0.4, at.y() + 2, at.x() + 0.2, at.y() - 0.5)
    p.drawPath(s)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.mark_soft)
    p.drawPath(_leaf(QPointF(at.x() + 0.2, at.y() - 0.3), -38, 8.0, 3.2))
    p.setBrush(pal.mark)
    p.drawPath(_leaf(QPointF(at.x() + 0.1, at.y() + 0.4), -152, 6.4, 2.8))


def _teacup(p: QPainter, at: QPointF, pal: BubblePalette) -> None:
    x, y = at.x(), at.y() + 1.5
    cup = QPainterPath()
    cup.moveTo(x - 4.6, y - 1.6)
    cup.lineTo(x + 4.6, y - 1.6)
    cup.cubicTo(x + 4.6, y + 2.6, x + 2.6, y + 4.2, x, y + 4.2)
    cup.cubicTo(x - 2.6, y + 4.2, x - 4.6, y + 2.6, x - 4.6, y - 1.6)
    p.setBrush(pal.mark)
    p.drawPath(cup)
    p.setPen(QPen(pal.mark, 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(x + 5.2, y + 0.6), 1.7, 1.6)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.mark_soft)
    p.drawRoundedRect(QRectF(x - 6.2, y + 4.4, 12.4, 1.6), 0.8, 0.8)
    steam = QPen(pal.mark_soft, 1.0)
    steam.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(steam)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for dx in (-1.6, 1.6):
        s = QPainterPath(QPointF(x + dx, y - 3.0))
        s.cubicTo(x + dx - 1.4, y - 4.6, x + dx + 1.4, y - 5.6, x + dx, y - 7.4)
        p.drawPath(s)


def _hearts(p: QPainter, at: QPointF, pal: BubblePalette) -> None:
    p.setBrush(pal.mark)
    p.drawPath(_heart(at, 4.6))
    p.setBrush(pal.mark_soft)
    p.drawPath(_heart(QPointF(at.x() - 7.0, at.y() + 4.0), 2.2))


_MARKS = {
    BubbleTone.GREETING: _sparkle,
    BubbleTone.CHECK_IN: _sprout,
    BubbleTone.BREAK: _teacup,
    BubbleTone.ACK: _hearts,
}


def paint_mark(p: QPainter, tone: BubbleTone, at: QPointF, pal: BubblePalette) -> None:
    """The tone's small decorative mark, centred near ``at`` (about 14 px):
    a sparkle (greeting), a sprout (check-in), a teacup (break offer) or a
    heart (acknowledgement)."""
    p.save()
    try:
        p.translate(at)
        p.scale(MARK_SCALE, MARK_SCALE)
        p.translate(-at)
        p.setPen(Qt.PenStyle.NoPen)
        _MARKS[tone](p, at, pal)
    finally:
        p.restore()


# -- the window ---------------------------------------------------------------------------


class SpeechBubble(QWidget):
    """Shows one plain-text line and, optionally, reply chips.

    Signals:
        replied(Reply): a chip was clicked
        closed(): the bubble's text was clicked (close it)
        timed_out(): it was dismissed by its own timeout (ignored, not a "no")
    """

    replied = Signal(object)
    closed = Signal()
    timed_out = Signal()

    def __init__(self, window_mode: str = "always_visible", *, animate: bool = True) -> None:
        super().__init__(None)
        self._mode = window_mode
        self.setWindowTitle("Moyena")
        self.setWindowFlags(bubble_flags(window_mode))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)  # hover on chips; repaints only on change
        self._font = rounded_font(TEXT_PX, QFont.Weight.Medium)
        self._chip_font = rounded_font(CHIP_PX, QFont.Weight.DemiBold)
        self.text = ""
        self.display_text = ""  # the text with its chosen line break
        self.tone = BubbleTone.CHECK_IN
        self.chips: tuple[_Chip, ...] = ()
        self._text_rect = QRectF()
        self._body = QRectF()
        self.placement: Placement | None = None
        self._hover: int | None = None
        self._dark: bool | None = None  # None: follow the system
        self._backdrop: QPixmap | None = None
        self._backdrop_key: tuple[object, ...] | None = None
        self.backdrop_renders = 0  # how often the cached backdrop was redrawn
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self.animate = animate
        self._progress = 1.0  # 0: invisible and small, 1: settled
        self._exiting = False
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_progress)
        self._anim.finished.connect(self._on_anim_finished)
        if QGuiApplication.instance() is not None:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_scheme)

    # -- content ---------------------------------------------------------------

    def present(
        self,
        text: str,
        replies: Sequence[tuple[Reply, str]] = (),
        *,
        anchor: Rect,
        areas: Sequence[Rect],
        timeout: float | None = None,
        tone: BubbleTone = BubbleTone.CHECK_IN,
    ) -> None:
        """Show ``text`` (plain) with reply chips beside ``anchor`` (the
        character's body, global coordinates), in the look of ``tone``.
        ``timeout`` seconds later it hides by itself (None: it stays until
        told to hide)."""
        self.text = plain_text(text)
        self.tone = tone
        self._layout([(r, plain_text(label, 24)) for r, label in replies])
        self._hover = None
        entering = not self.isVisible() or self._exiting
        self._exiting = False
        self.follow(anchor, areas)
        self.update()
        if entering:
            self._start(enter=True)
        if not self.isVisible():
            self.show()  # WA_ShowWithoutActivating: never activates
        if timeout is None:
            self._timer.stop()
        else:
            self._timer.start(max(1, round(timeout * 1000)))

    def dismiss(self) -> None:
        """Hide now (no signal). With animation on, it fades out first, but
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
        return self._anim.state() is QAbstractAnimation.State.Running

    @property
    def font_family(self) -> str:
        """The face really used for the message (for diagnostics)."""
        return QFontInfo(self._font).family()

    def _on_timeout(self) -> None:
        if self.shown:
            self._leave()
            self.timed_out.emit()

    def _wrap(self) -> QRectF:
        """Choose the text's line breaks; returns its size. Two lines are
        broken where a sentence ends if both halves fit (else as evenly as
        they fit), rather than a long line and a lone word. One line, or more
        than two, is left to Qt's word wrap at ``TEXT_WIDTH``.
        ``display_text`` is ``text`` with the chosen break as a newline."""
        fm = QFontMetricsF(self._font)
        flags = int(Qt.TextFlag.TextWordWrap)
        self.display_text = self.text
        wrapped = fm.boundingRect(QRectF(0, 0, TEXT_WIDTH, 10_000), flags, self.text)
        two_lines = 1.5 * fm.lineSpacing() < wrapped.height() < 2.5 * fm.lineSpacing()
        words = self.text.split(" ")
        if not two_lines or len(words) < 2:
            return wrapped
        options: list[tuple[bool, float, float, int]] = []
        for i in range(1, len(words)):
            first = fm.horizontalAdvance(" ".join(words[:i]))
            second = fm.horizontalAdvance(" ".join(words[i:]))
            if max(first, second) <= TEXT_WIDTH:
                ends_sentence = words[i - 1][-1:] in SENTENCE_ENDS
                options.append((not ends_sentence, abs(first - second), max(first, second), i))
        if not options:
            return wrapped
        _, _, width, i = min(options)
        self.display_text = " ".join(words[:i]) + "\n" + " ".join(words[i:])
        return fm.boundingRect(QRectF(0, 0, width + 1, 10_000), flags, self.display_text)

    def _layout(self, replies: Sequence[tuple[Reply, str]]) -> None:
        text = self._wrap()
        width = max(text.width(), 64.0)
        cm = QFontMetricsF(self._chip_font)
        rows: list[list[tuple[Reply, str, float]]] = [[]]
        row_w = 0.0
        for reply, label in replies:
            w = float(math.ceil(cm.horizontalAdvance(label) + 2 * CHIP_PAD))
            if rows[-1] and row_w + CHIP_GAP + w > max(TEXT_WIDTH, width):
                rows.append([])
                row_w = 0.0
            row_w += (CHIP_GAP if rows[-1] else 0.0) + w
            rows[-1].append((reply, label, w))
            width = max(width, row_w)
        chips: list[_Chip] = []
        y = PAD_TOP + text.height()
        for n, row in enumerate(r for r in rows if r):
            y += CHIP_TOP if n == 0 else CHIP_GAP
            x = PAD_X
            for reply, label, w in row:
                chips.append(_Chip(reply, label, QRectF(x, y, w, CHIP_HEIGHT), not chips))
                x += w + CHIP_GAP
            y += CHIP_HEIGHT
        self.chips = tuple(chips)
        # Drawn at its own (balanced) width, even when the chips are wider.
        self._text_rect = QRectF(PAD_X, PAD_TOP, math.ceil(text.width()) + 1, text.height())
        self._body = QRectF(0, 0, math.ceil(width + 2 * PAD_X), math.ceil(y + PAD_BOTTOM))
        self.setFixedSize(
            round(self._body.width()) + 2 * SIDE,
            round(self._body.height()) + EDGE + TAIL,
        )

    # -- placement ----------------------------------------------------------------

    def follow(self, anchor: Rect, areas: Sequence[Rect]) -> None:
        """Re-place beside the character (it moved, rolled or was dropped).
        A bubble on its way out stays where it is."""
        if self._exiting:
            return
        size = Size(self.width(), self.height())
        placement = place_bubble(anchor, size, areas)
        changed = self.placement is None or (placement.side, placement.tail_x) != (
            self.placement.side,
            self.placement.tail_x,
        )
        self.placement = placement
        if (self.x(), self.y()) != (placement.position.x, placement.position.y):
            self.move(placement.position.x, placement.position.y)
        if changed:
            self.update()

    def _below(self) -> bool:
        return self.placement is not None and self.placement.side is Side.BELOW

    def _body_rect(self) -> QRectF:
        """The body (without tail) in window coordinates."""
        return self._body.translated(SIDE, TAIL if self._below() else EDGE)

    def _tail(self) -> tuple[float, float]:
        """(base centre, tip) of the tail, in body x coordinates."""
        w = self._body.width()
        p = self.placement
        tip = (p.tail_x - SIDE) if p is not None else w / 2
        tip = min(max(tip, 10.0), w - 10.0)
        lean = 3.5 if tip > w / 2 else -3.5  # the tip leans out, towards Moyena
        base = min(max(tip - lean, RADIUS + 8), w - RADIUS - 8)
        return base, tip

    def tail_tip(self) -> QPointF:
        """Where the tail points, in window coordinates."""
        body = self._body_rect()
        _, tip = self._tail()
        y = body.top() - TAIL + 0.5 if self._below() else body.bottom() + TAIL - 0.5
        return QPointF(body.left() + tip, y)

    def set_window_mode(self, mode: str) -> None:
        self._mode = mode
        flags = bubble_flags(mode)
        if flags != self.windowFlags():
            shown = self.isVisible()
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

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        # However it was hidden (dismissed, closed, the app quitting), nothing
        # keeps running for it.
        self._anim.stop()
        self._exiting = False
        self._progress = 1.0
        super().hideEvent(event)

    # -- theme ----------------------------------------------------------------------

    @property
    def dark(self) -> bool:
        return system_is_dark() if self._dark is None else self._dark

    def set_dark(self, dark: bool | None) -> None:
        """Force the dark (True) or light (False) look; None follows the system."""
        self._dark = dark
        self.update()

    def palette_now(self) -> BubblePalette:
        return palette_for(self.tone, self.dark)

    def _on_scheme(self, _scheme: object = None) -> None:
        if self._dark is None and self.isVisible():
            self.update()  # the cache key includes the theme

    # -- motion ---------------------------------------------------------------------

    def _start(self, *, enter: bool) -> None:
        if not self.animate:
            self._progress = 1.0
            return
        self._anim.stop()
        # From where a running fade is (a line brought back mid-exit), or
        # from nothing when the window is not up yet.
        start = self._progress if self.isVisible() else 0.0
        end = 1.0 if enter else 0.0
        span = abs(end - start)
        total = ENTER_MS if enter else EXIT_MS
        self._anim.setStartValue(start)
        self._anim.setEndValue(end)
        self._anim.setDuration(max(1, round(total * span)))
        self._anim.setEasingCurve(
            QEasingCurve.Type.OutCubic if enter else QEasingCurve.Type.InCubic
        )
        self._progress = start
        self._anim.start()

    def _leave(self) -> None:
        if not self.isVisible() or self._exiting:
            return
        self._hover = None
        if not self.animate:
            self.hide()
            return
        self._exiting = True
        self._start(enter=False)

    def _on_progress(self, value: object) -> None:
        self._progress = float(value) if isinstance(value, (int, float)) else 1.0
        self.update()

    def _on_anim_finished(self) -> None:
        if self._exiting:
            self.hide()  # hideEvent resets the state
        else:
            self._progress = 1.0
            self.update()

    def finish_motion(self) -> None:
        """Jump to the end of a running entrance or exit (tests, demo)."""
        if self.animating:
            self._anim.setCurrentTime(self._anim.duration())

    # -- painting -------------------------------------------------------------------

    def _backdrop_for(self, dpr: float) -> QPixmap:
        """Shadow, body, border and mark, drawn once per size, tail, tone,
        theme and pixel ratio, and reused for every paint after that."""
        base, tip = self._tail()
        key = (self.size(), self._below(), base, tip, self.tone, self.dark, dpr)
        if self._backdrop is not None and key == self._backdrop_key:
            return self._backdrop
        pix = QPixmap(QSize(round(self.width() * dpr), round(self.height() * dpr)))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_backdrop(p, base, tip)
        finally:
            p.end()
        self._backdrop, self._backdrop_key = pix, key
        self.backdrop_renders += 1
        return pix

    def outline(self) -> QPainterPath:
        """The bubble's outline (body and tail), in window coordinates."""
        body = self._body_rect()
        base, tip = self._tail()
        path = cloud_path(body.width(), body.height(), base, tip)
        t = QTransform()
        if self._below():  # mirrored: the tail on the top edge
            t.translate(body.left(), body.top())
            t.scale(1, -1)
            t.translate(0, -body.height())
        else:
            t.translate(body.left(), body.top())
        return t.map(path)

    def _paint_backdrop(self, p: QPainter, base: float, tip: float) -> None:
        pal = self.palette_now()
        body = self._body_rect()
        path = self.outline()
        # Soft shadow: stacked translucent strokes, wider ones fainter by
        # overlap, slightly below. Never blurred per paint: drawn once here.
        outside = QPainterPath()
        outside.addRect(QRectF(self.rect()))
        outside = outside.subtracted(path)
        p.save()
        p.setClipPath(outside)
        shadow = path.translated(0, 1.6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(SHADOW_LAYERS, 0, -1):
            pen = QPen(pal.shadow, i * 1.6)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPath(shadow)
        p.restore()
        # The body: ivory (or night), a faint tint of the tone towards the bottom.
        g = QLinearGradient(body.topLeft(), body.bottomLeft())
        g.setColorAt(0.0, pal.body_top)
        g.setColorAt(1.0, pal.body_bottom)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawPath(path)
        # A soft highlight just inside the top edge.
        p.save()
        p.setClipRect(QRectF(body.left(), body.top(), body.width(), body.height() * 0.45))
        p.setPen(QPen(pal.sheen, 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path.translated(0, 1.1))
        p.restore()
        border = QPen(pal.border, 1.0)
        border.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        paint_mark(p, self.tone, QPointF(body.right() - 21.0, body.top() + 1.0), pal)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            dpr = painter.device().devicePixelRatioF()
            backdrop = self._backdrop_for(dpr)
            if self._progress < 1.0:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.setOpacity(max(0.0, self._progress))
                s = ENTER_SCALE + (1.0 - ENTER_SCALE) * self._progress
                tip = self.tail_tip()
                painter.translate(tip)
                painter.scale(s, s)
                painter.translate(-tip)
            painter.drawPixmap(QPointF(0, 0), backdrop)
            self._paint_content(painter)
        finally:
            painter.end()

    def _paint_content(self, painter: QPainter) -> None:
        pal = self.palette_now()
        origin = self._body_rect().topLeft()
        painter.setPen(pal.ink)
        painter.setFont(self._font)
        text = self._text_rect.translated(origin)
        painter.drawText(text, int(Qt.TextFlag.TextWordWrap), self.display_text)
        painter.setFont(self._chip_font)
        for i, chip in enumerate(self.chips):
            r = chip.rect.translated(origin)
            hover = i == self._hover
            radius = CHIP_HEIGHT / 2
            if chip.primary:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(pal.primary_hover if hover else pal.primary_fill)
                painter.drawRoundedRect(r, radius, radius)
                painter.setPen(pal.primary_ink)
            else:
                edge = pal.primary_fill if hover else pal.chip_edge
                painter.setPen(QPen(edge, 1.0))
                painter.setBrush(pal.chip_hover if hover else pal.chip_fill)
                painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
                painter.setPen(pal.chip_ink)
            painter.drawText(r, int(Qt.AlignmentFlag.AlignCenter), chip.label)

    # -- input -------------------------------------------------------------------------

    def _chip_at(self, x: float, y: float) -> int | None:
        origin = self._body_rect().topLeft()
        for i, chip in enumerate(self.chips):
            if chip.rect.translated(origin).contains(QPointF(x, y)):
                return i
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._exiting:
            return
        p = event.position()
        hover = self._chip_at(p.x(), p.y())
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
        event.accept()
        if self._exiting:
            return  # already gone, as far as anyone is concerned
        p = event.position()
        index = self._chip_at(p.x(), p.y())
        if index is not None:
            self.replied.emit(self.chips[index].reply)
        else:
            self.closed.emit()

    def chip_center(self, reply: Reply) -> QPointF | None:
        """Where the chip for ``reply`` is, in window coordinates (tests, demo)."""
        origin = self._body_rect().topLeft()
        for chip in self.chips:
            if chip.reply is reply:
                return chip.rect.translated(origin).center()
        return None
