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

Milestone 1 adds the replies of a context moment and of the conversation the
user starts with a click, and ``Outcome``: how an offer ended, in five
aggregate classes (accepted, snoozed, declined, dismissed, ignored).
"Declined" is an explicit no ("Not now", "Skip", "Keep going"); "dismissed"
is a bubble closed without an answer. Accepted and snoozed outcomes may
inform which moment Moyena prefers; declined, dismissed and ignored ones
only ever hold a topic back for a bounded time and are never a lasting
preference.

Each line offers answers to its own question (``catalogue``): "Still
working", "Just thinking" and "Taking a break" for a pause, "Going well" and
"So-so" for how something is going, and so on. Those answers are the user's
own statements, so they go to the ``FeedbackSink`` as ``Reply`` ids (never
words) for Milestone 2; the opt-in store keeps only aggregate outcome
counts. A bubble has three options at most: two real answers and one way out,
"Not now". One of the ``SILENCERS`` takes that same place only once its topic
was turned down before (``silencers_for``, ``BehaviourPolicy.offerable``).
Two explicit preferences take effect at once: "Not in this app"
(``QuietAppRequested``, which the app turns into a quiet-app setting) and
"Quiet time" (Don't disturb). "What do you know?" asks the app to open the
transparency panel (``TransparencyRequested``). "Not now" quietens nothing: it
turns the one question down (``WAYS_OUT`` is every way out). Each lasting
silence can be reached from her menu at any time, so none has to be on a
bubble.

Milestone 1.1 adds the answers to her companionship questions (the curiosity
moment's topics, ``schema.COMPANION_TOPICS``): what is going on in the app in
front ("Something new", "Fixing it up", "Just exploring"), small talk ("Yes!",
"Not yet"; "Sunny", "Cloudy", "Stormy" for a day described as weather;
"Tortoise", "Hare" for its pace), the two answers to a gentle nag ("Good
idea", "Just did") and "A kind word", which she answers with one, as "Tell me
a joke" is answered with a joke. Every one of them is the user's own answer
to a question, so each is an accepted offer; none of them changes a setting
or starts anything beyond its acknowledgement. Turning one down is "Not
now", on every line that asks.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, runtime_checkable

from moyena.awareness.model import AppIdentity
from moyena.character.interactions import InteractionKind
from moyena.core.events import Event
from moyena.state.schema import APP_TOPICS, Topic


class Reply(Enum):
    """Every option a bubble may offer. The labels live in the catalogue."""

    STILL_WORKING = "still_working"
    JUST_BROWSING = "just_browsing"
    DONT_DISTURB = "dont_disturb"
    TAKE_BREAK = "take_break"
    REMIND_LATER = "remind_later"
    SKIP = "skip"  # a break offer's "Not now": the same snooze as closing it
    # Milestone 1: context moments and the conversation after a click.
    SURE = "sure"  # yes to a break suggestion in a moment ("How about a stretch?")
    NOT_NOW = "not_now"  # no to a moment's question (no snooze beyond the topic's own)
    REMIND_IN_A_BIT = "remind_in_a_bit"  # ask again after ``remind_later``: requested
    JUST_SAYING_HI = "just_saying_hi"  # the conversation needs nothing
    QUIET_HERE = "quiet_here"  # "Not while I'm in this app": a quiet-app setting, at once
    WHAT_DO_YOU_KNOW = "what_do_you_know"  # open the transparency panel
    # Milestone 1: answers to a line's own question (``catalogue``).
    JUST_THINKING = "just_thinking"  # what is this pause?
    ON_A_BREAK = "on_a_break"  # what is this pause? ("Taking a break")
    GOING_WELL = "going_well"  # how is it going?
    SO_SO = "so_so"  # how is it going?
    BIT_TIRING = "bit_tiring"  # how is the day going? (the user's word, never Moyena's)
    TELL_JOKE = "tell_joke"  # a joke: the acknowledgement is one (``catalogue.JOKES``)
    EASING_IN = "easing_in"  # a gentle start, or straight in?
    DIVING_IN = "diving_in"  # a gentle start, or straight in?
    LOOKING_FOR = "looking_for"  # lots of switching: looking for something?
    TIDYING_UP = "tidying_up"  # lots of switching: tidying up?
    KEEP_GOING = "keep_going"  # no to a break suggestion: a decline
    # Milestone 1.1: answers to her companionship questions (``catalogue``).
    SOMETHING_NEW = "something_new"  # what is going on in this app? making something new
    FIXING_UP = "fixing_up"  # what is going on in this app? mending or polishing
    EXPLORING = "just_exploring"  # what is going on in this app? just looking around
    YES = "yes"  # has a nice thing happened yet? (asked so that yes is the nice answer)
    NOT_YET = "not_yet"  # has a nice thing happened yet?
    SUNNY = "sunny"  # if today were weather (the user's word, never Moyena's)
    CLOUDY = "cloudy"  # if today were weather
    STORMY = "stormy"  # if today were weather
    TORTOISE = "tortoise"  # tortoise or hare today? (the day's pace, as a game)
    HARE = "hare"  # tortoise or hare today?
    GOOD_IDEA = "good_idea"  # yes to a gentle nag (a sip of water, a blink, a shoulder roll)
    JUST_DID = "just_did"  # a gentle nag that was not needed
    KIND_WORD = "kind_word"  # a kind word: the acknowledgement is one
    # Milestone 3A: answers to a recollection (``dialogue.recollections``).
    SAME_AGAIN = "same_again"  # an earlier answer: the same today
    DIFFERENT = "different_today"  # an earlier answer: another one today
    SOUNDS_RIGHT = "sounds_right"  # her count of an earlier day is about right
    NOT_QUITE = "not_quite"  # her count of an earlier day is off
    NO_RECALL = "no_recall"  # "No look-backs": a stated "never" for this topic, kept in memory
    # Her one offer to remember (``catalogue.MEMORY_OFFER``), once ever.
    SHOW_ME_HOW = "show_me_how"  # opens the consent screen; turns nothing on by itself
    NEVER_MIND = "never_mind"  # "Never mind that"


# Which replies make sense for which kind of request. The policy refuses any
# other combination, so a wrong catalogue entry cannot trigger a wrong effect.
REPLIES_FOR: dict[InteractionKind, frozenset[Reply]] = {
    InteractionKind.GREET: frozenset(),
    InteractionKind.CHECK_IN: frozenset(
        {Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.NOT_NOW, Reply.DONT_DISTURB}
    ),
    InteractionKind.SUGGEST_BREAK: frozenset(
        {Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP, Reply.DONT_DISTURB}
    ),
    InteractionKind.CONTEXT: frozenset(
        {
            Reply.SURE,
            Reply.KEEP_GOING,
            Reply.REMIND_IN_A_BIT,
            Reply.NOT_NOW,
            Reply.QUIET_HERE,
            Reply.DONT_DISTURB,
            Reply.STILL_WORKING,
            Reply.JUST_THINKING,
            Reply.ON_A_BREAK,
            Reply.GOING_WELL,
            Reply.SO_SO,
            Reply.BIT_TIRING,
            Reply.EASING_IN,
            Reply.DIVING_IN,
            Reply.LOOKING_FOR,
            Reply.TIDYING_UP,
            # Milestone 1.1: the curiosity moment's topics are context
            # bubbles too. A joke may now be offered unasked.
            Reply.TELL_JOKE,
            Reply.KIND_WORD,
            Reply.SOMETHING_NEW,
            Reply.FIXING_UP,
            Reply.EXPLORING,
            Reply.YES,
            Reply.NOT_YET,
            Reply.SUNNY,
            Reply.CLOUDY,
            Reply.STORMY,
            Reply.TORTOISE,
            Reply.HARE,
            Reply.GOOD_IDEA,
            Reply.JUST_DID,
            # Milestone 3A: a recollection is a companion bubble too.
            Reply.SAME_AGAIN,
            Reply.DIFFERENT,
            Reply.SOUNDS_RIGHT,
            Reply.NOT_QUITE,
            Reply.NO_RECALL,
        }
    ),
    InteractionKind.CONVERSATION: frozenset(
        {
            Reply.JUST_SAYING_HI,
            Reply.TELL_JOKE,
            Reply.WHAT_DO_YOU_KNOW,
            Reply.GOING_WELL,
            Reply.SO_SO,
            Reply.BIT_TIRING,
            Reply.JUST_THINKING,
            Reply.ON_A_BREAK,
            Reply.REMIND_IN_A_BIT,
            Reply.NOT_NOW,
            Reply.DONT_DISTURB,
            Reply.QUIET_HERE,
            # Only on her one offer to remember.
            Reply.SHOW_ME_HOW,
            Reply.NOT_NOW,
            Reply.NEVER_MIND,
        }
    ),
}

# The lasting ways to quieten Moyena: "Quiet time" and "Not in this app" hold
# everything, for a time or in an app; "No look-backs" ends one topic, until
# the user takes it back. No line lists one. The policy offers one in the place
# of "Not now", never beside it, and only once the user turned that topic down
# (``BehaviourPolicy.offerable``): a lasting setting is never the first no.
SILENCERS: frozenset[Reply] = frozenset({Reply.DONT_DISTURB, Reply.QUIET_HERE, Reply.NO_RECALL})
# Every reply that is not an answer to the line's question: the silencers,
# "Not now", and a break offer's own "Not now" (which holds break offers for a
# while, as closing one does).
WAYS_OUT: frozenset[Reply] = SILENCERS | {Reply.NOT_NOW, Reply.SKIP}


def silencers_for(topic: Topic | None) -> tuple[Reply, ...]:
    """The lasting silencers that fit ``topic``, in order of preference: what
    the bubble is about first, then quiet for a while."""
    if topic is Topic.COMPANION_RECALL:
        return (Reply.NO_RECALL, Reply.DONT_DISTURB)
    if topic in APP_TOPICS:
        return (Reply.QUIET_HERE, Reply.DONT_DISTURB)
    return (Reply.DONT_DISTURB,)


class Outcome(Enum):
    """How an offer ended, in aggregate classes (the feedback store's rows)."""

    ACCEPTED = "accepted"
    SNOOZED = "snoozed"
    DECLINED = "declined"  # an explicit no: "Not now", "Skip", "Keep going"
    DISMISSED = "dismissed"  # closed without an answer (a click on its words)
    IGNORED = "ignored"  # timed out unanswered


# The outcome a reply stands for. Replies that state an explicit preference
# (Don't disturb, Not in this app, No look-backs) or ask for nothing are not outcomes. An
# answer to a line's question is an accepted offer: the user took it up.
OUTCOME_OF: dict[Reply, Outcome] = {
    Reply.STILL_WORKING: Outcome.ACCEPTED,
    Reply.JUST_BROWSING: Outcome.ACCEPTED,
    Reply.TAKE_BREAK: Outcome.ACCEPTED,
    Reply.SURE: Outcome.ACCEPTED,
    Reply.JUST_THINKING: Outcome.ACCEPTED,
    Reply.ON_A_BREAK: Outcome.ACCEPTED,
    Reply.GOING_WELL: Outcome.ACCEPTED,
    Reply.SO_SO: Outcome.ACCEPTED,
    Reply.BIT_TIRING: Outcome.ACCEPTED,
    Reply.TELL_JOKE: Outcome.ACCEPTED,
    Reply.EASING_IN: Outcome.ACCEPTED,
    Reply.DIVING_IN: Outcome.ACCEPTED,
    Reply.LOOKING_FOR: Outcome.ACCEPTED,
    Reply.TIDYING_UP: Outcome.ACCEPTED,
    # Milestone 1.1: every companionship answer took her question up, whatever
    # it says ("Stormy" and "Not yet" are answers, not a no).
    Reply.KIND_WORD: Outcome.ACCEPTED,
    Reply.SOMETHING_NEW: Outcome.ACCEPTED,
    Reply.FIXING_UP: Outcome.ACCEPTED,
    Reply.EXPLORING: Outcome.ACCEPTED,
    Reply.YES: Outcome.ACCEPTED,
    Reply.NOT_YET: Outcome.ACCEPTED,
    Reply.SUNNY: Outcome.ACCEPTED,
    Reply.CLOUDY: Outcome.ACCEPTED,
    Reply.STORMY: Outcome.ACCEPTED,
    Reply.TORTOISE: Outcome.ACCEPTED,
    Reply.HARE: Outcome.ACCEPTED,
    Reply.GOOD_IDEA: Outcome.ACCEPTED,
    Reply.JUST_DID: Outcome.ACCEPTED,
    Reply.SAME_AGAIN: Outcome.ACCEPTED,
    Reply.DIFFERENT: Outcome.ACCEPTED,
    Reply.SOUNDS_RIGHT: Outcome.ACCEPTED,
    Reply.NOT_QUITE: Outcome.ACCEPTED,  # it corrects her count, and is no "no"
    Reply.REMIND_LATER: Outcome.SNOOZED,
    Reply.REMIND_IN_A_BIT: Outcome.SNOOZED,
    Reply.SKIP: Outcome.DECLINED,
    Reply.NOT_NOW: Outcome.DECLINED,
    Reply.KEEP_GOING: Outcome.DECLINED,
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


@runtime_checkable
class OutcomeSink(Protocol):
    """M1: a sink that also takes outcomes that are not a click on an option
    (a bubble closed with a click on its words, or ignored until it timed
    out). Only the aggregate class and the topic, nothing else."""

    def record_outcome(self, topic: Topic, outcome: Outcome) -> None: ...


class NullFeedbackSink:
    """The 5C.1 default: accepts every record and keeps nothing."""

    def record(self, feedback: FeedbackRecord) -> None:
        return None


# -- Milestone 1: what a reply asks the app to do --------------------------------


@dataclass(frozen=True, slots=True)
class QuietAppRequested(Event):
    """The user answered "Not while I'm in this app". The policy already keeps
    Moyena quiet in it for this session; the app adds ``app.bundle_id`` to
    the quiet-app setting. ``repr`` never shows the app (``AppIdentity``)."""

    app: AppIdentity


@dataclass(frozen=True, slots=True)
class TransparencyRequested(Event):
    """The user asked "What do you know?": open the transparency panel."""


@dataclass(frozen=True, slots=True)
class RecallStopRequested(Event):
    """Milestone 3A: the user answered "No look-backs". The app states it as
    a "never" for ``Topic.COMPANION_RECALL``, which memory keeps."""


@dataclass(frozen=True, slots=True)
class MemoryConsentRequested(Event):
    """The user answered "Show me how" to her offer to remember: open the
    consent screen, where they decide."""
