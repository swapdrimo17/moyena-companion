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
("chips"), hit-tested on press.

Look ("Mochi Cloud" v2, after the owner's reference art): a puffy
marshmallow cloud (``moyena.ui.bubble_art``) in warm ivory with a soft warm
glow and a glossy highlight along its top, a small curved tail out of its
side towards Moyena, the message in Nunito (bundled, SIL Open Font License)
in warm dark brown, and all the replies on one row as rounded pills with a
small icon each: the first one filled sage green, the others pale mint. Each
``BubbleTone`` (greeting, check-in, break offer, acknowledgement) has its
own illustration in the top-right corner (sparkles, a sprout, a teacup, a
heart) and pill tint; the layout is the same for all. A dark variant (warm
charcoal, cream text) follows the system's colour scheme. The body is
near-opaque, so the text keeps its contrast over any desktop.

Cheap: no frame timer. The glow, body, highlight, border and illustration
are painted once into a cached pixmap, redrawn only when the size, side,
tail, tone, theme or pixel ratio changes; a paint is that pixmap plus the
text and pills. It repaints only when its content changes or the pointer
moves onto another pill. A short entrance (fade and a small scale from the
tail, ``ENTER_MS``) and exit (``EXIT_MS``) run on one ``QVariantAnimation``
that stops itself; once settled nothing runs. One single-shot timer
dismisses it after its timeout, if it has one. The exit is visual only:
``timed_out`` is emitted, and ``shown`` turns False, at the moment the
bubble is dismissed, and it takes no clicks while it fades.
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
    QRadialGradient,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from moyena.character.movement import Rect, Size
from moyena.dialogue.catalogue import plain_text
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Placement, Side, place_bubble, window_size
from moyena.ui.bubble_art import (
    DECORATION,
    ICON,
    Decoration,
    cloud_body,
    has_icon,
    paint_decoration,
    paint_icon,
    tail_path,
)
from moyena.ui.macos import float_above_all_spaces, make_non_activating
from moyena.ui.overlay import _native_macos_window, window_flags

log = logging.getLogger(__name__)

# Geometry, in logical pixels at 1x.
GLOW = 10  # room for the glow around the body, on every side
TAIL_OUT = 8  # extra room for the tail on its side (placement adds it)
TIP_INSET = 1.0  # the tail's tip, from the window's edge
PAD_X = 22.0  # the cloud's bumps and round ends need room around the content
PAD_TOP = 26.0
PAD_BOTTOM = 24.0
TEXT_WIDTH = 236.0  # preferred line width; longer lines go to two
TEXT_WIDTH_ALONE = 170.0  # the same without pills: a rounder, compact cloud
TEXT_MAX = 300.0  # the widest a line may get (beside a long row of pills)
TEXT_PX = 17
TEXT_WEIGHT = 720  # Nunito's weight axis: a light Bold
CHIP_PX = 13
CHIP_WEIGHT = 760
CHIP_HEIGHT = 26.0
CHIP_PAD = 9.5  # inside a pill, left and right
ICON_GAP = 4.5  # between a pill's icon and its label
CHIP_GAP = 5.0  # between pills
CHIP_TOP = 10.0  # between the text and the pills
PILL_SHINE = (108, 103)  # how much lighter a pill's top is (QColor.lighter): first, others
DECO_ROOM = DECORATION + 6.0  # kept free right of the text for the illustration
MIN_TEXT = 40.0
SHADOW_LAYERS = 7
SENTENCE_ENDS = frozenset(".?!…")

# Motion: short, and only around a change. Nothing runs once settled.
ENTER_MS = 190
EXIT_MS = 150
ENTER_SCALE = 0.92  # the bubble grows from the tail's tip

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
    body_top: QColor
    body_bottom: QColor
    border: QColor
    ink: QColor  # the message
    glow: QColor  # one layer of the stacked glow around the cloud
    shadow: QColor  # one layer of the soft shadow under it
    sheen: QColor  # the glossy highlight inside the top edge
    rim: QColor  # one layer of the soft shading inside the edge (puffiness)
    chip_fill: QColor
    chip_hover: QColor
    chip_edge: QColor
    chip_ink: QColor
    primary_fill: QColor  # the first reply
    primary_hover: QColor
    primary_ink: QColor


def _c(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


IVORY = _c(255, 249, 236, 252)
IVORY_WARM = _c(253, 240, 218, 252)
CHARCOAL = _c(52, 46, 42, 250)
CHARCOAL_LOW = _c(42, 37, 34, 250)
# Pale pills per tone (fill, hover, edge, ink); greetings and
# acknowledgements have no pills, but keep the check-in's.
_PILLS_LIGHT = {
    BubbleTone.CHECK_IN: (_c(226, 242, 224), _c(204, 230, 200), _c(196, 222, 190), _c(46, 88, 54)),
    BubbleTone.BREAK: (_c(236, 241, 214), _c(218, 230, 190), _c(210, 222, 178), _c(62, 84, 40)),
}
_PILLS_DARK = {
    BubbleTone.CHECK_IN: (_c(64, 80, 64), _c(80, 100, 80), _c(96, 120, 94), _c(230, 244, 226)),
    BubbleTone.BREAK: (_c(78, 80, 58), _c(96, 100, 72), _c(116, 120, 86), _c(242, 240, 220)),
}


def palette_for(tone: BubbleTone, dark: bool) -> BubblePalette:
    """The colours of one tone, light or dark. The layout never changes."""
    pills = _PILLS_DARK if dark else _PILLS_LIGHT
    fill, hover, edge, ink = pills.get(tone, pills[BubbleTone.CHECK_IN])
    if not dark:
        return BubblePalette(
            body_top=IVORY,
            body_bottom=IVORY_WARM,
            border=_c(226, 200, 164, 150),
            ink=_c(72, 54, 42),
            glow=_c(255, 226, 178, 20),
            shadow=_c(120, 78, 36, 7),
            sheen=_c(255, 255, 255, 210),
            rim=_c(246, 196, 150, 16),
            chip_fill=fill,
            chip_hover=hover,
            chip_edge=edge,
            chip_ink=ink,
            primary_fill=_c(70, 114, 72),
            primary_hover=_c(56, 96, 60),
            primary_ink=_c(255, 253, 244),
        )
    return BubblePalette(
        body_top=CHARCOAL,
        body_bottom=CHARCOAL_LOW,
        border=_c(255, 232, 200, 46),
        ink=_c(248, 238, 222),
        glow=_c(255, 214, 160, 9),
        shadow=_c(0, 0, 0, 16),
        sheen=_c(255, 240, 220, 40),
        rim=_c(0, 0, 0, 22),
        chip_fill=fill,
        chip_hover=hover,
        chip_edge=edge,
        chip_ink=ink,
        primary_fill=_c(166, 212, 158),
        primary_hover=_c(190, 228, 182),
        primary_ink=_c(26, 52, 30),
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
        self.display_text = ""  # the text with its chosen line break
        self.tone = BubbleTone.CHECK_IN
        self.chips: tuple[_Chip, ...] = ()
        self._text_rect = QRectF()
        self._body = QRectF()  # the cloud's box, in body coordinates
        self._deco = QPointF()  # the illustration's centre, in body coordinates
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
        """Show ``text`` (plain) with reply pills beside ``anchor`` (the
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

    def _wrap(self, preferred: float, widest: float) -> QRectF:
        """Choose the text's line breaks; returns its size. A line that fits
        ``preferred`` stays one line. Otherwise two lines, broken where a
        sentence ends if both halves fit (else as evenly as they fit), first
        within ``preferred``, then within ``widest``. Longer text is left to
        Qt's word wrap at ``widest``. ``display_text`` is ``text`` with the
        chosen break as a newline."""
        fm = QFontMetricsF(self._font)
        flags = int(Qt.TextFlag.TextWordWrap)
        self.display_text = self.text
        one = fm.boundingRect(QRectF(0, 0, 10_000, 10_000), flags, self.text)
        if one.width() <= preferred:
            return one
        words = self.text.split(" ")
        for limit in (preferred, widest):
            options: list[tuple[bool, float, float, int]] = []
            for i in range(1, len(words)):
                first = fm.horizontalAdvance(" ".join(words[:i]))
                second = fm.horizontalAdvance(" ".join(words[i:]))
                if max(first, second) <= limit:
                    ends_sentence = words[i - 1][-1:] in SENTENCE_ENDS
                    options.append((not ends_sentence, abs(first - second), max(first, second), i))
            if options:
                _, _, width, i = min(options)
                self.display_text = " ".join(words[:i]) + "\n" + " ".join(words[i:])
                return fm.boundingRect(QRectF(0, 0, width + 1, 10_000), flags, self.display_text)
        return fm.boundingRect(QRectF(0, 0, widest, 10_000), flags, self.text)

    def _layout(self, replies: Sequence[tuple[Reply, str]]) -> None:
        cm = QFontMetricsF(self._chip_font)
        pills: list[tuple[Reply, str, float]] = []
        for reply, label in replies:
            icon = ICON + ICON_GAP if has_icon(reply) else 0.0
            pills.append(
                (reply, label, float(math.ceil(cm.horizontalAdvance(label) + icon + 2 * CHIP_PAD)))
            )
        row = sum(w for _, _, w in pills) + CHIP_GAP * max(0, len(pills) - 1)
        preferred = TEXT_WIDTH if pills else TEXT_WIDTH_ALONE
        text = self._wrap(preferred, max(TEXT_WIDTH, min(TEXT_MAX, row - DECO_ROOM)))
        text_w = max(math.ceil(text.width()) + 1.0, MIN_TEXT)
        width = max(text_w + DECO_ROOM, row)
        chips: list[_Chip] = []
        y = PAD_TOP + text.height()
        if pills:
            y += CHIP_TOP
            x = PAD_X
            for reply, label, w in pills:
                chips.append(_Chip(reply, label, QRectF(x, y, w, CHIP_HEIGHT), not chips))
                x += w + CHIP_GAP
            y += CHIP_HEIGHT
        self.chips = tuple(chips)
        self._text_rect = QRectF(PAD_X, PAD_TOP, text_w, text.height())
        self._body = QRectF(0, 0, math.ceil(width + 2 * PAD_X), math.ceil(y + PAD_BOTTOM))
        # The illustration: top right, level with the first line.
        self._deco = QPointF(
            PAD_X + width - DECORATION / 2 + 2.0, PAD_TOP + min(7.0, text.height() / 2 - 4.0)
        )
        self._resize()

    def body_size(self) -> Size:
        """The cloud with its glow (the window without the tail's extra room)."""
        return Size(
            round(self._body.width()) + 2 * GLOW,
            round(self._body.height()) + 2 * GLOW,
        )

    def _side(self) -> Side:
        return self.placement.side if self.placement is not None else Side.RIGHT

    def _resize(self) -> None:
        size = window_size(self.body_size(), self._side(), TAIL_OUT)
        if (self.width(), self.height()) != (size.width, size.height):
            self.setFixedSize(size.width, size.height)

    # -- placement ----------------------------------------------------------------

    def follow(self, anchor: Rect, areas: Sequence[Rect]) -> None:
        """Re-place beside the character (it moved, rolled or was dropped).
        It keeps its side while that still works. A bubble on its way out
        stays where it is."""
        if self._exiting:
            return
        current = self.placement.side if self.placement is not None and self.isVisible() else None
        placement = place_bubble(anchor, self.body_size(), areas, tail=TAIL_OUT, current=current)
        changed = self.placement is None or (placement.side, placement.tail) != (
            self.placement.side,
            self.placement.tail,
        )
        self.placement = placement
        self._resize()
        if (self.x(), self.y()) != (placement.position.x, placement.position.y):
            self.move(placement.position.x, placement.position.y)
        if changed:
            self.update()

    def _body_rect(self) -> QRectF:
        """The cloud's box (without tail) in window coordinates."""
        side = self._side()
        dx = GLOW + (TAIL_OUT if side is Side.RIGHT else 0)
        dy = GLOW + (TAIL_OUT if side is Side.BELOW else 0)
        return self._body.translated(dx, dy)

    def tail_tip(self) -> QPointF:
        """Where the tail points, in window coordinates."""
        p = self.placement
        w, h = float(self.width()), float(self.height())
        if p is None:
            return QPointF(TIP_INSET, h * 0.58)
        if p.side is Side.RIGHT:
            return QPointF(TIP_INSET, p.tail)
        if p.side is Side.LEFT:
            return QPointF(w - TIP_INSET, p.tail)
        if p.side is Side.ABOVE:
            return QPointF(p.tail, h - TIP_INSET)
        return QPointF(p.tail, TIP_INSET)

    def _tail(self) -> QPainterPath:
        """The tail, in window coordinates: from inside the body out to the
        tip, leaning a little down (beside) or towards the middle."""
        body = self._body_rect()
        tip = self.tail_tip()
        side = self._side()
        if side.beside:
            out = -1.0 if side is Side.RIGHT else 1.0
            edge = body.left() if side is Side.RIGHT else body.right()
            direction = QPointF(out, 0.22)
            depth = abs(tip.x() - edge) + 11.0
        else:
            lean = 0.25 if tip.x() > body.center().x() else -0.25
            down = 1.0 if side is Side.ABOVE else -1.0
            edge = body.bottom() if side is Side.ABOVE else body.top()
            direction = QPointF(lean, down)
            depth = abs(tip.y() - edge) + 11.0
        return tail_path(tip, direction, depth)

    def outline(self) -> QPainterPath:
        """The bubble's outline (cloud and tail), in window coordinates."""
        body = self._body_rect()
        cloud = cloud_body(body.width(), body.height()).translated(body.topLeft())
        return cloud.united(self._tail()).simplified()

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
        """Glow, body, highlight, border and illustration, drawn once per
        size, side, tail, tone, theme and pixel ratio, and reused for every
        paint after that."""
        tip = self.tail_tip()
        key = (self.size(), self._side(), tip.x(), tip.y(), self.tone, self.dark, dpr)
        if self._backdrop is not None and key == self._backdrop_key:
            return self._backdrop
        pix = QPixmap(QSize(round(self.width() * dpr), round(self.height() * dpr)))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_backdrop(p)
        finally:
            p.end()
        self._backdrop, self._backdrop_key = pix, key
        self.backdrop_renders += 1
        return pix

    def _paint_backdrop(self, p: QPainter) -> None:
        pal = self.palette_now()
        body = self._body_rect()
        path = self.outline()
        self._paint_glow(p, path, pal)
        # The body: ivory (or charcoal), a little warmer towards the bottom.
        g = QLinearGradient(body.topLeft(), body.bottomLeft())
        g.setColorAt(0.0, pal.body_top)
        g.setColorAt(1.0, pal.body_bottom)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawPath(path)
        p.save()
        p.setClipPath(path)
        self._paint_puff(p, path, body, pal)
        p.restore()
        border = QPen(pal.border, 1.0)
        border.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        paint_decoration(p, DECORATIONS[self.tone], self._deco + body.topLeft(), self.dark)

    def _paint_glow(self, p: QPainter, path: QPainterPath, pal: BubblePalette) -> None:
        """A soft shadow a little below and a warm glow all around: stacked
        translucent strokes outside the outline, wider ones fainter by
        overlap. Never blurred per paint: drawn once into the backdrop."""
        outside = QPainterPath()
        outside.addRect(QRectF(self.rect()))
        outside = outside.subtracted(path)
        p.save()
        p.setClipPath(outside)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for color, offset in ((pal.shadow, 2.5), (pal.glow, 0.0)):
            moved = path.translated(0, offset)
            for i in range(SHADOW_LAYERS, 0, -1):
                pen = QPen(color, i * 2.4)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPath(moved)
        p.restore()

    @staticmethod
    def _paint_puff(p: QPainter, path: QPainterPath, body: QRectF, pal: BubblePalette) -> None:
        """Inside the outline (clipped by the caller). Puffy: a soft warm
        shading just inside the edge; glossy: a soft light across the top and
        a bright line just inside the upper edge."""
        rim = path.translated(0, -1.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for width in (22.0, 14.0, 8.0):
            pen = QPen(pal.rim, width)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPath(rim)
        p.setPen(Qt.PenStyle.NoPen)
        shine = QRadialGradient(
            QPointF(body.left() + body.width() * 0.32, body.top()), body.width() * 0.55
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
        p.drawPath(path.translated(0, 1.6))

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
            # Soft and round like the cloud: a touch lighter at the top.
            fill = QLinearGradient(r.topLeft(), r.bottomLeft())
            if chip.primary:
                base = pal.primary_hover if hover else pal.primary_fill
                fill.setColorAt(0.0, base.lighter(PILL_SHINE[0]))
                fill.setColorAt(1.0, base)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawRoundedRect(r, radius, radius)
                ink = pal.primary_ink
            else:
                base = pal.chip_hover if hover else pal.chip_fill
                fill.setColorAt(0.0, base.lighter(PILL_SHINE[1]))
                fill.setColorAt(1.0, base)
                edge = pal.primary_fill if hover else pal.chip_edge
                painter.setPen(QPen(edge, 1.0))
                painter.setBrush(fill)
                painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
                ink = pal.chip_ink
            label = r.adjusted(CHIP_PAD, 0, -CHIP_PAD, 0)
            if has_icon(chip.reply):
                paint_icon(
                    painter, chip.reply, QPointF(label.left() + ICON / 2, r.center().y()), ink
                )
                label.setLeft(label.left() + ICON + ICON_GAP)
            painter.setPen(ink)
            painter.drawText(
                label, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), chip.label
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
