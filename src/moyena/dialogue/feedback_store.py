"""A small, opt-in local store of aggregate interaction feedback. No Qt.

Off unless the user turns it on (``AwarenessSettings.feedback_store``). Off
means off: nothing is read from or written to disk.

What it keeps is counts and nothing else: for each dialogue ``Topic`` and
``Outcome`` (accepted, snoozed, declined, dismissed, ignored), how many times. No app
name or bundle id, no per-event rows, no timestamps, no words. The rows are
shaped like the future SQLite table, so a migration is a copy::

    feedback_counts(schema_version INTEGER, topic TEXT, outcome TEXT, count INTEGER)

The file is JSON in the app's data directory (``config.default_data_dir()``),
replaced atomically on every change, so a crash leaves the old file or the
new one, never half of either. It is readable by hand (``summary()`` shows
the same) and ``clear()`` deletes it, with any temporary file a killed write
left behind: the counts stay deleted. ``clear()`` says whether that worked,
so the interface can tell the user when it did not, and tells every clear
listener (``add_clear_listener``; the behaviour policy registers
``forget_preferences``), so preferences seeded from the counts go too.

A missing, unreadable, corrupt (deeply nested included) or wrongly typed
file reads as no counts; rows that do not fit the schema are skipped. A file
written by a newer version is left untouched: it reads as no counts and
nothing is written over it (``read_only``) until the user clears it. Nothing
in the file can name an app, because a topic must be a ``Topic`` value and
an outcome an ``Outcome`` value.

Only accepted and snoozed counts may seed preferences when the app starts
(``positive_counts``). Declined, dismissed and ignored counts are shown,
never used as a lasting preference.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from moyena.character.interactions import InteractionKind
from moyena.dialogue.feedback import OUTCOME_OF, FeedbackRecord, Outcome
from moyena.state.schema import CHAT_TOPICS, Topic

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
FILENAME = "feedback.json"
TMP_PREFIX, TMP_SUFFIX = ".feedback-", ".tmp"  # an atomic write's temporary file
MAX_COUNT = 1_000_000_000  # a count past this is not ours: the row is skipped
MAX_FILE_BYTES = 256 * 1024  # far more than every topic and outcome need


@dataclass(frozen=True, slots=True)
class FeedbackRow:
    """One row: how many times offers on ``topic`` ended ``outcome``."""

    topic: Topic
    outcome: Outcome
    count: int


def default_path() -> Path:
    from moyena.config import default_data_dir  # noqa: PLC0415 (config imports the policy)

    return default_data_dir() / FILENAME


def _storable(topic: Topic) -> bool:
    # A conversation is the user's own; greetings ask nothing.
    return topic not in CHAT_TOPICS and topic not in (Topic.GREET_RETURN, Topic.GREET_RESUMED)


class FeedbackStore:
    """Aggregate reply counts on disk, opt-in. A ``FeedbackSink`` and an
    ``OutcomeSink`` for the behaviour policy."""

    def __init__(self, path: Path | None = None, *, enabled: bool = False) -> None:
        self._path = path
        self._enabled = False
        self._read_only = False  # the file is from a newer version: never written over
        self._counts: dict[tuple[Topic, Outcome], int] = {}
        self._clear_listeners: list[Callable[[], None]] = []
        self.set_enabled(enabled)

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else default_path()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def read_only(self) -> bool:
        """The file on disk was written by a newer version of Moyena: it is
        kept as it is and nothing is counted until the user clears it."""
        return self._read_only

    def add_clear_listener(self, listener: Callable[[], None]) -> None:
        """``listener`` is called after every ``clear()``, whether or not the
        file could be deleted (the user asked to forget either way)."""
        self._clear_listeners.append(listener)

    def set_enabled(self, enabled: bool) -> None:
        """On: load what is on disk and keep counting. Off: stop, and forget
        the counts in memory (the file stays until ``clear``)."""
        if enabled and not self._enabled:
            self._counts = self._load()
        elif not enabled:
            self._counts = {}
            self._read_only = False
        self._enabled = enabled

    # -- sinks ---------------------------------------------------------------

    def record(self, feedback: FeedbackRecord) -> None:
        """An explicit click on an option (``FeedbackSink``)."""
        if feedback.kind is InteractionKind.CONVERSATION:
            return
        outcome = OUTCOME_OF.get(feedback.reply)
        try:
            topic = Topic(feedback.topic)
        except ValueError:
            return
        if outcome is not None:
            self.record_outcome(topic, outcome)

    def record_outcome(self, topic: Topic, outcome: Outcome) -> None:
        """An offer ended ``outcome`` (``OutcomeSink``)."""
        if not self._enabled or not isinstance(topic, Topic) or not isinstance(outcome, Outcome):
            return
        if self._read_only:
            return
        if not _storable(topic):
            return
        key = (topic, outcome)
        self._counts[key] = min(self._counts.get(key, 0) + 1, MAX_COUNT)
        self._save()

    # -- inspecting and deleting ------------------------------------------------

    def summary(self) -> tuple[FeedbackRow, ...]:
        """Every count kept, in a stable order (topic, then outcome)."""
        order = {o: i for i, o in enumerate(Outcome)}
        rows = [FeedbackRow(t, o, n) for (t, o), n in self._counts.items() if n > 0]
        rows.sort(key=lambda r: (r.topic.value, order[r.outcome]))
        return tuple(rows)

    def positive_counts(self) -> dict[Topic, int]:
        """Accepted plus snoozed, per topic: the only counts that may seed a
        preference (``BehaviourPolicy.seed_preferences``)."""
        out: dict[Topic, int] = {}
        for (topic, outcome), n in self._counts.items():
            if outcome in (Outcome.ACCEPTED, Outcome.SNOOZED):
                out[topic] = out.get(topic, 0) + n
        return out

    def clear(self) -> bool:
        """Delete the file, any temporary file a killed write left beside it,
        and every count. Nothing comes back: later counts start from zero.
        Returns False when something could not be deleted (the interface
        then says so); the counts in memory and every seeded preference
        (``add_clear_listener``) are gone either way."""
        self._counts = {}
        self._read_only = False
        ok = True
        path = self.path
        leftovers: list[Path] = []
        try:
            if path.parent.is_dir():
                leftovers = sorted(path.parent.glob(f"{TMP_PREFIX}*{TMP_SUFFIX}"))
        except OSError as exc:
            log.warning("Could not look for leftover feedback files (%s)", type(exc).__name__)
            ok = False
        for target in (path, *leftovers):
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not delete the feedback counts (%s)", type(exc).__name__)
                ok = False
        for listener in list(self._clear_listeners):
            listener()
        return ok

    # -- file ------------------------------------------------------------------

    def _load(self) -> dict[tuple[Topic, Outcome], int]:
        path = self.path
        self._read_only = False
        try:
            if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            # RecursionError: deeply nested JSON. Corrupt like any other.
            log.warning("Feedback counts unreadable; starting from none (%s)", type(exc).__name__)
            return {}
        if _newer(data):
            log.warning("Feedback counts are from a newer version; left untouched")
            self._read_only = True
            return {}
        return _parse(data)

    def _save(self) -> None:
        path = self.path
        rows = [
            {
                "schema_version": SCHEMA_VERSION,
                "topic": r.topic.value,
                "outcome": r.outcome.value,
                "count": r.count,
            }
            for r in self.summary()
        ]
        payload = json.dumps({"schema_version": SCHEMA_VERSION, "rows": rows}, indent=1)
        tmp: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=TMP_SUFFIX, dir=path.parent)
            try:
                data = memoryview(payload.encode("utf-8"))
                while data:
                    data = data[os.write(fd, data) :]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
            tmp = None
        except OSError as exc:
            log.warning("Could not save the feedback counts (%s)", type(exc).__name__)
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)


def _newer(data: object) -> bool:
    """A file another (newer) version of Moyena wrote: kept as it is."""
    if not isinstance(data, dict):
        return False
    version = data.get("schema_version")
    return type(version) is int and version > SCHEMA_VERSION


def _parse(data: object) -> dict[tuple[Topic, Outcome], int]:
    """The counts in a loaded file; anything that does not fit is skipped."""
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        return {}
    rows = data.get("rows")
    if not isinstance(rows, list):
        return {}
    out: dict[tuple[Topic, Outcome], int] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("schema_version") != SCHEMA_VERSION:
            continue
        topic, outcome, count = row.get("topic"), row.get("outcome"), row.get("count")
        if not isinstance(topic, str) or not isinstance(outcome, str):
            continue
        if type(count) is not int or not 0 < count <= MAX_COUNT:
            continue
        try:
            key = (Topic(topic), Outcome(outcome))
        except ValueError:
            continue
        if _storable(key[0]):
            out[key] = min(out.get(key, 0) + count, MAX_COUNT)
    return out
