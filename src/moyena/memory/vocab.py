"""What may be written: short identifiers from closed lists, nothing else.

The schema checks only the shape of a value (``is_ident``); the lists live
here, built from the code's own enums, so a new answer or topic needs no
change to the database. The gate refuses anything outside them.

Topics that exist only because of the camera are never stored: a timestamped
row for one would be a stored camera inference. An answer to such a bubble
is stored under the plain topic of its kind, and so is an answer to the
ordinary topic of that kind, so the two cannot be told apart afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from moyena.awareness.model import AppCategory, Moment
from moyena.dialogue.feedback import OUTCOME_OF, Outcome, Reply
from moyena.state.schema import DecisionKind, Topic

IDENT_MAX = 40
_IDENT = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")

VOCAB_VERSION = 1


def is_ident(value: str) -> bool:
    """A short lowercase identifier: letters, digits and underscores."""
    return _IDENT.match(value) is not None


# Topic -> the plain topic it is stored under. A camera-derived topic and
# the ordinary topic of its kind share one stored name, so that a stored row
# cannot tell which of the two it was: a name used only for the camera's
# topic would itself be a stored camera inference.
_PLAIN_TOPIC: dict[Topic, str] = {
    Topic.GREET_RETURN: "greet",  # only the camera can confirm a return
    Topic.GREET_RESUMED: "greet",  # unlocked or woke: no camera involved
    Topic.BREAK_FATIGUE: "break",  # camera fatigue evidence
    Topic.BREAK_SESSION: "break",  # active for the session limit: no camera
    Topic.CHAT_PRESENT: "chat",  # the camera saw the user present
    Topic.CHAT_PLAIN: "chat",  # nothing notable: no camera
}
PLAIN_TOPICS: frozenset[str] = frozenset(_PLAIN_TOPIC.values())


def storable_topic(topic: Topic) -> str:
    """The identifier a topic is stored under: its own value, or the plain
    topic of its kind when it is camera-derived."""
    return _PLAIN_TOPIC.get(topic, topic.value)


TOPICS: frozenset[str] = frozenset(storable_topic(t) for t in Topic)
REPLIES: frozenset[str] = frozenset(r.value for r in Reply)

# The answers that may be stored under a topic two topics share: only those
# that both of them offer, on a line or from the policy in the place of "Not
# now" (``silencers_for``). An answer only the camera's topic offers ("Ask me
# in a bit", which she offers in a conversation only while the camera sees
# the user) would say which of the two it was, however the topic is named.
# A closed list: a test holds it to the catalogue, so a line that gives one
# of the two an answer the other lacks fails there before it is stored here.
SHARED_TOPIC_REPLIES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "greet": frozenset(),  # a greeting offers no answers
        "break": frozenset(
            r.value for r in (Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP, Reply.DONT_DISTURB)
        ),
        "chat": frozenset(
            r.value
            for r in (
                Reply.JUST_SAYING_HI,
                Reply.TELL_JOKE,
                Reply.WHAT_DO_YOU_KNOW,
                Reply.GOING_WELL,
                Reply.SO_SO,
                Reply.BIT_TIRING,
                Reply.NOT_NOW,
                Reply.DONT_DISTURB,
            )
        ),
    }
)


def storable_answer(topic: str, reply: str) -> bool:
    """Whether ``reply`` may be stored under the stored topic ``topic``. Any
    answer may under a topic of its own; under a shared one only an answer
    that both of its topics offer."""
    shared = SHARED_TOPIC_REPLIES.get(topic)
    return shared is None or reply in shared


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

# The outcomes an answer can stand for. "Dismissed" and "ignored" are not
# answers: no row exists for them, so no mapping may ever produce them.
_ANSWER_OUTCOMES: frozenset[Outcome] = frozenset(
    {Outcome.ACCEPTED, Outcome.DECLINED, Outcome.SNOOZED}
)


def _answer_outcome(reply: Reply) -> str | None:
    outcome = OUTCOME_OF.get(reply)
    if outcome is None or outcome not in _ANSWER_OUTCOMES:
        return None
    return outcome.value


# Reply -> 'accepted' | 'declined' | 'snoozed', or None for an answer that is
# not an outcome ("Don't disturb", "Not in this app", "Just saying hi", "What
# do you know?"). Built from ``feedback.OUTCOME_OF``, so the policy and memory
# cannot disagree. A change there is a new ``OUTCOME_MAP_VERSION``.
OUTCOME_OF_REPLY: Mapping[str, str | None] = MappingProxyType(
    {r.value: _answer_outcome(r) for r in Reply}
)
_OUTCOME_MAPS: Mapping[int, Mapping[str, str | None]] = MappingProxyType(
    {OUTCOME_MAP_VERSION: OUTCOME_OF_REPLY}
)


def outcome_of(reply: str, version: int = OUTCOME_MAP_VERSION) -> str | None:
    """What a stored answer means for a suggestion, under map ``version``:
    'accepted', 'declined', 'snoozed', or None (no outcome, or an answer
    this version does not know). ``ValueError`` for a version that never
    existed: guessing a meaning would be worse than saying so."""
    try:
        outcomes = _OUTCOME_MAPS[version]
    except KeyError:
        raise ValueError("unknown outcome map version") from None
    return outcomes.get(reply)
