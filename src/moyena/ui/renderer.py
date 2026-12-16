"""Character drawing: pose + expression + blink, drawn in a skin.

Poses come from pure functions: ``pose_for`` for each state (ambient
behaviours supply their own curves) and ``blend_poses`` for the short blend
from the pose actually on screen to the next one, so a switch, including an
interruption half-way through a movement, never jumps.

Appearance is separate from behaviour (``moyena.appearance``): the skin is the
artwork, the expression comes from the character's own state and behaviour
and blends on its own clock, and blinking is a third, independent layer on
top. ``skin_painter`` is the QPainter backend that draws them. Everything is
vector-drawn in logical pixels with antialiasing, so Qt renders it sharply at
any device pixel ratio, including Retina.

Phase 5C.1: words are no longer drawn here. The break offer's drawn label
became a separate speech-bubble window (``moyena.ui.speech_bubble``); while a
bubble speaks, ``speech_expression`` overrides the state's expression with
the one the line asks for (from the same 12; never during a drag or sleep).

Phase 5C.2: ``reactions`` (``moyena.character.reactions``) layers Moyena's
short reactions around the bubble on top of all that: a wind-up before a
proactive bubble and a reaction to each answer. They are composed after the
pose blend and the expression blend, so a reaction moves exactly as timed.
They stop by themselves and are never drawn during a drag or sleep. With no
reaction playing, a frame is drawn exactly as before.
"""

from __future__ import annotations

import math
from collections.abc import Hashable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen

from moyena.appearance.expressions import (
    EXPRESSION_BLEND_SECONDS,
    FACES,
    Blinker,
    Expression,
    ExpressionBlender,
    apply_pose_eyes,
    blink_closure,
    expression_for,
)
from moyena.appearance.schema import Face, Skin
from moyena.appearance.skins import DEFAULT_SKIN, SKINS
from moyena.character.ambient import AmbientView
from moyena.character.behaviours import pose_of
from moyena.character.pose import BREATH_AMPLITUDE, BREATH_PERIOD, Pose, breath, smoothstep
from moyena.character.reactions import (
    MAX_SQUASH,
    REDUCED_FACE_SECONDS,
    CharacterReactions,
    apply_to_face,
    apply_to_pose,
)
from moyena.core.events import Awareness, CharacterState
from moyena.ui.skin_painter import LOOK_TRAVEL, SkinArt, draw_face

__all__ = [
    "BLEND_SECONDS",
    "BREATH_PERIOD",
    "LOOK_TRAVEL",
    "SETTLE_SECONDS",
    "CharacterRenderer",
    "Pose",
    "PoseBlender",
    "blend_poses",
    "pose_for",
]

CAMERA_ON = QColor(52, 199, 89)  # green: the camera is in use
CAMERA_PROBLEM = QColor(255, 159, 10)  # amber: camera enabled but not working

BLINK_PERIOD = 4.2
BLINK_LENGTH = 0.14
BOUNCE_FRACTION = 0.15
BLEND_SECONDS = 0.15  # pose blend on every behaviour or state switch (120-200 ms)
# After the frame timer stops (pause), the overlay keeps painting this long so
# both the pose and the expression blends finish.
SETTLE_SECONDS = max(BLEND_SECONDS, EXPRESSION_BLEND_SECONDS)
LID_SECONDS = 0.09  # eyes closed by a behaviour (doze, sleep) shut or open over this
# States whose face is never replaced by a speech bubble's expression.
_OWN_FACE = frozenset({CharacterState.DRAGGING, CharacterState.SLEEPING})
# Offers that sway while they wait: period (s), depth, gaze. The check-in
# (Phase 5C.1) sways less and glances towards its bubble.
_OFFER_SWAY: dict[CharacterState, tuple[float, float, float]] = {
    CharacterState.SUGGESTING_BREAK: (3.0, 0.02, 0.0),
    CharacterState.CHECKING_IN: (3.6, 0.012, 0.2),
    CharacterState.CONVERSING: (3.6, 0.012, 0.2),  # M1: waits for a reply like a check-in
}
# Phase 5C.2: the widest a reaction makes the body, on top of the widest
# breath or offer sway under it. ``hit_rect`` keeps this much room at the
# sides, so the bubble's window, which keeps clear of it, never covers the
# body while it squashes.
_BASE_SQUASH = 1.0 + max(BREATH_AMPLITUDE, *(d for _, d, _ in _OFFER_SWAY.values()))
_REACTION_SQUASH = _BASE_SQUASH * MAX_SQUASH - 1.0


def pose_for(
    state: CharacterState,
    t: float,
    reaction_progress: float,
    ambient: AmbientView | None = None,
) -> Pose:
    """Compute the pose for a moment in time. Pure and cheap.

    In IDLE, ``ambient`` (the model's current ambient behaviour) supplies the
    pose; without it the Phase 1-3 fixed breath and blink are used.
    """
    if state is CharacterState.SLEEPING:
        return Pose(0.0, 1.04, "sleep")
    if state is CharacterState.DRAGGING:
        return Pose(0.03, 0.94, "wide")
    if state is CharacterState.GREETING:
        # A small double bob with happy eyes: gentler than the click hop.
        p = reaction_progress
        bob = abs(math.sin(p * math.pi * 2.0)) * (1.0 - p)
        return Pose(bob * BOUNCE_FRACTION * 0.45, 1.0 - bob * 0.03, "happy")
    if state in _OFFER_SWAY:
        # A slow, calm sway: noticeable without being insistent.
        period, depth, look = _OFFER_SWAY[state]
        sway = math.sin(t * 2.0 * math.pi / period) * depth
        return Pose(0.0, 1.0 + sway, "open", look=look)
    if state is CharacterState.REACTING:
        p = reaction_progress
        hop = math.sin(min(p * 2.0, 1.0) * math.pi)  # one hop in the first half
        settle = math.sin(p * math.pi * 4.0) * (1.0 - p) * 0.05 if p > 0.5 else 0.0
        squash = 1.0 + (0.12 if p < 0.06 else 0.0) - hop * 0.06 + settle
        return Pose(hop * BOUNCE_FRACTION, squash, "happy")
    return _idle_pose(t, ambient)


def _idle_pose(t: float, ambient: AmbientView | None) -> Pose:
    if ambient is not None:
        return pose_of(ambient.id, ambient.progress, t, ambient.mirrored)
    blinking = (t % BLINK_PERIOD) < BLINK_LENGTH
    return Pose(0.0, 1.0 + breath(t), "closed" if blinking else "open")


def blend_poses(a: Pose, b: Pose, weight: float) -> Pose:
    """Pose between ``a`` (weight 0) and ``b`` (weight 1), eased.

    The continuous values (lift, squash, gaze, stretch) move smoothly. The eye
    style is discrete and switches to the new one at once: an expression
    change reads as natural, and a 150 ms blink must not be delayed by the
    blend into it.
    """
    w = smoothstep(weight)
    return Pose(
        a.lift + (b.lift - a.lift) * w,
        a.squash + (b.squash - a.squash) * w,
        b.eyes,
        a.look + (b.look - a.look) * w,
        a.stretch + (b.stretch - a.stretch) * w,
        a.roll + (b.roll - a.roll) * w,
    )


class PoseBlender:
    """Remembers the pose last shown and blends to each new target.

    ``key`` identifies what is playing (the model's ``revision``). When it
    changes, the blend starts from the pose last returned, which is what is on
    screen, even if that was itself half-way through a blend.
    """

    def __init__(self, duration: float = BLEND_SECONDS) -> None:
        if duration <= 0:
            raise ValueError("blend duration must be positive")
        self.duration = duration
        self._key: Hashable | None = None
        self._from: Pose | None = None
        self._start = 0.0
        self.shown: Pose | None = None

    def pose(self, key: Hashable, target: Pose, t: float) -> Pose:
        if key != self._key:
            self._key, self._from, self._start = key, self.shown, t
        w = (t - self._start) / self.duration
        if self._from is None or w >= 1.0:
            shown = target
        else:
            shown = blend_poses(self._from, target, max(w, 0.0))
        self.shown = shown
        return shown

    def remaining(self, t: float) -> float:
        """Seconds left in the current blend (0 when settled)."""
        if self._from is None:
            return 0.0
        return max(0.0, self._start + self.duration - t)


class CharacterRenderer:
    """Draws the character: pose (from the state or ambient behaviour, blended),
    expression (from the character's own state, blended), blink (independent)
    and skin. ``skin`` defaults to the classic pebble; ``seed`` seeds the
    blink timing."""

    def __init__(self, skin: Skin | None = None, *, seed: int | None = None) -> None:
        self.blender = PoseBlender()
        self.expressions = ExpressionBlender()
        self.blinker = Blinker(seed)
        self._art = SkinArt(skin if skin is not None else SKINS[DEFAULT_SKIN])
        self._lid = 0.0  # eyelid closure asked for by the pose, eased
        self._lid_t: float | None = None
        self._state: CharacterState | None = None
        self._state_since = 0.0
        self.expression = Expression.NEUTRAL  # last expression drawn by the overlay
        self.closure = 0.0  # last eyelid closure drawn by the overlay (blink layer)
        # Phase 5C.1: the expression a speech bubble's line asks for, while it shows.
        self.speech_expression: Expression | None = None
        # Phase 5C.2: short reactions around the bubble (wind-up, answers).
        self.reactions = CharacterReactions()
        self.pose_drawn: Pose | None = None  # last pose drawn by the overlay, reactions included

    def set_motion_preferences(
        self, *, calm: bool | None = None, reduced: bool | None = None, quiet: bool | None = None
    ) -> None:
        """Calm mode, the system's Reduce Motion and quiet mode, for the
        reactions. With Reduce Motion, expressions also change within
        ``REDUCED_FACE_SECONDS``. None keeps a value."""
        self.reactions.set_preferences(calm=calm, reduced=reduced, quiet=quiet)
        if reduced is not None:
            self.expressions.duration = (
                min(REDUCED_FACE_SECONDS, EXPRESSION_BLEND_SECONDS)
                if reduced
                else EXPRESSION_BLEND_SECONDS
            )

    @property
    def skin(self) -> Skin:
        return self._art.skin

    def set_skin(self, skin: Skin) -> None:
        """Switch artwork. Pose, expression and blink carry on unchanged."""
        if skin is not self._art.skin:
            self._art = SkinArt(skin)

    def body_rect(self, width: float, height: float) -> QRectF:
        """Body bounds at rest, used for drawing and hit testing."""
        shape = self._art.skin.shape
        bw = width * shape.width
        bh = height * shape.height
        return QRectF((width - bw) / 2.0, height - bh - height * 0.06, bw, bh)

    def hit_rect(self, width: float, height: float) -> QRectF:
        """Where the character takes clicks: its body at rest and, above it,
        the room it hops into (``BOUNCE_FRACTION`` of the window's height),
        and at the sides the room a reaction's squash widens it into. The
        speech bubble's window keeps clear of all of it."""
        body = self.body_rect(width, height)
        side = body.width() * _REACTION_SQUASH * self._art.skin.deformation.squash_gain / 2.0
        return body.adjusted(-side, -height * BOUNCE_FRACTION, side, 0)

    def hit_test(self, x: float, y: float, width: float, height: float) -> bool:
        return self.hit_rect(width, height).contains(QPointF(x, y))

    def paint(
        self,
        painter: QPainter,
        width: float,
        height: float,
        state: CharacterState,
        *,
        t: float,
        reaction_progress: float = 0.0,
        awareness: Awareness = Awareness.OFF,
        ambient: AmbientView | None = None,
        key: Hashable | None = None,
    ) -> None:
        """Draw one frame. With ``key`` (the overlay passes the model's
        revision) poses and expressions blend across switches and the eyes
        blink; without it (icons) they do not."""
        live = key is not None
        # Phase 5C.2: reactions, never over a drag or sleep, nor on icons.
        reacting = live and state not in _OWN_FACE
        if reacting and self.reactions.holds(state, key):
            pose = Pose(0.0, 1.0 + breath(t), "open")  # an answer's reaction, not the click hop
        else:
            pose = pose_for(state, t, reaction_progress, ambient)
        frames = self.reactions.frames() if reacting else ()
        if live:
            pose = self.blender.pose(key, pose, t)
            if state is not self._state:
                self._state, self._state_since = state, t
        for frame in frames:
            pose = apply_to_pose(pose, frame)
        if live:
            self.pose_drawn = pose
        since = t - self._state_since if live else 0.0
        behaviour = ambient.id if ambient is not None else None
        expression = expression_for(state, behaviour, reaction_progress, since)
        if self.speech_expression is not None and state not in _OWN_FACE:
            expression = self.speech_expression
        if live:
            face = self.expressions.face(expression, t)
            self.expression = expression
        else:
            face = FACES[expression]
        face = apply_pose_eyes(face, pose.eyes, expression)
        for frame in frames:
            face = apply_to_face(face, frame)
        closure = self._closure(pose, ambient, t, live)
        if live:
            self.closure = closure
        self.draw(painter, width, height, pose, face, closure=closure)
        self._badge(painter, width, height, awareness)

    def _closure(self, pose: Pose, ambient: AmbientView | None, t: float, live: bool) -> float:
        """Eyelid closure on top of the expression: the pose's closed eyes
        (an ambient blink, a doze, sleep) and the independent blinker."""
        clip_blink = ambient is not None and ambient.id == "blink" and pose.eyes == "closed"
        if clip_blink:
            assert ambient is not None
            target = blink_closure(ambient.progress)
        else:
            target = 1.0 if pose.eyes in ("closed", "sleep") else 0.0
        if not live:
            return target
        if clip_blink or self._lid_t is None:
            self._lid = target
        else:
            step = min(max(t - self._lid_t, 0.0), 0.1) / LID_SECONDS
            self._lid += max(-step, min(step, target - self._lid))
        self._lid_t = t
        if target > 0.0 or self._lid > 0.0:
            self.blinker.hold(t)  # eyes already closed: no extra blink just now
        return max(self._lid, self.blinker.closure(t))

    def _body(self, width: float, height: float, pose: Pose) -> QRectF:
        """Body rectangle for a pose, after the skin's deformation."""
        rest = self.body_rect(width, height)
        d = self._art.skin.deformation
        squash = 1.0 + (pose.squash - 1.0) * d.squash_gain
        stretch = 1.0 + (pose.stretch - 1.0) * d.stretch_gain + pose.lift * d.lift_stretch
        bw = rest.width() * squash
        bh = rest.height() / squash * stretch
        return QRectF((width - bw) / 2.0, rest.bottom() - bh - pose.lift * height, bw, bh)

    def draw(
        self,
        painter: QPainter,
        width: float,
        height: float,
        pose: Pose,
        face: Face,
        *,
        closure: float = 0.0,
    ) -> None:
        """Draw the body in ``pose`` with ``face`` on it. No state, no
        blending: the preview sheet and tests call this directly."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        art = self._art
        rest = self.body_rect(width, height)
        # Ground shadow shrinks as the character lifts.
        sw = rest.width() * (0.85 - pose.lift * 1.2)
        art.draw_shadow(
            painter, QRectF((width - sw) / 2.0, height - height * 0.085, sw, height * 0.06)
        )
        body = self._body(width, height, pose)
        art.draw_body(painter, body, pose.roll, height)
        draw_face(
            painter, art, body, face, look=pose.look, closure=closure, height=height, width=width
        )

    def _badge(self, painter: QPainter, width: float, height: float, awareness: Awareness) -> None:
        """Camera indicator in the top-right corner. Green whenever the camera is
        in use; amber with "!" when it is enabled but not working."""
        if awareness is Awareness.OFF:
            return
        r = max(3.5, height * 0.045)
        centre = QPointF(width - r - 2.0, r + 2.0)
        problem = awareness is Awareness.UNAVAILABLE
        painter.setPen(QPen(QColor(255, 255, 255, 230), max(1.0, r * 0.35)))
        painter.setBrush(CAMERA_PROBLEM if problem else CAMERA_ON)
        painter.drawEllipse(centre, r, r)
        if problem:
            font = QFont()
            font.setPixelSize(max(6, int(r * 1.6)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(255, 255, 255))
            box = QRectF(centre.x() - r, centre.y() - r, 2 * r, 2 * r)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "!")
