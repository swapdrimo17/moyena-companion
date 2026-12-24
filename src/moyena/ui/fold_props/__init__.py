"""FOLD's things: a laptop, a mug, a paper plane, and the marks beside her.

Each module draws for the scenes of the same name in ``moyena.character.fold``
and lists what it has:

* ``PIECES``: rigid pieces of paper, cut once: how to draw it, and its bounds
  (left, top, width, height) in reference units. A prop whose kind is a piece
  needs nothing more: it is placed, turned and unfolded by itself.
* ``PROPS``: things with moving parts, drawn from pieces for each frame.
* ``MARKS``: effects; the pen stands at the mark's place, turned by its angle.
"""

from __future__ import annotations

from moyena.ui.fold_props import desk, feel, play, talk
from moyena.ui.fold_props.table import Mark, PieceOf, Thing

__all__ = ["MARKS", "PIECES", "PROPS"]

PIECES: dict[str, PieceOf] = talk.PIECES | feel.PIECES | desk.PIECES | play.PIECES
PROPS: dict[str, Thing] = talk.PROPS | feel.PROPS | desk.PROPS | play.PROPS
MARKS: dict[str, Mark] = talk.MARKS | feel.MARKS | desk.MARKS | play.MARKS
