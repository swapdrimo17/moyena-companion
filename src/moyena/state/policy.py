"""Deterministic behaviour policy: what, if anything, the companion should do.

The companion's default is to stay out of the way. A proactive behaviour
happens only when its evidence is confirmed, its cooldown has passed, it has
not already happened for the same episode, the user has not dismissed it, and
quiet mode is off. Every decision carries its reason and the list of
behaviours that were held back, so the diagnostics panel can show why the
character did or did not act.

Behaviours:
* GREET after a confirmed return, for one of two reasons kept apart
  (``BehaviourDecision.trigger``):
  - VISUAL_RETURN: the camera saw the user leave (presence ABSENT) for at
    least ``min_absence`` and then the user is PRESENT again;
  - SESSION_RESUMED: the computer was locked or asleep for at least
    ``min_session_gap`` and the user is PRESENT again (input or face).
  Inactivity alone never counts: reading without typing makes presence
  UNKNOWN, which is not an absence, so it cannot lead to a greeting. One
  greeting per episode; cooldown between greetings. A greeting is the lowest
  of the bubbles: it is skipped when a break offer or a check-in is due.
* STAY_QUIET while the user is idle or away: no reactions at all, but for a
  pause, company while watching, and what the user asked for (below).
* SUGGEST_BREAK (optional, dismissible) when either fatigue evidence has been
  ELEVATED for ``fatigue_min_duration``, or the user has been continuously
  active for ``session_limit`` without a break. Once per episode; dismissal
  snoozes all break suggestions.

Delivery (Phase 4). A GREET or SUGGEST_BREAK decision is a *request*
(``decision.request_id``), tracked in ``self.interactions``. The character
side reports what happened through ``acknowledge()``. Only DISPLAYED counts as
delivered: it starts the cooldown. Until then:
  * the episode is spoken for (it is never requested twice), but no cooldown
    runs;
  * a REJECTED request (character busy) is issued again on a later tick, at
    most ``delivery_attempts`` times in all and ``retry_interval`` apart, and
    only while its context still holds (greet: the user is still PRESENT and
    the computer unlocked; break: same episode, user PRESENT and ACTIVE, not
    dismissed), the app is neither paused nor hidden, and quiet mode is off;
  * it EXPIRES ``greet_request_ttl`` / ``break_request_ttl`` after it was
    first made, or when the retry budget is used up; quiet mode or a change
    of context CANCELS it.
An interruption after display is still a delivery and is never retried.
Dismissal applies the dismiss snooze. Acknowledgements that do not fit the
request's current status (duplicates, late, unknown ids) are ignored.

Privacy: a decision's ``reason`` (and a request's) is categorical, such as
"fatigue evidence elevated", and may be logged. The evidence behind it, with
its measurements, goes only into ``decision.detail`` for the on-screen
diagnostics, and is never stored in the interaction ledger.

Phase 5C.1, proactive dialogue. The policy still decides whether and when;
the dialogue catalogue only supplies the words for a request's ``topic``.
* CHECK_IN (topic CHECK_IN_ACTIVE) once the computer has been in continuous
  use for ``check_in_after`` (25 min), once per session episode, only before
  the break offer is due. Computer activity is not proof of work, and the
  words say "active", never "working".
* CHECK_IN (topic CHECK_IN_RESUMED) when input comes back after
  ``extended_inactivity`` without any. Not a greeting: nobody is said to have
  left (reading without typing looks the same). A lock, sleep or camera
  return in that stretch is greeted instead, never both.
* The 60-minute break offer is the session break above (``session_limit``).
* ``frequency``: "off" stops check-ins (greetings and break offers keep their
  own switches: quiet mode and break reminders); "fewer" doubles every
  cooldown; "normal" keeps them.
* Spacing between bubbles of different kinds (greeting, check-in, break
  offer): see ``_held_for_others``. Every bubble waits ``bubble_gap`` after a
  shown bubble of another kind has closed, however it closed (the policy's
  own withdrawals included). Break offers come first: check-ins and greetings
  never start when a break offer is due within that gap, and a break offer
  held by the gap keeps its episode and follows as soon as the gap is over.
  Bubbles of the same kind keep their own cooldowns.
* Every request is revalidated just before it is shown (``revalidate``):
  quiet mode, pause, hide, don't-disturb, a locked screen, the user no longer
  present or active, or the episode over, and it is CANCELLED instead.
* Only an explicit click on an option is feedback (``feedback``), with
  session-only, bounded effects: don't disturb holds everything proactive for
  ``do_not_disturb``; remind me later offers the break again after
  ``remind_later`` (at most ``max_reminders`` per episode); "skip" is the
  same "not now" as closing the break offer: break offers wait
  ``dismiss_snooze``. The rest are acknowledged and passed to the
  ``FeedbackSink``. No reply changes a setting or outlives the session. A
  bubble ignored until it times out ends COMPLETED: no snooze, no
  preference, nothing recorded.

Camera (release fixes).
* ``set_camera_away``: reliable camera observations confirm that the user has
  left, and since when (the engine decides what counts as reliable). Nothing
  proactive starts while it holds, and pending requests are cancelled. An
  offer already on screen is withdrawn (``withdrawals``) only once the absence
  has lasted ``camera_withdraw_after``: CANCELLED, never an answer, never a
  dismissal. Without a camera opinion the rules above apply unchanged.
* A camera hold is not the user's answer, so whatever a request it cancels or
  withdraws had used up is given back (``_release``): its episode is no longer
  spoken for, the cooldown its display started is undone, a reminder it used
  is due again, and a greeting's return is still to be greeted. Once the user
  is back the same offer is eligible again under every other rule, one bubble
  at a time: a break offer first, then a check-in, then a greeting.
* ``forget_camera_data``: the camera ended. Everything the policy kept from it
  goes (the last human state, the camera-seen absence, the fatigue episode),
  and a fatigue break offer, pending or on screen, is withdrawn: its basis is
  gone. Computer-activity timers (session, check-ins, cooldowns) stay.

Milestone 1, desktop awareness and contextual engagement.

* One gate for every unsolicited bubble (greetings, check-ins, break offers,
  context moments): the selected ``InteractionMode``'s minimum gap and its
  cap in any rolling hour (``MODE_LIMITS``). It counts a bubble when it is
  DISPLAYED and is checked when a request is issued, retried and
  revalidated; a withdrawal never gives a count back. A mode change applies
  at once, both ways, because the gate is computed from the shown times.
  With ``startup_hold`` the time the policy first decides counts as a shown
  bubble for the gap (not the cap): nothing unsolicited starts before the
  mode's minimum gap after a start or restart. Requested bubbles (a break
  reminder, a follow-up the user asked for) are neither held nor counted by
  the gate, but never pass silence: quiet mode, Don't disturb, pause, a
  quiet, meeting or private app in front ("On time", below). The spacing
  between kinds above (``bubble_gap``) applies to every bubble of hers; after a
  conversation closes a shorter one runs (Milestone 1.1, below).
* Context. Before each ``decide`` the app calls ``set_context(now, moments,
  front_app)`` with the working memory's ``MomentCandidate`` list and the
  front app (an ``AppIdentity``, ``PRIVATE_APP`` or None). A context moment
  becomes a CONTEXT request only at a break point (``at_breakpoint``, or a
  softer one after a wait: Milestone 1.1, below), with no meeting, quiet or
  private app in front, after every other proactive rule. Only
  ``PAUSE_AFTER_STRETCH`` is ever said while the computer is idle.
  The working memory is told a moment was used (``mark_offered``) when its
  bubble is DISPLAYED. Lines may name the app only through ``{app}``, from
  ``speech_context``; nothing here logs or stores a name.
* The conversation. A click calls ``start_conversation``: never limited by
  the gate (and never counted), and answered in quiet mode and Don't disturb
  too (which stay on); refused only while paused or hidden, or while a
  conversation is already open (double clicks). A proactive bubble on screen
  ends INTERRUPTED (never a "not now"), and a pending one is cancelled and
  given back, so it never appears on top of the conversation. ``offerable``
  says which of a line's replies to show: three at most on any bubble, two
  answers and one way out, and only promises the policy can keep. The way
  out is "Not now"; a lasting silencer takes its place only after the topic
  was turned down earlier in the session.
* Learning, session-only unless the opt-in feedback store seeds it.
  Accepted or snoozed outcomes raise a moment topic's preference weight,
  which only orders simultaneous candidates and never shortens a wait. Two
  dismissals or ignores in a row hold a topic for ``topic_hold`` and then
  it recovers in full. Nothing here goes below the mode's gap or above its
  cap.
* Privacy. ``forget_app_context`` (awareness cleared, disabled, or quiet
  mode) drops every app identity the policy holds, cancels pending context
  requests and returns the ids of bubbles on screen that may show an app
  name, for the app to take down. Reasons stay categorical.

Milestone 1.1, proactive engagement and curiosity. Everything above still
holds: the mode's gap and cap and every silence rule apply unchanged on top.

* The curiosity moment (``Moment.CURIOSITY``) is a context moment with a
  pacing of its own (``curiosity_wait``). It is considered only once
  ``CURIOSITY_AFTER[mode]`` has passed since the last bubble Moyena started
  herself (any kind; one the user asked for too), since the start
  (``startup_hold``) and since a meeting, quiet or private app was last in
  front (leaving one is not an invitation: the call may well go on); Quiet
  has none. Recent replies move that time and nothing else: x0.8 after the
  latest companion bubble got an engaged reply (accepted or snoozed); x1.5
  for each companion bubble in a row that was ignored, closed or declined,
  at most x3; a click on Moyena or an engaged reply to any bubble ends that
  row. Never below the mode's minimum gap, and an engaged reply never makes
  it faster than the mode's own time unless the hourly cap can keep up with
  that (an hour divided by the cap), so she is not out of bubbles halfway
  through the hour; "fewer" doubles it like every cooldown. Any other
  moment comes first.
  The last place in the hour is left for a break offer that will come due
  before the cap has room again, and the one before it is used halfway to
  that offer (``_keeps_place_for_break``).
* What it becomes: one of ``COMPANION_TOPICS``, chosen without chance
  (``_companion_topic``). The least recently shown comes first, never the
  same one twice in a row, and a held one is skipped. ``CURIOSITY_APP``
  needs a named app in front that is neither private nor quiet.
  ``COMPANION_RECALL`` (Milestone 3A) needs memory to have something to
  bring up (``set_recall_source``), asked again just before it shows; what
  that is, how often and how far apart is decided there.
  ``COMPANION_NUDGE`` is break-themed: only ``NUDGE_AFTER_SESSION`` into a
  session and while a break may be mentioned (never with break reminders
  off, after a "not now" to breaks, soon after a break offer, or within
  ``NUDGE_BEFORE_BREAK`` of one that is coming). It is not
  a break offer, though: showing it, leaving it unanswered, closing it or
  "Not now" to it changes nothing for the break offers, which come exactly
  when they would without it. It keeps a spacing of its own (``_nudge_until``:
  ``break_spacing`` after one was shown, twice that after one went
  unanswered, ``dismiss_snooze`` after a "not now" to one).
  ``COMPANION_CHEER`` asks nothing, so timing out is reading, never an
  ignore.
* Holding companion topics. They take no part in the two-hour hold after two
  ignores: with five topics in turn that would stop the curiosity moment
  altogether, so ignores and closed bubbles stretch its pacing instead. Only
  an explicit no ("Not now") twice in a row to one topic holds that topic
  for ``topic_hold``, and it counts as an ignore for the pacing as well.
* Break points in tiers (``BREAKPOINT_TIERS``), for every moment that is not
  a pause. A strict break point (``at_breakpoint``) is used at once. Without
  one, a moment that could be said in every other respect (no silence rule,
  the gate open, nothing else pending) waits: after ``soft_after`` it may be
  said at ``soft_idle`` seconds without input, after ``gentle_after`` at
  ``gentle_idle``. Never below the gentle idle (mid keystroke), never when
  the idle time is unknown or its reading is not from this tick, and Quiet
  keeps to strict break points. The wait counts from the first decision at
  which only the break point was missing, so time under a silence rule or
  the gate is not waiting; and it starts again after any silence and after
  any bubble of hers (``_wait_again``), so the end of a silence is never
  taken for a break point. A conversation the user opened does not restart
  it.
* After a conversation the user opened closes, the next proactive bubble
  waits ``after_conversation_gap`` (plus WORDS_LINGER), not ``bubble_gap``.
  A click is never limited or counted and does not move the curiosity
  pacing; nothing proactive starts while a conversation is open or pending.
* Counters (``self.engagement``): opportunities seen, bubbles started, the
  reasons each decision held one back and the reasons one was lost. Enum
  values and fixed reason texts only, never an app, and no reason names a
  moment or a topic. They add up, per kind: every opportunity was started,
  missed, or is still open (``open_opportunities``). One that is no longer
  on offer counts as missed for the latest reason it was held back; if it
  comes back, that miss is taken back.

Milestone 2, the recall gate. With persistent memory on, the policy asks one
more question before it starts a bubble of her own (``proactive_gate``, a
callable the state controller sets; nothing from ``moyena.memory`` is
imported here): is this topic held until the stated preferences are loaded,
or forbidden by a stated "never"? Either way it is not started now. It is
asked for every unsolicited bubble (greetings, check-ins, break offers she
starts, context moments and what the curiosity moment becomes), when one is
issued, retried and revalidated, and after every other rule, so it can only
remove or delay a bubble: the mode's gap and cap, the spacing between kinds
and every silence rule apply unchanged. What it holds back is not spoken
for: a break offer, a check-in after a long stretch or a moment may come
once the gate lets it, one at a time under those same rules (a greeting,
and a hello after a long quiet stretch, are used up like under any other
hold). A companion topic that is held is passed over for the next one in
turn. A moment's wait for a softer break point starts again while it is
held, so the end of a hold is not taken for a break point. A bubble the user
asked for (a break reminder, a follow-up) and a conversation the user opened
are never asked about. A gate that fails holds: not knowing what the user
stated is never taken for "nothing stated". Without a gate (memory off)
nothing here is different.

On time. A follow-up ("Ask me in a bit") and a break reminder ("Remind me
later") are promises: they show within a couple of seconds of being due by
the clock on the wall, before anything of hers (``_asked_step``). They need no
recent input, face in view, break point, spacing or room under the cap; time
asleep counts (``note_sleep``). A silence, a locked screen or a dark display
keeps them, a bubble on screen is followed at once, and a busy character is
asked again every ``_ASKED_RETRY`` seconds. They are dropped only
``follow_up_window`` after they were due, by quiet mode or Don't disturb being
chosen, or at quit; a break reminder also once a break was taken, or by a
"not now" to breaks. ``SpeechContext.late_seconds`` says how late one is,
``follow_up_due_in`` how long there is left.

Watching. A video leaves the keyboard alone, which is not an empty chair.
``HumanState.watching`` (the screen kept awake with no input) is a guess at
one, and she may say one small thing then (``Topic.COMPANION_WATCHING``,
``_watch_step``). A microphone in use anywhere is treated like a meeting app
in front: nothing of hers starts, and what the user asked for waits.
"""

from __future__ import annotations

import logging
import math
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    InteractionMode,
    Moment,
    MomentCandidate,
)
from moyena.awareness.webapps import canonical_bundle_id
from moyena.character.interactions import (
    CHARACTER_OUTCOMES,
    InteractionKind,
    InteractionLedger,
    InteractionOutcome,
    InteractionRequest,
)
from moyena.dialogue.feedback import (
    OUTCOME_OF,
    REPLIES_FOR,
    WAYS_OUT,
    FeedbackRecord,
    FeedbackSink,
    NullFeedbackSink,
    Outcome,
    OutcomeSink,
    Reply,
    silencers_for,
)
from moyena.state.engagement import EPISODES_KEPT, EngagementStats
from moyena.state.pacing import MAX_SHOWN, Pacing
from moyena.state.schema import (
    COMPANION_TOPICS,
    MOMENT_TOPICS,
    PAUSE_TOPICS,
    ActivityState,
    BehaviourDecision,
    ComputerState,
    DecisionKind,
    FatigueEvidence,
    GreetTrigger,
    HumanState,
    PresenceState,
    SensorStatus,
    Topic,
)

log = logging.getLogger(__name__)

# Phase 5C.1: how often Moyena speaks up on its own. "off" stops check-ins;
# "fewer" scales every cooldown by this factor.
FREQUENCIES: tuple[str, ...] = ("off", "fewer", "normal")
FREQUENCY_SCALE: dict[str, float] = {"off": 1.0, "fewer": 2.0, "normal": 1.0}

# Spacing between bubbles of different kinds (``_held_for_others``). A
# bubble's words can stay up a few seconds after its request has ended (a
# greeting's reading time, the acknowledgement after an answer), so the gap
# counts from this long after the end.
WORDS_LINGER = 10.0
# An offer times out on screen well within this (check-in 30 s, break offer
# 45 s). Used to look ahead: a check-in or greeting started now is gone by
# its request's ttl plus this.
ON_SCREEN = 60.0
# A bubble whose end was never reported counts as closed this long after it
# was shown, so a lost acknowledgement cannot hold every other bubble forever.
_MAX_ON_SCREEN = 600.0

# Milestone 1. The rolling window of the mode's cap: an entry shown at t
# leaves it at exactly t + HOUR.
HOUR = 3600.0
MOMENT_TOPIC: dict[Moment, Topic] = {
    Moment.PAUSE_AFTER_STRETCH: Topic.MOMENT_PAUSE,
    Moment.SHORT_PAUSE: Topic.MOMENT_SHORT_PAUSE,
    Moment.BACK_FROM_PAUSE: Topic.MOMENT_BACK,
    Moment.LONG_STRETCH: Topic.MOMENT_LONG_STRETCH,
    Moment.FREQUENT_SWITCHING: Topic.MOMENT_SWITCHING,
    Moment.FIRST_ACTIVITY_OF_DAY: Topic.MOMENT_FIRST,
    Moment.RETURN_TO_APP: Topic.MOMENT_RETURN,
    Moment.SETTLED_IN: Topic.MOMENT_SETTLED,
    Moment.LONG_DAY: Topic.MOMENT_LONG_DAY,
    # Milestone 1.1: the fallback; the policy picks one of COMPANION_TOPICS.
    Moment.CURIOSITY: Topic.COMPANION_CHAT,
}
# Which of several simultaneous moments comes first when their preference
# weights are equal.
MOMENT_ORDER: tuple[Moment, ...] = (
    Moment.PAUSE_AFTER_STRETCH,
    Moment.SHORT_PAUSE,
    Moment.BACK_FROM_PAUSE,
    Moment.LONG_STRETCH,
    Moment.SETTLED_IN,
    Moment.RETURN_TO_APP,
    Moment.FREQUENT_SWITCHING,
    Moment.FIRST_ACTIVITY_OF_DAY,
    Moment.LONG_DAY,
    Moment.CURIOSITY,  # last: any moment about something that happened comes first
)
# Milestone 1.1. How long after the last unsolicited bubble the curiosity
# moment is considered, per mode (None: never). The mode's own gap and
# rolling-hour cap still apply on top; recent replies stretch it, or shorten
# it where the cap can keep up (never below the mode's gap). The owner asked
# for more conversation: at these times the hour's cap (four, eight) is
# reached around minute 48, so she is quieter for its last twelve minutes.
CURIOSITY_AFTER: dict[InteractionMode, float | None] = {
    InteractionMode.QUIET: None,
    InteractionMode.BALANCED: 12 * 60.0,
    InteractionMode.COMPANION: 6 * 60.0,
}
CURIOSITY_ENGAGED_FACTOR = 0.8  # after an accepted or snoozed companion bubble
CURIOSITY_IGNORED_FACTOR = 1.5  # per ignored or dismissed one in a row
CURIOSITY_MAX_FACTOR = 3.0


@dataclass(frozen=True, slots=True)
class BreakpointTiers:
    """When a moment that is not a pause may be said without a strict break
    point: after waiting ``soft_after`` with ``soft_idle`` seconds without
    input, or after ``gentle_after`` with ``gentle_idle``. None: strict only."""

    soft_after: float
    soft_idle: float
    gentle_after: float
    gentle_idle: float


BREAKPOINT_TIERS: dict[InteractionMode, BreakpointTiers | None] = {
    InteractionMode.QUIET: None,
    InteractionMode.BALANCED: BreakpointTiers(180.0, 5.0, 480.0, 3.0),
    InteractionMode.COMPANION: BreakpointTiers(90.0, 5.0, 240.0, 2.0),
}
# The gentle nag (``Topic.COMPANION_NUDGE``) only this far into a session.
NUDGE_AFTER_SESSION = 25 * 60.0
# ... and never when a break offer is due within this long: a sip of water
# asked ten minutes before "time for a break?" is nagging twice.
NUDGE_BEFORE_BREAK = 20 * 60.0
# The order the companion topics are tried in while none has been shown yet;
# after that the least recently shown comes first (``_companion_topic``).
COMPANION_ORDER: tuple[Topic, ...] = (
    Topic.COMPANION_RECALL,  # first, while memory has something to bring up
    Topic.CURIOSITY_APP,
    Topic.COMPANION_CHAT,
    Topic.COMPANION_PLAY,
    Topic.COMPANION_CHEER,
    Topic.COMPANION_NUDGE,
)
# Ignored companion bubbles in a row that are counted: past this the pacing
# factor is at CURIOSITY_MAX_FACTOR anyway.
_MOST_IGNORES = 8
# An idle time read longer ago than this is unknown for the softer break
# points: the user may have typed since. Readings are made on every tick.
_IDLE_FRESH = 2.0
# Her own moments stop this long before a follow-up the user asked for is
# due, so that the follow-up is the next thing she says.
_FOLLOW_UP_AHEAD = 120.0
# A bubble the user asked for: how soon it is tried again when the character
# was busy (picked up, mid-hop), and how late it must be to be called late.
_ASKED_RETRY = 2.0
LATE_AFTER = 60.0
# Words that may still be up once a request has ended: the line after an
# answer, a joke, a greeting. A bubble the user asked for comes right after.
_WORDS_AFTER = 3.0
_WORDS_AFTER_LONG = 6.5
# Company while the screen is kept awake with no input (``HumanState.watching``):
# after this long of it, this far apart, and for a moment when input comes
# back after a longer stretch.
WATCH_AFTER = 8 * 60.0
WATCH_SPACING = 20 * 60.0
WATCH_INPUT_AFTER = 10 * 60.0
WATCH_INPUT_WINDOW = 20.0
# The kinds of app in front it may be said in. Never documents or a meeting:
# those may be a presentation.
WATCH_CATEGORIES = frozenset({AppCategory.MEDIA, AppCategory.BROWSER, AppCategory.OTHER})
_WATCHING = "watching"  # its opportunity and episode kind
_MIC = "microphone in use"
_USERS_WISH = frozenset({"quiet mode", "don't disturb"})  # ends a promise, not logged
_FOLLOW_UP_NAME, _REMINDER_NAME = "Follow-up", "Break reminder"  # in the log
_BREAK_PLACE = "room kept for a break offer"
_ON_SCREEN = "another bubble on screen"
_NO_BREAKPOINT = "no moment at a break point"
_GONE = "moment passed"
# An opportunity dropped with the app context (hidden, paused, App Awareness
# changed or cleared): missed, for this fixed reason.
_CLEARED = "context cleared"
# Reasons about the curiosity moment. They reach the counters and the log,
# so they name neither the moment nor a topic.
_PACED = "companion paced"
_NO_COMPANION = "no companion talk in this mode"
_NOT_DUE = "no longer due"
# Milestone 2: the recall gate holds or forbids the topic (see the module
# docstring). One fixed reason for both, naming neither a topic nor an app.
_STATED = "held for stated preferences"
# What the policy asks before a bubble of her own: (topic, now) -> True when
# it must not start now. ``now`` is the policy's clock (``HumanState.timestamp``).
ProactiveGate = Callable[[Topic, float], bool]
_NO_RECALL = "nothing to recall"  # what was to be brought up is gone, or was forgotten

# Moments said during a pause: the long one while the computer is idle, the
# short one whether or not it has turned idle yet.
_PAUSE_MOMENTS = frozenset({Moment.PAUSE_AFTER_STRETCH, Moment.SHORT_PAUSE})
# Preference weight of a moment topic: 1 plus this per accepted or snoozed
# outcome, up to WEIGHT_COUNTS of them. It only orders candidates.
WEIGHT_STEP = 0.1
WEIGHT_COUNTS = 10
_UNSOLICITED = frozenset(
    {
        InteractionKind.GREET,
        InteractionKind.SUGGEST_BREAK,
        InteractionKind.CHECK_IN,
        InteractionKind.CONTEXT,
    }
)
# Topics whose outcomes may hold them back (two dismissals or ignores in a
# row) or, for moments, raise their weight.
_LEARNED = MOMENT_TOPICS | {Topic.CHECK_IN_ACTIVE}
# Topics whose bubble asks nothing: timing out is reading, not ignoring.
_ASKS_NOTHING = frozenset(
    {Topic.GREET_RETURN, Topic.GREET_RESUMED, Topic.CHECK_IN_RESUMED, Topic.COMPANION_CHEER}
)
# Answers on one bubble, whatever its kind: two real ones and one way out.
_MOST_REPLIES = 3
_FOLLOW_UP = "follow_up"  # episode kind of a requested follow-up


class RecallSource(Protocol):
    """Milestone 3A: memory, as the policy sees it for a recollection
    (``Topic.COMPANION_RECALL``). It says only whether there is something to
    bring up now, never what."""

    def ready(self) -> bool: ...

    def can_stop(self) -> bool:
        """Whether "No look-backs" can be kept: the reply is offered only then."""
        ...


@dataclass(frozen=True, slots=True)
class PolicyConfig:
    min_absence: float = 60.0  # camera-confirmed absence before a return is greeted
    min_session_gap: float = 300.0  # lock or sleep this long before a resume is greeted
    greet_cooldown: float = 600.0
    fatigue_min_duration: float = 60.0  # Phase 3.1 study: no added false alerts
    session_limit: float = 3600.0  # continuous activity before a break is offered
    session_reminder: bool = True  # the time-on-task reminder (user preference)
    break_resets_session: float = 300.0  # an idle/away stretch this long is a break
    break_cooldown: float = 1800.0
    dismiss_snooze: float = 3600.0  # "not now" (Skip, or closing the offer): no break offers
    # Delivery of proactive requests (Phase 4): see the module docstring.
    greet_request_ttl: float = 60.0  # a greeting later than this is no longer a welcome
    break_request_ttl: float = 600.0
    delivery_attempts: int = 3  # first try included
    retry_interval: float = 15.0  # at least this long between attempts
    # Phase 5C.1: check-ins, frequency and feedback (see the module docstring).
    check_in_after: float = 1500.0  # 25 min of continuous computer activity
    check_in_cooldown: float = 1800.0
    check_in_request_ttl: float = 60.0
    extended_inactivity: float = 900.0  # no input this long, then input: "hello again"
    resumed_window: float = 30.0  # how long after the input returns that may still be said
    frequency: str = "normal"  # one of FREQUENCIES
    do_not_disturb: float = 3600.0
    remind_later: float = 600.0
    max_reminders: int = 2  # "remind me later" re-offers per break episode
    # Quiet time between bubbles of different kinds, from the earlier one's
    # close (``_held_for_others``). Not scaled by ``frequency``: a minimum.
    bubble_gap: float = 300.0
    # How long the camera must keep confirming that nobody is there, with no
    # keyboard or mouse input either, before an offer already on screen is
    # taken down. New bubbles are held as soon as the absence is confirmed,
    # since holding loses nothing; taking one down mid-read is visible, so a
    # look away, a turned head or leaning out of view (a few seconds) must
    # not do it. Twenty seconds is well past such moments and still well
    # within the time an offer stays up (check-in 30 s, break offer 45 s).
    camera_withdraw_after: float = 20.0
    # Milestone 1 (see the module docstring).
    mode: InteractionMode = InteractionMode.BALANCED
    startup_hold: bool = True  # nothing unsolicited within the mode's gap after a start
    context_request_ttl: float = 60.0
    conversation_request_ttl: float = 10.0
    # What the user asked to be reminded of is kept through a locked screen,
    # sleep, a meeting or a quiet app, and dropped only this long after it was due.
    follow_up_window: float = 4 * 3600.0
    topic_hold: float = 7200.0  # two dismissals or ignores in a row hold a topic this long
    switched_recently: float = 60.0  # a click this soon after a switch talks about it
    # One spacing for everything break-themed (break offers and the moment
    # lines that suggest a break): at most one per this long, twice as long
    # after one was left unanswered. A "not now" on any of them holds them
    # all for ``dismiss_snooze``.
    break_spacing: float = 2700.0
    # Milestone 1.1: after a conversation the user opened closes, the next
    # proactive bubble waits only this long (plus WORDS_LINGER), not
    # ``bubble_gap``: a click must not postpone her own conversations.
    after_conversation_gap: float = 90.0


_CANCELLED = InteractionOutcome.CANCELLED
_AWAY = "user away (camera)"
_LIMIT = "interaction limit"
_TALKING = "user started a conversation"
_CONVERSING = "conversation open"

_NAMES = {
    InteractionKind.GREET: "greet",
    InteractionKind.SUGGEST_BREAK: "break",
    InteractionKind.CHECK_IN: "check-in",
    InteractionKind.CONTEXT: "context",
    InteractionKind.CONVERSATION: "conversation",
}
# Milestone 1.1, the engagement counters: what a greeting, check-in or break
# offer is called as an opportunity (a moment goes by its own enum value).
_OPPORTUNITY = {
    InteractionKind.GREET: "greet",
    InteractionKind.CHECK_IN: "check_in",
    InteractionKind.SUGGEST_BREAK: "break",
}
# Notes in ``suppressed`` that are not an opportunity held back: one already
# used, on its way to the screen, too short to count, or set for later by
# the user. They are shown in the diagnostics and not counted as holds.
_NOT_A_HOLD = (
    "already ",
    "awaiting delivery",
    "away only ",
    "unavailable only ",
    "due in ",
    "reminder in ",
)


@dataclass(frozen=True, slots=True)
class SpeechContext:
    """What the words of a context bubble or conversation may use: the app
    (named and not private, else None) and whether to name it generically.
    ``repr`` never shows the app."""

    app: AppIdentity | None
    generic_names: bool
    # A bubble the user asked for that comes late (a lock, a meeting, sleep):
    # how many seconds after it was due. None: on time, or not asked for.
    late_seconds: float | None = None
    # The moment's own estimate (``MomentCandidate.minutes``), None if it has
    # none: how long the stretch or the gap was that the line may name.
    minutes: float | None = None


@dataclass(frozen=True, slots=True)
class _Context:
    """What a CONTEXT or CONVERSATION request is about. RAM only, never in
    the ledger; ``repr`` hides the candidate (its facts may name an app)."""

    candidate: MomentCandidate | None = field(default=None, repr=False)
    app: AppIdentity | None = field(default=None, repr=False)
    follow_ups: int = 0  # follow-ups already asked for in this chain
    break_line: bool = False  # its words suggest a break (``note_break_mention``)
    due: float | None = None  # when a bubble the user asked for was due


@dataclass(slots=True)
class _Seen:
    """A moment on offer that has not been said. No app, no words."""

    # Since when only a break point has been missing (None: not yet, or not
    # since the last silence or the last bubble of hers).
    ready_since: float | None = None
    why: str = _GONE  # the latest reason it was not said (categorical)


@dataclass(frozen=True, slots=True)
class _FollowUp:
    """A follow-up the user asked for ("Remind me in a bit")."""

    topic: Topic
    due: float
    count: int  # follow-ups asked for in this chain, this one included
    app: AppIdentity | None = field(default=None, repr=False)
    told: bool = False  # that it is due is in the log


@dataclass(frozen=True, slots=True)
class _Bubble:
    """The latest request that was shown: when, and when it closed."""

    request_id: int
    kind: InteractionKind
    shown: float
    ended: float | None = None  # None while it is on screen


@dataclass(frozen=True, slots=True)
class _Reminder:
    """A break offer the user asked to see again ("remind me later")."""

    episode: tuple[str, float]
    due: float
    count: int  # reminders asked for in this episode, this one included
    told: bool = False  # that it is due is in the log


@dataclass(frozen=True, slots=True)
class _Return:
    """The return a greeting is for, as the policy kept it before issuing."""

    greeted: float | None
    absent_since: float | None
    absence_credit: float
    unavailable_since: float | None
    unavailable_credit: float


@dataclass(frozen=True, slots=True)
class _Spent:
    """What issuing and showing one request used up, so that a camera hold
    that ends it can give it back (``_release``)."""

    offered: tuple[str, float | None] | None = None  # episode kind, its mark before
    reminder: _Reminder | None = None  # the "remind me later" it fulfilled
    greet: _Return | None = None  # a greeting: the return it covers, as kept before
    resumed: tuple[float, float, float] | None = None  # the input return it covered
    shown_at: float | None = None  # when it was displayed (its cooldown started)
    cooldown_before: float | None = None  # the cooldown's start before that
    follow_up: _FollowUp | None = None  # M1: the follow-up it fulfilled
    mentioned: bool = False  # M1: its display started the shared break spacing
    mention_before: float | None = None  # the break mention before that


class BehaviourPolicy:
    def __init__(
        self,
        config: PolicyConfig | None = None,
        *,
        feedback: FeedbackSink | None = None,
        mark_offered: Callable[[MomentCandidate], None] | None = None,
        proactive_gate: ProactiveGate | None = None,
    ) -> None:
        self.config = config or PolicyConfig()
        if self.config.frequency not in FREQUENCIES:
            raise ValueError(f"frequency must be one of {FREQUENCIES}")
        if self.config.bubble_gap < 0:
            raise ValueError("bubble_gap must not be negative")
        if self.config.after_conversation_gap < 0:
            raise ValueError("after_conversation_gap must not be negative")
        if not isinstance(self.config.mode, InteractionMode):
            raise ValueError("mode must be an InteractionMode")
        self.quiet = False
        self.interactions = InteractionLedger()
        self.feedback_sink: FeedbackSink = feedback or NullFeedbackSink()
        # M1: told when a context moment's bubble was shown (working memory).
        self.mark_offered = mark_offered
        self.generic_names = False  # AwarenessSettings.generic_names
        # AwarenessSettings.quiet_apps, casefolded: apps are told apart by
        # bundle id ignoring case, as the sensor, tracker and memory do.
        self._quiet_apps: frozenset[str] = frozenset()
        self._positive: dict[Topic, int] = {}  # accepted or snoozed, per moment topic
        # Milestone 2: the recall gate (None while memory is off), and how
        # often asking it failed.
        self._proactive_gate = proactive_gate
        self.gate_faults = 0
        self._recall_source: RecallSource | None = None  # ``set_recall_source``
        self.recall_faults = 0
        # Called when what ``pacing`` returns has changed (an unsolicited
        # bubble shown, Don't disturb set or ended): the app saves it then.
        self.on_pacing_change: Callable[[], None] | None = None
        # Clearing the opt-in feedback store clears what it seeded.
        add_listener = getattr(self.feedback_sink, "add_clear_listener", None)
        if callable(add_listener):
            add_listener(self.forget_preferences)
        self.reset()

    def reset(self) -> None:
        self._absent_since: float | None = None
        self._absence_credit = 0.0
        self._unavailable_since: float | None = None  # computer locked or asleep
        self._unavailable_credit = 0.0
        self._greeted_absence: float | None = None
        self._last_greet: float | None = None
        self._last_break: float | None = None
        self._snoozed_until: float | None = None
        # Episodes already spoken for, one entry per episode kind ("fatigue",
        # "session"; Phase 5C.1 adds "check_in" and "resumed"): the start time
        # of the latest one offered.
        # An episode key is (kind, start) and starts only move forward, so an
        # episode that started at or before the stored time is either that
        # episode or one that has already ended; neither is offered again.
        # Four entries at most, however long the app runs.
        self._offered_until: dict[str, float] = {}
        self._session_start: float | None = None
        self._inactive_since: float | None = None
        self._last_state: HumanState | None = None
        self._paused = False
        self._hidden = False
        self._greet_trigger: GreetTrigger | None = None  # of the pending greet request
        # Phase 5C.1
        self._last_check_in: float | None = None
        self._dnd_until: float | None = None  # "don't disturb", session-only
        self._reminder: _Reminder | None = None
        self._reminders_used: tuple[tuple[str, float], int] | None = None  # (episode, count)
        # The inactive stretch that just ended: (start, length, ended at).
        self._resumed: tuple[float, float, float] | None = None
        # The measured detail behind the open check-in, for the diagnostics only.
        self._check_in_detail = ""
        self._answered: deque[int] = deque(maxlen=32)  # request ids given feedback
        self._last_bubble: _Bubble | None = None  # for the spacing between kinds
        # Milestone 1.1: privacy-safe counters (opportunities, conversations
        # started, suppressions and their reasons, gaps).
        self.engagement = EngagementStats()
        self._camera_away_since: float | None = None  # see set_camera_away()
        self._withdrawn: list[tuple[int, str]] = []  # closed on screen, not yet taken down
        self._spent: dict[int, _Spent] = {}  # by request id, see _release()
        # Milestone 1 (see the module docstring).
        self._shown_times: deque[float] = deque(maxlen=32)  # unsolicited, DISPLAYED
        self._gate_from: float | None = None  # startup hold: the first decision
        self._last_context: float | None = None
        self._front_app: AppIdentity | None = None
        self._moments: tuple[MomentCandidate, ...] = ()
        self._switched_at: float | None = None
        self._contexts: dict[int, _Context] = {}  # by request id, RAM only
        self._moments_offered: deque[tuple[Moment, float]] = deque(maxlen=64)
        self._follow_up: _FollowUp | None = None
        self._words_until = 0.0  # words of an ended bubble may be up until then
        self._session_quiet: set[str] = set()  # "Not in this app", until the settings have it
        self._streak: dict[Topic, int] = {}  # dismissals or ignores in a row
        self._topic_hold: dict[Topic, float] = {}  # held until
        self._requested_shown: float | None = None  # a follow-up or reminder: starts the gap
        self._last_break_mention: float | None = None  # a break offer or break-themed line shown
        self._break_ignored = False  # the latest break mention timed out unanswered
        self._reset_watching()
        self._turned_down: set[Topic] = set()  # "Not now" or unanswered (``offerable``)
        self._reset_engagement()
        for req in self.interactions.undelivered():
            self.interactions.record(req.id, InteractionOutcome.CANCELLED, req.created_at, "reset")

    def _reset_watching(self) -> None:
        self._mic_in_use = False
        self._was_watching = False
        self._gone_since: float | None = None  # certainly away (locked, dark, unseen) since
        self._last_watch: float | None = None  # company while watching, last shown
        self._watch_declined: float | None = None  # the stretch it was turned down in
        self._watched: tuple[float, float] | None = None  # (since, input came back)

    def _reset_engagement(self) -> None:
        """Milestone 1.1 (see the module docstring). Session-only, all
        bounded: ``_seen`` holds only the moments on offer now, ``_lost`` and
        ``_gone`` at most EPISODES_KEPT, the rest a handful."""
        self._seen: dict[tuple[Moment, float], _Seen] = {}
        # Moments counted as missed, with the reason: taken back if one returns.
        self._lost: OrderedDict[tuple[Moment, float], str] = OrderedDict()
        self._companion_shown: list[Topic] = []  # least recently shown first
        self._curiosity_engaged = False  # the latest companion bubble got an engaged reply
        self._curiosity_ignored = 0  # companion bubbles in a row ignored, closed or declined
        self._nudge_until: float | None = None  # the gentle nag's own spacing
        self._front_silent_at: float | None = None  # a meeting, quiet or private app in front
        # Greetings, check-ins and break offers as opportunities, by
        # (kind, episode): those neither started nor missed yet with the
        # latest reason each was held back, those counted as missed for now
        # (taken back if one returns), those reported on this decision, and
        # per (kind, episode kind) the latest one that is settled for good
        # (as with ``_offered_until``, one that is settled is only ever
        # reported again while it is still the latest of its kind).
        self._open: dict[tuple[str, tuple[str, float]], str] = {}
        self._gone: OrderedDict[tuple[str, tuple[str, float]], str] = OrderedDict()
        self._live: set[tuple[str, tuple[str, float]]] = set()
        self._done: dict[tuple[str, str], float] = {}

    # -- user controls -----------------------------------------------------

    def set_quiet(self, quiet: bool, now: float | None = None) -> None:
        """Quiet mode. Turning it on cancels every pending proactive request
        at once (``now``: when; the last decision's time if None). A bubble on
        screen is the app's to take down; a conversation stays the user's."""
        self.quiet = quiet
        if quiet:
            at = now if now is not None else self._now_or_zero()
            for req in self.interactions.undelivered():
                if req.kind is not InteractionKind.CONVERSATION:
                    self._close(req, _CANCELLED, at, "quiet mode")
            self.drop_asked("quiet mode")

    def _now_or_zero(self) -> float:
        s = self._last_state
        return s.timestamp if s is not None else 0.0

    # -- what the user asked to be reminded of ---------------------------------

    def drop_asked(self, why: str) -> None:
        """Forget the follow-up and the break reminder the user asked for:
        quiet mode or Don't disturb was chosen, or the app quits."""
        self._drop_follow_up(why)
        self._drop_reminder(why)

    def follow_up_due_in(self, now: float) -> float | None:
        """Seconds until the next bubble the user asked for ("Ask me in a
        bit", "Remind me later") is due: 0 once it is, None when there is
        none. For the character's clock; nothing depends on it."""
        due = [x.due for x in (self._follow_up, self._reminder) if x is not None]
        return max(0.0, min(due) - now) if due else None

    # -- Milestone 1: mode, context and settings ------------------------------

    @property
    def mode(self) -> InteractionMode:
        return self.config.mode

    def set_mode(self, mode: InteractionMode) -> None:
        """The user's interaction mode. Applies at once, both ways: the gate is
        worked out from the shown times on every check."""
        if not isinstance(mode, InteractionMode):
            raise ValueError("mode must be an InteractionMode")
        self.config = replace(self.config, mode=mode)

    def apply_awareness(self, settings: AwarenessSettings, now: float | None = None) -> list[int]:
        """The user's App Awareness settings: mode, generic names, quiet and
        private apps. A quiet app the settings now hold is no longer kept
        separately.

        Disabled: every app identity the policy holds goes at once, as with
        ``forget_app_context``. A private app: everything about it goes (the
        front app, moments about it, a follow-up naming it), pending requests
        about it are cancelled, and bubbles on screen about it are cancelled.
        Returns the ids of the bubbles on screen the app must take down now
        (``OfferWithdrawn``), so no caller can leave a name up. ``now``: the
        time of the change (the last decision's when None)."""
        at = now if now is not None else self._now_or_zero()
        self.set_mode(settings.mode)
        self.generic_names = settings.generic_names
        # The front app is known as its browser when it is a web app. A web app
        # marked quiet before that was so still asks for silence: its browser
        # is quiet, which is more silence than asked for and never less.
        self._quiet_apps = _keys(map(canonical_bundle_id, settings.quiet_apps))
        self._session_quiet -= self._quiet_apps
        if not settings.enabled:
            return self.forget_app_context(at)
        private = _keys(settings.private_apps)
        return self._forget_apps(private, at) if private else []

    def _forget_apps(self, bundle_ids: frozenset[str], now: float) -> list[int]:
        """Drop everything held about these (now private) apps: casefolded
        bundle ids (``_keys``)."""

        def about(app: AppIdentity | None) -> bool:
            return app is not None and not app.is_private and _key(app) in bundle_ids

        if about(self._front_app):
            self._front_app = PRIVATE_APP  # silent while it stays in front
        self._moments = tuple(c for c in self._moments if not about(c.app))
        self._session_quiet -= bundle_ids
        if self._follow_up is not None and about(self._follow_up.app):
            self._follow_up = replace(self._follow_up, app=None)
        for rid, spent in list(self._spent.items()):
            if spent.follow_up is not None and about(spent.follow_up.app):
                self._spent[rid] = replace(spent, follow_up=replace(spent.follow_up, app=None))
        on_screen: list[int] = []
        for req in [*self.interactions.undelivered(), *self.interactions.displayed()]:
            ctx = self._contexts.get(req.id)
            if ctx is None or not (
                about(ctx.app) or (ctx.candidate is not None and about(ctx.candidate.app))
            ):
                continue
            self._close(req, _CANCELLED, now, "app made private")
            if req.status is InteractionOutcome.DISPLAYED:
                on_screen.append(req.id)
        for rid, ctx in list(self._contexts.items()):
            if about(ctx.app) or (ctx.candidate is not None and about(ctx.candidate.app)):
                self._contexts[rid] = replace(ctx, app=None, candidate=None)
        # Moments about these apps go uncounted: not missed, and no longer an
        # opportunity either (a private app is never counted).
        kept = {(c.moment, c.episode) for c in self._moments}
        for key in [k for k in self._seen if k not in kept]:
            del self._seen[key]
            self.engagement.forget(key[0].value, key[1])
        return on_screen

    def set_context(
        self,
        now: float,
        moments: Sequence[MomentCandidate] = (),
        front_app: AppIdentity | None = None,
    ) -> None:
        """What the working memory knows, before each ``decide``: the moments
        it proposes now and the front app (``PRIVATE_APP`` for a private one,
        None when unknown or awareness is off)."""
        old = self._front_app
        if front_app is None:
            self._switched_at = None
        elif old is not None and (
            _key(old) != _key(front_app) or old.is_private != front_app.is_private
        ):
            # Only from a known app: the first reading after "unknown" (start,
            # awareness turned on, a failed read) is not a switch.
            self._switched_at = now
        self._front_app = front_app
        self._moments = tuple(moments)

    def forget_app_context(self, now: float) -> list[int]:
        """Awareness was cleared or disabled (or quiet mode wants every name
        gone): drop every app identity and moment held here. Pending context
        requests are cancelled; bubbles on screen that may show an app name
        are cancelled too, and their ids returned for the app to take down
        (``OfferWithdrawn``). Session-only quiet apps go as well: the settings
        keep the user's own list."""
        self._front_app = None
        self._moments = ()
        self._switched_at = None
        self._session_quiet.clear()
        if self._follow_up is not None:
            self._follow_up = replace(self._follow_up, app=None)
        for rid, spent in list(self._spent.items()):
            if spent.follow_up is not None and spent.follow_up.app is not None:
                self._spent[rid] = replace(spent, follow_up=replace(spent.follow_up, app=None))
        on_screen: list[int] = []
        for req in [*self.interactions.undelivered(), *self.interactions.displayed()]:
            ctx = self._contexts.get(req.id)
            if req.undelivered and self._requested(req):  # a promise is kept, without the app
                self._close(req, _CANCELLED, now, "app context cleared", given_back=True)
                self._release(req)
            elif req.undelivered and req.kind is InteractionKind.CONTEXT:
                self._close(req, _CANCELLED, now, "app context cleared")
            elif req.status is InteractionOutcome.DISPLAYED and ctx is not None and ctx.app:
                self._close(req, _CANCELLED, now, "app context cleared")
                on_screen.append(req.id)
        self._contexts = {
            r: _Context(follow_ups=c.follow_ups, break_line=c.break_line, due=c.due)
            for r, c in self._contexts.items()
        }
        # What was on offer is gone with the context: missed, for one fixed
        # reason. (If the same moment is proposed again, the miss is taken back.)
        for key in list(self._seen):
            del self._seen[key]
            self._lose(key, _CLEARED)
        return on_screen

    def speech_context(self, request_id: int) -> SpeechContext | None:
        """The app a context bubble or conversation may name (None when it is
        about no app, or the app is private or unknown), the figure of its
        moment, and how late a bubble the user asked for is."""
        ctx = self._contexts.get(request_id)
        if ctx is None:
            return None
        late = None
        if ctx.due is not None:  # as it was when it was shown, or now
            req = self.interactions.get(request_id)
            shown = req.displayed_at if req is not None else None
            late = (self._now_or_zero() if shown is None else shown) - ctx.due
        return SpeechContext(
            ctx.app if _named(ctx.app) else None,
            self.generic_names,
            late_seconds=late if late is not None and late >= LATE_AFTER else None,
            minutes=ctx.candidate.minutes if ctx.candidate is not None else None,
        )

    def quiet_app_for(self, request_id: int) -> AppIdentity | None:
        """The app "Not in this app" would make quiet for this request: named,
        not private, and not quiet already. None: the reply is not offered."""
        ctx = self._contexts.get(request_id)
        app = ctx.app if ctx is not None else None
        if not _named(app) or app is None or self._is_quiet_app(app):
            return None
        return app

    def forget_preferences(self) -> None:
        """The opt-in feedback store was cleared: the preference weights it
        seeded (and those learned since) go too. Holds that only make Moyena
        quieter for a while stay."""
        self._positive.clear()

    def seed_preferences(self, counts: Mapping[Topic, int]) -> None:
        """Accepted plus snoozed counts per topic from the opt-in feedback store
        (``FeedbackStore.positive_counts``). Only moment topics take them; they
        order simultaneous moments and never shorten any wait."""
        for topic, n in counts.items():
            if topic in MOMENT_TOPICS and isinstance(n, int) and n > 0:
                self._positive[topic] = min(n, WEIGHT_COUNTS)

    def preference_weight(self, topic: Topic) -> float:
        return 1.0 + WEIGHT_STEP * min(self._positive.get(topic, 0), WEIGHT_COUNTS)

    def topic_held(self, topic: Topic, now: float) -> float:
        """Seconds a topic is still held after two dismissals or ignores in a
        row (0 when not held). A hold that has run out is gone: full recovery."""
        until = self._topic_hold.get(topic)
        if until is None:
            return 0.0
        if now >= until:
            del self._topic_hold[topic]
            return 0.0
        return until - now

    def gate_wait(self, now: float) -> float:
        """Seconds before an unsolicited bubble may show under the mode's gap
        and rolling-hour cap (0: it may). A requested bubble (a follow-up, a
        break reminder) is not counted in the cap, but starts the gap."""
        lim = MODE_LIMITS[self.config.mode]
        waits = [0.0]
        if self.config.startup_hold and self._gate_from is not None:
            waits.append(self._gate_from + lim.min_gap_seconds - now)
        if self._requested_shown is not None:
            waits.append(self._requested_shown + lim.min_gap_seconds - now)
        recent = sorted(t for t in self._shown_times if now - t < HOUR)
        if recent:
            waits.append(recent[-1] + lim.min_gap_seconds - now)
        if len(recent) >= lim.max_per_hour:
            waits.append(recent[len(recent) - lim.max_per_hour] + HOUR - now)
        return max(waits)

    def _gate(self, now: float) -> str | None:
        return _LIMIT if self.gate_wait(now) > 0 else None

    def _keeps_place_for_break(self, now: float) -> bool:
        """Whether companion talk now would crowd out a break offer that is
        coming before the cap has room again. The hour's last place is the
        offer's. The one before it is used halfway to the offer, so that
        she is not silent from then on."""
        s = self._last_state
        recent = sorted(t for t in self._shown_times if now - t < HOUR)
        left = MODE_LIMITS[self.config.mode].max_per_hour - len(recent)
        if s is None or not recent or left not in {1, 2}:
            return False
        due = self._break_due(s)
        if due is None or due > recent[0] + HOUR:
            return False
        return left == 1 or now < (recent[-1] + due) / 2

    def _gate_note(self, now: float) -> str:
        return f"{_LIMIT} ({self.config.mode.value}), {self.gate_wait(now):.0f} s left"

    # -- Milestone 2: the recall gate -------------------------------------------------

    def set_proactive_gate(self, gate: ProactiveGate | None) -> None:
        """What to ask before a bubble of her own starts (see the module
        docstring), or None: memory is off and nothing is asked."""
        self._proactive_gate = gate

    def set_recall_source(self, source: RecallSource | None) -> None:
        """Milestone 3A: where recollections come from, or None (no memory)."""
        self._recall_source = source

    def _recall_ready(self) -> bool:
        source = self._recall_source
        try:
            return source is not None and bool(source.ready())
        except Exception as exc:
            self._recall_fault(exc)
            return False

    def _recall_can_stop(self) -> bool:
        source = self._recall_source
        try:
            return source is not None and bool(source.can_stop())
        except Exception as exc:
            self._recall_fault(exc)
            return False

    def _recall_fault(self, exc: Exception) -> None:
        self.recall_faults += 1
        if self.recall_faults == 1:
            log.warning("Recollections failed (%s): none is said", type(exc).__name__)

    def _stated_hold(self, topic: Topic | None, now: float) -> bool:
        """Whether the recall gate keeps a bubble of her own on ``topic``
        from starting now: held until the stated preferences are loaded, or
        forbidden by one. Never asked for a bubble the user asked for. A
        gate that fails holds, and is counted."""
        gate = self._proactive_gate
        if gate is None or topic is None:
            return False
        try:
            return bool(gate(topic, now))
        except Exception as exc:
            self.gate_faults += 1
            if self.gate_faults == 1:  # once: a broken gate fails every time
                log.warning("The recall gate failed (%s): held", type(exc).__name__)
            return True

    # -- Milestone 1.1: the curiosity moment's pacing and topic ---------------------

    def curiosity_factor(self) -> float:
        """What recent replies make of ``CURIOSITY_AFTER``: longer after
        companion bubbles that were ignored, closed or declined in a row,
        shorter after the latest one got an engaged reply."""
        if self._curiosity_ignored > 0:
            stretched = CURIOSITY_IGNORED_FACTOR**self._curiosity_ignored
            return float(min(stretched, CURIOSITY_MAX_FACTOR))
        return CURIOSITY_ENGAGED_FACTOR if self._curiosity_engaged else 1.0

    def curiosity_wait(self, now: float) -> float | None:
        """Seconds before the curiosity moment is considered (0: it is), or
        None: this mode has none. Counted from the last bubble Moyena started
        unasked, from the start, and from the last decision with a meeting,
        quiet or private app in front (the full wait runs after leaving
        one). A conversation the user opened does not count, and neither
        does a follow-up or reminder the user asked for: after one of those
        only the mode's gap runs (``gate_wait``), not her whole pacing.
        Never shorter than the mode's minimum gap, and an engaged reply
        never makes it shorter than the mode's own time unless its hourly
        cap can keep up with that pace (an hour divided by the cap)."""
        base = CURIOSITY_AFTER[self.config.mode]
        if base is None:
            return None
        lim = MODE_LIMITS[self.config.mode]
        after = max(
            self._scaled(base) * self.curiosity_factor(),
            lim.min_gap_seconds,
            min(base, HOUR / lim.max_per_hour),
        )
        since = [
            max(self._shown_times, default=None),
            self._front_silent_at,
        ]
        if self.config.startup_hold:
            since.append(self._gate_from)
        known = [t for t in since if t is not None]
        if not known:
            return 0.0
        return max(0.0, max(known) + after - now)

    def _companion_topic(self, c: MomentCandidate, now: float) -> Topic | None:
        """Which companion topic the curiosity moment ``c`` becomes now: the
        least recently shown of those that fit, never the one shown last, and
        none that is held. None: nothing fits, so nothing is said."""
        shown = self._companion_shown
        last = shown[-1] if shown else None
        front = self._front_app

        def suits(topic: Topic) -> bool:
            if topic is last or self.topic_held(topic, now) > 0:
                return False
            if topic is Topic.CURIOSITY_APP:
                # About the app in front: named, and neither private nor quiet.
                return (
                    c.app is not None
                    and _named(c.app)
                    and not self._is_quiet_app(c.app)
                    and front is not None
                    and not front.is_private
                    and _key(front) == _key(c.app)
                )
            if topic is Topic.COMPANION_RECALL:
                return self._recall_ready()
            if topic is Topic.COMPANION_NUDGE:
                state = self._last_state
                return (
                    self.break_mention_allowed(now)
                    and self.session_seconds(now) >= NUDGE_AFTER_SESSION
                    and (self._nudge_until is None or now >= self._nudge_until)
                    and not (state is not None and self._break_ahead(state, NUDGE_BEFORE_BREAK))
                )
            return True

        def fits(topic: Topic) -> bool:
            # The recall gate last: a topic it holds is passed over.
            return suits(topic) and not self._stated_hold(topic, now)

        free = [topic for topic in COMPANION_ORDER if fits(topic)]
        if not free:
            return None
        return min(free, key=lambda topic: shown.index(topic) if topic in shown else -1)

    def _companion_displayed(self, req: InteractionRequest) -> None:
        """A companion bubble is on screen: its topic is the latest shown,
        and it has no reply yet."""
        topic = _topic_of(req)
        if topic is None or topic not in COMPANION_TOPICS:
            return
        if topic in self._companion_shown:
            self._companion_shown.remove(topic)
        self._companion_shown.append(topic)
        self._curiosity_engaged = False
        if topic is Topic.COMPANION_NUDGE and req.displayed_at is not None:
            self._nudge_wait(req.displayed_at + self.config.break_spacing)

    def _nudge_wait(self, until: float) -> None:
        """No gentle nag before ``until`` (never sooner than already set).
        Its own spacing: the break offers' spacing is not touched."""
        if self._nudge_until is None or until > self._nudge_until:
            self._nudge_until = until

    @staticmethod
    def _requested(req: InteractionRequest) -> bool:
        """The user asked for this one: a break reminder or a follow-up."""
        return req.topic == Topic.BREAK_REMINDER.value or req.episode[0] == _FOLLOW_UP

    def asked_for(self, request_id: int) -> bool:
        """Whether the user asked for this bubble (a reminder, a follow-up)."""
        req = self.interactions.get(request_id)
        return req is not None and self._requested(req)

    def _unsolicited(self, req: InteractionRequest) -> bool:
        return req.kind in _UNSOLICITED and not self._requested(req)

    def _is_quiet_app(self, app: AppIdentity) -> bool:
        key = _key(app)
        return key in self._quiet_apps or key in self._session_quiet

    def _front_silence(self) -> str | None:
        """Why the app in front keeps Moyena from starting anything, or None."""
        app = self._front_app
        mic = _MIC if self._mic_in_use else None  # perhaps a call: like a meeting
        if app is None:
            return mic
        if app.is_private:
            return "private app in front"
        if app.category is AppCategory.MEETING:
            return "meeting app in front"
        if self._is_quiet_app(app):
            return "quiet app in front"
        return mic

    def in_conversation(self, now: float) -> bool:
        """Whether the user's conversation is pending or on screen."""
        for req in self.interactions.displayed():
            if req.kind is InteractionKind.CONVERSATION:
                shown = req.displayed_at if req.displayed_at is not None else now
                if now - shown < _MAX_ON_SCREEN:
                    return True
        return any(
            now < r.expires_at for r in self.interactions.undelivered(InteractionKind.CONVERSATION)
        )

    def set_session_reminder(self, enabled: bool, minutes: float | None = None) -> None:
        """Apply the user's time-on-task reminder preference."""
        changes: dict[str, object] = {"session_reminder": enabled}
        if minutes is not None:
            changes["session_limit"] = minutes * 60.0
        self.config = replace(self.config, **changes)  # type: ignore[arg-type]

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    def set_hidden(self, hidden: bool) -> None:
        """The character is hidden: nothing proactive could be seen."""
        self._hidden = hidden

    def dismiss(self, now: float) -> None:
        """The user said "not now" to a break offer (closed it, or Skip): no
        break offers for ``dismiss_snooze``. Session-only: no setting,
        frequency or preference changes, and nothing is saved. A break
        reminder asked for before goes too: this is the later wish."""
        self._snoozed_until = now + self.config.dismiss_snooze
        self._reminder = None

    def set_frequency(self, level: str) -> None:
        """Phase 5C.1: "off", "fewer" or "normal" (see FREQUENCIES)."""
        if level not in FREQUENCIES:
            raise ValueError(f"frequency must be one of {FREQUENCIES}")
        self.config = replace(self.config, frequency=level)

    def set_check_in(self, minutes: float) -> None:
        """Phase 5C.1: the check-in threshold, in minutes of continuous activity."""
        self.config = replace(self.config, check_in_after=minutes * 60.0)

    def set_dialogue_preferences(
        self,
        *,
        frequency: str,
        check_in_minutes: float,
        do_not_disturb_minutes: float,
        remind_later_minutes: float,
    ) -> None:
        """Phase 5C.1: apply the user's check-in preferences (from the config)."""
        self.set_frequency(frequency)
        self.config = replace(
            self.config,
            check_in_after=check_in_minutes * 60.0,
            do_not_disturb=do_not_disturb_minutes * 60.0,
            remind_later=remind_later_minutes * 60.0,
        )

    def do_not_disturb_left(self, now: float) -> float:
        """Seconds of "don't disturb" left (0 when off)."""
        if self._dnd_until is None:
            return 0.0
        return max(0.0, self._dnd_until - now)

    def start_do_not_disturb(self, now: float) -> None:
        """Quiet for ``do_not_disturb``, from a reply or from the menu: every
        pending request, reminder and follow-up goes."""
        self._dnd_until = now + self.config.do_not_disturb
        self.drop_asked("don't disturb")
        for pending in self.interactions.undelivered():
            self._close(pending, _CANCELLED, now, "don't disturb")
        self._pacing_changed()

    def end_do_not_disturb(self) -> None:
        self._dnd_until = None
        self._pacing_changed()

    # -- Milestone 1: pacing that survives a restart ------------------------------

    def pacing(self, now: float, wall: float) -> Pacing:
        """What must outlive a restart, in wall-clock time (``time.time()``):
        when Don't disturb ends, and when the latest unsolicited bubbles of
        the last hour were shown. Times only: no topic, kind or words.
        ``now`` is the monotonic clock and ``wall`` the wall clock, read
        together."""
        recent = sorted(t for t in self._shown_times if now - t < HOUR)[-MAX_SHOWN:]
        dnd = self.do_not_disturb_left(now)
        return Pacing(
            quiet_until=wall + dnd if dnd > 0 else None,
            shown=tuple(wall - (now - t) for t in recent),
        )

    def restore_pacing(self, pacing: Pacing, now: float, wall: float) -> None:
        """Seed the policy from ``pacing`` (``PacingStore.load``) after a start.
        Don't disturb comes back for the time it has left, never more than its
        own setting; each bubble shown within the last hour counts in the
        mode's gap and cap again. A time ahead of the wall clock (the clock
        was set back) counts as just now: quieter, never chattier."""
        left = (pacing.quiet_until - wall) if pacing.quiet_until is not None else 0.0
        if math.isfinite(left) and left > 0:
            until = now + min(left, self.config.do_not_disturb)
            if self._dnd_until is None or until > self._dnd_until:
                self._dnd_until = until
        known = set(self._shown_times)
        for t in pacing.shown:
            if not math.isfinite(t):
                continue
            age = max(0.0, wall - t)
            if age < HOUR and (now - age) not in known:
                self._shown_times.append(now - age)
                known.add(now - age)
        ordered = sorted(self._shown_times)
        self._shown_times.clear()
        self._shown_times.extend(ordered)
        self.engagement.reset_gap()  # the time before this start was not seen

    def _pacing_changed(self) -> None:
        callback = self.on_pacing_change
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:  # a failed save must never stop a decision
            log.warning("Could not save the pacing (%s)", type(exc).__name__)

    def set_camera_away(self, since: float | None) -> None:
        """Reliable camera observations have confirmed, without a break, that
        the user has been away since ``since``; or None: the camera has no
        such opinion."""
        if isinstance(since, bool):
            raise TypeError("set_camera_away takes the time the absence began, or None")
        self._camera_away_since = since

    @property
    def _camera_away(self) -> bool:
        return self._camera_away_since is not None

    def forget_camera_data(self, now: float, state: HumanState | None = None) -> None:
        """The camera ended: drop everything taken from it. ``state`` replaces
        the last human state (already without camera data), or None."""
        self._camera_away_since = None
        self._last_state = state
        self._absent_since, self._absence_credit = None, 0.0  # seen by the camera
        self._offered_until.pop("fatigue", None)
        if self._reminder is not None and self._reminder.episode[0] == "fatigue":
            self._drop_reminder("camera off")
        if self._reminders_used is not None and self._reminders_used[0][0] == "fatigue":
            self._reminders_used = None
        for req in (*self.interactions.undelivered(), *self.interactions.displayed()):
            if req.episode[0] == "fatigue":
                if req.status is InteractionOutcome.DISPLAYED:
                    self._withdrawn.append((req.id, "camera off"))
                self._close(req, _CANCELLED, now, "camera off")

    def withdrawals(self, now: float) -> list[tuple[int, str]]:
        """Offers on screen that must be taken down now, with a categorical
        reason each. They are already CANCELLED here, so a late click on one
        is neither an answer nor a dismissal and starts no snooze. A camera
        absence takes an offer down only once it has lasted
        ``camera_withdraw_after``, and gives back what the offer used up."""
        since = self._camera_away_since
        if since is not None and now - since >= self.config.camera_withdraw_after:
            for req in self.interactions.displayed():
                # A greeting asks nothing; a conversation is the user's own.
                # A follow-up was promised for this time, whoever is there.
                if (
                    req.kind not in (InteractionKind.GREET, InteractionKind.CONVERSATION)
                    and req.episode[0] != _FOLLOW_UP
                ):
                    self._close(req, _CANCELLED, now, _AWAY)
                    self._release(req)
                    self._withdrawn.append((req.id, _AWAY))
        found, self._withdrawn = self._withdrawn, []
        return found

    def _spend(self, req: InteractionRequest, spent: _Spent) -> None:
        """Note what issuing ``req`` used up. Entries of requests that ended
        any other way are dropped here, so this stays small."""
        for request_id in list(self._spent):
            known = self.interactions.get(request_id)
            if known is None or known.terminal:
                del self._spent[request_id]
        self._spent[req.id] = spent

    def _release(self, req: InteractionRequest) -> None:
        """A camera hold ended ``req``, not the user: give back what it used
        up, so the same offer is eligible again once the user is back."""
        spent = self._spent.pop(req.id, None)
        if spent is None:
            return
        key = self._offer_key(req)
        if spent.shown_at is not None and key is not None and self._unsolicited(req):
            # It was shown (and counted as started) and may be shown again:
            # the next time it is warranted it is a new opportunity.
            kind, episode = key
            if self._done.get((kind, episode[0])) == episode[1]:
                del self._done[kind, episode[0]]
                self.engagement.again(kind, episode)
        if spent.offered is not None:
            self._release_offer(spent.offered, req.episode[1])
        if spent.reminder is not None and self._reminder is None:
            self._reminder = spent.reminder  # already due: offered again on the return
        if spent.follow_up is not None and self._follow_up is None:
            self._follow_up = spent.follow_up
        if spent.mentioned and self._last_break_mention == spent.shown_at:
            self._last_break_mention = spent.mention_before  # the spacing it started
        if spent.shown_at is not None:
            if req.kind is InteractionKind.CHECK_IN and self._last_check_in == spent.shown_at:
                self._last_check_in = spent.cooldown_before
            elif req.kind is InteractionKind.SUGGEST_BREAK and self._last_break == spent.shown_at:
                self._last_break = spent.cooldown_before
        if spent.greet is not None:
            self._restore_return(spent.greet, req.episode[1])
        if spent.resumed is not None and self._resumed is None:
            self._resumed = spent.resumed  # still within its window, or dropped

    def _release_offer(self, offered: tuple[str, float | None], episode: float) -> None:
        """Make an offer that was taken down eligible again for ``episode``."""
        kind, before = offered
        if self._offered_until.get(kind) == episode:
            if before is None:
                del self._offered_until[kind]
            else:
                self._offered_until[kind] = before

    def _restore_return(self, r: _Return, episode: float) -> None:
        """A greeting for ``episode`` was given back: that return is still to
        be greeted. Anything newer the policy has seen since is kept."""
        if self._greeted_absence == episode:
            self._greeted_absence = r.greeted
        if self._absent_since is None and r.absent_since is not None:
            self._absent_since, self._absence_credit = r.absent_since, r.absence_credit
        if self._unavailable_since is None and r.unavailable_since is not None:
            self._unavailable_since = r.unavailable_since
            self._unavailable_credit = r.unavailable_credit

    def _blocked(self, now: float) -> str | None:  # noqa: PLR0911 (rule list)
        if self._camera_away:
            return _AWAY
        if self.quiet:
            return "quiet mode"
        if self._paused:
            return "app paused"
        if self._hidden:
            return "app hidden"
        if self.do_not_disturb_left(now) > 0:
            return "don't disturb"
        if self.in_conversation(now):
            return _CONVERSING
        return self._front_silence()

    def _scaled(self, seconds: float) -> float:
        return seconds * FREQUENCY_SCALE[self.config.frequency]

    # -- delivery acknowledgement -------------------------------------------

    def acknowledge(
        self, request_id: int, outcome: InteractionOutcome, now: float, detail: str = ""
    ) -> bool:
        """The character reports what happened to a request. Returns True if
        the outcome was applied; duplicates, outcomes that do not fit the
        request's status, unknown and finished requests are ignored."""
        if outcome not in CHARACTER_OUTCOMES:
            return False
        req = self.interactions.record(request_id, outcome, now, detail)
        if req is None:
            return False
        self._track_bubble(req, outcome, now)
        if outcome is InteractionOutcome.DISPLAYED:
            self._displayed(req, now)
        elif outcome is InteractionOutcome.DISMISSED:
            # Closing a break offer (or a moment line suggesting a break)
            # means "not now" to breaks. Closing a check-in or another context
            # bubble is not an answer: the cooldown already runs, and only the
            # topic's own bounded hold may follow (``_learn``).
            if self._breaky(req):
                self.dismiss(now)
                self._break_ignored = False
            self._outcome(req, Outcome.DISMISSED, now)
        elif outcome is InteractionOutcome.COMPLETED:
            topic = _topic_of(req)
            if topic is not None and topic not in _ASKS_NOTHING:
                self._outcome(req, Outcome.IGNORED, now)  # timed out unanswered
                if self._breaky(req):
                    self._break_ignored = True  # the next break mention waits longer
        elif outcome is InteractionOutcome.REJECTED and req.kind is InteractionKind.CONVERSATION:
            # A click is answered now or not at all: never retried later.
            self.interactions.record(request_id, _CANCELLED, now, "character busy")
        elif outcome is InteractionOutcome.REJECTED and not self._requested(req):
            if req.attempts >= self.config.delivery_attempts:
                self.interactions.record(
                    request_id, InteractionOutcome.EXPIRED, now, "retry budget used up"
                )
                self._unshown(req, "retry budget used up")
            elif now >= req.expires_at:
                self.interactions.record(request_id, InteractionOutcome.EXPIRED, now, "too late")
                self._unshown(req, "too late")
        return True

    def _displayed(self, req: InteractionRequest, now: float) -> None:
        """Delivered: the cooldown starts now, at presentation, and an
        unsolicited bubble counts in the mode's gate."""
        self._log_shown(req, now)
        before: float | None = None
        if req.kind is InteractionKind.GREET:
            before, self._last_greet = self._last_greet, now
        elif req.kind is InteractionKind.CHECK_IN:
            before, self._last_check_in = self._last_check_in, now
        elif req.kind is InteractionKind.SUGGEST_BREAK:
            before, self._last_break = self._last_break, now
        elif req.kind is InteractionKind.CONTEXT:
            self._last_context = now
            self._moment_shown(req)
            self._companion_displayed(req)
            if req.episode[0] == _WATCHING:
                self._last_watch = now
        if req.kind is not InteractionKind.CONVERSATION:
            self._wait_again()  # a bubble of hers: no earlier wait counts after it
        mention_before = self._last_break_mention
        breaky = self._breaky(req)
        if breaky:
            self._last_break_mention = now  # the shared break spacing
        if self._unsolicited(req):
            self._shown_times.append(now)  # the gate: never given back
            self.engagement.started(req.topic or req.kind.value, now)
            key = self._offer_key(req)
            if key is not None:
                self._settle(key, None)  # started
            self._pacing_changed()
        elif self._requested(req):
            self._requested_shown = now  # not counted, but the gap starts
        spent = self._spent.get(req.id)
        if spent is not None:
            self._spent[req.id] = replace(
                spent,
                shown_at=now,
                cooldown_before=before,
                mentioned=breaky,
                mention_before=mention_before,
            )

    def _track_bubble(
        self, req: InteractionRequest, outcome: InteractionOutcome, now: float
    ) -> None:
        """On screen, or just closed: the spacing between kinds runs from the
        close (``_held_for_others``)."""
        last = self._last_bubble
        if outcome is InteractionOutcome.DISPLAYED:
            self._last_bubble = _Bubble(req.id, req.kind, now)
        elif req.terminal and last is not None and last.request_id == req.id:
            self._last_bubble = replace(last, ended=now)
            greeted = req.kind is InteractionKind.GREET
            self._words_until = now + (_WORDS_AFTER_LONG if greeted else _WORDS_AFTER)

    # -- Milestone 1: outcomes and learning ---------------------------------------

    def _moment_shown(self, req: InteractionRequest) -> None:
        """A context moment's bubble is on screen: that moment is used."""
        ctx = self._contexts.get(req.id)
        if ctx is None or ctx.candidate is None:
            return
        c = ctx.candidate
        key = (c.moment, c.episode)
        self._moments_offered.append(key)
        self._seen.pop(key, None)  # started: no longer open
        lost = self._lost.pop(key, None)
        if lost is not None:  # it had gone and is said after all: not a miss
            self.engagement.unmiss(key[0].value, lost)
        if self.mark_offered is not None:
            self.mark_offered(c)

    def _outcome(self, req: InteractionRequest, outcome: Outcome, now: float) -> None:
        """An offer ended ``outcome`` without a reply (closed or ignored):
        to the opt-in store, and to the topic's bounded hold."""
        topic = _topic_of(req)
        self._note_refusal(topic, outcome)
        if topic is None or req.kind is InteractionKind.CONVERSATION:
            return
        if outcome is Outcome.IGNORED and req.episode[0] == _FOLLOW_UP:
            return  # it came on time, whether or not anyone was looking: no "no"
        if topic is Topic.COMPANION_WATCHING and outcome is Outcome.DISMISSED:
            self._watch_over()
        # During a pause an unanswered bubble is weak evidence (nobody may be
        # looking): it never counts toward the topic's hold.
        if not (outcome is Outcome.IGNORED and topic in PAUSE_TOPICS):
            self._learn(topic, outcome, now)
        if topic is Topic.COMPANION_NUDGE:
            # The nag's own spacing; the break offers' is left alone. Closed:
            # "not now" to the nag. Left unanswered: the next waits twice as long.
            if outcome is Outcome.DISMISSED:
                self._nudge_wait(now + self.config.dismiss_snooze)
            elif req.displayed_at is not None:
                self._nudge_wait(req.displayed_at + 2.0 * self.config.break_spacing)
        sink = self.feedback_sink
        if isinstance(sink, OutcomeSink):
            sink.record_outcome(topic, outcome)

    def _note_refusal(self, topic: Topic | None, outcome: Outcome | None) -> None:
        """Whether ``topic`` was turned down this session ("Not now", closed or
        left unanswered): from then on its bubbles offer a lasting silencer
        where "Not now" was (``offerable``), until it gets a real answer. An
        unanswered bubble during a pause is no refusal: nobody may be there."""
        if topic is None or outcome is None:
            return
        if outcome in (Outcome.ACCEPTED, Outcome.SNOOZED):
            self._turned_down.discard(topic)
        elif not (outcome is Outcome.IGNORED and topic in PAUSE_TOPICS):
            self._turned_down.add(topic)

    def _learn(self, topic: Topic, outcome: Outcome, now: float) -> None:
        """Accepted or snoozed: a moment topic's weight rises (it only orders
        candidates). Declined, dismissed or ignored twice in a row: the topic
        is held for ``topic_hold``, then recovers fully. Nothing changes any
        gap or cap. A companion topic's outcome moves the curiosity pacing
        instead (``curiosity_factor``)."""
        engaged = outcome in (Outcome.ACCEPTED, Outcome.SNOOZED)
        if engaged:
            self._curiosity_ignored = 0  # an engaged reply to any bubble
        if topic in COMPANION_TOPICS:
            # Milestone 1.1: the curiosity pacing takes the place of the hold
            # (see the module docstring). Only an explicit no, twice in a row
            # to one topic, holds that topic.
            self._curiosity_engaged = engaged
            if engaged:
                self._streak.pop(topic, None)
                return
            self._curiosity_ignored = min(self._curiosity_ignored + 1, _MOST_IGNORES)
            if outcome is not Outcome.DECLINED:
                return
        elif topic not in _LEARNED:
            return
        elif engaged:
            self._streak.pop(topic, None)
            if topic in MOMENT_TOPICS:
                self._positive[topic] = min(self._positive.get(topic, 0) + 1, WEIGHT_COUNTS)
            return
        streak = self._streak.get(topic, 0) + 1
        if streak >= 2:
            self._topic_hold[topic] = now + self.config.topic_hold
            streak = 0
        self._streak[topic] = streak

    def _already_offered(self, episode: tuple[str, float]) -> bool:
        kind, start = episode
        last = self._offered_until.get(kind)
        return last is not None and start <= last

    def offered_episodes(self) -> dict[str, float]:
        """Per episode kind, the start of the latest break episode offered."""
        return dict(self._offered_until)

    def _pending(self, kind: InteractionKind) -> InteractionRequest | None:
        found = self.interactions.undelivered(kind)
        return found[-1] if found else None

    def _close(
        self,
        req: InteractionRequest,
        outcome: InteractionOutcome,
        now: float,
        why: str,
        *,
        given_back: bool = False,
    ) -> None:
        """The policy ends a request itself. One that was on screen (taken
        down by ``withdrawals`` or ``forget_camera_data``) closes now for the
        spacing: the character's later acknowledgement of it is ignored, the
        request being finished already. One never shown starts no gap.
        ``given_back``: the caller releases it (``_release``), so it is not a
        missed opportunity."""
        closed = self.interactions.record(req.id, outcome, now, why)
        if closed is not None:
            self._track_bubble(closed, outcome, now)
            if req.undelivered:
                self._unshown(req, why, given_back=given_back)
                if self._requested(req) and not given_back and why not in _USERS_WISH:
                    log.info("%s dropped: %s", _asked_name(req.kind), why)
        if req.kind is InteractionKind.GREET:
            self._greet_trigger = None

    def _unshown(self, req: InteractionRequest, why: str, *, given_back: bool = False) -> None:
        """A request ended without ever being shown, for the counters. A
        moment is only noted: it may still be said while it is on offer, and
        counts as missed once it is gone (``_track_moments``). A greeting,
        check-in or break offer is missed unless it was given back. Nothing
        for a conversation or a bubble the user asked for."""
        if not self._unsolicited(req):
            return
        if req.kind is InteractionKind.CONTEXT:
            ctx = self._contexts.get(req.id)
            if ctx is not None and ctx.candidate is not None:
                self._note((ctx.candidate,), why)
        elif not given_back and (key := self._offer_key(req)) is not None:
            self._settle(key, why)  # spoken for: it will not be said

    # -- Milestone 1.1: the counters add up --------------------------------------
    #
    # Per kind, opportunities = started + missed + still open, at all times.
    # A moment is open while it is in ``_seen``; a greeting, check-in or break
    # offer while it is in ``_open``. One that is no longer reported is
    # counted as missed for the latest reason it was held back and kept in
    # ``_lost`` / ``_gone``; if it is reported again the miss is taken back
    # and it is open again. Started, or missed with its episode spoken for,
    # it is settled for good.

    @staticmethod
    def _offer_key(req: InteractionRequest) -> tuple[str, tuple[str, float]] | None:
        """What this request is counted as (None: a moment, counted by its
        own kind, or nothing at all)."""
        kind = _WATCHING if req.episode[0] == _WATCHING else _OPPORTUNITY.get(req.kind)
        return None if kind is None else (kind, req.episode)

    def _opportunity(self, kind: str, episode: tuple[str, float], now: float) -> None:
        """A greeting, check-in or break offer is warranted on this decision
        (before any rule that may hold it back)."""
        key = (kind, episode)
        self._live.add(key)
        if key in self._open or self._done.get((kind, episode[0])) == episode[1]:
            return  # known already: open, or settled for good
        lost = self._gone.pop(key, None)
        if lost is not None:
            self.engagement.unmiss(kind, lost)  # back after all
        else:
            self.engagement.opportunity(kind, episode, now)
        self._open[key] = _GONE

    def _held(self, kind: str, episode: tuple[str, float], why: str) -> None:
        """Keep the latest reason an open opportunity was not started (a
        note that is not a hold, such as a request on its way, is not one)."""
        if (kind, episode) in self._open and not any(mark in why for mark in _NOT_A_HOLD):
            self._open[kind, episode] = why

    def _settle(self, key: tuple[str, tuple[str, float]], missed: str | None) -> None:
        """The opportunity ``key`` is over for good: started (None), or
        missed for the reason ``missed``."""
        kind, episode = key
        if self._done.get((kind, episode[0])) == episode[1]:
            return
        self._open.pop(key, None)
        lost = self._gone.pop(key, None)
        if lost is not None:
            self.engagement.unmiss(kind, lost)
        if missed is not None:
            self.engagement.missed(kind, missed)
        self._done[kind, episode[0]] = episode[1]

    def _lose(self, key: tuple[Moment, float], why: str) -> None:
        """A moment that was open is no longer on offer: missed, for now."""
        if key in self._lost:
            return
        while len(self._lost) >= EPISODES_KEPT:
            self._lost.popitem(last=False)
        self._lost[key] = why
        self.engagement.missed(key[0].value, why)

    def _sweep(self) -> None:
        """At the end of a decision: an open greeting, check-in or break
        offer that was not reported on it, and has no request on its way to
        the screen, is missed for now."""
        if not self._open:
            return
        pending = {self._offer_key(req) for req in self.interactions.undelivered()}
        for key in [k for k in self._open if k not in self._live and k not in pending]:
            why = self._open.pop(key)
            while len(self._gone) >= EPISODES_KEPT:
                self._gone.popitem(last=False)
            self._gone[key] = why
            self.engagement.missed(key[0], why)

    def open_opportunities(self) -> dict[str, int]:
        """How many opportunities of each kind are neither started nor
        missed yet. With the counters: detected = started + missed + open."""
        found: dict[str, int] = {}
        for moment, _episode in self._seen:
            found[moment.value] = found.get(moment.value, 0) + 1
        for kind, _key in self._open:
            found[kind] = found.get(kind, 0) + 1
        return found

    def _note(self, candidates: Iterable[MomentCandidate], why: str) -> None:
        """Keep the latest reason these moments were not said."""
        for c in candidates:
            seen = self._seen.get((c.moment, c.episode))
            if seen is not None:
                seen.why = why

    def _track_moments(self, now: float) -> None:
        """Keep ``_seen`` to the moments on offer now that have not been
        said. A new one is an opportunity; one that is gone without a bubble
        is missed, for the latest reason it was held back. If the same
        episode comes back, that miss is taken back: it is open again, and
        ends started or missed, never both."""
        offered = set(self._moments_offered)
        current = [key for c in self._moments if (key := (c.moment, c.episode)) not in offered]
        for key in [k for k in self._seen if k not in current]:
            seen = self._seen.pop(key)
            if key not in offered:
                self._lose(key, seen.why)
        for key in current:
            if key not in self._seen:
                self._seen[key] = _Seen()
                lost = self._lost.pop(key, None)
                if lost is not None:
                    self.engagement.unmiss(key[0].value, lost)  # back after all
                else:
                    self.engagement.opportunity(key[0].value, key[1], now)

    def _maintain_requests(  # noqa: PLR0912 (rule list)
        self, s: HumanState, presence: str, computer: str
    ) -> None:
        """Expire or cancel undelivered requests whose moment has passed."""
        now = s.timestamp
        for req in self.interactions.displayed():
            # A conversation whose end was never reported is over.
            shown = req.displayed_at if req.displayed_at is not None else now
            if req.kind is InteractionKind.CONVERSATION and now - shown >= _MAX_ON_SCREEN:
                self._close(req, InteractionOutcome.COMPLETED, now, "end never reported")
        for req in self.interactions.undelivered():
            silence = self._front_silence()
            if self._requested(req):
                # The user asked for it: never lost to a bad moment, only kept.
                why = self._asked_held(req.kind, now)
                if why is None and now >= req.expires_at:
                    why = "not shown in time"
                if why is not None:
                    self._close(req, _CANCELLED, now, why, given_back=True)
                    self._release(req)
            elif now >= req.expires_at:
                self._close(req, InteractionOutcome.EXPIRED, now, "not shown in time")
            elif req.kind is InteractionKind.CONVERSATION:
                if self._paused or self._hidden:
                    self._close(req, _CANCELLED, now, "app paused or hidden")
            elif self._camera_away:  # never held over: given back, offered on the return
                self._close(req, InteractionOutcome.CANCELLED, now, _AWAY, given_back=True)
                self._release(req)
            elif self.quiet:
                self._close(req, InteractionOutcome.CANCELLED, now, "quiet mode")
            elif self.do_not_disturb_left(now) > 0:
                self._close(req, InteractionOutcome.CANCELLED, now, "don't disturb")
            elif silence is not None or self.in_conversation(now):
                # Not the user's answer to this request: given back.
                self._close(req, _CANCELLED, now, silence or _TALKING, given_back=True)
                self._release(req)
            elif req.kind is InteractionKind.CONTEXT:
                why = self._context_invalid(req, s, presence, computer)
                if why is not None:
                    self._close(req, _CANCELLED, now, why)
            elif req.kind is InteractionKind.CHECK_IN:
                why = self._check_in_invalid(req, s, presence, computer)
                if why is not None:
                    self._close(req, InteractionOutcome.CANCELLED, now, why)
            elif req.kind is InteractionKind.GREET:
                if (
                    presence != PresenceState.PRESENT.value
                    or computer == ComputerState.LOCKED.value
                ):
                    self._close(req, InteractionOutcome.CANCELLED, now, "user no longer back")
            elif self._snoozed_until is not None and now < self._snoozed_until:
                self._close(req, InteractionOutcome.CANCELLED, now, "break offers dismissed")
            elif (
                presence != PresenceState.PRESENT.value
                or s.activity.state != ActivityState.ACTIVE.value
            ):
                self._close(req, InteractionOutcome.CANCELLED, now, "user no longer active")
            elif self._break_reason(s)[1] != req.episode:
                self._close(req, InteractionOutcome.CANCELLED, now, "break episode over")

    def _retry(  # noqa: PLR0911 (rule list)
        self,
        kind: InteractionKind,
        now: float,
        blocked: str | None,
        suppressed: list[str],
        state: HumanState | None = None,
    ) -> InteractionRequest | None:
        """Issue a pending, rejected request again if the rules allow it now.
        With ``state``, it also waits for the spacing after other bubbles
        (``_held_for_others``)."""
        req = self._pending(kind)
        if req is None or self._requested(req):  # ``_asked_step`` has those
            return None
        name = _NAMES[kind]
        if req.status is not InteractionOutcome.REJECTED:
            suppressed.append(f"{name}: request #{req.id} awaiting delivery")
            return None
        if blocked:
            suppressed.append(f"{name}: retry held, {blocked}")
            return None
        if self._unsolicited(req) and self._gate(now):
            suppressed.append(f"{name}: retry held, {self._gate_note(now)}")
            return None
        wait = req.last_attempt_at + self.config.retry_interval - now
        if wait > 0:
            suppressed.append(f"{name}: character busy, retry in {wait:.0f} s")
            return None
        if state is not None and (why := self._held_for_others(kind, state)) is not None:
            suppressed.append(f"{name}: retry held, {why}")
            return None
        if self._unsolicited(req) and self._stated_hold(_topic_of(req), now):
            suppressed.append(f"{name}: retry held, {_STATED}")
            return None
        return self.interactions.retry(req.id, now)

    # -- bookkeeping -------------------------------------------------------

    def note_sleep(self, now: float, seconds: float, *, counted: bool = False) -> None:
        """The computer slept. Python's monotonic clock may not have counted
        that time, so it is credited to the current computer-unavailable
        episode explicitly. A sleep is not evidence that the user left.
        What the user asked for in ten minutes comes ten minutes later by
        the clock on the wall, so its time is brought forward by the sleep,
        unless the monotonic clock ran through it (``counted``)."""
        if self._unavailable_since is None:
            self._unavailable_since = now
        self._unavailable_credit += seconds
        self._session_start = None  # a sleep is a break
        passed = 0.0 if counted else seconds
        if self._follow_up is not None:
            self._follow_up = replace(self._follow_up, due=self._follow_up.due - passed)
        if self._reminder is not None:
            self._reminder = replace(self._reminder, due=self._reminder.due - passed)
            if seconds >= self.config.break_resets_session:
                self._drop_reminder("a break was taken")
        self.engagement.reset_gap()  # the time asleep is not a gap between her bubbles

    def session_seconds(self, now: float) -> float:
        if self._session_start is None:
            return 0.0
        if (
            self._inactive_since is not None
            and now - self._inactive_since >= self.config.break_resets_session
        ):
            return 0.0  # the current pause already counts as a break
        return now - self._session_start

    def cooldowns(self, now: float) -> dict[str, float]:
        c = self.config
        out = {}
        for name, last, length in (
            ("greet", self._last_greet, c.greet_cooldown),
            ("break", self._last_break, c.break_cooldown),
            ("check_in", self._last_check_in, c.check_in_cooldown),
        ):
            scaled = self._scaled(length)
            if last is not None and now - last < scaled:
                out[name] = round(scaled - (now - last), 1)
        if self._snoozed_until is not None and now < self._snoozed_until:
            out["dismissed"] = round(self._snoozed_until - now, 1)
        spacing = self._break_spacing_left(now)
        if spacing > 0:
            out["break_spacing"] = round(spacing, 1)
        dnd = self.do_not_disturb_left(now)
        if dnd > 0:
            out["do_not_disturb"] = round(dnd, 1)
        if self._reminder is not None:
            out["reminder"] = round(max(0.0, self._reminder.due - now), 1)
        gap = self._gap_left(None, now)
        if gap > 0:
            out["bubble_gap"] = round(gap, 1)  # for bubbles of another kind
        limit = self.gate_wait(now)
        if limit > 0:
            out["interaction_limit"] = round(limit, 1)  # the mode's gap or cap
        if self._follow_up is not None:
            out["follow_up"] = round(max(0.0, self._follow_up.due - now), 1)
        for topic in list(self._topic_hold):
            held = self.topic_held(topic, now)
            if held > 0:
                out[f"held:{topic.value}"] = round(held, 1)
        out.update(self._curiosity_cooldown(now))
        return out

    def _curiosity_cooldown(self, now: float) -> dict[str, float]:
        """The curiosity pacing left, for ``cooldowns``: only while that
        moment is on offer, so nothing shows with App Awareness off."""
        if not any(c.moment is Moment.CURIOSITY for c in self._moments):
            return {}
        paced = self.curiosity_wait(now)
        return {"curiosity": round(paced, 1)} if paced else {}

    def _track_session(self, s: HumanState) -> None:
        now = s.timestamp
        engaged = (
            s.activity.state == ActivityState.ACTIVE.value
            and s.presence.state != PresenceState.ABSENT.value
        )
        if engaged:
            if self._inactive_since is not None:
                gap = now - self._inactive_since
                if gap >= self.config.break_resets_session:
                    self._session_start = None  # that pause was a real break
                if gap >= self.config.extended_inactivity:
                    self._resumed = (self._inactive_since, gap, now)  # Phase 5C.1
                self._inactive_since = None
            if self._session_start is None:
                self._session_start = now
        elif self._inactive_since is None:
            self._inactive_since = now

    # -- decision ----------------------------------------------------------

    def decide(self, s: HumanState) -> BehaviourDecision:  # noqa: PLR0911, PLR0912, PLR0915 (flat rule list)
        """What to do now. Call ``set_context`` first when awareness is on:
        the moments and front app it gives are used here."""
        now = s.timestamp
        if self._gate_from is None and self.config.startup_hold:
            self._gate_from = now  # nothing unsolicited within the mode's gap of a start
        self._last_state = s
        self._live.clear()
        self._mic_in_use = s.mic_in_use is True
        if self._front_silence() is not None:
            self._front_silent_at = now  # the curiosity pacing counts from here
        self._track_session(s)
        self._track_watching(s)
        presence = s.presence.state
        if presence == PresenceState.ABSENT.value and self._absent_since is None:
            self._absent_since = s.presence.since
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        if computer == ComputerState.LOCKED.value and self._unavailable_since is None:
            assert s.computer is not None
            self._unavailable_since = s.computer.since
        suppressed: list[str] = []
        cooldowns = self.cooldowns(now)
        blocked = self._blocked(now)
        if (
            blocked not in (None, _CONVERSING)
            or self._front_silence() is not None
            or computer == ComputerState.LOCKED.value
        ):
            self._wait_again()  # a silence: no moment is waiting for a break point
        self._maintain_requests(s, presence, computer)
        self._track_moments(now)
        if self._resumed is not None and now - self._resumed[2] > self.config.resumed_window:
            self._resumed = None

        # 0. What the user asked for comes when it is due, before anything of
        #    hers: a bubble of her own on its way gives way to it.
        asked = self._asked_step(s, suppressed)
        if asked is not None:
            follow = asked.kind is InteractionKind.CONTEXT
            return self._request(
                DecisionKind.CONTEXT if follow else DecisionKind.SUGGEST_BREAK,
                asked,
                now,
                suppressed,
                detail=self._ctx_detail(asked) if follow else self._break_detail(s),
            )

        # 1. Greeting after a confirmed return. An UNKNOWN stretch in between
        #    does not end an episode; the user must be PRESENT again, and for a
        #    resumed session the computer must be available again.
        #    While the camera sees nobody the return is left for later, not used.
        kept, resumed = self._return_kept(), self._resumed
        greet = self._greeting(s, presence, computer, suppressed, consume=not self._camera_away)
        if greet is not None:
            if not self._camera_away:
                self._resumed = None  # one hello per return: the greeting covers it
            trigger, gap, episode = greet
            topic = (
                Topic.GREET_RETURN if trigger is GreetTrigger.VISUAL_RETURN else Topic.GREET_RESUMED
            )
            self._opportunity("greet", ("greet", episode), now)
            if self._greeted_absence == episode:
                suppressed.append("greet: already greeted for this return")
            elif (why := self._greet_held(s, presence, blocked, cooldowns, topic)) is not None:
                suppressed.append(f"greet: {why}")
                self._held("greet", ("greet", episode), why)
                if not self._camera_away:
                    self._settle(("greet", ("greet", episode)), why)  # this return is used up
            else:
                older = self._pending(InteractionKind.GREET)
                if older is not None:
                    self._close(older, InteractionOutcome.CANCELLED, now, "a newer return")
                self._greeted_absence = episode  # spoken for, delivered or not
                # How long is measured by the camera: for the diagnostics, not the log.
                what = (
                    "away"
                    if trigger is GreetTrigger.VISUAL_RETURN
                    else "with the computer locked or asleep"
                )
                req = self.interactions.issue(
                    InteractionKind.GREET,
                    f"user back after being {what}",
                    ("greet", episode),
                    now,
                    self.config.greet_request_ttl,
                    topic=topic.value,
                )
                self._greet_trigger = trigger
                self._spend(req, _Spent(greet=kept, resumed=resumed))
                return self._request(
                    DecisionKind.GREET,
                    req,
                    now,
                    suppressed,
                    trigger,
                    detail=f"gone for {gap / 60:.1f} min",
                )
        retry = self._retry(InteractionKind.GREET, now, blocked, suppressed, s)
        if retry is not None:
            return self._request(DecisionKind.GREET, retry, now, suppressed, self._greet_trigger)

        # 2. Quiet while idle or away. Milestone 1: one moment may be said in
        #    a pause, a pause after a long stretch, and nothing else.
        if presence == PresenceState.ABSENT.value or s.activity.state == ActivityState.IDLE.value:
            if presence != PresenceState.ABSENT.value:
                pause = self._context_step(s, presence, computer, blocked, suppressed, idle=True)
                if pause is not None:
                    return self._request(
                        DecisionKind.CONTEXT, pause, now, suppressed, detail=self._ctx_detail(pause)
                    )
                company = self._watch_step(s, presence, blocked, suppressed)
                if company is not None:
                    return self._request(DecisionKind.CONTEXT, company, now, suppressed)
            why = "user away" if presence == PresenceState.ABSENT.value else "user idle"
            return self._out(DecisionKind.STAY_QUIET, why, now, suppressed)
        if self._camera_away:
            return self._out(DecisionKind.STAY_QUIET, "user away (camera)", now, suppressed)

        # 3. Optional break suggestion on sustained evidence.
        reason, episode_key = self._break_reason(s)
        rem = self._reminder
        if reason is not None and episode_key is not None:
            self._opportunity("break", episode_key, now)
            noted = len(suppressed)
            held = self._held_for_others(InteractionKind.SUGGEST_BREAK, s)
            if self._pending(InteractionKind.SUGGEST_BREAK) is not None:
                retry = self._retry(InteractionKind.SUGGEST_BREAK, now, blocked, suppressed, s)
                if retry is not None:
                    detail = self._break_detail(s)
                    return self._request(
                        DecisionKind.SUGGEST_BREAK, retry, now, suppressed, detail=detail
                    )
            elif rem is not None:  # the user asked to be reminded: that one comes next
                suppressed.append(f"break: reminder in {max(0.0, rem.due - now):.0f} s")
            elif self._already_offered(episode_key):
                suppressed.append("break: already suggested for this episode")
            elif blocked:
                suppressed.append(f"break: {blocked}")
            elif "dismissed" in cooldowns:
                suppressed.append(f"break: dismissed, {cooldowns['dismissed']:.0f} s left")
            elif "break" in cooldowns:
                suppressed.append(f"break: cooldown {cooldowns['break']:.0f} s")
            elif "break_spacing" in cooldowns:
                left = cooldowns["break_spacing"]
                suppressed.append(f"break: spacing after a break mention, {left:.0f} s left")
            elif presence != PresenceState.PRESENT.value:
                suppressed.append("break: presence not confirmed")
            elif held is not None:
                # Delayed, not lost: the episode is not spoken for yet.
                suppressed.append(f"break: {held}")
            elif self._gate(now):
                # Delayed the same way.
                suppressed.append(f"break: {self._gate_note(now)}")
            elif self._stated_hold(_break_topic(episode_key), now):
                # Milestone 2, and the same again: nothing is spoken for.
                suppressed.append(f"break: {_STATED}")
            else:
                before = self._offered_until.get(episode_key[0])
                self._offered_until[episode_key[0]] = episode_key[1]  # spoken for
                self._yield_to_break(now)
                topic = _break_topic(episode_key)
                req = self.interactions.issue(
                    InteractionKind.SUGGEST_BREAK,
                    reason,
                    episode_key,
                    now,
                    self.config.break_request_ttl,
                    topic=topic.value,
                )
                self._spend(req, _Spent(offered=(episode_key[0], before)))
                detail = self._break_detail(s)
                return self._request(
                    DecisionKind.SUGGEST_BREAK, req, now, suppressed, detail=detail
                )
            if len(suppressed) > noted:  # why it was not offered on this decision
                self._held("break", episode_key, suppressed[-1].removeprefix("break: "))

        # 4. Phase 5C.1: a check-in after sustained activity, or when input
        #    returns after a long quiet stretch.
        check = self._check_in(s, presence, blocked, cooldowns, suppressed)
        if check is not None:
            return self._request(
                DecisionKind.CHECK_IN, check, now, suppressed, detail=self._check_in_detail
            )

        # 5. Company at the first input after a while of watching, then
        #    (Milestone 1) a context moment from the working memory.
        company = self._watch_step(s, presence, blocked, suppressed)
        if company is not None:
            return self._request(DecisionKind.CONTEXT, company, now, suppressed)
        moment = self._context_step(s, presence, computer, blocked, suppressed, idle=False)
        if moment is not None:
            return self._request(
                DecisionKind.CONTEXT, moment, now, suppressed, detail=self._ctx_detail(moment)
            )
        if s.fatigue.state == FatigueEvidence.INSUFFICIENT.value:
            why = "nothing to do (fatigue evidence insufficient)"
        else:
            why = "nothing to do"
        return self._out(DecisionKind.NONE, why, now, suppressed)

    def _greet_held(  # noqa: PLR0911 (rule list)
        self,
        s: HumanState,
        presence: str,
        blocked: str | None,
        cooldowns: dict[str, float],
        topic: Topic,
    ) -> str | None:
        """Why a greeting that is warranted must not start now, or None."""
        now = s.timestamp
        if blocked:
            return blocked
        if "greet" in cooldowns:
            return f"cooldown {cooldowns['greet']:.0f} s"
        if (held := self._held_for_others(InteractionKind.GREET, s)) is not None:
            return held
        if self._gate(now):
            return self._gate_note(now)
        if self._stated_hold(topic, now):
            return _STATED
        if self._check_in_first(s, presence, blocked, cooldowns):
            # One bubble on a return, the higher one: like a greeting before
            # a break offer, this one is skipped, not moved.
            return "a check-in comes first"
        return None

    def _return_kept(self) -> _Return:
        return _Return(
            self._greeted_absence,
            self._absent_since,
            self._absence_credit,
            self._unavailable_since,
            self._unavailable_credit,
        )

    def _greeting(
        self,
        s: HumanState,
        presence: str,
        computer: str,
        suppressed: list[str],
        *,
        consume: bool = True,
    ) -> tuple[GreetTrigger, float, float] | None:
        """Ends any episode the user has just returned from (unless not
        ``consume``). Returns the trigger, gap and episode key if a greeting
        is warranted (before cooldowns)."""
        c = self.config
        if presence != PresenceState.PRESENT.value:
            return None
        candidates: list[tuple[GreetTrigger, float, float]] = []
        if self._absent_since is not None:
            gap = max(0.0, s.presence.since - self._absent_since) + self._absence_credit
            candidates.append((GreetTrigger.VISUAL_RETURN, gap, self._absent_since))
            if gap < c.min_absence:
                suppressed.append(f"greet: away only {gap:.0f} s")
            if consume:
                self._absent_since, self._absence_credit = None, 0.0
        if self._unavailable_since is not None and computer != ComputerState.LOCKED.value:
            back = s.computer.since if s.computer is not None else s.timestamp
            gap = max(0.0, back - self._unavailable_since) + self._unavailable_credit
            candidates.append((GreetTrigger.SESSION_RESUMED, gap, self._unavailable_since))
            if gap < c.min_session_gap:
                suppressed.append(f"greet: computer unavailable only {gap:.0f} s")
            if consume:
                self._unavailable_since, self._unavailable_credit = None, 0.0
        limits = {
            GreetTrigger.VISUAL_RETURN: c.min_absence,
            GreetTrigger.SESSION_RESUMED: c.min_session_gap,
        }
        good = [x for x in candidates if x[1] >= limits[x[0]]]
        if not good:
            return None
        # A visual return is the stronger evidence; one greeting covers both.
        good.sort(key=lambda x: x[0] is not GreetTrigger.VISUAL_RETURN)
        return good[0]

    def _break_detail(self, s: HumanState) -> str:
        """The evidence behind the current break reason, with its numbers.
        For the on-screen diagnostics only: never logged, never stored."""
        now = s.timestamp
        _reason, episode = self._break_reason(s)
        if episode is None:
            return ""
        if episode[0] == "fatigue":
            f = s.fatigue
            return f"fatigue evidence elevated for {(now - f.since) / 60:.0f} min: " + "; ".join(
                f.evidence
            )
        return f"active for {self.session_seconds(now) / 60:.0f} min without a break"

    def _break_reason(self, s: HumanState) -> tuple[str | None, tuple[str, float] | None]:
        """The categorical reason (safe to log) and episode key of a break
        offer warranted now; ``_break_detail`` has the evidence."""
        c = self.config
        now = s.timestamp
        f = s.fatigue
        if f.state == FatigueEvidence.ELEVATED.value and now - f.since >= c.fatigue_min_duration:
            return "fatigue evidence elevated", ("fatigue", f.since)
        session = self.session_seconds(now)
        if c.session_reminder and self._session_start is not None and session >= c.session_limit:
            return "active without a break", ("session", self._session_start)
        return None, None

    # -- Phase 5C.1: check-ins ----------------------------------------------

    def _check_in_candidate(
        self, s: HumanState
    ) -> tuple[Topic, tuple[str, float], str, str] | None:
        """The check-in warranted now, before any rule that may hold it back:
        its topic, episode, categorical reason and (diagnostics only) detail."""
        c = self.config
        now = s.timestamp
        if self._resumed is not None:
            start, gap, _ended = self._resumed
            return (
                Topic.CHECK_IN_RESUMED,
                ("resumed", start),
                "input again after a long stretch without any",
                f"input again after {gap / 60:.0f} min without any",
            )
        session = self.session_seconds(now)
        before_break = not c.session_reminder or session < c.session_limit
        if self._session_start is not None and session >= c.check_in_after and before_break:
            return (
                Topic.CHECK_IN_ACTIVE,
                ("check_in", self._session_start),
                "computer in continuous use",
                f"computer active for {session / 60:.0f} min",
            )
        return None

    def _check_in(
        self,
        s: HumanState,
        presence: str,
        blocked: str | None,
        cooldowns: dict[str, float],
        suppressed: list[str],
    ) -> InteractionRequest | None:
        now = s.timestamp
        name = _NAMES[InteractionKind.CHECK_IN]
        if self._pending(InteractionKind.CHECK_IN) is not None:
            return self._retry(InteractionKind.CHECK_IN, now, blocked, suppressed, s)
        found = self._check_in_candidate(s)
        if found is None:
            return None
        topic, episode, reason, detail = found
        self._opportunity("check_in", episode, now)
        resumed = self._resumed if topic is Topic.CHECK_IN_RESUMED else None
        if topic is Topic.CHECK_IN_RESUMED:
            self._resumed = None  # said or not, this return is handled now
        held = self._check_in_held(s, episode, presence, blocked, cooldowns)
        if held is not None:
            suppressed.append(f"{name}: {held}")
            self._held("check_in", episode, held)
            if topic is Topic.CHECK_IN_RESUMED:
                self._settle(("check_in", episode), held)  # not said: that return is over
            return None
        before = self._offered_until.get(episode[0])
        self._offered_until[episode[0]] = episode[1]  # spoken for
        self._check_in_detail = detail  # shown with this request's retries too
        req = self.interactions.issue(
            InteractionKind.CHECK_IN,
            reason,
            episode,
            now,
            self.config.check_in_request_ttl,
            topic=topic.value,
        )
        self._spend(req, _Spent(offered=(episode[0], before), resumed=resumed))
        return req

    def _check_in_held(  # noqa: PLR0911 (rule list)
        self,
        s: HumanState,
        episode: tuple[str, float],
        presence: str,
        blocked: str | None,
        cooldowns: dict[str, float],
    ) -> str | None:
        """Why a check-in for ``episode`` must not start now, or None."""
        if self.config.frequency == "off":
            return "check-ins off"
        if self._already_offered(episode):
            return "already checked in for this episode"
        if blocked:
            return blocked
        if "check_in" in cooldowns:
            return f"cooldown {cooldowns['check_in']:.0f} s"
        if self.topic_held(Topic.CHECK_IN_ACTIVE, s.timestamp) > 0 and episode[0] == "check_in":
            return "topic on hold after two unanswered check-ins"
        if presence != PresenceState.PRESENT.value:
            return "presence not confirmed"
        if s.activity.state != ActivityState.ACTIVE.value:
            return "computer not active"
        if (held := self._held_for_others(InteractionKind.CHECK_IN, s)) is not None:
            return held
        if self._gate(s.timestamp):
            return self._gate_note(s.timestamp)
        topic = Topic.CHECK_IN_ACTIVE if episode[0] == "check_in" else Topic.CHECK_IN_RESUMED
        return _STATED if self._stated_hold(topic, s.timestamp) else None

    def _check_in_first(
        self, s: HumanState, presence: str, blocked: str | None, cooldowns: dict[str, float]
    ) -> bool:
        """Whether a check-in is pending, or would start on this tick: a
        greeting then gives way to it (break offer, check-in, greeting)."""
        if self._pending(InteractionKind.CHECK_IN) is not None:
            return True
        found = self._check_in_candidate(s)
        if found is None or found[0] is not Topic.CHECK_IN_ACTIVE:
            return False
        return self._check_in_held(s, found[1], presence, blocked, cooldowns) is None

    def _check_in_invalid(
        self, req: InteractionRequest, s: HumanState, presence: str, computer: str
    ) -> str | None:
        """Why a check-in request no longer fits the moment, or None."""
        if self.config.frequency == "off":
            return "check-ins off"
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        if (
            presence != PresenceState.PRESENT.value
            or s.activity.state != ActivityState.ACTIVE.value
        ):
            return "user no longer active"
        if req.topic == Topic.CHECK_IN_ACTIVE.value and req.episode != (
            "check_in",
            self._session_start,
        ):
            return "session over"
        return None

    # -- spacing between bubbles of different kinds ---------------------------
    #
    # The rule (break offers first, then check-ins, then greetings):
    # 1. A bubble waits until ``bubble_gap`` (plus WORDS_LINGER) has passed
    #    since a shown bubble of another kind closed, however it closed (the
    #    character reported it, or the policy withdrew it: ``_close``); while
    #    that bubble is on screen the gap has not started. Measured from the
    #    close, not from when it was shown, so the user always has the full
    #    gap free of bubbles, however long the earlier one stayed up. A
    #    request that was never shown starts no gap.
    # 2. A check-in or greeting never starts while a break offer is pending,
    #    due, or foreseeably due before the check-in or greeting could be
    #    over and the gap passed (a session about to reach ``session_limit``,
    #    a "remind me later" about to come due, fatigue evidence about to
    #    count). Being that early, it is skipped, not moved.
    # 3. A break offer (a reminder too, and a retry) also waits for rule 1's
    #    gap after a shown bubble of another kind. It is only delayed, never
    #    lost: its episode is not spoken for until it is issued, so it is
    #    issued on the first tick after the gap, if its own rules still allow
    #    it, and revalidated as usual. When it is issued, an undelivered
    #    check-in or greeting gives way to it. Rule 2 means no check-in or
    #    greeting stands in front of a break offer that could be foreseen, so
    #    only one that could not (fatigue evidence that turns elevated right
    #    after a check-in) is delayed.
    # Bubbles of the same kind keep their own cooldowns.

    def _gap_left(self, kind: InteractionKind | None, now: float) -> float:
        """Seconds before a bubble of ``kind`` may follow the latest bubble of
        another kind (None: of any kind): ``bubble_gap`` after one of hers,
        ``after_conversation_gap`` after a conversation the user opened."""
        last = self._last_bubble
        if last is None or last.kind is kind:
            return 0.0
        # Milestone 1.1: the user's click has its own, shorter spacing, so a
        # conversation does not put off the bubbles she starts herself.
        if last.kind is InteractionKind.CONVERSATION:
            gap = self.config.after_conversation_gap
        else:
            gap = self.config.bubble_gap
        if gap <= 0:
            return 0.0
        end = last.ended if last.ended is not None else min(now, last.shown + _MAX_ON_SCREEN)
        return max(0.0, end + WORDS_LINGER + gap - now)

    def _break_ahead(self, s: HumanState, within: float) -> bool:
        """Whether a break offer is pending, or will be due within ``within``
        seconds as far as can be foreseen now (rule 2 above)."""
        due = self._break_due(s)
        return due is not None and due <= s.timestamp + within

    def _break_due(self, s: HumanState) -> float | None:
        """When the next break offer is due, as far as can be foreseen now:
        now or earlier when one is pending or overdue, None without one."""
        now = s.timestamp
        if self._pending(InteractionKind.SUGGEST_BREAK) is not None:
            return now
        c = self.config
        snoozed = self._snoozed_until or now
        cooled = now + self._break_spacing_left(now)
        if self._last_break is not None:
            cooled = max(cooled, self._last_break + self._scaled(c.break_cooldown))
        rem = self._reminder
        if rem is not None:
            return rem.due  # it does not wait for the cooldown
        due: list[float] = []
        f = s.fatigue
        if f.state == FatigueEvidence.ELEVATED.value and not self._already_offered(
            ("fatigue", f.since)
        ):
            due.append(f.since + c.fatigue_min_duration)
        start = self._session_start
        if (
            c.session_reminder
            and start is not None
            and self.session_seconds(now) > 0
            and not self._already_offered(("session", start))
        ):
            due.append(start + c.session_limit)
        return max(min(due), snoozed, cooled) if due else None

    def _held_for_others(self, kind: InteractionKind, s: HumanState) -> str | None:
        """Why a bubble of ``kind`` must not start now because of another kind
        of bubble, or None. Categorical text first; the seconds left are for
        the diagnostics panel only (``suppressed`` is never logged)."""
        c = self.config
        if kind is not InteractionKind.SUGGEST_BREAK:
            ttl = {
                InteractionKind.GREET: c.greet_request_ttl,
                InteractionKind.CONTEXT: c.context_request_ttl,
            }.get(kind, c.check_in_request_ttl)
            if self._break_ahead(s, c.bubble_gap + ttl + ON_SCREEN + WORDS_LINGER):
                return "a break offer comes first"
        left = self._gap_left(kind, s.timestamp)
        if left > 0:
            return f"spacing after another bubble, {left:.0f} s left"
        return None

    def _yield_to_break(self, now: float) -> None:
        """A break offer is being issued: an undelivered check-in or greeting
        gives way to it (rule 3)."""
        for req in self.interactions.undelivered():
            if req.kind not in (InteractionKind.SUGGEST_BREAK, InteractionKind.CONVERSATION):
                self._close(req, _CANCELLED, now, "a break offer comes first")

    # -- Phase 5C.1: revalidation and feedback --------------------------------

    def revalidate(self, request_id: int, now: float) -> str | None:
        """Check a request once more right before it is shown. Returns None if
        it may be shown; otherwise why not, and the request is closed
        (CANCELLED, or EXPIRED when too late) so it is never shown later."""
        req = self.interactions.get(request_id)
        if req is None or not req.undelivered:
            return "not pending"
        why = self._invalid(req, now)
        if why is not None:
            outcome = InteractionOutcome.EXPIRED if why == "too late" else _CANCELLED
            back = why in (_AWAY, _LIMIT, _STATED, _NO_RECALL) or self._requested(req)
            self._close(req, outcome, now, f"revalidated: {why}", given_back=back)
            if back:
                self._release(req)  # not the user's answer: given back
        return why

    def _invalid(self, req: InteractionRequest, now: float) -> str | None:  # noqa: PLR0911, PLR0912 (rule list)
        if req.kind is InteractionKind.CONVERSATION:
            # The user's own click: only a pause (or a hidden app) stops it.
            if self._paused:
                return "app paused"
            if self._hidden:
                return "app hidden"
            return "too late" if now >= req.expires_at else None
        if self._requested(req):
            return self._asked_held(req.kind, now)
        blocked = self._blocked(now)
        if blocked:
            return blocked
        if now >= req.expires_at:
            return "too late"
        if self._unsolicited(req) and self._gate(now):
            return _LIMIT
        if self._unsolicited(req) and self._stated_hold(_topic_of(req), now):
            return _STATED
        s = self._last_state
        if s is None:
            return None
        presence = s.presence.state
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        if req.kind is InteractionKind.CHECK_IN:
            return self._check_in_invalid(req, s, presence, computer)
        if req.kind is InteractionKind.CONTEXT:
            return self._context_invalid(req, s, presence, computer)
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        if presence != PresenceState.PRESENT.value:
            return "user not present"
        if req.kind is InteractionKind.SUGGEST_BREAK:
            if s.activity.state != ActivityState.ACTIVE.value:
                return "user no longer active"
            if self._break_reason(s)[1] != req.episode:
                return "break episode over"
        return None

    def reminders_left(self, request_id: int) -> int:
        """How many more "remind me later" re-offers this break episode allows."""
        req = self.interactions.get(request_id)
        if req is None or req.kind is not InteractionKind.SUGGEST_BREAK:
            return 0
        used = self._reminders_used
        count = used[1] if used is not None and used[0] == req.episode else 0
        return max(0, self.config.max_reminders - count)

    def accepts(self, request_id: int, reply: Reply) -> bool:
        """Whether ``feedback`` would take ``reply`` for this request now: it
        was shown, is not yet answered, and the reply fits its kind. Changes
        nothing, so the bubble can check before the character reacts."""
        req = self.interactions.get(request_id)
        if req is None or request_id in self._answered:
            return False
        if req.status not in (InteractionOutcome.DISPLAYED, InteractionOutcome.ANSWERED):
            return False
        if reply is Reply.QUIET_HERE and self.quiet_app_for(request_id) is None:
            return False
        if reply is Reply.NO_RECALL and not self._recall_can_stop():
            return False
        return reply in REPLIES_FOR.get(req.kind, frozenset())

    def follow_ups_left(self, request_id: int) -> int:
        """How many more "Remind me in a bit" this chain allows."""
        req = self.interactions.get(request_id)
        if req is None or req.kind not in (InteractionKind.CONTEXT, InteractionKind.CONVERSATION):
            return 0
        ctx = self._contexts.get(request_id)
        return max(0, self.config.max_reminders - (ctx.follow_ups if ctx is not None else 0))

    def offerable(self, request_id: int, replies: Iterable[Reply]) -> tuple[Reply, ...]:
        """The replies of a line that this request may offer now: its answers
        in order, then one way out, last, and never more than three in all.

        Each must fit the kind, and a promise must be one the policy can keep
        (a re-offer left, quiet not already on). Whichever way out the line
        lists, "Not now" is shown (a break offer's is ``Reply.SKIP``), and a
        lasting silencer only in its place, once the user turned the topic
        down this session (``_note_refusal``) and it can be kept."""
        req = self.interactions.get(request_id)
        if req is None:
            return ()
        allowed = REPLIES_FOR.get(req.kind, frozenset())
        silenced = self.quiet or self.do_not_disturb_left(self._now_or_zero()) > 0
        answers: list[Reply] = []
        leaves = False  # the line lists a way out
        for r in replies:
            if r not in allowed or r in answers:
                continue
            if r in WAYS_OUT:
                leaves = True
                continue
            if r is Reply.REMIND_LATER and self.reminders_left(request_id) < 1:
                continue
            if r is Reply.REMIND_IN_A_BIT and (silenced or self.follow_ups_left(request_id) < 1):
                continue
            answers.append(r)
        if not leaves:
            return tuple(answers[:_MOST_REPLIES])
        return (*answers[: _MOST_REPLIES - 1], self._way_out(req, silenced=silenced))

    def _way_out(self, req: InteractionRequest, *, silenced: bool) -> Reply:
        """The one way out a bubble for ``req`` shows now (``offerable``)."""
        topic = _topic_of(req)
        if topic in self._turned_down:
            can_keep = {
                Reply.DONT_DISTURB: not silenced,
                Reply.QUIET_HERE: self.quiet_app_for(req.id) is not None,
                Reply.NO_RECALL: topic is Topic.COMPANION_RECALL and self._recall_can_stop(),
            }
            for reply in silencers_for(topic):
                if reply in REPLIES_FOR[req.kind] and can_keep[reply]:
                    return reply
        return Reply.SKIP if req.kind is InteractionKind.SUGGEST_BREAK else Reply.NOT_NOW

    # -- Milestone 1: one spacing for everything break-themed -------------------

    def _breaky(self, req: InteractionRequest) -> bool:
        """A break offer, or a context bubble whose words suggest a break.
        Never the gentle nag: it is break-themed, but it neither starts nor
        doubles the break offers' spacing, and a "not now" to it is not a
        "not now" to them (``_nudge_until`` is its own)."""
        if req.kind is InteractionKind.SUGGEST_BREAK:
            return True
        if req.topic == Topic.COMPANION_NUDGE.value:
            return False
        ctx = self._contexts.get(req.id)
        return ctx is not None and ctx.break_line

    def _break_spacing_left(self, now: float) -> float:
        last = self._last_break_mention
        if last is None:
            return 0.0
        spacing = self.config.break_spacing * (2.0 if self._break_ignored else 1.0)
        return max(0.0, last + spacing - now)

    def break_mention_allowed(self, now: float) -> bool:
        """Whether a context bubble may suggest a break now (a break-themed
        line, ``Line.break_themed``). The same spacing as the break offers:
        break reminders on (``session_reminder``), none in the last
        ``break_spacing`` (twice that after one went unanswered), and none
        within ``dismiss_snooze`` of a "not now" to any of them."""
        if not self.config.session_reminder:
            return False
        if self._snoozed_until is not None and now < self._snoozed_until:
            return False
        return self._break_spacing_left(now) <= 0

    def note_break_mention(self, request_id: int) -> None:
        """The words chosen for this context request suggest a break: once it
        is shown it starts the shared break spacing, and a "not now" to it
        holds break offers too. Called before the bubble counts as shown.
        Nothing for the gentle nag, whose every line does: it has a spacing
        of its own and leaves the break offers' alone."""
        req = self.interactions.get(request_id)
        ctx = self._contexts.get(request_id)
        if req is None or ctx is None or req.kind is not InteractionKind.CONTEXT:
            return
        if req.topic == Topic.COMPANION_NUDGE.value:
            return
        self._contexts[request_id] = replace(ctx, break_line=True)
        if req.status is InteractionOutcome.DISPLAYED and req.displayed_at is not None:
            spent = self._spent.get(request_id)
            if spent is not None and not spent.mentioned:
                self._spent[request_id] = replace(
                    spent, mentioned=True, mention_before=self._last_break_mention
                )
            self._last_break_mention = req.displayed_at

    def feedback(self, request_id: int, reply: Reply, now: float) -> bool:  # noqa: PLR0912 (one branch per reply)
        """The user clicked ``reply`` on a request's bubble. Applies its
        session-only effect and passes it to the feedback sink. Returns False
        (and does nothing) unless ``accepts`` holds."""
        if not self.accepts(request_id, reply):
            return False
        req = self.interactions.get(request_id)
        assert req is not None
        self._answered.append(request_id)
        c = self.config
        if self._breaky(req):
            self._break_ignored = False  # answered: no longer an ignored mention
            if reply in (Reply.NOT_NOW, Reply.KEEP_GOING):
                self.dismiss(now)  # "not now" to breaks: every break mention waits
        elif req.topic == Topic.COMPANION_NUDGE.value and reply is Reply.NOT_NOW:
            self._nudge_wait(now + c.dismiss_snooze)  # "not now" to the nag, and only to it
        elif req.topic == Topic.COMPANION_WATCHING.value and reply is Reply.NOT_NOW:
            self._watch_over()
        if reply is Reply.TELL_JOKE:
            self._words_until = max(self._words_until, now + _WORDS_AFTER_LONG)  # to read it
        if reply is Reply.DONT_DISTURB:
            self.start_do_not_disturb(now)
        elif reply is Reply.QUIET_HERE:
            app = self.quiet_app_for(request_id)
            if app is not None:  # at once, for this session; the app saves the setting
                self._session_quiet.add(_key(app))
        elif reply is Reply.REMIND_IN_A_BIT:
            ctx = self._contexts.get(request_id)
            count = (ctx.follow_ups if ctx is not None else 0) + 1
            topic = _topic_of(req)
            if req.kind is InteractionKind.CONVERSATION or topic is None:
                topic = Topic.FOLLOW_UP
            if count <= c.max_reminders:
                app = ctx.app if ctx is not None else None
                self._follow_up = _FollowUp(topic, now + c.remind_later, count, app)
        elif reply is Reply.REMIND_LATER:
            left = self.reminders_left(request_id)
            if left > 0:
                count = c.max_reminders - left + 1
                self._reminders_used = (req.episode, count)
                self._reminder = _Reminder(req.episode, now + c.remind_later, count)
        elif reply is Reply.SKIP:
            # "Not now", exactly like closing the offer: the same snooze, and
            # no preference change (only the session's own state is touched).
            self.dismiss(now)
        elif reply is Reply.TAKE_BREAK:
            self._reminder = None
        outcome = OUTCOME_OF.get(reply)
        self._note_refusal(_topic_of(req), outcome)
        topic = _topic_of(req) if req.kind is not InteractionKind.CONVERSATION else None
        if outcome is not None and topic is not None:
            self._learn(topic, outcome, now)
        self.feedback_sink.record(FeedbackRecord(now, req.id, req.kind, req.topic, reply))
        return True

    # -- Milestone 1: the conversation after a click ------------------------------

    def start_conversation(self, now: float) -> BehaviourDecision | None:
        """The user clicked the character. Returns the conversation to show
        (DecisionKind.CONVERSATION, a request like any other), or None: the
        app is paused or hidden, or a conversation is already open (a double
        click, or clicks while it shows). Never held by the gate or counted in
        it; answered in quiet mode and Don't disturb, which stay on. A
        proactive bubble on screen ends INTERRUPTED (not a "not now", so no
        snooze); a pending one is cancelled and given back."""
        if self._paused or self._hidden or self.in_conversation(now):
            return None
        for req in self.interactions.displayed():
            self._close(req, InteractionOutcome.INTERRUPTED, now, _TALKING)
        for req in self.interactions.undelivered():
            self._close(req, _CANCELLED, now, _TALKING, given_back=True)
            self._release(req)
        self._curiosity_ignored = 0  # a click ends a row of ignored companion bubbles
        topic = self._chat_topic(now)
        app = self._front_app if _named(self._front_app) else None
        req = self.interactions.issue(
            InteractionKind.CONVERSATION,
            "user clicked",
            ("conversation", now),
            now,
            self.config.conversation_request_ttl,
            topic=topic.value,
        )
        self._keep_context(req, _Context(app=app))
        return BehaviourDecision(
            DecisionKind.CONVERSATION,
            req.reason,
            now,
            (),
            self.cooldowns(now),
            request_id=req.id,
            attempt=req.attempts,
            topic=topic,
        )

    def _chat_topic(self, now: float) -> Topic:
        """What the conversation is about: a pause, a long stretch, a switch
        just now, the camera seeing the user, or nothing notable."""
        s = self._last_state
        moments = {c.moment for c in self._moments}
        if (
            (s is not None and s.activity.state == ActivityState.IDLE.value)
            or self._resumed is not None
            or moments & {Moment.PAUSE_AFTER_STRETCH, Moment.SHORT_PAUSE, Moment.BACK_FROM_PAUSE}
        ):
            return Topic.CHAT_PAUSE
        if moments & {Moment.LONG_STRETCH, Moment.LONG_DAY} or (
            self.session_seconds(now) >= self.config.check_in_after
        ):
            return Topic.CHAT_STRETCH
        switched = self._switched_at
        if switched is not None and now - switched <= self.config.switched_recently:
            return Topic.CHAT_SWITCHED
        camera_sees = any(c.camera_present for c in self._moments) or (
            s is not None
            and s.sensors.camera is SensorStatus.AVAILABLE
            and s.presence.state == PresenceState.PRESENT.value
            and not self._camera_away
        )
        return Topic.CHAT_PRESENT if camera_sees else Topic.CHAT_PLAIN

    def _keep_context(self, req: InteractionRequest, ctx: _Context) -> None:
        """Note what ``req`` is about; entries of finished requests are dropped
        here, so this stays small."""
        for rid in list(self._contexts):
            known = self.interactions.get(rid)
            if known is None or (known.terminal and rid != req.id):
                del self._contexts[rid]
        self._contexts[req.id] = ctx

    # -- Milestone 1: context moments and follow-ups -------------------------------

    def _context_step(  # noqa: PLR0911 (rule list)
        self,
        s: HumanState,
        presence: str,
        computer: str,
        blocked: str | None,
        suppressed: list[str],
        *,
        idle: bool,
    ) -> InteractionRequest | None:
        """A pending context request's retry or a new context moment, if the
        rules allow it now. ``idle``: the computer is idle, and only a pause
        after a long stretch may be said."""
        now = s.timestamp
        if self._pending(InteractionKind.CONTEXT) is not None:
            return self._retry(InteractionKind.CONTEXT, now, blocked, suppressed, s)
        # A follow-up that is due, or nearly, comes before any moment of her
        # own. One that is still a while off does not keep her quiet until
        # then (Milestone 1.1): it used to, for its whole ten minutes.
        if self._follow_up_near(now):
            return None
        ready, whys = self._candidates(now, idle=idle)
        self._look_out(s, presence, computer, blocked, idle=idle)
        if not ready:
            if not idle:
                suppressed.extend(f"context: {why}" for why in whys)
            return None
        held = self._context_held(s, presence, computer, blocked, idle=idle)
        if held is not None:
            suppressed.append(f"context: {held}")
            self._note(ready, held)
            return None
        # Only a break point is missing now: the wait for a softer one starts
        # (again, after a silence or a bubble of hers: ``_wait_again``).
        for c in ready:
            seen = self._seen.get((c.moment, c.episode))
            if seen is not None and seen.ready_since is None:
                seen.ready_since = now
        found = [c for c in ready if self._breakpoint(c, now)]
        if not found:
            suppressed.append(f"context: {_NO_BREAKPOINT}")
            self._note(ready, _NO_BREAKPOINT)
            return None
        c = found[0]
        topic: Topic | None = MOMENT_TOPIC[c.moment]
        if c.moment is Moment.CURIOSITY:
            topic = self._companion_topic(c, now)
        if topic is None:  # ``_candidates`` lists it only with a topic that fits
            return None
        self._note(found[1:], "another moment came first")
        app = c.app if _named(c.app) else None
        req = self.interactions.issue(
            InteractionKind.CONTEXT,
            "a natural moment to talk",  # never which moment: that is about an app
            (f"moment:{c.moment.value}", c.episode),
            now,
            self.config.context_request_ttl,
            topic=topic.value,
        )
        self._keep_context(req, _Context(candidate=c, app=app))
        self._spend(req, _Spent())  # what its display uses up, for a give-back
        return req

    def _look_out(
        self, s: HumanState, presence: str, computer: str, blocked: str | None, *, idle: bool
    ) -> None:
        """Start the curiosity moment's wait for a softer break point while
        its pacing is in its last ``gentle_after`` seconds, so that the two
        run together: when the pacing ends she has already been waiting for
        a pause and takes the first small one, where otherwise steady typing
        would add minutes to every gap and she would speak less often than
        the mode's pace. Only while nothing else holds a context moment
        back; a silence or a bubble of hers still starts the wait again
        (``_wait_again``), and nothing is said before the pacing ends."""
        tiers = BREAKPOINT_TIERS[self.config.mode]
        if tiers is None or idle:
            return
        now = s.timestamp
        wait = self.curiosity_wait(now)
        if wait is None or not 0.0 < wait <= tiers.gentle_after:
            return
        waiting = [
            seen
            for c in self._moments
            if c.moment is Moment.CURIOSITY
            and not (c.app is not None and (c.app.is_private or self._is_quiet_app(c.app)))
            and (seen := self._seen.get((c.moment, c.episode))) is not None
            and seen.ready_since is None
        ]
        if waiting and self._context_held(s, presence, computer, blocked, idle=idle) is None:
            for seen in waiting:
                seen.ready_since = now

    def _wait_again(self) -> None:
        """The wait for a softer break point starts again for every moment
        on offer: a silence held (quiet mode, Don't disturb, pause, hide, a
        locked screen, a meeting, quiet or private app in front, the camera
        seeing nobody), or a bubble of hers was shown. The end of a silence
        is not a break point, and what she waited before another bubble was
        for that bubble's moment, not the next. A conversation the user
        opened changes nothing: a click does not put her own off."""
        for seen in self._seen.values():
            seen.ready_since = None

    def _context_held(  # noqa: PLR0911 (rule list)
        self, s: HumanState, presence: str, computer: str, blocked: str | None, *, idle: bool
    ) -> str | None:
        """Why no context moment may start now, whichever it is, or None."""
        now = s.timestamp
        if self.config.frequency == "off":
            return "check-ins off"
        if blocked:
            return blocked
        if self._gate(now):
            return self._gate_note(now)
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        if not idle and (
            presence != PresenceState.PRESENT.value
            or s.activity.state != ActivityState.ACTIVE.value
        ):
            return "user not active"
        if self.interactions.undelivered():
            return "another request pending"
        return self._held_for_others(InteractionKind.CONTEXT, s)

    def _candidates(self, now: float, *, idle: bool) -> tuple[list[MomentCandidate], list[str]]:
        """The moments that could be said now but for a break point, best
        first: not used yet, the topic not held, the app neither private nor
        quiet, and the curiosity moment only when its time has come. While
        idle only a pause (after a long stretch, or a short one); otherwise
        never the pause after a long stretch. With them, why the others on
        offer cannot be said (categorical, each reason once)."""
        offered = set(self._moments_offered)
        ready: list[MomentCandidate] = []
        whys: list[str] = []
        for c in self._moments:
            if (c.moment, c.episode) in offered:
                continue
            why = self._not_now(c, now, idle=idle)
            if why is None:
                ready.append(c)
                continue
            self._note((c,), why)
            if why == _STATED and (seen := self._seen.get((c.moment, c.episode))) is not None:
                seen.ready_since = None  # a hold: its end is not a break point
            if why not in whys:
                whys.append(why)
        ready.sort(
            key=lambda c: (
                -self.preference_weight(MOMENT_TOPIC[c.moment]),
                MOMENT_ORDER.index(c.moment),
            )
        )
        return ready, whys

    def _not_now(  # noqa: PLR0911 (rule list)
        self, c: MomentCandidate, now: float, *, idle: bool
    ) -> str | None:
        """Why the moment ``c`` cannot be said now, whatever else holds, or
        None. A pause has no softer break points, so it needs a strict one
        here; the others get theirs in ``_breakpoint``."""
        if idle and c.moment not in _PAUSE_MOMENTS:
            return "user idle"
        if not idle and c.moment is Moment.PAUSE_AFTER_STRETCH:
            return "kept for a pause"
        if c.app is not None and (c.app.is_private or self._is_quiet_app(c.app)):
            return "its app is quiet or private"
        if c.moment is Moment.CURIOSITY:
            wait = self.curiosity_wait(now)
            if wait is None:
                return _NO_COMPANION
            if wait > 0:
                return f"{_PACED}, {wait:.0f} s left"
            if self._keeps_place_for_break(now):
                return _BREAK_PLACE
            if self._companion_topic(c, now) is None:
                if self._proactive_gate is not None and all(
                    self._stated_hold(topic, now) for topic in COMPANION_ORDER
                ):
                    return _STATED
                return "no companion topic free"
        elif self.topic_held(MOMENT_TOPIC[c.moment], now) > 0:
            return "topic on hold"
        if c.moment in _PAUSE_MOMENTS and not c.at_breakpoint:
            return _NO_BREAKPOINT
        if c.moment is not Moment.CURIOSITY and self._stated_hold(MOMENT_TOPIC[c.moment], now):
            return _STATED
        return None

    def _breakpoint(self, c: MomentCandidate, now: float) -> bool:
        """Whether the moment ``c`` is at a break point now: a strict one
        (``at_breakpoint``), or, for a moment that is not a pause and has
        waited for one, a softer one of the mode's tiers. Never below the
        gentle idle, and never on an idle time that is unknown or was not
        read on this tick."""
        if c.at_breakpoint:
            return True
        tiers = BREAKPOINT_TIERS[self.config.mode]
        seen = self._seen.get((c.moment, c.episode))
        idle = c.idle_seconds
        if (
            tiers is None
            or c.moment in _PAUSE_MOMENTS
            or seen is None
            or seen.ready_since is None
            or idle is None
            or not math.isfinite(idle)
            or not 0.0 <= now - c.at <= _IDLE_FRESH
            or idle < tiers.gentle_idle
        ):
            return False
        waited = now - seen.ready_since
        soft = waited >= tiers.soft_after and idle >= tiers.soft_idle
        return soft or waited >= tiers.gentle_after

    def _follow_up_near(self, now: float) -> bool:
        """Whether the follow-up the user asked for is due, or nearly."""
        waiting = self._follow_up
        return waiting is not None and now >= waiting.due - _FOLLOW_UP_AHEAD

    # -- what the user asked for, on time ------------------------------------------
    #
    # "I'll check back in ten minutes" is a promise. A follow-up ("Ask me in a
    # bit") and a break reminder ("Remind me later") show when they are due by
    # the clock on the wall, with or without recent input, a face in view, a
    # break point, a gap after another bubble or room under the mode's cap.
    # Only a silence holds them (``_asked_held``), and a bubble already on
    # screen, which they follow at once. Held is kept, never lost: they show
    # as soon as that ends, and are dropped only ``follow_up_window`` after
    # they were due, by quiet mode or Don't disturb being chosen, or at quit.
    # A break reminder goes as well once a break was taken.

    def _asked_held(self, kind: InteractionKind, now: float) -> str | None:  # noqa: PLR0911 (rule list)
        """The silence that keeps a bubble the user asked for waiting, or None."""
        if self.quiet:
            return "quiet mode"
        if self._paused:
            return "app paused"
        if self._hidden:
            return "app hidden"
        if self.do_not_disturb_left(now) > 0:
            return "don't disturb"
        if self.in_conversation(now):
            return _CONVERSING
        if (silence := self._front_silence()) is not None:
            return silence
        s = self._last_state
        if s is not None:
            if s.computer is not None and s.computer.state == ComputerState.LOCKED.value:
                return "screen locked"
            if s.display_asleep:
                return "display asleep"
        if kind is InteractionKind.SUGGEST_BREAK and self._camera_away:
            return _AWAY  # nobody at the desk needs reminding of a break
        return None

    # What she drops by herself is logged with the reason. What the user's own
    # answer or wish for quiet ends is not: it would say what they clicked.

    def _drop_follow_up(self, why: str) -> None:
        if self._follow_up is not None and why not in _USERS_WISH:
            log.info("%s dropped: %s", _FOLLOW_UP_NAME, why)
        self._follow_up = None

    def _drop_reminder(self, why: str) -> None:
        if self._reminder is not None and why not in _USERS_WISH:
            log.info("%s dropped: %s", _REMINDER_NAME, why)
        self._reminder = None

    def _log_due(self, now: float) -> None:
        """That one came due, once each: not what holds it, which could tell
        what kind of app is in front."""
        if (fu := self._follow_up) is not None and not fu.told and now >= fu.due:
            log.info("%s due", _FOLLOW_UP_NAME)
            self._follow_up = replace(fu, told=True)
        if (rem := self._reminder) is not None and not rem.told and now >= rem.due:
            log.info("%s due", _REMINDER_NAME)
            self._reminder = replace(rem, told=True)

    def _log_shown(self, req: InteractionRequest, now: float) -> None:
        """For judging her timing from the log afterwards: which topic, in
        which mode, and how late a promise was. Fixed identifiers only, never
        an app and never her words."""
        log.info("Bubble shown: %s (%s)", req.topic or req.kind.value, self.config.mode.value)
        ctx = self._contexts.get(req.id)
        if ctx is not None and ctx.due is not None:
            late = max(0.0, now - ctx.due)
            log.info("%s shown, %.0f s after it was due", _asked_name(req.kind), late)

    def _drop_overdue(self, now: float) -> None:
        """What was due too long ago to still be worth saying is dropped, and
        a break reminder once the user has certainly had a break: the screen
        locked or dark, or nobody in front of the camera, for that long. No
        input alone is none, and what she promised still comes."""
        window = self.config.follow_up_window
        if self._follow_up is not None and now - self._follow_up.due > window:
            self._drop_follow_up("too late")
        if self._reminder is None:
            return
        idle_since = self._gone_since
        if now - self._reminder.due > window:
            self._drop_reminder("too late")
        elif idle_since is not None and now - idle_since >= self.config.break_resets_session:
            self._drop_reminder("a break was taken")

    def _asked_step(self, s: HumanState, suppressed: list[str]) -> InteractionRequest | None:
        """A bubble the user asked for that is due, or another try at one the
        character was too busy to show."""
        now = s.timestamp
        for req in self.interactions.undelivered():
            if self._requested(req):  # silences and its expiry: ``_maintain_requests``
                due = req.last_attempt_at + _ASKED_RETRY
                if req.status is InteractionOutcome.REJECTED and now >= due:
                    return self.interactions.retry(req.id, now)
                suppressed.append(f"follow-up: request #{req.id} awaiting delivery")
                return None
        self._drop_overdue(now)
        self._log_due(now)
        fu, rem = self._follow_up, self._reminder
        if fu is not None and now < fu.due:
            suppressed.append(f"follow-up: due in {fu.due - now:.0f} s")
        fu = fu if fu is not None and now >= fu.due else None
        rem = rem if rem is not None and now >= rem.due else None
        if rem is not None and (fu is None or rem.due < fu.due):
            kind, name = InteractionKind.SUGGEST_BREAK, "break: reminder"
        elif fu is not None:
            kind, name = InteractionKind.CONTEXT, "follow-up:"
        else:
            return None
        why = self._asked_held(kind, now) or self._words_up(now)
        if why is not None:
            suppressed.append(f"{name} held, {why}")
            return None
        for req in self.interactions.undelivered():  # hers: given back, for later
            if req.kind is not InteractionKind.CONVERSATION:
                self._close(req, _CANCELLED, now, "what the user asked for first", given_back=True)
                self._release(req)
        if kind is InteractionKind.SUGGEST_BREAK:
            assert rem is not None
            return self._issue_reminder(rem, s)
        assert fu is not None
        return self._issue_follow_up(fu, now)

    def _words_up(self, now: float) -> str | None:
        """Whether another bubble (or the last words of one) is on screen."""
        last = self._last_bubble
        if last is None:
            return None
        if last.ended is None:
            return _ON_SCREEN if now - last.shown < _MAX_ON_SCREEN else None
        return _ON_SCREEN if now < self._words_until else None

    def _issue_reminder(self, rem: _Reminder, s: HumanState) -> InteractionRequest:
        now = s.timestamp
        reason = self._break_reason(s)[0]
        req = self.interactions.issue(
            InteractionKind.SUGGEST_BREAK,
            "reminder the user asked for" + (f" ({reason})" if reason else ""),
            rem.episode,
            now,
            self.config.break_request_ttl,
            topic=Topic.BREAK_REMINDER.value,
        )
        self._keep_context(req, _Context(due=rem.due))
        self._spend(req, _Spent(reminder=rem))
        self._reminder = None
        return req

    def _issue_follow_up(self, fu: _FollowUp, now: float) -> InteractionRequest:
        front = self._front_app
        same = fu.app is not None and front is not None and _key(front) == _key(fu.app)
        req = self.interactions.issue(
            InteractionKind.CONTEXT,
            "a follow-up the user asked for",
            (_FOLLOW_UP, fu.due),
            now,
            self.config.context_request_ttl,
            topic=fu.topic.value,
        )
        app = fu.app if same else None
        self._keep_context(req, _Context(app=app, follow_ups=fu.count, due=fu.due))
        self._spend(req, _Spent(follow_up=fu))
        self._follow_up = None
        return req

    # -- company while watching ------------------------------------------------------
    #
    # Watching a video leaves the keyboard alone, and she used to take that for
    # an empty chair. While the screen is kept awake with no input
    # (``HumanState.watching``: a guess, so her words claim nothing) she may say
    # one small thing after ``WATCH_AFTER``, and again ``WATCH_SPACING`` later at
    # the soonest; or as the first input comes back after ``WATCH_INPUT_AFTER``.
    # The mode's gap and cap, the spacing between kinds, every silence and
    # "Check-ins: off" hold as for any bubble of hers, Quiet has none, and one
    # "Not now" (or closing it) ends it for that stretch.

    def _track_watching(self, s: HumanState) -> None:
        now = s.timestamp
        active = s.activity.state == ActivityState.ACTIVE.value
        present = s.presence.state != PresenceState.ABSENT.value
        locked = s.computer is not None and s.computer.state == ComputerState.LOCKED.value
        if not (locked or s.display_asleep or not present):
            self._gone_since = None  # no input alone is no break: perhaps reading
        elif self._gone_since is None:
            self._gone_since = now
        since = s.watching_since
        if s.watching:
            self._watched = None
        elif self._was_watching and since is not None and active:
            self._watched = (since, now)  # it was input that ended it
        elif self._watched is not None and now - self._watched[1] > WATCH_INPUT_WINDOW:
            self._watched = None
        self._was_watching = s.watching

    def _watch_due(self, s: HumanState) -> float | None:
        """Since when company while watching has been due now, or None."""
        now = s.timestamp
        if s.watching and s.watching_since is not None:
            since, after = s.watching_since, WATCH_AFTER
        elif self._watched is not None:
            since, back = self._watched
            after = WATCH_AFTER if back - since >= WATCH_INPUT_AFTER else math.inf
        else:
            return None
        if since == self._watch_declined:
            return None
        due = since + after
        if self._last_watch is not None:
            due = max(due, self._last_watch + self._scaled(WATCH_SPACING))
        return due if now >= due else None

    def _watch_place(self) -> bool:
        """Whether the app in front is one it may be said in. App Awareness
        off, or a private app: not known, so no."""
        front = self._front_app
        return front is not None and _named(front) and front.category in WATCH_CATEGORIES

    def _watch_step(
        self, s: HumanState, presence: str, blocked: str | None, suppressed: list[str]
    ) -> InteractionRequest | None:
        due = self._watch_due(s)
        if due is None or not self._watch_place() or CURIOSITY_AFTER[self.config.mode] is None:
            return None
        if presence == PresenceState.ABSENT.value:
            return None
        now, episode = s.timestamp, (_WATCHING, due)
        self._opportunity(_WATCHING, episode, now)
        topic = Topic.COMPANION_WATCHING
        why = None
        if self.config.frequency == "off":
            why = "check-ins off"
        elif blocked:
            why = blocked
        elif self._gate(now):
            why = self._gate_note(now)
        elif self.interactions.undelivered():
            why = "another request pending"
        elif self._keeps_place_for_break(now):
            why = _BREAK_PLACE
        elif self._follow_up_near(now):
            why = "a follow-up comes first"
        else:
            why = self._held_for_others(InteractionKind.CONTEXT, s)
        if why is None and self._stated_hold(topic, now):
            why = _STATED
        if why is not None:
            suppressed.append(f"watching: {why}")
            self._held(_WATCHING, episode, why)
            return None
        req = self.interactions.issue(
            InteractionKind.CONTEXT,
            "company while the screen is kept awake",
            episode,
            now,
            self.config.context_request_ttl,
            topic=topic.value,
        )
        self._keep_context(req, _Context())
        self._spend(req, _Spent())
        return req

    def _watch_over(self) -> None:
        """Turned down: no more of it in this stretch."""
        s = self._last_state
        if s is not None and s.watching_since is not None:
            self._watch_declined = s.watching_since

    def _context_invalid(  # noqa: PLR0911, PLR0912 (rule list)
        self, req: InteractionRequest, s: HumanState, presence: str, computer: str
    ) -> str | None:
        """Why a context request no longer fits the moment, or None."""
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        ctx = self._contexts.get(req.id)
        if req.episode[0] == _WATCHING:
            if self.config.frequency == "off":
                return "check-ins off"
            if presence == PresenceState.ABSENT.value:
                return "user away"
            here = (s.watching or self._watched is not None) and self._watch_place()
            return None if here else _GONE
        if ctx is None or ctx.candidate is None:
            if (
                presence != PresenceState.PRESENT.value
                or s.activity.state != ActivityState.ACTIVE.value
            ):
                return "user no longer active"
            return None
        if self.config.frequency == "off":
            return "check-ins off"
        c = ctx.candidate
        now_c = next(
            (x for x in self._moments if x.moment is c.moment and x.episode == c.episode), None
        )
        if now_c is None:
            return _GONE
        now = s.timestamp
        if not self._breakpoint(now_c, now):
            return "not at a break point"
        topic = _topic_of(req) or MOMENT_TOPIC[c.moment]
        if self.topic_held(topic, now) > 0:
            return "topic on hold"
        if c.moment is Moment.CURIOSITY and self.curiosity_wait(now) != 0:
            return _NOT_DUE  # the mode changed: it applies at once
        if topic is Topic.COMPANION_NUDGE and not self.break_mention_allowed(now):
            return "a break was mentioned since"
        if topic is Topic.COMPANION_RECALL and not self._recall_ready():
            return _NO_RECALL
        front = self._front_app
        if ctx.app is not None and (front is None or _key(front) != _key(ctx.app)):
            return "app changed"
        if c.moment in _PAUSE_MOMENTS:
            if presence == PresenceState.ABSENT.value:
                return "user away"
        elif (
            presence != PresenceState.PRESENT.value
            or s.activity.state != ActivityState.ACTIVE.value
        ):
            return "user no longer active"
        return None

    def _ctx_detail(self, req: InteractionRequest) -> str:
        """For the on-screen diagnostics only: which moment, and its estimate.
        Never an app name."""
        ctx = self._contexts.get(req.id)
        if self._requested(req) or ctx is None or ctx.candidate is None:
            return "a follow-up the user asked for"
        c = ctx.candidate
        about = f", about {int(c.minutes)} min (estimated)" if c.minutes is not None else ""
        return f"moment {c.moment.value}{about}"

    def _request(
        self,
        kind: DecisionKind,
        req: InteractionRequest,
        now: float,
        suppressed: list[str],
        trigger: GreetTrigger | None = None,
        *,
        detail: str = "",
    ) -> BehaviourDecision:
        reason = req.reason
        if req.attempts > 1:
            of = "" if self._requested(req) else f" of {self.config.delivery_attempts}"
            reason += f" (attempt {req.attempts}{of})"
        return self._out(kind, reason, now, suppressed, trigger, req, detail=detail)

    def _out(  # noqa: PLR0917 (internal)
        self,
        kind: DecisionKind,
        reason: str,
        now: float,
        suppressed: list[str],
        trigger: GreetTrigger | None = None,
        req: InteractionRequest | None = None,
        *,
        detail: str = "",
    ) -> BehaviourDecision:
        """The one way out of ``decide``: what it held back on this decision
        is counted here, each reason once."""
        for held in suppressed:
            if not any(mark in held for mark in _NOT_A_HOLD):
                self.engagement.held(held)
        self._sweep()
        return BehaviourDecision(
            kind,
            reason,
            now,
            tuple(suppressed),
            self.cooldowns(now),
            trigger,
            detail=detail,
            request_id=None if req is None else req.id,
            attempt=0 if req is None else req.attempts,
            topic=Topic(req.topic) if req is not None and req.topic else None,
        )


def _asked_name(kind: InteractionKind) -> str:
    """What the log calls a bubble the user asked for."""
    return _REMINDER_NAME if kind is InteractionKind.SUGGEST_BREAK else _FOLLOW_UP_NAME


def _key(app: AppIdentity) -> str:
    """How apps are told apart: by bundle id, ignoring case."""
    return app.bundle_id.strip().casefold()


def _keys(bundle_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(key for b in bundle_ids if (key := b.strip().casefold()))


def _named(app: AppIdentity | None) -> bool:
    """An app Moyena may talk about: known, not private."""
    return app is not None and not app.is_private and bool(app.bundle_id)


def _break_topic(episode: tuple[str, float]) -> Topic:
    """The topic of a break offer she starts herself, by its episode."""
    return Topic.BREAK_SESSION if episode[0] == "session" else Topic.BREAK_FATIGUE


def _topic_of(req: InteractionRequest) -> Topic | None:
    try:
        return Topic(req.topic) if req.topic else None
    except ValueError:
        return None
