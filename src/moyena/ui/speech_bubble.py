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

Cheap: no frame timer. It repaints only when its content changes or the
pointer moves onto another chip. One single-shot timer dismisses it after its
timeout, if it has one.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from moyena.character.movement import Rect, Size
from moyena.dialogue.catalogue import plain_text
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Placement, Side, place_bubble
from moyena.ui.macos import float_above_all_spaces, make_non_activating
from moyena.ui.overlay import _native_macos_window, window_flags

log = logging.getLogger(__name__)

TAIL = 9  # tail height, px
RADIUS = 12.0
PAD = 10.0
TEXT_WIDTH = 210.0  # wrap width for the line
TEXT_PX = 13
CHIP_PX = 12
CHIP_HEIGHT = 24.0
CHIP_PAD = 10.0
CHIP_GAP = 6.0

FILL = QColor(255, 255, 255, 242)
EDGE = QColor(40, 70, 66)
INK = QColor(36, 44, 48)
CHIP_FILL = QColor(232, 244, 240)
CHIP_HOVER = QColor(205, 232, 224)
CHIP_EDGE = QColor(120, 160, 150)


def bubble_flags(mode: str = "always_visible") -> Qt.WindowType:
    """The overlay's window flags (tool window, frameless, no focus, on top)."""
    return window_flags(mode)


@dataclass(frozen=True, slots=True)
class _Chip:
    reply: Reply
    label: str
    rect: QRectF  # in bubble coordinates (body, without the tail)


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

    def __init__(self, window_mode: str = "always_visible") -> None:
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
        self._font = QFont()
        self._font.setPixelSize(TEXT_PX)
        self._chip_font = QFont()
        self._chip_font.setPixelSize(CHIP_PX)
        self._chip_font.setBold(True)
        self.text = ""
        self.chips: tuple[_Chip, ...] = ()
        self._text_rect = QRectF()
        self._body = QRectF()
        self.placement: Placement | None = None
        self._hover: int | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    # -- content ---------------------------------------------------------------

    def present(
        self,
        text: str,
        replies: Sequence[tuple[Reply, str]] = (),
        *,
        anchor: Rect,
        areas: Sequence[Rect],
        timeout: float | None = None,
    ) -> None:
        """Show ``text`` (plain) with reply chips beside ``anchor`` (the
        character's body, global coordinates). ``timeout`` seconds later it
        hides by itself (None: it stays until told to hide)."""
        self.text = plain_text(text)
        self._layout([(r, plain_text(label, 24)) for r, label in replies])
        self._hover = None
        self.follow(anchor, areas)
        self.update()
        if not self.isVisible():
            self.show()  # WA_ShowWithoutActivating: never activates
        if timeout is None:
            self._timer.stop()
        else:
            self._timer.start(max(1, round(timeout * 1000)))

    def dismiss(self) -> None:
        """Hide now (no signal)."""
        self._timer.stop()
        if self.isVisible():
            self.hide()

    @property
    def timer_active(self) -> bool:
        return self._timer.isActive()

    def _on_timeout(self) -> None:
        if self.isVisible():
            self.hide()
            self.timed_out.emit()

    def _layout(self, replies: Sequence[tuple[Reply, str]]) -> None:
        fm = QFontMetricsF(self._font)
        flags = int(Qt.TextFlag.TextWordWrap)
        text = fm.boundingRect(QRectF(0, 0, TEXT_WIDTH, 10_000), flags, self.text)
        width = max(text.width(), 40.0)
        cm = QFontMetricsF(self._chip_font)
        rows: list[list[tuple[Reply, str, float]]] = [[]]
        row_w = 0.0
        for reply, label in replies:
            w = cm.horizontalAdvance(label) + 2 * CHIP_PAD
            if rows[-1] and row_w + CHIP_GAP + w > max(TEXT_WIDTH, width):
                rows.append([])
                row_w = 0.0
            row_w += (CHIP_GAP if rows[-1] else 0.0) + w
            rows[-1].append((reply, label, w))
            width = max(width, row_w)
        chips: list[_Chip] = []
        y = PAD + text.height()
        for row in (r for r in rows if r):
            y += CHIP_GAP
            x = PAD
            for reply, label, w in row:
                chips.append(_Chip(reply, label, QRectF(x, y, w, CHIP_HEIGHT)))
                x += w + CHIP_GAP
            y += CHIP_HEIGHT
        self.chips = tuple(chips)
        self._text_rect = QRectF(PAD, PAD, width, text.height())
        self._body = QRectF(0, 0, width + 2 * PAD, y + PAD)
        self.setFixedSize(round(self._body.width()) + 1, round(self._body.height()) + TAIL + 1)

    # -- placement ----------------------------------------------------------------

    def follow(self, anchor: Rect, areas: Sequence[Rect]) -> None:
        """Re-place beside the character (it moved, rolled or was dropped)."""
        size = Size(self.width(), self.height())
        placement = place_bubble(anchor, size, areas)
        flipped = self.placement is None or placement.side is not self.placement.side
        self.placement = placement
        if (self.x(), self.y()) != (placement.position.x, placement.position.y):
            self.move(placement.position.x, placement.position.y)
        if flipped:
            self.update()

    def _body_rect(self) -> QRectF:
        below = self.placement is not None and self.placement.side is Side.BELOW
        return self._body.translated(0.5, TAIL + 0.5 if below else 0.5)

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

    # -- painting -------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            body = self._body_rect()
            painter.setPen(QPen(EDGE, 1.4))
            painter.setBrush(FILL)
            painter.drawPath(self._outline(body))
            painter.setPen(INK)
            painter.setFont(self._font)
            text = self._text_rect.translated(body.topLeft())
            painter.drawText(text, int(Qt.TextFlag.TextWordWrap), self.text)
            painter.setFont(self._chip_font)
            for i, chip in enumerate(self.chips):
                r = chip.rect.translated(body.topLeft())
                painter.setPen(QPen(CHIP_EDGE, 1.0))
                painter.setBrush(CHIP_HOVER if i == self._hover else CHIP_FILL)
                painter.drawRoundedRect(r, CHIP_HEIGHT / 2, CHIP_HEIGHT / 2)
                painter.setPen(INK)
                painter.drawText(r, int(Qt.AlignmentFlag.AlignCenter), chip.label)
        finally:
            painter.end()

    def _outline(self, body: QRectF) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(body, RADIUS, RADIUS)
        p = self.placement
        tail_x = body.left() + (p.tail_x if p is not None else body.width() / 2)
        tail = QPainterPath()
        if p is not None and p.side is Side.BELOW:
            tip, base = body.top() - TAIL, body.top() + 1
        else:
            tip, base = body.bottom() + TAIL, body.bottom() - 1
        tail.moveTo(QPointF(tail_x - 7, base))
        tail.lineTo(QPointF(tail_x + 1, tip))
        tail.lineTo(QPointF(tail_x + 7, base))
        tail.closeSubpath()
        return path.united(tail)

    # -- input -------------------------------------------------------------------------

    def _chip_at(self, x: float, y: float) -> int | None:
        origin = self._body_rect().topLeft()
        for i, chip in enumerate(self.chips):
            if chip.rect.translated(origin).contains(QPointF(x, y)):
                return i
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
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
        p = event.position()
        index = self._chip_at(p.x(), p.y())
        event.accept()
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
