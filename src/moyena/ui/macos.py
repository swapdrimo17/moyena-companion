"""macOS-only window behaviour, via the Objective-C runtime (no extra deps).

Makes Moyena an "accessory" app: no Dock icon and no app menu. Also hands
keyboard focus back after launch: when started from a terminal (or any app
that is frontmost), Qt activates Moyena in that app's place, which would take
focus away from the user. Keeps the character window over every app, on every
desktop Space, including full-screen apps. Elsewhere these are no-ops.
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


def float_above_all_spaces(win_id: int) -> bool:
    """Show the window on every Space and over full-screen apps, above floating panels.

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
        objc.set_ulong(window, objc.sel(b"setCollectionBehavior:"), OVERLAY_COLLECTION_BEHAVIOR)
        objc.set_long(window, objc.sel(b"setLevel:"), NS_STATUS_WINDOW_LEVEL)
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
