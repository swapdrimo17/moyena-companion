"""Wires the Qt-free core to the Qt UI and owns the event loop.

Milestone 1, App Awareness: the settings live in ``config.awareness`` and
reach the sensor, tracker, working memory and policy through
``StateController.set_awareness`` (at start and on every change, see
``_set_awareness``). The App Awareness menu, "Not while I'm in this app"
(``QuietAppRequested``), "What do you know?" (``TransparencyRequested``) and
the "What Moyena knows" panel (``KnowsPanel``) are wired here. No app name or
bundle id is logged.
"""

from __future__ import annotations

import logging
import math
import signal
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from enum import Enum
from pathlib import Path
from types import FrameType
from typing import TypeVar

from PySide6.QtCore import QPoint, QSocketNotifier, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from moyena import config as config_mod
from moyena.appearance.skins import skin_named
from moyena.awareness.apps import AppSensor
from moyena.awareness.model import PRIVATE_APP, AppIdentity, InteractionMode
from moyena.character.interactions import InteractionKind
from moyena.character.movement import Point
from moyena.character.perception_reactions import PerceptionReactions
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    AwarenessChanged,
    CharacterState,
    PausedChanged,
    QuitRequested,
    ReduceMotionChanged,
    VisibilityChanged,
)
from moyena.core.lifecycle import Lifecycle
from moyena.dialogue.feedback import QuietAppRequested, TransparencyRequested
from moyena.dialogue.feedback_store import FILENAME as FEEDBACK_FILENAME
from moyena.dialogue.feedback_store import FeedbackRow, FeedbackStore
from moyena.interpretation.presence import Presence, PresenceTracker
from moyena.perception.isolation.errors import WORKER_LOST_HELP
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySource
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.pacing import FILENAME as PACING_FILENAME
from moyena.state.pacing import PacingStore
from moyena.state.policy import PolicyConfig
from moyena.state.schema import ActivityState, ComputerState
from moyena.ui.diagnostics import DiagnosticsPanel
from moyena.ui.knows_panel import KnowsPanel
from moyena.ui.macos import (
    IS_MACOS,
    DisplayOptionsWatcher,
    LaunchFocusGuard,
    SwitchWatcher,
    make_accessory_app,
    prepare_qt_environment,
    reduce_motion_enabled,
)
from moyena.ui.overlay import OverlayWindow
from moyena.ui.perception_controller import (
    CameraFactory,
    ExtractorFactory,
    PerceptionController,
)
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech import SpeechController
from moyena.ui.state_controller import StateController
from moyena.ui.tray import (
    AWARENESS_EXPLANATION,
    PRIVATE_LIST_DAMAGED,
    PRIVATE_LIST_DAMAGED_STATUS,
    AwarenessActions,
    AwarenessMenuState,
    ControlMenu,
    Tray,
    character_icon,
    list_full_message,
)

log = logging.getLogger(__name__)

# Notifications closer together than this are one switch (a swipe posts a Space
# change and an app activation, sometimes well apart on a slow swipe).
SWITCH_BURST = 1.0
SWITCH_STARTUP_GRACE = 2.0  # seconds after start when switches are not the user's
# During a Space swipe macOS briefly reports the window as not exposed, and a
# hidden character does not animate. Retry this often, for this long, until
# the window is drawn on the new Space again.
ARRIVAL_RETRY_MS = 40
ARRIVAL_RETRY_FOR = 1.5
ARRIVAL_NOT_SEEN = "ambient is not running"
AWARENESS_PAUSE_SECONDS = 3600.0  # "Pause App Awareness for an Hour"

_CAMERA_STATUS = {
    CameraState.DISABLED: "off",
    CameraState.AWAITING_PERMISSION: "waiting for permission",
    CameraState.STARTING: "starting",
    CameraState.ACTIVE: "on",
    CameraState.RECONNECTING: "reconnecting",
    CameraState.UNAVAILABLE: "unavailable",
    CameraState.PERMISSION_DENIED: "access denied",
    CameraState.ISOLATION_UNAVAILABLE: "off (privacy isolation could not be set up)",
    CameraState.STOPPING: "turning off",
    CameraState.RELEASE_UNCONFIRMED: "stopping; release not confirmed",
}


class MoyenaApp:
    def __init__(
        self,
        qt_app: QApplication,
        config_path: Path,
        *,
        reset_position: bool = False,
        diagnostics: bool | None = None,
        camera_factory: CameraFactory | None = None,
        extractor_factory: ExtractorFactory | None = None,
        activity_source: ActivitySource | None = None,
        policy_config: PolicyConfig | None = None,
        app_sensor: AppSensor | None = None,
        feedback_path: Path | None = None,
    ) -> None:
        """``app_sensor``: the front-app sensor (macOS by default; tests pass a
        fake). ``feedback_path``: where the opt-in reply counts live; by
        default the data directory for the default config, otherwise beside
        ``config_path``."""
        self.qt = qt_app
        self.config_path = config_path
        self.config = config_mod.load(config_path)
        if reset_position:
            self.config = self.config.with_position(None)
        self.bus = EventBus()
        self.lifecycle = Lifecycle(self.bus)
        self.model = self._create_model()
        self.renderer = self._create_renderer()

        qt_app.setQuitOnLastWindowClosed(False)
        qt_app.setApplicationName("Moyena")
        make_accessory_app()
        # create_qt_app stops Qt activating Moyena in place of the app it was
        # launched from (e.g. a terminal). Should it happen anyway, hand focus
        # back and check that it stuck, but only until the user acts.
        self.focus_guard = LaunchFocusGuard()
        self.focus_guard.start(qt_app)

        self.overlay = self._create_overlay()
        # Perception: camera -> observations -> presence -> character reactions.
        settings = self.config.perception
        self.perception = PerceptionController(
            self.bus,
            self.lifecycle,
            settings,
            config_mod.model_path(settings),
            camera_factory=camera_factory,
            extractor_factory=extractor_factory,
            absence_confirmed=lambda: self.presence.absence_confirmed,
        )
        self.presence = PresenceTracker(self.bus)
        self.presence.attach()
        # Camera badge only; greetings and break offers come from the policy.
        self.reactions = PerceptionReactions(
            self.bus, self.model, greet=False, on_change=self._sync_overlay
        )
        self.reactions.attach()
        # Milestone 1: the opt-in reply counts, the policy's feedback sink.
        if feedback_path is None and config_path != config_mod.default_config_path():
            feedback_path = config_path.with_name(FEEDBACK_FILENAME)
        self.feedback_store = FeedbackStore(
            feedback_path, enabled=self.config.awareness.feedback_store
        )
        # Human state: works with or without the camera.
        self.state = StateController(
            self.bus,
            activity_source=activity_source,
            policy_config=policy_config,
            absence_confirmed=lambda: self.presence.absence_confirmed,
            app_sensor=app_sensor,
            feedback=self.feedback_store,
            camera_present=self._camera_present,
        )
        prefs = self.config.companion
        self.state.set_quiet(prefs.quiet_mode)
        self._attach_awareness()
        self.state_reactions, self.speech = self._attach_proactive(prefs)
        # After the user's preferences: Don't disturb comes back capped at
        # their own setting, not the default.
        self._restore_pacing()
        self._context_unsubscribe = self._attach_character_context()
        self.diagnostics_enabled = settings.diagnostics if diagnostics is None else diagnostics
        self.diagnostics: DiagnosticsPanel | None = None

        self.menu = self._build_menu()
        # The menu bar or right-click menu opening is the user's; so is
        # whatever they pick from it (diagnostics): focus is theirs to give.
        self.menu.menu.aboutToShow.connect(self.focus_guard.user_acted)
        self.menu.menu.aboutToShow.connect(self._refresh_menu)  # tray too: live status
        self.tray = Tray(character_icon(self.renderer), self.menu)

        self.overlay.clicked.connect(self._on_click)
        self.overlay.moved.connect(self._on_moved)
        self.overlay.menu_requested.connect(self._on_menu)

        self.bus.subscribe(PausedChanged, self._on_paused)
        self.bus.subscribe(VisibilityChanged, self._on_visibility)
        self.bus.subscribe(QuitRequested, lambda _e: self.qt.quit())
        self.bus.subscribe(AwarenessChanged, lambda _e: self._sync_overlay())
        self.perception.state_changed.connect(self._refresh_menu)

        self._add_shutdown_hooks(qt_app)
        self._install_signal_handlers()

    def _add_shutdown_hooks(self, qt_app: QApplication) -> None:
        qt_app.aboutToQuit.connect(self.lifecycle.stop)
        self.lifecycle.add_shutdown_hook("close tray", self.tray.close)
        self.lifecycle.add_shutdown_hook("close overlay", self._close_overlay)
        self.lifecycle.add_shutdown_hook("close speech bubble", self.speech.shutdown)
        self.lifecycle.add_shutdown_hook("save config", self._save_config)
        self.lifecycle.add_shutdown_hook("log switch timing", self._log_switch_timing)
        self.lifecycle.add_shutdown_hook("stop human state", self.state.stop)
        self.lifecycle.add_shutdown_hook("close app awareness panel", self._close_knows_panel)
        self.lifecycle.add_shutdown_hook("detach character context", self._context_unsubscribe)
        # Hooks run newest first: the camera is released before anything else.
        self.lifecycle.add_shutdown_hook("close diagnostics", self._close_diagnostics)
        self.lifecycle.add_shutdown_hook("stop perception", self._stop_perception)

    def _attach_proactive(
        self, prefs: config_mod.CompanionSettings
    ) -> tuple[StateReactions, SpeechController]:
        """Policy decisions -> the character -> (Phase 5C.1) words in a speech
        bubble beside it: predefined lines, no model."""
        policy = self.state.engine.policy
        policy.set_session_reminder(prefs.break_reminder, prefs.break_reminder_minutes)
        policy.set_dialogue_preferences(
            frequency=prefs.check_ins,
            check_in_minutes=prefs.check_in_minutes,
            do_not_disturb_minutes=prefs.do_not_disturb_minutes,
            remind_later_minutes=prefs.remind_later_minutes,
        )
        reactions = StateReactions(
            self.bus, self.model, on_change=self._sync_overlay, policy=policy
        )
        reactions.attach()
        speech = SpeechController(
            self.bus,
            self.model,
            policy,
            self.overlay,
            self.renderer,
            on_dismiss=self.dismiss_offer,
            calm=lambda: self.config.character.calm_mode,
            reduce_motion=lambda: self._reduce_motion,
        )
        speech.attach()
        reactions.on_presented = speech.present
        self.bus.subscribe(OfferWithdrawn, self._on_offer_withdrawn)
        return reactions, speech

    def _attach_awareness(self) -> None:
        """App Awareness as the config has it (off unless the user turned it
        on), and the reply counts kept so far seeding the policy."""
        self.state.policy.seed_preferences(self.feedback_store.positive_counts())
        self.confirm_awareness: Callable[[str], bool] = self._ask_to_turn_on_awareness
        self.tell_user: Callable[[str], None] = self._show_message
        self.knows_panel: KnowsPanel | None = None
        self._awareness_pause_timer = QTimer(self.qt)
        self._awareness_pause_timer.setSingleShot(True)
        self._awareness_pause_timer.timeout.connect(self.resume_awareness)
        self._awareness_paused_until: float | None = None
        self._menu_app: AppIdentity | None = None  # the app the menu offers to mark
        self.state.set_awareness(self.config.awareness)
        self.bus.subscribe(QuietAppRequested, self._on_quiet_app_requested)
        self.bus.subscribe(TransparencyRequested, lambda _e: self.show_knows_panel())

    def _restore_pacing(self) -> None:
        """Don't disturb and the mode's pacing hold across a restart. Called
        once the policy has the user's preferences (``_attach_proactive``):
        the time left is capped at their Don't disturb setting. Beside a
        non-default config (tests, a second copy), like the reply counts, so
        one copy never inherits another's pacing."""
        pacing_path = None
        if self.config_path != config_mod.default_config_path():
            pacing_path = self.config_path.with_name(PACING_FILENAME)
        self.pacing_store = PacingStore(pacing_path)
        policy = self.state.policy
        policy.restore_pacing(self.pacing_store.load(), time.monotonic(), time.time())
        policy.on_pacing_change = self._save_pacing
        self.lifecycle.add_shutdown_hook("save pacing", self._save_pacing)

    def _save_pacing(self) -> None:
        self.pacing_store.save(self.state.policy.pacing(time.monotonic(), time.time()))

    def _create_model(self) -> CharacterModel:
        model = CharacterModel(
            self.bus,
            reaction_duration=self.config.reaction_seconds,
            ambient=True,
            personality=self.config.character.personality,
        )
        ch = self.config.character
        model.set_preferences(hop_frequency=ch.hop_frequency, arrival=ch.arrival_jump)
        log.info("Character seed %d", model.seed)  # quote it in bug reports
        return model

    def _create_renderer(self) -> CharacterRenderer:
        # The system's Reduce Motion setting, read once here and again when
        # it changes (``refresh_reduce_motion``); never per frame.
        self._reduce_motion = reduce_motion_enabled()
        renderer = CharacterRenderer(skin_named(self.config.character.skin))  # Phase 5A
        renderer.set_motion_preferences(  # Phase 5C.2: Moyena's reactions
            calm=self.config.character.calm_mode,
            reduced=self._reduce_motion,
            quiet=self.config.companion.quiet_mode,
        )
        return renderer

    def _create_overlay(self) -> OverlayWindow:
        overlay = OverlayWindow(
            self.model,
            self.renderer,
            height=self.config.height,
            idle_fps=self.config.idle_fps,
            active_fps=self.config.active_fps,
            window_mode=self.config.window_mode,
        )
        mv = self.config.movement  # Phase 5B: stationary unless the user opted in
        self.model.set_movement(mv.frequency if mv.explores else None)
        overlay.set_movement(mv.explores, mv.range_fraction)
        return overlay

    def _attach_character_context(self) -> Callable[[], None]:
        """The character's ambient behaviour follows the existing human-state
        output (which works with the camera off); it never asks for more sensing."""
        self.model.set_context(
            quiet=self.config.companion.quiet_mode, calm=self.config.character.calm_mode
        )
        return self.bus.subscribe(HumanStateUpdated, self._on_human_state)

    def _build_menu(self) -> ControlMenu:
        prefs = self.config.companion
        menu = ControlMenu(
            on_toggle_visible=self.toggle_visible,
            on_toggle_paused=self.toggle_paused,
            on_quit=lambda: self.lifecycle.request_quit("menu"),
            on_toggle_camera=self.perception.toggle,
            on_diagnostics=self.show_diagnostics if self.diagnostics_enabled else None,
            on_toggle_quiet=self.toggle_quiet,
            on_toggle_break_reminder=self.toggle_break_reminder,
            on_reset_baseline=self.state.reset_baseline,
            on_toggle_calm=self.toggle_calm,
            on_hop_frequency=self.set_hop_frequency,
            on_toggle_arrival=self.toggle_arrival,
            on_toggle_window_mode=self.toggle_window_mode if IS_MACOS else None,
            on_skin=self.set_skin,  # Phase 5A
            on_movement_mode=self.set_movement_mode,
            on_movement_frequency=self.set_movement_frequency,
            on_return_home=self.return_to_resting_place,
            on_check_ins=self.set_check_ins,  # Phase 5C.1
            on_end_do_not_disturb=self.end_do_not_disturb,
            awareness=AwarenessActions(  # Milestone 1
                on_toggle=self.toggle_awareness,
                on_mode=self.set_interaction_mode,
                on_pause=self.toggle_awareness_pause,
                on_toggle_generic_names=self.toggle_generic_names,
                on_mark_current=self.mark_current_app,
                on_remove_app=self.remove_listed_app,
                on_toggle_feedback_store=self.toggle_feedback_store,
                on_show_knows=self.show_knows_panel,
            ),
        )
        menu.refresh_quiet(prefs.quiet_mode)
        menu.refresh_calm(self.config.character.calm_mode)
        menu.refresh_animation(
            hop_frequency=self.config.character.hop_frequency,
            arrival=self.config.character.arrival_jump,
        )
        menu.refresh_window_mode(self.config.window_mode)
        menu.refresh_skin(self.renderer.skin.id)  # Phase 5A
        menu.refresh_movement(
            mode=self.config.movement.mode, frequency=self.config.movement.frequency
        )
        menu.refresh_break_reminder(prefs.break_reminder, prefs.break_reminder_minutes)
        return menu

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        self.lifecycle.start()
        self.state.start()
        self.overlay.place(self.config.position)
        self.overlay.show()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        self._watch_switches()
        self._watch_display_options()
        # Once, when the start-up is over: the first speech bubble's one-off
        # set-up, so it does not hold up her frames when it appears.
        self.speech.bubble.prewarm_soon()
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

    def _close_overlay(self) -> None:
        self.overlay.shutdown()

    def _save_config(self) -> None:
        # Phase 5B: the resting place (where the user put it), not wherever an
        # exploration happens to have left it.
        pos = self.overlay.resting_position
        self.config = self.config.with_position(pos)
        try:
            config_mod.save(self.config, self.config_path)
        except ValueError:
            log.error("Could not save the config: a setting cannot be written")
            return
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

    def toggle_quiet(self) -> None:
        self.state.set_quiet(not self.state.quiet)
        self.menu.refresh_quiet(self.state.quiet)
        # Quiet mode withdraws an offer on screen; that is not the user's "not
        # now", so it ends CANCELLED and no dismissal snooze is applied.
        if self.state.quiet and self.model.withdraw_suggestion():
            self.overlay.sync()
        if self.state.quiet:
            self.speech.hide("quiet mode")  # a greeting's words too
        if self.model.set_context(quiet=self.state.quiet):
            self.overlay.sync()
        self.renderer.set_motion_preferences(quiet=self.state.quiet)
        self._save_preferences(quiet_mode=self.state.quiet)

    def toggle_calm(self) -> None:
        calm = not self.config.character.calm_mode
        if self.model.set_context(calm=calm):
            self.overlay.sync()
        self.renderer.set_motion_preferences(calm=calm)
        self.menu.refresh_calm(calm)
        self.config = self.config.with_character(calm_mode=calm)
        self._save_config_now("calm mode")

    def set_hop_frequency(self, level: str) -> None:
        self.config = self.config.with_character(hop_frequency=level)
        self._apply_animation_preferences()
        self._save_config_now("hop frequency")

    def toggle_arrival(self) -> None:
        self.config = self.config.with_character(
            arrival_jump=not self.config.character.arrival_jump
        )
        self._apply_animation_preferences()
        self._save_config_now("arrival jump")

    def _apply_animation_preferences(self) -> None:
        ch = self.config.character
        self.model.set_preferences(hop_frequency=ch.hop_frequency, arrival=ch.arrival_jump)
        self.menu.refresh_animation(hop_frequency=ch.hop_frequency, arrival=ch.arrival_jump)
        log.info("Hops %s; arrival jump %s", ch.hop_frequency, "on" if ch.arrival_jump else "off")

    # -- Phase 5A: appearance --------------------------------------------

    def set_skin(self, skin_id: str) -> None:
        """Switch the character's appearance preset and save it. Behaviour,
        expression and blinking carry on unchanged."""
        skin = skin_named(skin_id)
        self.renderer.set_skin(skin)
        self.config = self.config.with_character(skin=skin.id)
        self.menu.refresh_skin(skin.id)
        self.tray.set_icon(character_icon(self.renderer))
        self.overlay.update()
        self._save_config_now("skin")
        log.info("Skin %s", skin.id)

    # --------------------------------------------------------------------
    # -- Phase 5B: autonomous movement ----------------------------------------

    def set_movement_mode(self, mode: str) -> None:
        """ "stationary" (the default) or "explore"."""
        self.config = self.config.with_movement(mode=mode)
        self._apply_movement()
        self._save_config_now("movement")

    def set_movement_frequency(self, level: str) -> None:
        self.config = self.config.with_movement(frequency=level)
        self._apply_movement()
        self._save_config_now("movement frequency")

    def return_to_resting_place(self) -> None:
        self.overlay.return_home()

    def _apply_movement(self) -> None:
        mv = self.config.movement
        self.model.set_movement(mv.frequency if mv.explores else None)
        self.overlay.set_movement(mv.explores, mv.range_fraction)
        self.menu.refresh_movement(mode=mv.mode, frequency=mv.frequency)
        log.info("Movement %s (%s, range %.0f%%)", mv.mode, mv.frequency, mv.range_fraction * 100)

    # -------------------------------------------------------------------------

    def toggle_window_mode(self) -> None:
        mode = "floating" if self.config.window_mode == "always_visible" else "always_visible"
        self.config = replace(self.config, window_mode=mode)
        self.overlay.set_window_mode(mode)
        self.speech.set_window_mode(mode)
        self.menu.refresh_window_mode(mode)
        self._save_config_now("window mode")
        log.info("Window mode %s", mode)

    # -- Phase 5C.1: check-ins ----------------------------------------------

    def set_check_ins(self, level: str) -> None:
        """How often Moyena checks in: "off", "fewer" or "normal"."""
        self.state.engine.policy.set_frequency(level)
        if (
            level == "off"
            and self.model.state is CharacterState.CHECKING_IN
            and self.model.withdraw_suggestion()  # not the user's "no": CANCELLED
        ):
            self.overlay.sync()
        self._save_preferences(check_ins=level)
        self._refresh_menu()
        log.info("Check-ins %s", level)

    def end_do_not_disturb(self) -> None:
        self.state.engine.policy.end_do_not_disturb()
        self._refresh_menu()
        log.info("Quiet time (Don't disturb) ended from the menu")

    def check_in_status(self) -> str:
        """One line for the menu: what Moyena does about check-ins right now."""
        policy = self.state.engine.policy
        left = policy.do_not_disturb_left(time.monotonic())
        level = policy.config.frequency
        if self.state.quiet:
            return "Quiet Mode: no check-ins"
        if left > 0:
            return f"Quiet time: {math.ceil(left / 60)} min left"
        if level == "off":
            return "Check-ins: off"
        minutes = round(policy.config.check_in_after / 60)
        return f"Check-ins: after {minutes} min of activity" + (
            " (fewer)" if level == "fewer" else ""
        )

    def dismiss_offer(self) -> bool:
        """A click on the bubble's words: it closes the break offer, check-in,
        context moment or (M1) conversation. True if one was showing. (A
        click on the character starts the conversation: ``_on_click``.)"""
        offer = self.model.state is CharacterState.SUGGESTING_BREAK
        if not self.model.dismiss_suggestion():
            return False
        if offer:
            self.state.dismiss()  # closing a break offer's words means "not now"
        # Closing a check-in, moment or conversation is no answer: its
        # cooldown already runs, and a conversation has none.
        self.overlay.sync()
        return True

    def toggle_break_reminder(self) -> None:
        prefs = self.config.companion
        enabled = not prefs.break_reminder
        self.state.engine.policy.set_session_reminder(enabled, prefs.break_reminder_minutes)
        if not enabled:
            self._withdraw_break_offer()
        self.menu.refresh_break_reminder(enabled, prefs.break_reminder_minutes)
        self._save_preferences(break_reminder=enabled)

    def _withdraw_break_offer(self) -> None:
        """Break reminders turned off: a break offer on screen goes too. Not
        the user's "not now" (CANCELLED), so no dismissal snooze follows."""
        if self.model.state is not CharacterState.SUGGESTING_BREAK:
            return
        shown = any(
            r.kind is InteractionKind.SUGGEST_BREAK
            for r in self.state.engine.policy.interactions.displayed()
        )
        if shown and self.model.withdraw_suggestion():
            log.info("Break offer withdrawn: break reminders turned off")
            self.overlay.sync()

    def _save_preferences(self, **changes: object) -> None:
        """Persist a preference at once (not only at quit), so a crash keeps it."""
        self.config = self.config.with_companion(**changes)
        self._save_config_now("preferences")

    def _save_config_now(self, what: str) -> None:
        try:
            config_mod.save(self.config, self.config_path)
        except OSError:
            log.exception("Could not save %s", what)
        except ValueError:
            # A string that cannot be written; the file on disk is unchanged.
            log.error("Could not save %s: a setting cannot be written", what)

    def _refresh_menu(self) -> None:
        self.menu.refresh(
            visible=self.lifecycle.visible,
            paused=self.lifecycle.paused,
            can_hide=self.tray.available,
        )
        p = self.perception
        status = _CAMERA_STATUS[p.camera_state]
        if p.enabled and not p.running and p.camera_state is CameraState.DISABLED:
            status = "released while paused or hidden"
        if p.camera_detail == WORKER_LOST_HELP:
            status = "off (the isolated face tracking stopped)"
        self.menu.refresh_camera(enabled=p.enabled, status=status)
        policy = self.state.engine.policy
        self.menu.refresh_check_ins(
            policy.config.frequency,
            self.check_in_status(),
            do_not_disturb=policy.do_not_disturb_left(time.monotonic()) > 0,
        )
        self.menu.refresh_awareness(self._awareness_menu_state())

    def _stop_perception(self) -> None:
        if not self.perception.shutdown():
            # The OS releases the device when this process exits; say so plainly.
            log.error("Camera release not confirmed at quit; the OS frees it on exit")

    def show_diagnostics(self) -> None:
        self.focus_guard.user_acted()  # the panel may take focus: the user asked for it
        if self.diagnostics is None:
            self.diagnostics = DiagnosticsPanel(
                self.bus, self.perception, self.model, lambda: self.presence.state, self.state
            )
            self.diagnostics.on_preview = self._sync_overlay  # re-time the overlay after a preview
        self.diagnostics.show()
        self.diagnostics.raise_()  # macOS: also activates Moyena (QCocoaWindow::raise)
        self.diagnostics.activateWindow()

    def _close_diagnostics(self) -> None:
        if self.diagnostics is not None:
            self.diagnostics.close()
            self.diagnostics.detach()

    def _sync_overlay(self) -> None:
        self.overlay.sync()

    def _watch_switches(self) -> None:
        """macOS: a jump the moment the user switches app or desktop. A swipe
        sends a Space change and an app activation close together; the first
        plays the jump at once and later ones in the same burst are dropped."""
        self._last_switch_note = float("-inf")
        # At launch Moyena hands focus back to the app it was started from,
        # which macOS reports as an app switch; that is not the user's.
        self._switch_quiet_until = time.monotonic() + SWITCH_STARTUP_GRACE
        self._arrival_retry = QTimer(self.qt)
        self._arrival_retry.setSingleShot(True)
        self._arrival_retry.setInterval(ARRIVAL_RETRY_MS)
        self._arrival_retry.timeout.connect(self._try_arrival)
        self._arrival_deadline = 0.0
        self.switches = SwitchWatcher(self._on_switched)
        if QGuiApplication.platformName() == "cocoa" and not self.switches.start():
            log.warning("Not watching for app and desktop switches: no arrival jump")
        self.lifecycle.add_shutdown_hook("stop switch watcher", self._stop_switch_watcher)

    def _stop_switch_watcher(self) -> None:
        self._arrival_retry.stop()
        self.switches.stop()

    def _on_switched(self) -> None:
        """The user switched app or desktop: with App Awareness on, the front
        app is read (``StateController.on_app_switched``); the character
        arrives with them. While App Awareness is on, the awareness work and
        the whole handler are timed apart on the UI thread and summarised in
        the log at quit: the arrival jump predates App Awareness, so it is
        not charged to its per-switch budget."""
        started = time.perf_counter()
        read = self.state.on_app_switched()
        read_ms = (time.perf_counter() - started) * 1000.0
        try:
            self._arrive_after_switch()
        finally:
            if read:
                self.state.note_switch_time(
                    read_ms, handler_ms=(time.perf_counter() - started) * 1000.0
                )

    def _arrive_after_switch(self) -> None:
        now = time.monotonic()
        burst = now - self._last_switch_note < SWITCH_BURST
        self._last_switch_note = now
        if burst or now < self._switch_quiet_until or not self.overlay.isVisible():
            return
        if not self.config.character.arrival_jump:
            return  # turned off in the menu; nothing to log on every switch
        self._arrival_deadline = now + ARRIVAL_RETRY_FOR
        self._try_arrival()

    def _try_arrival(self) -> None:
        """Play the arrival as soon as the character is seen on the new screen."""
        if not self.overlay.isVisible():
            return
        self.overlay.sync()  # wakes the ambient director once the window is exposed
        reason = self.model.arrive()
        if reason is None:
            log.info("Arrival jump after an app or desktop switch")
            self.overlay.sync()
        elif reason == ARRIVAL_NOT_SEEN and time.monotonic() < self._arrival_deadline:
            self._arrival_retry.start()  # still mid-swipe: try again in a moment
        else:
            log.info("No arrival jump after a switch: %s", reason)

    def _log_switch_timing(self) -> None:
        """At quit only: how long the switch handler took, and the engagement
        counters: opportunities, conversations she started, what was missed
        or held back and why, and the gaps between her conversations (kinds,
        reasons and numbers; no app, no words)."""
        summary = self.state.switch_timing_summary()
        if summary is not None:
            log.info("%s", summary)
        engagement = self.state.engagement.log_line()
        if engagement is not None:
            log.info("%s", engagement)

    # -- Milestone 1: App Awareness ------------------------------------------

    def _camera_present(self) -> bool | None:
        """A face in view (True) or not (False); None with the camera off or unsure."""
        if not self.perception.enabled:
            return None
        state = self.presence.state
        if state is Presence.PRESENT:
            return True
        if state is Presence.ABSENT:
            return False
        return None

    def _set_awareness(self, what: str, **changes: object) -> None:
        """Change the App Awareness settings: applied at once (sensor,
        tracker, memory, then policy; an app context that must go is gone
        before this returns) and saved at once."""
        self.config = self.config.with_awareness(**changes)
        settings = self.config.awareness
        self.state.set_awareness(settings)
        if self.feedback_store.enabled != settings.feedback_store:
            self.feedback_store.set_enabled(settings.feedback_store)
            if settings.feedback_store:
                self.state.policy.seed_preferences(self.feedback_store.positive_counts())
        if not settings.enabled:
            self._end_awareness_pause()
        if not settings.enabled or "private_apps" in changes:
            self._forget_menu_app()
        self._refresh_knows_panel()  # a name it shows goes now, not at its next tick
        self._save_config_now(what)
        self._refresh_menu()

    def toggle_awareness(self) -> None:
        """Turn App Awareness on or off. The first time it is turned on, a
        short explanation says what is and is not read; Cancel leaves it off."""
        enabled = not self.config.awareness.enabled
        if enabled and self.config.private_apps_damaged:
            # An entry Moyena cannot read may be an app the user made
            # private: nothing is read until they fix or remove it.
            self.focus_guard.user_acted()
            self.tell_user(PRIVATE_LIST_DAMAGED)
            self._refresh_menu()  # the item unchecks again
            return
        if enabled and not self.config.awareness_explained:
            self.focus_guard.user_acted()
            if not self.confirm_awareness(AWARENESS_EXPLANATION):
                self._refresh_menu()  # the item unchecks again
                return
            self.config = replace(self.config, awareness_explained=True)
        self._set_awareness("app awareness", enabled=enabled)

    def _ask_to_turn_on_awareness(self, text: str) -> bool:
        box = QMessageBox()
        box.setWindowTitle("App Awareness")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        turn_on = box.addButton("Turn On", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is turn_on

    def _show_message(self, text: str) -> None:
        box = QMessageBox()
        box.setWindowTitle("App Awareness")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.exec()

    def set_interaction_mode(self, mode: InteractionMode) -> None:
        self._set_awareness("interaction mode", mode=mode)
        log.info("Interaction mode %s", mode.value)

    def toggle_generic_names(self) -> None:
        """An explicit preference applies at once: a bubble on screen that
        shows the app's name is taken down (CANCELLED, no snooze) when
        generic names are turned on."""
        generic = not self.config.awareness.generic_names
        before = self._bubble_app_words() if generic else ""
        self._set_awareness("generic names", generic_names=generic)
        if before and before != self._bubble_app_words() and self.model.withdraw_suggestion():
            log.info("Bubble withdrawn: generic app names turned on")  # categorical
            self.overlay.sync()

    def _bubble_app_words(self) -> str:
        """How the bubble on screen names its app ("" when it names none)."""
        spoken = self.speech.spoken
        if spoken is None:
            return ""
        words = self.speech.app_words(spoken.request_id)
        return words if words and words in spoken.text else ""

    def toggle_feedback_store(self) -> None:
        enabled = not self.config.awareness.feedback_store
        self._set_awareness("reply counts", feedback_store=enabled)
        log.info("Reply counts %s", "kept" if enabled else "not kept")

    def toggle_awareness_pause(self) -> None:
        if self._awareness_paused_until is not None:
            self.resume_awareness()
        else:
            self.pause_awareness()

    def pause_awareness(self, seconds: float = AWARENESS_PAUSE_SECONDS) -> None:
        """Hold App Awareness off for ``seconds`` (session only; the setting
        stays on). Everything it knew is dropped now, as when turned off."""
        if not self.config.awareness.enabled:
            return
        self._awareness_paused_until = time.monotonic() + seconds
        self._awareness_pause_timer.start(max(1, round(seconds * 1000)))
        self.state.suspend_awareness("pause_hour", True)
        self._forget_menu_app()
        self._refresh_knows_panel()
        log.info("App Awareness paused for %.0f min", seconds / 60)
        self._refresh_menu()

    def resume_awareness(self) -> None:
        if self._awareness_paused_until is None:
            return
        self._end_awareness_pause()
        log.info("App Awareness resumed")
        self._refresh_menu()

    def _end_awareness_pause(self) -> None:
        self._awareness_paused_until = None
        self._awareness_pause_timer.stop()
        self.state.suspend_awareness("pause_hour", False)

    def _current_app(self) -> AppIdentity | None:
        """The front app the menu may offer to mark: known, not private."""
        if not self.state.awareness_active:
            return None
        app = self.state.memory.front_app(time.monotonic())
        if app is None or app.is_private or app is PRIVATE_APP:
            return None
        return app if config_mod.valid_bundle_id(app.bundle_id) else None

    def mark_current_app(self, kind: str) -> None:
        """Mark the app the menu showed as private or quiet, and save."""
        app = self._menu_app or self._current_app()
        self._menu_app = None
        if app is None:
            return
        self._add_listed_app(kind, app.bundle_id)

    def _add_listed_app(self, kind: str, bundle_id: str) -> None:
        if kind not in ("private", "quiet") or not config_mod.valid_bundle_id(bundle_id):
            log.warning("App not added to the %s list: not a storable identifier", kind)
            return
        key = f"{kind}_apps"
        current: frozenset[str] = getattr(self.config.awareness, key)
        if bundle_id.casefold() in {b.casefold() for b in current}:
            return
        if len(current) >= config_mod.MAX_LISTED_APPS:
            # Refuse the new one: never drop an app already on the list.
            log.warning("App not added to the %s list: the list is full", kind)
            self.focus_guard.user_acted()
            self.tell_user(list_full_message(kind, config_mod.MAX_LISTED_APPS))
            return
        self._set_awareness(f"{kind} apps", **{key: current | {bundle_id}})
        log.info("An app was added to the %s list", kind)

    def remove_listed_app(self, kind: str, bundle_id: str) -> None:
        if kind not in ("private", "quiet"):
            return
        key = f"{kind}_apps"
        current: frozenset[str] = getattr(self.config.awareness, key)
        kept = frozenset(b for b in current if b.casefold() != bundle_id.casefold())
        if kept != current:
            self._set_awareness(f"{kind} apps", **{key: kept})
            log.info("An app was removed from the %s list", kind)

    def _on_quiet_app_requested(self, event: QuietAppRequested) -> None:
        """ "Not while I'm in this app": the policy keeps her quiet in it for
        this session already; the setting makes it last."""
        app = event.app
        if app.is_private:
            return
        self._add_listed_app("quiet", app.bundle_id)

    def clear_awareness(self) -> None:
        """ "Clear what Moyena knows": every app record goes, before this returns."""
        self.state.clear_awareness()
        self._forget_menu_app()
        self._refresh_knows_panel()

    def _forget_menu_app(self) -> None:
        """The app the menu offered to mark, and its name in the menu's
        items, go now (cleared, turned off, paused or made private), not when
        the menu next opens. The next refresh offers the front app again."""
        self._menu_app = None
        self.menu.forget_current_app()

    def delete_reply_counts(self) -> bool:
        """Delete the reply counts file. False if it is still there."""
        gone = self.feedback_store.clear()
        log.info("Reply counts %s", "deleted" if gone else "could not be deleted")
        return gone

    def _reply_counts(self) -> tuple[FeedbackRow, ...] | None:
        return self.feedback_store.summary() if self.feedback_store.enabled else None

    def _reply_counts_saved(self) -> bool:
        """The reply counts file is still on disk (whether or not counting is on)."""
        try:
            return self.feedback_store.path.is_file()
        except OSError:
            return True  # unsure: never say there is nothing to delete

    def show_knows_panel(self) -> None:
        self.focus_guard.user_acted()  # the user asked for it
        if self.knows_panel is None:
            self.knows_panel = KnowsPanel(
                snapshot=lambda: self.state.memory.snapshot(time.monotonic()),
                reply_counts=self._reply_counts,
                on_clear=self.clear_awareness,
                on_delete_counts=self.delete_reply_counts,
                counts_saved=self._reply_counts_saved,
            )
        self.knows_panel.show()
        self.knows_panel.raise_()
        self.knows_panel.activateWindow()

    def _refresh_knows_panel(self) -> None:
        """An open panel shows what is known now: after App Awareness is
        turned off, paused or cleared, or an app is made private, no name it
        showed waits for the panel's next refresh."""
        if self.knows_panel is not None and self.knows_panel.isVisible():
            self.knows_panel.refresh()

    def _close_knows_panel(self) -> None:
        if self.knows_panel is not None:
            self.knows_panel.close()

    def _awareness_status(self) -> str:
        settings = self.config.awareness
        if not settings.enabled:
            if self.config.private_apps_damaged:
                return PRIVATE_LIST_DAMAGED_STATUS
            return "App Awareness: off"
        suspended = self.state.awareness_suspended
        if "pause_hour" in suspended:
            return "App Awareness: paused"
        if "paused" in suspended:
            return "App Awareness: paused while Moyena is paused"
        if "hidden" in suspended:
            return "App Awareness: paused while Moyena is hidden"
        return "App Awareness: on"

    def _awareness_menu_state(self) -> AwarenessMenuState:
        settings = self.config.awareness
        app = self._current_app()
        self._menu_app = app
        left = None
        if self._awareness_paused_until is not None:
            left = max(1, math.ceil((self._awareness_paused_until - time.monotonic()) / 60))
        quiet = {b.casefold() for b in settings.quiet_apps}
        return AwarenessMenuState(
            enabled=settings.enabled,
            status=self._awareness_status(),
            mode=settings.mode,
            generic_names=settings.generic_names,
            feedback_store=settings.feedback_store,
            pause_left_minutes=left,
            current_app=None if app is None else app.display_name,
            can_mark=app is not None,
            current_is_quiet=app is not None and app.bundle_id.casefold() in quiet,
            private_apps=sorted(settings.private_apps, key=str.casefold),
            quiet_apps=sorted(settings.quiet_apps, key=str.casefold),
        )

    # -- Reduce Motion ---------------------------------------------------

    @property
    def reduce_motion(self) -> bool:
        """The system's Reduce Motion setting (False off macOS). Moyena's
        reactions then change the face only, with no body movement."""
        return self._reduce_motion

    def refresh_reduce_motion(self) -> bool:
        """Read the setting again; on a change apply it and publish
        ``ReduceMotionChanged``. True if it changed."""
        enabled = reduce_motion_enabled()
        if enabled == self._reduce_motion:
            return False
        self._reduce_motion = enabled
        self.renderer.set_motion_preferences(reduced=enabled)
        log.info("Reduce Motion %s", "on" if enabled else "off")
        self.bus.publish(ReduceMotionChanged(enabled))
        return True

    def _watch_display_options(self) -> None:
        """Re-read Reduce Motion when macOS says the accessibility display
        options changed and, as a fallback, whenever Moyena becomes active
        (its menu opens)."""
        self.qt.applicationStateChanged.connect(lambda _s: self.refresh_reduce_motion())
        self.display_options = DisplayOptionsWatcher(self.refresh_reduce_motion)
        if QGuiApplication.platformName() == "cocoa" and not self.display_options.start():
            log.warning("Not watching for Reduce Motion changes; read at start and on activation")
        self.lifecycle.add_shutdown_hook("stop display options watcher", self.display_options.stop)

    # -- event handlers --------------------------------------------------

    def _on_human_state(self, event: HumanStateUpdated) -> None:
        """Feed the character's ambient selector from the once-a-second human
        state. Unknown stays unknown: the selector treats it as neutral."""
        s = event.output.state
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        changed = self.model.set_context(
            activity=_enum(ActivityState, s.activity.state, ActivityState.UNKNOWN),
            computer=_enum(ComputerState, computer, ComputerState.UNKNOWN),
            quiet=self.state.quiet,
        )
        if changed:
            self.overlay.sync()

    def _on_click(self) -> None:
        """M1: a click on the character opens the one conversation, at once:
        not held by the proactive gap or hourly cap and not counted in them,
        and also in quiet mode and Don't disturb (which stay on). A proactive
        bubble on screen becomes the conversation (INTERRUPTED, never the
        break offer's "not now" snooze); one still pending is dropped. While
        a conversation is open, more clicks (a double click, a burst) change
        nothing. Paused or hidden: no conversation, a plain reaction."""
        policy = self.state.engine.policy
        now = time.monotonic()
        decision = policy.start_conversation(now)
        if decision is not None:
            log.info("Decision %s: %s", decision.kind.value, decision.reason)  # categorical
            self.bus.publish(BehaviourDecided(decision))
            self.overlay.sync()
        elif policy.in_conversation(now):
            pass  # the conversation on screen is the one
        elif self.model.click():
            self.overlay.sync()

    def _on_offer_withdrawn(self, _event: OfferWithdrawn) -> None:
        """The policy took back the offer on screen (the camera sees nobody,
        or the camera behind a fatigue offer ended). Like quiet mode, it ends
        CANCELLED: not the user's answer, so no snooze follows; the bubble
        goes with it."""
        if self.model.withdraw_suggestion():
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
            # Phase 5C.1: an offer nobody can see is withdrawn (CANCELLED, no
            # snooze), rather than left to run out unseen.
            self.model.withdraw_suggestion()
            self.overlay.hide()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Shown" if event.visible else "Hidden")


_E = TypeVar("_E", bound=Enum)


def _enum(kind: type[_E], value: str, default: _E) -> _E:
    try:
        return kind(value)
    except ValueError:
        return default


def create_qt_app(argv: list[str] | None = None) -> QApplication:
    """The one place Moyena's QApplication is made: the app, the packaged
    .app (through ``moyena.__main__``) and the Mac check scripts."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    prepare_qt_environment()  # macOS: before QApplication, or Qt ignores it
    return QApplication(argv if argv is not None else sys.argv[:1])
