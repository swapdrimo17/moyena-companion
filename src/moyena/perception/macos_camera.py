"""Reads macOS camera authorisation through the Objective-C runtime.

Uses ``[AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeVideo]``.
The status belongs to the "responsible" app: when Moyena is started from a
terminal, that is the terminal app. Other platforms report AUTHORIZED, because
they have no equivalent permission gate.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
from enum import Enum

log = logging.getLogger(__name__)

IS_MACOS: bool = sys.platform == "darwin"
AVFOUNDATION = "/System/Library/Frameworks/AVFoundation.framework/AVFoundation"


class CameraAuthorization(Enum):
    NOT_DETERMINED = 0
    RESTRICTED = 1
    DENIED = 2
    AUTHORIZED = 3
    UNKNOWN = -1


def camera_authorization() -> CameraAuthorization:
    if not IS_MACOS:
        return CameraAuthorization.AUTHORIZED
    try:
        objc_path = ctypes.util.find_library("objc")
        if objc_path is None:
            return CameraAuthorization.UNKNOWN
        objc = ctypes.cdll.LoadLibrary(objc_path)
        av = ctypes.cdll.LoadLibrary(AVFOUNDATION)
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        media_type = ctypes.c_void_p.in_dll(av, "AVMediaTypeVideo").value
        device_cls = objc.objc_getClass(b"AVCaptureDevice")
        if addr is None or media_type is None or not device_cls:
            return CameraAuthorization.UNKNOWN
        send = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            addr
        )
        status = int(
            send(device_cls, objc.sel_registerName(b"authorizationStatusForMediaType:"), media_type)
        )
        return CameraAuthorization(status)
    except Exception:
        log.exception("Could not read camera authorisation status")
        return CameraAuthorization.UNKNOWN
