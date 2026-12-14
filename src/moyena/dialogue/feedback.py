"""The replies a user can click on a bubble, and where that feedback goes.

Only an explicit click on an option is feedback. A bubble that is ignored
until it times out, closed with a click on its text, withdrawn by quiet mode
or cut off by a drag is not an answer and is never recorded as one.

In Phase 5C.1 feedback is session-only: its effects (``BehaviourPolicy.feedback``)
last at most a bounded time and never change a setting. "Skip" on a break
offer means "not now", exactly like closing the offer with a click: both
hold break offers for the same ``dismiss_snooze`` (an hour), and neither is
a preference. ``FeedbackSink`` is
the seam for Phase 6A memory; the default ``NullFeedbackSink`` keeps nothing.
A record holds ids only (never words shown or typed), so a future sink cannot
store text it was never given.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from moyena.character.interactions import InteractionKind


class Reply(Enum):
    """Every option a bubble may offer. The labels live in the catalogue."""

    STILL_WORKING = "still_working"
    JUST_BROWSING = "just_browsing"
    DONT_DISTURB = "dont_disturb"
    TAKE_BREAK = "take_break"
    REMIND_LATER = "remind_later"
    SKIP = "skip"  # "not now": the same snooze as closing the break offer


# Which replies make sense for which kind of request. The policy refuses any
# other combination, so a wrong catalogue entry cannot trigger a wrong effect.
REPLIES_FOR: dict[InteractionKind, frozenset[Reply]] = {
    InteractionKind.GREET: frozenset(),
    InteractionKind.CHECK_IN: frozenset(
        {Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB}
    ),
    InteractionKind.SUGGEST_BREAK: frozenset(
        {Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP, Reply.DONT_DISTURB}
    ),
}


@dataclass(frozen=True, slots=True)
class FeedbackRecord:
    """One explicit answer. Ids and a monotonic time only; no text."""

    at: float  # time.monotonic() of the click
    request_id: int
    kind: InteractionKind
    topic: str  # the request's dialogue topic (``Topic`` value)
    reply: Reply


class FeedbackSink(Protocol):
    """Where explicit answers go. Phase 6A may keep them; 5C.1 does not."""

    def record(self, feedback: FeedbackRecord) -> None: ...


class NullFeedbackSink:
    """The 5C.1 default: accepts every record and keeps nothing."""

    def record(self, feedback: FeedbackRecord) -> None:
        return None
