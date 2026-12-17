"""What may be written: short identifiers from closed lists, nothing else.

The schema checks only the shape of a value (``is_ident``); the lists live
here, built from the code's own enums, so a new answer or topic needs no
change to the database. The gate refuses anything outside them.

Topics that exist only because of the camera are never stored: a timestamped
row for one would be a stored camera inference. An answer to such a bubble
is stored under the plain topic of its kind.
"""

from __future__ import annotations

import re

from moyena.awareness.model import AppCategory, Moment
from moyena.dialogue.feedback import Reply
from moyena.state.schema import DecisionKind, Topic

IDENT_MAX = 40
_IDENT = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")

VOCAB_VERSION = 1


def is_ident(value: str) -> bool:
    """A short lowercase identifier: letters, digits and underscores."""
    return _IDENT.match(value) is not None


# Camera-derived topic -> the plain topic it is stored under.
_PLAIN_TOPIC: dict[Topic, str] = {
    Topic.GREET_RETURN: "greet",  # only the camera can confirm a return
    Topic.BREAK_FATIGUE: "break",  # camera fatigue evidence
    Topic.CHAT_PRESENT: "chat",  # the camera saw the user present
}
PLAIN_TOPICS: frozenset[str] = frozenset(_PLAIN_TOPIC.values())


def storable_topic(topic: Topic) -> str:
    """The identifier a topic is stored under: its own value, or the plain
    topic of its kind when it is camera-derived."""
    return _PLAIN_TOPIC.get(topic, topic.value)


TOPICS: frozenset[str] = frozenset(storable_topic(t) for t in Topic)
REPLIES: frozenset[str] = frozenset(r.value for r in Reply)
KINDS: frozenset[str] = frozenset(k.value for k in DecisionKind)
MOMENTS: frozenset[str] = frozenset(m.value for m in Moment)
APP_CATEGORIES: frozenset[str] = frozenset(c.value for c in AppCategory)
MODES: frozenset[str] = frozenset({"quiet", "balanced", "companion"})
STARTED_BY: frozenset[str] = frozenset({"moyena", "user", "follow_up"})
SOURCES: frozenset[str] = frozenset({"reply", "menu", "settings", "memory_window"})
SUBJECT_KINDS: frozenset[str] = frozenset({"global", "topic", "app"})
START_KINDS: frozenset[str] = frozenset({"app_start", "return", "unlock", "wake", "resume"})
END_REASONS: frozenset[str] = frozenset({"open", "idle", "lock", "sleep", "other"})

# Stated preferences that have no key in config.toml. Version 1 has one:
# how often she may bring a topic up.
PREFERENCE_VALUES: dict[str, frozenset[str]] = {
    "frequency": frozenset({"more", "normal", "less", "never"}),
}

# What an answer means for a suggestion, derived when read and never stored,
# so that a change of mind here needs no change to old rows.
OUTCOME_MAP_VERSION = 1
