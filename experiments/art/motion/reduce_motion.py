"""Read macOS's Reduce Motion setting, without any permission.

``NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion`` is a
plain read of a user preference (System Settings > Accessibility > Display
> Reduce motion). It needs no Accessibility permission, no prompt and no
entitlement. It goes through the same Objective-C runtime helper Moyena
already uses (``moyena.ui.macos._objc``, imported read-only). Elsewhere, or
if anything fails, it answers False (full motion), unless the environment
variable ``MOYENA_REDUCE_MOTION`` is "1" (for testing on any platform).

Production would read it once at start and again on
``NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification`` (the same
observer pattern as ``macos.WorkspaceObserver``), never per frame.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from collections.abc import Callable
from typing import Protocol

log = logging.getLogger(__name__)

ENV = "MOYENA_REDUCE_MOTION"


class Bridge(Protocol):
    """The two Objective-C calls needed (faked in tests)."""

    def shared_workspace(self) -> int | None: ...

    def should_reduce_motion(self, workspace: int) -> bool: ...


class _ObjCBridge:
    def __init__(self) -> None:
        from moyena.ui import macos  # noqa: PLC0415 (macOS only, on use)

        objc = macos._objc()
        if objc is None:
            raise OSError("no Objective-C runtime")
        self._objc = objc
        addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
        if addr is None:
            raise OSError("no objc_msgSend")
        # BOOL getter, no argument.
        self._send_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(addr)

    def shared_workspace(self) -> int | None:
        o = self._objc
        ws: int | None = o.send0(o.cls(b"NSWorkspace"), o.sel(b"sharedWorkspace"))
        return ws

    def should_reduce_motion(self, workspace: int) -> bool:
        sel = self._objc.sel(b"accessibilityDisplayShouldReduceMotion")
        return bool(self._send_bool(workspace, sel))


def system_reduce_motion(
    *,
    platform: str = sys.platform,
    bridge: Callable[[], Bridge] = _ObjCBridge,
    environ: dict[str, str] | None = None,
) -> bool:
    """True when the user asked the system to reduce motion."""
    env = os.environ if environ is None else environ
    if env.get(ENV) == "1":
        return True
    if platform != "darwin":
        return False
    try:
        b = bridge()
        ws = b.shared_workspace()
        if not ws:
            return False
        return b.should_reduce_motion(ws)
    except Exception:
        log.debug("Reduce Motion could not be read; assuming off", exc_info=True)
        return False
