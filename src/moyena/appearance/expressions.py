"""The character's own expressions, as data, and how they change. No Qt.

An expression is something the fictional character shows: a reaction to
being clicked, a yawn while it dozes. It is never an estimate of the user's
emotion, and nothing here reads perception, the human-state engine or
interpretation: the mapping uses only the character's state and its current
behaviour.

Three independent layers make the face on screen:

1. ``expression_for`` picks an ``Expression`` from the character's state and
   behaviour (``BEHAVIOUR_EXPRESSIONS`` and ``STATE_EXPRESSIONS``). A longer
   activity tells a little story: ``ACTIVITY_EXPRESSIONS`` lists what it shows
   from which progress on.
2. ``ExpressionBlender`` eases from the face on screen to the new one over
   ``EXPRESSION_BLEND_SECONDS``, starting from whatever is shown, so a change
   in the middle of a blend never jumps.
3. ``Blinker`` closes the eyelids on its own schedule, on top of whatever
   face the blender returns. A blink never waits for a blend and works over
   every expression.

All three take the time as an argument; the blinker's randomness is seeded.
"""

from __future__ import annotations

import os
import random
from collections.abc import Mapping
from dataclasses import replace
from enum import Enum

from moyena.appearance.schema import Face, blend_faces
from moyena.core.events import CharacterState

__all__ = [
    "ACTIVITY_EXPRESSIONS",
    "BEHAVIOUR_EXPRESSIONS",
    "BLINK_SECONDS",
    "EXPRESSION_BLEND_SECONDS",
    "FACES",
    "STATE_EXPRESSIONS",
    "Blinker",
    "Expression",
    "ExpressionBlender",
    "apply_pose_eyes",
    "blink_closure",
    "expression_for",
]

EXPRESSION_BLEND_SECONDS = 0.22
BLINK_SECONDS = 0.15


def _ease(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3.0 - 2.0 * x)


class Expression(Enum):
    NEUTRAL = "neutral"
    HAPPY = "happy"
    EXCITED = "excited"
    CURIOUS = "curious"
    CONFUSED = "confused"
    THINKING = "thinking"
    SURPRISED = "surprised"
    SLEEPY = "sleepy"
    PLAYFUL = "playful"
    CONCERNED = "concerned"
    ANNOYED = "annoyed"
    SAD = "sad"


E = Expression

# The neutral face is the Phase 1-4 face: open oval eyes, cheeks, no mouth
# (skins with ``rest_mouth`` add a small calm one). Every other face changes
# several features at once, and most add an accent mark, so they stay
# readable at the normal 102 x 120 px window.
FACES: dict[Expression, Face] = {
    E.NEUTRAL: Face(),
    E.HAPPY: Face(
        eye_smile=1.0,
        closed_curve=-1.0,
        mouth_size=1.0,
        mouth_width=0.2,
        mouth_curve=1.0,
        mouth_open=0.3,
        blush=1.5,
    ),
    E.EXCITED: Face(
        eye_scale=1.3,
        sparkle=1.0,
        brows=0.8,
        brow_raise=0.9,
        mouth_size=1.0,
        mouth_width=0.24,
        mouth_curve=1.0,
        mouth_open=0.85,
        blush=1.6,
        mark="sparkle",
    ),
    E.CURIOUS: Face(
        eye_scale=1.18,
        gaze_x=0.55,
        gaze_y=-0.25,
        brows=1.0,
        brow_raise=0.35,
        brow_asymmetry=0.9,
        mouth_size=1.0,
        mouth_width=0.08,
        mouth_curve=0.0,
        mouth_open=0.45,
        blush=0.9,
    ),
    E.CONFUSED: Face(
        eye_asymmetry=-0.45,
        gaze_x=-0.2,
        brows=1.0,
        brow_tilt=-0.2,
        brow_asymmetry=-1.0,
        mouth_size=1.0,
        mouth_width=0.2,
        mouth_curve=-0.1,
        mouth_wave=1.0,
        blush=0.7,
        mark="question",
    ),
    E.THINKING: Face(
        eye_open=0.85,
        gaze_x=0.7,
        gaze_y=-0.8,
        brows=1.0,
        brow_tilt=0.25,
        brow_asymmetry=0.8,
        mouth_size=1.0,
        mouth_width=0.11,
        mouth_curve=-0.2,
        mouth_tilt=0.7,
        mouth_shift=0.45,
        blush=0.8,
        mark="dots",
    ),
    E.SURPRISED: Face(
        eye_scale=1.42,
        brows=1.0,
        brow_raise=1.0,
        mouth_size=1.0,
        mouth_width=0.11,
        mouth_curve=0.0,
        mouth_open=1.0,
        blush=0.8,
        mark="exclaim",
    ),
    E.SLEEPY: Face(
        eye_open=0.28,
        closed_curve=1.0,
        lid_tilt=-0.25,
        gaze_y=0.4,
        mouth_size=1.0,
        mouth_width=0.09,
        mouth_curve=0.0,
        mouth_open=0.35,
        blush=0.8,
        mark="zz",
    ),
    E.PLAYFUL: Face(
        wink=1.0,
        eye_smile=0.25,
        gaze_x=-0.25,
        mouth_size=1.0,
        mouth_width=0.22,
        mouth_curve=0.75,
        mouth_open=0.0,
        mouth_tilt=0.12,
        tongue=1.0,
        blush=1.4,
        mark="note",
    ),
    E.CONCERNED: Face(
        eye_scale=1.06,
        lid_tilt=-0.45,
        brows=1.0,
        brow_tilt=-1.0,
        brow_raise=0.25,
        mouth_size=1.0,
        mouth_width=0.15,
        mouth_curve=-0.3,
        mouth_wave=0.55,
        blush=0.7,
        mark="sweat",
    ),
    E.ANNOYED: Face(
        eye_open=0.5,
        lid_tilt=0.55,
        gaze_x=0.45,
        brows=1.0,
        brow_tilt=1.0,
        brow_raise=-0.35,
        mouth_size=1.0,
        mouth_width=0.15,
        mouth_curve=-0.4,
        mouth_tilt=-0.45,
        blush=0.45,
        mark="anger",
    ),
    E.SAD: Face(
        eye_open=0.78,
        lid_tilt=-0.85,
        gaze_y=0.55,
        closed_curve=1.0,
        brows=1.0,
        brow_tilt=-1.0,
        brow_raise=0.1,
        mouth_size=1.0,
        mouth_width=0.16,
        mouth_curve=-0.95,
        blush=0.35,
        mark="tear",
    ),
}

# -- behaviour -> expression --------------------------------------------------------

# Ambient behaviours (character/behaviours.py). Unknown ids are neutral.
BEHAVIOUR_EXPRESSIONS: dict[str, Expression] = {
    "breathe": E.NEUTRAL,
    "blink": E.NEUTRAL,
    "look_around": E.CURIOUS,
    "stretch": E.HAPPY,
    "fidget": E.PLAYFUL,
    "hop": E.EXCITED,
    "doze": E.SLEEPY,
    "arrive": E.HAPPY,  # the app-switch jump: "there you are"
    "explore": E.CURIOUS,  # Phase 5B: a short roll out and a look round
}

# Activities whose face changes on the way: (from this progress, expression),
# in order, the first from 0. HAPPY smiles with closed eyes, so it is kept for
# moments when her eyes follow nothing. The beats match the pose curves in
# ``character/activity_curves.py``.
ACTIVITY_EXPRESSIONS: dict[str, tuple[tuple[float, Expression], ...]] = {
    "newspaper": (
        (0.0, E.NEUTRAL),
        (0.38, E.CURIOUS),  # an interesting story ...
        (0.5, E.HAPPY),  # ... and a look over the top of the page
        (0.6, E.NEUTRAL),
    ),
    "phone_chat": (
        (0.0, E.HAPPY),
        (0.28, E.CURIOUS),  # listening
        (0.44, E.SURPRISED),  # "no!"
        (0.48, E.EXCITED),  # laughing
        (0.62, E.HAPPY),
    ),
    "handheld": (
        (0.0, E.NEUTRAL),
        (0.34, E.SURPRISED),  # a close call
        (0.43, E.CONCERNED),
        (0.56, E.CURIOUS),  # the last bit, all eyes
        (0.73, E.EXCITED),  # won
        (0.9, E.HAPPY),
    ),
    "popcorn": (
        (0.0, E.NEUTRAL),
        (0.52, E.SURPRISED),
        (0.61, E.HAPPY),
        (0.75, E.NEUTRAL),
    ),
    "tea": ((0.0, E.NEUTRAL), (0.8, E.HAPPY)),
    "book": (
        (0.0, E.NEUTRAL),
        (0.5, E.CURIOUS),  # what happens next?
        (0.74, E.HAPPY),
        (0.87, E.NEUTRAL),
    ),
    "headphones": (
        (0.0, E.HAPPY),
        (0.6, E.PLAYFUL),  # sings along
        (0.72, E.HAPPY),
    ),
    "laptop": (
        (0.0, E.NEUTRAL),
        (0.4, E.THINKING),
        (0.56, E.NEUTRAL),
        (0.82, E.HAPPY),
    ),
    "ball": ((0.0, E.NEUTRAL), (0.4, E.EXCITED), (0.62, E.NEUTRAL), (0.86, E.HAPPY)),
    "bubbles": ((0.0, E.NEUTRAL), (0.3, E.CURIOUS), (0.6, E.NEUTRAL), (0.86, E.HAPPY)),
    "plant": (
        (0.0, E.NEUTRAL),
        (0.34, E.CURIOUS),
        (0.5, E.EXCITED),  # a flower!
        (0.61, E.NEUTRAL),
        (0.84, E.HAPPY),
    ),
    "nightcap": (
        (0.0, E.SLEEPY),
        (0.77, E.SURPRISED),  # what was that?
        (0.83, E.CONFUSED),
        (0.92, E.SLEEPY),
    ),
    "paper_plane": ((0.0, E.NEUTRAL), (0.4, E.CURIOUS), (0.62, E.NEUTRAL), (0.86, E.HAPPY)),
    "sketch": (
        (0.0, E.NEUTRAL),
        (0.35, E.THINKING),
        (0.48, E.NEUTRAL),
        (0.8, E.HAPPY),
    ),
    "telescope": ((0.0, E.NEUTRAL), (0.56, E.SURPRISED), (0.64, E.HAPPY)),
    "clock": ((0.0, E.CURIOUS), (0.62, E.HAPPY)),
}

# Character states other than IDLE (IDLE uses the ambient behaviour).
STATE_EXPRESSIONS: dict[CharacterState, Expression] = {
    CharacterState.IDLE: E.NEUTRAL,
    CharacterState.REACTING: E.PLAYFUL,  # after a short surprise, see below
    CharacterState.DRAGGING: E.PLAYFUL,  # after a short surprise, see below
    CharacterState.SLEEPING: E.SLEEPY,
    CharacterState.GREETING: E.HAPPY,
    CharacterState.SUGGESTING_BREAK: E.CONCERNED,  # gentle concern
    CharacterState.CHECKING_IN: E.CURIOUS,  # Phase 5C.1; each line may choose its own
    CharacterState.CONVERSING: E.HAPPY,  # M1: the user clicked; each line may choose its own
}

CLICK_SURPRISE = 0.25  # first quarter of a click reaction: a little "oh!"
DRAG_SURPRISE_SECONDS = 0.6  # picked up: surprised first, then enjoying the ride


def expression_for(
    state: CharacterState,
    behaviour: str | None = None,
    progress: float = 0.0,
    seconds_in_state: float = 0.0,
) -> Expression:
    """The character's expression for its own state and behaviour.

    ``behaviour`` is the ambient behaviour id while IDLE; ``progress`` how far
    that clip (IDLE) or the reaction to a click has come (0-1); ``seconds_in_state`` the time since
    the state began (used for a drag). Nothing about the user is an input.
    """
    if state is CharacterState.IDLE:
        if behaviour is None:
            return E.NEUTRAL
        beats = ACTIVITY_EXPRESSIONS.get(behaviour)
        if beats is not None:
            return next(shown for start, shown in reversed(beats) if start <= max(progress, 0.0))
        return BEHAVIOUR_EXPRESSIONS.get(behaviour, E.NEUTRAL)
    if state is CharacterState.REACTING and progress < CLICK_SURPRISE:
        return E.SURPRISED
    if state is CharacterState.DRAGGING and seconds_in_state < DRAG_SURPRISE_SECONDS:
        return E.SURPRISED
    return STATE_EXPRESSIONS[state]


def apply_pose_eyes(face: Face, eyes: str, expression: Expression) -> Face:
    """Fold a Phase 4 ``Pose.eyes`` style into the face.

    "closed" and "open" are handled by the eyelid layer (see ``Blinker`` and
    the renderer), "sleep" closes the eyes into a bowl and shows the z mark,
    "wide" opens them wider. "happy" gives ^ ^ eyes only on the neutral face:
    every behaviour that used it now has an expression of its own, which
    wins.
    """
    if eyes == "sleep":
        return replace(face, closed_curve=1.0, mark="zz", mark_strength=1.0)
    if eyes == "wide":
        return replace(face, eye_scale=max(face.eye_scale, 1.25))
    if eyes == "happy" and expression is E.NEUTRAL:
        return replace(face, eye_smile=1.0, closed_curve=-1.0)
    return face


class ExpressionBlender:
    """Eases to each new expression from the face on screen.

    Like the renderer's ``PoseBlender``: when the target changes, the blend
    starts from the face last returned, even if that was half-way through
    another blend. Time is an argument, so tests drive it directly.
    """

    def __init__(
        self,
        duration: float = EXPRESSION_BLEND_SECONDS,
        faces: Mapping[Expression, Face] = FACES,
    ) -> None:
        if duration <= 0:
            raise ValueError("expression blend duration must be positive")
        missing = set(Expression) - set(faces)
        if missing:
            raise ValueError(f"faces missing for {sorted(e.value for e in missing)}")
        self.duration = duration
        self._faces = dict(faces)
        self.target: Expression | None = None
        self._from: Face | None = None
        self._start = 0.0
        self.shown: Face | None = None

    def face(self, expression: Expression, t: float) -> Face:
        if expression is not self.target:
            self.target, self._from, self._start = expression, self.shown, t
        goal = self._faces[expression]
        w = (t - self._start) / self.duration
        if self._from is None or w >= 1.0:
            shown = goal
        else:
            shown = blend_faces(self._from, goal, _ease(max(w, 0.0)))
        self.shown = shown
        return shown

    def remaining(self, t: float) -> float:
        """Seconds left in the current blend (0 when settled)."""
        if self._from is None:
            return 0.0
        return max(0.0, self._start + self.duration - t)


def blink_closure(x: float) -> float:
    """Eyelid closure through one blink, ``x`` in [0, 1] of its length:
    a quick close (the first 40 %) and a slower opening."""
    if not 0.0 < x < 1.0:
        return 0.0
    if x < 0.4:
        return _ease(x / 0.4)
    return 1.0 - _ease((x - 0.4) / 0.6)


class Blinker:
    """Blinks on its own schedule, independent of the expression.

    Each blink lasts ``length`` seconds; the gap after it is drawn from
    ``interval``; sometimes (``double_chance``) a second blink follows at
    once. ``closure(t)`` returns how far the eyelids are closed (0-1).

    Time must not go backwards and frames may be far apart: after a gap
    longer than the longest interval (hidden, paused) the schedule restarts
    from now instead of catching up. ``hold(t)`` postpones the next blink
    when the eyes were just closed by something else (an ambient blink clip,
    a doze), so blinks do not bunch up. Same seed and same times give the
    same blinks.
    """

    def __init__(
        self,
        seed: int | None = None,
        *,
        interval: tuple[float, float] = (2.8, 6.5),
        length: float = BLINK_SECONDS,
        double_chance: float = 0.18,
    ) -> None:
        lo, hi = interval
        if not 0 < lo <= hi or length <= 0 or not 0.0 <= double_chance <= 1.0:
            raise ValueError("bad blink timing")
        self.seed = int.from_bytes(os.urandom(4), "big") if seed is None else seed
        self._rng = random.Random(self.seed)
        self.interval = interval
        self.length = length
        self.double_chance = double_chance
        self._next: float | None = None  # start of the next (or current) blink
        self._double = False
        self._last_t: float | None = None
        self.count = 0  # blinks started, for tests and diagnostics

    def _span(self) -> float:
        return self.length * (2.2 if self._double else 1.0)

    def _schedule(self, after: float) -> None:
        self._next = after + self._rng.uniform(*self.interval)
        self._double = self._rng.random() < self.double_chance

    def closure(self, t: float) -> float:
        if self._last_t is None or t < self._last_t or t - self._last_t > self.interval[1]:
            self._schedule(t)  # first frame, or resumed after a long gap
        self._last_t = t
        assert self._next is not None
        while t >= self._next + self._span():
            self.count += 1
            self._schedule(self._next + self._span())
        x = t - self._next
        if x < 0:
            return 0.0
        if not self._double:
            return blink_closure(x / self.length)
        # Two blinks: the second starts 1.2 blink lengths after the first.
        return max(blink_closure(x / self.length), blink_closure(x / self.length - 1.2))

    def hold(self, t: float) -> None:
        """The eyes are closed by something else right now: no blink of our
        own until a fresh interval after this moment."""
        if self._next is not None and t < self._next:  # not in the middle of a blink
            self._schedule(t)
            self._last_t = t
