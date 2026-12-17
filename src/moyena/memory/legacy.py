"""Bringing the older reply counts along: reading ``feedback.json`` once.

Before memory, the opt-in reply counts lived in a small JSON file
(``moyena.dialogue.feedback_store``). When the user turns memory on and
agrees, its accepted, declined and snoozed counts are imported into the
``legacy_reply_count`` table, and only then is the file removed.

This module is the two ends of that, as pure functions with no store
access. ``legacy_rows`` reads the file and says what would be imported; it
never changes the file and never raises. ``finish_import`` removes the
file; whoever wires the import calls it only after the store has confirmed
the commit (and again at the next launch if a crash came between the two).

What is left out, on purpose:

* Dismissed and ignored counts. They are not evidence of anything the user
  wants, and memory holds no figure about bubbles that were not answered.
* Rows that do not fit: an unknown topic or outcome, a count that is not a
  sensible number. They are skipped and counted.
* A file from a newer version of Moyena. It is left exactly as it is.

A topic that exists only because of the camera is stored under the plain
topic of its kind (``vocab.storable_topic``); counts that land on the same
topic and outcome are added up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from moyena.dialogue.feedback import Outcome
from moyena.memory.vocab import storable_topic
from moyena.state.schema import CHAT_TOPICS, Topic

# The file as ``feedback_store`` writes it. Kept in step by a test: this
# package imports nothing from the code that owns the file.
SCHEMA_VERSION = 1
TMP_PREFIX, TMP_SUFFIX = ".feedback-", ".tmp"  # what a killed write leaves beside it
MAX_COUNT = 1_000_000_000
MAX_FILE_BYTES = 256 * 1024

IMPORTED_OUTCOMES: frozenset[str] = frozenset(
    {Outcome.ACCEPTED.value, Outcome.DECLINED.value, Outcome.SNOOZED.value}
)
_NOT_EVIDENCE: frozenset[str] = frozenset({Outcome.DISMISSED.value, Outcome.IGNORED.value})
# Topics the old store never counted (a conversation is the user's own;
# greetings ask nothing). A row for one was not written by Moyena.
_NEVER_COUNTED: frozenset[Topic] = CHAT_TOPICS | {Topic.GREET_RETURN, Topic.GREET_RESUMED}

# Why a plan is what it is. Fixed words, for the interface and for tests.
OK = "ok"
MISSING = "missing"  # there is no file: nothing to bring along
NEWER = "newer"  # written by a newer version: left untouched
DAMAGED = "damaged"  # unreadable or not the file's shape: left as it is


@dataclass(frozen=True, slots=True)
class LegacyRow:
    """One row for ``legacy_reply_count``: how many times offers on
    ``topic`` ended ``outcome``. No date: the file never had one."""

    topic: str  # a storable topic, never a camera-derived one
    outcome: str  # 'accepted' | 'declined' | 'snoozed'
    count: int


@dataclass(frozen=True, slots=True)
class LegacyPlan:
    """What an import of the file would do. ``importable`` False: import
    nothing and leave the file alone (``status`` says why). True: import
    ``rows`` (there may be none), then ``finish_import``.

    ``skipped``: rows that did not fit. ``left_out``: rows of closed or
    unanswered bubbles, which are never imported; a number of rows, not of
    bubbles."""

    importable: bool
    status: str = OK
    rows: tuple[LegacyRow, ...] = ()
    skipped: int = 0
    left_out: int = 0


def legacy_rows(path: Path) -> LegacyPlan:
    """Read ``feedback.json`` at ``path`` and plan its import. The file is
    only read. Anything wrong with it gives a plan that imports nothing."""
    rows = _file_rows(path)
    if isinstance(rows, str):
        return LegacyPlan(False, rows)
    counts: dict[tuple[str, str], int] = {}
    skipped = left_out = 0
    for row in rows:
        kept = _row(row)
        if kept is None:
            skipped += 1
        elif kept.outcome in _NOT_EVIDENCE:
            left_out += 1
        else:
            key = (kept.topic, kept.outcome)
            counts[key] = min(counts.get(key, 0) + kept.count, MAX_COUNT)
    ordered = tuple(LegacyRow(t, o, n) for (t, o), n in sorted(counts.items()))
    return LegacyPlan(True, OK, ordered, skipped, left_out)


def _file_rows(path: Path) -> list[object] | str:
    """The file's rows as found, or why there are none to plan with
    (``MISSING``, ``NEWER`` or ``DAMAGED``)."""
    try:
        if not path.is_file():
            return MISSING
        if path.stat().st_size > MAX_FILE_BYTES:
            return DAMAGED
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # RecursionError: deeply nested JSON. Damaged like any other.
        return DAMAGED
    if not isinstance(data, dict):
        return DAMAGED
    # Told apart exactly as the store that owns the file tells them apart.
    version = data.get("schema_version")
    if type(version) is int and version > SCHEMA_VERSION:
        return NEWER
    rows = data.get("rows")
    return rows if version == SCHEMA_VERSION and isinstance(rows, list) else DAMAGED


def _row(row: object) -> LegacyRow | None:
    """One row of the file under its storable topic, or None when it does
    not fit the file's schema."""
    if not isinstance(row, dict) or row.get("schema_version") != SCHEMA_VERSION:
        return None
    topic, outcome, count = row.get("topic"), row.get("outcome"), row.get("count")
    if (
        not isinstance(topic, str)
        or not isinstance(outcome, str)
        or outcome not in IMPORTED_OUTCOMES | _NOT_EVIDENCE
        or type(count) is not int
        or not 0 < count <= MAX_COUNT
    ):
        return None
    try:
        known = Topic(topic)
    except ValueError:
        return None
    if known in _NEVER_COUNTED:
        return None
    return LegacyRow(storable_topic(known), outcome, count)


def finish_import(path: Path) -> bool:
    """Remove ``feedback.json`` and any temporary file a killed write left
    beside it. Call only after the store confirmed that the import is on
    disk. True when nothing of it is left; never raises, and safe to call
    again (the next launch does, if a crash came before this)."""
    gone = True
    leftovers: list[Path] = []
    try:
        if path.parent.is_dir():
            leftovers = sorted(path.parent.glob(f"{TMP_PREFIX}*{TMP_SUFFIX}"))
    except OSError:
        gone = False
    for target in (path, *leftovers):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            gone = False
    return gone
