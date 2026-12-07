"""macOS-only window behaviour, via the Objective-C runtime (no extra deps).

Makes Moyena an "accessory" app: no Dock icon and no app menu. Also hands
keyboard focus back after launch: when started from a terminal (or any app
that is frontmost), Qt activates Moyena in that app's place, which would take
focus away from the user. Elsewhere these are no-ops.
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
IS_MACOS: bool = sys.platform == "darwin"


@dataclass(frozen=True)
class _ObjC:
    lib: ctypes.CDLL
    send0: Callable[..., Any]
    send_long: Callable[..., Any]
    send_int: Callable[..., Any]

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
