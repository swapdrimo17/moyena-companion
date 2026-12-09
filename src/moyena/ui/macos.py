"""macOS-only window behaviour, via the Objective-C runtime (no extra deps).

Makes Moyena an "accessory" app: no Dock icon and no app menu. Also hands
keyboard focus back after launch: when started from a terminal (or any app
that is frontmost), Qt activates Moyena in that app's place, which would take
focus away from the user. Keeps the character window over every app, on every
desktop Space, including full-screen apps, and tells the app when the user
switches app or desktop. Elsewhere these are no-ops.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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


class LaunchFocusGuard:
    """Remembers the frontmost app at startup and gives focus back to it once.

    Call ``remember()`` before the event loop starts, and ``restore()`` when
    Moyena first becomes the active app.
    """

    def __init__(self) -> None:
        self._objc: _ObjC | None = None
        self._previous: int | None = None

    def remember(self) -> bool:
        if not IS_MACOS:
            return False
        try:
            objc = _objc()
            if objc is None:
                return False
            ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
            front = objc.send0(ws, objc.sel(b"frontmostApplication"))
            if not front:
                return False
            pid = objc.sel(b"processIdentifier")
            if objc.send_int(front, pid) == os.getpid():
                return False
            objc.send0(front, objc.sel(b"retain"))
            self._objc, self._previous = objc, front
            return True
        except Exception:
            log.exception("Could not read the frontmost application")
            return False

    def restore(self) -> bool:
        objc, previous = self._objc, self._previous
        self._objc = self._previous = None
        if objc is None or previous is None:
            return False
        try:
            ok = bool(objc.send_long(previous, objc.sel(b"activateWithOptions:"), 0))
            objc.send0(previous, objc.sel(b"release"))
            log.debug("Returned focus to the launching app: %s", ok)
            return ok
        except Exception:
            log.exception("Could not return focus to the launching app")
            return False


# Workspace notifications that mean "the user is now looking at another app or
# desktop": a Space switch (swiping between desktops or full-screen apps) and
# an app coming to the front (Cmd-Tab, a click, the Dock). Each gets its own
# Objective-C method, so the two can be told apart without reading anything
# from the notification itself.
SPACE_CHANGED = "space"
APP_ACTIVATED = "app"
SWITCH_NOTIFICATIONS = (
    (b"NSWorkspaceActiveSpaceDidChangeNotification", b"moyenaSpaceChanged:", SPACE_CHANGED),
    (b"NSWorkspaceDidActivateApplicationNotification", b"moyenaAppActivated:", APP_ACTIVATED),
)
_OBSERVER_CLASS = b"MoyenaSwitchObserver"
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


_switch_imps: dict[str, Any] = {}


def _imps() -> dict[str, Any]:
    if not _switch_imps:
        _switch_imps[SPACE_CHANGED] = _IMP(_on_space_changed)
        _switch_imps[APP_ACTIVATED] = _IMP(_on_app_activated)
    return _switch_imps


def _register_observer_class(objc: _ObjC) -> int | None:
    """Define the NSObject subclass whose methods receive the notifications."""
    lib, vp = objc.lib, ctypes.c_void_p
    lib.objc_allocateClassPair.restype = vp
    lib.objc_allocateClassPair.argtypes = [vp, ctypes.c_char_p, ctypes.c_size_t]
    lib.objc_registerClassPair.argtypes = [vp]
    lib.objc_disposeClassPair.argtypes = [vp]
    lib.class_addMethod.restype = ctypes.c_bool
    lib.class_addMethod.argtypes = [vp, vp, vp, ctypes.c_char_p]
    cls: int | None = lib.objc_allocateClassPair(objc.cls(b"NSObject"), _OBSERVER_CLASS, 0)
    if not cls:
        return None
    imps = _imps()
    for _name, selector, kind in SWITCH_NOTIFICATIONS:
        if not lib.class_addMethod(cls, objc.sel(selector), ctypes.cast(imps[kind], vp), b"v@:@"):
            # Without the method, a notification would raise an Objective-C
            # exception and take the app down. Give up instead.
            lib.objc_disposeClassPair(cls)
            return None
    lib.objc_registerClassPair(cls)
    return cls


class SwitchWatcher:
    """macOS: calls ``callback`` on the main thread when the user switches
    desktop Space or brings another app to the front. Moyena itself coming
    to the front is ignored. It only listens to notifications the system
    already sends (no polling, no permission) and reads nothing about the apps.

    ``start()`` returns False (and logs) off macOS or if the runtime refuses.
    """

    def __init__(self, callback: Callable[[], None]) -> None:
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
            names = [vp.in_dll(appkit, name.decode()).value for name, _, _ in SWITCH_NOTIFICATIONS]
            addr = ctypes.cast(lib.objc_msgSend, vp).value
            cls = None
            if addr is not None and all(names):
                cls = objc.cls(_OBSERVER_CLASS) or _register_observer_class(objc)
            if cls:
                observer = objc.send0(objc.send0(cls, objc.sel(b"alloc")), objc.sel(b"init"))
            if not observer or addr is None:
                return False
            ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
            center = objc.send0(ws, objc.sel(b"notificationCenter"))
            add = ctypes.CFUNCTYPE(None, vp, vp, vp, vp, vp, vp)(addr)
            _switch_callbacks[observer] = self._notified
            self._objc, self._observer, self._center = objc, observer, center
            for ns_name, (_, selector, _kind) in zip(names, SWITCH_NOTIFICATIONS, strict=True):
                add(
                    center,
                    objc.sel(b"addObserver:selector:name:object:"),
                    observer,
                    objc.sel(selector),
                    ns_name,
                    None,
                )
            log.info("Watching for app and desktop switches")
            return True
        except Exception:
            log.exception("Could not watch for app and desktop switches")
            if observer and objc is not None:
                self.stop()  # removes whatever was registered and releases it
            return False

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
            log.exception("Could not stop watching for switches")
