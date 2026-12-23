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
* Display asleep: ``CGDisplayIsAsleep`` for the main display, one boolean. A
  bubble shown on a dark screen is a promise nobody saw kept.
* Display kept awake: whether anything on the Mac asks macOS not to turn the
  display off while it is idle. ``IOPMCopyAssertionsStatus`` gives a count per
  kind of request and nothing else. The call that says *who* asks
  (``IOPMCopyAssertionsByProcess``) is never made. With no input it is a hint
  that a video may be on; a slide show or a download can cause it as well.
* Microphone in use: whether the default input device is running in any app
  (CoreAudio's ``DeviceIsRunningSomewhere``), one boolean, used only to stay
  quiet. No audio stream is opened, nothing is heard, and which app it is
  cannot be told, so no microphone permission is involved.

Everything is polled (about once a second; the last two every
``SLOW_POLL_SECONDS``) from the UI thread; each call takes microseconds.
Nothing here reads keystroke content, screenshots, documents, window titles,
application names or browser history. Which app is in front is read in one
place only, the App Awareness sensor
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
    display_kept_awake: bool | None = None  # something asks for the display to stay on
    mic_in_use: bool | None = None  # the default input device is running in some app
    display_asleep: bool | None = None  # the main display is off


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
    # WOKE only: the monotonic clock ran through ``seconds`` as well (a stall
    # between two ticks, read as a sleep), so nothing timed on it is behind.
    counted: bool = False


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


SLOW_POLL_SECONDS = 5.0  # the two aggregate signals below change rarely


class SlowSignal:
    """A yes/no reading taken at most every ``every`` seconds and kept in
    between. A reading that fails is None ("could not tell"), logged once by
    the kind of error, and never stops the poll."""

    def __init__(
        self, name: str, read: Callable[[], bool | None], every: float = SLOW_POLL_SECONDS
    ) -> None:
        self._name = name
        self._read = read
        self._every = every
        self._due: float | None = None
        self._value: bool | None = None
        self._failed = False

    def value(self, now: float) -> bool | None:
        if self._due is None or now >= self._due:
            self._due = now + self._every
            try:
                self._value = self._read()
            except Exception as exc:
                self._value = None
                if not self._failed:
                    self._failed = True
                    log.warning("%s could not be read (%s)", self._name, type(exc).__name__)
        return self._value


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

    def integer(self, ref: int | None) -> int | None:
        """The value of a CFNumber (None for nothing, or anything else)."""
        if not ref or self.lib.CFGetTypeID(ref) != self.lib.CFNumberGetTypeID():
            return None
        value = ctypes.c_int64(0)
        if not self.lib.CFNumberGetValue(ref, _kCFNumberSInt64Type, ctypes.byref(value)):
            return None
        return value.value


class _DisplayKeptAwake:
    """Whether any request to keep the display on is held, from the system's
    totals per kind. Who holds one is never asked."""

    KINDS = ("PreventUserIdleDisplaySleep", "NoDisplaySleepAssertion")  # new and old name

    def __init__(self, cf: _CoreFoundation, iokit: ctypes.CDLL) -> None:
        iokit.IOPMCopyAssertionsStatus.restype = ctypes.c_int32
        iokit.IOPMCopyAssertionsStatus.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self._cf = cf
        self._iokit = iokit
        self._keys = tuple(cf.string(kind) for kind in self.KINDS)

    def read(self) -> bool | None:
        totals = ctypes.c_void_p()
        failed = self._iokit.IOPMCopyAssertionsStatus(ctypes.byref(totals)) != 0
        if failed or not totals.value:
            return None
        try:
            get = self._cf.lib.CFDictionaryGetValue
            found = [self._cf.integer(get(totals, key)) for key in self._keys]
        finally:
            self._cf.lib.CFRelease(totals)
        known = [n for n in found if n is not None]
        return any(n > 0 for n in known) if known else None


class _AudioAddress(ctypes.Structure):
    """CoreAudio's ``AudioObjectPropertyAddress``."""

    _fields_ = (
        ("selector", ctypes.c_uint32),
        ("scope", ctypes.c_uint32),
        ("element", ctypes.c_uint32),
    )


def _four(code: str) -> int:
    """One of Apple's four-character codes."""
    return int.from_bytes(code.encode("ascii"), "big")


class _MicInUse:
    """Whether the default audio input device is running in any app. Two
    property reads: no stream is opened and no sound is touched."""

    SYSTEM = 1  # kAudioObjectSystemObject
    INPUT = _four("dIn ")  # kAudioHardwarePropertyDefaultInputDevice
    OUTPUT = _four("dOut")  # kAudioHardwarePropertyDefaultOutputDevice
    RUNNING = _four("gone")  # kAudioDevicePropertyDeviceIsRunningSomewhere
    GLOBAL = _four("glob")  # kAudioObjectPropertyScopeGlobal

    def __init__(self, audio: ctypes.CDLL | None = None) -> None:
        self._audio = audio or ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
        get = self._audio.AudioObjectGetPropertyData
        get.restype = ctypes.c_int32
        get.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(_AudioAddress),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]

    def _property(self, device: int, selector: int) -> int | None:
        address = _AudioAddress(selector, self.GLOBAL, 0)
        value, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
        failed = self._audio.AudioObjectGetPropertyData(
            device, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)
        )
        return None if failed else value.value

    def read(self) -> bool | None:
        device = self._property(self.SYSTEM, self.INPUT)
        if device is None:
            return None
        if device == 0:
            return False  # no input device: nothing can be using one
        if device == self._property(self.SYSTEM, self.OUTPUT):
            # A headset that is one device for both ways also "runs" while it
            # only plays sound: this cannot say that its microphone is in use.
            return None
        running = self._property(device, self.RUNNING)
        return None if running is None else running != 0


def _optional(name: str, make: Callable[[], Callable[[], bool | None]]) -> SlowSignal:
    """A signal that is None for good when its framework is not there."""
    try:
        return SlowSignal(name, make())
    except Exception as exc:
        log.warning("%s not available (%s)", name, type(exc).__name__)
        return SlowSignal(name, lambda: None)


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
        self._asleep_available = self._prepare_display_asleep()
        self._kept_awake = _optional(
            "Display kept awake", lambda: _DisplayKeptAwake(self._cf, iokit).read
        )
        self._mic = _optional("Microphone in use", lambda: _MicInUse().read)
        if not self.idle_available:
            log.warning("IOHIDSystem HIDIdleTime not available; idle time unknown")

    def _idle(self) -> float | None:
        if not self._service:
            return None
        ref = self._iokit.IORegistryEntryCreateCFProperty(self._service, self._idle_key, None, 0)
        if not ref:
            return None
        try:
            value = self._cf.integer(ref)
            return None if value is None else value / 1e9  # nanoseconds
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
            number = self._cf.integer(value)
            return None if number is None else number != 0
        finally:
            self._cf.lib.CFRelease(session)

    def _prepare_display_asleep(self) -> bool:
        try:
            self._cg.CGMainDisplayID.restype = ctypes.c_uint32
            self._cg.CGMainDisplayID.argtypes = []
            self._cg.CGDisplayIsAsleep.restype = ctypes.c_uint32
            self._cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        except AttributeError:
            log.warning("CGDisplayIsAsleep not available; a dark display cannot be told")
            return False
        return True

    def _display_asleep(self) -> bool | None:
        if not self._asleep_available:
            return None
        return bool(self._cg.CGDisplayIsAsleep(self._cg.CGMainDisplayID()))

    def sample(self) -> ActivitySample:
        try:
            idle = self._idle()
        except OSError:
            idle = None
        try:
            locked = self._locked()
        except OSError:
            locked = None
        now = self._clock()
        return ActivitySample(
            now,
            idle,
            locked,
            display_kept_awake=self._kept_awake.value(now),
            mic_in_use=self._mic.value(now),
            display_asleep=self._display_asleep(),
        )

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
