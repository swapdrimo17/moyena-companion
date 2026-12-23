"""Value types for the human-state engine.

Every estimate says what it concluded, from which evidence, how much of the
relevant time was actually observed, a coarse reliability label and, when it
declines to conclude, why. Reliability labels are heuristics, not calibrated
probabilities, and are named so they cannot be mistaken for one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SensorStatus(Enum):
    AVAILABLE = "available"
    DISABLED = "disabled"  # switched off by the user (camera) or the app
    UNAVAILABLE = "unavailable"  # not supported here, or not working
    OBSTRUCTED = "obstructed"  # camera running but its view is blocked


class Reliability(Enum):
    """Heuristic confidence label. NOT a probability."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PresenceState(Enum):
    PRESENT = "present"
    ABSENT = "absent"
    UNKNOWN = "unknown"


class ComputerState(Enum):
    """The computer session, which is not the same thing as the person.

    A locked or sleeping computer says nothing certain about where the user
    is. SLEEPING can only be known after the fact (nothing runs while the
    computer sleeps); it appears in the transition log on the tick after wake.
    """

    AVAILABLE = "available"  # unlocked and awake
    LOCKED = "locked"
    SLEEPING = "sleeping"
    UNKNOWN = "unknown"  # no lock sensor on this system


class GreetTrigger(Enum):
    """Why a greeting happened; kept separate so each can be evaluated."""

    VISUAL_RETURN = "visual_return"  # camera saw the user leave and come back
    SESSION_RESUMED = "session_resumed"  # unlocked or woke after a long gap, then input


class ActivityState(Enum):
    ACTIVE = "active"
    IDLE = "idle"
    UNKNOWN = "unknown"


class FatigueEvidence(Enum):
    INSUFFICIENT = "insufficient"  # not enough reliable observation to say anything
    LOW = "low"
    ELEVATED = "elevated"


@dataclass(frozen=True, slots=True)
class Estimate:
    """One dimension of the human state at one moment."""

    dimension: str  # "presence", "activity" or "fatigue"
    state: str  # the enum value of that dimension's state
    evidence: tuple[str, ...]  # human-readable facts that support the state
    coverage: float  # 0-1: share of the relevant window actually observed
    reliability: Reliability
    timestamp: float  # monotonic time of this estimate
    since: float  # monotonic time the current state began
    abstain_reason: str | None = None  # set when the state is unknown/insufficient
    # Why the state last changed, in categories only ("insufficient -> elevated
    # (3 indicators)"): safe to log. Never holds a measurement.
    transition_reason: str | None = None
    # The same change with its facts and numbers, for the on-screen
    # diagnostics only. Never logged.
    transition_detail: str | None = None


@dataclass(frozen=True, slots=True)
class SensorReport:
    camera: SensorStatus
    activity: SensorStatus
    lock_state: SensorStatus


@dataclass(frozen=True, slots=True)
class HumanState:
    presence: Estimate
    activity: Estimate
    fatigue: Estimate
    sensors: SensorReport
    timestamp: float
    computer: Estimate | None = None
    # The screen is unlocked and being kept awake, with no input for a while
    # and no microphone in use. A guess at a video, and only that: nothing
    # may state it as one.
    watching: bool = False
    # When that stretch began; a touch of the trackpad does not end it. None:
    # no such stretch (``WatchingEstimator``).
    watching_since: float | None = None
    mic_in_use: bool | None = None  # by any app; None: could not tell
    display_asleep: bool | None = None  # nothing on the screen can be seen


class DecisionKind(Enum):
    NONE = "none"  # nothing to do; character behaves normally
    GREET = "greet"
    STAY_QUIET = "stay_quiet"  # user idle or away: no reactions at all
    SUGGEST_BREAK = "suggest_break"
    CHECK_IN = "check_in"  # Phase 5C.1: a short check-in bubble with options
    CONTEXT = "context"  # M1: a context moment (or a follow-up the user asked for)
    CONVERSATION = "conversation"  # M1: the user clicked the character


class Topic(Enum):
    """Phase 5C.1: what a proactive request is about. The dialogue catalogue
    picks the words for it; the policy only decides whether and when.

    Words must stay accurate: computer activity is not proof of work, a quiet
    computer is not proof that anyone left, and only the camera can confirm
    a return (GREET_RETURN)."""

    GREET_RETURN = "greet_return"  # camera saw the user leave and come back
    GREET_RESUMED = "greet_resumed"  # unlocked or woke after a long gap
    CHECK_IN_ACTIVE = "check_in_active"  # active for ``check_in_after``
    CHECK_IN_RESUMED = "check_in_resumed"  # input again after extended inactivity
    BREAK_SESSION = "break_session"  # active for ``session_limit``
    BREAK_FATIGUE = "break_fatigue"  # camera fatigue evidence (wording claims nothing)
    BREAK_REMINDER = "break_reminder"  # the user asked to be reminded later
    # Milestone 1: context moments proposed by the working memory
    # (``moyena.awareness.model.Moment``). Lines ask; they never say what the
    # user is doing, and only the ``APP_TOPICS`` below may name the app.
    MOMENT_PAUSE = "moment_pause"  # a pause after a long stretch (said while idle)
    MOMENT_SHORT_PAUSE = "moment_short_pause"  # a brief pause inside a long one-app stretch
    MOMENT_BACK = "moment_back"  # input again after a pause
    MOMENT_LONG_STRETCH = "moment_long_stretch"  # a long time in one app, at a break point
    MOMENT_SWITCHING = "moment_switching"  # many app switches in a few minutes
    MOMENT_FIRST = "moment_first"  # the first activity of the day
    MOMENT_RETURN = "moment_return"  # back to an app used earlier today
    MOMENT_SETTLED = "moment_settled"  # a while in a newly opened app
    MOMENT_LONG_DAY = "moment_long_day"  # many active hours today
    FOLLOW_UP = "follow_up"  # "Remind me in a bit" from a conversation: requested
    # Milestone 1: the conversation after a click, by what the context offers.
    CHAT_SWITCHED = "chat_switched"  # just switched app
    CHAT_STRETCH = "chat_stretch"  # a long stretch
    CHAT_PAUSE = "chat_pause"  # in (or just after) a pause
    CHAT_PRESENT = "chat_present"  # the camera is on and the user is present
    CHAT_PLAIN = "chat_plain"  # nothing notable
    # Milestone 1.1: what the curiosity moment (``Moment.CURIOSITY``) may
    # become. Companionship, not a productivity check or a break reminder.
    CURIOSITY_APP = "curiosity_app"  # asks what is going on in the app in front
    COMPANION_CHAT = "companion_chat"  # friendly small talk; needs no app
    COMPANION_PLAY = "companion_play"  # playful: offers a joke or a tiny game
    COMPANION_CHEER = "companion_cheer"  # a warm remark that asks nothing
    COMPANION_NUDGE = "companion_nudge"  # the gentle nag (water, eyes, shoulders)
    # Milestone 3A: something from an earlier day, as memory holds it. Only
    # with memory on, and only while there is a fact to bring up.
    COMPANION_RECALL = "companion_recall"
    # Company while the screen is kept awake with no input (perhaps a video):
    # not one of the curiosity moment's topics, it has a rule of its own.
    COMPANION_WATCHING = "companion_watching"


MOMENT_TOPICS: frozenset[Topic] = frozenset(
    {
        Topic.MOMENT_PAUSE,
        Topic.MOMENT_SHORT_PAUSE,
        Topic.MOMENT_BACK,
        Topic.MOMENT_LONG_STRETCH,
        Topic.MOMENT_SWITCHING,
        Topic.MOMENT_FIRST,
        Topic.MOMENT_RETURN,
        Topic.MOMENT_SETTLED,
        Topic.MOMENT_LONG_DAY,
    }
)
CHAT_TOPICS: frozenset[Topic] = frozenset(
    {
        Topic.CHAT_SWITCHED,
        Topic.CHAT_STRETCH,
        Topic.CHAT_PAUSE,
        Topic.CHAT_PRESENT,
        Topic.CHAT_PLAIN,
    }
)
# Milestone 1.1: the topics of the curiosity moment (the policy picks one).
COMPANION_TOPICS: frozenset[Topic] = frozenset(
    {
        Topic.CURIOSITY_APP,
        Topic.COMPANION_CHAT,
        Topic.COMPANION_PLAY,
        Topic.COMPANION_CHEER,
        Topic.COMPANION_NUDGE,
        Topic.COMPANION_RECALL,
    }
)
# The pauses: an unanswered bubble then is weak evidence (nobody may be
# looking), so timing out never counts toward a topic's hold.
PAUSE_TOPICS: frozenset[Topic] = frozenset({Topic.MOMENT_PAUSE, Topic.MOMENT_SHORT_PAUSE})
# The only topics whose lines may hold the ``{app}`` slot: their moment or
# context is about one app, which the line may name (or describe generically).
APP_TOPICS: frozenset[Topic] = frozenset(
    {
        Topic.MOMENT_PAUSE,
        Topic.MOMENT_SHORT_PAUSE,
        Topic.MOMENT_LONG_STRETCH,
        Topic.MOMENT_RETURN,
        Topic.MOMENT_SETTLED,
        Topic.CHAT_SWITCHED,
        Topic.CHAT_STRETCH,
        Topic.CURIOSITY_APP,
    }
)


@dataclass(frozen=True, slots=True)
class BehaviourDecision:
    kind: DecisionKind
    reason: str  # categorical ("fatigue evidence"): safe to log, never a measurement
    timestamp: float
    # Behaviours that were warranted but held back, and why.
    suppressed: tuple[str, ...] = ()
    # Seconds left on each cooldown that is currently running.
    cooldowns: dict[str, float] = field(default_factory=dict)
    trigger: GreetTrigger | None = None  # set on GREET
    # The evidence behind ``reason``, with its numbers, for the on-screen
    # diagnostics only. Never logged.
    detail: str = ""
    # Proactive decisions are delivery requests (Phase 4): the id the character
    # acknowledges, and which attempt this is (> 1 when retried after "busy").
    request_id: int | None = None
    attempt: int = 0
    topic: Topic | None = None  # Phase 5C.1: set on every proactive decision

    @property
    def proactive(self) -> bool:
        """True for decisions that make the character do something."""
        return self.kind in (
            DecisionKind.GREET,
            DecisionKind.SUGGEST_BREAK,
            DecisionKind.CHECK_IN,
            DecisionKind.CONTEXT,
        )

    @property
    def shows(self) -> bool:
        """True for decisions the character shows: the proactive ones and a
        user's conversation (``BehaviourPolicy.start_conversation``)."""
        return self.proactive or self.kind is DecisionKind.CONVERSATION
