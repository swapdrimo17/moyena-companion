"""Utility selection of the next ambient behaviour. No Qt, no clock, no state.

``select`` is a pure function of its inputs and the random generator, so a
seed reproduces every choice. It runs only when the current clip ends (a few
times a minute), never per frame.

Score = base weight x personality multiplier x context multiplier x freshness.
The context multiplier is the activity factor times the behaviour's own
``Fit`` (a video perhaps on, the kind of app in front, the hour, a long
stretch). A candidate is excluded (score 0, with a reason) when calm or quiet
mode or a meeting suppresses it, a context requirement is unmet, the moment
suits it badly (a multiplier below ``MISFIT``), it is not its turn (flourish
not due), the character has not been settled in Ambient long enough, it is on
cooldown, or it is among the recent history. If nothing is eligible the calm
fallback (breathe) plays.

Missing context is neutral: UNKNOWN activity or computer state multiply by 1
and fail no requirement. Nothing here concludes that the user is away.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from moyena.awareness.model import AppCategory
from moyena.character.behaviours import (
    FALLBACK,
    NO_RECENT_INPUT,
    PROMISE_PENDING,
    SCREEN_AVAILABLE,
    AmbientBehaviour,
)
from moyena.character.personality import Personality
from moyena.state.schema import ActivityState, ComputerState

FRESH_AFTER = 600.0  # seconds after which a behaviour gets the full freshness bonus
FRESH_BONUS = 0.5
# Below this context multiplier a behaviour is left out altogether. Weights are
# relative, so without a floor the least fitting activity would still be picked
# whenever the fitting ones are on cooldown.
MISFIT = 0.2
# An activity that suits the moment less than usual also comes back later: its
# cooldown grows by up to this factor.
SLOWEST_RETURN = 2.0


@dataclass(frozen=True, slots=True)
class Surroundings:
    """The context fields that are replaced together, unknowns included."""

    watching: bool = False
    mic_in_use: bool = False  # by any app: perhaps a call
    category: AppCategory | None = None
    hour: int | None = None
    long_stretch: bool = False
    promise_pending: bool = False


@dataclass(frozen=True, slots=True)
class Context:
    """What the character knows about its surroundings. Every field defaults to
    "not known", which the selector treats as neutral."""

    activity: ActivityState = ActivityState.UNKNOWN
    computer: ComputerState = ComputerState.UNKNOWN
    quiet: bool = False
    calm: bool = False
    # The screen is being kept awake with no input: perhaps a video. A guess.
    watching: bool = False
    mic_in_use: bool = False  # by any app: perhaps a call
    # The kind of app in front, never which one; None when App Awareness is off.
    category: AppCategory | None = None
    hour: int | None = None  # local hour, 0-23
    long_stretch: bool = False  # the user has been active for a long while
    promise_pending: bool = False  # she said she would check back, and has not yet

    @property
    def available(self) -> bool:
        """True when at least one sensor-derived input is known."""
        return (
            self.activity is not ActivityState.UNKNOWN or self.computer is not ComputerState.UNKNOWN
        )


@dataclass(frozen=True, slots=True)
class Inputs:
    personality: Personality
    context: Context
    now: float
    flourish_due: bool
    flourish_in: float  # seconds until the next flourish is due (<= 0 when due)
    settled_for: float  # seconds the character has been in Ambient without interruption
    recent: Sequence[str]  # recent clips, oldest first
    recent_flourishes: Sequence[str]  # recent flourishes, oldest first
    last_started: Mapping[str, float]  # behaviour id -> monotonic start time
    disabled: frozenset[str] = frozenset()  # turned off by the user's preferences


TURNED_OFF = "turned off in settings"


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    score: float  # 0 when excluded
    excluded: str | None = None  # why it was excluded


@dataclass(frozen=True, slots=True)
class Selection:
    chosen: str
    candidates: tuple[Candidate, ...]
    fallback: bool  # True when nothing was eligible and breathe was forced
    flourish_due: bool
    seed: int
    draw: int  # index of this draw for the seed (0 = first selection)
    roll: float  # the random number that picked the winner, in [0, 1)
    source: str = "utility"  # "utility", "preview" or "event"


def suppression(b: AmbientBehaviour, context: Context) -> str | None:
    """Why the context rules ``b`` out right now, ignoring timing. Used both to
    score candidates and to decide whether a running clip must yield."""
    return (stillness(context) if b.flourish else None) or _unmet(b, context)


def stillness(context: Context) -> str | None:
    """Why the character should do no more than breathe and blink, or None."""
    if context.calm:
        return "calm mode: breathing and blinking only"
    if context.quiet:
        # Quiet mode: breathing and blinking only, the arrival jump included.
        # Direct interaction (click, drag) is not ambient and is unaffected.
        return "quiet mode"
    if context.mic_in_use:
        return "a microphone is in use: breathing and blinking only"
    if context.category is AppCategory.MEETING:
        return "a meeting app is in front: breathing and blinking only"
    return None


# How heavy her lids are, by the local hour (0 awake, 1 nearly gone).
_DROWSY = {22: 0.3, 23: 0.5, 0: 0.65, 1: 0.8, 2: 0.9, 3: 0.9, 4: 0.8, 5: 0.45, 6: 0.2}


def drowsiness(context: Context) -> float:
    """The character's own bedtime. It says nothing about the user."""
    return 0.0 if context.hour is None else _DROWSY.get(context.hour, 0.0)


def _unmet(b: AmbientBehaviour, context: Context) -> str | None:
    """The first context requirement of ``b`` that does not hold, in words."""
    if SCREEN_AVAILABLE in b.requires and context.computer in (
        ComputerState.LOCKED,
        ComputerState.SLEEPING,
    ):
        return f"needs the screen; computer is {context.computer.value}"
    if NO_RECENT_INPUT in b.requires and context.activity is ActivityState.ACTIVE:
        return "not while the user is typing or moving the mouse"
    if PROMISE_PENDING in b.requires and not context.promise_pending:
        return "no check-in is promised"
    return None


def context_multiplier(b: AmbientBehaviour, context: Context) -> float:
    m = 1.0
    if context.activity is ActivityState.ACTIVE:
        m *= b.active_factor
    elif context.activity is ActivityState.IDLE:
        m *= b.idle_factor
    return m * b.fit.multiplier(
        watching=context.watching,
        category=context.category,
        hour=context.hour,
        long_stretch=context.long_stretch,
    )


def cooldown_for(b: AmbientBehaviour, suits: float) -> float:
    """Seconds before ``b`` may start again when the context multiplier is ``suits``."""
    if not b.activity or suits >= 1.0:
        return b.cooldown
    return b.cooldown * min(1.0 / max(suits, 0.01), SLOWEST_RETURN)


def _in_recent(history: Sequence[str], behaviour_id: str, window: int) -> bool:
    return window > 0 and behaviour_id in list(history)[-window:]


def score(b: AmbientBehaviour, inputs: Inputs) -> Candidate:
    if b.on_demand:
        return Candidate(b.id, 0.0, "plays only when the app asks for it")
    if b.id in inputs.disabled:
        return Candidate(b.id, 0.0, TURNED_OFF)
    reason = suppression(b, inputs.context)
    if reason is None and b.flourish and not inputs.flourish_due:
        reason = f"not due (next flourish in {max(inputs.flourish_in, 0.0):.0f} s)"
    if reason is None and inputs.settled_for < b.min_settled:
        reason = f"settling ({inputs.settled_for:.0f} of {b.min_settled:.0f} s)"
    suits = context_multiplier(b, inputs.context)
    since = inputs.now - inputs.last_started[b.id] if b.id in inputs.last_started else None
    if reason is None and suits < MISFIT:
        reason = "does not suit the moment"
    cooldown = cooldown_for(b, suits)
    if reason is None and since is not None and since < cooldown:
        left = cooldown - since
        reason = f"cooldown ({left:.1f} s left)" if left < 10 else f"cooldown ({left:.0f} s left)"
    history = inputs.recent_flourishes if b.flourish else inputs.recent
    if reason is None and _in_recent(history, b.id, b.not_in_last):
        reason = f"among the last {b.not_in_last}"
    if reason is not None:
        return Candidate(b.id, 0.0, reason)
    fresh = 1.0 + FRESH_BONUS * (1.0 if since is None else min(since / FRESH_AFTER, 1.0))
    value = b.base_weight * inputs.personality.affinity(b.trait) * suits * fresh
    return Candidate(b.id, value)


def select(
    catalogue: Sequence[AmbientBehaviour],
    inputs: Inputs,
    rng: random.Random,
    *,
    seed: int,
    draw: int,
) -> Selection:
    """Choose the next clip by a weighted draw among eligible candidates.

    While a flourish is due and at least one flourish is eligible, base clips
    step aside so the flourish plays now; otherwise flourishes are excluded
    and breathing and blinking continue.
    """
    scored = [score(b, inputs) for b in catalogue]
    flourish_ids = {b.id for b in catalogue if b.flourish}
    if inputs.flourish_due and any(c.score > 0 for c in scored if c.id in flourish_ids):
        scored = [
            c if c.id in flourish_ids or c.score == 0 else Candidate(c.id, 0.0, "a flourish is due")
            for c in scored
        ]
    roll = rng.random()
    eligible = [c for c in scored if c.score > 0]
    if not eligible:
        return Selection(FALLBACK, tuple(scored), True, inputs.flourish_due, seed, draw, roll)
    target = roll * sum(c.score for c in eligible)
    chosen = eligible[-1].id
    for c in eligible:
        target -= c.score
        if target < 0:
            chosen = c.id
            break
    return Selection(chosen, tuple(scored), False, inputs.flourish_due, seed, draw, roll)
