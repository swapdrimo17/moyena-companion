"""FOLD on stage: turns what the character is doing into one frame. No Qt.

``Actor.frame`` is called once per painted frame with a ``Cue``: the state,
the ambient clip, what her words ask of her face, and the few facts that
colour her idle life. It keeps a clock of its own from the times it is given
(never the wall clock), so 24 and 60 frames a second, a test and a recording
all show the same performance.

Order of the layers, lowest first:

1. ``Life``: how she stands by herself.
2. The performance, if there is one. Ambient ones follow the director's clip
   and end with it. An answer to the user (a click, a greeting) belongs to
   her: it plays to its end even when the state that began it is over.
3. The look her words ask for, while a bubble speaks.
4. Springs and gravity, which make all of it one movement.
5. The lids, on top, with every change of expression hidden behind them.

With Reduce Motion there are no layers 1 and 4: each performance is one still
picture that fades in, over a slight breath.
"""

from __future__ import annotations

import math
import random
from collections.abc import Hashable
from dataclasses import dataclass, replace

from moyena.appearance.expressions import Expression
from moyena.character.ambient import AmbientView
from moyena.character.fold import performances as play
from moyena.character.fold.activities import FOLD_CATALOGUE, SCORES
from moyena.character.fold.life import Life
from moyena.character.fold.pauses import Hold, pause_on
from moyena.character.fold.pose import Effect, FoldFrame, FoldPose, Prop, copy
from moyena.character.fold.rigging import between, pausing, turning, walking
from moyena.character.fold.springs import Air, Springs
from moyena.character.fold.stage import Score, Stage, Take
from moyena.character.fold.stroll import Moment
from moyena.character.pose import clamp01, smoothstep
from moyena.character.reactions import ReactionKind
from moyena.core.events import CharacterState

__all__ = ["FAST", "IDLE", "SLOW", "Actor", "Cue"]

S = CharacterState
E = Expression

# How often she needs drawing (the overlay turns these into frame rates).
FAST, IDLE, SLOW = "fast", "idle", "slow"
_RANK = {SLOW: 0, IDLE: 1, FAST: 2}

GAP = 0.4  # the longest step she takes in one frame, in seconds
AWAY = 2.0  # after this long without one she goes on from where she was
CARRIED_SHADOW = 0.3
PACE_HOLD = 0.3  # seconds of calm before the frames may come more slowly
CARRIED = 20.0  # units the user's hand holds her above her shadow
CALM_SIZE = 0.5
FEET_FIRST = 0.08  # seconds before landing that the feet are back in place
STILL_FADE = 0.2  # Reduce Motion: one picture fades into the next
PROP_FADE = 0.18
CHANGE = 0.34  # seconds from standing to walking, or back, when it is sudden
LANDING = 2.1  # how much of a fall the knees take up


@dataclass(frozen=True, slots=True)
class Cue:
    """What is going on around the frame at ``t`` (seconds)."""

    t: float
    state: CharacterState
    key: Hashable
    ambient: AmbientView | None = None
    expression: Expression | None = None  # what her words ask for
    reaction: ReactionKind | None = None  # a new answer began in this frame
    answering: bool = False  # this REACTING is an answer on a bubble, not a click
    wind_up: float = 0.0  # crouch before a bubble, 0 to about 0.1
    hushed: bool = False
    drowsy: float = 0.0
    calm: bool = False
    reduced: bool = False
    stride: Moment | None = None  # she is on her way somewhere
    off: float = 0.0  # what the window, on whole pixels, is behind that, in units
    place: float = 0.0  # where the window is, in units
    drag: tuple[float, float] = (0.0, 0.0)  # speed of the user's hand, units / s


@dataclass(slots=True)
class _Playing:
    score: Score
    length: float
    take: Take
    start: float
    ambient: bool  # follows the director's clip
    fast: bool = True
    before: float = -1.0
    feels: tuple[float, float] = (0.0, 0.0)  # energy and warmth it leaves behind


# How each expression looks on her: eyes, tilt, gaze, blush. She has no mouth;
# the head says the rest.
_LOOKS: dict[Expression, tuple[str, float, float, float, float]] = {
    E.NEUTRAL: ("open", 0.0, 0.0, 0.0, 0.0),
    E.HAPPY: ("joy", -4.0, 0.0, 0.0, 0.9),
    E.EXCITED: ("star", -6.0, 0.0, 0.0, 0.9),
    E.CURIOUS: ("open", 9.0, 2.4, -1.4, 0.0),
    E.CONFUSED: ("doubt", 13.0, 0.0, 0.0, 0.0),
    E.THINKING: ("doubt", 5.0, 3.6, -3.0, 0.0),
    E.SURPRISED: ("wow", -3.0, 0.0, -0.8, 0.0),
    E.SLEEPY: ("tired", 7.0, 0.0, 1.6, 0.0),
    E.PLAYFUL: ("wink", 8.0, 0.0, 0.0, 0.9),
    E.CONCERNED: ("sad", 7.0, 0.0, 1.0, 0.0),
    E.ANNOYED: ("focus", -2.0, 2.0, 0.0, 0.0),
    E.SAD: ("sad", 9.0, 0.0, 2.4, 0.0),
}
# An expression held like a mask stops being one: it shows, relaxes into open
# eyes with the same tilt, and comes back.
_SHOWN, _RELAXED = 2.6, 3.4
_STAY = frozenset({E.SLEEPY, E.THINKING})


def expression_eyes(expression: Expression) -> str:
    return _LOOKS[expression][0]


# Clicks on her, in the order they are first tried.
_CLICKS: tuple[tuple[Score, float], ...] = (
    (play.perk, 1.3),
    (play.hello, 2.8),
    (play.giggles, 3.0),
)
_MERRY: tuple[tuple[Score, float, tuple[float, float]], ...] = (
    (play.happy_hops, 2.6, (0.7, 0.8)),
    (play.giggles, 3.2, (0.3, 0.9)),
    (play.happy_hops, 2.6, (0.7, 0.8)),
    (play.victory_leap, 3.6, (0.8, 0.9)),
)


# Clips that move quickly all the way through; the rest ask for quick frames
# only while they do.
_QUICK = frozenset(b.id for b in FOLD_CATALOGUE if b.fast_frames)


def _stirs(stride: Moment) -> bool:
    """Whether a pause has her moving: at both ends, and when the idea comes."""
    p = stride.pause
    return p is not None and (p.u < 1.8 or p.u > p.length - 2.5)


class _Eyes:
    """Changes from one kind of eye to another while the lids are down."""

    CLOSE, OPEN = 0.055, 0.1

    def __init__(self) -> None:
        self.kind = "open"
        self._shut = 0.0

    def step(self, want: str, dt: float, *, snap: bool) -> float:
        if snap and want != self.kind:
            self.kind, self._shut = want, 0.0
        if want != self.kind:
            self._shut += dt / self.CLOSE
            if self._shut >= 0.9:
                self.kind, self._shut = want, 0.9
        else:
            self._shut = max(0.0, self._shut - dt / self.OPEN)
        return min(self._shut, 1.0)


class Actor:
    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed)
        self.life = Life(self._rng)
        self.springs = Springs()
        self.air = Air()
        self._eyes = _Eyes()
        self._t: float | None = None
        self._playing: _Playing | None = None
        self._clip: tuple[Hashable, str] | None = None  # the ambient clip last seen
        self._state: CharacterState | None = None
        self._state_key: Hashable = None
        self._state_since = 0.0
        self._clicks = 0
        self._merry = self._rng.randrange(len(_MERRY))
        self._words: Expression | None = None
        self._words_since = 0.0
        self._scale = 1.0
        self._blush = 0.0
        # What she holds, one for each place in the frame, and how much is left
        # of it once nobody holds it any more.
        self._props: list[tuple[Prop | None, float]] = [(None, 0.0), (None, 0.0)]
        self._marks: tuple[tuple[Effect, ...], float] = ((), 0.0)
        self._touched = False
        # Reduce Motion: the picture on show, since when, and the one before it.
        self._picture: tuple[object, float, FoldFrame] | None = None
        self._fading: FoldFrame | None = None
        self._shadow = 1.0
        # On her way: what a pause holds in place, and the change from standing to
        # walking and back.
        self._hold_on: Hold | None = None
        self._kind = 0.0  # standing; -1 walking; in a pause, how long that is
        self._last: tuple[FoldFrame, float] | None = None
        self._change: tuple[float, FoldFrame, float] | None = None
        self._wanted_at = 0.0  # when the pace she has was last needed
        self.pace = IDLE
        self.frame_shown: FoldFrame | None = None

    # -- for the overlay ----------------------------------------------------------

    @property
    def performing(self) -> str | None:
        """Name of the performance under way, for diagnostics and tests."""
        return None if self._playing is None else self._playing.score.__name__

    def touch(self) -> None:
        """The user pressed on her: she answers in the very next frame, whatever
        the click turns out to mean."""
        self._touched = True

    # -- one frame ------------------------------------------------------------------

    def frame(self, cue: Cue) -> FoldFrame:
        dt = 0.0 if self._t is None else cue.t - self._t
        # After a gap nobody watched, or a pause that held one picture, she
        # goes on from where she was seen last.
        first = self._t is None or dt < 0.0
        self._t = cue.t
        self._follow(cue, first)
        if cue.reduced:
            shown = self._still(cue, min(max(dt, 0.0), GAP))
        else:
            shown = self._live(cue, 0.0 if first or dt > AWAY else min(dt, GAP), first)
        self.frame_shown = shown
        self._touched = False
        return shown

    # -- what to play -----------------------------------------------------------------

    def _start(
        self,
        score: Score,
        length: float,
        cue: Cue,
        *,
        start: float | None = None,
        ambient: bool = False,
        fast: bool = True,
        feels: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        take = Take.draw(self._rng, size=CALM_SIZE if cue.calm else 1.0)
        begin = cue.t if start is None else start
        self._playing = _Playing(score, length, take, begin, ambient, fast, feels=feels)
        self.life.rest()

    def _follow(self, cue: Cue, first: bool) -> None:
        """Pick up what changed since the last frame."""
        entered = cue.state is not self._state or (
            cue.state is not S.IDLE and cue.key != self._state_key
        )
        if entered:
            before, self._state = self._state, cue.state
            self._state_since = cue.t
            self._enter(cue, before, first)
        self._state_key = cue.key
        if cue.reaction is not None:
            self._answer(cue.reaction, cue)
        self._follow_clip(cue)
        now = self._playing
        if now is not None and cue.t - now.start >= now.length:
            self.life.mood.feel(energy=now.feels[0], warmth=now.feels[1])
            self._playing = None

    def _enter(self, cue: Cue, before: CharacterState | None, first: bool) -> None:
        state = cue.state
        if state is S.GREETING:
            self._start(play.hello, 2.9, cue, feels=(0.2, 1.0))
        elif state is S.REACTING:
            if not cue.answering:
                self._click(cue)
        elif state is S.CONVERSING:
            self._start(play.perk, 1.2, cue, feels=(0.2, 1.0))
        elif state in (S.CHECKING_IN, S.SUGGESTING_BREAK):
            self._start(play.attend, 1.7, cue)
        elif state in (S.DRAGGING, S.SLEEPING):
            score = play.dangling if state is S.DRAGGING else play.asleep_for_good
            started = cue.t - 60.0 if first and state is S.SLEEPING else cue.t
            self._start(score, math.inf, cue, start=started)
        elif self._playing is not None and before in (S.DRAGGING, S.SLEEPING):
            self._playing = None  # put down, or awake again
            self.life.mood.feel(warmth=0.5)

    def _click(self, cue: Cue) -> None:
        score, length = _CLICKS[min(self._clicks, len(_CLICKS) - 1) if self._clicks < 3 else 0]
        self._clicks = (self._clicks + 1) % 4
        self._start(score, length, cue, feels=(0.3, 1.0))

    def _answer(self, kind: ReactionKind, cue: Cue) -> None:
        if kind is ReactionKind.HAPPY_HOP:
            score, length, feels = _MERRY[self._merry % len(_MERRY)]
            self._merry += 1
            self._start(score, length, cue, feels=feels)
        elif kind is ReactionKind.NOD:
            self._start(play.nod, 1.0, cue, feels=(0.0, 0.7))
        elif kind is ReactionKind.SETTLE:
            self._start(play.settle, 1.6, cue)

    def _follow_clip(self, cue: Cue) -> None:
        view = cue.ambient if cue.state is S.IDLE and cue.stride is None else None
        clip = None if view is None else (cue.key, view.id)
        now = self._playing
        if clip != self._clip:
            self._clip = clip
            if now is not None and now.ambient:
                if cue.t - now.start > 0.8 * now.length:  # over, not cut short
                    self.life.mood.feel(energy=now.feels[0], warmth=now.feels[1])
                self._playing = now = None
            if view is not None and view.id in SCORES:
                score, _key = SCORES[view.id]
                length = view.seconds or 4.0
                hops = score in (play.happy_hops, play.victory_leap)
                self._start(
                    score,
                    length,
                    cue,
                    start=cue.t - view.progress * length,
                    ambient=True,
                    fast=view.id in _QUICK,
                    feels=(0.8 if hops else 0.15, 0.6),
                )
        elif now is not None and now.ambient and clip is None:
            self._playing = None

    # -- alive ------------------------------------------------------------------------

    def _live(self, cue: Cue, dt: float, first: bool) -> FoldFrame:
        self._picture = self._fading = None
        now = self._playing
        gone = cue.state is S.SLEEPING or (
            now is not None and now.score is play.fast_asleep and self._eyes.kind == "closed"
        )
        speaking = cue.expression is not None
        stage, _breath = self.life.step(
            dt,
            busy=now is not None or cue.stride is not None or speaking,
            hushed=cue.hushed,
            asleep=gone,
            drowsy=cue.drowsy,
        )
        stage.leaps = not cue.calm
        stage.air, stage.flying = self.air.share, self.air.flying
        stage.feet = self.air.ahead(FEET_FIRST)
        if now is not None:
            stage.u, stage.before = cue.t - now.start, now.before
            stage.length, stage.take = now.length, now.take
            now.before = stage.u
            now.score(stage)
        self._speak(cue, stage)
        self._touch(cue, stage)
        self._pause(cue, stage)
        stage.pose.y += 90.0 * cue.wind_up
        stage.eye_scale += 1.2 * cue.wind_up
        self._move(cue, stage, dt, first)
        return self._finish(cue, stage, dt, asleep=gone)

    def _speak(self, cue: Cue, stage: Stage) -> None:
        """Her words have a face. While she performs, the performance keeps
        her body and the words only choose the eyes she relaxes into."""
        if cue.expression is not self._words:
            self._words, self._words_since = cue.expression, cue.t
        if cue.expression is None or cue.state in (S.DRAGGING, S.SLEEPING):
            return
        if self._playing is not None:
            return
        eyes, tilt, look, look_y, blush = _LOOKS[cue.expression]
        since = (cue.t - self._words_since) % (_SHOWN + _RELAXED)
        if since < _SHOWN or cue.expression in _STAY:
            stage.eyes = eyes
            stage.pose.look, stage.pose.look_y = look, look_y
        stage.blush = max(stage.blush, blush)
        sway = math.sin(math.tau * cue.t / 4.6)
        stage.pose.head += tilt + 1.1 * sway
        stage.pose.torso += 0.12 * tilt + 0.9 * sway
        stage.pose.x += 1.0 * sway

    def _touch(self, cue: Cue, stage: Stage) -> None:
        if self._touched and cue.state is not S.SLEEPING:
            self.springs.kick("y", 60.0)
            self.springs.kick("head", 45.0 * self._rng.choice((-1.0, 1.0)))
            self._scale = 1.22
            stage.blink = self._eyes.kind == "open"

    def _pause(self, cue: Cue, stage: Stage) -> None:
        """Between two walks. It holds what must not move while the rest does."""
        self._hold_on = None
        if cue.stride is not None and cue.stride.pause is not None:
            self._hold_on = pause_on(stage, cue.stride.pause)

    def _bones(self, cue: Cue, frame: FoldFrame) -> FoldFrame:
        """Her skeleton: from the walk, from a pause, or, standing, from the pose
        alone. Going from one to another, what was on screen fades into what
        comes, so a walk broken off by a hand or a word does not snap."""
        stride = cue.stride
        # A pause that is cut short goes on from a later moment of it: a change too.
        kind = 0.0 if stride is None else -1.0 if stride.pause is None else stride.pause.length
        if stride is not None and stride.gait is not None:
            frame = walking(frame, stride.gait, cue.off)
        elif stride is not None and stride.pause is not None and self._hold_on is not None:
            frame = pausing(frame, self._hold_on, stride.pause.x + cue.off)
        else:
            frame = turning(frame)
        last = self._last
        if kind != self._kind:
            self._kind = kind
            self._change = None if last is None else (cue.t, *last)
        self._last = (frame, cue.place)
        if self._change is None:
            return frame
        since, old, place = self._change
        w = smoothstep((cue.t - since) / CHANGE)
        if w >= 1.0:
            self._change = None
            return frame
        self._last = (between(old, frame, w, place - cue.place), cue.place)
        return self._last[0]

    def _move(self, cue: Cue, stage: Stage, dt: float, first: bool) -> None:
        """Springs and gravity."""
        springs, air = self.springs, self.air
        if first:
            air.height = air.speed = 0.0
            springs.snap(stage.pose)
            return
        if cue.state is S.DRAGGING:
            air.hold(CARRIED, dt)
            # She hangs from the hand: the body lags behind it.
            vx = max(-900.0, min(900.0, cue.drag[0]))
            stage.pose.torso -= 0.022 * vx
            stage.pose.head += 0.012 * vx
            stage.pose.lfx -= 0.018 * vx
            stage.pose.rfx -= 0.018 * vx
        else:
            for height in stage.jumps:
                air.jump(height)
                springs.kick("y", -40.0)
            impact = air.step(dt)
            if impact > 0.0:
                self._land(impact)
        springs.step(stage.pose, dt)
        springs.at.lift = air.height

    def _land(self, impact: float) -> None:
        """What the ground stops at once, the rest of her stops late."""
        springs, side = self.springs, self._rng.choice((-1.0, 1.0))
        springs.kick("y", LANDING * impact)
        springs.kick("head_y", 0.42 * impact)
        springs.kick("ly", 0.55 * impact)
        springs.kick("ry", 0.6 * impact)
        springs.kick("head", side * 0.32 * impact)
        springs.kick("torso", -side * 0.1 * impact)

    def _finish(self, cue: Cue, stage: Stage, dt: float, *, asleep: bool) -> FoldFrame:
        """The face, the prop and how soon the next frame is due."""
        shut = self._eyes.step(stage.eyes, dt, snap=stage.snap)
        closed = self._eyes.kind == "closed"
        if stage.blink:
            self.life.lids.blink(self.life.mood.drowsy)
        blink = self.life.lids.step(dt, self.life.mood.drowsy, shut=closed or shut > 0.0)
        droop = 0.0 if closed else 0.42 * self.life.mood.drowsy
        lids = max(shut, blink, stage.lids, droop)
        ease = 1.0 - math.exp(-dt / 0.09)
        self._scale += (stage.eye_scale - self._scale) * ease
        self._blush += (stage.blush - self._blush) * (1.0 - math.exp(-dt / 0.16))

        pose = copy(self.springs.at)
        pose.y = min(pose.y + stage.quiver_y, 17.0)
        pose.head += stage.quiver_head
        prop, other = self._hold(0, stage.prop, dt), self._hold(1, stage.other, dt)
        lifted = CARRIED_SHADOW if cue.state is S.DRAGGING else 1.0
        self._shadow += (lifted - self._shadow) * (1.0 - math.exp(-dt / 0.08))
        self._set_pace(self._needed(cue, asleep, lids=shut > 0.0 or self.life.lids.due), cue.t)
        frame = FoldFrame(
            pose,
            self._eyes.kind,
            clamp01(lids),
            self._scale,
            self._blush,
            stage.arms_front,
            prop,
            other,
            self._fade_marks(tuple(stage.effects), dt),
            self._shadow,
        )
        return self._bones(cue, frame)

    def _hold(self, i: int, prop: Prop | None, dt: float) -> Prop | None:
        """A prop whose performance was cut folds away instead of vanishing."""
        if prop is not None:
            self._props[i] = (prop, 1.0)
            return prop
        last, left = self._props[i]
        left -= dt / PROP_FADE
        if last is None or left <= 0.0:
            self._props[i] = (None, 0.0)
            return None
        self._props[i] = (last, left)
        return replace(
            last, amount=last.amount * left, turn=0.0 if last.kind == "book" else last.turn
        )

    def _fade_marks(self, marks: tuple[Effect, ...], dt: float) -> tuple[Effect, ...]:
        """So do the marks beside her."""
        last, left = (marks, 1.0) if marks else self._marks
        if not marks:
            left -= dt / PROP_FADE
        self._marks = (last, left) if left > 0.0 else ((), 0.0)
        return marks or tuple(replace(e, amount=e.amount * left) for e in self._marks[0])

    def _set_pace(self, needed: str, t: float) -> None:
        """Quicker at once, slower only after a moment of calm: a pace that
        flickers makes uneven frames."""
        if _RANK[needed] >= _RANK[self.pace] or t - self._wanted_at > PACE_HOLD:
            self.pace, self._wanted_at = needed, t

    def _needed(self, cue: Cue, asleep: bool, *, lids: bool) -> str:
        now = self._playing
        if (
            (now is not None and now.fast and not math.isinf(now.length))
            or cue.state is S.DRAGGING
            or (cue.stride is not None and (cue.stride.gait is not None or _stirs(cue.stride)))
            or self._change is not None
            or self._touched
            or self.air.flying
            or self.springs.restless()
        ):
            return FAST
        if (asleep or cue.hushed) and not lids and self._scale < 1.02:
            return SLOW
        return IDLE

    # -- Reduce Motion ------------------------------------------------------------------

    def _still(self, cue: Cue, dt: float) -> FoldFrame:
        """One picture for each thing she does; a new one fades in."""
        self.air.height = self.air.speed = 0.0
        self.pace = SLOW
        now = self._playing
        breath = 0.5 + 0.5 * math.sin(math.tau * cue.t / 4.2)
        if self._touched:
            self.life.lids.blink()
        blink = self.life.lids.step(dt, 0.0, shut=False)
        picture: object = None if now is None else (now.score, now.start)
        stage = Stage(FoldPose(head=-4.0, chest=2.0 * breath - 1.0, head_y=-0.6 * breath))
        if now is not None:
            key = next((k for score, k in SCORES.values() if score is now.score), 0.4)
            long = 8.0 if math.isinf(now.length) else now.length
            stage.u = stage.before = key * long
            stage.length, stage.take, stage.leaps = long, Take(), False
            now.score(stage)
            stage.pose.lfy = stage.pose.rfy = stage.pose.lfa = stage.pose.rfa = 0.0
            stage.effects = [e for e in stage.effects if e.kind != "sparks"]
        self._speak(replace(cue, t=0.0), stage)
        if cue.expression is not None and now is None:
            stage.eyes = expression_eyes(cue.expression)
            picture = cue.expression
        if stage.eyes in ("closed", "joy", "star"):
            blink = 0.0
        frame = FoldFrame(
            stage.pose,
            stage.eyes,
            blink,
            1.0,
            stage.blush,
            stage.arms_front,
            stage.prop,
            stage.other,
            tuple(stage.effects),
        )
        frame = turning(frame)
        self.springs.snap(stage.pose)
        self._eyes.kind = stage.eyes
        since = cue.t
        if self._picture is None:  # Reduce Motion was just turned on
            seen = self.frame_shown
            self._fading = None if seen is None else replace(seen, under=None, shown=1.0)
        elif self._picture[0] == picture:
            since = self._picture[1]
        else:
            self._fading = self._picture[2]
        self._picture = (picture, since, frame)
        w = smoothstep((cue.t - since) / STILL_FADE)
        if w < 1.0 and self._fading is not None:
            self.pace = FAST
            return replace(frame, under=self._fading, shown=w)
        return frame
