"""Non-camera awareness: aggregate computer activity, lock state and sleep.

Only aggregate signals are read, and none needs an extra macOS permission:

* Idle time: seconds since the last keyboard, mouse or trackpad input, from
  IOKit's ``IOHIDSystem`` ``HIDIdleTime`` property. This is a single number
  maintained by the system; no input events, keys or positions are observed,
  so neither Accessibility nor Input Monitoring permission is involved.
* Screen lock: the ``CGSSessionScreenIsLocked`` flag of the current login
  session (``CGSessionCopyCurrentDictionary``).
* Sleep: detected without any notification by comparing a clock that keeps
  running while the Mac sleeps with one that does not. Python's
  ``time.monotonic()`` stops during sleep on macOS, so a wake shows up as a
  jump in the difference.

Everything is polled (about once a second) from the UI thread; each call takes
microseconds. Nothing here reads keystroke content, screenshots, documents,
window titles, application names or browser history. Which app is in front
is read in one place only, the App Awareness sensor
(``moyena.awareness.apps``), and only while the user has App Awareness on.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ActivitySample:
    """One poll of the activity sensors. ``None`` means "could not tell"."""

    timestamp: float  # time.monotonic()
    idle_seconds: float | None
    screen_locked: bool | None


class SystemEventKind(Enum):
    LOCKED = "locked"
    UNLOCKED = "unlocked"
    WOKE = "woke"  # system slept and woke up; ``seconds`` says for how long
    APP_STARTED = "app_started"
    APP_PAUSED = "app_paused"
    APP_RESUMED = "app_resumed"
    APP_HIDDEN = "app_hidden"
    APP_SHOWN = "app_shown"


@dataclass(frozen=True, slots=True)
class SystemEvent:
    kind: SystemEventKind
    timestamp: float  # time.monotonic()
    seconds: float | None = None


class ActivitySource(Protocol):
    @property
    def idle_available(self) -> bool: ...

    @property
    def lock_available(self) -> bool: ...

    def sample(self) -> ActivitySample: ...


class NullActivitySource:
    """For platforms without an implementation: always "could not tell"."""

    idle_available = False
    lock_available = False

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock

    def sample(self) -> ActivitySample:
        return ActivitySample(self._clock(), None, None)


# -- macOS ---------------------------------------------------------------------

_kCFNumberSInt64Type = 4  # noqa: N816 (Apple's constant name)
_kCFStringEncodingUTF8 = 0x08000100  # noqa: N816


class _CoreFoundation:
    def __init__(self) -> None:
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        vp = ctypes.c_void_p
        cf.CFStringCreateWithCString.restype = vp
        cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [vp, ctypes.c_int, vp]
        cf.CFDictionaryGetValue.restype = vp
        cf.CFDictionaryGetValue.argtypes = [vp, vp]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [vp]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [vp]
        cf.CFBooleanGetTypeID.restype = ctypes.c_ulong
        cf.CFNumberGetTypeID.restype = ctypes.c_ulong
        cf.CFRelease.argtypes = [vp]
        self.lib = cf

    def string(self, text: str) -> int:
        ref: int | None = self.lib.CFStringCreateWithCString(
            None, text.encode(), _kCFStringEncodingUTF8
        )
        if not ref:
            raise OSError(f"CFStringCreateWithCString failed for {text!r}")
        return ref


class MacActivitySource:
    """Idle time from IOKit and lock state from CoreGraphics, via ctypes."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._cf = _CoreFoundation()
        vp = ctypes.c_void_p
        iokit = ctypes.CDLL(ctypes.util.find_library("IOKit"))
        iokit.IOServiceMatching.restype = vp
        iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        iokit.IOServiceGetMatchingService.restype = ctypes.c_uint32
        iokit.IOServiceGetMatchingService.argtypes = [ctypes.c_uint32, vp]
        iokit.IORegistryEntryCreateCFProperty.restype = vp
        iokit.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint32, vp, vp, ctypes.c_uint32]
        iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]
        self._iokit = iokit
        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cg.CGSessionCopyCurrentDictionary.restype = vp
        cg.CGSessionCopyCurrentDictionary.argtypes = []
        self._cg = cg
        self._idle_key = self._cf.string("HIDIdleTime")
        self._lock_key = self._cf.string("CGSSessionScreenIsLocked")
        # IOServiceMatching's dictionary is consumed by IOServiceGetMatchingService.
        self._service = iokit.IOServiceGetMatchingService(
            0, iokit.IOServiceMatching(b"IOHIDSystem")
        )
        self.idle_available = self._service != 0 and self._idle() is not None
        self.lock_available = True  # an absent key simply means "not locked"
        if not self.idle_available:
            log.warning("IOHIDSystem HIDIdleTime not available; idle time unknown")

    def _idle(self) -> float | None:
        if not self._service:
            return None
        ref = self._iokit.IORegistryEntryCreateCFProperty(self._service, self._idle_key, None, 0)
        if not ref:
            return None
        try:
            cf = self._cf.lib
            if cf.CFGetTypeID(ref) != cf.CFNumberGetTypeID():
                return None
            value = ctypes.c_int64(0)
            if not cf.CFNumberGetValue(ref, _kCFNumberSInt64Type, ctypes.byref(value)):
                return None
            return value.value / 1e9  # nanoseconds
        finally:
            self._cf.lib.CFRelease(ref)

    def _locked(self) -> bool | None:
        session = self._cg.CGSessionCopyCurrentDictionary()
        if not session:
            return None  # no GUI session (for example over SSH)
        try:
            cf = self._cf.lib
            value = cf.CFDictionaryGetValue(session, self._lock_key)
            if not value:
                return False
            if cf.CFGetTypeID(value) == cf.CFBooleanGetTypeID():
                return bool(cf.CFBooleanGetValue(value))
            number = ctypes.c_int64(0)
            if cf.CFNumberGetValue(value, _kCFNumberSInt64Type, ctypes.byref(number)):
                return number.value != 0
            return None
        finally:
            self._cf.lib.CFRelease(session)

    def sample(self) -> ActivitySample:
        try:
            idle = self._idle()
        except OSError:
            idle = None
        try:
            locked = self._locked()
        except OSError:
            locked = None
        return ActivitySample(self._clock(), idle, locked)

    def close(self) -> None:
        if self._service:
            self._iokit.IOObjectRelease(self._service)
            self._service = 0


def create_activity_source() -> ActivitySource:
    if sys.platform == "darwin":
        try:
            return MacActivitySource()
        except (OSError, AttributeError, TypeError):
            log.exception("macOS activity sensors unavailable")
    return NullActivitySource()


# -- sleep detection -------------------------------------------------------------


def _sleep_inclusive_clock() -> Callable[[], float]:
    """A clock that keeps counting while the computer sleeps."""
    if sys.platform == "darwin" and hasattr(time, "CLOCK_MONOTONIC"):
        return lambda: time.clock_gettime(time.CLOCK_MONOTONIC)
    boottime = getattr(time, "CLOCK_BOOTTIME", None)  # Linux only; absent from macOS stubs
    if boottime is not None:
        return lambda: time.clock_gettime(boottime)
    return time.time  # may jump with clock adjustments; threshold absorbs small ones


class SleepDetector:
    """Reports a WOKE event when the sleep-inclusive clock ran ahead of
    ``time.monotonic()`` by more than ``threshold`` since the last poll."""

    def __init__(
        self,
        *,
        threshold: float = 5.0,
        monotonic: Callable[[], float] = time.monotonic,
        inclusive: Callable[[], float] | None = None,
    ) -> None:
        self.threshold = threshold
        self._monotonic = monotonic
        self._inclusive = inclusive or _sleep_inclusive_clock()
        self._last: tuple[float, float] | None = None

    def poll(self) -> SystemEvent | None:
        now, wall = self._monotonic(), self._inclusive()
        last, self._last = self._last, (now, wall)
        if last is None:
            return None
        slept = (wall - last[1]) - (now - last[0])
        if slept > self.threshold:
            return SystemEvent(SystemEventKind.WOKE, now, round(slept, 1))
        return None
