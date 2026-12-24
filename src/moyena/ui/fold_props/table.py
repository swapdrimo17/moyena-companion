"""What a drawing of one of FOLD's things may use."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol

from moyena.character.fold.pose import Effect, Prop
from moyena.ui.fold_paper import PaperPen

__all__ = ["Mark", "PieceOf", "Table", "Thing"]

_Pt = tuple[float, float]


class Table(Protocol):
    """The painter, as a thing sees it. All places are reference units on the
    screen."""

    def put(
        self, name: str, x: float, y: float, angle: float = 0.0, size: _Pt = (1.0, 1.0)
    ) -> None:
        """Place a cut piece: scaled by ``size``, turned, then moved."""

    def pen(
        self, x: float, y: float, angle: float = 0.0, size: _Pt = (1.0, 1.0), alpha: float = 1.0
    ) -> AbstractContextManager[PaperPen]:
        """Draw by hand about a point: only for what changes its shape."""

    def spot(self, prop: Prop) -> _Pt:
        """Where the prop is."""

    def hand(self, side: int) -> _Pt:
        """Where a hand is: -1 on the viewer's left, 1 on the right."""

    def mitten(self, side: int) -> None:
        """That hand once more, on top of what it holds."""

    def on_head(self) -> tuple[float, float, float, float]:
        """The middle of her face: x, y, tilt, and how wide it is seen (1 from
        the front, < 0 from behind)."""


PieceOf = tuple[Callable[[PaperPen], None], tuple[float, float, float, float]]
Thing = Callable[[Table, Prop], None]
Mark = Callable[[PaperPen, Effect], None]
