"""Moyena's short reactions around the speech bubble (Phase 5C.2). No Qt.

A reaction is a short overlay drawn on top of whatever the character's state
draws. It changes the pose (a squash that keeps the body's volume, a small
lift) and the face (eyes wider, brows up, eyes down, softer lids, a small
smile, a blend towards one expression). Each kind is a pure function of the
time since it started (``frame_at``). It has a fixed duration, and its last
frame is exactly ``IDENTITY``, so a reaction stops by itself and stopping
never makes the drawing jump.

The kinds:

* ``WIND_UP``, just before a proactive bubble appears. Moyena squashes about
  7 % over 140 ms, its eyes open about 30 % wider and its brows rise. Then it
  is released on a soft spring (440 ms in all). The bubble's entrance starts
  ``WIND_UP_LEAD`` (110 ms) into the wind-up.
* ``HAPPY_HOP``, after "Take a break": a happy squint (^ ^), a small crouch,
  a hop of 5 % of the window's height and a soft landing (560 ms).
* ``NOD``, after "Still working" or "Just browsing": one gentle dip with the
  eyes glancing down and a small smile (400 ms).
* ``SETTLE``, after "Quiet time", "Skip" or "Remind me later": a slow
  exhale. The body sinks a little and the lids soften (480 ms).

Preferences (``set_preferences``):

* Calm mode: every amplitude is multiplied by ``CALM`` (0.4). There is no
  overshoot (the release spring is critically damped), no pop and no hop.
* Reduce Motion (the macOS setting), which takes precedence over calm mode:
  only the face changes, with no body movement at all. Each face change
  takes at most ``REDUCED_FACE_SECONDS`` (120 ms) in and out.
* Quiet mode: no wind-up, because quiet mode shows no proactive bubble. The
  answer reactions follow the user's own click, so they stay allowed.

The answer reactions also ``hold`` the click reaction's pose. ``answer()``
puts the character in REACTING, whose own pose is the big click hop. While
that REACTING lasts, the renderer draws the calm resting pose under the
reaction in its place. The state machine is not changed; only the drawing is.

Interruptions start from what is on screen. A new reaction takes over at
once, and the old one's current frame fades out over ``FADE_SECONDS``
(100 ms) under it. ``stop()`` (a drag, sleep, pause or hide) fades out the
same way. ``clear()`` drops everything at once.

Hook points for the speech controller (``moyena.ui.speech``). They are not
wired in yet; the speech controller already holds the renderer as
``self._renderer``:

* In ``SpeechController.present``, before ``self.bubble.present(...)``, for
  a greeting, check-in or break offer::

      lead = self._renderer.reactions.wind_up()  # seconds; 0.0 if nothing to wait for

  Start the bubble's entrance ``lead`` seconds later (a single-shot QTimer,
  cancelled by ``hide()``), or at once if the bubble cannot delay its
  entrance. The two then overlap, which still reads well.
* In ``SpeechController._on_reply``, once ``self._model.answer()`` has
  returned True::

      self._renderer.reactions.answered(reply)

The overlay repaints while a reaction runs and goes back to its own frame
rate when it ends (``OverlayWindow.sync``). Nothing here has a timer.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass, replace
from enum import Enum

from moyena.appearance.expressions import FACES, Expression
from moyena.appearance.schema import Face, blend_faces
from moyena.character.pose import Pose
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import Reply

__all__ = [
    "CALM",
    "FADE_SECONDS",
    "IDENTITY",
    "MAX_SQUASH",
    "REDUCED_FACE_SECONDS",
    "WIND_UP_LEAD",
    "CharacterReactions",
    "Motion",
    "ReactionFrame",
    "ReactionKind",
    "apply_to_face",
    "apply_to_pose",
    "duration",
    "frame_at",
    "reaction_for_reply",
]


class ReactionKind(Enum):
    WIND_UP = "wind_up"  # before a proactive bubble
    HAPPY_HOP = "happy_hop"  # "Take a break", "Just saying hi", "Going well", a joke
    NOD = "nod"  # "Still working", "Just browsing", "Sure", "What do you know?", "Just thinking"
    SETTLE = "settle"  # "Quiet time", "Skip", "Remind me later", "Not now", "Not in this app"


class Motion(Enum):
    NORMAL = "normal"
    CALM = "calm"
    REDUCED = "reduced"  # the system's Reduce Motion: face only


_REPLY_REACTIONS: dict[Reply, ReactionKind] = {
    Reply.TAKE_BREAK: ReactionKind.HAPPY_HOP,
    Reply.STILL_WORKING: ReactionKind.NOD,
    Reply.JUST_BROWSING: ReactionKind.NOD,
    Reply.DONT_DISTURB: ReactionKind.SETTLE,
    Reply.SKIP: ReactionKind.SETTLE,
    Reply.REMIND_LATER: ReactionKind.SETTLE,
    # Milestone 1: context moments and the conversation.
    Reply.SURE: ReactionKind.NOD,
    Reply.NOT_NOW: ReactionKind.SETTLE,
    Reply.REMIND_IN_A_BIT: ReactionKind.SETTLE,
    Reply.JUST_SAYING_HI: ReactionKind.HAPPY_HOP,
    Reply.QUIET_HERE: ReactionKind.SETTLE,
    Reply.WHAT_DO_YOU_KNOW: ReactionKind.NOD,
    # Answers to a line's own question.
    Reply.JUST_THINKING: ReactionKind.NOD,
    Reply.ON_A_BREAK: ReactionKind.SETTLE,
    Reply.GOING_WELL: ReactionKind.HAPPY_HOP,
    Reply.SO_SO: ReactionKind.NOD,
    Reply.BIT_TIRING: ReactionKind.SETTLE,
    Reply.TELL_JOKE: ReactionKind.HAPPY_HOP,
    Reply.EASING_IN: ReactionKind.NOD,
    Reply.DIVING_IN: ReactionKind.HAPPY_HOP,
    Reply.LOOKING_FOR: ReactionKind.NOD,
    Reply.TIDYING_UP: ReactionKind.NOD,
    Reply.KEEP_GOING: ReactionKind.SETTLE,
    # Milestone 1.1: answers to the companionship questions.
    Reply.SOMETHING_NEW: ReactionKind.HAPPY_HOP,
    Reply.FIXING_UP: ReactionKind.NOD,
    Reply.EXPLORING: ReactionKind.NOD,
    Reply.YES: ReactionKind.HAPPY_HOP,
    Reply.NOT_YET: ReactionKind.NOD,
    Reply.SUNNY: ReactionKind.HAPPY_HOP,
    Reply.CLOUDY: ReactionKind.NOD,
    Reply.STORMY: ReactionKind.SETTLE,
    Reply.TORTOISE: ReactionKind.NOD,
    Reply.HARE: ReactionKind.HAPPY_HOP,
    Reply.GOOD_IDEA: ReactionKind.HAPPY_HOP,
    Reply.JUST_DID: ReactionKind.NOD,
    Reply.KIND_WORD: ReactionKind.NOD,
    # Milestone 3A: answers to a recollection.
    Reply.SAME_AGAIN: ReactionKind.HAPPY_HOP,
    Reply.DIFFERENT: ReactionKind.NOD,
    Reply.SOUNDS_RIGHT: ReactionKind.HAPPY_HOP,
    Reply.NOT_QUITE: ReactionKind.NOD,
    Reply.NO_RECALL: ReactionKind.SETTLE,
    Reply.SHOW_ME_HOW: ReactionKind.HAPPY_HOP,
    Reply.NEVER_MIND: ReactionKind.SETTLE,
}
# Reactions to an answer: they replace the click hop of the REACTING that follows.
_ANSWERS = frozenset({ReactionKind.HAPPY_HOP, ReactionKind.NOD, ReactionKind.SETTLE})


def reaction_for_reply(reply: Reply) -> ReactionKind:
    return _REPLY_REACTIONS[reply]


# -- timing ----------------------------------------------------------------------------

CALM = 0.4  # calm mode: every amplitude x 0.4, no overshoot, no hop
REDUCED_FACE_SECONDS = 0.12  # Reduce Motion: each face change in or out takes at most this
FADE_SECONDS = 0.10  # an interrupted reaction fades out under the new one over this

WIND_UP_SECONDS = 0.14
WIND_UP_LEAD = 0.11  # the bubble's entrance starts this long into the wind-up
WIND_SQUASH = 0.07
WIND_EYES = 0.30
WIND_BROWS = 0.6
POP = 0.02  # the release's small stretch (a squash below 1), normal only
POP_SECONDS = 0.22
EYES_BACK_SECONDS = 0.26
BROWS_SECONDS = 0.40

HAPPY_SECONDS = 0.56
HOP_LIFT = 0.05  # of the window's height
NOD_SECONDS = 0.40
NOD_DIP_SECONDS = 0.34
SETTLE_SECONDS = 0.48

MAX_SQUASH = 1.0 + WIND_SQUASH  # the widest any reaction makes the body (hit_rect room)


@dataclass(frozen=True, slots=True)
class _Spring:
    """A unit step response in closed form (no state), eased onto exactly 1
    at ``duration`` so nothing is left running."""

    damping: float
    stiffness: float  # 1/s^2
    duration: float  # seconds

    def _raw(self, t: float) -> float:
        w, z = math.sqrt(self.stiffness), self.damping
        if z < 1.0:
            wd = w * math.sqrt(1.0 - z * z)
            e = math.exp(-z * w * t)
            return 1.0 - e * (math.cos(wd * t) + (z * w / wd) * math.sin(wd * t))
        return 1.0 - (1.0 + w * t) * math.exp(-w * t)

    def value(self, t: float) -> float:
        if t <= 0.0:
            return 0.0
        if t >= self.duration:
            return 1.0
        return self._raw(t) + (1.0 - self._raw(self.duration)) * _smooth(t / self.duration)


RELEASE = _Spring(damping=0.55, stiffness=900.0, duration=0.30)  # soft: ~12 % overshoot
CALM_RELEASE = _Spring(damping=1.0, stiffness=900.0, duration=0.30)  # no overshoot


def _clamp01(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def _smooth(x: float) -> float:
    x = _clamp01(x)
    return x * x * (3.0 - 2.0 * x)


def _out_quad(x: float) -> float:
    x = _clamp01(x)
    return 1.0 - (1.0 - x) * (1.0 - x)


def _dip(t: float, start: float, length: float) -> float:
    """0 -> 1 -> 0 over [start, start + length] (sin^2), smooth at both ends."""
    u = (t - start) / length
    if not 0.0 < u < 1.0:
        return 0.0
    return math.sin(math.pi * u) ** 2


def _envelope(t: float, total: float, rise: float, fall: float) -> float:
    """Up over ``rise`` (out-quad), held, down over the last ``fall`` (smooth)."""
    if t <= 0.0 or t >= total:
        return 0.0
    return _out_quad(t / rise) * (1.0 - _smooth((t - (total - fall)) / fall))


# -- frames ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReactionFrame:
    """What a reaction adds at one moment. ``IDENTITY`` adds nothing."""

    squash: float = 1.0  # multiplies Pose.squash: x by squash, y by 1/squash (volume kept)
    lift: float = 0.0  # added to Pose.lift (a fraction of the window's height)
    eye_widen: float = 0.0  # added to Face.eye_scale
    brow_raise: float = 0.0  # brows shown and raised by this much
    gaze_y: float = 0.0  # added to Face.gaze_y (> 0 looks down)
    smile: float = 0.0  # a small closed smile, 0-1
    lids: float = 0.0  # softens the eyes: Face.eye_open x (1 - lids)
    face: Expression | None = None  # an expression blended towards ...
    face_mix: float = 0.0  # ... by this much

    def scaled(self, k: float) -> ReactionFrame:
        """The same frame with every change multiplied by ``k`` (0: identity)."""
        if k >= 1.0:
            return self
        if k <= 0.0:
            return IDENTITY
        return ReactionFrame(
            squash=1.0 + (self.squash - 1.0) * k,
            lift=self.lift * k,
            eye_widen=self.eye_widen * k,
            brow_raise=self.brow_raise * k,
            gaze_y=self.gaze_y * k,
            smile=self.smile * k,
            lids=self.lids * k,
            face=self.face,
            face_mix=self.face_mix * k,
        )

    @property
    def moves_body(self) -> bool:
        return self.squash != 1.0 or self.lift != 0.0


IDENTITY = ReactionFrame()


def duration(kind: ReactionKind, motion: Motion) -> float:
    """Seconds from start to the last (identity) frame."""
    if kind is ReactionKind.WIND_UP:
        if motion is Motion.REDUCED:
            return 0.30
        return WIND_UP_SECONDS + RELEASE.duration
    if kind is ReactionKind.HAPPY_HOP:
        return HAPPY_SECONDS
    if kind is ReactionKind.NOD:
        return 0.36 if motion is Motion.REDUCED else NOD_SECONDS
    return 0.40 if motion is Motion.REDUCED else SETTLE_SECONDS


def frame_at(kind: ReactionKind, motion: Motion, t: float) -> ReactionFrame:
    """The frame ``t`` seconds after the reaction started. Pure; IDENTITY
    before 0 and from ``duration(kind, motion)`` on."""
    if t <= 0.0 or t >= duration(kind, motion):
        return IDENTITY
    if kind is ReactionKind.WIND_UP:
        return _wind_up(t, motion)
    if kind is ReactionKind.HAPPY_HOP:
        return _happy_hop(t, motion)
    if kind is ReactionKind.NOD:
        return _nod(t, motion)
    return _settle(t, motion)


def _wind_up(t: float, motion: Motion) -> ReactionFrame:
    if motion is Motion.REDUCED:  # face only: brows up, eyes a little wider
        env = _envelope(t, 0.30, 0.10, REDUCED_FACE_SECONDS)
        return ReactionFrame(eye_widen=0.2 * env, brow_raise=WIND_BROWS * env)
    a = 1.0 if motion is Motion.NORMAL else CALM
    wind = _smooth(t / WIND_UP_SECONDS)
    if t <= WIND_UP_SECONDS:
        squash = 1.0 + WIND_SQUASH * a * wind
        eyes = WIND_EYES * a * wind
    else:
        r = t - WIND_UP_SECONDS
        spring = RELEASE if motion is Motion.NORMAL else CALM_RELEASE
        squash = 1.0 + WIND_SQUASH * a * (1.0 - spring.value(r))
        if motion is Motion.NORMAL:
            squash -= POP * _dip(r, 0.0, POP_SECONDS)
        eyes = WIND_EYES * a * (1.0 - _out_quad(r / EYES_BACK_SECONDS))
    brows = WIND_BROWS * a * _dip(t, 0.0, BROWS_SECONDS)
    return ReactionFrame(squash=squash, eye_widen=eyes, brow_raise=brows)


def _happy_hop(t: float, motion: Motion) -> ReactionFrame:
    if motion is Motion.REDUCED:
        mix = _envelope(t, HAPPY_SECONDS, REDUCED_FACE_SECONDS, REDUCED_FACE_SECONDS)
        return ReactionFrame(face=Expression.HAPPY, face_mix=mix)
    mix = _envelope(t, HAPPY_SECONDS, 0.14, 0.16)
    crouch = _dip(t, 0.0, 0.16)
    land = _dip(t, 0.36, 0.20)
    if motion is Motion.CALM:  # no hop: a small crouch and settle only
        squash = 1.0 + CALM * (0.05 * crouch + 0.04 * land)
        return ReactionFrame(squash=squash, face=Expression.HAPPY, face_mix=mix)
    hop = _dip(t, 0.09, 0.30)
    squash = 1.0 + 0.05 * crouch - 0.03 * hop + 0.04 * land  # a little taller in the air
    return ReactionFrame(squash=squash, lift=HOP_LIFT * hop, face=Expression.HAPPY, face_mix=mix)


def _nod(t: float, motion: Motion) -> ReactionFrame:
    if motion is Motion.REDUCED:
        env = _envelope(t, 0.36, 0.10, REDUCED_FACE_SECONDS)
        return ReactionFrame(gaze_y=0.35 * env, smile=0.8 * env)
    calm = motion is Motion.CALM
    dip = _dip(t, 0.0, NOD_DIP_SECONDS)
    return ReactionFrame(
        squash=1.0 + 0.05 * (CALM if calm else 1.0) * dip,
        gaze_y=0.5 * (0.6 if calm else 1.0) * dip,
        smile=0.8 * _envelope(t, NOD_SECONDS, 0.12, 0.14),
    )


def _settle(t: float, motion: Motion) -> ReactionFrame:
    if motion is Motion.REDUCED:
        env = _envelope(t, 0.40, 0.10, REDUCED_FACE_SECONDS)
        return ReactionFrame(lids=0.3 * env, gaze_y=0.15 * env, smile=0.5 * env)
    a = CALM if motion is Motion.CALM else 1.0
    sink = _smooth(t / 0.20) * (1.0 - _smooth((t - 0.20) / 0.28))
    env = _envelope(t, SETTLE_SECONDS, 0.14, 0.18)
    return ReactionFrame(
        squash=1.0 + 0.03 * a * sink, lids=0.3 * env, gaze_y=0.2 * env, smile=0.5 * env
    )


# -- composing onto the character -------------------------------------------------------


def apply_to_pose(pose: Pose, frame: ReactionFrame) -> Pose:
    if not frame.moves_body:
        return pose
    return replace(pose, squash=pose.squash * frame.squash, lift=pose.lift + frame.lift)


def _lerp(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


def apply_to_face(face: Face, frame: ReactionFrame) -> Face:
    if frame.face is not None and frame.face_mix > 0.0:
        face = blend_faces(face, FACES[frame.face], min(frame.face_mix, 1.0))
    changes: dict[str, float] = {}
    if frame.eye_widen:
        changes["eye_scale"] = min(1.6, face.eye_scale + frame.eye_widen)
    if frame.brow_raise:
        changes["brows"] = max(face.brows, min(1.0, frame.brow_raise * 1.4))
        changes["brow_raise"] = max(-1.0, min(1.0, face.brow_raise + frame.brow_raise))
    if frame.gaze_y:
        changes["gaze_y"] = max(-1.0, min(1.0, face.gaze_y + frame.gaze_y))
    if frame.smile:
        s = min(frame.smile, 1.0)
        changes["mouth_size"] = max(face.mouth_size, s)
        changes["mouth_curve"] = _lerp(face.mouth_curve, 0.9, s)
        changes["mouth_width"] = _lerp(face.mouth_width, 0.16, s)
        changes["mouth_open"] = _lerp(face.mouth_open, 0.0, s)
    if frame.lids:
        changes["eye_open"] = face.eye_open * (1.0 - min(frame.lids, 1.0))
    return replace(face, **changes) if changes else face  # type: ignore[arg-type]


# -- the player ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Fading:
    frame: ReactionFrame
    start: float

    def at(self, now: float) -> ReactionFrame:
        return self.frame.scaled(1.0 - _smooth((now - self.start) / FADE_SECONDS))

    def done(self, now: float) -> bool:
        return now - self.start >= FADE_SECONDS


class CharacterReactions:
    """Plays one reaction at a time on the renderer's clock. No timer: the
    overlay asks ``active()`` to choose its frame rate, and the renderer asks
    ``frames()`` on each paint.

    ``on_change`` (set by the overlay) is called after ``play`` starts a
    reaction, so the overlay can raise its frame rate."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.on_change: Callable[[], None] | None = None
        self._calm = False
        self._reduced = False
        self._quiet = False
        self._kind: ReactionKind | None = None
        self._motion = Motion.NORMAL  # of the reaction playing
        self._start = 0.0
        self._fading: tuple[_Fading, ...] = ()
        self._hold: CharacterState | None = None
        self._hold_key: Hashable | None = None
        self._hold_seen = False
        self.played = 0  # reactions started
        self.last: ReactionKind | None = None  # the one started last, over or not

    # -- preferences ---------------------------------------------------------

    def set_preferences(
        self, *, calm: bool | None = None, reduced: bool | None = None, quiet: bool | None = None
    ) -> None:
        """None keeps a value. A reaction already playing finishes as it began."""
        if calm is not None:
            self._calm = calm
        if reduced is not None:
            self._reduced = reduced
        if quiet is not None:
            self._quiet = quiet

    @property
    def motion(self) -> Motion:
        if self._reduced:
            return Motion.REDUCED  # wins over calm
        return Motion.CALM if self._calm else Motion.NORMAL

    @property
    def quiet(self) -> bool:
        return self._quiet

    def allowed(self, kind: ReactionKind) -> bool:
        """Quiet mode shows no proactive bubble, so it has no wind-up."""
        return not (kind is ReactionKind.WIND_UP and self._quiet)

    # -- the API ---------------------------------------------------------------

    def play(self, kind: ReactionKind) -> bool:
        """Start ``kind`` now, replacing any reaction playing (which fades
        out under it). False if the preferences refuse it."""
        if not self.allowed(kind):
            return False
        now = self._clock()
        self._fade_current(now)
        self._kind, self._motion, self._start = kind, self.motion, now
        self._hold = CharacterState.REACTING if kind in _ANSWERS else None
        self._hold_key, self._hold_seen = None, False
        self.played += 1
        self.last = kind
        if self.on_change is not None:
            self.on_change()
        return True

    def wind_up(self) -> float:
        """Before a proactive bubble: play the wind-up. Returns how long the
        bubble's entrance should wait: ``WIND_UP_LEAD`` when the body winds
        up, 0.0 when only the face changes (Reduce Motion) or nothing plays
        (quiet mode)."""
        if not self.play(ReactionKind.WIND_UP):
            return 0.0
        return 0.0 if self._motion is Motion.REDUCED else WIND_UP_LEAD

    def answered(self, reply: Reply) -> bool:
        """After the user picked ``reply`` on a bubble (and the character
        answered): play the matching reaction."""
        return self.play(reaction_for_reply(reply))

    def stop(self) -> None:
        """Interrupt (a drag, sleep, pause, hide): what is on screen fades
        out over ``FADE_SECONDS``. A held resting pose stays until its
        REACTING ends (``holds``), so the body does not jump to the click hop."""
        if self._kind is not None:
            self._fade_current(self._clock())

    def clear(self) -> None:
        """Drop everything at once."""
        self._kind = None
        self._fading = ()
        self._hold = None

    # -- what the overlay and the renderer read -------------------------------------

    @property
    def kind(self) -> ReactionKind | None:
        """The reaction playing, if it has not ended yet."""
        return self._kind if self._playing(self._clock()) else None

    def _playing(self, now: float) -> bool:
        return self._kind is not None and now - self._start < duration(self._kind, self._motion)

    def active(self) -> bool:
        """True while anything is drawn: a reaction or a fade-out."""
        now = self._clock()
        self._prune(now)
        return self._playing(now) or bool(self._fading)

    def remaining(self) -> float:
        now = self._clock()
        left = 0.0
        if self._playing(now):
            assert self._kind is not None
            left = self._start + duration(self._kind, self._motion) - now
        for f in self._fading:
            left = max(left, f.start + FADE_SECONDS - now)
        return max(left, 0.0)

    def frames(self) -> tuple[ReactionFrame, ...]:
        """The frames to draw now, oldest first (fade-outs, then the current one)."""
        now = self._clock()
        self._prune(now)
        out = [f.at(now) for f in self._fading]
        if self._playing(now):
            assert self._kind is not None
            out.append(frame_at(self._kind, self._motion, now - self._start))
        return tuple(f for f in out if f != IDENTITY)

    def holds(self, state: CharacterState, key: Hashable) -> bool:
        """Should the renderer draw the resting pose instead of ``state``'s
        own? Only for the REACTING that an answer starts: from the first
        frame in it (``key`` is the model's revision) until it ends or
        restarts (a click on the character plays its own hop again)."""
        hold = self._hold
        if hold is None:
            return False
        if state is hold and (not self._hold_seen or key == self._hold_key):
            self._hold_key, self._hold_seen = key, True
            return True
        if self._hold_seen or not self._playing(self._clock()):
            self._hold = None  # it ended, restarted, or never came
        return False

    # -- internals ---------------------------------------------------------------

    def _fade_current(self, now: float) -> None:
        self._prune(now)
        if self._playing(now):
            assert self._kind is not None
            frame = frame_at(self._kind, self._motion, now - self._start)
            if frame != IDENTITY:
                self._fading = (*self._fading, _Fading(frame, now))
        self._kind = None

    def _prune(self, now: float) -> None:
        if self._fading and any(f.done(now) for f in self._fading):
            self._fading = tuple(f for f in self._fading if not f.done(now))
        if self._kind is not None and not self._playing(now):
            self._kind = None
