"""Placeholder character drawing.

The character is an original, temporary vector design (a rounded "pebble"
with eyes). It is drawn in logical pixels with antialiasing, so Qt renders it
sharply at any device pixel ratio, including Retina.

Poses come from pure functions: ``pose_for`` for each state (ambient
behaviours supply their own curves) and ``blend_poses`` for the short blend
from the pose actually on screen to the next one, so a switch, including an
interruption half-way through a movement, never jumps.
"""

from __future__ import annotations

import math
from collections.abc import Hashable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QRadialGradient

from moyena.character.ambient import AmbientView
from moyena.character.behaviours import pose_of
from moyena.character.pose import BREATH_PERIOD, Pose, breath, smoothstep
from moyena.core.events import Awareness, CharacterState

__all__ = [
    "BLEND_SECONDS",
    "BREATH_PERIOD",
    "CharacterRenderer",
    "Pose",
    "PoseBlender",
    "blend_poses",
    "pose_for",
]

BODY = QColor(126, 200, 180)
BODY_DARK = QColor(70, 140, 128)
OUTLINE = QColor(40, 70, 66)
EYE = QColor(30, 40, 45)
CHEEK = QColor(240, 140, 150, 150)
SHADOW = QColor(0, 0, 0, 60)
CAMERA_ON = QColor(52, 199, 89)  # green: the camera is in use
CAMERA_PROBLEM = QColor(255, 159, 10)  # amber: camera enabled but not working

BLINK_PERIOD = 4.2
BLINK_LENGTH = 0.14
BOUNCE_FRACTION = 0.15
BLEND_SECONDS = 0.15  # pose blend on every behaviour or state switch (120-200 ms)
LOOK_TRAVEL = 1.1  # how far the pupils move at full gaze, in eye radii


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
    if state is CharacterState.SUGGESTING_BREAK:
        # A slow, calm sway: noticeable without being insistent.
        sway = math.sin(t * 2.0 * math.pi / 3.0) * 0.02
        return Pose(0.0, 1.0 + sway, "open")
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
    def __init__(self) -> None:
        self.blender = PoseBlender()

    def body_rect(self, width: float, height: float) -> QRectF:
        """Body bounds at rest, used for drawing and hit testing."""
        bw = width * 0.80
        bh = height * 0.66
        return QRectF((width - bw) / 2.0, height - bh - height * 0.06, bw, bh)

    def hit_test(self, x: float, y: float, width: float, height: float) -> bool:
        r = self.body_rect(width, height).adjusted(0, -height * BOUNCE_FRACTION, 0, 0)
        return r.contains(QPointF(x, y))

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
        revision) poses blend across switches; without it (icons) they do not."""
        pose = pose_for(state, t, reaction_progress, ambient)
        if key is not None:
            pose = self.blender.pose(key, pose, t)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rest = self.body_rect(width, height)

        # Ground shadow shrinks as the character lifts.
        sw = rest.width() * (0.85 - pose.lift * 1.2)
        shadow = QRectF((width - sw) / 2.0, height - height * 0.085, sw, height * 0.06)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(SHADOW)
        painter.drawEllipse(shadow)

        bw = rest.width() * pose.squash
        bh = rest.height() / pose.squash * pose.stretch
        bx = (width - bw) / 2.0
        by = rest.bottom() - bh - pose.lift * height
        body = QRectF(bx, by, bw, bh)

        path = QPainterPath()
        path.addRoundedRect(body, bw * 0.46, bh * 0.50)
        grad = QRadialGradient(body.center().x() - bw * 0.2, by + bh * 0.25, bw * 0.9)
        grad.setColorAt(0.0, BODY.lighter(118))
        grad.setColorAt(0.7, BODY)
        grad.setColorAt(1.0, BODY_DARK)
        painter.setBrush(grad)
        painter.setPen(QPen(OUTLINE, max(1.5, height / 60.0)))
        painter.drawPath(path)

        self._eyes(painter, body, pose.eyes, height, pose.look)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(CHEEK)
        cr = bw * 0.07
        cy = by + bh * 0.58
        painter.drawEllipse(QPointF(bx + bw * 0.22, cy), cr * 1.3, cr * 0.8)
        painter.drawEllipse(QPointF(bx + bw * 0.78, cy), cr * 1.3, cr * 0.8)

        if pose.eyes == "sleep":
            font = QFont()
            font.setPixelSize(max(8, int(height * 0.14)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(OUTLINE)
            painter.drawText(QPointF(body.right() - bw * 0.12, by + bh * 0.05), "z")

        if state is CharacterState.SUGGESTING_BREAK:
            self._bubble(painter, body, height, "break?")
        self._badge(painter, width, height, awareness)

    def _bubble(self, painter: QPainter, body: QRectF, height: float, text: str) -> None:
        """A small speech bubble above the character's head."""
        font = QFont()
        font.setPixelSize(max(8, int(height * 0.11)))
        font.setBold(True)
        painter.setFont(font)
        w = body.width() * 0.62
        h = height * 0.17
        box = QRectF(body.center().x() - w / 2.0, max(1.0, body.top() - h * 1.15), w, h)
        painter.setPen(QPen(OUTLINE, max(1.0, height / 80.0)))
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawRoundedRect(box, h * 0.4, h * 0.4)
        painter.setPen(OUTLINE)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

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

    def _eyes(
        self, painter: QPainter, body: QRectF, kind: str, height: float, look: float = 0.0
    ) -> None:
        bw, bh = body.width(), body.height()
        ey = body.top() + bh * 0.42
        r = bw * 0.075
        shift = max(-1.0, min(1.0, look)) * r * LOOK_TRAVEL
        lx = body.left() + bw * 0.34 + shift
        rx = body.left() + bw * 0.66 + shift
        pen = QPen(EYE, max(1.8, height / 45.0))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        if kind in ("open", "wide"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(EYE)
            scale = 1.25 if kind == "wide" else 1.0
            for x in (lx, rx):
                painter.drawEllipse(QPointF(x, ey), r * 0.8 * scale, r * 1.1 * scale)
            painter.setBrush(QColor(255, 255, 255, 220))
            for x in (lx, rx):
                painter.drawEllipse(QPointF(x - r * 0.25, ey - r * 0.4), r * 0.28, r * 0.28)
            return
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for x in (lx, rx):
            arc = QRectF(x - r, ey - r * 0.6, r * 2, r * 1.4)
            if kind == "happy":
                painter.drawArc(arc, 0, 180 * 16)  # upward arc: ^ ^
            elif kind == "sleep":
                painter.drawArc(arc, 180 * 16, 180 * 16)  # downward arc
            else:
                painter.drawLine(QPointF(x - r, ey), QPointF(x + r, ey))
