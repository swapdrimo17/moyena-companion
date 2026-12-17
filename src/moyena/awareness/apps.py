"""The app sensor: which app is in front, and nothing else (macOS).

``MacAppSensor.read`` asks ``NSWorkspace.sharedWorkspace.frontmostApplication``
for two things: its bundle identifier and its localised name. It uses the
Objective-C runtime through ctypes (the helper in ``moyena.ui.macos``), so it
needs no extra dependency and no macOS permission: the frontmost app is public
to every process, unlike window titles or contents, which are never read.

Privacy rules kept here (see ``moyena.awareness.model``):

* Nothing is read unless App Awareness is enabled (``set_settings``). While it
  is off, ``read`` returns without touching the runtime at all.
* Moyena itself (its own process, or a bundle id of its own) is never reported:
  ``read`` returns ``None`` and the tracker is told nothing, so the app that was
  in front before Moyena keeps its stint. Clicking Moyena neither ends that
  stint nor adds to it beyond ordinary active-time counting (input while
  Moyena is in front counts like input anywhere else, as the stint's active
  time, because the stint goes on).
* The login window and the screen saver are not apps the user is in: they
  come to the front around a lock, sometimes a moment before the lock itself
  is seen. ``read`` returns ``None`` for them, like for Moyena, so nothing is
  named and no stint begins or ends.
* A bundle id the config file could not store (``config.valid_bundle_id``:
  ASCII letters, digits, dots, hyphens and underscores, 1 to 255 characters)
  is unknown (``app`` is ``None``): any app Moyena can name can be made
  private.
* A private app becomes ``PRIVATE_APP`` before its name is even asked for.
  A private browser covers its web apps (``moyena.awareness.webapps``).
* A web app is reported as its browser: the browser's bundle id (lower case)
  and a name from a built-in table. Its own name is usually a site's name,
  which would be browser history, so it is never asked for.
* Names are sanitised: every identity is built by ``AppIdentity.create``,
  which runs ``sanitize_display_name``. Names and bundle ids are never
  logged, stored or put in an exception: failures log a fixed message.

This is the only module in ``src`` allowed to use the two selectors above
(``tests/test_privacy.py`` checks it). Everything runs on the main thread.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from typing import Final, Protocol

from moyena.awareness.categories import category_for
from moyena.awareness.model import (
    PRIVATE_APP,
    RAW_NAME_MAX,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
)
from moyena.awareness.webapps import (
    browser_name,
    canonical_bundle_id,
    covered_by_private,
    is_web_app,
)
from moyena.config import valid_bundle_id

log = logging.getLogger(__name__)

OWN_BUNDLE_ID: Final = "io.github.swapdrimo17.moyena-companion"
"""Moyena's bundle id. It and every id below it (the perception helper) are skipped."""

IS_MACOS: bool = sys.platform == "darwin"

_NOT_APPS: Final = frozenset({"com.apple.loginwindow", "com.apple.screensaver"})
"""Casefolded bundle ids that are part of locking, not apps; ids below them too
(``com.apple.ScreenSaver.Engine``, its ``legacyScreenSaver``)."""

_SEL_SHARED: Final = b"sharedWorkspace"
_SEL_FRONT: Final = b"frontmostApplication"
_SEL_PID: Final = b"processIdentifier"
_SEL_IDENTIFIER: Final = b"bundleIdentifier"
_SEL_NAME: Final = b"localizedName"


class ObjCRuntime(Protocol):
    """The few Objective-C calls the sensor makes. Tests pass a fake."""

    def class_named(self, name: bytes) -> int | None: ...

    def send_object(self, receiver: int, selector: bytes) -> int | None: ...

    def send_int(self, receiver: int, selector: bytes) -> int: ...

    def string(self, ns_string: int | None) -> str | None:
        """An ``NSString`` as text; ``None`` for nil."""
        ...


class AppSensor(Protocol):
    """Reads the frontmost app. Used by the integration; tests use a fake."""

    def set_settings(self, settings: AwarenessSettings) -> None: ...

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        """The front app at ``at`` (``time.monotonic()``).

        ``None``: nothing to report (awareness disabled, or Moyena itself, the
        login window or the screen saver is in front); the tracker is not told
        anything. An observation whose ``app``
        is ``None``: the front app could not be read (unknown).
        """
        ...


class _Self:
    """Marker: nothing to report (Moyena itself, the login window or the screen saver)."""


_SELF: Final = _Self()


class MacAppSensor:
    """The macOS sensor. Constructing it reads nothing."""

    def __init__(
        self,
        runtime: ObjCRuntime | None = None,
        *,
        own_pid: int | None = None,
        own_bundle_id: str = OWN_BUNDLE_ID,
    ) -> None:
        self._runtime = runtime
        self._runtime_tried = runtime is not None
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._own_bundle_id = own_bundle_id.casefold()
        self._settings = AwarenessSettings()
        self._private: frozenset[str] = frozenset()

    def __repr__(self) -> str:
        return f"MacAppSensor(enabled={self._settings.enabled})"

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    def set_settings(self, settings: AwarenessSettings) -> None:
        self._settings = settings
        self._private = frozenset(b.strip().casefold() for b in settings.private_apps)

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        if not self._settings.enabled:
            return None
        runtime = self._load_runtime()
        if runtime is None:
            return ForegroundObservation(at, None, source)
        try:
            found = self._frontmost(runtime)
        except Exception as exc:
            # Fixed text and the exception type only: a message could carry a name.
            log.warning("Could not read the front app (%s)", type(exc).__name__)
            found = None
        if isinstance(found, _Self):
            return None
        return ForegroundObservation(at, found, source)

    # -- internals -------------------------------------------------------------

    def _load_runtime(self) -> ObjCRuntime | None:
        if not self._runtime_tried:
            self._runtime_tried = True
            self._runtime = _ctypes_runtime()
        return self._runtime

    def _is_own(self, bundle_id: str) -> bool:
        key = bundle_id.casefold()
        return key == self._own_bundle_id or key.startswith(self._own_bundle_id + ".")

    @staticmethod
    def _front_object(rt: ObjCRuntime) -> int | None:
        workspace_class = rt.class_named(b"NSWorkspace")
        workspace = rt.send_object(workspace_class, _SEL_SHARED) if workspace_class else None
        return rt.send_object(workspace, _SEL_FRONT) if workspace else None

    def _frontmost(self, rt: ObjCRuntime) -> AppIdentity | _Self | None:
        front = self._front_object(rt)
        if not front:
            return None
        if rt.send_int(front, _SEL_PID) == self._own_pid:
            return _SELF
        bundle_id = (rt.string(rt.send_object(front, _SEL_IDENTIFIER)) or "").strip()
        if not valid_bundle_id(bundle_id):
            return None  # it could not be made private, so it is never named
        if self._is_own(bundle_id) or _is_lock_screen(bundle_id):
            return _SELF
        if covered_by_private(bundle_id, self._private):
            return PRIVATE_APP  # its name is never asked for
        return self._identity(rt, front, bundle_id)

    @staticmethod
    def _identity(rt: ObjCRuntime, front: int, bundle_id: str) -> AppIdentity:
        """The identity of a front app that is neither private nor skipped."""
        if is_web_app(bundle_id):
            # Known as its browser only: a web app's own name is a site's name.
            parent = canonical_bundle_id(bundle_id)
            return AppIdentity.create(parent, browser_name(parent), category_for(parent))
        raw = rt.string(rt.send_object(front, _SEL_NAME))
        return AppIdentity.create(
            bundle_id, raw[:RAW_NAME_MAX] if raw else None, category_for(bundle_id)
        )


def _is_lock_screen(bundle_id: str) -> bool:
    key = bundle_id.casefold()
    return any(key == k or key.startswith(k + ".") for k in _NOT_APPS)


class NullAppSensor:
    """For platforms without an implementation: never reports anything."""

    def __repr__(self) -> str:
        return "NullAppSensor()"

    def set_settings(self, settings: AwarenessSettings) -> None:
        return None

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        return None


def create_app_sensor() -> AppSensor:
    """``MacAppSensor`` on macOS, otherwise ``NullAppSensor``. Reads nothing yet."""
    if IS_MACOS:
        return MacAppSensor()
    return NullAppSensor()


# -- the real runtime -------------------------------------------------------------


class _CtypesRuntime:
    """``ObjCRuntime`` over ``moyena.ui.macos._objc`` plus a C-string message."""

    def __init__(self) -> None:
        from moyena.ui.macos import _objc  # noqa: PLC0415 (Qt only when really used)

        objc = _objc()
        if objc is None:
            raise OSError("Objective-C runtime unavailable")
        addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
        if addr is None:
            raise OSError("objc_msgSend unavailable")
        vp = ctypes.c_void_p
        self._objc = objc
        self._send_cstring = ctypes.CFUNCTYPE(ctypes.c_char_p, vp, vp)(addr)

    def class_named(self, name: bytes) -> int | None:
        return self._objc.cls(name)

    def send_object(self, receiver: int, selector: bytes) -> int | None:
        result: int | None = self._objc.send0(receiver, self._objc.sel(selector))
        return result

    def send_int(self, receiver: int, selector: bytes) -> int:
        return int(self._objc.send_int(receiver, self._objc.sel(selector)))

    def string(self, ns_string: int | None) -> str | None:
        if not ns_string:
            return None
        raw: bytes | None = self._send_cstring(ns_string, self._objc.sel(b"UTF8String"))
        if raw is None:
            return None
        return raw.decode("utf-8", errors="replace")


def _ctypes_runtime() -> ObjCRuntime | None:
    if not IS_MACOS:
        return None
    try:
        return _CtypesRuntime()
    except Exception as exc:
        log.warning("App awareness unavailable: no Objective-C runtime (%s)", type(exc).__name__)
        return None
