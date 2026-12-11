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
are drawn as the characters they are. The replies are painted pills
("chips"), hit-tested on press. A press elsewhere on the drawn cloud or
its tail closes the bubble; a press on the faint glow around it is
ignored, so a near miss beside the character is nobody's answer.

The window is only where something shows: its mask (``window_mask``) is
the cloud and tail grown by as far as their glow and drop shadow show
(fainter than 8 of 255 past it). Its clear corners, the dips between the
lobes and the room beside the tail are not part of it, so a click there
goes to the window below (macOS would otherwise give the bubble a click
on any pixel of its window, drawn or not). Whether it really does is a
Mac check. The window also never covers where the character takes clicks:
its body and the room above it that it hops into
(``moyena.dialogue.placement``).

Look ("Mochi Cloud" v3, after the owner's reference art): a puffy
marshmallow cloud (``moyena.ui.bubble_art``) in cream, brightest in the
middle with a warm glow inside its edges, a glossy highlight along its top,
a soft glow around it and a drop shadow under it, and a small curved tail
out of its side towards Moyena. The message is big and ExtraBold in Nunito
(bundled, SIL Open Font License), warm dark brown, on at most two lines
beside the replies. The replies sit on one row as chunky rounded pills, each
with an outline icon: the first one filled olive green with cream text, the
others cream-yellow with a soft olive edge. A label of two or more words
goes on two short lines inside its pill ("Just / browsing", "Take a /
break"), which keeps the bubble narrow. Each ``BubbleTone`` (greeting,
check-in, break offer, acknowledgement) has its own outline-and-fill
illustration (sparkles, a sprout, a steaming teacup, a heart with three tick
marks) and pill tint. With replies the illustration sits top right; without
(greetings and acknowledgements) the cloud is compact and round, the
message on up to three short lines with the illustration below right,
beside the last one. A dark variant (warm charcoal, cream text) follows the
system's colour scheme. The body is near-opaque, so the text keeps its
contrast over any desktop.

Cheap: no frame timer. The glow, body, highlight, border and illustration
are painted once into a cached pixmap, redrawn only when the size, side,
tone, theme or pixel ratio changes; the tail is added to a copy of it by
redrawing just the patch around the tail, so a tail sliding along the edge
(the bubble held at a screen edge while the character moves) is cheap. The
mask is split the same way. A paint is that pixmap plus the text and
pills. It repaints only when its content changes or the pointer moves
onto another pill. A short entrance (fade and a small scale from the
tail's root, which keeps every frame inside the mask, ``ENTER_MS``) and
exit (``EXIT_MS``) run on one ``QVariantAnimation`` that stops itself;
once settled nothing runs. One single-shot timer dismisses it after its
timeout, if it has one. The exit is visual only: ``timed_out`` is emitted,
and ``shown`` turns False, at the moment the bubble is dismissed, and it
takes no clicks while it fades.
"""

from __future__ import annotations

import logging
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from importlib import resources

from PySide6.QtCore import (
    QAbstractAnimation,
    QByteArray,
    QEasingCurve,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBitmap,
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontInfo,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
    QShowEvent,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from moyena.character.movement import Rect, Size
from moyena.dialogue.catalogue import plain_text
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Placement, Side, place_bubble
from moyena.ui.bubble_art import (
    DECORATION,
    ICON,
    Decoration,
    cloud_body,
    has_icon,
    paint_decoration,
    paint_icon,
    tail_base,
    tail_path,
)
from moyena.ui.macos import float_above_all_spaces, make_non_activating
from moyena.ui.overlay import _native_macos_window, window_flags

log = logging.getLogger(__name__)

# Geometry, in logical pixels at 1x.
GLOW = 12  # room for the glow and the drop shadow around the body, on every side
# Room past the tail's tip, to the window's edge. The window stops short of
# the character (``moyena.dialogue.placement``), so this is all the room the
# glow has there: it fades out towards that edge (``GLOW_FADE``).
TAIL_REACH = 5
TAIL_OUT = 7 + TAIL_REACH  # extra room for the tail on its side (placement adds it)
GLOW_FADE = 11.0  # the glow fades in over this far from the window's edge on the tail's side
TAIL_INTO = 11.0  # the tail's base reaches at least this far into the cloud's box
TAIL_DEEPER = 40.0  # and at most this much further, to sit inside the cloud
TAIL_PATCH = 24  # how far the tail changes the backdrop around it (glow, rim)
GLOW_RES = 0.5  # the glow is drawn at this much of the pixel ratio, then smoothed up
GLOW_EDGE = 4.0  # and a little beyond what it covers (an even number of pixels)
PAD_X = 20.0  # the cloud's lobes and round ends need room around the content
PAD_TOP = 32.0
PAD_BOTTOM = 23.0
TEXT_WIDTH_ALONE = 122.0  # line width without pills: short lines, a round cloud
TEXT_MAX = 300.0  # the widest a line may get (rare: the longest catalogue lines)
TEXT_MIN = 150.0  # with pills, the text may always be this wide
MAX_LINES = 2  # with pills; without, up to MAX_LINES_ALONE short lines
MAX_LINES_ALONE = 3
TEXT_PX = 20
TEXT_WEIGHT = 800  # Nunito's weight axis: ExtraBold
LEADING = 1.12  # line pitch, in TEXT_PX (Nunito's own is about 1.36)
CHIP_PX = 13
CHIP_WEIGHT = 780
CHIP_LEADING = 13.5  # line pitch of a label on two lines, px
CHIP_HEIGHT = 34.0
CHIP_PAD = 9.0  # inside a pill, left and right
ICON_GAP = 5.0  # between a pill's icon and its label
CHIP_GAP = 6.0  # between pills
CHIP_TOP = 11.0  # between the text and the pills
ROW_TARGET = 320.0  # lopsided labels stay on one line while the row fits this width
LOPSIDED = 0.62  # a two-line label whose short line is less than this of the long one
PILL_SHINE = (103, 103)  # how much lighter a pill's top is (QColor.lighter): first, others
DECO_ROOM = DECORATION + 4.0  # kept free right of the text for the illustration
DECO_GAP = 5.0  # between the last short line and the illustration below right
MIN_TEXT = 40.0
QWIDGETSIZE_MAX = (1 << 24) - 1  # Qt's limit for a widget's size
SHADOW_LAYERS = 7
SHADOW_DROP = 4.0  # the drop shadow sits this far below the cloud
# The window's mask: the outline grown by as far as the glow shows, and
# the outline moved down by SHADOW_DROP grown by as far as the drop shadow
# shows. The widest glow stroke reaches 9.1 px past the outline (shadow:
# 7.7), each layer alone 19 (shadow 11) of 255; drawn at GLOW_RES and
# smoothed up it fades out over about one more pixel. Past these radii the
# glow and shadow are fainter than MASK_ALPHA (measured: at most 5 at 1x,
# 1 at 2x, light and dark), so the mask cuts off nothing that shows.
MASK_GLOW = 10.5
MASK_SHADOW = 9.5
MASK_ALPHA = 8  # of 255
SENTENCE_ENDS = frozenset(".?!…")
BALANCED = 0.6  # two lines are about as long if the shorter is this much of the longer

# Motion: short, and only around a change. Nothing runs once settled.
ENTER_MS = 190
EXIT_MS = 150
ENTER_SCALE = 0.92  # the bubble grows from the tail's root (``grow_from``)

# Nunito ships with Moyena (assets/fonts, SIL Open Font License). Should it
# not load, the system's rounded design is used, else the system font.
FONT_FILE = "Nunito-Variable.ttf"
ROUNDED_FAMILIES: tuple[str, ...] = ("SF Pro Rounded", "Varela Round", "Quicksand")
_HIDDEN_MAC_FAMILIES: tuple[str, ...] = (".SF NS Rounded",)
_bundled: dict[str, str | None] = {}  # loaded once per process


class BubbleTone(Enum):
    """What the bubble is saying; picks the illustration and the pill tint."""

    GREETING = "greeting"
    CHECK_IN = "check_in"
    BREAK = "break"
    ACK = "ack"


DECORATIONS = {
    BubbleTone.GREETING: Decoration.SPARKLES,
    BubbleTone.CHECK_IN: Decoration.SPROUT,
    BubbleTone.BREAK: Decoration.TEACUP,
    BubbleTone.ACK: Decoration.HEART,
}


@dataclass(frozen=True, slots=True)
class BubblePalette:
    body_top: QColor  # the body's bright middle
    body_bottom: QColor  # the body towards its edges (creamier, warmer)
    border: QColor
    ink: QColor  # the message
    glow: QColor  # one layer of the stacked glow around the cloud
    shadow: QColor  # one layer of the soft drop shadow under it
    sheen: QColor  # the glossy highlight inside the top edge
    rim: QColor  # one layer of the warm glow inside the edge (puffiness)
    chip_fill: QColor
    chip_hover: QColor
    chip_edge: QColor
    chip_ink: QColor
    primary_fill: QColor  # the first reply
    primary_hover: QColor
    primary_edge: QColor
    primary_ink: QColor
    pill_gloss: QColor  # the thin light just inside a pill's top edge


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


CREAM = _c(255, 252, 242, 252)
CREAM_WARM = _c(253, 236, 206, 252)
CHARCOAL = _c(54, 48, 43, 250)
CHARCOAL_LOW = _c(44, 39, 35, 250)
# Cream-yellow pills with a soft olive edge, per tone (fill, hover, edge,
# ink); greetings and acknowledgements have no pills, but keep the check-in's.
_PILLS_LIGHT = {
    BubbleTone.CHECK_IN: (_c(250, 245, 216), _c(238, 236, 192), _c(200, 204, 146), _c(72, 84, 36)),
    BubbleTone.BREAK: (_c(251, 241, 210), _c(242, 230, 184), _c(210, 198, 140), _c(84, 78, 32)),
}
_PILLS_DARK = {
    BubbleTone.CHECK_IN: (_c(70, 74, 52), _c(88, 94, 66), _c(124, 132, 88), _c(240, 242, 216)),
    BubbleTone.BREAK: (_c(78, 72, 50), _c(98, 90, 64), _c(134, 124, 86), _c(244, 238, 214)),
}


def palette_for(tone: BubbleTone, dark: bool) -> BubblePalette:
    """The colours of one tone, light or dark. The layout never changes."""
    pills = _PILLS_DARK if dark else _PILLS_LIGHT
    fill, hover, edge, ink = pills.get(tone, pills[BubbleTone.CHECK_IN])
    if not dark:
        return BubblePalette(
            body_top=CREAM,
            body_bottom=CREAM_WARM,
            border=_c(234, 194, 150, 120),
            ink=_c(88, 52, 28),
            glow=_c(255, 242, 220, 19),
            shadow=_c(150, 90, 40, 11),
            sheen=_c(255, 255, 255, 220),
            rim=_c(250, 186, 124, 13),
            chip_fill=fill,
            chip_hover=hover,
            chip_edge=edge,
            chip_ink=ink,
            primary_fill=_c(90, 118, 50),
            primary_hover=_c(78, 104, 42),
            primary_edge=_c(80, 106, 44),
            primary_ink=_c(255, 251, 236),
            pill_gloss=_c(255, 255, 255, 120),
        )
    return BubblePalette(
        body_top=CHARCOAL,
        body_bottom=CHARCOAL_LOW,
        border=_c(255, 232, 200, 46),
        ink=_c(250, 240, 224),
        glow=_c(255, 214, 160, 9),
        shadow=_c(0, 0, 0, 18),
        sheen=_c(255, 240, 220, 40),
        rim=_c(0, 0, 0, 16),
        chip_fill=fill,
        chip_hover=hover,
        chip_edge=edge,
        chip_ink=ink,
        primary_fill=_c(172, 206, 128),
        primary_hover=_c(194, 224, 152),
        primary_edge=_c(196, 226, 156),
        primary_ink=_c(30, 46, 14),
        pill_gloss=_c(255, 255, 255, 50),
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


def font_data() -> bytes | None:
    """The bundled Nunito font file's bytes, or None if it is missing."""
    try:
        return (resources.files("moyena") / "assets" / "fonts" / FONT_FILE).read_bytes()
    except OSError:
        return None


def bundled_family() -> str | None:
    """Register the bundled Nunito with Qt (once per process) and return its
    family name; None if it could not be loaded (then the fallbacks apply)."""
    if "family" in _bundled:
        return _bundled["family"]
    if QGuiApplication.instance() is None:
        return None  # Qt cannot load fonts yet; try again later
    family: str | None = None
    data = font_data()
    if data is not None:
        fid = QFontDatabase.addApplicationFontFromData(QByteArray(data))
        families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        family = families[0] if families else None
    if family is None:
        log.warning("The bubble's font (%s) could not be loaded; using the system's", FONT_FILE)
    _bundled["family"] = family
    return family


def bubble_font(px: int, weight: int) -> QFont:
    """Nunito at ``px`` pixels and ``weight`` (its variable weight axis), or
    a rounded system face, or the system font, at a similar weight."""
    font = QFont()
    default = font.family()
    installed = set(QFontDatabase.families())
    families = [f for f in ROUNDED_FAMILIES if f in installed]
    if sys.platform == "darwin":
        families[1:1] = _HIDDEN_MAC_FAMILIES
    nunito = bundled_family()
    if nunito is not None:
        families.insert(0, nunito)
    font.setFamilies([*families, default])
    font.setPixelSize(px)
    # DemiBold, not Bold: a Bold request would make Qt embolden the variable
    # font's default instance on top of the weight axis.
    font.setWeight(QFont.Weight.DemiBold)
    if nunito is not None:
        font.setVariableAxis(QFont.Tag("wght"), float(weight))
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
    lines: tuple[str, ...] = ()  # the label as drawn: one line, or two short ones


def _split_label(label: str, fm: QFontMetricsF) -> tuple[str, ...]:
    """A label of two or more words on two short lines, broken where the
    longer line is shortest ("Remind / me later", "Take a / break")."""
    words = label.split(" ")
    if len(words) < 2:
        return (label,)
    best = min(
        range(1, len(words)),
        key=lambda i: max(
            fm.horizontalAdvance(" ".join(words[:i])), fm.horizontalAdvance(" ".join(words[i:]))
        ),
    )
    return (" ".join(words[:best]), " ".join(words[best:]))


def _greedy(words: Sequence[str], limit: float, fm: QFontMetricsF) -> list[str]:
    """Words into lines of at most ``limit`` (a longer word gets its own
    line, cut where it must be)."""
    lines: list[str] = []
    line = ""
    for word in words:
        joined = f"{line} {word}" if line else word
        if fm.horizontalAdvance(joined) <= limit or not line:
            line = joined
        else:
            lines.append(line)
            line = word
        while fm.horizontalAdvance(line) > limit and len(line) > 1:
            cut = len(line) - 1
            while cut > 1 and fm.horizontalAdvance(line[:cut]) > limit:
                cut -= 1
            lines.append(line[:cut])
            line = line[cut:]
    if line:
        lines.append(line)
    return lines


def _grown(path: QPainterPath, area: QRect) -> QRegion:
    """The logical pixels of ``area`` whose centre lies within ``MASK_GLOW``
    of ``path`` or within ``MASK_SHADOW`` of it moved down by
    ``SHADOW_DROP``: drawn without antialiasing at 1x, as a region."""
    if area.isEmpty():
        return QRegion()
    img = QImage(area.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        p.translate(-area.left(), -area.top())
        p.setBrush(Qt.GlobalColor.black)
        for moved, grow in ((0.0, MASK_GLOW), (SHADOW_DROP, MASK_SHADOW)):
            pen = QPen(Qt.GlobalColor.black, 2.0 * grow)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawPath(path.translated(0, moved))
    finally:
        p.end()
    region = QRegion(QBitmap.fromImage(img.createAlphaMask()))
    return region.translated(area.topLeft())


# -- the window ---------------------------------------------------------------------------


class SpeechBubble(QWidget):
    """Shows one plain-text line and, optionally, reply pills.

    Signals:
        replied(Reply): a pill was clicked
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
        self.setMouseTracking(True)  # hover on pills; repaints only on change
        self._font = bubble_font(TEXT_PX, TEXT_WEIGHT)
        self._chip_font = bubble_font(CHIP_PX, CHIP_WEIGHT)
        self.text = ""
        self.display_text = ""  # the text with its chosen line breaks
        self.lines: tuple[str, ...] = ()
        self.tone = BubbleTone.CHECK_IN
        self.chips: tuple[_Chip, ...] = ()
        self._text_rect = QRectF()
        self._body = QRectF()  # the cloud's box, in body coordinates
        self._deco = QPointF()  # the illustration's centre, in body coordinates
        self.placement: Placement | None = None
        self._hover: int | None = None
        self._dark: bool | None = None  # None: follow the system
        self._body_pix: QPixmap | None = None  # the cloud alone (the slow part)
        self._body_key: tuple[object, ...] | None = None
        self._backdrop: QPixmap | None = None  # that, with the tail added
        self._backdrop_key: tuple[object, ...] | None = None
        self.backdrop_renders = 0  # how often the cloud's backdrop was drawn
        self.tail_renders = 0  # how often the tail was added to it
        self._shape_key: tuple[object, ...] | None = None
        # The cloud, the tail and their outline, for the current geometry.
        self._shape = (QPainterPath(), QPainterPath(), QPainterPath())
        self._mask_key: tuple[object, ...] | None = None
        self._cloud_mask: tuple[tuple[object, ...], QRegion] | None = None
        self.mask_builds = 0  # how often the window's mask was worked out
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
        clear: Rect | None = None,
        timeout: float | None = None,
        tone: BubbleTone = BubbleTone.CHECK_IN,
    ) -> None:
        """Show ``text`` (plain) with reply pills beside ``anchor`` (the
        character's body, global coordinates), in the look of ``tone``,
        its window clear of ``clear`` (where the character takes clicks;
        by default its body). ``timeout`` seconds later it hides by itself
        (None: it stays until told to hide)."""
        self.text = plain_text(text)
        self.tone = tone
        self._layout([(r, plain_text(label, 24)) for r, label in replies])
        self._hover = None
        entering = not self.isVisible() or self._exiting
        self._exiting = False
        self.follow(anchor, areas, clear)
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

    @property
    def pitch(self) -> float:
        """The distance between two lines of the message."""
        return round(TEXT_PX * LEADING, 1)

    def _wrap(self, preferred: float, widest: float, *, alone: bool) -> list[str]:
        """Choose the message's line breaks. With pills: a line that fits
        ``preferred`` stays one line; otherwise two, broken where a sentence
        ends if both halves fit (else as evenly as they fit), first within
        ``preferred``, then within ``widest``. Alone (no pills): short lines,
        filled one after the other, up to ``MAX_LINES_ALONE``, as narrow as
        that allows, for a compact round cloud. Anything longer is wrapped
        at ``widest``."""
        fm = QFontMetricsF(self._font)
        words = self.text.split(" ")
        if alone:
            limit = preferred
            while limit < widest:
                lines = _greedy(words, limit, fm)
                if len(lines) <= MAX_LINES_ALONE:
                    return lines
                limit += 8.0
            return _greedy(words, widest, fm)
        if fm.horizontalAdvance(self.text) <= preferred:
            return [self.text]
        for limit in (preferred, widest):
            options: list[tuple[bool, float, int]] = []
            for i in range(1, len(words)):
                first = fm.horizontalAdvance(" ".join(words[:i]))
                second = fm.horizontalAdvance(" ".join(words[i:]))
                if max(first, second) <= limit:
                    # A sentence's end is the nicer break, unless it leaves
                    # one line much shorter than the other.
                    ends_sentence = words[i - 1][-1:] in SENTENCE_ENDS
                    even = min(first, second) >= BALANCED * max(first, second)
                    options.append((not (ends_sentence and even), abs(first - second), i))
            if options:
                _, _, i = min(options)
                return [" ".join(words[:i]), " ".join(words[i:])]
        return _greedy(words, widest, fm)

    def _pills(
        self, replies: Sequence[tuple[Reply, str]]
    ) -> list[tuple[Reply, str, tuple[str, ...], float]]:
        """Each reply's label lines and pill width. Labels of two words or
        more go on two short lines, which keeps the row narrow. Where those
        lines would be lopsided ("Still / working"), the label stays on one
        line instead, first pill first, while the row still fits
        ``ROW_TARGET``."""
        cm = QFontMetricsF(self._chip_font)

        def width(reply: Reply, lines: tuple[str, ...]) -> float:
            icon = ICON + ICON_GAP if has_icon(reply) else 0.0
            text = max(cm.horizontalAdvance(line) for line in lines)
            return float(math.ceil(text + icon + 2 * CHIP_PAD))

        pills = [(r, label, _split_label(label, cm)) for r, label in replies]
        sized = [(r, label, lines, width(r, lines)) for r, label, lines in pills]
        gaps = CHIP_GAP * max(0, len(sized) - 1)
        for i, (reply, label, lines, w) in enumerate(sized):
            if len(lines) == 1:
                continue
            short, long = sorted(cm.horizontalAdvance(line) for line in lines)
            if short >= LOPSIDED * long:
                continue  # one line already, or two that balance ("Take a / break")
            one = width(reply, (label,))
            if sum(x[3] for x in sized) + gaps - w + one <= ROW_TARGET:
                sized[i] = (reply, label, (label,), one)
        return sized

    def _layout(self, replies: Sequence[tuple[Reply, str]]) -> None:
        pills = self._pills(replies)
        row = sum(w for *_, w in pills) + CHIP_GAP * max(0, len(pills) - 1)
        fm = QFontMetricsF(self._font)
        pitch = self.pitch
        alone = not pills
        if alone:
            lines = self._wrap(TEXT_WIDTH_ALONE, TEXT_MAX, alone=True)
        else:
            room = max(row - DECO_ROOM, TEXT_MIN)
            lines = self._wrap(room, max(room, TEXT_MAX), alone=False)
        self.lines = tuple(lines)
        self.display_text = "\n".join(lines)
        widths = [fm.horizontalAdvance(line) for line in lines]
        text_w = max(math.ceil(max(widths)) + 1.0, MIN_TEXT)
        text_h = pitch * len(lines)
        half = DECORATION / 2
        if alone:
            # The illustration below right, beside the last (short) line,
            # its top level with that line's top.
            last_top = PAD_TOP + pitch * (len(lines) - 1)
            left = max(widths[-1] + DECO_GAP, text_w - DECORATION * 0.55)
            self._deco = QPointF(PAD_X + left + half, last_top + half)
            width = max(text_w, left + DECORATION)
            bottom = max(PAD_TOP + text_h, last_top + DECORATION - 4.0)
        else:
            width = max(text_w + DECO_ROOM, row)
            # Top right, level with the first line, a little into the top lobe.
            self._deco = QPointF(PAD_X + width - half + 3.0, PAD_TOP + pitch / 2 - 3.0)
            bottom = PAD_TOP + text_h
        chips: list[_Chip] = []
        y = bottom
        if pills:
            y += CHIP_TOP
            x = PAD_X
            for reply, label, label_lines, w in pills:
                rect = QRectF(x, y, w, CHIP_HEIGHT)
                chips.append(_Chip(reply, label, rect, not chips, label_lines))
                x += w + CHIP_GAP
            y += CHIP_HEIGHT
        self.chips = tuple(chips)
        self._text_rect = QRectF(PAD_X, PAD_TOP, text_w, text_h)
        self._body = QRectF(0, 0, math.ceil(width + 2 * PAD_X), math.ceil(y + PAD_BOTTOM))
        # The window takes its new size in ``follow``, with its new place.

    def line_rects(self) -> list[QRectF]:
        """Each line of the message (its advance by the line pitch), in body
        coordinates."""
        fm = QFontMetricsF(self._font)
        r = self._text_rect
        return [
            QRectF(r.left(), r.top() + i * self.pitch, fm.horizontalAdvance(line), self.pitch)
            for i, line in enumerate(self.lines)
        ]

    def body_size(self) -> Size:
        """The cloud with its glow (the window without the tail's extra room)."""
        return Size(
            round(self._body.width()) + 2 * GLOW,
            round(self._body.height()) + 2 * GLOW,
        )

    def _side(self) -> Side:
        return self.placement.side if self.placement is not None else Side.RIGHT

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

    # -- placement ----------------------------------------------------------------

    def follow(self, anchor: Rect, areas: Sequence[Rect], clear: Rect | None = None) -> None:
        """Re-place beside the character (it moved, rolled or was dropped),
        clear of ``clear`` (where it takes clicks; by default its body,
        ``anchor``). It keeps its side while that still works. A bubble on
        its way out stays where it is."""
        if self._exiting:
            return
        current = self.placement.side if self.placement is not None and self.isVisible() else None
        placement = place_bubble(
            anchor,
            self.body_size(),
            areas,
            tail=TAIL_OUT,
            reach=TAIL_REACH,
            current=current,
            clear=clear,
        )
        changed = self.placement is None or (placement.side, placement.tail) != (
            self.placement.side,
            self.placement.tail,
        )
        self.placement = placement
        pos, size = placement.position, placement.size
        self._set_geometry(QRect(pos.x, pos.y, size.width, size.height))
        self._update_mask()
        if changed:
            self.update()

    def _body_rect(self) -> QRectF:
        """The cloud's box (without tail) in window coordinates."""
        side = self._side()
        dx = GLOW + (TAIL_OUT if side is Side.RIGHT else 0)
        dy = GLOW + (TAIL_OUT if side is Side.BELOW else 0)
        return self._body.translated(dx, dy)

    def tail_tip(self) -> QPointF:
        """Where the tail points, in window coordinates: ``TAIL_REACH`` in
        from the window's edge, so its glow has room to fade out before the
        edge (``GLOW_FADE``)."""
        p = self.placement
        if p is None:
            return QPointF(TAIL_REACH, self.height() * 0.58)
        return QPointF(p.tail_x, p.tail_y)

    def grow_from(self) -> QPointF:
        """Where the entrance grows from and the exit shrinks to: the tail's
        root, ``TAIL_INTO`` inside the cloud's box, level with the tip.
        Shrunk towards a point inside the cloud, the cloud and its glow
        stay inside the window's mask (``window_mask``, worked out for the
        settled bubble) on every frame; shrunk towards the tip, outside the
        cloud, the glow at its far edge would slip past the mask in the
        dips between lobes."""
        tip = self.tail_tip()
        body = self._body_rect()
        side = self._side()
        if side is Side.RIGHT:
            return QPointF(body.left() + TAIL_INTO, tip.y())
        if side is Side.LEFT:
            return QPointF(body.right() - TAIL_INTO, tip.y())
        if side is Side.ABOVE:
            return QPointF(tip.x(), body.bottom() - TAIL_INTO)
        return QPointF(tip.x(), body.top() + TAIL_INTO)

    def _tail_geometry(self, cloud: QPainterPath) -> tuple[QPointF, QPointF, float]:
        """The tail's tip, direction and depth: from inside the body out to
        the tip, leaning a little down (beside) or towards the middle. Its
        base goes deep enough into the cloud (``cloud``, window coordinates)
        that both of its corners are inside it, never in a dip between two
        lobes or where a round end curves away, which would leave a notch
        where the tail meets the body. Where going deeper is not enough (a
        tail high on a small cloud), it leans less."""
        body = self._body_rect()
        tip = self.tail_tip()
        side = self._side()
        if side.beside:
            out = -1.0 if side is Side.RIGHT else 1.0
            edge = body.left() if side is Side.RIGHT else body.right()
            start = abs(tip.x() - edge) + TAIL_INTO
            directions = [QPointF(out, lean) for lean in (0.22, 0.11, 0.0)]
        else:
            lean = 0.25 if tip.x() > body.center().x() else -0.25
            down = 1.0 if side is Side.ABOVE else -1.0
            edge = body.bottom() if side is Side.ABOVE else body.top()
            start = abs(tip.y() - edge) + TAIL_INTO
            directions = [QPointF(lean * k, down) for k in (1.0, 0.5, 0.0)]
        for direction in directions:
            depth = start
            while depth <= start + TAIL_DEEPER:
                if all(cloud.contains(c) for c in tail_base(tip, direction, depth)):
                    return tip, direction, depth
                depth += 2.0
        return tip, directions[0], start

    def _shapes(self) -> tuple[QPainterPath, QPainterPath, QPainterPath]:
        """The cloud, the tail and the outline of both, in window
        coordinates. Worked out once per size, side and tail position."""
        body = self._body_rect()
        tip = self.tail_tip()
        key = (body.getRect(), self._side(), tip.x(), tip.y())
        if key != self._shape_key:
            cloud = cloud_body(body.width(), body.height()).translated(body.topLeft())
            tail = tail_path(*self._tail_geometry(cloud))
            self._shape = (cloud, tail, cloud.united(tail).simplified())
            self._shape_key = key
        return self._shape

    def outline(self) -> QPainterPath:
        """The bubble's outline (cloud and tail), in window coordinates."""
        return self._shapes()[2]

    def _update_mask(self) -> None:
        """Make the window only as big as what it shows (``window_mask``),
        whenever its size, side or tail changes."""
        body = self._body_rect()
        tip = self.tail_tip()
        key = (self.size(), body.getRect(), self._side(), tip.x(), tip.y())
        if key == self._mask_key:
            return
        self.setMask(self.window_mask())
        self._mask_key = key

    def window_mask(self) -> QRegion:
        """Where the window is, in window coordinates: the cloud and tail
        grown by as far as their glow shows (``MASK_GLOW``) and their drop
        shadow (``MASK_SHADOW`` around the outline moved down by
        ``SHADOW_DROP``). Past that the glow is fainter than ``MASK_ALPHA``,
        so nothing visible is cut off; the window's clear corners, the dips
        between the lobes and the room beside the tail are not part of the
        window, and a click there goes to whatever is below it. Grown
        outlines unite, so the cloud's part (the slow one) is kept per size
        and side and only the tail's is worked out again when it moves.
        Whole logical pixels: Qt scales the mask to the screen's pixels."""
        cloud, tail, _ = self._shapes()
        whole = self.rect()
        key = (self.size(), self._body_rect().getRect(), self._side())
        if self._cloud_mask is None or self._cloud_mask[0] != key:
            self._cloud_mask = (key, _grown(cloud, whole))
        patch = self.tail_patch()
        self.mask_builds += 1
        return self._cloud_mask[1].united(_grown(tail, patch)).intersected(QRegion(whole))

    def set_window_mode(self, mode: str) -> None:
        self._mode = mode
        flags = bubble_flags(mode)
        if flags != self.windowFlags():
            # New flags hide the window (and hideEvent ends a running fade).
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
        """Glow, body, highlight, border, illustration and tail, reused for
        every paint. In two layers, as the tail moves on its own: the cloud
        alone (the slow part: its glow and shading) is drawn once per size,
        side, tone, theme and pixel ratio; the tail is added to a copy of it
        by redrawing only the patch of the backdrop around the tail, so a
        tail sliding along the cloud's edge (the bubble held at a screen
        edge while the character moves) costs only that patch."""
        cloud, _, outline = self._shapes()
        body_key = (
            self.size(),
            self._side(),
            self._body.getRect(),
            self._deco.x(),
            self._deco.y(),
            self.tone,
            self.dark,
            dpr,
        )
        if self._body_pix is None or body_key != self._body_key:
            pix = self._blank(dpr)
            p = QPainter(pix)
            try:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                self._paint_backdrop(p, cloud, QRectF(self.rect()))
            finally:
                p.end()
            self._body_pix, self._body_key = pix, body_key
            self.backdrop_renders += 1
        tip = self.tail_tip()
        key = (body_key, tip.x(), tip.y())
        if self._backdrop is not None and key == self._backdrop_key:
            return self._backdrop
        patch = self.tail_patch()
        # The outline near the patch only: far fewer edges to stroke. Its
        # cut edges lie TAIL_PATCH beyond the patch, too far to show in it.
        near = QPainterPath()
        near.addRect(QRectF(patch).adjusted(-TAIL_PATCH, -TAIL_PATCH, TAIL_PATCH, TAIL_PATCH))
        pix = self._body_pix.copy()
        p = QPainter(pix)
        try:
            p.setClipRect(patch)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            p.fillRect(patch, Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_backdrop(p, outline.intersected(near), QRectF(patch))
        finally:
            p.end()
        self._backdrop, self._backdrop_key = pix, key
        self.tail_renders += 1
        return pix

    def tail_patch(self) -> QRect:
        """The part of the backdrop the tail changes: around it, as far as
        the glow, the drop shadow and the warm rim inside the edge reach
        (whole logical pixels, so the patch fits the cloud's pixels)."""
        _, tail, _ = self._shapes()
        around = tail.boundingRect().adjusted(-TAIL_PATCH, -TAIL_PATCH, TAIL_PATCH, TAIL_PATCH)
        # Even corners: the glow's half-resolution pixels then line up with
        # the cloud's (``GLOW_RES``).
        left, top = math.floor(around.left() / 2) * 2, math.floor(around.top() / 2) * 2
        right, bottom = math.ceil(around.right() / 2) * 2, math.ceil(around.bottom() / 2) * 2
        return QRect(left, top, right - left, bottom - top).intersected(self.rect())

    def _blank(self, dpr: float) -> QPixmap:
        pix = QPixmap(QSize(round(self.width() * dpr), round(self.height() * dpr)))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        return pix

    def _paint_backdrop(self, p: QPainter, path: QPainterPath, area: QRectF) -> None:
        """Everything but the text and pills, for the outline ``path``, over
        ``area`` (window coordinates)."""
        pal = self.palette_now()
        body = self._body_rect()
        self._paint_glow(p, path, pal, area, self._glow_fade())
        # The body: brightest a little above the middle, creamier and warmer
        # towards its edges (an ellipse of light the cloud's own shape).
        centre = QPointF(body.center().x(), body.top() + body.height() * 0.42)
        g = QRadialGradient(QPointF(0, 0), 1.0)
        g.setColorAt(0.0, pal.body_top)
        g.setColorAt(0.55, pal.body_top)
        g.setColorAt(1.0, pal.body_bottom)
        brush = QBrush(g)
        brush.setTransform(
            QTransform.fromScale(body.width() * 0.62, body.height() * 0.70)
            * QTransform.fromTranslate(centre.x(), centre.y())
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(brush)
        p.drawPath(path)
        p.save()
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        self._paint_puff(p, path, body, pal)
        p.restore()
        border = QPen(pal.border, 1.0)
        border.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        paint_decoration(p, DECORATIONS[self.tone], self._deco + body.topLeft(), self.dark)

    def _glow_fade(self) -> QLinearGradient:
        """How much of the glow is left, from nothing at the window's edge on
        the tail's side to all of it ``GLOW_FADE`` in. The window stops
        short of the character, a few pixels past the tail's tip, so the
        glow around the tip fades out before that edge instead of being cut
        off along it in a straight line."""
        w, h = float(self.width()), float(self.height())
        edge, full = {
            Side.RIGHT: (QPointF(0, 0), QPointF(GLOW_FADE, 0)),
            Side.LEFT: (QPointF(w, 0), QPointF(w - GLOW_FADE, 0)),
            Side.ABOVE: (QPointF(0, h), QPointF(0, h - GLOW_FADE)),
            Side.BELOW: (QPointF(0, 0), QPointF(0, GLOW_FADE)),
        }[self._side()]
        fade = QLinearGradient(edge, full)
        fade.setColorAt(0.0, QColor(0, 0, 0, 0))
        fade.setColorAt(1.0, QColor(0, 0, 0, 255))
        return fade

    @staticmethod
    def _paint_glow(
        p: QPainter, path: QPainterPath, pal: BubblePalette, area: QRectF, fade: QLinearGradient
    ) -> None:
        """A soft drop shadow below and a warm glow all around: stacked
        translucent strokes outside the outline, wider ones fainter by
        overlap, faded out towards the window's edge on the tail's side
        (``fade``). Never blurred per paint: drawn once into the backdrop.
        Being soft, it is drawn at ``GLOW_RES`` of the pixel ratio (about
        half the work) and smoothed up, then cut along the outline at full
        resolution. It covers ``area`` and a little beyond, so where only a
        patch of the backdrop is redrawn it matches its surroundings."""
        scale = p.device().devicePixelRatioF() * GLOW_RES
        soft = area.adjusted(-GLOW_EDGE, -GLOW_EDGE, GLOW_EDGE, GLOW_EDGE)
        img = QImage(
            math.ceil(soft.width() * scale),
            math.ceil(soft.height() * scale),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        try:
            q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            q.scale(scale, scale)
            q.translate(-soft.topLeft())
            q.setBrush(Qt.BrushStyle.NoBrush)
            for color, offset, step in ((pal.shadow, SHADOW_DROP, 2.2), (pal.glow, 0.0, 2.6)):
                moved = path.translated(0, offset)
                for i in range(SHADOW_LAYERS, 0, -1):
                    pen = QPen(color, i * step)
                    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    q.setPen(pen)
                    q.drawPath(moved)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            q.fillRect(soft, fade)
        finally:
            q.end()
        outside = QPainterPath()
        outside.addRect(area)
        outside = outside.subtracted(path)
        p.save()
        p.setClipPath(outside, Qt.ClipOperation.IntersectClip)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        size = QSizeF(img.width() / scale, img.height() / scale)
        p.drawImage(QRectF(soft.topLeft(), size), img)
        p.restore()

    @staticmethod
    def _paint_puff(p: QPainter, path: QPainterPath, body: QRectF, pal: BubblePalette) -> None:
        """Inside the outline (clipped by the caller). Puffy: a soft warm
        glow just inside the edge, deeper along the bottom; glossy: a soft
        light across the top and a bright line just inside the upper edge."""
        p.setBrush(Qt.BrushStyle.NoBrush)
        for shift, widths in ((-2.0, (30.0, 20.0, 12.0, 6.0)), (-5.0, (16.0, 8.0))):
            rim = path.translated(0, shift)
            for width in widths:
                pen = QPen(pal.rim, width)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPath(rim)
        p.setPen(Qt.PenStyle.NoPen)
        shine = QRadialGradient(
            QPointF(body.left() + body.width() * 0.36, body.top() + body.height() * 0.12),
            body.width() * 0.5,
        )
        top = QColor(pal.sheen)
        top.setAlpha(pal.sheen.alpha() // 3)
        clear = QColor(pal.sheen)
        clear.setAlpha(0)
        shine.setColorAt(0.0, top)
        shine.setColorAt(1.0, clear)
        p.setBrush(shine)
        p.drawRect(QRectF(body.left(), body.top(), body.width(), body.height() * 0.6))
        fade = QLinearGradient(body.topLeft(), QPointF(body.left(), body.top() + body.height() / 2))
        fade.setColorAt(0.0, pal.sheen)
        fade.setColorAt(1.0, clear)
        p.setPen(QPen(fade, 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path.translated(0, 1.8))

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
                origin = self.grow_from()
                painter.translate(origin)
                painter.scale(s, s)
                painter.translate(-origin)
            painter.drawPixmap(QPointF(0, 0), backdrop)
            self._paint_content(painter)
        finally:
            painter.end()

    @staticmethod
    def _draw_lines(
        painter: QPainter,
        font: QFont,
        lines: Sequence[str],
        *,
        left: float,
        centre_y: float,
        pitch: float,
    ) -> None:
        """Lines of text, left-aligned at ``left``, ``pitch`` apart, centred
        on ``centre_y`` by their capitals (the way the eye centres them)."""
        cap = QFontMetricsF(font).capHeight()
        first = centre_y - (cap + pitch * (len(lines) - 1)) / 2 + cap
        for i, line in enumerate(lines):
            painter.drawText(QPointF(left, first + i * pitch), line)

    def _paint_content(self, painter: QPainter) -> None:
        pal = self.palette_now()
        origin = self._body_rect().topLeft()
        painter.setPen(pal.ink)
        painter.setFont(self._font)
        text = self._text_rect.translated(origin)
        self._draw_lines(
            painter,
            self._font,
            self.lines,
            left=text.left(),
            centre_y=text.center().y(),
            pitch=self.pitch,
        )
        painter.setFont(self._chip_font)
        for i, chip in enumerate(self.chips):
            r = chip.rect.translated(origin)
            hover = i == self._hover
            radius = CHIP_HEIGHT / 2
            # Soft and round like the cloud: a touch lighter at the top.
            fill = QLinearGradient(r.topLeft(), r.bottomLeft())
            if chip.primary:
                base = pal.primary_hover if hover else pal.primary_fill
                fill.setColorAt(0.0, base.lighter(PILL_SHINE[0]))
                fill.setColorAt(1.0, base)
                painter.setPen(QPen(pal.primary_edge, 1.0))
                painter.setBrush(fill)
                painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
                ink = pal.primary_ink
            else:
                base = pal.chip_hover if hover else pal.chip_fill
                fill.setColorAt(0.0, base.lighter(PILL_SHINE[1]))
                fill.setColorAt(1.0, base)
                edge = pal.primary_fill if hover else pal.chip_edge
                painter.setPen(QPen(edge, 1.3))
                painter.setBrush(fill)
                painter.drawRoundedRect(r.adjusted(0.65, 0.65, -0.65, -0.65), radius, radius)
                ink = pal.chip_ink
            # A thin gloss just inside its top edge (clear of the label).
            gloss = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + radius))
            gloss.setColorAt(0.0, pal.pill_gloss)
            gloss.setColorAt(1.0, Qt.GlobalColor.transparent)
            painter.setPen(QPen(gloss, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r.adjusted(1.6, 1.6, -1.6, -1.6), radius - 1.6, radius - 1.6)
            left = r.left() + CHIP_PAD
            if has_icon(chip.reply):
                paint_icon(painter, chip.reply, QPointF(left + ICON / 2, r.center().y()), ink)
                left += ICON + ICON_GAP
            painter.setPen(ink)
            self._draw_lines(
                painter,
                self._chip_font,
                chip.lines,
                left=left,
                centre_y=r.center().y(),
                pitch=CHIP_LEADING,
            )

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
        if self._exiting:
            event.accept()
            return  # already gone, as far as anyone is concerned
        p = event.position()
        index = self._chip_at(p.x(), p.y())
        if index is not None:
            event.accept()
            self.replied.emit(self.chips[index].reply)
        elif self.outline().contains(p):
            event.accept()
            self.closed.emit()
        else:
            # The glow just around the outline (inside the window's mask):
            # not a click on the bubble.
            event.ignore()

    def text_center(self) -> QPointF:
        """The middle of the message, in window coordinates (tests, demo)."""
        return self._text_rect.translated(self._body_rect().topLeft()).center()

    def chip_center(self, reply: Reply) -> QPointF | None:
        """Where the chip for ``reply`` is, in window coordinates (tests, demo)."""
        origin = self._body_rect().topLeft()
        for chip in self.chips:
            if chip.reply is reply:
                return chip.rect.translated(origin).center()
        return None
