"""macOS-only window behaviour, via the Objective-C runtime (no extra deps).

Makes Moyena an "accessory" app: no Dock icon, no app menu, and it does not
become the frontmost app when it starts. Elsewhere this is a no-op.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys

log = logging.getLogger(__name__)

NS_APPLICATION_ACTIVATION_POLICY_ACCESSORY = 1
IS_MACOS: bool = sys.platform == "darwin"


def make_accessory_app() -> bool:
    if not IS_MACOS:
        return False
    try:
        path = ctypes.util.find_library("objc")
        if path is None:
            return False
        objc = ctypes.cdll.LoadLibrary(path)
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        if addr is None:
            return False
        send0 = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
        send_long = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long
        )(addr)
        ns_app = send0(
            objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication")
        )
        ok = bool(
            send_long(
                ns_app,
                objc.sel_registerName(b"setActivationPolicy:"),
                NS_APPLICATION_ACTIVATION_POLICY_ACCESSORY,
            )
        )
        log.debug("Accessory activation policy applied: %s", ok)
        return ok
    except Exception:
        log.exception("Could not set macOS accessory activation policy")
        return False
