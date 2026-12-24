"""FOLD inside ``CharacterRenderer``: her actor, her painter and her outline.

The renderer keeps everything the skins share (the words' expression, the
reactions to an answer, the movement layered on the pose, the camera badge).
This module translates it for ``Actor`` and paints the frame that comes back.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Sequence

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter

from moyena.appearance.expressions import Expression
from moyena.character.ambient import AmbientView
from moyena.character.fold.actor import Actor, Cue
from moyena.character.fold.pose import GROUND, FoldFrame
from moyena.character.pose import Pose
from moyena.character.reactions import CharacterReactions, Motion, ReactionFrame, ReactionKind
from moyena.core.events import CharacterState
from moyena.ui.fold_painter import BODY, FOOT, FoldPainter, rest_frame, units

__all__ = ["FoldFigure"]

# After the frame timer stops (pause) she sits down and closes her eyes.
SETTLE_SECONDS = 2.4
HOP_ROOM = 22.0  # units above her head that she takes clicks in
ARM_ROOM = 5.0  # and at her sides
_ANSWERS = frozenset({ReactionKind.HAPPY_HOP, ReactionKind.NOD, ReactionKind.SETTLE})


class FoldFigure:
    def __init__(self, seed: int | None = None) -> None:
        self.actor = Actor(seed)
        self.painter = FoldPainter()
        self._played = 0  # the reactions already answered to
        self._walked = 0.0
        self._place: tuple[float, float] | None = None
        self._hand = (0.0, 0.0)
        self._t: float | None = None

    # -- outline, in window pixels --------------------------------------------------

    @staticmethod
    def body_rect(width: float, height: float) -> QRectF:
        k, (left, top, w, h) = units(height), BODY
        ground = height - FOOT * k
        return QRectF(width / 2.0 + left * k, ground - (GROUND - top) * k, w * k, h * k)

    @classmethod
    def hit_rect(cls, width: float, height: float) -> QRectF:
        k = units(height)
        return cls.body_rect(width, height).adjusted(-ARM_ROOM * k, -HOP_ROOM * k, ARM_ROOM * k, 0)

    # -- frames -----------------------------------------------------------------------

    def step(
        self,
        *,
        t: float,
        state: CharacterState,
        key: Hashable,
        ambient: AmbientView | None,
        expression: Expression | None,
        reactions: CharacterReactions,
        frames: Sequence[ReactionFrame],
        motion: Pose,
        trip: bool,
        still: bool,
        drowsy: float,
        place: tuple[float, float] | None,
        height: float,
    ) -> FoldFrame:
        """``motion`` is a pose at rest with only the movement layered on it;
        ``trip`` says that she is on her way somewhere."""
        kind, answering = reactions.kind, reactions.holds(state, key)
        new = reactions.played != self._played
        # Even when this frame comes late, an answer is answered.
        answer = reactions.last if answering or kind is not None else None
        self._played = reactions.played
        dt = 0.0 if self._t is None else t - self._t
        self._t = t
        # A blob rolls; she walks as far as the rim of the ball would turn.
        walked = motion.roll * BODY[2] / 2.0
        speed = (walked - self._walked) / dt if 0.0 < dt < 0.4 else 0.0
        self._walked = walked
        k = units(height)
        wound = kind is ReactionKind.WIND_UP and reactions.motion is not Motion.REDUCED
        return self.actor.frame(
            Cue(
                t=t,
                state=state,
                key=key,
                ambient=ambient,
                expression=expression,
                reaction=answer if new and answer in _ANSWERS else None,
                answering=answering,
                wind_up=sum(max(f.squash - 1.0, 0.0) for f in frames) if wound else 0.0,
                hushed=still,
                drowsy=drowsy,
                calm=reactions.motion is Motion.CALM,
                reduced=reactions.motion is Motion.REDUCED,
                walk=speed,
                walked=walked,
                hop=motion.lift * height / k,
                look=motion.look if trip else None,
                drag=self._drag(place, dt, k),
            )
        )

    def _drag(self, place: tuple[float, float] | None, dt: float, k: float) -> tuple[float, float]:
        """How fast the window is being moved, smoothed, in units a second."""
        last, self._place = self._place, place
        if place is None or last is None or not 0.0 < dt < 0.4:
            self._hand = (0.0, 0.0)
            return self._hand
        ease = 1.0 - math.exp(-dt / 0.06)
        x, y = self._hand
        self._hand = (
            x + ((place[0] - last[0]) / dt / k - x) * ease,
            y + ((place[1] - last[1]) / dt / k - y) * ease,
        )
        return self._hand

    def paint(
        self, painter: QPainter, width: float, height: float, frame: FoldFrame | None = None
    ) -> None:
        """Draw ``frame``, or, for an icon, her at rest."""
        self.painter.draw(painter, width, height, rest_frame() if frame is None else frame)
