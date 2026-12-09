"""One running Moyena per configuration.

Two copies (for example ``uv run moyena`` and ``Moyena.app`` at once) would
show two characters, write the same config file and, with the camera on,
compete for the camera. The first copy holds a lock file next to its config;
a second copy using the same config sees the lock and exits.

The lock is keyed on the config folder, not global, so tests and benchmarks
that run with their own temporary config are not blocked by a real session.
Qt's ``QLockFile`` stores the owner's process id: if the owner crashed, the
next start detects the stale lock and takes it over.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QLockFile

LOCK_NAME = "moyena.lock"


def acquire_instance_lock(folder: Path) -> QLockFile | None:
    """Return the held lock, or None if another live Moyena already holds it.

    Keep the returned object alive for as long as the app runs; it is released
    when unlocked or garbage collected, and on process exit."""
    folder.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(folder / LOCK_NAME))
    # Never treat a lock as stale by age: only a dead owner makes it stale.
    lock.setStaleLockTime(0)
    if lock.tryLock(0):
        return lock
    return None
