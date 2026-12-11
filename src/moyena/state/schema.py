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


class DecisionKind(Enum):
    NONE = "none"  # nothing to do; character behaves normally
    GREET = "greet"
    STAY_QUIET = "stay_quiet"  # user idle or away: no reactions at all
    SUGGEST_BREAK = "suggest_break"
    CHECK_IN = "check_in"  # Phase 5C.1: a short check-in bubble with options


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
        return self.kind in (DecisionKind.GREET, DecisionKind.SUGGEST_BREAK, DecisionKind.CHECK_IN)
