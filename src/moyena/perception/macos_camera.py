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
from collections.abc import Callable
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


# -- asking for access -------------------------------------------------------
#
# OpenCV can ask for camera access itself, but it waits for the answer by
# spinning the main run loop, which fails from a worker thread: no prompt is
# shown and the open fails ("can not spin main run loop from other thread").
# So Moyena asks first, from the UI thread, with
# [AVCaptureDevice requestAccessForMediaType:completionHandler:], and tells
# OpenCV to skip its own check (OPENCV_AVFOUNDATION_SKIP_AUTH).
#
# The completion handler is an Objective-C block. A "global" block (no captured
# variables, never copied to the heap) can be laid out with ctypes; its invoke
# function is a ctypes callback. macOS calls it on a background queue.

_BLOCK_IS_GLOBAL = 1 << 28


class _BlockDescriptor(ctypes.Structure):
    _fields_ = [("reserved", ctypes.c_ulong), ("size", ctypes.c_ulong)]


class _Block(ctypes.Structure):
    _fields_ = [
        ("isa", ctypes.c_void_p),
        ("flags", ctypes.c_int),
        ("reserved", ctypes.c_int),
        ("invoke", ctypes.c_void_p),
        ("descriptor", ctypes.POINTER(_BlockDescriptor)),
    ]


_INVOKE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_bool)
# Blocks and callbacks must stay alive until macOS calls them.
_keepalive: list[object] = []


def request_camera_access(on_result: Callable[[bool], None]) -> bool:
    """Ask macOS for camera access without blocking. ``on_result(granted)`` is
    called later on a background thread. Returns False if the request could not
    be made (not macOS, or the runtime calls failed)."""
    if not IS_MACOS:
        return False
    try:
        objc_path = ctypes.util.find_library("objc")
        if objc_path is None:
            return False
        objc = ctypes.cdll.LoadLibrary(objc_path)
        av = ctypes.cdll.LoadLibrary(AVFOUNDATION)
        system = ctypes.cdll.LoadLibrary("/usr/lib/libSystem.B.dylib")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        media_type = ctypes.c_void_p.in_dll(av, "AVMediaTypeVideo").value
        device_cls = objc.objc_getClass(b"AVCaptureDevice")
        if addr is None or media_type is None or not device_cls:
            return False

        def invoke(_block: int | None, granted: bool) -> None:
            try:
                on_result(bool(granted))
            except Exception:
                log.exception("Camera permission callback failed")

        callback = _INVOKE(invoke)
        descriptor = _BlockDescriptor(0, ctypes.sizeof(_Block))
        block = _Block(
            isa=ctypes.addressof(ctypes.c_void_p.in_dll(system, "_NSConcreteGlobalBlock")),
            flags=_BLOCK_IS_GLOBAL,
            reserved=0,
            invoke=ctypes.cast(callback, ctypes.c_void_p).value,
            descriptor=ctypes.pointer(descriptor),
        )
        _keepalive.extend((callback, descriptor, block))
        send = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(addr)
        send(
            device_cls,
            objc.sel_registerName(b"requestAccessForMediaType:completionHandler:"),
            media_type,
            ctypes.addressof(block),
        )
        log.info("Asked macOS for camera access")
        return True
    except Exception:
        log.exception("Could not request camera access")
        return False
