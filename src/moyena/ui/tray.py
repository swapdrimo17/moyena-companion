"""Shared control menu and the system tray (macOS menu bar) icon."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QAction, QActionGroup, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from moyena.appearance.skins import SKINS
from moyena.character.behaviours import EXPLORE_FREQUENCIES, HOP_FREQUENCIES
from moyena.core.events import CharacterState
from moyena.ui.renderer import CharacterRenderer

log = logging.getLogger(__name__)

# Phase 5B: the Movement submenu's wording.
MOVEMENT_LABELS = {"stationary": "Stay Put", "explore": "Explore a Little"}
FREQUENCY_LABELS = {"fewer": "Now and Then", "normal": "Sometimes", "more": "Often"}
# Phase 5C.1: the Check-ins submenu's wording.
CHECK_IN_LABELS = {"off": "Off", "fewer": "Fewer", "normal": "Normal"}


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

    def __init__(  # noqa: PLR0915 (one flat list of menu items)
        self,
        *,
        on_toggle_visible: Callable[[], None],
        on_toggle_paused: Callable[[], None],
        on_quit: Callable[[], None],
        on_toggle_camera: Callable[[], None] | None = None,
        on_diagnostics: Callable[[], None] | None = None,
        on_toggle_quiet: Callable[[], None] | None = None,
        on_toggle_break_reminder: Callable[[], None] | None = None,
        on_reset_baseline: Callable[[], None] | None = None,
        on_toggle_calm: Callable[[], None] | None = None,
        on_hop_frequency: Callable[[str], None] | None = None,
        on_toggle_arrival: Callable[[], None] | None = None,
        on_toggle_window_mode: Callable[[], None] | None = None,
        on_skin: Callable[[str], None] | None = None,
        on_movement_mode: Callable[[str], None] | None = None,
        on_movement_frequency: Callable[[str], None] | None = None,
        on_return_home: Callable[[], None] | None = None,
        on_check_ins: Callable[[str], None] | None = None,
        on_end_do_not_disturb: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.menu = QMenu()
        self.camera_status_action: QAction | None = None
        self.camera_action: QAction | None = None
        self.diagnostics_action: QAction | None = None
        self.quiet_action: QAction | None = None
        self.break_reminder_action: QAction | None = None
        self.calm_action: QAction | None = None
        self.reset_baseline_action: QAction | None = None
        self.hop_actions: dict[str, QAction] = {}
        self.arrival_action: QAction | None = None
        self.always_visible_action: QAction | None = None
        if on_toggle_camera is not None:
            self.camera_status_action = QAction("Camera: off", self.menu)
            self.camera_status_action.setEnabled(False)  # a label, not a command
            self.camera_action = QAction("Turn Camera On", self.menu)
            self.camera_action.triggered.connect(on_toggle_camera)
            self.menu.addAction(self.camera_status_action)
            self.menu.addAction(self.camera_action)
            self.menu.addSeparator()
        if on_toggle_quiet is not None:
            self.quiet_action = self._checkable("Quiet Mode", on_toggle_quiet)
        if on_toggle_break_reminder is not None:
            self.break_reminder_action = self._checkable(
                "Break Reminders", on_toggle_break_reminder
            )
        if on_toggle_calm is not None:
            self.calm_action = self._checkable("Calm Mode", on_toggle_calm)
            self.calm_action.setToolTip("Only breathing and blinking; no other idle animation")
        self._add_check_in_items(on_check_ins, on_end_do_not_disturb)
        self._add_animation_items(on_hop_frequency, on_toggle_arrival, on_toggle_window_mode)
        self.skin_actions = {} if on_skin is None else self._add_skin_items(on_skin)
        self._add_movement_items(on_movement_mode, on_movement_frequency, on_return_home)
        if on_reset_baseline is not None:
            self.reset_baseline_action = QAction("Forget What Moyena Learned", self.menu)
            self.reset_baseline_action.setToolTip(
                "Clears the in-memory personal baseline (eye and blink measurements)"
            )
            self.reset_baseline_action.triggered.connect(on_reset_baseline)
            self.menu.addAction(self.reset_baseline_action)
        if on_diagnostics is not None:
            self.diagnostics_action = QAction("Diagnostics…", self.menu)
            self.diagnostics_action.triggered.connect(on_diagnostics)
            self.menu.addAction(self.diagnostics_action)
        if on_toggle_quiet or on_reset_baseline or on_diagnostics:
            self.menu.addSeparator()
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

    # -- Phase 5C.1: check-ins --------------------------------------------------

    def _add_check_in_items(
        self,
        on_level: Callable[[str], None] | None,
        on_end_do_not_disturb: Callable[[], None] | None,
    ) -> None:
        """A Check-ins submenu: what Moyena is doing about them now (a label),
        how often (Off, Fewer, Normal), and ending "Quiet time" (the Don't
        disturb reply) early."""
        self.check_in_actions: dict[str, QAction] = {}
        self.check_in_status_action: QAction | None = None
        self.end_dnd_action: QAction | None = None
        if on_level is None:
            return
        menu = self.menu.addMenu("Check-ins")
        menu.setToolTipsVisible(True)
        self.check_in_menu = menu
        self.check_in_status_action = QAction("Check-ins: normal", menu)
        self.check_in_status_action.setEnabled(False)  # a label, not a command
        menu.addAction(self.check_in_status_action)
        menu.addSeparator()
        group = QActionGroup(menu)
        for level, text in CHECK_IN_LABELS.items():
            action = QAction(text, menu)
            action.setCheckable(True)
            action.triggered.connect(lambda _c=False, lv=level: on_level(lv))
            group.addAction(action)
            menu.addAction(action)
            self.check_in_actions[level] = action
        self.check_in_actions["off"].setToolTip(
            "No activity check-ins. Greetings and break reminders have their own switches"
        )
        self.check_in_actions["fewer"].setToolTip("Twice as long between proactive messages")
        if on_end_do_not_disturb is not None:
            menu.addSeparator()
            self.end_dnd_action = QAction("End Quiet Time", menu)
            self.end_dnd_action.triggered.connect(on_end_do_not_disturb)
            menu.addAction(self.end_dnd_action)

    def refresh_check_ins(self, level: str, status: str, *, do_not_disturb: bool) -> None:
        if level in self.check_in_actions:
            self.check_in_actions[level].setChecked(True)
        if self.check_in_status_action is not None:
            self.check_in_status_action.setText(status)
        if self.end_dnd_action is not None:
            self.end_dnd_action.setEnabled(do_not_disturb)

    def _add_animation_items(
        self,
        on_hop_frequency: Callable[[str], None] | None,
        on_toggle_arrival: Callable[[], None] | None,
        on_toggle_window_mode: Callable[[], None] | None,
    ) -> None:
        if on_hop_frequency is not None:
            hops = self.menu.addMenu("Hops")
            group = QActionGroup(hops)
            for level in HOP_FREQUENCIES:
                action = QAction(level.capitalize(), hops)
                action.setCheckable(True)
                action.triggered.connect(lambda _c=False, lv=level: on_hop_frequency(lv))
                group.addAction(action)
                hops.addAction(action)
                self.hop_actions[level] = action
        if on_toggle_arrival is not None:
            self.arrival_action = self._checkable("Jump When Switching Apps", on_toggle_arrival)
            self.arrival_action.setToolTip("One jump when you switch app or desktop")
        if on_toggle_window_mode is not None:
            self.always_visible_action = self._checkable(
                "Keep Above Everything", on_toggle_window_mode
            )
            self.always_visible_action.setToolTip(
                "On: above every app, full-screen ones included. "
                "Off: a gentler level, below menus, dialogs and alerts"
            )

    # -- Phase 5A: appearance ------------------------------------------------

    def _add_skin_items(self, on_skin: Callable[[str], None]) -> dict[str, QAction]:
        """An Appearance submenu; prototypes are marked as such."""
        actions: dict[str, QAction] = {}
        appearance = self.menu.addMenu("Appearance")
        group = QActionGroup(appearance)
        for skin_id, skin in SKINS.items():
            label = skin.name if skin.approved else f"{skin.name} (prototype)"
            action = QAction(label, appearance)
            action.setCheckable(True)
            action.setToolTip(skin.description)
            action.triggered.connect(lambda _c=False, sid=skin_id: on_skin(sid))
            group.addAction(action)
            appearance.addAction(action)
            actions[skin_id] = action
        return actions

    def refresh_skin(self, skin_id: str) -> None:
        if skin_id in self.skin_actions:
            self.skin_actions[skin_id].setChecked(True)

    # -- Phase 5B: autonomous movement ----------------------------------------

    def _add_movement_items(
        self,
        on_mode: Callable[[str], None] | None,
        on_frequency: Callable[[str], None] | None,
        on_return_home: Callable[[], None] | None,
    ) -> None:
        self.movement_actions: dict[str, QAction] = {}
        self.movement_frequency_actions: dict[str, QAction] = {}
        self.return_home_action: QAction | None = None
        if on_mode is None and on_return_home is None:
            return
        movement = self.menu.addMenu("Movement")
        if on_mode is not None:
            modes = QActionGroup(movement)
            for mode, text in MOVEMENT_LABELS.items():
                action = QAction(text, movement)
                action.setCheckable(True)
                action.triggered.connect(lambda _c=False, m=mode: on_mode(m))
                modes.addAction(action)
                movement.addAction(action)
                self.movement_actions[mode] = action
            self.movement_actions["explore"].setToolTip(
                "Now and then rolls a short way along the screen and back. "
                "Never while you type; a click or drag stops it at once"
            )
        if on_frequency is not None:
            movement.addSeparator()
            levels = QActionGroup(movement)
            for level in EXPLORE_FREQUENCIES:
                action = QAction(FREQUENCY_LABELS.get(level, level), movement)
                action.setCheckable(True)
                action.triggered.connect(lambda _c=False, lv=level: on_frequency(lv))
                levels.addAction(action)
                movement.addAction(action)
                self.movement_frequency_actions[level] = action
        if on_return_home is not None:
            movement.addSeparator()
            self.return_home_action = QAction("Return to Resting Place", movement)
            self.return_home_action.setToolTip("Back to where you last put Moyena")
            self.return_home_action.triggered.connect(on_return_home)
            movement.addAction(self.return_home_action)

    def refresh_movement(self, *, mode: str, frequency: str) -> None:
        if mode in self.movement_actions:
            self.movement_actions[mode].setChecked(True)
        for level, action in self.movement_frequency_actions.items():
            action.setChecked(level == frequency)
            action.setEnabled(mode == "explore")  # how often only matters when it moves

    # -------------------------------------------------------------------------

    def _checkable(self, text: str, on_toggle: Callable[[], None]) -> QAction:
        action = QAction(text, self.menu)
        action.setCheckable(True)
        action.triggered.connect(on_toggle)
        self.menu.addAction(action)
        return action

    def refresh(self, *, visible: bool, paused: bool, can_hide: bool) -> None:
        self.visibility_action.setText("Hide Moyena" if visible else "Show Moyena")
        self.visibility_action.setEnabled(can_hide or not visible)
        self.pause_action.setText("Resume" if paused else "Pause")

    def refresh_camera(self, *, enabled: bool, status: str) -> None:
        if self.camera_action is None or self.camera_status_action is None:
            return
        self.camera_action.setText("Turn Camera Off" if enabled else "Turn Camera On")
        self.camera_status_action.setText(f"Camera: {status}")

    def refresh_quiet(self, quiet: bool) -> None:
        if self.quiet_action is not None:
            self.quiet_action.setChecked(quiet)

    def refresh_calm(self, calm: bool) -> None:
        if self.calm_action is not None:
            self.calm_action.setChecked(calm)

    def refresh_animation(self, *, hop_frequency: str, arrival: bool) -> None:
        if hop_frequency in self.hop_actions:
            self.hop_actions[hop_frequency].setChecked(True)
        if self.arrival_action is not None:
            self.arrival_action.setChecked(arrival)

    def refresh_window_mode(self, mode: str) -> None:
        if self.always_visible_action is not None:
            self.always_visible_action.setChecked(mode == "always_visible")

    def refresh_break_reminder(self, enabled: bool, minutes: int) -> None:
        if self.break_reminder_action is not None:
            self.break_reminder_action.setChecked(enabled)
            self.break_reminder_action.setToolTip(
                f"Suggest a break after {minutes} min of continuous activity "
                "(change the interval in config.toml)"
            )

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

    def set_icon(self, icon: QIcon) -> None:
        """Phase 5A: the icon follows the chosen skin."""
        if self._icon is not None:
            self._icon.setIcon(icon)

    def close(self) -> None:
        if self._icon is not None:
            self._icon.hide()
            self._icon.deleteLater()
            self._icon = None
