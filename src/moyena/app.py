"""Wires the Qt-free core to the Qt UI and owns the event loop."""

from __future__ import annotations

import logging
import signal
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from types import FrameType

from PySide6.QtCore import QPoint, QSocketNotifier, Qt, QTimer
from PySide6.QtWidgets import QApplication

from moyena import config as config_mod
from moyena.character.movement import Point
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, QuitRequested, VisibilityChanged
from moyena.core.lifecycle import Lifecycle
from moyena.ui.macos import LaunchFocusGuard, make_accessory_app
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.tray import ControlMenu, Tray, character_icon

log = logging.getLogger(__name__)


class MoyenaApp:
    def __init__(
        self, qt_app: QApplication, config_path: Path, *, reset_position: bool = False
    ) -> None:
        self.qt = qt_app
        self.config_path = config_path
        self.config = config_mod.load(config_path)
        if reset_position:
            self.config = self.config.with_position(None)
        self.bus = EventBus()
        self.lifecycle = Lifecycle(self.bus)
        self.model = CharacterModel(self.bus, reaction_duration=self.config.reaction_seconds)
        self.renderer = CharacterRenderer()

        qt_app.setQuitOnLastWindowClosed(False)
        qt_app.setApplicationName("Moyena")
        make_accessory_app()
        # Qt activates Moyena in place of the app it was launched from (e.g. a
        # terminal). Hand focus straight back the first time that happens.
        self._focus_guard = LaunchFocusGuard()
        if self._focus_guard.remember():
            qt_app.applicationStateChanged.connect(self._on_app_state)

        self.overlay = OverlayWindow(
            self.model,
            self.renderer,
            height=self.config.height,
            idle_fps=self.config.idle_fps,
            active_fps=self.config.active_fps,
        )
        self.menu = ControlMenu(
            on_toggle_visible=self.toggle_visible,
            on_toggle_paused=self.toggle_paused,
            on_quit=lambda: self.lifecycle.request_quit("menu"),
        )
        self.tray = Tray(character_icon(self.renderer), self.menu)

        self.overlay.clicked.connect(self._on_click)
        self.overlay.moved.connect(self._on_moved)
        self.overlay.menu_requested.connect(self._on_menu)

        self.bus.subscribe(PausedChanged, self._on_paused)
        self.bus.subscribe(VisibilityChanged, self._on_visibility)
        self.bus.subscribe(QuitRequested, lambda _e: self.qt.quit())

        qt_app.aboutToQuit.connect(self.lifecycle.stop)
        self.lifecycle.add_shutdown_hook("close tray", self.tray.close)
        self.lifecycle.add_shutdown_hook("close overlay", self._close_overlay)
        self.lifecycle.add_shutdown_hook("save config", self._save_config)
        self._install_signal_handlers()

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        self.lifecycle.start()
        self.overlay.place(self.config.position)
        self.overlay.show()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Moyena started at (%d, %d)", self.overlay.x(), self.overlay.y())

    def run(self, on_started: Callable[[], None] | None = None) -> int:
        self.start()
        if on_started is not None:
            # Fires once the event loop has processed the first show/paint.
            QTimer.singleShot(0, on_started)
        try:
            code = self.qt.exec()
        finally:
            self.lifecycle.stop()
        return code

    def _on_app_state(self, state: Qt.ApplicationState) -> None:
        if state is Qt.ApplicationState.ApplicationActive:
            self.qt.applicationStateChanged.disconnect(self._on_app_state)
            self._focus_guard.restore()

    def _close_overlay(self) -> None:
        self.overlay.shutdown()

    def _save_config(self) -> None:
        pos = Point(self.overlay.x(), self.overlay.y())
        self.config = self.config.with_position(pos)
        config_mod.save(self.config, self.config_path)
        log.info("Saved config to %s", self.config_path)

    def _install_signal_handlers(self) -> None:
        """Route SIGINT/SIGTERM into the Qt loop without a polling timer."""
        self._sig_read, self._sig_write = socket.socketpair()
        self._sig_read.setblocking(False)
        self._sig_write.setblocking(False)
        signal.set_wakeup_fd(self._sig_write.fileno())
        self._sig_notifier = QSocketNotifier(self._sig_read.fileno(), QSocketNotifier.Type.Read)
        self._sig_notifier.activated.connect(self._drain_signal_socket)

        def handler(signum: int, _frame: FrameType | None) -> None:
            self.lifecycle.request_quit(signal.Signals(signum).name)

        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

        def restore() -> None:
            signal.set_wakeup_fd(-1)
            self._sig_notifier.setEnabled(False)
            self._sig_read.close()
            self._sig_write.close()

        self.lifecycle.add_shutdown_hook("restore signals", restore)

    def _drain_signal_socket(self) -> None:
        try:
            while self._sig_read.recv(64):
                pass
        except (BlockingIOError, OSError):
            pass

    # -- controls --------------------------------------------------------

    def toggle_visible(self) -> None:
        if self.lifecycle.visible and not self.tray.available:
            log.warning("Refusing to hide without a tray icon to bring Moyena back")
            return
        self.lifecycle.set_visible(not self.lifecycle.visible)

    def toggle_paused(self) -> None:
        self.lifecycle.set_paused(not self.lifecycle.paused)

    def _refresh_menu(self) -> None:
        self.menu.refresh(
            visible=self.lifecycle.visible,
            paused=self.lifecycle.paused,
            can_hide=self.tray.available,
        )

    # -- event handlers --------------------------------------------------

    def _on_click(self) -> None:
        if self.model.click():
            self.overlay.sync()

    def _on_moved(self, pos: QPoint) -> None:
        self.config = self.config.with_position(Point(pos.x(), pos.y()))
        try:
            config_mod.save(self.config, self.config_path)
        except OSError:
            log.exception("Could not save position")

    def _on_menu(self, pos: QPoint) -> None:
        self._refresh_menu()
        self.menu.popup(pos)

    def _on_paused(self, event: PausedChanged) -> None:
        self.model.set_paused(event.paused)
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Paused" if event.paused else "Resumed")

    def _on_visibility(self, event: VisibilityChanged) -> None:
        if event.visible:
            self.overlay.show()
            self.overlay.reclamp()
        else:
            self.overlay.hide()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Shown" if event.visible else "Hidden")


def create_qt_app(argv: list[str] | None = None) -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication(argv if argv is not None else sys.argv[:1])
