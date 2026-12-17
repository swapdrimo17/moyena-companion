"""Carries memory's results onto the UI thread.

The memory service does its work on its own thread and never imports Qt. It
is given one function, ``post``, and calls it with a small callable whenever
a query result, a finished delete or a finished export is ready. ``UiPoster``
is that function for the running app: ``post`` may be called from any
thread, and the callable then runs on the UI thread through a queued signal,
the way the camera's results arrive (``PerceptionController``).

A callable that raises breaks nothing: the error is caught and its type is
logged, never its message, which could hold a value. After ``close`` nothing
more runs, also what was already waiting. At most ``MAX_WAITING`` callables
wait at once; beyond that they are dropped and counted, so a UI thread that
stopped answering cannot make the queue grow without end.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal

log = logging.getLogger(__name__)

MAX_WAITING = 1024


class UiPoster(QObject):
    """See the module docstring. Create it on the UI thread."""

    _posted = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._closed = False
        self._waiting = 0
        self._dropped = 0
        # Queued also when posted from the UI thread itself: a result never
        # arrives inside the call that asked for it.
        self._posted.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def post(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the UI thread, soon. From any thread."""
        with self._lock:
            if self._closed:
                return
            if self._waiting >= MAX_WAITING:
                self._dropped += 1
                return
            self._waiting += 1
        try:
            self._posted.emit(fn)
        except RuntimeError:  # the Qt object is already gone (the app is quitting)
            with self._lock:
                self._waiting -= 1

    def close(self) -> None:
        """Nothing posted runs from now on, also what is waiting."""
        with self._lock:
            self._closed = True
            dropped = self._dropped
        if dropped:
            log.warning("Memory results dropped because the UI was busy: %d", dropped)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def waiting(self) -> int:
        """Callables posted and not yet run."""
        return self._waiting

    @property
    def dropped(self) -> int:
        """Callables refused because ``MAX_WAITING`` were waiting."""
        return self._dropped

    def _run(self, fn: Callable[[], None]) -> None:
        with self._lock:
            self._waiting -= 1
            if self._closed:
                return
        try:
            fn()
        except Exception as exc:
            # The type only: a message could hold an app or a stored value.
            log.warning("A memory result could not be handled (%s)", type(exc).__name__)
