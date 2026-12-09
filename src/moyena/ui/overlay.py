"""Transparent, frameless, always-on-top character window."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QContextMenuEvent,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QScreen,
    QShowEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from moyena.character.behaviours import BY_ID
from moyena.character.movement import Point, Rect, Size, constrain, restore_position
from moyena.character.state import CharacterModel
from moyena.core.events import CharacterState
from moyena.ui.macos import IS_MACOS, float_above_all_spaces
from moyena.ui.renderer import SETTLE_SECONDS, CharacterRenderer

log = logging.getLogger(__name__)

WIDTH_RATIO = 0.85


def _rect(r: QRect) -> Rect:
    return Rect(r.x(), r.y(), r.width(), r.height())


def available_areas() -> list[Rect]:
    return [_rect(s.availableGeometry()) for s in QGuiApplication.screens()]


def primary_area() -> Rect:
    screen = QGuiApplication.primaryScreen()
    return _rect(screen.availableGeometry()) if screen else Rect(0, 0, 1280, 800)


def window_flags(mode: str) -> Qt.WindowType:
    """Qt flags for a window mode. On macOS Qt gives a stay-on-top tool window
    the modal-panel level (8) and re-applies that level when it sees fit (the
    Mac check found a floating window back at 8 three seconds after show).
    So the floating mode drops the stay-on-top hint: Qt's own level for a
    plain tool window is then the floating level (3), the one we set, and
    nothing can raise it. "always_visible" keeps the hint; its level 25 is
    above Qt's 8 and held in every Mac check. Off macOS every mode stays on
    top, since nothing else would keep the window above other apps."""
    flags = (
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowDoesNotAcceptFocus
        | Qt.WindowType.NoDropShadowWindowHint
    )
    if mode != "floating" or not IS_MACOS:
        flags |= Qt.WindowType.WindowStaysOnTopHint
    return flags


def _native_macos_window() -> bool:
    """True only on macOS with Qt's Cocoa platform. Under the offscreen platform
    (tests, benchmarks) ``winId()`` is not an ``NSView``, and sending it an
    Objective-C message crashes the process."""
    return IS_MACOS and QGuiApplication.platformName() == "cocoa"


class OverlayWindow(QWidget):
    """Draws the character and turns mouse input into high-level signals.

    Signals:
        clicked: the character was clicked (not dragged)
        moved(QPoint): a drag finished at a new top-left position
        menu_requested(QPoint): a context menu was requested at a global point
    """

    clicked = Signal()
    moved = Signal(QPoint)
    menu_requested = Signal(QPoint)

    def __init__(
        self,
        model: CharacterModel,
        renderer: CharacterRenderer,
        *,
        height: int,
        idle_fps: int,
        active_fps: int,
        window_mode: str = "always_visible",
    ) -> None:
        super().__init__(None)
        self._window_mode = window_mode
        self._model = model
        self._renderer = renderer
        self._idle_interval = max(1, round(1000 / idle_fps))
        self._active_interval = max(1, round(1000 / active_fps))
        self._animating = False
        self._t0 = time.monotonic()
        self._press_global: QPoint | None = None
        self._press_window: QPoint | None = None
        self._dragging = False
        self._watching_expose = False
        self._spaces_logged = False

        self.setWindowTitle("Moyena")
        self.setWindowFlags(window_flags(window_mode))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(round(height * WIDTH_RATIO), height)

        # Frame timer: runs only while animating; interval depends on state.
        self._frame_timer = QTimer(self)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.timeout.connect(self._on_frame)
        self.frame_ticks = 0
        # After the frame timer stops (paused), a few repaints finish the pose
        # blend into the resting pose, then stop by themselves.
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._settle_frame)
        self._settle_until = 0.0
        # Single-shot timer for the model's next deadline (no polling).
        self._deadline_timer = QTimer(self)
        self._deadline_timer.setSingleShot(True)
        # Coarse timers may fire a few ms early; each early fire costs a second
        # wake-up (measured: ~1970 wake-ups/h for ~1420 ambient clips/h).
        self._deadline_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._deadline_timer.timeout.connect(self.sync)
        # Coalesces bursts of screen-change notifications.
        self._reclamp_timer = QTimer(self)
        self._reclamp_timer.setSingleShot(True)
        self._reclamp_timer.setInterval(50)
        self._reclamp_timer.timeout.connect(self.reclamp)

        app = QGuiApplication.instance()
        assert isinstance(app, QGuiApplication)
        app.screenAdded.connect(self._on_screen_added)
        app.screenRemoved.connect(lambda _s: self._reclamp_timer.start())
        app.primaryScreenChanged.connect(lambda _s: self._reclamp_timer.start())
        app.applicationStateChanged.connect(self._on_app_state)
        for screen in QGuiApplication.screens():
            self._watch_screen(screen)

    # -- geometry --------------------------------------------------------

    def _size(self) -> Size:
        return Size(self.width(), self.height())

    def place(self, saved: Point | None) -> None:
        pos = restore_position(saved, self._size(), available_areas(), primary_area())
        self.move(pos.x, pos.y)

    def reclamp(self) -> None:
        areas = available_areas()
        if not areas:
            return
        p = constrain(Point(self.x(), self.y()), self._size(), areas)
        if (p.x, p.y) != (self.x(), self.y()):
            log.info("Repositioning to (%d, %d) after screen change", p.x, p.y)
            self.move(p.x, p.y)

    def _watch_screen(self, screen: QScreen) -> None:
        screen.availableGeometryChanged.connect(lambda _r: self._reclamp_timer.start())
        screen.geometryChanged.connect(lambda _r: self._reclamp_timer.start())

    def _on_screen_added(self, screen: QScreen) -> None:
        self._watch_screen(screen)
        self._reclamp_timer.start()

    # -- animation scheduling --------------------------------------------

    def set_animating(self, animating: bool) -> None:
        """Enable or disable all periodic work. Off while hidden or paused."""
        self._animating = animating
        self.sync()

    def sync(self) -> None:
        """Apply model deadlines and choose timer settings for the state."""
        # Ambient clips are only chosen while someone can see them, so a hidden
        # or covered character has no ambient deadline and no timer at all.
        self._model.set_ambient_suspended(not (self._animating and self.is_exposed()))
        state = self._model.update()
        deadline = self._model.next_deadline()
        if deadline is not None:
            ms = max(0, int((deadline - time.monotonic()) * 1000) + 1)
            self._deadline_timer.start(ms)
        else:
            self._deadline_timer.stop()

        if not self._animating or state is CharacterState.SLEEPING or not self.is_exposed():
            # Nothing would be drawn: covered, on a locked screen, hidden or paused.
            self._frame_timer.stop()
            if self.isVisible() and self.is_exposed():
                # Long enough for the pose and the expression blends to finish.
                self._settle_until = time.monotonic() + SETTLE_SECONDS
                self._settle_timer.start(self._active_interval)
            else:
                self._settle_timer.stop()
        else:
            self._settle_timer.stop()
            fast = state in (
                CharacterState.REACTING,
                CharacterState.DRAGGING,
                CharacterState.GREETING,
            )  # SUGGESTING_BREAK sways slowly: the idle frame rate is enough
            ambient = self._model.ambient
            if ambient is not None and BY_ID[ambient.id].fast_frames:
                fast = True  # a hop moves as much as a click reaction
            interval = self._active_interval if fast else self._idle_interval
            if not self._frame_timer.isActive() or self._frame_timer.interval() != interval:
                self._frame_timer.start(interval)
        self.update()

    def is_exposed(self) -> bool:
        handle = self.windowHandle()
        return handle is not None and handle.isExposed()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        handle = self.windowHandle()
        if handle is not None and not self._watching_expose:
            # macOS reports occlusion (covered window, locked screen) as expose changes.
            handle.installEventFilter(self)
            self._watching_expose = True
        super().showEvent(event)
        if _native_macos_window():
            # Qt can recreate the NSWindow or reset its level when flags change
            # or the window is shown, so apply now (the native window exists)
            # and once more after Qt has finished showing it.
            self._float_above_all_spaces()
            QTimer.singleShot(0, self, self._float_above_all_spaces)

    @property
    def window_mode(self) -> str:
        return self._window_mode

    def set_window_mode(self, mode: str) -> None:
        """Switch between "always_visible" and the gentler "floating" (macOS)."""
        self._window_mode = mode
        flags = window_flags(mode)
        if flags != self.windowFlags():
            # Changing flags hides the window; show it again without activating
            # (WA_ShowWithoutActivating). showEvent re-applies the native settings.
            shown = self.isVisible()
            self.setWindowFlags(flags)
            if shown:
                self.show()
        elif _native_macos_window() and self.isVisible():
            self._float_above_all_spaces()

    def _on_app_state(self, _state: Qt.ApplicationState) -> None:
        """macOS: Qt resets a tool window's level when the app becomes active
        or inactive (the Mac check found the floating window at level 0 once
        launch focus was handed back). Apply ours again once Qt is done:
        straight after the event and, in case Qt's own change comes later,
        a quarter of a second after. Window properties only; never activates."""
        if _native_macos_window() and self.isVisible():
            QTimer.singleShot(0, self, self._float_above_all_spaces)
            QTimer.singleShot(250, self, self._float_above_all_spaces)

    def _float_above_all_spaces(self) -> None:
        """macOS: stay on every Space and over full-screen apps. Never activates."""
        ok = float_above_all_spaces(int(self.winId()), self._window_mode)
        if not self._spaces_logged:
            self._spaces_logged = True
            log.debug("Overlay set to show on all Spaces: %s", ok)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Expose and watched == self.windowHandle():
            self.sync()
        return False

    def _on_frame(self) -> None:
        self.frame_ticks += 1
        self.update()

    def _settle_frame(self) -> None:
        self.update()
        if time.monotonic() < self._settle_until:
            self._settle_timer.start(self._active_interval)

    def shutdown(self) -> None:
        """Stop all timers and close without scheduling another repaint."""
        self._animating = False
        timers = (self._frame_timer, self._deadline_timer, self._reclamp_timer, self._settle_timer)
        for timer in timers:
            timer.stop()
        self.hide()
        self.close()

    @property
    def frame_timer_active(self) -> bool:
        return self._frame_timer.isActive()

    @property
    def settle_timer_active(self) -> bool:
        return self._settle_timer.isActive()

    @property
    def deadline_timer_active(self) -> bool:
        return self._deadline_timer.isActive()

    # -- painting --------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            self._renderer.paint(
                painter,
                self.width(),
                self.height(),
                self._model.state,
                t=time.monotonic() - self._t0,
                reaction_progress=self._model.reaction_progress(),
                awareness=self._model.awareness,
                ambient=self._model.ambient,
                key=self._model.revision,
            )
        finally:
            painter.end()

    # -- input -----------------------------------------------------------

    def _on_character(self, event: QMouseEvent) -> bool:
        p = event.position()
        return self._renderer.hit_test(p.x(), p.y(), self.width(), self.height())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() is Qt.MouseButton.LeftButton and self._on_character(event):
            self._press_global = event.globalPosition().toPoint()
            self._press_window = self.pos()
            self._dragging = False
            event.accept()
            return
        event.ignore()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._press_global is None or self._press_window is None:
            event.ignore()
            return
        delta = event.globalPosition().toPoint() - self._press_global
        if not self._dragging:
            if delta.manhattanLength() < QApplication.startDragDistance():
                return
            self._dragging = True
            self._model.begin_drag()
            self.sync()
        target = self._press_window + delta
        p = constrain(Point(target.x(), target.y()), self._size(), available_areas())
        self.move(p.x, p.y)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() is not Qt.MouseButton.LeftButton or self._press_global is None:
            event.ignore()
            return
        was_dragging = self._dragging
        self._press_global = None
        self._press_window = None
        self._dragging = False
        if was_dragging:
            self._model.end_drag()
            self.sync()
            self.moved.emit(self.pos())
        else:
            self.clicked.emit()
        event.accept()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        self.menu_requested.emit(event.globalPos())
        event.accept()
