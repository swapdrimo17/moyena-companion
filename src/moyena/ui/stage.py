"""The strip of screen a character walks across.

A window moves by whole pixels, and a moment before or after what is painted in
it, so feet planted on the ground would shiver if the window went along with
every step. While she walks she is therefore drawn in this window instead: wide,
transparent, and still. Her own window goes with her, empty, so whatever follows
it (the speech bubble, the saved corner) stays right.

It exists only for the length of a walk. ``leave`` ends it a moment later, when
her own window has been painted again, so she is never missing from both. That
is its own affair: it needs neither the frame timer, which may have stopped with
the walk, nor anybody to hold on to it.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

__all__ = ["Stage"]

LINGERS_MS = 50  # three frames
_open: set[Stage] = set()  # Qt does not own them, and a mouse button may be down on one


class Stage(QWidget):
    """``draw`` paints her with the painter at the corner of her own window;
    ``forward`` gets the mouse, in that window's coordinates."""

    def __init__(
        self,
        rect: QRect,
        flags: Qt.WindowType,
        draw: Callable[[QPainter], None],
        forward: Callable[[QEvent], None],
    ) -> None:
        super().__init__(None)
        self._draw, self._forward = draw, forward
        self._left = 0.0  # her window's corner, from this one's
        self._body = 0.0  # px that she stands beside the middle of that window
        self._dirty = QRect()
        self._held = False  # the mouse went down here, so its release comes here too
        self.empty = False  # over: she is drawn in her own window again
        self.frames = 0
        self.setWindowTitle("Moyena")
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(rect)
        self._leaves = QTimer(self)
        self._leaves.setSingleShot(True)
        self._leaves.setInterval(LINGERS_MS)
        self._leaves.timeout.connect(self.finish)
        _open.add(self)

    def follow(self, left: float, body: float, reach: QRect) -> None:
        """Her window's corner is at ``left`` on the screen now, and what is
        drawn stays inside ``reach`` (screen). Repaints only what changes."""
        self._left, self._body = left - self.x(), body
        now = reach.translated(-self.pos()).intersected(self.rect())
        self.update(self._dirty.united(now))
        self._dirty = now

    def leave(self) -> None:
        """She is being painted in her own window again: go once that is up."""
        self._leaves.start()

    def finish(self) -> None:
        """Go now, or, held by the mouse, wait for its release, empty."""
        self._leaves.stop()
        self.empty = True
        if self._held:
            self.update()
        else:
            self.close_now()

    def close_now(self) -> None:
        self._leaves.stop()
        if self in _open:
            _open.discard(self)
            self.hide()
            self.deleteLater()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setClipRegion(event.region())
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(event.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            if not self.empty:
                painter.translate(self._left, 0.0)
                self._draw(painter)
                self.frames += 1
        finally:
            painter.end()

    # -- the mouse, passed on ----------------------------------------------------------

    def _pass(self, event: QMouseEvent) -> None:
        at = event.position() - QPointF(self._left + self._body, 0.0)
        copy = QMouseEvent(
            event.type(),
            at,
            event.globalPosition(),
            event.button(),
            event.buttons(),
            event.modifiers(),
        )
        copy.ignore()
        self._forward(copy)
        event.setAccepted(copy.isAccepted())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() is not Qt.MouseButton.LeftButton:
            event.ignore()  # her menu comes as an event of its own
            return
        self._held = True  # before it is passed on: that ends the walk
        self._pass(event)
        self._held = event.isAccepted()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._held:
            self._pass(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._held or event.button() is not Qt.MouseButton.LeftButton:
            return
        self._held = False
        self._pass(event)
        if self.empty:
            self.finish()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        self._forward(event)
