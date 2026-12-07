"""Shared control menu and the system tray (macOS menu bar) icon."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QAction, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from moyena.core.events import CharacterState
from moyena.ui.renderer import CharacterRenderer

log = logging.getLogger(__name__)


def character_icon(renderer: CharacterRenderer, size: int = 22) -> QIcon:
    icon = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.setDevicePixelRatio(scale)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        try:
            renderer.paint(painter, size, size, CharacterState.IDLE, t=1.0)
        finally:
            painter.end()
        icon.addPixmap(pm)
    return icon


class ControlMenu(QObject):
    """One menu used by both the overlay's right-click and the tray icon."""

    def __init__(
        self,
        *,
        on_toggle_visible: Callable[[], None],
        on_toggle_paused: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__()
        self.menu = QMenu()
        self.visibility_action = QAction("Hide Moyena", self.menu)
        self.pause_action = QAction("Pause", self.menu)
        self.quit_action = QAction("Quit Moyena", self.menu)
        self.visibility_action.triggered.connect(on_toggle_visible)
        self.pause_action.triggered.connect(on_toggle_paused)
        self.quit_action.triggered.connect(on_quit)
        self.menu.addAction(self.visibility_action)
        self.menu.addAction(self.pause_action)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)

    def refresh(self, *, visible: bool, paused: bool, can_hide: bool) -> None:
        self.visibility_action.setText("Hide Moyena" if visible else "Show Moyena")
        self.visibility_action.setEnabled(can_hide or not visible)
        self.pause_action.setText("Resume" if paused else "Pause")

    def popup(self, pos: QPoint) -> None:
        self.menu.popup(pos)


class Tray:
    """Menu bar icon. Optional: some Linux desktops have no tray."""

    def __init__(self, icon: QIcon, menu: ControlMenu) -> None:
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self._icon: QSystemTrayIcon | None = None
        if not self.available:
            log.warning("No system tray available; Hide is disabled so Moyena stays reachable")
            return
        self._icon = QSystemTrayIcon(icon)
        self._icon.setToolTip("Moyena")
        self._icon.setContextMenu(menu.menu)
        self._icon.show()

    def close(self) -> None:
        if self._icon is not None:
            self._icon.hide()
            self._icon.deleteLater()
            self._icon = None
