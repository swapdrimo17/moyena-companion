"""Shared control menu and the system tray (macOS menu bar) icon.

Milestone 1 adds the App Awareness submenu and the Interaction Mode submenu.
App names reach a menu item only through ``menu_text``, which escapes the
``&`` Qt would take for a keyboard mnemonic; nothing here logs a name.

Milestone 2 adds the Memory submenu: what memory is doing now (its title and
a label), a switch, and "Memory…" for the window where everything stored can
be looked at, exported and deleted. The submenu shows no stored value. It and
"What Moyena knows…" are the first items of the menu.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QAction, QActionGroup, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from moyena.appearance.skins import SKINS
from moyena.awareness.model import MODE_LIMITS, InteractionMode
from moyena.character.behaviours import (
    ACTIVITY_FREQUENCIES,
    EXPLORE_FREQUENCIES,
    HOP_FREQUENCIES,
)
from moyena.core.events import CharacterState
from moyena.memory.contract import MemoryState
from moyena.ui.renderer import CharacterRenderer

log = logging.getLogger(__name__)

# Phase 5B: the Movement submenu's wording.
MOVEMENT_LABELS = {
    "stationary": "Stay Put",
    "explore": "Explore a Little",
    "wander": "Roam the Whole Screen",
}
FREQUENCY_LABELS = {"fewer": "Now and Then", "normal": "Sometimes", "more": "Often"}
# Phase 5C.1: the Check-ins submenu's wording.
# "Off" also silences App Awareness moments (the policy treats them as check-ins).
CHECK_IN_LABELS = {"off": "Off (also no app moments)", "fewer": "Fewer", "normal": "Normal"}


def _mode_label(mode: InteractionMode) -> str:
    lim = MODE_LIMITS[mode]
    return (
        f"{mode.value.capitalize()}: at most {lim.max_per_hour} an hour, "
        f"{round(lim.min_gap_seconds / 60)} min apart"
    )


# Milestone 1: Interaction Mode, with each mode's limits in its label.
MODE_LABELS = {mode: _mode_label(mode) for mode in InteractionMode}

AWARENESS_EXPLANATION = (
    "With App Awareness on, Moyena reads which app is in front: its name and "
    "identifier, how long it has been in front, when you switch apps, and how "
    "long since the last keyboard or mouse input.\n\n"
    "She never reads window titles, web addresses, documents, keystrokes, the "
    "clipboard or what is on the screen.\n\n"
    "What she notices stays in memory on this Mac and is forgotten when you turn "
    "App Awareness off or quit. Apps you mark private are never named or timed. "
    "Meeting apps only make her quiet; she cannot tell whether you are sharing "
    "your screen."
)
"""Shown once, the first time App Awareness is turned on (plain text)."""

# The sentence of the explanation's last paragraph that memory does not
# change: it stays when the rest of that paragraph is reworded.
_MEETING_APPS_NOTE = (
    "Meeting apps only make her quiet; she cannot tell whether you are sharing your screen."
)


def awareness_explanation(memory_on: bool) -> str:
    """The explanation shown the first time App Awareness is turned on. With
    memory on, "forgotten when you quit" is no longer the whole truth: the
    last paragraph then says what memory keeps (the words are the Memory
    window's, read only when they are needed)."""
    if not memory_on:
        return AWARENESS_EXPLANATION
    from moyena.ui.memory_window import AWARENESS_EXPLANATION_MEMORY  # noqa: PLC0415

    kept = AWARENESS_EXPLANATION.split("\n\n")[:-1]
    return "\n\n".join([*kept, f"{AWARENESS_EXPLANATION_MEMORY} {_MEETING_APPS_NOTE}"])


PRIVATE_LIST_DAMAGED = (
    "App Awareness stays off: the private apps list in Moyena's config.toml has "
    "an entry she cannot read, so she could not keep that app private.\n\n"
    "Quit Moyena, fix or remove that entry in private_apps, then turn App "
    "Awareness on again. Moyena keeps the entry as it is until then."
)
"""Shown when App Awareness is turned on with a damaged private-app list."""

PRIVATE_LIST_DAMAGED_STATUS = "App Awareness: off (fix the private apps list in config.toml)"


def list_full_message(kind: str, limit: int) -> str:
    """Why an app was not added to the private or quiet list (plain text)."""
    title = "Private Apps" if kind == "private" else "Quiet Apps"
    return (
        f"{title} already holds {limit} apps, the most Moyena keeps. "
        f"Remove one from {title} first; nothing was added."
    )


# Milestone 2: the Memory submenu's label, by what memory is doing.
MEMORY_STATUS: dict[MemoryState, str] = {
    MemoryState.OFF: "Memory: off",
    MemoryState.ON: "Memory: on",
    MemoryState.PAUSED: "Memory: off (what was stored is kept)",
}
MEMORY_NOT_RECORDING_STATUS = "Memory: on, but not recording now (see Memory…)"

MAX_MENU_NAME = 40


def menu_text(name: str) -> str:
    """An app name or bundle id made safe for a menu item: one line, at most
    ``MAX_MENU_NAME`` characters, ``&`` doubled (not a mnemonic) and no tab
    (Qt reads text after a tab as a shortcut)."""
    text = " ".join(name.replace("\t", " ").split())
    if len(text) > MAX_MENU_NAME:
        text = text[: MAX_MENU_NAME - 1].rstrip() + "…"
    return text.replace("&", "&&")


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


@dataclass(frozen=True, slots=True)
class AwarenessActions:
    """What the App Awareness and Interaction Mode items call."""

    on_toggle: Callable[[], None]
    on_mode: Callable[[InteractionMode], None]
    on_pause: Callable[[], None]  # pause for an hour, or resume
    on_toggle_generic_names: Callable[[], None]
    on_mark_current: Callable[[str], None]  # "private" or "quiet"
    on_remove_app: Callable[[str, str], None]  # ("private" | "quiet", bundle id)
    on_toggle_feedback_store: Callable[[], None]
    on_show_knows: Callable[[], None]


@dataclass(frozen=True, slots=True)
class AwarenessMenuState:
    """What the App Awareness items show. ``current_app`` is the front app's
    display name (never a private app's); ``repr`` hides names and ids."""

    enabled: bool
    status: str
    mode: InteractionMode
    generic_names: bool
    feedback_store: bool
    pause_left_minutes: int | None = None
    current_app: str | None = None
    can_mark: bool = False
    current_is_quiet: bool = False
    private_apps: list[str] = field(default_factory=list)
    quiet_apps: list[str] = field(default_factory=list)

    def __repr__(self) -> str:
        return (
            f"AwarenessMenuState(enabled={self.enabled}, mode={self.mode.value}, "
            f"private={len(self.private_apps)}, quiet={len(self.quiet_apps)})"
        )


@dataclass(frozen=True, slots=True)
class MemoryActions:
    """What the Memory items call."""

    on_toggle: Callable[[], None]  # turn memory on (asks first) or off (asks keep or delete)
    on_show: Callable[[], None]  # open the Memory window
    on_stop_recall: Callable[[], None] | None = None  # "No look-backs", from the menu


@dataclass(frozen=True, slots=True)
class MemoryMenuState:
    """What the Memory items show: whether the user has memory on, and one
    line of fixed words about what it is doing."""

    enabled: bool
    status: str
    looks_back: bool = False  # earlier days may still come up (``RecallTalk.looks_back``)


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
        on_activity_frequency: Callable[[str], None] | None = None,
        on_toggle_arrival: Callable[[], None] | None = None,
        on_toggle_window_mode: Callable[[], None] | None = None,
        on_skin: Callable[[str], None] | None = None,
        on_movement_mode: Callable[[str], None] | None = None,
        on_movement_frequency: Callable[[str], None] | None = None,
        on_return_home: Callable[[], None] | None = None,
        on_walk: Callable[[], None] | None = None,
        on_check_ins: Callable[[str], None] | None = None,
        on_end_do_not_disturb: Callable[[], None] | None = None,
        on_start_do_not_disturb: Callable[[], None] | None = None,
        awareness: AwarenessActions | None = None,
        memory: MemoryActions | None = None,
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
        self.activity_actions: dict[str, QAction] = {}
        self.arrival_action: QAction | None = None
        self.always_visible_action: QAction | None = None
        self._add_knows_items(awareness, memory)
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
        self._add_check_in_items(on_check_ins, on_end_do_not_disturb, on_start_do_not_disturb)
        self._add_awareness_items(awareness)
        self._add_activity_items(on_activity_frequency)
        self._add_animation_items(on_hop_frequency, on_toggle_arrival, on_toggle_window_mode)
        self.skin_actions = {} if on_skin is None else self._add_skin_items(on_skin)
        self._add_movement_items(on_movement_mode, on_movement_frequency, on_return_home, on_walk)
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
        on_start_do_not_disturb: Callable[[], None] | None,
    ) -> None:
        """A Check-ins submenu: what Moyena is doing about them now (a label),
        how often (Off, Fewer, Normal), and starting "Quiet time" (the Don't
        disturb reply) or ending it early."""
        self.check_in_actions: dict[str, QAction] = {}
        self.check_in_status_action: QAction | None = None
        self.start_dnd_action: QAction | None = None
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
            "No activity check-ins and no App Awareness moments. "
            "Greetings and break reminders have their own switches"
        )
        self.check_in_actions["fewer"].setToolTip("Twice as long between proactive messages")
        if on_start_do_not_disturb is not None or on_end_do_not_disturb is not None:
            menu.addSeparator()
        if on_start_do_not_disturb is not None:
            self.start_dnd_action = QAction("Start Quiet Time", menu)
            self.start_dnd_action.triggered.connect(on_start_do_not_disturb)
            menu.addAction(self.start_dnd_action)
        if on_end_do_not_disturb is not None:
            self.end_dnd_action = QAction("End Quiet Time", menu)
            self.end_dnd_action.triggered.connect(on_end_do_not_disturb)
            menu.addAction(self.end_dnd_action)

    def refresh_check_ins(
        self, level: str, status: str, *, do_not_disturb: bool, quiet_for: str = ""
    ) -> None:
        """``quiet_for``: how long "Quiet time" lasts, as she says it."""
        if level in self.check_in_actions:
            self.check_in_actions[level].setChecked(True)
        if self.check_in_status_action is not None:
            self.check_in_status_action.setText(status)
        if self.start_dnd_action is not None:
            self.start_dnd_action.setEnabled(not do_not_disturb)
            if quiet_for:
                self.start_dnd_action.setText(f"Quiet for {quiet_for}")
        if self.end_dnd_action is not None:
            self.end_dnd_action.setEnabled(do_not_disturb)

    # -- Milestone 1: App Awareness and Interaction Mode -------------------------

    def _add_awareness_items(self, actions: AwarenessActions | None) -> None:
        """An Interaction Mode submenu and an App Awareness submenu."""
        self.mode_actions: dict[InteractionMode, QAction] = {}
        self.awareness_menu: QMenu | None = None
        self._awareness = actions
        if actions is None:
            return
        modes = self.menu.addMenu("Interaction Mode")
        modes.setToolTipsVisible(True)
        group = QActionGroup(modes)
        for mode, text in MODE_LABELS.items():
            action = QAction(text, modes)
            action.setCheckable(True)
            action.triggered.connect(lambda _c=False, m=mode: actions.on_mode(m))
            group.addAction(action)
            modes.addAction(action)
            self.mode_actions[mode] = action
        self.mode_actions[InteractionMode.QUIET].setToolTip(
            "Moyena rarely starts a conversation. A click on her always works"
        )

        menu = self.menu.addMenu("App Awareness")
        menu.setToolTipsVisible(True)
        self.awareness_menu = menu
        self.awareness_status_action = QAction("App Awareness: off", menu)
        self.awareness_status_action.setEnabled(False)  # a label, not a command
        menu.addAction(self.awareness_status_action)
        self.awareness_action = self._checkable_in(menu, "App Awareness", actions.on_toggle)
        self.awareness_action.setToolTip(
            "Reads which app is in front, for how long, switches and idle time. "
            "Never window titles, web addresses, documents, keystrokes, the clipboard "
            "or the screen. Stays on this Mac"
        )
        self.awareness_pause_action = QAction("Pause App Awareness for an Hour", menu)
        self.awareness_pause_action.triggered.connect(actions.on_pause)
        menu.addAction(self.awareness_pause_action)
        menu.addSeparator()
        self.generic_names_action = self._checkable_in(
            menu, "Use Generic App Names", actions.on_toggle_generic_names
        )
        self.generic_names_action.setToolTip('Say "your editor" instead of the app\'s name')
        self.mark_private_action = QAction("Make the Current App Private", menu)
        self.mark_private_action.triggered.connect(lambda: actions.on_mark_current("private"))
        self.mark_private_action.setToolTip("Never named, timed or kept; Moyena stays quiet in it")
        menu.addAction(self.mark_private_action)
        self.mark_quiet_action = QAction("Keep Quiet in the Current App", menu)
        self.mark_quiet_action.triggered.connect(lambda: actions.on_mark_current("quiet"))
        menu.addAction(self.mark_quiet_action)
        self.private_menu = menu.addMenu("Private Apps")
        self.quiet_menu = menu.addMenu("Quiet Apps")
        self.private_app_actions: dict[str, QAction] = {}
        self.quiet_app_actions: dict[str, QAction] = {}
        menu.addSeparator()
        self.feedback_store_action = self._checkable_in(
            menu, "Keep Reply Counts", actions.on_toggle_feedback_store
        )
        self.feedback_store_action.setToolTip(
            "Counts of how you answered, by kind of message, in a file on this Mac. "
            "No app, time or words"
        )

    def refresh_awareness(self, view: AwarenessMenuState) -> None:
        if self._awareness is None:
            return
        if view.mode in self.mode_actions:
            self.mode_actions[view.mode].setChecked(True)
        self.awareness_status_action.setText(view.status)
        self.awareness_action.setChecked(view.enabled)
        self.awareness_pause_action.setText(
            f"Resume App Awareness ({view.pause_left_minutes} min left)"
            if view.pause_left_minutes is not None
            else "Pause App Awareness for an Hour"
        )
        self.awareness_pause_action.setEnabled(view.enabled)
        self.generic_names_action.setChecked(view.generic_names)
        if view.current_app is None:
            self.mark_private_action.setText("Make the Current App Private")
            self.mark_quiet_action.setText("Keep Quiet in the Current App")
        else:
            name = menu_text(view.current_app) or "This App"
            self.mark_private_action.setText(f"Make “{name}” Private")
            self.mark_quiet_action.setText(f"Keep Quiet in “{name}”")
        self.mark_private_action.setEnabled(view.can_mark)
        self.mark_quiet_action.setEnabled(view.can_mark and not view.current_is_quiet)
        self.private_app_actions = self._fill_app_list(
            self.private_menu, "private", view.private_apps
        )
        self.quiet_app_actions = self._fill_app_list(self.quiet_menu, "quiet", view.quiet_apps)
        self.feedback_store_action.setChecked(view.feedback_store)

    def forget_current_app(self) -> None:
        """Drop the front app's name from the "Make ... Private" and "Keep
        Quiet in ..." items until the next ``refresh_awareness``."""
        if self._awareness is None:
            return
        self.mark_private_action.setText("Make the Current App Private")
        self.mark_quiet_action.setText("Keep Quiet in the Current App")
        self.mark_private_action.setEnabled(False)
        self.mark_quiet_action.setEnabled(False)

    def _fill_app_list(self, menu: QMenu, kind: str, bundle_ids: list[str]) -> dict[str, QAction]:
        """One "Remove ..." item per bundle id, or a disabled "None"."""
        assert self._awareness is not None
        on_remove = self._awareness.on_remove_app
        menu.clear()
        out: dict[str, QAction] = {}
        if not bundle_ids:
            empty = QAction("None", menu)
            empty.setEnabled(False)
            menu.addAction(empty)
            return out
        for bundle_id in bundle_ids:
            action = QAction(f"Remove {menu_text(bundle_id)}", menu)
            action.triggered.connect(lambda _c=False, b=bundle_id: on_remove(kind, b))
            menu.addAction(action)
            out[bundle_id] = action
        return out

    # -- Milestone 2: Memory -------------------------------------------------------

    def _add_knows_items(
        self, awareness: AwarenessActions | None, memory: MemoryActions | None
    ) -> None:
        """First in the menu, since it answers "what does she even remember?":
        the panel, and the Memory submenu, whose title says whether it is on."""
        self.knows_action: QAction | None = None
        if awareness is not None:
            self.knows_action = QAction("What Moyena knows…", self.menu)
            self.knows_action.triggered.connect(awareness.on_show_knows)
            self.menu.addAction(self.knows_action)
        self._add_memory_items(memory)
        if awareness is not None or memory is not None:
            self.menu.addSeparator()

    def _add_memory_items(self, actions: MemoryActions | None) -> None:
        """A Memory submenu: what it is doing now (its title, and a label in
        it), the switch, and the window."""
        self.memory_menu: QMenu | None = None
        self.memory_status_action: QAction | None = None
        self.memory_action: QAction | None = None
        self.memory_window_action: QAction | None = None
        self.stop_recall_action: QAction | None = None
        if actions is None:
            return
        menu = self.menu.addMenu(MEMORY_STATUS[MemoryState.OFF])
        menu.setToolTipsVisible(True)
        self.memory_menu = menu
        self.memory_status_action = QAction(MEMORY_STATUS[MemoryState.OFF], menu)
        self.memory_status_action.setEnabled(False)  # a label, not a command
        menu.addAction(self.memory_status_action)
        self.memory_action = self._checkable_in(menu, "Memory", actions.on_toggle)
        self.memory_action.setToolTip(
            "Keeps what you choose in one file on this Mac, so Moyena still knows it "
            "after a restart. Asks first; nothing is recorded until you agree"
        )
        self.memory_window_action = QAction("Memory…", menu)
        self.memory_window_action.setToolTip("Look at, export or delete what is stored")
        self.memory_window_action.triggered.connect(actions.on_show)
        menu.addAction(self.memory_window_action)
        if actions.on_stop_recall is not None:
            self.stop_recall_action = QAction("Stop Looking Back", menu)
            self.stop_recall_action.setToolTip(
                "Moyena brings up nothing from earlier days. Undo it in Memory…"
            )
            self.stop_recall_action.setEnabled(False)
            self.stop_recall_action.triggered.connect(actions.on_stop_recall)
            menu.addAction(self.stop_recall_action)

    def refresh_memory(self, view: MemoryMenuState) -> None:
        if self.memory_action is None or self.memory_status_action is None:
            return
        self.memory_status_action.setText(view.status)
        if self.memory_menu is not None:  # the state shows without opening the submenu
            self.memory_menu.setTitle("Memory: on" if view.enabled else "Memory: off")
        self.memory_action.setChecked(view.enabled)
        if self.stop_recall_action is not None:
            self.stop_recall_action.setEnabled(view.looks_back)

    def _checkable_in(self, menu: QMenu, text: str, on_toggle: Callable[[], None]) -> QAction:
        action = QAction(text, menu)
        action.setCheckable(True)
        action.triggered.connect(on_toggle)
        menu.addAction(action)
        return action

    def _add_activity_items(self, on_activity_frequency: Callable[[str], None] | None) -> None:
        if on_activity_frequency is None:
            return
        activities = self.menu.addMenu("Her Activities")
        group = QActionGroup(activities)
        for level in ACTIVITY_FREQUENCIES:
            action = QAction(level.replace("_", " ").capitalize(), activities)
            action.setCheckable(True)
            action.triggered.connect(lambda _c=False, lv=level: on_activity_frequency(lv))
            group.addAction(action)
            activities.addAction(action)
            self.activity_actions[level] = action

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
        on_walk: Callable[[], None] | None,
    ) -> None:
        self.walk_action: QAction | None = None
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
                "Now and then goes a short way along the screen and back. "
                "Never while you type; a click or drag stops it at once"
            )
            self.movement_actions["wander"].setToolTip(
                "The same, as far as the edges of the screen"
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
        if on_walk is not None:
            self.walk_action = QAction("Take a Walk Now", movement)
            self.walk_action.setToolTip("From one edge of the screen to the other, and home")
            self.walk_action.triggered.connect(on_walk)
            movement.addAction(self.walk_action)

    def refresh_walk(self, possible: bool) -> None:
        """Only for a character with legs, and not with Reduce Motion on."""
        if self.walk_action is not None:
            self.walk_action.setVisible(possible)

    def refresh_movement(self, *, mode: str, frequency: str) -> None:
        if mode in self.movement_actions:
            self.movement_actions[mode].setChecked(True)
        for level, action in self.movement_frequency_actions.items():
            action.setChecked(level == frequency)
            action.setEnabled(mode != "stationary")  # how often only matters when it moves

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

    def refresh_animation(
        self, *, hop_frequency: str, activity_frequency: str, arrival: bool
    ) -> None:
        if activity_frequency in self.activity_actions:
            self.activity_actions[activity_frequency].setChecked(True)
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
