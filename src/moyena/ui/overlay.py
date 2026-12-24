"""Transparent, frameless, always-on-top character window."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Hashable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QContextMenuEvent,
    QGuiApplication,
    QHideEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPaintEvent,
    QScreen,
    QShowEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from moyena.character.behaviours import BY_ID, EXPLORE
from moyena.character.fold.stroll import Moment, Stroll
from moyena.character.locomotion import (
    DEFAULT_RANGE,
    TRIP_CROSS,
    TRIP_EXPLORE,
    TRIP_RETURN,
    TRIP_SETTLE,
    Locomotion,
    MotionSample,
    apply_motion,
)
from moyena.character.movement import Point, Rect, Size, constrain, restore_position
from moyena.character.pose import Pose
from moyena.character.state import CharacterModel
from moyena.core.events import CharacterState
from moyena.ui.macos import IS_MACOS, float_above_all_spaces
from moyena.ui.renderer import CharacterRenderer, PoseBlender
from moyena.ui.stage import Stage

log = logging.getLogger(__name__)

WIDTH_RATIO = 0.85  # of every skin but FOLD (``Skin.window_ratio``)
SLOW_FPS = 12  # nothing but a breath to draw
STAGE_ROOM = 48  # px either side of her window that a walk may be drawn in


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
    plain tool window is then the floating level (3), the one we set. (Qt
    still resets it on app activation changes; see ``_on_app_state``.)
    "always_visible" keeps the hint; its level 25 is above Qt's 8 and held
    in every Mac check. Off macOS every mode stays on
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


class MotionBlender(PoseBlender):
    """Phase 5B: the renderer's pose blender, with the movement controller's
    roll, hop and gaze layered on the blended pose. Installed by the overlay
    in place of the renderer's own blender, so the renderer is unchanged.
    ``shown`` stays the animation system's pose, so blends between clips are
    not disturbed by the movement."""

    def __init__(self, duration: float, motion: Callable[[], MotionSample | None]) -> None:
        super().__init__(duration)
        self._motion = motion

    def pose(self, key: Hashable, target: Pose, t: float) -> Pose:
        shown = super().pose(key, target, t)
        motion = self._motion()
        return shown if motion is None else apply_motion(shown, motion)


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
        position_changed(): the window moved for any reason (drag, roll,
            reclamp); Phase 5C.1's speech bubble follows it
    """

    clicked = Signal()
    moved = Signal(QPoint)
    menu_requested = Signal(QPoint)
    position_changed = Signal()

    _settled = False  # the repaints after the frame timer stopped were started
    _feet: tuple[Point, float, int] | None = None  # see ``fit_skin``
    _fast = False  # the state asks for the active frame rate (set by ``sync``)
    _reacting = False  # Phase 5C.2: a reaction is drawn (set by ``sync``)
    _explore_key: int | None = None  # model revision of the last explore clip seen
    _wandered = False  # a trip has moved the window since the user placed it
    # A character with legs walks on a stage of its own (``ui.stage``).
    _stage: Stage | None = None
    _blank = False  # she is seen on the stage, so this window shows nothing
    _hushed = False  # it was quiet already when she was asked to walk
    _stride: tuple[Moment, float] | None = None  # as last sampled, and when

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
        self._height = height  # as configured; a skin may scale it
        self._animating = False
        self._t0 = time.monotonic()
        self._press_global: QPoint | None = None
        self._press_window: QPoint | None = None
        self._dragging = False
        self._watching_expose = False
        self._spaces_logged = False
        # Phase 5C.2: a reaction raises the frame rate while it runs (no timer of its own).
        renderer.reactions.on_change = self.sync

        self.setWindowTitle("Moyena")
        self.setWindowFlags(window_flags(window_mode))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(*self._skin_size())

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

        # -- Phase 5B: autonomous movement --------------------------------
        # Off (stationary) until set_movement(True, ...). No timer of its own:
        # while a trip runs, the frame timer moves the window.
        self.locomotion = Locomotion(
            self._size(), radius=self._radius(), seed=(model.seed or 0) ^ 0x10C0
        )
        self.locomotion.walks = self._stride_scale()
        self._explore_enabled = False

    # -- geometry --------------------------------------------------------

    def _size(self) -> Size:
        return Size(self.width(), self.height())

    def _skin_size(self) -> tuple[int, int]:
        skin = self._renderer.skin
        height = round(self._height * skin.window_scale)
        return round(height * skin.window_ratio), height

    def _radius(self) -> float:
        body = self._renderer.body_rect(self.width(), self.height())
        return max(body.width() / 2.0, 1.0)

    def _stride_scale(self) -> float | None:
        """px in a unit of a character that walks; None for one that rolls."""
        return self._renderer.unit(self.height()) if self._renderer.walks else None

    def fit_skin(self) -> None:
        """The appearance changed: give the window its size, with the feet
        where they were. A taller window may not fit there; ``_feet`` keeps
        the spot, so that going back to the smaller one finds it again."""
        size = self._skin_size()
        if self._renderer.walks != (self.locomotion.walks is not None):
            self._cancel_motion("another appearance")
        if size != (self.width(), self.height()):
            self._cancel_motion("another appearance")
            old, before, home = self._size(), Point(self.x(), self.y()), self.locomotion.home
            self.setFixedSize(*size)
            self.locomotion.size, areas = self._size(), available_areas()

            def standing(x: float, y: int) -> Point:
                q = Point(round(x - size[0] / 2), y - size[1])
                return constrain(q, self._size(), areas) if areas else q

            def feet(p: Point) -> tuple[float, int]:
                return p.x + old.width / 2, p.y + old.height

            spot = feet(before)
            if self._feet is not None and self._feet[0] == before:
                spot = self._feet[1:]
            here = standing(*spot)
            self.move(here.x, here.y)
            self._feet = (here, *spot)
            if home is not None:
                self.locomotion.set_home(here if home == before else standing(*feet(home)))
            if self._press_window is not None:  # held while it changed
                self._press_window += QPoint(here.x - before.x, here.y - before.y)
        self.locomotion.radius = self._radius()
        self.locomotion.walks = self._stride_scale()
        self.position_changed.emit()
        self.sync()

    def place(self, saved: Point | None) -> None:
        pos = restore_position(saved, self._size(), available_areas(), primary_area())
        self.move(pos.x, pos.y)
        self.locomotion.set_home(pos)  # Phase 5B: the resting place
        self._wandered = False

    def reclamp(self) -> None:
        self._cancel_motion("display changed")  # Phase 5B
        areas = available_areas()
        if not areas:
            return
        p = constrain(Point(self.x(), self.y()), self._size(), areas)
        if (p.x, p.y) != (self.x(), self.y()):
            log.info("Repositioning to (%d, %d) after screen change", p.x, p.y)
            self.move(p.x, p.y)
        home = self.locomotion.home  # Phase 5B: keep the resting place reachable
        if home is not None:
            self.locomotion.set_home(constrain(home, self._size(), areas))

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
        # Nor while she walks because she was asked to: a clip would call her back.
        asked = self._stage is not None and self.locomotion.purpose in (TRIP_CROSS, TRIP_RETURN)
        self._model.set_ambient_suspended(asked or not (self._animating and self.is_exposed()))
        state = self._model.update()
        self._update_motion(state)  # Phase 5B: start, settle or cancel a trip
        moving = self.locomotion.moving
        # Phase 5C.2: no reaction while paused, hidden, held or asleep; one
        # that was playing fades out within the settle frames below.
        reactions = self._renderer.reactions
        if not (self._animating and self.isVisible()) or state in (
            CharacterState.DRAGGING,
            CharacterState.SLEEPING,
        ):
            reactions.stop()
        self._reacting = reactions.active()
        deadline = self._model.next_deadline()
        if deadline is not None:
            ms = max(0, int((deadline - time.monotonic()) * 1000) + 1)
            self._deadline_timer.start(ms)
        else:
            self._deadline_timer.stop()

        asleep = not self._animating or state is CharacterState.SLEEPING
        if (asleep or not self.is_exposed()) and not moving:
            # Nothing would be drawn: covered, on a locked screen, hidden or paused.
            # (A trip settling after a pause keeps the frames until it stops.)
            self._frame_timer.stop()
            if not (self.isVisible() and self.is_exposed()):
                self._settle_timer.stop()
                self._settled = False
            elif not self._settled:
                self._settled = True  # once: what follows needs one repaint each
                # Long enough for the pose and the expression blends to finish.
                self._settle_until = time.monotonic() + self._renderer.settle_seconds
                self._settle_timer.start(self._active_interval)
        else:
            self._settle_timer.stop()
            self._settled = False
            fast = state in (
                CharacterState.REACTING,
                CharacterState.DRAGGING,
                CharacterState.GREETING,
            )  # SUGGESTING_BREAK sways slowly: the idle frame rate is enough
            ambient = self._model.ambient
            if ambient is not None and ambient.id in BY_ID and BY_ID[ambient.id].fast_frames:
                fast = True  # a hop moves as much as a click reaction
            if moving:
                fast = True  # Phase 5B: the window itself moves each frame
            if self._reacting:
                fast = True  # Phase 5C.2: back to the state's own rate when it ends
            self._fast = fast
            self._set_pace()
        self._redraw()

    def _set_pace(self) -> None:
        """Start the frame timer, or change its interval, for the rate that
        the state asks for or, when the character has a pace of her own, she
        does."""
        pace = self._renderer.pace
        if self._fast or pace == "fast":
            interval = self._active_interval
        else:
            slow = max(self._idle_interval, round(1000 / SLOW_FPS))
            interval = slow if pace == "slow" else self._idle_interval
        if not self._frame_timer.isActive() or self._frame_timer.interval() != interval:
            self._frame_timer.start(interval)

    def is_exposed(self) -> bool:
        handle = self.windowHandle()
        return handle is not None and handle.isExposed()

    def moveEvent(self, event: QMoveEvent) -> None:  # noqa: N802
        super().moveEvent(event)
        self.position_changed.emit()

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

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        super().hideEvent(event)
        self._cancel_motion("hidden")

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
        if self._stage is not None:
            float_above_all_spaces(int(self._stage.winId()), self._window_mode)
        if not self._spaces_logged:
            self._spaces_logged = True
            log.debug("Overlay set to show on all Spaces: %s", ok)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        # Moving a window can expose it again, and while she is on the stage it
        # moves with every step: only being covered matters then.
        exposed = event.type() == QEvent.Type.Expose and watched == self.windowHandle()
        if exposed and (self._stage is None or not self.is_exposed()):
            self.sync()
        return False

    def _on_frame(self) -> None:
        self.frame_ticks += 1
        if self.locomotion.moving:
            self._step_motion()  # Phase 5B
        self._redraw()
        if self._reacting and not self._renderer.reactions.active():
            self.sync()  # Phase 5C.2: the reaction ended; this frame draws its rest
        elif self._renderer.pace is not None and self._frame_timer.isActive():
            self._set_pace()  # as of the frame before this one

    def _redraw(self) -> None:
        """Her next frame: on the stage while she walks, else here."""
        stage = self._stage
        if stage is None:
            self.update()
            return
        if not self._blank:
            # The first frames show her in both, the same; then this one empties.
            self._blank = stage.frames > 1
            self.update()
        if self._stride is not None:
            stride, body = self._stride[0], self._beside()
            reach = QRect(round(stride.left + body), self.y(), self.width(), self.height())
            stage.follow(stride.left, body, reach.adjusted(-STAGE_ROOM, 0, STAGE_ROOM, 0))

    def _beside(self) -> float:
        """px that she stands beside the middle of her window: it cannot leave
        the screen, but she may lean on the edge."""
        if self._stride is None:
            return 0.0
        now = self._stride[0]
        x = now.gait.x if now.gait is not None else now.pause.x if now.pause is not None else 0.0
        return x * (self.locomotion.walks or 0.0)

    def _set_the_stage(self) -> None:
        trip = self.locomotion.trip
        if not isinstance(trip, Stroll):
            return
        lo, hi = trip.reach
        room = self.width() / 2.0 + STAGE_ROOM
        left = max(round(lo - room), trip.area.x)
        right = min(round(hi + room), trip.area.right)
        rect = QRect(left, self.y(), right - left, self.height())
        self._stage = Stage(
            rect, window_flags(self._window_mode), self._draw_stride, self._from_stage
        )
        now = time.monotonic()
        self._stride = (trip.at(now), now)
        self._redraw()
        self._stage.show()
        if _native_macos_window():
            self._float_above_all_spaces()
            QTimer.singleShot(0, self, self._float_above_all_spaces)

    def _strike_the_stage(self, *, at_once: bool = False) -> None:
        """She is drawn in her own window again. The stage keeps its last frame
        until that one is up."""
        stage, self._stage, self._stride = self._stage, None, None
        self._blank = False
        if stage is None:
            return
        if at_once:
            self.repaint()
            stage.finish()
        else:
            self.update()
            stage.leave()

    def _from_stage(self, event: QEvent) -> None:
        if isinstance(event, QContextMenuEvent):
            self.contextMenuEvent(event)
        elif isinstance(event, QMouseEvent):
            kind = event.type()
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self.mousePressEvent(event)
            elif kind == QEvent.Type.MouseMove:
                self.mouseMoveEvent(event)
            else:
                self.mouseReleaseEvent(event)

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
        if self._stage is not None:
            self._stage.close_now()
            self._stage = None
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

    # -- autonomous movement (Phase 5B) -----------------------------------
    #
    # The pure controller (moyena.character.locomotion) plans and samples
    # trips; this block only feeds it the screens and the character's state,
    # and moves the window with ``move()``. Nothing here activates the app or
    # the window, takes focus, reads the screen or sends input events.

    @property
    def movement_enabled(self) -> bool:
        return self._explore_enabled

    def set_movement(self, enabled: bool, range_fraction: float = DEFAULT_RANGE) -> None:
        """Explore a little (True) or stay put (False, the default). Turning it
        off while exploring lets the trip settle where it is."""
        self._explore_enabled = enabled
        self.locomotion.range_fraction = range_fraction
        if enabled:
            self._ensure_motion_layer()
        if self.locomotion.moving:
            self.sync()

    def take_a_walk(self) -> bool:
        """The user asked to see her walk: from edge to edge, and home. Only a
        character with legs, seen, idle and allowed to move."""
        if (
            not self._renderer.walks
            or self._renderer.stays_put
            or not (self._animating and self.isVisible() and self.is_exposed())
            or self._model.state is not CharacterState.IDLE
            or self._press_global is not None
        ):
            return False
        now = time.monotonic()
        if self.locomotion.moving:
            self._cancel_motion("asked for a longer walk")
        pos = Point(self.x(), self.y())
        if self.locomotion.cross(now, pos, available_areas()) is None:
            return False
        log.info("Movement: walking across the screen")
        self._hushed = self._model.still
        self._set_the_stage()
        self.sync()
        return True

    def _ensure_motion_layer(self) -> None:
        """Put the motion on the pose from now on. Not done until movement is
        first used, so a stationary character paints exactly as before."""
        if not isinstance(self._renderer.blender, MotionBlender):
            self._renderer.blender = MotionBlender(
                self._renderer.blender.duration,
                lambda: self.locomotion.pose_motion(time.monotonic()),
            )

    @property
    def resting_position(self) -> Point:
        """Where the user last put the character (saved at quit). Until a trip
        has moved the window, simply where the window is."""
        home = self.locomotion.home
        if self._wandered and home is not None:
            return home
        return Point(self.x(), self.y())

    def return_home(self) -> bool:
        """Roll back to the resting place, or, when it cannot be animated
        (paused, hidden, held, another display or row), go straight there.
        False if there is nowhere to go."""
        home = self.locomotion.home
        areas = available_areas()
        if home is None or not areas:
            return False
        self._cancel_motion("asked to go back")
        now = time.monotonic()
        pos = Point(self.x(), self.y())
        can_roll = (
            self._animating
            and self.isVisible()
            and self.is_exposed()
            and self._model.state is CharacterState.IDLE
            and self._press_global is None
        )
        if can_roll:
            self._ensure_motion_layer()
        if can_roll and self.locomotion.go_home(now, pos, areas) is not None:
            log.info("Movement: going back to the resting place")
            self._set_the_stage()
            self.sync()
            return True
        self._cancel_motion("return to the resting place")
        target = constrain(home, self._size(), areas)
        if target != pos:
            self.move(target.x, target.y)
        self.sync()
        return True

    def _may_keep_moving(self, state: CharacterState) -> bool:
        """A trip continues only while nothing else is going on: no click
        reaction, greeting, break offer, drag or pause, and for an exploration,
        only while its explore clip plays (quiet, calm, typing and a locked
        screen end the clip, see the behaviour's requirements)."""
        if state is not CharacterState.IDLE or not self._animating or self._renderer.stays_put:
            return False
        if self.locomotion.purpose == TRIP_CROSS and self._model.still and not self._hushed:
            return False  # quiet or calm began on the way
        if self.locomotion.purpose != TRIP_EXPLORE:
            return True
        ambient = self._model.ambient
        return (
            self._explore_enabled
            and ambient is not None
            and ambient.id == EXPLORE
            and self._model.revision == self._explore_key
        )

    def _update_motion(self, state: CharacterState) -> None:
        loco = self.locomotion
        now = time.monotonic()
        seen = self.isVisible() and self.is_exposed()
        if loco.moving:
            if loco.purpose == TRIP_CROSS and self._model.ambient is not None:
                self._explore_key = self._model.revision  # no second trip after this one
            if not seen:
                self._cancel_motion("hidden or covered")
            elif loco.purpose != TRIP_SETTLE and not self._may_keep_moving(state):
                loco.settle(now)
                log.info("Movement: %s", loco.last_outcome)
            return
        if not (self._explore_enabled and self._animating and seen) or self._renderer.stays_put:
            return
        if state is not CharacterState.IDLE or self._press_global is not None:
            return
        ambient = self._model.ambient
        if ambient is None or ambient.id != EXPLORE or self._model.revision == self._explore_key:
            return
        self._explore_key = self._model.revision  # one trip per explore clip
        deadline = self._model.next_deadline()
        budget = 0.0 if deadline is None else deadline - now
        trip = loco.explore(now, Point(self.x(), self.y()), available_areas(), budget=budget)
        if trip is None:
            log.info("Movement: no room to explore here")
        else:
            log.info("Movement: exploring %.0f px over %.1f s", trip.distance, trip.end - now)
            self._set_the_stage()

    def _step_motion(self) -> None:
        if self._renderer.stays_put:  # Reduce Motion was switched on
            self._cancel_motion("Reduce Motion")
            self.sync()
            return
        s = self.locomotion.frame(time.monotonic(), available_areas())
        if s is None:
            return
        if s.stride is not None:
            self._stride = (s.stride, time.monotonic())
        p = s.position
        if (p.x, p.y) != (self.x(), self.y()):
            self.move(p.x, p.y)
            self._wandered = True
        if not s.active:
            self._strike_the_stage()
            log.info("Movement: %s at (%d, %d)", self.locomotion.last_outcome, p.x, p.y)
            self.sync()  # back to the resting frame rate

    def _cancel_motion(self, why: str) -> None:
        stopped = self.locomotion.cancel(time.monotonic())
        if stopped is None:
            self._strike_the_stage(at_once=True)
            return
        areas = available_areas()
        p = constrain(stopped.position, self._size(), areas) if areas else stopped.position
        if (p.x, p.y) != (self.x(), self.y()):
            self.move(p.x, p.y)
        self._strike_the_stage(at_once=True)
        log.info("Movement: stopped (%s)", why)

    # -- painting --------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            if not self._blank:
                self._draw(painter, (self.x(), self.y()), *(self._stride or ()))
        finally:
            painter.end()

    def _draw_stride(self, painter: QPainter) -> None:
        if self._stride is not None:
            self._draw(painter, (self._stride[0].left, self.y()), *self._stride)

    def _draw(
        self,
        painter: QPainter,
        place: tuple[float, float],
        stride: Moment | None = None,
        now: float | None = None,
    ) -> None:
        self._renderer.paint(
            painter,
            self.width(),
            self.height(),
            self._model.state,
            t=(time.monotonic() if now is None else now) - self._t0,
            reaction_progress=self._model.reaction_progress(),
            awareness=self._model.awareness,
            ambient=self._model.ambient,
            key=self._model.revision,
            stride=stride,
            still=self._model.still,
            drowsy=self._model.drowsiness,
            place=place,
        )

    # -- input -----------------------------------------------------------

    def _on_character(self, event: QMouseEvent) -> bool:
        p = event.position()
        return self._renderer.hit_test(p.x(), p.y(), self.width(), self.height())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() is Qt.MouseButton.LeftButton and self._on_character(event):
            self._cancel_motion("pressed")  # Phase 5B: the user's hand wins at once
            self._press_global = event.globalPosition().toPoint()
            self._press_window = self.pos()
            self._dragging = False
            self._renderer.touch()
            self.update()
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
            self.locomotion.set_home(Point(self.x(), self.y()))  # Phase 5B: new resting place
            self._wandered = False
            self._model.end_drag()
            self.sync()
            self.moved.emit(self.pos())
        else:
            self.clicked.emit()
        event.accept()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        self.menu_requested.emit(event.globalPos())
        event.accept()
