"""The few times Moyena's pacing must remember across a restart. No Qt.

Two promises would otherwise break when the app restarts:

* "Respect explicit requests for silence": Don't disturb ("Quiet time")
  must hold for the time it has left, not end with the process.
* "Do not silently increase interaction frequency beyond the selected
  mode": the mode's minimum gap and rolling-hour cap must still count the
  unsolicited bubbles shown before the restart.

So the behaviour policy (``BehaviourPolicy.pacing`` and ``restore_pacing``)
keeps, in one small JSON file in the app's data directory
(``config.default_data_dir() / "pacing.json"``):

* ``quiet_until``: the wall-clock time (``time.time()``) Don't disturb ends,
  or nothing;
* ``shown``: the wall-clock times of the last few (``MAX_SHOWN``)
  unsolicited bubbles shown within the last hour.

Times only: no topic, kind, words, app or reply. Wall-clock times, because
the monotonic clock starts again at a reboot and may not count a sleep. The
file is replaced atomically, readable only by the user (0600), and loaded
defensively: a missing, unreadable, oversized, corrupt (deeply nested
included) or wrongly typed file reads as nothing remembered, and a value that
does not fit is skipped. A file from a newer version is left untouched and
never written over. Nothing here is logged but the kind of an error.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
FILENAME = "pacing.json"
TMP_PREFIX, TMP_SUFFIX = ".pacing-", ".tmp"
MAX_SHOWN = 8  # more than any mode's hourly cap
MAX_FILE_BYTES = 4096
FILE_MODE = 0o600


@dataclass(frozen=True, slots=True)
class Pacing:
    """Wall-clock times (``time.time()``) only."""

    quiet_until: float | None = None  # when Don't disturb ends
    shown: tuple[float, ...] = ()  # unsolicited bubbles shown, oldest first


def default_path() -> Path:
    from moyena.config import default_data_dir  # noqa: PLC0415 (config imports the policy)

    return default_data_dir() / FILENAME


def _time(value: object) -> float | None:
    """A plausible wall-clock time, or None (a huge integer included)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        t = float(value)
    except (OverflowError, ValueError):
        return None
    return t if math.isfinite(t) and t > 0 else None


class PacingStore:
    """``pacing.json``: load it once at start, save it whenever the policy
    says the pacing changed (``BehaviourPolicy.on_pacing_change``)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._read_only = False

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else default_path()

    @property
    def read_only(self) -> bool:
        """The file is from a newer version of Moyena: never written over."""
        return self._read_only

    def load(self) -> Pacing:
        self._read_only = False
        path = self.path
        try:
            if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                return Pacing()
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            log.warning("Pacing unreadable; starting without it (%s)", type(exc).__name__)
            return Pacing()
        if not isinstance(data, dict):
            return Pacing()
        version = data.get("schema_version")
        if type(version) is int and version > SCHEMA_VERSION:
            log.warning("Pacing is from a newer version; left untouched")
            self._read_only = True
            return Pacing()
        if version != SCHEMA_VERSION:
            return Pacing()
        quiet = _time(data.get("quiet_until"))
        raw = data.get("shown")
        shown: list[float] = []
        if isinstance(raw, list):
            shown = sorted(t for t in (_time(x) for x in raw[:64]) if t is not None)
        return Pacing(quiet_until=quiet, shown=tuple(shown[-MAX_SHOWN:]))

    def save(self, pacing: Pacing) -> bool:
        """Replace the file atomically (0600). False when it could not be
        written, or the file is from a newer version."""
        if self._read_only:
            return False
        shown = sorted(t for t in (_time(x) for x in pacing.shown) if t is not None)
        payload = json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "quiet_until": _time(pacing.quiet_until),
                "shown": shown[-MAX_SHOWN:],
            }
        )
        path = self.path
        tmp: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=TMP_SUFFIX, dir=path.parent)
            try:
                os.fchmod(fd, FILE_MODE)
                data = memoryview(payload.encode("utf-8"))
                while data:
                    data = data[os.write(fd, data) :]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
            tmp = None
            return True
        except OSError as exc:
            log.warning("Could not save the pacing (%s)", type(exc).__name__)
            return False
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)

    def clear(self) -> bool:
        """Delete the file (and any temporary file a killed write left)."""
        self._read_only = False
        ok = True
        path = self.path
        targets = [path]
        try:
            if path.parent.is_dir():
                targets += sorted(path.parent.glob(f"{TMP_PREFIX}*{TMP_SUFFIX}"))
        except OSError:
            ok = False
        for target in targets:
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not delete the pacing (%s)", type(exc).__name__)
                ok = False
        return ok
