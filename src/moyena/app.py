"""Wires the Qt-free core to the Qt UI and owns the event loop."""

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

from PySide6.QtCore import QPoint, QSocketNotifier, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from moyena import config as config_mod
from moyena.appearance.skins import skin_named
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
from moyena.interpretation.presence import PresenceTracker
from moyena.perception.isolation.errors import WORKER_LOST_HELP
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySource
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.policy import PolicyConfig
from moyena.state.schema import ActivityState, ComputerState
from moyena.ui.diagnostics import DiagnosticsPanel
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
from moyena.ui.tray import ControlMenu, Tray, character_icon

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
    ) -> None:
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
        # Human state: works with or without the camera.
        self.state = StateController(
            self.bus,
            activity_source=activity_source,
            policy_config=policy_config,
            absence_confirmed=lambda: self.presence.absence_confirmed,
        )
        prefs = self.config.companion
        self.state.set_quiet(prefs.quiet_mode)
        self.state_reactions, self.speech = self._attach_proactive(prefs)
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

        qt_app.aboutToQuit.connect(self.lifecycle.stop)
        self.lifecycle.add_shutdown_hook("close tray", self.tray.close)
        self.lifecycle.add_shutdown_hook("close overlay", self._close_overlay)
        self.lifecycle.add_shutdown_hook("close speech bubble", self.speech.shutdown)
        self.lifecycle.add_shutdown_hook("save config", self._save_config)
        self.lifecycle.add_shutdown_hook("stop human state", self.state.stop)
        self.lifecycle.add_shutdown_hook("detach character context", self._context_unsubscribe)
        # Hooks run newest first: the camera is released before anything else.
        self.lifecycle.add_shutdown_hook("close diagnostics", self._close_diagnostics)
        self.lifecycle.add_shutdown_hook("stop perception", self._stop_perception)
        self._install_signal_handlers()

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
        self.menu.refresh_break_reminder(enabled, prefs.break_reminder_minutes)
        self._save_preferences(break_reminder=enabled)

    def _save_preferences(self, **changes: object) -> None:
        """Persist a preference at once (not only at quit), so a crash keeps it."""
        self.config = self.config.with_companion(**changes)
        self._save_config_now("preferences")

    def _save_config_now(self, what: str) -> None:
        try:
            config_mod.save(self.config, self.config_path)
        except OSError:
            log.exception("Could not save %s", what)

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
        """The user switched app or desktop: the character arrives with them."""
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
