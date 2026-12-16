"""macOS-only window behaviour, via the Objective-C runtime (no extra deps).

Makes Moyena an "accessory" app: no Dock icon and no app menu. Stops Qt
activating Moyena at launch (``prepare_qt_environment``) and, as a fallback,
hands keyboard focus back if it happens anyway: when started from a terminal
(or any app that is frontmost), Qt activates Moyena in that app's place,
which would take focus away from the user. Keeps the character window over every app, on every
desktop Space, including full-screen apps, and tells the app when the user
switches app or desktop. Reads the Reduce Motion setting and tells the app
when it changes. Elsewhere these are no-ops.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import logging
import os
import sys
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

log = logging.getLogger(__name__)

NS_APPLICATION_ACTIVATION_POLICY_ACCESSORY = 1

# NSWindowCollectionBehavior flags (NSUInteger).
NS_WINDOW_COLLECTION_BEHAVIOR_CAN_JOIN_ALL_SPACES = 1 << 0
NS_WINDOW_COLLECTION_BEHAVIOR_STATIONARY = 1 << 4
NS_WINDOW_COLLECTION_BEHAVIOR_IGNORES_CYCLE = 1 << 6
NS_WINDOW_COLLECTION_BEHAVIOR_FULL_SCREEN_AUXILIARY = 1 << 8
OVERLAY_COLLECTION_BEHAVIOR = (
    NS_WINDOW_COLLECTION_BEHAVIOR_CAN_JOIN_ALL_SPACES  # shown on every Space
    | NS_WINDOW_COLLECTION_BEHAVIOR_STATIONARY  # stays put in Mission Control
    | NS_WINDOW_COLLECTION_BEHAVIOR_IGNORES_CYCLE  # not part of Cmd-` cycling
    | NS_WINDOW_COLLECTION_BEHAVIOR_FULL_SCREEN_AUXILIARY  # allowed over full-screen apps
)
# NSStatusWindowLevel (NSInteger). Qt gives a stay-on-top tool window
# NSModalPanelWindowLevel (8), which other apps' floating panels and modal
# panels share, so they can cover the character. The status level (25) is
# above those, the Dock (20) and the main menu (24), but below pop-up menus
# (101), the screen saver and system alerts, so menus, the lock screen and
# system UI still cover it. The window never sits over the menu bar or the
# Dock: its position is kept inside each screen's available area.
NS_STATUS_WINDOW_LEVEL = 25
# The optional, less intrusive "floating" mode: NSFloatingWindowLevel (3),
# below other apps' panels, sheets and alerts, and not over full-screen apps.
# It still follows the user to every desktop Space.
NS_FLOATING_WINDOW_LEVEL = 3
FLOATING_COLLECTION_BEHAVIOR = (
    NS_WINDOW_COLLECTION_BEHAVIOR_CAN_JOIN_ALL_SPACES
    | NS_WINDOW_COLLECTION_BEHAVIOR_STATIONARY
    | NS_WINDOW_COLLECTION_BEHAVIOR_IGNORES_CYCLE
)
# Window mode (config ``[window] mode``) -> (collection behaviour, level).
WINDOW_MODE_SETTINGS: dict[str, tuple[int, int]] = {
    "always_visible": (OVERLAY_COLLECTION_BEHAVIOR, NS_STATUS_WINDOW_LEVEL),
    "floating": (FLOATING_COLLECTION_BEHAVIOR, NS_FLOATING_WINDOW_LEVEL),
}
IS_MACOS: bool = sys.platform == "darwin"


@dataclass(frozen=True)
class _ObjC:
    lib: ctypes.CDLL
    send0: Callable[..., Any]
    send_long: Callable[..., Any]
    send_int: Callable[..., Any]
    # Setters: void return, one NSUInteger / NSInteger / BOOL argument.
    set_ulong: Callable[..., Any]
    set_long: Callable[..., Any]
    set_bool: Callable[..., Any]
    # Phase 5C.1: an NSUInteger getter and a BOOL message with one object argument.
    get_ulong: Callable[..., Any] | None = None
    send_bool_ptr: Callable[..., Any] | None = None
    # A BOOL getter with no argument (Reduce Motion).
    get_bool: Callable[..., Any] | None = None

    def cls(self, name: bytes) -> int | None:
        result: int | None = self.lib.objc_getClass(name)
        return result

    def sel(self, name: bytes) -> int | None:
        result: int | None = self.lib.sel_registerName(name)
        return result


def _objc() -> _ObjC | None:
    path = ctypes.util.find_library("objc")
    if path is None:
        return None
    lib = ctypes.cdll.LoadLibrary(path)
    lib.objc_getClass.restype = ctypes.c_void_p
    lib.objc_getClass.argtypes = [ctypes.c_char_p]
    lib.sel_registerName.restype = ctypes.c_void_p
    lib.sel_registerName.argtypes = [ctypes.c_char_p]
    addr = ctypes.cast(lib.objc_msgSend, ctypes.c_void_p).value
    if addr is None:
        return None
    vp, sel = ctypes.c_void_p, ctypes.c_void_p
    return _ObjC(
        lib=lib,
        send0=ctypes.CFUNCTYPE(vp, vp, sel)(addr),
        send_long=ctypes.CFUNCTYPE(ctypes.c_bool, vp, sel, ctypes.c_long)(addr),
        send_int=ctypes.CFUNCTYPE(ctypes.c_int, vp, sel)(addr),
        set_ulong=ctypes.CFUNCTYPE(None, vp, sel, ctypes.c_ulong)(addr),
        set_long=ctypes.CFUNCTYPE(None, vp, sel, ctypes.c_long)(addr),
        set_bool=ctypes.CFUNCTYPE(None, vp, sel, ctypes.c_bool)(addr),
        get_ulong=ctypes.CFUNCTYPE(ctypes.c_ulong, vp, sel)(addr),
        send_bool_ptr=ctypes.CFUNCTYPE(ctypes.c_bool, vp, sel, vp)(addr),
        get_bool=ctypes.CFUNCTYPE(ctypes.c_bool, vp, sel)(addr),
    )


def make_accessory_app() -> bool:
    if not IS_MACOS:
        return False
    try:
        objc = _objc()
        if objc is None:
            return False
        ns_app = objc.send0(objc.cls(b"NSApplication"), objc.sel(b"sharedApplication"))
        ok = bool(
            objc.send_long(
                ns_app,
                objc.sel(b"setActivationPolicy:"),
                NS_APPLICATION_ACTIVATION_POLICY_ACCESSORY,
            )
        )
        log.debug("Accessory activation policy applied: %s", ok)
        return ok
    except Exception:
        log.exception("Could not set macOS accessory activation policy")
        return False


def float_above_all_spaces(win_id: int, mode: str = "always_visible") -> bool:
    """Show the window on every Space and over full-screen apps, above floating panels.

    ``mode`` "floating" is gentler: every Space, but at the floating level and
    not over full-screen apps (``WINDOW_MODE_SETTINGS``).

    ``win_id`` is ``QWidget.winId()``: on macOS an ``NSView*`` whose window is
    changed. Only window properties are set; the window is not ordered front
    or made key and the app is not activated, so focus stays where it is.
    Returns False (and logs) on failure, and off macOS.
    """
    if not IS_MACOS or not win_id:
        return False
    try:
        objc = _objc()
        if objc is None:
            return False
        window = objc.send0(win_id, objc.sel(b"window"))
        if not window:
            log.warning("Overlay view has no NSWindow yet; cannot set Spaces behaviour")
            return False
        behavior, level = WINDOW_MODE_SETTINGS[mode]
        objc.set_ulong(window, objc.sel(b"setCollectionBehavior:"), behavior)
        objc.set_long(window, objc.sel(b"setLevel:"), level)
        objc.set_bool(window, objc.sel(b"setHidesOnDeactivate:"), False)
        return True
    except Exception:
        log.exception("Could not keep the window above all Spaces")
        return False


# NSWindowStyleMaskNonactivatingPanel: a click on the panel does not make
# the app active (it only applies to NSPanel, which Qt uses for tool windows).
NS_WINDOW_STYLE_MASK_NONACTIVATING_PANEL = 1 << 7


def make_non_activating(win_id: int) -> bool:
    """Phase 5C.1: make the speech bubble's NSPanel non-activating, so that a
    click on one of its buttons does not activate Moyena or take the keyboard
    from the user's app. Qt's ``WindowDoesNotAcceptFocus`` already keeps the
    window from becoming key; this also keeps the app from becoming active.

    Window properties only, as ``float_above_all_spaces``: the window is not
    ordered front or made key. Returns False off macOS, when the window is not
    an NSPanel, and on failure. Whether AppKit honours a style mask changed
    after the panel was created is unverified until checked on a Mac
    (``scripts/check_bubble_macos.py``)."""
    if not IS_MACOS or not win_id:
        return False
    try:
        objc = _objc()
        if objc is None or objc.get_ulong is None or objc.send_bool_ptr is None:
            return False
        window = objc.send0(win_id, objc.sel(b"window"))
        if not window:
            return False
        panel = objc.cls(b"NSPanel")
        if not panel or not objc.send_bool_ptr(window, objc.sel(b"isKindOfClass:"), panel):
            log.debug("Bubble window is not an NSPanel; style mask left alone")
            return False
        mask = int(objc.get_ulong(window, objc.sel(b"styleMask")))
        flag = NS_WINDOW_STYLE_MASK_NONACTIVATING_PANEL
        if not mask & flag:
            objc.set_ulong(window, objc.sel(b"setStyleMask:"), mask | flag)
        objc.set_bool(window, objc.sel(b"setBecomesKeyOnlyIfNeeded:"), True)
        return True
    except Exception:
        log.exception("Could not make the bubble a non-activating panel")
        return False


# Qt's macOS platform plugin, unless this variable is non-empty, (1) turns a
# process started from a plain executable into a regular Dock app while
# QApplication is created (QCocoaIntegration's constructor) and (2) when
# launching finishes, activates the app "ignoring other apps", taking focus
# from the terminal or app it was started from, then on macOS 14+ activates it
# a second time (QCocoaApplicationDelegate applicationDidFinishLaunching). An
# accessory app wants neither: make_accessory_app sets the policy itself, and
# the user's windows (diagnostics) still activate the app when shown and
# raised (QCocoaWindow::raise). Must be set before QApplication exists.
FOREGROUND_TRANSFORM_VAR = "QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"


def prepare_qt_environment(environ: MutableMapping[str, str] | None = None) -> bool:
    """macOS: stop Qt activating Moyena at launch. Call before QApplication is
    created. A value the user already set (even empty) is left alone. Returns
    whether the variable was set."""
    env = os.environ if environ is None else environ
    if not IS_MACOS or FOREGROUND_TRANSFORM_VAR in env:
        return False
    env[FOREGROUND_TRANSFORM_VAR] = "1"
    return True


# The launch focus guard acts only this long after the event loop starts...
LAUNCH_FOCUS_WINDOW_MS = 3000
# ...and, after handing focus back, re-checks at these delays (ms after the
# hand-back, about 1 s in all), handing back again if Moyena is still frontmost.
LAUNCH_FOCUS_RECHECKS_MS = (100, 250, 450, 700, 1000)
LAUNCH_FOCUS_MAX_HANDBACKS = 3

Schedule = Callable[[int, Callable[[], None]], None]


def _qt_single_shot(ms: int, callback: Callable[[], None]) -> None:
    QTimer.singleShot(ms, callback)


class LaunchFocusGuard(QObject):
    """Gives focus back to the app that was frontmost when Moyena launched,
    if launching makes Moyena the active app, and checks that it stuck.

    A fallback for ``prepare_qt_environment``. ``start(qt_app)`` (before the
    event loop) remembers the frontmost app. The first time Moyena becomes
    active, within ``LAUNCH_FOCUS_WINDOW_MS`` of the event loop starting, it
    hands focus back, then re-checks with single-shot timers (no polling
    loop, no threads) and hands back again, at most
    ``LAUNCH_FOCUS_MAX_HANDBACKS`` times. A mouse press on a Moyena window, a
    Moyena menu opening or a window the user opens (``user_acted``) ends the
    guard for good, so focus the user gives Moyena is never taken away.
    Apps are compared by process id only. The outcome is logged once.
    """

    def __init__(self, schedule: Schedule | None = None) -> None:
        super().__init__()
        self._schedule = schedule or _qt_single_shot
        self._objc: _ObjC | None = None
        self._previous: int | None = None
        self._qt: QGuiApplication | None = None
        self._handbacks = 0
        self._checking = False
        self.outcome: str | None = None

    @property
    def armed(self) -> bool:
        return self._previous is not None

    @property
    def handbacks(self) -> int:
        return self._handbacks

    def remember(self) -> bool:
        """Note the frontmost app, unless it is Moyena itself."""
        if not IS_MACOS or self.armed:
            return False
        try:
            objc = _objc()
            if objc is None:
                return False
            front = self._frontmost(objc)
            if not front or objc.send_int(front, objc.sel(b"processIdentifier")) == os.getpid():
                return False
            objc.send0(front, objc.sel(b"retain"))
            self._objc, self._previous = objc, front
            return True
        except Exception:
            log.exception("Could not read the frontmost application")
            return False

    def start(self, qt_app: QGuiApplication) -> bool:
        """Remember the frontmost app and watch the launch. Returns whether armed."""
        if not self.remember():
            return False
        self._qt = qt_app
        qt_app.applicationStateChanged.connect(self._on_state)
        qt_app.installEventFilter(self)
        # The window starts with the event loop, so a slow start cannot use it up.
        self._schedule(0, lambda: self._schedule(LAUNCH_FOCUS_WINDOW_MS, self._expire))
        return True

    def user_acted(self) -> None:
        """The user clicked, opened a menu or a window: never take focus back now."""
        if self.armed:
            self._finish(f"stopped by a user action after {self._handbacks} hand-back(s)")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.MouseButtonPress:
            self.user_acted()
        return False

    def _on_state(self, state: Qt.ApplicationState) -> None:
        if state is Qt.ApplicationState.ApplicationActive and self.armed and not self._checking:
            self._checking = True
            self._hand_back()
            self._schedule_rechecks()

    def _schedule_rechecks(self) -> None:
        last = len(LAUNCH_FOCUS_RECHECKS_MS) - 1
        for i, delay in enumerate(LAUNCH_FOCUS_RECHECKS_MS):  # each from now
            self._schedule(delay, functools.partial(self._recheck, last=i == last))

    def _recheck(self, *, last: bool) -> None:
        """Hand back again if Moyena is still frontmost; the last check only verifies."""
        if not self.armed:
            return  # already finished: a user action
        still = self._moyena_frontmost()
        if not still and last:
            self._finish(f"focus returned to the launching app ({self._handbacks} hand-back(s))")
        elif still and (last or self._handbacks >= LAUNCH_FOCUS_MAX_HANDBACKS):
            self._finish(f"Moyena still active after {self._handbacks} hand-back(s); gave up")
        elif still:
            self._hand_back()

    def _expire(self) -> None:
        if self.armed and not self._checking:
            self._finish("Moyena did not become active at launch; nothing to hand back")

    def _hand_back(self) -> bool:
        objc, previous = self._objc, self._previous
        if objc is None or previous is None:
            return False
        self._handbacks += 1
        try:
            return bool(objc.send_long(previous, objc.sel(b"activateWithOptions:"), 0))
        except Exception:
            log.exception("Could not return focus to the launching app")
            return False

    def _moyena_frontmost(self) -> bool:
        objc = self._objc
        if objc is None:
            return False
        try:
            front = self._frontmost(objc)
            pid = objc.send_int(front, objc.sel(b"processIdentifier")) if front else None
            return bool(pid == os.getpid())
        except Exception:
            log.exception("Could not read the frontmost application")
            return False

    @staticmethod
    def _frontmost(objc: _ObjC) -> int | None:
        ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
        front: int | None = objc.send0(ws, objc.sel(b"frontmostApplication"))
        return front

    def _finish(self, outcome: str) -> None:
        objc, previous, qt_app = self._objc, self._previous, self._qt
        self._objc = self._previous = self._qt = None
        self.outcome = outcome
        log.info("Launch focus: %s", outcome)
        if qt_app is not None:
            qt_app.removeEventFilter(self)
            qt_app.applicationStateChanged.disconnect(self._on_state)
        if objc is not None and previous is not None:
            try:
                objc.send0(previous, objc.sel(b"release"))
            except Exception:
                log.exception("Could not release the launching app")


# Workspace notifications that mean "the user is now looking at another app or
# desktop": a Space switch (swiping between desktops or full-screen apps) and
# an app coming to the front (Cmd-Tab, a click, the Dock). Each gets its own
# Objective-C method, so the two can be told apart without reading anything
# from the notification itself.
SPACE_CHANGED = "space"
APP_ACTIVATED = "app"
DISPLAY_OPTIONS_CHANGED = "display"
SWITCH_NOTIFICATIONS = (
    (b"NSWorkspaceActiveSpaceDidChangeNotification", b"moyenaSpaceChanged:", SPACE_CHANGED),
    (b"NSWorkspaceDidActivateApplicationNotification", b"moyenaAppActivated:", APP_ACTIVATED),
)
# The accessibility display options (Reduce Motion among them) changed.
DISPLAY_NOTIFICATIONS = (
    (
        b"NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification",
        b"moyenaDisplayOptionsChanged:",
        DISPLAY_OPTIONS_CHANGED,
    ),
)
_OBSERVER_CLASS = b"MoyenaSwitchObserver"
_DISPLAY_OBSERVER_CLASS = b"MoyenaDisplayOptionsObserver"
_IMP = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
# Observer object address -> callback(kind). The Objective-C methods look the
# observer up here; their function pointers must outlive every observer, so
# they are kept at module level and created once.
_switch_callbacks: dict[int, Callable[[str], None]] = {}


def _dispatch(observer: int | None, kind: str) -> None:
    callback = _switch_callbacks.get(observer or 0)
    if callback is None:
        return
    try:
        callback(kind)
    except Exception:  # never let an exception unwind into Objective-C
        log.exception("Switch callback failed")


def _on_space_changed(observer: int | None, _sel: int | None, _note: int | None) -> None:
    _dispatch(observer, SPACE_CHANGED)


def _on_app_activated(observer: int | None, _sel: int | None, _note: int | None) -> None:
    _dispatch(observer, APP_ACTIVATED)


def _on_display_options_changed(observer: int | None, _sel: int | None, _note: int | None) -> None:
    _dispatch(observer, DISPLAY_OPTIONS_CHANGED)


_switch_imps: dict[str, Any] = {}


def _imps() -> dict[str, Any]:
    if not _switch_imps:
        _switch_imps[SPACE_CHANGED] = _IMP(_on_space_changed)
        _switch_imps[APP_ACTIVATED] = _IMP(_on_app_activated)
        _switch_imps[DISPLAY_OPTIONS_CHANGED] = _IMP(_on_display_options_changed)
    return _switch_imps


Notifications = tuple[tuple[bytes, bytes, str], ...]


def _register_observer_class(
    objc: _ObjC, name: bytes = _OBSERVER_CLASS, notifications: Notifications = SWITCH_NOTIFICATIONS
) -> int | None:
    """Define the NSObject subclass whose methods receive the notifications."""
    lib, vp = objc.lib, ctypes.c_void_p
    lib.objc_allocateClassPair.restype = vp
    lib.objc_allocateClassPair.argtypes = [vp, ctypes.c_char_p, ctypes.c_size_t]
    lib.objc_registerClassPair.argtypes = [vp]
    lib.objc_disposeClassPair.argtypes = [vp]
    lib.class_addMethod.restype = ctypes.c_bool
    lib.class_addMethod.argtypes = [vp, vp, vp, ctypes.c_char_p]
    cls: int | None = lib.objc_allocateClassPair(objc.cls(b"NSObject"), name, 0)
    if not cls:
        return None
    imps = _imps()
    for _name, selector, kind in notifications:
        if not lib.class_addMethod(cls, objc.sel(selector), ctypes.cast(imps[kind], vp), b"v@:@"):
            # Without the method, a notification would raise an Objective-C
            # exception and take the app down. Give up instead.
            lib.objc_disposeClassPair(cls)
            return None
    lib.objc_registerClassPair(cls)
    return cls


class _WorkspaceWatcher:
    """Listens to some of NSWorkspace's notifications on the main thread,
    through an Objective-C class made at run time (one per watcher kind).
    Subclasses name the class, the notifications and what to do with them.
    No polling, no permission.

    ``start()`` returns False (and logs) off macOS or if the runtime refuses.
    """

    _CLASS = _OBSERVER_CLASS
    _NOTIFICATIONS: Notifications = SWITCH_NOTIFICATIONS
    _WHAT = "app and desktop switches"

    def __init__(self, callback: Callable[[], object]) -> None:
        self._callback = callback
        self._objc: _ObjC | None = None
        self._observer: int | None = None
        self._center: int | None = None

    @property
    def running(self) -> bool:
        return self._observer is not None

    def start(self) -> bool:
        if not IS_MACOS or self._observer is not None:
            return False
        observer: int | None = None
        objc: _ObjC | None = None
        try:
            objc = _objc()
            if objc is None:
                return False
            lib, vp = objc.lib, ctypes.c_void_p
            appkit = ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
            # Look everything up before registering anything, so a failure
            # cannot leave a half-registered observer behind.
            names = [vp.in_dll(appkit, name.decode()).value for name, _, _ in self._NOTIFICATIONS]
            addr = ctypes.cast(lib.objc_msgSend, vp).value
            cls = None
            if addr is not None and all(names):
                cls = objc.cls(self._CLASS) or _register_observer_class(
                    objc, self._CLASS, self._NOTIFICATIONS
                )
            if cls:
                observer = objc.send0(objc.send0(cls, objc.sel(b"alloc")), objc.sel(b"init"))
            if not observer or addr is None:
                return False
            ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
            center = objc.send0(ws, objc.sel(b"notificationCenter"))
            add = ctypes.CFUNCTYPE(None, vp, vp, vp, vp, vp, vp)(addr)
            _switch_callbacks[observer] = self._notified
            self._objc, self._observer, self._center = objc, observer, center
            for ns_name, (_, selector, _kind) in zip(names, self._NOTIFICATIONS, strict=True):
                add(
                    center,
                    objc.sel(b"addObserver:selector:name:object:"),
                    observer,
                    objc.sel(selector),
                    ns_name,
                    None,
                )
            log.info("Watching for %s", self._WHAT)
            return True
        except Exception:
            log.exception("Could not watch for %s", self._WHAT)
            if observer and objc is not None:
                self.stop()  # removes whatever was registered and releases it
            return False

    def _notified(self, kind: str) -> None:
        self._callback()

    def stop(self) -> None:
        objc, observer, center = self._objc, self._observer, self._center
        self._observer = None
        if objc is None or observer is None or center is None:
            return
        _switch_callbacks.pop(observer, None)
        try:
            addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
            if addr is None:
                return
            vp = ctypes.c_void_p
            remove = ctypes.CFUNCTYPE(None, vp, vp, vp)(addr)
            remove(center, objc.sel(b"removeObserver:"), observer)
            objc.send0(observer, objc.sel(b"release"))
        except Exception:
            log.exception("Could not stop watching for %s", self._WHAT)


class SwitchWatcher(_WorkspaceWatcher):
    """macOS: calls ``callback`` on the main thread when the user switches
    desktop Space or brings another app to the front. Moyena itself coming
    to the front is ignored. It only listens to notifications the system
    already sends (no polling, no permission) and reads nothing about the
    apps itself: only whether the new front process is Moyena's own. With
    App Awareness on, the callback asks the App Awareness sensor
    (``moyena.awareness.apps``) which app is in front; with it off, nothing
    about the app is read at all.

    ``start()`` returns False (and logs) off macOS or if the runtime refuses.
    """

    def _notified(self, kind: str) -> None:
        objc = self._objc
        if kind == APP_ACTIVATED and objc is not None:
            ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
            front = objc.send0(ws, objc.sel(b"frontmostApplication"))
            if front and objc.send_int(front, objc.sel(b"processIdentifier")) == os.getpid():
                return  # Moyena itself came to the front (its menu or a click)
        # A Space change always counts, even while Moyena is frontmost: its
        # window is on every Space, so macOS may keep it active after a swipe.
        self._callback()


# -- Reduce Motion ---------------------------------------------------------------

REDUCE_MOTION_VAR = "MOYENA_REDUCE_MOTION"  # "1" or "0" overrides the system (checks, demos)


def reduce_motion_enabled(environ: MutableMapping[str, str] | None = None) -> bool:
    """The system's Reduce Motion setting (System Settings > Accessibility >
    Display > Reduce motion): ``NSWorkspace.sharedWorkspace
    .accessibilityDisplayShouldReduceMotion``.

    A plain read of a user preference: no Accessibility permission, no
    prompt, nothing else read. False off macOS and on any failure (full
    motion). ``MOYENA_REDUCE_MOTION`` set to "1" or "0" overrides it on any
    platform. Read it at start and on ``DisplayOptionsWatcher``, never per
    frame."""
    env = os.environ if environ is None else environ
    forced = env.get(REDUCE_MOTION_VAR, "")
    if forced in ("0", "1"):
        return forced == "1"
    if not IS_MACOS:
        return False
    try:
        objc = _objc()
        if objc is None or objc.get_bool is None:
            return False
        ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
        if not ws:
            return False
        return bool(objc.get_bool(ws, objc.sel(b"accessibilityDisplayShouldReduceMotion")))
    except Exception:
        log.exception("Could not read the Reduce Motion setting; assuming it is off")
        return False


class DisplayOptionsWatcher(_WorkspaceWatcher):
    """macOS: calls ``callback`` on the main thread when the accessibility
    display options change (Reduce Motion, Reduce Transparency, contrast).
    The callback re-reads ``reduce_motion_enabled()``; the notification
    itself carries nothing that is read."""

    _CLASS = _DISPLAY_OBSERVER_CLASS
    _NOTIFICATIONS = DISPLAY_NOTIFICATIONS
    _WHAT = "accessibility display option changes"
